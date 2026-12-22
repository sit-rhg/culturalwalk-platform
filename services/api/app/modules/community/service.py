# 社区互动 · 业务规则
"""本模块唯一允许写业务判断的地方。router 不许写 if/else 业务逻辑。

拥有数据：Comment, Favorite
明确不做：路线内容修改、举报申诉（二期）

读路线的口径：routes 模块还没提供「已发布路线」的公开读服务（发布 RT-05 也尚未落地），
当前把 `route_versions.route_id 非空` 当作已发布标记；草稿/待审的版本这列是 NULL，
所以列表看不到、详情按 404 处理，不泄露存在性。等 routes 侧补齐 service / publications
表，替换 repository 里的三段查询即可（见 repository.py 文件头）。
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.costing import summarize_cost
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
from app.modules.catalog.schemas import PlaceDetailOut
from app.modules.catalog.service import CatalogService
from app.modules.community.models import (
    Comment,
    CommentStatus,
    CommunityIdempotencyResponse,
    Favorite,
)
from app.modules.community.repository import (
    CommentPosition,
    CommunityRepository,
    RoutePosition,
)
from app.modules.community.schemas import (
    AuthorOut,
    CommentListOut,
    CommentOut,
    RouteDayItemOut,
    RouteDayOut,
    RouteDetailOut,
    RouteSummaryOut,
    RouteVersionOut,
)
from app.modules.identity.service import IdentityService
from app.modules.media.service import MediaService
from app.modules.routes.models import RouteVersion
from app.modules.routes.schemas import CostSummaryOut

MAX_COMMENT_LENGTH = 500
_IDEMPOTENCY_SCOPE_PIN = "comment.pin"
_IDEMPOTENCY_SCOPE_FAVORITE = "route.favorite"
# 平台目前只收录长沙；按别的城市筛时返回空页而不是把全量当结果。
_CITY_ALIASES = frozenset({"changsha", "长沙", "长沙市"})
# 一次查询最多扫 10 批候选；防止「筛选条件极严 + 大表」时单次请求无限翻页。
_MAX_SCAN_BATCHES = 10


def _as_utc(value: datetime) -> datetime:
    """SQLite 取回来是 naive，出参统一按 UTC 解释，前端拿到的 ISO-8601 才带时区。"""
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _optional_int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _optional_str(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _cost_of(snapshot: dict[str, Any]) -> CostSummaryOut:
    """按快照里各节点的已知价格求和；缺任一端的价格算 unknown，不按 0 计入。

    口径统一在 `app.core.costing`，与 routes 的草稿详情共用，避免同一套规则两份实现。
    """
    nodes = [node for node in snapshot.get("nodes") or [] if isinstance(node, dict)]
    totals = summarize_cost(
        (_optional_int(node.get("price_min")), _optional_int(node.get("price_max")))
        for node in nodes
    )
    return CostSummaryOut(
        min_total=totals.min_total,
        max_total=totals.max_total,
        unknown_count=totals.unknown_count,
    )


def _parse_duration(value: str | None) -> tuple[int | None, int | None] | None:
    """把 "0-120" / "120-" 解析成分钟区间；格式错按参数错误 400。"""
    if not value:
        return None
    if value.strip().startswith("-"):
        raise AppError("时长筛选格式应为 0-120", code="INVALID_DURATION_FILTER")
    low_text, sep, high_text = value.partition("-")
    if not sep:
        raise AppError("时长筛选格式应为 0-120", code="INVALID_DURATION_FILTER")
    try:
        low = int(low_text) if low_text.strip() else None
        high = int(high_text) if high_text.strip() else None
    except ValueError as exc:
        raise AppError(
            "时长筛选格式应为 0-120",
            code="INVALID_DURATION_FILTER",
        ) from exc
    if (low is not None and low < 0) or (high is not None and high < 0):
        raise AppError("时长筛选不能为负数", code="INVALID_DURATION_FILTER")
    if low is None and high is None:
        raise AppError("时长筛选格式应为 0-120", code="INVALID_DURATION_FILTER")
    if low is not None and high is not None and low > high:
        raise AppError("时长筛选区间下限不能大于上限", code="INVALID_DURATION_FILTER")
    return low, high


def _actor_id(user: CurrentUser) -> uuid.UUID:
    """令牌里的 sub 不是 UUID 时等同登录失效（与 routes router 的处理一致）。"""
    try:
        return uuid.UUID(user.id)
    except ValueError as exc:
        raise Unauthorized("登录已失效，请重新登录") from exc


_IDEMPOTENCY_TTL = timedelta(hours=24)


def _normalize_idempotency_key(raw: str) -> str:
    return normalize_idempotency_key(raw)


def _parse_uuid(raw: object) -> uuid.UUID | None:
    """快照里的可选 UUID 字段：缺失/非法都不当成错误，静默返回 None。"""
    if raw is None or isinstance(raw, bool):
        return None
    if not isinstance(raw, str | uuid.UUID):
        return None
    try:
        return uuid.UUID(str(raw))
    except ValueError:
        return None


def _parse_source_ids(raw: object) -> list[uuid.UUID]:
    if not isinstance(raw, list):
        return []
    result: list[uuid.UUID] = []
    seen: set[uuid.UUID] = set()
    for item in raw:
        try:
            parsed = item if isinstance(item, uuid.UUID) else uuid.UUID(str(item))
        except ValueError:
            continue
        if parsed not in seen:
            seen.add(parsed)
            result.append(parsed)
    return result


def _resolve_node_confidence(
    place: PlaceDetailOut | None, node_source_ids: list[uuid.UUID]
) -> Literal["verified", "likely", "unverified"]:
    """根据节点绑定来源与地点事实聚合计算真实可信度（口径见 docs/03 §1.8）。

    1. 节点显式绑定了 source_ids：仅在该绑定集合内匹配带来源事实；绑定无效或无匹配
       一律判 unverified，绝不越权继承该地点其他已核实事实。
    2. 节点 source_ids 为空：兼容 #187 前的历史草稿与种子路线，回退到该地点全部
       带可追溯来源（fact.sources 非空）的事实；若地点无任何带来源事实仍判 unverified。
    """
    if place is None:
        return "unverified"
    sourced_facts = [fact for fact in place.facts if fact.sources]
    if node_source_ids:
        bound = set(node_source_ids)
        candidates = [
            fact
            for fact in sourced_facts
            if any(src.id in bound for src in fact.sources if src.id is not None)
        ]
    else:
        candidates = sourced_facts
    confidences = {fact.confidence for fact in candidates}
    if "verified" in confidences:
        return "verified"
    if "likely" in confidences:
        return "likely"
    return "unverified"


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


def _encode_route_cursor(position: RoutePosition, sort: str) -> str:
    """路线列表游标：收藏数 + 发布时间 + route_id，外加排序模式。

    默认按收藏数排，位置里必须带收藏数；带上 sort 是为了把「hot 的游标
    拿去翻 latest」直接判成坏游标，而不是悄悄错位。收藏数在翻页期间会变，
    所以 keyset 用的是编码那一刻的值——可能漏，不会重。
    """
    favorite_count, at, route_id = position
    return encode_payload(
        {
            "f": favorite_count,
            "c": _as_utc(at).isoformat(),
            "i": str(route_id),
            "s": sort,
        }
    )


def _decode_route_cursor(cursor: str, sort: str) -> RoutePosition:
    data = decode_payload(cursor)
    try:
        if str(data["s"]) != sort:
            raise ValueError("排序模式与游标不一致")
        return int(data["f"]), datetime.fromisoformat(data["c"]), uuid.UUID(str(data["i"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise AppError("分页游标无效", code="INVALID_CURSOR") from exc


@dataclass(frozen=True)
class _RouteFilter:
    """公开列表的筛选条件。JSON 快照字段跨库查询不可移植，统一在 Python 侧过滤。"""

    q: str | None = None
    theme: str | None = None
    audience: str | None = None
    duration: tuple[int | None, int | None] | None = None
    budget_max: int | None = None
    channel: str | None = None

    def matches(self, snapshot: dict[str, Any]) -> bool:
        if self.q:
            tags_text = " ".join(str(tag) for tag in snapshot.get("theme_tags") or [] if tag)
            title = snapshot.get("title") or ""
            summary = snapshot.get("summary") or ""
            haystack = f"{title}\n{summary}\n{tags_text}"
            if self.q.casefold() not in haystack.casefold():
                return False
        if self.theme:
            tags = {str(tag).casefold() for tag in snapshot.get("theme_tags") or []}
            if self.theme.casefold() not in tags:
                return False
        if self.audience:
            # 多选标签：命中任意一个就算适合这类人群，不是全包含。
            audiences = {str(value) for value in snapshot.get("audience") or []}
            if self.audience not in audiences:
                return False
        if self.duration is not None:
            minutes = _optional_int(snapshot.get("duration_minutes"))
            if minutes is None:
                return False
            low, high = self.duration
            if low is not None and minutes < low:
                return False
            if high is not None and minutes > high:
                return False
        if self.budget_max is not None and _cost_of(snapshot).min_total > self.budget_max:
            return False
        # 来源以快照里的 channel 为准（0011 起 route_drafts 有这一列）；
        # 旧快照没有该字段时按用户投稿处理，不把老数据冒充成官方。
        if self.channel is None:
            return True
        return str(snapshot.get("channel") or "user") == self.channel


class CommunityService:
    """依赖注入的官方入口；外部模块只能通过它访问本模块能力。"""

    def __init__(self, db: Session) -> None:
        self.db = db
        self.repo = CommunityRepository(db)
        self.audit = AuditService(db)
        self._usernames: dict[uuid.UUID, str | None] = {}

    # ---------- 公开路线 ----------

    def list_routes(
        self,
        *,
        q: str | None = None,
        theme: str | None = None,
        audience: str | None = None,
        city: str | None = None,
        duration: str | None = None,
        budget_max: int | None = None,
        channel: str | None = None,
        sort: str = "hot",
        cursor: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> tuple[list[RouteSummaryOut], str | None]:
        limit = max(1, min(limit, MAX_LIMIT))
        if city and city.strip().casefold() not in _CITY_ALIASES:
            # 没有任何该城市的数据；给空页而不是悄悄忽略筛选条件。
            return [], None
        route_filter = _RouteFilter(
            q=q.strip() if q else None,
            theme=theme.strip() if theme else None,
            audience=audience.strip() if audience else None,
            duration=_parse_duration(duration),
            budget_max=budget_max,
            channel=channel,
        )
        after = _decode_route_cursor(cursor, sort) if cursor else None

        matched: list[tuple[uuid.UUID, RouteVersion, datetime, int]] = []
        scan_after = after
        exhausted = False
        batches = 0
        batch_size = max(limit + 1, DEFAULT_LIMIT)
        # 先按排序键分页取候选，再在 Python 里按 JSON 快照过滤：
        # 过滤会淘汰候选，所以循环到凑满 limit+1 条或候选扫完为止。
        while len(matched) <= limit and not exhausted and batches < _MAX_SCAN_BATCHES:
            rows = self.repo.latest_published_positions(
                after=scan_after,
                limit=batch_size,
                sort=sort,
            )
            batches += 1
            if len(rows) < batch_size:
                exhausted = True
            if not rows:
                break
            versions = self.repo.latest_versions([route_id for route_id, _, _ in rows])
            for route_id, last_at, favorite_count in rows:
                version = versions.get(route_id)
                if version is None:
                    continue
                if not route_filter.matches(self.repo.snapshot_of(version)):
                    continue
                matched.append((route_id, version, last_at, favorite_count))
                if len(matched) > limit:
                    break
            scan_after = (rows[-1][2], rows[-1][1], rows[-1][0])

        page = matched[:limit]
        if len(matched) > limit:
            last = page[-1]
            next_cursor: str | None = _encode_route_cursor((last[3], last[2], last[0]), sort)
        elif not exhausted and scan_after is not None and scan_after != after:
            # 批次上限用尽但仍有候选：游标指向已扫到的位置，下一页继续。
            # 不能因为本页被筛空就返回 None——那会把后面的结果悄悄丢掉。
            next_cursor = _encode_route_cursor(scan_after, sort)
        else:
            next_cursor = None
        page_summaries = [(route_id, version) for route_id, version, _, _ in page]
        return self._summaries(page_summaries), next_cursor

    def get_route(
        self, *, route_id: uuid.UUID, viewer_id: uuid.UUID | None = None
    ) -> RouteDetailOut:
        version = self._require_published(route_id)
        summary = self._summaries([(route_id, version)])[0]
        is_favorited = False
        if viewer_id is not None:
            is_favorited = self.repo.get_favorite(user_id=viewer_id, route_id=route_id) is not None
        return RouteDetailOut(
            **summary.model_dump(),
            version_id=version.id,
            content_hash=version.content_hash,
            published_at=_as_utc(self.repo.published_at_of(route_id) or version.created_at),
            days=self._days(self.repo.snapshot_of(version)),
            is_favorited=is_favorited,
        )

    def list_versions(self, *, route_id: uuid.UUID) -> list[RouteVersionOut]:
        """版本历史：契约要求登录（没有 security: []），但未发布路线仍然 404。"""
        self._require_published(route_id)
        return [
            RouteVersionOut(
                id=version.id,
                version_no=version.version_no,
                content_hash=version.content_hash,
                created_at=_as_utc(version.created_at),
                created_by=version.created_by,
            )
            for version in self.repo.versions_of(route_id)
        ]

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
        version = self._require_published(comment.route_id)
        owner_id = self.repo.draft_owners([version.draft_id]).get(version.draft_id)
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

    def _require_published(self, route_id: uuid.UUID) -> RouteVersion:
        version = self.repo.latest_version(route_id)
        if version is None:
            # 不存在与未发布同码同文案：不能用 403/409 把「存在但没发」透出去。
            raise NotFound("路线不存在或未发布", code="ROUTE_NOT_FOUND")
        return version

    def _summaries(self, pairs: list[tuple[uuid.UUID, RouteVersion]]) -> list[RouteSummaryOut]:
        if not pairs:
            return []
        route_ids = [route_id for route_id, _ in pairs]
        comment_counts = self.repo.comment_counts(route_ids)
        favorite_counts = self.repo.favorite_counts(route_ids)
        owners = self.repo.draft_owners([version.draft_id for _, version in pairs])
        snapshots: dict[uuid.UUID, dict[str, Any]] = {}
        cover_ids: list[uuid.UUID] = []
        for route_id, version in pairs:
            snapshot = self.repo.snapshot_of(version)
            snapshots[route_id] = snapshot
            cover_id = _parse_uuid(snapshot.get("cover_asset_id"))
            if cover_id is not None:
                cover_ids.append(cover_id)
        # 批量查公开 URL：列表页多条路线共用一次 IN 查询，避免逐条回表。
        cover_urls = MediaService(self.db).get_public_urls(cover_ids)
        items: list[RouteSummaryOut] = []
        for route_id, version in pairs:
            snapshot = snapshots[route_id]
            author_id = owners.get(version.draft_id)
            cover_id = _parse_uuid(snapshot.get("cover_asset_id"))
            items.append(
                RouteSummaryOut(
                    id=route_id,
                    title=str(snapshot.get("title") or ""),
                    summary=_optional_str(snapshot.get("summary")),
                    cover_url=cover_urls.get(cover_id) if cover_id is not None else None,
                    # 来源跟筛选读同一处：快照里的 channel；旧快照没有就按用户投稿。
                    channel=str(snapshot.get("channel") or "user"),
                    author=AuthorOut(id=author_id, username=self._username_of(author_id)),
                    theme_tags=[str(tag) for tag in snapshot.get("theme_tags") or []],
                    audience=[str(value) for value in snapshot.get("audience") or []],
                    duration_minutes=_optional_int(snapshot.get("duration_minutes")),
                    cost=_cost_of(snapshot),
                    comment_count=comment_counts.get(route_id, 0),
                    favorite_count=favorite_counts.get(route_id, 0),
                )
            )
        return items

    def _days(self, snapshot: dict[str, Any]) -> list[RouteDayOut]:
        """把快照节点展开成行程天。

        快照没有 day_index（RouteNode 也不分天），发布格式只支持单日路线，
        所以统一返回 day_index=1；将来分天时要先改 routes 的快照结构。
        """
        catalog = CatalogService(self.db)
        items: list[RouteDayItemOut] = []
        for index, node in enumerate(snapshot.get("nodes") or [], start=1):
            if not isinstance(node, dict):
                continue
            place_id = node.get("place_id")
            try:
                place = catalog.get_place(uuid.UUID(str(place_id)))
            except (NotFound, ValueError):
                # 公开详情只展示已核验（verified）地点：草稿地点、已下架地点不出现。
                # 但条目要保留并标 place_missing，否则行程里突然少一站、position
                # 出现空洞；也不因为「节点里有个无效 place_id」整条路线 500。
                place = None
            node_source_ids = _parse_source_ids(node.get("source_ids"))
            items.append(
                RouteDayItemOut(
                    position=_optional_int(node.get("position")) or index,
                    start_time=None,
                    stay_minutes=_optional_int(node.get("stay_minutes")) or 0,
                    transport=_optional_str(node.get("transport")),
                    place=place,
                    place_missing=place is None,
                    note=_optional_str(node.get("note")),
                    source_ids=node_source_ids,
                    price_min=_optional_int(node.get("price_min")),
                    price_max=_optional_int(node.get("price_max")),
                    confidence=_resolve_node_confidence(place, node_source_ids),
                )
            )
        return [RouteDayOut(day_index=1, items=items)] if items else []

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
