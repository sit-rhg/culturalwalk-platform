# 媒体资源 · 业务规则
"""本模块唯一允许写业务判断的地方。router 不许写 if/else 业务逻辑。

拥有数据：MediaAsset
明确不做：内容审核

生命周期（docs/02 §2.4）::

    quarantine(pending) --complete--> scanning --扫描通过--> clean --publish--> published

对外契约里的 MediaAsset 只有 zone / scan_state 两个状态字段：
- scan_state=pending    还没确认上传（上传地址可能已过期）
- scan_state=scanning   已确认上传，等待扫描（zone 仍是 quarantine）
- scan_state=clean      扫描通过（zone 变 clean，此时才允许给出公开 URL / 被引用）
- scan_state=rejected   扫描拒绝（终态，只能重新申请上传）
- published             用 published_at 标记，不额外加契约外字段
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import re
import uuid
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import BinaryIO

from sqlalchemy import event, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.deps import CurrentUser
from app.core.errors import (
    AppError,
    Conflict,
    Forbidden,
    NotFound,
    PayloadTooLarge,
    ServiceUnavailable,
    Unauthorized,
    ValidationFailed,
)
from app.modules.audit import service as audit
from app.modules.media.adapters.objects import (
    LocalObjectStore,
    ObjectAlreadyExists,
    ObjectNotFound,
    ObjectStore,
    ObjectStoreRejected,
    get_object_store,
)
from app.modules.media.adapters.storage import (
    StorageSigner,
    UploadSignatureError,
    UploadTicketExpired,
    default_upload_expiry,
    get_storage_signer,
    verify_upload_ticket,
)
from app.modules.media.models import MediaAsset, MediaZone, ScanState, utcnow
from app.modules.media.repository import MediaRepository
from app.modules.media.scan import ScanRejected, scan_image, suffix_for
from app.modules.media.schemas import (
    ALLOWED_MIME,
    MediaAssetOut,
    MediaIntentIn,
    MediaIntentOut,
)

# 能看别人媒体的角色（编辑端排障）；普通用户只能看自己上传的。
_REVIEWER_ROLES = frozenset({"admin", "editor"})

logger = logging.getLogger(__name__)

# 扫描完成/拒绝后的对象清理不能早于数据库提交：提交回滚时不能丢原件。
# 清理队列挂在 Session.info 上，由 SQLAlchemy 事件在真实 commit/rollback 后执行。
_AFTER_COMMIT_DELETIONS = "media_after_commit_deletions"
_AFTER_ROLLBACK_DELETIONS = "media_after_rollback_deletions"


def _delete_stored_object(store: ObjectStore, key: str, *, reason: str) -> None:
    try:
        store.delete(key)
    except ObjectNotFound:
        return
    except Exception:  # noqa: BLE001 - 清理尽力而为，不能把主流程成功改成失败
        logger.warning("媒体对象清理失败（%s）：%s", reason, key, exc_info=True)


@event.listens_for(Session, "after_commit")
def _cleanup_media_objects_after_commit(session: Session) -> None:
    # scan_pending 每条资产包在 savepoint 中；退出 savepoint 也会触发 after_commit，
    # 但外层事务尚未提交，不能提前删除原件或丢弃回滚补偿队列。
    if session.in_nested_transaction():
        return
    actions = session.info.pop(_AFTER_COMMIT_DELETIONS, [])
    # 数据库已提交，本轮写入的 clean 产物不再是孤儿，取消回滚补偿。
    session.info.pop(_AFTER_ROLLBACK_DELETIONS, None)
    for store, key in actions:
        _delete_stored_object(store, key, reason="提交后清理")


@event.listens_for(Session, "after_rollback")
def _cleanup_media_objects_after_rollback(session: Session) -> None:
    # 同上：单条资产的 savepoint 回滚不能清掉同批前面已通过资产的清理队列。
    if session.in_nested_transaction():
        return
    actions = session.info.pop(_AFTER_ROLLBACK_DELETIONS, [])
    # 回滚后隔离区原件未删，清理本轮新写入的 clean/thumb，避免孤儿挡重试。
    session.info.pop(_AFTER_COMMIT_DELETIONS, None)
    for store, key in actions:
        _delete_stored_object(store, key, reason="回滚后清理")


_UNSAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")

# 上传流式读取的块大小：足以摊薄系统调用，又不会把大图整块读进内存。
_UPLOAD_CHUNK_SIZE = 64 * 1024
# 文件头魔数最多需要 12 字节（WebP 的 RIFF....WEBP）。
_UPLOAD_MAGIC_BYTES = 12
# Content-Length 包含 multipart 边界和字段头；留一点余量给这些固定开销。
_MULTIPART_OVERHEAD_LIMIT = 64 * 1024


def _magic_matches(prefix: bytes, mime: str) -> bool:
    if mime == "image/jpeg":
        return prefix.startswith(b"\xff\xd8\xff")
    if mime == "image/png":
        return prefix.startswith(b"\x89PNG\r\n\x1a\n")
    if mime == "image/webp":
        return len(prefix) >= 12 and prefix[:4] == b"RIFF" and prefix[8:12] == b"WEBP"
    return False


def _actor_id(actor: CurrentUser) -> uuid.UUID:
    """token 的 sub 不是 UUID 说明令牌已失效，按未登录处理（与 notifications 一致）。"""
    try:
        return uuid.UUID(actor.id)
    except ValueError as exc:
        raise Unauthorized("登录已失效，请重新登录") from exc


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _safe_object_name(filename: str) -> str:
    """对象 key 里只留安全字符；文件名已经过 schema 的 basename 清洗。"""
    cleaned = _UNSAFE_NAME.sub("_", filename).strip("._") or "upload"
    return cleaned[:120]


@dataclass(frozen=True, slots=True)
class PublicMediaFile:
    """公开读图接口拿到的字节与 Content-Type。"""

    content: bytes
    media_type: str


class MediaService:
    """依赖注入的官方入口；外部模块只能通过它访问本模块能力。"""

    def __init__(self, db: Session, signer: StorageSigner | None = None) -> None:
        self.db = db
        self.repo = MediaRepository(db)
        self.signer = signer or get_storage_signer()

    # ---------- 写 ----------

    def create_intent(
        self,
        *,
        actor: CurrentUser,
        payload: MediaIntentIn,
        idempotency_key: str,
        request_id: str | None = None,
    ) -> MediaIntentOut:
        """申请上传：落一条 quarantine/pending 资产并返回预签名地址。

        幂等：同一上传者重放同一个 Idempotency-Key 不会产生第二条资产，
        返回首次那条（上传地址与过期时间都保持不变，客户端可继续用）。
        """
        owner_id = _actor_id(actor)
        existing = self.repo.get_by_idempotency_key(
            owner_id=owner_id, idempotency_key=idempotency_key
        )
        if existing is not None:
            if (
                existing.filename != payload.filename
                or existing.mime != payload.mime
                or existing.size != payload.size
            ):
                raise Conflict(
                    "同一个 Idempotency-Key 不能用于不同的上传文件参数",
                    code="IDEMPOTENCY_KEY_REUSED",
                )
            # 幂等重放只对「还没确认上传」的资产有效。一旦进了 scanning/clean，
            # 再按当前 object_key 签一次可写 policy，就等于把已扫描过的 clean 对象
            # 重新暴露成一个可覆盖的 PUT 地址 —— 上传的内容能绕过扫描。
            if existing.scan_state is not ScanState.PENDING:
                raise Conflict(
                    "该文件已进入扫描流程，不能重复获取上传地址",
                    code="MEDIA_ALREADY_UPLOADED",
                )
            if _as_utc(existing.upload_expires_at) <= utcnow():
                # 过期票重签也没有意义：签出来的地址一样用不了，明确让前端重新申请。
                raise Conflict("上传地址已过期，请重新申请", code="MEDIA_UPLOAD_EXPIRED")
            return self._intent_out(existing)

        deleted = self.repo.get_deleted_by_idempotency_key(
            owner_id=owner_id, idempotency_key=idempotency_key
        )
        if deleted is not None:
            # 键被软删的资产占着（唯一约束不看 deleted_at）：直插会 500。
            # 让客户端换个键，比抛内部错误更好排查。
            raise Conflict(
                "该幂等键对应的上传已删除，请换一个新的 Idempotency-Key",
                code="MEDIA_INTENT_DELETED",
            )

        asset_id = uuid.uuid4()
        asset = MediaAsset(
            id=asset_id,
            owner_id=owner_id,
            # 隔离区路径由服务端决定：客户端不能指定 key，否则可覆盖别人的对象。
            object_key=f"quarantine/{owner_id}/{asset_id}/{_safe_object_name(payload.filename)}",
            filename=payload.filename,
            mime=payload.mime,
            size=payload.size,
            zone=MediaZone.QUARANTINE,
            scan_state=ScanState.PENDING,
            upload_expires_at=default_upload_expiry(),
            idempotency_key=idempotency_key,
        )
        try:
            with self.db.begin_nested():
                self.repo.add(asset)
                self.db.flush()
        except IntegrityError:
            winner = self.repo.get_by_idempotency_key(
                owner_id=owner_id, idempotency_key=idempotency_key
            )
            if winner is not None:
                if (
                    winner.filename != payload.filename
                    or winner.mime != payload.mime
                    or winner.size != payload.size
                ):
                    raise Conflict(
                        "同一个 Idempotency-Key 不能用于不同的上传文件参数",
                        code="IDEMPOTENCY_KEY_REUSED",
                    ) from None
                if winner.scan_state is not ScanState.PENDING:
                    raise Conflict(
                        "该文件已进入扫描流程，不能重复获取上传地址",
                        code="MEDIA_ALREADY_UPLOADED",
                    ) from None
                if _as_utc(winner.upload_expires_at) <= utcnow():
                    raise Conflict(
                        "上传地址已过期，请重新申请", code="MEDIA_UPLOAD_EXPIRED"
                    ) from None
                return self._intent_out(winner)
            raise Conflict(
                "该幂等键对应的上传已删除，请换一个新的 Idempotency-Key",
                code="MEDIA_INTENT_DELETED",
            ) from None
        audit.write(
            self.db,
            action="media.intent.create",
            object_type="media_asset",
            object_id=str(asset.id),
            actor_id=str(owner_id),
            actor_username=actor.username,
            after_hash=audit.AuditService.digest(
                {"filename": payload.filename, "mime": payload.mime, "size": payload.size}
            ),
            request_id=request_id,
        )
        return self._intent_out(asset)

    def accept_local_upload(
        self,
        *,
        fields: Mapping[str, str],
        stream: BinaryIO,
        content_length: int | None = None,
        store: LocalObjectStore | None = None,
    ) -> None:
        """本地上传接口：验票、查资产、流式计数并原子写入隔离区。

        上传资格完全由签名票据约束，接口本身不要求登录；文件字节先落到
        临时文件，全部校验通过后才原子改名，避免残留半截文件或覆盖已有对象。
        """
        if settings.storage_backend != "local":
            raise NotFound("本地上传接口未启用", code="NOT_FOUND")

        try:
            ticket = verify_upload_ticket(fields)
        except UploadTicketExpired as exc:
            raise Forbidden(str(exc), code="MEDIA_UPLOAD_EXPIRED") from exc
        except UploadSignatureError as exc:
            raise Forbidden(str(exc), code="MEDIA_INVALID_SIGNATURE") from exc

        object_key = ticket.fields["key"]
        mime = ticket.fields["Content-Type"]
        signed_size = int(ticket.fields["size"])
        if mime not in ALLOWED_MIME:
            raise ValidationFailed("上传文件类型不受支持", code="MEDIA_MIME_MISMATCH")

        asset = self.repo.get_by_object_key(object_key)
        if asset is None or asset.deleted_at is not None:
            raise NotFound("媒体不存在", code="MEDIA_NOT_FOUND")
        if asset.scan_state is not ScanState.PENDING or asset.zone is not MediaZone.QUARANTINE:
            raise Conflict(
                "该文件已上传或已进入扫描流程，不能重复上传", code="MEDIA_ALREADY_UPLOADED"
            )
        if asset.mime != mime or asset.size != signed_size:
            raise Conflict("上传票据与登记的文件信息不一致", code="MEDIA_ALREADY_UPLOADED")

        object_store = store or get_object_store()
        if not isinstance(object_store, LocalObjectStore):
            raise NotFound("本地上传接口未启用", code="NOT_FOUND")
        if (
            content_length is not None
            and content_length
            > min(signed_size, settings.media_max_bytes) + _MULTIPART_OVERHEAD_LIMIT
        ):
            raise PayloadTooLarge("上传文件超过声明大小或大小上限")
        if object_store.exists(object_key):
            raise Conflict("该文件已经上传，不能重复覆盖", code="MEDIA_ALREADY_UPLOADED")

        def _chunks() -> Iterator[bytes]:
            total = 0
            head = bytearray()
            while True:
                chunk = stream.read(_UPLOAD_CHUNK_SIZE)
                if not chunk:
                    break
                total += len(chunk)
                if total > signed_size or total > settings.media_max_bytes:
                    raise PayloadTooLarge("上传文件超过声明大小或大小上限")
                if len(head) < _UPLOAD_MAGIC_BYTES:
                    head.extend(chunk[: _UPLOAD_MAGIC_BYTES - len(head)])
                yield chunk
            if total == 0 or total != signed_size:
                raise ValidationFailed("上传文件大小与票据声明不一致", code="MEDIA_SIZE_MISMATCH")
            if not _magic_matches(bytes(head), mime):
                raise ValidationFailed(
                    "文件内容与声明的 Content-Type 不符", code="MEDIA_MIME_MISMATCH"
                )

        try:
            object_store.put_stream(object_key, _chunks(), overwrite=False)
        except ObjectAlreadyExists as exc:
            raise Conflict("该文件已经上传，不能重复覆盖", code="MEDIA_ALREADY_UPLOADED") from exc

    def complete(
        self,
        *,
        media_id: uuid.UUID,
        actor: CurrentUser,
        request_id: str | None = None,
    ) -> MediaAssetOut:
        """确认上传完成：pending -> scanning（入队扫描）。

        重复调用是幂等的：已经在扫描/已 clean/已发布时原样返回 202，不重复写审计。
        过期或已拒绝则 409 —— 这两种情况下文件要么可能没传成，要么已被判不合格，
        继续假装"扫描中"会让前端无限等待。
        """
        asset = self.repo.get(media_id)
        if asset is None:
            raise NotFound("媒体不存在", code="MEDIA_NOT_FOUND")
        if asset.owner_id != _actor_id(actor):
            raise Forbidden("只能确认自己上传的文件", code="MEDIA_FORBIDDEN")

        if asset.scan_state is ScanState.REJECTED:
            raise Conflict("媒体未通过扫描，请重新上传", code="MEDIA_REJECTED")
        if asset.scan_state is ScanState.PENDING:
            now = utcnow()
            if _as_utc(asset.upload_expires_at) <= now:
                raise Conflict("上传地址已过期，请重新申请", code="MEDIA_UPLOAD_EXPIRED")
            asset.scan_state = ScanState.SCANNING
            asset.completed_at = now
            audit.write(
                self.db,
                action="media.complete",
                object_type="media_asset",
                object_id=str(asset.id),
                actor_id=str(asset.owner_id),
                actor_username=actor.username,
                after_hash=audit.AuditService.digest({"scan_state": ScanState.SCANNING.value}),
                request_id=request_id,
            )
        return self._asset_out(asset)

    # ---------- 读 ----------

    def get_for_viewer(self, *, media_id: uuid.UUID, actor: CurrentUser) -> MediaAssetOut:
        """上传者本人或编辑可查；找不到与无权查看分开报，便于前端提示。"""
        asset = self.repo.get(media_id)
        if asset is None:
            raise NotFound("媒体不存在", code="MEDIA_NOT_FOUND")
        if asset.owner_id != _actor_id(actor) and actor.role not in _REVIEWER_ROLES:
            raise Forbidden("只能查看自己上传的文件", code="MEDIA_FORBIDDEN")
        return self._asset_out(asset)

    def read_public_file(
        self, *, media_id: uuid.UUID, variant: str = "original"
    ) -> PublicMediaFile:
        """公开读图：只放行扫描通过、仍在 clean/ 下的对象，其余一律 404。

        统一返回 404 而不是区分“隔离区/已删除/不存在/对象缺失”，避免通过状态码
        探测别人上传过的资产；对象存储不可用则返回 503，让客户端知道可稍后重试。
        """
        asset = self.repo.get(media_id)
        if (
            asset is None
            or asset.zone is not MediaZone.CLEAN
            or asset.scan_state is not ScanState.CLEAN
            or not asset.object_key.startswith("clean/")
        ):
            raise NotFound("媒体不存在", code="MEDIA_NOT_FOUND")
        if variant == "thumb":
            object_key = f"{asset.object_key}.thumb.webp"
            media_type = "image/webp"
        elif variant == "original":
            object_key = asset.object_key
            media_type = asset.mime
        else:
            raise ValidationFailed(
                "variant 只能是 original 或 thumb",
                details=[{"field": "variant", "reason": "unsupported_variant"}],
            )
        try:
            content = get_object_store().get(object_key)
        except ObjectNotFound as exc:
            raise NotFound("媒体不存在", code="MEDIA_NOT_FOUND") from exc
        except ObjectStoreRejected as exc:
            logger.error("读取公开媒体对象失败：%s（%s）", object_key, exc, exc_info=True)
            raise ServiceUnavailable(
                "媒体存储暂时不可用，请稍后重试", code="MEDIA_STORAGE_UNAVAILABLE"
            ) from exc
        return PublicMediaFile(content=content, media_type=media_type)

    def get_public_url(self, media_id: uuid.UUID | None) -> str | None:
        """跨模块只读入口：返回 clean 资产的公开 URL，其余一律 None。"""
        if media_id is None:
            return None
        asset = self.repo.get(media_id)
        if asset is None or asset.zone is not MediaZone.CLEAN:
            return None
        if asset.scan_state is not ScanState.CLEAN or not asset.object_key.startswith("clean/"):
            return None
        return self._public_url(asset)

    def get_public_urls(self, media_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, str]:
        """批量取公开 URL；不存在、未扫描通过或已软删的 ID 直接跳过。

        一次 `IN (...)` 查齐，供路线封面等列表场景调用，避免逐条查询造成 N+1。
        """
        ids = list(dict.fromkeys(media_ids))
        if not ids:
            return {}
        result: dict[uuid.UUID, str] = {}
        for asset in self.repo.list_by_ids(ids):
            if asset.zone is not MediaZone.CLEAN or asset.scan_state is not ScanState.CLEAN:
                continue
            if not asset.object_key.startswith("clean/"):
                continue
            result[asset.id] = self._public_url(asset)
        return result

    def require_referenceable(self, media_id: uuid.UUID) -> MediaAsset:
        """给其他模块用的引用闸门：clean 之前不允许被路线/地点引用或发布。

        返回 ORM 对象（同模块事务内使用），调用方不必再查一次。
        """
        asset = self.repo.get(media_id)
        if asset is None:
            raise NotFound("媒体不存在", code="MEDIA_NOT_FOUND")
        if asset.zone is not MediaZone.CLEAN or asset.scan_state is not ScanState.CLEAN:
            raise Conflict("媒体尚未通过扫描，不能引用或发布", code="MEDIA_NOT_CLEAN")
        return asset

    # ---------- 扫描/发布钩子（当前无公开端点） ----------

    def mark_clean(self, media_id: uuid.UUID, *, request_id: str | None = None) -> MediaAssetOut:
        """扫描器回调：quarantine/scanning -> clean。

        真实扫描服务接入后由它调用；现在供测试与后续扫描 worker 使用。
        """
        asset = self.repo.get(media_id)
        if asset is None:
            raise NotFound("媒体不存在", code="MEDIA_NOT_FOUND")
        if asset.scan_state is ScanState.REJECTED:
            raise Conflict("已拒绝的媒体不能改为通过", code="MEDIA_REJECTED")
        if asset.scan_state is ScanState.CLEAN:
            return self._asset_out(asset)
        if asset.scan_state is not ScanState.SCANNING:
            # 没确认上传就 clean，等于跳过了「文件真的传上来了」这一步：
            # 之后 require_referenceable 会放行一个根本不存在的对象。
            raise Conflict("文件尚未确认上传，不能标记为扫描通过", code="MEDIA_NOT_UPLOADED")
        asset.scan_state = ScanState.CLEAN
        asset.zone = MediaZone.CLEAN
        asset.url = self._public_url(asset)
        audit.write(
            self.db,
            action="media.scan.clean",
            object_type="media_asset",
            object_id=str(asset.id),
            after_hash=audit.AuditService.digest({"scan_state": ScanState.CLEAN.value}),
            request_id=request_id,
        )
        return self._asset_out(asset)

    def mark_rejected(
        self,
        media_id: uuid.UUID,
        *,
        code: str,
        detail: str,
        request_id: str | None = None,
    ) -> MediaAssetOut:
        """扫描不通过：scanning -> rejected（终态，只能重新申请上传）。

        重复标记是幂等的；已 clean 的资产不允许再标 rejected —— 那多半是扫描器的
        bug，静默改状态会让已经发布的图片突然消失。
        """
        asset = self.repo.get(media_id)
        if asset is None:
            raise NotFound("媒体不存在", code="MEDIA_NOT_FOUND")
        if asset.scan_state is ScanState.CLEAN:
            raise Conflict("已通过扫描的媒体不能改为拒绝", code="MEDIA_ALREADY_CLEAN")
        if asset.scan_state is ScanState.REJECTED:
            return self._asset_out(asset)
        asset.scan_state = ScanState.REJECTED
        audit.write(
            self.db,
            action="media.scan.rejected",
            object_type="media_asset",
            object_id=str(asset.id),
            after_hash=audit.AuditService.digest(
                {"scan_state": ScanState.REJECTED.value, "code": code, "detail": detail}
            ),
            request_id=request_id,
        )
        return self._asset_out(asset)

    def _queue_cleanup(self, bucket: str, store: ObjectStore, key: str) -> None:
        self.db.info.setdefault(bucket, []).append((store, key))

    def _put_clean_object(self, store: ObjectStore, key: str, data: bytes) -> None:
        """写 clean 产物；若上次崩溃留下同名对象，内容相同则复用，不同则替换。"""
        try:
            store.put(key, data)
            return
        except ObjectAlreadyExists:
            pass
        try:
            existing: bytes | None = store.get(key)
        except ObjectNotFound:
            existing = None
        if existing == data:
            return
        with contextlib.suppress(ObjectNotFound):
            store.delete(key)
        store.put(key, data)

    def _mark_scan_attempt(self, media_id: uuid.UUID) -> None:
        """暂时失败的资产挪到队尾：updated_at 升序轮转，避免队头饥饿。"""
        self.db.execute(
            update(MediaAsset)
            .where(MediaAsset.id == media_id, MediaAsset.scan_state == ScanState.SCANNING)
            .values(updated_at=utcnow())
            .execution_options(synchronize_session=False)
        )

    def _schedule_scan_retry(self, media_id: uuid.UUID) -> None:
        """记录重试时间失败（例如连接已断/锁超时）不能中断整批扫描。"""
        try:
            with self.db.begin_nested():
                self._mark_scan_attempt(media_id)
        except Exception:  # noqa: BLE001 - 轮转失败只影响公平性，不影响继续扫后面的资产
            logger.warning("记录扫描重试时间失败：%s", media_id, exc_info=True)

    def scan_asset(
        self,
        media_id: uuid.UUID,
        *,
        store: ObjectStore,
        request_id: str | None = None,
    ) -> MediaAssetOut:
        """扫描一个资产：读原件 → 校验/重编码 → 写 clean 副本与缩略图 → mark_clean()。

        为什么要换 key：quarantine 与 clean 必须是两个前缀（开发范式 §11.1.1），
        对外 URL 只能指向 clean 里的对象；重编码后的字节才是被发布的那一份。
        clean/thumb 先写、数据库状态随后更新；原件删除挂到 Session after_commit，
        只有事务真正提交后才删。提交失败时 after_rollback 清掉本轮 clean/thumb，
        原件保持不动，下一轮可安全重试。
        """
        asset = self.repo.get(media_id)
        if asset is None:
            raise NotFound("媒体不存在", code="MEDIA_NOT_FOUND")
        if asset.scan_state in (ScanState.CLEAN, ScanState.REJECTED):
            return self._asset_out(asset)
        if asset.scan_state is not ScanState.SCANNING:
            raise Conflict("文件尚未确认上传", code="MEDIA_NOT_UPLOADED")

        original_key = asset.object_key
        try:
            raw = store.get(original_key)
        except ObjectNotFound:
            # 对象不在存储里多半是「点了完成但文件没传成」。这里直接判拒绝：
            # 若继续停在 SCANNING，list_scanning 每轮都先取到它（limit 固定），
            # 后面真正传完的文件永远轮不到 —— 队头饥饿。
            out = self.mark_rejected(
                asset.id,
                code="MEDIA_OBJECT_MISSING",
                detail="对象存储里找不到该文件，请重新上传",
                request_id=request_id,
            )
            return out

        try:
            outcome = scan_image(raw, asset.mime)
        except ScanRejected as rejected:
            out = self.mark_rejected(
                asset.id, code=rejected.code, detail=rejected.detail, request_id=request_id
            )
            self._queue_cleanup(_AFTER_COMMIT_DELETIONS, store, original_key)
            return out

        name = original_key.rsplit("/", 1)[-1].rsplit(".", 1)[0] or "image"
        clean_key = f"clean/{asset.owner_id}/{asset.id}/{name}.{suffix_for(outcome.mime)}"
        thumb_key = f"{clean_key}.thumb.webp"
        written: list[str] = []
        try:
            self._put_clean_object(store, clean_key, outcome.data)
            written.append(clean_key)
            self._put_clean_object(store, thumb_key, outcome.thumbnail)
            written.append(thumb_key)
            asset.object_key = clean_key
            asset.mime = outcome.mime
            asset.size = len(outcome.data)
            asset.checksum = hashlib.sha256(outcome.data).hexdigest()
            asset.width = outcome.width
            asset.height = outcome.height
            # 复用 #110 的扫描通过钩子：zone/scan_state/url/审计都在它里面。
            out = self.mark_clean(asset.id, request_id=request_id)
        except BaseException:
            # 还没进 after_commit 队列，直接删本轮写出的产物；原件保持不动。
            for key in written:
                _delete_stored_object(store, key, reason="扫描暂存回滚")
            asset.object_key = original_key
            raise
        self._queue_cleanup(_AFTER_COMMIT_DELETIONS, store, original_key)
        for key in written:
            self._queue_cleanup(_AFTER_ROLLBACK_DELETIONS, store, key)
        return out

    def scan_pending(
        self, *, store: ObjectStore, limit: int = 10, request_id: str | None = None
    ) -> dict[str, int]:
        """扫一批待扫描资产；暂时失败只计数并挪到队尾，不打断整批也不判死刑。"""
        counts = {"scanned": 0, "clean": 0, "rejected": 0, "skipped": 0}
        for asset in self.repo.list_scanning(limit, claim=True):
            counts["scanned"] += 1
            media_id = asset.id
            try:
                with self.db.begin_nested():
                    out = self.scan_asset(media_id, store=store, request_id=request_id)
            except AppError:
                counts["skipped"] += 1
                self._schedule_scan_retry(media_id)
                continue
            except Exception:
                logger.exception(
                    "扫描资产 %s 发生未预期异常，保留 SCANNING 等待下一轮重试", media_id
                )
                counts["skipped"] += 1
                self._schedule_scan_retry(media_id)
                continue
            if out.scan_state == ScanState.CLEAN.value:
                counts["clean"] += 1
            elif out.scan_state == ScanState.REJECTED.value:
                counts["rejected"] += 1
        return counts

    def publish(
        self,
        media_id: uuid.UUID,
        *,
        actor: CurrentUser | None = None,
        request_id: str | None = None,
    ) -> MediaAssetOut:
        """clean -> published。重复发布不报错，也不重复写审计。"""
        asset = self.require_referenceable(media_id)
        if asset.published_at is None:
            asset.published_at = utcnow()
            audit.write(
                self.db,
                action="media.publish",
                object_type="media_asset",
                object_id=str(asset.id),
                actor_id=actor.id if actor else None,
                actor_username=actor.username if actor else None,
                after_hash=audit.AuditService.digest({"published_at": asset.published_at}),
                request_id=request_id,
            )
        return self._asset_out(asset)

    # ---------- 删除（ME-03） ----------

    def delete_asset(
        self,
        *,
        media_id: uuid.UUID,
        actor: CurrentUser,
        references: list[tuple[uuid.UUID, str]],
        request_id: str | None = None,
    ) -> None:
        """软删：置 deleted_at，之后读不到、也不能再被引用。

        `references` 是引用该媒体的草稿（draft_id, title），由调用方从 routes 模块取；
        media 模块不反向依赖 routes 的表。存在引用时返回 409，避免已发布的路线
        在展示时突然少图——要删先改草稿。
        """
        asset = self.repo.get(media_id)
        # 他人资产按"不存在"处理：删除接口不泄露别人上传过什么。
        if asset is None or asset.owner_id != _actor_id(actor):
            raise NotFound("媒体不存在", code="MEDIA_NOT_FOUND")
        if references:
            raise Conflict(
                "媒体正被路线草稿引用，不能删除",
                code="MEDIA_IN_USE",
                details=[
                    {
                        "field": "media_asset_ids",
                        "reason": f"草稿 {draft_id}（{title}）引用了该媒体",
                    }
                    for draft_id, title in references
                ],
            )
        asset.deleted_at = utcnow()
        audit.write(
            self.db,
            action="media.delete",
            object_type="media_asset",
            object_id=str(asset.id),
            actor_id=str(asset.owner_id),
            actor_username=actor.username,
            after_hash=audit.AuditService.digest({"deleted_at": asset.deleted_at}),
            request_id=request_id,
        )
        self._delete_objects(asset.object_key)

    def _delete_objects(self, key: str) -> None:
        """软删之后清掉对象存储里的字节（原件 + 扫描生成的缩略图）。

        库里标了 deleted_at、桶里还留着文件，用户以为删干净了、实际还能被枚举到；
        目录里尤其明显（答辩时拿文件管理器一翻就看见）。删除失败只记日志：
        数据库状态已经是对的，不该因为对象存储抖动把 204 变成 500。
        """
        store = get_object_store()
        for target in (key, f"{key}.thumb.webp"):
            try:
                store.delete(target)
            except (ObjectNotFound, ObjectStoreRejected) as exc:
                logger.warning("媒体对象删除失败：%s（%s）", target, exc)

    # ---------- 出参 ----------

    def _intent_out(self, asset: MediaAsset) -> MediaIntentOut:
        # 上传地址只能指向隔离区。clean/ 下的对象是扫描后的产物，对它签可写地址
        # 就能用 PUT 覆盖已经过审的内容，所以这里再兜一道，不指望调用方记得。
        if asset.zone is not MediaZone.QUARANTINE or not asset.object_key.startswith("quarantine/"):
            raise Conflict(
                "该文件已不在隔离区，不能重复获取上传地址",
                code="MEDIA_ALREADY_UPLOADED",
            )
        ticket = self.signer.presign_upload(
            object_key=asset.object_key,
            mime=asset.mime,
            size=asset.size,
            expires_at=_as_utc(asset.upload_expires_at),
        )
        return MediaIntentOut(
            asset_id=asset.id,
            upload_url=ticket.upload_url,
            fields=dict(ticket.fields),
            expires_at=ticket.expires_at,
        )

    def _asset_out(self, asset: MediaAsset) -> MediaAssetOut:
        clean = asset.zone is MediaZone.CLEAN and asset.scan_state is ScanState.CLEAN
        return MediaAssetOut(
            id=asset.id,
            zone=asset.zone.value,
            scan_state=asset.scan_state.value,
            # 契约要求：clean 之前 url 必须是 null，不能把隔离区地址泄给前端。
            # 统一现算公开 URL：本机切到 local 后，旧行里遗留的 S3 地址也不会再露出去。
            url=self._public_url(asset) if clean else None,
            width=asset.width,
            height=asset.height,
        )

    def _public_url(self, asset: MediaAsset) -> str:
        if settings.storage_backend == "local":
            return f"{settings.api_prefix.strip().rstrip('/')}/media/{asset.id}/file"
        endpoint = settings.s3_endpoint.rstrip("/")
        return f"{endpoint}/{settings.s3_bucket}/{asset.object_key}"
