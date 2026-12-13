/**
 * 坐标系换算工具：后端坐标默认使用 OGC:CRS84 / WGS84，
 * 高德地图 URI（uri.amap.com）使用 GCJ-02 火星坐标系；
 * 中国境内 WGS84 坐标若直接传给高德会偏移 300–600 米。
 */

const PI = Math.PI
const AXIS_A = 6378245.0
const EE = 0.00669342162296594323

export interface GeoCoord {
  lat: number
  lon: number
}

function round6(value: number): number {
  return Math.round(value * 1e6) / 1e6
}

/** 粗略判断是否在中国大陆及周边 GCJ-02 偏移范围之外。 */
export function isOutOfChina(lat: number, lon: number): boolean {
  return lon < 72.004 || lon > 137.8347 || lat < 0.8293 || lat > 55.8271
}

function transformLat(x: number, y: number): number {
  let ret =
    -100.0 +
    2.0 * x +
    3.0 * y +
    0.2 * y * y +
    0.1 * x * y +
    0.2 * Math.sqrt(Math.abs(x))
  ret += ((20.0 * Math.sin(6.0 * x * PI) + 20.0 * Math.sin(2.0 * x * PI)) * 2.0) / 3.0
  ret += ((20.0 * Math.sin(y * PI) + 40.0 * Math.sin((y / 3.0) * PI)) * 2.0) / 3.0
  ret += ((160.0 * Math.sin((y / 12.0) * PI) + 320.0 * Math.sin((y * PI) / 30.0)) * 2.0) / 3.0
  return ret
}

function transformLon(x: number, y: number): number {
  let ret =
    300.0 +
    x +
    2.0 * y +
    0.1 * x * x +
    0.1 * x * y +
    0.1 * Math.sqrt(Math.abs(x))
  ret += ((20.0 * Math.sin(6.0 * x * PI) + 20.0 * Math.sin(2.0 * x * PI)) * 2.0) / 3.0
  ret += ((20.0 * Math.sin(x * PI) + 40.0 * Math.sin((x / 3.0) * PI)) * 2.0) / 3.0
  ret += ((150.0 * Math.sin((x / 12.0) * PI) + 300.0 * Math.sin((x / 30.0) * PI)) * 2.0) / 3.0
  return ret
}

/** WGS-84 → GCJ-02（火星坐标）。中国境外坐标原样返回。 */
export function wgs84ToGcj02(lat: number, lon: number): GeoCoord {
  if (isOutOfChina(lat, lon)) {
    return { lat, lon }
  }
  let dLat = transformLat(lon - 105.0, lat - 35.0)
  let dLon = transformLon(lon - 105.0, lat - 35.0)
  const radLat = (lat / 180.0) * PI
  let magic = Math.sin(radLat)
  magic = 1 - EE * magic * magic
  const sqrtMagic = Math.sqrt(magic)
  dLat = (dLat * 180.0) / (((AXIS_A * (1 - EE)) / (magic * sqrtMagic)) * PI)
  dLon = (dLon * 180.0) / ((AXIS_A / sqrtMagic) * Math.cos(radLat) * PI)
  return {
    lat: round6(lat + dLat),
    lon: round6(lon + dLon),
  }
}

/**
 * 转为高德地图可用的 GCJ-02 坐标：
 * - crs 为 GCJ-02 时原样返回，禁止二次偏移；
 * - crs 为 OGC:CRS84 / WGS84 / 未标注时按 WGS-84 转 GCJ-02。
 */
export function toAmapCoord(lat: number, lon: number, crs?: string | null): GeoCoord {
  if (crs && crs.toUpperCase() === 'GCJ-02') {
    return { lat, lon }
  }
  return wgs84ToGcj02(lat, lon)
}
