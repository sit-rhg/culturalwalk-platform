<script setup lang="ts">
// 创作页：左栏草稿列表，右栏草稿元数据 + 节点与文化来源编辑器。
// 排序/删除/新增/勾选来源只改本地数组，点「保存节点」一次性 PUT 回接口；
// 头部元数据点「保存基本信息」走 PATCH + If-Match；编辑中且未发布的草稿可删除。
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { RouterLink, useRoute, useRouter } from 'vue-router'

import type { Schemas } from '@/api/types'
import { isStaleDraftVersion } from '@/api/adapters'
import {
  contributePlaceFact,
  createDraft as apiCreateDraft,
  deleteDraft as apiDeleteDraft,
  fetchAllPlaces,
  fetchDraftDetail,
  fetchMyDrafts,
  fetchPlaceDetail,
  patchDraft,
} from '@/api/endpoints'
import { ApiError, api } from '@/shared/api'
import { AUDIENCE_OPTIONS } from '@/shared/audience'
import { confidenceLabel, draftStateLabel, shortDate, transportLabel } from '@/shared/format'
import { isLoggedIn } from '@/shared/session'
import { safeUuid } from '@/shared/uuid'
import MediaUploader from '@/modules/media-upload/MediaUploader.vue'
import { uploadMedia, validateMediaFile } from '@/modules/media-upload/media-client'
import { useMediaUpload } from '@/modules/media-upload/use-media-upload'
import EmptyState from '@/shared/ui/EmptyState.vue'
import Modal from '@/shared/ui/Modal.vue'
import Skeleton from '@/shared/ui/Skeleton.vue'

import { mergeDraftBaseline, useAuthoringCover } from './cover'

import {
  THEME_TAG_OPTIONS,
  TRANSPORT_OPTIONS,
  buildNodePayload,
  canDeleteDraft,
  costText,
  costUnknownHint,
  extractPlaceSources,
  moveNode,
  removeNode,
  toEditableNode,
  toggleSourceId,
  validateDraftMeta,
  validateNodes,
} from './draft'
import type { EditableNode, PlaceSourceOption } from './draft'
import { createDraftLoader } from './load'
import {
  NODE_MEDIA_FULL_NOTICE,
  NODE_MEDIA_MAX,
  findUnsavedNewMediaIds,
  isNodeMediaFull,
  nodeMediaCount,
  nodeMediaImageSrc,
  nodeMediaPlaceholder,
  nodeMediaProcessingCount,
  nodeMediaProcessingNotice,
  nodeMediaResolver,
  nodeMediaUploadStatus,
  sanitizeNodeMediaHref,
  staleDraftMergeNotice,
} from './node-media'
import type { NodeMediaUploadItem, NodeMediaView } from './node-media'
import { saveDraftNodes } from './save'

type Audience = Schemas['Audience']
type Draft = Schemas['RouteDraft']
type DraftDetail = Schemas['RouteDraftDetail']
type Place = Schemas['Place']
type PlaceDetail = Schemas['PlaceDetail']

const route = useRoute()
const router = useRouter()

const loggedIn = isLoggedIn
const authError = ref(false)

const drafts = ref<Draft[]>([])
const loadingDrafts = ref(false)
const listError = ref('')

const detail = ref<DraftDetail | null>(null)
const nodes = ref<EditableNode[]>([])
const loadingDetail = ref(false)
const detailError = ref('')
const saving = ref(false)
const saveNotice = ref('')
const savedSnapshot = ref('')

/** 节点实拍图回显与上传：media_asset_ids 是唯一事实来源，这里的映射只负责展示。 */
const nodeMediaViews = reactive<Record<string, NodeMediaView>>({})
const nodeMediaError = reactive<Record<string, string>>({})
const nodeMediaInput = ref<HTMLInputElement | null>(null)
const nodeMediaTargetUid = ref('')
const nodeUploads = new Map<string, ReturnType<typeof useMediaUpload>>()

/** 头部元数据表单（与 detail 同步，保存走 PATCH /route-drafts/{id} + If-Match） */
const metaForm = reactive({
  title: '',
  summary: '',
  theme_tags: [] as string[],
  duration_minutes: '',
  audience: [] as Audience[],
})
const savingMeta = ref(false)
const metaNotice = ref('')
const metaError = ref('')
const deleteModalOpen = ref(false)
const deleting = ref(false)

/** 详情加载只认最后一次：切草稿时旧请求直接 abort，晚到的响应不会覆盖新草稿 */
const draftLoader = createDraftLoader<DraftDetail>((id, signal) =>
  api.get<DraftDetail>('/route-drafts/' + id, { signal }),
)

const createOpen = ref(false)
// 有草稿待选时由编辑区空态次操作承接新建入口，避免两个同名按钮。
const showHeaderCreate = computed(
  () =>
    drafts.value.length === 0 ||
    detail.value !== null ||
    createOpen.value ||
    loadingDetail.value ||
    detailError.value !== '',
)
const creating = ref(false)
const createError = ref('')
const createForm = reactive({
  title: '',
  summary: '',
  theme_tags: [] as string[],
  duration_minutes: '',
  audience: [] as Audience[],
})

const addOpen = ref(false)
const addError = ref('')
const addForm = reactive({ placeId: '', stayMinutes: 60 })
const places = ref<Place[]>([])
let placesLoaded = false

/** 节点文化来源面板状态：按 place_id 缓存地点详情（含 facts/sources） */
const expandedSources = ref<Record<string, boolean>>({})
const placeDetailCache = ref<Record<string, PlaceDetail>>({})
const placeLoading = ref<Record<string, boolean>>({})
const placeLoadError = ref<Record<string, string>>({})

/** 节点内联「+ 补充新来源」小表单状态（按 node.uid 隔离） */
const contribOpen = ref<Record<string, boolean>>({})
const contribSubmitting = ref<Record<string, boolean>>({})
const contribError = ref<Record<string, string>>({})
const contribForms = ref<
  Record<string, { claim: string; title: string; url: string; publisher: string }>
>({})

const editable = computed(() => detail.value?.state === 'EDITING')
const deletable = computed(() => canDeleteDraft(detail.value))
const dirty = computed(
  () => editable.value && savedSnapshot.value !== JSON.stringify(buildNodePayload(nodes.value)),
)
const processingMediaCount = computed(() => nodeMediaProcessingCount(nodes.value))

function errorText(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 401) authError.value = true
    return error.message
  }
  return '网络异常，请稍后再试'
}

function clearNodeMediaErrors(): void {
  for (const uid of Object.keys(nodeMediaError)) delete nodeMediaError[uid]
}

function resetNodeUploads(): void {
  for (const upload of nodeUploads.values()) upload.dispose()
  nodeUploads.clear()
  nodeMediaTargetUid.value = ''
  clearNodeMediaErrors()
}

