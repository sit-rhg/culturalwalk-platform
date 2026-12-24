import { afterEach, describe, expect, it, vi } from 'vitest'
import { createRenderer, createSSRApp, defineComponent, h, nextTick, ref, type Ref } from 'vue'
import { renderToString } from 'vue/server-renderer'

import type { PlanInput } from '@/api/types'

import PlannerForm from './index.vue'
import { defaultForm, type PlannerForm as PlannerFormState } from './plan-form'
import { PREFERENCE_EXAMPLES, PREFERENCE_NOTICE } from './preference'

async function renderSSR(): Promise<string> {
  return renderToString(createSSRApp(PlannerForm, { modelValue: defaultForm() }))
}

interface FakeNode {
  kind: 'element' | 'text' | 'comment'
  tag: string
  text: string
  props: Record<string, unknown>
  children: FakeNode[]
  parent: FakeNode | null
}

function makeNode(
  kind: FakeNode['kind'],
  tag: string,
  text = '',
): FakeNode {
  return { kind, tag, text, props: {}, children: [], parent: null }
}

// 仓库不引入 jsdom，这里用 Vue 自带的 createRenderer 搭一个最小宿主，
// 以便真实触发渲染出来的事件处理器验证交互；vitest.config.ts 为该用例启用了 web 转换，
// 避免 SFC 被编译成只能服务端渲染的 SSR 版本。
const renderer = createRenderer<FakeNode, FakeNode>({
  patchProp(el, key, _prevValue, nextValue) {
    el.props[key] = nextValue
  },
  insert(child, parent, anchor) {
    if (child.parent) {
      const oldIndex = child.parent.children.indexOf(child)
      if (oldIndex >= 0) child.parent.children.splice(oldIndex, 1)
    }
    child.parent = parent
    if (anchor && anchor.parent === parent) {
      const index = parent.children.indexOf(anchor)
      if (index >= 0) {
        parent.children.splice(index, 0, child)
        return
      }
    }
    parent.children.push(child)
  },
  remove(child) {
    const parent = child.parent
    if (!parent) return
    const index = parent.children.indexOf(child)
    if (index >= 0) parent.children.splice(index, 1)
    child.parent = null
  },
  createElement(tag) {
    return makeNode('element', tag)
  },
  createText(text) {
    return makeNode('text', '#text', text)
  },
  createComment(text) {
    return makeNode('comment', '#comment', text)
  },
  setText(node, text) {
    node.text = text
  },
  setElementText(node, text) {
    for (const child of node.children) child.parent = null
    node.children = []
    node.text = text
  },
  parentNode(node) {
    return node.parent
  },
  nextSibling(node) {
    if (!node.parent) return null
    const index = node.parent.children.indexOf(node)
    return node.parent.children[index + 1] ?? null
  },
})

interface Mounted {
  root: () => FakeNode
  model: Ref<PlannerFormState>
  submitted: PlanInput[]
  unmount: () => void
}

const mountedViews: Mounted[] = []

function mountForm(initial: Partial<PlannerFormState> = {}): Mounted {
  const model = ref<PlannerFormState>({ ...defaultForm(), ...initial })
  const submitted: PlanInput[] = []
  const Host = defineComponent({
    setup() {
      return () =>
        h(PlannerForm, {
          modelValue: model.value,
          'onUpdate:modelValue': (value: PlannerFormState) => {
            model.value = value
          },
          onSubmit: (payload: PlanInput) => {
            submitted.push(payload)
          },
        })
    },
  })
  const container = makeNode('element', 'root')
  const app = renderer.createApp(Host)
  app.mount(container)
  const view: Mounted = {
    root: () => {
      const rootNode = container.children[0]
      if (!rootNode) throw new Error('planner form did not render')
      return rootNode
    },
    model,
    submitted,
    unmount: () => app.unmount(),
  }
  mountedViews.push(view)
  return view
}

afterEach(() => {
  while (mountedViews.length > 0) mountedViews.pop()?.unmount()
  vi.useRealTimers()
})

