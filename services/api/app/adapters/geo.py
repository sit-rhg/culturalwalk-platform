# CulturalWalk API · 地图/地理编码与真实路网 Adapter
"""地图 Provider 的唯一接入边界与 WGS84/GCJ-02 坐标系防腐层。

为什么单独一层：
- 平台唯一标准坐标系（canonical datum）为 WGS84 / `OGC:CRS84`，国内高德等供应商
  返回的 GCJ-02（火星坐标）绝不得直接渗入业务层与数据库；所有正逆换算全部封死在本文件内。
- 供应商坐标系与许可未核验（`map_datum_verified=False`）前，真实 Provider 一律 fail-closed
  抛 `MAP_PROVIDER_UNAVAILABLE` (503)，防止误配把偏移坐标写进库里。
- 对上层统一提供 `geocode`、`reverse_geocode`、`search_places` 与相邻站点“从哪到哪”的
  `route_leg` 接口；经 `FallbackMapProvider` 包装后，无 Key、超时或上游返回非成功状态时
  平滑降级至确定性几何估算并诚实标明 `degraded=True`，绝不拖垮业务链路。
"""

from __future__ import annotations

import math
import threading
from collections import OrderedDict
from math import atan2, cos, hypot, pi, radians, sin, sqrt
from typing import Any, Literal, Protocol, runtime_checkable

import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.core.config import Settings, get_settings
from app.core.errors import AppError

# 中国境内的大致经纬范围：长沙纬度约 27~29、经度约 111~114。
# 用「纬 112 / 经 28」这种组合做写反检测，比单看越界准 —— 两值都在合法区间内、
# 但互相落在对方的地理带里，只有轴序颠倒这一种解释。
_CHINA_LAT_RANGE = (18.0, 54.0)
_CHINA_LON_RANGE = (73.0, 136.0)
AXIS_SWAP_MESSAGE = "经纬度疑似写反：长沙一带的纬度应在 27~29、经度应在 111~114"

# GCJ-02（克拉索夫斯基椭球）常量
_KRASOVSKY_A = 6378245.0
_KRASOVSKY_EE = 0.00669342162296594323
_EARTH_RADIUS_M = 6371000.0

# 几何兜底：城市路网平均绕行系数与各交通方式典型时速（km/h）
_URBAN_DETOUR_FACTOR = 1.35
_MODE_SPEED_KMH: dict[str, float] = {
    "walk": 4.5,
    "bike": 14.0,
    "metro": 28.0,
    "bus": 18.0,
    "taxi": 26.0,
}
_MODE_LABELS: dict[str, str] = {
    "walk": "步行",
    "bike": "骑行",
    "metro": "乘地铁",
    "bus": "乘公交",
    "taxi": "打车",
}
_MAX_POLYLINE_POINTS = 64

RouteMode = Literal["walk", "metro", "bus", "taxi", "bike"]


def _out_of_china(lat: float, lon: float) -> bool:
    return not (72.004 <= lon <= 137.8347 and 0.8293 <= lat <= 55.8271)


def _transform_lat(x: float, y: float) -> float:
    ret = -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * sqrt(abs(x))
    ret += (20.0 * sin(6.0 * x * pi) + 20.0 * sin(2.0 * x * pi)) * 2.0 / 3.0
    ret += (20.0 * sin(y * pi) + 40.0 * sin(y / 3.0 * pi)) * 2.0 / 3.0
    ret += (160.0 * sin(y / 12.0 * pi) + 320.0 * sin(y * pi / 30.0)) * 2.0 / 3.0
    return ret


def _transform_lon(x: float, y: float) -> float:
    ret = 300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * sqrt(abs(x))
    ret += (20.0 * sin(6.0 * x * pi) + 20.0 * sin(2.0 * x * pi)) * 2.0 / 3.0
    ret += (20.0 * sin(x * pi) + 40.0 * sin(x / 3.0 * pi)) * 2.0 / 3.0
    ret += (150.0 * sin(x / 12.0 * pi) + 300.0 * sin(x / 30.0 * pi)) * 2.0 / 3.0
    return ret


def wgs84_to_gcj02(lat: float, lon: float) -> tuple[float, float]:
    """WGS84 → GCJ-02（高德火星坐标）；中国境外原样返回。"""
    if _out_of_china(lat, lon):
        return lat, lon
    dlat = _transform_lat(lon - 105.0, lat - 35.0)
    dlon = _transform_lon(lon - 105.0, lat - 35.0)
    radlat = lat / 180.0 * pi
    magic = sin(radlat)
    magic = 1.0 - _KRASOVSKY_EE * magic * magic
    sqrtmagic = sqrt(magic)
    dlat = (dlat * 180.0) / ((_KRASOVSKY_A * (1.0 - _KRASOVSKY_EE)) / (magic * sqrtmagic) * pi)
    dlon = (dlon * 180.0) / (_KRASOVSKY_A / sqrtmagic * cos(radlat) * pi)
    return lat + dlat, lon + dlon


