"""B11 公开路线收口：discovery 负责读取，community 不再直查路线表。"""

from __future__ import annotations

import ast
import uuid
from datetime import UTC, datetime
from pathlib import Path

from fastapi import FastAPI
from sqlalchemy.orm import Session

from app.modules.moderation.models import PublicationState
from app.modules.routes.models import RouteVersion
from app.modules.routes.service import RoutesService

ROUTES_API = "/api/v1/routes"


def test_discovery_owns_public_route_paths() -> None:
    from app.modules.discovery.router import router

    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    paths = set(app.openapi()["paths"])
    assert "/api/v1/routes" in paths
    assert "/api/v1/routes/{route_id}" in paths
    assert "/api/v1/routes/{route_id}/versions" in paths


def test_community_service_and_repo_no_longer_import_foreign_models() -> None:
    # B11 收口目标：community 只能通过 routes service 读公开路线，禁止直接碰表模型。
    base = Path(__file__).resolve().parents[2] / "community"
    forbidden = {"app.modules.routes.models", "app.modules.moderation.models"}
    for name in ("service.py", "repository.py"):
        tree = ast.parse((base / name).read_text(encoding="utf-8"))
        imports: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                imports.add(node.module)
            elif isinstance(node, ast.Import):
                imports.update(alias.name for alias in node.names)
        assert not (imports & forbidden), f"{name} 仍 import 跨模块模型：{imports & forbidden}"


def test_rejected_version_is_hidden_from_public_versions(client, db_session: Session) -> None:
    route_id = _publish(db_session)
    # 在历史版本里塞一条从未发布（审核拒绝）的版本，公开版本列表不能泄露它。
    rogue_draft = _draft(
        db_session,
        owner_id=uuid.UUID("22222222-2222-2222-2222-222222222222"),
        title="被拒版本",
    )
    rogue = RouteVersion(
        route_id=route_id,
        draft_id=rogue_draft.id,
        version_no=2,
        snapshot={
            "title": "被拒版本",
            "summary": "",
            "theme_tags": [],
            "audience": [],
            "duration_minutes": None,
            "nodes": [],
        },
        content_hash="b" * 64,
        created_by=uuid.UUID("22222222-2222-2222-2222-222222222222"),
        created_at=datetime.now(UTC),
    )
    db_session.add(rogue)
    db_session.commit()

    from app.modules.discovery.service import DiscoveryService

    listed = DiscoveryService(db_session).list_versions(route_id=route_id)
    assert [item.version_no for item in listed.items] == [1]


def _publish(db: Session) -> uuid.UUID:
    author_id = uuid.UUID("22222222-2222-2222-2222-222222222222")
    draft = _draft(db, owner_id=author_id, title="公开路线")
    route_id = uuid.uuid4()
    version = RouteVersion(
        route_id=route_id,
        draft_id=draft.id,
        version_no=1,
        snapshot={
            "title": "公开路线",
            "summary": "摘要",
            "cover_asset_id": None,
            "channel": "user",
            "theme_tags": ["历史"],
            "audience": [],
            "duration_minutes": 120,
            "nodes": [],
        },
        content_hash="a" * 64,
        created_by=author_id,
        created_at=datetime.now(UTC),
    )
    db.add(version)
    db.flush()
    db.add(_publication(route_id=route_id, version_id=version.id, author_id=author_id))
    RoutesService(db).sync_published_route(route_id=route_id, version=version)
    db.commit()
    return route_id


def _draft(db: Session, *, owner_id: uuid.UUID, title: str):
    from app.modules.routes.models import RouteDraft

    draft = RouteDraft(owner_id=owner_id, title=title, summary="摘要")
    db.add(draft)
    db.flush()
    return draft


def _publication(*, route_id: uuid.UUID, version_id: uuid.UUID, author_id: uuid.UUID):
    from app.modules.moderation.models import Publication

    return Publication(
        submission_id=uuid.uuid4(),
        route_id=route_id,
        version_id=version_id,
        content_hash="a" * 64,
        state=PublicationState.PUBLISHED,
        published_by=author_id,
        published_at=datetime.now(UTC),
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
