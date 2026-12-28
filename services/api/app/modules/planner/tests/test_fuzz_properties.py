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
from hypothesis import given, settings
from hypothesis import strategies as st

from app.adapters.geo import FakeMapProvider
from app.modules.planner.agents.base import Candidate
from app.modules.planner.pricing import parse_price_cents, summarize
from app.modules.planner.spatial import (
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
def test_hypothesis_two_opt_never_worsens_and_is_idempotent(
    stops: list[Candidate],
    anchor: tuple[float, float] | None,
) -> None:
    optimized = two_opt_open_path(stops, anchor=anchor)
    assert len(optimized) == len(stops)
    assert {c.place_id for c in optimized} == {c.place_id for c in stops}
    before_m = path_distance_meters(stops, anchor=anchor)
    after_m = path_distance_meters(optimized, anchor=anchor)
    assert after_m <= before_m + 1e-6
    second_pass = two_opt_open_path(optimized, anchor=anchor)
    assert [c.place_id for c in second_pass] == [c.place_id for c in optimized]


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
