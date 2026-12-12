"""community: 社区写操作幂等响应表（pin / favorite 首次结果重放）

Revision ID: 0022_community_idempotency
Revises: 0021_route_node_sources
Create Date: 2026-12-13
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0022_community_idempotency"
down_revision: str | Sequence[str] | None = "0021_route_node_sources"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "community_idempotency_responses",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("actor_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("scope", sa.String(length=32), nullable=False),
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("response_status", sa.Integer(), nullable=False),
        sa.Column(
            "response_body",
            sa.JSON().with_variant(JSONB, "postgresql"),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "actor_id", "scope", "key", name="uq_community_idempotency_actor_scope_key"
        ),
    )
    op.create_index(
        "ix_community_idempotency_actor_id",
        "community_idempotency_responses",
        ["actor_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_community_idempotency_actor_id",
        table_name="community_idempotency_responses",
    )
    op.drop_table("community_idempotency_responses")