/** 只解析展示用的 URL；任何失败都落到占位卡，绝不改动节点上的 media_asset_ids。 */
async function ensureNodeMediaViews(list: readonly EditableNode[]): Promise<void> {
  const views = await nodeMediaResolver.resolveAll(list)
  for (const [id, view] of Object.entries(views)) nodeMediaViews[id] = view
}

function hasNodePending(node: EditableNode): boolean {
  return (node._media_pending?.length ?? 0) > 0
}

function pickNodeMedia(node: EditableNode): void {
  if (!editable.value || saving.value || isNodeMediaFull(node) || hasNodePending(node)) return
  nodeMediaTargetUid.value = node.uid
  nodeMediaError[node.uid] = ''
  if (nodeMediaInput.value) {
    nodeMediaInput.value.value = ''
    nodeMediaInput.value.click()
  }
}

async function onNodeMediaFileChange(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement | null
  const file = input?.files?.[0] ?? null
  if (input) input.value = ''
  const uid = nodeMediaTargetUid.value
  nodeMediaTargetUid.value = ''
  if (!file || !uid) return
  const node = nodes.value.find((item) => item.uid === uid)
  if (!node) return
  nodeMediaError[node.uid] = ''
  const invalid = validateMediaFile(file)
  if (invalid) {
    nodeMediaError[node.uid] = invalid
    return
  }
  if (!editable.value || isNodeMediaFull(node) || hasNodePending(node)) return
  await startNodeMediaUpload(node, file)
}

async function startNodeMediaUpload(node: EditableNode, file: File): Promise<void> {
  const localKey = safeUuid()
  const pending = reactive<NodeMediaUploadItem>({
    localKey,
    fileName: file.name,
    assetId: '',
    state: 'uploading',
    progress: 0,
    error: '',
  })
  node._media_pending = [pending]
  const upload = useMediaUpload({
    uploader: (options) =>
      uploadMedia({
        ...options,
        onProgress: (percent) => {
          pending.progress = Math.min(100, Math.max(0, Math.round(percent)))
          options.onProgress?.(percent)
        },
        onPhase: (phase) => {
          pending.state = phase
          options.onPhase?.(phase)
        },
        onAssetId: (id) => {
          pending.assetId = id
          options.onAssetId?.(id)
        },
      }),
  })
  nodeUploads.set(localKey, upload)
  try {
    await upload.selectFile(file)
    // 上传期间用户可能已移除节点/取消这张图，此时旧回调不得回写。
    if (!(node._media_pending ?? []).some((item) => item.localKey === localKey)) return
    pending.state = upload.state.value
    pending.progress = upload.progress.value
    pending.assetId = upload.assetId.value
    pending.error = upload.error.value
    const remaining = (node._media_pending ?? []).filter((item) => item.localKey !== localKey)
    node._media_pending = remaining
    if (upload.state.value === 'clean') {
      const id = upload.assetId.value
      const ids = node.media_asset_ids ?? []
      if (id && !ids.includes(id) && ids.length < NODE_MEDIA_MAX) {
        node.media_asset_ids = [...ids, id]
        node._media_states = { ...(node._media_states ?? {}), [id]: 'clean' }
        nodeMediaViews[id] = nodeMediaResolver.remember(id, upload.assetUrl.value)
      }
      return
    }
    if (upload.state.value !== 'idle') {
      nodeMediaError[node.uid] =
        pending.error || nodeMediaUploadStatus(pending)
    }
  } finally {
    upload.dispose()
    nodeUploads.delete(localKey)
  }
}

function cancelNodeMediaUpload(node: EditableNode, localKey: string): void {
  if (!editable.value || saving.value) return
  const upload = nodeUploads.get(localKey)
  node._media_pending = (node._media_pending ?? []).filter((item) => item.localKey !== localKey)
  nodeUploads.delete(localKey)
  upload?.dispose()
}

/** 只从节点数组移出绑定，不调 DELETE /media/{id}：同一资产可能被别的草稿或封面复用。 */
function removeNodeMedia(node: EditableNode, mediaId: string): void {
  if (!editable.value || saving.value) return
  node.media_asset_ids = (node.media_asset_ids ?? []).filter((id) => id !== mediaId)
  if (node._media_states && mediaId in node._media_states) {
    const next = { ...node._media_states }
    delete next[mediaId]
    node._media_states = next
  }
}

function onNodeMediaImageError(mediaId: string): void {
  nodeMediaViews[mediaId] = nodeMediaResolver.markBroken(mediaId)
}

function nodeMediaImageUrl(mediaId: string): string | null {
  return nodeMediaImageSrc(nodeMediaViews[mediaId]?.url)
}

function nodeMediaHref(mediaId: string): string | null {
  return sanitizeNodeMediaHref(nodeMediaViews[mediaId]?.url)
}

/** 路线封面：Mock 与真实模式都写云端草稿字段；只有旧暂存迁移失败时才保留手动重试入口 */
const {
  cover,
  coverStaged,
  coverSaving,
  coverBusy,
  coverError,
  coverManualSync,
  coverNotice,
  syncFromDetail: syncCoverFromDetail,
  clear: clearCoverState,
  changeCover: onCoverChange,
  flushPending: flushPendingCover,
  retryPendingSync: retryPendingCover,
  setBusy: setCoverBusy,
} = useAuthoringCover({
  detail,
  editable,
  isOtherSaving: () => saving.value || savingMeta.value,
  formatError: errorText,
})

const metaSnapshot = ref('')

function metaDigest(): string {
  return JSON.stringify({
    title: metaForm.title.trim(),
    summary: metaForm.summary.trim(),
    theme_tags: [...metaForm.theme_tags],
    duration_minutes: metaForm.duration_minutes.trim(),
    audience: [...metaForm.audience],
  })
}

const metaDirty = computed(() => detail.value !== null && metaDigest() !== metaSnapshot.value)

const availableThemeTags = computed(() => {
  const seen = new Set<string>(THEME_TAG_OPTIONS)
  const merged = [...THEME_TAG_OPTIONS]
  for (const tag of metaForm.theme_tags) {
    if (tag && !seen.has(tag)) {
      seen.add(tag)
      merged.push(tag)
    }
  }
  return merged
})

function syncMetaForm(draft: Draft): void {
  metaForm.title = draft.title ?? ''
  metaForm.summary = draft.summary ?? ''
  metaForm.theme_tags = [...(draft.theme_tags ?? [])]
  metaForm.duration_minutes = draft.duration_minutes != null ? String(draft.duration_minutes) : ''
  metaForm.audience = [...(draft.audience ?? [])]
  metaSnapshot.value = metaDigest()
  metaError.value = ''
}

