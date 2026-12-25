import { describe, expect, it } from 'vitest'

import { THEME_OPTIONS, defaultForm, type PlannerForm } from './plan-form'
import { parsePreference } from './preference'

function form(patch: Partial<PlannerForm> = {}): PlannerForm {
  return { ...defaultForm(), ...patch }
}

function fieldsOf(text: string, current: PlannerForm = form()): string[] {
  return parsePreference(text, current).changes.map((change) => change.field)
}

describe('parsePreference 天数', () => {
  it.each([
    ['两天', 2],
    ['3日', 3],
    ['周末去玩', 2],
    ['一天', 1],
    ['玩七天', 7],
    ['三日游', 3],
    ['十二天', 12],
  ])('%s -> %i 天', (text, expected) => {
    const result = parsePreference(text, form({ days: 5 }))
    if (expected <= 7) {
      expect(result.patch.days).toBe(expected)
      expect(result.changes.find((change) => change.field === 'days')?.value).toBe(expected)
    } else {
      expect(result.patch.days).toBeUndefined()
      expect(result.hints.some((hint) => hint.includes('1-7'))).toBe(true)
    }
  })

  it('中文与阿拉伯数字越界都不静默截断', () => {
    const high = parsePreference('九天', form())
    expect(high.patch.days).toBeUndefined()
    expect(high.hints.some((hint) => hint.includes('1-7'))).toBe(true)

    const low = parsePreference('0天', form())
    expect(low.patch.days).toBeUndefined()
    expect(low.hints.some((hint) => hint.includes('1-7'))).toBe(true)
  })

  it('同句冲突取靠后的表达并给提示', () => {
    const result = parsePreference('两天太赶，还是五天吧', form())
    expect(result.patch.days).toBe(5)
    expect(result.hints.some((hint) => hint.includes('靠后'))).toBe(true)
  })

  it('日期形态不误判为天数', () => {
    for (const text of ['5月1日去长沙', '2026年5月1日出发', '10月3日', '五月一日去长沙']) {
      const result = parsePreference(text, form({ days: 5 }))
      expect(result.patch.days).toBeUndefined()
      expect(result.hints.some((hint) => hint.includes('多处天数'))).toBe(false)
    }
  })

  it('日期后的游玩天数仍正常解析', () => {
    const result = parsePreference('5月1日去长沙，玩3天', form({ days: 5 }))
    expect(result.patch.days).toBe(3)
    expect(result.hints.some((hint) => hint.includes('多处天数'))).toBe(false)
  })

  it('与当前表单相同的值不产生变动', () => {
    expect(parsePreference('两天', form({ days: 2 })).changes).toEqual([])
  })
})

describe('parsePreference 人数', () => {
  it.each([
    ['两人出行', 2],
    ['和情侣一起', 2],
    ['2大1小', 3],
    ['一家三口', 3],
    ['独行', 1],
    ['一个人', 1],
    ['两大两小', 4],
    ['3位朋友', 3],
    ['12人出行', 12],
  ])('%s -> %i 人', (text, expected) => {
    const result = parsePreference(text, form({ people: 5 }))
    expect(result.patch.people).toBe(expected)
  })

  it('人数上限对齐契约 12：13 与 20 拒绝且不截断', () => {
    for (const text of ['13人', '20人']) {
      const high = parsePreference(text, form())
      expect(high.patch.people).toBeUndefined()
      expect(high.changes.find((change) => change.field === 'people')).toBeUndefined()
      expect(high.hints.some((hint) => hint.includes('1-12'))).toBe(true)
    }

    const low = parsePreference('0人', form())
    expect(low.patch.people).toBeUndefined()
    expect(low.hints.some((hint) => hint.includes('1-12'))).toBe(true)
  })

  it('同句冲突取靠后的表达并给提示', () => {
    const result = parsePreference('两个人，后来又变成三个人', form())
    expect(result.patch.people).toBe(3)
    expect(result.hints.some((hint) => hint.includes('靠后'))).toBe(true)
  })
})

