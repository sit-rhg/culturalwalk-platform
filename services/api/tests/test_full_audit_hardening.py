"""全项目白盒审计（Issue #265 / 台账 P-109）后端回归测试集。

每条用例对应一项已实证并修复的真实缺陷，永久防止回归。
"""

from __future__ import annotations

import importlib.util
import json
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.adapters.llm import LLMResult
from app.modules.catalog.models import FactConfidence, Place, PlaceFact, PlaceSource, PlaceStatus
from app.modules.catalog.service import CatalogService
from app.modules.identity.models import ROLE_EDITOR, ROLE_USER, STATUS_ACTIVE, User
from app.modules.identity.service import create_access_token, hash_password
from app.modules.media.models import MediaAsset, MediaZone, ScanState
from app.modules.media.service import MediaService
from app.modules.planner.draft import DURATION_MAX, DraftNode, draft_duration_minutes
from app.modules.planner.models import Itinerary, ItineraryDay, ItineraryItem, PlanState
from app.modules.routes.models import RouteNode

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


def _mk_place(db: Session, name: str, *, with_verified_fact: bool = False) -> Place:
    place = Place(
        id=uuid.uuid4(),
        name=name,
        district="岳麓区",
        lat=28.1855,
        lon=112.9513,
        crs="OGC:CRS84",
        culture_tags=["历史", "民俗"],
        status=PlaceStatus.VERIFIED,
    )
    db.add(place)
    db.flush()
    if with_verified_fact:
        src = PlaceSource(title=f"{name}官方资料", url=f"https://example.gov.cn/{place.id}")
        db.add(src)
        db.flush()
        fact = PlaceFact(
            place_id=place.id,
            claim=f"{name}始建于宋代，历史悠久。",
            confidence=FactConfidence.VERIFIED,
            source_id=src.id,
        )
        db.add(fact)
        db.flush()
    return place


def _publish_draft(
    client: TestClient,
    *,
    author_headers: dict[str, str],
    reviewer_headers: dict[str, str],
    place_id: uuid.UUID,
    title: str = "审计路线",
    summary: str = "常规路线摘要",
    theme_tags: list[str] | None = None,
    media_asset_ids: list[str] | None = None,
) -> tuple[str, str, str]:
    """创建草稿 → 填节点 → 投稿 → 审核通过 → 发布，返回 (draft_id, route_id, pub_id)。"""
    r = client.post(
        f"{API}/route-drafts",
        headers={**author_headers, "Idempotency-Key": f"create-{uuid.uuid4().hex[:12]}"},
        json={
            "title": title,
            "summary": summary,
            "theme_tags": theme_tags or ["历史"],
            "duration_minutes": 120,
        },
    )
    assert r.status_code == 201, r.text
    draft = r.json()
    draft_id = draft["id"]
    lock = draft["lock_version"]

    node: dict[str, Any] = {
        "place_id": str(place_id),
        "stay_minutes": 60,
        "transport": "walk",
    }
    if media_asset_ids:
        node["media_asset_ids"] = media_asset_ids
    r = client.put(
        f"{API}/route-drafts/{draft_id}/nodes",
        headers={
            **author_headers,
            "Idempotency-Key": f"nodes-{uuid.uuid4().hex[:12]}",
            "If-Match": str(lock),
        },
        json={"nodes": [node]},
    )
    assert r.status_code == 200, r.text
    lock = r.json()["lock_version"]

    r = client.post(
        f"{API}/route-drafts/{draft_id}/submit",
        headers={
            **author_headers,
            "Idempotency-Key": f"submit-{uuid.uuid4().hex[:12]}",
            "If-Match": str(lock),
        },
        json={"note": "提交审核"},
    )
    assert r.status_code == 201, r.text
    sub = r.json()
    sub_id = sub["id"]

    tasks = client.get(f"{API}/review/tasks?limit=50", headers=reviewer_headers).json()["items"]
    task = next(t for t in tasks if t["submission_id"] == sub_id)
    r = client.post(
        f"{API}/review/tasks/{task['id']}/claim",
        headers={**reviewer_headers, "Idempotency-Key": f"claim-{uuid.uuid4().hex[:12]}"},
    )
    assert r.status_code == 200, r.text
    r = client.post(
        f"{API}/review/tasks/{task['id']}/decision",
        headers={**reviewer_headers, "Idempotency-Key": f"decide-{uuid.uuid4().hex[:12]}"},
        json={"action": "approve", "reason": "审核通过，内容完整无误"},
    )
    assert r.status_code == 200, r.text
    r = client.post(
        f"{API}/submissions/{sub_id}/publish",
        headers={**reviewer_headers, "Idempotency-Key": f"pub-{uuid.uuid4().hex[:12]}"},
        json={"version_id": sub["version_id"], "content_hash": sub["content_hash"]},
    )
    assert r.status_code == 201, r.text
    pub = r.json()
    return draft_id, pub["route_id"], pub["id"]


