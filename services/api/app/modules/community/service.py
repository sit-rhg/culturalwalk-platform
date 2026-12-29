# 社区互动 · 业务规则
"""本模块唯一允许写业务判断的地方。router 不许写 if/else 业务逻辑。

拥有数据：Comment, Favorite
明确不做：路线内容修改、举报申诉（二期）

读路线的口径：公开路线读能力已收口到 discovery 模块；本模块的评论/收藏只通过
RoutesService.get_public_route 判断「路线是否存在且在线」，不直查 routes / moderation 表。
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.deps import CurrentUser, normalize_idempotency_key
from app.core.errors import (
    AppError,
    Conflict,
    Forbidden,
    NotFound,
    Unauthorized,
    ValidationFailed,
)
from app.core.pagination import (
    DEFAULT_LIMIT,
    MAX_LIMIT,
    decode_payload,
    encode_payload,
)
from app.modules.audit.service import AuditService
from app.modules.community.models import (
    Comment,
    CommentStatus,
    CommunityIdempotencyResponse,
    Favorite,
)
from app.modules.community.repository import (
    CommentPosition,
    CommunityRepository,
)
from app.modules.community.schemas import (
    AuthorOut,
    CommentListOut,
    CommentOut,
)
from app.modules.identity.service import IdentityService
from app.modules.routes.service import RoutesService

MAX_COMMENT_LENGTH = 500
_IDEMPOTENCY_SCOPE_PIN = "comment.pin"
_IDEMPOTENCY_SCOPE_FAVORITE = "route.favorite"


def _as_utc(value: datetime) -> datetime:
    """SQLite 取回来是 naive，出参统一按 UTC 解释，前端拿到的 ISO-8601 才带时区。"""
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _actor_id(user: CurrentUser) -> uuid.UUID:
    """令牌里的 sub 不是 UUID 时等同登录失效（与 routes router 的处理一致）。"""
    try:
        return uuid.UUID(user.id)
    except ValueError as exc:
        raise Unauthorized("登录已失效，请重新登录") from exc


_IDEMPOTENCY_TTL = timedelta(hours=24)


def _normalize_idempotency_key(raw: str) -> str:
    return normalize_idempotency_key(raw)


def _encode_comment_cursor(comment: Comment) -> str:
    """评论列表按「置顶 + 时间」排序，比默认两字段多一个 pinned。

    编码格式与错误码仍走 core，模块里不再自己抄 base64；
    游标对前端不透明（docs/03 §1.5），改排序时要同步改解码。
    """
    return encode_payload(
        {
            "p": bool(comment.pinned),
            "c": _as_utc(comment.created_at).isoformat(),
            "i": str(comment.id),
        }
    )


def _decode_comment_cursor(cursor: str) -> CommentPosition:
    data = decode_payload(cursor)
    try:
        return bool(data["p"]), datetime.fromisoformat(data["c"]), uuid.UUID(str(data["i"]))
    except (KeyError, TypeError, ValueError) as exc:  # 字段缺失或时间/ID 格式坏掉
        raise AppError("分页游标无效", code="INVALID_CURSOR") from exc


@dataclass(frozen=True)
class RouteInteractionCounts:
    comment_count: int
    favorite_count: int


class CommunityService:
    """依赖注入的官方入口；外部模块只能通过它访问本模块能力。"""

    def __init__(self, db: Session) -> None:
        self.db = db
        self.repo = CommunityRepository(db)
        self.audit = AuditService(db)
        self._usernames: dict[uuid.UUID, str | None] = {}

    # ---------- 评论 ----------

    def list_comments(
        self, *, route_id: uuid.UUID, cursor: str | None = None, limit: int = DEFAULT_LIMIT
    ) -> CommentListOut:
        self._require_published(route_id)
        limit = max(1, min(limit, MAX_LIMIT))
        after = _decode_comment_cursor(cursor) if cursor else None
        rows = self.repo.list_comments(route_id=route_id, after=after, limit=limit + 1)
        next_cursor: str | None = None
        if len(rows) > limit:
            rows = rows[:limit]
            next_cursor = _encode_comment_cursor(rows[-1])
        return CommentListOut(
            items=[self._comment_out(row) for row in rows],
            next_cursor=next_cursor,
        )

    def create_comment(
        self,
        *,
        route_id: uuid.UUID,
        body: str,
        user: CurrentUser,
        idempotency_key: str,
        request_id: str | None = None,
    ) -> CommentOut:
        key = _normalize_idempotency_key(idempotency_key)
        self._require_published(route_id)
        cleaned = body.strip()
        if not cleaned:
            raise ValidationFailed(
                "评论内容不能为空",
                details=[{"field": "body", "reason": "不能全为空白"}],
            )
        if len(cleaned) > MAX_COMMENT_LENGTH:
            raise ValidationFailed(
                "评论内容过长",
                details=[{"field": "body", "reason": f"最多 {MAX_COMMENT_LENGTH} 字"}],
            )
        actor_id = _actor_id(user)
        request_hash = hashlib.sha256(f"{route_id}:{cleaned}".encode()).hexdigest()
        existing = self.repo.get_comment_by_idempotency(user_id=actor_id, key=key)
        if existing is not None:
            return self._replay_comment(existing, request_hash)
        comment = Comment(
            route_id=route_id,
            user_id=actor_id,
            body=cleaned,
            idempotency_key=key,
            request_hash=request_hash,
        )
        try:
            with self.db.begin_nested():
                self.repo.add_comment(comment)
                self.db.flush()
        except IntegrityError:
            # 并发同 key：SAVEPOINT 回滚后回放赢家，不破坏外层事务。
            winner = self.repo.get_comment_by_idempotency(user_id=actor_id, key=key)
            if winner is None:
                raise
            return self._replay_comment(winner, request_hash)
        self._audit(
            action="comment.create",
            object_type="comment",
            object_id=comment.id,
            user=user,
            after={"route_id": str(route_id), "body": comment.body},
            request_id=request_id,
        )
        self.db.flush()
        return self._comment_out(comment)

    def _replay_comment(self, comment: Comment, request_hash: str) -> CommentOut:
        """同 key 同路线同 body 回放原评论；同 key 换路线或换内容报 409。"""
        if comment.request_hash != request_hash:
            raise Conflict(
                "这个 Idempotency-Key 已经用于另一条评论，请换一个新的 key",
                code="IDEMPOTENCY_KEY_REUSED",
                details=[
                    {
                        "field": "Idempotency-Key",
                        "reason": "already_used_with_different_request",
                    }
                ],
            )
        return self._comment_out(comment)

    def _check_idempotent_replay(
        self,
        *,
        actor_id: uuid.UUID,
        scope: str,
        key: str,
        request_hash: str,
    ) -> CommunityIdempotencyResponse | None:
        record = self.repo.get_idempotency_response(actor_id=actor_id, scope=scope, key=key)
        if record is None:
            return None
        if _as_utc(record.created_at) < datetime.now(UTC) - _IDEMPOTENCY_TTL:
            self.repo.delete_idempotency_response(record)
            return None
        if record.request_hash != request_hash:
            raise Conflict(
                "这个 Idempotency-Key 已经用于其他请求，请换一个新的 key",
                code="IDEMPOTENCY_KEY_REUSED",
                details=[
                    {
                        "field": "Idempotency-Key",
                        "reason": "already_used_with_different_request",
                    }
                ],
            )
        return record

    def purge_expired_idempotency_responses(self, *, ttl_hours: int = 24) -> int:
        """清理早于 ttl_hours 小时的社区幂等快照（默认 24h，与 docs/03 §1.2 对齐）。"""
        cutoff = datetime.now(UTC) - timedelta(hours=max(1, ttl_hours))
        return self.repo.purge_expired_idempotency_responses(cutoff=cutoff)

    def _remember_idempotent_response(
        self,
        *,
        actor_id: uuid.UUID,
        scope: str,
        key: str,
        request_hash: str,
        status_code: int,
        body: dict[str, Any] | None,
    ) -> CommunityIdempotencyResponse | None:
        """落库首次响应快照；若并发下已被另一路抢先写入，返回赢家记录供调用方重放或 409。"""
        record = CommunityIdempotencyResponse(
            actor_id=actor_id,
            scope=scope,
            key=key,
            request_hash=request_hash,
            response_status=status_code,
            response_body=body,
        )
        try:
            with self.db.begin_nested():
                self.repo.add_idempotency_response(record)
        except IntegrityError:
            winner = self._check_idempotent_replay(
                actor_id=actor_id, scope=scope, key=key, request_hash=request_hash
            )
            if winner is None:
                raise
            return winner
        return None

    def pin_comment(
        self,
        *,
        comment_id: uuid.UUID,
        user: CurrentUser,
        idempotency_key: str,
        request_id: str | None = None,
    ) -> CommentOut:
        key = _normalize_idempotency_key(idempotency_key)
        actor_id = _actor_id(user)
        request_hash = hashlib.sha256(f"pin:{comment_id}".encode()).hexdigest()
        replayed = self._check_idempotent_replay(
            actor_id=actor_id,
            scope=_IDEMPOTENCY_SCOPE_PIN,
            key=key,
            request_hash=request_hash,
        )
        if replayed is not None:
            return CommentOut.model_validate(replayed.response_body)

        comment = self.repo.get_comment(comment_id)
        if comment is None or comment.status != CommentStatus.VISIBLE:
            raise NotFound("评论不存在", code="COMMENT_NOT_FOUND")
        route = self._require_published(comment.route_id)
        owner_id = route.author_id
        if owner_id is None or owner_id != actor_id:
            # 403 而不是 404：评论已经公开存在，装作没有反而让作者困惑。
            raise Forbidden("只有路线作者可以置顶评论", code="NOT_ROUTE_AUTHOR")
        if not comment.pinned:
            # 每路线最多一条置顶：先清掉旧的再置顶。两步放进同一个 SAVEPOINT：
            # 并发时另一路置顶可能已经提交、这边的 unpin 看不到它，
            # 落到部分唯一索引上就会撞 IntegrityError；不兜住就是 500。
            try:
                with self.db.begin_nested():
                    self.repo.unpin_others(route_id=comment.route_id, keep_id=comment.id)
                    comment.pinned = True
                    self.db.flush()
            except IntegrityError:
                raise Conflict(
                    "这条路线刚刚被另一条评论置顶，请刷新后重试",
                    code="COMMENT_PIN_CONFLICT",
                ) from None
            self._audit(
                action="comment.pin",
                object_type="comment",
                object_id=comment.id,
                user=user,
                after={"route_id": str(comment.route_id), "pinned": True},
                request_id=request_id,
            )
        out = self._comment_out(comment)
        winner = self._remember_idempotent_response(
            actor_id=actor_id,
            scope=_IDEMPOTENCY_SCOPE_PIN,
            key=key,
            request_hash=request_hash,
            status_code=200,
            body=out.model_dump(mode="json"),
        )
        if winner is not None:
            return CommentOut.model_validate(winner.response_body)
        self.db.flush()
        return out

    # ---------- 收藏 ----------

    def add_favorite(
        self,
        *,
        route_id: uuid.UUID,
        user: CurrentUser,
        idempotency_key: str,
        request_id: str | None = None,
    ) -> None:
        key = _normalize_idempotency_key(idempotency_key)
        actor_id = _actor_id(user)
        request_hash = hashlib.sha256(f"favorite:{route_id}".encode()).hexdigest()
        replayed = self._check_idempotent_replay(
            actor_id=actor_id,
            scope=_IDEMPOTENCY_SCOPE_FAVORITE,
            key=key,
            request_hash=request_hash,
        )
        if replayed is not None:
            return

        self._require_published(route_id)
        if self.repo.get_favorite(user_id=actor_id, route_id=route_id) is None:
            inserted = False
            favorite = Favorite(user_id=actor_id, route_id=route_id)
            try:
                with self.db.begin_nested():
                    self.repo.add_favorite(favorite)
                    self.db.flush()
                    inserted = True
            except IntegrityError:
                # 并发下另一个请求先落了同一条收藏，唯一约束替我们做了幂等。
                inserted = False
            if inserted:
                self._audit(
                    action="favorite.create",
                    object_type="favorite",
                    object_id=favorite.id,
                    user=user,
                    after={"user_id": str(actor_id), "route_id": str(route_id)},
                    request_id=request_id,
                )
        self._remember_idempotent_response(
            actor_id=actor_id,
            scope=_IDEMPOTENCY_SCOPE_FAVORITE,
            key=key,
            request_hash=request_hash,
            status_code=204,
            body=None,
        )
        self.db.flush()

    def remove_favorite(
        self,
        *,
        route_id: uuid.UUID,
        user: CurrentUser,
        request_id: str | None = None,
    ) -> None:
        self._require_published(route_id)
        actor_id = _actor_id(user)
        favorite = self.repo.get_favorite(user_id=actor_id, route_id=route_id)
        if favorite is None:
            # 幂等：本来就没收藏，同样 204，不制造一条无意义的审计。
            return
        favorite_id = favorite.id
        deleted = self.repo.delete_favorite_cas(user_id=actor_id, route_id=route_id)
        if deleted == 0:
            return
        before = {"user_id": str(actor_id), "route_id": str(route_id)}
        self._audit(
            action="favorite.delete",
            object_type="favorite",
            object_id=favorite_id,
            user=user,
            before=before,
            request_id=request_id,
        )
        self.db.flush()

    # ---------- 内部 ----------

    def _require_published(self, route_id: uuid.UUID) -> Any:
        return RoutesService(self.db).get_public_route(route_id=route_id)

    def route_interaction_counts(
        self, route_ids: Iterable[uuid.UUID]
    ) -> dict[uuid.UUID, RouteInteractionCounts]:
        """批量返回路线评论/收藏数，供 discovery 组装公开卡片。"""
        ids = list(dict.fromkeys(route_ids))
        if not ids:
            return {}
        comments = self.repo.comment_counts(ids)
        favorites = self.repo.favorite_counts(ids)
        return {
            route_id: RouteInteractionCounts(
                comment_count=comments.get(route_id, 0),
                favorite_count=favorites.get(route_id, 0),
            )
            for route_id in ids
        }

    def favorite_counts_map(self) -> dict[uuid.UUID, int]:
        return self.repo.favorite_counts_map()

    def favorite_counts_query(self) -> Select[Any]:
        """返回本模块拥有的收藏数聚合查询，供 discovery 的公开列表分页排序接入。"""
        return self.repo.favorite_counts_query()

    def is_favorited(self, user_id: uuid.UUID, route_id: uuid.UUID) -> bool:
        return self.repo.get_favorite(user_id=user_id, route_id=route_id) is not None

    def usernames_for(self, user_ids: Iterable[uuid.UUID | None]) -> dict[uuid.UUID, str | None]:
        return {
            user_id: self._username_of(user_id)
            for user_id in dict.fromkeys(uid for uid in user_ids if uid is not None)
        }

    def _comment_out(self, comment: Comment) -> CommentOut:
        return CommentOut(
            id=comment.id,
            route_id=comment.route_id,
            body=comment.body,
            pinned=bool(comment.pinned),
            author=AuthorOut(
                id=comment.user_id,
                username=self._username_of(comment.user_id),
            ),
            created_at=_as_utc(comment.created_at),
        )

    def _username_of(self, user_id: uuid.UUID | None) -> str | None:
        if user_id is None:
            return None
        if user_id not in self._usernames:
            user = IdentityService(self.db).get_user(user_id)
            self._usernames[user_id] = user.username if user is not None else None
        return self._usernames[user_id]

    def _audit(
        self,
        *,
        action: str,
        object_type: str,
        object_id: uuid.UUID,
        user: CurrentUser,
        before: dict[str, Any] | None = None,
        after: dict[str, Any] | None = None,
        request_id: str | None = None,
    ) -> None:
        """与业务写同一事务（audit.write 只 flush 不 commit），提交由调用方做。"""
        self.audit.write(
            action=action,
            object_type=object_type,
            object_id=str(object_id),
            actor_id=user.id,
            actor_username=user.username,
            before_hash=AuditService.digest(before) if before is not None else None,
            after_hash=AuditService.digest(after) if after is not None else None,
            request_id=request_id,
        )
