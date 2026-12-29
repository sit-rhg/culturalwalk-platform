import type { Schemas } from '@/api/types'
import { snapshotText } from '@/modules/review-queue/diff'
import { isSubmissionCurrentlyPublished } from '@/modules/review-queue/state'

export interface TaskLabelTask {
  id?: string | null
  submission_id?: string | null
}

export interface TaskLabelDeps {
  fetchSubmission: (submissionId: string) => Promise<Schemas['SubmissionDetail']>
  fetchRouteDetail: (routeId: string) => Promise<Schemas['RouteDetail']>
}

export interface TaskLabelsResult {
  publishedSubmissionIds: string[]
  labels: Record<string, string>
}

export interface TaskLabelsLoader {
  invalidate: () => void
  load: (
    tasks: readonly TaskLabelTask[],
    previousPublished: readonly string[],
    previousLabels: Readonly<Record<string, string>>,
  ) => Promise<TaskLabelsResult | null>
}

export function createTaskLabelsLoader(deps: TaskLabelDeps): TaskLabelsLoader {
  let seq = 0

  return {
    invalidate() {
      seq += 1
    },

    async load(tasks, previousPublished, previousLabels) {
      const requestSeq = ++seq
      const pending = tasks.filter((task) => task.submission_id)
      const activeIds = new Set(pending.map((task) => task.submission_id as string))
      const resolved = new Map<string, boolean>()
      const labelEntries: Array<readonly [string, string]> = []
      const routeRequests = new Map<string, Promise<Schemas['RouteDetail'] | null>>()

      function loadRoute(routeId: string): Promise<Schemas['RouteDetail'] | null> {
        let request = routeRequests.get(routeId)
        if (!request) {
          request = deps.fetchRouteDetail(routeId).catch(() => null)
          routeRequests.set(routeId, request)
        }
        return request
      }

      await Promise.all(
        pending.map(async (task) => {
          const submissionId = task.submission_id as string
          try {
            const detail = await deps.fetchSubmission(submissionId)
            const title = snapshotText(detail.snapshot, 'title') || '未命名路线'
            const author = detail.author?.username ?? '未知作者'
            labelEntries.push([task.id ?? '', title + ' · ' + author])

            // Only a complete check is allowed to flip the hidden state. A failed
            // fetch leaves the submission unresolved so the previous value survives.
            let published: boolean | undefined
            if (!detail.current_publication_id) {
              published = false
            } else if (detail.route_id) {
              const route = await loadRoute(detail.route_id)
              if (route) published = isSubmissionCurrentlyPublished(detail, route)
            }
            if (published !== undefined) resolved.set(submissionId, published)
          } catch {
            // Leave unresolved; stale/failed responses must not re-show the publish button.
          }
        }),
      )

      if (requestSeq !== seq) return null

      const nextPublished = new Set<string>()
      for (const id of previousPublished) {
        if (activeIds.has(id)) nextPublished.add(id)
      }
      for (const [id, published] of resolved) {
        if (!activeIds.has(id)) continue
        if (published) nextPublished.add(id)
        else nextPublished.delete(id)
      }

      const nextLabels = { ...previousLabels }
      for (const [taskId, label] of labelEntries) {
        if (taskId && label) nextLabels[taskId] = label
      }
      return { publishedSubmissionIds: [...nextPublished], labels: nextLabels }
    },
  }
}