describe('parsePreference 预算', () => {
  it('人均预算按人数换算为总额', () => {
    expect(parsePreference('人均200', form({ people: 2 })).patch.budgetYuan).toBe(400)
    expect(parsePreference('3人，人均200', form({ people: 2 })).patch.budgetYuan).toBe(600)
    expect(parsePreference('人均200，2大1小', form({ people: 2 })).patch.budgetYuan).toBe(600)
  })

  it('区分总额与人均，后者生效并提示', () => {
    expect(parsePreference('总预算500', form({ budgetYuan: 999 })).patch.budgetYuan).toBe(500)
    expect(parsePreference('预算 800 元', form({ budgetYuan: 999 })).patch.budgetYuan).toBe(800)
    expect(parsePreference('500元', form({ budgetYuan: 999 })).patch.budgetYuan).toBe(500)

    const both = parsePreference('总预算500，人均200', form({ people: 2 }))
    expect(both.patch.budgetYuan).toBe(400)
    expect(both.hints.some((hint) => hint.includes('靠后'))).toBe(true)
  })

  it('免费与 0 元解析为 0', () => {
    expect(parsePreference('免费逛', form()).patch.budgetYuan).toBe(0)
    expect(parsePreference('0元', form()).patch.budgetYuan).toBe(0)
    expect(parsePreference('零元', form()).patch.budgetYuan).toBe(0)
  })

  it('明确总额或人均表达后，裸金额不再覆盖预算', () => {
    const total = parsePreference('总预算800，门票50元', form({ budgetYuan: 999 }))
    expect(total.patch.budgetYuan).toBe(800)
    expect(total.hints.some((hint) => hint.includes('多处预算'))).toBe(false)

    const perPerson = parsePreference('人均200，门票50元', form({ people: 2, budgetYuan: 999 }))
    expect(perPerson.patch.budgetYuan).toBe(400)

    const budget = parsePreference('预算800，打车20元', form({ budgetYuan: 999 }))
    expect(budget.patch.budgetYuan).toBe(800)

    const free = parsePreference('免费，门票50元', form({ budgetYuan: 999 }))
    expect(free.patch.budgetYuan).toBe(0)
  })

  it('“一块去/一块儿”不作为金额', () => {
    for (const text of ['两人一块去', '两人一块儿去']) {
      const result = parsePreference(text, form({ budgetYuan: 800 }))
      expect(result.patch.budgetYuan).toBeUndefined()
      expect(result.changes.find((change) => change.field === 'budgetYuan')).toBeUndefined()
    }
  })

  it('穷游/省钱提示按人均估算', () => {
    const result = parsePreference('穷游看文化', form())
    expect(result.patch.budgetYuan).toBeUndefined()
    expect(result.hints.some((hint) => hint.includes('人均'))).toBe(true)

    const saving = parsePreference('想省钱', form())
    expect(saving.patch.budgetYuan).toBeUndefined()
    expect(saving.hints.some((hint) => hint.includes('人均'))).toBe(true)
  })
})

describe('parsePreference 节奏', () => {
  it.each([
    ['轻松一点', 'relaxed'],
    ['慢逛老街', 'relaxed'],
    ['带老人出行', 'relaxed'],
    ['带娃去玩', 'relaxed'],
    ['适中就好', 'normal'],
    ['正常安排', 'normal'],
    ['常规路线', 'normal'],
    ['紧凑一点', 'packed'],
    ['特种兵打卡', 'packed'],
    ['多逛几个点', 'packed'],
  ])('%s -> %s', (text, expected) => {
    const result = parsePreference(text, form({ pace: expected === 'relaxed' ? 'packed' : 'relaxed' }))
    expect(result.patch.pace).toBe(expected)
  })

  it('同句矛盾取靠后的表达并给提示', () => {
    const first = parsePreference('轻松又特种兵', form())
    expect(first.patch.pace).toBe('packed')
    expect(first.hints.some((hint) => hint.includes('靠后'))).toBe(true)

    const second = parsePreference('特种兵后想轻松', form())
    expect(second.patch.pace).toBe('relaxed')
  })

  it('绝不输出 balanced', () => {
    for (const text of ['平衡一点', '适中', '轻松', '特种兵', '慢逛又多逛']) {
      const pace = parsePreference(text, form()).patch.pace
      expect([undefined, 'relaxed', 'normal', 'packed']).toContain(pace)
    }
  })
})

