<script setup lang="ts">
// 公开行程只读分享页（REQ-09）：无需登录即可浏览脱敏后的日程与费用摘要
import { computed, onMounted, ref, watch } from 'vue'
import { RouterLink, useRoute } from 'vue-router'

import type { Schemas } from '@/api/types'
import { errorMessage as readError } from '@/api/adapters'
import { fetchSharedPlan } from '@/api/endpoints'
import { CITY_OPTIONS } from '@/modules/planner-form/plan-form'
import { ApiError } from '@/shared/api'
import {
  confidenceLabel,
  costText as costTextOf,
  durationLabel,
  moneyRange,
  shortDate,
  transportLabel,
} from '@/shared/format'
import EmptyState from '@/shared/ui/EmptyState.vue'
import Skeleton from '@/shared/ui/Skeleton.vue'

type SharedPlanDetail = Schemas['SharedPlanDetail']

const route = useRoute()

const token = computed(() => {
  const raw = route.params.token
  return Array.isArray(raw) ? (raw[0] ?? '') : String(raw ?? '')
})

const plan = ref<SharedPlanDetail | null>(null)
const loading = ref(true)
const errorText = ref('')
const notFound = ref(false)
let loadSeq = 0

const cityText = computed(
  () => CITY_OPTIONS.find((city) => city.value === plan.value?.city)?.label ?? plan.value?.city ?? '',
)
const costText = computed(() => costTextOf(plan.value?.cost))
const unknownCount = computed(() => plan.value?.cost?.unknown_count ?? 0)
const budgetText = computed(() =>
  plan.value?.budget_total != null ? '¥' + Math.round(plan.value.budget_total / 100) : '—',
)
const days = computed(() =>
  (plan.value?.days_plan ?? []).map((day) => ({
    day_index: day.day_index,
    items: [...(day.items ?? [])].sort((a, b) => (a.order ?? 0) - (b.order ?? 0)),
  })),
)

async function load(): Promise<void> {
  const seq = ++loadSeq
  const current = token.value.trim()
  loading.value = true
  errorText.value = ''
  notFound.value = false
  if (!current) {
    plan.value = null
    notFound.value = true
    errorText.value = '分享链接无效或已失效'
    loading.value = false
    return
  }
  try {
    const loaded = await fetchSharedPlan(current)
    if (seq !== loadSeq) return
    plan.value = loaded
  } catch (error) {
    if (seq !== loadSeq) return
    plan.value = null
    notFound.value = error instanceof ApiError && error.status === 404
    errorText.value = readError(error, '分享链接加载失败，请稍后重试')
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

onMounted(load)
watch(token, load)
</script>

<template>
  <div class="shared-plan">
    <h2>分享行程</h2>
    <p class="muted">通过公开链接只读查看行程安排与费用区间。</p>

    <div v-if="loading" class="card">
      <Skeleton :lines="5" />
    </div>

    <div v-else-if="errorText" class="card">
      <EmptyState
        :title="notFound ? '分享链接无效或已失效' : '行程加载失败'"
        :hint="notFound ? '该行程可能已被作者删除，或分享链接填写有误' : errorText"
      >
        <RouterLink class="btn small" to="/">去发现页逛逛</RouterLink>
      </EmptyState>
    </div>

    <div v-else-if="plan" class="stack">
      <header class="card">
        <div class="row spread">
          <p class="section-title flush">
            {{ cityText }} {{ plan.days }} 日文化行程
          </p>
          <span class="badge">{{ plan.people }} 人 · 预算 {{ budgetText }}</span>
        </div>
        <p class="meta">费用估算：<strong>{{ costText }}</strong></p>
        <p v-if="unknownCount" class="muted">其中 {{ unknownCount }} 个点位价格待核实</p>
        <p class="muted">生成于 {{ shortDate(plan.created_at) }}</p>
        <div class="row actions">
          <RouterLink class="btn small" to="/planner">我也要规划行程</RouterLink>
          <RouterLink class="btn ghost small" to="/">返回发现页</RouterLink>
        </div>
      </header>

      <EmptyState v-if="!days.length" title="这份行程暂无排期" />

      <section v-for="day in days" :key="day.day_index" class="card">
        <p class="section-title flush">第 {{ day.day_index }} 天</p>
        <ol class="items">
          <li
            v-for="(item, index) in day.items"
            :key="`${day.day_index}-${item.order ?? index}`"
            class="item"
          >
            <div class="row item-head">
              <span class="order mono">{{ item.order ?? index + 1 }}</span>
              <strong>{{ item.place?.name ?? '待定地点' }}</strong>
              <span v-if="item.place?.district" class="muted">· {{ item.place.district }}</span>
              <span class="badge conf" :class="'conf-' + (item.confidence ?? 'unverified')">
                {{ confidenceLabel(item.confidence) }}
              </span>
            </div>
            <p class="muted meta">
              {{ durationLabel(item.stay_minutes) }} · {{ transportLabel(item.transport) }} ·
              {{ moneyRange(item.price_min, item.price_max) }}
            </p>
            <p v-if="item.reason" class="reason">{{ item.reason }}</p>
          </li>
        </ol>
      </section>
    </div>
  </div>
</template>

<style scoped>
.section-title.flush {
  margin: 0;
}

.row.spread {
  justify-content: space-between;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 8px;
}

.actions {
  margin-top: 12px;
  flex-wrap: wrap;
}

.item-head {
  flex-wrap: wrap;
}

.items {
  list-style: none;
  margin: 10px 0 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 12px;
}

.item {
  border-top: 1px dashed var(--line);
  padding-top: 10px;
}

.item:first-child {
  border-top: none;
  padding-top: 0;
}

.order {
  color: var(--muted);
  width: 20px;
}

.meta {
  margin: 6px 0 0;
}

.reason {
  margin: 4px 0 0;
  font-size: 13px;
  color: var(--ink);
}

.conf-verified {
  background: #e6f2e9;
  color: #2f6b40;
}

.conf-likely {
  background: #f6efe0;
  color: #7a5c1e;
}

.conf-unverified {
  background: #f7e7e5;
  color: #8c3b2e;
}
</style>
