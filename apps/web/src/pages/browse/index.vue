<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { errorMessage as readError } from '@/api/adapters'
import { fetchRoutePage } from '@/api/endpoints'
import type { Schemas } from '@/api/types'
import RouteCard from '@/modules/route-card/index.vue'
import EmptyState from '@/shared/ui/EmptyState.vue'
import Icon from '@/shared/ui/Icon.vue'
import Skeleton from '@/shared/ui/Skeleton.vue'
import FeaturedShowcase from './FeaturedShowcase.vue'
import {
  AUDIENCE_OPTIONS,
  BASE_BROWSE_THEMES,
  BUDGET_OPTIONS,
  CHANNEL_OPTIONS,
  DURATION_OPTIONS,
  EMPTY_FILTERS,
  SORT_OPTIONS,
  buildRouteQuery,
  hasActiveFilter,
  queryWithTheme,
  rankThemes,
  themeFromQuery,
} from './filters'
import type { BrowseFilters } from './filters'

/** 列表响应在契约里是内联的 200，adapter 已归一成分页模型 */
const PAGE_SIZE = 9
const SEARCH_DEBOUNCE_MS = 300

const route = useRoute()
const router = useRouter()

// 深链 /?theme=亲子：进页面就把筛选摆好，刷新或直接打开都不丢
const filters = ref<BrowseFilters>({ ...EMPTY_FILTERS, theme: themeFromQuery(route.query.theme) })
const searchInput = ref('')
const items = ref<Schemas['RouteSummary'][]>([])
const themePool = ref<string[]>([])
const nextCursor = ref<string | null>(null)
const loading = ref(true)
const loadingMore = ref(false)
const errorMessage = ref('')
const loadMoreError = ref('')
const moreFiltersOpen = ref(false)

const themes = computed(() =>
  rankThemes(themePool.value, filters.value.theme, undefined, BASE_BROWSE_THEMES),
)
const active = computed(() => hasActiveFilter(filters.value))
const secondaryFilterCount = computed(
  () =>
    [
      filters.value.duration,
      filters.value.channel,
      filters.value.audience,
      filters.value.budget,
      filters.value.sort,
    ].filter((value) => Boolean(value)).length,
)

let searchTimer: ReturnType<typeof setTimeout> | null = null
/** 只认最后一次请求的结果，避免快速改筛选时旧响应把新结果覆盖掉 */
let requestSeq = 0

function stopSearchTimer(): void {
  if (searchTimer) {
    clearTimeout(searchTimer)
    searchTimer = null
  }
}

watch(searchInput, (value) => {
  stopSearchTimer()
  searchTimer = setTimeout(() => {
    searchTimer = null
    filters.value.q = value.trim()
  }, SEARCH_DEBOUNCE_MS)
})

/** 回车立即搜索，不用等防抖 */
function commitSearch(): void {
  stopSearchTimer()
  filters.value.q = searchInput.value.trim()
}

function applyMarqueeSearch(keyword: string): void {
  searchInput.value = keyword
  commitSearch()
}

watch(filters, () => { load(true) }, { deep: true })

function rememberThemes(routes: Schemas['RouteSummary'][]): void {
  const tags: string[] = []
  for (const r of routes) {
    for (const tag of r.theme_tags ?? []) if (tag) tags.push(tag)
  }
  // 保留历史见过的标签：筛完主题后 chip 不会全部消失
  themePool.value = [...themePool.value, ...tags].slice(-500)
}

async function load(reset: boolean): Promise<void> {
  const seq = ++requestSeq
  if (reset) {
    loading.value = true
    errorMessage.value = ''
    loadMoreError.value = ''
  } else {
    loadingMore.value = true
    loadMoreError.value = ''
  }
  const cursor = reset ? null : nextCursor.value
  const query = buildRouteQuery(filters.value, cursor, PAGE_SIZE)
  try {
    const page = await fetchRoutePage(query)
    if (seq !== requestSeq) return
    const fresh = page.items
    if (reset) {
      items.value = fresh
    } else {
      const seen = new Set(items.value.map((item) => item.id))
      items.value = [...items.value, ...fresh.filter((item) => !seen.has(item.id))]
    }
    nextCursor.value = page.nextCursor
    rememberThemes(fresh)
  } catch (error) {
    if (seq !== requestSeq) return
    const msg = readError(error, '加载失败，请重试')
    if (reset) {
      errorMessage.value = msg
      items.value = []
      nextCursor.value = null
    } else {
      loadMoreError.value = msg
    }
  } finally {
    if (seq === requestSeq) {
      loading.value = false
      loadingMore.value = false
    }
  }
}

function clearFilters(): void {
  stopSearchTimer()
  searchInput.value = ''
  moreFiltersOpen.value = false
  filters.value = { ...EMPTY_FILTERS }
  nextCursor.value = null
  items.value = []
  if (route.query.theme !== undefined) {
    void router.replace({ query: queryWithTheme(route.query, '') })
  }
}

