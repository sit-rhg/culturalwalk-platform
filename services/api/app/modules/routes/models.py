# 路线与版本 · ORM 模型
"""表结构以 docs/02-数据模型与状态机.md §2.3 为准。

迁移只由 P3 一人生成：alembic revision --autogenerate -m "<动词>_<对象>"
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base


def _utcnow() -> datetime:
    """时间戳由应用生成，不用数据库的 CURRENT_TIMESTAMP。

    SQLite 的 CURRENT_TIMESTAMP 只精确到秒，而游标分页按 (created_at, id)
    定位：同一秒创建的多条草稿如果时间被截断，翻页时会整页重复。
    应用侧时间带微秒，SQLite 与 PG 行为一致。
    """
    return datetime.now(UTC)


class DraftState(StrEnum):
    """草稿状态机，见 docs/02 §3.3。

    SUBMITTED_LOCKED / APPROVED_LOCKED 期间作者不能改内容；要改只能 fork
    出新草稿（RT-03 之后才有的能力）。这里只把状态存下来，流转规则由
    service 判断——状态机写在模型里，别的地方就永远不知道谁在改状态。
    """

    EDITING = "EDITING"
    SUBMITTED_LOCKED = "SUBMITTED_LOCKED"
    APPROVED_LOCKED = "APPROVED_LOCKED"
    ARCHIVED = "ARCHIVED"


def _enum_values(py_enum: type[StrEnum]) -> list[str]:
    """落库的是 value（与契约 enum 完全一致），不是 Python 成员名。"""
    return [member.value for member in py_enum]


def _stored_enum(py_enum: type[StrEnum], *, length: int) -> Enum:
    """枚举一律 VARCHAR + CHECK，不用 PG 原生 ENUM：加状态不用写迁移，SQLite 也能测。"""
    return Enum(
        py_enum,
        native_enum=False,
        length=length,
        create_constraint=True,
        validate_strings=True,
        values_callable=_enum_values,
    )


class RouteStatus(StrEnum):
    """稳定主表 routes 的状态（docs/02 §2.3）。

    它不是独立状态机：由发布记录（publications）派生，只作读取缓存，
    避免公开列表每次都要 join 发布表才能判断一条路线「现在挂没挂出去」。
    """

    DRAFT = "draft"
    PUBLISHED = "published"
    UNPUBLISHED = "unpublished"
    ARCHIVED = "archived"


class Route(Base):
    """一条路线的稳定身份：换多少版本、下线重发，route_id 都不变。

    迁 0024_route_stable_table 建表并从历史 publications 回填；后续
    #211（发布/切版/下线）、#212（Fork）、#214/#215（Discovery）都以这张表
    为入口。历史数据里若作者无法回溯（孤儿发布记录），author_id 允许为空，
    新写入路径由 service 保证非空。
    """

    __tablename__ = "routes"
    __table_args__ = (
        UniqueConstraint("slug", name="uq_routes_slug"),
        # docs/02 §5：公开列表按 (status, channel) 过滤。
        Index("ix_routes_status_channel", "status", "channel"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # 短链名；历史回填按 route_id 确定性生成 route-<32位hex>，未来编辑可改。
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    # users 属于 identity 模块：跨模块只存裸 ID，不建物理外键。
    author_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True, index=True
    )
    channel: Mapped[str] = mapped_column(
        String(10), nullable=False, default="user", server_default="user"
    )
    title: Mapped[str] = mapped_column(String(60), nullable=False)
    summary: Mapped[str | None] = mapped_column(String(300), nullable=True)
    cover_asset_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    theme_tags: Mapped[list[str]] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"),
        nullable=False,
        default=list,
        server_default=text("'[]'"),
    )
    duration_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    budget_range: Mapped[dict[str, Any] | None] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"), nullable=True
    )
    status: Mapped[RouteStatus] = mapped_column(
        _stored_enum(RouteStatus, length=16), nullable=False, default=RouteStatus.DRAFT
    )
    # 当前线上版本指针：只有 status=published 时有值；下线后清空但保留历史版本。
    current_version_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, onupdate=_utcnow
    )


class RouteDraft(Base):
    """一条路线的编辑草稿：发布前的工作区。"""

    __tablename__ = "route_drafts"
    __table_args__ = (
        # 幂等（docs/03 §1.2）：同一个作者拿同一个 Idempotency-Key 只能建出一份草稿。
        # 后到的并发请求会撞这个约束，回滚后重查拿先落库的那份。
        UniqueConstraint("owner_id", "idempotency_key", name="uq_route_drafts_owner_idempotency"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # users 表属于 identity 模块且尚未建；跨模块只存裸 ID，等 ID-01 落地再补外键。
    owner_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    # 草稿在发布前不属于任何 route；发布（RT-05）时才回填。
    route_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    title: Mapped[str] = mapped_column(String(60), nullable=False)
    summary: Mapped[str | None] = mapped_column(String(300), nullable=True)
    # 路线封面引用的媒体资产：跨模块只存裸 ID（media 模块负责 CLEAN 校验），
    # 快照会带上并参与 content_hash；公开出参由 MediaService 统一算 cover_url。
    cover_asset_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    # 契约的 RouteDraft 响应里不暴露主题/时长，但创建时收下了——发布时复制到 route。
    theme_tags: Mapped[list[str]] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"), nullable=False, default=list
    )
    duration_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 适合人群（多选标签）。和 theme_tags 一样用 JSON 数组存：筛选只做「包含」判断，
    # 没有按受众反查路线的需求，不值得为它加一张关联表。
    # server_default 必须与 0015_route_audience 迁移一致，否则 alembic check 会报漂移。
    audience: Mapped[list[str]] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"),
        nullable=False,
        default=list,
        server_default=text("'[]'"),
    )
    # 来源通道：official=平台精选（编辑自建），user=用户投稿。
    # 发现页的「来源」筛选直接读这一列，不再靠作者身份猜。
    # server_default 必须与 0011_route_channel 迁移一致，否则 alembic check 会报漂移。
    channel: Mapped[str] = mapped_column(
        String(10), nullable=False, default="user", server_default="user"
    )
    state: Mapped[DraftState] = mapped_column(
        _stored_enum(DraftState, length=20), nullable=False, default=DraftState.EDITING
    )
    # 乐观锁：每次 PATCH 成功 +1；客户端用 If-Match 带回来，不匹配 412。
    lock_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    base_version_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    # 幂等（docs/03 §1.2）。POST 用一个 key 建草稿；PATCH/PUT 的 key 历史
    # 存到 route_idempotency_records，单列只记最近一次会丢 K1，见那张表的注释。
    idempotency_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    input_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False, onupdate=_utcnow
    )

    # 节点按 position 升序读；删除草稿时级联删节点（DB 上也有 ON DELETE CASCADE）。
    nodes: Mapped[list[RouteNode]] = relationship(
        back_populates="draft",
        cascade="all, delete-orphan",
        order_by="RouteNode.position",
        passive_deletes=True,
    )


class RouteIdempotencyRecord(Base):
    """PATCH/PUT 的幂等历史：按 key 存首次响应，24h 内重放原样奉还。

    为什么单独建表：route_drafts 的单列只能记住「最近一次」的 key。用户先 K1
    再 K2，之后重试 K1 时单列已经不认识 K1，只能回 412 或把内容改回旧值。
    这张表按 (actor, draft, operation, key) 存每次写的响应快照，各 key 互不覆盖。
    """

    __tablename__ = "route_idempotency_records"
    __table_args__ = (
        UniqueConstraint(
            "actor_id",
            "draft_id",
            "operation",
            "key",
            name="uq_route_idempotency_actor_draft_op_key",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    actor_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False, index=True)
    draft_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("route_drafts.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # patch / nodes：两类写的响应形状不同，重放时按 operation 还原对应模型。
    operation: Mapped[str] = mapped_column(String(16), nullable=False)
    key: Mapped[str] = mapped_column(String(64), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    response_status: Mapped[int] = mapped_column(Integer, nullable=False, default=200)
    response_body: Mapped[dict[str, Any]] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )


class TransportMode(StrEnum):
    """节点之间的交通方式，取值与 openapi 的 RouteNodeInput.transport 一致。"""

    WALK = "walk"
    METRO = "metro"
    BUS = "bus"
    TAXI = "taxi"
    BIKE = "bike"


class Audience(StrEnum):
    """适合人群，取值与 openapi 的 Audience 一致。

    前端把它翻成中文标签展示；落库与前后端传输一律用这里的 value，
    免得「亲子」「family」两种写法各存一半，筛选时互相漏掉。
    """

    FAMILY = "family"
    STUDENT = "student"
    COUPLE = "couple"
    SENIOR = "senior"
    SOLO = "solo"
    GROUP = "group"


class RouteNode(Base):
    """草稿里的一个停靠点。

    整表替换语义（PUT /route-drafts/{id}/nodes）：客户端每次提交完整顺序，
    服务端按数组下标重排 1..N。这样「调整顺序」不需要额外的 move 接口，
    也不会出现移动过程中 position 唯一约束互相打架的问题。
    """

    __tablename__ = "route_nodes"
    __table_args__ = (
        # 同一草稿里位置唯一：整表替换保证写进来的 1..N 不重复，
        # 这条约束用来兜住「有人绕过 replace_nodes 直接插行」的 bug。
        # 它建的 (draft_id, position) 索引同时覆盖详情查询的过滤与排序，
        # 不再单独建一个重复索引（写放大没有收益）。
        UniqueConstraint("draft_id", "position", name="uq_route_nodes_draft_position"),
        CheckConstraint("position >= 1", name="ck_route_nodes_position"),
        # 与契约 RouteNodeInput.stay_minutes 的 10..480 对齐：应用层校验之外再兜一层，
        # 免得绕过 API 的脚本写进一个「停留 0 分钟」的节点。
        CheckConstraint(
            "stay_minutes >= 10 AND stay_minutes <= 480",
            name="ck_route_nodes_stay_minutes",
        ),
        CheckConstraint("price_min IS NULL OR price_min >= 0", name="ck_route_nodes_price_min"),
        CheckConstraint("price_max IS NULL OR price_max >= 0", name="ck_route_nodes_price_max"),
        CheckConstraint(
            "price_min IS NULL OR price_max IS NULL OR price_max >= price_min",
            name="ck_route_nodes_price_range",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    draft_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("route_drafts.id", ondelete="CASCADE"), nullable=False
    )
    # 地点属于 catalog 模块：跨模块只存裸 ID，不建物理外键（docs/02 §1）。
    # 存在性/是否已发布由 catalog 的 service 在写入前校验。
    place_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    # 1 起连续；由服务端按提交数组的下标重排，客户端不能自己指定。
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    stay_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    transport: Mapped[TransportMode | None] = mapped_column(
        _stored_enum(TransportMode, length=12), nullable=True
    )
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    price_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    price_max: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 节点引用的媒体资产只存 id（跨模块不建关联表/外键，docs/02 §1）。
    # 是否已扫描 clean、是否本人资产，由 media 模块在写入前核验。
    media_asset_ids: Mapped[list[str]] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"),
        nullable=False,
        default=list,
        server_default=text("'[]'"),
    )
    # 文化资料来源只存编号，公开读取时再由 catalog 解析；不要存易变化的 URL 副本。
    source_ids: Mapped[list[str]] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"),
        nullable=False,
        default=list,
        server_default=text("'[]'"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, nullable=False, onupdate=_utcnow
    )

    draft: Mapped[RouteDraft] = relationship(back_populates="nodes")


class RouteVersion(Base):
    """草稿冻结出的不可变版本（docs/02 §2.3）。

    提交审核、审批、发布引用的都是这里的 `version_id + content_hash`；
    冻结之后本行不再接受任何写入（要改内容只能 fork 新草稿）。快照存整份
    JSON，而不是引用草稿行：草稿随时会被作者改，版本必须能独立重放。
    """

    __tablename__ = "route_versions"
    __table_args__ = (
        # 同一份草稿的版本号递增；并发冻结靠它兜住，撞了重算一次。
        UniqueConstraint("draft_id", "version_no", name="uq_route_versions_draft_version_no"),
        CheckConstraint("version_no >= 1", name="ck_route_versions_version_no"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    # 发布（RT-05）前草稿没有 route_id，所以这里可空；发布时回填。
    route_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), nullable=True, index=True
    )
    # 版本来自哪份草稿。ON DELETE RESTRICT：被冻结过的草稿不允许物理删除，
    # 否则版本会变成孤儿；归档用 state=ARCHIVED，不动行。
    draft_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("route_drafts.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    version_no: Mapped[int] = mapped_column(Integer, nullable=False)
    # 整条路线的快照。PG 落 JSONB（可查询、可建 GIN），SQLite 单测退化成 JSON。
    snapshot: Mapped[dict[str, Any]] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"), nullable=False
    )
    # sha256(canonical_json(snapshot))，见 service._content_hash。
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    # 谁冻结的；跨模块裸 ID（users 表尚未建）。
    created_by: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
