<script setup lang="ts">
import { computed } from 'vue'

import Modal from '@/shared/ui/Modal.vue'

import { forkActionLabel, forkConfirmMessage } from './use-fork-route'

const props = defineProps<{
  open: boolean
  isAuthor: boolean
  submitting: boolean
  error?: string
}>()

const emit = defineEmits<{ close: []; confirm: [] }>()

const title = computed(() => forkActionLabel(props.isAuthor))
const message = computed(() => forkConfirmMessage(props.isAuthor))
const confirmLabel = computed(() => {
  if (props.submitting) return '提交中…'
  return props.error ? '重试' : '确认'
})

function requestClose(): void {
  if (!props.submitting) emit('close')
}
</script>

<template>
  <Modal
    :open="open"
    :title="title"
    :close-disabled="submitting"
    @close="requestClose"
  >
    <p class="fork-copy">{{ message }}</p>
    <p v-if="error" class="fork-error" role="alert">{{ error }}</p>
    <template #footer>
      <button class="btn ghost" type="button" :disabled="submitting" @click="requestClose">取消</button>
      <button class="btn" type="button" :disabled="submitting" @click="emit('confirm')">
        {{ confirmLabel }}
      </button>
    </template>
  </Modal>
</template>

<style scoped>
.fork-copy {
  margin: 0;
  line-height: 1.75;
}

.fork-error {
  margin: 12px 0 0;
  padding: 9px 11px;
  border-radius: 8px;
  background: #fdecec;
  color: #a62b2b;
  line-height: 1.6;
}
</style>
