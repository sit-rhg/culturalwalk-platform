"""本地上传签名器：规范串、验签、过期、路径越界与后端切换。"""

from __future__ import annotations

import hashlib
import hmac
from datetime import UTC, datetime, timedelta

import pytest

from app.core.config import settings
from app.modules.media.adapters.storage import (
    LocalStorageSigner,
    PlaceholderS3Signer,
    UploadSignatureError,
    UploadTicketExpired,
    get_storage_signer,
    verify_upload_ticket,
)

SECRET = "unit-test-local-media-secret"
KEY = "quarantine/1111/2222/yuelu.jpg"
EXPIRES_AT = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
NOW = EXPIRES_AT - timedelta(minutes=1)


@pytest.fixture()
def local_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "storage_backend", "local")
    monkeypatch.setattr(settings, "api_prefix", "/api/v1")
    monkeypatch.setattr(settings, "media_signing_secret", SECRET)
    monkeypatch.setattr(settings, "jwt_secret", "jwt-fallback-secret")


def _signer() -> LocalStorageSigner:
    return LocalStorageSigner(secret=SECRET, api_prefix="/api/v1")


def _ticket(*, object_key: str = KEY, mime: str = "image/jpeg", size: int = 2048):
    return _signer().presign_upload(
        object_key=object_key,
        mime=mime,
        size=size,
        expires_at=EXPIRES_AT,
    )


def test_local_ticket_uses_documented_canonical_string_and_verifies(
    local_settings: None,
) -> None:
    ticket = _ticket()

    assert ticket.upload_url == "/api/v1/media/upload"
    assert set(ticket.fields) == {
        "key",
        "Content-Type",
        "size",
        "expires",
        "signature",
    }
    expires = str(int(EXPIRES_AT.timestamp()))
    assert ticket.fields["key"] == KEY
    assert ticket.fields["Content-Type"] == "image/jpeg"
    assert ticket.fields["size"] == "2048"
    assert ticket.fields["expires"] == expires

    canonical = f"cw-local-upload-v1\n{KEY}\nimage/jpeg\n2048\n{expires}"
    expected = hmac.new(
        SECRET.encode("utf-8"), canonical.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    assert ticket.fields["signature"] == expected

    verified = verify_upload_ticket(ticket.fields, now=NOW)
    assert verified.upload_url == "/api/v1/media/upload"
    assert verified.fields == ticket.fields
    assert verified.expires_at == EXPIRES_AT


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("key", "quarantine/9999/8888/other.jpg"),
        ("Content-Type", "image/png"),
        ("size", "4096"),
        ("expires", str(int(EXPIRES_AT.timestamp()) + 60)),
        ("signature", "0" * 64),
    ],
)
def test_local_ticket_rejects_tampered_fields(local_settings: None, field: str, value: str) -> None:
    fields = dict(_ticket().fields)
    fields[field] = value

    with pytest.raises(UploadSignatureError):
        verify_upload_ticket(fields, now=NOW)


def test_local_ticket_rejects_expired_ticket(local_settings: None) -> None:
    fields = _ticket().fields

    assert verify_upload_ticket(fields, now=NOW).expires_at == EXPIRES_AT
    with pytest.raises(UploadTicketExpired):
        verify_upload_ticket(fields, now=EXPIRES_AT)
    with pytest.raises(UploadTicketExpired):
        verify_upload_ticket(fields, now=EXPIRES_AT + timedelta(seconds=1))


@pytest.mark.parametrize(
    "object_key",
    [
        "clean/photo.jpg",
        "quarantine/../clean/photo.jpg",
        "quarantine/..",
        "quarantine\\photo.jpg",
        "quarantine/",
        "quarantine/line\nbreak.jpg",
    ],
)
def test_local_ticket_rejects_non_quarantine_or_escaping_key(
    local_settings: None, object_key: str
) -> None:
    fields = _ticket(object_key=object_key).fields

    with pytest.raises(UploadSignatureError):
        verify_upload_ticket(fields, now=NOW)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("signature", ""),
        ("signature", "not-hex"),
        ("size", "abc"),
        ("size", "0"),
        ("size", "02048"),
        ("expires", "0"),
    ],
)
def test_local_ticket_rejects_malformed_fields(
    local_settings: None, field: str, value: str
) -> None:
    fields = dict(_ticket().fields)
    fields[field] = value

    with pytest.raises(UploadSignatureError):
        verify_upload_ticket(fields, now=NOW)


def test_local_ticket_rejects_missing_required_field(local_settings: None) -> None:
    fields = dict(_ticket().fields)
    fields.pop("key")

    with pytest.raises(UploadSignatureError):
        verify_upload_ticket(fields, now=NOW)


def test_local_secret_prefers_media_secret_and_falls_back_to_jwt(
    local_settings: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "jwt_secret", "jwt-fallback-secret")
    fields = (
        get_storage_signer()
        .presign_upload(
            object_key=KEY,
            mime="image/jpeg",
            size=2048,
            expires_at=EXPIRES_AT,
        )
        .fields
    )
    verify_upload_ticket(fields, now=NOW)

    monkeypatch.setattr(settings, "media_signing_secret", "")
    with pytest.raises(UploadSignatureError):
        verify_upload_ticket(fields, now=NOW)

    fallback_fields = (
        get_storage_signer()
        .presign_upload(
            object_key=KEY,
            mime="image/jpeg",
            size=2048,
            expires_at=EXPIRES_AT,
        )
        .fields
    )
    verify_upload_ticket(fallback_fields, now=NOW)


def test_get_storage_signer_follows_configured_backend(
    local_settings: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert isinstance(get_storage_signer(), LocalStorageSigner)

    monkeypatch.setattr(settings, "storage_backend", "s3")
    monkeypatch.setattr(settings, "s3_access_key", "test-access")
    monkeypatch.setattr(settings, "s3_secret_key", "test-secret")
    assert isinstance(get_storage_signer(), PlaceholderS3Signer)
