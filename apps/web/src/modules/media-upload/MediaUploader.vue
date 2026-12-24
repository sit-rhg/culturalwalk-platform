<script setup lang="ts">
import { computed, onBeforeUnmount, ref, useId, watch } from 'vue'

import type { UploadedMedia } from './media-client'
import { useMediaUpload } from './use-media-upload'

const props = withDefaults(
  defineProps<{
    modelValue?: UploadedMedia | null
    editable?: boolean
    title?: string
    hint?: string
    maxBytes?: number
  }>(),
  {
    modelValue: null,
    editable: false,
    title: '路线封面（16:9 建议）',
    hint: '支持 JPEG / PNG / WebP，单张不超过 10MB',
    maxBytes: undefined,
  },
)

const emit = defineEmits<{
  (e: 'update:modelValue', value: UploadedMedia | null): void
  (e: 'busy', value: boolean): void
}>()

const {
  state,
  progress,
  error,
  assetId,
  assetUrl,
  displayUrl,
  busy,
  selectFile,
  refreshStatus,
  reset,
} = useMediaUpload({ maxBytes: props.maxBytes })

const fileInput = ref<HTMLInputElement | null>(null)
const imgBroken = ref(false)
const titleId = useId()

const previewSrc = computed(() =>
  state.value === 'idle' ? (props.modelValue?.url ?? '') : displayUrl.value,
)

watch(previewSrc, () => {
  imgBroken.value = false
})

watch(
  busy,
  (value) => {
    emit('busy', value)
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  emit('busy', false)
})

const liveText = computed(() => {
  switch (state.value) {
    case 'uploading':
      return `上传中 ${progress.value}%`
    case 'scanning':
      return '安全扫描中，请稍候…'
    case 'clean':
      return props.editable ? '图片已通过安全检查，请设为封面' : '图片已通过安全检查'
    case 'rejected':
    case 'timeout':
    case 'failed':
      return error.value
    default:
      return props.modelValue ? '已设置路线封面' : '未设置路线封面'
  }
})

const hasError = computed(
  () =>
    state.value === 'rejected' || state.value === 'timeout' || state.value === 'failed',
)

function openPicker(): void {
  if (!props.editable) return
  fileInput.value?.click()
}

function onFileChange(event: Event): void {
  // 隐藏的 input 仍可能被辅助技术或脚本触发，不可编辑时直接忽略。
  if (!props.editable) return
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  // 清空 value，保证重新选择同一张图也能触发 change。
  input.value = ''
  if (file) void selectFile(file)
}

function commitCover(): void {
  // 只有 clean 态才允许设为封面；移除封面仅解绑，不调用 DELETE /media/{id}。
  const url = assetUrl.value || previewSrc.value
  if (!assetId.value || !url) return
  emit('update:modelValue', { assetId: assetId.value, url })
  reset()
}

function removeCover(): void {
  if (!props.editable) return
  emit('update:modelValue', null)
  reset()
}
</script>

