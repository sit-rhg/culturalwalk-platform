# 媒体资源 · 数据访问
"""只写查询和落库，不写权限判断、不写业务流程。"""

from __future__ import annotations

import uuid
from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.media.models import MediaAsset, MediaZone, ScanState


class MediaRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def add(self, asset: MediaAsset) -> MediaAsset:
        self.db.add(asset)
        self.db.flush()
        return asset

    def get(self, media_id: uuid.UUID) -> MediaAsset | None:
        """默认只返回未删除的资产：软删之后对读接口等价于不存在。"""
        stmt = select(MediaAsset).where(
            MediaAsset.id == media_id,
            MediaAsset.deleted_at.is_(None),
        )
        return self.db.scalar(stmt)

    def list_by_ids(self, media_ids: Iterable[uuid.UUID]) -> list[MediaAsset]:
        """批量取未删除资产，供公开 URL 映射等列表场景避免 N+1。"""
        ids = list(dict.fromkeys(media_ids))
        if not ids:
            return []
        stmt = select(MediaAsset).where(
            MediaAsset.id.in_(ids),
            MediaAsset.deleted_at.is_(None),
        )
        return list(self.db.scalars(stmt))

    def get_by_idempotency_key(
        self, *, owner_id: uuid.UUID, idempotency_key: str
    ) -> MediaAsset | None:
        """同一上传者 + 同一幂等键只对应一条资产；重放时直接返回它。"""
        stmt = select(MediaAsset).where(
            MediaAsset.owner_id == owner_id,
            MediaAsset.idempotency_key == idempotency_key,
            MediaAsset.deleted_at.is_(None),
        )
        return self.db.scalar(stmt)

    def get_by_object_key(self, object_key: str) -> MediaAsset | None:
        """上传接口从签名票据里的 key 反查资产；软删与否都返回，由 service 判定。"""
        stmt = select(MediaAsset).where(MediaAsset.object_key == object_key)
        return self.db.scalar(stmt)

    def get_deleted_by_idempotency_key(
        self, *, owner_id: uuid.UUID, idempotency_key: str
    ) -> MediaAsset | None:
        """找被软删的同键资产。

        唯一约束 `(owner_id, idempotency_key)` 不随 deleted_at 释放，
        所以重放一个已删资产的键必须在这里拦下，否则直插会撞约束变成 500。
        """
        stmt = select(MediaAsset).where(
            MediaAsset.owner_id == owner_id,
            MediaAsset.idempotency_key == idempotency_key,
            MediaAsset.deleted_at.is_not(None),
        )
        return self.db.scalar(stmt)

    def list_scanning(self, limit: int, *, claim: bool = False) -> list[MediaAsset]:
        """待扫描队列：已确认上传（scanning）且仍在隔离区的资产，先到先扫。

        按 (updated_at, created_at, id) 排序：暂时失败的资产会把 updated_at 推后，
        自然轮转到队尾给其他资产让路。Postgres 上 claim=True 使用
        FOR UPDATE SKIP LOCKED 防止多 worker 同时扫同一条；SQLite 单写者保留单 worker 约定。
        """
        stmt = (
            select(MediaAsset)
            .where(
                MediaAsset.scan_state == ScanState.SCANNING,
                MediaAsset.zone == MediaZone.QUARANTINE,
                MediaAsset.deleted_at.is_(None),
            )
            .order_by(MediaAsset.updated_at.asc(), MediaAsset.created_at.asc(), MediaAsset.id.asc())
            .limit(limit)
        )
        if claim and self.db.get_bind().dialect.name != "sqlite":
            stmt = stmt.with_for_update(skip_locked=True)
        return list(self.db.scalars(stmt))
