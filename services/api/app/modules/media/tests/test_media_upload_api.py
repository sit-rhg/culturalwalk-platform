"""本地上传接口验收：签名票据、状态冲突、流式大小、魔数、原子落盘与清理。"""

from __future__ import annotations

import io
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.core.deps import create_access_token
from app.modules.media.adapters.objects import LocalObjectStore
from app.modules.media.adapters.storage import LocalStorageSigner
from app.modules.media.models import MediaAsset, MediaZone, ScanState
from app.modules.media.service import MediaService

BASE = "/api/v1/media"
TINY_JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 20


def _headers(user_id: uuid.UUID, role: str = "user") -> dict[str, str]:
    token = create_access_token(user_id=str(user_id), username=f"upload-{role}", role=role)
    return {"Authorization": f"Bearer {token}"}


def _jpeg_bytes() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (8, 8), (200, 100, 50)).save(buffer, format="JPEG")
    return buffer.getvalue()


def _intent(
    client: TestClient,
    user_id: uuid.UUID,
    *,
    size: int,
    filename: str = "photo.jpg",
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
    filename: str | None = None,
):
    return client.post(
        f"{BASE}/upload",
        data=fields,
        files={
            "file": (
                filename or "photo.jpg",
                raw,
                fields.get("Content-Type", "image/jpeg"),
            )
        },
    )


def _files(store: LocalObjectStore) -> list[Path]:
    return [path for path in store.root.rglob("*") if path.is_file()]


@pytest.fixture()
def local_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> LocalObjectStore:
    monkeypatch.setattr(settings, "storage_backend", "local")
    monkeypatch.setattr(settings, "media_storage_root", str(tmp_path / "media"))
    return LocalObjectStore(tmp_path / "media")


def test_upload_writes_quarantine_object_and_refuses_overwrite(
    client: TestClient,
    session_factory: sessionmaker[Session],
    local_store: LocalObjectStore,
) -> None:
    me = uuid.uuid4()
    intent = _intent(client, me, size=len(TINY_JPEG))
    fields = intent["fields"]
    key = fields["key"]

    response = _upload(client, fields, TINY_JPEG)

    assert response.status_code == 204, response.text
    assert response.content == b""
    assert local_store.get(key) == TINY_JPEG
    assert _files(local_store) == [local_store.root / key]
    with session_factory() as db:
        asset = db.get(MediaAsset, uuid.UUID(intent["asset_id"]))
        assert asset is not None
        assert asset.zone is MediaZone.QUARANTINE
        assert asset.scan_state is ScanState.PENDING

    replay = _upload(client, fields, TINY_JPEG)
    assert replay.status_code == 409
    assert replay.json()["error"]["code"] == "MEDIA_ALREADY_UPLOADED"
    assert local_store.get(key) == TINY_JPEG


def test_uploaded_image_can_complete_and_scan_clean(
    client: TestClient,
    session_factory: sessionmaker[Session],
    local_store: LocalObjectStore,
) -> None:
    me = uuid.uuid4()
    raw = _jpeg_bytes()
    intent = _intent(client, me, size=len(raw))
    assert _upload(client, intent["fields"], raw).status_code == 204

    completed = client.post(
        f"{BASE}/{intent['asset_id']}/complete",
        headers={**_headers(me), "Idempotency-Key": str(uuid.uuid4())},
    )
    assert completed.status_code == 202, completed.text

    with session_factory() as db:
        out = MediaService(db).scan_asset(uuid.UUID(intent["asset_id"]), store=local_store)
        db.commit()
        asset = db.get(MediaAsset, uuid.UUID(intent["asset_id"]))
        assert out.scan_state == "clean"
        assert asset is not None
        assert asset.zone is MediaZone.CLEAN
        assert asset.scan_state is ScanState.CLEAN
        assert asset.object_key.startswith("clean/")
        assert local_store.exists(asset.object_key)
        assert not local_store.exists(intent["fields"]["key"])


def test_upload_rejects_bad_signature_and_expired_ticket(
    client: TestClient,
    local_store: LocalObjectStore,
) -> None:
    me = uuid.uuid4()
    intent = _intent(client, me, size=len(TINY_JPEG))
    fields = intent["fields"]
    key = fields["key"]

    tampered = {**fields, "signature": "0" * 64}
    bad = _upload(client, tampered, TINY_JPEG)
    assert bad.status_code == 403
    assert bad.json()["error"]["code"] == "MEDIA_INVALID_SIGNATURE"
    assert not local_store.exists(key)

    expired_fields = (
        LocalStorageSigner()
        .presign_upload(
            object_key=key,
            mime=fields["Content-Type"],
            size=int(fields["size"]),
            expires_at=datetime.now(UTC) - timedelta(seconds=1),
        )
        .fields
    )
    expired = _upload(client, expired_fields, TINY_JPEG)
    assert expired.status_code == 403
    assert expired.json()["error"]["code"] == "MEDIA_UPLOAD_EXPIRED"
    assert not local_store.exists(key)


