# 路线与版本 · 数据访问
"""只写查询和落库，不写权限判断、不写业务流程。"""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any, cast

from sqlalchemy import Select, and_, delete, func, or_, select, text, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from app.modules.routes.models import (
    DraftState,
    Route,
    RouteDraft,
    RouteIdempotencyRecord,
    RouteNode,
    RouteStatus,
    RouteVersion,
)


class RoutesRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def add(self, draft: RouteDraft) -> RouteDraft:
        """落一行。调用方负责 commit（通常和业务写入同一个事务）。"""
        self.db.add(draft)
        self.db.flush()
        return draft

    def get(self, draft_id: uuid.UUID) -> RouteDraft | None:
        return self.db.get(RouteDraft, draft_id)

    def get_by_owner_and_key(
        self, *, owner_id: uuid.UUID, idempotency_key: str
    ) -> RouteDraft | None:
        stmt = select(RouteDraft).where(
            RouteDraft.owner_id == owner_id,
            RouteDraft.idempotency_key == idempotency_key,
        )
        return self.db.scalars(stmt).first()

    def get_route_idempotency(
        self,
        *,
        actor_id: uuid.UUID,
        draft_id: uuid.UUID,
        operation: str,
        key: str,
    ) -> RouteIdempotencyRecord | None:
        """按 (操作者, 草稿, 操作, key) 取幂等记录；没有就返回 None。"""
        stmt = select(RouteIdempotencyRecord).where(
            RouteIdempotencyRecord.actor_id == actor_id,
            RouteIdempotencyRecord.draft_id == draft_id,
            RouteIdempotencyRecord.operation == operation,
            RouteIdempotencyRecord.key == key,
        )
        return self.db.scalars(stmt).first()

    def list_by_owner(
        self,
        *,
        owner_id: uuid.UUID,
        after: tuple[datetime, uuid.UUID] | None,
        limit: int,
    ) -> list[RouteDraft]:
        """按 (created_at, id) 倒序取一页；游标定位到"上一页最后一条"之后。"""
        stmt = select(RouteDraft).where(RouteDraft.owner_id == owner_id)
        if after is not None:
            created_at, row_id = after
            # 同一秒创建多条时只比 created_at 会漏数据/重复，必须带上 id 兜底。
            stmt = stmt.where(
                or_(
                    RouteDraft.created_at < created_at,
                    and_(RouteDraft.created_at == created_at, RouteDraft.id < row_id),
                )
            )
        stmt = stmt.order_by(RouteDraft.created_at.desc(), RouteDraft.id.desc()).limit(limit)
        return list(self.db.scalars(stmt))

    def patch_cas(
        self,
        *,
        draft_id: uuid.UUID,
        expected_version: int,
        values: dict[str, Any],
    ) -> int:
        """带 lock_version 条件更新（CAS）：返回 0 表示期间被别人改过。

        不用"先读版本再写"的两步：两个请求同时通过检查时，后写的那条会
        覆盖前一条的修改，而 If-Match 的初衷正是阻止这种静默覆盖。
        """
        stmt = (
            update(RouteDraft)
            .where(
                RouteDraft.id == draft_id,
                RouteDraft.state == DraftState.EDITING,
                RouteDraft.lock_version == expected_version,
            )
            .values(**values, lock_version=RouteDraft.lock_version + 1)
        )
        result = self.db.execute(stmt)
        # session.execute 的静态类型是 Result，只有 UPDATE/DELETE 才带 rowcount。
        return cast(CursorResult[Any], result).rowcount or 0

    def delete(self, draft: RouteDraft) -> None:
        self.db.delete(draft)
        self.db.flush()

    # ===== 节点 =====
    def list_nodes(self, draft_id: uuid.UUID) -> list[RouteNode]:
        """按 position 升序；(draft_id, position) 有联合索引，过滤和排序一次走完。"""
        stmt = select(RouteNode).where(RouteNode.draft_id == draft_id).order_by(RouteNode.position)
        return list(self.db.scalars(stmt))

    def replace_nodes(self, draft_id: uuid.UUID, nodes: list[RouteNode]) -> None:
        """整表替换：先删后插。

        不用逐条 diff：顺序本身就是客户端提交的完整语义，diff 出来的中间状态
        （比如两条互换）反而要处理 position 撞车。一次 DELETE + 一批 INSERT
        在同一个事务里，读到的要么是旧顺序、要么是新顺序。
        """
        self.db.execute(delete(RouteNode).where(RouteNode.draft_id == draft_id))
        self.db.add_all(nodes)
        self.db.flush()

    # ===== 媒体引用 =====
    def list_drafts_referencing_media(
        self, asset_id: uuid.UUID, *, owner_id: uuid.UUID | None = None
    ) -> list[RouteDraft]:
        """反查引用某条媒体资产的草稿。

        route_nodes.media_asset_ids 是 JSON 数组（PG 上是 jsonb）。这里按方言分支：
        PG 用 `@>` 让 GIN 能命中，SQLite 用 json_each 展开——和 catalog 的 tag
        过滤是同一套写法。媒体删除前用它做 409 检查。
        """
        payload = json.dumps([str(asset_id)])
        bind = self.db.get_bind()
        if bind.dialect.name == "postgresql":
            condition = text("route_nodes.media_asset_ids @> CAST(:payload AS jsonb)").bindparams(
                payload=payload
            )
        else:
            condition = text(
                "EXISTS (SELECT 1 FROM json_each(route_nodes.media_asset_ids) "
                "WHERE json_each.value = :asset_id)"
            ).bindparams(asset_id=str(asset_id))
        # LEFT JOIN：封面也可能引用媒体，且封面引用不要求草稿有节点。
        stmt = (
            select(RouteDraft)
            .outerjoin(RouteNode, RouteNode.draft_id == RouteDraft.id)
            .where(or_(RouteDraft.cover_asset_id == asset_id, condition))
        )
        if owner_id is not None:
            stmt = stmt.where(RouteDraft.owner_id == owner_id)
        stmt = stmt.distinct().order_by(RouteDraft.created_at)
        return list(self.db.scalars(stmt))

    # ===== 版本 =====
    def has_versions(self, draft_id: uuid.UUID) -> bool:
        """草稿是否冻结过版本：冻结过的草稿不能物理删除（版本不可变、无孤儿）。"""
        stmt = select(RouteVersion.id).where(RouteVersion.draft_id == draft_id).limit(1)
        return self.db.scalars(stmt).first() is not None

    def next_version_no(self, draft_id: uuid.UUID) -> int:
        """下一个版本号。并发冻结会拿到同一个号，由唯一约束兜底后重算。"""
        stmt = select(func.max(RouteVersion.version_no)).where(RouteVersion.draft_id == draft_id)
        current = self.db.scalar(stmt)
        return (current or 0) + 1

    def add_version(self, version: RouteVersion) -> RouteVersion:
        self.db.add(version)
        self.db.flush()
        return version

    def get_version(self, version_id: uuid.UUID) -> RouteVersion | None:
        """按 id 取版本行；Fork 需要从当前线上版本读快照。"""
        return self.db.get(RouteVersion, version_id)

    # ===== 稳定路线 =====
    def get_route(self, route_id: uuid.UUID) -> Route | None:
        return self.db.get(Route, route_id)

    def get_route_by_slug(self, slug: str) -> Route | None:
        stmt = select(Route).where(Route.slug == slug).limit(1)
        return self.db.scalars(stmt).first()

    def add_route(self, route: Route) -> Route:
        """落一行稳定路线。调用方负责 commit（通常与发布写入同一事务）。"""
        self.db.add(route)
        self.db.flush()
        return route

    def list_public_route_rows(self) -> list[tuple[Route, RouteVersion, uuid.UUID | None]]:
        """列出全部公开路线的主表行、当前版本与其草稿属主（只读投影原料）。"""
        stmt = (
            select(Route, RouteVersion, RouteDraft.owner_id)
            .join(RouteVersion, RouteVersion.id == Route.current_version_id)
            .outerjoin(RouteDraft, RouteDraft.id == RouteVersion.draft_id)
            .where(
                Route.status == RouteStatus.PUBLISHED,
                Route.current_version_id.is_not(None),
            )
            .order_by(
                Route.updated_at.desc(),
                Route.created_at.desc(),
                Route.id.desc(),
            )
        )
        return [(route, version, owner_id) for route, version, owner_id in self.db.execute(stmt)]

    def list_public_route_batch(
        self,
        *,
        sort: str,
        after: tuple[int, datetime, uuid.UUID] | None,
        limit: int,
        favorite_counts_query: Select[Any] | None = None,
    ) -> list[tuple[Route, RouteVersion, uuid.UUID | None, int | None]]:
        """按排序游标 + limit 分批取公开路线原料。

        latest/oldest 完全在 SQL 里按 (RouteVersion.created_at, Route.id) keyset 翻页；
        hot 需要收藏数排序，收藏聚合由 community 提供现成查询（不 import 其 models），
        这里只读 join 后同样用 keyset + limit。只返回当前批次，不再全表物化。
        """
        base = (
            select(Route, RouteVersion, RouteDraft.owner_id)
            .join(RouteVersion, RouteVersion.id == Route.current_version_id)
            .outerjoin(RouteDraft, RouteDraft.id == RouteVersion.draft_id)
            .where(
                Route.status == RouteStatus.PUBLISHED,
                Route.current_version_id.is_not(None),
            )
        )
        if sort == "hot":
            if favorite_counts_query is None:
                raise ValueError("hot 排序必须提供收藏数聚合查询")
            favorites = favorite_counts_query.subquery()
            favorite_count = func.coalesce(favorites.c.favorite_count, 0)
            stmt = base.add_columns(favorite_count.label("favorite_count")).outerjoin(
                favorites, favorites.c.route_id == Route.id
            )
            if after is not None:
                after_favorite, after_at, after_route_id = after
                stmt = stmt.where(
                    or_(
                        favorite_count < after_favorite,
                        and_(
                            favorite_count == after_favorite,
                            or_(
                                RouteVersion.created_at < after_at,
                                and_(
                                    RouteVersion.created_at == after_at,
                                    Route.id < after_route_id,
                                ),
                            ),
                        ),
                    )
                )
            stmt = stmt.order_by(
                favorite_count.desc(),
                RouteVersion.created_at.desc(),
                Route.id.desc(),
            )
            rows = self.db.execute(stmt.limit(limit)).all()
            return [
                (route, version, owner_id, int(total or 0))
                for route, version, owner_id, total in rows
            ]
        if sort not in ("latest", "oldest"):
            raise ValueError(f"不支持的公开路线排序: {sort}")
        stmt = base
        if after is not None:
            _, after_at, after_route_id = after
            if sort == "oldest":
                cursor_condition = or_(
                    RouteVersion.created_at > after_at,
                    and_(
                        RouteVersion.created_at == after_at,
                        Route.id > after_route_id,
                    ),
                )
            else:
                cursor_condition = or_(
                    RouteVersion.created_at < after_at,
                    and_(
                        RouteVersion.created_at == after_at,
                        Route.id < after_route_id,
                    ),
                )
            stmt = stmt.where(cursor_condition)
        if sort == "oldest":
            stmt = stmt.order_by(RouteVersion.created_at.asc(), Route.id.asc())
        else:
            stmt = stmt.order_by(RouteVersion.created_at.desc(), Route.id.desc())
        rows = self.db.execute(stmt.limit(limit)).all()
        return [(route, version, owner_id, None) for route, version, owner_id in rows]

    def list_versions_for_route(
        self, route_id: uuid.UUID, version_ids: list[uuid.UUID]
    ) -> list[RouteVersion]:
        """按给定 id 集合取某路线下的版本行，按时间/版本号倒序。"""
        if not version_ids:
            return []
        stmt = (
            select(RouteVersion)
            .where(
                RouteVersion.route_id == route_id,
                RouteVersion.id.in_(version_ids),
            )
            .order_by(RouteVersion.created_at.desc(), RouteVersion.version_no.desc())
        )
        return list(self.db.scalars(stmt))

    def list_published_routes_by_author(
        self, *, author_id: uuid.UUID
    ) -> list[tuple[Route, RouteVersion]]:
        """按作者查当前处于已发布态的稳定路线及其线上版本，按最近发布/更新时间倒序。

        以稳定主表 routes 的 status=published 且 current_version_id 非空为准：
        未发布草稿与已下线（mark_route_unpublished 清空状态与指针）的路线均被严格排除。
        """
        stmt = (
            select(Route, RouteVersion)
            .join(RouteVersion, RouteVersion.id == Route.current_version_id)
            .where(
                Route.author_id == author_id,
                Route.status == RouteStatus.PUBLISHED,
                Route.current_version_id.is_not(None),
            )
            .order_by(
                Route.updated_at.desc(),
                Route.created_at.desc(),
                Route.id.desc(),
            )
        )
        return [(route, version) for route, version in self.db.execute(stmt)]
