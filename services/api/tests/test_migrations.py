"""D10：迁移必须真的能跑，而不是只在测试里 `create_all` 一遍。

为什么单开一个文件：其余 DB 测试都用 `Base.metadata.create_all` 建表，
模型的 Column 定义和迁移脚本里的 DDL 是两套东西——迁移写错了（漏列、
漏索引、顺序反了）测试照样全绿，只有部署到真库才会炸。这里对着一个空库
跑真实的 `alembic upgrade head`，再用 `compare_metadata` 把迁移产物和模型
全库比对，任何漂移都会在这里现形。

不覆盖 PG 专属语法（JSONB / GIN / 部分索引）——那些由 CI 的 Postgres 步骤跑；
这里只要保证「在 SQLite 上从零建到 head」是可行的，因为本机没有 PG。
"""

from __future__ import annotations

import ast
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.core import config as app_config
from app.core.db import Base
from app.modules.audit import models as audit_models  # 注册全部元数据
from app.modules.catalog import models as catalog_models
from app.modules.community import models as community_models
from app.modules.identity import models as identity_models
from app.modules.media import models as media_models
from app.modules.moderation import models as moderation_models
from app.modules.notifications import models as notifications_models
from app.modules.planner import models as planner_models
from app.modules.routes import models as routes_models

API_DIR = Path(__file__).resolve().parents[1]
MIGRATIONS_DIR = API_DIR / "migrations"
_MODEL_MODULES = {
    "audit": audit_models,
    "catalog": catalog_models,
    "community": community_models,
    "identity": identity_models,
    "media": media_models,
    "moderation": moderation_models,
    "notifications": notifications_models,
    "planner": planner_models,
    "routes": routes_models,
}

# planner 表仍单独断言一次，保证该模块的核心表不会从迁移链中丢失。
_PLANNER_TABLES = {
    "itineraries",
    "itinerary_days",
    "itinerary_items",
    "plan_runs",
    "agent_steps",
    "plan_jobs",
    "planner_idempotency_responses",
}


def _config(url: str) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    cfg.set_main_option("sqlalchemy.url", url)
    return cfg


def _literal_migration_value(path: Path, node: ast.expr) -> object:
    try:
        return ast.literal_eval(node)
    except (ValueError, TypeError, SyntaxError) as exc:
        raise AssertionError(f"{path} 的迁移头字段不是字面量，无法做静态检查") from exc


def _static_migration_graph(
    versions_dir: Path,
) -> tuple[list[tuple[str, tuple[str, ...]]], list[str]]:
    """不连库解析每个迁移的 revision/down_revision，并找重复 revision。"""
    entries: list[tuple[str, tuple[str, ...]]] = []
    duplicates: list[str] = []
    seen: set[str] = set()
    for path in sorted(versions_dir.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        revision: str | None = None
        down_revision: tuple[str, ...] | None = None
        for node in tree.body:
            if isinstance(node, ast.Assign):
                targets = [target for target in node.targets if isinstance(target, ast.Name)]
                value = node.value
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                targets = [node.target] if isinstance(node.target, ast.Name) else []
                value = node.value
            else:
                continue
            names = {target.id for target in targets}
            if not names & {"revision", "down_revision"}:
                # 只关心迁移头字段；其余顶层赋值可能是模块常量、callable 或 import 结果，
                # 不该因为不是字面量而让静态守卫误报。
                continue
            literal = _literal_migration_value(path, value)
            if "revision" in names:
                assert revision is None, f"{path} 出现多个 revision 声明"
                assert isinstance(literal, str), f"{path} 的 revision 必须是字符串"
                revision = literal
            if "down_revision" in names:
                assert down_revision is None, f"{path} 出现多个 down_revision 声明"
                if literal is None:
                    down_revision = ()
                elif isinstance(literal, str):
                    down_revision = (literal,)
                elif isinstance(literal, (tuple, list)) and all(
                    isinstance(item, str) for item in literal
                ):
                    down_revision = tuple(literal)
                else:
                    raise AssertionError(f"{path} 的 down_revision 必须是字符串、字符串序列或 None")
        assert revision is not None, f"{path} 缺少 revision 声明"
        down_revisions = down_revision or ()
        if revision in seen:
            duplicates.append(revision)
        seen.add(revision)
        entries.append((revision, down_revisions))
    return entries, duplicates


def _static_heads(entries: list[tuple[str, tuple[str, ...]]]) -> list[str]:
    parents = {parent for _, down_revisions in entries for parent in down_revisions}
    return sorted(revision for revision, _ in entries if revision not in parents)


def _single_static_head(entries: list[tuple[str, tuple[str, ...]]]) -> str:
    heads = _static_heads(entries)
    assert len(heads) == 1, f"迁移必须保持单头，实际 heads：{heads}"
    return heads[0]


@pytest.fixture()
def upgraded_engine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Engine]:
    """在临时文件库上跑一次 `alembic upgrade head`，返回连上去的 engine。"""
    url = f"sqlite:///{(tmp_path / 'migrations.db').as_posix()}"
    # env.py 里 `config.set_main_option(..., settings.database_url)` 会覆盖 ini，
    # 所以必须改 settings 本身，只设环境变量在这儿不生效。
    monkeypatch.setattr(app_config.settings, "database_url", url)

    command.upgrade(_config(url), "head")

    engine = create_engine(url)
    try:
        yield engine
    finally:
        engine.dispose()


