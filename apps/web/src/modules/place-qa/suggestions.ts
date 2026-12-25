import type { Schemas } from '@/api/types'

export const PLACE_QA_MIN_LENGTH = 2
export const PLACE_QA_MAX_LENGTH = 120
export const PLACE_QA_MAX_ROUNDS = 10
export const PLACE_QA_GROUNDED_EMPTY_TEXT = '现有已核实文献暂未记载该问题相关史实'
export const PLACE_QA_DEGRADED_NOTICE = 'AI 讲解暂不可用，当前为核实史料规则摘要'
export const PLACE_QA_RATE_LIMITED_NOTICE = '提问太频繁，请稍后再试'

const SUGGESTION_SUBJECT_MAX_LENGTH = 60
const SUGGESTION_TAG_MAX_LENGTH = 40

function clipSuggestionText(text: string, maxLength: number): string {
  const trimmed = text.trim()
  if (trimmed.length <= maxLength) return trimmed
  return `${trimmed.slice(0, maxLength - 1).trimEnd()}…`
}

/** 建议只由站点自身字段推导，避免每次打开抽屉随机变化。 */
export function buildPlaceQaSuggestion(
  name: string,
  cultureTags?: readonly (string | null | undefined)[] | null,
): string[] {
  // 先限制站点名与标签预算，让不同建议保留各自句式，再统一按问题上限兜底。
  const subject = clipSuggestionText(name, SUGGESTION_SUBJECT_MAX_LENGTH) || '这处站点'
  const tags: string[] = []
  for (const raw of cultureTags ?? []) {
    const tag = clipSuggestionText(raw ?? '', SUGGESTION_TAG_MAX_LENGTH)
    if (tag && !tags.includes(tag)) tags.push(tag)
  }

  const items = [`${subject}的历史渊源是什么？`]
  const first = tags[0]
  if (first) items.push(`从「${first}」角度看，${subject}有什么文化特色？`)
  else items.push(`${subject}有哪些值得留意的文化看点？`)

  const second = tags[1]
  if (second) items.push(`「${second}」与${subject}有什么关联？`)
  else if (tags.includes('建筑') || tags.includes('园林')) items.push(`${subject}的建筑与景观有哪些特色？`)
  else items.push(`${subject}有哪些代表性的文物或建筑？`)

  items.push(`参观${subject}需要多长时间，有哪些注意事项？`)
  return Array.from(
    new Set(
      items
        .map((item) => clipSuggestionText(item, PLACE_QA_MAX_LENGTH))
        .filter((item) => item.length >= PLACE_QA_MIN_LENGTH),
    ),
  ).slice(0, 4)
}

export interface PlaceQuestionCheck {
  trimmed: string
  length: number
  valid: boolean
  message: string
}

export function inspectPlaceQuestion(raw: string): PlaceQuestionCheck {
  const trimmed = raw.trim()
  const length = trimmed.length
  let message = ''
  if (raw.length > 0 && length < PLACE_QA_MIN_LENGTH) message = '问题至少输入 2 个字'
  else if (length > PLACE_QA_MAX_LENGTH) message = '问题不能超过 120 字'
  return {
    trimmed,
    length,
    valid: length >= PLACE_QA_MIN_LENGTH && length <= PLACE_QA_MAX_LENGTH,
    message,
  }
}

export function canSubmitPlaceQuestion(raw: string, sending: boolean, roundCount: number): boolean {
  return !sending && roundCount < PLACE_QA_MAX_ROUNDS && inspectPlaceQuestion(raw).valid
}

export function shouldSubmitOnEnter(
  event: Pick<KeyboardEvent, 'key' | 'shiftKey' | 'isComposing'> & { keyCode?: number },
  composing: boolean,
): boolean {
  if (event.key !== 'Enter' || event.shiftKey || event.isComposing || composing) return false
  return event.keyCode !== 229
}

export function shouldCloseOnEscape(
  event: Pick<KeyboardEvent, 'key' | 'isComposing'> & { keyCode?: number },
  composing: boolean,
): boolean {
  if (event.key !== 'Escape' || event.isComposing || composing) return false
  return event.keyCode !== 229
}

export function nextFocusableIndex(count: number, currentIndex: number, shiftKey: boolean): number {
  if (count <= 0) return -1
  if (currentIndex < 0 || currentIndex >= count) return shiftKey ? count - 1 : 0
  if (shiftKey) return currentIndex === 0 ? count - 1 : currentIndex - 1
  return currentIndex === count - 1 ? 0 : currentIndex + 1
}

export type PlaceQaErrorKind = 'rate_limit' | 'not_found' | 'network' | 'unknown'

export interface PlaceQaErrorView {
  kind: PlaceQaErrorKind
  message: string
  retryable: boolean
}

function errorStatus(error: unknown): { status?: number; code?: string } {
  if (!error || typeof error !== 'object') return {}
  const record = error as { status?: unknown; code?: unknown }
  return {
    status: typeof record.status === 'number' ? record.status : undefined,
    code: typeof record.code === 'string' ? record.code : undefined,
  }
}

export function classifyPlaceQaError(error: unknown): PlaceQaErrorView {
  const { status, code } = errorStatus(error)
  if (status === 429 || code === 'RATE_LIMITED') {
    return { kind: 'rate_limit', message: PLACE_QA_RATE_LIMITED_NOTICE, retryable: true }
  }
  if (status === 404 || code === 'PLACE_NOT_FOUND') {
    return { kind: 'not_found', message: '未找到该站点，暂时无法回答', retryable: true }
  }
  if (status === 0 || status === 408 || code === 'NETWORK_ERROR' || code === 'TIMEOUT') {
    const timedOut = status === 408 || code === 'TIMEOUT'
    return {
      kind: 'network',
      message: timedOut ? '请求超时，请稍后重试' : '网络异常，请检查网络后重试',
      retryable: true,
    }
  }
  return { kind: 'unknown', message: '问答暂时不可用，请稍后重试', retryable: true }
}

export interface PlaceQaAnswerView {
  grounded: boolean
  answer: string
  showGroundedFallback: boolean
  fallbackText: string
  rewriteHint: string
  showDegradedNotice: boolean
  degradedNotice: string
  citations: Schemas['PlaceFact'][]
}

export function placeQaResultView(
  result: Schemas['PlaceQaOutput'],
  placeName: string,
): PlaceQaAnswerView {
  const subject = placeName.trim() || '这处站点'
  const grounded = result.grounded === true
  return {
    grounded,
    answer: result.answer ?? '',
    showGroundedFallback: !grounded,
    fallbackText: PLACE_QA_GROUNDED_EMPTY_TEXT,
    rewriteHint: `可以换一种问法，例如“${subject}有哪些文化看点？”`,
    showDegradedNotice: result.degraded === true,
    degradedNotice: PLACE_QA_DEGRADED_NOTICE,
    citations: Array.isArray(result.citations) ? result.citations : [],
  }
}
