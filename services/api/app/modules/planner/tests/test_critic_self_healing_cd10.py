"""CD-10 验收测试：CriticAgent 双擎门禁、±10% 柔性预算、≤2 轮自愈、终局收敛与 degraded 透出。"""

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
from app.modules.planner.agents.critic import CriticAgent
from app.modules.planner.agents.planner import PlannerAgent
from app.modules.planner.agents.researcher import ResearcherAgent
from app.modules.planner.agents.verifier import VerifierAgent
from app.modules.planner.models import AgentName, PlanState
from app.modules.planner.orchestrator import Orchestrator
from app.modules.planner.schemas import PlanIn
from app.modules.planner.service import PlannerService


class _SeqLLM:
    def __init__(self, replies: list[LLMResult]) -> None:
        self._replies = list(replies)
        self.calls: int = 0
        self.prompts: list[str] = []

    def complete(self, prompt: str, *, system: str | None = None) -> LLMResult:
        del system
        self.prompts.append(prompt)
        idx = min(self.calls, len(self._replies) - 1)
        self.calls += 1
        return self._replies[idx]


def _cand(
    pid: str,
    name: str,
    *,
    price: int = 0,
    lat: float = 28.185,
    lon: float = 112.975,
    stay: int = 90,
) -> Candidate:
    return Candidate(
        place_id=pid,
        name=name,
        lat=lat,
        lon=lon,
        price_min=price,
        price_max=price,
        stay_minutes=stay,
        source_ids=[f"src-{pid}"],
        district="天心区",
        tags=("历史",),
    )


def test_budget_within_10_percent_only_warns_and_does_not_reject() -> None:
    critic_llm = _SeqLLM(
        [
            LLMResult(
                text=json.dumps({"approved": True, "reason": "节奏合理"}),
                provider="openai-compatible",
                model="deepseek-chat",
            )
        ]
    )
    pool = [_cand("p1", "高性价比馆", price=5250)]  # 2 人 = 10500 分，超预算 10000 的 5%
    ctx = PlanContext(
        city="长沙",
        days=1,
        people=2,
        budget_total=10000,
        preferences={"preference_text": "轻松逛逛"},
        candidates=pool,
        allowed_candidates=pool,
        schedule=[
            {
                "day_index": 1,
                "order": 1,
                "place_id": "p1",
                "name": "高性价比馆",
                "stay_minutes": 90,
            }
        ],
    )
    out = CriticAgent(llm=critic_llm).run(ctx)
    assert [i["severity"] for i in out.issues] == ["warn"]
    assert out.issues[0]["rule"] == "budget_soft_warn"
    assert critic_llm.calls == 1


def test_over_budget_short_circuits_critic_llm_and_self_heals_in_replan() -> None:
    expensive = _cand("p-exp", "昂贵景区", price=10000, lat=28.185, lon=112.975)
    free = _cand("p-free", "免费书院", price=0, lat=28.186, lon=112.976)
    pool = [expensive, free]

    planner_llm = _SeqLLM(
        [
            # 第 1 轮选昂贵景区（超预算 30%+）
            LLMResult(
                text=json.dumps(
                    {
                        "days": [
                            {
                                "day_index": 1,
                                "intro": "首轮方案",
                                "stops": [{"place_id": "p-exp", "reason": "贵但经典"}],
                            }
                        ]
                    },
                    ensure_ascii=False,
                ),
                provider="openai-compatible",
                model="deepseek-chat",
            ),
            # 第 2 轮收到整改意见后替换为免费书院
            LLMResult(
                text=json.dumps(
                    {
                        "days": [
                            {
                                "day_index": 1,
                                "intro": "降本优化方案",
                                "stops": [{"place_id": "p-free", "reason": "免费又文化浓厚"}],
                            }
                        ]
                    },
                    ensure_ascii=False,
                ),
                provider="openai-compatible",
                model="deepseek-chat",
            ),
        ]
    )
    critic_llm = _SeqLLM(
        [
            LLMResult(
                text=json.dumps({"approved": True, "reason": "OK"}),
                provider="openai-compatible",
                model="deepseek-chat",
            )
        ]
    )
    agents = [
        ResearcherAgent(lambda _: pool),
        PlannerAgent(llm=planner_llm, map_provider=FakeMapProvider()),
        CriticAgent(llm=critic_llm),
        VerifierAgent(),
    ]
    ctx = PlanContext(
        city="长沙",
        days=1,
        people=2,
        budget_total=5000,
        preferences={"pace": "relaxed", "day_parts": ["morning"], "preference_text": "省钱看文化"},
    )
    result = Orchestrator(agents=agents).run(ctx)
    assert result.ok
    assert planner_llm.calls == 2
    # 第一轮超预算在 1ms 规则层 0ms 短路；第 2 轮修好预算通过硬规则后首次补做一次 Critic AI 体验审
    assert critic_llm.calls == 1
    assert result.context.ux_reviewed is True
    assert [s["place_id"] for s in result.context.schedule] == ["p-free"]
    assert [s.agent for s in result.steps] == [
        AgentName.RESEARCHER,
        AgentName.PLANNER,
        AgentName.CRITIC,
        AgentName.VERIFIER,
    ]


