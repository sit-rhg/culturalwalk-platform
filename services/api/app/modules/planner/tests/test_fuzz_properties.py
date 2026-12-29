# D-16：Hypothesis 属性压测与 pricing 边界回归测试
"""用属性测试（Property-Based Testing）把纯逻辑模块从“干净安全区”拉进随机与极端脏数据压力下：

1. `pricing.py`：
   - 非货币量词（`2932块麻石`、`12块碑刻`、`100元代瓷器`、`1998元旦`）绝不误判为门票；
   - 条件/人群优待免票（`成人门票30元，65岁以上老人免费`、`门票40元（儿童免票）`）与
     非入园免费服务（`免费停车`、`免费讲解`）绝不覆盖真实成人票价；
   - 随机合法价格与区间经 `parse_price_cents` / `summarize` 满足无负值、下限不超上限、
     人数线性缩放与缺失项独立计数等不变量。
2. `spatial.py`：
   - 随机长沙/极限坐标拓扑下满足点数守恒、无重复、单日容量不越界、100% 确定性、
     2-opt 单调不劣化，以及同坐标重合/全缺坐标/7 天×4 站满载边界不崩溃。
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st

from app.adapters.geo import FakeMapProvider
from app.modules.planner.agents.base import Candidate, PlanContext
from app.modules.planner.agents.verifier import UNVERIFIED, VERIFIED, VerifierAgent
from app.modules.planner.place_facts import ClaimView
from app.modules.planner.pricing import (
    CostTotal,
    PriceQuote,
    parse_price_cents,
    quote_from_claims,
    summarize,
)
from app.modules.planner.spatial import (
    _order_cost_meters,
    build_spatial_skeleton,
    choose_leg_mode,
    path_distance_meters,
    two_opt_open_path,
)

# ---------------------------------------------------------------------------
# 一、pricing.py 边界漏洞定向回归（先红后绿）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "纪念塔由2932块麻石砌成，高58.6米",
        "馆内珍藏历代石碑50块，另有牌匾3块",
        "明代城墙残段存青砖120块",
        "馆藏100元代青花瓷与30元朝铜器",
        "该馆于1998元旦正式对外开放",
        "历史修缮共耗资500000元",
        "景区提供免费停车和免费寄存服务",
        "馆内提供免费讲解与免费WiFi",
        "65岁以上老人免费参观，具体票价请咨询景区",
        "身高1.2米以下儿童免票",
        "优惠减免 -30 元",
    ],
)
def test_parse_price_cents_rejects_non_ticket_numbers_and_amenities(text: str) -> None:
    """非门票数量词、年代词、工程造价与非入园免费服务一律返回 None，不得编造票价。"""
    assert parse_price_cents(text) is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("成人门票 30 元，65岁以上老人免费", (3000, 3000)),
        ("门票 40 元（儿童免票，学生半价）", (4000, 4000)),
        ("全票 50 元，1.2米以下儿童及现役军人免费参观", (5000, 5000)),
        ("门票 60 元，残疾人、离休干部免票", (6000, 6000)),
        ("门票 30–60 元，65周岁以上长者免费开放", (3000, 6000)),
        ("门票 40 元，馆内提供免费讲解和免费停车", (4000, 4000)),
        ("门票 45 块", (4500, 4500)),
        ("票价 30-60 块", (3000, 6000)),
        ("人均 35 块钱", (3500, 3500)),
        ("免费开放（原价 60 元）", (0, 0)),
        ("隆平水稻博物馆于2019年9月27日正式开馆，免费面向公众开放", (0, 0)),
        ("对社会大众永久免费开放", (0, 0)),
    ],
)
def test_parse_price_cents_handles_conditional_free_and_colloquial_yuan(
    text: str,
    expected: tuple[int, int],
) -> None:
    """部分人群免票/免费配套不得把收费景点误判成 0 元；全场免费仍优先返回 (0, 0)。"""
    assert parse_price_cents(text) == expected


# ---------------------------------------------------------------------------
# 二、pricing.py Hypothesis 属性压测
# ---------------------------------------------------------------------------

_NON_MONEY_NOUNS = st.sampled_from(
    ("麻石", "青砖", "石碑", "牌匾", "碑刻", "木板", "琉璃瓦", "展板", "石雕", "墓砖", "汉简")
)
_ERA_SUFFIXES = st.sampled_from(("代瓷器", "朝铜器", "旦开馆", "宵灯会", "年重建"))
_BENEFICIARIES = st.sampled_from(
    (
        "65岁以上老人",
        "70周岁以上长者",
        "1.2米以下儿童",
        "身高1.4米以下小孩",
        "现役军人",
        "残疾人",
        "残障人士",
        "烈属",
        "未成年人",
    )
)
_FREE_AMENITIES = st.sampled_from(("免费停车", "免费讲解", "免费寄存", "免费WiFi", "免费热水"))


@settings(max_examples=120, deadline=None)
@given(
    count=st.integers(min_value=1, max_value=99999),
    noun=_NON_MONEY_NOUNS,
)
def test_hypothesis_physical_kuai_nouns_never_parse_as_price(count: int, noun: str) -> None:
    text = f"古建筑保存有{count}块{noun}，具有较高文物价值"
    assert parse_price_cents(text) is None


@settings(max_examples=80, deadline=None)
@given(
    num=st.integers(min_value=1, max_value=3000),
    suffix=_ERA_SUFFIXES,
)
def test_hypothesis_non_currency_yuan_compounds_never_parse_as_price(
    num: int,
    suffix: str,
) -> None:
    text = f"馆内展出{num}元{suffix}相关史料"
    assert parse_price_cents(text) is None


@settings(max_examples=150, deadline=None)
@given(
    low=st.integers(min_value=1, max_value=500),
    high=st.integers(min_value=1, max_value=500),
    beneficiary=_BENEFICIARIES,
    amenity=_FREE_AMENITIES,
    sep=st.sampled_from(("-", "–", "~", "至", "到")),
)
def test_hypothesis_paid_ticket_not_zeroed_by_conditional_free_or_amenity(
    low: int,
    high: int,
    beneficiary: str,
    amenity: str,
    sep: str,
) -> None:
    text = f"成人门票 {low}{sep}{high} 元（{beneficiary}免票），另提供{amenity}"
    parsed = parse_price_cents(text)
    assert parsed == (min(low, high) * 100, max(low, high) * 100)


@settings(max_examples=150, deadline=None)
@given(raw=st.text(max_size=120))
def test_hypothesis_parse_price_cents_never_crashes_or_inverts_bounds(raw: str) -> None:
    parsed = parse_price_cents(raw)
    if parsed is not None:
        low, high = parsed
        assert isinstance(low, int) and isinstance(high, int)
        assert 0 <= low <= high


@dataclass(frozen=True)
class _FakePricedItem:
    price_min: int | None
    price_max: int | None


@settings(max_examples=120, deadline=None)
@given(
    items=st.lists(
        st.one_of(
            st.just(_FakePricedItem(None, None)),
            st.tuples(
                st.integers(min_value=0, max_value=20000),
                st.integers(min_value=0, max_value=20000),
            ).map(lambda pair: _FakePricedItem(min(pair), max(pair))),
        ),
        max_size=28,
    ),
    people=st.integers(min_value=1, max_value=12),
)
def test_hypothesis_summarize_invariants(
    items: list[_FakePricedItem],
    people: int,
) -> None:
    total = summarize(items, people=people)
    expected_unknown = sum(1 for item in items if item.price_min is None or item.price_max is None)
    assert total.unknown_count == expected_unknown
    assert 0 <= total.min_total <= total.max_total
    single = summarize(items, people=1)
    assert total.min_total == single.min_total * people
    assert total.max_total == single.max_total * people


# ---------------------------------------------------------------------------
# 三、spatial.py Hypothesis 属性压测与极端几何拓扑
# ---------------------------------------------------------------------------

_CHANGSHA_LAT = st.floats(min_value=27.85, max_value=28.55, allow_nan=False, allow_infinity=False)
_CHANGSHA_LON = st.floats(min_value=112.10, max_value=113.85, allow_nan=False, allow_infinity=False)
_VALID_MODES_SET = frozenset({"walk", "metro", "bus", "taxi", "bike"})


def _make_geo_candidate(idx: int, lat: float | None, lon: float | None) -> Candidate:
    return Candidate(
        place_id=f"p-{idx:03d}",
        name=f"测试文化点位{idx}",
        district="岳麓区" if (lon is not None and lon < 112.96) else "芙蓉区",
        lat=lat,
        lon=lon,
        stay_minutes=90,
        source_ids=[f"src-{idx:03d}"],
    )


@st.composite
def _candidate_list_strategy(
    draw: st.DrawFn,
    *,
    min_size: int = 0,
    max_size: int = 24,
    allow_missing_coords: bool = True,
    allow_duplicate_ids: bool = False,
) -> list[Candidate]:
    size = draw(st.integers(min_value=min_size, max_value=max_size))
    result: list[Candidate] = []
    # 故意混入重合坐标池，压测零距离、共线与聚类退化情况
    shared_lat = draw(_CHANGSHA_LAT)
    shared_lon = draw(_CHANGSHA_LON)
    for i in range(size):
        pid_idx = draw(st.integers(min_value=0, max_value=max(0, i))) if allow_duplicate_ids else i
        coord_kind = draw(
            st.sampled_from(("normal", "normal", "normal", "coincident", "missing"))
            if allow_missing_coords
            else st.sampled_from(("normal", "normal", "normal", "coincident"))
        )
        if coord_kind == "missing":
            lat, lon = None, None
        elif coord_kind == "coincident":
            lat, lon = shared_lat, shared_lon
        else:
            lat = draw(_CHANGSHA_LAT)
            lon = draw(_CHANGSHA_LON)
        result.append(_make_geo_candidate(pid_idx, lat, lon))
    return result


@settings(max_examples=100, deadline=None)
@given(
    stops=_candidate_list_strategy(min_size=0, max_size=10, allow_missing_coords=False),
    anchor=st.one_of(st.none(), st.tuples(_CHANGSHA_LAT, _CHANGSHA_LON)),
)
@example(
    stops=[
        _make_geo_candidate(0, 28.2020, 112.9420),
        _make_geo_candidate(1, 28.1920, 112.9760),
        _make_geo_candidate(2, 28.1800, 112.9410),
    ],
    anchor=None,
)
def test_hypothesis_two_opt_never_worsens_and_is_idempotent(
    stops: list[Candidate],
    anchor: tuple[float, float] | None,
) -> None:
    """对齐 #315：2-opt 优化含跨湘江惩罚的 `_order_cost_meters`，必须单调不劣化且幂等。"""
    optimized = two_opt_open_path(stops, anchor=anchor)
    assert len(optimized) == len(stops)
    assert {c.place_id for c in optimized} == {c.place_id for c in stops}
    before_cost = _order_cost_meters(stops, anchor=anchor)
    after_cost = _order_cost_meters(optimized, anchor=anchor)
    assert after_cost <= before_cost + 1e-6
    second_pass = two_opt_open_path(optimized, anchor=anchor)
    assert [c.place_id for c in second_pass] == [c.place_id for c in optimized]


