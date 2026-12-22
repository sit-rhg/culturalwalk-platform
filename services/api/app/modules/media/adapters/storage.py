# 媒体资源 · 上传签名适配器
"""把「申请上传」和「对象存储」隔开。

storage_backend=local（本机/演示默认）：用 LocalStorageSigner 签给后端自己的
POST /api/v1/media/upload，字段用 HMAC-SHA256 绑定对象 key、类型、大小与过期
时间；上传接口验签后再把字节落进 LocalObjectStore。

storage_backend=s3：用 PlaceholderS3Signer 拼出 S3 POST Policy 形状的
upload_url / fields / x-amz-signature。接真对象存储时只换这个文件里的 signer
（例如 boto3 `generate_presigned_post`），service 与接口契约都不用改。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

from app.core.config import settings

# 预签名地址有效期。够前端在弱网下重试一次，又不会让泄露的地址长期可用。
UPLOAD_TTL_SECONDS = 900

_DEFAULT_REGION = "us-east-1"
_LOCAL_SIGNATURE_VERSION = "cw-local-upload-v1"
_LOCAL_POSITIVE_INT = re.compile(r"^[1-9][0-9]*$")
_LOCAL_HEX_SIGNATURE = re.compile(r"^[0-9a-f]{64}$")
_NEWLINE = chr(10)
_BACKSLASH = chr(92)


@dataclass(frozen=True)
class UploadTicket:
    """一次上传所需的全部信息；expires_at 是服务端生成的绝对时间，不是倒计时秒数。"""

    upload_url: str
    fields: dict[str, str]
    expires_at: datetime


class StorageSigner(Protocol):
    """签名器协议：service 只依赖它，不依赖 boto3/S3 细节。"""

    def presign_upload(
        self, *, object_key: str, mime: str, size: int, expires_at: datetime
    ) -> UploadTicket: ...


class UploadSignatureError(ValueError):
    """本地上传票据无效：字段缺失、签名不匹配或对象 key 越界。

    上传接口接住它统一回 403；这里用异常把「不能收」的原因留在适配器层，
    router 不需要自己重新拼一遍签名规范串。
    """


class UploadTicketExpired(UploadSignatureError):
    """票据过了 expires 绑定的时间，上传接口应回 403 MEDIA_UPLOAD_EXPIRED。"""


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _local_upload_secret() -> str:
    # 单独配置优先；没配时退回 JWT 密钥。非 local 环境配置校验已强制 JWT 密钥
    # 至少 32 字符，避免 demo/prod 用仓库默认值签名可伪造的上传票据。
    return settings.media_signing_secret or settings.jwt_secret


def _local_upload_url() -> str:
    return f"{settings.api_prefix.strip().rstrip('/')}/media/upload"


def _local_canonical_string(*, object_key: str, mime: str, size: int, expires: int) -> str:
    return _NEWLINE.join([_LOCAL_SIGNATURE_VERSION, object_key, mime, str(size), str(expires)])


def _local_signature(*, secret: str, object_key: str, mime: str, size: int, expires: int) -> str:
    payload = _local_canonical_string(
        object_key=object_key, mime=mime, size=size, expires=expires
    ).encode("utf-8")
    return hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()


class LocalStorageSigner:
    """本机/演示用的本地上传签名器（无网络 I/O）。

    上传地址指向后端自己的 POST /api/v1/media/upload，字段里用 HMAC-SHA256
    绑死对象 key、类型、大小与过期时间；上传接口验签后再把字节落进
    LocalObjectStore。与 S3 预签名不同，这里没有 policy 字段，验签直接按
    `cw-local-upload-v1` 规范串重算。
    """

    def __init__(
        self,
        *,
        secret: str | None = None,
        api_prefix: str | None = None,
    ) -> None:
        self._secret = secret if secret is not None else _local_upload_secret()
        prefix = (api_prefix if api_prefix is not None else settings.api_prefix).strip().rstrip("/")
        self._upload_url = f"{prefix}/media/upload"

    def presign_upload(
        self, *, object_key: str, mime: str, size: int, expires_at: datetime
    ) -> UploadTicket:
        expires = int(_as_utc(expires_at).timestamp())
        signature = _local_signature(
            secret=self._secret,
            object_key=object_key,
            mime=mime,
            size=size,
            expires=expires,
        )
        fields = {
            "key": object_key,
            "Content-Type": mime,
            "size": str(size),
            "expires": str(expires),
            "signature": signature,
        }
        return UploadTicket(
            upload_url=self._upload_url,
            fields=fields,
            expires_at=_as_utc(expires_at),
        )


def verify_upload_ticket(fields: Mapping[str, str], *, now: datetime | None = None) -> UploadTicket:
    """校验本地上传票据，成功返回还原后的 UploadTicket。

    任何字段缺失、key 越界、签名不匹配都抛 UploadSignatureError；签名有效但
    已过期抛 UploadTicketExpired。先把校验集中在这里，上传接口只负责把异常
    翻译成契约错误码，后续接 S3 时也只需换 signer。
    """
    key = fields.get("key")
    mime = fields.get("Content-Type")
    size_raw = fields.get("size")
    expires_raw = fields.get("expires")
    signature = fields.get("signature")
    if not all(
        isinstance(value, str) and value for value in (key, mime, size_raw, expires_raw, signature)
    ):
        raise UploadSignatureError("上传票据缺少必要字段")

    # 签名规范串用换行分隔字段；字段里夹控制字符（尤其是换行）会让两套不同的
    # 值拼出同一个串。key 还必须落在隔离区，拒绝 .. 与反斜杠。
    if (
        not key.startswith("quarantine/")
        or len(key) <= len("quarantine/")
        or ".." in key
        or _BACKSLASH in key
        or any(ord(char) < 32 for char in key)
    ):
        raise UploadSignatureError("上传对象必须位于 quarantine/ 隔离区")
    if any(ord(char) < 32 for char in mime):
        raise UploadSignatureError("上传票据的 Content-Type 非法")

    if not _LOCAL_POSITIVE_INT.fullmatch(size_raw) or not _LOCAL_POSITIVE_INT.fullmatch(
        expires_raw
    ):
        raise UploadSignatureError("上传票据的 size/expires 不是合法正整数")
    if not _LOCAL_HEX_SIGNATURE.fullmatch(signature):
        raise UploadSignatureError("上传票据缺少合法签名")

    size = int(size_raw)
    expires = int(expires_raw)
    expected = _local_signature(
        secret=_local_upload_secret(),
        object_key=key,
        mime=mime,
        size=size,
        expires=expires,
    )
    if not hmac.compare_digest(signature, expected):
        raise UploadSignatureError("上传票据签名不匹配")

    try:
        expires_at = datetime.fromtimestamp(expires, UTC)
    except (OSError, OverflowError, ValueError) as exc:
        raise UploadSignatureError("上传票据的过期时间非法") from exc
    current = _as_utc(now) if now is not None else datetime.now(UTC)
    if current.tzinfo is not None:
        current = current.astimezone(UTC)
    if expires_at <= current:
        raise UploadTicketExpired("上传地址已过期，请重新申请")

    return UploadTicket(
        upload_url=_local_upload_url(),
        fields=dict(fields),
        expires_at=expires_at,
    )


class PlaceholderS3Signer:
    """S3 POST Policy 形状的占位签名器（无网络 I/O）。

    签名算法也不是真正的 SigV4：真实 S3 需要按日期/区域/服务派生 signing key。
    这里只保证字段齐全、格式稳定、签名随 policy 变化，用来联调和跑测试。
    """

    def __init__(
        self,
        *,
        endpoint: str,
        bucket: str,
        access_key: str,
        secret_key: str,
        region: str = _DEFAULT_REGION,
    ) -> None:
        self.endpoint = endpoint.rstrip("/")
        self.bucket = bucket
        self.access_key = access_key
        self.secret_key = secret_key
        self.region = region

    def presign_upload(
        self, *, object_key: str, mime: str, size: int, expires_at: datetime
    ) -> UploadTicket:
        issued_at = datetime.now(UTC)
        expiration = expires_at.astimezone(UTC)
        amz_date = issued_at.strftime("%Y%m%dT%H%M%SZ")
        day = issued_at.strftime("%Y%m%d")
        credential = f"{self.access_key}/{day}/{self.region}/s3/aws4_request"

        policy_document = {
            "expiration": expiration.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "conditions": [
                {"bucket": self.bucket},
                # 精确绑定：一次签名只对这一个 key 有效。
                # 用 starts-with "quarantine/" 时，客户端把表单里的 key 换成
                # 别人的隔离区对象也能通过校验（ME-01 卡面要求「只能写指定 key」）。
                {"key": object_key},
                {"Content-Type": mime},
                {"x-amz-algorithm": "AWS4-HMAC-SHA256"},
                {"x-amz-credential": credential},
                {"x-amz-date": amz_date},
                # 长度也精确到服务端登记的 size：桶侧兜住"声明 2KB、实际传 2GB"。
                ["content-length-range", size, size],
            ],
        }
        policy = base64.b64encode(
            json.dumps(policy_document, separators=(",", ":"), sort_keys=True).encode()
        ).decode()
        signing_key = signing_key_for(self.secret_key, day=day, region=self.region)
        signature = hmac.new(signing_key, policy.encode(), hashlib.sha256).hexdigest()

        fields = {
            "key": object_key,
            "Content-Type": mime,
            "x-amz-algorithm": "AWS4-HMAC-SHA256",
            "x-amz-credential": credential,
            "x-amz-date": amz_date,
            "policy": policy,
            "x-amz-signature": signature,
        }
        return UploadTicket(
            upload_url=f"{self.endpoint}/{self.bucket}",
            fields=fields,
            expires_at=expiration,
        )


def signing_key_for(secret_key: str, *, day: str, region: str) -> bytes:
    """AWS4 签名链：kDate → kRegion → kService → kSigning。

    少任何一级（例如直接 HMAC(secret, "day/region/s3")）算出来的签名只有本仓库认，
    真 S3/MinIO 会回 403 —— 前端拿到的上传地址就永远传不上去，而且错误发生在
    对象存储侧，本机联调完全看不出来。
    """
    k_date = hmac.new(("AWS4" + secret_key).encode(), day.encode(), hashlib.sha256).digest()
    k_region = hmac.new(k_date, region.encode(), hashlib.sha256).digest()
    k_service = hmac.new(k_region, b"s3", hashlib.sha256).digest()
    return hmac.new(k_service, b"aws4_request", hashlib.sha256).digest()


def get_storage_signer() -> StorageSigner:
    """唯一选择实现的地方；签名与读写必须选同一个后端，否则前端传到 A、worker 读 B。"""
    if settings.storage_backend == "s3":
        return PlaceholderS3Signer(
            endpoint=settings.s3_endpoint,
            bucket=settings.s3_bucket,
            access_key=settings.s3_access_key,
            secret_key=settings.s3_secret_key,
        )
    return LocalStorageSigner()


def default_upload_expiry() -> datetime:
    return datetime.now(UTC) + timedelta(seconds=UPLOAD_TTL_SECONDS)