def test_upload_missing_signature_is_validation_error(client: TestClient) -> None:
    me = uuid.uuid4()
    intent = _intent(client, me, size=len(TINY_JPEG))
    fields = {k: v for k, v in intent["fields"].items() if k != "signature"}

    response = client.post(
        f"{BASE}/upload",
        data=fields,
        files={"file": ("photo.jpg", TINY_JPEG, "image/jpeg")},
    )

    assert response.status_code == 422
    assert response.json()["error"]["details"][0]["field"] == "signature"


def test_upload_rejects_unknown_and_deleted_asset(
    client: TestClient,
    local_store: LocalObjectStore,
) -> None:
    me = uuid.uuid4()
    unknown_fields = (
        LocalStorageSigner()
        .presign_upload(
            object_key=f"quarantine/{me}/{uuid.uuid4()}/unknown.jpg",
            mime="image/jpeg",
            size=len(TINY_JPEG),
            expires_at=datetime.now(UTC) + timedelta(minutes=5),
        )
        .fields
    )
    unknown = _upload(client, unknown_fields, TINY_JPEG)
    assert unknown.status_code == 404
    assert unknown.json()["error"]["code"] == "MEDIA_NOT_FOUND"

    intent = _intent(client, me, size=len(TINY_JPEG))
    deleted = client.delete(f"{BASE}/{intent['asset_id']}", headers=_headers(me))
    assert deleted.status_code == 204, deleted.text
    gone = _upload(client, intent["fields"], TINY_JPEG)
    assert gone.status_code == 404
    assert gone.json()["error"]["code"] == "MEDIA_NOT_FOUND"
    assert not local_store.exists(intent["fields"]["key"])


def test_upload_rejects_non_pending_asset(
    client: TestClient,
    local_store: LocalObjectStore,
) -> None:
    me = uuid.uuid4()
    intent = _intent(client, me, size=len(TINY_JPEG))
    completed = client.post(
        f"{BASE}/{intent['asset_id']}/complete",
        headers={**_headers(me), "Idempotency-Key": str(uuid.uuid4())},
    )
    assert completed.status_code == 202

    response = _upload(client, intent["fields"], TINY_JPEG)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "MEDIA_ALREADY_UPLOADED"
    assert not local_store.exists(intent["fields"]["key"])


def test_upload_size_and_magic_failures_clean_up_temp_files(
    client: TestClient,
    local_store: LocalObjectStore,
) -> None:
    me = uuid.uuid4()
    intent = _intent(client, me, size=len(TINY_JPEG))
    fields = intent["fields"]
    key = fields["key"]

    oversized = _upload(client, fields, TINY_JPEG + b"x")
    assert oversized.status_code == 413
    assert oversized.json()["error"]["code"] == "MEDIA_TOO_LARGE"

    short = _upload(client, fields, TINY_JPEG[:-1])
    assert short.status_code == 422
    assert short.json()["error"]["code"] == "MEDIA_SIZE_MISMATCH"

    empty = _upload(client, fields, b"")
    assert empty.status_code == 422
    assert empty.json()["error"]["code"] == "MEDIA_SIZE_MISMATCH"

    wrong_magic = _upload(client, fields, b"\x00" * len(TINY_JPEG))
    assert wrong_magic.status_code == 422
    assert wrong_magic.json()["error"]["code"] == "MEDIA_MIME_MISMATCH"

    assert _files(local_store) == []
    assert not local_store.exists(key)

    ok = _upload(client, fields, TINY_JPEG)
    assert ok.status_code == 204, ok.text


def test_upload_enforces_runtime_media_max_bytes(
    client: TestClient,
    local_store: LocalObjectStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    me = uuid.uuid4()
    intent = _intent(client, me, size=len(TINY_JPEG))
    monkeypatch.setattr(settings, "media_max_bytes", len(TINY_JPEG) - 1)

    response = _upload(client, intent["fields"], TINY_JPEG)

    assert response.status_code == 413
    assert response.json()["error"]["code"] == "MEDIA_TOO_LARGE"
    assert not local_store.exists(intent["fields"]["key"])


def test_upload_is_unavailable_when_backend_is_s3(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "storage_backend", "s3")
    fields = {
        "key": f"quarantine/{uuid.uuid4()}/{uuid.uuid4()}/photo.jpg",
        "Content-Type": "image/jpeg",
        "size": str(len(TINY_JPEG)),
        "expires": str(int((datetime.now(UTC) + timedelta(minutes=5)).timestamp())),
        "signature": "0" * 64,
    }

    response = _upload(client, fields, TINY_JPEG)

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOUND"
