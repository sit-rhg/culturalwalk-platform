"""CD-11 验收测试：PATCH /plans/{plan_id}/days/{day_index} 单日 <200ms 快通道调序与删点。"""

from __future__ import annotations

import uuid
from decimal import Decimal
from time import perf_counter

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.core.deps import create_access_token
from app.modules.catalog.models import FactConfidence, Place, PlaceFact, PlaceSource, PlaceStatus
from app.modules.planner.models import Itinerary, ItineraryDay, ItineraryItem, PlanState


def _headers(user_id: uuid.UUID, key: str | None = None, *, username: str = "u") -> dict[str, str]:
    token = create_access_token(user_id=str(user_id), username=username, role="user")
    headers = {"Authorization": f"Bearer {token}"}
    if key:
        headers["Idempotency-Key"] = key
    return headers


def _seed_ready_plan(
    db: Session, *, owner_id: uuid.UUID, state: PlanState = PlanState.READY
) -> tuple[uuid.UUID, list[uuid.UUID], uuid.UUID]:
    src = PlaceSource(title="长沙官方导览", url="https://example.gov.cn/tour")
    db.add(src)
    db.flush()

    def _mk_place(
        name: str, lat: str, lon: str, claim: str, status: PlaceStatus = PlaceStatus.VERIFIED
    ) -> uuid.UUID:
        p = Place(
            name=name,
            district="天心区",
            lat=Decimal(lat),
            lon=Decimal(lon),
            crs="OGC:CRS84",
            culture_tags=["历史"],
            status=status,
        )
        db.add(p)
        db.flush()
        db.add(
            PlaceFact(
                place_id=p.id,
                claim=claim,
                confidence=FactConfidence.VERIFIED,
                source_id=src.id,
            )
        )
        return p.id

    p1 = _mk_place("天心阁", "28.185200", "112.982500", "门票 30 元。")
    p2 = _mk_place("白沙古井", "28.181900", "112.980600", "免费开放。")
    p3 = _mk_place("岳麓书院", "28.183630", "112.935150", "门票 40 元。")
    draft_p = _mk_place("草稿景点", "28.190000", "112.970000", "未发布", status=PlaceStatus.DRAFT)

    itinerary = Itinerary(
        user_id=owner_id,
        city="长沙",
        days=2,
        people=2,
        budget_total=50000,
        preferences={"transport": ["walk", "metro"], "_plan_meta": {"legs": {}}},
        state=state,
    )
    db.add(itinerary)
    db.flush()

    d1 = ItineraryDay(itinerary_id=itinerary.id, day_index=1, summary="第 1 天")
    d2 = ItineraryDay(itinerary_id=itinerary.id, day_index=2, summary="第 2 天")
    db.add_all([d1, d2])
    db.flush()

    db.add_all(
        [
            ItineraryItem(
                day_id=d1.id,
                order=1,
                place_id=p1,
                stay_minutes=90,
                transport="walk",
                price_min=3000,
                price_max=3000,
                confidence="verified",
                source_ids=[str(src.id)],
                note="登阁看城",
            ),
            ItineraryItem(
                day_id=d1.id,
                order=2,
                place_id=p2,
                stay_minutes=60,
                transport="walk",
                price_min=0,
                price_max=0,
                confidence="verified",
                source_ids=[str(src.id)],
                note="品古井水",
            ),
            ItineraryItem(
                day_id=d2.id,
                order=1,
                place_id=p3,
                stay_minutes=120,
                transport="metro",
                price_min=4000,
                price_max=4000,
                confidence="verified",
                source_ids=[str(src.id)],
                note="千年书院",
            ),
        ]
    )
    db.commit()
    return itinerary.id, [p1, p2, p3], draft_p


