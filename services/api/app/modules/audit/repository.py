# 审计 · 数据访问
"""只写查询和落库，不写权限判断、不写业务流程。

**没有任何 update / delete 方法**——审计表只追加，这是契约不是习惯。
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime

from sqlalchemy import Select, func, select, tuple_
from sqlalchemy.orm import Session

from app.modules.audit.models import AuditLog


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class AuditRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def add(self, row: AuditLog) -> AuditLog:
        """落一行。调用方负责 commit（通常和业务写入同一个事务）。"""
        self.db.add(row)
        self.db.flush()
        return row

    def page(
        self,
        *,
        object_type: str | None = None,
        object_id: str | None = None,
        actor_id: str | None = None,
        action: str | None = None,
        after: tuple[datetime, str] | None = None,
        limit: int = 20,
    ) -> tuple[list[AuditLog], bool]:
        """按 (created_at, id) 倒序取一页，返回 (行, 是否还有下一页)。"""
        stmt: Select[tuple[AuditLog]] = select(AuditLog)

        if object_type:
            stmt = stmt.where(AuditLog.object_type == object_type)
        if object_id:
            stmt = stmt.where(AuditLog.object_id == object_id)
        if actor_id:
            stmt = stmt.where(AuditLog.actor_id == actor_id)
        if action:
            stmt = stmt.where(AuditLog.action == action)
        if after is not None:
            stmt = stmt.where(tuple_(AuditLog.created_at, AuditLog.id) < tuple_(*after))

        stmt = stmt.order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).limit(limit + 1)
        rows = list(self.db.scalars(stmt).all())
        return rows[:limit], len(rows) > limit

    def list_by_object_ids(
        self,
        *,
        object_type: str,
        object_ids: Iterable[str],
        actions: Iterable[str],
    ) -> list[AuditLog]:
        """按对象集合与动作集合批量取审计（最新在前），避免上层列表回填产生 N+1。"""
        id_list = list(dict.fromkeys(object_ids))
        action_list = list(dict.fromkeys(actions))
        if not id_list or not action_list:
            return []
        stmt = (
            select(AuditLog)
            .where(
                AuditLog.object_type == object_type,
                AuditLog.object_id.in_(id_list),
                AuditLog.action.in_(action_list),
            )
            .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        )
        return list(self.db.scalars(stmt).all())

    def latest_object_ids_by_actor(
        self,
        *,
        object_type: str,
        actions: Iterable[str],
        q: str,
    ) -> list[str]:
        """返回最新一条指定动作的 actor 标签命中 q 的对象 id。

        同一对象只取 (created_at, id) 最新的一条；actor 标签优先 actor_username，
        为空时回退 actor_id，与列表展示的 submitted_by 语义保持一致。
        """
        action_list = list(dict.fromkeys(actions))
        if not action_list or not q:
            return []
        pattern = f"%{_escape_like(q)}%"
        actor_label = func.coalesce(func.nullif(AuditLog.actor_username, ""), AuditLog.actor_id)
        ranked = (
            select(
                AuditLog.object_id.label("object_id"),
                actor_label.label("actor_label"),
                func.row_number()
                .over(
                    partition_by=AuditLog.object_id,
                    order_by=(AuditLog.created_at.desc(), AuditLog.id.desc()),
                )
                .label("rank"),
            )
            .where(
                AuditLog.object_type == object_type,
                AuditLog.action.in_(action_list),
                # 列表回填会跳过没有 actor 标签的行，取更早的非空提交人。
                actor_label.is_not(None),
                actor_label != "",
            )
            .subquery()
        )
        stmt = select(ranked.c.object_id).where(
            ranked.c.rank == 1,
            ranked.c.actor_label.ilike(pattern, escape="\\"),
        )
        return list(self.db.scalars(stmt).all())
