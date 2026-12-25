"""V11-B06：媒体全链路集成测试（上传 → 扫描 → 引用 → 审发 → 公开读图）。

不连外部服务：内存 SQLite + 临时目录对象存储，走真实接口和真实 worker 一轮扫描。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.core.deps import create_access_token
from app.modules.catalog.models import Place, PlaceStatus
from app.modules.media import worker as media_worker
from app.modules.media.adapters.objects import LocalObjectStore
from app.modules.media.adapters.storage import LocalStorageSigner
from app.modules.media.models import MediaAsset, MediaZone, ScanState
from app.modules.routes.models import DraftState, RouteDraft

BASE = "/api/v1/media"
ROUTES = "/api/v1/routes"
DRAFTS = "/api/v1/route-drafts"
USER_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")
EDITOR_ID = uuid.UUID("33333333-3333-3333-3333-333333333333")
OTHER_ID = uuid.UUID("44444444-4444-4444-4444-444444444444")
TINY_JPEG_PREFIX = b"\xff\xd8\xff\xe0"


def _headers(user_id: uuid.UUID, role: str = "user") -> dict[str, str]:
    token = create_access_token(user_id=str(user_id), username=f"e2e-{role}", role=role)
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def store(tmp_path, monkeypatch: pytest.MonkeyPatch) -> LocalObjectStore:
    root = tmp_path / "media"
    monkeypatch.setattr(settings, "storage_backend", "local")
    monkeypatch.setattr(settings, "media_storage_root", str(root))
    return LocalObjectStore(root)


@pytest.fixture()
def scan_worker(monkeypatch: pytest.MonkeyPatch, session_factory: sessionmaker[Session]):
    monkeypatch.setattr(media_worker, "SessionLocal", session_factory)
    return media_worker


def _jpeg_bytes() -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (8, 8), (120, 150, 180)).save(buffer, format="JPEG")
    return buffer.getvalue()


def _files(store: LocalObjectStore) -> list:
    return [path for path in store.root.rglob("*") if path.is_file()]


def _intent(
    client: TestClient,
    *,
    user_id: uuid.UUID = USER_ID,
    size: int,
    filename: str = "cover.jpg",
    mime: str = "image/jpeg",
) -> dict:
    response = client.post(
        f"{BASE}/intent",
        headers={**_headers(user_id), "Idempotency-Key": str(uuid.uuid4())},
        json={"filename": filename, "mime": mime, "size": size},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _upload(
    client: TestClient,
    fields: dict[str, str],
    raw: bytes,
    *,
    filename: str = "cover.jpg",
) -> object:
    return client.post(
        f"{BASE}/upload",
        data=dict(fields),
        files={"file": (filename, raw, fields.get("Content-Type", "image/jpeg"))},
    )


def _new_key() -> str:
    return str(uuid.uuid4())


def _complete(client: TestClient, media_id: str) -> object:
    return client.post(
        f"{BASE}/{media_id}/complete",
        headers={**_headers(USER_ID), "Idempotency-Key": _new_key()},
    )


def _submit(client: TestClient, headers: dict[str, str], draft_id: str) -> dict:
    response = client.post(
        f"/api/v1/route-drafts/{draft_id}/submit",
        headers={**headers, "Idempotency-Key": _new_key()},
        json={"note": "请审核"},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _approve(client: TestClient, headers: dict[str, str], submission_id: str) -> tuple[dict, dict]:
    tasks = client.get("/api/v1/review/tasks", headers=headers, params={"limit": 50})
    assert tasks.status_code == 200, tasks.text
    task = next(row for row in tasks.json()["items"] if row["submission_id"] == submission_id)
    claimed = client.post(
        f"/api/v1/review/tasks/{task['id']}/claim",
        headers={**headers, "Idempotency-Key": _new_key()},
    )
    assert claimed.status_code == 200, claimed.text
    decided = client.post(
        f"/api/v1/review/tasks/{task['id']}/decision",
        headers={**headers, "Idempotency-Key": _new_key()},
        json={"action": "approve"},
    )
    assert decided.status_code == 200, decided.text
    detail = client.get(f"/api/v1/submissions/{submission_id}", headers=headers)
    assert detail.status_code == 200, detail.text
    assert detail.json()["state"] == "APPROVED"
    return detail.json(), decided.json()


def _publish_payload(submission: dict) -> dict[str, str]:
    return {
        "version_id": submission["version_id"],
        "content_hash": submission["content_hash"],
    }


def _create_draft(client: TestClient, headers: dict[str, str]) -> dict:
    response = client.post(
        DRAFTS,
        headers={**headers, "Idempotency-Key": _new_key()},
        json={"title": "媒体全链路路线"},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _patch_cover(
    client: TestClient, headers: dict[str, str], draft_id: str, *, lock: int, cover_id: str
):
    return client.patch(
        f"{DRAFTS}/{draft_id}",
        headers={**headers, "If-Match": str(lock), "Idempotency-Key": _new_key()},
        json={"cover_asset_id": cover_id},
    )


def _put_nodes(
    client: TestClient,
    headers: dict[str, str],
    draft_id: str,
    *,
    lock: int,
    nodes: list[dict],
):
    return client.put(
        f"{DRAFTS}/{draft_id}/nodes",
        headers={**headers, "If-Match": str(lock), "Idempotency-Key": _new_key()},
        json={"nodes": nodes},
    )


def _add_place(session_factory: sessionmaker[Session]) -> uuid.UUID:
    place = Place(
        name="岳麓书院",
        district="岳麓区",
        culture_tags=["历史"],
        status=PlaceStatus.VERIFIED,
        lat=Decimal("28.186700"),
        lon=Decimal("112.951000"),
    )
    with session_factory() as session:
        session.add(place)
        session.commit()
        return place.id


def _stage_clean_asset(session_factory: sessionmaker[Session], *, owner_id: uuid.UUID) -> uuid.UUID:
    asset_id = uuid.uuid4()
    asset = MediaAsset(
        id=asset_id,
        owner_id=owner_id,
        object_key=f"clean/{owner_id}/{asset_id}/photo.jpg",
        filename="photo.jpg",
        mime="image/jpeg",
        size=1024,
        zone=MediaZone.CLEAN,
        scan_state=ScanState.CLEAN,
        upload_expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    with session_factory() as session:
        session.add(asset)
        session.commit()
    return asset_id


def _publish_photo_route(
    client: TestClient,
    session_factory: sessionmaker[Session],
    store: LocalObjectStore,
    scan_worker,
    *,
    user_headers: dict[str, str],
    editor_headers: dict[str, str],
) -> dict:
    raw = _jpeg_bytes()
    ticket = _intent(client, size=len(raw))
    asset_id = ticket["asset_id"]
    uploaded = _upload(client, ticket["fields"], raw)
    assert uploaded.status_code == 204, uploaded.text
    assert _complete(client, asset_id).status_code == 202
    assert scan_worker.run_once(store=store) == {
        "scanned": 1,
        "clean": 1,
        "rejected": 0,
        "skipped": 0,
    }

    place_id = _add_place(session_factory)
    draft = _create_draft(client, user_headers)
    draft_id = draft["id"]
    patched = _patch_cover(
        client, user_headers, draft_id, lock=draft["lock_version"], cover_id=asset_id
    )
    assert patched.status_code == 200, patched.text
    lock = patched.json()["lock_version"]
    nodes = _put_nodes(
        client,
        user_headers,
        draft_id,
        lock=lock,
        nodes=[
            {
                "place_id": str(place_id),
                "stay_minutes": 60,
                "transport": "walk",
                "media_asset_ids": [asset_id],
            }
        ],
    )
    assert nodes.status_code == 200, nodes.text

    submission = _submit(client, user_headers, draft_id)
    approved, _task = _approve(client, editor_headers, submission["id"])
    published = client.post(
        f"/api/v1/submissions/{submission['id']}/publish",
        headers={**editor_headers, "Idempotency-Key": _new_key()},
        json=_publish_payload(approved),
    )
    assert published.status_code == 201, published.text
    return {
        "asset_id": asset_id,
        "draft_id": draft_id,
        "place_id": place_id,
        "route_id": published.json()["route_id"],
    }


def test_upload_scan_publish_exposes_cover_and_public_files(
    client: TestClient,
    session_factory: sessionmaker[Session],
    store: LocalObjectStore,
    scan_worker,
) -> None:
    user_headers = _headers(USER_ID)
    editor_headers = _headers(EDITOR_ID, "editor")
    seeded = _publish_photo_route(
        client,
        session_factory,
        store,
        scan_worker,
        user_headers=user_headers,
        editor_headers=editor_headers,
    )
    asset_id = seeded["asset_id"]
    route_id = seeded["route_id"]

    media = client.get(f"{BASE}/{asset_id}", headers=user_headers)
    assert media.status_code == 200, media.text
    body = media.json()
    assert body["zone"] == "clean"
    assert body["scan_state"] == "clean"
    assert body["url"] == f"/api/v1/media/{asset_id}/file"

    original = client.get(f"{BASE}/{asset_id}/file")
    assert original.status_code == 200
    assert original.headers["content-type"] == "image/jpeg"
    assert original.headers["cache-control"] == "public, max-age=31536000, immutable"
    thumb = client.get(f"{BASE}/{asset_id}/file", params={"variant": "thumb"})
    assert thumb.status_code == 200
    assert thumb.headers["content-type"] == "image/webp"

    draft = client.get(f"{DRAFTS}/{seeded['draft_id']}", headers=user_headers)
    assert draft.json()["cover_asset_id"] == asset_id
    assert draft.json()["cover_url"] == f"/api/v1/media/{asset_id}/file"
    assert draft.json()["nodes"][0]["media_asset_ids"] == [asset_id]

    listing = client.get(ROUTES, params={"limit": 50})
    assert listing.status_code == 200, listing.text
    item = next(row for row in listing.json()["items"] if row["id"] == route_id)
    assert item["cover_url"] == f"/api/v1/media/{asset_id}/file"
    detail = client.get(f"{ROUTES}/{route_id}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["cover_url"] == f"/api/v1/media/{asset_id}/file"
    assert client.get(f"{BASE}/{asset_id}/file").status_code == 200


def test_forged_image_is_rejected_and_quarantine_cleaned(
    client: TestClient,
    store: LocalObjectStore,
    scan_worker,
    user_headers: dict[str, str],
) -> None:
    raw = TINY_JPEG_PREFIX + b"\x00" * 64
    ticket = _intent(client, size=len(raw))
    asset_id = ticket["asset_id"]
    assert _upload(client, ticket["fields"], raw).status_code == 204
    assert _complete(client, asset_id).status_code == 202

    assert scan_worker.run_once(store=store) == {
        "scanned": 1,
        "clean": 0,
        "rejected": 1,
        "skipped": 0,
    }

    media = client.get(f"{BASE}/{asset_id}", headers=user_headers)
    assert media.status_code == 200
    assert media.json()["scan_state"] == "rejected"
    assert _files(store) == []
    assert client.get(f"{BASE}/{asset_id}/file").status_code == 404


def test_upload_rejects_oversize_tampered_expired_and_duplicate(
    client: TestClient,
    session_factory: sessionmaker[Session],
    store: LocalObjectStore,
    user_headers: dict[str, str],
) -> None:
    oversize_ticket = _intent(client, size=1024)
    oversize = _upload(client, oversize_ticket["fields"], b"x" * 2048)
    assert oversize.status_code == 413
    assert oversize.json()["error"]["code"] == "MEDIA_TOO_LARGE"
    assert _files(store) == []

    raw = _jpeg_bytes()
    tampered_ticket = _intent(client, size=len(raw))
    tampered_fields = dict(tampered_ticket["fields"])
    last = tampered_fields["signature"][-1]
    tampered_fields["signature"] = tampered_fields["signature"][:-1] + ("0" if last != "0" else "1")
    tampered = _upload(client, tampered_fields, raw)
    assert tampered.status_code == 403
    assert tampered.json()["error"]["code"] == "MEDIA_INVALID_SIGNATURE"
    assert _files(store) == []

    expired_ticket = _intent(client, size=len(raw))
    with session_factory() as session:
        asset = session.get(MediaAsset, uuid.UUID(expired_ticket["asset_id"]))
        assert asset is not None
        past = datetime.now(UTC) - timedelta(seconds=1)
        expired_fields = (
            LocalStorageSigner()
            .presign_upload(
                object_key=asset.object_key,
                mime=asset.mime,
                size=asset.size,
                expires_at=past,
            )
            .fields
        )
    expired = _upload(client, expired_fields, raw)
    assert expired.status_code == 403
    assert expired.json()["error"]["code"] == "MEDIA_UPLOAD_EXPIRED"
    assert _files(store) == []

    duplicate_ticket = _intent(client, size=len(raw))
    assert _upload(client, duplicate_ticket["fields"], raw).status_code == 204
    duplicate = _upload(client, duplicate_ticket["fields"], raw)
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "MEDIA_ALREADY_UPLOADED"
    assert len(_files(store)) == 1


def test_draft_rejects_bad_media_references_and_delete_guards(
    client: TestClient,
    session_factory: sessionmaker[Session],
    user_headers: dict[str, str],
) -> None:
    foreign = _stage_clean_asset(session_factory, owner_id=OTHER_ID)
    unscanned = _intent(client, size=2048)["asset_id"]
    place_id = _add_place(session_factory)
    draft = _create_draft(client, user_headers)
    draft_id = draft["id"]
    lock = draft["lock_version"]

    for bad_id in (str(foreign), unscanned):
        cover = _patch_cover(client, user_headers, draft_id, lock=lock, cover_id=bad_id)
        assert cover.status_code == 422, cover.text
        assert cover.json()["error"]["code"] == "VALIDATION_FAILED"
        assert cover.json()["error"]["details"] == [
            {"field": "cover_asset_id", "reason": "媒体不存在、尚未通过扫描，或无权引用"}
        ]
        nodes = _put_nodes(
            client,
            user_headers,
            draft_id,
            lock=lock,
            nodes=[
                {
                    "place_id": str(place_id),
                    "stay_minutes": 60,
                    "transport": "walk",
                    "media_asset_ids": [bad_id],
                }
            ],
        )
        assert nodes.status_code == 422, nodes.text
        assert nodes.json()["error"]["details"][0]["field"] == "nodes.0.media_asset_ids"

    own = _stage_clean_asset(session_factory, owner_id=USER_ID)
    with_cover = _patch_cover(client, user_headers, draft_id, lock=lock, cover_id=str(own))
    assert with_cover.status_code == 200, with_cover.text
    in_use = client.delete(f"{BASE}/{own}", headers=user_headers)
    assert in_use.status_code == 409, in_use.text
    assert in_use.json()["error"]["code"] == "MEDIA_IN_USE"
    assert in_use.json()["error"]["details"][0]["field"] == "media_asset_ids"

    other_asset = _stage_clean_asset(session_factory, owner_id=USER_ID)
    with session_factory() as session:
        session.add(
            RouteDraft(
                id=uuid.uuid4(),
                owner_id=OTHER_ID,
                title="他人引用草稿",
                state=DraftState.EDITING,
                lock_version=1,
                cover_asset_id=other_asset,
            )
        )
        session.commit()
    deleted = client.delete(f"{BASE}/{other_asset}", headers=user_headers)
    assert deleted.status_code == 204, deleted.text
    with session_factory() as session:
        row = session.get(MediaAsset, other_asset)
        assert row is not None and row.deleted_at is not None


def test_non_author_fork_clears_cover_and_node_media(
    client: TestClient,
    session_factory: sessionmaker[Session],
    store: LocalObjectStore,
    scan_worker,
) -> None:
    user_headers = _headers(USER_ID)
    editor_headers = _headers(EDITOR_ID, "editor")
    seeded = _publish_photo_route(
        client,
        session_factory,
        store,
        scan_worker,
        user_headers=user_headers,
        editor_headers=editor_headers,
    )
    fork = client.post(
        f"{ROUTES}/{seeded['route_id']}/fork",
        headers={**_headers(OTHER_ID), "Idempotency-Key": _new_key()},
    )
    assert fork.status_code == 201, fork.text
    body = fork.json()
    assert body["cover_asset_id"] is None
    assert body["cover_url"] is None

    detail = client.get(f"{DRAFTS}/{body['id']}", headers=_headers(OTHER_ID))
    assert detail.status_code == 200, detail.text
    assert detail.json()["cover_asset_id"] is None
    assert detail.json()["nodes"]
    assert all(node["media_asset_ids"] == [] for node in detail.json()["nodes"])