def test_critic_ai_rejects_avoid_violation_and_planner_fixes() -> None:
    mall = _cand("p-mall", "网红商业街", price=0, lat=28.190, lon=112.972)
    tea = _cand("p-tea", "安静老茶馆", price=0, lat=28.191, lon=112.973)
    pool = [mall, tea]
    planner_llm = _SeqLLM(
        [
            LLMResult(
                text=json.dumps(
                    {
                        "days": [
                            {
                                "day_index": 1,
                                "intro": "首轮",
                                "stops": [{"place_id": "p-mall", "reason": "热闹"}],
                            }
                        ]
                    },
                    ensure_ascii=False,
                ),
                provider="openai-compatible",
                model="deepseek-chat",
            ),
            LLMResult(
                text=json.dumps(
                    {
                        "days": [
                            {
                                "day_index": 1,
                                "intro": "调整后安静品茶",
                                "stops": [{"place_id": "p-tea", "reason": "避开喧嚣"}],
                            }
                        ]
                    },
                    ensure_ascii=False,
                ),
                provider="openai-compatible",
                model="deepseek-chat",
            ),
        ]
    )
    critic_llm = _SeqLLM(
        [
            LLMResult(
                text=json.dumps(
                    {
                        "approved": False,
                        "reason": "违背避开商业街要求",
                        "replace_hint": "改为 p-tea 安静老茶馆",
                    },
                    ensure_ascii=False,
                ),
                provider="openai-compatible",
                model="deepseek-chat",
            )
        ]
    )
    ctx = PlanContext(
        city="长沙",
        days=1,
        people=1,
        budget_total=5000,
        preferences={
            "pace": "relaxed",
            "day_parts": ["morning"],
            "preference_text": "避开商业街，想找安静茶馆",
        },
    )
    result = Orchestrator(
        agents=[
            ResearcherAgent(lambda _: pool),
            PlannerAgent(llm=planner_llm, map_provider=FakeMapProvider()),
            CriticAgent(llm=critic_llm),
            VerifierAgent(),
        ]
    ).run(ctx)
    assert result.ok
    assert critic_llm.calls == 1
    assert planner_llm.calls == 2
    assert [s["place_id"] for s in result.context.schedule] == ["p-tea"]
    assert "违背避开商业街要求" in planner_llm.prompts[1]


def test_stubborn_over_budget_triggers_deterministic_convergence_after_2_retries() -> None:
    expensive = _cand("p-exp", "超预算景点", price=9000, lat=28.185, lon=112.975)
    free = _cand("p-free", "免费文化馆", price=0, lat=28.186, lon=112.976)
    pool = [expensive, free]

    stubborn_planner = _SeqLLM(
        [
            LLMResult(
                text=json.dumps(
                    {
                        "days": [
                            {
                                "day_index": 1,
                                "intro": "顽固高价",
                                "stops": [{"place_id": "p-exp", "reason": "硬塞贵点"}],
                            }
                        ]
                    },
                    ensure_ascii=False,
                ),
                provider="openai-compatible",
                model="deepseek-chat",
            )
        ]
    )
    ctx = PlanContext(
        city="长沙",
        days=1,
        people=2,
        budget_total=5000,
        preferences={"pace": "relaxed", "day_parts": ["morning"]},
    )
    result = Orchestrator(
        agents=[
            ResearcherAgent(lambda _: pool),
            PlannerAgent(llm=stubborn_planner, map_provider=FakeMapProvider()),
            CriticAgent(),
            VerifierAgent(),
        ]
    ).run(ctx)
    assert result.ok
    # 最多重排 2 轮 → 总计调用 3 次
    assert stubborn_planner.calls == 3
    # 终局确定性降价收敛从 allowed_candidates 换入免费文化馆，消除 over_budget error
    assert [s["place_id"] for s in result.context.schedule] == ["p-free"]
    assert not any(i.get("severity") == "error" for i in result.context.issues)
    assert "budget_auto_adjusted" in (result.degraded_reason or "")