function applyDetail(res: DraftDetail, options: { preserveDirtyMeta?: boolean } = {}): void {
  resetNodeUploads()
  detail.value = res
  if (!options.preserveDirtyMeta || !metaDirty.value) {
    syncMetaForm(res)
  }
  syncCoverFromDetail(res)
  nodes.value = (res.nodes ?? []).map(toEditableNode)
  savedSnapshot.value = JSON.stringify(buildNodePayload(nodes.value))
  void ensureNodeMediaViews(nodes.value)
  addOpen.value = false
  addError.value = ''
  expandedSources.value = {}
  contribOpen.value = {}
}

async function loadDrafts(): Promise<void> {
  if (!loggedIn.value) return
  loadingDrafts.value = true
  listError.value = ''
  try {
    drafts.value = await fetchMyDrafts()
  } catch (error) {
    listError.value = errorText(error)
  } finally {
    loadingDrafts.value = false
  }
}

async function loadDetail(id: string): Promise<void> {
  if (!loggedIn.value) return
  // 切草稿/重载时先作废旧封面请求的序列，避免晚到的响应回写新草稿。
  clearCoverState()
  resetNodeUploads()
  loadingDetail.value = true
  detailError.value = ''
  saveNotice.value = ''
  metaNotice.value = ''
  const result = await draftLoader.load(id)
  if (!result) return
  loadingDetail.value = false
  if (result.ok) {
    applyDetail(result.detail)
    void flushPendingCover()
    return
  }
  detail.value = null
  clearCoverState()
  resetNodeUploads()
  nodes.value = []
  savedSnapshot.value = ''
  detailError.value = errorText(result.error)
}

async function openDraft(id: string): Promise<void> {
  const current = typeof route.params.id === 'string' ? route.params.id : null
  if (current === id) {
    await loadDetail(id)
    return
  }
  await router.push({ name: 'authoring-edit', params: { id } })
}

function toggleCreate(): void {
  createOpen.value = !createOpen.value
  createError.value = ''
}

function closeCreate(): void {
  createOpen.value = false
  createError.value = ''
  createForm.title = ''
  createForm.summary = ''
  createForm.theme_tags = []
  createForm.duration_minutes = ''
  createForm.audience = []
}

function toggleStringItem<T extends string>(list: T[], value: T): void {
  const index = list.indexOf(value)
  if (index >= 0) list.splice(index, 1)
  else list.push(value)
}

async function createDraft(): Promise<void> {
  createError.value = ''
  const err = validateDraftMeta({
    title: createForm.title,
    durationMinutes: createForm.duration_minutes,
  })
  if (err) {
    createError.value = err
    return
  }
  creating.value = true
  try {
    const durationVal = createForm.duration_minutes.trim()
      ? Number(createForm.duration_minutes.trim())
      : null
    const created = await apiCreateDraft({
      title: createForm.title.trim(),
      summary: createForm.summary.trim() || null,
      theme_tags: [...createForm.theme_tags],
      duration_minutes: durationVal,
      audience: [...createForm.audience],
    })
    closeCreate()
    await loadDrafts()
    await openDraft(created.id)
  } catch (error) {
    createError.value = errorText(error)
  } finally {
    creating.value = false
  }
}

async function saveMeta(): Promise<void> {
  if (
    !detail.value ||
    !editable.value ||
    savingMeta.value ||
    coverBusy.value ||
    coverSaving.value
  )
    return
  metaError.value = ''
  metaNotice.value = ''
  const invalid = validateDraftMeta({
    title: metaForm.title,
    summary: metaForm.summary,
    durationMinutes: metaForm.duration_minutes,
  })
  if (invalid) {
    metaError.value = invalid
    return
  }
  savingMeta.value = true
  const current = detail.value
  const targetId = current.id
  try {
    const durationVal = metaForm.duration_minutes.trim()
      ? Number(metaForm.duration_minutes.trim())
      : null
    const updated = await patchDraft(
      targetId,
      {
        title: metaForm.title.trim(),
        summary: metaForm.summary.trim() || null,
        theme_tags: [...metaForm.theme_tags],
        duration_minutes: durationVal,
        audience: [...metaForm.audience],
      },
      current.lock_version,
    )
    if (detail.value?.id !== targetId) return
    detail.value = { ...detail.value, ...updated }
    syncMetaForm(updated)
    metaNotice.value = '基本信息已保存'
    await loadDrafts()
  } catch (error) {
    if (detail.value?.id !== targetId) return
    if (isStaleDraftVersion(error)) {
      const conflictMsg = '草稿已在别处更新，已自动刷新为最新版本，请核对后重试'
      try {
        const latest = await fetchDraftDetail(targetId)
        if (detail.value?.id === targetId) {
          // 只吸收最新锁版本和基线，保留用户正在编辑的表单与节点。
          detail.value = mergeDraftBaseline(detail.value, latest)
        }
      } catch {
        /* 保持错误提示 */
      }
      metaError.value = conflictMsg
    } else {
      metaError.value = errorText(error)
    }
  } finally {
    savingMeta.value = false
  }
}

async function confirmDeleteDraft(): Promise<void> {
  if (!detail.value || !deletable.value || deleting.value) return
  deleting.value = true
  metaError.value = ''
  const targetId = detail.value.id
  try {
    await apiDeleteDraft(targetId)
    deleteModalOpen.value = false
    detail.value = null
    nodes.value = []
    savedSnapshot.value = ''
    await loadDrafts()
    await router.push({ name: 'authoring' })
  } catch (error) {
    metaError.value = errorText(error)
    deleteModalOpen.value = false
  } finally {
    deleting.value = false
  }
}

async function save(): Promise<void> {
  if (
    !detail.value ||
    !editable.value ||
    saving.value ||
    coverBusy.value ||
    coverSaving.value ||
    processingMediaCount.value > 0
  )
    return
  detailError.value = ''
  saveNotice.value = ''
  const invalid = validateNodes(nodes.value)
  if (invalid) {
    detailError.value = invalid
    return
  }
  saving.value = true
  const draft = detail.value
  const targetId = draft.id
  try {
    const result = await saveDraftNodes(targetId, buildNodePayload(nodes.value), draft.lock_version)
    if (detail.value?.id !== targetId) return
    if (result.ok) {
      applyDetail(result.draft, { preserveDirtyMeta: true })
      saveNotice.value = '已保存'
      await loadDrafts()
    } else if (result.stale) {
      if (result.draft) {
        const current = detail.value
        if (current && current.id === targetId) {
          // 412 只更新锁版本和基线，保留用户尚未保存的节点编辑与刚上传成功的新图。
          const unsavedNewCount = findUnsavedNewMediaIds(
            nodes.value,
            result.draft.nodes ?? [],
          ).length
          detail.value = mergeDraftBaseline(current, result.draft)
          detailError.value = staleDraftMergeNotice(unsavedNewCount)
        }
      } else {
        detailError.value = result.message
      }
    } else {
      detailError.value = errorText(result.error)
    }
  } finally {
    saving.value = false
  }
}

