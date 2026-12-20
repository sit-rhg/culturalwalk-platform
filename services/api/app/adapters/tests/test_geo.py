"""CA-04 地理编码 Adapter 的验收用例（先写红，再实现）。

这里只测 Adapter 本身：不连数据库、不连外网。
高德/腾讯的真实 HTTP 细节故意不实现——docs/09 §9.2 写明「供应商坐标系尚未核验，
无法确认时禁止地理编码」，所以真实 Provider 在核验前必须 fail-closed，
本文件只验它确实关着，以及关掉之后 fake 仍然可用。
"""

from __future__ import annotations

import httpx
import pytest
from pydantic import ValidationError

from app.adapters.geo import (
    AXIS_SWAP_MESSAGE,
    Address,
    AmapProvider,
    FakeMapProvider,
    FallbackMapProvider,
    GeoPoint,
    MapProviderInvalidData,
    MapProviderUnavailable,
    PlaceCandidate,
    RouteLeg,
    gcj02_to_wgs84,
    get_map_provider,
    get_resilient_map_provider,
    haversine_meters,
    wgs84_to_gcj02,
)
from app.core.config import Settings


def test_fake_returns_fixed_coordinates_for_known_landmark() -> None:
    """单测靠 fake 拿固定坐标：岳麓书院的点必须是写死的那一个，不能随实现漂移。"""
    provider = FakeMapProvider()
    candidates = provider.geocode("岳麓书院", region="长沙")

    assert len(candidates) == 1
    candidate = candidates[0]
    assert candidate.name == "岳麓书院"
    assert candidate.point.lat == pytest.approx(28.1867)
    assert candidate.point.lon == pytest.approx(112.9510)
    assert candidate.point.crs == "OGC:CRS84"
    assert candidate.point.datum == "WGS84"
    assert candidate.provider == "fake"


def test_fake_does_not_invent_coordinates_for_unknown_query() -> None:
    """没收录的查询返回空列表，而不是编一个坐标——宁可让人工补，也不给假数据。"""
    assert FakeMapProvider().geocode("不存在的某某祠") == []


def test_fake_is_deterministic() -> None:
    provider = FakeMapProvider()
    first = provider.geocode("橘子洲")
    second = provider.geocode("橘子洲")
    assert first == second


def test_fake_reverse_geocode_returns_nearest_known_address() -> None:
    address = FakeMapProvider().reverse_geocode(28.1870, 112.9512)

    assert isinstance(address, Address)
    assert "岳麓书院" in address.formatted
    assert address.point.datum == "WGS84"


def test_fake_reverse_geocode_marks_unknown_area_as_approximate() -> None:
    """离所有已知点都很远时给近似地址，但 precision 必须诚实标成 approx。"""
    address = FakeMapProvider().reverse_geocode(31.2300, 121.4700)

    assert address.precision == "approx"
    assert "未收录" in address.formatted


def test_geopoint_rejects_lat_out_of_range() -> None:
    with pytest.raises(ValidationError):
        GeoPoint(lat=91.0, lon=112.0)


def test_geopoint_rejects_lon_out_of_range() -> None:
    with pytest.raises(ValidationError):
        GeoPoint(lat=28.0, lon=181.0)


def test_geopoint_rejects_non_wgs84_datum() -> None:
    """GCJ-02 的坐标不许冒充 WGS84：datum 只能是显式的 WGS84。"""
    with pytest.raises(ValidationError):
        # 故意传非法 datum：这正是本用例要证明会被拒绝的输入，类型检查也该拦。
        GeoPoint(lat=28.0, lon=112.0, datum="GCJ-02")  # type: ignore[arg-type]


def test_geopoint_rejects_unknown_crs() -> None:
    with pytest.raises(ValidationError):
        GeoPoint(lat=28.0, lon=112.0, crs="EPSG:4326")  # type: ignore[arg-type]


def test_geopoint_rejects_suspected_axis_swap() -> None:
    """长沙的经度在 111~114、纬度在 27~29；纬 112 / 经 28 几乎肯定是写反了。"""
    with pytest.raises(ValidationError, match=AXIS_SWAP_MESSAGE):
        GeoPoint(lat=112.95, lon=28.18)