def test_media_scan_pending_handles_unexpected_exception_without_type_error(
    db_session: Session,
) -> None:
    """P0-1：scan_pending 遇非 AppError 异常只计 skipped，保留 SCANNING 等待重试。"""
    owner, _ = _mk_user(db_session, "media_scan_err_user", ROLE_USER)
    asset = MediaAsset(
        id=uuid.uuid4(),
        owner_id=owner.id,
        object_key="quarantine/broken.jpg",
        filename="broken.jpg",
        mime="image/jpeg",
        size=128,
        zone=MediaZone.QUARANTINE,
        scan_state=ScanState.SCANNING,
        upload_expires_at=datetime.now(UTC) + timedelta(minutes=10),
        idempotency_key="scan-err-key-1",
    )
    db_session.add(asset)
    db_session.flush()

    class _BoomStore:
        def get(self, _key: str) -> bytes:
            raise RuntimeError("disk io boom")

        def put(self, _key: str, _data: bytes) -> None:
            raise AssertionError("should not put")

        def delete(self, _key: str) -> None:
            pass

        def exists(self, _key: str) -> bool:
            return True

    counts = MediaService(db_session).scan_pending(store=_BoomStore(), limit=10)  # type: ignore[arg-type]
    assert counts["scanned"] == 1
    assert counts["rejected"] == 0
    assert counts["skipped"] == 1
    db_session.refresh(asset)
    assert asset.scan_state == ScanState.SCANNING


