"""公开读图接口：clean 资产免登录可读，隔离区/软删/不存在统一 404。"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.modules.media.adapters.objects import LocalObjectStore, ObjectStoreRejected
from app.modules.media.models import MediaAsset, MediaZone, ScanState, utcnow
from app.modules.media.service import MediaService

BASE = "/api/v1/media"


@pytest.fixture()
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> LocalObjectStore:
    root = tmp_path / "media"
    monkeypatch.setattr(settings, "storage_backend", "local")
    monkeypatch.setattr(settings, "media_storage_root", str(root))
    return LocalObjectStore(root)


def _stage_asset(
    session: Session,
    store: LocalObjectStore,
    *,
    zone: MediaZone = MediaZone.CLEAN,
    scan_state: ScanState = ScanState.CLEAN,
    object_key: str | None = None,
    original: bytes | None = b"original-bytes",
    thumb: bytes | None = b"thumb-bytes",
    deleted: bool = False,
) -> MediaAsset:
    asset_id = uuid.uuid4()
    key = object_key or f"clean/{asset_id}/photo.jpg"
    asset = MediaAsset(
        id=asset_id,
        owner_id=uuid.uuid4(),
        object_key=key,
        filename="photo.jpg",
        mime="image/jpeg",
        size=len(original or b""),
        zone=zone,
        scan_state=scan_state,
        url="http://localhost:9000/culturalwalk/legacy-stored-url.jpg",
        upload_expires_at=utcnow(),
        completed_at=utcnow(),
        deleted_at=utcnow() if deleted else None,
    )
    session.add(asset)
    session.commit()
    if original is not None:
        store.put(key, original)
    if thumb is not None:
        store.put(f"{key}.thumb.webp", thumb)
    return asset


def test_public_file_serves_clean_original_and_thumbnail(
    client: TestClient, session_factory: sessionmaker[Session], store: LocalObjectStore
) -> None:
    with session_factory() as session:
        asset = _stage_asset(session, store)
        asset_id = asset.id

    response = client.get(f"{BASE}/{asset_id}/file")
    assert response.status_code == 200
    assert response.content == b"original-bytes"
    assert response.headers["content-type"] == "image/jpeg"
    assert response.headers["cache-control"] == "public, max-age=300"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["content-disposition"] == "inline"

    thumb = client.get(f"{BASE}/{asset_id}/file", params={"variant": "thumb"})
    assert thumb.status_code == 200
    assert thumb.content == b"thumb-bytes"
    assert thumb.headers["content-type"] == "image/webp"
    assert thumb.headers["cache-control"] == "public, max-age=300"


def test_public_file_hides_non_clean_deleted_and_missing_objects(
    client: TestClient, session_factory: sessionmaker[Session], store: LocalObjectStore
) -> None:
    with session_factory() as session:
        quarantine = _stage_asset(
            session,
            store,
            zone=MediaZone.QUARANTINE,
            scan_state=ScanState.SCANNING,
            original=b"secret",
        )
        deleted = _stage_asset(session, store, deleted=True, original=b"secret")
        missing_object = _stage_asset(session, store, original=None, thumb=None)
        thumb_missing = _stage_asset(session, store, original=b"ok", thumb=None)
        wrong_prefix = _stage_asset(
            session,
            store,
            object_key=f"quarantine/{uuid.uuid4()}/evil.jpg",
            original=b"secret",
        )
        ids = [quarantine.id, deleted.id, missing_object.id, wrong_prefix.id]
        clean_without_thumb = thumb_missing.id

    for media_id in ids:
        response = client.get(f"{BASE}/{media_id}/file")
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "MEDIA_NOT_FOUND"

    assert client.get(f"{BASE}/{uuid.uuid4()}/file").status_code == 404
    missing_thumb = client.get(f"{BASE}/{clean_without_thumb}/file", params={"variant": "thumb"})
    assert missing_thumb.status_code == 404
    original = client.get(f"{BASE}/{clean_without_thumb}/file")
    assert original.status_code == 200
    invalid_variant = client.get(f"{BASE}/{clean_without_thumb}/file", params={"variant": "raw"})
    assert invalid_variant.status_code == 422


def test_public_file_returns_503_when_storage_is_unavailable(
    client: TestClient,
    session_factory: sessionmaker[Session],
    store: LocalObjectStore,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """存储故障不能伪装成「图片不存在」的 404，匿名客户端要能感知可重试。"""
    with session_factory() as session:
        asset = _stage_asset(session, store)
        asset_id = asset.id

    class _RejectingStore:
        def get(self, _key: str) -> bytes:
            raise ObjectStoreRejected("bucket unavailable")

    monkeypatch.setattr("app.modules.media.service.get_object_store", lambda: _RejectingStore())
    with caplog.at_level("ERROR", logger="app.modules.media.service"):
        response = client.get(f"{BASE}/{asset_id}/file")

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "MEDIA_STORAGE_UNAVAILABLE"
    assert "读取公开媒体对象失败" in caplog.text


def test_public_url_helpers_only_return_clean_assets(
    session_factory: sessionmaker[Session], store: LocalObjectStore
) -> None:
    with session_factory() as session:
        clean = _stage_asset(session, store)
        quarantine = _stage_asset(
            session,
            store,
            zone=MediaZone.QUARANTINE,
            scan_state=ScanState.SCANNING,
        )
        deleted = _stage_asset(session, store, deleted=True)
        service = MediaService(session)

        assert service.get_public_url(clean.id) == f"/api/v1/media/{clean.id}/file"
        assert service.get_public_url(None) is None
        assert service.get_public_url(uuid.uuid4()) is None
        assert service.get_public_url(quarantine.id) is None
        assert service.get_public_url(deleted.id) is None
        assert service.get_public_urls(
            [clean.id, clean.id, quarantine.id, deleted.id, uuid.uuid4()]
        ) == {clean.id: f"/api/v1/media/{clean.id}/file"}
        batch = service.repo.list_by_ids(
            [clean.id, clean.id, quarantine.id, deleted.id, uuid.uuid4()]
        )
        assert {asset.id for asset in batch} == {clean.id, quarantine.id}
        assert service.repo.list_by_ids([]) == []


def test_public_url_keeps_s3_url_when_backend_is_s3(
    session_factory: sessionmaker[Session],
    store: LocalObjectStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "storage_backend", "s3")
    monkeypatch.setattr(settings, "s3_endpoint", "http://localhost:9000")
    monkeypatch.setattr(settings, "s3_bucket", "culturalwalk")

    with session_factory() as session:
        asset = _stage_asset(session, store)
        service = MediaService(session)
        expected = f"http://localhost:9000/culturalwalk/{asset.object_key}"

        assert service.get_public_url(asset.id) == expected
        assert service.get_public_urls([asset.id]) == {asset.id: expected}
        assert service._asset_out(asset).url == expected
