<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import {
  Bot,
  Box,
  BookText,
  ChevronRight,
  Headphones,
  LayoutDashboard,
  LayoutGrid,
  ListFilter,
  Maximize,
  Minimize,
  Monitor,
  Palette,
  Settings2,
  Store,
  TriangleAlert,
} from '@lucide/vue'
import { NButton, NDropdown, NEmpty, NProgress, NSelect } from 'naive-ui'
import AppButton from '@/shared/ui/AppButton.vue'
import AppFadeScroll from '@/shared/ui/AppFadeScroll.vue'
import { overviewThemeOptions, useOverviewTheme } from '../design/theme'
import type {
  ActorReport,
  Board,
  BoardMetric,
  LoadedGroupSnapshot,
  OverviewPeriod,
  OverviewReport,
  ReportingEvent,
  SystemActivitySnapshot,
  TrackCard,
} from '../model/contracts'
import {
  displayClock,
  displayCount,
  displayTime,
  orderedCards,
  periodOptions,
  reportTitle,
  systemActivity,
  type ActorCard,
} from '../model/display'
import {
  groupChanges,
  groupIndex,
  isGroupBoard,
  linkActors,
  sourceForBoard,
  visibleTracks,
} from '../model/live'
import type { Preferences } from '../model/preferences'
import type { ControlHealth } from '../model/use-control-health'
import IndicatorBelt from './IndicatorBelt.vue'
import ShopResults from './ShopResults.vue'
import LedgerList from './LedgerList.vue'

const props = defineProps<{
  report: OverviewReport
  boards: Board[]
  preferences: Preferences
  actors: ActorCard[]
  reports: ActorReport[]
  health: ControlHealth
  now: number
  isFullscreen: boolean
  canManage: boolean
  loadingRange: boolean
  stale: boolean
  actorsFailed: boolean
  system?: SystemActivitySnapshot
  operationGroups?: LoadedGroupSnapshot
  libraryGroups?: LoadedGroupSnapshot
}>()
const emit = defineEmits<{
  metric: [board: Board, value: BoardMetric]
  card: [board: Board, value: TrackCard]
  event: [ReportingEvent]
  issues: []
  control: [deviceId?: string, onlyAbnormal?: boolean]
  manage: [role?: string]
  logs: [id?: string]
  groups: []
  settings: []
  fullscreen: []
}>()
const period = defineModel<OverviewPeriod>('period', { required: true })
const theme = useOverviewTheme()
const navigation = [
  ['home', '经营总览', LayoutDashboard],
  ['shops', '店铺明细', Store],
  ['after', '售后中心', Headphones],
  ['devices', '中控台', Monitor],
  ['ledger', '任务账本', BookText],
  ['logs', '系统日志', ListFilter],
] as const
type Tab = (typeof navigation)[number][0]
const tab = ref<Tab>('home')
const selected = ref<string>()
const promotions = ref(false)
const focusKey = ref('')
function go(id: Tab, task?: string, promo = false) {
  if (id === 'logs') return emit('logs')
  if (id === 'devices') return emit('control')
  focusKey.value = ''
  tab.value = id
  selected.value = task
  promotions.value = promo
}
const options = periodOptions.map((item) => ({ ...item }))
const label = computed(() => periodOptions.find((item) => item.value === period.value)?.label ?? '')
const groups = computed(() => props.boards.filter(isGroupBoard))
const index = computed(() => groupIndex(groups.value))
const links = computed(() => linkActors(props.reports, props.actors, props.now, props.actorsFailed))
const changes = ref(new Map<string, { count: number; at: number }>())
watch([() => props.operationGroups, () => props.libraryGroups], (next, previous) => {
  for (const [i, snapshot] of next.entries()) {
    if (previous[i] === snapshot) continue
    for (const [key] of changes.value)
      if (key.startsWith((previous[i]?.snapshot.source ?? '') + ':')) changes.value.delete(key)
    for (const [key, count] of groupChanges(snapshot, previous[i]))
      changes.value.set(key, { count, at: props.now })
  }
})
const sections = computed(() =>
  groups.value.map((board) => {
    const pref = props.preferences[board.id]
    const deltaOf = (id: string) => {
      const shift = changes.value.get(sourceForBoard[board.id] + ':' + id)
      return shift && props.now - shift.at < 30_000 ? shift.count : 0
    }
    const rows = visibleTracks(board, pref, (card) => !!deltaOf(card.id)).map((card) => {
      const key = sourceForBoard[board.id] + ':' + card.id
      const delta = deltaOf(card.id)
      const owners = links.value.live.get(key)?.map((actor) => actor.name)
      return { key, card, delta, owners: owners?.join('、') }
    })

    return { board, rows, metrics: orderedCards(board.metrics, pref).slice(0, 3) }
  }),
)
const listing = computed(() => props.boards.find((b) => b.id === 'listing')!)
const after = computed(() => props.boards.find((b) => b.id === 'afterSales')!)
const problems = computed(() =>
  props.boards.flatMap((board) =>
    board.metrics
      .filter((metric) => ['failed', 'pending'].includes(metric.id) && (metric.value ?? 0) > 0)
      .map((metric) => ({ board, metric, title: board.label + ' · ' + metric.label })),
  ),
)
const devicesOk = computed(() => !props.health.loading && !props.health.failed)
const healthStats = computed(() => [
  [
    '管家在线',
    props.health.guardFailed || props.health.guardLoading
      ? '—'
      : props.health.online + ' / ' + props.health.guards.length,
  ],
  ['软件正常', devicesOk.value ? props.health.summary.software : '—'],
  ['账号正常', devicesOk.value ? props.health.summary.accounts : '—'],
])
const runningSoftware = computed(() =>
  (props.system?.items ?? []).flatMap((item) => {
    const state = systemActivity(item, props.now)
    if (!state?.active) return []
    const key = item.groupId ? item.source + ':' + item.groupId : ''
    const match = index.value.get(key)
    const count = Object.values(item.counts).reduce((n, c) => n + c.working, 0)
    return [
      {
        id: JSON.stringify([item.source, item.groupId]),
        key,
        match,
        state,
        count,
        label: match?.card.label ?? (item.source === 'operations-center' ? '运营中心' : '商品库'),
      },
    ]
  }),
)
const activity = computed(() =>
  links.value.rows.map(({ key, actor }) => ({
    key,
    actor,
    match: index.value.get(key),
    id: JSON.stringify([key, actor.id]),
  })),
)
function jump(key: string, actor: ActorCard) {
  if (actor.ledgerTaskId) return go('ledger', actor.ledgerTaskId)
  const match = index.value.get(key)
  if (match) emit('card', match.board, match.card)
  else if (props.canManage && actor.managedRoleId) emit('manage', actor.managedRoleId)
  else emit('groups')
}
</script>

