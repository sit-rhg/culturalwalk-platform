import { hashString } from '@/modules/route-cover/cover'

/** 11 条演示种子路线 → 11 张互不重复的高德专属高清封面大图 */
export const DEMO_ROUTE_COVERS: Record<string, string> = {
  '山水洲城：岳麓书院—橘子洲—太平老街': '/demo-photos/routes/route-01.webp',
  '老城文脉：天心阁—湖南博物院—潮宗街': '/demo-photos/routes/route-02.webp',
  '马王堆与潮宗街：一天读长沙': '/demo-photos/routes/route-03.webp',
  '登天心阁，望湘江北去': '/demo-photos/routes/route-04.webp',
  '从博物院到太平老街：文物里的市井': '/demo-photos/routes/route-05.webp',
  '湘江夜：橘子洲头与太平街的灯': '/demo-photos/routes/route-06.webp',
  '太平街到潮宗街：两条老街的午后': '/demo-photos/routes/route-07.webp',
  '潮宗街的旧墙与新店': '/demo-photos/routes/route-08.webp',
  '岳麓山脚的一整天：书院、江洲与日落': '/demo-photos/routes/route-09.webp',
  '城墙上的近代史：天心阁与潮宗街': '/demo-photos/routes/route-10.webp',
  '老城漫步：太平老街—潮宗街—天心阁': '/demo-photos/routes/route-11.webp',
}

/** 30 个已入库长沙文化点位 → 高德实景照片画廊（6 大高频点位各含 3 张不同角度） */
export const PLACE_GALLERIES: Record<string, readonly string[]> = {
  岳麓书院: [
    '/demo-photos/places/yuelu-academy.webp',
    '/demo-photos/places/yuelu-academy-2.webp',
    '/demo-photos/places/yuelu-academy-3.webp',
  ],
  爱晚亭: ['/demo-photos/places/aiwan-pavilion.webp'],
  麓山寺: ['/demo-photos/places/lushan-temple.webp'],
  云麓宫: ['/demo-photos/places/yunlu-palace.webp'],
  橘子洲: [
    '/demo-photos/places/orange-isle.webp',
    '/demo-photos/places/orange-isle-2.webp',
    '/demo-photos/places/orange-isle-3.webp',
  ],
  橘子洲头: [
    '/demo-photos/places/orange-isle.webp',
    '/demo-photos/places/orange-isle-2.webp',
    '/demo-photos/places/orange-isle-3.webp',
  ],
  湖南大学: ['/demo-photos/places/hunan-university.webp'],
  天心阁: [
    '/demo-photos/places/tianxin-pavilion.webp',
    '/demo-photos/places/tianxin-pavilion-2.webp',
    '/demo-photos/places/tianxin-pavilion-3.webp',
  ],
  太平老街: [
    '/demo-photos/places/taiping-street.webp',
    '/demo-photos/places/taiping-street-2.webp',
    '/demo-photos/places/taiping-street-3.webp',
  ],
  太平街: [
    '/demo-photos/places/taiping-street.webp',
    '/demo-photos/places/taiping-street-2.webp',
    '/demo-photos/places/taiping-street-3.webp',
  ],
  贾谊故居: ['/demo-photos/places/jia-yi-residence.webp'],
  火宫殿: ['/demo-photos/places/huogong-palace.webp'],
  长沙简牍博物馆: ['/demo-photos/places/jiandu-museum.webp'],
  湖南第一师范: ['/demo-photos/places/first-normal.webp'],
  第一师范: ['/demo-photos/places/first-normal.webp'],
  白沙井: ['/demo-photos/places/baisha-well.webp'],
  杜甫江阁: ['/demo-photos/places/dufu-pavilion.webp'],
  开福寺: ['/demo-photos/places/kaifu-temple.webp'],
  湖南省博物馆: [
    '/demo-photos/places/hunan-museum.webp',
    '/demo-photos/places/hunan-museum-2.webp',
    '/demo-photos/places/hunan-museum-3.webp',
  ],
  湖南博物院: [
    '/demo-photos/places/hunan-museum.webp',
    '/demo-photos/places/hunan-museum-2.webp',
    '/demo-photos/places/hunan-museum-3.webp',
  ],
  潮宗街: [
    '/demo-photos/places/chaozong-street.webp',
    '/demo-photos/places/chaozong-street-2.webp',
    '/demo-photos/places/chaozong-street-3.webp',
  ],
  湖南烈士公园: ['/demo-photos/places/martyrs-park.webp'],
  清水塘毛泽东杨开慧故居: ['/demo-photos/places/qingshuitang.webp'],
  清水塘: ['/demo-photos/places/qingshuitang.webp'],
  船山学社旧址: ['/demo-photos/places/chuanshan-society.webp'],
  化龙池: ['/demo-photos/places/hualongchi.webp'],
  定王台: ['/demo-photos/places/dingwangtai.webp'],
  铜官窑遗址: ['/demo-photos/places/tongguan-kiln.webp'],
  靖港古镇: ['/demo-photos/places/jinggang-town.webp'],
  黄兴故居: ['/demo-photos/places/huangxing-residence.webp'],
  田汉故居: ['/demo-photos/places/tianhan-residence.webp'],
  秋收起义文家市会师旧址: ['/demo-photos/places/wenjiashi.webp'],
  谭嗣同故居: ['/demo-photos/places/tan-sitong-residence.webp'],
  刘少奇故居: ['/demo-photos/places/liushaoqi-residence.webp'],
  炭河里遗址: ['/demo-photos/places/tanheli-site.webp'],
}