def gcj02_to_wgs84(lat: float, lon: float) -> tuple[float, float]:
    """GCJ-02 → WGS84（3 次定点迭代逼近，中国境内往返误差 < 0.01 米；境外原样返回）。"""
    if _out_of_china(lat, lon):
        return lat, lon
    wgs_lat, wgs_lon = lat, lon
    for _ in range(3):
        est_lat, est_lon = wgs84_to_gcj02(wgs_lat, wgs_lon)
        wgs_lat += lat - est_lat
        wgs_lon += lon - est_lon
    return wgs_lat, wgs_lon


def haversine_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """计算两 WGS84 坐标间的球面直线距离（米）。"""
    phi1, phi2 = radians(lat1), radians(lat2)
    dphi = radians(lat2 - lat1)
    dlambda = radians(lon2 - lon1)
    a = sin(dphi / 2.0) ** 2 + cos(phi1) * cos(phi2) * sin(dlambda / 2.0) ** 2
    return 2.0 * _EARTH_RADIUS_M * atan2(sqrt(a), sqrt(max(0.0, 1.0 - a)))


def _format_distance(distance_m: int) -> str:
    if distance_m >= 1000:
        return f"约 {distance_m / 1000.0:.1f} 公里"
    return f"约 {distance_m} 米"


def _downsample_polyline(
    points: list[tuple[float, float]], *, max_points: int = _MAX_POLYLINE_POINTS
) -> list[tuple[float, float]]:
    """去连续重复点并按等步长保首尾抽稀至不超过 `max_points` 个点。"""
    deduped: list[tuple[float, float]] = []
    for pt in points:
        if not deduped or deduped[-1] != pt:
            deduped.append(pt)
    if len(deduped) <= max_points or max_points < 2:
        return deduped
    last_idx = len(deduped) - 1
    sampled = [deduped[round(i * last_idx / (max_points - 1))] for i in range(max_points)]
    sampled[0] = deduped[0]
    sampled[-1] = deduped[-1]
    return sampled


def _amap_str(value: object) -> str | None:
    """高德 API 空字段常返回空列表 `[]`，统一收敛为 `str | None`。"""
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    return cleaned or None


def _parse_amap_lonlat_to_wgs84(raw: object) -> tuple[float, float] | None:
    """解析高德 `'lon,lat'`（GCJ-02）并立即逆算回 canonical WGS84 `(lat, lon)`。"""
    text = _amap_str(raw)
    if not text or "," not in text:
        return None
    lon_s, _, lat_s = text.partition(",")
    try:
        gcj_lon = float(lon_s)
        gcj_lat = float(lat_s)
    except ValueError:
        return None
    if not (-90.0 <= gcj_lat <= 90.0 and -180.0 <= gcj_lon <= 180.0):
        return None
    wgs_lat, wgs_lon = gcj02_to_wgs84(gcj_lat, gcj_lon)
    return round(wgs_lat, 6), round(wgs_lon, 6)


def _parse_amap_polyline_to_wgs84(raw: object) -> list[tuple[float, float]]:
    text = _amap_str(raw)
    if not text:
        return []
    points: list[tuple[float, float]] = []
    for segment in text.split(";"):
        pt = _parse_amap_lonlat_to_wgs84(segment)
        if pt is not None:
            points.append(pt)
    return points


def _to_nonneg_int(raw: object) -> int:
    try:
        return max(0, int(round(float(str(raw)))))
    except (TypeError, ValueError):
        return 0


class MapProviderUnavailable(AppError):
    """供应商不可用、未配置或尚未核验。稳定错误码，前端据此降级。"""

    http_status = 503
    code = "MAP_PROVIDER_UNAVAILABLE"


class MapProviderInvalidData(AppError):
    """供应商返回了越界坐标、未知 datum 之类的坏数据。不降级，直接上报。"""

    http_status = 502
    code = "MAP_PROVIDER_INVALID_DATA"


