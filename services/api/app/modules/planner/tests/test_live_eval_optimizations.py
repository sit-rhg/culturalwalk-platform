"""50 例真实 DeepSeek + 高德基准实测暴露的 3 项规划器优化回归测试（Issue #269 / P-112）。"""

from __future__ import annotations

import json

from app.adapters.geo import (
    FakeMapProvider,
    GeoPoint,
    RouteLeg,
    RouteMode,
    clear_shared_map_cache,
    get_resilient_map_provider,
)
from app.adapters.llm import LLMResult
from app.core.config import Settings
from app.modules.planner.agents.base import (
    Candidate,
    PlanContext,
    extract_avoid_terms,
    filter_avoided_candidates,
)
from app.modules.planner.agents.critic import CriticAgent
from app.modules.planner.agents.planner import PlannerAgent
from app.modules.planner.agents.researcher import ResearcherAgent
from app.modules.planner.agents.verifier import UNVERIFIED, VERIFIED, VerifierAgent
from app.modules.planner.orchestrator import Orchestrator


class _StubLLM:
    def __init__(self, reply: LLMResult) -> None:
        self._reply = reply

    def complete(self, prompt: str, *, system: str | None = None) -> LLMResult:
        del prompt, system
        return self._reply


class _CountingMapProvider(FakeMapProvider):
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []

    def route_leg(
        self,
        origin: GeoPoint,
        destination: GeoPoint,
        *,
        origin_name: str,
        destination_name: str,
        mode: RouteMode = "walk",
        city: str = "长沙",
        timeout: float = 3.0,
    ) -> RouteLeg:
        self.calls.append((origin_name, destination_name, mode))
        return super().route_leg(
            origin,
            destination,
            origin_name=origin_name,
            destination_name=destination_name,
            mode=mode,
            city=city,
            timeout=timeout,
        )


def _cand(
    pid: str,
    name: str,
    *,
    district: str = "天心区",
    tags: tuple[str, ...] = ("历史",),
    price: int = 0,
    lat: float = 28.1900,
    lon: float = 112.9750,
    source_ids: list[str] | None = None,
) -> Candidate:
    return Candidate(
        place_id=pid,
        name=name,
        category=tags[0] if tags else None,
        lat=lat,
        lon=lon,
        price_min=price,
        price_max=price,
        source_ids=[f"src-{pid}"] if source_ids is None else list(source_ids),
        district=district,
        tags=tags,
    )


def test_verifier_grounds_sources_from_allowed_candidates_and_keeps_missing_unverified() -> None:
    """VerifierAgent 必须合并 allowed_candidates 查出处，且对真无出处的点位保持 unverified。"""
    in_shortlist = _cand("p-short", "岳麓书院", source_ids=["src-1"])
    from_allowed = _cand("p-allowed", "天心阁", source_ids=["src-2"])
    no_source = _cand("p-nosrc", "无来源试验点", source_ids=[])

    ctx = PlanContext(
        city="长沙",
        days=1,
        people=1,
        budget_total=5000,
        candidates=[in_shortlist],
        allowed_candidates=[in_shortlist, from_allowed, no_source],
        schedule=[
            {"day_index": 1, "order": 1, "place_id": "p-short", "name": "岳麓书院"},
            {"day_index": 1, "order": 2, "place_id": "p-allowed", "name": "天心阁"},
            {"day_index": 1, "order": 3, "place_id": "p-nosrc", "name": "无来源试验点"},
        ],
    )
    out = VerifierAgent().run(ctx)
    by_id = {str(item["place_id"]): item for item in out.verified}

    assert by_id["p-short"]["confidence"] == VERIFIED
    assert by_id["p-short"]["source_ids"] == ["src-1"]
    assert by_id["p-allowed"]["confidence"] == VERIFIED
    assert by_id["p-allowed"]["source_ids"] == ["src-2"]
    assert by_id["p-nosrc"]["confidence"] == UNVERIFIED
    assert by_id["p-nosrc"]["source_ids"] == []


def test_deterministic_avoid_filter_blocks_avoided_spots_and_respects_themes_and_floor() -> None:
    """确定性避雷围栏覆盖降级与补位路径，且显式主题优先、池底保底防 PLAN_EMPTY。"""
    terms = extract_avoid_terms("希望专看书院和古建，避开宗教寺庙道观", themes=["历史"])
    assert "宗教" in terms and "寺" in terms and "宫" in terms

    # 显式勾选主题受到保护，不被误删
    protected_terms = extract_avoid_terms("避开美食小吃", themes=["美食"])
    assert "美食" not in protected_terms

    pool = [
        _cand("p-academy", "岳麓书院", tags=("历史", "教育")),
        _cand("p-pavilion", "天心阁", tags=("历史", "建筑")),
        _cand("p-temple", "开福寺", tags=("宗教", "建筑")),
        _cand("p-tao", "云麓宫", tags=("宗教", "历史")),
    ]

    # 1. LLM 超时降级时，Researcher 仍能靠确定性避雷围栏剔除寺庙道观
    degraded_llm = _StubLLM(
        LLMResult(text="{}", provider="fake", model="fake", degraded=True, error="timeout")
    )
    ctx_deg = PlanContext(
        city="长沙",
        days=1,
        people=2,
        budget_total=10000,
        preferences={"themes": ["历史"], "preference_text": "避开宗教寺庙道观"},
    )
    out_deg = ResearcherAgent(lambda _: pool, llm=degraded_llm).run(ctx_deg)
    assert {c.place_id for c in out_deg.candidates} == {"p-academy", "p-pavilion"}
    assert len(out_deg.allowed_candidates) == 4

    # 2. LLM 成功返回避雷词但选点不足 target_pool 时，补位绝不把寺庙重新塞回
    good_llm = _StubLLM(
        LLMResult(
            text=json.dumps(
                {
                    "cultural_thesis": "湖湘古建书院线",
                    "avoid_keywords": ["宗教", "寺庙"],
                    "shortlist_ids": ["p-academy"],
                },
                ensure_ascii=False,
            ),
            provider="openai-compatible",
            model="deepseek-chat",
        )
    )
    ctx_ok = PlanContext(
        city="长沙",
        days=1,
        people=2,
        budget_total=10000,
        preferences={"themes": ["历史"], "preference_text": "避开宗教寺庙道观"},
    )
    out_ok = ResearcherAgent(lambda _: pool, llm=good_llm).run(ctx_ok)
    assert {c.place_id for c in out_ok.candidates} == {"p-academy", "p-pavilion"}

    # 3. 负例保底：全池均命中避雷词时保留 min_keep 绝不返空触发 PLAN_EMPTY
    only_temples = [_cand("t-1", "开福寺", tags=("宗教",)), _cand("t-2", "麓山寺", tags=("宗教",))]
    kept = filter_avoided_candidates(only_temples, ("宗教", "寺"), min_keep=1)
    assert len(kept) == 1