async function ensurePlaces(): Promise<void> {
  if (placesLoaded) return
  places.value = await fetchAllPlaces()
  placesLoaded = true
}

function openAddNode(): void {
  addOpen.value = true
  addError.value = ''
  void ensurePlaces().catch((error: unknown) => {
    addError.value = errorText(error)
  })
}

function addNode(): void {
  addError.value = ''
  const place = places.value.find((item) => item.id === addForm.placeId)
  if (!place) {
    addError.value = '先选一个地点'
    return
  }
  const stay = Math.round(Number(addForm.stayMinutes))
  if (!Number.isFinite(stay) || stay < 10 || stay > 480) {
    addError.value = '停留分钟要在 10–480 之间'
    return
  }
  nodes.value.push({
    uid: safeUuid(),
    place_id: place.id,
    name: place.name,
    district: place.district ?? null,
    stay_minutes: stay,
    transport: 'walk',
    note: '',
    price_yuan: '',
    source_ids: [],
    media_asset_ids: [],
  })
  addOpen.value = false
  addForm.placeId = ''
  addForm.stayMinutes = 60
}

function move(index: number, delta: number): void {
  nodes.value = moveNode(nodes.value, index, index + delta)
}

function remove(index: number): void {
  const target = nodes.value[index]
  if (target) {
    for (const pending of target._media_pending ?? []) {
      nodeUploads.get(pending.localKey)?.dispose()
      nodeUploads.delete(pending.localKey)
    }
    delete nodeMediaError[target.uid]
  }
  nodes.value = removeNode(nodes.value, index)
}

/* ---------------- 节点文化来源勾选与补充（REQ-02） ---------------- */

async function loadPlaceSources(placeId: string, force = false): Promise<void> {
  if (!placeId) return
  if (!force && placeDetailCache.value[placeId]) return
  placeLoading.value = { ...placeLoading.value, [placeId]: true }
  placeLoadError.value = { ...placeLoadError.value, [placeId]: '' }
  try {
    const placeDetail = await fetchPlaceDetail(placeId)
    placeDetailCache.value = { ...placeDetailCache.value, [placeId]: placeDetail }
  } catch (error) {
    placeLoadError.value = { ...placeLoadError.value, [placeId]: errorText(error) }
  } finally {
    placeLoading.value = { ...placeLoading.value, [placeId]: false }
  }
}

function toggleSourcesPanel(node: EditableNode): void {
  const next = !expandedSources.value[node.uid]
  expandedSources.value = { ...expandedSources.value, [node.uid]: next }
  if (next && node.place_id) {
    void loadPlaceSources(node.place_id)
  }
}

function sourcesForNode(node: EditableNode): PlaceSourceOption[] {
  return extractPlaceSources(placeDetailCache.value[node.place_id])
}

function onToggleNodeSource(node: EditableNode, sourceId: string): void {
  if (!editable.value) return
  node.source_ids = toggleSourceId(node.source_ids, sourceId)
}

function openContribForm(node: EditableNode): void {
  if (!contribForms.value[node.uid]) {
    contribForms.value = {
      ...contribForms.value,
      [node.uid]: { claim: '', title: '', url: '', publisher: '' },
    }
  }
  contribOpen.value = { ...contribOpen.value, [node.uid]: !contribOpen.value[node.uid] }
  contribError.value = { ...contribError.value, [node.uid]: '' }
}

async function submitContribution(node: EditableNode): Promise<void> {
  if (!editable.value || !node.place_id) return
  const form = contribForms.value[node.uid]
  if (!form) return
  const claim = form.claim.trim()
  const title = form.title.trim()
  if (!claim) {
    contribError.value = { ...contribError.value, [node.uid]: '请填写文化说明' }
    return
  }
  if (!title) {
    contribError.value = { ...contribError.value, [node.uid]: '请填写来源标题' }
    return
  }
  const rawUrl = form.url.trim()
  if (rawUrl) {
    if (rawUrl.length > 2048) {
      contribError.value = { ...contribError.value, [node.uid]: '来源链接过长（最多 2048 字符）' }
      return
    }
    try {
      const parsed = new URL(rawUrl)
      if ((parsed.protocol !== 'http:' && parsed.protocol !== 'https:') || !parsed.hostname) {
        throw new Error('invalid')
      }
    } catch {
      contribError.value = {
        ...contribError.value,
        [node.uid]: '来源链接需以 http:// 或 https:// 开头',
      }
      return
    }
  }
  contribSubmitting.value = { ...contribSubmitting.value, [node.uid]: true }
  contribError.value = { ...contribError.value, [node.uid]: '' }
  try {
    const created = await contributePlaceFact(node.place_id, {
      claim,
      source: {
        title,
        url: form.url.trim() || null,
        publisher: form.publisher.trim() || null,
      },
    })
    const newSourceId = created.sources?.[0]?.id
    await loadPlaceSources(node.place_id, true)
    if (newSourceId && !node.source_ids.includes(newSourceId)) {
      node.source_ids = [...node.source_ids, newSourceId]
    }
    contribForms.value = {
      ...contribForms.value,
      [node.uid]: { claim: '', title: '', url: '', publisher: '' },
    }
    contribOpen.value = { ...contribOpen.value, [node.uid]: false }
    saveNotice.value = '已补充待核实来源并勾选到当前节点，请点下方「保存」写入草稿'
  } catch (error) {
    contribError.value = { ...contribError.value, [node.uid]: errorText(error) }
  } finally {
    contribSubmitting.value = { ...contribSubmitting.value, [node.uid]: false }
  }
}

watch(
  loggedIn,
  (value) => {
    if (value) {
      authError.value = false
      void loadDrafts()
      const id = typeof route.params.id === 'string' ? route.params.id : null
      if (id) void loadDetail(id)
    } else {
      drafts.value = []
      detail.value = null
      clearCoverState()
      resetNodeUploads()
      nodes.value = []
      loadingDetail.value = false
    }
  },
  { immediate: true },
)

watch(
  () => route.params.id,
  (id) => {
    if (typeof id === 'string' && id) void loadDetail(id)
    else {
      draftLoader.cancel()
      loadingDetail.value = false
      detail.value = null
      clearCoverState()
      resetNodeUploads()
      nodes.value = []
      savedSnapshot.value = ''
      saveNotice.value = ''
      detailError.value = ''
    }
  },
)

