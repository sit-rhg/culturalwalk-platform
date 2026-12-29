"""routes: 草稿增加可选封面媒体编号（#208 / v1.1 M1）

Revision ID: 0025_route_draft_cover
Revises: 0024_route_stable_table
Create Date: 2026-12-22

封面与节点媒体一样只存裸 UUID、不建跨模块物理外键；存量草稿默认 NULL。
只加可空列，降级时移除该列，不改动任何旧迁移。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0025_route_draft_cover"
down_revision: str | Sequence[str] | None = "0024_route_stable_table"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("route_drafts") as batch_op:
        batch_op.add_column(sa.Column("cover_asset_id", sa.Uuid(as_uuid=True), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("route_drafts") as batch_op:
        batch_op.drop_column("cover_asset_id")
