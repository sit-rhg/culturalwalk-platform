"""CD-09 验收测试：三明治规则铁笼真多智能体编排、preference_text、intro 与 leg_from_prev。"""

from __future__ import annotations

import json
import uuid
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.adapters.geo import FakeMapProvider
from app.adapters.llm import LLMResult
from app.core.deps import create_access_token
from app.modules.catalog.models import FactConfidence, Place, PlaceFact, PlaceSource, PlaceStatus
from app.modules.planner.agents.base import Candidate, PlanContext
from app.modules.planner.agents.planner import PlannerAgent
from app.modules.planner.agents.researcher import ResearcherAgent
from app.modules.planner.models import PlanState
from app.modules.planner.orchestrator import Orchestrator, context_from_itinerary
from app.modules.planner.schemas import PlanIn
from app.modules.planner.service import PlannerService, canonical_input_hash


class _StubLLM:
    def __init__(self, reply: LLMResult) -> None:
        self._reply = reply
        self.prompts: list[str] = []

    def complete(self, prompt: str, *, system: str | None = None) -> LLMResult:
        del system
        self.prompts.append(prompt)
        return self._reply


def _auth_headers(user_id: uuid.UUID, key: str | None = None) -> dict[str, str]:
    token = create_access_token(user_id=str(user_id), username="ma-user", role="user")
    headers = {"Authorization": f"Bearer {token}"}
    if key:
        headers["Idempotency-Key"] = key
    return headers


def _seed_places(db: Session) -> list[uuid.UUID]:
    specs = [
        ("岳麓书院", "岳麓区", "28.183630", "112.935150", ["书院", "历史"]),
        ("爱晚亭", "岳麓区", "28.186200", "112.934100", ["历史", "自然"]),
        ("橘子洲头", "岳麓区", "28.170500", "112.961200", ["红色", "自然"]),
        ("天心阁", "天心区", "28.185200", "112.982500", ["历史", "建筑"]),
        ("白沙古井", "天心区", "28.181900", "112.980600", ["历史", "民俗"]),
        ("太平老街", "天心区", "28.194200", "112.971300", ["历史", "美食"]),
    ]
    ids: list[uuid.UUID] = []
    src = PlaceSource(title="长沙文物档案", url="https://example.gov.cn/changsha")
    db.add(src)
    db.flush()
    for name, district, lat, lon, tags in specs:
        place = Place(
            name=name,
            district=district,
            lat=Decimal(lat),
            lon=Decimal(lon),
            crs="OGC:CRS84",
            summary=f"{name}简介",
            culture_tags=tags,
            status=PlaceStatus.VERIFIED,
        )
        db.add(place)
        db.flush()
        db.add(
            PlaceFact(
                place_id=place.id,
                claim=f"{name}免费开放。",
                confidence=FactConfidence.VERIFIED,
                source_id=src.id,
            )
        )
        ids.append(place.id)
    db.commit()
    return ids


def _make_candidates(count: int = 10) -> list[Candidate]:
    base = [
        ("p1", "岳麓书院", "岳麓区", 28.1836, 112.9352, ("书院", "历史")),
        ("p2", "爱晚亭", "岳麓区", 28.1862, 112.9341, ("历史", "自然")),
        ("p3", "橘子洲头", "岳麓区", 28.1705, 112.9612, ("红色", "自然")),
        ("p4", "天心阁", "天心区", 28.1852, 112.9825, ("历史", "建筑")),
        ("p5", "白沙古井", "天心区", 28.1819, 112.9806, ("历史", "民俗")),
        ("p6", "太平老街", "天心区", 28.1942, 112.9713, ("美食", "民俗")),
        ("p7", "坡子街", "天心区", 28.1910, 112.9720, ("美食",)),
        ("p8", "简牍博物馆", "天心区", 28.1840, 112.9810, ("历史", "教育")),
        ("p9", "清水塘", "开福区", 28.2035, 112.9880, ("红色", "历史")),
        ("p10", "烈士公园", "开福区", 28.2100, 112.9960, ("自然", "红色")),
    ]
    return [
        Candidate(
            place_id=pid,
            name=name,
            category=tags[0],
            lat=lat,
            lon=lon,
            price_min=0,
            price_max=0,
            source_ids=[f"src-{pid}"],
            district=dist,
            tags=tags,
        )
        for pid, name, dist, lat, lon, tags in base[:count]
    ]


