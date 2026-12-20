"""#211：发布/下线与 routes 稳定主表联动（首次发布、重复幂等、下线 404、再发布）。"""

from __future__ import annotations

import uuid

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.audit.models import AuditLog
from app.modules.moderation.tests.test_workflow_api import (
    API,
    USER_ID,
    _approve,
    _code,
    _create_draft,
    _new_key,
    _post,
    _publish_payload,
    _submit,
)
from app.modules.routes.models import DraftState, Route, RouteDraft, RouteStatus, RouteVersion


def test_publish_syncs_stable_route_and_unpublish_clears_it(
    client: TestClient,
    db_session: Session,
    user_headers: dict[str, str],
    editor_headers: dict[str, str],
) -> None:
    draft_id = _create_draft(client, user_headers, title="稳定主表验收线")
    submission = _submit(client, user_headers, draft_id)
    approved, _task = _approve(client, editor_headers, submission["id"])

    key = _new_key()
    payload = _publish_payload(approved)
    published = client.post(
        f"{API}/submissions/{submission['id']}/publish",
        headers={**editor_headers, "Idempotency-Key": key},
        json=payload,
    )
    assert published.status_code == 201, published.text
    publication = published.json()
    route_id = uuid.UUID(publication["route_id"])
    version_id = uuid.UUID(publication["version_id"])

    route = db_session.get(Route, route_id)
    assert route is not None
    assert route.status is RouteStatus.PUBLISHED
    assert route.current_version_id == version_id
    assert route.title == "稳定主表验收线"
    assert route.channel == "user"
    assert route.author_id == uuid.UUID(USER_ID)
    assert route.slug == f"route-{route_id.hex}"

    detail = client.get(f"{API}/routes/{route_id}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["version_id"] == publication["version_id"]

    replay = client.post(
        f"{API}/submissions/{submission['id']}/publish",
        headers={**editor_headers, "Idempotency-Key": key},
        json=payload,
    )
    assert replay.status_code == 201
    assert replay.json()["id"] == publication["id"]
    assert db_session.query(Route).count() == 1

    down_key = _new_key()
    unpublished = client.post(
        f"{API}/publications/{publication['id']}/unpublish",
        headers={**editor_headers, "Idempotency-Key": down_key},
        json={"reason": "核对资料后暂时下线"},
    )
    assert unpublished.status_code == 200, unpublished.text

    db_session.expire_all()
    route = db_session.get(Route, route_id)
    assert route is not None
    assert route.status is RouteStatus.UNPUBLISHED
    assert route.current_version_id is None

    gone = client.get(f"{API}/routes/{route_id}")
    assert gone.status_code == 404, gone.text
    assert _code(gone) == "ROUTE_NOT_FOUND"
    listed = client.get(f"{API}/routes", params={"limit": 50})
    assert listed.status_code == 200
    assert str(route_id) not in {item["id"] for item in listed.json()["items"]}

    # 再发布：同一 submission 用新 key 发，routes 行沿用同一个 route_id，指针恢复。
    again = _post(
        client,
        f"{API}/submissions/{submission['id']}/publish",
        editor_headers,
        json=payload,
    )
    assert again.status_code == 201, again.text
    second = again.json()
    assert second["route_id"] == publication["route_id"]
    assert second["id"] != publication["id"]
    db_session.expire_all()
    route = db_session.get(Route, route_id)
    assert route is not None
    assert route.status is RouteStatus.PUBLISHED
    assert route.current_version_id == uuid.UUID(second["version_id"])
    assert db_session.query(Route).count() == 1
    assert client.get(f"{API}/routes/{route_id}").status_code == 200

    actions = db_session.scalars(select(AuditLog.action)).all()
    assert actions.count("publication.publish") == 2
    assert actions.count("publication.unpublish") == 1


def test_new_version_on_same_route_switches_current_version_pointer(
    client: TestClient,
    db_session: Session,
    user_headers: dict[str, str],
    editor_headers: dict[str, str],
) -> None:
    draft_id = _create_draft(client, user_headers, title="旧版本路线")
    submission = _submit(client, user_headers, draft_id)
    approved, _task = _approve(client, editor_headers, submission["id"])
    published = _post(
        client,
        f"{API}/submissions/{submission['id']}/publish",
        editor_headers,
        json=_publish_payload(approved),
    )
    assert published.status_code == 201, published.text
    publication = published.json()
    route_id = uuid.UUID(publication["route_id"])
    first_version_id = uuid.UUID(publication["version_id"])

    unpublished = _post(
        client,
        f"{API}/publications/{publication['id']}/unpublish",
        editor_headers,
        json={"reason": "准备发新版本"},
    )
    assert unpublished.status_code == 200, unpublished.text

    # 下一个版本的真实 Fork 入口属 V11-B09；这里直接放一条挂同一 route_id 的草稿，
    # 验证发布链路会把指针切到新版本且旧快照仍可查。
    second_draft = RouteDraft(
        owner_id=uuid.UUID(USER_ID),
        route_id=route_id,
        title="旧版本路线（修订）",
        summary="补充了新点位",
        channel="user",
        theme_tags=["历史", "美食"],
        duration_minutes=240,
        state=DraftState.EDITING,
        lock_version=1,
    )
    db_session.add(second_draft)
    db_session.commit()

    submission2 = _submit(client, user_headers, str(second_draft.id))
    approved2, _task2 = _approve(client, editor_headers, submission2["id"])
    published2 = _post(
        client,
        f"{API}/submissions/{submission2['id']}/publish",
        editor_headers,
        json=_publish_payload(approved2),
    )
    assert published2.status_code == 201, published2.text
    second_publication = published2.json()
    assert second_publication["route_id"] == publication["route_id"]
    second_version_id = uuid.UUID(second_publication["version_id"])

    db_session.expire_all()
    route = db_session.get(Route, route_id)
    assert route is not None
    assert route.status is RouteStatus.PUBLISHED
    assert route.current_version_id == second_version_id
    assert route.title == "旧版本路线（修订）"
    assert route.summary == "补充了新点位"
    assert route.duration_minutes == 240
    assert db_session.query(Route).count() == 1

    old_version = db_session.get(RouteVersion, first_version_id)
    assert old_version is not None
    assert old_version.snapshot["title"] == "旧版本路线"

    detail = client.get(f"{API}/routes/{route_id}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["version_id"] == second_publication["version_id"]
