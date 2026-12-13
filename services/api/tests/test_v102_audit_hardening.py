"""全仓深度体检发现的后端 P0/P1 隐患回归测试集（v1.0.2 加固收口）。

每条用例对应一处已实证并修复的真实缺陷，防止后续改动回归。
"""

from __future__ import annotations

import base64
import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.db import Base, attach_sqlite_pragmas
from app.modules.catalog.models import Place, PlaceStatus
from app.modules.identity.models import ROLE_ADMIN, ROLE_EDITOR, ROLE_USER, STATUS_ACTIVE, User
from app.modules.identity.service import create_access_token, hash_password
from app.modules.media.adapters.storage import PlaceholderS3Signer
from app.modules.media.models import MediaAsset, MediaZone, ScanState
from app.modules.media.repository import MediaRepository
from app.modules.media.scan import ScanRejected, scan_image

API = "/api/v1"


def _mk_user(db: Session, username: str, role: str = ROLE_USER) -> tuple[User, dict[str, str]]:
    user = User(
        id=uuid.uuid4(),
        username=username,
        password_hash=hash_password("Pass12345!"),
        role=role,
        status=STATUS_ACTIVE,
    )
    db.add(user)
    db.flush()
    token = create_access_token(user_id=str(user.id), username=user.username, role=user.role)
    return user, {"Authorization": f"Bearer {token}"}


def _mk_place(db: Session, name: str) -> Place:
    place = Place(
        id=uuid.uuid4(),
        name=name,
        district="岳麓区",
        lat=28.1855,
        lon=112.9513,
        crs="OGC:CRS84",
        status=PlaceStatus.VERIFIED,
    )
    db.add(place)
    db.flush()
    return place


def test_env_uppercase_prod_still_enforces_security_guard() -> None:
    """P0-7：ENV=PROD（大写）不能绕过默认 JWT_SECRET 启动硬闸。"""
    with pytest.raises(ValueError, match="JWT_SECRET"):
        Settings(env="PROD")


