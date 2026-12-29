# 路线与版本 · 业务规则
"""本模块唯一允许写业务判断的地方。router 不许写 if/else 业务逻辑。

拥有数据：Route, RouteDraft, RouteNode, RouteVersion
明确不做：审核、发布、AI 生成
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel
from sqlalchemy import Select, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.costing import summarize_cost
from app.core.errors import Conflict, Forbidden, NotFound, PreconditionFailed, ValidationFailed
from app.core.pagination import decode_cursor, encode_cursor
from app.modules.audit.service import AuditService
from app.modules.catalog.schemas import PlaceOut
from app.modules.catalog.service import CatalogService
from app.modules.media.service import MediaService
from app.modules.routes.models import (
    Audience,
    DraftState,
    Route,
    RouteDraft,
    RouteIdempotencyRecord,
    RouteNode,
    RouteStatus,
    RouteVersion,
    TransportMode,
)
from app.modules.routes.repository import RoutesRepository
from app.modules.routes.schemas import (
    CostSummaryOut,
    RouteDraftCreate,
    RouteDraftDetailOut,
    RouteDraftOut,
    RouteDraftPatch,
    RouteNodeInput,
    RouteNodeOut,
    RouteNodesReplace,
)

# 与 catalog 的 PlaceStatus.VERIFIED 落库值一致（小写）。这里不 import 别人的
# ORM 枚举，避免 routes 依赖 catalog 的表定义；值变化由契约测试兜住。
_PUBLISHED_PLACE_STATUS = "verified"

# 并发冻结时版本号可能撞车：回滚到保存点重算，最多试三次。
_FREEZE_ATTEMPTS = 3


def _content_hash(snapshot: dict[str, Any]) -> str:
    """sha256(canonical_json(snapshot))，见 docs/02 §2.3。

    sort_keys + 紧凑分隔符：同一份内容无论字段插入顺序如何都得到同一个 hash，
    审批与发布才能用 `version_id + content_hash` 精确授权。
    """
    canonical = json.dumps(snapshot, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _input_hash(payload: BaseModel, *, exclude_unset: bool = False) -> str:
    """把请求体压成稳定指纹（sha256 十六进制）。

    sort_keys + 紧凑分隔符：字段顺序、空格不同都得到同一个值。
    exclude_unset 用于 PATCH——只对"真正带上来的字段"算指纹，
    否则两次 PATCH 只是没提到的字段不同就会被判成同一个请求。
    """
    raw = json.dumps(
        payload.model_dump(mode="json", exclude_unset=exclude_unset),
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(raw.encode()).hexdigest()


def _fork_hash(route_id: uuid.UUID) -> str:
    """Fork 请求的指纹：同一个 key 拿去 fork 另一条路线必须判成复用冲突。"""
    raw = json.dumps({"route_id": str(route_id)}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _clean_tags(tags: list[str]) -> list[str]:
    """去空白、去空串、保序去重：前端多带一个空标签不至于写成 ["", "历史"]。"""
    seen: dict[str, None] = {}
    for tag in tags:
        cleaned = tag.strip()
        if cleaned:
            seen.setdefault(cleaned, None)
    return list(seen)


# docs/03 §1.2：服务端把 key → 首次响应存 24 小时，过期后同一个 key 可以重新使用。
_IDEMPOTENCY_TTL = timedelta(hours=24)


def _now() -> datetime:
    """幂等记录的生命周期从写入时刻算起，统一用 UTC。"""
    return datetime.now(UTC)


def _as_utc(value: datetime) -> datetime:
    """SQLite 取回来是 naive，按 UTC 解释；否则和 aware 相减会抛 TypeError。"""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


@dataclass(frozen=True)
class PublishedAuthorRoute:
    """作者公开主页所需的已发布路线只读摘要（不向跨模块暴露 ORM 模型）。"""

    route_id: uuid.UUID
    title: str
    summary: str | None
    channel: str
    cover_url: str | None
    theme_tags: tuple[str, ...]
    duration_minutes: int | None


@dataclass(frozen=True)
class PublicRouteRow:
    """公开读路线所需的稳定主表 + 当前版本投影（不暴露 ORM 模型）。"""

    route_id: uuid.UUID
    version_id: uuid.UUID
    draft_id: uuid.UUID
    author_id: uuid.UUID | None
    title: str
    summary: str | None
    channel: str
    cover_asset_id: uuid.UUID | None
    theme_tags: tuple[str, ...]
    audience: tuple[str, ...]
    duration_minutes: int | None
    snapshot: Mapping[str, Any]
    content_hash: str
    version_no: int
    version_created_at: datetime
    version_created_by: uuid.UUID | None


@dataclass(frozen=True)
class PublicRouteVersion:
    """公开版本历史的只读投影。"""

    id: uuid.UUID
    version_no: int
    content_hash: str
    created_at: datetime
    created_by: uuid.UUID | None


@dataclass(frozen=True)
class DraftSummary:
    """审核/发布模块所需的草稿只读摘要（不暴露 ORM 模型与枚举类）。"""

    id: uuid.UUID
    owner_id: uuid.UUID
    route_id: uuid.UUID | None
    title: str
    summary: str | None
    channel: str
    cover_asset_id: uuid.UUID | None
    theme_tags: tuple[str, ...]
    duration_minutes: int | None
    audience: tuple[str, ...]
    state: str
    lock_version: int
    base_version_id: uuid.UUID | None
    updated_at: datetime


@dataclass(frozen=True)
class VersionSnapshot:
    """版本行的只读投影；snapshot 做一份浅拷贝，调用方改了也不影响 ORM。"""

    id: uuid.UUID
    draft_id: uuid.UUID
    route_id: uuid.UUID | None
    version_no: int
    snapshot: dict[str, Any]
    content_hash: str
    created_by: uuid.UUID | None


class RoutesService:
    """依赖注入的官方入口；外部模块只能通过它访问本模块能力。"""

    def __init__(self, db: Session) -> None:
        self.db = db
        self.repo = RoutesRepository(db)

    def place_names(self, place_ids: Iterable[str]) -> dict[str, str]:
        """审核页要把版本快照里的 place_id 显示成地名；moderation 不能直连 catalog，
        所以由本模块转发一次（依赖方向 routes -> catalog 本来就有）。
        """
        return CatalogService(self.db).place_names(place_ids)

    # ===== 草稿列表 =====
    def list_mine(
        self,
        *,
        owner_id: uuid.UUID,
        cursor: str | None,
        limit: int,
    ) -> tuple[list[RouteDraftOut], str | None]:
        after = decode_cursor(cursor) if cursor else None
        # 多取一条判断还有没有下一页：比 count(*) 便宜，且不会因为并发插入错位。
        rows = self.repo.list_by_owner(owner_id=owner_id, after=after, limit=limit + 1)
        has_more = len(rows) > limit
        page = rows[:limit]
        next_cursor = encode_cursor(page[-1].created_at, page[-1].id) if has_more and page else None
        cover_urls = self._cover_urls(page)
        return [self._to_out(draft, cover_urls) for draft in page], next_cursor

    # ===== 新建草稿 =====
    def create(
        self,
        *,
        owner_id: uuid.UUID,
        payload: RouteDraftCreate,
        idempotency_key: str,
    ) -> RouteDraftOut:
        request_hash = _input_hash(payload)

        existing = self.repo.get_by_owner_and_key(
            owner_id=owner_id, idempotency_key=idempotency_key
        )
        if existing is not None:
            return self._to_out(self._replay_create(existing, request_hash))

        title = payload.title.strip()
        # 和 PATCH 同一条规则：长度校验看的是原串，全空白能过 min_length=1，
        # 落库前必须再判一次，否则会建出一份空标题草稿。
        if not title:
            raise ValidationFailed(
                "标题不能为空", details=[{"field": "title", "reason": "不能全为空白"}]
            )
        self._check_cover_asset(payload.cover_asset_id, owner_id)

        draft = RouteDraft(
            owner_id=owner_id,
            title=title,
            summary=payload.summary,
            cover_asset_id=payload.cover_asset_id,
            theme_tags=_clean_tags(payload.theme_tags),
            duration_minutes=payload.duration_minutes,
            audience=[member.value for member in payload.audience],
            # 显式给 EDITING / 1：列默认值要等 INSERT 才生效，构造后立刻读是 None。
            state=DraftState.EDITING,
            lock_version=1,
            idempotency_key=idempotency_key,
            input_hash=request_hash,
        )
        try:
            with self.db.begin_nested():
                self.repo.add(draft)
                self.db.flush()
        except IntegrityError:
            # 并发下两个请求都通过了"先查"：SAVEPOINT 回滚后取先落库的那份，不误伤外层事务。
            winner = self.repo.get_by_owner_and_key(
                owner_id=owner_id, idempotency_key=idempotency_key
            )
            if winner is None:  # 撞的是别的约束，不是幂等键
                raise
            return self._to_out(self._replay_create(winner, request_hash))

        self.db.refresh(draft)  # created_at/updated_at 由数据库默认值生成
        return self._to_out(draft)

    def _replay_create(self, draft: RouteDraft, request_hash: str) -> RouteDraft:
        """同一个 key 的重复创建：内容一致就还原来那份，不一致报 409。

        不一致不能将错就错：用户以为改的是标题，拿到的却是第一次的草稿。
        """
        if draft.input_hash != request_hash:
            raise Conflict(
                "这个 Idempotency-Key 已经用于另一份不同的草稿内容，请换一个新的 key",
                code="IDEMPOTENCY_KEY_REUSED",
                details=[
                    {
                        "field": "Idempotency-Key",
                        "reason": "already_used_with_different_body",
                    }
                ],
            )
        return draft

    # ===== Fork 已发布路线 =====
    def fork(
        self,
        *,
        route_id: uuid.UUID,
        owner_id: uuid.UUID,
        idempotency_key: str,
        actor_username: str | None = None,
        request_id: str | None = None,
    ) -> RouteDraftOut:
        """以一条已发布路线的线上版本为蓝本，复制出一份属于操作者的新草稿。

        作者 fork 自己的路线：新草稿挂同一个 route_id，发布后是这条路线的新版本；
        非作者 fork 公开路线：复制成自己的新路线（route_id 留空，发布时再生成），
        原路线与原版本完全不受影响。草稿内容只从不可变快照复制，不接受客户端传
        内文，避免「fork 时顺手改内容」绕过版本审计。
        """
        request_hash = _fork_hash(route_id)
        existing = self.repo.get_by_owner_and_key(
            owner_id=owner_id, idempotency_key=idempotency_key
        )
        if existing is not None:
            return self._to_out(self._replay_create(existing, request_hash))

        route = self.get_public_route(route_id=route_id)
        version_id = route.current_version_id
        version = self.repo.get_version(version_id) if version_id is not None else None
        if version is None:
            # 主表指针指向不存在的版本属于数据损坏；对外仍按路线不可读处理。
            raise NotFound("路线不存在或尚未发布", code="ROUTE_NOT_FOUND")

        snapshot = version.snapshot if isinstance(version.snapshot, dict) else {}
        is_author = route.author_id is not None and route.author_id == owner_id
        cover_asset_id: uuid.UUID | None = None
        if is_author:
            # 与发现页/公开详情保持同一解析顺序：主表列优先，历史快照回退。
            # fork 会把封面引用带回可编辑草稿，必须先确认它仍属于作者且可引用，
            # 否则后续发布校验或页面展示会与线上封面不一致。
            cover_asset_id = _cover_id(route, snapshot)
            self._check_cover_asset(cover_asset_id, owner_id)
        if is_author:
            channel = (
                route.channel
                if route.channel in {"official", "user"}
                else _route_channel(snapshot.get("channel"), None)
            )
        else:
            # 别人 fork 公开路线得到的是自己的路线，不能继承官方频道身份。
            channel = "user"

        draft = RouteDraft(
            owner_id=owner_id,
            route_id=route.id if is_author else None,
            title=_route_title(snapshot.get("title"), None),
            summary=_route_summary(snapshot.get("summary"), None),
            # 只有原作者 fork 才保留封面；非作者 fork 复制的是自己的新路线，
            # 不能把别人上传的媒体编号带进自己的路线（发布时无法通过归属校验）。
            cover_asset_id=cover_asset_id,
            theme_tags=_route_tags(snapshot.get("theme_tags"), None),
            duration_minutes=_snapshot_duration(snapshot.get("duration_minutes")),
            audience=_snapshot_audience(snapshot.get("audience")),
            channel=channel,
            state=DraftState.EDITING,
            lock_version=1,
            base_version_id=version.id,
            idempotency_key=idempotency_key,
            input_hash=request_hash,
        )
        try:
            with self.db.begin_nested():
                self.db.add(draft)
                self.db.flush()
                self.repo.replace_nodes(
                    draft.id,
                    _nodes_from_snapshot(snapshot, draft.id, copy_media=is_author),
                )
        except IntegrityError:
            # 并发下两个同 key 请求都通过了「先查」：回滚保存点后取先落库的那份。
            winner = self.repo.get_by_owner_and_key(
                owner_id=owner_id, idempotency_key=idempotency_key
            )
            if winner is None:
                raise
            return self._to_out(self._replay_create(winner, request_hash))

        self.db.refresh(draft)
        AuditService(self.db).write(
            action="route.fork",
            object_type="route_draft",
            object_id=str(draft.id),
            actor_id=str(owner_id),
            actor_username=actor_username,
            after_hash=version.content_hash,
            request_id=request_id,
        )
        return self._to_out(draft)

    # ===== PATCH / PUT 幂等（docs/03 §1.2） =====
    def _start_idempotent(
        self,
        *,
        actor_id: uuid.UUID,
        draft_id: uuid.UUID,
        operation: str,
        key: str,
        request_hash: str,
    ) -> tuple[RouteIdempotencyRecord | None, dict[str, Any] | None]:
        """占一个 (actor, draft, operation, key) 槽位，或返回该 key 存下的首次响应。

        预占必须发生在写业务数据之前：并发同 key 由唯一约束裁决，败者在保存点
        回滚后重查胜者，不会把半成品返回给调用方。
        """
        record = self.repo.get_route_idempotency(
            actor_id=actor_id, draft_id=draft_id, operation=operation, key=key
        )
        if record is not None and _now() - _as_utc(record.created_at) > _IDEMPOTENCY_TTL:
            # 过期 key 允许重新使用：覆盖旧记录，等于给这个 key 一次新生。
            record.request_hash = request_hash
            record.response_status = 200
            record.response_body = {}
            record.created_at = _now()
            self.db.flush()
            return record, None
        if record is not None:
            return None, self._replay(record, request_hash=request_hash)

        try:
            with self.db.begin_nested():
                record = RouteIdempotencyRecord(
                    actor_id=actor_id,
                    draft_id=draft_id,
                    operation=operation,
                    key=key,
                    request_hash=request_hash,
                    response_status=200,
                    response_body={},
                )
                self.db.add(record)
        except IntegrityError:
            # 并发下两个请求都通过了"先查"：后到的撞唯一约束，回滚后取先落库的那份。
            record = self.repo.get_route_idempotency(
                actor_id=actor_id, draft_id=draft_id, operation=operation, key=key
            )
            if record is None:  # 撞的是别的约束，不是幂等键
                raise
            return None, self._replay(record, request_hash=request_hash)
        return record, None

    def _replay(self, record: RouteIdempotencyRecord, *, request_hash: str) -> dict[str, Any]:
        """同一个 key 的重复请求：内容一致就还首次响应，不一致报 409。"""
        if record.request_hash != request_hash:
            raise Conflict(
                "这个 Idempotency-Key 已经用于另一份不同的请求体，请换一个新的 key",
                code="IDEMPOTENCY_KEY_REUSED",
                details=[
                    {
                        "field": "Idempotency-Key",
                        "reason": "already_used_with_different_body",
                    }
                ],
            )
        if not record.response_body:
            # 预占成功但还没写出结果（同一事务里不可见），请求方重试即可。
            raise Conflict("上一次请求仍在处理中，请稍后重试", code="IDEMPOTENCY_IN_PROGRESS")
        return record.response_body

    def _finish_idempotent(
        self, record: RouteIdempotencyRecord | None, *, response: BaseModel
    ) -> None:
        """写成功后把响应快照存进记录；重放时原样返回首次结果。"""
        if record is None:
            return
        record.response_status = 200
        record.response_body = response.model_dump(mode="json")
        self.db.flush()

    # ===== 草稿详情 =====
    def get_detail(self, *, draft_id: uuid.UUID, owner_id: uuid.UUID) -> RouteDraftDetailOut:
        draft = self._load_owned(draft_id=draft_id, owner_id=owner_id)
        return self._detail(draft)

    # ===== 更新草稿 =====
    def patch(
        self,
        *,
        draft_id: uuid.UUID,
        owner_id: uuid.UUID,
        payload: RouteDraftPatch,
        if_match: int,
        idempotency_key: str,
    ) -> RouteDraftOut:
        draft = self._load_owned(draft_id=draft_id, owner_id=owner_id)
        request_hash = _input_hash(payload, exclude_unset=True)
        # 幂等重放排在状态检查之前：先成功的写、事后再被锁定，
        # 重试仍该拿到那次成功的结果，而不是 409「已提交不能再改」。
        record, replay = self._start_idempotent(
            actor_id=owner_id,
            draft_id=draft_id,
            operation="patch",
            key=idempotency_key,
            request_hash=request_hash,
        )
        if replay is not None:
            return RouteDraftOut.model_validate(replay)

        if draft.state is not DraftState.EDITING:
            raise Conflict(
                "草稿已提交或已归档，不能再修改；需要改请新建草稿",
                code="DRAFT_NOT_EDITABLE",
            )

        if if_match != draft.lock_version:
            raise PreconditionFailed(
                "草稿已被其他窗口修改，请刷新后再改",
                code="STALE_DRAFT_VERSION",
                details=[{"field": "If-Match", "reason": "lock_version 已变化"}],
            )

        updated = self.repo.patch_cas(
            draft_id=draft_id,
            expected_version=if_match,
            values=self._patch_values(payload, owner_id=owner_id),
        )
        if updated == 0:
            # 检查之后、写入之前被别人抢先改了：同样是版本冲突，不是 500。
            raise PreconditionFailed(
                "草稿已被其他窗口修改，请刷新后再改",
                code="STALE_DRAFT_VERSION",
                details=[{"field": "If-Match", "reason": "lock_version 已变化"}],
            )

        self.db.refresh(draft)
        response = self._to_out(draft)
        self._finish_idempotent(record, response=response)
        return response

    # ===== 节点整表替换 =====
    def replace_nodes(
        self,
        *,
        draft_id: uuid.UUID,
        owner_id: uuid.UUID,
        payload: RouteNodesReplace,
        if_match: int,
        idempotency_key: str,
    ) -> RouteDraftDetailOut:
        draft = self._load_owned(draft_id=draft_id, owner_id=owner_id)
        request_hash = _input_hash(payload)
        # 和 PATCH 一样，重放判断排在状态检查之前：成功提交后草稿被锁定，
        # 客户端拿同一个 key 重试，应该拿到那次成功的结果，而不是 409。
        record, replay = self._start_idempotent(
            actor_id=owner_id,
            draft_id=draft_id,
            operation="nodes",
            key=idempotency_key,
            request_hash=request_hash,
        )
        if replay is not None:
            return RouteDraftDetailOut.model_validate(replay)

        if draft.state is not DraftState.EDITING:
            raise Conflict(
                "草稿已提交或已归档，不能再调整节点；需要改请新建草稿",
                code="DRAFT_NOT_EDITABLE",
            )

        if if_match != draft.lock_version:
            raise PreconditionFailed(
                "草稿已被其他窗口修改，请刷新后再改",
                code="STALE_DRAFT_VERSION",
                details=[{"field": "If-Match", "reason": "lock_version 已变化"}],
            )

        # 先把地点全部解析一遍再动库：有一个不存在就整单 422，
        # 不能让前几个节点落库、后一个失败，留下半份路线。
        places = self._resolve_places(payload.nodes)
        # 媒体引用也要先整体核验：有一个不可用就整单 422，不留半份路线。
        self._check_media_assets(payload.nodes, owner_id)
        updated = self.repo.patch_cas(
            draft_id=draft_id,
            expected_version=if_match,
            values={},
        )
        if updated == 0:
            raise PreconditionFailed(
                "草稿已被其他窗口修改，请刷新后再改",
                code="STALE_DRAFT_VERSION",
                details=[{"field": "If-Match", "reason": "lock_version 已变化"}],
            )

        self.repo.replace_nodes(
            draft_id,
            [
                RouteNode(
                    draft_id=draft_id,
                    place_id=node.place_id,
                    # 顺序由数组下标决定，服务端重排 1..N；客户端不能自带 position。
                    position=position,
                    stay_minutes=node.stay_minutes,
                    transport=node.transport,
                    note=node.note,
                    price_min=node.price_min,
                    price_max=node.price_max,
                    # 存字符串而不是 UUID 对象并保序去重：JSON 列在 SQLite/PG 上都能直接序列化，
                    # 读出来再转回 UUID，避免依赖驱动对 Uuid 的 JSON 支持。
                    media_asset_ids=list(
                        dict.fromkeys(str(asset_id) for asset_id in node.media_asset_ids)
                    ),
                    source_ids=list(dict.fromkeys(str(source_id) for source_id in node.source_ids)),
                )
                for position, node in enumerate(payload.nodes, start=1)
            ],
        )
        self.db.refresh(draft)
        detail = self._detail(draft, places=places)
        self._finish_idempotent(record, response=detail)
        return detail

    def _resolve_places(self, nodes: list[RouteNodeInput]) -> dict[uuid.UUID, PlaceOut]:
        """把节点引用的地点解析成公开 DTO；有一个不存在就整体 422。

        走 CatalogService 而不是直接查表：是否已发布、草稿一律 404 的口径
        只有 catalog 自己说了算，routes 不该复制一份过滤条件。
        """
        catalog = CatalogService(self.db)
        resolved: dict[uuid.UUID, PlaceOut] = {}
        for index, node in enumerate(nodes):
            if node.place_id in resolved:
                continue
            try:
                place = PlaceOut.model_validate(catalog.get_place(node.place_id))
            except NotFound as exc:
                raise ValidationFailed(
                    "节点引用的地点不存在或尚未发布",
                    details=[
                        {
                            # 与 FastAPI 校验错误的 field 口径一致（点号分层），
                            # 前端才能用同一个 setFieldError 处理两种 422。
                            "field": f"nodes.{index}.place_id",
                            "reason": "地点不存在或未发布",
                        }
                    ],
                ) from exc
            # get_place 在 catalog 的「公开读只读已发布」落地前仍可能返回草稿；
            # 路线节点必须是已发布地点，这里再挡一次（等 PR #95 合入后是双保险）。
            if place.status != _PUBLISHED_PLACE_STATUS:
                raise ValidationFailed(
                    "节点引用的地点不存在或尚未发布",
                    details=[
                        {
                            "field": f"nodes.{index}.place_id",
                            "reason": "地点不存在或未发布",
                        }
                    ],
                )
            resolved[node.place_id] = place
        return resolved

    def _check_cover_asset(self, cover_asset_id: uuid.UUID | None, owner_id: uuid.UUID) -> None:
        """封面必须是本人名下、已扫描通过的 CLEAN 媒体；否则 422。"""
        if cover_asset_id is None:
            return
        try:
            asset = MediaService(self.db).require_referenceable(cover_asset_id)
        except (NotFound, Conflict):
            asset = None
        if asset is None or asset.owner_id != owner_id:
            raise ValidationFailed(
                "封面引用的媒体不可用",
                details=[
                    {
                        "field": "cover_asset_id",
                        "reason": "媒体不存在、尚未通过扫描，或无权引用",
                    }
                ],
            )

    def _check_media_assets(self, nodes: list[RouteNodeInput], owner_id: uuid.UUID) -> None:
        """核验节点引用的媒体：存在、属于本人、且已扫描通过。

        判定规则交给 media 模块的 require_referenceable，routes 不复制一份
        「zone/scan_state 是否 clean」；别人的资产与不存在的资产给同一条提示，
        避免有人拿 422 探出别人 asset ID 是否存在。
        """
        media = MediaService(self.db)
        details: list[dict[str, str]] = []
        for index, node in enumerate(nodes):
            for asset_id in dict.fromkeys(node.media_asset_ids):
                try:
                    asset = media.require_referenceable(asset_id)
                except (NotFound, Conflict):
                    asset = None
                if asset is None or asset.owner_id != owner_id:
                    details.append(
                        {
                            "field": f"nodes.{index}.media_asset_ids",
                            "reason": "媒体不存在、尚未通过扫描，或无权引用",
                        }
                    )
        if details:
            raise ValidationFailed("节点引用的媒体不可用", details=details)

    def _patch_values(self, payload: RouteDraftPatch, *, owner_id: uuid.UUID) -> dict[str, Any]:
        """只把请求里真正出现的字段转成列更新；没出现的保持原值。"""
        values: dict[str, Any] = {}
        if "cover_asset_id" in payload.model_fields_set:
            if payload.cover_asset_id is not None:
                self._check_cover_asset(payload.cover_asset_id, owner_id)
            values["cover_asset_id"] = payload.cover_asset_id
        if "title" in payload.model_fields_set:
            title = (payload.title or "").strip()
            if not title:
                raise ValidationFailed(
                    "标题不能为空", details=[{"field": "title", "reason": "不能全为空白"}]
                )
            values["title"] = title
        if "summary" in payload.model_fields_set:
            values["summary"] = payload.summary
        if "theme_tags" in payload.model_fields_set:
            values["theme_tags"] = _clean_tags(payload.theme_tags or [])
        if "duration_minutes" in payload.model_fields_set:
            values["duration_minutes"] = payload.duration_minutes
        if "audience" in payload.model_fields_set:
            values["audience"] = [member.value for member in (payload.audience or [])]
        return values

    # ===== 版本冻结 =====
    def freeze_version(
        self, *, draft_id: uuid.UUID, actor_id: uuid.UUID | None = None
    ) -> RouteVersion:
        """把草稿当前内容冻结成不可变版本（RT-03）。

        只做快照与落库，不推状态机：提交审核（MD-01）在同一个事务里调用本方法，
        拿到 version 后再建 submission 并锁草稿。冻结过的草稿不允许再删除——
        版本必须能独立重放，不能因为删草稿而留下孤儿行。
        """
        draft = self.repo.get(draft_id)
        if draft is None:
            raise NotFound("草稿不存在", code="DRAFT_NOT_FOUND")
        # 冻结是提交审核/发布的最后一道内容闸门：封面必须在冻结时就仍可引用，
        # 不能把一个已失效的引用写进不可变版本里，等到发布或读取时才暴露。
        self._check_cover_asset(draft.cover_asset_id, draft.owner_id)
        snapshot = self._snapshot(draft)
        content_hash = _content_hash(snapshot)
        for _ in range(_FREEZE_ATTEMPTS):
            version = RouteVersion(
                draft_id=draft.id,
                route_id=draft.route_id,
                version_no=self.repo.next_version_no(draft.id),
                snapshot=snapshot,
                content_hash=content_hash,
                created_by=actor_id,
            )
            try:
                # 保存点而不是整体 rollback：调用方（提交审核）同一事务里还有
                # submission/审计等写入，不能因为版本号撞车全部丢掉。
                with self.db.begin_nested():
                    self.db.add(version)
                    self.db.flush()
            except IntegrityError:
                continue
            return version
        raise Conflict("版本号分配冲突，请重试", code="VERSION_CONFLICT")

    def _snapshot(self, draft: RouteDraft) -> dict[str, Any]:
        """草稿 → 规范快照。

        只收内容字段：id、时间戳、lock_version 这类易变值不进快照，否则同一份
        内容冻结两次会得到不同 hash，审批就无法按 hash 精确授权。
        """
        return {
            "channel": draft.channel,
            "title": draft.title,
            "summary": draft.summary,
            # 封面也属于路线内容：换封面必须产生新的 content_hash，审核授权才不会错位。
            "cover_asset_id": (
                str(draft.cover_asset_id) if draft.cover_asset_id is not None else None
            ),
            "theme_tags": list(draft.theme_tags or []),
            # 适合人群进快照：它影响发现页筛选，也就影响「这条路线是什么」，
            # 不进 hash 的话审核通过后再改受众不会产生新版本。
            "audience": list(draft.audience or []),
            "duration_minutes": draft.duration_minutes,
            "nodes": [
                {
                    "position": node.position,
                    "place_id": str(node.place_id),
                    "stay_minutes": node.stay_minutes,
                    "transport": node.transport.value if node.transport is not None else None,
                    "note": node.note,
                    "price_min": node.price_min,
                    "price_max": node.price_max,
                    # 换图也应改变内容指纹：审批要能区分「同一路线不同配图」。
                    "media_asset_ids": [str(asset_id) for asset_id in (node.media_asset_ids or [])],
                    "source_ids": [str(source_id) for source_id in (node.source_ids or [])],
                }
                for node in self.repo.list_nodes(draft.id)
            ],
        }

    # ===== 媒体引用（给 media 删除做 409 检查） =====
    def drafts_referencing_media(
        self, asset_id: uuid.UUID, *, owner_id: uuid.UUID | None = None
    ) -> list[tuple[uuid.UUID, str]]:
        """返回引用该媒体资产的草稿 (draft_id, title)。

        传入 owner_id 时仅检查该用户本人名下草稿，既防止他人异常引用阻断作者删图，
        又杜绝 409 错误详情泄露陌生用户的私有草稿 ID 与标题。
        """
        return [
            (draft.id, draft.title)
            for draft in self.repo.list_drafts_referencing_media(asset_id, owner_id=owner_id)
        ]

    # ===== 审核/发布模块只读接口（不暴露 ORM） =====
    def get_draft_for_owner(self, *, draft_id: uuid.UUID, owner_id: uuid.UUID) -> DraftSummary:
        """按归属权取草稿摘要；不存在 404，非本人 403（与 routes 接口语义一致）。"""
        draft = self.repo.get(draft_id)
        if draft is None:
            raise NotFound("草稿不存在", code="DRAFT_NOT_FOUND")
        if draft.owner_id != owner_id:
            raise Forbidden("只能操作自己的草稿", code="DRAFT_FORBIDDEN")
        return self._draft_summary(draft)

    def get_draft_summary(self, *, draft_id: uuid.UUID) -> DraftSummary | None:
        draft = self.repo.get(draft_id)
        return self._draft_summary(draft) if draft is not None else None

    def batch_draft_summaries(
        self, draft_ids: Iterable[uuid.UUID]
    ) -> dict[uuid.UUID, DraftSummary]:
        """按草稿 id 批量取只读摘要，避免发布列表逐条查询。"""
        ids = list(dict.fromkeys(draft_ids))
        if not ids:
            return {}
        drafts = self.db.scalars(select(RouteDraft).where(RouteDraft.id.in_(ids)))
        return {draft.id: self._draft_summary(draft) for draft in drafts}

    def transition_draft_state(
        self,
        *,
        draft_id: uuid.UUID,
        from_state: str,
        to_state: str,
        expected_lock_version: int | None = None,
    ) -> DraftSummary:
        """条件 UPDATE 推草稿状态（CAS），返回更新后的只读摘要。

        审核/发布模块不再持有 RouteDraft ORM：并发下只有一个请求能改成功，
        后到者按是否带 If-Match 分别得到 412 或 409。
        """
        try:
            from_value = DraftState(from_state)
            to_value = DraftState(to_state)
        except ValueError as exc:
            raise ValidationFailed("非法的草稿状态流转", code="INVALID_DRAFT_STATE") from exc
        stmt = update(RouteDraft).where(
            RouteDraft.id == draft_id,
            RouteDraft.state == from_value,
        )
        if expected_lock_version is not None:
            stmt = stmt.where(RouteDraft.lock_version == expected_lock_version)
        result = self.db.execute(
            stmt.values(
                state=to_value,
                lock_version=RouteDraft.lock_version + 1,
                updated_at=_now(),
            )
        )
        if (result.rowcount or 0) == 0:
            if expected_lock_version is not None:
                raise PreconditionFailed("草稿已被修改，请刷新后重试", code="STALE_DRAFT_VERSION")
            raise Conflict("草稿状态已变化，请刷新后重试", code="DRAFT_STATE_CHANGED")
        draft = self.repo.get(draft_id)
        if draft is None:
            raise NotFound("草稿不存在", code="DRAFT_NOT_FOUND")
        self.db.refresh(draft)
        return self._draft_summary(draft)

    def get_version_snapshot(self, *, version_id: uuid.UUID) -> VersionSnapshot | None:
        version = self.repo.get_version(version_id)
        return self._version_snapshot(version) if version is not None else None

    def get_previous_snapshot(self, *, version_id: uuid.UUID) -> dict[str, Any] | None:
        """返回该版本之前一版的快照；首投版本必须回退草稿的 base_version_id。

        Fork 出来的草稿继承父路线快照（base_version_id），但自己的版本号从 1
        开始，不回溯 base_version_id 的话审核页看不到 diff（PR #266）。
        """
        version = self.repo.get_version(version_id)
        if version is None:
            return None
        previous = self.db.scalars(
            select(RouteVersion)
            .where(
                RouteVersion.draft_id == version.draft_id,
                RouteVersion.version_no < version.version_no,
            )
            .order_by(RouteVersion.version_no.desc())
            .limit(1)
        ).first()
        if previous is None:
            draft = self.repo.get(version.draft_id)
            if draft is not None and draft.base_version_id is not None:
                previous = self.repo.get_version(draft.base_version_id)
        if previous is None:
            return None
        snapshot = previous.snapshot if isinstance(previous.snapshot, dict) else {}
        return dict(snapshot)

    def batch_version_meta(
        self, version_ids: Iterable[uuid.UUID]
    ) -> dict[uuid.UUID, VersionSnapshot]:
        """按版本 id 批量取只读元数据，供管理端发布列表补齐标题/渠道/作者。"""
        ids = list(dict.fromkeys(version_ids))
        if not ids:
            return {}
        versions = self.db.scalars(select(RouteVersion).where(RouteVersion.id.in_(ids)))
        return {version.id: self._version_snapshot(version) for version in versions}

    def freeze_version_summary(
        self, *, draft_id: uuid.UUID, actor_id: uuid.UUID | None = None
    ) -> VersionSnapshot:
        """冻结版本并返回只读视图（moderation 提交审核用）。"""
        return self._version_snapshot(self.freeze_version(draft_id=draft_id, actor_id=actor_id))

    def bind_route_id(self, *, draft_id: uuid.UUID, version_id: uuid.UUID) -> uuid.UUID:
        """首次发布时确定性分配 route_id，并回填草稿与该草稿尚未绑定 route 的版本行。"""
        version = self.repo.get_version(version_id)
        if version is None:
            raise NotFound("版本不存在", code="VERSION_NOT_FOUND")
        draft = self.repo.get(draft_id)
        route_id = (draft.route_id if draft is not None else None) or version.route_id
        if route_id is not None:
            return route_id
        route_id = uuid.uuid5(uuid.NAMESPACE_URL, f"culturalwalk:route-draft:{version.draft_id}")
        if draft is not None:
            draft.route_id = route_id
        self.db.execute(
            update(RouteVersion)
            .where(RouteVersion.draft_id == version.draft_id, RouteVersion.route_id.is_(None))
            .values(route_id=route_id)
        )
        return route_id

    def sync_published_route_by_ids(
        self,
        *,
        route_id: uuid.UUID,
        version_id: uuid.UUID,
        draft_id: uuid.UUID | None = None,
        published_by: uuid.UUID | None = None,
    ) -> None:
        """按 id 同步稳定路线主表；moderation 不直接拿 ORM 版本/草稿对象。"""
        version = self.repo.get_version(version_id)
        if version is None:
            raise NotFound("版本不存在", code="VERSION_NOT_FOUND")
        draft = self.repo.get(draft_id if draft_id is not None else version.draft_id)
        self.sync_published_route(
            route_id=route_id,
            version=version,
            draft=draft,
            published_by=published_by,
        )

    def _draft_summary(self, draft: RouteDraft) -> DraftSummary:
        return DraftSummary(
            id=draft.id,
            owner_id=draft.owner_id,
            route_id=draft.route_id,
            title=draft.title,
            summary=draft.summary,
            channel=draft.channel,
            cover_asset_id=draft.cover_asset_id,
            theme_tags=tuple(draft.theme_tags or []),
            duration_minutes=draft.duration_minutes,
            audience=tuple(draft.audience or []),
            state=draft.state.value,
            lock_version=draft.lock_version,
            base_version_id=draft.base_version_id,
            updated_at=_as_utc(draft.updated_at),
        )

    def _version_snapshot(self, version: RouteVersion) -> VersionSnapshot:
        snapshot = version.snapshot if isinstance(version.snapshot, dict) else {}
        return VersionSnapshot(
            id=version.id,
            draft_id=version.draft_id,
            route_id=version.route_id,
            version_no=version.version_no,
            snapshot=dict(snapshot),
            content_hash=version.content_hash,
            created_by=version.created_by,
        )

    # ===== 稳定路线（发布主表） =====
    def sync_published_route(
        self,
        *,
        route_id: uuid.UUID,
        version: RouteVersion,
        draft: RouteDraft | None = None,
        published_by: uuid.UUID | None = None,
    ) -> Route:
        """发布/再发布时把 routes 主表对齐到当前版本。

        route_id 由发布流程按草稿确定性生成；同一路线换版本只移动指针，
        不新建行，旧版本快照仍留在 route_versions。调用方负责同一事务提交。
        """
        snapshot = version.snapshot if isinstance(version.snapshot, dict) else {}
        channel = _route_channel(snapshot.get("channel"), draft)
        title = _route_title(snapshot.get("title"), draft)
        summary = _route_summary(snapshot.get("summary"), draft)
        tags = _route_tags(snapshot.get("theme_tags"), draft)
        duration = snapshot.get("duration_minutes")
        if not isinstance(duration, int) or isinstance(duration, bool):
            duration = draft.duration_minutes if draft is not None else None
        if "cover_asset_id" in snapshot:
            cover_asset_id = _snapshot_uuid(snapshot.get("cover_asset_id"))
        else:
            # 历史快照没有封面键时只能回退草稿当前列，保持旧发布链路可用。
            cover_asset_id = draft.cover_asset_id if draft is not None else None
        author_id = _route_author(draft, version, published_by)
        now = _now()
        route = self.repo.get_route(route_id)
        if route is None:
            route = Route(
                id=route_id,
                slug=f"route-{route_id.hex}",
                author_id=author_id,
                channel=channel,
                title=title,
                summary=summary,
                cover_asset_id=cover_asset_id,
                theme_tags=tags,
                duration_minutes=duration,
                status=RouteStatus.PUBLISHED,
                current_version_id=version.id,
                created_at=now,
                updated_at=now,
            )
            return self.repo.add_route(route)
        route.channel = channel
        route.title = title
        route.summary = summary
        route.cover_asset_id = cover_asset_id
        route.theme_tags = tags
        route.duration_minutes = duration
        if route.author_id is None and author_id is not None:
            route.author_id = author_id
        route.status = RouteStatus.PUBLISHED
        route.current_version_id = version.id
        route.updated_at = now
        self.db.flush()
        return route

    def mark_route_unpublished(self, *, route_id: uuid.UUID) -> Route | None:
        """下线时把主表状态与指针同步掉；历史无主表行时返回 None。"""
        route = self.repo.get_route(route_id)
        if route is None:
            return None
        route.status = RouteStatus.UNPUBLISHED
        route.current_version_id = None
        route.updated_at = _now()
        self.db.flush()
        return route

    def get_public_route(self, *, route_id: uuid.UUID) -> Route:
        """公开查询的唯一入口：只认已发布且有当前版本的路线。"""
        route = self.repo.get_route(route_id)
        if (
            route is None
            or route.status is not RouteStatus.PUBLISHED
            or route.current_version_id is None
        ):
            raise NotFound("路线不存在或尚未发布", code="ROUTE_NOT_FOUND")
        return route

    def get_public_route_by_slug(self, *, slug: str) -> Route:
        route = self.repo.get_route_by_slug(slug)
        if (
            route is None
            or route.status is not RouteStatus.PUBLISHED
            or route.current_version_id is None
        ):
            raise NotFound("路线不存在或尚未发布", code="ROUTE_NOT_FOUND")
        return route

    def list_published_by_author(self, *, author_id: uuid.UUID) -> list[PublishedAuthorRoute]:
        """返回某作者当前在线（已发布且未下线）的路线摘要列表，按发布/更新时间倒序。

        供 identity 公开主页等外部模块通过服务边界只读消费，避免跨模块直查
        routes / moderation 表。
        """
        rows = self.repo.list_published_routes_by_author(author_id=author_id)
        cover_ids: list[uuid.UUID] = []
        cover_by_route: dict[uuid.UUID, uuid.UUID | None] = {}
        for route, version in rows:
            snapshot = version.snapshot if isinstance(version.snapshot, dict) else {}
            cover_id = _cover_id(route, snapshot)
            cover_by_route[route.id] = cover_id
            if cover_id is not None:
                cover_ids.append(cover_id)
        cover_urls = MediaService(self.db).get_public_urls(cover_ids)

        items: list[PublishedAuthorRoute] = []
        for route, version in rows:
            snapshot = version.snapshot if isinstance(version.snapshot, dict) else {}
            cover_id = cover_by_route.get(route.id)
            raw_title = snapshot.get("title")
            title = (
                raw_title.strip()
                if isinstance(raw_title, str) and raw_title.strip()
                else route.title
            )
            raw_summary = snapshot.get("summary")
            summary_candidate = raw_summary if isinstance(raw_summary, str) else route.summary
            summary = (
                summary_candidate
                if isinstance(summary_candidate, str) and summary_candidate
                else None
            )
            raw_tags = snapshot.get("theme_tags")
            if isinstance(raw_tags, list):
                tags = tuple(tag for tag in raw_tags if isinstance(tag, str))
            else:
                tags = tuple(tag for tag in (route.theme_tags or []) if isinstance(tag, str))
            raw_duration = snapshot.get("duration_minutes")
            if isinstance(raw_duration, int) and not isinstance(raw_duration, bool):
                duration: int | None = raw_duration
            else:
                duration = route.duration_minutes
            items.append(
                PublishedAuthorRoute(
                    route_id=route.id,
                    title=title,
                    summary=summary,
                    channel=route.channel,
                    cover_url=cover_urls.get(cover_id) if cover_id is not None else None,
                    theme_tags=tags,
                    duration_minutes=duration,
                )
            )
        return items

    # ===== 公开读路线（给 discovery 只读消费，不暴露 ORM） =====
    def list_public_route_rows(self) -> list[PublicRouteRow]:
        """返回全部已发布且有当前版本的路线摘要原料。"""
        rows = self.repo.list_public_route_rows()
        return [
            self._public_route_row(route, version, owner_id) for route, version, owner_id in rows
        ]

    def list_public_route_batch(
        self,
        *,
        sort: str,
        after: tuple[int, datetime, uuid.UUID] | None,
        limit: int,
        favorite_counts_query: Select[Any] | None = None,
    ) -> list[tuple[PublicRouteRow, int | None]]:
        """按排序游标分批返回已发布路线投影；hot 时附带 SQL 聚合的收藏数。"""
        rows = self.repo.list_public_route_batch(
            sort=sort,
            after=after,
            limit=limit,
            favorite_counts_query=favorite_counts_query,
        )
        return [
            (self._public_route_row(route, version, owner_id), favorite_count)
            for route, version, owner_id, favorite_count in rows
        ]

    def get_public_route_with_version(self, *, route_id: uuid.UUID) -> PublicRouteRow:
        """取一条已发布路线当前版本的公开投影；未发布/下线统一 404。"""
        route = self.get_public_route(route_id=route_id)
        version = (
            self.repo.get_version(route.current_version_id)
            if route.current_version_id is not None
            else None
        )
        if version is None:
            raise NotFound("路线不存在或尚未发布", code="ROUTE_NOT_FOUND")
        owner_id: uuid.UUID | None = None
        if route.author_id is None:
            draft = self.repo.get(version.draft_id)
            owner_id = draft.owner_id if draft is not None else None
        return self._public_route_row(route, version, owner_id)

    def list_versions_by_ids(
        self, *, route_id: uuid.UUID, version_ids: Iterable[uuid.UUID]
    ) -> list[PublicRouteVersion]:
        """按外部给出的版本 id 集合取公开版本历史（已过滤为曾正式发布过的版本）。"""
        ids = list(dict.fromkeys(version_ids))
        return [
            PublicRouteVersion(
                id=version.id,
                version_no=version.version_no,
                content_hash=version.content_hash,
                created_at=_as_utc(version.created_at),
                created_by=version.created_by,
            )
            for version in self.repo.list_versions_for_route(route_id, ids)
        ]

    def _public_route_row(
        self,
        route: Route,
        version: RouteVersion,
        owner_id: uuid.UUID | None,
    ) -> PublicRouteRow:
        snapshot = version.snapshot if isinstance(version.snapshot, dict) else {}
        raw_title = snapshot.get("title")
        title = (
            raw_title.strip() if isinstance(raw_title, str) and raw_title.strip() else route.title
        )
        raw_summary = snapshot.get("summary")
        summary_candidate = raw_summary if isinstance(raw_summary, str) else route.summary
        summary = (
            summary_candidate if isinstance(summary_candidate, str) and summary_candidate else None
        )
        raw_tags = snapshot.get("theme_tags")
        if isinstance(raw_tags, list):
            tags = tuple(tag for tag in raw_tags if isinstance(tag, str))
        else:
            tags = tuple(tag for tag in (route.theme_tags or []) if isinstance(tag, str))
        raw_audience = snapshot.get("audience")
        audience = (
            tuple(value for value in raw_audience if isinstance(value, str))
            if isinstance(raw_audience, list)
            else ()
        )
        raw_duration = snapshot.get("duration_minutes")
        if isinstance(raw_duration, int) and not isinstance(raw_duration, bool):
            duration: int | None = raw_duration
        else:
            duration = route.duration_minutes
        cover_id = _cover_id(route, snapshot)
        return PublicRouteRow(
            route_id=route.id,
            version_id=version.id,
            draft_id=version.draft_id,
            author_id=route.author_id or owner_id or version.created_by,
            title=title,
            summary=summary,
            channel=route.channel,
            cover_asset_id=cover_id,
            theme_tags=tags,
            audience=audience,
            duration_minutes=duration,
            snapshot=dict(snapshot),
            content_hash=version.content_hash,
            version_no=version.version_no,
            version_created_at=_as_utc(version.created_at),
            version_created_by=version.created_by,
        )

    # ===== 删除草稿 =====
    def delete(self, *, draft_id: uuid.UUID, owner_id: uuid.UUID) -> None:
        draft = self._load_owned(draft_id=draft_id, owner_id=owner_id)
        if draft.state is not DraftState.EDITING or (
            draft.route_id is not None and draft.base_version_id is None
        ):
            raise Conflict(
                "只有还在编辑中、且从未发布的草稿可以删除",
                code="DRAFT_NOT_DELETABLE",
            )
        if self.repo.has_versions(draft.id):
            # 冻结过的草稿只能归档：删了草稿会让不可变版本失去来源。
            raise Conflict(
                "草稿已冻结过版本，不能删除；请改为归档",
                code="DRAFT_HAS_VERSIONS",
            )
        self.repo.delete(draft)

    # ===== 内部 =====
    def _detail(
        self,
        draft: RouteDraft,
        *,
        places: dict[uuid.UUID, PlaceOut] | None = None,
    ) -> RouteDraftDetailOut:
        """把草稿 + 节点渲染成详情。

        places 是本次写入已经解析过的缓存，省掉重复查询；读详情时按需解析。
        地点在加入草稿之后被下线/删除的节点仍然保留，并标 place_missing——
        直接跳过会让 position 出现空洞、费用和 unknown 都漏算，作者也无从知道
        是哪一站失效了；不能 500，否则作者连替换它的机会都没有。
        """
        cache: dict[uuid.UUID, PlaceOut | None] = dict(places or {})
        catalog = CatalogService(self.db)
        nodes: list[RouteNodeOut] = []
        for node in self.repo.list_nodes(draft.id):
            place = cache.get(node.place_id)
            if place is None and node.place_id not in cache:
                try:
                    place = PlaceOut.model_validate(catalog.get_place(node.place_id))
                except NotFound:
                    place = None
                cache[node.place_id] = place
            nodes.append(
                RouteNodeOut(
                    position=node.position,
                    place=place,
                    place_missing=place is None,
                    stay_minutes=node.stay_minutes,
                    transport=node.transport,
                    note=node.note,
                    price_min=node.price_min,
                    price_max=node.price_max,
                    media_asset_ids=[uuid.UUID(raw) for raw in (node.media_asset_ids or [])],
                    source_ids=[uuid.UUID(raw) for raw in (node.source_ids or [])],
                )
            )
        base = self._to_out(draft)
        return RouteDraftDetailOut(**base.model_dump(), nodes=nodes, cost=_cost_of(nodes))

    def _cover_urls(self, drafts: Iterable[RouteDraft]) -> dict[uuid.UUID, str]:
        """批量取封面公开 URL，供列表页避免逐条查媒体造成 N+1。"""
        cover_ids = [draft.cover_asset_id for draft in drafts if draft.cover_asset_id is not None]
        if not cover_ids:
            return {}
        return MediaService(self.db).get_public_urls(cover_ids)

    def _to_out(
        self,
        draft: RouteDraft,
        cover_urls: Mapping[uuid.UUID, str] | None = None,
    ) -> RouteDraftOut:
        out = RouteDraftOut.model_validate(draft)
        cover_id = draft.cover_asset_id
        if cover_id is None:
            return out
        url = (
            cover_urls.get(cover_id)
            if cover_urls is not None
            else MediaService(self.db).get_public_url(cover_id)
        )
        if url is None:
            return out
        return out.model_copy(update={"cover_url": url})

    def _load_owned(self, *, draft_id: uuid.UUID, owner_id: uuid.UUID) -> RouteDraft:
        draft = self.repo.get(draft_id)
        if draft is None:
            raise NotFound("草稿不存在", code="DRAFT_NOT_FOUND")
        if draft.owner_id != owner_id:
            # 不是 404：草稿 ID 可能是别人分享出来的，明确告诉他无权访问更安全。
            raise Forbidden("只能操作自己的草稿", code="DRAFT_FORBIDDEN")
        return draft


def _cover_id(route: Route, snapshot: dict[str, Any]) -> uuid.UUID | None:
    """线上封面解析的唯一顺序：主表当前列优先，历史快照缺列时才回退。"""
    return route.cover_asset_id or _snapshot_uuid(snapshot.get("cover_asset_id"))


def _snapshot_uuid(raw: Any) -> uuid.UUID | None:
    """快照里的单个 UUID 字段：非法值返回 None，不让坏数据把页面变成 500。"""
    if raw is None or isinstance(raw, bool):
        return None
    if not isinstance(raw, str | uuid.UUID):
        return None
    try:
        return uuid.UUID(str(raw))
    except ValueError:
        return None


def _snapshot_int(raw: Any) -> int | None:
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    return None


def _snapshot_duration(raw: Any) -> int | None:
    value = _snapshot_int(raw)
    if value is None or value < 0 or value > 1440:
        return None
    return value


def _snapshot_audience(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    allowed = {member.value for member in Audience}
    seen: dict[str, None] = {}
    for item in raw:
        if isinstance(item, str):
            cleaned = item.strip()
            if cleaned in allowed:
                seen.setdefault(cleaned, None)
    return list(seen)


def _snapshot_id_list(raw: Any) -> list[str]:
    """快照里的 id 数组转成去重、规范化的字符串数组；坏数据跳过而不是 500。"""
    if not isinstance(raw, list):
        return []
    seen: dict[str, None] = {}
    for value in raw:
        if not isinstance(value, str | uuid.UUID):
            continue
        try:
            parsed = uuid.UUID(str(value))
        except ValueError:
            continue
        seen.setdefault(str(parsed), None)
    return list(seen)


def _nodes_from_snapshot(
    snapshot: dict[str, Any], draft_id: uuid.UUID, *, copy_media: bool = True
) -> list[RouteNode]:
    """从版本快照还原节点行；顺序以快照数组顺序为准，重排 1..N。"""
    raw_nodes = snapshot.get("nodes")
    if not isinstance(raw_nodes, list):
        return []
    nodes: list[RouteNode] = []
    for raw in raw_nodes:
        if not isinstance(raw, dict):
            continue
        place_raw = raw.get("place_id")
        if not isinstance(place_raw, str | uuid.UUID):
            continue
        try:
            place_id = uuid.UUID(str(place_raw))
        except ValueError:
            continue
        stay_raw = _snapshot_int(raw.get("stay_minutes"))
        stay_minutes = min(480, max(10, stay_raw if stay_raw is not None else 60))
        transport_raw = raw.get("transport")
        transport: TransportMode | None = None
        if isinstance(transport_raw, str):
            try:
                transport = TransportMode(transport_raw)
            except ValueError:
                transport = None
        note_raw = raw.get("note")
        note = note_raw if isinstance(note_raw, str) else None
        price_min = _snapshot_int(raw.get("price_min"))
        price_max = _snapshot_int(raw.get("price_max"))
        price_min = price_min if price_min is not None and price_min >= 0 else None
        price_max = price_max if price_max is not None and price_max >= 0 else None
        if price_min is not None and price_max is not None and price_max < price_min:
            price_max = price_min
        nodes.append(
            RouteNode(
                draft_id=draft_id,
                place_id=place_id,
                position=len(nodes) + 1,
                stay_minutes=stay_minutes,
                transport=transport,
                note=note,
                price_min=price_min,
                price_max=price_max,
                media_asset_ids=(
                    _snapshot_id_list(raw.get("media_asset_ids")) if copy_media else []
                ),
                source_ids=_snapshot_id_list(raw.get("source_ids")),
            )
        )
    return nodes


def _route_channel(raw: Any, draft: RouteDraft | None) -> str:
    if isinstance(raw, str) and raw in {"official", "user"}:
        return raw
    if draft is not None and draft.channel in {"official", "user"}:
        return draft.channel
    return "user"


def _route_title(raw: Any, draft: RouteDraft | None) -> str:
    title = raw.strip() if isinstance(raw, str) else ""
    if not title and draft is not None:
        title = (draft.title or "").strip()
    return (title or "未命名路线")[:60]


def _route_summary(raw: Any, draft: RouteDraft | None) -> str | None:
    if isinstance(raw, str):
        return raw[:300]
    if draft is not None and isinstance(draft.summary, str):
        return draft.summary[:300]
    return None


def _route_tags(raw: Any, draft: RouteDraft | None) -> list[str]:
    values = raw if isinstance(raw, list) else (draft.theme_tags if draft is not None else None)
    if not isinstance(values, list):
        return []
    return _clean_tags([value for value in values if isinstance(value, str)])


def _route_author(
    draft: RouteDraft | None, version: RouteVersion, published_by: uuid.UUID | None
) -> uuid.UUID | None:
    if draft is not None:
        return draft.owner_id
    if version.created_by is not None:
        return version.created_by
    return published_by


def _cost_of(nodes: list[RouteNodeOut]) -> CostSummaryOut:
    """按已知价格求和；缺任一端的价格算 unknown，而不是按 0 计入总额。

    把缺失当 0 会让「预算 300」的路线看起来比实际便宜，所以单独计数，
    前端可以提示「还有 N 站未填价格」。口径与 community 的公开路线共用 core.costing。
    地点失效的节点即使填过价格也按未知计：地点没了，价格不再可信。
    """
    totals = summarize_cost(
        (None, None) if node.place_missing else (node.price_min, node.price_max) for node in nodes
    )
    return CostSummaryOut(
        min_total=totals.min_total,
        max_total=totals.max_total,
        unknown_count=totals.unknown_count,
    )
