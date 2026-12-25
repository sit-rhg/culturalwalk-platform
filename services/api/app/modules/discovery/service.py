# 发现（只读查询层）· 业务规则
"""只读聚合：只查已发布内容，不写任何表。

拥有数据：无（只读 routes / catalog / community / moderation 的公开投影）
明确不做：任何写操作；未发布内容对访客不可见
依赖方向：discovery -> routes, catalog, community, media, moderation（都只读）
"""

from __future__ import annotations

import uuid
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy.orm import Session

from app.core.costing import summarize_cost
from app.core.errors import AppError, NotFound
from app.core.pagination import DEFAULT_LIMIT, MAX_LIMIT, decode_payload, encode_payload
from app.modules.catalog.schemas import PlaceDetailOut
from app.modules.catalog.service import CatalogService
from app.modules.community.schemas import (
    AuthorOut,
    RouteDayItemOut,
    RouteDayOut,
    RouteDetailOut,
    RouteSummaryOut,
    RouteVersionListOut,
    RouteVersionOut,
)
from app.modules.community.service import CommunityService, RouteInteractionCounts
from app.modules.discovery.schemas import HomeResponse, HomeThemeOut, HomeTopicOut
from app.modules.media.service import MediaService
from app.modules.moderation.service import ModerationService
from app.modules.routes.schemas import CostSummaryOut
from app.modules.routes.service import PublicRouteRow, RoutesService

# 平台目前只收录长沙；按别的城市筛时返回空页而不是把全量当结果。
_CITY_ALIASES = frozenset({"changsha", "长沙", "长沙市"})
# 一次查询最多扫 10 批候选；防止「筛选条件极严 + 大表」时单次请求无限翻页。
_MAX_SCAN_BATCHES = 10
_HOME_FEATURED_LIMIT = 6
_HOME_THEME_LIMIT = 12
_HOME_TOPIC_LIMIT = 5


@dataclass(frozen=True, slots=True)
class _TopicDefinition:
    id: str
    title: str
    tags: tuple[str, ...]
    theme: str
    fallback_theme: str | None = None


# 与 A-11 前端本地策展的专题定义表保持同一套规则；接口接入后由服务端统一计算。
_TOPIC_DEFINITIONS: tuple[_TopicDefinition, ...] = (
    _TopicDefinition("shuyuan", "书院与文脉", ("书院", "历史", "教育"), "书院", "历史"),
    _TopicDefinition("jiangjing", "江景与傍晚", ("江景", "散步", "夜景"), "江景"),
    _TopicDefinition("shijing", "市井与老街", ("街巷", "市井", "古建"), "街巷"),
    _TopicDefinition("bowuguan", "室内半日", ("博物馆", "历史"), "博物馆"),
    _TopicDefinition("qinzi", "亲子同行", ("亲子", "博物馆", "教育"), "亲子"),
    _TopicDefinition("yeshi", "夜晚路线", ("夜景", "市井", "街巷"), "夜景"),
)