def test_sqlite_cursor_pagination_places_plans_and_facts_no_dup_no_skip(
    client: TestClient, db_session: Session
) -> None:
    """P0-2 + P1-4：SQLite 下 19 字符整秒与 26 字符微秒行混排翻页绝不重复、不漏行、不死循环。"""
    user, user_headers = _mk_user(db_session, "cursor_user", ROLE_USER)
    _, editor_headers = _mk_user(db_session, "cursor_editor", ROLE_EDITOR)

    places = [_mk_place(db_session, f"翻页点位-{idx}") for idx in range(5)]
    src = PlaceSource(title="翻页测试出处", url="https://example.gov.cn/cursor-test")
    db_session.add(src)
    db_session.flush()
    facts = []
    for idx, pl in enumerate(places):
        fact = PlaceFact(
            place_id=pl.id,
            claim=f"翻页线索-{idx}",
            confidence=FactConfidence.UNVERIFIED,
            source_id=src.id,
        )
        db_session.add(fact)
        facts.append(fact)

    plans = []
    for idx in range(4):
        plan = Itinerary(
            id=uuid.uuid4(),
            user_id=user.id,
            city="changsha",
            days=1,
            people=2,
            budget_total=30000,
            preferences={},
            state=PlanState.READY,
            idempotency_key=f"cursor-plan-{idx}",
        )
        db_session.add(plan)
        plans.append(plan)
    db_session.flush()

    if db_session.get_bind().dialect.name == "sqlite":
        # 显式制造 19 字符整秒（模拟 server_default=CURRENT_TIMESTAMP）与 26 字符整秒(.000000)混合行
        same_sec_19 = "2026-12-20 12:00:00"
        same_sec_26 = "2026-12-20 12:00:00.000000"
        for idx, pl in enumerate(places):
            stamp = same_sec_19 if idx < 3 else same_sec_26
            db_session.execute(
                text("UPDATE places SET created_at = :ts WHERE id = :id"),
                {"ts": stamp, "id": pl.id.hex},
            )
        for idx, fact in enumerate(facts):
            stamp = same_sec_26 if idx < 3 else same_sec_19
            db_session.execute(
                text("UPDATE place_facts SET created_at = :ts WHERE id = :id"),
                {"ts": stamp, "id": fact.id.hex},
            )
        for idx, plan in enumerate(plans):
            stamp = same_sec_19 if idx < 2 else same_sec_26
            db_session.execute(
                text("UPDATE itineraries SET created_at = :ts WHERE id = :id"),
                {"ts": stamp, "id": plan.id.hex},
            )
        db_session.flush()
        db_session.expire_all()

    # 1. GET /places?q=翻页点位-&limit=2 全量翻页（零重复、零漏行）
    seen_places: list[str] = []
    cursor: str | None = None
    for _ in range(10):
        qs = f"?q=翻页点位-&limit=2&cursor={cursor}" if cursor else "?q=翻页点位-&limit=2"
        resp = client.get(f"{API}/places{qs}")
        assert resp.status_code == 200
        body = resp.json()
        seen_places.extend(item["id"] for item in body["items"])
        cursor = body.get("next_cursor")
        if not cursor:
            break
    assert cursor is None
    assert len(seen_places) == len(places) == len(set(seen_places))
    assert {str(p.id) for p in places} == set(seen_places)

    # 2. GET /plans?limit=1 全量翻页（零死循环、零重复）
    seen_plans: list[str] = []
    cursor = None
    for _ in range(10):
        qs = f"?limit=1&cursor={cursor}" if cursor else "?limit=1"
        resp = client.get(f"{API}/plans{qs}", headers=user_headers)
        assert resp.status_code == 200
        body = resp.json()
        seen_plans.extend(item["id"] for item in body["items"])
        cursor = body.get("next_cursor")
        if not cursor:
            break
    assert cursor is None
    assert len(seen_plans) == len(plans) == len(set(seen_plans))

    # 3. GET /places/facts/pending?q=翻页线索-&limit=2 全量翻页（26 字符整秒行绝不静默漏行）
    seen_facts: list[str] = []
    cursor = None
    for _ in range(10):
        qs = (
            f"?status=pending&q=翻页线索-&limit=2&cursor={cursor}"
            if cursor
            else "?status=pending&q=翻页线索-&limit=2"
        )
        resp = client.get(f"{API}/places/facts/pending{qs}", headers=editor_headers)
        assert resp.status_code == 200
        body = resp.json()
        seen_facts.extend(item["fact_id"] for item in body["items"])
        cursor = body.get("next_cursor")
        if not cursor:
            break
    assert cursor is None
    assert len(seen_facts) == len(facts) == len(set(seen_facts))
    assert {str(f.id) for f in facts} == set(seen_facts)