def test_fallback_degrades_when_primary_is_unavailable() -> None:
    provider = FallbackMapProvider(
        primary=AmapProvider(api_key="", datum_verified=False),
        fallback=FakeMapProvider(),
    )

    candidates = provider.geocode("天心阁")

    assert [c.name for c in candidates] == ["天心阁"]
    assert provider.last_degraded is True


def test_fallback_recovers_after_primary_failure() -> None:
    """降级只作用于本次调用，下一次主 Provider 恢复就应立即用回主 Provider。"""
    flaky = _FlakyProvider(failures=1)
    provider = FallbackMapProvider(primary=flaky, fallback=FakeMapProvider())

    assert provider.geocode("橘子洲")
    assert provider.last_degraded is True
    assert provider.geocode("橘子洲")
    assert provider.last_degraded is False


def test_fallback_degrades_on_timeout() -> None:
    provider = FallbackMapProvider(primary=_TimingOutProvider(), fallback=FakeMapProvider())

    assert provider.geocode("太平老街")
    assert provider.last_degraded is True


def test_fallback_does_not_swallow_invalid_data() -> None:
    """坏数据不能靠降级掩盖：校验失败要继续往上抛，交给调用方决定。"""
    provider = FallbackMapProvider(primary=_CorruptProvider(), fallback=FakeMapProvider())

    with pytest.raises(MapProviderInvalidData):
        provider.geocode("天心阁")


def test_default_settings_builds_fake_provider() -> None:
    assert isinstance(get_map_provider(Settings(map_provider="fake")), FakeMapProvider)


def test_amap_is_disabled_until_datum_is_verified() -> None:
    """核验前接真实 Provider 就是编数据，必须 fail-closed 并给稳定错误码。"""
    with pytest.raises(MapProviderUnavailable) as excinfo:
        get_map_provider(Settings(map_provider="amap", map_api_key="dummy"))

    assert excinfo.value.code == "MAP_PROVIDER_UNAVAILABLE"
    assert excinfo.value.http_status == 503


def test_tencent_is_disabled_until_datum_is_verified() -> None:
    with pytest.raises(MapProviderUnavailable):
        get_map_provider(Settings(map_provider="tencent", map_api_key="dummy"))


def test_unknown_provider_name_is_rejected() -> None:
    with pytest.raises(MapProviderUnavailable):
        get_map_provider(Settings(map_provider="baidu"))


def test_candidate_precision_must_be_declared() -> None:
    """precision 缺省要显式落成 provider，不允许留 None 让上游猜。"""
    candidate = PlaceCandidate(
        name="测试点",
        point=GeoPoint(lat=28.0, lon=112.0),
        provider="fake",
    )
    assert candidate.precision == "provider"


class _FlakyProvider:
    """第一次抛 MAP_PROVIDER_UNAVAILABLE，之后恢复正常。"""

    name = "flaky"

    def __init__(self, failures: int) -> None:
        self._remaining = failures

    def geocode(self, query: str, *, region: str | None = None, timeout: float = 3.0):
        if self._remaining > 0:
            self._remaining -= 1
            raise MapProviderUnavailable("模拟供应商 503")
        return FakeMapProvider().geocode(query, region=region, timeout=timeout)

    def reverse_geocode(self, lat: float, lon: float, *, timeout: float = 3.0):
        return FakeMapProvider().reverse_geocode(lat, lon, timeout=timeout)


class _TimingOutProvider:
    name = "slow"

    def geocode(self, query: str, *, region: str | None = None, timeout: float = 3.0):
        raise TimeoutError("模拟供应商超时")

    def reverse_geocode(self, lat: float, lon: float, *, timeout: float = 3.0):
        raise TimeoutError("模拟供应商超时")


class _CorruptProvider:
    name = "corrupt"

    def geocode(self, query: str, *, region: str | None = None, timeout: float = 3.0):
        raise MapProviderInvalidData("供应商返回的坐标越界")

    def reverse_geocode(self, lat: float, lon: float, *, timeout: float = 3.0):
        raise MapProviderInvalidData("供应商返回的地址为空")


# ---------------------------------------------------------------- CD-03 新增测试