onBeforeUnmount(() => {
  draftLoader.cancel()
  resetNodeUploads()
})
</script>

<template>
  <div class="authoring">
    <template v-if="!loggedIn || authError">
      <h1>创作路线</h1>
      <p class="muted">把你的走法写成一条可发布的路线。</p>
      <EmptyState title="请先登录" hint="登录后才能新建和保存草稿。">
        <RouterLink class="btn" to="/login">去登录</RouterLink>
      </EmptyState>
    </template>

    <template v-else>
      <div class="head">
        <div>
          <h1>创作路线</h1>
          <p class="muted">编辑草稿元数据、节点顺序与文化来源，保存后即可提交审核。</p>
        </div>
        <button
          v-if="showHeaderCreate"
          class="btn small"
          type="button"
          @click="toggleCreate"
        >
          {{ createOpen ? '收起' : '新建草稿' }}
        </button>
      </div>

      <form v-if="createOpen" class="card create" @submit.prevent="createDraft">
        <div class="field">
          <label class="label" for="new-title">标题（必填）</label>
          <input
            id="new-title"
            v-model="createForm.title"
            class="input"
            maxlength="60"
            placeholder="例如：城南旧事：第一师范与白沙井"
          />
        </div>
        <div class="field">
          <label class="label" for="new-summary">摘要（选填）</label>
          <textarea
            id="new-summary"
            v-model="createForm.summary"
            class="textarea"
            rows="2"
            maxlength="300"
            placeholder="一句话说清这条线讲什么"
          />
        </div>
        <div class="field">
          <span class="label">文化主题（可多选，发现页按此筛选）</span>
          <div class="chips">
            <button
              v-for="tag in THEME_TAG_OPTIONS"
              :key="tag"
              type="button"
              class="chip"
              :class="{ active: createForm.theme_tags.includes(tag) }"
              @click="toggleStringItem(createForm.theme_tags, tag)"
            >
              {{ tag }}
            </button>
          </div>
        </div>
        <div class="field">
          <label class="label" for="new-duration">建议时长（分钟，选填，例如 180）</label>
          <input
            id="new-duration"
            v-model="createForm.duration_minutes"
            class="input"
            inputmode="numeric"
            placeholder="10–1440 分钟"
          />
        </div>
        <div class="field">
          <span class="label">适合人群（可多选，选填）</span>
          <div class="chips">
            <button
              v-for="option in AUDIENCE_OPTIONS"
              :key="option.value"
              type="button"
              class="chip"
              :class="{ active: createForm.audience.includes(option.value) }"
              @click="toggleStringItem(createForm.audience, option.value)"
            >
              {{ option.label }}
            </button>
          </div>
        </div>
        <p v-if="createError" class="error-text" role="alert">{{ createError }}</p>
        <div class="row">
          <button class="btn" type="submit" :disabled="creating">
            {{ creating ? '创建中…' : '创建' }}
          </button>
          <button class="btn ghost small" type="button" @click="closeCreate">取消</button>
        </div>
      </form>

      <div class="columns">
        <aside class="card">
          <p class="section-title">我的草稿</p>
          <Skeleton v-if="loadingDrafts" :lines="4" />
          <p v-else-if="listError" class="error-text" role="alert">{{ listError }}</p>
          <EmptyState v-else-if="!drafts.length" title="还没有草稿" hint="点右上角「新建草稿」开始。" />
          <ul v-else class="drafts">
            <li v-for="draft in drafts" :key="draft.id">
              <button
                type="button"
                class="draft"
                :class="{ active: draft.id === detail?.id }"
                @click="openDraft(draft.id)"
              >
                <span class="draft-title">{{ draft.title }}</span>
                <span class="badge">{{ draftStateLabel(draft.state) }}</span>
                <span class="muted mono">{{ shortDate(draft.updated_at) }}</span>
              </button>
            </li>
          </ul>
        </aside>

        <section class="card editor">
          <Skeleton v-if="loadingDetail" :lines="6" />
          <EmptyState
            role="alert"
            v-else-if="!detail && detailError"
            title="草稿加载失败"
            :hint="detailError"
          >
            <button
              v-if="typeof route.params.id === 'string' && route.params.id"
              type="button"
              class="btn small"
              @click="loadDetail(route.params.id)"
            >
              重试
            </button>
          </EmptyState>
          <EmptyState v-else-if="!detail" title="选一个草稿继续编辑" hint="或者先新建一个。">
            <button
              v-if="drafts.length > 0"
              class="btn ghost small"
              type="button"
              @click="createOpen = true"
            >
              新建草稿
            </button>
          </EmptyState>

          <template v-else>
            <div class="editor-head">
              <div>
                <p class="section-title">{{ detail.title }}</p>
                <p class="muted">
                  {{ draftStateLabel(detail.state) }} · 更新于 {{ shortDate(detail.updated_at) }}
                </p>
              </div>
              <div class="row">
                <span v-if="dirty" class="badge">节点未保存</span>
                <button
                  v-if="deletable"
                  type="button"
                  class="btn ghost small danger-btn"
                  @click="deleteModalOpen = true"
                >
                  删除草稿
                </button>
              </div>
            </div>

            <p v-if="!editable" class="locked">
              {{ draftStateLabel(detail.state) }}：已提交审核，不能再改
            </p>

            <!-- 草稿头部元数据编辑区（REQ-06） -->
            <form class="meta-box" @submit.prevent="saveMeta">
              <MediaUploader
                :key="detail.id"
                :model-value="cover"
                :editable="editable && !coverSaving && !saving && !savingMeta"
                @update:model-value="onCoverChange"
                @busy="setCoverBusy"
              />
              <p v-if="coverBusy" class="cover-hint" role="status" aria-live="polite">
                封面图片处理中，请稍候
              </p>
              <div v-if="coverStaged" class="cover-sync-row">
                <p class="cover-hint" role="status" aria-live="polite">
                  {{ coverNotice }}
                </p>
                <button
                  v-if="coverManualSync && editable"
                  class="btn ghost small"
                  type="button"
                  :disabled="coverSaving || saving || savingMeta"
                  @click="retryPendingCover"
                >
                  重试同步
                </button>
              </div>
              <p v-if="coverError" class="error-text" role="alert">{{ coverError }}</p>
              <div class="field">
                <label class="label" for="meta-title">路线标题</label>
                <input
                  id="meta-title"
                  v-model="metaForm.title"
                  class="input"
                  maxlength="60"
                  :disabled="!editable"
                />
              </div>
              <div class="field">
                <label class="label" for="meta-summary">路线摘要</label>
                <textarea
                  id="meta-summary"
                  v-model="metaForm.summary"
                  class="textarea"
                  rows="2"
                  maxlength="300"
                  placeholder="简要说明这条路线的文化脉络与特色"
                  :disabled="!editable"
                />
              </div>
              <div class="field">
                <span class="label">文化主题</span>
                <div class="chips">
                  <button
                    v-for="tag in availableThemeTags"
                    :key="tag"
                    type="button"
                    class="chip"
                    :class="{ active: metaForm.theme_tags.includes(tag) }"
                    :disabled="!editable"
                    @click="toggleStringItem(metaForm.theme_tags, tag)"
                  >
                    {{ tag }}
                  </button>
                </div>
              </div>
              <div class="meta-inline">
                <label class="field">
                  <span class="label">建议时长（分钟）</span>
                  <input
                    v-model="metaForm.duration_minutes"
                    class="input"
                    inputmode="numeric"
                    placeholder="如 180"
                    :disabled="!editable"
                  />
                </label>
              </div>
              <div class="field">
                <span class="label">适合人群</span>
                <div class="chips">
                  <button
                    v-for="option in AUDIENCE_OPTIONS"
                    :key="option.value"
                    type="button"
                    class="chip"
                    :class="{ active: metaForm.audience.includes(option.value) }"
                    :disabled="!editable"
                    @click="toggleStringItem(metaForm.audience, option.value)"
                  >
                    {{ option.label }}
                  </button>
                </div>
              </div>
              <p v-if="metaError" class="error-text" role="alert">{{ metaError }}</p>
              <p v-if="metaNotice" class="saved">{{ metaNotice }}</p>
              <div v-if="editable" class="row">
                <button
                  class="btn small"
                  type="submit"
                  :disabled="savingMeta || coverBusy || coverSaving"
                >
                  {{ savingMeta ? '保存中…' : '保存基本信息' }}
                </button>
              </div>
            </form>

            <p class="cost">
              预算：<strong>{{ costText(detail.cost) }}</strong>
              <span v-if="costUnknownHint(detail.cost)" class="warn">
                {{ costUnknownHint(detail.cost) }}
              </span>
            </p>

            <EmptyState v-if="!nodes.length" title="还没有节点" hint="先「添加节点」，至少 2 个才能提交审核。" />

            <ol v-else class="nodes">
              <li v-for="(node, index) in nodes" :key="node.uid" class="node">
                <div class="node-head">
                  <span class="index mono">{{ index + 1 }}</span>
                  <strong>{{ node.name }}</strong>
                  <span v-if="node.district" class="muted">{{ node.district }}</span>
                </div>

                <div class="node-grid">
                  <label class="field">
                    <span class="label">停留（分钟）</span>
                    <input
                      v-model.number="node.stay_minutes"
                      class="input"
                      type="number"
                      min="10"
                      max="480"
                      :disabled="!editable"
                    />
                  </label>
                  <label class="field">
                    <span class="label">交通</span>
                    <select v-model="node.transport" class="select" :disabled="!editable">
                      <option v-for="option in TRANSPORT_OPTIONS" :key="option" :value="option">
                        {{ transportLabel(option) }}
                      </option>
                    </select>
                  </label>
                  <label class="field">
                    <span class="label">门票（元）</span>
                    <input
                      v-model="node.price_yuan"
                      class="input"
                      inputmode="decimal"
                      placeholder="留空＝待核实"
                      :disabled="!editable"
                    />
                  </label>
                </div>

                <label class="field">
                  <span class="label">备注</span>
                  <input
                    v-model="node.note"
                    class="input"
                    placeholder="开放时间、排队情况…"
                    :disabled="!editable"
                  />
                </label>

                <!-- 文化来源折叠区（REQ-02） -->
                <div class="sources-box">
                  <button
                    type="button"
                    class="sources-toggle"
                    @click="toggleSourcesPanel(node)"
                  >
                    <span>文化来源（已选 {{ node.source_ids.length }} 条）</span>
                    <span class="muted">{{ expandedSources[node.uid] ? '收起' : '展开选择 / 补充' }}</span>
                  </button>

                  <div v-if="expandedSources[node.uid]" class="sources-body">
                    <Skeleton v-if="placeLoading[node.place_id]" :lines="2" />
                    <p v-else-if="placeLoadError[node.place_id]" class="error-text" role="alert">
                      {{ placeLoadError[node.place_id] }}
                    </p>
                    <template v-else>
                      <p v-if="!sourcesForNode(node).length" class="muted small-text">
                        该地点暂未收录文化来源，可在下方补充一条待核实来源。
                      </p>
                      <ul v-else class="source-list">
                        <li v-for="src in sourcesForNode(node)" :key="src.id" class="source-item">
                          <label class="source-check">
                            <input
                              type="checkbox"
                              :checked="node.source_ids.includes(src.id)"
                              :disabled="!editable"
                              @change="onToggleNodeSource(node, src.id)"
                            />
                            <div class="source-info">
                              <div class="source-head">
                                <strong>{{ src.title }}</strong>
                                <span class="badge">{{ confidenceLabel(src.confidence) }}</span>
                                <span v-if="src.publisher" class="muted">{{ src.publisher }}</span>
                              </div>
                              <p v-if="src.claim" class="muted small-text">{{ src.claim }}</p>
                            </div>
                          </label>
                        </li>
                      </ul>

                      <div v-if="editable" class="contrib-wrap">
                        <button
                          type="button"
                          class="btn ghost small"
                          @click="openContribForm(node)"
                        >
                          {{ contribOpen[node.uid] ? '取消补充' : '+ 补充新来源' }}
                        </button>

                        <div v-if="contribOpen[node.uid] && contribForms[node.uid]" class="contrib-form">
                          <label class="field">
                            <span class="label">文化说明（必填）</span>
                            <textarea
                              v-model="contribForms[node.uid].claim"
                              class="textarea"
                              rows="2"
                              maxlength="2000"
                              placeholder="写清楚关于此地点的具体文化事实或见闻（将标为待核实）"
                            />
                          </label>
                          <label class="field">
                            <span class="label">来源出处标题（必填）</span>
                            <input
                              v-model="contribForms[node.uid].title"
                              class="input"
                              maxlength="255"
                              placeholder="例如：长沙市地方志 / 实地碑刻抄录"
                            />
                          </label>
                          <div class="node-grid">
                            <label class="field">
                              <span class="label">来源链接（选填）</span>
                              <input
                                v-model="contribForms[node.uid].url"
                                class="input"
                                placeholder="https://..."
                              />
                            </label>
                            <label class="field">
                              <span class="label">出版方/整理人（选填）</span>
                              <input
                                v-model="contribForms[node.uid].publisher"
                                class="input"
                                maxlength="128"
                                placeholder="例如：湖南大学"
                              />
                            </label>
                          </div>
                          <p v-if="contribError[node.uid]" class="error-text" role="alert">
                            {{ contribError[node.uid] }}
                          </p>
                          <div class="row">
                            <button
                              type="button"
                              class="btn small"
                              :disabled="contribSubmitting[node.uid]"
                              @click="submitContribution(node)"
                            >
                              {{ contribSubmitting[node.uid] ? '提交中…' : '提交待核实来源并勾选' }}
                            </button>
                          </div>
                        </div>
                      </div>
                    </template>
                  </div>
                </div>

                <!-- 节点实拍图：展示映射与上传状态只服务于渲染，任何失败/移除都不应影响未移除的 media_asset_ids -->
                <div class="node-media">
                  <div class="node-media-head">
                    <span class="label">实拍图 ({{ nodeMediaCount(node) }}/{{ NODE_MEDIA_MAX }})</span>
                  </div>
                  <div
                    v-if="(node.media_asset_ids?.length ?? 0) > 0 || (node._media_pending?.length ?? 0) > 0"
                    class="node-media-grid"
                  >
                    <div
                      v-for="mediaId in node.media_asset_ids ?? []"
                      :key="'bound-' + mediaId"
                      class="node-media-item"
                    >
                      <template v-if="nodeMediaImageUrl(mediaId)">
                        <a
                          v-if="nodeMediaHref(mediaId)"
                          :href="nodeMediaHref(mediaId) ?? undefined"
                          target="_blank"
                          rel="noopener noreferrer"
                          class="node-media-link"
                          title="查看大图"
                        >
                          <img
                            :src="nodeMediaImageUrl(mediaId) ?? ''"
                            :alt="'节点实拍图 #' + mediaId.slice(0, 6)"
                            class="node-media-thumb"
                            loading="lazy"
                            @error="onNodeMediaImageError(mediaId)"
                          />
                        </a>
                        <img
                          v-else
                          :src="nodeMediaImageUrl(mediaId) ?? ''"
                          :alt="'节点实拍图 #' + mediaId.slice(0, 6)"
                          class="node-media-thumb"
                          loading="lazy"
                          @error="onNodeMediaImageError(mediaId)"
                        />
                      </template>
                      <div v-else class="node-media-placeholder" :title="mediaId">
                        {{ nodeMediaPlaceholder(mediaId) }}
                      </div>
                      <div v-if="nodeMediaHref(mediaId) || editable" class="node-media-item-bar">
                        <a
                          v-if="nodeMediaHref(mediaId)"
                          :href="nodeMediaHref(mediaId) ?? undefined"
                          target="_blank"
                          rel="noopener noreferrer"
                          class="node-media-preview"
                        >
                          预览
                        </a>
                        <button
                          v-if="editable"
                          type="button"
                          class="node-media-remove"
                          :disabled="saving"
                          @click="removeNodeMedia(node, mediaId)"
                        >
                          移除
                        </button>
                      </div>
                    </div>
                    <div
                      v-for="pending in node._media_pending ?? []"
                      :key="pending.localKey"
                      class="node-media-item node-media-item-pending"
                    >
                      <div class="node-media-placeholder">
                        {{ nodeMediaUploadStatus(pending) }}
                      </div>
                      <div v-if="editable" class="node-media-item-bar">
                        <button
                          type="button"
                          class="node-media-remove"
                          :disabled="saving"
                          @click="cancelNodeMediaUpload(node, pending.localKey)"
                        >
                          移除
                        </button>
                      </div>
                    </div>
                  </div>
                  <p v-else-if="!editable" class="muted small-text node-media-empty">暂无实拍图</p>
                  <div v-if="editable" class="node-media-actions">
                    <button
                      type="button"
                      class="btn ghost small"
                      :disabled="isNodeMediaFull(node) || hasNodePending(node) || saving"
                      @click="pickNodeMedia(node)"
                    >
                      添加实拍图
                    </button>
                    <span v-if="hasNodePending(node)" class="muted small-text">
                      图片处理中，完成后可继续添加
                    </span>
                  </div>
                  <p v-if="isNodeMediaFull(node)" class="muted small-text node-media-hint">
                    {{ NODE_MEDIA_FULL_NOTICE }}
                  </p>
                  <p v-if="nodeMediaError[node.uid]" class="error-text" role="alert">
                    {{ nodeMediaError[node.uid] }}
                  </p>
                </div>

                <div v-if="editable" class="row node-actions">
                  <button
                    class="btn ghost small"
                    type="button"
                    :disabled="index === 0"
                    @click="move(index, -1)"
                  >
                    上移
                  </button>
                  <button
                    class="btn ghost small"
                    type="button"
                    :disabled="index === nodes.length - 1"
                    @click="move(index, 1)"
                  >
                    下移
                  </button>
                  <button class="btn ghost small" type="button" @click="remove(index)">删除</button>
                </div>
              </li>
            </ol>

            <div v-if="editable" class="add">
              <button v-if="!addOpen" class="btn ghost small" type="button" @click="openAddNode">
                添加节点
              </button>
              <div v-else class="add-card">
                <label class="field">
                  <span class="label">地点</span>
                  <select v-model="addForm.placeId" class="select">
                    <option value="" disabled>从地点库里选</option>
                    <option v-for="place in places" :key="place.id" :value="place.id">
                      {{ place.name }}{{ place.district ? ' · ' + place.district : '' }}
                    </option>
                  </select>
                </label>
                <label class="field">
                  <span class="label">停留（分钟）</span>
                  <input
                    v-model.number="addForm.stayMinutes"
                    class="input"
                    type="number"
                    min="10"
                    max="480"
                  />
                </label>
                <div class="row">
                  <button class="btn small" type="button" @click="addNode">加入末尾</button>
                  <button class="btn ghost small" type="button" @click="addOpen = false">
                    取消
                  </button>
                </div>
                <p v-if="addError" class="error-text" role="alert">{{ addError }}</p>
              </div>
            </div>

            <p v-if="detailError" class="error-text" role="alert">{{ detailError }}</p>
            <p v-if="saveNotice" class="saved">{{ saveNotice }}</p>
            <div v-if="editable" class="row save-row">
              <input
                ref="nodeMediaInput"
                class="node-media-input"
                type="file"
                accept="image/jpeg,image/png,image/webp"
                @change="onNodeMediaFileChange"
              />
              <button
                class="btn"
                type="button"
                :disabled="saving || coverBusy || coverSaving || processingMediaCount > 0"
                @click="save"
              >
                {{
                  saving
                    ? '保存中…'
                    : processingMediaCount > 0
                      ? nodeMediaProcessingNotice(processingMediaCount)
                      : '保存'
                }}
              </button>
            </div>
          </template>
        </section>
      </div>
    </template>

    <Modal
      :open="deleteModalOpen"
      title="确认删除草稿"
      @close="!deleting && (deleteModalOpen = false)"
    >
      <p v-if="detail" class="muted">
        删除后「<strong>{{ detail.title }}</strong>」及其节点将无法恢复，确认删除？
      </p>
      <template #footer>
        <button
          class="btn ghost small"
          type="button"
          :disabled="deleting"
          @click="deleteModalOpen = false"
        >
          取消
        </button>
        <button
          class="btn small danger-btn"
          type="button"
          :disabled="deleting"
          @click="confirmDeleteDraft"
        >
          {{ deleting ? '删除中…' : '确认删除' }}
        </button>
      </template>
    </Modal>
  </div>
