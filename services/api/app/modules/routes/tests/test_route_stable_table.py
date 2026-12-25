"""#210：routes 稳定主表与历史发布回填。

迁移测试在真实 sqlite 文件上跑 `alembic upgrade`（不是 create_all），
先升到 0023 灌历史发布记录，再升到 head 验证回填结果与幂等。
"""

from __future__ import annotations

import importlib.util
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.core import config as app_config
from app.core.db import Base
from app.modules.moderation.models import PublicationState, SubmissionState
from app.modules.routes.models import (
    DraftState,
    Route,
    RouteDraft,
    RouteStatus,
    RouteVersion,
)

API_DIR = Path(__file__).resolve().parents[4]
MIGRATIONS_DIR = API_DIR / "migrations"
MIGRATION_0024 = MIGRATIONS_DIR / "versions" / "0024_route_stable_table.py"
BASE_REVISION = "0023_idempotency_ttl_share"


def _config(url: str) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


def _load_migration_0024() -> ModuleType:
    spec = importlib.util.spec_from_file_location("mig_0024_route_stable_table", MIGRATION_0024)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_backfill_declarations_use_jsonb_on_postgres() -> None:
    module = _load_migration_0024()
    tables = module._tables()
    pg_dialect = postgresql.dialect()
    for table_name, column_name in (
        ("routes", "theme_tags"),
        ("routes", "budget_range"),
        ("route_versions", "snapshot"),
        ("route_drafts", "theme_tags"),
    ):
        column_type = tables[table_name].c[column_name].type
        assert isinstance(column_type.dialect_impl(pg_dialect), postgresql.JSONB)


@pytest.fixture()
def base_engine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Engine, str]]:
    """升到 0023（上一版本），返回 engine 与未转义的连接串。"""
    url = f"sqlite:///{(tmp_path / 'routes_migration.db').as_posix()}"
    monkeypatch.setattr(app_config.settings, "database_url", url)
    command.upgrade(_config(url), BASE_REVISION)
    engine = create_engine(url)
    try:
        yield engine, url
    finally:
        engine.dispose()