function textOf(node: FakeNode): string {
  if (node.kind !== 'element') return node.text
  return node.text + node.children.map(textOf).join('')
}

function findAll(root: FakeNode, predicate: (node: FakeNode) => boolean): FakeNode[] {
  const found: FakeNode[] = []
  const walk = (node: FakeNode): void => {
    if (predicate(node)) found.push(node)
    for (const child of node.children) walk(child)
  }
  walk(root)
  return found
}

function findOne(root: FakeNode, predicate: (node: FakeNode) => boolean): FakeNode {
  const node = findAll(root, predicate)[0]
  if (!node) throw new Error('node not found')
  return node
}

function byTag(root: FakeNode, tag: string): FakeNode {
  return findOne(root, (node) => node.kind === 'element' && node.tag === tag)
}

function buttonByText(root: FakeNode, label: string): FakeNode | undefined {
  return findAll(
    root,
    (node) =>
      node.kind === 'element' &&
      node.tag === 'button' &&
      textOf(node).trim() === label,
  )[0]
}

function detailsNode(root: FakeNode): FakeNode {
  return byTag(root, 'details')
}

function textareaNode(root: FakeNode): FakeNode {
  return byTag(root, 'textarea')
}

function fire(node: FakeNode, key: string, event: unknown): void {
  const handler = node.props[key]
  if (typeof handler !== 'function') throw new Error('missing handler: ' + key)
  ;(handler as (payload: unknown) => void)(event)
}

async function typePreference(view: Mounted, text: string): Promise<void> {
  fire(textareaNode(view.root()), 'onInput', { target: { value: text } })
  await nextTick()
}

async function flushParse(): Promise<void> {
  vi.advanceTimersByTime(300)
  await nextTick()
}

describe('PlannerForm 渲染', () => {
  it('渲染全部选项，时段默认全选并在提交按钮上收口', async () => {
    const html = await renderSSR()

    for (const dayPart of ['上午', '下午', '晚上']) expect(html).toContain(dayPart)
    for (const theme of [
      '历史',
      '建筑',
      '红色',
      '教育',
      '民俗',
      '文学',
      '自然',
      '非遗',
      '美食',
      '宗教',
      '工业',
    ]) {
      expect(html).toContain(theme)
    }
    for (const transport of ['步行', '地铁', '公交', '打车', '骑行']) expect(html).toContain(transport)
    for (const pace of ['轻松', '适中', '紧凑']) expect(html).toContain(pace)

    expect(html).toContain('生成行程')
    // 城市默认长沙；三个时段 + 步行/地铁两个交通 chip 默认选中
    expect(html).toContain('长沙')
    expect(html.match(/aria-pressed="true"/g)).toHaveLength(5)
  })

  it('顶部有 maxlength=200 的偏好输入、计数、3 个示例与更多偏好折叠', async () => {
    const html = await renderSSR()

    expect(html).toContain('一句话偏好')
    expect(html).toContain('maxlength="200"')
    expect(html).toContain('0/200')
    for (const example of PREFERENCE_EXAMPLES) expect(html).toContain(example)
    expect(html).toContain('更多偏好（已选 6 项）')
  })

  it('首屏常显偏好/天数/人数/预算/主题/生成行程，其余收进 details', () => {
    const view = mountForm()
    const root = view.root()

    for (const selector of ['textarea', 'details']) {
      expect(findAll(root, (node) => node.tag === selector)).toHaveLength(1)
    }
    const details = detailsNode(root)
    const detailsText = textOf(details)
    for (const label of ['出行时段', '交通方式', '节奏', '起点']) {
      expect(detailsText).toContain(label)
    }

    const days = byTag(root, 'input') // 至少存在
    expect(days).toBeTruthy()
    const daysInput = findAll(root, (node) => node.props.id === 'planner-days')[0]
    const peopleInput = findAll(root, (node) => node.props.id === 'planner-people')[0]
    const budgetInput = findAll(root, (node) => node.props.id === 'planner-budget')[0]
    expect(daysInput).toBeTruthy()
    expect(peopleInput).toBeTruthy()
    expect(budgetInput).toBeTruthy()
    expect(budgetInput?.props.min).toBe('0')
    expect(findAll(details, (node) => node.props.id === 'planner-days')).toHaveLength(0)
    expect(buttonByText(root, '生成行程')).toBeTruthy()
    expect(findAll(details, (node) => textOf(node).trim() === '生成行程')).toHaveLength(0)
    expect(buttonByText(details, '上午')).toBeTruthy()
    expect(findAll(root, (node) => textOf(node).trim() === '历史').length).toBeGreaterThan(0)
  })
})