def test_budget_converge_prefers_non_avoided_free_spot_and_keeps_sources() -> None:
    """终局降价收敛优先换入非避雷免费点，且 Verifier 能完整保留换入点出处。"""
    expensive = _cand("p-exp", "收费大馆", price=9000, lat=28.190, lon=112.975)
    free_temple = _cand("p-temple", "免费古寺", price=0, tags=("宗教",), lat=28.191, lon=112.976)
    free_clean = _cand(
        "p-clean", "白沙古井", price=0, tags=("历史", "民俗"), lat=28.192, lon=112.977
    )
    all_cands = [expensive, free_temple, free_clean]

    # 固定让 Planner 每轮都选超预算的收费馆，迫使 Orchestrator 触发终局确定性降价收敛
    stub_planner_llm = _StubLLM(
        LLMResult(
            text=json.dumps(
                {
                    "days": [
                        {
                            "day_index": 1,
                            "intro": "老城探访",
                            "stops": [{"place_id": "p-exp", "reason": "核心站"}],
                        }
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
        days=1,
        people=1,
        budget_total=1000,
        preferences={"preference_text": "避开宗教寺庙"},
    )
    agents = [
        ResearcherAgent(lambda _: [expensive]),
        PlannerAgent(llm=stub_planner_llm, map_provider=FakeMapProvider()),
        CriticAgent(),
        VerifierAgent(),
    ]
    # 模拟 allowed_candidates 含免费避雷点与免费干净点（二者均不在 shortlist 中）
    ctx.allowed_candidates = list(all_cands)

    class _KeepAllowedResearcher(ResearcherAgent):
        def run(self, context: PlanContext) -> PlanContext:
            context.allowed_candidates = list(all_cands)
            context.candidates = [expensive]
            return context

    agents[0] = _KeepAllowedResearcher()
    result = Orchestrator(agents=agents, max_replan_rounds=1).run(ctx)
    assert result.ok
    assert [item["place_id"] for item in result.context.verified] == ["p-clean"]
    assert result.context.verified[0]["confidence"] == VERIFIED
    assert result.context.verified[0]["source_ids"] == ["src-p-clean"]


def test_planner_skips_redundant_baseline_map_calls_and_geo_shares_amap_cache() -> None:
    """Planner 仅对最终日程调一次路网，且 get_resilient_map_provider 跨调用共享高德缓存。"""
    cands = [
        _cand("p1", "岳麓书院", lat=28.1836, lon=112.9352),
        _cand("p2", "爱晚亭", lat=28.1862, lon=112.9341),
        _cand("p3", "天心阁", lat=28.1852, lon=112.9825),
        _cand("p4", "白沙古井", lat=28.1819, lon=112.9806),
    ]
    ai_llm = _StubLLM(
        LLMResult(
            text=json.dumps(
                {
                    "days": [
                        {
                            "day_index": 1,
                            "intro": "河西文脉",
                            "stops": [
                                {"place_id": "p1", "reason": "首站"},
                                {"place_id": "p2", "reason": "次站"},
                            ],
                        },
                        {
                            "day_index": 2,
                            "intro": "河东老城",
                            "stops": [
                                {"place_id": "p3", "reason": "首站"},
                                {"place_id": "p4", "reason": "次站"},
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
    counting_map = _CountingMapProvider()
    ctx = PlanContext(
        city="长沙",
        days=2,
        people=2,
        budget_total=50000,
        preferences={"pace": "relaxed", "transport": ["walk"]},
        candidates=cands,
        allowed_candidates=cands,
    )
    PlannerAgent(llm=ai_llm, map_provider=counting_map).run(ctx)
    # 2 天各 2 站共 2 段相邻路网，绝不应再多跑一整套 baseline 路网（过去是 4 次）
    assert len(counting_map.calls) == 2

    # 进程级高德 Provider 共享缓存验证与清理隔离
    clear_shared_map_cache()
    try:
        cfg = Settings(
            map_provider="amap", map_api_key="test-key-not-real", map_datum_verified=True
        )
        first = get_resilient_map_provider(cfg)
        second = get_resilient_map_provider(cfg)
        assert first._primary is second._primary

        clear_shared_map_cache()
        third = get_resilient_map_provider(cfg)
        assert third._primary is not first._primary

        # 核验未开启仍 fail-closed 走降级兜底，不共享真 Provider
        unverified = get_resilient_map_provider(
            Settings(map_provider="amap", map_api_key="test-key-not-real", map_datum_verified=False)
        )
        assert unverified._primary is not third._primary
    finally:
        clear_shared_map_cache()