def test_upgrade_head_creates_planner_tables(upgraded_engine: Engine) -> None:
    tables = set(inspect(upgraded_engine).get_table_names())
    missing = _PLANNER_TABLES - tables
    assert not missing, f"迁移后缺少表：{sorted(missing)}"
    assert "alembic_version" in tables


def test_upgrade_head_reaches_script_head(upgraded_engine: Engine) -> None:
    head = ScriptDirectory.from_config(_config("sqlite://")).get_current_head()
    with upgraded_engine.connect() as connection:
        current = MigrationContext.configure(connection).get_current_revision()
    assert current == head


def test_migration_graph_has_single_head_and_unique_revisions() -> None:
    """不连库的迁移拓扑守卫：重复 revision 会被 Alembic 静默覆盖，双 head 会让 upgrade 歧义。"""
    entries, duplicates = _static_migration_graph(MIGRATIONS_DIR / "versions")
    assert duplicates == [], f"迁移 revision 重复声明：{duplicates}"
    static_head = _single_static_head(entries)
    script_heads = sorted(ScriptDirectory.from_config(_config("sqlite://")).get_heads())
    assert script_heads == [static_head]
    # 非空 PG 数据从 0023 升级到 head 的回填守卫（0024 JSONB）由
    # app/modules/routes/tests/test_route_stable_table.py::
    # test_upgrade_backfills_non_empty_postgres_database 在 REQUIRE_POSTGRES=1 的
    # CI Postgres 步骤覆盖；它需要真实 PG 临时 schema，故不在此文件重复搭建。


def test_static_migration_graph_catches_double_head_and_duplicate_revision(
    tmp_path: Path,
) -> None:
    versions = tmp_path / "versions"
    versions.mkdir()
    (versions / "0001_base.py").write_text(
        'revision = "0001_base"\ndown_revision = None\n', encoding="utf-8"
    )
    (versions / "0002_left.py").write_text(
        'revision = "0002_left"\ndown_revision = "0001_base"\n', encoding="utf-8"
    )
    (versions / "0003_right.py").write_text(
        'revision = "0003_right"\ndown_revision = "0001_base"\n', encoding="utf-8"
    )
    entries, duplicates = _static_migration_graph(versions)
    assert duplicates == []
    assert _static_heads(entries) == ["0002_left", "0003_right"]
    with pytest.raises(AssertionError, match="迁移必须保持单头"):
        _single_static_head(entries)

    (versions / "0004_duplicate.py").write_text(
        'revision = "0002_left"\ndown_revision = "0001_base"\n', encoding="utf-8"
    )
    _, duplicates = _static_migration_graph(versions)
    assert duplicates == ["0002_left"]


def test_static_migration_graph_ignores_unrelated_top_level_assignments(
    tmp_path: Path,
) -> None:
    versions = tmp_path / "versions"
    versions.mkdir()
    (versions / "0001_base.py").write_text(
        'revision: str = "0001_base"\n'
        "down_revision = None\n"
        "metadata = object()\n"
        'revision_notes = {"revision": "not-a-header"}\n'
        "unrelated_note: object = object()\n",
        encoding="utf-8",
    )
    entries, duplicates = _static_migration_graph(versions)
    assert entries == [("0001_base", ())]
    assert duplicates == []


