<script setup lang="ts">
// 公开行程只读分享页（REQ-09）：无需登录即可浏览脱敏后的日程与费用摘要
import { computed, onMounted, ref, watch } from 'vue'
import { RouterLink, useRoute } from 'vue-router'

import type { Schemas } from '@/api/types'
import { errorMessage as readError } from '@/api/adapters'
import { fetchSharedPlan } from '@/api/endpoints'
import { CITY_OPTIONS } from '@/modules/planner-form/plan-form'
import { ApiError } from '@/shared/api'
import { resolvePlacePrimaryPhoto } from '@/shared/demo-photos'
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

import {
  formatLegSummary,
  resolveDayIntro,
  resolveDegradedBanner,
  resolveStationReason,
} from '../planner/narrative'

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
const brokenPhotos = ref<Record<string, boolean>>({})
let loadSeq = 0

function placePhoto(name?: string | null): string | null {
  const url = resolvePlacePrimaryPhoto(name)
  if (!url || brokenPhotos.value[url]) return null
  return url
}

function markPhotoBroken(url: string | null): void {
  if (!url || brokenPhotos.value[url]) return
  brokenPhotos.value = { ...brokenPhotos.value, [url]: true }
}

const cityText = computed(
  () => CITY_OPTIONS.find((city) => city.value === plan.value?.city)?.label ?? plan.value?.city ?? '',
)
const costText = computed(() => costTextOf(plan.value?.cost))
const unknownCount = computed(() => plan.value?.cost?.unknown_count ?? 0)
const budgetText = computed(() =>
  plan.value?.budget_total != null ? '¥' + Math.round(plan.value.budget_total / 100) : '—',
)
const days = computed(() =>
  [...(plan.value?.days_plan ?? [])]
    .sort((a, b) => (a.day_index ?? 0) - (b.day_index ?? 0))
    .map((day) => ({
      day_index: day.day_index,
      intro: day.intro ?? null,
      items: [...(day.items ?? [])].sort((a, b) => (a.order ?? 0) - (b.order ?? 0)),
    })),
)
const degradedBanner = computed(() => resolveDegradedBanner(plan.value))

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
    <div class="studio-head">
      <div class="studio-head-main">
        <h1>分享行程</h1>
        <p class="muted">通过公开链接只读查看行程安排与费用区间。</p>
      </div>
      <RouterLink class="btn ghost small" to="/planner">我也要规划行程</RouterLink>
    </div>

    <div v-if="loading" class="card">
      <Skeleton :lines="5" />
    </div>

    <div v-else-if="errorText" class="card">
      <EmptyState
        role="alert"
        :title="notFound ? '分享链接无效或已失效' : '行程加载失败'"
        :hint="notFound ? '该行程可能已被作者删除，或分享链接填写有误' : errorText"
      >
        <RouterLink class="btn small" to="/">去发现页逛逛</RouterLink>
      </EmptyState>
    </div>

    <div v-else-if="plan" class="stack">
      <div v-if="degradedBanner.visible" class="degraded-banner" role="status">
        <strong>本次行程启用了降级兜底</strong>
        <ul class="degraded-list">
          <li v-for="message in degradedBanner.messages" :key="message">{{ message }}</li>
        </ul>
      </div>

      <header class="card shared-hero">
        <div class="row spread">
          <p class="section-title flush">
            {{ cityText }} {{ plan.days }} 日文化行程
          </p>
          <span class="badge num">{{ plan.people }} 人 · 预算 {{ budgetText }}</span>
        </div>
        <p class="meta num">费用估算：<strong>{{ costText }}</strong></p>
        <p v-if="unknownCount" class="muted">其中 {{ unknownCount }} 个点位价格待核实</p>
        <p class="muted num">生成于 {{ shortDate(plan.created_at) }}</p>
        <div class="row actions">
          <RouterLink class="btn small" to="/planner">定制同款行程</RouterLink>
          <RouterLink class="btn ghost small" to="/">返回发现页</RouterLink>
        </div>
      </header>

      <EmptyState v-if="!days.length" title="这份行程暂无排期" />

      <section v-for="day in days" :key="day.day_index" class="card">
        <div class="row spread day-head">
          <p class="section-title flush">第 {{ day.day_index }} 天</p>
          <span class="badge num">{{ day.items.length }} 站</span>
        </div>
        <p class="day-intro">
          <span class="badge day-intro-tag">{{ resolveDayIntro(day, plan).label }}</span>
          {{ resolveDayIntro(day, plan).text }}
        </p>
        <ol class="items">
          <template v-for="(item, index) in day.items" :key="`${day.day_index}-${item.order ?? index}`">
            <li v-if="index > 0 && formatLegSummary(item.leg_from_prev)" class="leg-row">
              <span class="leg-text">{{ formatLegSummary(item.leg_from_prev)?.text }}</span>
              <span v-if="formatLegSummary(item.leg_from_prev)?.degraded" class="badge leg-estimated">估算</span>
            </li>
            <li class="item item-with-shot">
              <div class="item-body">
                <div class="row item-head">
                  <span class="order num">{{ item.order ?? index + 1 }}</span>
                  <strong>{{ item.place?.name ?? '待定地点' }}</strong>
                  <span v-if="item.place?.district" class="muted">· {{ item.place.district }}</span>
                  <span class="badge conf" :class="'conf-' + (item.confidence ?? 'unverified')">
                    {{ confidenceLabel(item.confidence) }}
                  </span>
                </div>
                <p class="muted meta num">
                  {{ durationLabel(item.stay_minutes) }} · {{ transportLabel(item.transport) }} ·
                  {{ moneyRange(item.price_min, item.price_max) }}
                </p>
                <div class="reason-block">
                  <span class="badge reason-tag" :class="'reason-' + resolveStationReason(item).source">
                    {{ resolveStationReason(item).label }}
                  </span>
                  <p class="reason">{{ resolveStationReason(item).text }}</p>
                </div>
              </div>
              <img
                v-if="placePhoto(item.place?.name)"
                :src="placePhoto(item.place?.name)!"
                alt=""
                class="shared-stop-shot"
                loading="lazy"
                @error="markPhotoBroken(placePhoto(item.place?.name))"
              />
            </li>
          </template>
        </ol>
      </section>
    </div>
  </div>