def test_preference_text_changes_input_hash_and_triggers_409(client: TestClient) -> None:
    p1 = PlanIn(city="长沙", days=2, people=2, budget_total=50000, preference_text="避开商业街")
    p2 = PlanIn(city="长沙", days=2, people=2, budget_total=50000, preference_text="想看书院和茶馆")
    assert canonical_input_hash(p1) != canonical_input_hash(p2)

    headers = _auth_headers(uuid.uuid4(), key="cd09-pref-key-1")
    r1 = client.post("/api/v1/plans", headers=headers, json=p1.model_dump())
    assert r1.status_code == 202, r1.text
    r2 = client.post("/api/v1/plans", headers=headers, json=p2.model_dump())
    assert r2.status_code == 409
    assert r2.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"


def test_researcher_preserves_full_allowed_pool_without_days_times_4_truncation() -> None:
    raw = _make_candidates(10)
    stub = _StubLLM(
        LLMResult(
            text=(
                "```json\n"
                + json.dumps(
                    {
                        "cultural_thesis": "湖湘书院与市井古井双线",
                        "avoid_keywords": ["商业网红街"],
                        "shortlist_ids": ["p1", "p4", "p5", "p8", "fake-id"],
                    },
                    ensure_ascii=False,
                )
                + "\n```"
            ),
            provider="openai-compatible",
            model="deepseek-chat",
        )
    )
    ctx = PlanContext(
        city="长沙",
        days=1,
        people=2,
        budget_total=50000,
        preferences={"preference_text": "避开商业网红街，想看书院和古井"},
    )
    ctx = ResearcherAgent(lambda _: raw, llm=stub).run(ctx)

    # 1 天行程下 allowed_candidates 必须保留全部 10 个点，不被截成 4 个
    assert len(ctx.allowed_candidates) == 10
    assert ctx.cultural_thesis == "湖湘书院与市井古井双线"
    assert ctx.avoid_keywords == ["商业网红街"]
    assert "fake-id" not in {c.place_id for c in ctx.candidates}
    assert {"p1", "p4", "p5", "p8"} <= {c.place_id for c in ctx.candidates}
    # Prompt 中应包含全部 10 张候选卡片
    assert "烈士公园" in stub.prompts[0]


def test_two_agent_collaboration_persists_intro_and_legs_to_detail_and_share(
    client: TestClient, db_session: Session
) -> None:
    place_ids = _seed_places(db_session)
    p_yuelu, p_aiwan, p_juzi, p_tianxin, p_baisha, p_taiping = (str(pid) for pid in place_ids)
    user_id = uuid.uuid4()

    researcher_llm = _StubLLM(
        LLMResult(
            text=json.dumps(
                {
                    "cultural_thesis": "从千年弦歌到老城烟火",
                    "avoid_keywords": ["商业街"],
                    "shortlist_ids": [p_yuelu, p_aiwan, p_tianxin, p_baisha, p_juzi, p_taiping],
                },
                ensure_ascii=False,
            ),
            provider="openai-compatible",
            model="deepseek-chat",
        )
    )
    # 故意颠倒顺序交由 AI 选点，验证后置 optimize_day_order 会强制顺路重排且保留 AI 文案
    planner_llm = _StubLLM(
        LLMResult(
            text=json.dumps(
                {
                    "days": [
                        {
                            "day_index": 1,
                            "intro": "首日溯源岳麓文脉与清风古亭。",
                            "stops": [
                                {"place_id": p_juzi, "reason": "远眺岳麓与湘江交汇格局。"},
                                {"place_id": p_yuelu, "reason": "感受千年湖湘书院弦歌。"},
                                {"place_id": p_aiwan, "reason": "顺路拾级而上探访名亭。"},
                            ],
                        },
                        {
                            "day_index": 2,
                            "intro": "次日漫步老城古阁与千年井台。",
                            "stops": [
                                {"place_id": p_tianxin, "reason": "登城楼俯瞰长沙旧城中轴。"},
                                {"place_id": p_baisha, "reason": "探访长沙古井饮水民俗。"},
                            ],
                        },
                    ]
                },
                ensure_ascii=False,
            ),
            provider="openai-compatible",
            model="deepseek-chat",
        )
    )

    svc = PlannerService(db_session)
    created = svc.create_plan(
        user_id=user_id,
        payload=PlanIn(
            city="长沙",
            days=2,
            people=2,
            budget_total=50000,
            pace="normal",
            transport=["walk", "metro"],
            preference_text="避开喧嚣商业街，按文脉走",
        ),
        idempotency_key="cd09-e2e-key-0001",
    )
    itinerary = created.itinerary
    itinerary.state = PlanState.GENERATING
    created.run.state = PlanState.GENERATING
    db_session.flush()

    from app.modules.planner.agents.critic import CriticAgent
    from app.modules.planner.agents.verifier import VerifierAgent
    from app.modules.planner.candidates import catalog_candidate_source

    ctx = context_from_itinerary(itinerary)
    agents = [
        ResearcherAgent(catalog_candidate_source(db_session), llm=researcher_llm),
        PlannerAgent(llm=planner_llm, map_provider=FakeMapProvider()),
        CriticAgent(),
        VerifierAgent(),
    ]
    result = Orchestrator(agents=agents).run(ctx)
    assert result.ok
    svc.persist_plan(itinerary, result.context)
    svc.finish_ready(itinerary, created.run)
    db_session.commit()
    plan_id = itinerary.id
    # 确认 _plan_meta 不会泄漏到 context_from_itinerary 中
    assert "_plan_meta" not in context_from_itinerary(itinerary).preferences

    detail_resp = client.get(f"/api/v1/plans/{plan_id}", headers=_auth_headers(user_id))
    assert detail_resp.status_code == 200, detail_resp.text
    detail = detail_resp.json()
    assert detail["days_plan"][0]["intro"] == "首日溯源岳麓文脉与清风古亭。"
    assert detail["days_plan"][1]["intro"] == "次日漫步老城古阁与千年井台。"
    day1_items = detail["days_plan"][0]["items"]
    assert len(day1_items) == 3
    assert day1_items[0]["leg_from_prev"] is None
    assert day1_items[1]["leg_from_prev"]["distance_m"] > 0
    assert len(day1_items[1]["leg_from_prev"]["polyline"]) >= 2
    assert day1_items[1]["reason"] != ""

    share_resp = client.post(
        f"/api/v1/plans/{plan_id}/share",
        headers=_auth_headers(user_id, key="cd09-share-key-1"),
    )
    assert share_resp.status_code == 200
    token = share_resp.json()["share_token"]
    shared = client.get(f"/api/v1/plans/shared/{token}")
    assert shared.status_code == 200
    shared_body = shared.json()
    assert shared_body["days_plan"][0]["intro"] == "首日溯源岳麓文脉与清风古亭。"
    assert shared_body["days_plan"][0]["items"][1]["leg_from_prev"]["instruction"]


