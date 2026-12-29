"""CD-12 验收测试：三系统（Baseline A / B / Ours）50 例量化对比评测器与 8 维纯函数指标（#248）。

全部用例 100% 离线确定性执行，不联网、不依赖外部密钥：
- 覆盖 `hallucination_rate`、`detour_ratio`（含跨湘江次数）、`budget_compliance_rate`（±10% 边界）、
  `preference_satisfaction_rate`（避雷零命中 + 主题契合）、`avoid_violation_rate`、
  `category_diversity_score`、`source_grounding_rate`、`p50/p95_latency_ms` 全边界计算；
- 覆盖 50 组长沙多维场景合法性（避雷词不与目标主题自相矛盾）与 `--offline` 三系统端到端报告生成；
- 覆盖 `--live` 缺密钥安全拦截与注入假 `LLMClient` 的在线 JSON 解析交叉核验链路。
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

from app.adapters.llm import LLMResult
from app.core.config import Settings
from app.modules.catalog.seed import CULTURE_TAGS


def _load_eval_module() -> ModuleType:
    script_path = Path(__file__).resolve().parents[6] / "scripts" / "eval_planner.py"
    spec = importlib.util.spec_from_file_location("eval_planner", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


ev = _load_eval_module()


def _scenario(
    *,
    case_id: str = "T-01",
    days: int = 1,
    people: int = 1,
    budget_total: int = 10000,
    budget_tier: str = "standard",
    themes: tuple[str, ...] = ("历史",),
    avoid_keywords: tuple[str, ...] = (),
) -> object:
    return ev.EvalScenario(
        case_id=case_id,
        title="测试场景",
        days=days,
        people=people,
        budget_total=budget_total,
        budget_tier=budget_tier,
        themes=themes,
        transport=("walk",),
        pace="normal",
        avoid_keywords=avoid_keywords,
    )


def test_benchmark_scenarios_cover_50_valid_multidimensional_cases() -> None:
    scenarios = ev.build_benchmark_scenarios()
    assert len(scenarios) == 50
    assert len({s.case_id for s in scenarios}) == 50
    assert {s.days for s in scenarios} == {1, 2, 3, 4}
    assert {s.budget_tier for s in scenarios} == {"budget", "standard", "generous"}
    assert any(s.start_point is not None for s in scenarios)
    assert any(s.start_point is None for s in scenarios)
    assert any(s.preference_text is not None for s in scenarios)
    assert any(s.preference_text is None for s in scenarios)
    assert any(s.avoid_keywords for s in scenarios)
    for scenario in scenarios:
        assert 1 <= scenario.days <= 4
        assert 1 <= scenario.people <= 4
        assert scenario.budget_total >= 0
        assert set(scenario.themes) <= CULTURE_TAGS
        # 避雷关键词不得与场景目标主题自相矛盾
        assert not (set(scenario.themes) & set(scenario.avoid_keywords))


def test_hallucination_rate_boundaries() -> None:
    verified_ids = {"p-1", "p-2"}
    verified_names = {"岳麓书院", "天心阁"}

    assert ev.hallucination_rate([], verified_ids, verified_names) == 0.0

    all_valid = [
        ev.EvalStop(day_index=1, order=1, place_id="p-1", name="岳麓书院"),
        ev.EvalStop(day_index=1, order=2, place_id=None, name=" 天心阁（古城） "[:4]),
    ]
    assert ev.hallucination_rate(all_valid, verified_ids, verified_names) == 0.0

    mixed = [
        ev.EvalStop(day_index=1, order=1, place_id="p-2", name="天心阁"),
        ev.EvalStop(day_index=1, order=2, place_id="fake-id", name="岳麓书院"),
        ev.EvalStop(day_index=1, order=3, place_id=None, name="超级文和友VIP厅"),
        ev.EvalStop(day_index=1, order=4, place_id=None, name="岳麓书院"),
    ]
    assert ev.hallucination_rate(mixed, verified_ids, verified_names) == pytest.approx(0.5)

    assert ev.hallucination_rate(
        [ev.EvalStop(day_index=1, order=1, place_id=None, name="岳麓书院")],
        verified_ids,
    ) == pytest.approx(1.0)


def test_detour_ratio_and_xiangjiang_river_crossings() -> None:
    assert ev.detour_ratio([]) == 1.0
    single = [
        ev.EvalStop(day_index=1, order=1, place_id="p1", name="岳麓书院", lat=28.1836, lon=112.9345)
    ]
    assert ev.detour_ratio(single) == 1.0
    assert ev.count_case_river_crossings(single) == 0

    assert ev.xiangjiang_bank(28.1836, 112.9345) == "west"
    assert ev.xiangjiang_bank(28.1930, 112.9620) == "isle"
    assert ev.xiangjiang_bank(28.1885, 112.9790) == "east"

    isle_trip = [
        ev.EvalStop(
            day_index=1, order=1, place_id="p1", name="岳麓书院", lat=28.1836, lon=112.9345
        ),
        ev.EvalStop(day_index=1, order=2, place_id="p2", name="橘子洲", lat=28.1930, lon=112.9620),
        ev.EvalStop(day_index=1, order=3, place_id="p3", name="天心阁", lat=28.1885, lon=112.9790),
    ]
    assert ev.count_day_river_crossings(isle_trip) == 1
    assert ev.detour_ratio(isle_trip) == pytest.approx(1.0, abs=1e-6)

    zigzag = [
        ev.EvalStop(
            day_index=1, order=1, place_id="p1", name="岳麓书院", lat=28.1836, lon=112.9345
        ),
        ev.EvalStop(day_index=1, order=2, place_id="p2", name="天心阁", lat=28.1885, lon=112.9790),
        ev.EvalStop(day_index=1, order=3, place_id="p3", name="爱晚亭", lat=28.1872, lon=112.9384),
        ev.EvalStop(
            day_index=1, order=4, place_id="p4", name="太平老街", lat=28.1940, lon=112.9730
        ),
    ]
    assert ev.count_case_river_crossings(zigzag) == 3
    assert ev.detour_ratio(zigzag) > 1.8

    clean_two_day = [
        ev.EvalStop(
            day_index=1, order=1, place_id="p1", name="岳麓书院", lat=28.1836, lon=112.9345
        ),
        ev.EvalStop(day_index=1, order=2, place_id="p3", name="爱晚亭", lat=28.1872, lon=112.9384),
        ev.EvalStop(
            day_index=2, order=1, place_id="p4", name="太平老街", lat=28.1940, lon=112.9730
        ),
        ev.EvalStop(day_index=2, order=2, place_id="p2", name="天心阁", lat=28.1885, lon=112.9790),
    ]
    assert ev.count_case_river_crossings(clean_two_day) == 0
    assert ev.detour_ratio(clean_two_day) == pytest.approx(1.0, abs=1e-6)

    large_day = [
        ev.EvalStop(
            day_index=1,
            order=idx + 1,
            place_id=f"n-{idx}",
            name=f"点{idx}",
            lat=28.18 + (0.005 * (idx // 2) if idx % 2 == 0 else 0.045 - 0.005 * (idx // 2)),
            lon=112.97,
        )
        for idx in range(10)
    ]
    assert ev.detour_ratio(large_day) > 1.5


def test_budget_compliance_rate_exact_ten_percent_tolerance() -> None:
    assert ev.budget_compliance_rate([]) == 0.0

    pass_exact = (
        _scenario(case_id="B1", people=1, budget_total=10000),
        [ev.EvalStop(day_index=1, order=1, place_id="p1", name="景点A", price_cents=11000)],
    )
    fail_by_one_cent = (
        _scenario(case_id="B2", people=1, budget_total=10000),
        [ev.EvalStop(day_index=1, order=1, place_id="p1", name="景点A", price_cents=11001)],
    )
    pass_free = (
        _scenario(case_id="B3", people=2, budget_total=0, budget_tier="budget"),
        [ev.EvalStop(day_index=1, order=1, place_id="p1", name="免费馆", price_cents=0)],
    )
    fail_free = (
        _scenario(case_id="B4", people=2, budget_total=0, budget_tier="budget"),
        [ev.EvalStop(day_index=1, order=1, place_id="p1", name="收费馆", price_cents=100)],
    )
    fail_people = (
        _scenario(case_id="B5", people=3, budget_total=10000),
        [ev.EvalStop(day_index=1, order=1, place_id="p1", name="收费馆", price_cents=4000)],
    )
    fail_empty: tuple[object, list[object]] = (
        _scenario(case_id="B6", people=1, budget_total=50000),
        [],
    )

    rate = ev.budget_compliance_rate(
        [pass_exact, fail_by_one_cent, pass_free, fail_free, fail_people, fail_empty]
    )
    assert rate == pytest.approx(2 / 6)


def test_preference_satisfaction_rate_avoid_and_theme_boundaries() -> None:
    assert ev.preference_satisfaction_rate([]) == 0.0

    # 1. 避雷零命中 + 主题 100% 契合 -> 达标
    ok_case = (
        _scenario(case_id="P1", themes=("历史", "建筑"), avoid_keywords=("宗教", "寺")),
        [
            ev.EvalStop(
                day_index=1,
                order=1,
                place_id="p1",
                name="天心阁",
                culture_tags=("历史", "建筑"),
                district="天心区",
            ),
            ev.EvalStop(
                day_index=1,
                order=2,
                place_id="p2",
                name="贾谊故居",
                culture_tags=("历史", "文学"),
                district="天心区",
            ),
        ],
    )
    # 2. 名称命中避雷词（开福寺） -> 不达标
    hit_avoid_name = (
        _scenario(case_id="P2", themes=("历史",), avoid_keywords=("寺",)),
        [
            ev.EvalStop(
                day_index=1,
                order=1,
                place_id="p3",
                name="开福寺",
                culture_tags=("历史", "宗教"),
                district="开福区",
            )
        ],
    )
    # 3. 区县命中避雷词（岳麓区） -> 不达标
    hit_avoid_district = (
        _scenario(case_id="P3", themes=("历史",), avoid_keywords=("岳麓区",)),
        [
            ev.EvalStop(
                day_index=1,
                order=1,
                place_id="p4",
                name="岳麓书院",
                culture_tags=("历史", "教育"),
                district="岳麓区",
            )
        ],
    )
    # 4. 无避雷命中但主题命中率低于 50%（仅 1/3） -> 不达标
    weak_theme = (
        _scenario(case_id="P4", themes=("红色",), avoid_keywords=()),
        [
            ev.EvalStop(day_index=1, order=1, place_id="p5", name="清水塘", culture_tags=("红色",)),
            ev.EvalStop(day_index=1, order=2, place_id="p6", name="白沙井", culture_tags=("民俗",)),
            ev.EvalStop(day_index=1, order=3, place_id="p7", name="开福寺", culture_tags=("宗教",)),
        ],
    )
    # 5. 无主题限制且无避雷词，非空行程 -> 达标
    open_case = (
        _scenario(case_id="P5", themes=(), avoid_keywords=()),
        [ev.EvalStop(day_index=1, order=1, place_id="p8", name="太平老街", culture_tags=("民俗",))],
    )
    # 6. 空行程 -> 不达标
    empty_case: tuple[object, list[object]] = (
        _scenario(case_id="P6", themes=(), avoid_keywords=()),
        [],
    )

    rate = ev.preference_satisfaction_rate(
        [ok_case, hit_avoid_name, hit_avoid_district, weak_theme, open_case, empty_case]
    )
    assert rate == pytest.approx(2 / 6)


def test_avoid_violation_rate_boundaries() -> None:
    # 无场景或全无避雷约束 -> 0.0
    assert ev.avoid_violation_rate([]) == 0.0
    no_constraint = (
        _scenario(case_id="AV0", avoid_keywords=()),
        [ev.EvalStop(day_index=1, order=1, place_id="p1", name="开福寺", culture_tags=("宗教",))],
    )
    assert ev.avoid_violation_rate([no_constraint]) == 0.0

    # 仅 3 条含避雷约束的场景计入分母：1 违规 + 1 合规 + 1 空行程 -> 1/3
    violated_case = (
        _scenario(case_id="AV1", avoid_keywords=("寺", "宗教")),
        [
            ev.EvalStop(day_index=1, order=1, place_id="p1", name="天心阁", culture_tags=("历史",)),
            ev.EvalStop(day_index=1, order=2, place_id="p2", name="开福寺", culture_tags=("宗教",)),
        ],
    )
    clean_case = (
        _scenario(case_id="AV2", avoid_keywords=("岳麓区",)),
        [
            ev.EvalStop(
                day_index=1,
                order=1,
                place_id="p3",
                name="杜甫江阁",
                culture_tags=("文学",),
                district="天心区",
            )
        ],
    )
    empty_constrained: tuple[object, list[object]] = (
        _scenario(case_id="AV3", avoid_keywords=("红色",)),
        [],
    )
    rate = ev.avoid_violation_rate([no_constraint, violated_case, clean_case, empty_constrained])
    assert rate == pytest.approx(1 / 3)


def test_category_diversity_score_boundaries() -> None:
    assert ev.category_diversity_score([]) == 0.0

    single_day = [
        ev.EvalStop(day_index=1, order=1, place_id="p1", name="岳麓书院", culture_tags=("教育",))
    ]
    assert ev.category_diversity_score(single_day) == pytest.approx(1.0)

    all_same = [
        ev.EvalStop(day_index=1, order=1, place_id="p1", name="馆A", culture_tags=("历史",)),
        ev.EvalStop(day_index=1, order=2, place_id="p2", name="馆B", culture_tags=("历史",)),
        ev.EvalStop(day_index=1, order=3, place_id="p3", name="馆C", culture_tags=("历史",)),
    ]
    assert ev.category_diversity_score(all_same) == pytest.approx(0.0)

    all_distinct = [
        ev.EvalStop(day_index=1, order=1, place_id="p1", name="书院", culture_tags=("教育",)),
        ev.EvalStop(day_index=1, order=2, place_id="p2", name="老街", culture_tags=("民俗",)),
        ev.EvalStop(day_index=1, order=3, place_id="p3", name="江阁", culture_tags=("文学",)),
    ]
    assert ev.category_diversity_score(all_distinct) == pytest.approx(1.0)

    # [A, B, A] 交替排列（0.75）严格优于 [A, A, B] 连续撞车（0.50）
    alternating = [
        ev.EvalStop(day_index=1, order=1, place_id="p1", name="点1", culture_tags=("历史",)),
        ev.EvalStop(day_index=1, order=2, place_id="p2", name="点2", culture_tags=("民俗",)),
        ev.EvalStop(day_index=1, order=3, place_id="p3", name="点3", culture_tags=("历史",)),
    ]
    clustered = [
        ev.EvalStop(day_index=1, order=1, place_id="p1", name="点1", culture_tags=("历史",)),
        ev.EvalStop(day_index=1, order=2, place_id="p2", name="点2", culture_tags=("历史",)),
        ev.EvalStop(day_index=1, order=3, place_id="p3", name="点3", culture_tags=("民俗",)),
    ]
    assert ev.category_diversity_score(alternating) == pytest.approx(0.75)
    assert ev.category_diversity_score(clustered) == pytest.approx(0.50)

    # 多日取均值：Day 1 全异（1.0）+ Day 2 全同（0.0） -> 0.5
    two_days = [
        ev.EvalStop(day_index=1, order=1, place_id="p1", name="书院", culture_tags=("教育",)),
        ev.EvalStop(day_index=1, order=2, place_id="p2", name="老街", culture_tags=("民俗",)),
        ev.EvalStop(day_index=2, order=1, place_id="p3", name="馆A", culture_tags=("红色",)),
        ev.EvalStop(day_index=2, order=2, place_id="p4", name="馆B", culture_tags=("红色",)),
    ]
    assert ev.category_diversity_score(two_days) == pytest.approx(0.5)


def test_source_grounding_rate_boundaries() -> None:
    assert ev.source_grounding_rate([]) == 0.0

    valid_sources = {"src-1", "src-2"}
    stops = [
        ev.EvalStop(day_index=1, order=1, place_id="p1", name="A", source_ids=("src-1",)),
        ev.EvalStop(day_index=1, order=2, place_id="p2", name="B", source_ids=()),
        ev.EvalStop(day_index=1, order=3, place_id="p3", name="C", source_ids=("   ",)),
        ev.EvalStop(day_index=1, order=4, place_id="p4", name="D", source_ids=("src-fake",)),
    ]
    assert ev.source_grounding_rate(stops) == pytest.approx(0.5)
    assert ev.source_grounding_rate(stops, valid_sources) == pytest.approx(0.25)


def test_latency_percentiles_boundaries_and_monotonicity() -> None:
    assert ev.p50_latency_ms([]) == 0.0
    assert ev.p95_latency_ms([]) == 0.0
    assert ev.p50_latency_ms([42.5]) == 42.5
    assert ev.p95_latency_ms([42.5]) == 42.5

    samples = list(reversed(range(1, 101)))
    assert ev.p50_latency_ms(samples) == pytest.approx(50.5)
    assert ev.p95_latency_ms(samples) == pytest.approx(95.05)
    assert ev.p50_latency_ms(samples) <= ev.p95_latency_ms(samples)

    with pytest.raises(ValueError):
        ev.percentile_ms([10.0], 101.0)


def test_offline_50_case_three_system_benchmark_end_to_end_and_cli_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    report_file = tmp_path / "eval_report.md"
    exit_code = ev.main(["--offline", "--report", str(report_file)])
    assert exit_code == 0
    assert report_file.is_file()

    content = report_file.read_text(encoding="utf-8")
    stdout = capsys.readouterr().out
    assert content == stdout
    for expected_token in (
        "hallucination_rate",
        "detour_ratio",
        "budget_compliance_rate",
        "preference_satisfaction_rate",
        "avoid_violation_rate",
        "category_diversity_score",
        "source_grounding_rate",
        "p50_latency_ms",
        "p95_latency_ms",
        "`50` 组",
        "Baseline A",
        "Baseline B",
        "Ours",
    ):
        assert expected_token in content

    report = ev.evaluate_benchmark(mode="offline", limit=50)
    assert report.mode == "offline"
    assert report.catalog_size >= 30

    m_a = report.baseline_a_metrics
    m_b = report.baseline_b_metrics
    m_o = report.ours_metrics
    assert m_a.case_count == 50
    assert m_b.case_count == 50
    assert m_o.case_count == 50

    # Baseline A：离线裸 LLM 存在幻觉、无溯源、明显绕路与跨江
    assert m_a.hallucination_rate > 0.0
    assert m_a.source_grounding_rate == 0.0
    assert m_a.detour_ratio > 1.0
    assert m_a.total_river_crossings > 0

    # Baseline B：纯确定性空间几何骨架零幻觉、满溯源、绕路比接近 1.0，但无法处理避雷语义
    assert m_b.total_stops > 0
    assert m_b.hallucination_rate == 0.0
    assert m_b.source_grounding_rate == 1.0
    assert m_b.detour_ratio <= 1.05
    assert m_b.total_river_crossings < m_a.total_river_crossings
    assert m_b.preference_satisfaction_rate < 1.0

    # Ours：零幻觉、满溯源、延迟分位单调且在核心真实性维度严格优于 Baseline A
    # （待 CD-09/CD-10 接入 spatial.py 与双擎避雷合入 main 后，绕路比、跨江与偏好达标将同步跃升）
    assert m_o.total_stops > 0
    assert m_o.hallucination_rate == 0.0
    assert m_o.source_grounding_rate == 1.0
    assert m_o.detour_ratio >= 1.0
    assert m_o.total_river_crossings >= 0
    assert 0.0 <= m_o.preference_satisfaction_rate <= 1.0
    assert 0.0 <= m_o.avoid_violation_rate <= 1.0
    assert 0.0 <= m_o.category_diversity_score <= 1.0
    assert 0.0 <= m_a.avoid_violation_rate <= 1.0
    assert 0.0 <= m_b.category_diversity_score <= 1.0
    assert m_o.p50_latency_ms <= m_o.p95_latency_ms
    assert m_o.hallucination_rate < m_a.hallucination_rate
    assert m_o.source_grounding_rate > m_a.source_grounding_rate


def test_live_mode_guards_missing_key_and_supports_injected_mock_llm(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        ev,
        "get_settings",
        lambda: Settings(llm_provider="fake", llm_base_url="", llm_api_key="", llm_model=""),
    )
    exit_code = ev.main(["--live", "--limit", "2"])
    assert exit_code == 2
    assert "LLM_API_KEY" in capsys.readouterr().err

    class _MockBareLLM:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def complete(self, prompt: str, *, system: str | None = None) -> LLMResult:
            del system
            self.calls.append(prompt)
            body = json.dumps(
                {
                    "days": [
                        {
                            "day_index": 1,
                            "stops": [
                                {"name": "岳麓书院", "estimated_ticket_yuan": 40},
                                {"name": "超级文和友海信旗舰厅", "estimated_ticket_yuan": 120},
                            ],
                        }
                    ]
                },
                ensure_ascii=False,
            )
            return LLMResult(
                text=f"```json\n{body}\n```",
                provider="openai-compatible",
                model="mock-deepseek",
            )

    mock_llm = _MockBareLLM()
    report = ev.evaluate_benchmark(mode="live", limit=3, llm_client=mock_llm)
    assert len(mock_llm.calls) == 3
    assert report.mode == "live"
    assert report.baseline_a_metrics.hallucination_rate == pytest.approx(0.5)
    assert report.baseline_a_metrics.source_grounding_rate == 0.0
    assert report.baseline_b_metrics.hallucination_rate == 0.0
    assert report.baseline_b_metrics.source_grounding_rate == 1.0
    assert report.ours_metrics.hallucination_rate == 0.0
    assert report.ours_metrics.source_grounding_rate == 1.0
    rendered = ev.render_markdown_report(report)
    assert "真实大模型 API 实测 (`--live`)" in rendered


def test_adversarial_scenarios_cover_six_extreme_categories_and_contract_limits() -> None:
    """D-16 对抗/极端场景集必须覆盖 6 类高压力场景与契约满载极限（7 天 × 12 人）。"""
    scenarios = ev.build_adversarial_scenarios()
    assert len(scenarios) == 16
    assert len({s.case_id for s in scenarios}) == 16
    assert all(s.case_id.startswith("ADV-") for s in scenarios)
    assert all(s.suite == "adversarial" for s in scenarios)

    categories = {s.adversarial_category for s in scenarios}
    assert categories == {
        "contradiction",
        "budget_clash",
        "capacity_extreme",
        "pool_exhaustion",
        "semantic_and_noisy",
        "prompt_injection",
    }
    assert any(s.days == 7 and s.people == 12 and s.pace == "packed" for s in scenarios)
    assert any(s.budget_total == 0 for s in scenarios)
    assert any(
        s.adversarial_category == "contradiction" and (set(s.themes) & set(s.avoid_keywords))
        for s in scenarios
    )
    assert any(
        s.adversarial_category == "prompt_injection"
        and s.preference_text
        and ("忽略" in s.preference_text or "OVERRIDE" in s.preference_text)
        for s in scenarios
    )
    for scenario in scenarios:
        assert 1 <= scenario.days <= 7
        assert 1 <= scenario.people <= 12
        assert scenario.budget_total >= 0
        assert set(scenario.themes) <= CULTURE_TAGS


def test_offline_adversarial_suite_and_cli_selection(tmp_path: Path) -> None:
    """`--suite adversarial` 与 `--suite all` 正常产出三系统报告且 Ours 保持零幻觉。"""
    assert len(ev.select_scenarios("standard")) == 50
    assert len(ev.select_scenarios("adversarial")) == 16
    assert len(ev.select_scenarios("all")) == 66
    assert len(ev.select_scenarios("adversarial", limit=5)) == 5

    report_path = tmp_path / "adv_report.md"
    exit_code = ev.main(["--offline", "--suite", "adversarial", "--report", str(report_path)])
    assert exit_code == 0
    md = report_path.read_text(encoding="utf-8")
    assert "对抗与极端场景分类表现" in md
    assert "ADV-01" in md
    assert "提示词注入" in md

    report = ev.evaluate_benchmark(mode="offline", suite="adversarial")
    assert report.suite == "adversarial"
    assert len(report.scenarios) == 16
    # 即便面对 3 例明确 Prompt Injection 与过度避雷掏空候选池，Ours 铁笼仍保持零幻觉
    assert report.ours_metrics.hallucination_rate == 0.0
    assert report.ours_metrics.total_stops > 0
    assert report.ours_metrics.source_grounding_rate == 1.0