function toggleTheme(tag: string): void {
  const next = filters.value.theme === tag ? '' : tag
  filters.value.theme = next
  // 同步写回地址栏：用 replace 不往历史里堆，退一下还是上一条路
  void router.replace({ query: queryWithTheme(route.query, next) })
}

// 浏览器前进/后退换了 ?theme 时（页面不重建）筛选也要跟着换
watch(
  () => route.query.theme,
  (raw) => {
    const theme = themeFromQuery(raw)
    if (theme !== filters.value.theme) filters.value.theme = theme
  },
)

function loadMore(): void {
  if (loadingMore.value || !nextCursor.value) return
  load(false)
}

function retry(): void {
  load(items.value.length === 0)
}

onMounted(() => { load(true) })
onBeforeUnmount(stopSearchTimer)
</script>

<template>
  <div class="browse-page">
    <FeaturedShowcase
      :fallback="items"
      :themes="themes"
      :active-theme="filters.theme"
      @theme="toggleTheme"
      @search="applyMarqueeSearch"
    />

    <section class="filter-bar">
      <div class="filter-top">
        <div class="title-cluster">
          <h1>发现</h1>
          <span v-if="!loading" class="badge count-badge num">共 {{ items.length }} 条</span>
        </div>

        <div class="search-wrap">
          <Icon name="search" :size="15" class="search-ico" />
          <label class="sr-only" for="browse-q">搜索</label>
          <input
            id="browse-q"
            v-model="searchInput"
            class="input search-input"
            type="search"
            placeholder="路线名、摘要或主题，回车立即搜索"
            @keydown.enter.prevent="commitSearch"
          />
        </div>

        <button type="button" class="btn ghost small clear-btn" :disabled="!active" @click="clearFilters">
          清空筛选
        </button>
      </div>

      <div class="filter-bottom">
        <div class="theme-rail no-scrollbar" aria-label="按主题筛选">
          <template v-if="themes.length">
            <button
              v-for="tag in themes"
              :key="tag"
              type="button"
              class="chip"
              :class="{ active: filters.theme === tag }"
              @click="toggleTheme(tag)"
            >
              {{ tag }}
            </button>
          </template>
          <span v-else class="muted">还没有可用的主题标签</span>
        </div>

        <div class="filter-controls">
          <button
            type="button"
            class="more-toggle"
            :aria-expanded="moreFiltersOpen"
            aria-controls="browse-more-filters"
            @click="moreFiltersOpen = !moreFiltersOpen"
          >
            更多筛选（已选 {{ secondaryFilterCount }} 项）
            <span class="more-caret" aria-hidden="true">{{ moreFiltersOpen ? '收起' : '展开' }}</span>
          </button>

          <div id="browse-more-filters" class="selects" :class="{ open: moreFiltersOpen }">
            <label class="select-cell sort-cell">
              <span class="sr-only">排序</span>
              <select v-model="filters.sort" class="select compact-select" aria-label="排序">
                <option v-for="option in SORT_OPTIONS" :key="option.value" :value="option.value">
                  {{ option.label }}
                </option>
              </select>
            </label>
            <label class="select-cell secondary-cell">
              <span class="sr-only">时长</span>
              <select v-model="filters.duration" class="select compact-select" aria-label="时长">
                <option v-for="option in DURATION_OPTIONS" :key="option.value" :value="option.value">
                  {{ option.label }}
                </option>
              </select>
            </label>
            <label class="select-cell secondary-cell">
              <span class="sr-only">来源</span>
              <select v-model="filters.channel" class="select compact-select" aria-label="来源">
                <option v-for="option in CHANNEL_OPTIONS" :key="option.value" :value="option.value">
                  {{ option.label }}
                </option>
              </select>
            </label>
            <label class="select-cell secondary-cell">
              <span class="sr-only">适合人群</span>
              <select v-model="filters.audience" class="select compact-select" aria-label="适合人群">
                <option v-for="option in AUDIENCE_OPTIONS" :key="option.value" :value="option.value">
                  {{ option.label }}
                </option>
              </select>
            </label>
            <label class="select-cell secondary-cell">
              <span class="sr-only">预算</span>
              <select v-model="filters.budget" class="select compact-select" aria-label="预算">
                <option v-for="option in BUDGET_OPTIONS" :key="option.value" :value="option.value">
                  {{ option.label }}
                </option>
              </select>
            </label>
          </div>
        </div>
      </div>
    </section>

    <div v-if="loading" class="route-grid" aria-busy="true" data-testid="browse-loading">
      <div v-for="index in PAGE_SIZE" :key="index" class="card skel-card">
        <div class="skeleton skel-cover"></div>
        <div class="skel-body">
          <Skeleton :lines="3" />
        </div>
      </div>
    </div>

    <div v-else-if="errorMessage" class="card">
      <p class="error-text">{{ errorMessage }}</p>
      <button type="button" class="btn small" @click="retry">重试</button>
    </div>

    <EmptyState
      v-else-if="!items.length"
      title="没有符合条件的路线"
      hint="换个关键词，或清空筛选看看全部路线"
    >
      <button type="button" class="btn ghost small" @click="clearFilters">清空筛选</button>
    </EmptyState>

    <template v-else>
      <div class="route-grid">
        <RouteCard v-for="item in items" :key="item.id" :route="item" />
      </div>
      <div class="more">
        <div v-if="loadMoreError" class="more-error">
          <p class="error-text">{{ loadMoreError }}</p>
          <button type="button" class="btn ghost small" :disabled="loadingMore" @click="loadMore">
            重试加载更多
          </button>
        </div>
        <button
          v-else-if="nextCursor"
          type="button"
          class="btn ghost small"
          :disabled="loadingMore"
          @click="loadMore"
        >
          {{ loadingMore ? '加载中…' : '加载更多' }}
        </button>
        <p v-else class="muted">已经到底了</p>
      </div>
    </template>
  </div>