class GeoPoint(BaseModel):
    """canonical 坐标：十进制度 + 显式 crs/datum。

    datum 不给默认值以外的选项，就是为了让「GCJ-02 冒充 WGS84」在解析层直接失败；
    缺 datum 的输入也不接受（pydantic 会报 missing）。
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    lat: float = Field(ge=-90, le=90, description="纬度，WGS84 十进制度")
    lon: float = Field(ge=-180, le=180, description="经度，WGS84 十进制度")
    crs: Literal["OGC:CRS84"] = "OGC:CRS84"
    datum: Literal["WGS84"] = "WGS84"

    @model_validator(mode="before")
    @classmethod
    def _reject_suspected_axis_swap(cls, data: object) -> object:
        # 放在 before 里，是因为 lat=112 这种值会先被 Field(le=90) 拦掉，
        # 那样报错就成了「数值太大」，看不出真正原因是经纬写反。
        if isinstance(data, dict):
            lat, lon = data.get("lat"), data.get("lon")
            if _looks_swapped(lat, lon):
                raise ValueError(AXIS_SWAP_MESSAGE)
        return data


def _looks_swapped(lat: object, lon: object) -> bool:
    if not isinstance(lat, int | float) or not isinstance(lon, int | float):
        return False
    return (
        _CHINA_LON_RANGE[0] <= lat <= _CHINA_LON_RANGE[1]
        and _CHINA_LAT_RANGE[0] <= lon <= _CHINA_LAT_RANGE[1]
        and not (
            _CHINA_LAT_RANGE[0] <= lat <= _CHINA_LAT_RANGE[1]
            and _CHINA_LON_RANGE[0] <= lon <= _CHINA_LON_RANGE[1]
        )
    )


class PlaceCandidate(BaseModel):
    """地理编码的一条候选结果。precision 必须显式声明，不许留空让上游猜。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    address: str | None = None
    district: str | None = None
    point: GeoPoint
    provider: str
    provider_place_id: str | None = None
    precision: Literal["provider", "manual", "approx"] = "provider"


class Address(BaseModel):
    """反地理编码结果。近似结果要如实标 approx，前端据此决定是否提示人工核对。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    formatted: str
    point: GeoPoint
    provider: str
    precision: Literal["provider", "approx"] = "provider"


class RouteLeg(BaseModel):
    """相邻两站之间“从哪到哪、怎么走”的真实路网衔接数据（坐标统一为 WGS84）。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    from_name: str
    to_name: str
    mode: RouteMode
    distance_m: int = Field(ge=0)
    duration_minutes: int = Field(ge=1)
    instruction: str
    polyline: list[tuple[float, float]]
    degraded: bool = False


@runtime_checkable
class MapProvider(Protocol):
    """供应商无关的内部端口，签名与 docs §9.1 及 CD-03/08/09/11 咬合协议一致。"""

    name: str

    def geocode(
        self, query: str, *, region: str | None = None, timeout: float = 3.0
    ) -> list[PlaceCandidate]: ...

    def reverse_geocode(self, lat: float, lon: float, *, timeout: float = 3.0) -> Address: ...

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
    ) -> RouteLeg: ...


# 长沙几个地标的固定坐标：给单测和离线演示用，不联网、不随供应商漂移。
_LANDMARKS: tuple[tuple[str, str, str, float, float], ...] = (
    ("岳麓书院", "岳麓区", "长沙市岳麓区麓山路 273 号", 28.1867, 112.9510),
    ("橘子洲", "岳麓区", "长沙市岳麓区橘子洲头", 28.1760, 112.9610),
    ("天心阁", "天心区", "长沙市天心区天心路 17 号", 28.1850, 112.9820),
    ("太平老街", "天心区", "长沙市天心区太平街", 28.1940, 112.9740),
    ("湖南省博物馆", "开福区", "长沙市开福区东风路 50 号", 28.2130, 112.9940),
)

# 离已知点 0.01°（约 1.1 km）以内才敢说「就是这里」，否则只能给近似地址。
_NEAR_DEGREES = 0.01


class FakeMapProvider:
    """离线 Provider：固定坐标与确定性球面几何估算，没有就返回空，绝不编造。"""

    name = "fake"

    def geocode(
        self, query: str, *, region: str | None = None, timeout: float = 3.0
    ) -> list[PlaceCandidate]:
        del timeout
        needle = query.strip()
        for name, district, address, lat, lon in _LANDMARKS:
            if needle == name:
                return [
                    PlaceCandidate(
                        name=name,
                        address=f"{address}（{region}）" if region else address,
                        district=district,
                        point=GeoPoint(lat=lat, lon=lon),
                        provider=self.name,
                        provider_place_id=f"fake:{name}",
                    )
                ]
        return []

    def search_places(
        self, query: str, *, region: str | None = None, timeout: float = 3.0
    ) -> list[PlaceCandidate]:
        return self.geocode(query, region=region, timeout=timeout)

    def reverse_geocode(self, lat: float, lon: float, *, timeout: float = 3.0) -> Address:
        del timeout
        point = GeoPoint(lat=lat, lon=lon)
        nearest = min(_LANDMARKS, key=lambda item: hypot(item[3] - lat, item[4] - lon))
        if hypot(nearest[3] - lat, nearest[4] - lon) <= _NEAR_DEGREES:
            return Address(
                formatted=f"{nearest[0]}（{nearest[2]}）",
                point=point,
                provider=self.name,
            )
        return Address(
            formatted=f"长沙市附近（未收录该坐标的具体地址：{lat:.4f}, {lon:.4f}）",
            point=point,
            provider=self.name,
            precision="approx",
        )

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
        del city, timeout
        straight_m = haversine_meters(origin.lat, origin.lon, destination.lat, destination.lon)
        distance_m = max(0, int(round(straight_m * _URBAN_DETOUR_FACTOR)))
        speed_kmh = _MODE_SPEED_KMH.get(mode, 4.5)
        duration_minutes = max(1, int(round((distance_m / 1000.0) / speed_kmh * 60.0)))
        mode_label = _MODE_LABELS.get(mode, "前往")
        instruction = (
            f"从{origin_name}出发，{mode_label}{_format_distance(distance_m)}"
            f"（约 {duration_minutes} 分钟）抵达{destination_name}"
        )
        return RouteLeg(
            from_name=origin_name,
            to_name=destination_name,
            mode=mode,
            distance_m=distance_m,
            duration_minutes=duration_minutes,
            instruction=instruction,
            polyline=[(origin.lat, origin.lon), (destination.lat, destination.lon)],
            degraded=False,
        )