</template>

<style scoped>
h1 {
  font-size: 19px;
}

.shared-plan {
  max-width: 920px;
  margin: 0 auto;
}

.shared-hero {
  background: linear-gradient(135deg, #eff6ff 0%, #ffffff 65%);
  border-color: rgba(37, 99, 235, 0.2);
}

.section-title.flush {
  margin: 0;
}

.row.spread {
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}

.day-head {
  margin-bottom: 10px;
}

.degraded-banner {
  padding: 12px 14px;
  border-radius: 12px;
  background: var(--amber-soft);
  border: 1px solid rgba(217, 119, 6, 0.3);
  color: #92400e;
}

.degraded-banner strong {
  font-size: 13.5px;
}

.degraded-list {
  margin: 8px 0 0;
  padding-left: 18px;
  font-size: 13px;
  line-height: 1.6;
}

.day-intro {
  display: flex;
  align-items: baseline;
  gap: 8px;
  margin: 0 0 12px;
  font-size: 13.5px;
  line-height: 1.6;
  color: var(--ink-2);
}

.day-intro-tag {
  flex: none;
  background: var(--brand-soft);
  color: var(--brand);
}

.leg-row {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-left: 10px;
  font-size: 12.5px;
  color: var(--muted);
  line-height: 1.5;
}

.leg-estimated {
  background: var(--amber-soft);
  color: var(--amber);
}

.reason-block {
  margin-top: 6px;
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 4px;
}

.reason-block .reason {
  margin-top: 0;
}

.reason-tag {
  background: #f1f5f9;
  color: var(--muted);
}

.reason-tag.reason-ai {
  background: var(--brand-soft);
  color: var(--brand);
}

.reason-tag.reason-rule,
.reason-tag.reason-tags {
  background: var(--amber-soft);
  color: var(--amber);
}

.actions {
  margin-top: 12px;
  flex-wrap: wrap;
}

.item-head {
  flex-wrap: wrap;
  gap: 8px;
}

.items {
  list-style: none;
  margin: 0;
  padding: 0 0 0 10px;
  border-left: 2px solid var(--line);
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.item {
  margin-left: 10px;
  padding: 10px 12px;
  border-radius: 10px;
  background: #f8fafc;
  border: 1px solid var(--line-soft);
}

.item-with-shot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}

.item-body {
  flex: 1;
  min-width: 0;
}

.shared-stop-shot {
  width: 104px;
  height: 72px;
  border-radius: 8px;
  object-fit: cover;
  flex-shrink: 0;
}

.order {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 22px;
  height: 22px;
  padding: 0 6px;
  border-radius: 999px;
  background: var(--night);
  color: #fff;
  font-size: 11.5px;
  font-weight: 650;
}

.meta {
  margin: 6px 0 0;
}

.reason {
  margin: 4px 0 0;
  font-size: 13px;
  color: var(--ink-2);
}

.conf-verified {
  background: var(--ok-soft);
  color: var(--ok);
}

.conf-likely {
  background: var(--amber-soft);
  color: var(--amber);
}

.conf-unverified {
  background: var(--danger-soft);
  color: var(--danger);
}
</style>