def _as_utc(value: datetime) -> datetime:
    """SQLite 取回来是 naive，出参统一按 UTC 解释，前端拿到的 ISO-8601 才带时区。"""
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _optional_int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _optional_str(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _cost_of(snapshot: dict[str, Any]) -> CostSummaryOut:
    """按快照里各节点的已知价格求和；口径统一在 app.core.costing。"""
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
    """根据节点绑定来源与地点事实聚合计算真实可信度（口径见 docs/03 §1.8）。"""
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


def _encode_route_cursor(position: tuple[int, datetime, uuid.UUID], sort: str) -> str:
    """路线列表游标：收藏数 + 发布时间 + route_id，外加排序模式。"""
    favorite_count, at, route_id = position
    return encode_payload(
        {
            "f": favorite_count,
            "c": _as_utc(at).isoformat(),
            "i": str(route_id),
            "s": sort,
        }
    )


def _decode_route_cursor(cursor: str, sort: str) -> tuple[int, datetime, uuid.UUID]:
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
        if self.channel is None:
            return True
        return str(snapshot.get("channel") or "user") == self.channel


Position = tuple[int, datetime, uuid.UUID]


def _position(row: PublicRouteRow, favorite_count: int) -> Position:
    return favorite_count, row.version_created_at, row.route_id


def _sort_entries(
    entries: list[tuple[PublicRouteRow, int]], sort: str
) -> list[tuple[PublicRouteRow, int]]:
    if sort in ("latest", "oldest"):
        entries.sort(
            key=lambda item: (item[0].version_created_at, item[0].route_id),
            reverse=sort == "latest",
        )
    else:
        entries.sort(key=lambda item: _position(*item), reverse=True)
    return entries


def _after_cursor(position: Position, after: Position, sort: str) -> bool:
    """判断候选是否位于游标之后（按当前排序方向）。"""
    fav, at, route_id = position
    after_fav, after_at, after_id = after
    if sort in ("latest", "oldest"):
        current: tuple[datetime, uuid.UUID] = (at, route_id)
        cursor: tuple[datetime, uuid.UUID] = (after_at, after_id)
        return current < cursor if sort == "latest" else current > cursor
    current_tuple = (fav, at, route_id)
    cursor_tuple = (after_fav, after_at, after_id)
    return current_tuple < cursor_tuple


class DiscoveryService:
    """依赖注入的官方入口；外部模块只能通过它访问本模块能力。"""

    def __init__(self, db: Session) -> None:
        self.db = db
        self.routes = RoutesService(db)
        self.community = CommunityService(db)
        self.media = MediaService(db)
        self.moderation = ModerationService(db)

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
        favorite_counts = self.community.favorite_counts_map()
        entries = [
            (row, favorite_counts.get(row.route_id, 0))
            for row in self.routes.list_public_route_rows()
        ]
        _sort_entries(entries, sort)

        matched: list[tuple[PublicRouteRow, int]] = []
        scan_after = after
        exhausted = False
        batches = 0
        batch_size = max(limit + 1, DEFAULT_LIMIT)
        while len(matched) <= limit and not exhausted and batches < _MAX_SCAN_BATCHES:
            candidates = [
                entry
                for entry in entries
                if scan_after is None or _after_cursor(_position(*entry), scan_after, sort)
            ]
            batch = candidates[:batch_size]
            batches += 1
            if len(candidates) < batch_size:
                exhausted = True
            if not batch:
                break
            for row, favorite_count in batch:
                snapshot = dict(row.snapshot)
                if not route_filter.matches(snapshot):
                    continue
                matched.append((row, favorite_count))
                if len(matched) > limit:
                    break
            scan_after = _position(*batch[-1])

        page = matched[:limit]
        if len(matched) > limit:
            next_cursor: str | None = _encode_route_cursor(_position(*page[-1]), sort)
        elif not exhausted and scan_after is not None and scan_after != after:
            next_cursor = _encode_route_cursor(scan_after, sort)
        else:
            next_cursor = None
        return self._summaries(page), next_cursor

    def get_home(self, *, city: str | None = None) -> HomeResponse:
        """首页聚合：官方精选、社区热门、主题标签与文化专题。"""
        if city and city.strip().casefold() not in _CITY_ALIASES:
            return HomeResponse()
        rows = self.routes.list_public_route_rows()
        if not rows:
            return HomeResponse()
        favorite_counts = self.community.favorite_counts_map()
        published_at = self.moderation.published_at_map([row.route_id for row in rows])

        def row_published_at(row: PublicRouteRow) -> datetime:
            return _as_utc(published_at.get(row.route_id) or row.version_created_at)

        def row_channel(row: PublicRouteRow) -> str:
            return row.channel if row.channel in ("official", "user") else "user"

        def rank(row: PublicRouteRow) -> tuple[int, datetime, str]:
            return (
                favorite_counts.get(row.route_id, 0),
                row_published_at(row),
                str(row.route_id),
            )

        official_rows = sorted(
            (row for row in rows if row_channel(row) == "official"),
            key=rank,
            reverse=True,
        )[:_HOME_FEATURED_LIMIT]
        community_rows = sorted(
            (row for row in rows if row_channel(row) == "user"),
            key=rank,
            reverse=True,
        )[:_HOME_FEATURED_LIMIT]

        tag_counts: Counter[str] = Counter()
        row_tags: dict[uuid.UUID, frozenset[str]] = {}
        for row in rows:
            tags = frozenset(
                tag.strip() for tag in row.theme_tags if isinstance(tag, str) and tag.strip()
            )
            row_tags[row.route_id] = tags
            tag_counts.update(tags)

        themes = [
            HomeThemeOut(tag=tag, route_count=count)
            for tag, count in sorted(tag_counts.items(), key=lambda item: (-item[1], item[0]))[
                :_HOME_THEME_LIMIT
            ]
        ]
        all_tags = set(tag_counts)

        topics: list[HomeTopicOut] = []
        for definition in _TOPIC_DEFINITIONS:
            matching = set(definition.tags)
            count = sum(1 for tags in row_tags.values() if tags & matching)
            if count < 1:
                continue
            theme = definition.theme
            if theme not in all_tags:
                fallback = definition.fallback_theme
                if fallback is not None and fallback in all_tags:
                    theme = fallback
                else:
                    theme = next(tag for tag in definition.tags if tag in all_tags)
            topics.append(
                HomeTopicOut(
                    id=definition.id,
                    title=definition.title,
                    subtitle=f"{' · '.join(definition.tags)}　共 {count} 条",
                    theme=theme,
                    route_count=count,
                )
            )
        # 先按定义表顺序生成，再用稳定排序保证同数专题按定义表顺序输出。
        topic_order = {definition.id: index for index, definition in enumerate(_TOPIC_DEFINITIONS)}
        topics.sort(key=lambda topic: (-topic.route_count, topic_order[topic.id]))
        topics = topics[:_HOME_TOPIC_LIMIT]

        favorites = [(row, favorite_counts.get(row.route_id, 0)) for row in official_rows]
        community_favorites = [
            (row, favorite_counts.get(row.route_id, 0)) for row in community_rows
        ]
        # 两个榜单一起批一次：互动计数、作者名和封面 URL 都只查一次。
        summaries = self._summaries(favorites + community_favorites)
        featured_count = len(favorites)
        return HomeResponse(
            featured_official=summaries[:featured_count],
            trending_community=summaries[featured_count:],
            themes=themes,
            topics=topics,
        )

    def get_route(
        self, *, route_id: uuid.UUID, viewer_id: uuid.UUID | None = None
    ) -> RouteDetailOut:
        row = self.routes.get_public_route_with_version(route_id=route_id)
        summary = self._summaries([(row, None)])[0]
        published_at = self.moderation.published_at_of(route_id) or row.version_created_at
        is_favorited = False
        if viewer_id is not None:
            is_favorited = self.community.is_favorited(viewer_id, route_id)
        return RouteDetailOut(
            **summary.model_dump(),
            version_id=row.version_id,
            content_hash=row.content_hash,
            published_at=_as_utc(published_at),
            days=self._days(dict(row.snapshot)),
            is_favorited=is_favorited,
        )

    def list_versions(self, *, route_id: uuid.UUID) -> RouteVersionListOut:
        """版本历史：契约要求登录（没有 security: []），但未发布路线仍然 404。"""
        self.routes.get_public_route_with_version(route_id=route_id)
        version_ids = self.moderation.list_published_version_ids(route_id)
        versions = self.routes.list_versions_by_ids(route_id=route_id, version_ids=version_ids)
        return RouteVersionListOut(
            items=[
                RouteVersionOut(
                    id=version.id,
                    version_no=version.version_no,
                    content_hash=version.content_hash,
                    created_at=version.created_at,
                    created_by=version.created_by,
                )
                for version in versions
            ]
        )

    # ---------- 内部 ----------
    def _counts(self, route_ids: list[uuid.UUID]) -> dict[uuid.UUID, RouteInteractionCounts]:
        counts = self.community.route_interaction_counts(route_ids)
        for route_id in route_ids:
            counts.setdefault(route_id, RouteInteractionCounts(comment_count=0, favorite_count=0))
        return counts

    def _summaries(self, entries: list[tuple[PublicRouteRow, int | None]]) -> list[RouteSummaryOut]:
        if not entries:
            return []
        counts = self._counts([row.route_id for row, _ in entries])
        usernames = self.community.usernames_for(
            [row.author_id for row, _ in entries if row.author_id is not None]
        )
        cover_ids = [row.cover_asset_id for row, _ in entries if row.cover_asset_id is not None]
        cover_urls = self.media.get_public_urls(cover_ids) if cover_ids else {}
        return [
            self._summary(
                row,
                counts,
                usernames=usernames,
                cover_urls=cover_urls,
                favorite_count=count,
            )
            for row, count in entries
        ]

    def _summary(
        self,
        row: PublicRouteRow,
        counts: dict[uuid.UUID, RouteInteractionCounts],
        *,
        usernames: dict[uuid.UUID, str | None],
        cover_urls: dict[uuid.UUID, str],
        favorite_count: int | None = None,
    ) -> RouteSummaryOut:
        interaction = counts.get(
            row.route_id, RouteInteractionCounts(comment_count=0, favorite_count=0)
        )
        return RouteSummaryOut(
            id=row.route_id,
            title=row.title,
            summary=row.summary,
            cover_url=(
                cover_urls.get(row.cover_asset_id) if row.cover_asset_id is not None else None
            ),
            channel=row.channel if row.channel in ("official", "user") else "user",
            author=AuthorOut(
                id=row.author_id,
                username=usernames.get(row.author_id) if row.author_id is not None else None,
            ),
            theme_tags=list(row.theme_tags),
            audience=list(row.audience),
            duration_minutes=row.duration_minutes,
            cost=_cost_of(dict(row.snapshot)),
            comment_count=interaction.comment_count,
            favorite_count=(
                interaction.favorite_count if favorite_count is None else favorite_count
            ),
        )

    def _days(self, snapshot: dict[str, Any]) -> list[RouteDayOut]:
        """把快照节点展开成行程天；快照没有 day_index，统一返回 day_index=1。"""
        catalog = CatalogService(self.db)
        items: list[RouteDayItemOut] = []
        for index, node in enumerate(snapshot.get("nodes") or [], start=1):
            if not isinstance(node, dict):
                continue
            place_id = node.get("place_id")
            try:
                place = catalog.get_place(uuid.UUID(str(place_id)))
            except (NotFound, ValueError):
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
