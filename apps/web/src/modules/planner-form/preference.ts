/**
 * 一句话自然语言偏好的本地辅助解析。
 * 只产出「待用户确认」的表单补丁，不自动提交、不丢弃原文：
 * 原文始终随 preference_text 交给后端 AI，兜住未结构化的避雷与文化脉络诉求。
 */

import {
  PACE_OPTIONS,
  PEOPLE_MAX,
  PEOPLE_MIN,
  THEME_OPTIONS,
  type PlannerForm,
  type PlanPace,
} from './plan-form'

export type PreferenceField = 'days' | 'people' | 'budgetYuan' | 'pace' | 'themes'

export interface PreferenceChange {
  field: PreferenceField
  label: string
  from: string
  to: string
  value: number | string | string[]
}

export interface PreferenceParseResult {
  patch: Partial<Pick<PlannerForm, PreferenceField>>
  changes: PreferenceChange[]
  hints: string[]
}

export const PREFERENCE_NOTICE = '其余自然语言诉求（含避雷与文化脉络）会直接提交给 AI 规划助手'
export const NON_LOCAL_CITY_HINT = '当前优先支持长沙已核实点位'

export const PREFERENCE_EXAMPLES: readonly string[] = [
  '周末两天，情侣出行，人均300，轻松逛历史和老街',
  '带爸妈慢逛，喜欢建筑和非遗，避开商业街',
  '特种兵一日游，2大1小，总预算800，美食和江景都要',
]

const THEME_KEYWORDS: Record<string, string[]> = {
  历史: ['历史', '古迹', '博物', '文物', '古城', '马王堆'],
  建筑: ['建筑', '公馆', '古建', '城墙', '故居'],
  红色: ['红色', '革命', '毛泽东', '党史'],
  教育: ['书院', '学堂', '研学', '大学', '亲子学习'],
  民俗: ['老街', '街巷', '市井', '胡同', '老巷', '太平街', '白果园', '潮宗街'],
  文学: ['诗词', '文学', '文脉', '杜甫', '贾谊'],
  自然: ['岳麓山', '橘子洲', '湘江', '江景', '山水', '公园'],
  非遗: ['非遗', '湘绣', '铜官窑', '手作'],
  美食: ['美食', '小吃', '茶颜', '夜宵', '吃货'],
  宗教: ['寺庙', '开福寺', '道观', '古刹'],
  工业: ['工业', '厂房', '老工厂', '近代制造'],
}

const PACE_KEYWORDS: Record<PlanPace, string[]> = {
  relaxed: ['轻松', '慢逛', '带老人', '带娃'],
  normal: ['适中', '正常', '常规'],
  packed: ['紧凑', '特种兵', '多逛'],
}

const OTHER_CITIES = [
  '北京', '上海', '广州', '深圳', '成都', '重庆', '杭州', '西安', '南京', '武汉',
  '苏州', '厦门', '青岛', '天津', '郑州', '济南', '昆明', '大理', '丽江', '桂林',
  '三亚', '哈尔滨', '沈阳', '长春', '福州', '泉州', '合肥', '南昌', '贵阳', '拉萨',
  '乌鲁木齐', '兰州', '西宁', '银川', '呼和浩特', '石家庄', '太原', '海口', '珠海',
  '佛山', '东莞', '无锡', '宁波', '温州', '嘉兴', '绍兴', '扬州', '开封', '洛阳',
  '张家界', '凤凰', '岳阳', '株洲', '湘潭', '衡阳', '郴州', '常德', '益阳', '娄底',
  '邵阳', '永州', '怀化', '湘西', '香港', '澳门', '台北', '高雄',
  '东京', '京都', '大阪', '奈良', '首尔', '釜山', '曼谷', '清迈', '新加坡', '巴黎',
  '伦敦', '纽约', '洛杉矶', '悉尼', '墨尔本', '罗马', '威尼斯', '巴塞罗那', '马德里',
  '柏林', '慕尼黑', '阿姆斯特丹', '布拉格', '维也纳', '伊斯坦布尔', '迪拜', '开罗',
  '莫斯科', '温哥华', '多伦多', '旧金山',
]