def test_wgs84_gcj02_roundtrip_precision_in_changsha() -> None:
    """长沙真实坐标 WGS84 ↔ GCJ-02 产生合理偏移且往返精度 < 2 米，境外原样返回。"""
    for wgs_lat, wgs_lon in ((28.1867, 112.9510), (28.1760, 112.9610)):
        gcj_lat, gcj_lon = wgs84_to_gcj02(wgs_lat, wgs_lon)
        shift_m = haversine_meters(wgs_lat, wgs_lon, gcj_lat, gcj_lon)
        assert 100.0 < shift_m < 800.0

        back_lat, back_lon = gcj02_to_wgs84(gcj_lat, gcj_lon)
        error_m = haversine_meters(wgs_lat, wgs_lon, back_lat, back_lon)
        assert error_m < 2.0

    # 境外坐标不偏移
    assert wgs84_to_gcj02(35.6812, 139.7671) == (35.6812, 139.7671)
    assert gcj02_to_wgs84(35.6812, 139.7671) == (35.6812, 139.7671)


def test_fake_route_leg_is_deterministic_and_modes_differ() -> None:
    provider = FakeMapProvider()
    taiping = GeoPoint(lat=28.1940, lon=112.9740)
    tianxin = GeoPoint(lat=28.1850, lon=112.9820)

    walk_leg = provider.route_leg(
        taiping, tianxin, origin_name="太平老街", destination_name="天心阁", mode="walk"
    )
    metro_leg = provider.route_leg(
        taiping, tianxin, origin_name="太平老街", destination_name="天心阁", mode="metro"
    )

    assert isinstance(walk_leg, RouteLeg)
    assert walk_leg.from_name == "太平老街"
    assert walk_leg.to_name == "天心阁"
    assert walk_leg.distance_m == metro_leg.distance_m
    assert walk_leg.duration_minutes > metro_leg.duration_minutes >= 1
    assert walk_leg.polyline == [(taiping.lat, taiping.lon), (tianxin.lat, tianxin.lon)]
    assert walk_leg.degraded is False
    assert "太平老街" in walk_leg.instruction and "天心阁" in walk_leg.instruction


def test_amap_geocode_reverse_geocode_and_lru_cache() -> None:
    """高德地理编码与反地理编码完成 GCJ-02↔WGS84 转换并命中进程内 LRU 缓存。"""
    yuelu_wgs = (28.1867, 112.9510)
    yuelu_gcj = wgs84_to_gcj02(*yuelu_wgs)
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path == "/v3/geocode/geo":
            return httpx.Response(
                200,
                json={
                    "status": "1",
                    "geocodes": [
                        {
                            "formatted_address": "湖南省长沙市岳麓区岳麓书院",
                            "district": "岳麓区",
                            "adcode": "430104",
                            "location": f"{yuelu_gcj[1]:.6f},{yuelu_gcj[0]:.6f}",
                        }
                    ],
                },
            )
        if request.url.path == "/v3/geocode/regeo":
            # 确认出网坐标已转为 GCJ-02（不等于原始 WGS84）
            sent_lon, sent_lat = (float(x) for x in request.url.params["location"].split(","))
            assert haversine_meters(sent_lat, sent_lon, yuelu_gcj[0], yuelu_gcj[1]) < 2.0
            return httpx.Response(
                200,
                json={
                    "status": "1",
                    "regeocode": {"formatted_address": "湖南省长沙市岳麓区麓山路273号"},
                },
            )
        if request.url.path == "/v3/place/text":
            return httpx.Response(
                200,
                json={
                    "status": "1",
                    "pois": [
                        {
                            "id": "B02DB001",
                            "name": "贾谊故居",
                            "address": [],  # 验证免疫高德空数组字段
                            "adname": "天心区",
                            "location": f"{yuelu_gcj[1]:.6f},{yuelu_gcj[0]:.6f}",
                        }
                    ],
                },
            )
        raise AssertionError(f"Unexpected path: {request.url.path}")

    provider = AmapProvider(
        api_key="test-amap-key-mock",
        datum_verified=True,
        transport=httpx.MockTransport(handler),
    )

    first = provider.geocode("岳麓书院", region="长沙")
    second = provider.geocode("岳麓书院", region="长沙")
    assert first == second
    assert len(first) == 1
    assert first[0].district == "岳麓区"
    assert first[0].point.datum == "WGS84"
    assert haversine_meters(first[0].point.lat, first[0].point.lon, *yuelu_wgs) < 2.0
    assert calls.count("/v3/geocode/geo") == 1  # 第二次命中缓存

    addr = provider.reverse_geocode(*yuelu_wgs)
    assert "麓山路" in addr.formatted
    assert addr.provider == "amap"

    pois = provider.search_places("贾谊故居", region="长沙")
    assert len(pois) == 1
    assert pois[0].address is None
    assert pois[0].district == "天心区"


