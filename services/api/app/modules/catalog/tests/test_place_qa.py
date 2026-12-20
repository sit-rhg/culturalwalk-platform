"""CD-07 验收测试：POST /places/{place_id}/qa 受控史料零幻觉问答。"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.adapters.llm import LLMResult
from app.core import config as core_config
from app.core.ratelimit import reset_rate_limiters
from app.modules.catalog import service as catalog_service_mod
from app.modules.catalog.models import FactConfidence, Place, PlaceFact, PlaceSource, PlaceStatus

BASE = "/api/v1/places"


@pytest.fixture(autouse=True)
def _clean_limiters() -> Iterator[None]:
    reset_rate_limiters()
    yield
    reset_rate_limiters()


class _StubLLM:
    def __init__(self, result: LLMResult) -> None:
        self._result = result
        self.prompts: list[str] = []

    def complete(self, prompt: str, *, system: str | None = None) -> LLMResult:
        del system
        self.prompts.append(prompt)
        return self._result


def _seed_place_with_facts(
    session_factory: sessionmaker[Session],
    *,
    status: PlaceStatus = PlaceStatus.VERIFIED,
    include_verified: bool = True,
    include_unverified: bool = True,
) -> tuple[uuid.UUID, uuid.UUID | None, uuid.UUID | None]:
    verified_id: uuid.UUID | None = None
    unverified_id: uuid.UUID | None = None
    with session_factory() as db:
        place = Place(
            name="岳麓书院",
            district="岳麓区",
            lat=Decimal("28.183630"),
            lon=Decimal("112.935150"),
            crs="OGC:CRS84",
            summary="中国古代四大书院之一",
            culture_tags=["书院", "历史"],
            status=status,
        )
        db.add(place)
        db.flush()
        if include_verified:
            s1 = PlaceSource(title="岳麓书院官网", url="https://example.edu.cn/yuelu")
            db.add(s1)
            db.flush()
            f1 = PlaceFact(
                place_id=place.id,
                claim="岳麓书院始建于北宋开宝九年（976 年）。",
                confidence=FactConfidence.VERIFIED,
                source_id=s1.id,
            )
            db.add(f1)
            db.flush()
            verified_id = f1.id
        if include_unverified:
            s2 = PlaceSource(title="网友传闻帖", url="https://example.org/rumor")
            db.add(s2)
            db.flush()
            f2 = PlaceFact(
                place_id=place.id,
                claim="未经核实的秘密地道传说XYZ999。",
                confidence=FactConfidence.UNVERIFIED,
                source_id=s2.id,
            )
            db.add(f2)
            db.flush()
            unverified_id = f2.id
        db.commit()
        return place.id, verified_id, unverified_id


def test_guest_qa_returns_answer_and_only_verified_citations(
    client: TestClient,
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    place_id, verified_id, unverified_id = _seed_place_with_facts(session_factory)
    assert verified_id is not None and unverified_id is not None
    stub = _StubLLM(
        LLMResult(
            text=json.dumps(
                {
                    "answer": "岳麓书院始建于北宋开宝九年（976 年）。",
                    "cited_fact_ids": [str(verified_id), str(unverified_id), str(uuid.uuid4())],
                    "grounded": True,
                },
                ensure_ascii=False,
            ),
            provider="openai-compatible",
            model="deepseek-chat",
        )
    )
    monkeypatch.setattr(catalog_service_mod, "build_llm", lambda: stub)

    # 未登录匿名游客可直接提问（200）
    resp = client.post(f"{BASE}/{place_id}/qa", json={"question": "岳麓书院何时始建？"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["grounded"] is True
    assert body["degraded"] is False
    assert "976" in body["answer"]
    # 严禁把 unverified 线索喂入 prompt，也严禁出现在 citations 中
    assert "XYZ999" not in stub.prompts[0]
    assert [c["id"] for c in body["citations"]] == [str(verified_id)]


def test_unrecorded_question_returns_not_grounded(
    client: TestClient,
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    place_id, _, _ = _seed_place_with_facts(session_factory)
    stub = _StubLLM(
        LLMResult(
            text=json.dumps(
                {
                    "answer": "现有已核实文献暂未记载该问题相关史实。",
                    "cited_fact_ids": [],
                    "grounded": False,
                },
                ensure_ascii=False,
            ),
            provider="openai-compatible",
            model="deepseek-chat",
        )
    )
    monkeypatch.setattr(catalog_service_mod, "build_llm", lambda: stub)

    resp = client.post(f"{BASE}/{place_id}/qa", json={"question": "书院门口奶茶店几点关门？"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["grounded"] is False
    assert body["citations"] == []
    assert body["degraded"] is False


def test_place_without_verified_facts_short_circuits(
    client: TestClient,
    session_factory: sessionmaker[Session],
) -> None:
    place_id, _, _ = _seed_place_with_facts(
        session_factory, include_verified=False, include_unverified=True
    )
    resp = client.post(f"{BASE}/{place_id}/qa", json={"question": "这里有什么历史？"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["grounded"] is False
    assert body["citations"] == []
    assert body["degraded"] is False
    assert "暂未记载" in body["answer"]


def test_draft_and_missing_place_return_404(
    client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    draft_id, _, _ = _seed_place_with_facts(session_factory, status=PlaceStatus.DRAFT)
    assert (
        client.post(f"{BASE}/{draft_id}/qa", json={"question": "什么时候建的？"}).status_code == 404
    )
    assert (
        client.post(f"{BASE}/{uuid.uuid4()}/qa", json={"question": "什么时候建的？"}).status_code
        == 404
    )


def test_question_validation_and_rate_limit(
    client: TestClient,
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    place_id, _, _ = _seed_place_with_facts(session_factory)
    assert client.post(f"{BASE}/{place_id}/qa", json={"question": "a"}).status_code == 422
    assert client.post(f"{BASE}/{place_id}/qa", json={"question": " " * 5}).status_code == 422
    assert client.post(f"{BASE}/{place_id}/qa", json={"question": "史" * 121}).status_code == 422

    monkeypatch.setattr(core_config.settings, "rate_limit_enabled", True)
    monkeypatch.setattr(core_config.settings, "ai_ask_rpm", 2)
    r1 = client.post(f"{BASE}/{place_id}/qa", json={"question": "第一次提问"})
    r2 = client.post(f"{BASE}/{place_id}/qa", json={"question": "第二次提问"})
    r3 = client.post(f"{BASE}/{place_id}/qa", json={"question": "第三次提问"})
    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r3.status_code == 429
    assert r3.json()["error"]["code"] == "RATE_LIMITED"
    assert "retry-after" in {k.lower() for k in r3.headers}


def test_llm_failure_gracefully_degrades(
    client: TestClient,
    session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    place_id, verified_id, _ = _seed_place_with_facts(session_factory)
    stub = _StubLLM(
        LLMResult(
            text="{}",
            provider="fake",
            model="fake",
            degraded=True,
            error="TimeoutException: timed out",
        )
    )
    monkeypatch.setattr(catalog_service_mod, "build_llm", lambda: stub)

    resp = client.post(f"{BASE}/{place_id}/qa", json={"question": "岳麓书院始建于什么时候？"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["degraded"] is True
    assert body["grounded"] is True
    assert "976" in body["answer"]
    assert [c["id"] for c in body["citations"]] == [str(verified_id)]