def _seed_publication(
    session: Session,
    *,
    route_id: uuid.UUID,
    author_id: uuid.UUID,
    title: str,
    summary: str,
    theme_tags: list[str],
    duration: int,
    channel: str,
    state: PublicationState,
    version_no: int = 1,
) -> tuple[SimpleNamespace, SimpleNamespace, SimpleNamespace]:
    # 这一用例要在 0023（尚无 route_drafts.cover_asset_id）上灌历史数据，
    # 不能用当前 ORM 模型 insert，否则会带上 0025 才加的列；这里用 Core 表
    # 只写当时存在的列，后续升级到 head 后再用 ORM 读出来校验。
    now = datetime.now(UTC)
    draft_id = uuid.uuid4()
    version_id = uuid.uuid4()
    submission_id = uuid.uuid4()
    publication_id = uuid.uuid4()
    drafts = sa.table(
        "route_drafts",
        sa.column("id", sa.Uuid(as_uuid=True)),
        sa.column("owner_id", sa.Uuid(as_uuid=True)),
        sa.column("route_id", sa.Uuid(as_uuid=True)),
        sa.column("title", sa.String()),
        sa.column("summary", sa.String()),
        sa.column("theme_tags", sa.JSON()),
        sa.column("duration_minutes", sa.Integer()),
        sa.column("audience", sa.JSON()),
        sa.column("channel", sa.String()),
        sa.column("state", sa.String()),
        sa.column("lock_version", sa.Integer()),
        sa.column("base_version_id", sa.Uuid(as_uuid=True)),
        sa.column("idempotency_key", sa.String()),
        sa.column("input_hash", sa.String()),
        sa.column("created_at", sa.DateTime(timezone=True)),
        sa.column("updated_at", sa.DateTime(timezone=True)),
    )
    versions = sa.table(
        "route_versions",
        sa.column("id", sa.Uuid(as_uuid=True)),
        sa.column("route_id", sa.Uuid(as_uuid=True)),
        sa.column("draft_id", sa.Uuid(as_uuid=True)),
        sa.column("version_no", sa.Integer()),
        sa.column("snapshot", sa.JSON()),
        sa.column("content_hash", sa.String()),
        sa.column("created_by", sa.Uuid(as_uuid=True)),
        sa.column("created_at", sa.DateTime(timezone=True)),
    )
    submissions = sa.table(
        "submissions",
        sa.column("id", sa.Uuid(as_uuid=True)),
        sa.column("draft_id", sa.Uuid(as_uuid=True)),
        sa.column("route_id", sa.Uuid(as_uuid=True)),
        sa.column("version_id", sa.Uuid(as_uuid=True)),
        sa.column("content_hash", sa.String()),
        sa.column("submitted_by", sa.Uuid(as_uuid=True)),
        sa.column("state", sa.String()),
        sa.column("created_at", sa.DateTime(timezone=True)),
        sa.column("updated_at", sa.DateTime(timezone=True)),
    )
    publications = sa.table(
        "publications",
        sa.column("id", sa.Uuid(as_uuid=True)),
        sa.column("submission_id", sa.Uuid(as_uuid=True)),
        sa.column("route_id", sa.Uuid(as_uuid=True)),
        sa.column("version_id", sa.Uuid(as_uuid=True)),
        sa.column("content_hash", sa.String()),
        sa.column("state", sa.String()),
        sa.column("published_by", sa.Uuid(as_uuid=True)),
        sa.column("published_at", sa.DateTime(timezone=True)),
        sa.column("created_at", sa.DateTime(timezone=True)),
        sa.column("updated_at", sa.DateTime(timezone=True)),
    )
    snapshot = {
        "channel": channel,
        "title": title,
        "summary": summary,
        "theme_tags": theme_tags,
        "duration_minutes": duration,
        "nodes": [],
    }
    session.execute(
        sa.insert(drafts).values(
            id=draft_id,
            owner_id=author_id,
            route_id=None,
            title=title,
            summary=summary,
            theme_tags=theme_tags,
            duration_minutes=duration,
            audience=[],
            channel=channel,
            state=DraftState.APPROVED_LOCKED.value,
            lock_version=1,
            base_version_id=None,
            idempotency_key=None,
            input_hash=None,
            created_at=now,
            updated_at=now,
        )
    )
    session.execute(
        sa.insert(versions).values(
            id=version_id,
            route_id=None,
            draft_id=draft_id,
            version_no=version_no,
            snapshot=snapshot,
            content_hash="a" * 64,
            created_by=author_id,
            created_at=now,
        )
    )
    session.execute(
        sa.insert(submissions).values(
            id=submission_id,
            draft_id=draft_id,
            route_id=route_id,
            version_id=version_id,
            content_hash="a" * 64,
            submitted_by=author_id,
            state=SubmissionState.APPROVED.value,
            created_at=now,
            updated_at=now,
        )
    )
    session.execute(
        sa.insert(publications).values(
            id=publication_id,
            submission_id=submission_id,
            route_id=route_id,
            version_id=version_id,
            content_hash="a" * 64,
            state=state.value,
            published_by=author_id,
            published_at=now,
            created_at=now,
            updated_at=now,
        )
    )
    session.flush()
    return (
        SimpleNamespace(id=draft_id),
        SimpleNamespace(id=version_id),
        SimpleNamespace(id=publication_id),
    )


def test_upgrade_backfills_routes_and_is_repeatable(base_engine: tuple[Engine, str]) -> None:
    engine, url = base_engine
    author_id = uuid.uuid4()
    published_route = uuid.uuid4()
    unpublished_route = uuid.uuid4()
    with Session(engine) as session:
        draft1, version1, _ = _seed_publication(
            session,
            route_id=published_route,
            author_id=author_id,
            title="岳麓山文化线",
            summary="从岳麓书院走到橘子洲",
            theme_tags=["历史", "非遗"],
            duration=180,
            channel="official",
            state=PublicationState.PUBLISHED,
        )
        draft2, _, _ = _seed_publication(
            session,
            route_id=unpublished_route,
            author_id=author_id,
            title="太平街夜游",
            summary="老城烟火气",
            theme_tags=["民俗"],
            duration=90,
            channel="user",
            state=PublicationState.UNPUBLISHED,
        )
        version1_id = version1.id
        draft1_id = draft1.id
        draft2_id = draft2.id
        session.commit()

    cfg = _config(url)
    command.upgrade(cfg, "head")

    with Session(engine) as session:
        published = session.get(Route, published_route)
        assert published is not None
        assert published.title == "岳麓山文化线"
        assert published.summary == "从岳麓书院走到橘子洲"
        assert published.author_id == author_id
        assert published.channel == "official"
        assert published.theme_tags == ["历史", "非遗"]
        assert published.duration_minutes == 180
        assert published.status is RouteStatus.PUBLISHED
        assert published.current_version_id == version1_id
        assert published.slug == f"route-{published_route.hex}"
        assert published.cover_asset_id is None
        assert published.budget_range is None
        assert published.created_at is not None

        unpublished = session.get(Route, unpublished_route)
        assert unpublished is not None
        assert unpublished.title == "太平街夜游"
        assert unpublished.status is RouteStatus.UNPUBLISHED
        assert unpublished.current_version_id is None
        assert unpublished.channel == "user"

        # 懒回填：版本与草稿的 route_id 也补上了。
        assert session.get(RouteVersion, version1_id).route_id == published_route
        assert session.get(RouteDraft, draft1_id).route_id == published_route
        assert session.get(RouteDraft, draft2_id).route_id == unpublished_route

    # 迁移产物与模型定义一致（只比对 routes 表相关的差异）。
    with engine.connect() as connection:
        context = MigrationContext.configure(
            connection,
            opts={"compare_type": True, "compare_server_default": True},
        )
        diff = compare_metadata(context, Base.metadata)
    assert [item for item in diff if _touches_routes(item)] == []

    # 再跑一次回填：已经存在的路线不重复插入。
    module = _load_migration_0024()
    with engine.begin() as connection:
        assert module.backfill_routes(connection) == 0
    with Session(engine) as session:
        assert session.query(Route).count() == 2

    # 降级 → 再升级：routes 表重建，回填仍然能从 publications 恢复。
    command.downgrade(cfg, BASE_REVISION)
    assert "routes" not in set(inspect(engine).get_table_names())
    command.upgrade(cfg, "head")
    with Session(engine) as session:
        assert session.query(Route).count() == 2
        again = session.get(Route, published_route)
        assert again is not None
        assert again.current_version_id == version1_id