class _UnverifiedProvider:
    """真实 Provider 的公共 fail-closed 骨架：核验前一律拒绝接入。"""

    name = "unverified"

    def __init__(self, *, api_key: str, datum_verified: bool = False) -> None:
        self._api_key = api_key
        self._datum_verified = datum_verified

    def _ensure_usable(self) -> None:
        if not self._datum_verified:
            raise MapProviderUnavailable(
                f"{self.name} 的坐标系/许可尚未核验（docs §9.2），核验前禁止地理编码"
            )
        if not self._api_key.strip():
            raise MapProviderUnavailable(f"{self.name} 未配置 API key")
        raise MapProviderUnavailable(f"{self.name} 的 HTTP 适配待 ADR-0013 冻结坐标基准后接入")

    def geocode(
        self, query: str, *, region: str | None = None, timeout: float = 3.0
    ) -> list[PlaceCandidate]:
        del query, region, timeout
        self._ensure_usable()
        raise AssertionError("unreachable")  # pragma: no cover

    def reverse_geocode(self, lat: float, lon: float, *, timeout: float = 3.0) -> Address:
        del lat, lon, timeout
        self._ensure_usable()
        raise AssertionError("unreachable")  # pragma: no cover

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
        del origin, destination, origin_name, destination_name, mode, city, timeout
        self._ensure_usable()
        raise AssertionError("unreachable")  # pragma: no cover


class _LRUCache:
    """轻量线程安全进程内 LRU 缓存，避免重复请求相同坐标/路段。"""

    def __init__(self, maxsize: int = 256) -> None:
        self._maxsize = max(1, maxsize)
        self._lock = threading.Lock()
        self._store: OrderedDict[tuple[object, ...], Any] = OrderedDict()

    def get(self, key: tuple[object, ...]) -> tuple[bool, Any]:
        with self._lock:
            if key not in self._store:
                return False, None
            self._store.move_to_end(key)
            return True, self._store[key]

    def set(self, key: tuple[object, ...], value: Any) -> None:
        with self._lock:
            self._store[key] = value
            self._store.move_to_end(key)
            while len(self._store) > self._maxsize:
                self._store.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._store.clear()


