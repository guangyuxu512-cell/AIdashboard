<script setup lang="ts">
import { keepPreviousData, useQuery } from '@tanstack/vue-query'
import { useFullscreen, useSessionStorage, useTimestamp, useWindowSize } from '@vueuse/core'
import { Maximize, Minimize, Settings2, TriangleAlert } from '@lucide/vue'
import {
  NButton,
  NButtonGroup,
  NIcon,
  NResult,
  NTag,
  useMessage,
} from 'naive-ui'
import { computed, ref, watch } from 'vue'

import { deviceOverviewDataSource } from '@/entities/device/api/device-overview-data-source'
import ErrorState from '@/shared/components/ErrorState.vue'
import LoadingState from '@/shared/components/LoadingState.vue'
import StatusTag from '@/shared/components/StatusTag.vue'
import { ApiError, getErrorMessage } from '@/shared/api'
import AppButton from '@/shared/ui/AppButton.vue'
import { useAuthStore } from '@/stores/auth'

import {
  overviewReferenceSize,
  overviewThemeOptions,
  useOverviewTheme,
} from './design/theme'
import {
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
import ControlDetails from './ui/ControlDetails.vue'
import AiRail from './ui/AiRail.vue'
import BusinessPanel from './ui/BusinessPanel.vue'
import ControlStatusBar from './ui/ControlStatusBar.vue'
import DisplaySettings from './ui/DisplaySettings.vue'
import OverviewIcon from './ui/OverviewIcon.vue'
import ReportDetails from './ui/ReportDetails.vue'

const auth = useAuthStore()
const theme = useOverviewTheme()
const message = useMessage()
const { isSupported, isFullscreen, toggle } = useFullscreen()
const { width, height } = useWindowSize()
const screenScale = computed(() =>
  Math.min(
    width.value / overviewReferenceSize.width,
    height.value / overviewReferenceSize.height,
  ),
)
const userId = auth.currentUser?.userId ?? 'local'
const savedPeriod = useSessionStorage('mirageagent.overview-period.v1.' + userId, 'today', {
  flush: 'sync',
})
const period = computed<OverviewPeriod>({
  get: () => periodOptions.find((option) => option.value === savedPeriod.value)?.value ?? 'today',
  set: (value) => { savedPeriod.value = value },
})
const now = useTimestamp({ interval: 5000 })
const liveClock = computed(() => displayClock(now.value))
const settingsOpen = ref(false)
const { preferences, update, ready: preferencesReady, saving: preferencesSaving,
  syncing: preferencesSyncing, syncFailed: preferencesSyncFailed, synchronize: synchronizePreferences } =
  useOverviewPreferences(userId, (text) => message.warning(text))
const detailOpen = ref(false)
const controlOpen = ref(false)
const aiOpen = ref(false)
const activeDevice = ref<string>()
const activeAiRole = ref<string>()
useOverviewUpdate(() => auth.isAuthenticated && !settingsOpen.value && !detailOpen.value &&
  !controlOpen.value && !aiOpen.value)
function showControl(deviceId?: string) {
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
  queryFn: async ({ client, queryKey, signal }) => retainListingShopNames(
    await getListingProgress(signal),
    client.getQueryData<ListingProgressSnapshot>(queryKey),
  ),
  refetchInterval: ({ state }) => {
    if (state.status === 'error') return interval
    const inProgress = state.data?.shops.some(({ progress }) =>
      progress?.status === 'working' || progress?.status === 'waiting',
    )
    return inProgress ? 5_000 : 10_000
  },
})
// Refetch the selected range at the Beijing day boundary without replacing its mounted cards.
watch(
  () => overviewBusinessDay(now.value),
  () => { void overview.refetch() },
)