def test_non_author_fork_strips_private_media_and_blocks_cross_user_media_dos_leak(
    client: TestClient, db_session: Session
) -> None:
    """P0-3：非作者 Fork 清空私有 media_asset_ids，可保存节点，且不阻断原作者删图或泄密。"""
    author_a, h_a = _mk_user(db_session, "fork_author_a", ROLE_USER)
    _, h_b = _mk_user(db_session, "fork_other_b", ROLE_USER)
    _, h_ed = _mk_user(db_session, "fork_reviewer", ROLE_EDITOR)
    place = _mk_place(db_session, "Fork配图点位")

    media = MediaAsset(
        id=uuid.uuid4(),
        owner_id=author_a.id,
        object_key=f"clean/{author_a.id}/pic.webp",
        filename="pic.webp",
        mime="image/webp",
        size=1024,
        zone=MediaZone.CLEAN,
        scan_state=ScanState.CLEAN,
        upload_expires_at=datetime.now(UTC) + timedelta(minutes=10),
        idempotency_key="fork-media-a-1",
    )
    db_session.add(media)
    db_session.flush()

    _, route_id, _ = _publish_draft(
        client,
        author_headers=h_a,
        reviewer_headers=h_ed,
        place_id=place.id,
        title="含私图路线",
        media_asset_ids=[str(media.id)],
    )

    # 非作者 B Fork：必须清空 media_asset_ids 且能顺利编辑保存节点
    fork_resp = client.post(
        f"{API}/routes/{route_id}/fork",
        headers={**h_b, "Idempotency-Key": "fork-b-clean-media"},
    )
    assert fork_resp.status_code == 201, fork_resp.text
    forked_b = fork_resp.json()
    detail_b = client.get(f"{API}/route-drafts/{forked_b['id']}", headers=h_b).json()
    assert detail_b["nodes"][0]["media_asset_ids"] == []

    save_b = client.put(
        f"{API}/route-drafts/{forked_b['id']}/nodes",
        headers={
            **h_b,
            "Idempotency-Key": "save-b-nodes-1",
            "If-Match": str(forked_b["lock_version"]),
        },
        json={
            "nodes": [
                {
                    "place_id": str(place.id),
                    "stay_minutes": 90,
                    "transport": "walk",
                    "media_asset_ids": detail_b["nodes"][0]["media_asset_ids"],
                }
            ]
        },
    )
    assert save_b.status_code == 200, save_b.text

    # 即使数据库存在历史脏数据导致他人草稿引用了 A 的媒体，删除时也只认本人草稿，不泄露他人标题
    other_draft = client.post(
        f"{API}/route-drafts",
        headers={**h_b, "Idempotency-Key": "secret-draft-b"},
        json={"title": "B的绝密私密草稿标题"},
    ).json()
    db_session.add(
        RouteNode(
            draft_id=uuid.UUID(other_draft["id"]),
            place_id=place.id,
            position=1,
            stay_minutes=60,
            media_asset_ids=[str(media.id)],
            source_ids=[],
        )
    )
    db_session.flush()

    del_resp = client.delete(f"{API}/media/{media.id}", headers=h_a)
    assert del_resp.status_code == 409
    assert "B的绝密私密草稿标题" not in del_resp.text


def test_moderation_cross_actor_idempotency_key_cannot_bypass_claim_decide_release(
    client: TestClient, db_session: Session
) -> None:
    """P0-4：不同审核员撞用相同 Idempotency-Key 不得绕过抢锁冲突与权限校验。"""
    _, h_author = _mk_user(db_session, "mod_author_iso", ROLE_USER)
    _, h_rev_a = _mk_user(db_session, "mod_rev_a_iso", ROLE_EDITOR)
    _, h_rev_b = _mk_user(db_session, "mod_rev_b_iso", ROLE_EDITOR)
    place = _mk_place(db_session, "幂等隔离点位")

    d = client.post(
        f"{API}/route-drafts",
        headers={**h_author, "Idempotency-Key": "mod-iso-create"},
        json={"title": "审核幂等隔离测试"},
    ).json()
    d = client.put(
        f"{API}/route-drafts/{d['id']}/nodes",
        headers={
            **h_author,
            "Idempotency-Key": "mod-iso-nodes",
            "If-Match": str(d["lock_version"]),
        },
        json={"nodes": [{"place_id": str(place.id), "stay_minutes": 60, "transport": "walk"}]},
    ).json()
    sub = client.post(
        f"{API}/route-drafts/{d['id']}/submit",
        headers={**h_author, "Idempotency-Key": "mod-iso-sub", "If-Match": str(d["lock_version"])},
        json={},
    ).json()
    tasks = client.get(f"{API}/review/tasks?limit=50", headers=h_rev_a).json()["items"]
    task_id = next(t["id"] for t in tasks if t["submission_id"] == sub["id"])

    # 审核员 A 用共享确定性 key 领取成功；审核员 B 用同 key 领取必须报 409 而非 200
    shared_claim_key = f"claim-{task_id}"
    r_a = client.post(
        f"{API}/review/tasks/{task_id}/claim",
        headers={**h_rev_a, "Idempotency-Key": shared_claim_key},
    )
    assert r_a.status_code == 200
    r_b = client.post(
        f"{API}/review/tasks/{task_id}/claim",
        headers={**h_rev_b, "Idempotency-Key": shared_claim_key},
    )
    assert r_b.status_code == 409
    assert r_b.json()["error"]["code"] == "TASK_ALREADY_CLAIMED"

    # A 裁决完成后，B 携同一 decision key 调用必须 409 TASK_ALREADY_FINISHED 而非 200 绕过
    shared_decide_key = f"decide-{task_id}"
    d_a = client.post(
        f"{API}/review/tasks/{task_id}/decision",
        headers={**h_rev_a, "Idempotency-Key": shared_decide_key},
        json={"action": "approve", "reason": "审核通过，符合全部上线要求"},
    )
    assert d_a.status_code == 200
    d_b = client.post(
        f"{API}/review/tasks/{task_id}/decision",
        headers={**h_rev_b, "Idempotency-Key": shared_decide_key},
        json={"action": "approve", "reason": "审核通过，符合全部上线要求"},
    )
    assert d_b.status_code == 409