const ARABIC_NUMBER = '\\d+(?:\\.\\d+)?'
const CHINESE_NUMBER = '[零〇一二两三四五六七八九十百]+'
const NUMBER_TOKEN = `${ARABIC_NUMBER}|${CHINESE_NUMBER}`

const DATE_RE = new RegExp(
  `(?:(?:${NUMBER_TOKEN})\\s*年\\s*)?(?:${NUMBER_TOKEN})\\s*月\\s*(?:${NUMBER_TOKEN})\\s*[日号]`,
  'g',
)
const DAY_RE = new RegExp(`(${NUMBER_TOKEN})\\s*[天日]`, 'g')
const COUPLE_RE = /情侣|夫妻|二人世界|两口子/g
const SOLO_RE = /独行|独自|单人|一个人/g
const FAMILY_MOUTH_RE = new RegExp(`一家(${NUMBER_TOKEN})口|(${NUMBER_TOKEN})口之家`, 'g')
const FAMILY_MIX_RE = new RegExp(`(${NUMBER_TOKEN})\\s*大\\s*(${NUMBER_TOKEN})\\s*小`, 'g')
const GENERIC_PEOPLE_RE = new RegExp(`(${NUMBER_TOKEN})\\s*(?:个|名)?人`, 'g')
const GENERIC_SEAT_RE = new RegExp(`(${NUMBER_TOKEN})\\s*位(?!置)`, 'g')
const PER_PERSON_BUDGET_RE = new RegExp(
  `(?:人均|每人|每个人)\\s*(?:预算|花费|大概|约|在|是)?\\s*(${NUMBER_TOKEN})\\s*(?:元|块钱|块)?`,
  'g',
)
const TOTAL_BUDGET_RE = new RegExp(
  `(?:总预算|预算|总共|一共|总计|总花费)\\s*(?:是|为|大概|约|在)?\\s*(${NUMBER_TOKEN})\\s*(?:元|块钱|块)?`,
  'g',
)
const AMOUNT_RE = new RegExp(
  `(?:(${ARABIC_NUMBER})\\s*(?:元|块钱|块)|(${CHINESE_NUMBER})\\s*(?:元|块钱))`,
  'g',
)
const FREE_RE = /免费|不要钱|不花钱|零元|零块|白嫖/g
const SAVING_RE = /穷游|省钱|经济实惠|性价比/
const WEEKEND_RE = /周末/g

interface Occurrence {
  index: number
  start: number
  end: number
  value: number
  kind?: string
}

function parseChineseNumber(token: string): number | null {
  const digits: Record<string, number> = {
    零: 0, 〇: 0, 一: 1, 二: 2, 两: 2, 三: 3, 四: 4,
    五: 5, 六: 6, 七: 7, 八: 8, 九: 9,
  }
  let total = 0
  let current = 0
  let lastWasDigit = false
  for (const char of token) {
    if (char in digits) {
      const value = digits[char]
      if (value === 0) continue
      if (lastWasDigit) return null
      current = value
      lastWasDigit = true
    } else if (char === '十') {
      total += (current === 0 ? 1 : current) * 10
      current = 0
      lastWasDigit = false
    } else if (char === '百') {
      total += (current === 0 ? 1 : current) * 100
      current = 0
      lastWasDigit = false
    } else {
      return null
    }
  }
  return total + current
}

function toNumber(token: string): number | null {
  if (/^\d+(?:\.\d+)?$/.test(token)) return Number(token)
  return parseChineseNumber(token)
}

/** 用等长空白遮住日期，保证后续匹配下标仍对应原文。 */
function maskDates(text: string): string {
  return text.replace(DATE_RE, (match) => ' '.repeat(match.length))
}

function collect(
  re: RegExp,
  text: string,
  read: (match: RegExpExecArray) => { value: number | null; kind?: string } | null,
): Occurrence[] {
  const found: Occurrence[] = []
  re.lastIndex = 0
  let match: RegExpExecArray | null
  while ((match = re.exec(text)) !== null) {
    const parsed = read(match)
    if (parsed && parsed.value !== null && Number.isFinite(parsed.value)) {
      found.push({
        index: match.index,
        start: match.index,
        end: match.index + match[0].length,
        value: parsed.value,
        kind: parsed.kind,
      })
    }
    if (match[0].length === 0) re.lastIndex += 1
  }
  return found
}