</template>

<style scoped>
h1 {
  font-size: 19px;
}

.head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 12px;
  margin-bottom: 14px;
}

.head p {
  margin: 2px 0 0;
}

.create {
  margin: 0 0 14px;
  border-color: rgba(37, 99, 235, 0.25);
}

.columns {
  display: grid;
  gap: 16px;
}

@media (min-width: 1100px) {
  .columns {
    grid-template-columns: 300px minmax(0, 1fr);
    align-items: start;
  }
}

.drafts {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.draft {
  width: 100%;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  padding: 10px 12px;
  text-align: left;
  background: #f8fafc;
  border: 1px solid var(--line-soft);
  border-radius: 10px;
  cursor: pointer;
  font: inherit;
  color: inherit;
  transition: border-color 140ms ease, background-color 140ms ease, box-shadow 140ms ease;
}

.draft:hover {
  border-color: rgba(37, 99, 235, 0.35);
}

.draft.active {
  border-color: var(--brand);
  background: var(--brand-soft);
  box-shadow: 0 0 0 2px rgba(37, 99, 235, 0.12);
}

.draft-title {
  flex: 1 1 100%;
  font-weight: 600;
  color: var(--ink);
}

.editor-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding-bottom: 10px;
  border-bottom: 1px solid var(--line-soft);
}

