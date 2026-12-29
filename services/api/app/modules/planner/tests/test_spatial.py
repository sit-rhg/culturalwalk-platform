"""CD-08 验收测试：行程空间几何引擎 spatial.py（防跨江聚类 + 2-opt 顺路 + RouteLeg 挂载）。"""

from __future__ import annotations

from app.adapters.geo import FakeMapProvider
from app.modules.planner.agents.base import Candidate
from app.modules.planner.spatial import (
    SpatialStop,
    build_spatial_skeleton,
    choose_leg_mode,
    optimize_day_order,
    path_distance_meters,
    two_opt_open_path,
    xiangjiang_bank,
)


def _cand(place_id: str, name: str, lat: float | None, lon: float | None) -> Candidate:
    return Candidate(place_id=place_id, name=name, lat=lat, lon=lon)


def test_changsha_west_and_east_banks_are_separated_without_cross_river_backtracking() -> None:
    """长沙河西 3 点 + 河东 3 点双日规划：河西与河东必须干净分属不同天，零同日跨湘江往返。"""
    west_ids = {"yuelu", "aiwan", "juzizhou"}
    east_ids = {"tianxin", "jiandu", "baisha"}

    # 故意交错输入河西与河东点位，检验聚类能否自动纠偏
    interleaved = [
        _cand("yuelu", "岳麓书院", 28.1812, 112.9389),
        _cand("tianxin", "天心阁", 28.1850, 112.9820),
        _cand("aiwan", "爱晚亭", 28.1825, 112.9362),
        _cand("jiandu", "长沙简牍博物馆", 28.1879, 112.9813),
        _cand("juzizhou", "橘子洲头", 28.1760, 112.9610),
        _cand("baisha", "白沙古井", 28.1815, 112.9789),
    ]

    stops = build_spatial_skeleton(
        interleaved,
        days=2,
        per_day=3,
        transport_modes=("walk", "metro"),
        map_provider=FakeMapProvider(),
    )

    assert len(stops) == 6
    assert all(isinstance(s, SpatialStop) for s in stops)

    day1_ids = {s.candidate.place_id for s in stops if s.day_index == 1}
    day2_ids = {s.candidate.place_id for s in stops if s.day_index == 2}
    assert {frozenset(day1_ids), frozenset(day2_ids)} == {
        frozenset(west_ids),
        frozenset(east_ids),
    }

    # 无起点时每天第 1 站 leg_from_prev=None，第 2/3 站均有真实起止 RouteLeg
    for day in (1, 2):
        day_stops = [s for s in stops if s.day_index == day]
        assert [s.order for s in day_stops] == [1, 2, 3]
        assert day_stops[0].leg_from_prev is None
        for idx in (1, 2):
            leg = day_stops[idx].leg_from_prev
            assert leg is not None
            assert leg.from_name == day_stops[idx - 1].candidate.name
            assert leg.to_name == day_stops[idx].candidate.name
            assert leg.distance_m > 0
            assert leg.duration_minutes >= 1


def test_two_opt_strictly_shortens_crossed_four_point_sequence() -> None:
    """故意构造 8 字交叉的 4 点序列，断言 2-opt 与 optimize_day_order 严格缩短总球面距离。"""
    # 沿南北向依次为 A -> B -> C -> D，但故意输入交叉折返序 A -> C -> B -> D
    a = _cand("p-a", "北站", 28.2200, 112.9700)
    b = _cand("p-b", "中北站", 28.2050, 112.9720)
    c = _cand("p-c", "中南站", 28.1900, 112.9710)
    d = _cand("p-d", "南站", 28.1750, 112.9730)

    crossed = [a, c, b, d]
    before_m = path_distance_meters(crossed)
    after_two_opt = two_opt_open_path(crossed)
    after_opt = optimize_day_order(crossed)

    assert path_distance_meters(after_two_opt) < before_m
    assert path_distance_meters(after_opt) < before_m
    assert [p.place_id for p in after_opt] in (
        ["p-a", "p-b", "p-c", "p-d"],
        ["p-d", "p-c", "p-b", "p-a"],
    )


def test_start_point_anchors_day1_cluster_and_populates_first_leg() -> None:
    """指定河东起点（五一广场）时，河东簇必须排在 Day 1，且首站挂载起点→首站 RouteLeg。"""
    candidates = [
        _cand("yuelu", "岳麓书院", 28.1812, 112.9389),
        _cand("aiwan", "爱晚亭", 28.1825, 112.9362),
        _cand("tianxin", "天心阁", 28.1850, 112.9820),
        _cand("taiping", "太平老街", 28.1940, 112.9740),
    ]
    wuyi_start = (28.1955, 112.9765, "五一广场地铁站")

    stops = build_spatial_skeleton(
        candidates,
        days=2,
        per_day=2,
        transport_modes=("walk", "metro"),
        start_point=wuyi_start,
        map_provider=FakeMapProvider(),
    )

    day1 = [s for s in stops if s.day_index == 1]
    day2 = [s for s in stops if s.day_index == 2]
    assert {s.candidate.place_id for s in day1} == {"taiping", "tianxin"}
    assert day1[0].candidate.place_id == "taiping"  # 距五一广场最近
    assert day1[0].leg_from_prev is not None
    assert day1[0].leg_from_prev.from_name == "五一广场地铁站"
    assert day1[0].leg_from_prev.to_name == "太平老街"
    assert day1[0].leg_from_prev.mode == "walk"
    assert day2[0].leg_from_prev is None  # Day 2 无起点锚定