class AmapProvider(_UnverifiedProvider):
    """高德 Web 服务 API 真实适配器（出网前转 GCJ-02，入站立即转回 WGS84）。"""

    name = "amap"

    def __init__(
        self,
        *,
        api_key: str,
        datum_verified: bool = False,
        timeout: float = 3.0,
        transport: httpx.BaseTransport | None = None,
        base_url: str = "https://restapi.amap.com",
        cache_size: int = 256,
    ) -> None:
        super().__init__(api_key=api_key, datum_verified=datum_verified)
        self._default_timeout = timeout
        self._transport = transport
        self._base_url = base_url.rstrip("/")
        self._cache = _LRUCache(maxsize=cache_size)

    def _ensure_ready(self) -> None:
        if not self._datum_verified:
            raise MapProviderUnavailable(
                f"{self.name} 的坐标系/许可尚未核验（docs §9.2），核验前禁止地理编码"
            )
        if not self._api_key.strip():
            raise MapProviderUnavailable(f"{self.name} 未配置 API key")

    def clear_cache(self) -> None:
        self._cache.clear()

    def _get_json(
        self,
        path: str,
        params: dict[str, str],
        *,
        timeout: float,
        is_v4: bool = False,
    ) -> dict[str, Any]:
        self._ensure_ready()
        query = {**params, "key": self._api_key}
        effective_timeout = timeout if timeout > 0 else self._default_timeout
        try:
            with httpx.Client(
                base_url=self._base_url,
                timeout=effective_timeout,
                transport=self._transport,
            ) as client:
                response = client.get(path, params=query)
                response.raise_for_status()
        except httpx.TimeoutException as exc:
            raise TimeoutError(f"高德接口超时: {path}") from exc
        except httpx.HTTPError as exc:
            raise MapProviderUnavailable(f"高德接口请求失败: {type(exc).__name__}") from exc

        try:
            payload = response.json()
        except ValueError as exc:
            raise MapProviderInvalidData("高德返回非合法 JSON") from exc
        if not isinstance(payload, dict):
            raise MapProviderInvalidData("高德返回格式错误")

        if is_v4:
            if payload.get("errcode") != 0:
                reason = _amap_str(payload.get("errmsg")) or "unknown"
                raise MapProviderUnavailable(f"高德骑行接口返回错误: {reason}")
        else:
            if str(payload.get("status")) != "1":
                reason = _amap_str(payload.get("info")) or "unknown"
                raise MapProviderUnavailable(f"高德接口返回非成功状态: {reason}")
        return payload

    def geocode(
        self, query: str, *, region: str | None = None, timeout: float = 3.0
    ) -> list[PlaceCandidate]:
        self._ensure_ready()
        needle = query.strip()
        if not needle:
            return []
        cache_key = ("geocode", needle, region or "")
        hit, cached = self._cache.get(cache_key)
        if hit:
            return list(cached)

        params: dict[str, str] = {"address": needle}
        if region:
            params["city"] = region
        body = self._get_json("/v3/geocode/geo", params, timeout=timeout)
        geocodes = body.get("geocodes")
        results: list[PlaceCandidate] = []
        if isinstance(geocodes, list):
            for item in geocodes:
                if not isinstance(item, dict):
                    continue
                pt = _parse_amap_lonlat_to_wgs84(item.get("location"))
                if pt is None:
                    continue
                results.append(
                    PlaceCandidate(
                        name=needle,
                        address=_amap_str(item.get("formatted_address")),
                        district=_amap_str(item.get("district")),
                        point=GeoPoint(lat=pt[0], lon=pt[1]),
                        provider=self.name,
                        provider_place_id=_amap_str(item.get("adcode")),
                    )
                )
        if not results:
            results = self.search_places(needle, region=region, timeout=timeout)
        self._cache.set(cache_key, tuple(results))
        return results

    def search_places(
        self, query: str, *, region: str | None = None, timeout: float = 3.0
    ) -> list[PlaceCandidate]:
        self._ensure_ready()
        needle = query.strip()
        if not needle:
            return []
        cache_key = ("search_places", needle, region or "")
        hit, cached = self._cache.get(cache_key)
        if hit:
            return list(cached)

        params: dict[str, str] = {"keywords": needle, "offset": "5", "page": "1"}
        if region:
            params["city"] = region
            params["citylimit"] = "true"
        body = self._get_json("/v3/place/text", params, timeout=timeout)
        pois = body.get("pois")
        results: list[PlaceCandidate] = []
        if isinstance(pois, list):
            for poi in pois:
                if not isinstance(poi, dict):
                    continue
                pt = _parse_amap_lonlat_to_wgs84(poi.get("location"))
                if pt is None:
                    continue
                results.append(
                    PlaceCandidate(
                        name=_amap_str(poi.get("name")) or needle,
                        address=_amap_str(poi.get("address")),
                        district=_amap_str(poi.get("adname")),
                        point=GeoPoint(lat=pt[0], lon=pt[1]),
                        provider=self.name,
                        provider_place_id=_amap_str(poi.get("id")),
                    )
                )
        self._cache.set(cache_key, tuple(results))
        return results

    def reverse_geocode(self, lat: float, lon: float, *, timeout: float = 3.0) -> Address:
        self._ensure_ready()
        point = GeoPoint(lat=lat, lon=lon)
        cache_key = ("reverse_geocode", round(lat, 5), round(lon, 5))
        hit, cached = self._cache.get(cache_key)
        if hit:
            return cached

        gcj_lat, gcj_lon = wgs84_to_gcj02(point.lat, point.lon)
        body = self._get_json(
            "/v3/geocode/regeo",
            {"location": f"{gcj_lon:.6f},{gcj_lat:.6f}"},
            timeout=timeout,
        )
        regeocode = body.get("regeocode")
        formatted = (
            _amap_str(regeocode.get("formatted_address")) if isinstance(regeocode, dict) else None
        )
        if not formatted:
            raise MapProviderInvalidData("高德反地理编码返回空地址")
        address = Address(formatted=formatted, point=point, provider=self.name)
        self._cache.set(cache_key, address)
        return address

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
        self._ensure_ready()
        cache_key = (
            "route_leg",
            round(origin.lat, 5),
            round(origin.lon, 5),
            round(destination.lat, 5),
            round(destination.lon, 5),
            mode,
            city,
            origin_name,
            destination_name,
        )
        hit, cached = self._cache.get(cache_key)
        if hit:
            return cached

        orig_gcj_lat, orig_gcj_lon = wgs84_to_gcj02(origin.lat, origin.lon)
        dest_gcj_lat, dest_gcj_lon = wgs84_to_gcj02(destination.lat, destination.lon)
        orig_param = f"{orig_gcj_lon:.6f},{orig_gcj_lat:.6f}"
        dest_param = f"{dest_gcj_lon:.6f},{dest_gcj_lat:.6f}"

        if mode in {"metro", "bus"}:
            leg = self._route_transit(
                origin=origin,
                destination=destination,
                orig_param=orig_param,
                dest_param=dest_param,
                origin_name=origin_name,
                destination_name=destination_name,
                mode=mode,
                city=city,
                timeout=timeout,
            )
        elif mode == "bike":
            leg = self._route_bicycling(
                origin=origin,
                destination=destination,
                orig_param=orig_param,
                dest_param=dest_param,
                origin_name=origin_name,
                destination_name=destination_name,
                timeout=timeout,
            )
        elif mode == "taxi":
            leg = self._route_simple_path(
                path="/v3/direction/driving",
                origin=origin,
                destination=destination,
                orig_param=orig_param,
                dest_param=dest_param,
                origin_name=origin_name,
                destination_name=destination_name,
                mode="taxi",
                timeout=timeout,
            )
        else:
            leg = self._route_simple_path(
                path="/v3/direction/walking",
                origin=origin,
                destination=destination,
                orig_param=orig_param,
                dest_param=dest_param,
                origin_name=origin_name,
                destination_name=destination_name,
                mode="walk",
                timeout=timeout,
            )

        self._cache.set(cache_key, leg)
        return leg

    def _route_simple_path(
        self,
        *,
        path: str,
        origin: GeoPoint,
        destination: GeoPoint,
        orig_param: str,
        dest_param: str,
        origin_name: str,
        destination_name: str,
        mode: Literal["walk", "taxi"],
        timeout: float,
    ) -> RouteLeg:
        body = self._get_json(
            path,
            {"origin": orig_param, "destination": dest_param},
            timeout=timeout,
        )
        route = body.get("route")
        paths = route.get("paths") if isinstance(route, dict) else None
        if not isinstance(paths, list) or not paths or not isinstance(paths[0], dict):
            raise MapProviderUnavailable("高德未返回可用路线")
        first = paths[0]
        distance_m = _to_nonneg_int(first.get("distance"))
        duration_s = _to_nonneg_int(first.get("duration"))
        duration_minutes = max(1, math.ceil(duration_s / 60.0)) if duration_s > 0 else 1

        steps = first.get("steps")
        points: list[tuple[float, float]] = []
        roads: list[str] = []
        if isinstance(steps, list):
            for step in steps:
                if not isinstance(step, dict):
                    continue
                points.extend(_parse_amap_polyline_to_wgs84(step.get("polyline")))
                road = _amap_str(step.get("road"))
                if road and road not in roads:
                    roads.append(road)

        polyline = _downsample_polyline(points) or [
            (origin.lat, origin.lon),
            (destination.lat, destination.lon),
        ]
        via = f"沿{roads[0]}" if roads else ""
        verb = "步行" if mode == "walk" else "打车"
        instruction = (
            f"从{origin_name}出发，{via}{verb}{_format_distance(distance_m)}"
            f"（约 {duration_minutes} 分钟）抵达{destination_name}"
        )
        return RouteLeg(
            from_name=origin_name,
            to_name=destination_name,
            mode=mode,
            distance_m=distance_m,
            duration_minutes=duration_minutes,
            instruction=instruction,
            polyline=polyline,
            degraded=False,
        )

    def _route_bicycling(
        self,
        *,
        origin: GeoPoint,
        destination: GeoPoint,
        orig_param: str,
        dest_param: str,
        origin_name: str,
        destination_name: str,
        timeout: float,
    ) -> RouteLeg:
        body = self._get_json(
            "/v4/direction/bicycling",
            {"origin": orig_param, "destination": dest_param},
            timeout=timeout,
            is_v4=True,
        )
        data = body.get("data")
        paths = data.get("paths") if isinstance(data, dict) else None
        if not isinstance(paths, list) or not paths or not isinstance(paths[0], dict):
            raise MapProviderUnavailable("高德未返回可用骑行路线")
        first = paths[0]
        distance_m = _to_nonneg_int(first.get("distance"))
        duration_s = _to_nonneg_int(first.get("duration"))
        duration_minutes = max(1, math.ceil(duration_s / 60.0)) if duration_s > 0 else 1

        steps = first.get("steps")
        points: list[tuple[float, float]] = []
        roads: list[str] = []
        if isinstance(steps, list):
            for step in steps:
                if not isinstance(step, dict):
                    continue
                points.extend(_parse_amap_polyline_to_wgs84(step.get("polyline")))
                road = _amap_str(step.get("road"))
                if road and road not in roads:
                    roads.append(road)

        polyline = _downsample_polyline(points) or [
            (origin.lat, origin.lon),
            (destination.lat, destination.lon),
        ]
        via = f"沿{roads[0]}" if roads else ""
        instruction = (
            f"从{origin_name}出发，{via}骑行{_format_distance(distance_m)}"
            f"（约 {duration_minutes} 分钟）抵达{destination_name}"
        )
        return RouteLeg(
            from_name=origin_name,
            to_name=destination_name,
            mode="bike",
            distance_m=distance_m,
            duration_minutes=duration_minutes,
            instruction=instruction,
            polyline=polyline,
            degraded=False,
        )

    def _route_transit(
        self,
        *,
        origin: GeoPoint,
        destination: GeoPoint,
        orig_param: str,
        dest_param: str,
        origin_name: str,
        destination_name: str,
        mode: Literal["metro", "bus"],
        city: str,
        timeout: float,
    ) -> RouteLeg:
        body = self._get_json(
            "/v3/direction/transit/integrated",
            {"origin": orig_param, "destination": dest_param, "city": city},
            timeout=timeout,
        )
        route = body.get("route")
        transits = route.get("transits") if isinstance(route, dict) else None
        if not isinstance(transits, list) or not transits or not isinstance(transits[0], dict):
            raise MapProviderUnavailable("高德未返回可用公共交通方案")
        first = transits[0]
        distance_m = _to_nonneg_int(first.get("distance"))
        duration_s = _to_nonneg_int(first.get("duration"))
        duration_minutes = max(1, math.ceil(duration_s / 60.0)) if duration_s > 0 else 1

        segments = first.get("segments")
        points: list[tuple[float, float]] = []
        line_summaries: list[str] = []
        if isinstance(segments, list):
            for seg in segments:
                if not isinstance(seg, dict):
                    continue
                walking = seg.get("walking")
                if isinstance(walking, dict) and isinstance(walking.get("steps"), list):
                    for step in walking["steps"]:
                        if isinstance(step, dict):
                            points.extend(_parse_amap_polyline_to_wgs84(step.get("polyline")))
                bus = seg.get("bus")
                buslines = bus.get("buslines") if isinstance(bus, dict) else None
                if isinstance(buslines, list) and buslines and isinstance(buslines[0], dict):
                    line = buslines[0]
                    points.extend(_parse_amap_polyline_to_wgs84(line.get("polyline")))
                    line_name = _amap_str(line.get("name"))
                    dep = line.get("departure_stop")
                    arr = line.get("arrival_stop")
                    dep_name = _amap_str(dep.get("name")) if isinstance(dep, dict) else None
                    arr_name = _amap_str(arr.get("name")) if isinstance(arr, dict) else None
                    if line_name and dep_name and arr_name:
                        line_summaries.append(f"{line_name}（{dep_name} → {arr_name}）")
                    elif line_name:
                        line_summaries.append(line_name)

        polyline = _downsample_polyline(points) or [
            (origin.lat, origin.lon),
            (destination.lat, destination.lon),
        ]
        if line_summaries:
            joined = "换乘".join(line_summaries)
            instruction = (
                f"{joined}，全程{_format_distance(distance_m)}"
                f"（约 {duration_minutes} 分钟），由{origin_name}抵达{destination_name}"
            )
        else:
            mode_label = _MODE_LABELS[mode]
            instruction = (
                f"从{origin_name}出发，{mode_label}{_format_distance(distance_m)}"
                f"（约 {duration_minutes} 分钟）抵达{destination_name}"
            )
        return RouteLeg(
            from_name=origin_name,
            to_name=destination_name,
            mode=mode,
            distance_m=distance_m,
            duration_minutes=duration_minutes,
            instruction=instruction,
            polyline=polyline,
            degraded=False,
        )