.editor-head .section-title {
  margin: 0 0 4px;
}

.editor-head p {
  margin: 0;
}

.meta-box {
  margin: 12px 0 14px;
  padding: 14px;
  border: 1px solid var(--line-soft);
  border-radius: 12px;
  background: #f8fafc;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.meta-inline {
  max-width: 240px;
}

.locked {
  margin: 12px 0;
  padding: 10px 12px;
  border-radius: 10px;
  border: 1px dashed var(--line);
  background: #f8fafc;
  color: var(--muted);
}

.cost {
  margin: 8px 0 14px;
  font-variant-numeric: tabular-nums;
}

.warn {
  color: var(--amber);
  font-size: 13px;
  margin-left: 6px;
}

.nodes {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.node {
  padding: 14px;
  border: 1px solid var(--line-soft);
  border-radius: 12px;
  background: #f8fafc;
}

.node-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
  flex-wrap: wrap;
}

.index {
  width: 22px;
  height: 22px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: 999px;
  background: var(--night);
  color: #fff;
  font-size: 11.5px;
  font-weight: 650;
}

.node-grid {
  display: grid;
  gap: 8px;
  grid-template-columns: repeat(auto-fit, minmax(120px, 1fr));
}

.sources-box {
  margin-top: 8px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--surface);
}