def test_amap_walking_route_leg_downsamples_polyline_and_converts_to_wgs84() -> None:
    """步行路径抽稀至 <=64 点，并将所有折线坐标从 GCJ-02 逆算回 WGS84。"""
    origin = GeoPoint(lat=28.1940, lon=112.9740)
    dest = GeoPoint(lat=28.1900, lon=112.9760)
    orig_gcj = wgs84_to_gcj02(origin.lat, origin.lon)
    dest_gcj = wgs84_to_gcj02(dest.lat, dest.lon)

    # 构造 150 个 GCJ-02 折线点验证 <=64 抽稀
    raw_pts = [
        f"{orig_gcj[1] + (dest_gcj[1] - orig_gcj[1]) * i / 149:.6f},"
        f"{orig_gcj[0] + (dest_gcj[0] - orig_gcj[0]) * i / 149:.6f}"
        for i in range(150)
    ]
    polyline_str = ";".join(raw_pts)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v3/direction/walking"
        return httpx.Response(
            200,
            json={
                "status": "1",
                "route": {
                    "paths": [
                        {
                            "distance": "420",
                            "duration": "340",
                            "steps": [
                                {"road": "太平街", "polyline": polyline_str},
                                {"road": [], "polyline": ""},
                            ],
                        }
                    ]
                },
            },
        )

    provider = AmapProvider(
        api_key="test-amap-key-mock",
        datum_verified=True,
        transport=httpx.MockTransport(handler),
    )
    leg = provider.route_leg(
        origin, dest, origin_name="太平老街", destination_name="贾谊故居", mode="walk"
    )

    assert leg.distance_m == 420
    assert leg.duration_minutes == 6
    assert leg.degraded is False
    assert "沿太平街" in leg.instruction
    assert len(leg.polyline) == 64
    assert haversine_meters(*leg.polyline[0], origin.lat, origin.lon) < 2.0
    assert haversine_meters(*leg.polyline[-1], dest.lat, dest.lon) < 2.0