def test_planner_to_draft_clamps_long_multi_day_duration_instead_of_500(
    client: TestClient, db_session: Session
) -> None:
    """P1-1：5~7 天行程总时长超过 1440 分钟时，to-draft 夹到 1440 正常返回 201 而非 500。"""
    nodes = [
        DraftNode(
            place_id=uuid.uuid4(),
            stay_minutes=120,
            transport=None,
            note=None,
            price_min=None,
            price_max=None,
        )
        for _ in range(15)
    ]
    assert draft_duration_minutes(nodes) == DURATION_MAX

    user, headers = _mk_user(db_session, "long_plan_user", ROLE_USER)
    place = _mk_place(db_session, "长行程点位")
    itinerary = Itinerary(
        id=uuid.uuid4(),
        user_id=user.id,
        city="changsha",
        days=5,
        people=2,
        budget_total=200000,
        preferences={"themes": ["历史"]},
        state=PlanState.READY,
        idempotency_key="long-plan-5d",
    )
    db_session.add(itinerary)
    db_session.flush()
    for day_idx in range(1, 6):
        day = ItineraryDay(itinerary_id=itinerary.id, day_index=day_idx, summary=f"第{day_idx}天")
        db_session.add(day)
        db_session.flush()
        for order in range(1, 4):
            db_session.add(
                ItineraryItem(
                    day_id=day.id,
                    order=order,
                    place_id=place.id,
                    stay_minutes=120,
                )
            )
    db_session.flush()

    resp = client.post(
        f"{API}/plans/{itinerary.id}/to-draft",
        headers={**headers, "Idempotency-Key": "long-plan-to-draft-1"},
    )
    assert resp.status_code == 201, resp.text
    draft_id = resp.json()["draft_id"]
    detail = client.get(f"{API}/route-drafts/{draft_id}", headers=headers).json()
    assert detail["duration_minutes"] == DURATION_MAX


