"""50 例真实 DeepSeek + 高德基准实测暴露的 3 项规划器优化回归测试（Issue #269 / P-112）。"""

from __future__ import annotations

import json
from pathlib import Path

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
    assert "宗教" in terms and "寺" in terms and "寺庙" in terms and "道观" in terms
    assert "宫" not in terms and "观" not in terms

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


def test_avoid_terms_do_not_false_positive_yuelu_district_or_non_religious_spots() -> None:
    """P-112 复审 P1-1：爬山避雷不误杀岳麓区平地地标，宗教避雷不误杀火宫殿/学宫/文庙。"""
    seed_path = Path(__file__).resolve().parents[2] / "catalog" / "seed_data.json"
    raw_places = json.loads(seed_path.read_text(encoding="utf-8"))["places"]
    seed_cands = [
        _cand(
            item["slug"],
            item["name"],
            district=item.get("district") or "",
            tags=tuple(item.get("culture_tags") or ()),
        )
        for item in raw_places
    ]

    # 1. 不想爬山：保留岳麓区平地/水岸核心地标，剔除岳麓山上点位；「不想错过」不得误提取
    hike_terms = extract_avoid_terms("带老人小孩不想爬山")
    assert "岳麓" not in hike_terms and "岳麓山" in hike_terms
    assert extract_avoid_terms("不想错过岳麓书院") == ()
    hike_kept = {c.name for c in filter_avoided_candidates(seed_cands, hike_terms)}
    for must_keep in (
        "岳麓书院",
        "橘子洲",
        "湖南大学",
        "谢子龙影像艺术馆",
        "李自健美术馆",
    ):
        assert must_keep in hike_kept
    for must_drop in ("爱晚亭", "麓山寺", "云麓宫"):
        assert must_drop not in hike_kept

    # 2. 行政区避雷词仍准确匹配 district（避开河西 → 岳麓区）
    west_terms = extract_avoid_terms("避开河西")
    west_kept = filter_avoided_candidates(seed_cands, west_terms)
    assert all(c.district != "岳麓区" for c in west_kept)

    # 3. 避开宗教寺庙道观：保留火宫殿/学宫/詹王宫/万寿宫/西文庙坪，剔除寺庙道观教堂
    rel_terms = extract_avoid_terms("避开宗教寺庙道观")
    rel_kept = {c.name for c in filter_avoided_candidates(seed_cands, rel_terms)}
    for must_keep in (
        "火宫殿",
        "高正街与善化县学宫旧址",
        "詹王宫遗址",
        "乔口渔都万寿宫与杜甫泊舟处",
        "西文庙坪道冠古今牌坊",
    ):
        assert must_keep in rel_kept
    for must_drop in ("开福寺", "麓山寺", "云麓宫", "北正街基督教堂"):
        assert must_drop not in rel_kept

    # 单字「观」不得误杀含观字的非宗教名称
    viewpoint = _cand("p-view", "湘江观景台", tags=("自然", "江景"))
    temple = _cand("p-t", "开福寺", tags=("宗教",))
    kept_view = filter_avoided_candidates([viewpoint, temple], rel_terms)
    assert [c.place_id for c in kept_view] == ["p-view"]


def test_planner_baseline_and_repair_never_leak_avoided_spots() -> None:
    """P-112 复审 P1-2：ctx.candidates 混入避雷点时，降级分支与局部补位均不得放回避雷点。"""
    clean_a = _cand("p-a", "岳麓书院", district="岳麓区", tags=("历史", "教育"))
    clean_b = _cand("p-b", "天心阁", district="天心区", tags=("历史", "建筑"))
    avoid_temple = _cand("p-temple", "开福寺", district="开福区", tags=("宗教", "历史"))

    # 1. AI 降级分支（ai_plan is None）
    degraded_llm = _StubLLM(
        LLMResult(text="{}", provider="fake", model="fake", degraded=True, error="timeout")
    )
    ctx_deg = PlanContext(
        city="长沙",
        days=1,
        people=1,
        budget_total=50000,
        preferences={"pace": "normal", "preference_text": "避开宗教寺庙"},
        candidates=[avoid_temple, clean_a, clean_b],
        allowed_candidates=[avoid_temple, clean_a, clean_b],
    )
    PlannerAgent(llm=degraded_llm, map_provider=FakeMapProvider()).run(ctx_deg)
    deg_ids = {str(item["place_id"]) for item in ctx_deg.schedule}
    assert "p-temple" not in deg_ids
    assert deg_ids == {"p-a", "p-b"}

    # 2. AI 仅选 1 个合法点触发局部补位，避雷点仍不得被补入日程
    partial_llm = _StubLLM(
        LLMResult(
            text=json.dumps(
                {
                    "days": [
                        {
                            "day_index": 1,
                            "intro": "人文线",
                            "stops": [{"place_id": "p-a", "reason": "核心站"}],
                        }
                    ]
                },
                ensure_ascii=False,
            ),
            provider="openai-compatible",
            model="deepseek-chat",
        )
    )
    ctx_rep = PlanContext(
        city="长沙",
        days=1,
        people=1,
        budget_total=50000,
        preferences={"pace": "normal", "preference_text": "避开宗教寺庙"},
        candidates=[avoid_temple, clean_a, clean_b],
        allowed_candidates=[avoid_temple, clean_a, clean_b],
    )
    PlannerAgent(llm=partial_llm, map_provider=FakeMapProvider()).run(ctx_rep)
    rep_ids = {str(item["place_id"]) for item in ctx_rep.schedule}
    assert "p-temple" not in rep_ids
    assert rep_ids == {"p-a", "p-b"}


def test_critic_budget_issue_prefers_non_avoided_cheaper_alt() -> None:
    """P-112 复审 P2-1：Critic 超预算替换建议优先推荐非避雷免费点，而非免费寺庙。"""
    expensive = _cand("p-exp", "收费大馆", price=9000)
    free_temple = _cand("p-temple", "免费古寺", price=0, tags=("宗教",))
    free_clean = _cand("p-clean", "白沙古井", price=0, tags=("历史", "民俗"))
    ctx = PlanContext(
        city="长沙",
        days=1,
        people=1,
        budget_total=1000,
        preferences={"preference_text": "避开宗教寺庙"},
        candidates=[expensive],
        allowed_candidates=[expensive, free_temple, free_clean],
        schedule=[
            {
                "day_index": 1,
                "order": 1,
                "place_id": "p-exp",
                "name": "收费大馆",
                "stay_minutes": 90,
            }
        ],
    )
    out = CriticAgent().run(ctx)
    over_budget = next(issue for issue in out.issues if issue.get("rule") == "over_budget")
    assert "白沙古井" in str(over_budget.get("replace_hint"))
    assert "免费古寺" not in str(over_budget.get("replace_hint"))
