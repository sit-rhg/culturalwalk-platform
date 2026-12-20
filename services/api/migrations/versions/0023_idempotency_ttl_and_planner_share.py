"""idempotency: 社区幂等表补 created_at 索引，并建规划分享幂等响应表

Revision ID: 0023_idempotency_ttl_and_planner_share
Revises: 0022_community_idempotency
Create Date: 2026-12-20
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0023_idempotency_ttl_and_planner_share"
down_revision: str | Sequence[str] | None = "0022_community_idempotency"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    # 1. 给 community_idempotency_responses.created_at 补索引，支撑 24h TTL 清理扫描
    existing_community_indexes = {
        idx["name"] for idx in inspector.get_indexes("community_idempotency_responses")
    }
    if "ix_community_idempotency_created_at" not in existing_community_indexes:
        op.create_index(
            "ix_community_idempotency_created_at",
            "community_idempotency_responses",
            ["created_at"],
        )

    # 2. 为 planner 写操作（POST /plans/{id}/share）建独立幂等响应快照表
    existing_tables = set(inspector.get_table_names())
    if "planner_idempotency_responses" not in existing_tables:
        op.create_table(
            "planner_idempotency_responses",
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
                "actor_id", "scope", "key", name="uq_planner_idempotency_actor_scope_key"
            ),
        )
        op.create_index(
            "ix_planner_idempotency_actor_id",
            "planner_idempotency_responses",
            ["actor_id"],
        )
        op.create_index(
            "ix_planner_idempotency_created_at",
            "planner_idempotency_responses",
            ["created_at"],
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if "planner_idempotency_responses" in set(inspector.get_table_names()):
        op.drop_index(
            "ix_planner_idempotency_created_at",
            table_name="planner_idempotency_responses",
        )
        op.drop_index(
            "ix_planner_idempotency_actor_id",
            table_name="planner_idempotency_responses",
        )
        op.drop_table("planner_idempotency_responses")

    existing_community_indexes = {
        idx["name"] for idx in inspector.get_indexes("community_idempotency_responses")
    }
    if "ix_community_idempotency_created_at" in existing_community_indexes:
        op.drop_index(
            "ix_community_idempotency_created_at",
            table_name="community_idempotency_responses",
        )