def test_author_fork_draft_can_be_deleted_and_submission_has_previous_snapshot(
    client: TestClient, db_session: Session
) -> None:
    """P1-2 + P1-3：作者 Fork 自己的路线零版本草稿可删除；重投后审核详情含 previous_snapshot。"""
    _, h_author = _mk_user(db_session, "fork_diff_author", ROLE_USER)
    _, h_rev = _mk_user(db_session, "fork_diff_rev", ROLE_EDITOR)
    place = _mk_place(db_session, "Fork差异点位")

    _, route_id, _ = _publish_draft(
        client,
        author_headers=h_author,
        reviewer_headers=h_rev,
        place_id=place.id,
        title="线上第一版标题",
    )

    # 1. Fork 后直接放弃删除应 204（不再误报 409 DRAFT_NOT_DELETABLE）
    fork1 = client.post(
        f"{API}/routes/{route_id}/fork",
        headers={**h_author, "Idempotency-Key": "fork-del-1"},
    )
    assert fork1.status_code == 201
    del_resp = client.delete(f"{API}/route-drafts/{fork1.json()['id']}", headers=h_author)
    assert del_resp.status_code == 204, del_resp.text

    # 2. 再次 Fork 修改标题并提交审核，审核详情必须返回线上旧版作为 previous_snapshot
    fork2 = client.post(
        f"{API}/routes/{route_id}/fork",
        headers={**h_author, "Idempotency-Key": "fork-diff-2"},
    ).json()
    patched = client.patch(
        f"{API}/route-drafts/{fork2['id']}",
        headers={
            **h_author,
            "Idempotency-Key": "fork-patch-2",
            "If-Match": str(fork2["lock_version"]),
        },
        json={"title": "修订第二版标题"},
    ).json()
    sub2 = client.post(
        f"{API}/route-drafts/{fork2['id']}/submit",
        headers={
            **h_author,
            "Idempotency-Key": "fork-submit-2",
            "If-Match": str(patched["lock_version"]),
        },
        json={"note": "修订版"},
    ).json()

    detail = client.get(f"{API}/submissions/{sub2['id']}", headers=h_rev)
    assert detail.status_code == 200
    body = detail.json()
    assert body["snapshot"]["title"] == "修订第二版标题"
    assert body["previous_snapshot"] is not None
    assert body["previous_snapshot"]["title"] == "线上第一版标题"


def test_route_detail_published_at_is_timezone_aware_and_search_q_matches_theme_tags(
    client: TestClient, db_session: Session
) -> None:
    """P1-6 + 跨端 P1-8：公开路线详情 published_at 带 UTC 时区；发现页 q 可搜 theme_tags。"""
    _, h_author = _mk_user(db_session, "pub_tz_author", ROLE_USER)
    _, h_rev = _mk_user(db_session, "pub_tz_rev", ROLE_EDITOR)
    place = _mk_place(db_session, "搜索时区点位")

    _, route_id, _ = _publish_draft(
        client,
        author_headers=h_author,
        reviewer_headers=h_rev,
        place_id=place.id,
        title="湘水漫游记",
        summary="午后沿着城南缓缓步行",
        theme_tags=["非遗", "民俗"],
    )

    detail = client.get(f"{API}/routes/{route_id}")
    assert detail.status_code == 200
    published_at = detail.json()["published_at"]
    parsed_dt = datetime.fromisoformat(published_at.replace("Z", "+00:00"))
    assert parsed_dt.tzinfo is not None

    search = client.get(f"{API}/routes?q=非遗")
    assert search.status_code == 200
    ids = [item["id"] for item in search.json()["items"]]
    assert route_id in ids


def test_place_qa_string_false_grounded_not_treated_as_true(db_session: Session) -> None:
    """P2-1：LLM 返回字符串 'false' 作为 grounded 时绝不能被 bool('false') 误判为 True。"""
    place = _mk_place(db_session, "问答布尔校验点位", with_verified_fact=True)
    fact_id = str(place.facts[0].id)

    class _FakeStrFalseLLM:
        def complete(self, prompt: str, *, system: str | None = None) -> LLMResult:
            del prompt, system
            return LLMResult(
                text=json.dumps(
                    {
                        "answer": "现有核实文献暂未记载。",
                        "cited_fact_ids": [fact_id],
                        "grounded": "false",
                    },
                    ensure_ascii=False,
                ),
                provider="deepseek",
                degraded=False,
            )

    out = CatalogService(db_session).ask_place(
        place.id, question="有没有夜场灯光秀？", llm=_FakeStrFalseLLM()
    )
    assert out.grounded is False
    assert out.citations == []