const THEME_POOLS: { pattern: RegExp; photos: readonly string[] }[] = [
  {
    pattern: /江景|夜景|自然|山水|日落/,
    photos: [
      '/demo-photos/routes/route-06.webp',
      '/demo-photos/places/dufu-pavilion.webp',
      '/demo-photos/places/orange-isle-2.webp',
      '/demo-photos/places/aiwan-pavilion.webp',
    ],
  },
  {
    pattern: /市井|美食|街巷|民俗/,
    photos: [
      '/demo-photos/places/huogong-palace.webp',
      '/demo-photos/places/taiping-street-2.webp',
      '/demo-photos/places/hualongchi.webp',
      '/demo-photos/places/jinggang-town.webp',
    ],
  },
  {
    pattern: /书院|教育|文学/,
    photos: [
      '/demo-photos/places/yuelu-academy-2.webp',
      '/demo-photos/places/first-normal.webp',
      '/demo-photos/places/hunan-university.webp',
    ],
  },
  {
    pattern: /建筑|近代史|城墙/,
    photos: [
      '/demo-photos/places/tianxin-pavilion-2.webp',
      '/demo-photos/places/chaozong-street-2.webp',
      '/demo-photos/places/kaifu-temple.webp',
    ],
  },
]

const ALL_FALLBACK_PHOTOS: readonly string[] = [
  '/demo-photos/routes/route-01.webp',
  '/demo-photos/places/aiwan-pavilion.webp',
  '/demo-photos/places/dufu-pavilion.webp',
  '/demo-photos/places/huogong-palace.webp',
  '/demo-photos/places/first-normal.webp',
  '/demo-photos/places/jiandu-museum.webp',
  '/demo-photos/places/kaifu-temple.webp',
  '/demo-photos/places/jinggang-town.webp',
  '/demo-photos/places/jia-yi-residence.webp',
  '/demo-photos/places/baisha-well.webp',
]

/** 规划页展示用的 6 大长沙文化地标实景胶片 */
export const LANDMARK_FILMSTRIP: readonly { name: string; tag: string; photo: string }[] = [
  { name: '岳麓书院', tag: '千年弦歌', photo: '/demo-photos/places/yuelu-academy.webp' },
  { name: '橘子洲头', tag: '湘江洲渚', photo: '/demo-photos/places/orange-isle.webp' },
  { name: '湖南博物院', tag: '马王堆汉墓', photo: '/demo-photos/places/hunan-museum.webp' },
  { name: '天心阁', tag: '古城垣天际', photo: '/demo-photos/places/tianxin-pavilion.webp' },
  { name: '太平老街', tag: '市井烟火', photo: '/demo-photos/places/taiping-street.webp' },
  { name: '潮宗街', tag: '麻石近代史', photo: '/demo-photos/places/chaozong-street.webp' },
]

/** 根据地点名称解析 1..3 张高德实景照片（支持精确匹配与包含匹配） */
export function resolvePlacePhotos(placeName?: string | null): readonly string[] {
  const name = placeName?.trim()
  if (!name) return []
  const exact = PLACE_GALLERIES[name]
  if (exact?.length) return exact
  for (const [key, list] of Object.entries(PLACE_GALLERIES)) {
    if (name.includes(key) || key.includes(name)) return list
  }
  return [ALL_FALLBACK_PHOTOS[hashString(name) % ALL_FALLBACK_PHOTOS.length]]
}

export function resolvePlacePrimaryPhoto(placeName?: string | null): string | null {
  return resolvePlacePhotos(placeName)[0] ?? null
}

/**
 * 解析路线封面实景图：
 * 1. 后端已有 coverUrl 时原样优先；
 * 2. 命中 11 条演示路线标题时返回各自专属不重样的高德大图；
 * 3. 新建路线若标题提及某个长沙景点，返回该景点实景图；
 * 4. 其余按主题与路线 id 哈希确定性分配一张高德长沙实景图。
 */
export function resolveRouteCover(input: {
  id: string
  title?: string | null
  coverUrl?: string | null
  tags?: readonly string[]
}): string {
  if (input.coverUrl) return input.coverUrl
  const title = input.title?.trim() ?? ''
  if (title && DEMO_ROUTE_COVERS[title]) {
    return DEMO_ROUTE_COVERS[title]
  }
  if (title) {
    for (const [placeName, photos] of Object.entries(PLACE_GALLERIES)) {
      if (title.includes(placeName) && photos.length) {
        return photos[hashString(input.id || title) % photos.length]
      }
    }
  }
  const joinedTags = (input.tags ?? []).join(' ')
  for (const bucket of THEME_POOLS) {
    if (bucket.pattern.test(joinedTags)) {
      return bucket.photos[hashString(input.id || title || 'cw') % bucket.photos.length]
    }
  }
  return ALL_FALLBACK_PHOTOS[hashString(input.id || title || 'cw') % ALL_FALLBACK_PHOTOS.length]
}
