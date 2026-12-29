<script setup lang="ts">
import { nextTick, onBeforeUnmount, ref, useId, watch } from 'vue'

const props = defineProps<{
  open: boolean
  title: string
  closeDisabled?: boolean
}>()

const emit = defineEmits<{ close: [] }>()

function requestClose(): void {
  if (!props.closeDisabled) emit('close')
}

const FOCUSABLE_SELECTOR =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'

const titleId = useId()
const dialogRef = ref<HTMLElement | null>(null)
let previouslyFocused: HTMLElement | null = null

function focusDialog(): void {
  const dialog = dialogRef.value
  if (!dialog) return
  const first = dialog.querySelector<HTMLElement>(FOCUSABLE_SELECTOR)
  ;(first ?? dialog).focus()
}

function restoreFocus(): void {
  const target = previouslyFocused
  previouslyFocused = null
  if (target?.isConnected) target.focus()
}

function onKeydown(event: KeyboardEvent): void {
  if (event.isComposing || event.keyCode === 229) return
  if (event.key === 'Escape') requestClose()
}

watch(
  () => props.open,
  (open) => {
    if (typeof document === 'undefined') return
    if (open) {
      document.addEventListener('keydown', onKeydown)
      const active = document.activeElement
      previouslyFocused = active instanceof HTMLElement ? active : null
      void nextTick(focusDialog)
      return
    }
    document.removeEventListener('keydown', onKeydown)
    restoreFocus()
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  if (typeof document !== 'undefined') document.removeEventListener('keydown', onKeydown)
  restoreFocus()
})
</script>

<template>
  <Teleport to="body">
    <div v-if="open" class="modal-mask" @click.self="requestClose()">
      <div
        ref="dialogRef"
        class="modal-card"
        role="dialog"
        aria-modal="true"
        tabindex="-1"
        :aria-labelledby="titleId"
      >
        <div class="modal-head">
          <span :id="titleId">{{ title }}</span>
          <button class="btn ghost small" type="button" :disabled="closeDisabled" @click="requestClose()">
            关闭
          </button>
        </div>
        <slot />
        <div v-if="$slots.footer" class="modal-foot">
          <slot name="footer" />
        </div>
      </div>
    </div>
  </Teleport>
</template>
