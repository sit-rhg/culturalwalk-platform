"""地点录入验收：RBAC、坐标范围、坐标系、来源必填、事实落库与审计。"""

from __future__ import annotations

import uuid
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.deps import create_access_token
from app.modules.audit.models import AuditLog
from app.modules.catalog.models import Place, PlaceFact, PlaceSource, PlaceStatus

BASE = "/api/v1/places"


def _headers(role: str = "editor") -> dict[str, str]:
    user_id = uuid.uuid4()
    token = create_access_token(user_id=str(user_id), username=f"place-{role}", role=role)
    return {"Authorization": f"Bearer {token}", "Idempotency-Key": str(uuid.uuid4())}


def _payload(**overrides) -> dict:
    data = {
        "name": "岳麓书院",
        "district": "岳麓区",
        "lat": 28.18363,
        "lon": 112.93515,
        "summary": "中国古代四大书院之一",
        "culture_tags": ["历史", "书院", "历史"],
    }
    data.update(overrides)
    return data


def _create_place(client: TestClient, **overrides) -> dict:
    response = client.post(BASE, headers=_headers("editor"), json=_payload(**overrides))
    assert response.status_code == 201, response.text
    return response.json()


def _fact_payload(**overrides) -> dict:
    data = {
        "claim": "岳麓书院始建于北宋开宝九年（976 年）。",
        "confidence": "verified",
        "source": {
            "title": "岳麓书院官网",
            "url": "https://example.edu.cn/history",
            "publisher": "湖南大学",
        },
    }
    data.update(overrides)
    return data


def _audit_actions(session_factory: sessionmaker[Session], object_id: str) -> list[str]:
    with session_factory() as db:
        rows = db.scalars(
            select(AuditLog).where(AuditLog.object_id == object_id).order_by(AuditLog.created_at)
        ).all()
        return [row.action for row in rows]


