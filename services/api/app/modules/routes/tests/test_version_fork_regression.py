"""B10：路线版本 / Fork 全链路回归。

这些用例刻意走真实的 Publication 行：旧 `test_fork_api.py` 只造了草稿、版本和
routes 主表，漏掉发布记录，恰好绕开了「在架 v1 时必须先下线才能发 v2」这条
线上规则。这里从提交、审核、发布一路走到连续 Fork，再单独验证历史快照、
封面隔离和 seed_demo 的 16 条演示路线可直接 Fork。
"""

from __future__ import annotations

import subprocess
import sys
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from alembic import command
from alembic.config import Config
from fastapi import Request
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.core import config as app_config
from app.core.db import get_db
from app.core.deps import create_access_token
from app.main import app
from app.modules.catalog.models import (
    FactConfidence,
    Place,
    PlaceFact,
    PlaceSource,
    PlaceStatus,
)
from app.modules.identity.models import User
from app.modules.media.models import MediaAsset, MediaZone, ScanState
from app.modules.moderation.models import (
    Publication,
    PublicationState,
    Submission,
    SubmissionState,
)
from app.modules.routes.models import (
    DraftState,
    Route,
    RouteDraft,
    RouteStatus,
    RouteVersion,
)
from app.modules.routes.service import RoutesService

API = "/api/v1"
ROUTES_API = f"{API}/routes"
DRAFTS_API = f"{API}/route-drafts"
MEDIA_API = f"{API}/media"
USER_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")
ADMIN_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")

API_DIR = Path(__file__).resolve().parents[4]
REPO_ROOT = API_DIR.parents[1]
MIGRATIONS_DIR = API_DIR / "migrations"


def _key() -> str:
    return str(uuid.uuid4())


def _post(
    client: TestClient,
    url: str,
    headers: dict[str, str],
    *,
    json: dict[str, object] | None = None,
):
    return client.post(url, headers={**headers, "Idempotency-Key": _key()}, json=json)


def _code(response) -> str | None:
    body = response.json()
    return (body.get("error") or {}).get("code")


