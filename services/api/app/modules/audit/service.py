# 审计 · 业务规则
"""本模块唯一允许写业务判断的地方。router 不许写 if/else 业务逻辑。

拥有数据：AuditLog
明确不做：业务状态变更

对外只有两个能力：
- `write(...)`：其他模块在**自己的事务里**显式记一条审计（不做隐式事件钩子，谁记的必须一眼可见）
- `page(...)`：管理员分页查询
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.core.pagination import decode_payload, encode_payload
from app.modules.audit.models import AuditLog
from app.modules.audit.repository import AuditRepository
from app.modules.audit.schemas import ActorOut, AuditLogOut, AuditPageOut

DEFAULT_LIMIT = 20
MAX_LIMIT = 50


def _as_utc(value: datetime) -> datetime:
    """SQLite 取回来是 naive，统一按 UTC 解释，避免游标比较时炸。"""
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def encode_cursor(row: AuditLog) -> str:
    """游标复用 core.pagination：坏游标的错误码与其它列表必须一致（INVALID_CURSOR/400）。"""
    return encode_payload({"c": _as_utc(row.created_at).isoformat(), "i": row.id})


def decode_cursor(cursor: str) -> tuple[datetime, str]:
    data = decode_payload(cursor)
    try:
        created = datetime.fromisoformat(str(data["c"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise AppError("分页游标无效", code="INVALID_CURSOR") from exc
    row_id = data.get("i")
    if not isinstance(row_id, str) or not row_id:
        raise AppError("分页游标无效", code="INVALID_CURSOR")
    return created, row_id


class AuditService:
    """依赖注入的官方入口；外部模块只能通过它访问本模块能力。"""

    def __init__(self, db: Session) -> None:
        self.db = db
        self.repo = AuditRepository(db)

    # ---------- 写 ----------

    def write(
        self,
        *,
        action: str,
        object_type: str,
        object_id: str,
        actor_id: str | None = None,
        actor_username: str | None = None,
        before_hash: str | None = None,
        after_hash: str | None = None,
        reason: str | None = None,
        request_id: str | None = None,
        ip_hash: str | None = None,
        created_at: datetime | None = None,
    ) -> AuditLog:
        """追加一条审计。不 commit，跟随调用方的事务一起提交或回滚。

        created_at 一般不传（默认取当前时间）；回放历史数据时才显式指定。
        """
        if not action or not object_type or not object_id:
            raise ValueError("action / object_type / object_id 不能为空")
        row = AuditLog(
            actor_id=actor_id,
            actor_username=actor_username,
            action=action,
            object_type=object_type,
            object_id=object_id,
            before_hash=before_hash,
            after_hash=after_hash,
            reason=reason,
            request_id=request_id,
            ip_hash=ip_hash,
            **({"created_at": created_at} if created_at else {}),
        )
        return self.repo.add(row)

    @staticmethod
    def digest(value: Any) -> str:
        """把任意 JSON 可序列化对象压成 sha256，用来填 before_hash / after_hash。"""
        payload = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()
        return hashlib.sha256(payload).hexdigest()

    @staticmethod
    def hash_ip(ip: str | None) -> str | None:
        """IP 不落明文，只落不可逆摘要。"""
        return hashlib.sha256(ip.encode()).hexdigest() if ip else None

    # ---------- 读 ----------

    def page(
        self,
        *,
        object_type: str | None = None,
        object_id: str | None = None,
        actor_id: str | None = None,
        action: str | None = None,
        cursor: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> AuditPageOut:
        limit = max(1, min(limit, MAX_LIMIT))
        after = decode_cursor(cursor) if cursor else None
        rows, has_more = self.repo.page(
            object_type=object_type,
            object_id=object_id,
            actor_id=actor_id,
            action=action,
            after=after,
            limit=limit,
        )
        items = [_to_out(row) for row in rows]
        next_cursor = encode_cursor(rows[-1]) if has_more and rows else None
        return AuditPageOut(items=items, next_cursor=next_cursor)

    def list_by_object_ids(
        self,
        *,
        object_type: str,
        object_ids: Iterable[str],
        actions: Iterable[str],
    ) -> list[AuditLogOut]:
        """批量回查指定对象的审计记录（最新在前），供业务模块零迁移补齐审发上下文。"""
        rows = self.repo.list_by_object_ids(
            object_type=object_type,
            object_ids=object_ids,
            actions=actions,
        )
        return [_to_out(row) for row in rows]

    def match_latest_actor_object_ids(
        self,
        *,
        object_type: str,
        actions: Iterable[str],
        q: str,
    ) -> set[str]:
        """查询最新一条指定动作的 actor 标签模糊命中 q 的对象 id 集合。

        仅取每个对象最新一条审计，保证与列表展示的 submitted_by 语义一致。
        """
        keyword = q.strip()
        if not keyword:
            return set()
        return set(
            self.repo.latest_object_ids_by_actor(
                object_type=object_type,
                actions=actions,
                q=keyword,
            )
        )


def _to_out(row: AuditLog) -> AuditLogOut:
    return AuditLogOut(
        id=row.id,
        actor=ActorOut(id=row.actor_id, username=row.actor_username),
        action=row.action,
        object_type=row.object_type,
        object_id=row.object_id,
        before_hash=row.before_hash,
        after_hash=row.after_hash,
        reason=row.reason,
        created_at=_as_utc(row.created_at),
    )


def write(db: Session, **kwargs: Any) -> AuditLog:
    """模块级快捷方式：其他模块写 `audit_service.write(db, ...)` 即可。"""
    return AuditService(db).write(**kwargs)
