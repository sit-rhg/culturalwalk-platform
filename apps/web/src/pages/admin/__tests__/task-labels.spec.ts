import { describe, expect, it } from 'vitest'
import type { Schemas } from '@/api/types'
import { createTaskLabelsLoader } from '../task-labels'

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason?: unknown) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

function submission(
  overrides: Partial<Schemas['SubmissionDetail']>,
): Schemas['SubmissionDetail'] {
  return {
    id: 's-1',
    snapshot: { title: '测试路线' },
    ...overrides,
  } as Schemas['SubmissionDetail']
}

const route = (versionId: string): Schemas['RouteDetail'] =>
  ({ id: 'r-1', version_id: versionId }) as Schemas['RouteDetail']

describe('admin task labels loader', () => {
  it('旧请求晚返回不能覆盖新请求结果', async () => {
    const pending = deferred<Schemas['SubmissionDetail']>()
    const loader = createTaskLabelsLoader({
      fetchSubmission: () => pending.promise,
      fetchRouteDetail: async () => route('v1'),
    })

    const stale = loader.load([{ id: 't-1', submission_id: 's-1' }], [], {})
    const latest = await loader.load([], [], {})
    expect(latest).toEqual({ publishedSubmissionIds: [], labels: {} })

    pending.resolve(submission({ current_publication_id: 'pub-r-1', route_id: 'r-1', version_id: 'v1' }))
    await expect(stale).resolves.toBeNull()
  })

  it('刷新失败保留之前隐藏状态，但移出任务集合和已确认下线的 ID 会被清除', async () => {
    const loader = createTaskLabelsLoader({
      fetchSubmission: async (submissionId) => {
        if (submissionId === 's-keep') throw new Error('network down')
        return submission({
          id: submissionId,
          route_id: 'r-1',
          version_id: 'v2',
          current_publication_id: null,
        })
      },
      fetchRouteDetail: async () => route('v2'),
    })

    const result = await loader.load(
      [
        { id: 't-keep', submission_id: 's-keep' },
        { id: 't-removed', submission_id: 's-unpub' },
      ],
      ['s-keep', 's-removed', 's-unpub'],
      { 't-keep': '旧标签' },
    )

    expect(result?.publishedSubmissionIds).toEqual(['s-keep'])
    expect(result?.labels['t-keep']).toBe('旧标签')
  })

  it('路线详情瞬时失败时不把已隐藏投稿误判为未发布', async () => {
    const loader = createTaskLabelsLoader({
      fetchSubmission: async () =>
        submission({
          current_publication_id: 'pub-r-1',
          route_id: 'r-1',
          version_id: 'v2',
        }),
      fetchRouteDetail: async () => {
        throw new Error('route detail timeout')
      },
    })

    const result = await loader.load(
      [{ id: 't-1', submission_id: 's-1' }],
      ['s-1'],
      {},
    )
    expect(result?.publishedSubmissionIds).toEqual(['s-1'])
  })

  it('投稿版本就是当前在架版本时隐藏，v2 过审但 v1 在线时不隐藏', async () => {
    let onlineVersion = 'v2'
    const loader = createTaskLabelsLoader({
      fetchSubmission: async () =>
        submission({
          current_publication_id: 'pub-r-1',
          route_id: 'r-1',
          version_id: 'v2',
        }),
      fetchRouteDetail: async () => route(onlineVersion),
    })

    const hidden = await loader.load([{ id: 't-1', submission_id: 's-1' }], [], {})
    expect(hidden?.publishedSubmissionIds).toEqual(['s-1'])

    onlineVersion = 'v1'
    const visible = await loader.load([{ id: 't-1', submission_id: 's-1' }], ['s-1'], {})
    expect(visible?.publishedSubmissionIds).toEqual([])
  })
})