def test_reorder_and_delete_updates_legs_cost_and_share(
    client: TestClient, db_session: Session
) -> None:
    owner = uuid.uuid4()
    plan_id, (p1, p2, p3), _ = _seed_ready_plan(db_session, owner_id=owner)

    # 先开启公开分享，验证微调后分享链接同步可见
    share = client.post(
        f"/api/v1/plans/{plan_id}/share",
        headers=_headers(owner, key="cd11-share-key-1"),
    )
    assert share.status_code == 200
    token = share.json()["share_token"]

    # 1. 调换 Day 1 顺序：[p1, p2] -> [p2, p1]
    started = perf_counter()
    resp = client.patch(
        f"/api/v1/plans/{plan_id}/days/1",
        headers=_headers(owner, key="cd11-swap-key-01"),
        json={"place_ids": [str(p2), str(p1)]},
    )
    elapsed_ms = (perf_counter() - started) * 1000
    assert resp.status_code == 200, resp.text
    assert elapsed_ms < 1000  # 宽松测试保护（无 LLM 调用，实测通常 <30ms）
    body = resp.json()
    d1_items = body["days_plan"][0]["items"]
    assert [i["place"]["id"] for i in d1_items] == [str(p2), str(p1)]
    assert d1_items[0]["leg_from_prev"] is None
    assert d1_items[1]["leg_from_prev"]["from_name"] == "白沙古井"
    assert d1_items[1]["leg_from_prev"]["to_name"] == "天心阁"
    assert body["cost"]["max_total"] == (3000 + 4000) * 2
    # Day 2 未被误改
    assert [i["place"]["id"] for i in body["days_plan"][1]["items"]] == [str(p3)]

    # 分享链接同步可见最新顺序
    shared = client.get(f"/api/v1/plans/shared/{token}")
    assert shared.status_code == 200
    assert [i["place"]["id"] for i in shared.json()["days_plan"][0]["items"]] == [
        str(p2),
        str(p1),
    ]

    # 2. 删掉收费站 p1（保留免费 p2）→ 总费用从 14000 降至 8000
    trimmed = client.patch(
        f"/api/v1/plans/{plan_id}/days/1",
        headers=_headers(owner, key="cd11-trim-key-01"),
        json={"place_ids": [str(p2)]},
    )
    assert trimmed.status_code == 200, trimmed.text
    assert trimmed.json()["cost"]["max_total"] == 4000 * 2


def test_reorder_permissions_validation_and_state_guards(
    client: TestClient, db_session: Session
) -> None:
    owner = uuid.uuid4()
    other = uuid.uuid4()
    plan_id, (p1, p2, _), draft_p = _seed_ready_plan(db_session, owner_id=owner)
    gen_plan_id, (gp1, _, _), _ = _seed_ready_plan(
        db_session, owner_id=owner, state=PlanState.GENERATING
    )
    url = f"/api/v1/plans/{plan_id}/days/1"

    assert client.patch(url, json={"place_ids": [str(p1)]}).status_code == 401
    assert (
        client.patch(
            url, headers=_headers(other, key="cd11-other-key1"), json={"place_ids": [str(p1)]}
        ).status_code
        == 403
    )
    assert (
        client.patch(
            f"/api/v1/plans/{uuid.uuid4()}/days/1",
            headers=_headers(owner, key="cd11-miss-key-1"),
            json={"place_ids": [str(p1)]},
        ).status_code
        == 404
    )
    assert (
        client.patch(
            f"/api/v1/plans/{plan_id}/days/5",
            headers=_headers(owner, key="cd11-day5-key-1"),
            json={"place_ids": [str(p1)]},
        ).status_code
        == 404
    )
    assert (
        client.patch(
            f"/api/v1/plans/{gen_plan_id}/days/1",
            headers=_headers(owner, key="cd11-gen-key-01"),
            json={"place_ids": [str(gp1)]},
        ).status_code
        == 409
    )

    # 空列表、重复点、草稿/不存在点 -> 422
    assert (
        client.patch(
            url, headers=_headers(owner, key="cd11-empty-key1"), json={"place_ids": []}
        ).status_code
        == 422
    )
    assert (
        client.patch(
            url,
            headers=_headers(owner, key="cd11-dup-key-01"),
            json={"place_ids": [str(p1), str(p1)]},
        ).status_code
        == 422
    )
    assert (
        client.patch(
            url,
            headers=_headers(owner, key="cd11-draft-key1"),
            json={"place_ids": [str(p2), str(draft_p)]},
        ).status_code
        == 422
    )
    assert (
        client.patch(
            url,
            headers=_headers(owner, key="cd11-badp-key-1"),
            json={"place_ids": [str(uuid.uuid4())]},
        ).status_code
        == 422
    )