def test_spa_fallback_does_not_swallow_unknown_api_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P1-8：挂载 WEB_DIST 时未知 /api/v1/* GET 必须返回 404 JSON，不能返回 200 index.html。"""
    (tmp_path / "index.html").write_text("<html><body>SPA</body></html>", encoding="utf-8")
    from app import main as main_mod

    monkeypatch.setattr(main_mod.settings, "web_dist", tmp_path)
    app = main_mod.create_app()
    client = TestClient(app)

    resp = client.get("/api/v1/this-route-does-not-exist")
    assert resp.status_code == 404
    assert resp.headers["content-type"].startswith("application/json")
    assert resp.json()["error"]["code"] == "NOT_FOUND"


def test_moderation_submit_blocks_non_owner_replay_and_cross_task_claim_409(
    client: TestClient, db_session: Session
) -> None:
    """P0-2：① 非作者携草稿 ID + 已用幂等键不得读出他人投稿；② 同 key 跨任务领取必须报 409。"""
    _u1, h1 = _mk_user(db_session, "author_a_audit", ROLE_USER)
    _u2, h2 = _mk_user(db_session, "other_b_audit", ROLE_USER)
    _ed, hed = _mk_user(db_session, "reviewer_audit", ROLE_EDITOR)
    place = _mk_place(db_session, "岳麓审计测试点")

    def _create_and_submit(title: str, submit_key: str) -> tuple[str, str]:
        d = client.post(
            f"{API}/route-drafts",
            json={"title": title},
            headers={**h1, "Idempotency-Key": f"draft-{uuid.uuid4().hex[:10]}"},
        )
        assert d.status_code == 201, d.text
        draft_id = d.json()["id"]
        put = client.put(
            f"{API}/route-drafts/{draft_id}/nodes",
            json={"nodes": [{"place_id": str(place.id), "stay_minutes": 40, "transport": "walk"}]},
            headers={
                **h1,
                "If-Match": str(d.json()["lock_version"]),
                "Idempotency-Key": f"nodes-{uuid.uuid4().hex[:10]}",
            },
        )
        assert put.status_code == 200, put.text
        sub = client.post(
            f"{API}/route-drafts/{draft_id}/submit",
            json={},
            headers={**h1, "Idempotency-Key": submit_key},
        )
        assert sub.status_code == 201, sub.text
        return draft_id, sub.json()["id"]

    key_a = f"sub-a-{uuid.uuid4().hex[:10]}"
    draft_a, sub_a = _create_and_submit("路线甲", key_a)
    _draft_b, sub_b = _create_and_submit("路线乙", f"sub-b-{uuid.uuid4().hex[:10]}")

    # 1) 非作者携相同 submit_key 调 draft_a 必须被 403 挡住，不能拿到作者 A 的 SubmissionOut
    steal = client.post(
        f"{API}/route-drafts/{draft_a}/submit",
        json={},
        headers={**h2, "Idempotency-Key": key_a},
    )
    assert steal.status_code == 403, steal.text

    # 2) 审核员拿同一个 key 先领 task_a 再领 task_b 必须返回 409 IDEMPOTENCY_KEY_REUSED
    tasks = client.get(f"{API}/review/tasks?limit=20", headers=hed).json()["items"]
    task_a = next(t["id"] for t in tasks if t["submission_id"] == sub_a)
    task_b = next(t["id"] for t in tasks if t["submission_id"] == sub_b)
    claim_key = f"claim-{uuid.uuid4().hex[:10]}"

    r1 = client.post(
        f"{API}/review/tasks/{task_a}/claim",
        headers={**hed, "Idempotency-Key": claim_key},
    )
    assert r1.status_code == 200, r1.text
    r2 = client.post(
        f"{API}/review/tasks/{task_b}/claim",
        headers={**hed, "Idempotency-Key": claim_key},
    )
    assert r2.status_code == 409, r2.text
    assert r2.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"


def test_planner_reusing_key_after_soft_delete_returns_409_not_500(
    client: TestClient, db_session: Session
) -> None:
    """P0-3：软删行程后复用原 Idempotency-Key 必须返回 409 而非未捕获 IntegrityError 500。"""
    _u, headers = _mk_user(db_session, "plan_soft_del_user", ROLE_USER)
    key = f"plan-{uuid.uuid4().hex[:12]}"
    payload = {"city": "changsha", "days": 1, "people": 2, "budget_total": 50000}

    created = client.post(f"{API}/plans", json=payload, headers={**headers, "Idempotency-Key": key})
    assert created.status_code == 202, created.text
    plan_id = created.json()["id"]

    deleted = client.delete(f"{API}/plans/{plan_id}", headers=headers)
    assert deleted.status_code == 204, deleted.text

    reused = client.post(f"{API}/plans", json=payload, headers={**headers, "Idempotency-Key": key})
    assert reused.status_code == 409, reused.text
    assert reused.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"


def test_media_list_scanning_excludes_deleted_and_s3_policy_has_amz_conditions(
    db_session: Session,
) -> None:
    """P0-4 & P0-5：软删资产不阻塞扫描队列；S3 POST Policy 含全部 x-amz-* 必填条件。"""
    user, _ = _mk_user(db_session, "media_scan_user", ROLE_USER)
    deleted_asset = MediaAsset(
        id=uuid.uuid4(),
        owner_id=user.id,
        object_key=f"quarantine/{user.id}/deleted.jpg",
        filename="deleted.jpg",
        mime="image/jpeg",
        size=1024,
        zone=MediaZone.QUARANTINE,
        scan_state=ScanState.SCANNING,
        upload_expires_at=datetime.now(UTC) + timedelta(minutes=10),
        idempotency_key=f"med-{uuid.uuid4().hex[:10]}",
        deleted_at=datetime.now(UTC),
    )
    db_session.add(deleted_asset)
    db_session.flush()

    scanning = MediaRepository(db_session).list_scanning(limit=20)
    assert all(item.id != deleted_asset.id for item in scanning)

    signer = PlaceholderS3Signer(
        endpoint="http://localhost:9000",
        bucket="culturalwalk",
        access_key="testaccesskey",
        secret_key="testsecretkey123456",
    )
    ticket = signer.presign_upload(
        object_key="quarantine/u/a.jpg",
        mime="image/jpeg",
        size=1024,
        expires_at=datetime.now(UTC) + timedelta(minutes=15),
    )
    policy = json.loads(base64.b64decode(ticket.fields["policy"]).decode("utf-8"))
    cond_keys = {next(iter(c.keys())) for c in policy["conditions"] if isinstance(c, dict)}
    assert {"x-amz-algorithm", "x-amz-credential", "x-amz-date"} <= cond_keys


def test_media_scan_rejects_decompression_bomb_cleanly(monkeypatch: pytest.MonkeyPatch) -> None:
    """P0-4：DecompressionBombError 必须被捕获转成 ScanRejected(MEDIA_TOO_LARGE) 不崩 worker。"""
    from PIL import Image

    def _boom(*_args, **_kwargs):
        raise Image.DecompressionBombError("bomb")

    monkeypatch.setattr(Image, "open", _boom)
    with pytest.raises(ScanRejected) as exc_info:
        scan_image(b"fake-bytes", "image/jpeg")
    assert exc_info.value.code == "MEDIA_TOO_LARGE"


def test_catalog_add_fact_idempotency_isolated_by_place_id(
    client: TestClient, db_session: Session
) -> None:
    """P1-4：add_fact 同 key 跨地点复用必须返回 409，不能把地点 A 的事实错返给地点 B。"""
    _ed, hed = _mk_user(db_session, "catalog_ed_audit", ROLE_ADMIN)
    p1 = _mk_place(db_session, "测试地点甲")
    p2 = _mk_place(db_session, "测试地点乙")

    key = f"fact-{uuid.uuid4().hex[:12]}"
    body = {
        "claim": "始建于清代。",
        "confidence": "likely",
        "source": {"title": "地方志摘录"},
    }
    r1 = client.post(
        f"{API}/places/{p1.id}/facts", json=body, headers={**hed, "Idempotency-Key": key}
    )
    assert r1.status_code == 201, r1.text
    r2 = client.post(
        f"{API}/places/{p2.id}/facts", json=body, headers={**hed, "Idempotency-Key": key}
    )
    assert r2.status_code == 409, r2.text
    assert r2.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"


def test_community_negative_duration_filter_rejected_and_sqlite_fk_pragma(
    client: TestClient, tmp_path: Path
) -> None:
    """P2-6 & P0-6：负数时长筛选返回 400；SQLite 引擎启用 foreign_keys=ON。"""
    bad = client.get(f"{API}/routes?duration=-120")
    assert bad.status_code == 400, bad.text
    assert bad.json()["error"]["code"] == "INVALID_DURATION_FILTER"

    db_file = tmp_path / "fk_check.db"
    db_url = f"sqlite:///{db_file}"
    eng = create_engine(db_url)
    attach_sqlite_pragmas(eng, url=db_url)

    Base.metadata.create_all(eng)
    with eng.connect() as conn:
        assert conn.execute(text("PRAGMA foreign_keys")).scalar() == 1
        assert str(conn.execute(text("PRAGMA journal_mode")).scalar()).lower() == "wal"
    eng.dispose()