<template>
  <header class="live-header">
    <h1 class="live-inline">
      <svg viewBox="0 0 32 34" width="32" height="34" aria-hidden="true">
        <path d="M16 1 30 9 23 13 16 9 2 17V9Z M2 25 9 21 16 25 30 17V25L16 33Z" fill="var(--live-green)" />
        <path d="M2 9 16 17 23 13 30 9V17L16 25 2 17Z" fill="var(--live-cyan)" opacity=".75" /></svg
      >思余经营汇总
    </h1>
    <nav aria-label="经营导航">
      <template v-for="[id, title, icon] in navigation" :key="id">
        <NButton
          v-if="id !== 'logs' || report.logsEnabled"
          quaternary
          :aria-pressed="tab === id"
          @click="go(id)"
        >
          <component :is="icon" :size="16" />{{ title }}
        </NButton>
      </template>
    </nav>
    <div class="live-tools live-inline">
      <time :title="'北京时间 · 汇总更新 ' + displayTime(report.generatedAt)"
        >{{ report.endDate.slice(5).replace('-', ' 月 ') }} 日　{{ displayClock(now).slice(0, 5) }}</time
      >
      <NSelect
        v-if="tab === 'home'"
        v-model:value="period"
        :options="options"
        size="small"
        aria-label="日期范围"
      />
      <NDropdown
        trigger="click"
        :options="overviewThemeOptions.map((t) => ({ label: t.label, key: t.value }))"
        @select="theme.select"
      >
        <NButton quaternary circle size="small" aria-label="切换主题"><Palette :size="17" /></NButton>
      </NDropdown>
      <NButton quaternary circle size="small" aria-label="卡片设置" @click="emit('settings')"
        ><Settings2 :size="17"
      /></NButton>
      <NButton quaternary circle size="small" aria-label="全屏" @click="emit('fullscreen')"
        ><component :is="isFullscreen ? Minimize : Maximize" :size="17"
      /></NButton>
    </div>
  </header>
  <div v-if="stale || loadingRange" class="live-warning" role="status">
    {{
      loadingRange
        ? '正在切换统计范围…'
        : '部分数据更新失败，保留最近一次结果，统计时间 ' + displayTime(report.generatedAt)
    }}
  </div>
  <main v-if="tab === 'home'" class="live-home">
    <IndicatorBelt
      v-if="!loadingRange"
      :report="report"
      :boards="boards"
      :label="label"
      :preferences="preferences"
      @metric="(board, value) => emit('metric', board, value)"
      @ledger="go('ledger', undefined, true)"
      @after="go('after')"
    />
    <div v-else class="live-range-placeholder" />
    <div class="live-departments">
      <section
        v-for="{ board, rows, metrics } in sections"
        :key="board.id"
        class="overview-panel live-box"
        :data-hue="board.id === 'operations' ? 'blue' : 'violet'"
      >
        <div class="live-head">
          <h2 class="live-inline">
            <component :is="board.id === 'operations' ? LayoutGrid : Box" :size="19" />{{ board.label }}
          </h2>
          <AppButton size="small" tone="text" :title="board.status" @click="emit('groups')">
            {{ rows.length ? rows.length + ' 个分组' : '分组看板' }} <ChevronRight :size="14" />
          </AppButton>
        </div>
        <div class="live-counts">
          <button
            v-for="metric in metrics"
            :key="metric.id"
            type="button"
            :title="metric.detail"
            @click="emit('metric', board, metric)"
          >
            <small>{{ metric.label }}</small
            ><b>{{ loadingRange ? '—' : displayCount(metric.value) }}</b>
          </button>
        </div>
        <AppFadeScroll class="live-rows" :label="board.trackLabel">
          <button
            v-for="{ card, key, owners, delta } in rows"
            :key="key"
            type="button"
            class="live-group live-inline"
            :data-active="!!card.activity?.active"
            :data-focus="focusKey === key"
            :title="
              [card.label, owners, card.activity?.label, card.sourcing?.title].filter(Boolean).join(' · ')
            "
            @mouseenter="focusKey = key"
            @mouseleave="focusKey = ''"
            @focus="focusKey = key"
            @blur="focusKey = ''"
            @click="emit('card', board, card)"
          >
            <i class="live-dot" /><b>{{ card.label }}</b
            ><small>{{ owners || card.sourcing?.line || card.activity?.label || '' }}</small>
            <em v-if="delta" title="相比上次分组快照">{{ delta > 0 ? '+' : '' }}{{ delta }}</em
            ><strong>{{ displayCount(card.productCount ?? null) }}</strong>
          </button>
          <p v-if="!rows.length" class="live-note">
            {{ board.trackCards.length ? '分组已隐藏' : board.empty }}
          </p>
        </AppFadeScroll>
      </section>
      <section class="overview-panel live-box" data-hue="cyan">
        <div class="live-head">
          <h2 class="live-inline"><Headphones :size="19" />售后中心</h2>
          <AppButton size="small" tone="text" @click="go('after')"
            >售后明细 <ChevronRight :size="14"
          /></AppButton>
        </div>
        <div class="live-counts">
          <div v-for="item in orderedCards(after.metrics, preferences.afterSales).slice(0, 3)" :key="item.id">
            <small>{{ item.label }}</small
            ><b>{{ displayCount(item.value) }}</b>
          </div>
        </div>
        <p class="live-note">售后工单尚未接入</p>
      </section>
    </div>
    <section class="overview-panel live-health">
      <h2 class="live-inline"><Monitor :size="18" />中控台</h2>
      <div class="live-inline">
        <button
          v-for="[name, count] in healthStats"
          :key="name"
          type="button"
          class="live-inline"
          @click="emit('control')"
        >
          <i class="live-dot" :class="{ unconfirmed: count === '—' }" />{{ name }} {{ count }}
        </button>
      </div>
      <AppButton size="small" tone="text" @click="emit('control', undefined, !!health.summary.anomalies)">
        <span :class="{ 'live-warning': !devicesOk || health.summary.anomalies }">
          {{
            !devicesOk
              ? health.loading
                ? '读取中'
                : '状态待核实'
              : health.summary.anomalies
                ? '异常 ' + health.summary.anomalies + ' 项'
                : '设备明细'
          }} </span
        ><ChevronRight :size="15" />
      </AppButton>
    </section>
    <div class="live-bottom">
      <ShopResults
        :board="listing"
        :preference="preferences.listing"
        :all="false"
        @open="go('shops')"
        @card="(b, c) => emit('card', b, c)"
      />
      <div class="live-side">
        <section class="overview-panel live-box live-issues">
          <div class="live-head">
            <h2 class="live-inline">
              任务异常 <small v-if="problems.length" class="live-warning">{{ problems.length }} 类</small>
            </h2>
            <AppButton size="small" tone="text" @click="emit('issues')"
              >失败明细 <ChevronRight :size="14"
            /></AppButton>
          </div>
          <button
            v-for="{ board, metric, title } in problems"
            :key="board.id + metric.id"
            type="button"
            class="live-inline"
            @click="emit('metric', board, metric)"
          >
            <TriangleAlert :size="15" />{{ title }}<b>{{ displayCount(metric.value) }} 件</b
            ><ChevronRight :size="14" />
          </button>
          <p v-if="!problems.length" class="live-note">
            {{ report.library && report.listing ? '本时段暂无失败或上架待核实记录' : '等待商品库或上架回执' }}
          </p>
        </section>
        <section class="overview-panel live-box live-actors">
          <div class="live-head">
            <h2 class="live-inline"><Bot :size="19" />AI 与采集进度</h2>
            <div class="live-inline">
              <AppButton v-if="canManage" tone="text" size="small" @click="emit('manage')">管理</AppButton>
              <AppButton tone="text" size="small" @click="go('ledger')"
                >任务账本 <ChevronRight :size="14"
              /></AppButton>
            </div>
          </div>
          <AppFadeScroll label="AI 上报进度">
            <p v-if="actorsFailed" class="live-warning">AI 上报未更新</p>
            <button
              v-for="line in runningSoftware"
              :key="line.id"
              type="button"
              class="live-actor"
              :data-focus="!!line.key && focusKey === line.key"
              @mouseenter="focusKey = line.key"
              @mouseleave="focusKey = ''"
              @focus="focusKey = line.key"
              @blur="focusKey = ''"
              @click="line.match ? emit('card', line.match.board, line.match.card) : emit('groups')"
            >
              <span class="live-inline"
                ><i class="live-dot" /><b>{{ line.state.label }}</b
                ><small>{{ line.label }}</small>
                <strong>进行中 {{ displayCount(line.count) }}</strong>
              </span>
            </button>
            <button
              v-for="{ actor, key, id, match } in activity"
              :key="id"
              type="button"
              class="live-actor"
              :data-hue="match?.board.id === 'library' ? 'violet' : actor.active ? 'green' : 'blue'"
              :data-focus="!!key && focusKey === key"
              :title="
                [
                  'AI 上报',
                  actor.name,
                  actor.label,
                  actor.activity,
                  actor.reasonCode,
                  displayTime(actor.acceptedAt),
                ]
                  .filter(Boolean)
                  .join(' · ')
              "
              @mouseenter="focusKey = key"
              @mouseleave="focusKey = ''"
              @focus="focusKey = key"
              @blur="focusKey = ''"
              @click="jump(key, actor)"
            >
              <span class="live-inline"
                ><i class="live-dot" /><b>{{ actor.name }}</b
                ><small>{{ match?.card.label || actor.group || actor.activity }}</small>
                <strong v-if="actor.active && actor.progress"
                  >{{ displayCount(actor.progress.completed) }}
                  <small>/ {{ displayCount(actor.progress.total) }}</small></strong
                >
                <strong v-else>{{ actor.label }}</strong>
              </span>
              <NProgress
                v-if="actor.active && actor.progress"
                type="line"
                :percentage="(100 * actor.progress.completed) / actor.progress.total"
                :height="5"
                :show-indicator="false"
                color="var(--hue)"
                rail-color="var(--border-strong)"
              />
            </button>
            <p v-if="!activity.length && !runningSoftware.length" class="live-note">暂无 AI 上报</p>
          </AppFadeScroll>
          <button
            v-if="report.recent[0]"
            class="live-inline live-latest"
            type="button"
            @click="emit('event', report.recent[0])"
          >
            {{ displayClock(report.recent[0].acceptedAt) }}　{{ reportTitle(report.recent[0])
            }}<ChevronRight :size="14" />
          </button>
        </section>
      </div>
    </div>
  </main>
  <ShopResults
    v-else-if="tab === 'shops'"
    :board="listing"
    :preference="preferences.listing"
    all
    @open="go('shops')"
    @card="(b, c) => emit('card', b, c)"
  />
  <LedgerList
    v-else-if="tab === 'ledger'"
    :key="selected ?? String(promotions)"
    :task="selected"
    :promotions="promotions"
    :logs-enabled="report.logsEnabled"
    @logs="emit('logs', $event)"
  />
  <section v-else class="overview-panel live-box">
    <NEmpty description="售后工单数据尚未接入，暂无法统计退货、退款及超时情况。" />
  </section>
</template>