def test_create_place_lands_as_draft_with_crs(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    body = _create_place(client)

    assert body["status"] == "draft"
    assert body["name"] == "岳麓书院"
    assert body["culture_tags"] == ["历史", "书院"]
    assert body["crs"] == "OGC:CRS84"
    assert set(body) == {
        "id",
        "name",
        "district",
        "lat",
        "lon",
        "summary",
        "culture_tags",
        "status",
        "crs",
    }

    with session_factory() as db:
        place = db.get(Place, uuid.UUID(body["id"]))
        assert place.crs == "OGC:CRS84"
        assert place.lat == Decimal("28.183630")
        assert place.status is PlaceStatus.DRAFT
    assert _audit_actions(session_factory, body["id"]) == ["place.create"]


def test_create_place_accepts_gcj02(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    body = _create_place(client, crs="GCJ-02")

    # 回显比落库更重要：前端只有拿到 crs 才知道该不该做偏移纠正，
    # 之前只落库不回显，GCJ-02 的点位会被当成 WGS84 画到偏 300-500 米的位置。
    assert body["crs"] == "GCJ-02"
    with session_factory() as db:
        assert db.get(Place, uuid.UUID(body["id"])).crs == "GCJ-02"


def test_create_place_requires_editor_role(client: TestClient) -> None:
    assert client.post(BASE, headers=_headers("user"), json=_payload()).status_code == 403
    assert client.post(BASE, json=_payload()).status_code == 401


def test_create_place_validates_coordinates_and_name(client: TestClient) -> None:
    lat = client.post(BASE, headers=_headers(), json=_payload(lat=91))
    assert lat.status_code == 422
    assert lat.json()["error"]["details"][0]["field"] == "lat"

    lon = client.post(BASE, headers=_headers(), json=_payload(lon=-181))
    assert lon.status_code == 422
    assert lon.json()["error"]["details"][0]["field"] == "lon"

    not_number = client.post(BASE, headers=_headers(), json=_payload(lat="北纬28度"))
    assert not_number.status_code == 422
    assert not_number.json()["error"]["details"][0]["field"] == "lat"

    blank = client.post(BASE, headers=_headers(), json=_payload(name="   "))
    assert blank.status_code == 422

    bad_crs = client.post(BASE, headers=_headers(), json=_payload(crs="BD-09"))
    assert bad_crs.status_code == 422
    assert "OGC:CRS84" in bad_crs.json()["error"]["details"][0]["expected"]

    without_key = client.post(
        BASE, headers={"Authorization": _headers()["Authorization"]}, json=_payload()
    )
    assert without_key.status_code == 422
    assert without_key.json()["error"]["details"][0]["field"] == "Idempotency-Key"


def test_create_fact_with_source(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    place = _create_place(client)

    response = client.post(f"{BASE}/{place['id']}/facts", headers=_headers(), json=_fact_payload())

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["claim"].startswith("岳麓书院始建于")
    assert body["confidence"] == "verified"
    assert uuid.UUID(body["sources"][0]["id"])
    assert body["sources"] == [
        {
            "id": body["sources"][0]["id"],
            "title": "岳麓书院官网",
            "url": "https://example.edu.cn/history",
            "publisher": "湖南大学",
            "accessed_at": body["sources"][0]["accessed_at"],
            "license": None,
        }
    ]
    # 核对日期要留痕（D8）：网页会改版，只说「我查过」等于没查。
    assert body["sources"][0]["accessed_at"] is not None
    with session_factory() as db:
        fact = db.get(PlaceFact, uuid.UUID(body["id"]))
        assert fact.place_id == uuid.UUID(place["id"])
        assert fact.source.url == "https://example.edu.cn/history"
        assert db.scalar(select(PlaceSource).where(PlaceSource.id == fact.source_id)) is not None
    assert _audit_actions(session_factory, body["id"]) == ["place.fact.create"]

    # 编辑核对后把地点置为 verified，公开详情应能看到这条带来源的 fact
    with session_factory() as db:
        db.get(Place, uuid.UUID(place["id"])).status = PlaceStatus.VERIFIED
        db.commit()
    detail = client.get(f"{BASE}/{place['id']}")
    assert detail.status_code == 200
    assert detail.json()["facts"][0]["sources"][0]["url"] == "https://example.edu.cn/history"


def test_create_fact_requires_source_and_valid_url(client: TestClient) -> None:
    """来源现在可空（D6）：不填来源的「较可信」说法能存，但 verified 必须能指到出处。"""
    place = _create_place(client)
    endpoint = f"{BASE}/{place['id']}/facts"

    no_source = client.post(
        endpoint,
        headers=_headers(),
        json={"claim": "据传始建于北宋", "confidence": "likely"},
    )
    assert no_source.status_code == 201, no_source.text
    assert no_source.json()["sources"] == []

    verified_without_source = client.post(
        endpoint,
        headers=_headers(),
        json={"claim": "始建于北宋", "confidence": "verified"},
    )
    assert verified_without_source.status_code == 422
    assert verified_without_source.json()["error"]["details"][0]["field"] == "source"

    # 传个空来源对象等于没填：verified 依旧拦下（422），unverified 则按无来源入库。
    empty_source = client.post(endpoint, headers=_headers(), json=_fact_payload(source={}))
    assert empty_source.status_code == 422
    assert empty_source.json()["error"]["details"][0]["field"] == "source"

    empty_source_loose = client.post(
        endpoint, headers=_headers(), json=_fact_payload(source={}, confidence="unverified")
    )
    assert empty_source_loose.status_code == 201, empty_source_loose.text
    assert empty_source_loose.json()["sources"] == []

    ftp = client.post(
        endpoint,
        headers=_headers(),
        json=_fact_payload(source={"title": "某论坛", "url": "ftp://example.com/a"}),
    )
    assert ftp.status_code == 422
    assert ftp.json()["error"]["details"][0]["field"] == "source.url"

    no_scheme = client.post(
        endpoint,
        headers=_headers(),
        json=_fact_payload(source={"title": "某论坛", "url": "example.com/a"}),
    )
    assert no_scheme.status_code == 422

    bad_confidence = client.post(
        endpoint,
        headers=_headers(),
        json=_fact_payload(confidence="probably"),
    )
    assert bad_confidence.status_code == 422
    assert bad_confidence.json()["error"]["details"][0]["field"] == "confidence"


def test_same_source_is_reused_across_facts(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """同一条来源支撑两条说法时只写一行 place_sources（D7）。

    每加一条 fact 就新插一行的话，「这条来源被引用了多少次」永远数不清，
    改了出版社会留下互相矛盾的副本。
    """
    place = _create_place(client)
    endpoint = f"{BASE}/{place['id']}/facts"

    first = client.post(endpoint, headers=_headers(), json=_fact_payload())
    second = client.post(
        endpoint,
        headers=_headers(),
        json=_fact_payload(claim="书院现存建筑多为明清重建。"),
    )
    assert first.status_code == 201 and second.status_code == 201, second.text

    with session_factory() as db:
        rows = db.scalars(select(PlaceSource).where(PlaceSource.title == "岳麓书院官网")).all()
        assert len(rows) == 1, "同一来源被补了第二条 fact，不应再插一行"
        assert first.json()["sources"][0]["title"] == second.json()["sources"][0]["title"]


def test_source_records_accessed_at_and_license(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """核对日期与授权方式必须落库并能读出来（D8）：网页会改版，能不能转载看 license。"""
    place = _create_place(client)
    response = client.post(
        f"{BASE}/{place['id']}/facts",
        headers=_headers(),
        json=_fact_payload(
            source={
                "title": "长沙市志",
                "url": None,
                "publisher": "地方志办公室",
                "license": "公共领域",
            }
        ),
    )
    assert response.status_code == 201, response.text
    source = response.json()["sources"][0]
    assert source["license"] == "公共领域"
    assert source["accessed_at"] is not None

    with session_factory() as db:
        row = db.scalar(select(PlaceSource).where(PlaceSource.title == "长沙市志"))
        assert row is not None
        assert row.accessed_at is not None
        assert row.license == "公共领域"


def test_create_fact_permissions_and_missing_place(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    place = _create_place(client)

    assert (
        client.post(
            f"{BASE}/{place['id']}/facts", headers=_headers("user"), json=_fact_payload()
        ).status_code
        == 403
    )
    assert client.post(f"{BASE}/{place['id']}/facts", json=_fact_payload()).status_code == 401

    missing = client.post(f"{BASE}/{uuid.uuid4()}/facts", headers=_headers(), json=_fact_payload())
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "PLACE_NOT_FOUND"
    with session_factory() as db:
        assert list(db.scalars(select(PlaceFact))) == []


def test_create_place_is_idempotent_per_key(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """同一个 Idempotency-Key 重试必须返回同一个 id，不能再落一行。"""
    headers = _headers("editor")
    first = client.post(BASE, headers=headers, json=_payload())
    second = client.post(BASE, headers=headers, json=_payload())
    assert first.status_code == 201, first.text
    assert second.status_code == 201, second.text
    assert second.json()["id"] == first.json()["id"]
    with session_factory() as db:
        assert len(db.scalars(select(Place)).all()) == 1


def test_same_key_with_different_body_is_conflict(client: TestClient) -> None:
    headers = _headers("editor")
    assert client.post(BASE, headers=headers, json=_payload()).status_code == 201
    changed = client.post(BASE, headers=headers, json=_payload(name="橘子洲"))
    assert changed.status_code == 409, changed.text
    assert changed.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"


def test_add_fact_is_idempotent_per_key(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    place = _create_place(client)
    headers = _headers("editor")
    url = f"{BASE}/{place['id']}/facts"
    first = client.post(url, headers=headers, json=_fact_payload())
    second = client.post(url, headers=headers, json=_fact_payload())
    assert first.status_code == 201, first.text
    assert second.status_code == 201, second.text
    assert second.json()["id"] == first.json()["id"]
    with session_factory() as db:
        assert len(db.scalars(select(PlaceFact)).all()) == 1
        assert len(db.scalars(select(PlaceSource)).all()) == 1


def test_url_only_source_title_fits_column(client: TestClient) -> None:
    """只给链接时用它当标题，但列宽只有 255：长链接不能把写库撑爆（D7/D8）。"""
    place = _create_place(client)
    long_url = "https://example.edu.cn/" + "a" * 400

    response = client.post(
        f"{BASE}/{place['id']}/facts",
        headers=_headers(),
        json=_fact_payload(source={"url": long_url}),
    )

    assert response.status_code == 201, response.text
    assert response.json()["sources"][0]["title"] == long_url[:255]


def _contribution_payload(**overrides) -> dict:
    data = {
        "claim": "实地探访得知书院西侧古亭修缮于清末。",
        "source": {
            "title": "岳麓山实地碑刻抄录",
            "url": "https://example.com/inscription",
            "publisher": "作者实地整理",
        },
    }
    data.update(overrides)
    return data


def _verify_place(client: TestClient, place_id: str) -> None:
    resp = client.patch(
        f"{BASE}/{place_id}",
        headers=_headers("editor"),
        json={"status": "verified"},
    )
    assert resp.status_code == 200, resp.text


def test_contribute_fact_forced_unverified_and_exposes_source_id(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """普通登录用户为已核验地点补来源：强制 unverified、返回 source.id、落审计。"""
    place = _create_place(client)
    _verify_place(client, place["id"])

    headers = _headers("user")
    resp = client.post(
        f"{BASE}/{place['id']}/contributions",
        headers=headers,
        json=_contribution_payload(),
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["confidence"] == "unverified"
    assert len(body["sources"]) == 1
    source_id = body["sources"][0]["id"]
    assert uuid.UUID(source_id)
    assert body["sources"][0]["title"] == "岳麓山实地碑刻抄录"

    # 公开地点详情立即可见该条待核实说法与 source.id
    detail = client.get(f"{BASE}/{place['id']}")
    assert detail.status_code == 200
    assert detail.json()["facts"][0]["sources"][0]["id"] == source_id
    assert detail.json()["facts"][0]["confidence"] == "unverified"
    assert _audit_actions(session_factory, body["id"]) == ["place.fact.contribute"]


def test_contribute_fact_auth_draft_and_validation(client: TestClient) -> None:
    """匿名 401、草稿点位 404、注入 confidence 或缺标题 422。"""
    draft_place = _create_place(client)
    assert (
        client.post(
            f"{BASE}/{draft_place['id']}/contributions",
            json=_contribution_payload(),
        ).status_code
        == 401
    )
    draft_resp = client.post(
        f"{BASE}/{draft_place['id']}/contributions",
        headers=_headers("user"),
        json=_contribution_payload(),
    )
    assert draft_resp.status_code == 404
    assert draft_resp.json()["error"]["code"] == "PLACE_NOT_FOUND"

    _verify_place(client, draft_place["id"])
    # 不能通过额外字段伪造 confidence=verified
    forged = client.post(
        f"{BASE}/{draft_place['id']}/contributions",
        headers=_headers("user"),
        json={**_contribution_payload(), "confidence": "verified"},
    )
    assert forged.status_code == 422

    # 缺来源标题或空白标题 -> 422
    no_title = client.post(
        f"{BASE}/{draft_place['id']}/contributions",
        headers=_headers("user"),
        json=_contribution_payload(source={"title": "   "}),
    )
    assert no_title.status_code == 422

    # 缺 Idempotency-Key -> 422
    no_key = client.post(
        f"{BASE}/{draft_place['id']}/contributions",
        headers={"Authorization": _headers("user")["Authorization"]},
        json=_contribution_payload(),
    )
    assert no_key.status_code == 422


def test_contribute_fact_idempotency_replay_and_conflict(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """同 key 同参重放返回同 fact/source；同 key 异参或跨点位返回 409。"""
    p1 = _create_place(client, name="岳麓书院")
    p2 = _create_place(client, name="爱晚亭")
    _verify_place(client, p1["id"])
    _verify_place(client, p2["id"])

    headers = _headers("user")
    first = client.post(
        f"{BASE}/{p1['id']}/contributions",
        headers=headers,
        json=_contribution_payload(),
    )
    assert first.status_code == 201, first.text

    replay = client.post(
        f"{BASE}/{p1['id']}/contributions",
        headers=headers,
        json=_contribution_payload(),
    )
    assert replay.status_code == 201, replay.text
    assert replay.json()["id"] == first.json()["id"]
    assert replay.json()["sources"][0]["id"] == first.json()["sources"][0]["id"]

    diff_body = client.post(
        f"{BASE}/{p1['id']}/contributions",
        headers=headers,
        json=_contribution_payload(claim="换一条说法"),
    )
    assert diff_body.status_code == 409
    assert diff_body.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"

    diff_place = client.post(
        f"{BASE}/{p2['id']}/contributions",
        headers=headers,
        json=_contribution_payload(),
    )
    assert diff_place.status_code == 409
    assert diff_place.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"

    with session_factory() as db:
        assert len(db.scalars(select(PlaceFact)).all()) == 1
