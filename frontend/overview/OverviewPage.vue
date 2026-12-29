<script setup lang="ts">
import { keepPreviousData, useQuery } from '@tanstack/vue-query'
import { useFullscreen, useSessionStorage, useTimestamp, useWindowSize } from '@vueuse/core'
import { Maximize, Minimize, Settings2, TriangleAlert } from '@lucide/vue'
import { NButton, NButtonGroup, NIcon, NResult, NTag, useMessage } from 'naive-ui'
import { computed, ref, shallowRef, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import LiveBoard from './ui/LiveBoard.vue'
import './design/live.css'

import ErrorState from '@/shared/components/ErrorState.vue'
import LoadingState from '@/shared/components/LoadingState.vue'
import StatusTag from '@/shared/components/StatusTag.vue'
import { ApiError, getErrorMessage } from '@/shared/api'
import AppButton from '@/shared/ui/AppButton.vue'
import { useAuthStore } from '@/stores/auth'

import { overviewReferenceSize, overviewThemeOptions, useOverviewTheme } from './design/theme'
import {
  getFlow,
  getListingProgress,
  getOverview,
  getSystemActivity,
  readActors,
  readGroupCards,
  type DetailFilter,
} from './model/api'
import type {
  Board,
  BoardMetric,
  GroupSnapshot,
  ListingProgressSnapshot,
  LoadedGroupSnapshot,
  OverviewPeriod,
  ReportingEvent,
  TrackCard,
} from './model/contracts'
import {
  activeFirst,
  createActorCards,
  createBoards,
  createGroupStates,
  displayClock,
  displayCount,
  displayProgress,
  displayTime,
  orderedCards,
  overviewBusinessDay,
  periodOptions,
  reportTitle,
  retainListingShopNames,
  mergeSystemGroupStates,
  systemBoardStatus,
} from './model/display'
import { useOverviewPreferences } from './model/preferences'
import { useOverviewUpdate } from './model/useOverviewUpdate'
import { createManagedActors, getAiDirectory } from './model/ai-management'
import AiManagement from './ui/AiManagement.vue'
import { useControlHealth } from './model/use-control-health'
import ControlDetails from './ui/ControlDetails.vue'
import AiRail from './ui/AiRail.vue'
import BusinessPanel from './ui/BusinessPanel.vue'
import ControlStatusBar from './ui/ControlStatusBar.vue'
import DisplaySettings from './ui/DisplaySettings.vue'
import OverviewIcon from './ui/OverviewIcon.vue'
import ReportDetails from './ui/ReportDetails.vue'
import ServerLogs from './ui/ServerLogs.vue'

const route = useRoute()
const router = useRouter()
const groupMode = computed(() => route.query.view === 'groups')
function switchBoard(full: boolean) {
  void router.push({ query: { ...route.query, view: full ? 'groups' : undefined } })
}
const logTaskId = ref<string>()
function showLogs(task?: string) {
  logTaskId.value = task
  logsOpen.value = true
}
const auth = useAuthStore()
const theme = useOverviewTheme()
const message = useMessage()
const { isSupported, isFullscreen, toggle } = useFullscreen()
const { width, height } = useWindowSize()
const screenScale = computed(() =>
  Math.min(width.value / overviewReferenceSize.width, height.value / overviewReferenceSize.height),
)
const userId = auth.currentUser?.userId ?? 'local'
const savedPeriod = useSessionStorage('mirageagent.overview-period.v1.' + userId, 'today', {
  flush: 'sync',
})
const period = computed<OverviewPeriod>({
  get: () => periodOptions.find((option) => option.value === savedPeriod.value)?.value ?? 'today',
  set: (value) => {
    savedPeriod.value = value
  },
})
const now = useTimestamp({ interval: 5000 })
const liveClock = computed(() => displayClock(now.value))
const logsOpen = ref(false)
const settingsOpen = ref(false)
const {
  preferences,
  update,
  ready: preferencesReady,
  saving: preferencesSaving,
  syncing: preferencesSyncing,
  syncFailed: preferencesSyncFailed,
  synchronize: synchronizePreferences,
} = useOverviewPreferences(userId, (text) => message.warning(text))
const detailOpen = ref(false)
const controlOpen = ref(false)
const aiOpen = ref(false)
const activeDevice = ref<string>()
const activeAiRole = ref<string>()
useOverviewUpdate(
  () =>
    auth.isAuthenticated &&
    !settingsOpen.value &&
    !detailOpen.value &&
    !controlOpen.value &&
    !aiOpen.value &&
    !logsOpen.value,
)
const anomaliesOnly = ref(false)
function showControl(deviceId?: string, onlyAbnormal = false) {
  anomaliesOnly.value = onlyAbnormal
  activeDevice.value = deviceId
  controlOpen.value = true
}
function showAi(roleId?: string) {
  activeAiRole.value = roleId
  aiOpen.value = true
}
const detail = ref<{
  title: string
  note?: string
  ledgerGroupId?: string
  event?: ReportingEvent
  filter?: DetailFilter
  link?: { label: string; href: string }
}>({ title: '' })
const interval = 30_000
const overview = useQuery({
  queryKey: computed(() => ['overview-report', period.value] as const),
  queryFn: ({ queryKey, signal }) => getOverview(queryKey[1], signal),
  placeholderData: keepPreviousData,
  refetchInterval: interval,
})
const listingProgress = useQuery({
  queryKey: ['overview-listing-progress'] as const,
  queryFn: async ({ client, queryKey, signal }) =>
    retainListingShopNames(
      await getListingProgress(signal),
      client.getQueryData<ListingProgressSnapshot>(queryKey),
    ),
  refetchInterval: ({ state }) => {
    if (state.status === 'error') return interval
    const inProgress = state.data?.shops.some(
      ({ progress }) => progress?.status === 'working' || progress?.status === 'waiting',
    )
    return inProgress ? 5_000 : 10_000
  },
})
// Refetch the selected range at the Beijing day boundary without replacing its mounted cards.
watch(
  () => overviewBusinessDay(now.value),
  () => {
    void overview.refetch()
  },
)

const health = useControlHealth(now)
const actorQuery = useQuery({
  queryKey: ['overview-actors'],
  queryFn: ({ signal }) => readActors(signal),
  refetchInterval: ({ state }) => (groupMode.value || state.status === 'error' ? interval : 5_000),
  refetchIntervalInBackground: groupMode,
})
const systemActivity = useQuery({
  queryKey: ['overview-system-activity'],
  queryFn: ({ signal }) => getSystemActivity(signal),
  refetchInterval: 15_000,
  enabled: groupMode,
})
const flow = useQuery({
  queryKey: ['overview-flow'] as const,
  queryFn: async ({ signal, client, queryKey }) => {
    const next = await getFlow(signal)
    const prior = client.getQueryData<Awaited<ReturnType<typeof getFlow>>>(queryKey)
    return prior && Date.parse(next.generatedAt) < Date.parse(prior.generatedAt) ? prior : next
  },
  enabled: computed(() => !groupMode.value),
  refetchInterval: ({ state }) => (state.status === 'error' ? interval : 5_000),
  refetchIntervalInBackground: false,
})
const activity = computed(() => (groupMode.value ? systemActivity.data.value : flow.data.value))
const activityFailed = computed(() =>
  groupMode.value ? systemActivity.isError.value : flow.isError.value,
)
const latestGroups = shallowRef<{ at: number; groups: GroupSnapshot[] }>()
watch(
  [overview.data, flow.data],
  (sources) => {
    for (const result of sources) {
      if (!result) continue
      const at = Date.parse(result.generatedAt)
      if (!latestGroups.value || at >= latestGroups.value.at)
        latestGroups.value = { at, groups: result.groups }
    }
  },
  { immediate: true },
)
const aiDirectory = useQuery({
  queryKey: computed(() => ['overview-ai-directory', auth.currentUser?.userId] as const),
  queryFn: ({ signal }) => getAiDirectory(signal),
  enabled: computed(() => auth.isSuperAccount),
  refetchInterval: interval,
})
function groupQuery(source: string) {
  const current = computed(() => latestGroups.value?.groups.find((item) => item.source === source))
  const query = useQuery({
    queryKey: ['overview-groups', source],
    queryFn: async ({ signal }): Promise<LoadedGroupSnapshot | null> => {
      const snapshot = current.value
      if (!snapshot) return null
      return { snapshot, rows: await readGroupCards(snapshot, signal) }
    },
    enabled: computed(() => !!current.value),
    staleTime: Infinity,
    refetchInterval: ({ state }) => (state.status === 'error' ? interval : false),
  })
  // Keep the same query data visible until a complete replacement is ready.
  watch(
    [() => current.value?.snapshotId, () => query.data.value?.snapshot.snapshotId],
    ([requested, displayed]) => {
      if (requested && requested !== displayed && (displayed || query.isError.value)) {
        void query.refetch()
      }
    },
    { immediate: true },
  )
  return {
    data: computed(() => (current.value ? (query.data.value ?? undefined) : undefined)),
    isError: query.isError,
  }
}

const operationGroups = groupQuery('operations-center')
const libraryGroups = groupQuery('product-library')
const boards = computed(() =>
  createBoards(
    overview.data.value,
    operationGroups.data.value,
    libraryGroups.data.value,
    mergeSystemGroupStates(
      createGroupStates(actorQuery.data.value ?? [], now.value),
      activity.value,
      now.value,
    ),
    now.value,
    listingProgress.data.value,
    health.value.sourcingProgress,
  ).map((board) => ({
    ...board,
    status:
      board.id === 'operations' || board.id === 'library'
        ? (systemBoardStatus(
            activity.value,
            board.id === 'operations' ? 'operations-center' : 'product-library',
            now.value,
            activityFailed.value,
          ) ?? board.status)
        : board.status,
    empty:
      (board.id === 'operations' && operationGroups.isError.value) ||
      (board.id === 'library' && libraryGroups.isError.value)
        ? '分组快照暂不可读'
        : board.empty,
  })),
)
const upper = computed(() => boards.value.slice(0, 2))
const selectedLedger = computed(() =>
  detail.value.ledgerGroupId
    ? boards.value
        .find((board) => board.id === 'operations')
        ?.trackCards.find((card) => card.id === detail.value.ledgerGroupId)?.ledger
    : undefined,
)
const lower = computed(() => boards.value.slice(2))
const actors = computed(() =>
  createActorCards(actorQuery.data.value ?? [], actorQuery.isError.value, now.value),
)
const dashboardActors = computed(() =>
  createManagedActors(actors.value, aiDirectory.data.value, aiDirectory.isError.value, now.value),
)
const visibleActors = computed(() =>
  activeFirst(orderedCards(dashboardActors.value, preferences.value.actors), (card) => card.active),
)
const actorCount = computed(() => dashboardActors.value.filter((actor) => actor.acceptedAt).length)
const incidents = computed(() =>
  health.value.failed || health.value.loading ? null : health.value.summary.anomalies,
)
const permissionDenied = computed(
  () => overview.error.value instanceof ApiError && overview.error.value.status === 403,
)
const rangeLabel = computed(() => {
  const data = overview.data.value
  if (!data) return ''
  return data.startDate === data.endDate ? data.startDate : data.startDate + ' 至 ' + data.endDate
})
const sources = {
  operations: 'operations-center',
  library: 'product-library',
  listing: 'listing-tool',
} as const
const operationActions: Record<string, string> = {
  candidates: 'candidate.created',
  collected: 'collection.saved',
  sourced: 'sourcing.ready',
  transferred: 'product.transferred',
}

function filter(extra: Partial<DetailFilter> = {}): DetailFilter | undefined {
  const data = overview.data.value
  if (!data) return undefined
  return {
    start:
      (extra.source === sources.listing && extra.shopId ? data.endDate : data.startDate) +
      'T00:00:00+08:00',
    end: data.generatedAt,
    ...extra,
  }
}
function showDetails(value: typeof detail.value) {
  detail.value = value
  detailOpen.value = true
}
function metricDetails(board: Board, value: BoardMetric) {
  const title = board.label + ' · ' + value.label
  const note = displayCount(value.value) + (board.id === 'listing' ? ' 条逐店结果' : ' 个')
  if (board.id === 'library' && ['stock', 'groups'].includes(value.id)) {
    showDetails({
      title,
      note: note + ' · ' + board.status,
      link: { label: '打开商品库', href: 'https://pdc.mysiyuai.top/' },
    })
    return
  }
  if (board.id === 'listing') {
    showDetails({
      title,
      note,
      filter: filter({ source: sources.listing, result: value.id }),
    })
    return
  }
  if (board.id === 'afterSales') return
  const action = board.id === 'operations' ? operationActions[value.id] : undefined
  const status = value.id === 'failed' ? 'failed' : 'completed'
  showDetails({
    title,
    note,
    filter: filter({ source: sources[board.id], action, status }),
  })
}
function cardDetails(board: Board, card: TrackCard) {
  if (board.id === 'afterSales') return
  const title = board.label + ' · ' + card.label
  const note = card.metrics
    ? card.detail +
      ' · 已上架 ' +
      card.metrics.published +
      ' · 已入仓 ' +
      card.metrics.warehouse +
      ' · 草稿 ' +
      card.metrics.draft +
      ' · 待确认 ' +
      card.metrics.pending +
      ' · 失败 ' +
      card.metrics.failed +
      (card.progress
        ? ' · 当前进度 ' +
          displayProgress(card.progress) +
          ' · ' +
          displayCount(card.progress.taskCount) +
          ' 个批次'
        : '')
    : card.detail
  showDetails({
    title,
    note,
    ledgerGroupId: card.ledger ? card.id : undefined,
    filter: filter({
      source: sources[board.id],
      ...(card.snapshotGroup ? { groupId: card.id } : { shopId: card.id }),
    }),
  })
}
function eventDetails(event: ReportingEvent) {
  showDetails({ title: reportTitle(event), event })
}
function showIssues() {
  showDetails({
    title: '异常与追溯',
    filter: filter({ status: 'failed' }),
  })
}
async function fullscreen() {
  if (!isSupported.value) {
    message.info('可按 F11 进入浏览器全屏')
    return
  }
  try {
    await toggle()
  } catch {
    message.info('可按 F11 进入浏览器全屏')
  }
}
</script>

<template>
  <div
    class="overview-shell"
    :data-palette="theme.theme"
    :class="{ 'is-live': !groupMode }"
    :style="{ '--overview-scale': screenScale }"
  >
    <header v-if="groupMode" class="overview-panel overview-header">
      <div class="overview-actions overview-brand">
        <StatusTag label="MirageAgent" tone="success" appearance="dot" />
        <h1><AppButton size="small" tone="text" @click="switchBoard(false)">‹ 经营总览</AppButton></h1>
        <NTag
          v-if="overview.data.value"
          class="overview-status overview-mono"
          data-tone="blue"
          size="small"
          >更新 {{ displayTime(overview.data.value.generatedAt) }}</NTag
        >
      </div>
      <div class="overview-actions overview-header-actions">
        <div class="overview-theme-picker" role="group" aria-label="界面主题切换">
          <NButton
            v-for="option in overviewThemeOptions"
            :key="option.value"
            size="tiny"
            quaternary
            class="overview-theme-option"
            :aria-pressed="theme.theme === option.value"
            @click="theme.select(option.value)"
          >
            <span
              class="overview-theme-dot"
              :style="{
                '--theme-dot': option.dot,
                '--theme-dot-border': option.dotBorder,
              }"
              aria-hidden="true"
            />
            {{ option.label }}
          </NButton>
        </div>
        <NButtonGroup aria-label="日期范围">
          <AppButton
            v-for="option in periodOptions"
            :key="option.value"
            size="small"
            :tone="period === option.value ? 'primary' : 'secondary'"
            :aria-pressed="period === option.value"
            @click="period = option.value"
            >{{ option.label }}</AppButton
          >
        </NButtonGroup>
        <time class="overview-clock overview-mono" aria-label="北京时间">
          <span class="overview-clock-dot" aria-hidden="true" />
          {{ liveClock }}
        </time>
        <NButton
          v-if="overview.data.value"
          class="overview-hub-issue"
          :data-tone="incidents === 0 ? 'emerald' : 'amber'"
          size="small"
          secondary
          @click="showIssues"
        >
          <OverviewIcon :glyph="TriangleAlert" :tone="incidents === 0 ? 'emerald' : 'amber'" />
          异常排查
        </NButton>
        <AppButton v-if="overview.data.value?.logsEnabled" size="small" @click="showLogs()">
          系统日志
        </AppButton>
        <AppButton size="small" @click="settingsOpen = true">
          <NIcon :component="Settings2" aria-hidden="true" /> 卡片设置
        </AppButton>
        <AppButton size="small" @click="fullscreen">
          <NIcon :component="isFullscreen ? Minimize : Maximize" aria-hidden="true" />
          {{ isFullscreen ? '退出全屏' : '全屏' }}
        </AppButton>
      </div>
    </header>
    <div v-if="overview.isPending.value" class="overview-initial">
      <LoadingState />
    </div>
    <div v-else-if="!overview.data.value" class="overview-initial">
      <NResult
        v-if="permissionDenied"
        status="403"
        title="没有经营总览权限"
        description="请使用有汇总读取权限的中控账号。"
      />
      <ErrorState
        v-else
        :description="getErrorMessage(overview.error.value)"
        retryable
        @retry="overview.refetch()"
      />
    </div>
    <LiveBoard
      v-else-if="!groupMode"
      v-model:period="period"
      :report="overview.data.value"
      :boards="boards"
      :preferences="preferences"
      :actors="visibleActors"
      :reports="actorQuery.data.value ?? []"
      :system="activity"
      :health="health"
      :now="now"
      :is-fullscreen="isFullscreen"
      :can-manage="auth.isSuperAccount"
      :loading-range="overview.isPlaceholderData.value"
      :stale="
        overview.isError.value ||
        listingProgress.isError.value ||
        actorQuery.isError.value ||
        flow.isError.value ||
        operationGroups.isError.value ||
        libraryGroups.isError.value
      "
      :actors-failed="actorQuery.isError.value"
      :operation-groups="operationGroups.data.value"
      :library-groups="libraryGroups.data.value"
      @metric="metricDetails"
      @card="cardDetails"
      @event="eventDetails"
      @issues="showIssues"
      @control="showControl"
      @manage="showAi"
      @logs="showLogs"
      @groups="switchBoard(true)"
      @settings="settingsOpen = true"
      @fullscreen="fullscreen"
    />
    <div v-else class="overview-grid">
      <main class="overview-main">
        <div class="overview-board-row">
          <BusinessPanel
            v-for="board in upper"
            :key="board.id"
            :board="board"
            :preference="preferences[board.id]"
            @metric="metricDetails(board, $event)"
            @card="cardDetails(board, $event)"
          />
        </div>
        <ControlStatusBar
          :devices="health.guards"
          :online="health.online"
          :incidents="incidents"
          :loading="health.guardLoading"
          :failed="health.guardFailed"
          @issues="showControl(undefined, true)"
          @details="showControl"
        />
        <div class="overview-board-row">
          <BusinessPanel
            v-for="board in lower"
            :key="board.id"
            :board="board"
            :preference="preferences[board.id]"
            @metric="metricDetails(board, $event)"
            @card="cardDetails(board, $event)"
          />
        </div>
        <footer class="overview-panel overview-footer">
          <div class="overview-actions">
            <strong class="overview-footer-title">
              <OverviewIcon :glyph="TriangleAlert" tone="amber" />
              待处理异常
            </strong>
            <StatusTag
              v-if="overview.data.value.library"
              :label="'商品库处理失败 ' + overview.data.value.library.failed"
              :tone="overview.data.value.library.failed ? 'warning' : 'neutral'"
            />
            <StatusTag v-if="!overview.data.value.listing" label="上架结果待回传" />
            <StatusTag v-if="overview.isError.value" label="更新失败，显示最近快照" tone="warning" />
          </div>
          <div class="overview-actions">
            <span class="overview-muted">{{ rangeLabel }}</span>
            <AppButton tone="text" size="small" @click="showIssues">查看明细 ›</AppButton>
          </div>
        </footer>
      </main>
      <AiRail
        :actors="visibleActors"
        :events="overview.data.value.recent"
        :actor-count="actorCount"
        :refresh-seconds="interval / 1000"
        :status-unavailable="actorQuery.isError.value"
        :can-manage="auth.isSuperAccount"
        @event="eventDetails"
        @manage="showAi"
      />
    </div>
    <ServerLogs
      v-if="logsOpen && overview.data.value?.logsEnabled"
      v-model:show="logsOpen"
      :ledger-task-id="logTaskId"
    />
    <DisplaySettings
      v-model:show="settingsOpen"
      :boards="boards"
      :actors="dashboardActors"
      :preferences="preferences"
      :disabled="!preferencesReady || preferencesSaving || preferencesSyncing"
      :sync-failed="preferencesSyncFailed"
      @update="update"
      @retry="synchronizePreferences"
    />
    <ReportDetails v-model:show="detailOpen" v-bind="detail" :ledger="selectedLedger" />
    <ControlDetails
      v-model:show="controlOpen"
      :health="health"
      :anomalies-only="anomaliesOnly"
      :scale="screenScale"
      :now="now"
      :active-device="activeDevice"
    />
    <AiManagement
      v-if="auth.isSuperAccount"
      v-model:show="aiOpen"
      :directory="aiDirectory.data.value"
      :failed="aiDirectory.isError.value"
      :fetching="aiDirectory.isFetching.value"
      :scale="screenScale"
      :selected-id="activeAiRole"
      @refresh="aiDirectory.refetch()"
    />
  </div>
</template>