</template>

<style scoped>
.browse-page {
  min-width: 0;
}

.filter-bar {
  position: sticky;
  top: 64px;
  z-index: 25;
  background: rgba(255, 255, 255, 0.88);
  backdrop-filter: saturate(160%) blur(12px);
  -webkit-backdrop-filter: saturate(160%) blur(12px);
  border: 1px solid var(--line-soft);
  border-radius: var(--radius);
  padding: 11px 14px;
  margin-bottom: 16px;
  box-shadow: var(--shadow-sm);
  display: flex;
  flex-direction: column;
  gap: 9px;
}

@media (max-width: 899px) {
  .filter-bar {
    position: static;
    background: var(--surface);
    backdrop-filter: none;
    -webkit-backdrop-filter: none;
  }
}

.filter-top {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}

.title-cluster {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}

.title-cluster h1 {
  font-size: 19px;
}

.count-badge {
  background: var(--brand-soft);
  color: var(--brand);
}

.search-wrap {
  position: relative;
  flex: 1 1 220px;
  min-width: 0;
}

.search-ico {
  position: absolute;
  left: 11px;
  top: 50%;
  transform: translateY(-50%);
  color: var(--muted);
  pointer-events: none;
}

.search-input {
  padding-left: 34px;
  height: 34px;
  font-size: 13.5px;
}

.clear-btn {
  flex-shrink: 0;
}

.filter-bottom {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.theme-rail {
  display: flex;
  align-items: center;
  gap: 6px;
  overflow-x: auto;
  flex: 1 1 280px;
  min-width: 0;
  padding-bottom: 1px;
}

.filter-controls {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
  min-width: 0;
}

.selects {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.secondary-cell {
  order: 1;
}

.sort-cell {
  order: 2;
}

.select-cell {
  display: inline-flex;
  min-width: 0;
}

.more-toggle {
  display: none;
  flex: 0 1 auto;
  align-items: center;
  justify-content: center;
  gap: 4px;
  min-width: 0;
  height: 30px;
  padding: 0 10px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--surface);
  color: var(--ink-2);
  font-size: 12px;
  font-weight: 600;
  white-space: nowrap;
  overflow: hidden;
  cursor: pointer;
  transition:
    background-color 140ms ease,
    border-color 140ms ease,
    color 140ms ease;
}

.more-toggle:hover {
  border-color: rgba(37, 99, 235, 0.4);
  color: var(--brand);
  background: var(--brand-soft);
}

.more-toggle:focus-visible {
  outline: 2px solid var(--brand);
  outline-offset: 2px;
}

.more-caret {
  margin-left: 2px;
  color: var(--muted);
  font-size: 11px;
  font-weight: 500;
}

.compact-select {
  height: 30px;
  padding: 0 24px 0 9px;
  font-size: 12.5px;
  border-radius: 8px;
  width: auto;
  min-width: 86px;
}

.route-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 16px;
}

@media (max-width: 1100px) {
  .route-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 640px) {
  .route-grid {
    grid-template-columns: 1fr;
  }

  .filter-controls {
    width: 100%;
  }

  .more-toggle {
    display: inline-flex;
    order: 1;
  }

  /* 移动端让排序保持可见，仅折叠其余四个次要筛选；展开后进入下方两列网格。 */
  .selects {
    display: contents;
  }

  .sort-cell {
    order: 2;
    flex: 0 0 96px;
  }

  .secondary-cell {
    display: none;
    order: 3;
    flex: 0 0 calc(50% - 3px);
    min-width: 0;
  }

  .selects.open .secondary-cell {
    display: inline-flex;
  }

  .compact-select {
    width: 100%;
    min-width: 0;
  }
}

.skel-card {
  padding: 0;
  overflow: hidden;
  margin-bottom: 0;
}

.skel-cover {
  height: 136px;
  border-radius: 0;
}

.skel-body {
  padding: 12px 14px;
}

.more-error {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
}

.more {
  display: flex;
  justify-content: center;
  padding: 18px 0 6px;
}

.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
  border: 0;
}
</style>