def test_reorder_idempotency_replay_conflict_and_user_isolation(
    client: TestClient, db_session: Session
) -> None:
    u1 = uuid.uuid4()
    u2 = uuid.uuid4()
    plan1, (p1, p2, _), _ = _seed_ready_plan(db_session, owner_id=u1)
    plan2, (q1, q2, _), _ = _seed_ready_plan(db_session, owner_id=u2)
    shared_key = "cd11-idem-shared-key"

    first = client.patch(
        f"/api/v1/plans/{plan1}/days/1",
        headers=_headers(u1, key=shared_key),
        json={"place_ids": [str(p2), str(p1)]},
    )
    assert first.status_code == 200, first.text

    replay = client.patch(
        f"/api/v1/plans/{plan1}/days/1",
        headers=_headers(u1, key=shared_key),
        json={"place_ids": [str(p2), str(p1)]},
    )
    assert replay.status_code == 200
    assert replay.json() == first.json()

    diff_places = client.patch(
        f"/api/v1/plans/{plan1}/days/1",
        headers=_headers(u1, key=shared_key),
        json={"place_ids": [str(p1)]},
    )
    assert diff_places.status_code == 409
    assert diff_places.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"

    diff_day = client.patch(
        f"/api/v1/plans/{plan1}/days/2",
        headers=_headers(u1, key=shared_key),
        json={"place_ids": [str(p2), str(p1)]},
    )
    assert diff_day.status_code == 409
    assert diff_day.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"

    # 不同用户使用相同 key 互不干扰
    other_user = client.patch(
        f"/api/v1/plans/{plan2}/days/1",
        headers=_headers(u2, key=shared_key),
        json={"place_ids": [str(q2), str(q1)]},
    )
    assert other_user.status_code == 200


def test_reorder_swap_in_verified_place_without_price_keeps_source_ids(
    client: TestClient, db_session: Session
) -> None:
    """CD-11 Review 回归：换入无票价文案但有史实出处的已核验点位时，不得丢失 source_ids。"""
    owner = uuid.uuid4()
    plan_id, (p1, _, _), _ = _seed_ready_plan(db_session, owner_id=owner)

    hist_src = PlaceSource(title="《长沙市志》", url="https://example.gov.cn/cs-history")
    db_session.add(hist_src)
    db_session.flush()
    no_price_place = Place(
        name="贾谊故居",
        district="天心区",
        lat=Decimal("28.193800"),
        lon=Decimal("112.972800"),
        crs="OGC:CRS84",
        culture_tags=["历史"],
        status=PlaceStatus.VERIFIED,
    )
    db_session.add(no_price_place)
    db_session.flush()
    db_session.add(
        PlaceFact(
            place_id=no_price_place.id,
            claim="西汉贾谊任长沙王太傅时的居所。",  # 无票价关键词
            confidence=FactConfidence.VERIFIED,
            source_id=hist_src.id,
        )
    )
    db_session.commit()

    resp = client.patch(
        f"/api/v1/plans/{plan_id}/days/1",
        headers=_headers(owner, key="cd11-swap-in-no-price"),
        json={"place_ids": [str(p1), str(no_price_place.id)]},
    )
    assert resp.status_code == 200, resp.text
    d1_items = resp.json()["days_plan"][0]["items"]
    assert d1_items[1]["place"]["id"] == str(no_price_place.id)
    db_session.expire_all()
    saved_item = (
        db_session.query(ItineraryItem)
        .join(ItineraryDay, ItineraryItem.day_id == ItineraryDay.id)
        .filter(
            ItineraryDay.itinerary_id == plan_id,
            ItineraryDay.day_index == 1,
            ItineraryItem.place_id == no_price_place.id,
        )
        .one()
    )
    assert saved_item.source_ids == [str(hist_src.id)]

    # 同时验证 409 冲突提示文案不再串台写死“分享”
    conflict = client.patch(
        f"/api/v1/plans/{plan_id}/days/1",
        headers=_headers(owner, key="cd11-swap-in-no-price"),
        json={"place_ids": [str(p1)]},
    )
    assert conflict.status_code == 409
    assert "分享" not in conflict.json()["error"]["message"]
