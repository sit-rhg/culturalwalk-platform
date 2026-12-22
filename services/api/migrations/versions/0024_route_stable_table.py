"""routes: 新建路线稳定主表，并回填历史已发布路线（#210）

Revision ID: 0024_route_stable_table
Revises: 0023_idempotency_ttl_share
Create Date: 2026-12-20
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Connection

revision: str = "0024_route_stable_table"
down_revision: str | Sequence[str] | None = "0023_idempotency_ttl_share"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def _json_type() -> sa.types.TypeEngine[Any]:
    """与 DDL 对齐：PG 上这些列是 JSONB，回填绑定时必须按 JSONB 发送。"""
    return sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def _tables() -> dict[str, sa.TableClause]:
    """用显式列类型声明要读写的表，避免反射在 SQLite/PG 上类型不一致。"""
    return {
        "routes": sa.table(
            "routes",
            sa.column("id", sa.Uuid(as_uuid=True)),
            sa.column("slug", sa.String()),
            sa.column("author_id", sa.Uuid(as_uuid=True)),
            sa.column("channel", sa.String()),
            sa.column("title", sa.String()),
            sa.column("summary", sa.String()),
            sa.column("cover_asset_id", sa.Uuid(as_uuid=True)),
            sa.column("theme_tags", _json_type()),
            sa.column("duration_minutes", sa.Integer()),
            sa.column("budget_range", _json_type()),
            sa.column("status", sa.String()),
            sa.column("current_version_id", sa.Uuid(as_uuid=True)),
            sa.column("created_at", sa.DateTime(timezone=True)),
            sa.column("updated_at", sa.DateTime(timezone=True)),
        ),
        "publications": sa.table(
            "publications",
            sa.column("id", sa.Uuid(as_uuid=True)),
            sa.column("submission_id", sa.Uuid(as_uuid=True)),
            sa.column("route_id", sa.Uuid(as_uuid=True)),
            sa.column("version_id", sa.Uuid(as_uuid=True)),
            sa.column("state", sa.String()),
            sa.column("published_by", sa.Uuid(as_uuid=True)),
            sa.column("created_at", sa.DateTime(timezone=True)),
            sa.column("updated_at", sa.DateTime(timezone=True)),
        ),
        "route_versions": sa.table(
            "route_versions",
            sa.column("id", sa.Uuid(as_uuid=True)),
            sa.column("route_id", sa.Uuid(as_uuid=True)),
            sa.column("draft_id", sa.Uuid(as_uuid=True)),
            sa.column("snapshot", _json_type()),
            sa.column("created_by", sa.Uuid(as_uuid=True)),
        ),
        "route_drafts": sa.table(
            "route_drafts",
            sa.column("id", sa.Uuid(as_uuid=True)),
            sa.column("owner_id", sa.Uuid(as_uuid=True)),
            sa.column("route_id", sa.Uuid(as_uuid=True)),
            sa.column("title", sa.String()),
            sa.column("summary", sa.String()),
            sa.column("theme_tags", _json_type()),
            sa.column("duration_minutes", sa.Integer()),
            sa.column("channel", sa.String()),
        ),
        "submissions": sa.table(
            "submissions",
            sa.column("id", sa.Uuid(as_uuid=True)),
            sa.column("submitted_by", sa.Uuid(as_uuid=True)),
        ),
    }


def _state_of(row: Mapping[str, Any]) -> str:
    raw = row.get("state")
    return getattr(raw, "value", raw) or ""


def _as_utc(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(UTC)
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _slug_for(route_id: uuid.UUID) -> str:
    """历史路由没有 slug：按 route_id 生成确定性短链名，重复升级仍得到同一值。"""
    return f"route-{route_id.hex}"


def backfill_routes(bind: Connection) -> int:
    """从 publications 回填 routes，返回本次新插入的行数（幂等：已有行跳过）。"""
    tables = set(sa.inspect(bind).get_table_names())
    needed = {"routes", "publications", "route_versions", "route_drafts", "submissions"}
    if not needed <= tables:
        return 0

    t = _tables()
    routes, publications = t["routes"], t["publications"]
    versions, drafts, submissions = t["route_versions"], t["route_drafts"], t["submissions"]

    existing_ids = set(bind.execute(sa.select(routes.c.id)).scalars().all())
    pub_rows = list(
        bind.execute(
            sa.select(publications)
            .where(publications.c.route_id.is_not(None))
            .order_by(publications.c.created_at, publications.c.id)
        )
        .mappings()
        .all()
    )

    by_route: dict[uuid.UUID, list[Mapping[str, Any]]] = {}
    for row in pub_rows:
        route_id = row["route_id"]
        if route_id is None:
            # 历史数据里可能有 route_id 为空的旧发布记录：无法确定稳定路线，跳过。
            continue
        by_route.setdefault(route_id, []).append(row)

    version_ids = {row["version_id"] for row in pub_rows if row["version_id"] is not None}
    version_rows: list[Mapping[str, Any]] = []
    if version_ids:
        version_rows = list(
            bind.execute(sa.select(versions).where(versions.c.id.in_(list(version_ids))))
            .mappings()
            .all()
        )
    versions_by_id = {row["id"]: row for row in version_rows}

    draft_ids = {row["draft_id"] for row in version_rows if row["draft_id"] is not None}
    draft_rows: list[Mapping[str, Any]] = []
    if draft_ids:
        draft_rows = list(
            bind.execute(sa.select(drafts).where(drafts.c.id.in_(list(draft_ids)))).mappings().all()
        )
    drafts_by_id = {row["id"]: row for row in draft_rows}

    submission_ids = {row["submission_id"] for row in pub_rows if row["submission_id"] is not None}
    submission_rows: list[Mapping[str, Any]] = []
    if submission_ids:
        submission_rows = list(
            bind.execute(sa.select(submissions).where(submissions.c.id.in_(list(submission_ids))))
            .mappings()
            .all()
        )
    submissions_by_id = {row["id"]: row for row in submission_rows}

    inserted = 0
    for route_id, rows in by_route.items():
        if route_id in existing_ids:
            continue

        published = [row for row in rows if _state_of(row) == "PUBLISHED"]
        if published:
            current = published[-1]
            status = "published"
            current_version_id = current["version_id"]
        else:
            current = rows[-1]
            status = "archived" if _state_of(current) == "ARCHIVED" else "unpublished"
            current_version_id = None

        version = versions_by_id.get(current["version_id"])
        draft = drafts_by_id.get(version["draft_id"]) if version is not None else None
        snapshot = version["snapshot"] if version is not None else None
        if not isinstance(snapshot, dict):
            snapshot = {}

        title_raw = snapshot.get("title") or (draft["title"] if draft is not None else None)
        title = str(title_raw or "未命名路线")[:60]
        summary_raw = snapshot.get("summary")
        if summary_raw is None and draft is not None:
            summary_raw = draft["summary"]
        summary = str(summary_raw)[:300] if summary_raw is not None else None

        theme_tags = snapshot.get("theme_tags")
        if not isinstance(theme_tags, list):
            theme_tags = list(draft["theme_tags"] or []) if draft is not None else []
        theme_tags = [str(tag) for tag in theme_tags]

        duration = _as_int(snapshot.get("duration_minutes"))
        if duration is None and draft is not None:
            duration = _as_int(draft["duration_minutes"])

        channel = snapshot.get("channel") or (draft["channel"] if draft is not None else None)
        if channel not in {"official", "user"}:
            channel = "user"

        author_id = None
        if draft is not None and draft["owner_id"] is not None:
            author_id = draft["owner_id"]
        elif version is not None and version["created_by"] is not None:
            author_id = version["created_by"]
        else:
            submission = submissions_by_id.get(current["submission_id"])
            if submission is not None and submission["submitted_by"] is not None:
                author_id = submission["submitted_by"]
            elif current["published_by"] is not None:
                author_id = current["published_by"]

        created_values = [_as_utc(row["created_at"]) for row in rows if row["created_at"]]
        updated_values = [
            _as_utc(row["updated_at"] or row["created_at"])
            for row in rows
            if row["updated_at"] or row["created_at"]
        ]
        created_at = min(created_values) if created_values else datetime.now(UTC)
        updated_at = max(updated_values) if updated_values else created_at

        bind.execute(
            sa.insert(routes).values(
                id=route_id,
                slug=_slug_for(route_id),
                author_id=author_id,
                channel=channel,
                title=title,
                summary=summary,
                cover_asset_id=None,
                theme_tags=theme_tags,
                duration_minutes=duration,
                budget_range=None,
                status=status,
                current_version_id=current_version_id,
                created_at=created_at,
                updated_at=updated_at,
            )
        )
        inserted += 1

    # 顺手把 route_id 回填到版本与草稿：懒回填只发生在发布时，历史行可能还是空。
    version_to_route: dict[uuid.UUID, uuid.UUID] = {}
    for route_id, rows in by_route.items():
        for row in rows:
            if row["version_id"] is not None:
                version_to_route.setdefault(row["version_id"], route_id)
    for version in version_rows:
        route_id = version_to_route.get(version["id"])
        if route_id is None or version["route_id"] is not None:
            continue
        bind.execute(
            sa.update(versions)
            .where(versions.c.id == version["id"], versions.c.route_id.is_(None))
            .values(route_id=route_id)
        )
        draft_id = version["draft_id"]
        if draft_id is not None:
            bind.execute(
                sa.update(drafts)
                .where(drafts.c.id == draft_id, drafts.c.route_id.is_(None))
                .values(route_id=route_id)
            )
    return inserted


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "routes" not in set(inspector.get_table_names()):
        op.create_table(
            "routes",
            sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
            sa.Column("slug", sa.String(length=64), nullable=False),
            sa.Column("author_id", sa.Uuid(as_uuid=True), nullable=True),
            sa.Column("channel", sa.String(length=10), nullable=False, server_default="user"),
            sa.Column("title", sa.String(length=60), nullable=False),
            sa.Column("summary", sa.String(length=300), nullable=True),
            sa.Column("cover_asset_id", sa.Uuid(as_uuid=True), nullable=True),
            sa.Column(
                "theme_tags",
                sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
                nullable=False,
                server_default=sa.text("'[]'"),
            ),
            sa.Column("duration_minutes", sa.Integer(), nullable=True),
            sa.Column(
                "budget_range",
                sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
                nullable=True,
            ),
            sa.Column(
                "status",
                sa.Enum(
                    "draft",
                    "published",
                    "unpublished",
                    "archived",
                    name="routestatus",
                    native_enum=False,
                    create_constraint=True,
                    length=16,
                ),
                nullable=False,
            ),
            sa.Column("current_version_id", sa.Uuid(as_uuid=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("slug", name="uq_routes_slug"),
        )
        op.create_index("ix_routes_author_id", "routes", ["author_id"], unique=False)
        op.create_index("ix_routes_status_channel", "routes", ["status", "channel"], unique=False)

    backfill_routes(bind)


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "routes" not in set(inspector.get_table_names()):
        return
    index_names = {index["name"] for index in inspector.get_indexes("routes")}
    if "ix_routes_status_channel" in index_names:
        op.drop_index("ix_routes_status_channel", table_name="routes")
    if "ix_routes_author_id" in index_names:
        op.drop_index("ix_routes_author_id", table_name="routes")
    op.drop_table("routes")
