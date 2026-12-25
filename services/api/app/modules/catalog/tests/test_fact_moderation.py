"""CD-06 验收测试：文化线索三态后台查询与编辑升格/驳回接口（零迁移 + 审计回查）。"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.deps import create_access_token
from app.modules.audit.models import AuditLog
from app.modules.audit.service import AuditService
from app.modules.catalog.models import FactConfidence, Place, PlaceFact, PlaceSource, PlaceStatus

BASE = "/api/v1/places"
PENDING_URL = f"{BASE}/facts/pending"
BASE_TIME = datetime(2026, 11, 1, 9, 0, 0, tzinfo=UTC)


def _headers(
    role: str = "editor",
    *,
    username: str | None = None,
    with_key: bool = False,
) -> dict[str, str]:
    uid = uuid.uuid4()
    name = username or f"mod-{role}-{str(uid)[:6]}"
    token = create_access_token(user_id=str(uid), username=name, role=role)
    headers = {"Authorization": f"Bearer {token}"}
    if with_key:
        headers["Idempotency-Key"] = str(uuid.uuid4())
    return headers


def _seed_place(
    session_factory: sessionmaker[Session],
    *,
    name: str = "岳麓书院",
    tags: list[str] | None = None,
    status: PlaceStatus = PlaceStatus.VERIFIED,
) -> uuid.UUID:
    with session_factory() as db:
        place = Place(
            name=name,
            district="岳麓区",
            lat=Decimal("28.183630"),
            lon=Decimal("112.935150"),
            crs="OGC:CRS84",
            culture_tags=tags if tags is not None else ["书院", "历史"],
            status=status,
        )
        db.add(place)
        db.commit()
        return place.id


def _seed_fact(
    session_factory: sessionmaker[Session],
    place_id: uuid.UUID,
    *,
    claim: str,
    confidence: FactConfidence = FactConfidence.UNVERIFIED,
    source_title: str | None = "岳麓书院官网",
    source_url: str | None = "https://example.edu.cn/yuelu",
    source_id: uuid.UUID | None = None,
    created_at: datetime | None = None,
) -> tuple[uuid.UUID, uuid.UUID | None]:
    with session_factory() as db:
        resolved_source_id = source_id
        if resolved_source_id is None and source_title is not None:
            src = PlaceSource(title=source_title, url=source_url, publisher="湖南大学")
            db.add(src)
            db.flush()
            resolved_source_id = src.id
        kwargs: dict[str, object] = {
            "place_id": place_id,
            "claim": claim,
            "confidence": confidence,
            "source_id": resolved_source_id,
        }
        if created_at is not None:
            kwargs["created_at"] = created_at
        fact = PlaceFact(**kwargs)
        db.add(fact)
        db.commit()
        return fact.id, resolved_source_id


def _audit_actions(session_factory: sessionmaker[Session], object_id: str) -> list[str]:
    with session_factory() as db:
        rows = db.scalars(
            select(AuditLog).where(AuditLog.object_id == object_id).order_by(AuditLog.created_at)
        ).all()
        return [row.action for row in rows]


def _write_contribution_audit(
    session_factory: sessionmaker[Session],
    fact_id: str,
    *,
    actor_username: str | None,
    actor_id: str | None = None,
    created_at: datetime = BASE_TIME,
    action: str = "place.fact.contribute",
) -> None:
    with session_factory() as db:
        AuditService(db).write(
            action=action,
            object_type="place_fact",
            object_id=fact_id,
            actor_id=actor_id,
            actor_username=actor_username,
            created_at=created_at,
        )
        db.commit()


def test_moderation_endpoints_require_editor_role(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    place_id = _seed_place(session_factory)
    fact_id, _ = _seed_fact(session_factory, place_id, claim="待核实线索")

    assert client.get(PENDING_URL).status_code == 401
    assert client.get(PENDING_URL, headers=_headers("user")).status_code == 403

    patch_url = f"{BASE}/{place_id}/facts/{fact_id}"
    assert client.patch(patch_url, json={"action": "approve"}).status_code == 401
    assert (
        client.patch(patch_url, headers=_headers("user"), json={"action": "approve"}).status_code
        == 403
    )

    # 管理员与编辑均可访问
    assert client.get(PENDING_URL, headers=_headers("editor")).status_code == 200
    assert client.get(PENDING_URL, headers=_headers("admin")).status_code == 200


def test_user_contribution_appears_in_pending_with_submitted_by(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    place_id = _seed_place(session_factory, name="时务学堂故址", tags=["历史", "教育"])
    contrib = client.post(
        f"{BASE}/{place_id}/contributions",
        headers=_headers("user", username="zhangsan", with_key=True),
        json={
            "claim": "光绪二十三年谭嗣同等人在三贵街设时务学堂。",
            "source": {
                "title": "湖南省情网档案",
                "url": "https://example.gov.cn/shiwu",
                "publisher": "省地方志编纂院",
            },
        },
    )
    assert contrib.status_code == 201, contrib.text
    fact_id = contrib.json()["id"]

    # 兼容历史审计动作名 place.contribution_submitted
    other_fact_id, _ = _seed_fact(session_factory, place_id, claim="旧版审计线索")
    with session_factory() as db:
        AuditService(db).write(
            action="place.contribution_submitted",
            object_type="place_fact",
            object_id=str(other_fact_id),
            actor_id=str(uuid.uuid4()),
            actor_username="lisi",
        )
        db.commit()

    resp = client.get(PENDING_URL, params={"status": "pending"}, headers=_headers("editor"))
    assert resp.status_code == 200, resp.text
    by_id = {item["fact_id"]: item for item in resp.json()["items"]}

    item = by_id[fact_id]
    assert item["place_id"] == str(place_id)
    assert item["place_name"] == "时务学堂故址"
    assert item["topic"] == "历史"
    assert item["confidence"] == "unverified"
    assert item["submitted_by"] == "zhangsan"
    assert item["source"]["title"] == "湖南省情网档案"
    assert item["source"]["url"] == "https://example.gov.cn/shiwu"
    assert item["review_note"] is None
    assert item["reject_reason"] is None
    assert item["updated_at"] is not None

    assert by_id[str(other_fact_id)]["submitted_by"] == "lisi"


def test_approve_without_source_blocks_verified_but_allows_likely(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    place_id = _seed_place(session_factory)
    fact_id, _ = _seed_fact(session_factory, place_id, claim="口述传说", source_title=None)
    patch_url = f"{BASE}/{place_id}/facts/{fact_id}"

    blocked = client.patch(
        patch_url,
        headers=_headers("editor"),
        json={"action": "approve", "target_confidence": "verified"},
    )
    assert blocked.status_code == 422, blocked.text
    assert blocked.json()["error"]["details"][0]["field"] == "source"

    # 升为 likely 不受「verified 必须带来源」约束
    likely = client.patch(
        patch_url,
        headers=_headers("editor"),
        json={
            "action": "approve",
            "target_confidence": "likely",
            "verify_note": "待补一手志书出处",
        },
    )
    assert likely.status_code == 200, likely.text
    assert likely.json()["confidence"] == "likely"
    assert likely.json()["review_note"] == "待补一手志书出处"


def test_approve_flow_moves_to_verified_and_is_idempotent(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    place_id = _seed_place(session_factory, name="贾谊故居")
    contrib = client.post(
        f"{BASE}/{place_id}/contributions",
        headers=_headers("user", username="contributor-a", with_key=True),
        json={
            "claim": "西汉贾谊任长沙王太傅期间曾居于此。",
            "source": {"title": "汉书·贾谊传", "url": "https://example.gov.cn/jiayi"},
        },
    )
    assert contrib.status_code == 201
    fact_id = contrib.json()["id"]
    patch_url = f"{BASE}/{place_id}/facts/{fact_id}"

    approved = client.patch(
        patch_url,
        headers=_headers("editor", username="reviewer-1"),
        json={
            "action": "approve",
            "target_confidence": "verified",
            "verify_note": "已核对馆方官网说明",
        },
    )
    assert approved.status_code == 200, approved.text
    body = approved.json()
    assert body["confidence"] == "verified"
    assert body["review_note"] == "已核对馆方官网说明"
    assert body["submitted_by"] == "contributor-a"

    # 重复确认相同状态不产生多余审计噪声
    repeat = client.patch(
        patch_url,
        headers=_headers("editor", username="reviewer-1"),
        json={"action": "approve", "target_confidence": "verified"},
    )
    assert repeat.status_code == 200
    assert repeat.json()["confidence"] == "verified"
    assert repeat.json()["review_note"] == "已核对馆方官网说明"
    assert _audit_actions(session_factory, fact_id).count("catalog.fact_verified") == 1

    # pending 中消失，verified 中出现，公开详情置信度同步生效
    pending = client.get(PENDING_URL, params={"status": "pending"}, headers=_headers("editor"))
    assert fact_id not in {item["fact_id"] for item in pending.json()["items"]}

    verified = client.get(PENDING_URL, params={"status": "verified"}, headers=_headers("editor"))
    matched = [item for item in verified.json()["items"] if item["fact_id"] == fact_id]
    assert len(matched) == 1
    assert matched[0]["review_note"] == "已核对馆方官网说明"
    assert matched[0]["submitted_by"] == "contributor-a"

    detail = client.get(f"{BASE}/{place_id}")
    assert detail.status_code == 200
    assert detail.json()["facts"][0]["confidence"] == "verified"


def test_reject_validation_conflict_and_audit_history(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    place_id = _seed_place(session_factory, name="太平老街")
    # 两条事实共用同一来源：驳回其中一条不得删掉共享来源
    pending_id, shared_source_id = _seed_fact(
        session_factory,
        place_id,
        claim="无依据的夸张传说。",
        confidence=FactConfidence.UNVERIFIED,
        source_title="共享参考源",
        source_url="https://example.org/shared",
    )
    verified_id, _ = _seed_fact(
        session_factory,
        place_id,
        claim="清代以来即形成商贸老街格局。",
        confidence=FactConfidence.VERIFIED,
        source_id=shared_source_id,
        source_title=None,
    )
    with session_factory() as db:
        AuditService(db).write(
            action="place.fact.contribute",
            object_type="place_fact",
            object_id=str(pending_id),
            actor_id=str(uuid.uuid4()),
            actor_username="bad-submitter",
        )
        db.commit()

    # 理由缺失或去空白后不足 5 字 -> 422
    for bad_reason in (None, "", "  太短  "):
        resp = client.patch(
            f"{BASE}/{place_id}/facts/{pending_id}",
            headers=_headers("editor"),
            json={"action": "reject", "reject_reason": bad_reason},
        )
        assert resp.status_code == 422, resp.text
        assert resp.json()["error"]["details"][0]["field"] == "reject_reason"

    # 已核实核心史实禁止直接驳回删除 -> 409
    conflict = client.patch(
        f"{BASE}/{place_id}/facts/{verified_id}",
        headers=_headers("editor"),
        json={"action": "reject", "reject_reason": "尝试误删核心史实"},
    )
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["error"]["code"] == "FACT_ALREADY_VERIFIED"

    # 正常驳回 -> 删除 pending 事实，保留共享 source，写入 rejected 审计快照
    rejected = client.patch(
        f"{BASE}/{place_id}/facts/{pending_id}",
        headers=_headers("editor", username="editor-wang"),
        json={"action": "reject", "reject_reason": "缺乏可靠档案佐证，请补充出处"},
    )
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["reject_reason"] == "缺乏可靠档案佐证，请补充出处"
    assert rejected.json()["submitted_by"] == "bad-submitter"

    with session_factory() as db:
        assert db.get(PlaceFact, pending_id) is None
        assert db.get(PlaceFact, verified_id) is not None
        assert db.get(PlaceSource, shared_source_id) is not None

    history = client.get(PENDING_URL, params={"status": "rejected"}, headers=_headers("editor"))
    assert history.status_code == 200
    items = history.json()["items"]
    assert len(items) == 1
    assert items[0]["fact_id"] == str(pending_id)
    assert items[0]["place_name"] == "太平老街"
    assert items[0]["reject_reason"] == "缺乏可靠档案佐证，请补充出处"
    assert items[0]["submitted_by"] == "bad-submitter"
    assert items[0]["source"]["title"] == "共享参考源"


def test_patch_mismatch_and_not_found(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    p1 = _seed_place(session_factory, name="地点一")
    p2 = _seed_place(session_factory, name="地点二")
    fact_id, _ = _seed_fact(session_factory, p1, claim="属于地点一")

    mismatch = client.patch(
        f"{BASE}/{p2}/facts/{fact_id}",
        headers=_headers("editor"),
        json={"action": "approve"},
    )
    assert mismatch.status_code == 404
    assert mismatch.json()["error"]["code"] == "FACT_NOT_FOUND"

    missing = client.patch(
        f"{BASE}/{p1}/facts/{uuid.uuid4()}",
        headers=_headers("editor"),
        json={"action": "approve"},
    )
    assert missing.status_code == 404


def test_search_and_cursor_pagination_without_duplicates(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    p1 = _seed_place(session_factory, name="白沙古井")
    p2 = _seed_place(session_factory, name="天心阁")
    # 故意让两条使用相同 server_default=func.now() 秒级时间戳，验证 SQLite 不重页
    ids_created = {
        str(_seed_fact(session_factory, p1, claim="白沙井线索 A")[0]),
        str(_seed_fact(session_factory, p1, claim="白沙井线索 B")[0]),
        str(_seed_fact(session_factory, p2, claim="天心阁线索 C", source_title="天心阁志")[0]),
    }

    page1 = client.get(PENDING_URL, params={"limit": 2}, headers=_headers("editor"))
    assert page1.status_code == 200
    body1 = page1.json()
    assert len(body1["items"]) == 2
    assert body1["next_cursor"]

    page2 = client.get(
        PENDING_URL,
        params={"limit": 2, "cursor": body1["next_cursor"]},
        headers=_headers("editor"),
    )
    assert page2.status_code == 200
    body2 = page2.json()
    assert len(body2["items"]) == 1
    assert body2["next_cursor"] is None

    seen_ids = [item["fact_id"] for item in body1["items"] + body2["items"]]
    assert len(seen_ids) == 3
    assert set(seen_ids) == ids_created

    # 关键词过滤
    searched = client.get(PENDING_URL, params={"q": "天心阁志"}, headers=_headers("editor"))
    assert searched.status_code == 200
    assert [item["claim"] for item in searched.json()["items"]] == ["天心阁线索 C"]

    # 坏游标 400、超限 limit 422
    bad_cursor = client.get(PENDING_URL, params={"cursor": "bad!!!"}, headers=_headers("editor"))
    assert bad_cursor.status_code == 400
    assert bad_cursor.json()["error"]["code"] == "INVALID_CURSOR"
    assert (
        client.get(PENDING_URL, params={"limit": 500}, headers=_headers("editor")).status_code
        == 422
    )

    # rejected 列表也支持关键词过滤与游标分页
    for i in range(3):
        fid, _ = _seed_fact(
            session_factory,
            p1,
            claim=f"待驳回 {i}",
            created_at=BASE_TIME + timedelta(minutes=i),
        )
        r = client.patch(
            f"{BASE}/{p1}/facts/{fid}",
            headers=_headers("editor"),
            json={"action": "reject", "reject_reason": f"来源不可靠第{i}条理由"},
        )
        assert r.status_code == 200

    rej_search = client.get(
        PENDING_URL, params={"status": "rejected", "q": "第2条"}, headers=_headers("editor")
    )
    assert rej_search.status_code == 200
    assert len(rej_search.json()["items"]) == 1
    assert "第2条" in rej_search.json()["items"][0]["reject_reason"]

    rej_p1 = client.get(
        PENDING_URL, params={"status": "rejected", "limit": 2}, headers=_headers("editor")
    )
    assert len(rej_p1.json()["items"]) == 2
    assert rej_p1.json()["next_cursor"]
    rej_p2 = client.get(
        PENDING_URL,
        params={"status": "rejected", "limit": 2, "cursor": rej_p1.json()["next_cursor"]},
        headers=_headers("editor"),
    )
    assert len(rej_p2.json()["items"]) == 1
    assert rej_p2.json()["next_cursor"] is None
    rej_ids = [i["fact_id"] for i in rej_p1.json()["items"] + rej_p2.json()["items"]]
    assert len(set(rej_ids)) == 3


def test_pending_search_matches_submitter_case_insensitively_and_partially(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    place_id = _seed_place(session_factory, name="湘江评论旧址")
    matched_id, _ = _seed_fact(session_factory, place_id, claim="线索甲", source_title="来源甲")
    other_id, _ = _seed_fact(session_factory, place_id, claim="线索乙", source_title="来源乙")
    _write_contribution_audit(session_factory, str(matched_id), actor_username="Contributor-Zhang")
    _write_contribution_audit(session_factory, str(other_id), actor_username="another-person")
    # 非法 object_id 不得在 UUID 转换时把列表查询打挂，也不得误命中。
    _write_contribution_audit(
        session_factory, "legacy-non-uuid", actor_username="Contributor-Zhang"
    )

    resp = client.get(
        PENDING_URL,
        params={"status": "pending", "q": "TRIBUTOR-ZH"},
        headers=_headers("editor"),
    )
    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]
    assert [item["fact_id"] for item in items] == [str(matched_id)]
    assert items[0]["submitted_by"] == "Contributor-Zhang"

    miss = client.get(
        PENDING_URL,
        params={"status": "pending", "q": "no-such-submitter"},
        headers=_headers("editor"),
    )
    assert miss.status_code == 200, miss.text
    assert miss.json() == {"items": [], "next_cursor": None}


def test_verified_search_uses_latest_submitter_and_actor_id_fallback(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    place_id = _seed_place(session_factory, name="天心阁")
    fact_id, _ = _seed_fact(
        session_factory,
        place_id,
        claim="已核实线索",
        confidence=FactConfidence.VERIFIED,
    )
    _write_contribution_audit(
        session_factory,
        str(fact_id),
        actor_username="old-submitter",
        created_at=BASE_TIME,
    )
    _write_contribution_audit(
        session_factory,
        str(fact_id),
        actor_username="new-submitter",
        created_at=BASE_TIME + timedelta(minutes=1),
    )

    fallback_id, _ = _seed_fact(
        session_factory,
        place_id,
        claim="缺用户名线索",
        confidence=FactConfidence.LIKELY,
    )
    actor_id = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
    _write_contribution_audit(
        session_factory,
        str(fallback_id),
        actor_username=None,
        actor_id=actor_id,
        created_at=BASE_TIME,
    )

    old = client.get(
        PENDING_URL,
        params={"status": "verified", "q": "old-submitter"},
        headers=_headers("editor"),
    )
    assert old.status_code == 200, old.text
    assert old.json()["items"] == []

    latest = client.get(
        PENDING_URL,
        params={"status": "verified", "q": "NEW-SUB"},
        headers=_headers("editor"),
    )
    assert latest.status_code == 200, latest.text
    latest_items = latest.json()["items"]
    assert [item["fact_id"] for item in latest_items] == [str(fact_id)]
    assert latest_items[0]["submitted_by"] == "new-submitter"

    fallback = client.get(
        PENDING_URL,
        params={"status": "verified", "q": "AAAA-BBBB"},
        headers=_headers("editor"),
    )
    assert fallback.status_code == 200, fallback.text
    fallback_items = fallback.json()["items"]
    assert [item["fact_id"] for item in fallback_items] == [str(fallback_id)]
    assert fallback_items[0]["submitted_by"] == actor_id


def test_submitter_search_skips_latest_empty_actor_like_list_display(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    place_id = _seed_place(session_factory, name="贾谊故居")
    fact_id, _ = _seed_fact(session_factory, place_id, claim="空提交人线索")
    _write_contribution_audit(
        session_factory,
        str(fact_id),
        actor_username="earlier-submitter",
        created_at=BASE_TIME,
    )
    _write_contribution_audit(
        session_factory,
        str(fact_id),
        actor_username=None,
        actor_id=None,
        created_at=BASE_TIME + timedelta(minutes=1),
    )

    resp = client.get(
        PENDING_URL,
        params={"status": "pending", "q": "EARLIER-SUB"},
        headers=_headers("editor"),
    )
    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]
    assert [item["fact_id"] for item in items] == [str(fact_id)]
    assert items[0]["submitted_by"] == "earlier-submitter"


def test_moderation_search_still_matches_place_claim_and_source(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    pending_place_id = _seed_place(session_factory, name="岳麓旧迹")
    pending_fact_id, _ = _seed_fact(
        session_factory,
        pending_place_id,
        claim="千年学府遗存",
        source_title="岳麓志",
    )
    verified_place_id = _seed_place(session_factory, name="天心古阁")
    verified_fact_id, _ = _seed_fact(
        session_factory,
        verified_place_id,
        claim="清代砖石城墙",
        confidence=FactConfidence.VERIFIED,
        source_title="天心阁碑记",
    )

    cases = [
        ("pending", "岳麓旧迹", str(pending_fact_id)),
        ("pending", "千年学府", str(pending_fact_id)),
        ("pending", "岳麓志", str(pending_fact_id)),
        ("verified", "天心古阁", str(verified_fact_id)),
        ("verified", "清代砖石", str(verified_fact_id)),
        ("verified", "天心阁碑记", str(verified_fact_id)),
    ]
    for status, q, expected_fact_id in cases:
        resp = client.get(
            PENDING_URL,
            params={"status": status, "q": q},
            headers=_headers("editor"),
        )
        assert resp.status_code == 200, resp.text
        assert [item["fact_id"] for item in resp.json()["items"]] == [expected_fact_id]


def test_moderation_search_escapes_like_wildcards_in_all_fields(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    place_id = _seed_place(session_factory, name="检索测试地点")
    percent_claim_id, _ = _seed_fact(session_factory, place_id, claim="折扣 100% 有效")
    percent_actor_id, _ = _seed_fact(session_factory, place_id, claim="普通线索甲")
    underscore_actor_id, _ = _seed_fact(session_factory, place_id, claim="普通线索乙")
    plain_id, _ = _seed_fact(session_factory, place_id, claim="普通线索丙")
    _write_contribution_audit(session_factory, str(percent_claim_id), actor_username="alice")
    _write_contribution_audit(
        session_factory, str(percent_actor_id), actor_username="literal%actor"
    )
    _write_contribution_audit(
        session_factory, str(underscore_actor_id), actor_username="alias_user"
    )
    _write_contribution_audit(session_factory, str(plain_id), actor_username="aliasXuser")

    def search(q: str) -> list[str]:
        resp = client.get(
            PENDING_URL,
            params={"status": "pending", "q": q},
            headers=_headers("editor"),
        )
        assert resp.status_code == 200, resp.text
        return [item["fact_id"] for item in resp.json()["items"]]

    assert search("100%") == [str(percent_claim_id)]
    assert search("literal%actor") == [str(percent_actor_id)]
    assert search("alias_user") == [str(underscore_actor_id)]
    assert set(search("%")) == {str(percent_claim_id), str(percent_actor_id)}


def test_submitted_by_search_keeps_cursor_pagination(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    place_id = _seed_place(session_factory, name="分页测试地点")
    expected_ids: set[str] = set()
    for i in range(3):
        fact_id, _ = _seed_fact(
            session_factory,
            place_id,
            claim=f"分页线索 {i}",
            created_at=BASE_TIME + timedelta(minutes=i),
        )
        _write_contribution_audit(
            session_factory,
            str(fact_id),
            actor_username="page-contributor",
            created_at=BASE_TIME + timedelta(minutes=i),
        )
        expected_ids.add(str(fact_id))
    other_id, _ = _seed_fact(
        session_factory,
        place_id,
        claim="其他线索",
        created_at=BASE_TIME + timedelta(minutes=10),
    )
    _write_contribution_audit(session_factory, str(other_id), actor_username="someone-else")

    page1 = client.get(
        PENDING_URL,
        params={"status": "pending", "q": "page-contrib", "limit": 2},
        headers=_headers("editor"),
    )
    assert page1.status_code == 200, page1.text
    body1 = page1.json()
    assert len(body1["items"]) == 2
    assert body1["next_cursor"]

    page2 = client.get(
        PENDING_URL,
        params={
            "status": "pending",
            "q": "page-contrib",
            "limit": 2,
            "cursor": body1["next_cursor"],
        },
        headers=_headers("editor"),
    )
    assert page2.status_code == 200, page2.text
    body2 = page2.json()
    assert len(body2["items"]) == 1
    assert body2["next_cursor"] is None

    seen = [item["fact_id"] for item in body1["items"] + body2["items"]]
    assert len(seen) == 3
    assert set(seen) == expected_ids


def test_rejected_search_still_matches_reject_reason(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    place_id = _seed_place(session_factory, name="驳回检索地点")
    fact_id, _ = _seed_fact(session_factory, place_id, claim="待驳回线索")
    rejected = client.patch(
        f"{BASE}/{place_id}/facts/{fact_id}",
        headers=_headers("editor"),
        json={"action": "reject", "reject_reason": "档案缺失，待补充可靠出处"},
    )
    assert rejected.status_code == 200, rejected.text

    resp = client.get(
        PENDING_URL,
        params={"status": "rejected", "q": "可靠出处"},
        headers=_headers("editor"),
    )
    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]
    assert [item["fact_id"] for item in items] == [str(fact_id)]
    assert items[0]["reject_reason"] == "档案缺失，待补充可靠出处"
