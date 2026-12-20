import { describe, expect, it } from 'vitest'

import { isOutOfChina, toAmapCoord, wgs84ToGcj02 } from '../geo'

function haversineMeters(lat1: number, lon1: number, lat2: number, lon2: number): number {
  const R = 6371000
  const toRad = (deg: number) => (deg * Math.PI) / 180
  const dLat = toRad(lat2 - lat1)
  const dLon = toRad(lon2 - lon1)
  const a =
    Math.sin(dLat / 2) ** 2 +
    Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dLon / 2) ** 2
  return 2 * R * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a))
}

describe('geo: WGS84 → GCJ-02 坐标转换', () => {
  it('长沙岳麓书院 OGC:CRS84 坐标转为 GCJ-02，偏移方向与距离符合标准（300–750m）', () => {
    const src = { lat: 28.1855, lon: 112.9513 }
    const gcj = wgs84ToGcj02(src.lat, src.lon)

    expect(gcj.lat).toBeLessThan(src.lat)
    expect(gcj.lon).toBeGreaterThan(src.lon)
    const dist = haversineMeters(src.lat, src.lon, gcj.lat, gcj.lon)
    expect(dist).toBeGreaterThan(300)
    expect(dist).toBeLessThan(750)

    expect(toAmapCoord(src.lat, src.lon, 'OGC:CRS84')).toEqual(gcj)
    expect(toAmapCoord(src.lat, src.lon, 'WGS84')).toEqual(gcj)
    expect(toAmapCoord(src.lat, src.lon)).toEqual(gcj)
  })

  it('已经是 GCJ-02 的坐标原样返回，不做二次偏移', () => {
    const gcj = { lat: 28.1823, lon: 112.9565 }
    expect(toAmapCoord(gcj.lat, gcj.lon, 'GCJ-02')).toEqual(gcj)
  })

  it('中国境外坐标原样返回，不做偏移', () => {
    expect(isOutOfChina(35.6762, 139.6503)).toBe(true)
    expect(wgs84ToGcj02(35.6762, 139.6503)).toEqual({ lat: 35.6762, lon: 139.6503 })
    expect(toAmapCoord(1, 2, 'OGC:CRS84')).toEqual({ lat: 1, lon: 2 })
  })
})