describe('parsePreference 主题', () => {
  const groups: [string, string[]][] = [
    ['历史', ['历史', '古迹', '博物', '文物', '古城', '马王堆']],
    ['建筑', ['建筑', '公馆', '古建', '城墙', '故居']],
    ['红色', ['红色', '革命', '毛泽东', '党史']],
    ['教育', ['书院', '学堂', '研学', '大学', '亲子学习']],
    ['民俗', ['老街', '街巷', '市井', '胡同', '老巷', '太平街', '白果园', '潮宗街']],
    ['文学', ['诗词', '文学', '文脉', '杜甫', '贾谊']],
    ['自然', ['岳麓山', '橘子洲', '湘江', '江景', '山水', '公园']],
    ['非遗', ['非遗', '湘绣', '铜官窑', '手作']],
    ['美食', ['美食', '小吃', '茶颜', '夜宵', '吃货']],
    ['宗教', ['寺庙', '开福寺', '道观', '古刹']],
    ['工业', ['工业', '厂房', '老工厂', '近代制造']],
  ]

  it('每组关键词都严格映射到 11 项白名单 culture_tags', () => {
    const allowed = new Set(THEME_OPTIONS)
    for (const [theme, keywords] of groups) {
      for (const keyword of keywords) {
        const result = parsePreference(`想去${keyword}`, form({ themes: [] }))
        expect(allowed.has(theme)).toBe(true)
        expect(result.patch.themes).toContain(theme)
        for (const mapped of result.patch.themes ?? []) expect(allowed.has(mapped)).toBe(true)
      }
    }
  })

  it('可同时命中多个主题并按白名单顺序输出', () => {
    const result = parsePreference('历史和建筑，还要美食', form({ themes: [] }))
    expect(result.patch.themes).toEqual(['历史', '建筑', '美食'])
  })

  it('未命中关键词或与当前主题相同则不产生变动', () => {
    expect(parsePreference('想拍点好看的照片', form({ themes: ['美食'] })).changes).toEqual([])
    expect(parsePreference('想去历史', form({ themes: ['历史'] })).changes).toEqual([])
  })
})

describe('parsePreference 提示与结构', () => {
  it('提及非长沙城市给提示，长沙不提示', () => {
    const other = parsePreference('北京三日游', form())
    expect(other.patch.days).toBe(3)
    expect(other.hints.some((hint) => hint.includes('当前优先支持长沙已核实点位'))).toBe(true)

    const local = parsePreference('长沙三日游', form())
    expect(local.hints.some((hint) => hint.includes('当前优先支持长沙已核实点位'))).toBe(false)
  })

  it('非空文本始终提示其余诉求会提交给 AI 规划助手', () => {
    const result = parsePreference('避开商业街，下午去江边', form())
    expect(result.hints).toContain('其余自然语言诉求（含避雷与文化脉络）会直接提交给 AI 规划助手')
  })

  it('空白文本不返回任何变动或提示', () => {
    expect(parsePreference('   ', form())).toEqual({ patch: {}, changes: [], hints: [] })
  })

  it('变动项包含字段名、旧值、新值，且按固定顺序排列', () => {
    const result = parsePreference(
      '两天，情侣，预算1000，轻松，历史',
      form({ days: 5, people: 4, budgetYuan: 800, pace: 'packed', themes: ['美食'] }),
    )
    expect(fieldsOf('两天，情侣，预算1000，轻松，历史', form({
      days: 5,
      people: 4,
      budgetYuan: 800,
      pace: 'packed',
      themes: ['美食'],
    }))).toEqual(['days', 'people', 'budgetYuan', 'pace', 'themes'])
    const days = result.changes.find((change) => change.field === 'days')
    expect(days?.label).toBe('天数')
    expect(days?.from).toContain('5')
    expect(days?.to).toContain('2')
    const themes = result.changes.find((change) => change.field === 'themes')
    expect(themes?.from).toBe('美食')
    expect(themes?.to).toBe('历史')
  })
})