.sources-toggle {
  width: 100%;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 11px;
  background: transparent;
  border: none;
  cursor: pointer;
  font: inherit;
  font-size: 13px;
  font-weight: 500;
  color: var(--ink);
  text-align: left;
}

.sources-body {
  padding: 10px 11px;
  border-top: 1px solid var(--line-soft);
}

.source-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.source-check {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  cursor: pointer;
}

.source-info {
  flex: 1;
  min-width: 0;
}

.source-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  font-size: 13px;
}

.small-text {
  margin: 4px 0 0;
  font-size: 12px;
}

.contrib-wrap {
  margin-top: 10px;
}

.contrib-form {
  margin-top: 8px;
  padding: 12px;
  border: 1px dashed var(--line);
  border-radius: 10px;
  background: #f8fafc;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.node-media {
  margin-top: 10px;
  padding-top: 10px;
  border-top: 1px solid var(--line-soft);
}

.node-media-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 8px;
}

.node-media-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px;
}

.node-media-item {
  position: relative;
  aspect-ratio: 1 / 1;
  display: flex;
  align-items: center;
  justify-content: center;
  overflow: hidden;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--surface);
}

.node-media-link {
  display: block;
  width: 100%;
  height: 100%;
}

.node-media-thumb {
  display: block;
  width: 100%;
  height: 100%;
  object-fit: cover;
}

.node-media-placeholder {
  padding: 6px;
  color: var(--muted);
  font-size: 12px;
  line-height: 1.4;
  text-align: center;
  word-break: break-all;
}

.node-media-item-bar {
  position: absolute;
  right: 0;
  bottom: 0;
  left: 0;
  display: flex;
  justify-content: flex-end;
  gap: 6px;
  padding: 5px;
  background: linear-gradient(transparent, rgba(15, 23, 42, 0.55));
}

.node-media-preview,
.node-media-remove {
  padding: 2px 7px;
  border: 1px solid rgba(255, 255, 255, 0.55);
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.92);
  color: var(--ink);
  font: inherit;
  font-size: 11px;
  line-height: 1.5;
  text-decoration: none;
  cursor: pointer;
}

.node-media-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-top: 8px;
}

.node-media-actions .small-text {
  margin: 0;
}

.node-media-hint {
  margin: 6px 0 0;
}

.node-media-input {
  display: none;
}

@media (min-width: 900px) {
  .node-media-grid {
    grid-template-columns: repeat(4, minmax(0, 1fr));
  }
}

.node-actions {
  margin-top: 10px;
  padding-top: 8px;
  border-top: 1px solid var(--line-soft);
}

.add {
  margin-top: 14px;
}

.add-card {
  padding: 14px;
  border: 1px dashed rgba(37, 99, 235, 0.35);
  border-radius: 12px;
  background: var(--brand-soft);
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.saved {
  margin: 8px 0 0;
  color: var(--ok);
  font-size: 13px;
  font-weight: 500;
}

.save-row {
  margin-top: 14px;
}

.danger-btn {
  border-color: rgba(220, 38, 38, 0.35);
  color: var(--danger);
}

button.btn.danger-btn {
  background: var(--danger);
  border-color: var(--danger);
  color: #fff;
}

button.btn.ghost.danger-btn {
  background: var(--surface);
  color: var(--danger);
}

button.btn.ghost.danger-btn:hover:not(:disabled) {
  background: var(--danger-soft);
  border-color: var(--danger);
}

.cover-hint {
  margin: 0;
  font-size: 12px;
  color: var(--muted);
}

.cover-sync-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
</style>