<template>
  <section class="cover-card" :aria-labelledby="titleId">
    <div class="cover-head">
      <h3 :id="titleId" class="cover-title">{{ title }}</h3>
      <p class="cover-hint">{{ hint }}</p>
    </div>

    <template v-if="busy">
      <div v-if="previewSrc && !imgBroken" class="cover-frame">
        <img
          class="cover-img"
          :src="previewSrc"
          alt="路线封面预览"
          @error="imgBroken = true"
        />
      </div>
      <div v-else-if="imgBroken" class="cover-frame cover-fallback">
        封面图片加载失败，请重新上传
      </div>
      <div
        v-if="state === 'uploading'"
        class="cover-progress"
        role="progressbar"
        aria-label="封面上传进度"
        aria-valuemin="0"
        aria-valuemax="100"
        :aria-valuenow="progress"
      >
        <div class="cover-progress-bar" :style="{ width: `${progress}%` }" />
      </div>
    </template>

    <template v-else-if="state === 'clean'">
      <div v-if="previewSrc && !imgBroken" class="cover-frame">
        <img
          class="cover-img"
          :src="previewSrc"
          alt="待设为封面的预览"
          @error="imgBroken = true"
        />
      </div>
      <div v-else class="cover-frame cover-fallback">
        封面图片加载失败，请重新上传
      </div>
      <div v-if="editable" class="cover-actions">
        <button class="cover-btn cover-btn-primary" type="button" @click="commitCover">
          设为封面
        </button>
        <button class="cover-btn" type="button" @click="openPicker">重新上传</button>
      </div>
    </template>

    <template v-else-if="state === 'timeout'">
      <div v-if="editable" class="cover-actions">
        <button class="cover-btn cover-btn-primary" type="button" @click="refreshStatus">
          刷新状态
        </button>
        <button class="cover-btn" type="button" @click="openPicker">重新上传</button>
      </div>
    </template>

    <template v-else-if="state === 'rejected' || state === 'failed'">
      <div v-if="editable" class="cover-actions">
        <button class="cover-btn" type="button" @click="openPicker">重新上传</button>
      </div>
    </template>

    <template v-else>
      <template v-if="modelValue">
        <div v-if="modelValue.url && !imgBroken" class="cover-frame">
          <img
            class="cover-img"
            :src="modelValue.url"
            alt="路线封面"
            @error="imgBroken = true"
          />
        </div>
        <div v-else class="cover-frame cover-fallback">
          封面图片加载失败，可重新上传
        </div>
        <div v-if="editable" class="cover-actions">
          <button class="cover-btn" type="button" @click="openPicker">更换封面</button>
          <button class="cover-btn cover-btn-danger" type="button" @click="removeCover">
            移除封面
          </button>
        </div>
      </template>
      <template v-else>
        <div class="cover-empty">尚未设置路线封面</div>
        <div v-if="editable" class="cover-actions">
          <button class="cover-btn cover-btn-primary" type="button" @click="openPicker">
            上传封面
          </button>
        </div>
      </template>
    </template>

    <p class="cover-status" :class="{ 'is-error': hasError }" role="status" aria-live="polite">
      {{ liveText }}
    </p>

    <input
      ref="fileInput"
      class="cover-file"
      type="file"
      accept="image/jpeg,image/png,image/webp"
      aria-label="选择封面图片"
      tabindex="-1"
      :disabled="!editable"
      @change="onFileChange"
    />
  </section>
</template>

<style scoped>
.cover-card {
  display: flex;
  flex-direction: column;
  gap: 10px;
  max-width: 100%;
  box-sizing: border-box;
  padding: 14px;
  margin-bottom: 4px;
  border: 1px solid var(--line);
  border-radius: var(--radius);
  background: var(--surface);
}

.cover-head {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.cover-title {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  color: var(--ink);
}

.cover-hint {
  margin: 0;
  font-size: 12px;
  color: var(--muted);
}

.cover-frame {
  width: 100%;
  aspect-ratio: 16 / 9;
  border: 1px solid var(--line-soft);
  border-radius: var(--radius-sm);
  overflow: hidden;
  background: var(--bg);
}

.cover-img {
  display: block;
  width: 100%;
  height: 100%;
  object-fit: cover;
}

.cover-fallback,
.cover-empty {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 100%;
  aspect-ratio: 16 / 9;
  padding: 12px;
  box-sizing: border-box;
  border: 1px dashed var(--line);
  border-radius: var(--radius-sm);
  background: var(--bg);
  color: var(--muted);
  font-size: 13px;
  text-align: center;
}

.cover-fallback {
  border-style: solid;
}

.cover-progress {
  height: 6px;
  border-radius: 999px;
  background: var(--line-soft);
  overflow: hidden;
}

.cover-progress-bar {
  height: 100%;
  background: var(--brand);
  transition: width 0.2s ease;
}

.cover-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.cover-btn {
  min-height: 32px;
  padding: 0 12px;
  border: 1px solid var(--line);
  border-radius: var(--radius-sm);
  background: var(--surface);
  color: var(--ink);
  font-size: 13px;
  cursor: pointer;
}

.cover-btn:hover {
  border-color: var(--brand);
  color: var(--brand);
}

.cover-btn-primary {
  border-color: var(--brand);
  background: var(--brand);
  color: #fff;
}

.cover-btn-primary:hover {
  color: #fff;
  opacity: 0.92;
}

.cover-btn-danger {
  color: var(--danger);
}

.cover-btn-danger:hover {
  border-color: var(--danger);
  color: var(--danger);
}

.cover-btn:focus-visible {
  outline: 2px solid var(--brand);
  outline-offset: 2px;
}

.cover-status {
  margin: 0;
  font-size: 12px;
  color: var(--ink-2);
}

.cover-status.is-error {
  color: var(--danger);
}

.cover-file {
  position: absolute;
  width: 1px;
  height: 1px;
  opacity: 0;
  overflow: hidden;
  pointer-events: none;
}
</style>