const deviceQuery = useQuery({
  queryKey: ['overview-guard-health'],
  queryFn: () => deviceOverviewDataSource.getWatchdogOverview(),
  refetchInterval: interval,
})
const actorQuery = useQuery({
  queryKey: ['overview-actors'],
  queryFn: ({ signal }) => readActors(signal),
  refetchInterval: interval,
})
const systemActivity = useQuery({
  queryKey: ['overview-system-activity'],
  queryFn: ({ signal }) => getSystemActivity(signal),
  refetchInterval: 15_000,
})
const aiDirectory = useQuery({
  queryKey: computed(() => ['overview-ai-directory', auth.currentUser?.userId] as const),
  queryFn: ({ signal }) => getAiDirectory(signal),
  enabled: computed(() => auth.isSuperAccount),
  refetchInterval: interval,
})
function groupQuery(source: string) {
  const current = computed(() =>
    overview.data.value?.groups.find((item) => item.source === source),
  )
  const query = useQuery({
    queryKey: ['overview-groups', source],
    queryFn: async ({ signal }): Promise<LoadedGroupSnapshot | null> => {
      const snapshot = current.value
      if (!snapshot) return null
      return { snapshot, rows: await readGroupCards(snapshot, signal) }
    },
    enabled: computed(() => !!current.value),
    staleTime: Infinity,
    refetchInterval: ({ state }) => state.status === 'error' ? interval : false,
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
    data: computed(() => current.value ? query.data.value ?? undefined : undefined),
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
    mergeSystemGroupStates(createGroupStates(actorQuery.data.value ?? [], now.value), systemActivity.data.value, now.value),
    now.value,
    listingProgress.data.value,
  ).map((board) => ({
    ...board,
    status: board.id === 'operations' || board.id === 'library'
      ? systemBoardStatus(systemActivity.data.value,
          board.id === 'operations' ? 'operations-center' : 'product-library', now.value, systemActivity.isError.value)
        ?? board.status
      : board.status,
    empty:
      (board.id === 'operations' && operationGroups.isError.value) ||
      (board.id === 'library' && libraryGroups.isError.value)
        ? '分组快照暂不可读'
        : board.empty,
  })),
)
const upper = computed(() => boards.value.slice(0, 2))
const lower = computed(() => boards.value.slice(2))
const actors = computed(() =>
  createActorCards(
    actorQuery.data.value ?? [],
    actorQuery.isError.value,
    now.value,
  ),
)
const dashboardActors = computed(() => createManagedActors(
  actors.value, aiDirectory.data.value, aiDirectory.isError.value, now.value,
))
const visibleActors = computed(() =>
  activeFirst(orderedCards(dashboardActors.value, preferences.value.actors), (card) => card.active),
)
const actorCount = computed(
  () => dashboardActors.value.filter((actor) => actor.acceptedAt).length,
)
const devices = computed(() =>
  (deviceQuery.data.value ?? []).filter((device) => device.device_enabled),
)
const online = computed(() =>
  devices.value.filter((device) => device.connection_status === 'online'),
)
const incidents = computed(
  () =>
    devices.value.filter((device) => device.connection_status === 'offline')
      .length +
    online.value.reduce(
      (sum, device) =>
        sum +
        device.items.filter(
          (item) => item.state === 'offline' || item.state === 'error',
        ).length,
      0,
    ),
)
const permissionDenied = computed(
  () =>
    overview.error.value instanceof ApiError &&
    overview.error.value.status === 403,
)
const rangeLabel = computed(() => {
  const data = overview.data.value
  if (!data) return ''
  return data.startDate === data.endDate
    ? data.startDate
    : data.startDate + ' 至 ' + data.endDate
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
const listingActions: Record<string, string> = {
  published: 'listing.published',
  warehouse: 'listing.warehouse_saved',
  draft: 'listing.draft_saved',
}

function filter(extra: Partial<DetailFilter> = {}): DetailFilter | undefined {
  const data = overview.data.value
  if (!data) return undefined
  return {
    start: data.startDate + 'T00:00:00+08:00',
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
  const note =
    displayCount(value.value) + (board.id === 'listing' ? ' 条逐店结果' : ' 个')
  if (board.id === 'library' && ['stock', 'groups'].includes(value.id)) {
    showDetails({
      title,
      note: note + ' · ' + board.status,
      link: { label: '打开商品库', href: 'https://pdc.mysiyuai.top/' },
    })
    return
  }
  if (board.id === 'listing' && value.id === 'pending') {
    showDetails({ title, note: note + '等待平台核实' })
    return
  }
  if (board.id === 'afterSales') return
  const action =
    board.id === 'operations'
      ? operationActions[value.id]
      : board.id === 'listing'
        ? listingActions[value.id]
        : undefined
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
    ? '已上架 ' +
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
        ? ' · 批次进度 ' + displayProgress(card.progress) + ' · ' +
          displayCount(card.progress.taskCount) + ' 个批次'
        : '')
    : card.detail
  showDetails({
    title,
    note,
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
    note: '守护异常 ' + incidents.value + ' 项',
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
  <div class="overview-shell" :style="{ '--overview-scale': screenScale }">
    <header class="overview-panel overview-header">
      <div class="overview-actions overview-brand">
        <StatusTag label="MirageAgent" tone="success" appearance="dot" />
        <h1>MirageAgent</h1>
        <NTag
          v-if="overview.data.value"
          class="overview-status overview-mono"
          data-tone="blue"
          size="small"
          >更新 {{ displayTime(overview.data.value.generatedAt) }}</NTag
        >
      </div>
      <div class="overview-actions overview-header-actions">
        <div
          class="overview-theme-picker"
          role="group"
          aria-label="界面主题切换"
        >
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
          :data-tone="incidents ? 'amber' : 'emerald'"
          size="small"
          secondary
          @click="showIssues"
        >
          <OverviewIcon
            :glyph="TriangleAlert"
            :tone="incidents ? 'amber' : 'emerald'"
          />
          异常排查
        </NButton>
        <AppButton size="small" @click="settingsOpen = true">
          <NIcon :component="Settings2" aria-hidden="true" /> 卡片设置
        </AppButton>
        <AppButton size="small" @click="fullscreen">
          <NIcon
            :component="isFullscreen ? Minimize : Maximize"
            aria-hidden="true"
          />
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
          :devices="devices"
          :online="online.length"
          :incidents="incidents"
          :loading="deviceQuery.isPending.value"
          :failed="deviceQuery.isError.value"
          @issues="showIssues"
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
            <StatusTag
              v-if="!overview.data.value.listing"
              label="上架结果待回传"
            />
            <StatusTag
              v-if="overview.isError.value"
              label="更新失败，显示最近快照"
              tone="warning"
            />
          </div>
          <div class="overview-actions">
            <span class="overview-muted">{{ rangeLabel }}</span>
            <AppButton tone="text" size="small" @click="showIssues"
              >查看明细 ›</AppButton
            >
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
    <ReportDetails v-model:show="detailOpen" v-bind="detail" />
    <ControlDetails
      v-model:show="controlOpen"
      :guards="deviceQuery.data.value ?? []"
      :guard-failed="deviceQuery.isError.value"
      :guard-loading="deviceQuery.isFetching.value"
      :scale="screenScale"
      :now="now"
      :active-device="activeDevice"
      :refresh-guards="deviceQuery.refetch"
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