describe('一句话偏好交互', () => {
  it('输入后 300ms 防抖解析，命中字段才出现确认面板，绝不自动提交', async () => {
    vi.useFakeTimers()
    const view = mountForm()
    const text = '两天，情侣，人均200'
    await typePreference(view, text)

    expect(textareaNode(view.root()).props.value).toBe(text)
    const counter = findOne(view.root(), (node) => node.props.class === 'preference-count')
    expect(textOf(counter)).toBe(`${text.length}/200`)
    expect(buttonByText(view.root(), '应用到表单')).toBeUndefined()

    vi.advanceTimersByTime(299)
    await nextTick()
    expect(buttonByText(view.root(), '应用到表单')).toBeUndefined()

    vi.advanceTimersByTime(1)
    await nextTick()
    expect(buttonByText(view.root(), '应用到表单')).toBeTruthy()
    expect(buttonByText(view.root(), '取消')).toBeTruthy()
    expect(view.submitted).toHaveLength(0)
  })

  it('示例 chip 只填充文本与触发解析，不自动提交', async () => {
    vi.useFakeTimers()
    const view = mountForm()

    const examples = findAll(
      view.root(),
      (node) =>
        node.kind === 'element' &&
        node.tag === 'button' &&
        PREFERENCE_EXAMPLES.includes(textOf(node).trim()),
    )
    expect(examples).toHaveLength(3)

    const target = examples[0]
    if (!target) throw new Error('missing example chip')
    fire(target, 'onClick', { target, preventDefault() {} })
    await nextTick()

    expect(view.model.value.preferenceText).toBe(PREFERENCE_EXAMPLES[0])
    expect(textareaNode(view.root()).props.value).toBe(PREFERENCE_EXAMPLES[0])
    expect(view.submitted).toHaveLength(0)

    await flushParse()
    expect(buttonByText(view.root(), '应用到表单')).toBeTruthy()
    expect(view.submitted).toHaveLength(0)
  })

  it('确认面板列出旧值→新值，可勾选后应用，改到折叠字段会自动展开 details', async () => {
    vi.useFakeTimers()
    const view = mountForm({
      days: 5,
      people: 4,
      budgetYuan: 800,
      pace: 'packed',
      themes: ['美食'],
    })
    await typePreference(view, '两天，情侣，人均200，轻松，历史')
    await flushParse()

    const root = view.root()
    const panel = findOne(root, (node) => node.props.role === 'group')
    const panelText = textOf(panel)
    expect(panelText).toContain('天数：5 天 → 2 天')
    expect(panelText).toContain('人数：4 人 → 2 人')
    expect(panelText).toContain('预算：800 元 → 400 元')
    expect(panelText).toContain('节奏：紧凑 → 轻松')
    expect(panelText).toContain('主题：美食 → 历史')

    const checkboxes = findAll(
      panel,
      (node) => node.kind === 'element' && node.tag === 'input' && node.props.type === 'checkbox',
    )
    expect(checkboxes).toHaveLength(5)
    expect(checkboxes.every((node) => node.props.checked === true)).toBe(true)

    // 取消勾选「天数」，应用时不应改动该字段。
    const daysCheckbox = findOne(panel, (node) => node.props['data-field'] === 'days')
    fire(daysCheckbox, 'onChange', { target: { checked: false } })
    await nextTick()

    const apply = buttonByText(view.root(), '应用到表单')
    if (!apply) throw new Error('missing apply button')
    fire(apply, 'onClick', { target: apply, preventDefault() {} })
    await nextTick()

    expect(view.model.value.days).toBe(5)
    expect(view.model.value.people).toBe(2)
    expect(view.model.value.budgetYuan).toBe(400)
    expect(view.model.value.pace).toBe('relaxed')
    expect(view.model.value.themes).toEqual(['历史'])
    expect(view.model.value.preferenceText).toBe('两天，情侣，人均200，轻松，历史')
    expect(detailsNode(view.root()).props.open).toBe(true)
    expect(buttonByText(view.root(), '应用到表单')).toBeUndefined()
    expect(view.submitted).toHaveLength(0)
  })

  it('应用不涉及折叠字段的改动时不自动展开 details', async () => {
    vi.useFakeTimers()
    const view = mountForm()
    await typePreference(view, '三天，美食')
    await flushParse()

    const apply = buttonByText(view.root(), '应用到表单')
    if (!apply) throw new Error('missing apply button')
    fire(apply, 'onClick', { target: apply, preventDefault() {} })
    await nextTick()

    expect(view.model.value.days).toBe(3)
    expect(view.model.value.themes).toEqual(['美食'])
    expect(Boolean(detailsNode(view.root()).props.open)).toBe(false)
  })

  it('取消只关闭确认面板，不改动表单', async () => {
    vi.useFakeTimers()
    const view = mountForm()
    await typePreference(view, '三天')
    await flushParse()

    const cancel = buttonByText(view.root(), '取消')
    if (!cancel) throw new Error('missing cancel button')
    fire(cancel, 'onClick', { target: cancel, preventDefault() {} })
    await nextTick()

    expect(buttonByText(view.root(), '应用到表单')).toBeUndefined()
    expect(view.model.value.days).toBe(2)
    expect(view.submitted).toHaveLength(0)
  })

  it('解析提示展示非长沙与 AI 兜底文案，折叠摘要随已选数量更新', async () => {
    vi.useFakeTimers()
    const view = mountForm()
    await typePreference(view, '北京三天，避开商业街')
    await flushParse()

    const rootText = textOf(view.root())
    expect(rootText).toContain('当前优先支持长沙已核实点位')
    expect(rootText).toContain(PREFERENCE_NOTICE)

    const root = view.root()
    const details = detailsNode(root)
    expect(textOf(details)).toContain('更多偏好（已选 6 项）')
    fire(details, 'onToggle', { target: { open: true } })
    await nextTick()
    expect(detailsNode(view.root()).props.open).toBe(true)

    const startInput = findOne(root, (node) => node.props.id === 'planner-start')
    fire(startInput, 'onInput', { target: { value: '五一广场' } })
    await nextTick()
    expect(textOf(detailsNode(view.root()))).toContain('更多偏好（已选 7 项）')
  })

  it.each(['免费逛', '0元'])('解析「%s」为 0 元后，确认应用并提交 budget_total=0', async (text) => {
    vi.useFakeTimers()
    const view = mountForm()
    await typePreference(view, text)
    await flushParse()

    const panel = findOne(view.root(), (node) => node.props.role === 'group')
    expect(textOf(panel)).toContain('预算：800 元 → 0 元')

    const apply = buttonByText(view.root(), '应用到表单')
    if (!apply) throw new Error('missing apply button')
    fire(apply, 'onClick', { target: apply, preventDefault() {} })
    await nextTick()
    expect(view.model.value.budgetYuan).toBe(0)

    const form = byTag(view.root(), 'form')
    fire(form, 'onSubmit', { target: form, preventDefault() {} })
    await nextTick()
    expect(view.submitted).toHaveLength(1)
    expect(view.submitted[0]?.budget_total).toBe(0)
  })

  it('解析 12 人并确认应用后可以提交', async () => {
    vi.useFakeTimers()
    const view = mountForm()
    await typePreference(view, '12人出行')
    await flushParse()

    const panel = findOne(view.root(), (node) => node.props.role === 'group')
    expect(textOf(panel)).toContain('人数：2 人 → 12 人')

    const apply = buttonByText(view.root(), '应用到表单')
    if (!apply) throw new Error('missing apply button')
    fire(apply, 'onClick', { target: apply, preventDefault() {} })
    await nextTick()
    expect(view.model.value.people).toBe(12)

    const form = byTag(view.root(), 'form')
    fire(form, 'onSubmit', { target: form, preventDefault() {} })
    await nextTick()
    expect(view.submitted).toHaveLength(1)
    expect(view.submitted[0]?.people).toBe(12)
  })

  it('修改文本会立即使旧确认面板失效，旧应用/取消不会写表单或恢复旧解析', async () => {
    vi.useFakeTimers()
    const view = mountForm({ days: 5 })
    await typePreference(view, '两天')
    await flushParse()

    const staleApply = buttonByText(view.root(), '应用到表单')
    if (!staleApply) throw new Error('missing apply button')
    await typePreference(view, '三天')
    expect(buttonByText(view.root(), '应用到表单')).toBeUndefined()
    expect(buttonByText(view.root(), '取消')).toBeUndefined()

    // 300ms 内触发旧面板的“应用”不能把旧值写进表单，也不能让旧定时器恢复面板。
    fire(staleApply, 'onClick', { target: staleApply, preventDefault() {} })
    await nextTick()
    expect(view.model.value.days).toBe(5)
    vi.advanceTimersByTime(300)
    await nextTick()
    expect(buttonByText(view.root(), '应用到表单')).toBeUndefined()

    await typePreference(view, '两天')
    await flushParse()
    const staleCancel = buttonByText(view.root(), '取消')
    if (!staleCancel) throw new Error('missing cancel button')
    await typePreference(view, '三天')

    // 300ms 内触发旧面板的“取消”后，旧定时器也不能再弹出确认面板。
    fire(staleCancel, 'onClick', { target: staleCancel, preventDefault() {} })
    await nextTick()
    vi.advanceTimersByTime(300)
    await nextTick()
    expect(buttonByText(view.root(), '应用到表单')).toBeUndefined()
    expect(view.model.value.days).toBe(5)
  })

  it('清空文本立即移除面板与提示，旧定时器不会恢复', async () => {
    vi.useFakeTimers()
    const view = mountForm()
    await typePreference(view, '北京三天')
    await flushParse()
    expect(buttonByText(view.root(), '应用到表单')).toBeTruthy()
    expect(findAll(view.root(), (node) => node.props.class === 'preference-hints')).toHaveLength(1)

    await typePreference(view, '')
    expect(buttonByText(view.root(), '应用到表单')).toBeUndefined()
    expect(findAll(view.root(), (node) => node.props.class === 'preference-hints')).toHaveLength(0)

    vi.advanceTimersByTime(300)
    await nextTick()
    expect(buttonByText(view.root(), '应用到表单')).toBeUndefined()
    expect(view.model.value.days).toBe(2)
  })

  it('提交时校验偏好长度并把原文写入 preference_text', async () => {
    const view = mountForm()
    const tooLong = '文'.repeat(201)
    fire(textareaNode(view.root()), 'onInput', { target: { value: tooLong } })
    await nextTick()

    const form = byTag(view.root(), 'form')
    fire(form, 'onSubmit', { target: form, preventDefault() {} })
    await nextTick()
    expect(view.submitted).toHaveLength(0)
    expect(textOf(view.root())).toContain('偏好说明请控制在 200 字以内')

    fire(textareaNode(view.root()), 'onInput', { target: { value: '  避开商业街  ' } })
    await nextTick()
    fire(byTag(view.root(), 'form'), 'onSubmit', { target: form, preventDefault() {} })
    await nextTick()
    expect(view.submitted).toHaveLength(1)
    expect(view.submitted[0]?.preference_text).toBe('避开商业街')
  })
})
