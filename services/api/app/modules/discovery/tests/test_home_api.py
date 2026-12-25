"""B12 首页聚合接口：结构、排序、聚合上限、缓存与数据隔离。"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.modules.community.models import Favorite
from app.modules.moderation.models import Publication, PublicationState
from app.modules.routes.models import RouteDraft, RouteVersion
from app.modules.routes.service import RoutesService

HOME_API = "/api/v1/home"
USER_ID = uuid.UUID("22222222-2222-2222-2222-222222222222")


def _publish(
    db: Session,
    *,
    title: str,
    tags: list[str],
    channel: str = "user",
    published_at: datetime | None = None,
    favorite_count: int = 0,
) -> uuid.UUID:
    at = published_at or datetime.now(UTC)
    draft = RouteDraft(
        owner_id=USER_ID,
        title=title,
        summary=f"{title} 的摘要",
        theme_tags=tags,
        duration_minutes=120,
    )
    db.add(draft)
    db.flush()
    route_id = uuid.uuid4()
    version = RouteVersion(
        route_id=route_id,
        draft_id=draft.id,
        version_no=1,
        snapshot={
            "title": title,
            "summary": f"{title} 的摘要",
            "cover_asset_id": None,
            "channel": channel,
            "theme_tags": tags,
            "audience": [],
            "duration_minutes": 120,
            "nodes": [],
        },
        content_hash="a" * 64,
        created_by=USER_ID,
        created_at=at,
    )
    db.add(version)
    db.flush()
    RoutesService(db).sync_published_route(route_id=route_id, version=version)
    db.add(
        Publication(
            submission_id=uuid.uuid4(),
            route_id=route_id,
            version_id=version.id,
            content_hash=version.content_hash,
            state=PublicationState.PUBLISHED,
            published_by=USER_ID,
            published_at=at,
        )
    )
    for _ in range(favorite_count):
        db.add(Favorite(user_id=uuid.uuid4(), route_id=route_id))
    db.commit()
    return route_id


def test_home_empty_and_unknown_city_return_empty_arrays(client) -> None:
    response = client.get(HOME_API)
    assert response.status_code == 200
    body = response.json()
    assert body == {
        "featured_official": [],
        "trending_community": [],
        "themes": [],
        "topics": [],
    }
    assert response.headers["Cache-Control"] == "public, no-cache"
    assert response.headers["ETag"]

    unknown = client.get(HOME_API, params={"city": "beijing"})
    assert unknown.status_code == 200
    assert unknown.json() == body
    assert client.get(HOME_API, params={"city": "长沙"}).status_code == 200


def test_home_splits_channels_and_caps_at_six(client, db_session: Session) -> None:
    base = datetime(2026, 12, 20, 8, 0, tzinfo=UTC)
    official_ids: list[uuid.UUID] = []
    for index in range(8):
        official_ids.append(
            _publish(
                db_session,
                title=f"官方路线{index}",
                tags=["历史"],
                channel="official",
                published_at=base + timedelta(hours=index),
                favorite_count=index,
            )
        )
    community_ids: list[uuid.UUID] = []
    for index in range(7):
        community_ids.append(
            _publish(
                db_session,
                title=f"社区路线{index}",
                tags=["街巷"],
                channel="user",
                published_at=base + timedelta(hours=index),
                favorite_count=index,
            )
        )
    # 草稿（未发布）永远不能出现在首页。
    draft = RouteDraft(owner_id=USER_ID, title="未发布草稿", summary="草稿")
    db_session.add(draft)
    db_session.commit()

    response = client.get(HOME_API)
    assert response.status_code == 200
    body = response.json()
    featured = body["featured_official"]
    trending = body["trending_community"]
    assert len(featured) == 6
    assert len(trending) == 6
    # 收藏数降序：各自频道 index 7..2 的路线。
    assert [item["id"] for item in featured] == [str(official_ids[i]) for i in range(7, 1, -1)]
    assert [item["id"] for item in trending] == [str(community_ids[i]) for i in range(6, 0, -1)]
    assert all(item["channel"] == "official" for item in featured)
    assert all(item["channel"] == "user" for item in trending)
    assert "未发布草稿" not in {item["title"] for item in featured + trending}


def test_home_orders_same_favorite_count_by_published_at(client, db_session: Session) -> None:
    older = datetime(2026, 12, 20, 8, 0, tzinfo=UTC)
    newer = older + timedelta(hours=2)
    old_id = _publish(
        db_session,
        title="较早发布",
        tags=["博物馆"],
        channel="official",
        published_at=older,
        favorite_count=3,
    )
    new_id = _publish(
        db_session,
        title="较新发布",
        tags=["博物馆"],
        channel="official",
        published_at=newer,
        favorite_count=3,
    )
    body = client.get(HOME_API).json()
    assert [item["id"] for item in body["featured_official"]] == [str(new_id), str(old_id)]


def test_home_themes_and_topics_are_deterministic_and_capped(client, db_session: Session) -> None:
    tags = [f"标签{index:02d}" for index in range(13)]
    for index, tag in enumerate(tags):
        _publish(
            db_session,
            title=f"主题{index}",
            tags=[tag],
            published_at=datetime(2026, 12, 20, 8, index, tzinfo=UTC),
        )
    _publish(
        db_session,
        title="历史路线",
        tags=["历史", "历史"],  # 重复标签只计一条路线一次
        published_at=datetime(2026, 12, 21, 8, 0, tzinfo=UTC),
    )
    _publish(
        db_session,
        title="亲子路线",
        tags=["亲子"],
        published_at=datetime(2026, 12, 21, 9, 0, tzinfo=UTC),
    )

    body = client.get(HOME_API).json()
    themes = body["themes"]
    assert len(themes) == 12
    assert themes[0]["route_count"] >= 1
    # 标签01~12各1条；历史1条、亲子1条；按 count 降序 + tag 字典序。
    assert all(set(item) == {"tag", "route_count"} for item in themes)
    assert body["topics"]

    topics = body["topics"]
    assert len(topics) <= 5
    assert all(set(item) == {"id", "title", "subtitle", "theme", "route_count"} for item in topics)
    by_id = {item["id"]: item for item in topics}
    # 历史路线同时命中「书院与文脉」（书院/历史/教育），但没有书院主题，回退到历史。
    assert by_id["shuyuan"]["theme"] == "历史"
    assert by_id["shuyuan"]["route_count"] >= 1
    assert by_id["qinzi"]["route_count"] == 1
    assert all(item["route_count"] >= 1 for item in topics)


def test_home_topic_theme_falls_back_to_first_matched_tag(client, db_session: Session) -> None:
    _publish(
        db_session,
        title="散步路线",
        tags=["散步"],
        published_at=datetime(2026, 12, 20, 8, 0, tzinfo=UTC),
    )
    _publish(
        db_session,
        title="街巷路线",
        tags=["街巷"],
        published_at=datetime(2026, 12, 20, 9, 0, tzinfo=UTC),
    )

    body = client.get(HOME_API).json()
    themes = {item["tag"] for item in body["themes"]}
    by_id = {item["id"]: item for item in body["topics"]}
    # 江景/夜景都不在已发布标签里时，必须回退到命中的定义标签，保证 theme 筛选有结果。
    assert by_id["jiangjing"]["theme"] == "散步"
    assert by_id["shijing"]["theme"] == "街巷"
    assert by_id["yeshi"]["theme"] == "街巷"
    for topic in body["topics"]:
        assert topic["theme"] in themes
        routes = client.get("/api/v1/routes", params={"theme": topic["theme"]})
        assert routes.status_code == 200
        assert routes.json()["items"], topic["id"]


def test_home_excludes_route_after_unpublish(client, db_session: Session) -> None:
    live_id = _publish(db_session, title="仍在架路线", tags=["历史"])
    dropped_id = _publish(db_session, title="随后下线路线", tags=["历史"])
    before = client.get(HOME_API).json()
    assert {str(live_id), str(dropped_id)} <= {
        item["id"] for item in before["featured_official"] + before["trending_community"]
    }

    publication = db_session.scalar(
        select(Publication).where(
            Publication.route_id == dropped_id,
            Publication.state == PublicationState.PUBLISHED,
        )
    )
    assert publication is not None
    publication.state = PublicationState.UNPUBLISHED
    RoutesService(db_session).mark_route_unpublished(route_id=dropped_id)
    db_session.commit()

    after = client.get(HOME_API).json()
    ids = {item["id"] for item in after["featured_official"] + after["trending_community"]}
    assert str(live_id) in ids
    assert str(dropped_id) not in ids
    assert "随后下线路线" not in {item["title"] for item in after["featured_official"]}
    assert all(topic["route_count"] >= 1 for topic in after["topics"])


def test_home_etag_and_304(client, db_session: Session) -> None:
    _publish(db_session, title="缓存路线", tags=["历史"])
    first = client.get(HOME_API)
    assert first.status_code == 200
    etag = first.headers["ETag"]
    cached = client.get(HOME_API, headers={"If-None-Match": etag})
    assert cached.status_code == 304
    assert cached.content == b""
    assert cached.headers["ETag"] == etag
    quoted = client.get(HOME_API, headers={"If-None-Match": etag.strip('"')})
    assert quoted.status_code == 304
    # 参数不同 = 响应内容不同 = ETag 不同。
    other = client.get(HOME_API, params={"city": "beijing"})
    assert other.headers["ETag"] != etag