_EAST_BANK_LON = st.floats(
    min_value=112.985, max_value=113.20, allow_nan=False, allow_infinity=False
)


@settings(max_examples=80, deadline=None)
@given(
    coords=st.lists(st.tuples(_CHANGSHA_LAT, _EAST_BANK_LON), min_size=0, max_size=8),
    anchor=st.one_of(st.none(), st.tuples(_CHANGSHA_LAT, _EAST_BANK_LON)),
)
def test_hypothesis_two_opt_same_bank_never_worsens_pure_distance(
    coords: list[tuple[float, float]],
    anchor: tuple[float, float] | None,
) -> None:
    """纯同岸点集（跨江次数恒为 0）下，2-opt 必须对纯球面距离 `path_distance_meters` 单调不劣化。"""
    stops = [_make_geo_candidate(idx, lat, lon) for idx, (lat, lon) in enumerate(coords)]
    optimized = two_opt_open_path(stops, anchor=anchor)
    assert len(optimized) == len(stops)
    assert {c.place_id for c in optimized} == {c.place_id for c in stops}
    assert path_distance_meters(optimized, anchor=anchor) <= (
        path_distance_meters(stops, anchor=anchor) + 1e-6
    )


@settings(max_examples=100, deadline=None)
@given(
    candidates=_candidate_list_strategy(
        min_size=0,
        max_size=30,
        allow_missing_coords=True,
        allow_duplicate_ids=True,
    ),
    days=st.integers(min_value=1, max_value=7),
    per_day=st.integers(min_value=1, max_value=5),
    transport=st.lists(
        st.sampled_from(("walk", "metro", "bus", "taxi", "bike", "WALK", "unknown")),
        max_size=4,
    ),
    start_point=st.one_of(
        st.none(),
        st.tuples(_CHANGSHA_LAT, _CHANGSHA_LON, st.sampled_from(("五一广场", "", "岳麓山南门"))),
    ),
)
def test_hypothesis_build_spatial_skeleton_invariants(
    candidates: list[Candidate],
    days: int,
    per_day: int,
    transport: list[str],
    start_point: tuple[float, float, str] | None,
) -> None:
    provider = FakeMapProvider()
    skeleton_1 = build_spatial_skeleton(
        candidates,
        days=days,
        per_day=per_day,
        transport_modes=transport,
        start_point=start_point,
        map_provider=provider,
    )
    skeleton_2 = build_spatial_skeleton(
        candidates,
        days=days,
        per_day=per_day,
        transport_modes=transport,
        start_point=start_point,
        map_provider=provider,
    )

    # 100% 确定性：同输入多次执行逐站一致
    sig_1 = [(s.day_index, s.order, s.candidate.place_id) for s in skeleton_1]
    sig_2 = [(s.day_index, s.order, s.candidate.place_id) for s in skeleton_2]
    assert sig_1 == sig_2

    # 点数守恒与去重不越界
    unique_input_ids = list(dict.fromkeys(c.place_id for c in candidates))
    expected_count = min(len(unique_input_ids), days * per_day)
    assert len(skeleton_1) == expected_count
    output_ids = [s.candidate.place_id for s in skeleton_1]
    assert len(set(output_ids)) == len(output_ids)
    assert set(output_ids) <= set(unique_input_ids)

    # 每天编号连续、不超容量，且 RouteLeg 合法
    by_day: dict[int, list[int]] = {}
    for stop in skeleton_1:
        assert 1 <= stop.day_index <= days
        by_day.setdefault(stop.day_index, []).append(stop.order)
        if stop.candidate.lat is None or stop.candidate.lon is None:
            assert stop.leg_from_prev is None
        if stop.day_index == 1 and stop.order == 1 and start_point is None:
            assert stop.leg_from_prev is None
        if stop.leg_from_prev is not None:
            assert stop.leg_from_prev.distance_m >= 0
            assert stop.leg_from_prev.duration_minutes >= 0
            assert stop.leg_from_prev.mode in _VALID_MODES_SET

    if by_day:
        assert sorted(by_day) == list(range(1, len(by_day) + 1))
        for orders in by_day.values():
            assert len(orders) <= per_day
            assert orders == list(range(1, len(orders) + 1))


