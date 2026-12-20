"""CD-01 架构边界永久守护单测（#237）。

使用 AST 静态检查防止 C/D 组核心模块退化出现：
1. 跨模块直接 import 其他模块的 `.models` 或 `.repository`；
2. `catalog` 模块反向导入 `planner`（违反 `app/modules/__init__.py` 单向依赖）；
3. 公共 LLM 适配层 `app/adapters/llm.py` 反向耦合 `planner` 或破坏既有兼容导出；
4. `CatalogService.list_verified_places_with_facts` 与 `RoutesService.list_published_by_author`
   的跨模块只读视图契约不变量（只吐已核验/已发布，不混入草稿或已下线路线）。
"""

from __future__ import annotations

import ast
import uuid
from decimal import Decimal
from pathlib import Path

from sqlalchemy.orm import Session

from app.adapters import llm as shared_llm
from app.modules.catalog.models import FactConfidence, Place, PlaceFact, PlaceSource, PlaceStatus
from app.modules.catalog.service import CatalogService
from app.modules.planner.adapters import llm as planner_llm
from app.modules.routes.models import DraftState, RouteDraft, RouteVersion
from app.modules.routes.service import RoutesService

API_ROOT = Path(__file__).resolve().parents[1]
MODULES_ROOT = API_ROOT / "app" / "modules"
CD_GUARDED_MODULES = ("identity", "catalog", "planner", "audit", "notifications")


def _module_source_files(module_name: str) -> list[Path]:
    mod_dir = MODULES_ROOT / module_name
    return sorted(p for p in mod_dir.rglob("*.py") if "tests" not in p.parts)