def test_amap_transit_bicycling_and_driving_route_leg() -> None:
    """分别验证地铁换乘、骑行 (v4) 与打车 (driving) 高德路径解析。"""
    juzizhou = GeoPoint(lat=28.1760, lon=112.9610)
    wuyi = GeoPoint(lat=28.1950, lon=112.9760)
    p1 = wgs84_to_gcj02(juzizhou.lat, juzizhou.lon)
    p2 = wgs84_to_gcj02(wuyi.lat, wuyi.lon)
    seg_poly = f"{p1[1]:.6f},{p1[0]:.6f};{p2[1]:.6f},{p2[0]:.6f}"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v3/direction/transit/integrated":
            return httpx.Response(
                200,
                json={
                    "status": "1",
                    "route": {
                        "transits": [
                            {
                                "distance": "3200",
                                "duration": "840",
                                "segments": [
                                    {
                                        "walking": {"steps": [{"polyline": seg_poly}]},
                                        "bus": {
                                            "buslines": [
                                                {
                                                    "name": "地铁2号线",
                                                    "departure_stop": {"name": "橘子洲站"},
                                                    "arrival_stop": {"name": "五一广场站"},
                                                    "polyline": seg_poly,
                                                }
                                            ]
                                        },
                                    }
                                ],
                            }
                        ]
                    },
                },
            )
        if request.url.path == "/v4/direction/bicycling":
            return httpx.Response(
                200,
                json={
                    "errcode": 0,
                    "data": {
                        "paths": [
                            {
                                "distance": "2800",
                                "duration": "720",
                                "steps": [{"road": "湘江中路", "polyline": seg_poly}],
                            }
                        ]
                    },
                },
            )
        if request.url.path == "/v3/direction/driving":
            return httpx.Response(
                200,
                json={
                    "status": "1",
                    "route": {
                        "paths": [
                            {
                                "distance": "3500",
                                "duration": "600",
                                "steps": [{"road": "橘子洲大桥", "polyline": seg_poly}],
                            }
                        ]
                    },
                },
            )
        raise AssertionError(f"Unexpected path: {request.url.path}")

    provider = AmapProvider(
        api_key="test-amap-key-mock",
        datum_verified=True,
        transport=httpx.MockTransport(handler),
    )

    metro_leg = provider.route_leg(
        juzizhou, wuyi, origin_name="橘子洲", destination_name="五一广场", mode="metro"
    )
    assert metro_leg.mode == "metro"
    assert metro_leg.distance_m == 3200
    assert metro_leg.duration_minutes == 14
    assert "地铁2号线（橘子洲站 → 五一广场站）" in metro_leg.instruction
    assert len(metro_leg.polyline) >= 2

    bike_leg = provider.route_leg(
        juzizhou, wuyi, origin_name="橘子洲", destination_name="五一广场", mode="bike"
    )
    assert bike_leg.mode == "bike"
    assert "沿湘江中路骑行" in bike_leg.instruction

    taxi_leg = provider.route_leg(
        juzizhou, wuyi, origin_name="橘子洲", destination_name="五一广场", mode="taxi"
    )
    assert taxi_leg.mode == "taxi"
    assert "沿橘子洲大桥打车" in taxi_leg.instruction


def test_fallback_route_leg_degrades_on_timeout_and_amap_error_status() -> None:
    """网络超时、高德 status=0 或未配 Key 时平滑降级并标记 degraded=True。"""
    origin = GeoPoint(lat=28.1867, lon=112.9510)
    dest = GeoPoint(lat=28.1760, lon=112.9610)

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("simulated timeout", request=request)

    timeout_fallback = FallbackMapProvider(
        primary=AmapProvider(
            api_key="test-amap-key-mock",
            datum_verified=True,
            transport=httpx.MockTransport(timeout_handler),
        ),
        fallback=FakeMapProvider(),
    )
    leg_timeout = timeout_fallback.route_leg(
        origin, dest, origin_name="岳麓书院", destination_name="橘子洲", mode="walk"
    )
    assert leg_timeout.degraded is True
    assert timeout_fallback.last_degraded is True
    assert leg_timeout.distance_m > 0

    def status_zero_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"status": "0", "info": "DAILY_QUERY_OVER_LIMIT"})

    error_fallback = FallbackMapProvider(
        primary=AmapProvider(
            api_key="test-amap-key-mock",
            datum_verified=True,
            transport=httpx.MockTransport(status_zero_handler),
        ),
        fallback=FakeMapProvider(),
    )
    leg_err = error_fallback.route_leg(
        origin, dest, origin_name="岳麓书院", destination_name="橘子洲", mode="walk"
    )
    assert leg_err.degraded is True
    assert error_fallback.last_degraded is True

    # 未配置 Key 时 get_resilient_map_provider 不崩且诚实标 degraded=True
    resilient = get_resilient_map_provider(Settings(map_provider="fake"))
    leg_resilient = resilient.route_leg(
        origin, dest, origin_name="岳麓书院", destination_name="橘子洲", mode="walk"
    )
    assert leg_resilient.degraded is True

    # 非法 JSON 属于坏数据，必须继续抛出 MapProviderInvalidData 不静默吞掉
    bad_json_fallback = FallbackMapProvider(
        primary=AmapProvider(
            api_key="test-amap-key-mock",
            datum_verified=True,
            transport=httpx.MockTransport(lambda _req: httpx.Response(200, text="not-json")),
        ),
        fallback=FakeMapProvider(),
    )
    with pytest.raises(MapProviderInvalidData):
        bad_json_fallback.route_leg(
            origin, dest, origin_name="岳麓书院", destination_name="橘子洲", mode="walk"
        )