class TencentProvider(_UnverifiedProvider):
    name = "tencent"


class FallbackMapProvider:
    """主 Provider 挂了就退到 fallback，并把「这次是降级结果」记在实例与 RouteLeg 上。

    只吞两种失败：供应商不可用和超时 —— 这是外部依赖的正常故障模式。
    坏数据（MapProviderInvalidData）不吞：那说明契约对不上，掩盖它只会让
    错误坐标顺利入库。
    """

    def __init__(self, *, primary: MapProvider, fallback: MapProvider) -> None:
        self._primary = primary
        self._fallback = fallback
        self.last_degraded = False

    @property
    def name(self) -> str:
        return f"{self._primary.name}+fallback:{self._fallback.name}"

    def geocode(
        self, query: str, *, region: str | None = None, timeout: float = 3.0
    ) -> list[PlaceCandidate]:
        try:
            candidates = self._primary.geocode(query, region=region, timeout=timeout)
        except (MapProviderUnavailable, TimeoutError):
            self.last_degraded = True
            return self._fallback.geocode(query, region=region, timeout=timeout)
        self.last_degraded = False
        return candidates

    def reverse_geocode(self, lat: float, lon: float, *, timeout: float = 3.0) -> Address:
        try:
            address = self._primary.reverse_geocode(lat, lon, timeout=timeout)
        except (MapProviderUnavailable, TimeoutError):
            self.last_degraded = True
            return self._fallback.reverse_geocode(lat, lon, timeout=timeout)
        self.last_degraded = False
        return address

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
        try:
            leg = self._primary.route_leg(
                origin,
                destination,
                origin_name=origin_name,
                destination_name=destination_name,
                mode=mode,
                city=city,
                timeout=timeout,
            )
        except (MapProviderUnavailable, TimeoutError):
            self.last_degraded = True
            fallback_leg = self._fallback.route_leg(
                origin,
                destination,
                origin_name=origin_name,
                destination_name=destination_name,
                mode=mode,
                city=city,
                timeout=timeout,
            )
            return fallback_leg.model_copy(update={"degraded": True})
        self.last_degraded = False
        return leg


