# 地点与文化资料 · 数据访问
"""只写查询和落库，不写权限判断、不写业务流程。"""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import and_, literal, or_, select, text
from sqlalchemy.orm import Session, lazyload

from app.modules.catalog.models import (
    FactConfidence,
    IdempotencyRecord,
    Place,
    PlaceFact,
    PlaceSource,
    PlaceStatus,
)


def _escape_like(value: str) -> str:
    """q 是用户输入，% 和 _ 必须当普通字符，否则一次查询能把整张表捞出来。"""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class CatalogRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def list_places(
        self,
        *,
        q: str | None,
        district: str | None,
        tag: str | None,
        after: tuple[datetime, uuid.UUID] | None,
        limit: int,
    ) -> list[Place]:
        """按 (created_at, id) 倒序取一页；after 为上一页最后一条的位置。"""
        # 列表用不到 facts：把 selectin 拉回默认 lazy，省掉那次额外查询；
        # 详情接口走 db.get()，facts/source 照常按 relationship 配置加载。
        #
        # 公开读接口只给已发布：草稿点位不能出现在列表里（必读1 §5 第 9 条）。
        stmt = (
            select(Place).options(lazyload(Place.facts)).where(Place.status == PlaceStatus.VERIFIED)
        )
        if q:
            pattern = f"%{_escape_like(q)}%"
            stmt = stmt.where(
                or_(
                    Place.name.ilike(pattern, escape="\\"),
                    Place.alias.ilike(pattern, escape="\\"),
                    Place.summary.ilike(pattern, escape="\\"),
                )
            )
        if district:
            stmt = stmt.where(Place.district == district)
        if tag:
            stmt = stmt.where(self._tag_condition(tag))
        if after is not None:
            created_at, place_id = after
            # 不用行值比较，保证 SQLite（本地/CI 测试）与 PostgreSQL 行为一致
            stmt = stmt.where(
                or_(
                    Place.created_at < created_at,
                    and_(Place.created_at == created_at, Place.id < place_id),
                )
            )
        stmt = stmt.order_by(Place.created_at.desc(), Place.id.desc()).limit(limit)
        return list(self.db.scalars(stmt))

    def get_place(self, place_id: uuid.UUID) -> Place | None:
        return self.db.get(Place, place_id)

    def list_verified_places(self) -> list[Place]:
        """按录入顺序返回全部已核验点位（随默认 relationship 加载 facts 与 source）。"""
        stmt = (
            select(Place)
            .where(Place.status == PlaceStatus.VERIFIED)
            .order_by(Place.created_at, Place.id)
        )
        return list(self.db.scalars(stmt))

    def place_names(self, place_ids: list[uuid.UUID]) -> dict[str, str]:
        """批量取地名。不过滤 status：审核要对比的草稿点位可能还没 VERIFIED。"""
        if not place_ids:
            return {}
        stmt = select(Place.id, Place.name).where(Place.id.in_(place_ids))
        return {str(row.id): row.name for row in self.db.execute(stmt)}

    def get_fact(self, fact_id: uuid.UUID) -> PlaceFact | None:
        return self.db.get(PlaceFact, fact_id)

    def get_idempotency(
        self, *, actor_id: uuid.UUID, scope: str, key: str
    ) -> IdempotencyRecord | None:
        """按 (发起人, 端点, key) 找首次记录；key 是客户端给的，不能跨人复用。"""
        stmt = select(IdempotencyRecord).where(
            IdempotencyRecord.actor_id == actor_id,
            IdempotencyRecord.scope == scope,
            IdempotencyRecord.key == key,
        )
        return self.db.scalars(stmt).first()

    def add_place(self, place: Place) -> Place:
        self.db.add(place)
        self.db.flush()
        return place

    def add_source(self, source: PlaceSource) -> PlaceSource:
        self.db.add(source)
        self.db.flush()
        return source

    def find_source(self, *, title: str, url: str | None) -> PlaceSource | None:
        """同一条来源复用同一行：标题相同、URL 相同（都没有 URL 也算相同）。

        以前每补一条 fact 就新插一条 place_sources，同一本书补三条资料就是三行，
        「这条来源被多少点位引用」这种问题直接算不出来（D7）。
        """
        condition = PlaceSource.title == title
        if url is None:
            condition = and_(condition, PlaceSource.url.is_(None))
        else:
            condition = and_(condition, PlaceSource.url == url)
        return self.db.scalars(select(PlaceSource).where(condition).limit(1)).first()

    def add_fact(self, fact: PlaceFact) -> PlaceFact:
        self.db.add(fact)
        self.db.flush()
        return fact

    def delete_fact(self, fact: PlaceFact) -> None:
        """删除单条线索（不级联删可能被其他事实复用的 PlaceSource）。"""
        self.db.delete(fact)
        self.db.flush()

    def list_facts_for_moderation(
        self,
        *,
        confidences: Sequence[FactConfidence],
        q: str | None,
        after: tuple[datetime, uuid.UUID] | None,
        limit: int,
    ) -> list[tuple[PlaceFact, Place]]:
        """后台线索分页查询：按 (created_at, id) 倒序返回 (fact, place)。"""
        stmt = (
            select(PlaceFact, Place)
            .join(Place, PlaceFact.place_id == Place.id)
            .outerjoin(PlaceSource, PlaceFact.source_id == PlaceSource.id)
            .where(PlaceFact.confidence.in_(list(confidences)))
        )
        if q:
            pattern = f"%{_escape_like(q)}%"
            stmt = stmt.where(
                or_(
                    Place.name.ilike(pattern, escape="\\"),
                    PlaceFact.claim.ilike(pattern, escape="\\"),
                    PlaceSource.title.ilike(pattern, escape="\\"),
                )
            )
        if after is not None:
            created_at, fact_id = after
            if self.db.get_bind().dialect.name == "sqlite":
                # SQLite 里 server_default=func.now() 不带微秒而 SQLAlchemy 绑参默认补 .000000，
                # 字符串比较会把整秒行判为严格小于游标导致第二页整页重复（见 RT-01）。
                utc_dt = created_at.astimezone(UTC) if created_at.tzinfo else created_at
                cursor_text = (
                    utc_dt.strftime("%Y-%m-%d %H:%M:%S.%f")
                    if utc_dt.microsecond
                    else utc_dt.strftime("%Y-%m-%d %H:%M:%S")
                )
                cursor_val = literal(cursor_text)
            else:
                cursor_val = created_at
            stmt = stmt.where(
                or_(
                    PlaceFact.created_at < cursor_val,
                    and_(PlaceFact.created_at == cursor_val, PlaceFact.id < fact_id),
                )
            )
        stmt = stmt.order_by(PlaceFact.created_at.desc(), PlaceFact.id.desc()).limit(limit)
        return [(row[0], row[1]) for row in self.db.execute(stmt).all()]

    def _tag_condition(self, tag: str):
        """`?tag=` 的方言分支：两边存的都是 JSON 数组，但过滤语法不通用。

        - PostgreSQL：culture_tags 是 jsonb，用 `@>` 走 models 里建好的 GIN 索引；
        - SQLite：没有 jsonb，用 json_each 展开数组（Python 自带 SQLite 已编译 JSON1）。

        注意不能写 `Place.culture_tags.contains([tag])`：SQLAlchemy 会生成
        `LIKE '%' || :param::JSONB || '%'`，psycopg 在绑定时直接报 InvalidTextRepresentation。
        """
        if self.db.get_bind().dialect.name == "postgresql":
            return text("places.culture_tags @> CAST(:tags AS jsonb)").bindparams(
                tags=json.dumps([tag], ensure_ascii=False)
            )
        return text(
            "EXISTS (SELECT 1 FROM json_each(places.culture_tags) WHERE json_each.value = :tag)"
        ).bindparams(tag=tag)
