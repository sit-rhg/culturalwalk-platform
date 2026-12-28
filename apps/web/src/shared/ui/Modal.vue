<script setup lang="ts">
import { onBeforeUnmount, watch } from 'vue'

const props = defineProps<{
  open: boolean
  title: string
  closeDisabled?: boolean
}>()

const emit = defineEmits<{ close: [] }>()

function requestClose(): void {
  if (!props.closeDisabled) emit('close')
}

function onKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape') requestClose()
}

watch(
  () => props.open,
  (open) => {
    if (typeof document === 'undefined') return
    if (open) document.addEventListener('keydown', onKeydown)
    else document.removeEventListener('keydown', onKeydown)
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  if (typeof document !== 'undefined') document.removeEventListener('keydown', onKeydown)
})
</script>

<template>
  <Teleport to="body">
    <div v-if="open" class="modal-mask" @click.self="requestClose()">
      <div class="modal-card" role="dialog" aria-modal="true">
        <div class="modal-head">
          <span>{{ title }}</span>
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