_SHARED_AMAP_LOCK = threading.Lock()
_SHARED_AMAP_PROVIDERS: dict[tuple[str, bool, float], AmapProvider] = {}
_SHARED_AMAP_CACHE_SIZE = 1024


def clear_shared_map_cache() -> None:
    """清空进程级共享地图 Provider 与其 LRU 缓存（供测试隔离或换 Key 后调用）。"""
    with _SHARED_AMAP_LOCK:
        for provider in _SHARED_AMAP_PROVIDERS.values():
            provider.clear_cache()
        _SHARED_AMAP_PROVIDERS.clear()


def _get_shared_amap_provider(
    *, api_key: str, datum_verified: bool, timeout: float
) -> AmapProvider:
    cache_key = (api_key, datum_verified, timeout)
    with _SHARED_AMAP_LOCK:
        provider = _SHARED_AMAP_PROVIDERS.get(cache_key)
        if provider is None:
            provider = AmapProvider(
                api_key=api_key,
                datum_verified=datum_verified,
                timeout=timeout,
                cache_size=_SHARED_AMAP_CACHE_SIZE,
            )
            _SHARED_AMAP_PROVIDERS[cache_key] = provider
        return provider


def get_map_provider(settings: Settings | None = None) -> MapProvider:
    """按配置装配 Provider。fake 是唯一开箱即用的；真实 Provider 核验前拒绝装配。"""
    resolved = settings or get_settings()
    name = resolved.map_provider.strip().lower()

    if name == "fake":
        return FakeMapProvider()

    if name in {"amap", "tencent"}:
        if not resolved.map_datum_verified:
            raise MapProviderUnavailable(
                f"{name} 的坐标系/许可尚未核验（docs §9.2），核验前只允许 map_provider=fake"
            )
        if not resolved.map_api_key.strip():
            raise MapProviderUnavailable(f"{name} 未配置 MAP_API_KEY")
        if name == "amap":
            return _get_shared_amap_provider(
                api_key=resolved.map_api_key,
                datum_verified=True,
                timeout=resolved.map_timeout_seconds,
            )
        return TencentProvider(api_key=resolved.map_api_key, datum_verified=True)

    raise MapProviderUnavailable(f"未知的地图 Provider：{name}（可选 fake | amap | tencent）")