def test_choose_leg_mode_selects_walk_short_and_transit_long() -> None:
    assert choose_leg_mode(800.0, ("walk", "metro", "taxi")) == "walk"
    assert choose_leg_mode(2200.0, ("walk", "bike", "metro")) == "bike"
    assert choose_leg_mode(4500.0, ("walk", "metro", "taxi")) == "metro"
    assert choose_leg_mode(4500.0, ("walk",)) == "walk"
    assert choose_leg_mode(4500.0, ()) == "walk"


def test_edge_cases_and_strict_determinism() -> None:
    """空输入、单点、缺坐标点位、重复点位均安全，多次调用输出 100% 幂等一致。"""
    assert build_spatial_skeleton([], days=2, per_day=3) == []
    assert build_spatial_skeleton([_cand("a", "岳麓书院", 28.18, 112.94)], days=0) == []

    single = build_spatial_skeleton(
        [_cand("a", "岳麓书院", 28.1812, 112.9389)],
        days=2,
        per_day=3,
        map_provider=FakeMapProvider(),
    )
    assert len(single) == 1
    assert single[0].day_index == 1 and single[0].order == 1
    assert single[0].leg_from_prev is None

    # 含缺坐标点与重复 place_id：安全去重且不崩溃
    mixed = [
        _cand("p1", "岳麓书院", 28.1812, 112.9389),
        _cand("p1", "岳麓书院重复", 28.1812, 112.9389),
        _cand("p2", "无坐标老茶馆", None, None),
        _cand("p3", "天心阁", 28.1850, 112.9820),
        _cand("p4", "太平老街", 28.1940, 112.9740),
    ]
    run1 = build_spatial_skeleton(
        mixed, days=2, per_day=3, transport_modes=("walk", "metro"), map_provider=FakeMapProvider()
    )
    run2 = build_spatial_skeleton(
        mixed, days=2, per_day=3, transport_modes=("walk", "metro"), map_provider=FakeMapProvider()
    )
    assert run1 == run2
    assert len(run1) == 4
    no_geo = next(s for s in run1 if s.candidate.place_id == "p2")
    assert no_geo.leg_from_prev is None


def test_riverside_close_points_resist_cross_river_clustering() -> None:
    """临江东西两岸点位虽直线近距（~2km），但跨湘江惩罚必须将其按东西岸 cleanly 分天。"""
    west_ids = {"w-north", "w-mid", "w-south"}
    east_ids = {"e-north", "e-mid", "e-south"}

    # 故意拉大南北跨度（~7km）并缩小东西跨江距离（~2.2km）：纯球面聚类会把北侧东西岸拼成一天
    candidates = [
        _cand("w-north", "河西北站", 28.2180, 112.9500),
        _cand("e-north", "河东北站", 28.2180, 112.9760),
        _cand("w-mid", "河西中站", 28.1850, 112.9480),
        _cand("e-mid", "河东中站", 28.1850, 112.9740),
        _cand("w-south", "河西南站", 28.1480, 112.9420),
        _cand("e-south", "河东南站", 28.1480, 112.9720),
    ]

    stops = build_spatial_skeleton(
        candidates,
        days=2,
        per_day=3,
        transport_modes=("walk", "metro"),
        map_provider=FakeMapProvider(),
    )

    day1_ids = {s.candidate.place_id for s in stops if s.day_index == 1}
    day2_ids = {s.candidate.place_id for s in stops if s.day_index == 2}
    assert {frozenset(day1_ids), frozenset(day2_ids)} == {
        frozenset(west_ids),
        frozenset(east_ids),
    }


def test_single_day_mixed_banks_avoids_back_and_forth_crossing() -> None:
    """单日必含东西岸混合点时，排序应把同岸点连走（最多跨江 1 次），避免 W -> E -> W 往返折返。"""
    w_north = _cand("w-north", "河西北", 28.2140, 112.9520)
    e_mid = _cand("e-mid", "河东中", 28.1960, 112.9700)
    w_south = _cand("w-south", "河西南", 28.1780, 112.9520)

    ordered = optimize_day_order([w_north, e_mid, w_south])
    banks = [xiangjiang_bank(p.lat or 0.0, p.lon or 0.0) for p in ordered]
    crossings = sum(
        1
        for a, b in zip(banks, banks[1:], strict=False)
        if a in ("west", "east") and b in ("west", "east") and a != b
    )
    assert crossings == 1
    assert ordered[1].place_id in ("w-north", "w-south")


def test_xiangjiang_bank_classification_and_non_changsha_safety() -> None:
    """长沙河西/橘子洲/河东判定准确；非长沙坐标返回 None，保持多城零副作用。"""
    assert xiangjiang_bank(28.1812, 112.9389) == "west"  # 岳麓书院
    assert xiangjiang_bank(28.1760, 112.9610) == "isle"  # 橘子洲头
    assert xiangjiang_bank(28.1850, 112.9820) == "east"  # 天心阁
    assert xiangjiang_bank(39.9042, 116.4074) is None  # 北京
    assert xiangjiang_bank(32.0603, 118.7969) is None  # 南京