def test_all_model_modules_are_registered_in_metadata() -> None:
    """新增 app/modules/*/models.py 时必须同步注册，否则全库 compare_metadata 会漏表。"""
    discovered = {path.parent.name for path in (API_DIR / "app" / "modules").glob("*/models.py")}
    assert discovered == set(_MODEL_MODULES), (
        f"模型模块注册不全：仓库有 {sorted(discovered)}，已注册 {sorted(_MODEL_MODULES)}"
    )
    assert all(module.__name__.endswith(".models") for module in _MODEL_MODULES.values())


def test_expression_and_partial_indexes_exist(upgraded_engine: Engine) -> None:
    """compare_metadata 在 SQLite 上会跳过表达式索引，单独从 sqlite_master 确认真实存在。"""
    with upgraded_engine.connect() as connection:
        names = set(
            connection.scalars(text("SELECT name FROM sqlite_master WHERE type = 'index'")).all()
        )
    assert {
        "uq_users_username_lower",
        "uq_users_email_lower",
        "uq_publications_route_published",
    } <= names


def test_agent_step_index_comes_from_migration(upgraded_engine: Engine) -> None:
    """0017 建的唯一索引必须在真库里存在（只写模型不写迁移时这里会红）。"""
    indexes = inspect(upgraded_engine).get_indexes("agent_steps")
    unique = {index["name"] for index in indexes if index.get("unique")}
    assert "uq_agent_steps_run_step" in unique
    target = next(index for index in indexes if index["name"] == "uq_agent_steps_run_step")
    assert target["column_names"] == ["run_id", "step_index"]


def test_migration_matches_models(upgraded_engine: Engine) -> None:
    """迁移产物与全库模型定义比对：漏表、漏列、类型不符、默认值漂移都会报出来。"""
    with upgraded_engine.connect() as connection:
        context = MigrationContext.configure(
            connection,
            opts={"compare_type": True, "compare_server_default": True},
        )
        diff = compare_metadata(context, Base.metadata)
    assert diff == [], f"迁移与模型不一致：{diff}"


def test_seeded_plan_job_survives_roundtrip(upgraded_engine: Engine) -> None:
    """迁移出来的表真的能写读一条数据（列可空性、默认值、时区都对得上）。"""
    from app.modules.planner.models import JobState, PlanJob

    with Session(upgraded_engine) as session:
        job = PlanJob(
            run_id=uuid.uuid4(),
            itinerary_id=uuid.uuid4(),
            state=JobState.PENDING,
        )
        session.add(job)
        session.commit()
        session.refresh(job)
        assert job.state is JobState.PENDING
        assert job.attempts == 0
        assert job.created_at is not None


def test_all_migration_revision_ids_fit_pg_varchar32() -> None:
    """PostgreSQL 默认 alembic_version.version_num 为 VARCHAR(32)，SQLite 不拦，这里兜底。"""
    directory = ScriptDirectory.from_config(_config("sqlite://"))
    too_long = [rev.revision for rev in directory.walk_revisions() if len(rev.revision) > 32]
    assert too_long == [], f"迁移号超过 PostgreSQL VARCHAR(32) 上限：{too_long}"


def test_route_draft_cover_migration_roundtrip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """0025 只给 route_drafts 加可空 cover_asset_id；降回 0024 要能干净删掉。"""
    url = f"sqlite:///{(tmp_path / 'route_cover.db').as_posix()}"
    monkeypatch.setattr(app_config.settings, "database_url", url)
    cfg = _config(url)

    def column_names() -> set[str]:
        engine = create_engine(url)
        try:
            return {col["name"] for col in inspect(engine).get_columns("route_drafts")}
        finally:
            engine.dispose()

    command.upgrade(cfg, "head")
    assert "cover_asset_id" in column_names()

    command.downgrade(cfg, "0024_route_stable_table")
    assert "cover_asset_id" not in column_names()
    engine = create_engine(url)
    try:
        with engine.connect() as connection:
            current = MigrationContext.configure(connection).get_current_revision()
    finally:
        engine.dispose()
    assert current == "0024_route_stable_table"

    command.upgrade(cfg, "head")
    assert "cover_asset_id" in column_names()