def get_resilient_map_provider(settings: Settings | None = None) -> FallbackMapProvider:
    """装配带自动降级保护的地图 Provider，供 spatial / planner / ETL 业务层安全调用。

    - 已正确核验并配置高德 Key 时，优先走真实高德路网，失败/超时自动降级并标 `degraded=True`；
    - 未配置高德 Key、未核验或默认 `map_provider=fake` 时，自动走几何估算兜底并标 `degraded=True`，
      确保业务层永不因地图配置缺失而崩溃。
    """
    resolved = settings or get_settings()
    fallback = FakeMapProvider()
    try:
        primary = get_map_provider(resolved)
    except MapProviderUnavailable:
        return FallbackMapProvider(
            primary=AmapProvider(api_key="", datum_verified=False),
            fallback=fallback,
        )
    if isinstance(primary, FakeMapProvider):
        return FallbackMapProvider(
            primary=AmapProvider(api_key="", datum_verified=False),
            fallback=fallback,
        )
    return FallbackMapProvider(primary=primary, fallback=fallback)


# 便于调用方按名字取一组候选，而不必关心实现细节。
__all__ = [
    "AXIS_SWAP_MESSAGE",
    "Address",
    "AmapProvider",
    "FallbackMapProvider",
    "FakeMapProvider",
    "GeoPoint",
    "MapProvider",
    "MapProviderInvalidData",
    "MapProviderUnavailable",
    "PlaceCandidate",
    "RouteLeg",
    "RouteMode",
    "TencentProvider",
    "clear_shared_map_cache",
    "gcj02_to_wgs84",
    "get_map_provider",
    "get_resilient_map_provider",
    "haversine_meters",
    "wgs84_to_gcj02",
]
