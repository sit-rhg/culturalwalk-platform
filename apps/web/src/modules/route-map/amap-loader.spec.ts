import { afterEach, describe, expect, it, vi } from 'vitest'

import {
  AMAP_LOAD_TIMEOUT_MS,
  AMAP_SCRIPT_BASE,
  getLoadedAmap,
  loadAmap,
  preloadAmap,
  resetAmapLoaderForTest,
  type AmapNamespace,
  type AmapScriptCallbacks,
} from './amap-loader'

const fakeAMap = { Marker: {} } as unknown as AmapNamespace

interface InjectedScript {
  src: string
  callbacks: AmapScriptCallbacks
  removed: boolean
}

function makeInjector() {
  const scripts: InjectedScript[] = []
  const inject = (src: string, callbacks: AmapScriptCallbacks) => {
    const record: InjectedScript = { src, callbacks, removed: false }
    scripts.push(record)
    return {
      remove: () => {
        record.removed = true
      },
    }
  }
  return { scripts, inject }
}

interface FakeScript {
  src: string
  async: boolean
  onload: (() => void) | null
  onerror: (() => void) | null
  removed: boolean
  remove: () => void
}

function makeFakeDocument() {
  const appended: FakeScript[] = []
  const doc = {
    createElement: () => {
      const script: FakeScript = {
        src: '',
        async: false,
        onload: null,
        onerror: null,
        removed: false,
        remove() {
          this.removed = true
        },
      }
      return script
    },
    head: {
      appendChild: (script: FakeScript) => {
        appended.push(script)
      },
    },
  } as unknown as Document
  return { doc, appended }
}

afterEach(() => {
  resetAmapLoaderForTest()
  vi.useRealTimers()
})

