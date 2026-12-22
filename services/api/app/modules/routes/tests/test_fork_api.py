"""#212：已发布路线的 Fork 接口。

验收：作者 fork 保留原 route_id 与 base_version_id、非作者 fork 生成独立新草稿；
节点全部字段（含来源/媒体编号）原样复制；幂等、409、404、审计。
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.audit.models import AuditLog
from app.modules.moderation.tests.test_workflow_api import (
    API,
    USER_ID,
    _approve,
    _code,
    _new_key,
    _post,
    _publish_payload,
    _submit,
)
from app.modules.routes.models import (
    DraftState,
    Route,
    RouteDraft,
    RouteStatus,
    RouteVersion,
)
from app.modules.routes.service import RoutesService
from app.modules.routes.tests.test_node_media import _add_asset

FORK_API = "/api/v1/routes"


@dataclass
class SeededRoute:
    route_id: uuid.UUID
    draft: RouteDraft
    version: RouteVersion
    places: list[uuid.UUID]
    media_id: uuid.UUID
    source_id: uuid.UUID
    title: str
    summary: str
    tags: list[str]
    audience: list[str]
    duration: int
    channel: str


def _seed_published_route(
    session: Session,
    *,
    owner_id: str = USER_ID,
    title: str = "岳麓山到橘子洲",
    channel: str = "official",
    cover_asset_id: uuid.UUID | None = None,
) -> SeededRoute:
    owner = uuid.UUID(owner_id)
    summary = "从东方红广场上山，下山后坐地铁去橘子洲"
    tags = ["历史", "自然"]
    audience = ["family", "student"]
    duration = 240
    draft = RouteDraft(
        owner_id=owner,
        title=title,
        summary=summary,
        cover_asset_id=cover_asset_id,
        channel=channel,
        theme_tags=tags,
        duration_minutes=duration,
        audience=audience,
        state=DraftState.EDITING,
        lock_version=1,
    )
    session.add(draft)
    session.flush()

    places = [uuid.uuid4(), uuid.uuid4()]
    media_id = uuid.uuid4()
    source_id = uuid.uuid4()
    nodes = [
        {
            "position": 1,
            "place_id": str(places[0]),
            "stay_minutes": 90,
            "transport": "walk",
            "note": "书院需提前预约",
            "price_min": 2000,
            "price_max": 3000,
            "media_asset_ids": [str(media_id)],
            "source_ids": [str(source_id)],
        },
        {
            "position": 2,
            "place_id": str(places[1]),
            "stay_minutes": 45,
            "transport": "metro",
            "note": None,
            "price_min": None,
            "price_max": None,
            "media_asset_ids": [],
            "source_ids": [],
        },
    ]
    snapshot = {
        "channel": channel,
        "title": title,
        "summary": summary,
        "cover_asset_id": str(cover_asset_id) if cover_asset_id is not None else None,
        "theme_tags": tags,
        "audience": audience,
        "duration_minutes": duration,
        "nodes": nodes,
    }
    canonical = json.dumps(snapshot, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    version = RouteVersion(
        draft_id=draft.id,
        version_no=1,
        snapshot=snapshot,
        content_hash=hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        created_by=owner,
    )
    session.add(version)
    session.flush()

    route_id = uuid.uuid4()
    RoutesService(session).sync_published_route(route_id=route_id, version=version, draft=draft)
    session.flush()
    return SeededRoute(
        route_id=route_id,
        draft=draft,
        version=version,
        places=places,
        media_id=media_id,
        source_id=source_id,
        title=title,
        summary=summary,
        tags=tags,
        audience=audience,
        duration=duration,
        channel=channel,
    )


def _fork(
    client: TestClient,
    headers: dict[str, str],
    route_id: uuid.UUID,
    *,
    key: str | None = None,
):
    return client.post(
        f"{FORK_API}/{route_id}/fork",
        headers={**headers, "Idempotency-Key": key or _new_key()},
    )


def test_author_fork_copies_snapshot_and_keeps_route_identity(
    client: TestClient,
    db_session: Session,
    user_headers: dict[str, str],
) -> None:
    seeded = _seed_published_route(db_session)

    response = _fork(client, user_headers, seeded.route_id)

    assert response.status_code == 201, response.text
    body = response.json()
    new_id = uuid.UUID(body["id"])
    assert new_id != seeded.draft.id
    assert body["route_id"] == str(seeded.route_id)
    assert body["base_version_id"] == str(seeded.version.id)
    assert body["state"] == "EDITING"
    assert body["lock_version"] == 1
    assert body["title"] == seeded.title
    assert body["summary"] == seeded.summary
    assert body["theme_tags"] == seeded.tags
    assert body["audience"] == seeded.audience
    assert body["duration_minutes"] == seeded.duration

    detail = client.get(f"{API}/route-drafts/{new_id}", headers=user_headers)
    assert detail.status_code == 200, detail.text
    nodes = detail.json()["nodes"]
    assert len(nodes) == 2
    first, second = nodes
    assert first["position"] == 1
    assert first["place"] is None
    assert first["place_missing"] is True
    assert first["stay_minutes"] == 90
    assert first["transport"] == "walk"
    assert first["note"] == "书院需提前预约"
    assert first["price_min"] == 2000
    assert first["price_max"] == 3000
    assert first["media_asset_ids"] == [str(seeded.media_id)]
    assert first["source_ids"] == [str(seeded.source_id)]
    assert second["position"] == 2
    assert second["stay_minutes"] == 45
    assert second["transport"] == "metro"
    assert second["note"] is None
    assert second["price_min"] is None
    assert second["media_asset_ids"] == []
    assert second["source_ids"] == []

    db_session.expire_all()
    copy = db_session.get(RouteDraft, new_id)
    assert copy is not None
    assert copy.owner_id == uuid.UUID(USER_ID)
    assert copy.channel == "official"
    assert copy.route_id == seeded.route_id
    assert copy.base_version_id == seeded.version.id

    route = db_session.get(Route, seeded.route_id)
    assert route is not None
    assert route.status is RouteStatus.PUBLISHED
    assert route.current_version_id == seeded.version.id
    assert db_session.query(Route).count() == 1
    assert db_session.query(RouteVersion).count() == 1

    audits = db_session.scalars(select(AuditLog).where(AuditLog.action == "route.fork")).all()
    assert len(audits) == 1
    audit = audits[0]
    assert audit.object_type == "route_draft"
    assert audit.object_id == str(new_id)
    assert audit.actor_id == USER_ID
    assert audit.actor_username == "xiaoming"
    assert audit.after_hash == seeded.version.content_hash
    assert audit.request_id


def test_non_author_fork_creates_independent_draft_and_new_route_on_publish(
    client: TestClient,
    db_session: Session,
    user_headers: dict[str, str],
    admin_headers: dict[str, str],
    editor_headers: dict[str, str],
) -> None:
    seeded = _seed_published_route(db_session, channel="official")

    response = _fork(client, admin_headers, seeded.route_id)
    assert response.status_code == 201, response.text
    body = response.json()
    new_id = uuid.UUID(body["id"])
    assert body["route_id"] is None
    assert body["base_version_id"] == str(seeded.version.id)

    db_session.expire_all()
    copy = db_session.get(RouteDraft, new_id)
    assert copy is not None
    assert copy.owner_id == uuid.UUID("11111111-1111-1111-1111-111111111111")
    assert copy.channel == "user"

    patched = client.patch(
        f"{API}/route-drafts/{new_id}",
        headers={**admin_headers, "If-Match": "1", "Idempotency-Key": _new_key()},
        json={"title": "我的独立新路线"},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["title"] == "我的独立新路线"

    db_session.expire_all()
    original = db_session.get(Route, seeded.route_id)
    assert original is not None
    assert original.title == seeded.title

    submission = _submit(client, admin_headers, str(new_id))
    approved, _task = _approve(client, editor_headers, submission["id"])
    published = _post(
        client,
        f"{API}/submissions/{submission['id']}/publish",
        editor_headers,
        json=_publish_payload(approved),
    )
    assert published.status_code == 201, published.text
    publication = published.json()
    new_route_id = uuid.UUID(publication["route_id"])
    assert new_route_id != seeded.route_id

    db_session.expire_all()
    assert db_session.get(Route, new_route_id) is not None
    original = db_session.get(Route, seeded.route_id)
    assert original is not None
    assert original.current_version_id == seeded.version.id
    assert original.status is RouteStatus.PUBLISHED
    assert db_session.query(Route).count() == 2


def test_fork_idempotency_replays_and_conflicts_on_different_route(
    client: TestClient,
    db_session: Session,
    user_headers: dict[str, str],
) -> None:
    first = _seed_published_route(db_session, title="第一条")
    second = _seed_published_route(db_session, title="第二条")
    key = _new_key()

    created = _fork(client, user_headers, first.route_id, key=key)
    replay = _fork(client, user_headers, first.route_id, key=key)

    assert created.status_code == 201, created.text
    assert replay.status_code == 201, replay.text
    assert replay.json()["id"] == created.json()["id"]
    db_session.expire_all()
    assert db_session.query(RouteDraft).count() == 3  # 两条种子草稿 + 一份 fork
    audits = db_session.scalars(select(AuditLog).where(AuditLog.action == "route.fork")).all()
    assert len(audits) == 1

    conflict = _fork(client, user_headers, second.route_id, key=key)
    assert conflict.status_code == 409, conflict.text
    assert _code(conflict) == "IDEMPOTENCY_KEY_REUSED"
    assert conflict.json()["error"]["details"][0]["field"] == "Idempotency-Key"
    db_session.expire_all()
    assert db_session.query(RouteDraft).count() == 3


def test_fork_missing_unpublished_and_auth_errors(
    client: TestClient,
    db_session: Session,
    user_headers: dict[str, str],
) -> None:
    missing = _fork(client, user_headers, uuid.uuid4())
    assert missing.status_code == 404, missing.text
    assert _code(missing) == "ROUTE_NOT_FOUND"

    seeded = _seed_published_route(db_session)
    RoutesService(db_session).mark_route_unpublished(route_id=seeded.route_id)
    db_session.flush()
    unpublished = _fork(client, user_headers, seeded.route_id)
    assert unpublished.status_code == 404, unpublished.text
    assert _code(unpublished) == "ROUTE_NOT_FOUND"

    anon = client.post(
        f"{FORK_API}/{seeded.route_id}/fork",
        headers={"Idempotency-Key": _new_key()},
    )
    assert anon.status_code == 401

    no_key = client.post(f"{FORK_API}/{seeded.route_id}/fork", headers=user_headers)
    assert no_key.status_code == 422
    assert no_key.json()["error"]["details"][0]["field"] == "Idempotency-Key"


def test_author_fork_can_be_republished_as_next_version(
    client: TestClient,
    db_session: Session,
    user_headers: dict[str, str],
    editor_headers: dict[str, str],
) -> None:
    seeded = _seed_published_route(db_session)
    created = _fork(client, user_headers, seeded.route_id)
    assert created.status_code == 201, created.text
    new_id = uuid.UUID(created.json()["id"])

    patched = client.patch(
        f"{API}/route-drafts/{new_id}",
        headers={**user_headers, "If-Match": "1", "Idempotency-Key": _new_key()},
        json={"title": "岳麓山新版本"},
    )
    assert patched.status_code == 200, patched.text

    submission = _submit(client, user_headers, str(new_id))
    approved, _task = _approve(client, editor_headers, submission["id"])
    published = _post(
        client,
        f"{API}/submissions/{submission['id']}/publish",
        editor_headers,
        json=_publish_payload(approved),
    )
    assert published.status_code == 201, published.text
    publication = published.json()
    assert publication["route_id"] == str(seeded.route_id)
    new_version_id = uuid.UUID(publication["version_id"])
    assert new_version_id != seeded.version.id

    db_session.expire_all()
    route = db_session.get(Route, seeded.route_id)
    assert route is not None
    assert route.title == "岳麓山新版本"
    assert route.current_version_id == new_version_id
    assert db_session.query(Route).count() == 1
    product = db_session.get(RouteVersion, new_version_id)
    assert product is not None
    # 版本号按草稿递增，fork 出来的是新草稿，因此它的第一版仍是 version_no=1。
    assert product.version_no == 1
    assert product.draft_id == new_id
    old = db_session.get(RouteVersion, seeded.version.id)
    assert old is not None
    assert old.snapshot["title"] == seeded.title


def test_author_fork_keeps_cover_and_non_author_clears_it(
    client: TestClient,
    db_session: Session,
    user_headers: dict[str, str],
    admin_headers: dict[str, str],
) -> None:
    """作者拿回自己的封面；非作者不能顺带复制别人的封面资产引用。"""
    cover_id = _add_asset(db_session)
    seeded = _seed_published_route(db_session, cover_asset_id=cover_id)

    author = _fork(client, user_headers, seeded.route_id)
    assert author.status_code == 201, author.text
    author_body = author.json()
    assert author_body["cover_asset_id"] == str(cover_id)
    assert author_body["cover_url"] == f"/api/v1/media/{cover_id}/file"
    author_copy = db_session.get(RouteDraft, uuid.UUID(author_body["id"]))
    assert author_copy is not None
    assert author_copy.cover_asset_id == cover_id

    other = _fork(client, admin_headers, seeded.route_id)
    assert other.status_code == 201, other.text
    other_body = other.json()
    assert other_body["cover_asset_id"] is None
    assert other_body["cover_url"] is None
    other_copy = db_session.get(RouteDraft, uuid.UUID(other_body["id"]))
    assert other_copy is not None
    assert other_copy.cover_asset_id is None