def _touches_routes(item: tuple[object, ...]) -> bool:
    kind = item[0]
    if kind in {"add_table", "remove_table"}:
        table = item[1]
        return getattr(table, "name", None) == "routes"
    if len(item) > 2 and isinstance(item[2], str):
        return item[2] == "routes"
    return False


def _minimal_schema() -> sa.MetaData:
    """只建 backfill_routes 会读写的 5 张表，且把 publications.route_id 设为可空。"""
    meta = sa.MetaData()
    sa.Table(
        "routes",
        meta,
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("slug", sa.String()),
        sa.Column("author_id", sa.Uuid(as_uuid=True)),
        sa.Column("channel", sa.String()),
        sa.Column("title", sa.String()),
        sa.Column("summary", sa.String()),
        sa.Column("cover_asset_id", sa.Uuid(as_uuid=True)),
        sa.Column("theme_tags", sa.JSON()),
        sa.Column("duration_minutes", sa.Integer()),
        sa.Column("budget_range", sa.JSON()),
        sa.Column("status", sa.String()),
        sa.Column("current_version_id", sa.Uuid(as_uuid=True)),
        sa.Column("created_at", sa.DateTime(timezone=True)),
        sa.Column("updated_at", sa.DateTime(timezone=True)),
    )
    publications = sa.Table(
        "publications",
        meta,
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("submission_id", sa.Uuid(as_uuid=True)),
        sa.Column("route_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("version_id", sa.Uuid(as_uuid=True)),
        sa.Column("state", sa.String()),
        sa.Column("published_by", sa.Uuid(as_uuid=True)),
        sa.Column("created_at", sa.DateTime(timezone=True)),
        sa.Column("updated_at", sa.DateTime(timezone=True)),
    )
    versions = sa.Table(
        "route_versions",
        meta,
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("route_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("draft_id", sa.Uuid(as_uuid=True)),
        sa.Column("snapshot", sa.JSON()),
        sa.Column("created_by", sa.Uuid(as_uuid=True)),
    )
    drafts = sa.Table(
        "route_drafts",
        meta,
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("owner_id", sa.Uuid(as_uuid=True)),
        sa.Column("route_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("title", sa.String()),
        sa.Column("summary", sa.String()),
        sa.Column("theme_tags", sa.JSON()),
        sa.Column("duration_minutes", sa.Integer()),
        sa.Column("channel", sa.String()),
    )
    sa.Table(
        "submissions",
        meta,
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True),
        sa.Column("submitted_by", sa.Uuid(as_uuid=True)),
    )
    meta._cw_publications = publications  # type: ignore[attr-defined]
    meta._cw_versions = versions  # type: ignore[attr-defined]
    meta._cw_drafts = drafts  # type: ignore[attr-defined]
    return meta


def test_backfill_skips_publications_without_route_id() -> None:
    engine = create_engine("sqlite://")
    meta = _minimal_schema()
    meta.create_all(engine)
    publications = meta._cw_publications  # type: ignore[attr-defined]
    versions = meta._cw_versions  # type: ignore[attr-defined]
    drafts = meta._cw_drafts  # type: ignore[attr-defined]
    now = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(
            sa.insert(drafts).values(
                id=uuid.uuid4(),
                owner_id=uuid.uuid4(),
                route_id=None,
                title="没有 route 的旧记录",
                summary=None,
                theme_tags=[],
                duration_minutes=None,
                channel="user",
            )
        )
        conn.execute(
            sa.insert(versions).values(
                id=uuid.uuid4(),
                route_id=None,
                draft_id=uuid.uuid4(),
                snapshot={"title": "没有 route 的旧记录"},
                created_by=uuid.uuid4(),
            )
        )
        conn.execute(
            sa.insert(publications).values(
                id=uuid.uuid4(),
                submission_id=uuid.uuid4(),
                route_id=None,
                version_id=uuid.uuid4(),
                state="PUBLISHED",
                published_by=uuid.uuid4(),
                created_at=now,
                updated_at=now,
            )
        )
    module = _load_migration_0024()
    with engine.begin() as conn:
        assert module.backfill_routes(conn) == 0
        assert conn.execute(sa.text("SELECT COUNT(*) FROM routes")).scalar_one() == 0


def test_route_model_defaults_and_indexes() -> None:
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    author_id = uuid.uuid4()
    with Session(engine) as session:
        route = Route(slug="route-abc", author_id=author_id, title="测试路线")
        session.add(route)
        session.commit()
        session.refresh(route)
        assert route.status is RouteStatus.DRAFT
        assert route.channel == "user"
        assert route.theme_tags == []
        assert route.created_at is not None

    inspector = inspect(engine)
    unique = {item["name"] for item in inspector.get_unique_constraints("routes")}
    assert "uq_routes_slug" in unique
    indexes = {item["name"]: item["column_names"] for item in inspector.get_indexes("routes")}
    assert indexes["ix_routes_status_channel"] == ["status", "channel"]
    assert indexes["ix_routes_author_id"] == ["author_id"]


@pytest.fixture()
def pg_migration_engine(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Engine, str]]:
    """在真 Postgres 的临时 schema 里跑 0023→0024，不污染库里已有表。"""
    base_url = app_config.settings.database_url
    if not base_url.startswith("postgresql"):
        pytest.skip("需要 Postgres：当前 DATABASE_URL 不是 postgresql")
    admin_engine = create_engine(base_url, future=True, connect_args={"connect_timeout": 2})
    try:
        with admin_engine.connect() as conn:
            conn.execute(sa.text("select 1"))
    except Exception as exc:  # noqa: BLE001 — 连不上就 skip，不区分具体异常
        admin_engine.dispose()
        pytest.skip(f"连不上 Postgres：{exc}")

    schema = f"cw_mig_{uuid.uuid4().hex[:12]}"
    raw_url = f"{base_url}{'&' if '?' in base_url else '?'}options=-csearch_path={schema}"
    engine: Engine | None = None
    try:
        with admin_engine.begin() as conn:
            conn.execute(sa.text(f'CREATE SCHEMA "{schema}"'))
        monkeypatch.setattr(app_config.settings, "database_url", raw_url)
        command.upgrade(_config(raw_url), BASE_REVISION)
        engine = create_engine(raw_url, future=True)
        yield engine, raw_url
    finally:
        if engine is not None:
            engine.dispose()
        with admin_engine.begin() as conn:
            conn.execute(sa.text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        admin_engine.dispose()


def test_upgrade_backfills_non_empty_postgres_database(
    pg_migration_engine: tuple[Engine, str],
) -> None:
    engine, raw_url = pg_migration_engine
    author_id = uuid.uuid4()
    route_id = uuid.uuid4()
    with Session(engine) as session:
        draft, version, _ = _seed_publication(
            session,
            route_id=route_id,
            author_id=author_id,
            title="岳麓山文化线",
            summary="从岳麓书院走到橘子洲",
            theme_tags=["历史", "非遗"],
            duration=180,
            channel="official",
            state=PublicationState.PUBLISHED,
        )
        version_id = version.id
        draft_id = draft.id
        session.commit()

    command.upgrade(_config(raw_url), "head")

    with engine.connect() as conn:
        column_types = dict(
            conn.execute(
                sa.text(
                    "select column_name, data_type from information_schema.columns "
                    "where table_schema = current_schema() and table_name = 'routes' "
                    "and column_name in ('theme_tags', 'budget_range')"
                )
            ).all()
        )
    assert column_types == {"theme_tags": "jsonb", "budget_range": "jsonb"}

    with Session(engine) as session:
        route = session.get(Route, route_id)
        assert route is not None
        assert route.title == "岳麓山文化线"
        assert route.channel == "official"
        assert route.status is RouteStatus.PUBLISHED
        assert route.current_version_id == version_id
        assert route.theme_tags == ["历史", "非遗"]
        assert route.slug == f"route-{route_id.hex}"
        assert session.get(RouteVersion, version_id).route_id == route_id
        assert session.get(RouteDraft, draft_id).route_id == route_id
