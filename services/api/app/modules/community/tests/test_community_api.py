"""CM-01/02/03 + 公开路线浏览：评论、置顶、收藏、列表筛选与游标分页。

卡面验收：匿名 401、评论越权 403、置顶每人一条、收藏幂等、只列已发布、
未发布/不存在同 404、坏游标 400、写操作落审计。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.pagination import DEFAULT_LIMIT
from app.modules.audit.models import AuditLog
from app.modules.catalog.models import FactConfidence, Place, PlaceFact, PlaceSource, PlaceStatus
from app.modules.community.models import Comment, CommunityIdempotencyResponse, Favorite
from app.modules.community.repository import CommunityRepository
from app.modules.community.service import CommunityService
from app.modules.media.models import MediaAsset, MediaZone, ScanState
from app.modules.moderation.models import Publication, PublicationState
from app.modules.routes.models import RouteDraft, RouteVersion
from app.modules.routes.service import RoutesService

# 与 conftest 种的两个账号一致（conftest 里是字符串常量，这里用 UUID 方便落库）
ADMIN_ID = uuid.UUID("11111111-1111-1111-1111-111111111111")
USER_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")

ROUTES_API = "/api/v1/routes"
COMMENTS_API = "/api/v1/comments"


def _key() -> str:
    return str(uuid.uuid4())


# ---------- 造数据 ----------


def _place(db: Session) -> uuid.UUID:
    place = Place(
        id=uuid.uuid4(),
        name="岳麓书院",
        district="岳麓区",
        lat=28.186,
        lon=112.951,
        culture_tags=["书院", "历史"],
        status=PlaceStatus.VERIFIED,
    )
    db.add(place)
    db.flush()
    return place.id


def _cover_asset(
    db: Session,
    *,
    owner_id: uuid.UUID = ADMIN_ID,
    zone: MediaZone = MediaZone.CLEAN,
    scan_state: ScanState = ScanState.CLEAN,
) -> uuid.UUID:
    asset = MediaAsset(
        owner_id=owner_id,
        object_key=f"clean/{uuid.uuid4()}",
        filename="cover.jpg",
        mime="image/jpeg",
        size=1024,
        zone=zone,
        scan_state=scan_state,
        upload_expires_at=datetime.now(UTC) + timedelta(minutes=10),
    )
    db.add(asset)
    db.flush()
    return asset.id


def _snapshot(
    *,
    title: str,
    theme_tags: list[str],
    duration_minutes: int | None,
    place_id: uuid.UUID | None,
    price_min: int | None,
    price_max: int | None,
    audience: list[str] | None = None,
    note: str | None = None,
    source_ids: list[str] | None = None,
    cover_asset_id: uuid.UUID | None = None,
) -> dict:
    return {
        "title": title,
        "summary": "从东方红广场上山",
        "cover_asset_id": str(cover_asset_id) if cover_asset_id is not None else None,
        "theme_tags": theme_tags,
        "audience": audience or [],
        "duration_minutes": duration_minutes,
        "nodes": [
            {
                "position": 1,
                "place_id": str(place_id or uuid.uuid4()),
                "stay_minutes": 60,
                "transport": "walk",
                "note": note,
                "source_ids": source_ids or [],
                "price_min": price_min,
                "price_max": price_max,
            }
        ],
    }


def _published_route(
    db: Session,
    *,
    author_id: uuid.UUID = ADMIN_ID,
    title: str = "岳麓山半日",
    theme_tags: list[str] | None = None,
    duration_minutes: int | None = 240,
    published_at: datetime | None = None,
    place_id: uuid.UUID | None = None,
    price_min: int | None = 1000,
    price_max: int | None = 2000,
    audience: list[str] | None = None,
    note: str | None = None,
    source_ids: list[str] | None = None,
    cover_asset_id: uuid.UUID | None = None,
) -> uuid.UUID:
    """造一条「已发布」路线：版本 + 一条 PUBLISHED 发布记录（真实发布流程的形状）。"""
    tags = theme_tags or ["历史"]
    draft = RouteDraft(
        owner_id=author_id,
        title=title,
        summary="从东方红广场上山",
        cover_asset_id=cover_asset_id,
        theme_tags=tags,
        duration_minutes=duration_minutes,
    )
    db.add(draft)
    db.flush()
    route_id = uuid.uuid4()
    version = RouteVersion(
        route_id=route_id,
        draft_id=draft.id,
        version_no=1,
        snapshot=_snapshot(
            title=title,
            theme_tags=tags,
            duration_minutes=duration_minutes,
            place_id=place_id,
            price_min=price_min,
            price_max=price_max,
            audience=audience,
            note=note,
            source_ids=source_ids,
            cover_asset_id=cover_asset_id,
        ),
        content_hash="a" * 64,
        created_by=author_id,
        created_at=published_at or datetime.now(UTC),
    )
    db.add(version)
    db.flush()
    # 公开读只认 routes 主表；造数据时必须把发布动作同步到主表。
    RoutesService(db).sync_published_route(route_id=route_id, version=version)
    db.add(
        Publication(
            submission_id=uuid.uuid4(),
            route_id=route_id,
            version_id=version.id,
            content_hash=version.content_hash,
            state=PublicationState.PUBLISHED,
            published_by=author_id,
            published_at=version.created_at,
        )
    )
    db.commit()
    return route_id


def _unpublished_draft(db: Session, *, owner_id: uuid.UUID = USER_ID) -> uuid.UUID:
    """草稿 + 冻结版本，但版本没有 route_id：发布前不属于任何 route。"""
    draft = RouteDraft(owner_id=owner_id, title="还没发布的草稿", summary="草稿")
    db.add(draft)
    db.flush()
    db.add(
        RouteVersion(
            route_id=None,
            draft_id=draft.id,
            version_no=1,
            snapshot=_snapshot(
                title="还没发布的草稿",
                theme_tags=["历史"],
                duration_minutes=120,
                place_id=None,
                price_min=None,
                price_max=None,
            ),
            content_hash="b" * 64,
            created_by=owner_id,
        )
    )
    db.commit()
    return draft.id


def _post_comment(
    client: TestClient,
    headers: dict[str, str],
    route_id: uuid.UUID,
    body: str = "周末走过，很棒",
) -> str:
    response = client.post(
        f"{ROUTES_API}/{route_id}/comments",
        json={"body": body},
        headers={**headers, "Idempotency-Key": _key()},
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


# ---------- 公开列表 / 详情 / 版本 ----------


def test_public_list_only_returns_published(client: TestClient, db_session: Session) -> None:
    published = _published_route(db_session, title="已发布路线")
    draft_id = _unpublished_draft(db_session)

    body = client.get(ROUTES_API).json()

    assert [item["id"] for item in body["items"]] == [str(published)]
    assert body["next_cursor"] is None
    summary = body["items"][0]
    assert summary["channel"] == "user"
    assert summary["author"] == {"id": str(ADMIN_ID), "username": "boss"}
    assert summary["comment_count"] == 0
    assert summary["favorite_count"] == 0
    # 草稿不属于任何 route：用它自己的 id 查详情，和随便一个 UUID 一样 404。
    assert client.get(f"{ROUTES_API}/{draft_id}").status_code == 404
    assert client.get(f"{ROUTES_API}/{uuid.uuid4()}").status_code == 404


def test_unpublished_route_is_not_public(client: TestClient, db_session: Session) -> None:
    """下线只改 publications.state；版本行的 route_id 仍留着，不能据此继续公开。"""
    alive = _published_route(db_session, title="还在线")
    gone = _published_route(db_session, title="已经下线")
    publication = db_session.execute(
        select(Publication).where(Publication.route_id == gone)
    ).scalar_one()
    publication.state = PublicationState.UNPUBLISHED
    RoutesService(db_session).mark_route_unpublished(route_id=gone)
    db_session.commit()

    body = client.get(ROUTES_API).json()

    assert [item["id"] for item in body["items"]] == [str(alive)]
    assert client.get(f"{ROUTES_API}/{gone}").status_code == 404


def test_list_filters(client: TestClient, db_session: Session) -> None:
    place_id = _place(db_session)
    historical = _published_route(
        db_session,
        title="历史路线",
        theme_tags=["历史"],
        duration_minutes=180,
        place_id=place_id,
        published_at=datetime.now(UTC) - timedelta(minutes=5),
    )
    natural = _published_route(
        db_session,
        title="自然路线",
        theme_tags=["自然"],
        duration_minutes=300,
        published_at=datetime.now(UTC) - timedelta(minutes=1),
    )

    def ids(**params: object) -> list[str]:
        return [item["id"] for item in client.get(ROUTES_API, params=params).json()["items"]]

    assert ids(theme="历史") == [str(historical)]
    assert ids(q="自然") == [str(natural)]
    assert ids(duration="0-200") == [str(historical)]
    # 排序：默认按收藏数倒序（同数看发布时间），扩展参数 latest/oldest 按发布时间
    assert ids() == [str(natural), str(historical)]
    assert ids(sort="latest") == [str(natural), str(historical)]
    assert ids(sort="oldest") == [str(historical), str(natural)]
    # 没有 city/channel 字段：非长沙城市与 official 渠道都只能给空页
    assert ids(city="beijing") == []
    assert ids(city="长沙") == [str(natural), str(historical)]
    assert ids(channel="official") == []
    assert client.get(ROUTES_API, params={"duration": "bad"}).status_code == 400


def test_list_default_sorts_by_favorites(client: TestClient, db_session: Session) -> None:
    """默认按收藏数倒序；游标必须带着收藏数才能翻页，换排序模式要报坏游标。"""
    popular = _published_route(
        db_session,
        title="被收藏的路线",
        published_at=datetime.now(UTC) - timedelta(minutes=10),
    )
    fresh = _published_route(
        db_session,
        title="新发布但没人收藏",
        published_at=datetime.now(UTC) - timedelta(minutes=1),
    )
    # 唯一约束是 (user_id, route_id)，两个不同用户各收藏一次。
    db_session.add(Favorite(user_id=ADMIN_ID, route_id=popular))
    db_session.add(Favorite(user_id=USER_ID, route_id=popular))
    db_session.commit()

    first = client.get(ROUTES_API, params={"limit": 1}).json()
    assert [item["id"] for item in first["items"]] == [str(popular)]
    assert first["items"][0]["favorite_count"] == 2
    assert first["next_cursor"] is not None

    second = client.get(ROUTES_API, params={"limit": 1, "cursor": first["next_cursor"]}).json()
    assert [item["id"] for item in second["items"]] == [str(fresh)]
    assert second["next_cursor"] is None

    # 显式 latest 仍按发布时间倒序；热门把发布时间更早的路线排到前面。
    latest = client.get(ROUTES_API, params={"sort": "latest"}).json()
    assert [item["id"] for item in latest["items"]] == [str(fresh), str(popular)]

    # 排序模式与游标不一致时直接 400，不悄悄给出错位结果。
    mismatched = client.get(ROUTES_API, params={"sort": "latest", "cursor": first["next_cursor"]})
    assert mismatched.status_code == 400
    assert mismatched.json()["error"]["code"] == "INVALID_CURSOR"


def test_public_list_skips_full_loads_and_batches_sql(
    client: TestClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """列表路径不能再全量拉路线/收藏 map，每批只走 SQL 游标分页。"""
    _published_route(db_session, title="路线甲", published_at=datetime.now(UTC))
    _published_route(db_session, title="路线乙", published_at=datetime.now(UTC))

    calls: list[dict[str, object]] = []
    original = RoutesService.list_public_route_batch

    def spy(self: RoutesService, **kwargs: object) -> object:
        calls.append(kwargs)
        return original(self, **kwargs)

    def forbid(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("公开列表不应再全量加载路线或收藏 map")

    monkeypatch.setattr(RoutesService, "list_public_route_batch", spy)
    monkeypatch.setattr(RoutesService, "list_public_route_rows", forbid)
    monkeypatch.setattr(CommunityService, "favorite_counts_map", forbid)

    hot = client.get(ROUTES_API)
    assert hot.status_code == 200, hot.text
    assert calls and calls[0]["sort"] == "hot"
    assert calls[0]["favorite_counts_query"] is not None
    assert calls[0]["limit"] == DEFAULT_LIMIT + 1

    calls.clear()
    latest = client.get(ROUTES_API, params={"sort": "latest"})
    assert latest.status_code == 200, latest.text
    assert calls and calls[0]["favorite_counts_query"] is None


def test_public_list_scan_cap_still_returns_continuation_in_batches(
    client: TestClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for index in range(5):
        _published_route(
            db_session,
            title=f"历史路线 {index}",
            theme_tags=["历史"],
            published_at=datetime.now(UTC) - timedelta(minutes=index),
        )
    calls: list[dict[str, object]] = []
    original = RoutesService.list_public_route_batch

    def spy(self: RoutesService, **kwargs: object) -> object:
        calls.append(kwargs)
        return original(self, **kwargs)

    monkeypatch.setattr(RoutesService, "list_public_route_batch", spy)
    monkeypatch.setattr("app.modules.discovery.service.DEFAULT_LIMIT", 2)
    monkeypatch.setattr("app.modules.discovery.service._MAX_SCAN_BATCHES", 2)

    first = client.get(ROUTES_API, params={"theme": "美食", "limit": 1})
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["items"] == []
    assert body["next_cursor"] is not None
    assert len(calls) == 2
    assert [call["limit"] for call in calls] == [2, 2]
    assert calls[0]["after"] is None
    assert calls[1]["after"] is not None


def test_public_list_hot_paginates_equal_favorite_counts(
    client: TestClient, db_session: Session
) -> None:
    base = datetime.now(UTC) - timedelta(hours=1)
    route_ids = [
        _published_route(
            db_session,
            title=f"同收藏路线{index}",
            published_at=base + timedelta(minutes=index),
        )
        for index in range(3)
    ]
    for route_id in route_ids:
        db_session.add(Favorite(user_id=uuid.uuid4(), route_id=route_id))
    db_session.commit()

    collected: list[str] = []
    cursor: str | None = None
    for _ in range(5):
        params: dict[str, object] = {"limit": 1}
        if cursor is not None:
            params["cursor"] = cursor
        body = client.get(ROUTES_API, params=params).json()
        collected.extend(item["id"] for item in body["items"])
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert collected == [str(route_id) for route_id in reversed(route_ids)]


def test_public_list_latest_and_oldest_paginate_by_cursor(
    client: TestClient, db_session: Session
) -> None:
    base = datetime.now(UTC) - timedelta(hours=1)
    route_ids = [
        _published_route(
            db_session,
            title=f"分页路线{index}",
            published_at=base + timedelta(minutes=index),
        )
        for index in range(3)
    ]

    def collect(sort: str) -> list[str]:
        result: list[str] = []
        cursor: str | None = None
        for _ in range(5):
            params: dict[str, object] = {"sort": sort, "limit": 1}
            if cursor is not None:
                params["cursor"] = cursor
            body = client.get(ROUTES_API, params=params).json()
            result.extend(item["id"] for item in body["items"])
            cursor = body["next_cursor"]
            if cursor is None:
                break
        return result

    assert collect("latest") == [str(route_id) for route_id in reversed(route_ids)]
    assert collect("oldest") == [str(route_id) for route_id in route_ids]


def test_route_detail_days_and_etag(client: TestClient, db_session: Session) -> None:
    place_id = _place(db_session)
    route_id = _published_route(db_session, place_id=place_id)

    response = client.get(f"{ROUTES_API}/{route_id}")

    assert response.status_code == 200
    detail = response.json()
    assert detail["version_id"]
    assert detail["content_hash"] == "a" * 64
    assert detail["is_favorited"] is False
    assert detail["days"][0]["day_index"] == 1
    item = detail["days"][0]["items"][0]
    assert item["place"]["name"] == "岳麓书院"
    assert (item["price_min"], item["price_max"]) == (1000, 2000)
    etag = response.headers["ETag"]
    assert response.headers["Cache-Control"] == "public, no-cache"
    cached = client.get(f"{ROUTES_API}/{route_id}", headers={"If-None-Match": etag})
    assert cached.status_code == 304
    assert cached.content == b""
    assert cached.headers["ETag"] == etag
    assert cached.headers["Cache-Control"] == "public, no-cache"


def test_route_list_sets_etag_and_serves_304(client: TestClient, db_session: Session) -> None:
    """列表也带 ETag/Cache-Control；内容没变时 304，不用重复下载一页。"""
    _published_route(db_session)

    first = client.get(ROUTES_API)
    assert first.status_code == 200
    etag = first.headers["ETag"]
    assert etag.startswith('"')
    assert first.headers["Cache-Control"] == "public, no-cache"

    cached = client.get(ROUTES_API, headers={"If-None-Match": etag})
    assert cached.status_code == 304
    assert cached.content == b""
    assert cached.headers["ETag"] == etag

    # 换一种筛选（内容不同）必须换标签，否则会拿到上一页的缓存。
    other = client.get(ROUTES_API, params={"q": "不存在的路线"})
    assert other.status_code == 200
    assert other.headers["ETag"] != etag


def test_versions_require_login_and_published(
    client: TestClient, db_session: Session, user_headers: dict[str, str]
) -> None:
    route_id = _published_route(db_session)

    assert client.get(f"{ROUTES_API}/{route_id}/versions").status_code == 401
    listed = client.get(f"{ROUTES_API}/{route_id}/versions", headers=user_headers)
    assert listed.status_code == 200
    assert [item["version_no"] for item in listed.json()["items"]] == [1]
    missing = client.get(f"{ROUTES_API}/{uuid.uuid4()}/versions", headers=user_headers)
    assert missing.status_code == 404


# ---------- 评论 ----------


def test_comment_requires_login_and_validates_body(
    client: TestClient, db_session: Session, user_headers: dict[str, str]
) -> None:
    route_id = _published_route(db_session)
    url = f"{ROUTES_API}/{route_id}/comments"

    assert client.post(url, json={"body": "好路线"}).status_code == 401

    blank = client.post(
        url, json={"body": "   "}, headers={**user_headers, "Idempotency-Key": _key()}
    )
    assert blank.status_code == 422
    assert blank.json()["error"]["details"][0]["field"] == "body"

    too_long = client.post(
        url, json={"body": "字" * 501}, headers={**user_headers, "Idempotency-Key": _key()}
    )
    assert too_long.status_code == 422

    ok = client.post(
        url,
        json={"body": "  周末走过，很棒  "},
        headers={**user_headers, "Idempotency-Key": _key()},
    )
    assert ok.status_code == 201
    comment = ok.json()
    assert comment["body"] == "周末走过，很棒"
    assert comment["pinned"] is False
    assert comment["author"] == {"id": str(USER_ID), "username": "xiaoming"}

    # 未发布 / 不存在的路线不可评论（同 404，不泄露存在性）
    ghost = client.post(
        f"{ROUTES_API}/{uuid.uuid4()}/comments",
        json={"body": "有人吗"},
        headers={**user_headers, "Idempotency-Key": _key()},
    )
    assert ghost.status_code == 404


def test_pin_only_route_author(
    client: TestClient,
    db_session: Session,
    admin_headers: dict[str, str],
    user_headers: dict[str, str],
) -> None:
    route_id = _published_route(db_session, author_id=ADMIN_ID)
    first = _post_comment(client, user_headers, route_id)

    denied = client.post(
        f"{COMMENTS_API}/{first}/pin",
        headers={**user_headers, "Idempotency-Key": _key()},
    )
    assert denied.status_code == 403

    pinned = client.post(
        f"{COMMENTS_API}/{first}/pin",
        headers={**admin_headers, "Idempotency-Key": _key()},
    )
    assert pinned.status_code == 200
    assert pinned.json()["pinned"] is True

    # 再置顶第二条：第一条自动取消，列表里置顶的仍只有一条且在最前
    second = _post_comment(client, user_headers, route_id, body="第二条评论")
    again = client.post(
        f"{COMMENTS_API}/{second}/pin",
        headers={**admin_headers, "Idempotency-Key": _key()},
    )
    assert again.status_code == 200
    pinned_rows = db_session.query(Comment).filter_by(route_id=route_id, pinned=True).all()
    assert [row.id for row in pinned_rows] == [uuid.UUID(second)]

    listed = client.get(f"{ROUTES_API}/{route_id}/comments").json()["items"]
    assert listed[0]["id"] == second
    assert [item["pinned"] for item in listed] == [True, False]

    missing = client.post(
        f"{COMMENTS_API}/{uuid.uuid4()}/pin",
        headers={**admin_headers, "Idempotency-Key": _key()},
    )
    assert missing.status_code == 404


def test_concurrent_pin_is_conflict_not_500(
    client: TestClient,
    db_session: Session,
    admin_headers: dict[str, str],
    user_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """并发置顶：另一路已经提交了置顶，这边 unpin 看不到它，只能撞唯一索引。

    真实场景是 READ COMMITTED 快照差；这里把 unpin 换成空操作来稳定复现，
    断言的是「撞索引要翻成可重试的 409，而不是 500」。
    """
    route_id = _published_route(db_session, author_id=ADMIN_ID)
    first = _post_comment(client, user_headers, route_id)
    second = _post_comment(client, user_headers, route_id, body="第二条评论")
    assert (
        client.post(
            f"{COMMENTS_API}/{first}/pin",
            headers={**admin_headers, "Idempotency-Key": _key()},
        ).status_code
        == 200
    )

    monkeypatch.setattr(
        CommunityRepository,
        "unpin_others",
        lambda self, *, route_id, keep_id: None,
    )
    conflict = client.post(
        f"{COMMENTS_API}/{second}/pin",
        headers={**admin_headers, "Idempotency-Key": _key()},
    )

    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "COMMENT_PIN_CONFLICT"


def test_comment_cursor_pagination(
    client: TestClient, db_session: Session, user_headers: dict[str, str]
) -> None:
    route_id = _published_route(db_session)
    created = [
        _post_comment(client, user_headers, route_id, body=f"第 {index} 条") for index in range(3)
    ]

    first = client.get(f"{ROUTES_API}/{route_id}/comments", params={"limit": 2}).json()
    assert len(first["items"]) == 2
    assert first["next_cursor"]

    second = client.get(
        f"{ROUTES_API}/{route_id}/comments",
        params={"limit": 2, "cursor": first["next_cursor"]},
    ).json()
    assert len(second["items"]) == 1
    assert second["next_cursor"] is None

    ids = [item["id"] for item in first["items"] + second["items"]]
    assert ids == list(reversed(created))  # 时间倒序，无重复

    bad = client.get(f"{ROUTES_API}/{route_id}/comments", params={"cursor": "not-a-cursor"})
    assert bad.status_code == 400
    assert bad.json()["error"]["code"] == "INVALID_CURSOR"


# ---------- 收藏 ----------


def test_favorite_is_idempotent(
    client: TestClient, db_session: Session, user_headers: dict[str, str]
) -> None:
    route_id = _published_route(db_session)
    url = f"{ROUTES_API}/{route_id}/favorite"

    assert client.post(url).status_code == 401

    assert client.post(url, headers={**user_headers, "Idempotency-Key": _key()}).status_code == 204
    assert client.post(url, headers={**user_headers, "Idempotency-Key": _key()}).status_code == 204
    assert db_session.query(Favorite).filter_by(route_id=route_id, user_id=USER_ID).count() == 1

    detail = client.get(f"{ROUTES_API}/{route_id}", headers=user_headers).json()
    assert detail["is_favorited"] is True
    assert detail["favorite_count"] == 1

    assert client.delete(url, headers=user_headers).status_code == 204
    assert client.delete(url, headers=user_headers).status_code == 204
    assert db_session.query(Favorite).filter_by(route_id=route_id).count() == 0

    # 不存在的路线：404（收藏与取消收藏都不允许对幽灵路线操作）
    ghost = uuid.uuid4()
    assert (
        client.post(
            f"{ROUTES_API}/{ghost}/favorite",
            headers={**user_headers, "Idempotency-Key": _key()},
        ).status_code
        == 404
    )
    assert client.delete(f"{ROUTES_API}/{ghost}/favorite", headers=user_headers).status_code == 404


# ---------- 审计 ----------


def test_writes_are_audited(
    client: TestClient,
    db_session: Session,
    admin_headers: dict[str, str],
    user_headers: dict[str, str],
) -> None:
    route_id = _published_route(db_session, author_id=ADMIN_ID)
    comment_id = _post_comment(client, user_headers, route_id)
    client.post(
        f"{COMMENTS_API}/{comment_id}/pin",
        headers={**admin_headers, "Idempotency-Key": _key()},
    )
    favorite_url = f"{ROUTES_API}/{route_id}/favorite"
    client.post(favorite_url, headers={**user_headers, "Idempotency-Key": _key()})
    client.delete(favorite_url, headers=user_headers)

    rows = db_session.query(AuditLog).all()
    assert len(rows) == 4
    assert {row.action for row in rows} == {
        "comment.create",
        "comment.pin",
        "favorite.create",
        "favorite.delete",
    }
    assert {row.object_type for row in rows} == {"comment", "favorite"}


def test_route_detail_published_at_comes_from_publication(
    client: TestClient, db_session: Session
) -> None:
    """对外发布时间取发布记录，不取版本冻结时间。

    版本在提交审核时就冻结了，发布可能排在几天之后；拿 created_at 顶替会让详情页
    显示的发布时间早于审核通过时间，和列表里的排序口径也对不上。
    """
    route_id = _published_route(db_session)
    publication = db_session.scalars(
        select(Publication).where(Publication.route_id == route_id)
    ).one()
    published_at = publication.published_at + timedelta(days=3)
    publication.published_at = published_at
    db_session.commit()

    response = client.get(f"{ROUTES_API}/{route_id}")

    assert response.status_code == 200, response.text
    expected = published_at if published_at.tzinfo else published_at.replace(tzinfo=UTC)
    assert datetime.fromisoformat(response.json()["published_at"]) == expected


def test_list_filters_by_audience(client: TestClient, db_session: Session) -> None:
    """多选标签按「包含」筛选：路线标了 family+solo，两类人群都能搜到。"""
    family_route = _published_route(db_session, title="亲子路线", audience=["family", "solo"])
    _published_route(db_session, title="只在夜里", audience=["couple"])

    hit = client.get(ROUTES_API, params={"audience": "family"})
    assert hit.status_code == 200, hit.text
    assert [item["id"] for item in hit.json()["items"]] == [str(family_route)]
    assert hit.json()["items"][0]["audience"] == ["family", "solo"]

    second_label = client.get(ROUTES_API, params={"audience": "solo"})
    assert [item["id"] for item in second_label.json()["items"]] == [str(family_route)]

    miss = client.get(ROUTES_API, params={"audience": "senior"})
    assert miss.json()["items"] == []


def test_unknown_audience_query_is_422(client: TestClient) -> None:
    response = client.get(ROUTES_API, params={"audience": "famliy"})
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_FAILED"


def test_comment_replay_with_same_key_returns_same_row(
    client: TestClient, db_session: Session, user_headers: dict[str, str]
) -> None:
    """同 key 同 body 重试：回放首次评论，不插第二行（B12）。"""
    route_id = _published_route(db_session)
    url = f"{ROUTES_API}/{route_id}/comments"
    headers = {**user_headers, "Idempotency-Key": _key()}

    first = client.post(url, json={"body": "同一条评论只写一次"}, headers=headers)
    assert first.status_code == 201, first.text
    replay = client.post(url, json={"body": "同一条评论只写一次"}, headers=headers)
    assert replay.status_code == 201, replay.text
    assert replay.json()["id"] == first.json()["id"]

    listed = client.get(url).json()["items"]
    assert [item["id"] for item in listed] == [first.json()["id"]]


def test_comment_same_key_different_body_is_409(
    client: TestClient, db_session: Session, user_headers: dict[str, str]
) -> None:
    """同 key 换内容：409 IDEMPOTENCY_KEY_REUSED，不能悄悄复用首次结果。"""
    route_id = _published_route(db_session)
    url = f"{ROUTES_API}/{route_id}/comments"
    headers = {**user_headers, "Idempotency-Key": _key()}

    assert client.post(url, json={"body": "第一次的内容"}, headers=headers).status_code == 201
    conflict = client.post(url, json={"body": "换了内容"}, headers=headers)
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"


def test_scan_batch_cap_returns_continuation_cursor(
    client: TestClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """筛选极严、候选又多时，批次上限不能把剩余结果静默丢掉。"""
    for index in range(21):
        _published_route(db_session, title=f"历史路线 {index}", theme_tags=["历史"])
    monkeypatch.setattr("app.modules.discovery.service._MAX_SCAN_BATCHES", 1)

    first = client.get(ROUTES_API, params={"theme": "美食", "limit": 1})
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["items"] == []
    # 第一批 20 条全被筛掉，但还剩候选：必须给继续游标，而不是 None。
    assert body["next_cursor"] is not None

    second = client.get(
        ROUTES_API, params={"theme": "美食", "limit": 1, "cursor": body["next_cursor"]}
    )
    assert second.status_code == 200, second.text
    assert second.json()["items"] == []
    assert second.json()["next_cursor"] is None


def test_detail_keeps_missing_place_as_placeholder(client: TestClient, db_session: Session) -> None:
    """发布后地点被删除：条目仍留在行程里，place 为空并标 place_missing。"""
    place_id = _place(db_session)
    route_id = _published_route(db_session, place_id=place_id)

    db_session.execute(delete(Place).where(Place.id == place_id))
    db_session.commit()

    response = client.get(f"{ROUTES_API}/{route_id}")
    assert response.status_code == 200, response.text
    items = response.json()["days"][0]["items"]
    assert len(items) == 1
    assert items[0]["position"] == 1
    assert items[0]["place"] is None
    assert items[0]["place_missing"] is True
    assert items[0]["confidence"] == "unverified"


def test_community_writes_require_idempotency_key_422(
    client: TestClient,
    db_session: Session,
    admin_headers: dict[str, str],
    user_headers: dict[str, str],
) -> None:
    """社区 3 个写接口缺失或过短 Idempotency-Key 一律返回 422。"""
    route_id = _published_route(db_session, author_id=ADMIN_ID)
    comment_id = _post_comment(client, user_headers, route_id)

    for method_path, body, hdrs in [
        (f"{ROUTES_API}/{route_id}/comments", {"body": "缺幂等键"}, user_headers),
        (f"{COMMENTS_API}/{comment_id}/pin", None, admin_headers),
        (f"{ROUTES_API}/{route_id}/favorite", None, user_headers),
    ]:
        missing = client.post(method_path, json=body, headers=hdrs)
        assert missing.status_code == 422, (method_path, missing.text)
        too_short = client.post(
            method_path, json=body, headers={**hdrs, "Idempotency-Key": "short"}
        )
        assert too_short.status_code == 422, (method_path, too_short.text)


def test_comment_same_key_on_different_route_is_409(
    client: TestClient, db_session: Session, user_headers: dict[str, str]
) -> None:
    """评论 request_hash 包含 route_id + body：同 key 同文案换路线也必须 409。"""
    route_a = _published_route(db_session, title="路线 A")
    route_b = _published_route(db_session, title="路线 B")
    headers = {**user_headers, "Idempotency-Key": _key()}

    first = client.post(f"{ROUTES_API}/{route_a}/comments", json={"body": "赞"}, headers=headers)
    assert first.status_code == 201
    other = client.post(f"{ROUTES_API}/{route_b}/comments", json={"body": "赞"}, headers=headers)
    assert other.status_code == 409
    assert other.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"


def test_pin_idempotency_replays_first_response_and_rejects_reuse(
    client: TestClient,
    db_session: Session,
    admin_headers: dict[str, str],
    user_headers: dict[str, str],
) -> None:
    """置顶按 (actor, scope, key) 存储首次响应：重放原样返回，换评论返回 409。"""
    route_id = _published_route(db_session, author_id=ADMIN_ID)
    c1 = _post_comment(client, user_headers, route_id, body="第一条")
    c2 = _post_comment(client, user_headers, route_id, body="第二条")
    pin_key = _key()
    headers = {**admin_headers, "Idempotency-Key": pin_key}

    first = client.post(f"{COMMENTS_API}/{c1}/pin", headers=headers)
    assert first.status_code == 200
    assert first.json()["pinned"] is True

    # 换新 key 置顶 c2 后，c1 实际已被取消置顶；再用旧 key 重放 c1 应原样返回首次结果
    second_pin = client.post(
        f"{COMMENTS_API}/{c2}/pin", headers={**admin_headers, "Idempotency-Key": _key()}
    )
    assert second_pin.status_code == 200
    replay = client.post(f"{COMMENTS_API}/{c1}/pin", headers=headers)
    assert replay.status_code == 200
    assert replay.json() == first.json()

    # 同 key 换目标评论 c2 -> 409 IDEMPOTENCY_KEY_REUSED
    reused = client.post(f"{COMMENTS_API}/{c2}/pin", headers=headers)
    assert reused.status_code == 409
    assert reused.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"


def test_favorite_idempotency_replays_and_rejects_different_route(
    client: TestClient, db_session: Session, user_headers: dict[str, str]
) -> None:
    """收藏按 (actor, scope, key) 存储：重试同路线 204 不重记审计，换路线 409。"""
    route_a = _published_route(db_session, title="路线 A")
    route_b = _published_route(db_session, title="路线 B")
    headers = {**user_headers, "Idempotency-Key": _key()}

    assert client.post(f"{ROUTES_API}/{route_a}/favorite", headers=headers).status_code == 204
    assert client.post(f"{ROUTES_API}/{route_a}/favorite", headers=headers).status_code == 204
    assert db_session.query(AuditLog).filter_by(action="favorite.create").count() == 1, (
        "同 key 重放不应重复写审计"
    )

    reused = client.post(f"{ROUTES_API}/{route_b}/favorite", headers=headers)
    assert reused.status_code == 409
    assert reused.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"


def test_route_detail_aggregates_confidence_and_echoes_note_and_sources(
    client: TestClient, db_session: Session
) -> None:
    """公开详情真实聚合节点 confidence 并回显 note 与 source_ids。"""
    place_id = _place(db_session)
    src_verified = PlaceSource(
        id=uuid.uuid4(), title="湖南大学校史馆", url="https://example.edu.cn/a"
    )
    src_unverified = PlaceSource(id=uuid.uuid4(), title="游记补充", url=None)
    db_session.add_all([src_verified, src_unverified])
    db_session.flush()
    db_session.add_all(
        [
            PlaceFact(
                place_id=place_id,
                claim="始建于北宋开宝九年",
                confidence=FactConfidence.VERIFIED,
                source_id=src_verified.id,
            ),
            PlaceFact(
                place_id=place_id,
                claim="民间口述传说",
                confidence=FactConfidence.UNVERIFIED,
                source_id=src_unverified.id,
            ),
        ]
    )
    db_session.commit()

    # 1. 未绑定 source_ids：回退到地点全部带来源事实 -> verified
    r_fallback = _published_route(
        db_session,
        title="未绑定来源",
        place_id=place_id,
        note="上午光线最好",
        source_ids=[],
    )
    item_fb = client.get(f"{ROUTES_API}/{r_fallback}").json()["days"][0]["items"][0]
    assert item_fb["confidence"] == "verified"
    assert item_fb["note"] == "上午光线最好"
    assert item_fb["source_ids"] == []

    # 2. 绑定待核实来源 -> unverified
    r_unv = _published_route(
        db_session,
        title="仅绑待核实来源",
        place_id=place_id,
        source_ids=[str(src_unverified.id)],
    )
    item_unv = client.get(f"{ROUTES_API}/{r_unv}").json()["days"][0]["items"][0]
    assert item_unv["confidence"] == "unverified"
    assert item_unv["source_ids"] == [str(src_unverified.id)]

    # 3. 绑定权威来源 -> verified
    r_ver = _published_route(
        db_session,
        title="绑权威来源",
        place_id=place_id,
        source_ids=[str(src_verified.id)],
    )
    item_ver = client.get(f"{ROUTES_API}/{r_ver}").json()["days"][0]["items"][0]
    assert item_ver["confidence"] == "verified"
    assert item_ver["source_ids"] == [str(src_verified.id)]

    # 4. 仅含 likely 事实的地点 -> likely
    place_likely = Place(
        id=uuid.uuid4(),
        name="爱晚亭",
        district="岳麓区",
        lat=28.187,
        lon=112.948,
        culture_tags=["历史"],
        status=PlaceStatus.VERIFIED,
    )
    src_likely = PlaceSource(id=uuid.uuid4(), title="地方志摘录")
    db_session.add_all([place_likely, src_likely])
    db_session.flush()
    db_session.add(
        PlaceFact(
            place_id=place_likely.id,
            claim="乾隆年间始建",
            confidence=FactConfidence.LIKELY,
            source_id=src_likely.id,
        )
    )
    db_session.commit()
    r_likely = _published_route(db_session, title="较可信路线", place_id=place_likely.id)
    assert (
        client.get(f"{ROUTES_API}/{r_likely}").json()["days"][0]["items"][0]["confidence"]
        == "likely"
    )

    # 5. 显式绑定无效/不存在的 source_id -> 即使地点存在 verified 事实，也必须严格判 unverified
    r_missing_src = _published_route(
        db_session,
        title="绑定不存在来源",
        place_id=place_id,
        source_ids=[str(uuid.uuid4())],
    )
    assert (
        client.get(f"{ROUTES_API}/{r_missing_src}").json()["days"][0]["items"][0]["confidence"]
        == "unverified"
    )

    # 6. source_ids 为空但地点仅有无来源事实 -> 必须严格返回 unverified
    place_unsourced = Place(
        id=uuid.uuid4(),
        name="无来源点位",
        district="开福区",
        lat=28.201,
        lon=112.989,
        culture_tags=["历史"],
        status=PlaceStatus.VERIFIED,
    )
    db_session.add(place_unsourced)
    db_session.flush()
    db_session.add(
        PlaceFact(
            place_id=place_unsourced.id,
            claim="未附来源的口耳相传",
            confidence=FactConfidence.LIKELY,
            source_id=None,
        )
    )
    db_session.commit()
    r_unsourced = _published_route(
        db_session, title="无来源回退", place_id=place_unsourced.id, source_ids=[]
    )
    assert (
        client.get(f"{ROUTES_API}/{r_unsourced}").json()["days"][0]["items"][0]["confidence"]
        == "unverified"
    )


def test_community_idempotency_ttl_purge_and_whitespace_key_rejected(
    client: TestClient,
    db_session: Session,
    user_headers: dict[str, str],
) -> None:
    """PR #203 跟进 #3/#5：created_at 索引、24h TTL 过期自动失效与批量清理、纯空白 key 422。"""
    index_names = {idx.name for idx in CommunityIdempotencyResponse.__table__.indexes}
    assert "ix_community_idempotency_created_at" in index_names

    route_a = _published_route(db_session, title="线路 A")
    route_b = _published_route(db_session, title="线路 B")

    # 8 个空格的纯空白幂等键必须被统一依赖拦截返回 422
    blank_resp = client.post(
        f"{ROUTES_API}/{route_a}/favorite",
        headers={**user_headers, "Idempotency-Key": "        "},
    )
    assert blank_resp.status_code == 422
    assert blank_resp.json()["error"]["details"][0]["field"] == "Idempotency-Key"

    key = _key()
    ok = client.post(
        f"{ROUTES_API}/{route_a}/favorite",
        headers={**user_headers, "Idempotency-Key": key},
    )
    assert ok.status_code == 204

    # 24h 内同 key 换另一条路线必须 409
    conflict = client.post(
        f"{ROUTES_API}/{route_b}/favorite",
        headers={**user_headers, "Idempotency-Key": key},
    )
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"

    # 模拟超过 24h 后，读路径自动视作过期清理，允许同一 key 重新用于 route_b
    row = db_session.scalars(
        select(CommunityIdempotencyResponse).where(CommunityIdempotencyResponse.key == key)
    ).one()
    row.created_at = datetime.now(UTC) - timedelta(hours=25)
    db_session.commit()

    after_ttl = client.post(
        f"{ROUTES_API}/{route_b}/favorite",
        headers={**user_headers, "Idempotency-Key": key},
    )
    assert after_ttl.status_code == 204

    # 再次调老并验证运维批量清理入口 purge_expired_idempotency_responses
    row2 = db_session.scalars(
        select(CommunityIdempotencyResponse).where(CommunityIdempotencyResponse.key == key)
    ).one()
    row2.created_at = datetime.now(UTC) - timedelta(hours=26)
    db_session.commit()

    purged = CommunityService(db_session).purge_expired_idempotency_responses(ttl_hours=24)
    db_session.commit()
    assert purged == 1