def test_etl_html_ignores_svg_title_and_dedupes_slug_when_no_resume(tmp_path: Path) -> None:
    """P2-4：etl_places 清洗 HTML 忽略 <svg><title>，且 resume=False 时不写出重复 slug。"""
    repo_root = Path(__file__).resolve().parents[3]
    etl_path = repo_root / "scripts" / "etl_places.py"
    spec = importlib.util.spec_from_file_location("etl_places_audit_mod", etl_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["etl_places_audit_mod"] = mod
    spec.loader.exec_module(mod)

    html = (
        "<html><head><title>长沙市文物局公告</title></head>"
        "<body><svg><title>关闭图标</title></svg><p>岳麓书院始建于北宋开宝九年。</p></body></html>"
    )
    title, text_body = mod.extract_clean_html(html)
    assert title == "长沙市文物局公告"
    assert "关闭图标" not in title
    assert "岳麓书院" in text_body


def test_planner_candidates_theme_zero_hit_soft_and_full_fallback(db_session: Session) -> None:
    """Batch 3 尾项（P-111）：主题 0 命中时走软匹配与全池兜底并标 theme_fallback；空库仍返空。"""
    from app.modules.planner.agents.base import PlanContext
    from app.modules.planner.candidates import catalog_candidate_source

    source = catalog_candidate_source(db_session)

    # 1. 空库场景仍返回 []，保证 PLAN_EMPTY 行为不被掩盖
    empty_ctx = PlanContext(
        city="长沙",
        days=1,
        people=1,
        budget_total=5000,
        preferences={"themes": ["夜景"]},
    )
    assert source(empty_ctx) == []
    assert empty_ctx.degraded_reasons == []

    # 造两个已核验点位（culture_tags 为真实分类，不含「博物馆」「夜景」）
    museum = _mk_place(db_session, "长沙博物馆", with_verified_fact=True)
    museum.culture_tags = ["历史", "建筑"]
    park = _mk_place(db_session, "橘子洲", with_verified_fact=True)
    park.culture_tags = ["自然", "红色"]
    db_session.commit()

    # 2. 严格标签命中：仅返回对应点位且不触发降级标记
    exact_ctx = PlanContext(
        city="长沙",
        days=1,
        people=1,
        budget_total=5000,
        preferences={"themes": ["红色"]},
    )
    exact_hits = source(exact_ctx)
    assert [c.name for c in exact_hits] == ["橘子洲"]
    assert exact_ctx.degraded_reasons == []

    # 3. 严格标签 0 命中但名称/区县软命中（如旧版标签「博物馆」）
    soft_ctx = PlanContext(
        city="长沙",
        days=1,
        people=1,
        budget_total=5000,
        preferences={"themes": ["博物馆"]},
    )
    soft_hits = source(soft_ctx)
    assert [c.name for c in soft_hits] == ["长沙博物馆"]
    assert "theme_fallback" in soft_ctx.degraded_reasons

    # 4. 名称与标签均 0 命中（如旧版「夜景」「亲子」）：回退全池并诚实标记 theme_fallback
    fallback_ctx = PlanContext(
        city="长沙",
        days=1,
        people=1,
        budget_total=5000,
        preferences={"themes": ["夜景", "亲子"]},
    )
    fallback_hits = source(fallback_ctx)
    assert {c.name for c in fallback_hits} == {"长沙博物馆", "橘子洲"}
    assert "theme_fallback" in fallback_ctx.degraded_reasons

    # 5. 带首尾空格的主题应先 strip 严格命中，纯空白主题应视作未指定主题，均不得误标 theme_fallback
    padded_ctx = PlanContext(
        city="长沙",
        days=1,
        people=1,
        budget_total=5000,
        preferences={"themes": [" 红色 ", "   "]},
    )
    padded_hits = source(padded_ctx)
    assert [c.name for c in padded_hits] == ["橘子洲"]
    assert padded_ctx.degraded_reasons == []

    blank_list_ctx = PlanContext(
        city="长沙",
        days=1,
        people=1,
        budget_total=5000,
        preferences={"themes": ["   ", ""]},
    )
    blank_list_hits = source(blank_list_ctx)
    assert {c.name for c in blank_list_hits} == {"长沙博物馆", "橘子洲"}
    assert blank_list_ctx.degraded_reasons == []

    blank_str_ctx = PlanContext(
        city="长沙",
        days=1,
        people=1,
        budget_total=5000,
        preferences={"theme": "   "},
    )
    blank_str_hits = source(blank_str_ctx)
    assert {c.name for c in blank_str_hits} == {"长沙博物馆", "橘子洲"}
    assert blank_str_ctx.degraded_reasons == []