def test_degraded_and_reason_exposed_on_detail_and_shared_plan(
    client: TestClient, db_session: Session
) -> None:
    src = PlaceSource(title="长沙志", url="https://example.gov.cn/cs")
    db_session.add(src)
    db_session.flush()
    place = Place(
        name="岳麓书院",
        district="岳麓区",
        lat=Decimal("28.183630"),
        lon=Decimal("112.935150"),
        crs="OGC:CRS84",
        culture_tags=["书院"],
        status=PlaceStatus.VERIFIED,
    )
    db_session.add(place)
    db_session.flush()
    db_session.add(
        PlaceFact(
            place_id=place.id,
            claim="免费参观。",
            confidence=FactConfidence.VERIFIED,
            source_id=src.id,
        )
    )
    db_session.commit()

    user_id = uuid.uuid4()
    svc = PlannerService(db_session)
    created = svc.create_plan(
        user_id=user_id,
        payload=PlanIn(city="长沙", days=1, people=1, budget_total=5000),
        idempotency_key="cd10-degraded-key-1",
    )
    itinerary = created.itinerary
    itinerary.state = PlanState.GENERATING
    created.run.state = PlanState.GENERATING
    db_session.flush()
    svc.run_agents(itinerary, created.run)
    db_session.commit()

    token = create_access_token(user_id=str(user_id), username="u", role="user")
    headers = {"Authorization": f"Bearer {token}"}
    detail = client.get(f"/api/v1/plans/{itinerary.id}", headers=headers)
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["degraded"] is True
    assert "llm_fallback" in (body["degraded_reason"] or "")
    by_agent = {s["agent"]: s for s in body["steps"]}
    assert by_agent["planner"]["degraded"] is True
    assert by_agent["critic"]["degraded"] is False
    assert by_agent["verifier"]["degraded"] is False

    share = client.post(
        f"/api/v1/plans/{itinerary.id}/share",
        headers={**headers, "Idempotency-Key": "cd10-share-key-001"},
    )
    assert share.status_code == 200
    shared = client.get(f"/api/v1/plans/shared/{share.json()['share_token']}")
    assert shared.status_code == 200
    assert shared.json()["degraded"] is True
    assert "llm_fallback" in (shared.json()["degraded_reason"] or "")


def test_budget_soft_cap_exact_integer_avoids_float_truncation() -> None:
    """精确整数 * 11 // 10 界定 +10% 柔性预算上限，杜绝浮点运算误差。"""
    from app.modules.planner.agents.critic import budget_soft_cap

    budget = 28500
    assert budget_soft_cap(budget) == 31350
    pool_ok = [_cand("p-edge", "卡线馆", price=31350)]
    ctx_ok = PlanContext(
        city="长沙",
        days=1,
        people=1,
        budget_total=budget,
        candidates=pool_ok,
        allowed_candidates=pool_ok,
        schedule=[
            {"day_index": 1, "order": 1, "place_id": "p-edge", "name": "卡线馆", "stay_minutes": 90}
        ],
    )
    out_ok = CriticAgent().run(ctx_ok)
    assert [i["rule"] for i in out_ok.issues] == ["budget_soft_warn"]
    assert [i["severity"] for i in out_ok.issues] == ["warn"]

    pool_over = [_cand("p-over", "超一分馆", price=31351)]
    ctx_over = PlanContext(
        city="长沙",
        days=1,
        people=1,
        budget_total=budget,
        candidates=pool_over,
        allowed_candidates=pool_over,
        schedule=[
            {
                "day_index": 1,
                "order": 1,
                "place_id": "p-over",
                "name": "超一分馆",
                "stay_minutes": 90,
            }
        ],
    )
    out_over = CriticAgent().run(ctx_over)
    assert [i["rule"] for i in out_over.issues] == ["over_budget"]
    assert [i["severity"] for i in out_over.issues] == ["error"]