function overlaps(a: Occurrence, others: Occurrence[]): boolean {
  return others.some((b) => a.start < b.end && b.start < a.end)
}

function distinctValues(items: Occurrence[]): number {
  return new Set(items.map((item) => item.value)).size
}

function sameSet(a: readonly string[], b: readonly string[]): boolean {
  return a.length === b.length && a.every((item) => b.includes(item))
}

function paceLabel(value: PlanPace): string {
  return PACE_OPTIONS.find((option) => option.value === value)?.label ?? value
}

function formatThemes(themes: readonly string[]): string {
  return themes.length > 0 ? themes.join('、') : '未选'
}

export function parsePreference(text: string, current: PlannerForm): PreferenceParseResult {
  const source = text ?? ''
  if (!source.trim()) return { patch: {}, changes: [], hints: [] }

  const hints: string[] = []
  const patch: Partial<Pick<PlannerForm, PreferenceField>> = {}

  // 天数：先遮住 5月1日 / 2026年5月1日 等日期，避免把「日」误当游玩天数。
  const daySource = maskDates(source)
  const dayItems: Occurrence[] = [
    ...collect(DAY_RE, daySource, (match) => ({ value: toNumber(match[1]) })),
    ...collect(WEEKEND_RE, daySource, () => ({ value: 2 })),
  ].sort((a, b) => a.index - b.index)
  if (distinctValues(dayItems) > 1) hints.push('检测到多处天数表达，已采用靠后的表达')
  const chosenDays = dayItems.at(-1)
  if (chosenDays) {
    if (chosenDays.value < 1 || chosenDays.value > 7 || !Number.isInteger(chosenDays.value)) {
      hints.push(`天数请控制在 1-7 天之间（识别到 ${chosenDays.value} 天）`)
    } else if (chosenDays.value !== current.days) {
      patch.days = chosenDays.value
    }
  }

  // 人数：情侣/独行/2大1小/一家三口等，范围对齐契约 PlanInput.people（1-12）。
  const peopleItems: Occurrence[] = [
    ...collect(FAMILY_MOUTH_RE, source, (match) => ({
      value: toNumber(match[1] ?? match[2] ?? ''),
    })),
    ...collect(FAMILY_MIX_RE, source, (match) => {
      const adults = toNumber(match[1])
      const children = toNumber(match[2])
      return { value: adults === null || children === null ? null : adults + children }
    }),
    ...collect(COUPLE_RE, source, () => ({ value: 2 })),
    ...collect(SOLO_RE, source, () => ({ value: 1 })),
    ...collect(GENERIC_PEOPLE_RE, source, (match) => ({ value: toNumber(match[1]) })),
    ...collect(GENERIC_SEAT_RE, source, (match) => ({ value: toNumber(match[1]) })),
  ].sort((a, b) => a.index - b.index)
  if (distinctValues(peopleItems) > 1) hints.push('检测到多处人数表达，已采用靠后的表达')
  const chosenPeople = peopleItems.at(-1)
  let effectivePeople = current.people
  if (chosenPeople) {
    if (
      chosenPeople.value < PEOPLE_MIN ||
      chosenPeople.value > PEOPLE_MAX ||
      !Number.isInteger(chosenPeople.value)
    ) {
      hints.push(`人数请控制在 ${PEOPLE_MIN}-${PEOPLE_MAX} 人之间（识别到 ${chosenPeople.value} 人）`)
    } else {
      effectivePeople = chosenPeople.value
      if (chosenPeople.value !== current.people) patch.people = chosenPeople.value
    }
  }

  // 预算：区分人均与总额；同一句多处表达取靠后的一条。
  const perPersonItems = collect(PER_PERSON_BUDGET_RE, source, (match) => ({
    value: toNumber(match[1]),
    kind: 'perPerson',
  })).map((item) => ({ ...item, value: Math.round(item.value * effectivePeople) }))
  const totalItems = collect(TOTAL_BUDGET_RE, source, (match) => ({
    value: toNumber(match[1]),
    kind: 'total',
  })).filter((item) => !overlaps(item, perPersonItems))
  const freeItems = collect(FREE_RE, source, () => ({ value: 0, kind: 'total' }))
  const hasExplicitBudget =
    perPersonItems.length > 0 || totalItems.length > 0 || freeItems.length > 0
  // 裸金额只是兜底；出现总预算/人均/免费后，门票、打车等金额不再覆盖预算。
  const amountItems = hasExplicitBudget
    ? []
    : collect(AMOUNT_RE, source, (match) => ({
        value: toNumber(match[1] ?? match[2] ?? ''),
        kind: 'total',
      })).filter((item) => !overlaps(item, perPersonItems) && !overlaps(item, totalItems))
  const budgetItems = [...perPersonItems, ...totalItems, ...amountItems, ...freeItems].sort(
    (a, b) => a.index - b.index,
  )
  if (distinctValues(budgetItems) > 1) hints.push('检测到多处预算表达，已采用靠后的表达')
  const chosenBudget = budgetItems.at(-1)
  if (chosenBudget && chosenBudget.value !== current.budgetYuan) {
    patch.budgetYuan = chosenBudget.value
  }
  if (SAVING_RE.test(source)) {
    hints.push('已识别穷游/省钱诉求，预算建议按人均估算（例如“人均200”）')
  }

  // 节奏：严格只输出 relaxed / normal / packed。
  const paceItems: Occurrence[] = []
  for (const [pace, keywords] of Object.entries(PACE_KEYWORDS) as [PlanPace, string[]][]) {
    for (const keyword of keywords) {
      let from = 0
      while (true) {
        const index = source.indexOf(keyword, from)
        if (index < 0) break
        paceItems.push({
          index,
          start: index,
          end: index + keyword.length,
          value: 0,
          kind: pace,
        })
        from = index + keyword.length
      }
    }
  }
  paceItems.sort((a, b) => a.index - b.index)
  const distinctPaces = new Set(paceItems.map((item) => item.kind))
  const chosenPace = paceItems.at(-1)?.kind as PlanPace | undefined
  if (chosenPace && distinctPaces.size > 1) {
    hints.push(`检测到节奏描述有冲突，已采用靠后的表达「${paceLabel(chosenPace)}」`)
  }
  if (chosenPace && chosenPace !== current.pace) {
    patch.pace = chosenPace
  }

  // 主题：严格限定在 11 项 THEME_OPTIONS 白名单内，按白名单顺序输出。
  const themes = THEME_OPTIONS.filter((theme) =>
    (THEME_KEYWORDS[theme] ?? []).some((keyword) => source.includes(keyword)),
  )
  if (themes.length > 0 && !sameSet(themes, current.themes)) {
    patch.themes = themes
  }

  const changes: PreferenceChange[] = []
  const pushChange = (
    field: PreferenceField,
    label: string,
    from: string,
    to: string,
    value: number | string | string[],
  ): void => {
    changes.push({ field, label, from, to, value })
  }
  if (patch.days !== undefined) {
    pushChange('days', '天数', `${current.days} 天`, `${patch.days} 天`, patch.days)
  }
  if (patch.people !== undefined) {
    pushChange('people', '人数', `${current.people} 人`, `${patch.people} 人`, patch.people)
  }
  if (patch.budgetYuan !== undefined) {
    pushChange(
      'budgetYuan',
      '预算',
      `${current.budgetYuan} 元`,
      `${patch.budgetYuan} 元`,
      patch.budgetYuan,
    )
  }
  if (patch.pace !== undefined) {
    pushChange('pace', '节奏', paceLabel(current.pace), paceLabel(patch.pace), patch.pace)
  }
  if (patch.themes !== undefined) {
    pushChange(
      'themes',
      '主题',
      formatThemes(current.themes),
      formatThemes(patch.themes),
      [...patch.themes],
    )
  }

  if (OTHER_CITIES.some((city) => source.includes(city))) {
    hints.push(NON_LOCAL_CITY_HINT)
  }
  hints.push(PREFERENCE_NOTICE)

  return { patch, changes, hints }
}
