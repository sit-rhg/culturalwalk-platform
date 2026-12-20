# 身份与会话 · 数据访问
"""只写查询和落库，不写权限判断、不写业务流程。"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, cast

from sqlalchemy import func, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from app.modules.identity.models import Session as LoginSession
from app.modules.identity.models import User


class IdentityRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def get_user_by_username(self, username: str) -> User | None:
        """按小写比较，正好命中 uq_users_username_lower 这个函数唯一索引。"""
        stmt = select(User).where(func.lower(User.username) == username.lower())
        return self.db.scalar(stmt)

    def get_user_by_email(self, email: str) -> User | None:
        """按小写比较，命中 uq_users_email_lower；邮箱重复要和用户名重复分开报。"""
        stmt = select(User).where(func.lower(User.email) == email.lower())
        return self.db.scalar(stmt)

    def get_user(self, user_id: uuid.UUID) -> User | None:
        return self.db.get(User, user_id)

    def add_user(self, user: User) -> User:
        self.db.add(user)
        self.db.flush()
        return user

    def add_session(self, session: LoginSession) -> LoginSession:
        self.db.add(session)
        self.db.flush()
        return session

    def get_session(self, session_id: uuid.UUID) -> LoginSession | None:
        return self.db.get(LoginSession, session_id)

    def revoke(self, session: LoginSession, when: datetime) -> None:
        session.revoked_at = when
        self.db.flush()

    def revoke_if_active(
        self,
        session_id: uuid.UUID,
        when: datetime,
        *,
        user_id: uuid.UUID | None = None,
    ) -> bool:
        """条件更新式撤销：撤销与"判断还没撤销"在同一条 SQL 里完成。

        轮换 refresh 或并发登出时若沿用"读出来 → 判 revoked_at 为空 → 写回"，
        两个并发请求可能都读到空、都写回（导致换出双会话或写双条登出审计）。
        这里把判断下沉到 WHERE revoked_at IS NULL：只有真正改到行的那次返回 True，
        另一个请求 rowcount=0，并发安全由数据库行锁与语句级原子性保证。
        """
        conditions = [LoginSession.id == session_id, LoginSession.revoked_at.is_(None)]
        if user_id is not None:
            conditions.append(LoginSession.user_id == user_id)
        stmt = (
            update(LoginSession)
            .where(*conditions)
            .values(revoked_at=when)
            .execution_options(synchronize_session="evaluate")
        )
        result = cast(CursorResult[Any], self.db.execute(stmt))
        return result.rowcount == 1

    def replace_refresh_hash(self, session_id: uuid.UUID, new_hash: str) -> None:
        """轮换后让旧摘要失效：这枚 refresh 再来时就等同于「摘要对不上」。"""
        stmt = (
            update(LoginSession)
            .where(LoginSession.id == session_id)
            .values(refresh_hash=new_hash)
            .execution_options(synchronize_session=False)
        )
        self.db.execute(stmt)

    def revoke_all_for_user(self, user_id: uuid.UUID, when: datetime) -> int:
        """原子条件批量撤销未撤销的会话，重复调用幂等且返回实际撤销数。"""
        stmt = (
            update(LoginSession)
            .where(LoginSession.user_id == user_id, LoginSession.revoked_at.is_(None))
            .values(revoked_at=when)
            .execution_options(synchronize_session="evaluate")
        )
        result = cast(CursorResult[Any], self.db.execute(stmt))
        return result.rowcount or 0