def _iter_imported_modules(path: Path) -> list[tuple[int, str, list[str]]]:
    """提取文件内所有 import 语句的目标模块与导入符号名。"""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    rel = path.relative_to(API_ROOT).with_suffix("")
    pkg_parts = list(rel.parts[:-1])

    found: list[tuple[int, str, list[str]]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.append((node.lineno, alias.name, []))
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                base = pkg_parts[: max(0, len(pkg_parts) - (node.level - 1))]
                target = ".".join([*base, node.module] if node.module else base)
            else:
                target = node.module or ""
            found.append((node.lineno, target, [alias.name for alias in node.names]))
    return found


def test_cd_modules_have_zero_cross_module_models_or_repository_imports() -> None:
    """identity / catalog / planner / audit / notifications 零跨模块 models/repository 导入。"""
    violations: list[str] = []
    for mod in CD_GUARDED_MODULES:
        for file_path in _module_source_files(mod):
            for lineno, target, names in _iter_imported_modules(file_path):
                if not target.startswith("app.modules."):
                    continue
                parts = target.split(".")
                if len(parts) < 3:
                    continue
                target_mod = parts[2]
                if target_mod == mod:
                    continue
                sub = parts[3] if len(parts) >= 4 else None
                if sub in {"models", "repository"} or any(
                    name in {"models", "repository"} for name in names
                ):
                    rel = file_path.relative_to(API_ROOT)
                    violations.append(f"{rel}:{lineno} -> {target} ({names})")
    assert violations == [], "检测到跨模块 models/repository 导入违规:\n" + "\n".join(violations)


def test_catalog_never_reverse_imports_planner() -> None:
    """严禁 catalog -> planner 反向依赖（CD-07 必须从 app.adapters.llm 导入 LLM）。"""
    violations: list[str] = []
    for file_path in _module_source_files("catalog"):
        for lineno, target, names in _iter_imported_modules(file_path):
            is_planner = (
                target == "app.modules.planner"
                or target.startswith("app.modules.planner.")
                or (target == "app.modules" and "planner" in names)
            )
            if is_planner:
                rel = file_path.relative_to(API_ROOT)
                violations.append(f"{rel}:{lineno} -> {target} ({names})")
    assert violations == [], "检测到 catalog 反向导入 planner:\n" + "\n".join(violations)


def test_shared_llm_adapter_is_decoupled_and_planner_reexport_is_compatible() -> None:
    """公共 app.adapters.llm 不依赖业务模块，且 planner.adapters.llm 保持原样对象兼容。"""
    llm_path = API_ROOT / "app" / "adapters" / "llm.py"
    for lineno, target, _names in _iter_imported_modules(llm_path):
        assert not target.startswith("app.modules."), (
            f"app/adapters/llm.py:{lineno} 导入了 {target}"
        )

    for symbol in (
        "FIXED_PLAN_JSON",
        "LLM_TIMEOUT_SECONDS",
        "ERROR_PREVIEW_CHARS",
        "LLMResult",
        "LLMClient",
        "FakeLLM",
        "OpenAICompatibleLLM",
        "build_llm",
    ):
        assert getattr(planner_llm, symbol) is getattr(shared_llm, symbol), symbol


def test_catalog_verified_places_service_view_filters_drafts(db_session: Session) -> None:
    """CatalogService.list_verified_places_with_facts 只吐已核验点位且携带来源信息。"""
    src = PlaceSource(title="长沙地方志", url="https://example.gov.cn/yuelu")
    db_session.add(src)
    db_session.flush()

    verified = Place(
        name="岳麓书院",
        district="岳麓区",
        lat=Decimal("28.181200"),
        lon=Decimal("112.938900"),
        culture_tags=["书院", "历史"],
        status=PlaceStatus.VERIFIED,
    )
    draft = Place(
        name="未核验草稿点位",
        district="天心区",
        lat=Decimal("28.190000"),
        lon=Decimal("112.980000"),
        culture_tags=["历史"],
        status=PlaceStatus.DRAFT,
    )
    db_session.add_all([verified, draft])
    db_session.flush()
    db_session.add(
        PlaceFact(
            place_id=verified.id,
            claim="门票 40 元",
            confidence=FactConfidence.VERIFIED,
            source_id=src.id,
        )
    )
    db_session.flush()

    views = CatalogService(db_session).list_verified_places_with_facts()
    names = [item.name for item in views]
    assert "岳麓书院" in names
    assert "未核验草稿点位" not in names
    yuelu = next(item for item in views if item.name == "岳麓书院")
    assert yuelu.facts[0].claim == "门票 40 元"
    assert yuelu.facts[0].source_id == src.id
    assert yuelu.facts[0].source_url == "https://example.gov.cn/yuelu"


def test_routes_published_by_author_excludes_unpublished(db_session: Session) -> None:
    """RoutesService.list_published_by_author 仅返回当前在线路线，已下线路线严禁混入。"""
    author_id = uuid.uuid4()
    service = RoutesService(db_session)

    def _create_version(title: str) -> tuple[RouteDraft, RouteVersion]:
        draft = RouteDraft(owner_id=author_id, title=title, state=DraftState.ARCHIVED)
        db_session.add(draft)
        db_session.flush()
        version = RouteVersion(
            draft_id=draft.id,
            version_no=1,
            snapshot={"title": title, "theme_tags": ["历史"], "duration_minutes": 120, "nodes": []},
            content_hash="b" * 64,
            created_by=author_id,
        )
        db_session.add(version)
        db_session.flush()
        return draft, version

    alive_id = uuid.uuid4()
    draft_alive, ver_alive = _create_version("在线路线")
    service.sync_published_route(route_id=alive_id, version=ver_alive, draft=draft_alive)

    gone_id = uuid.uuid4()
    draft_gone, ver_gone = _create_version("已下线路线")
    service.sync_published_route(route_id=gone_id, version=ver_gone, draft=draft_gone)
    service.mark_route_unpublished(route_id=gone_id)

    published = service.list_published_by_author(author_id=author_id)
    assert [item.route_id for item in published] == [alive_id]
    assert published[0].title == "在线路线"
