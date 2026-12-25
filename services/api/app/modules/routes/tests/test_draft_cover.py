"""#208：路线草稿封面引用的校验、快照、发布同步与幂等。

封面必须是本人名下、扫描通过的 CLEAN 媒体；换封面要进 content_hash；
发布时同步到 routes 主表；历史快照没有 cover 键时回退草稿当前列。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.errors import ValidationFailed
from app.modules.media.models import MediaAsset, MediaZone, ScanState
from app.modules.routes.models import DraftState, RouteDraft, RouteVersion
from app.modules.routes.service import RoutesService

API = "/api/v1/route-drafts"
USER_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")
ADMIN_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")


def _key() -> str:
    return str(uuid.uuid4())


def _add_asset(
    db: Session,
    *,
    owner_id: uuid.UUID = USER_ID,
    zone: MediaZone = MediaZone.CLEAN,
    scan_state: ScanState = ScanState.CLEAN,
    deleted: bool = False,
) -> uuid.UUID:
    asset = MediaAsset(
        owner_id=owner_id,
        object_key=f"clean/{uuid.uuid4()}",
        filename="cover.jpg",
        mime="image/jpeg",
        size=1024,
        zone=zone,
        scan_state=scan_state,
        upload_expires_at=datetime.now(UTC) + timedelta(minutes=10),
        deleted_at=datetime.now(UTC) if deleted else None,
    )
    db.add(asset)
    db.flush()
    return asset.id


def _create(
    client: TestClient,
    headers: dict[str, str],
    *,
    key: str | None = None,
    **fields: object,
) -> object:
    return client.post(
        API,
        json={"title": "有封面的路线", **fields},
        headers={**headers, "Idempotency-Key": key or _key()},
    )


def _patch(
    client: TestClient,
    headers: dict[str, str],
    draft_id: str,
    *,
    if_match: int,
    key: str | None = None,
    **fields: object,
) -> object:
    return client.patch(
        f"{API}/{draft_id}",
        json=fields,
        headers={**headers, "If-Match": str(if_match), "Idempotency-Key": key or _key()},
    )


def test_create_list_and_detail_expose_cover_url(
    client: TestClient, db_session: Session, user_headers: dict[str, str]
) -> None:
    asset_id = _add_asset(db_session)

    response = _create(client, user_headers, cover_asset_id=str(asset_id))

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["cover_asset_id"] == str(asset_id)
    assert body["cover_url"] == f"/api/v1/media/{asset_id}/file"
    draft_id = body["id"]

    listing = client.get(API, headers=user_headers)
    assert listing.status_code == 200, listing.text
    item = listing.json()["items"][0]
    assert item["id"] == draft_id
    assert item["cover_asset_id"] == str(asset_id)
    assert item["cover_url"] == f"/api/v1/media/{asset_id}/file"

    detail = client.get(f"{API}/{draft_id}", headers=user_headers)
    assert detail.status_code == 200, detail.text
    assert detail.json()["cover_asset_id"] == str(asset_id)
    assert detail.json()["cover_url"] == f"/api/v1/media/{asset_id}/file"

    row = db_session.get(RouteDraft, uuid.UUID(draft_id))
    assert row is not None
    assert row.cover_asset_id == asset_id


def test_create_without_cover_returns_null_cover_fields(
    client: TestClient, user_headers: dict[str, str]
) -> None:
    response = _create(client, user_headers)

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["cover_asset_id"] is None
    assert body["cover_url"] is None


def test_create_rejects_unknown_non_clean_deleted_and_foreign_cover(
    client: TestClient, db_session: Session, user_headers: dict[str, str]
) -> None:
    bad_ids = [
        uuid.uuid4(),
        _add_asset(db_session, zone=MediaZone.QUARANTINE, scan_state=ScanState.SCANNING),
        _add_asset(db_session, deleted=True),
        _add_asset(db_session, owner_id=ADMIN_ID),
    ]
    for bad_id in bad_ids:
        response = _create(client, user_headers, cover_asset_id=str(bad_id))
        assert response.status_code == 422, response.text
        error = response.json()["error"]
        assert error["code"] == "VALIDATION_FAILED"
        assert error["details"] == [
            {"field": "cover_asset_id", "reason": "媒体不存在、尚未通过扫描，或无权引用"}
        ]


def test_patch_sets_keeps_and_clears_cover_and_rejects_invalid(
    client: TestClient, db_session: Session, user_headers: dict[str, str]
) -> None:
    asset_id = _add_asset(db_session)
    other_id = _add_asset(db_session, owner_id=ADMIN_ID)
    created = _create(client, user_headers)
    assert created.status_code == 201, created.text
    draft = created.json()
    draft_id = draft["id"]

    with_cover = _patch(
        client,
        user_headers,
        draft_id,
        if_match=draft["lock_version"],
        cover_asset_id=str(asset_id),
    )
    assert with_cover.status_code == 200, with_cover.text
    body = with_cover.json()
    assert body["cover_asset_id"] == str(asset_id)
    assert body["cover_url"] == f"/api/v1/media/{asset_id}/file"

    renamed = _patch(
        client,
        user_headers,
        draft_id,
        if_match=body["lock_version"],
        title="只改标题",
    )
    assert renamed.status_code == 200, renamed.text
    body = renamed.json()
    assert body["title"] == "只改标题"
    assert body["cover_asset_id"] == str(asset_id)
    assert body["cover_url"] == f"/api/v1/media/{asset_id}/file"

    rejected = _patch(
        client,
        user_headers,
        draft_id,
        if_match=body["lock_version"],
        cover_asset_id=str(other_id),
    )
    assert rejected.status_code == 422, rejected.text
    assert rejected.json()["error"]["details"][0]["field"] == "cover_asset_id"

    cleared = _patch(
        client,
        user_headers,
        draft_id,
        if_match=body["lock_version"],
        cover_asset_id=None,
    )
    assert cleared.status_code == 200, cleared.text
    body = cleared.json()
    assert body["cover_asset_id"] is None
    assert body["cover_url"] is None
    db_session.expire_all()
    row = db_session.get(RouteDraft, uuid.UUID(draft_id))
    assert row is not None
    assert row.cover_asset_id is None


def test_patch_rejects_unknown_cover_without_changing_draft(
    client: TestClient, db_session: Session, user_headers: dict[str, str]
) -> None:
    created = _create(client, user_headers)
    assert created.status_code == 201, created.text
    draft = created.json()

    response = _patch(
        client,
        user_headers,
        draft["id"],
        if_match=draft["lock_version"],
        cover_asset_id=str(uuid.uuid4()),
    )

    assert response.status_code == 422, response.text
    db_session.expire_all()
    row = db_session.get(RouteDraft, uuid.UUID(draft["id"]))
    assert row is not None
    assert row.cover_asset_id is None
    assert row.lock_version == draft["lock_version"]


def test_create_idempotency_replay_returns_same_cover_url(
    client: TestClient, db_session: Session, user_headers: dict[str, str]
) -> None:
    asset_id = _add_asset(db_session)
    key = _key()

    first = _create(client, user_headers, key=key, cover_asset_id=str(asset_id))
    replay = _create(client, user_headers, key=key, cover_asset_id=str(asset_id))

    assert first.status_code == 201, first.text
    assert replay.status_code == 201, replay.text
    assert replay.json()["id"] == first.json()["id"]
    assert replay.json()["cover_asset_id"] == str(asset_id)
    assert replay.json()["cover_url"] == f"/api/v1/media/{asset_id}/file"


def test_snapshot_hash_changes_with_cover_and_sync_writes_route(
    db_session: Session,
) -> None:
    first_asset = _add_asset(db_session)
    second_asset = _add_asset(db_session)
    draft = RouteDraft(
        owner_id=USER_ID,
        title="封面路线",
        cover_asset_id=first_asset,
        state=DraftState.EDITING,
        lock_version=1,
    )
    db_session.add(draft)
    db_session.flush()
    service = RoutesService(db_session)

    first_version = service.freeze_version(draft_id=draft.id, actor_id=USER_ID)
    assert first_version.snapshot["cover_asset_id"] == str(first_asset)
    route_id = uuid.uuid4()
    route = service.sync_published_route(route_id=route_id, version=first_version, draft=draft)
    assert route.cover_asset_id == first_asset

    draft.cover_asset_id = second_asset
    db_session.flush()
    second_version = service.freeze_version(draft_id=draft.id, actor_id=USER_ID)
    assert second_version.snapshot["cover_asset_id"] == str(second_asset)
    assert second_version.content_hash != first_version.content_hash
    route = service.sync_published_route(route_id=route_id, version=second_version, draft=draft)
    assert route.cover_asset_id == second_asset

    draft.cover_asset_id = None
    db_session.flush()
    third_version = service.freeze_version(draft_id=draft.id, actor_id=USER_ID)
    assert third_version.snapshot["cover_asset_id"] is None
    assert third_version.content_hash != second_version.content_hash
    route = service.sync_published_route(route_id=route_id, version=third_version, draft=draft)
    assert route.cover_asset_id is None


def test_legacy_snapshot_without_cover_key_falls_back_to_draft(
    db_session: Session,
) -> None:
    asset_id = _add_asset(db_session)
    draft = RouteDraft(owner_id=USER_ID, title="历史路线", cover_asset_id=asset_id, lock_version=1)
    db_session.add(draft)
    db_session.flush()
    version = RouteVersion(
        draft_id=draft.id,
        version_no=1,
        snapshot={
            "channel": "user",
            "title": "历史路线",
            "summary": None,
            "theme_tags": [],
            "duration_minutes": 120,
            "nodes": [],
        },
        content_hash="a" * 64,
        created_by=USER_ID,
    )
    db_session.add(version)
    db_session.flush()

    route = RoutesService(db_session).sync_published_route(
        route_id=uuid.uuid4(), version=version, draft=draft
    )

    assert route.cover_asset_id == asset_id


@pytest.mark.parametrize("cover_value", ["", "not-a-uuid"])
def test_create_with_malformed_cover_is_422(
    client: TestClient, user_headers: dict[str, str], cover_value: str
) -> None:
    response = _create(client, user_headers, cover_asset_id=cover_value)

    assert response.status_code == 422, response.text


def test_freeze_rejects_unusable_or_foreign_cover(db_session: Session) -> None:
    """冻结是内容闸门：失效/隔离/他人封面不能写进不可变版本。"""
    bad_ids = [
        uuid.uuid4(),
        _add_asset(db_session, zone=MediaZone.QUARANTINE, scan_state=ScanState.SCANNING),
        _add_asset(db_session, owner_id=ADMIN_ID),
    ]
    for bad_id in bad_ids:
        draft = RouteDraft(
            owner_id=USER_ID,
            title="封面失效的草稿",
            cover_asset_id=bad_id,
            state=DraftState.EDITING,
            lock_version=1,
        )
        db_session.add(draft)
        db_session.flush()

        with pytest.raises(ValidationFailed) as raised:
            RoutesService(db_session).freeze_version(draft_id=draft.id, actor_id=USER_ID)

        assert raised.value.code == "VALIDATION_FAILED"
        assert raised.value.details == [
            {"field": "cover_asset_id", "reason": "媒体不存在、尚未通过扫描，或无权引用"}
        ]
        assert db_session.query(RouteVersion).filter_by(draft_id=draft.id).count() == 0