@settings(max_examples=120, deadline=None)
@given(
    distance_m=st.floats(min_value=0.0, max_value=200_000.0, allow_nan=False, allow_infinity=False),
    modes=st.lists(
        st.one_of(
            st.sampled_from(("walk", "metro", "bus", "taxi", "bike", " METRO ", "Bike")),
            st.text(max_size=12),
        ),
        max_size=6,
    ),
)
def test_hypothesis_choose_leg_mode_always_returns_valid_mode(
    distance_m: float,
    modes: list[str],
) -> None:
    chosen = choose_leg_mode(distance_m, modes)
    assert chosen in _VALID_MODES_SET
    cleaned_valid = {m.strip().lower() for m in modes if m.strip().lower() in _VALID_MODES_SET}
    if cleaned_valid:
        assert chosen in cleaned_valid
    else:
        assert chosen == "walk"


def test_spatial_extreme_full_contract_capacity_7_days_28_stops() -> None:
    """契约极限满载：7 天 × 4 站 = 28 站覆盖河西/江洲/河东/远郊，不崩不丢站。"""
    candidates = [
        _make_geo_candidate(
            idx,
            28.10 + (idx % 7) * 0.04,
            112.88 + (idx // 7) * 0.06,
        )
        for idx in range(28)
    ]
    skeleton = build_spatial_skeleton(
        candidates,
        days=7,
        per_day=4,
        transport_modes=("walk", "metro", "bus"),
        start_point=(28.1950, 112.9765, "五一广场"),
        map_provider=FakeMapProvider(),
    )
    assert len(skeleton) == 28
    assert {s.day_index for s in skeleton} == {1, 2, 3, 4, 5, 6, 7}
    assert all(sum(1 for s in skeleton if s.day_index == d) == 4 for d in range(1, 8))


def test_spatial_extreme_all_coincident_and_all_missing_coords() -> None:
    """极端退化：全部点重合同一坐标 / 全部点缺坐标，均不得除零、死循环或丢站。"""
    coincident = [_make_geo_candidate(i, 28.1950, 112.9765) for i in range(8)]
    skel_same = build_spatial_skeleton(
        coincident, days=3, per_day=3, map_provider=FakeMapProvider()
    )
    assert len(skel_same) == 8
    assert len({s.candidate.place_id for s in skel_same}) == 8

    missing = [_make_geo_candidate(i, None, None) for i in range(10)]
    skel_none = build_spatial_skeleton(missing, days=3, per_day=4, map_provider=FakeMapProvider())
    assert len(skel_none) == 10
    assert all(s.leg_from_prev is None for s in skel_none)


# ---------------------------------------------------------------------------
# 四、变异测试（Mutation Testing）揪出的弱断言补强用例
# ---------------------------------------------------------------------------


def test_pricing_mutation_killers_confidence_rank_ranges_and_quote_flags() -> None:
    """杀伤 pricing.py 变异盲区：可信度排序、区间上下限保留、known 标志与 CostTotal 默认值。"""
    # 1. likely 排在 verified 前面时，verified 仍必须胜出，且区间 (min, max) 完整保留
    verified_wins = quote_from_claims(
        [
            ClaimView(
                claim="门票 10–20 元", confidence="likely", source_urls=("https://l.example",)
            ),
            ClaimView(
                claim="门票 30–60 元",
                confidence="verified",
                source_urls=("https://v.example",),
                source_ids=("src-v",),
            ),
        ]
    )
    assert verified_wins.confidence == "verified"
    assert (verified_wins.min_cents, verified_wins.max_cents) == (3000, 6000)
    assert verified_wins.known is True
    assert verified_wins.pending is False

    # 2. unverified 排在 likely 前面时，likely 仍必须胜出
    likely_wins = quote_from_claims(
        [
            ClaimView(claim="门票 15–25 元", confidence="unverified"),
            ClaimView(claim="门票 35–55 元", confidence="likely"),
        ]
    )
    assert likely_wins.confidence == "likely"
    assert (likely_wins.min_cents, likely_wins.max_cents) == (3500, 5500)
    assert likely_wins.known is True

    # 3. 仅有 unverified 区间时，fallback 也必须完整保留 (min_cents, max_cents)
    untrusted_range = quote_from_claims([ClaimView(claim="门票 20–50 元", confidence="unverified")])
    assert untrusted_range.confidence == "unverified"
    assert (untrusted_range.min_cents, untrusted_range.max_cents) == (2000, 5000)
    assert untrusted_range.known is True

    # 4. PriceQuote.known 对单侧缺失必须返回 False
    assert PriceQuote(min_cents=1000, max_cents=None, confidence="verified").known is False
    assert PriceQuote(min_cents=None, max_cents=1000, confidence="verified").known is False

    # 5. 无票价提示词时：「元」区间仍可解析，裸「块」区间必须拒认
    assert parse_price_cents("淡旺季 30–60 元") == (3000, 6000)
    assert parse_price_cents("馆藏石碑 30-60 块") is None

    # 6. CostTotal 默认值与不可变约束
    default_total = CostTotal()
    assert (default_total.min_total, default_total.max_total, default_total.unknown_count) == (
        0,
        0,
        0,
    )
    with pytest.raises(AttributeError):
        default_total.min_total = 100  # type: ignore[misc]


def test_spatial_mutation_killers_boundaries_half_coords_and_anchor_two_opt() -> None:
    """杀伤 spatial.py 变异盲区：半缺坐标、1500m/3000m 切换点、0 天、2 站锚点与均衡分天。"""
    # 1. 半缺坐标（仅有 lat 或仅有 lon）不得触发 AssertionError，视为缺坐标且不建 leg
    half_coords = [
        _make_geo_candidate(0, 28.1836, None),
        _make_geo_candidate(1, None, 112.9765),
        _make_geo_candidate(2, 28.1950, 112.9765),
    ]
    skel_half = build_spatial_skeleton(
        half_coords, days=1, per_day=3, map_provider=FakeMapProvider()
    )
    assert len(skel_half) == 3
    by_id = {s.candidate.place_id: s for s in skel_half}
    assert by_id["p-000"].leg_from_prev is None
    assert by_id["p-001"].leg_from_prev is None

    # 2. 交通方式距离边界：1499.9m 步行、恰好 1500.0m 切骑行、5000.0m 切地铁
    modes = ("walk", "bike", "metro")
    assert choose_leg_mode(1499.9, modes) == "walk"
    assert choose_leg_mode(1500.0, modes) == "bike"
    assert choose_leg_mode(2999.9, modes) == "bike"
    assert choose_leg_mode(5000.0, modes) == "metro"

    # 3. days == 0 或 per_day == 0 必须安全返回空列表
    valid_cands = [_make_geo_candidate(i, 28.18 + i * 0.01, 112.95) for i in range(5)]
    assert build_spatial_skeleton(valid_cands, days=0, per_day=3) == []
    assert build_spatial_skeleton(valid_cands, days=2, per_day=0) == []

    # 4. 2 站带起点锚点时，two_opt_open_path 必须翻转 [远, 近] -> [近, 远]
    near = _make_geo_candidate(10, 28.1952, 112.9766)
    far = _make_geo_candidate(11, 28.2500, 112.9766)
    reordered = two_opt_open_path([far, near], anchor=(28.1950, 112.9765))
    assert [c.place_id for c in reordered] == [near.place_id, far.place_id]

    # 5. 不均匀分天容量：5 站分 3 天（per_day=3）必须均衡分成 [2, 2, 1]，不能挤成 [3, 2]
    skel_five = build_spatial_skeleton(
        valid_cands, days=3, per_day=3, map_provider=FakeMapProvider()
    )
    day_counts = sorted(
        (sum(1 for s in skel_five if s.day_index == d) for d in {s.day_index for s in skel_five}),
        reverse=True,
    )
    assert day_counts == [2, 2, 1]

    # 6. 不显式传 map_provider（None）时自动使用默认弹力 Provider 产出有效 RouteLeg
    skel_default_provider = build_spatial_skeleton(valid_cands[:2], days=1, per_day=2)
    assert len(skel_default_provider) == 2
    assert skel_default_provider[1].leg_from_prev is not None
    assert skel_default_provider[1].leg_from_prev.distance_m > 0


def test_verifier_agent_marks_verified_only_when_source_ids_present() -> None:
    """核对员直接单测：有 source_ids 标 verified，缺失或无来源一律标 unverified。"""
    ctx = PlanContext(
        city="长沙",
        days=1,
        people=2,
        budget_total=20000,
        candidates=[
            Candidate(place_id="p-src", name="岳麓书院", source_ids=["s-1"]),
            Candidate(place_id="p-nosrc", name="无出处点", source_ids=[]),
        ],
        schedule=[
            {"day_index": 1, "order": 1, "place_id": "p-src", "name": "岳麓书院"},
            {"day_index": 1, "order": 2, "place_id": "p-nosrc", "name": "无出处点"},
            {"day_index": 1, "order": 3, "place_id": "p-unknown", "name": "未知点"},
        ],
    )
    out = VerifierAgent().run(ctx)
    assert [
        (item["place_id"], item["confidence"], item["source_ids"]) for item in out.verified
    ] == [
        ("p-src", VERIFIED, ["s-1"]),
        ("p-nosrc", UNVERIFIED, []),
        ("p-unknown", UNVERIFIED, []),
    ]