def _create_draft(
    client: TestClient,
    headers: dict[str, str],
    *,
    title: str = "岳麓山到橘子洲",
    summary: str = "从岳麓书院走到橘子洲头",
    **fields: object,
) -> str:
    response = _post(
        client,
        DRAFTS_API,
        headers,
        json={
            "title": title,
            "summary": summary,
            "theme_tags": ["历史"],
            "duration_minutes": 240,
            **fields,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


def _put_node(
    client: TestClient,
    headers: dict[str, str],
    draft_id: str,
    *,
    place_id: uuid.UUID,
    source_id: uuid.UUID,
    if_match: int,
    note: str = "从书院中轴走到江边",
):
    response = client.put(
        f"{DRAFTS_API}/{draft_id}/nodes",
        headers={**headers, "Idempotency-Key": _key(), "If-Match": str(if_match)},
        json={
            "nodes": [
                {
                    "place_id": str(place_id),
                    "stay_minutes": 60,
                    "transport": "walk",
                    "note": note,
                    "source_ids": [str(source_id)],
                }
            ]
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def _submit(client: TestClient, headers: dict[str, str], draft_id: str) -> dict[str, object]:
    response = _post(
        client,
        f"{DRAFTS_API}/{draft_id}/submit",
        headers,
        json={"note": "请审核"},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _approve(
    client: TestClient,
    editor_headers: dict[str, str],
    submission_id: str,
) -> dict[str, object]:
    tasks = client.get(f"{API}/review/tasks", headers=editor_headers, params={"limit": 50})
    assert tasks.status_code == 200, tasks.text
    task = next(item for item in tasks.json()["items"] if item["submission_id"] == submission_id)
    claimed = _post(client, f"{API}/review/tasks/{task['id']}/claim", editor_headers)
    assert claimed.status_code == 200, claimed.text
    decided = _post(
        client,
        f"{API}/review/tasks/{task['id']}/decision",
        editor_headers,
        json={"action": "approve"},
    )
    assert decided.status_code == 200, decided.text
    detail = client.get(f"{API}/submissions/{submission_id}", headers=editor_headers)
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["state"] == "APPROVED"
    return body


def _publish_payload(submission: dict[str, object]) -> dict[str, str]:
    return {
        "version_id": str(submission["version_id"]),
        "content_hash": str(submission["content_hash"]),
    }


def _publish(
    client: TestClient,
    editor_headers: dict[str, str],
    submission: dict[str, object],
):
    return _post(
        client,
        f"{API}/submissions/{submission['id']}/publish",
        editor_headers,
        json=_publish_payload(submission),
    )


def _unpublish(
    client: TestClient,
    editor_headers: dict[str, str],
    publication_id: str,
    *,
    reason: str = "修订后重新发布",
) -> dict[str, object]:
    response = _post(
        client,
        f"{API}/publications/{publication_id}/unpublish",
        editor_headers,
        json={"reason": reason},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _fork(client: TestClient, headers: dict[str, str], route_id: str):
    return _post(client, f"{ROUTES_API}/{route_id}/fork", headers)


def _patch_title(
    client: TestClient,
    headers: dict[str, str],
    draft_id: str,
    *,
    title: str,
    if_match: int,
):
    return client.patch(
        f"{DRAFTS_API}/{draft_id}",
        headers={**headers, "Idempotency-Key": _key(), "If-Match": str(if_match)},
        json={"title": title},
    )


def _add_place(db: Session) -> tuple[uuid.UUID, uuid.UUID]:
    place = Place(
        name="岳麓书院",
        district="岳麓区",
        culture_tags=["书院", "历史"],
        status=PlaceStatus.VERIFIED,
        lat=Decimal("28.186700"),
        lon=Decimal("112.951000"),
    )
    db.add(place)
    db.flush()
    source = PlaceSource(title="地方志", publisher="测试来源")
    db.add(source)
    db.flush()
    db.add(
        PlaceFact(
            place_id=place.id,
            claim="岳麓书院始建于北宋开宝九年",
            confidence=FactConfidence.VERIFIED,
            source_id=source.id,
        )
    )
    db.commit()
    return place.id, source.id


def _clean_image(db: Session, *, owner_id: uuid.UUID = USER_ID) -> MediaAsset:
    asset = MediaAsset(
        owner_id=owner_id,
        object_key=f"clean/{uuid.uuid4()}",
        filename="cover.jpg",
        mime="image/jpeg",
        size=1024,
        zone=MediaZone.CLEAN,
        scan_state=ScanState.CLEAN,
        upload_expires_at=datetime.now(UTC) + timedelta(minutes=10),
    )
    db.add(asset)
    db.commit()
    return asset


def _seed_published_route(
    db: Session,
    *,
    title: str = "旧快照路线",
    owner_id: uuid.UUID = USER_ID,
    channel: str = "user",
    cover_asset_id: uuid.UUID | None = None,
    snapshot: dict[str, object] | None = None,
    created_at: datetime | None = None,
) -> tuple[uuid.UUID, uuid.UUID]:
    """直接造一条带 PUBLISHED 发布记录的稳定路线。

    用于模拟历史版本快照和封面隔离；正常升级链走真实审核/发布接口。
    """
    draft = RouteDraft(
        owner_id=owner_id,
        title=title,
        summary="历史数据摘要",
        cover_asset_id=cover_asset_id,
        theme_tags=["历史"],
        duration_minutes=180,
        channel=channel,
        state=DraftState.APPROVED_LOCKED,
        lock_version=1,
    )
    db.add(draft)
    db.flush()
    version = RouteVersion(
        draft_id=draft.id,
        version_no=1,
        snapshot=snapshot
        or {
            "title": title,
            "summary": "历史数据摘要",
            "cover_asset_id": str(cover_asset_id) if cover_asset_id is not None else None,
            "channel": channel,
            "theme_tags": ["历史"],
            "audience": [],
            "duration_minutes": 180,
            "nodes": [],
        },
        content_hash="b" * 64,
        created_by=owner_id,
        created_at=created_at or datetime.now(UTC),
    )
    db.add(version)
    db.flush()
    routes = RoutesService(db)
    route_id = routes.bind_route_id(draft_id=draft.id, version_id=version.id)
    db.refresh(version)
    routes.sync_published_route(route_id=route_id, version=version, draft=draft)
    submission = Submission(
        draft_id=draft.id,
        route_id=route_id,
        version_id=version.id,
        content_hash=version.content_hash,
        submitted_by=owner_id,
        state=SubmissionState.APPROVED,
        note="历史数据回放",
    )
    db.add(submission)
    db.flush()
    db.add(
        Publication(
            submission_id=submission.id,
            route_id=route_id,
            version_id=version.id,
            content_hash=version.content_hash,
            state=PublicationState.PUBLISHED,
            published_by=ADMIN_ID,
            published_at=version.created_at,
        )
    )
    db.commit()
    return route_id, version.id


# ===== 真实 Publication 多版本升级闭环 =====
def test_real_publication_multiversion_fork_upgrade_flow(
    client: TestClient,
    db_session: Session,
    user_headers: dict[str, str],
    editor_headers: dict[str, str],
) -> None:
    place_id, source_id = _add_place(db_session)
    old_title = "岳麓山到橘子洲"
    draft_id = _create_draft(client, user_headers, title=old_title)
    nodes = _put_node(
        client,
        user_headers,
        draft_id,
        place_id=place_id,
        source_id=source_id,
        if_match=1,
    )
    assert nodes["nodes"][0]["note"] == "从书院中轴走到江边"

    submission1 = _submit(client, user_headers, draft_id)
    first_detail = client.get(f"{API}/submissions/{submission1['id']}", headers=user_headers).json()
    assert first_detail["previous_snapshot"] is None
    assert first_detail["current_publication_id"] is None
    approved1 = _approve(client, editor_headers, str(submission1["id"]))
    published1 = _publish(client, editor_headers, approved1)
    assert published1.status_code == 201, published1.text
    pub1 = published1.json()
    route_id = pub1["route_id"]
    assert pub1["version_id"] == submission1["version_id"]
    assert pub1["state"] == "PUBLISHED"

    # 上线后的公开接口、节点字段、缓存头和版本历史
    detail = client.get(f"{ROUTES_API}/{route_id}")
    assert detail.status_code == 200, detail.text
    detail_body = detail.json()
    item = detail_body["days"][0]["items"][0]
    assert item["note"] == "从书院中轴走到江边"
    assert item["source_ids"] == [str(source_id)]
    assert item["confidence"] == "verified"
    assert item["place_missing"] is False
    assert detail.headers["Cache-Control"] == "public, no-cache"
    # CORS 中间件也会追加 Origin，这里只确认登录态变化会区分缓存
    assert "Authorization" in detail.headers["Vary"]
    etag = detail.headers["ETag"]
    assert (
        client.get(f"{ROUTES_API}/{route_id}", headers={"If-None-Match": etag}).status_code == 304
    )

    listed = client.get(f"{ROUTES_API}", params={"city": "长沙市", "sort": "latest"})
    assert listed.status_code == 200, listed.text
    assert [item["id"] for item in listed.json()["items"]] == [route_id]
    assert listed.headers["Cache-Control"] == "public, no-cache"
    list_etag = listed.headers["ETag"]
    assert (
        client.get(
            f"{ROUTES_API}",
            params={"city": "长沙市", "sort": "latest"},
            headers={"If-None-Match": list_etag},
        ).status_code
        == 304
    )

    anonymous_versions = client.get(f"{ROUTES_API}/{route_id}/versions")
    assert anonymous_versions.status_code == 401
    versions1 = client.get(f"{ROUTES_API}/{route_id}/versions", headers=user_headers)
    assert versions1.status_code == 200, versions1.text
    assert [entry["id"] for entry in versions1.json()["items"]] == [submission1["version_id"]]

    # 在 v1 上留下收藏和评论，升级后必须仍在同一 route_id 下
    favorite = _post(client, f"{ROUTES_API}/{route_id}/favorite", user_headers)
    assert favorite.status_code == 204, favorite.text
    comment = _post(
        client,
        f"{ROUTES_API}/{route_id}/comments",
        user_headers,
        json={"body": "第一版就走这条线"},
    )
    assert comment.status_code == 201, comment.text

    # 作者 Fork：保留 route_id，挂新草稿
    fork = _fork(client, user_headers, route_id)
    assert fork.status_code == 201, fork.text
    fork_body = fork.json()
    fork_id = fork_body["id"]
    assert fork_body["route_id"] == route_id
    assert fork_body["base_version_id"] == submission1["version_id"]
    assert fork_body["state"] == "EDITING"
    fork_detail = client.get(f"{DRAFTS_API}/{fork_id}", headers=user_headers)
    assert fork_detail.status_code == 200, fork_detail.text
    assert fork_detail.json()["nodes"][0]["source_ids"] == [str(source_id)]

    # 修改标题后提交 v2；previous_snapshot 必须回退到 base_version_id 指向的 v1
    new_title = "岳麓山到橘子洲（修订版）"
    patched = _patch_title(
        client,
        user_headers,
        fork_id,
        title=new_title,
        if_match=fork_body["lock_version"],
    )
    assert patched.status_code == 200, patched.text
    submission2 = _submit(client, user_headers, fork_id)
    second_detail = client.get(
        f"{API}/submissions/{submission2['id']}", headers=user_headers
    ).json()
    assert second_detail["previous_snapshot"]["title"] == old_title
    assert second_detail["previous_snapshot"]["nodes"][0]["place_id"] == str(place_id)
    assert second_detail["current_publication_id"] == pub1["id"]

    approved2 = _approve(client, editor_headers, str(submission2["id"]))
    conflict = _publish(client, editor_headers, approved2)
    assert conflict.status_code == 409, conflict.text
    assert _code(conflict) == "ROUTE_ALREADY_PUBLISHED"

    # 冲突不改变线上版本
    still_v1 = client.get(f"{ROUTES_API}/{route_id}").json()
    assert still_v1["version_id"] == submission1["version_id"]
    assert still_v1["title"] == old_title
    still_versions = client.get(f"{ROUTES_API}/{route_id}/versions", headers=user_headers)
    assert [entry["id"] for entry in still_versions.json()["items"]] == [submission1["version_id"]]

    # 下线旧发布记录后，公开读立即 404；再发布 v2
    unpub = _unpublish(client, editor_headers, pub1["id"])
    assert unpub["state"] == "UNPUBLISHED"
    assert client.get(f"{ROUTES_API}/{route_id}").status_code == 404
    assert client.get(f"{ROUTES_API}/{route_id}/versions", headers=user_headers).status_code == 404

    published2 = _publish(client, editor_headers, approved2)
    assert published2.status_code == 201, published2.text
    pub2 = published2.json()
    assert pub2["route_id"] == route_id
    assert pub2["version_id"] == submission2["version_id"]

    current = client.get(f"{ROUTES_API}/{route_id}").json()
    assert current["title"] == new_title
    assert current["version_id"] == submission2["version_id"]
    assert current["favorite_count"] == 1
    assert current["comment_count"] == 1
    assert current["is_favorited"] is False
    authed = client.get(f"{ROUTES_API}/{route_id}", headers=user_headers).json()
    assert authed["is_favorited"] is True
    assert authed["days"][0]["items"][0]["confidence"] == "verified"

    versions2 = client.get(f"{ROUTES_API}/{route_id}/versions", headers=user_headers)
    assert versions2.status_code == 200, versions2.text
    entries = versions2.json()["items"]
    assert [entry["id"] for entry in entries] == [
        submission2["version_id"],
        submission1["version_id"],
    ]
    # 版本号按草稿独立分配：作者 Fork 出来的新草稿从 1 重新开始
    assert [entry["version_no"] for entry in entries] == [1, 1]

    # v1 快照不可变；主表指针切到 v2
    db_session.expire_all()
    v1 = db_session.get(RouteVersion, uuid.UUID(str(submission1["version_id"])))
    assert v1 is not None
    assert v1.snapshot["title"] == old_title
    assert v1.content_hash == submission1["content_hash"]
    route_row = db_session.get(Route, uuid.UUID(route_id))
    assert route_row is not None
    assert route_row.current_version_id == uuid.UUID(str(submission2["version_id"]))

    comments = client.get(f"{ROUTES_API}/{route_id}/comments").json()["items"]
    assert [entry["body"] for entry in comments] == ["第一版就走这条线"]

    publications = client.get(
        f"{API}/publications",
        headers=editor_headers,
        params={"state": "PUBLISHED", "limit": 50},
    )
    assert publications.status_code == 200, publications.text
    assert pub2["id"] in [entry["id"] for entry in publications.json()["items"]]


# ===== 连续多代 Fork：v1 → v2 → v3 =====
def test_three_generations_fork_and_republish_keep_route_identity(
    client: TestClient,
    db_session: Session,
    user_headers: dict[str, str],
    editor_headers: dict[str, str],
) -> None:
    draft_id = _create_draft(client, user_headers, title="多代路线 v1")
    submission = _submit(client, user_headers, draft_id)
    approved = _approve(client, editor_headers, str(submission["id"]))
    published = _publish(client, editor_headers, approved)
    assert published.status_code == 201, published.text
    current_pub = published.json()
    route_id = current_pub["route_id"]
    versions = [str(submission["version_id"])]

    for number in (2, 3):
        fork = _fork(client, user_headers, route_id)
        assert fork.status_code == 201, fork.text
        fork_body = fork.json()
        assert fork_body["base_version_id"] == versions[-1]
        patched = _patch_title(
            client,
            user_headers,
            fork_body["id"],
            title=f"多代路线 v{number}",
            if_match=fork_body["lock_version"],
        )
        assert patched.status_code == 200, patched.text

        submission = _submit(client, user_headers, str(fork_body["id"]))
        approved = _approve(client, editor_headers, str(submission["id"]))
        conflict = _publish(client, editor_headers, approved)
        assert conflict.status_code == 409
        assert _code(conflict) == "ROUTE_ALREADY_PUBLISHED"

        _unpublish(client, editor_headers, current_pub["id"])
        published = _publish(client, editor_headers, approved)
        assert published.status_code == 201, published.text
        current_pub = published.json()
        assert current_pub["route_id"] == route_id
        assert current_pub["version_id"] == submission["version_id"]
        versions.append(str(submission["version_id"]))

        detail = client.get(f"{ROUTES_API}/{route_id}")
        assert detail.status_code == 200, detail.text
        assert detail.json()["title"] == f"多代路线 v{number}"

        listed = client.get(f"{ROUTES_API}/{route_id}/versions", headers=user_headers)
        assert listed.status_code == 200, listed.text
        assert [entry["id"] for entry in listed.json()["items"]] == list(reversed(versions))
        assert [entry["version_no"] for entry in listed.json()["items"]] == [1] * number

        db_session.expire_all()
        route_row = db_session.get(Route, uuid.UUID(route_id))
        assert route_row is not None
        assert route_row.current_version_id == uuid.UUID(str(submission["version_id"]))

    # v1 快照在连续升级后仍保留原内容
    v1 = db_session.get(RouteVersion, uuid.UUID(versions[0]))
    assert v1 is not None
    assert v1.snapshot["title"] == "多代路线 v1"
    latest_versions = client.get(f"{ROUTES_API}/{route_id}/versions", headers=user_headers).json()
    assert [entry["version_no"] for entry in latest_versions["items"]] == [1, 1, 1]


# ===== 历史旧快照与旧公开接口兼容 =====
def test_legacy_snapshot_missing_fields_reads_and_forks_without_500(
    client: TestClient,
    db_session: Session,
    user_headers: dict[str, str],
    editor_headers: dict[str, str],
) -> None:
    place_id, _source_id = _add_place(db_session)
    old_snapshot = {
        "title": "旧快照路线",
        "summary": "没有 cover/channel/audience/source_ids 的历史数据",
        "theme_tags": ["历史"],
        "duration_minutes": 180,
        "nodes": [
            {
                "position": 1,
                "place_id": str(place_id),
                "stay_minutes": 45,
            }
        ],
    }
    route_id, version_id = _seed_published_route(
        db_session,
        title="旧快照路线",
        snapshot=old_snapshot,
    )

    detail = client.get(f"{ROUTES_API}/{route_id}")
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["title"] == "旧快照路线"
    assert body["channel"] == "user"
    assert body["cover_url"] is None
    assert body["author"]["id"] == str(USER_ID)
    item = body["days"][0]["items"][0]
    assert item["place"]["id"] == str(place_id)
    assert item["note"] is None
    assert item["source_ids"] == []
    assert item["confidence"] == "verified"
    assert item["place_missing"] is False

    listed = client.get(f"{ROUTES_API}", params={"city": "长沙", "sort": "latest"})
    assert listed.status_code == 200, listed.text
    assert str(route_id) in [entry["id"] for entry in listed.json()["items"]]

    versions = client.get(f"{ROUTES_API}/{route_id}/versions", headers=user_headers)
    assert versions.status_code == 200, versions.text
    assert [entry["id"] for entry in versions.json()["items"]] == [str(version_id)]

    publications = client.get(
        f"{API}/publications",
        headers=editor_headers,
        params={"state": "PUBLISHED", "limit": 50},
    )
    assert publications.status_code == 200, publications.text
    assert str(route_id) in [entry["route_id"] for entry in publications.json()["items"]]

    fork = _fork(client, user_headers, route_id)
    assert fork.status_code == 201, fork.text
    fork_body = fork.json()
    assert fork_body["route_id"] == str(route_id)
    assert fork_body["base_version_id"] == str(version_id)
    assert fork_body["cover_asset_id"] is None
    assert fork_body["cover_url"] is None

    fork_detail = client.get(f"{DRAFTS_API}/{fork_body['id']}", headers=user_headers)
    assert fork_detail.status_code == 200, fork_detail.text
    node = fork_detail.json()["nodes"][0]
    assert node["place"]["id"] == str(place_id)
    assert node["stay_minutes"] == 45
    assert node["transport"] is None
    assert node["note"] is None
    assert node["source_ids"] == []
    # 旧快照本来就没有 media_asset_ids 键，这里验证回退为空列表；
    # 有媒体时的作者/非作者隔离由下一条用例覆盖。
    assert node["media_asset_ids"] == []


def test_fork_node_media_assets_are_author_only_and_snapshot_immutable(
    client: TestClient,
    db_session: Session,
    user_headers: dict[str, str],
    admin_headers: dict[str, str],
) -> None:
    place_id, _source_id = _add_place(db_session)
    asset = _clean_image(db_session)
    snapshot = {
        "title": "带节点媒体的旧快照",
        "summary": "节点媒体只复制给作者",
        "channel": "official",
        "theme_tags": ["历史"],
        "audience": [],
        "duration_minutes": 180,
        "nodes": [
            {
                "position": 1,
                "place_id": str(place_id),
                "stay_minutes": 45,
                "media_asset_ids": [str(asset.id)],
            }
        ],
    }
    route_id, version_id = _seed_published_route(db_session, snapshot=snapshot)

    author_fork = _fork(client, user_headers, route_id)
    assert author_fork.status_code == 201, author_fork.text
    author_body = author_fork.json()
    author_detail = client.get(f"{DRAFTS_API}/{author_body['id']}", headers=user_headers)
    assert author_detail.status_code == 200, author_detail.text
    assert author_detail.json()["nodes"][0]["media_asset_ids"] == [str(asset.id)]

    other_fork = _fork(client, admin_headers, route_id)
    assert other_fork.status_code == 201, other_fork.text
    other_body = other_fork.json()
    assert other_body["route_id"] is None
    other_detail = client.get(f"{DRAFTS_API}/{other_body['id']}", headers=admin_headers)
    assert other_detail.status_code == 200, other_detail.text
    assert other_detail.json()["nodes"][0]["media_asset_ids"] == []

    # 原版本的快照在两次 Fork 后保持不可变。
    db_session.expire_all()
    original = db_session.get(RouteVersion, version_id)
    assert original is not None
    assert original.snapshot["nodes"][0]["media_asset_ids"] == [str(asset.id)]


# ===== 封面 Fork 隔离 =====
def test_author_fork_keeps_cover_and_non_author_clears_it(
    client: TestClient,
    db_session: Session,
    user_headers: dict[str, str],
    admin_headers: dict[str, str],
) -> None:
    asset = _clean_image(db_session)
    route_id, version_id = _seed_published_route(
        db_session,
        title="带封面的路线",
        channel="official",
        cover_asset_id=asset.id,
    )

    author_fork = _fork(client, user_headers, route_id)
    assert author_fork.status_code == 201, author_fork.text
    author_body = author_fork.json()
    assert author_body["route_id"] == str(route_id)
    assert author_body["base_version_id"] == str(version_id)
    assert author_body["cover_asset_id"] == str(asset.id)
    assert author_body["cover_url"] == f"{MEDIA_API}/{asset.id}/file"

    other_fork = _fork(client, admin_headers, route_id)
    assert other_fork.status_code == 201, other_fork.text
    other_body = other_fork.json()
    assert other_body["route_id"] is None
    assert other_body["cover_asset_id"] is None
    assert other_body["cover_url"] is None


# ===== seed_demo 的 16 条已发布演示路线可直接 Fork =====
def test_seed_demo_published_routes_can_all_be_forked(
    tmp_path: Path,
    monkeypatch,
) -> None:
    url = f"sqlite:///{(tmp_path / 'seed-fork.db').as_posix()}"
    monkeypatch.setattr(app_config.settings, "database_url", url)
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    config.set_main_option("sqlalchemy.url", url)
    command.upgrade(config, "head")

    result = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "seed_demo.py"),
            "--database-url",
            url,
        ],
        cwd=API_DIR,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=180,
    )
    assert result.returncode == 0, result.stdout + result.stderr

    engine = create_engine(url, connect_args={"check_same_thread": False})
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    try:
        with factory() as session:
            demo_user = session.scalar(select(User).where(User.username == "demo@demo.local"))
            assert demo_user is not None
            route_ids = list(
                session.scalars(select(Route.id).where(Route.status == RouteStatus.PUBLISHED))
            )
        assert len(route_ids) == 16

        def _override(request: Request):
            db = factory()
            request.state.db = db
            try:
                yield db
                if db.in_transaction():
                    db.rollback()
            finally:
                db.close()

        app.dependency_overrides[get_db] = _override
        try:
            headers = {
                "Authorization": "Bearer "
                + create_access_token(
                    user_id=str(demo_user.id),
                    username=demo_user.username,
                    role="user",
                )
            }
            with TestClient(app) as test_client:
                for route_id in route_ids:
                    response = test_client.post(
                        f"{ROUTES_API}/{route_id}/fork",
                        headers={**headers, "Idempotency-Key": _key()},
                    )
                    assert response.status_code == 201, f"fork {route_id} 失败：{response.text}"
                    body = response.json()
                    assert body["route_id"] is None
                    assert body["state"] == "EDITING"
                    assert body["base_version_id"]
        finally:
            app.dependency_overrides.clear()
    finally:
        engine.dispose()