def test_public_routes_expose_clean_cover_url(client: TestClient, db_session: Session) -> None:
    cover_id = _cover_asset(db_session)
    with_cover = _published_route(db_session, cover_asset_id=cover_id)
    without_cover = _published_route(db_session, title="没有封面的路线")

    listing = client.get(ROUTES_API)
    assert listing.status_code == 200, listing.text
    items = {item["id"]: item for item in listing.json()["items"]}
    assert items[str(with_cover)]["cover_url"] == f"/api/v1/media/{cover_id}/file"
    assert items[str(without_cover)]["cover_url"] is None

    detail = client.get(f"{ROUTES_API}/{with_cover}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["cover_url"] == f"/api/v1/media/{cover_id}/file"


def test_public_route_hides_non_clean_or_missing_cover(
    client: TestClient, db_session: Session
) -> None:
    quarantined = _cover_asset(db_session, zone=MediaZone.QUARANTINE, scan_state=ScanState.SCANNING)
    not_clean = _published_route(db_session, cover_asset_id=quarantined)
    missing = _published_route(db_session, title="封面资产不存在", cover_asset_id=uuid.uuid4())

    for route_id in (not_clean, missing):
        detail = client.get(f"{ROUTES_API}/{route_id}")
        assert detail.status_code == 200, detail.text
        assert detail.json()["cover_url"] is None