describe('amap-loader', () => {
  it('无 Key 时零注入、零请求并直接回退', async () => {
    const { scripts, inject } = makeInjector()
    const win = {}
    const doc = {} as Document

    await expect(loadAmap({ key: '', inject, win, doc })).resolves.toBeNull()
    await expect(loadAmap({ key: '   ', inject, win, doc })).resolves.toBeNull()
    expect(scripts).toHaveLength(0)
  })

  it('SSR 环境（无 window/document）不加载脚本', async () => {
    const { scripts, inject } = makeInjector()
    await expect(
      loadAmap({ key: 'test-key', inject, win: null, doc: null }),
    ).resolves.toBeNull()
    expect(scripts).toHaveLength(0)
  })

  it('有 Key 时拼出 v2.0 地址、先写安全密钥，成功返回 AMap', async () => {
    const { scripts, inject } = makeInjector()
    const win: { AMap?: AmapNamespace; _AMapSecurityConfig?: { securityJsCode?: string } } = {}
    const doc = {} as Document

    const pending = loadAmap({
      key: 'abc def/123',
      securityCode: 'security-xyz',
      inject,
      win,
      doc,
      timeoutMs: 1000,
    })

    expect(scripts).toHaveLength(1)
    expect(scripts[0].src).toBe(AMAP_SCRIPT_BASE + encodeURIComponent('abc def/123'))
    expect(scripts[0].src.startsWith('https://webapi.amap.com/maps?v=2.0&key=')).toBe(true)
    expect(win._AMapSecurityConfig).toEqual({ securityJsCode: 'security-xyz' })

    win.AMap = fakeAMap
    scripts[0].callbacks.onLoad()
    await expect(pending).resolves.toBe(fakeAMap)
    expect(scripts[0].removed).toBe(false)
  })

  it('未配置安全密钥时不写 _AMapSecurityConfig', async () => {
    const { scripts, inject } = makeInjector()
    const win: { AMap?: AmapNamespace; _AMapSecurityConfig?: { securityJsCode?: string } } = {}
    const pending = loadAmap({
      key: 'k',
      securityCode: '',
      inject,
      win,
      doc: {} as Document,
      timeoutMs: 1000,
    })
    expect(win._AMapSecurityConfig).toBeUndefined()
    win.AMap = fakeAMap
    scripts[0].callbacks.onLoad()
    await expect(pending).resolves.toBe(fakeAMap)
  })

  it('模块级 Promise 单例：重复调用复用同一个加载任务', async () => {
    const { scripts, inject } = makeInjector()
    const win: { AMap?: AmapNamespace } = {}
    const doc = {} as Document

    const first = loadAmap({ key: 'k', inject, win, doc, timeoutMs: 1000 })
    const second = loadAmap({ key: 'k2', inject, win, doc, timeoutMs: 1000 })
    expect(second).toBe(first)
    expect(scripts).toHaveLength(1)

    win.AMap = fakeAMap
    scripts[0].callbacks.onLoad()
    await expect(first).resolves.toBe(fakeAMap)

    const third = loadAmap({ key: 'k3', inject, win, doc })
    expect(third).toBe(first)
    expect(scripts).toHaveLength(1)
  })

  it('onerror 清理已注入脚本并清空单例，随后可重试成功', async () => {
    const { scripts, inject } = makeInjector()
    const win: { AMap?: AmapNamespace } = {}
    const doc = {} as Document

    const failed = loadAmap({ key: 'k', inject, win, doc, timeoutMs: 1000 })
    scripts[0].callbacks.onError()
    await expect(failed).resolves.toBeNull()
    expect(scripts[0].removed).toBe(true)

    const retried = loadAmap({ key: 'k', inject, win, doc, timeoutMs: 1000 })
    expect(scripts).toHaveLength(2)
    win.AMap = fakeAMap
    scripts[1].callbacks.onLoad()
    await expect(retried).resolves.toBe(fakeAMap)
  })

  it('8s 超时后清理脚本并返回 null，允许下一次重试', async () => {
    vi.useFakeTimers()
    const { scripts, inject } = makeInjector()
    const win: { AMap?: AmapNamespace } = {}
    const doc = {} as Document

    expect(AMAP_LOAD_TIMEOUT_MS).toBe(8000)
    let settled = false
    const pending = loadAmap({ key: 'k', inject, win, doc }).then((result) => {
      settled = true
      return result
    })

    await vi.advanceTimersByTimeAsync(AMAP_LOAD_TIMEOUT_MS - 1)
    expect(settled).toBe(false)
    expect(scripts[0].removed).toBe(false)

    await vi.advanceTimersByTimeAsync(1)
    await expect(pending).resolves.toBeNull()
    expect(scripts[0].removed).toBe(true)

    const retry = loadAmap({ key: 'k', inject, win, doc })
    expect(scripts).toHaveLength(2)
    expect(retry).not.toBe(pending)
    win.AMap = fakeAMap
    scripts[1].callbacks.onLoad()
    await expect(retry).resolves.toBe(fakeAMap)
  })

  it('onload 时全局仍无 AMap 视为失败，清理脚本后可重试', async () => {
    const { scripts, inject } = makeInjector()
    const win: { AMap?: AmapNamespace } = {}
    const doc = {} as Document

    const first = loadAmap({ key: 'k', inject, win, doc, timeoutMs: 1000 })
    scripts[0].callbacks.onLoad()
    await expect(first).resolves.toBeNull()
    expect(scripts[0].removed).toBe(true)

    const second = loadAmap({ key: 'k', inject, win, doc, timeoutMs: 1000 })
    expect(scripts).toHaveLength(2)
    win.AMap = fakeAMap
    scripts[1].callbacks.onLoad()
    await expect(second).resolves.toBe(fakeAMap)
  })

  it('注入器同步失败时也会移除返回的脚本句柄', async () => {
    const scripts: InjectedScript[] = []
    const inject = (src: string, callbacks: AmapScriptCallbacks) => {
      callbacks.onError()
      const record: InjectedScript = { src, callbacks, removed: false }
      scripts.push(record)
      return {
        remove: () => {
          record.removed = true
        },
      }
    }
    await expect(
      loadAmap({ key: 'k', inject, win: {}, doc: {} as Document, timeoutMs: 1000 }),
    ).resolves.toBeNull()
    expect(scripts).toHaveLength(1)
    expect(scripts[0].removed).toBe(true)
  })

  it('注入器抛错时返回 null 而不抛出', async () => {
    const inject = vi.fn(() => {
      throw new Error('boom')
    })
    await expect(
      loadAmap({ key: 'k', inject, win: {}, doc: {} as Document, timeoutMs: 1000 }),
    ).resolves.toBeNull()
    expect(inject).toHaveBeenCalledTimes(1)
  })

  it('页面已存在 AMap 时直接复用，不注入脚本', async () => {
    const { scripts, inject } = makeInjector()
    const win = { AMap: fakeAMap }
    await expect(loadAmap({ key: 'k', inject, win, doc: {} as Document })).resolves.toBe(
      fakeAMap,
    )
    expect(scripts).toHaveLength(0)
  })

  it('默认注入器创建 script，onerror 时移除节点', async () => {
    const { doc, appended } = makeFakeDocument()
    const win: { AMap?: AmapNamespace } = {}
    const pending = loadAmap({ key: 'k', win, doc, timeoutMs: 1000 })

    expect(appended).toHaveLength(1)
    const script = appended[0]
    expect(script.src).toBe(AMAP_SCRIPT_BASE + 'k')
    expect(script.async).toBe(true)

    script.onerror?.()
    await expect(pending).resolves.toBeNull()
    expect(script.removed).toBe(true)
    expect(script.onload).toBeNull()
  })

  it('getLoadedAmap 与 preloadAmap：无 Key 零请求，有 Key 复用单例并同步可读', async () => {
    const { scripts, inject } = makeInjector()
    const win: { AMap?: AmapNamespace } = {}
    const doc = {} as Document

    expect(getLoadedAmap(win)).toBeNull()
    await expect(preloadAmap({ key: '', inject, win, doc })).resolves.toBeNull()
    expect(scripts).toHaveLength(0)

    const pre = preloadAmap({ key: 'k', inject, win, doc, timeoutMs: 1000 })
    const second = loadAmap({ key: 'k', inject, win, doc, timeoutMs: 1000 })
    expect(scripts).toHaveLength(1)

    win.AMap = fakeAMap
    scripts[0].callbacks.onLoad()
    await expect(pre).resolves.toBe(fakeAMap)
    await expect(second).resolves.toBe(fakeAMap)
    expect(getLoadedAmap(win)).toBe(fakeAMap)
  })
})