def test_planner_strips_hallucinated_ids_and_gap_fills_missing_day() -> None:
    pool = _make_candidates(6)
    bad_ai = _StubLLM(
        LLMResult(
            text=json.dumps(
                {
                    "days": [
                        {
                            "day_index": 1,
                            "intro": "AI 选了一处真景点和一处假景点",
                            "stops": [
                                {"place_id": "hallucinated-999", "reason": "假的"},
                                {"place_id": "p1", "reason": "真保留"},
                            ],
                        }
                        # 故意漏排第 2 天
                    ]
                },
                ensure_ascii=False,
            ),
            provider="openai-compatible",
            model="deepseek-chat",
        )
    )
    ctx = PlanContext(
        city="长沙",
        days=2,
        people=2,
        budget_total=50000,
        preferences={"pace": "normal", "transport": ["walk"]},
        candidates=pool,
        allowed_candidates=pool,
    )
    out = PlannerAgent(llm=bad_ai, map_provider=FakeMapProvider()).run(ctx)
    place_ids = [item["place_id"] for item in out.schedule]
    assert "hallucinated-999" not in place_ids
    assert "p1" in place_ids
    assert len(place_ids) == len(set(place_ids))
    # 第 1 天保留了 AI 导语，第 2 天由外科手术补位完整生成
    assert {item["day_index"] for item in out.schedule} == {1, 2}
    assert out.day_intros[1] == "AI 选了一处真景点和一处假景点"
    assert out.llm_degraded is False


def test_planner_timeout_falls_back_to_spatial_skeleton_and_marks_degraded() -> None:
    pool = _make_candidates(4)
    broken = _StubLLM(
        LLMResult(
            text="{}",
            provider="fake",
            model="fake",
            degraded=True,
            error="TimeoutException: timed out",
        )
    )
    ctx = PlanContext(
        city="长沙",
        days=2,
        people=2,
        budget_total=50000,
        preferences={"pace": "relaxed", "transport": ["walk"]},
        candidates=pool,
        allowed_candidates=pool,
    )
    out = PlannerAgent(llm=broken, map_provider=FakeMapProvider()).run(ctx)
    assert out.llm_degraded is True
    assert out.step_degraded.get("planner") is True
    assert len(out.schedule) == 4
    assert 1 in out.day_intros and 2 in out.day_intros
