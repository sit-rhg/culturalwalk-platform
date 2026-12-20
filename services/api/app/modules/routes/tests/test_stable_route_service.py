"""#211：稳定路线的服务层行为——发布建行/切指针、下线清指针、再发布恢复。"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy.orm import Session

from app.core.errors import NotFound
from app.modules.routes.models import (
    DraftState,
    Route,
    RouteDraft,
    RouteStatus,
    RouteVersion,
)
from app.modules.routes.service import RoutesService

OWNER_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")


def _make_version(
    session: Session,
    *,
    owner_id: uuid.UUID = OWNER_ID,
    title: str = "岳麓山文化线",
    version_no: int = 1,
    channel: str = "user",
    summary: str | None = "从湖南大学走到岳麓书院",
    tags: list[str] | None = None,
    duration: int | None = 180,
) -> tuple[RouteDraft, RouteVersion]:
    draft = RouteDraft(
        owner_id=owner_id,
        title=title,
        summary=summary,
        channel=channel,
        theme_tags=tags or ["历史"],
        duration_minutes=duration,
        state=DraftState.EDITING,
        lock_version=1,
    )
    session.add(draft)
    session.flush()
    version = RouteVersion(
        draft_id=draft.id,
        version_no=version_no,
        snapshot={
            "channel": channel,
            "title": title,
            "summary": summary,
            "theme_tags": tags or ["历史"],
            "duration_minutes": duration,
            "nodes": [],
        },
        content_hash=f"{version_no:064d}",
        created_by=owner_id,
    )
    session.add(version)
    session.flush()
    return draft, version


def _route(service: RoutesService, route_id: uuid.UUID) -> Route:
    route = service.repo.get_route(route_id)
    assert route is not None
    return route


def test_first_publish_creates_stable_route_with_pointer(db_session: Session) -> None:
    draft, version = _make_version(db_session)
    route_id = uuid.uuid4()
    service = RoutesService(db_session)

    route = service.sync_published_route(route_id=route_id, version=version, draft=draft)

    assert route.id == route_id
    assert route.slug == f"route-{route_id.hex}"
    assert route.title == "岳麓山文化线"
    assert route.summary == "从湖南大学走到岳麓书院"
    assert route.channel == "user"
    assert route.theme_tags == ["历史"]
    assert route.duration_minutes == 180
    assert route.author_id == OWNER_ID
    assert route.status is RouteStatus.PUBLISHED
    assert route.current_version_id == version.id
    assert service.get_public_route(route_id=route_id).id == route_id
    assert service.get_public_route_by_slug(slug=route.slug).id == route_id
    db_session.rollback()


def test_republish_new_version_switches_pointer_and_keeps_snapshot(db_session: Session) -> None:
    draft, version1 = _make_version(db_session)
    route_id = uuid.uuid4()
    service = RoutesService(db_session)
    service.sync_published_route(route_id=route_id, version=version1, draft=draft)
    first = _route(service, route_id)
    first_created_at = first.created_at
    first_version_id = version1.id

    draft2, version2 = _make_version(
        db_session, title="岳麓山文化线（修订版）", version_no=1, tags=["历史", "大学"]
    )
    service.sync_published_route(route_id=route_id, version=version2, draft=draft2)

    route = _route(service, route_id)
    assert route.id == route_id
    assert route.current_version_id == version2.id
    assert route.title == "岳麓山文化线（修订版）"
    assert route.theme_tags == ["历史", "大学"]
    assert route.created_at == first_created_at
    assert db_session.query(Route).count() == 1
    old = db_session.get(RouteVersion, first_version_id)
    assert old is not None
    assert old.snapshot["title"] == "岳麓山文化线"
    db_session.rollback()


def test_unpublish_clears_pointer_and_blocks_public_read_then_republish(
    db_session: Session,
) -> None:
    draft, version = _make_version(db_session)
    route_id = uuid.uuid4()
    service = RoutesService(db_session)
    service.sync_published_route(route_id=route_id, version=version, draft=draft)

    unpublished = service.mark_route_unpublished(route_id=route_id)

    assert unpublished is not None
    route = _route(service, route_id)
    assert route.status is RouteStatus.UNPUBLISHED
    assert route.current_version_id is None
    with pytest.raises(NotFound) as exc_info:
        service.get_public_route(route_id=route_id)
    assert exc_info.value.code == "ROUTE_NOT_FOUND"
    assert service.mark_route_unpublished(route_id=uuid.uuid4()) is None

    service.sync_published_route(route_id=route_id, version=version, draft=draft)
    restored = _route(service, route_id)
    assert restored.status is RouteStatus.PUBLISHED
    assert restored.current_version_id == version.id
    db_session.rollback()


def test_sync_truncates_and_falls_back_fields(db_session: Session) -> None:
    draft, version = _make_version(
        db_session,
        title="",
        summary="从湖南大学走到岳麓书院",
        tags=["  历史 ", "", "历史", "美食"],
        duration=180,
    )
    version.snapshot = {"channel": "unknown", "title": "  "}
    db_session.flush()
    route_id = uuid.uuid4()
    service = RoutesService(db_session)

    route = service.sync_published_route(route_id=route_id, version=version, draft=draft)

    assert route.title == "未命名路线"
    assert route.channel == "user"
    assert route.summary == "从湖南大学走到岳麓书院"
    assert route.theme_tags == ["历史", "美食"]
    assert route.duration_minutes == 180
    db_session.rollback()
