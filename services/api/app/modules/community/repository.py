# 社区互动 · 数据访问
"""只写查询和落库，不写权限判断、不写业务流程。"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Select, and_, delete, func, or_, select, update
from sqlalchemy.orm import Session

from app.modules.community.models import (
    Comment,
    CommentStatus,
    CommunityIdempotencyResponse,
    Favorite,
)

# 注释型（置顶、时间倒序）游标的位置；置顶状态不是时间，core 的两字段游标装不下。
CommentPosition = tuple[bool, datetime, uuid.UUID]


class CommunityRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    # ---------- 评论 ----------

    def add_comment(self, comment: Comment) -> Comment:
        self.db.add(comment)
        return comment

    def get_comment(self, comment_id: uuid.UUID) -> Comment | None:
        return self.db.get(Comment, comment_id)

    def get_comment_by_idempotency(self, *, user_id: uuid.UUID, key: str) -> Comment | None:
        """同一用户同一个 Idempotency-Key 之前是否已经落过评论。"""
        stmt = select(Comment).where(Comment.user_id == user_id, Comment.idempotency_key == key)
        return self.db.scalars(stmt).first()

    def list_comments(
        self,
        *,
        route_id: uuid.UUID,
        after: CommentPosition | None,
        limit: int,
    ) -> list[Comment]:
        """置顶在前，其余按时间倒序；游标条件与排序键一一对应，不漏不重。"""
        stmt = select(Comment).where(
            Comment.route_id == route_id,
            Comment.status == CommentStatus.VISIBLE,
        )
        if after is not None:
            pinned, created_at, comment_id = after
            same_rank = and_(
                Comment.pinned.is_(pinned),
                or_(
                    Comment.created_at < created_at,
                    and_(
                        Comment.created_at == created_at,
                        Comment.id < comment_id,
                    ),
                ),
            )
            # 布尔列不能用 < 比较，改用「同档 + 更低档」表达置顶降序：
            # 只有 True/False 两档，游标是 True 时后面还剩同档 True 行和全部 False 行。
            if pinned:
                stmt = stmt.where(or_(same_rank, Comment.pinned.is_(False)))
            else:
                stmt = stmt.where(same_rank)
        stmt = stmt.order_by(
            Comment.pinned.desc(),
            Comment.created_at.desc(),
            Comment.id.desc(),
        )
        return list(self.db.execute(stmt.limit(limit)).scalars())

    def comment_counts(self, route_ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
        if not route_ids:
            return {}
        stmt = (
            select(Comment.route_id, func.count())
            .where(
                Comment.route_id.in_(route_ids),
                Comment.status == CommentStatus.VISIBLE,
            )
            .group_by(Comment.route_id)
        )
        return {route_id: int(total) for route_id, total in self.db.execute(stmt)}

    def unpin_others(self, *, route_id: uuid.UUID, keep_id: uuid.UUID) -> None:
        """取消该路线其他置顶项。路由「每路线最多一条置顶」靠部分唯一索引兜底，
        先批量清掉再置顶，避免单条写事务撞唯一约束。"""
        self.db.execute(
            update(Comment)
            .where(
                Comment.route_id == route_id,
                Comment.id != keep_id,
                Comment.pinned.is_(True),
            )
            .values(pinned=False)
        )

    # ---------- 收藏 ----------

    def get_favorite(self, *, user_id: uuid.UUID, route_id: uuid.UUID) -> Favorite | None:
        stmt = select(Favorite).where(
            Favorite.user_id == user_id,
            Favorite.route_id == route_id,
        )
        return self.db.execute(stmt).scalar_one_or_none()

    def add_favorite(self, favorite: Favorite) -> Favorite:
        self.db.add(favorite)
        return favorite

    def delete_favorite_cas(self, *, user_id: uuid.UUID, route_id: uuid.UUID) -> int:
        """原子条件删除收藏，避免并发重复取消收藏时触发 SQLAlchemy StaleDataError。"""
        result = self.db.execute(
            delete(Favorite).where(
                Favorite.user_id == user_id,
                Favorite.route_id == route_id,
            )
        )
        return int(getattr(result, "rowcount", 0) or 0)

    def delete_favorite(self, favorite: Favorite) -> None:
        self.db.delete(favorite)

    def favorite_counts(self, route_ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
        if not route_ids:
            return {}
        stmt = (
            select(Favorite.route_id, func.count())
            .where(Favorite.route_id.in_(route_ids))
            .group_by(Favorite.route_id)
        )
        return {route_id: int(total) for route_id, total in self.db.execute(stmt)}

    # ---------- 写操作幂等响应 ----------

    def get_idempotency_response(
        self, *, actor_id: uuid.UUID, scope: str, key: str
    ) -> CommunityIdempotencyResponse | None:
        stmt = select(CommunityIdempotencyResponse).where(
            CommunityIdempotencyResponse.actor_id == actor_id,
            CommunityIdempotencyResponse.scope == scope,
            CommunityIdempotencyResponse.key == key,
        )
        return self.db.scalars(stmt).first()

    def add_idempotency_response(
        self, record: CommunityIdempotencyResponse
    ) -> CommunityIdempotencyResponse:
        self.db.add(record)
        self.db.flush()
        return record

    def delete_idempotency_response(self, record: CommunityIdempotencyResponse) -> None:
        self.db.delete(record)
        self.db.flush()

    def purge_expired_idempotency_responses(self, *, cutoff: datetime) -> int:
        """按 created_at 索引批量清理超过 TTL 的社区幂等快照。"""
        result = self.db.execute(
            delete(CommunityIdempotencyResponse).where(
                CommunityIdempotencyResponse.created_at < cutoff
            )
        )
        return int(getattr(result, "rowcount", 0) or 0)

    def favorite_counts_map(self) -> dict[uuid.UUID, int]:
        """批量取全部路线的收藏数（首页聚合排序用）。"""
        stmt = select(Favorite.route_id, func.count()).group_by(Favorite.route_id)
        return {route_id: int(total) for route_id, total in self.db.execute(stmt)}

    def favorite_counts_query(self) -> Select[Any]:
        """收藏数聚合查询（只读），供 discovery 在已发布路线分页 SQL 中直接 join。

        收藏数据仍由本模块构造和拥有；routes 只接收现成的 SQL 聚合投影做排序，
        不 import 本模块的 models。返回的是可重复使用的 select，不执行查询。
        """
        return select(
            Favorite.route_id.label("route_id"),
            func.count().label("favorite_count"),
        ).group_by(Favorite.route_id)
