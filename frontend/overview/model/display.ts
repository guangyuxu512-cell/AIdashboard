import { useStorage } from '@vueuse/core'
import { computed } from 'vue'

import type {
  ActorReport,
  Board,
  BoardId,
  BoardMetric,
  GroupRecord,
  ListingProgress,
  ListingProgressSnapshot,
  ListingShop,
  LoadedGroupSnapshot,
  MetricTone,
  OverviewReport,
  ReportingEvent,
  TrackCard,
} from './contracts'

export const boardIds = [
  'operations',
  'library',
  'afterSales',
  'listing',
] as const
export const boardNames: Record<BoardId, string> = {
  operations: '运营中心',
  library: '商品库',
  afterSales: '售后中心',
  listing: '上架',
}
export const periodOptions = [
  { label: '今日', value: 'today' },
  { label: '近7天', value: 'week' },
  { label: '本月', value: 'month' },
] as const

const sourceNames: Record<string, string> = {
  'operations-center': '运营中心',
  'product-library': '商品库',
  'listing-tool': '上架',
}
const actions: Record<string, string> = {
  'candidate.created': '候选已入池',
  'collection.saved': '采集资料已保存',
  'sourcing.ready': '货源与定价已就绪',
  'product.transferred': '商品已转入商品库',
  'listing.published': '平台确认已上架',
  'listing.warehouse_saved': '已入仓',
  'listing.draft_saved': '已存草稿',
  'listing.publish_failed': '上架失败',
  'listing.warehouse_failed': '入仓失败',
  'listing.draft_failed': '保存草稿失败',
}
const order = ['待采集', '找货源', '待人工', '已淘汰']
const businessTimeZone = 'Asia/Shanghai'
const time = new Intl.DateTimeFormat('zh-CN', {
  timeZone: businessTimeZone,
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  hourCycle: 'h23',
})
const numbers = new Intl.NumberFormat('zh-CN')
const clock = new Intl.DateTimeFormat('zh-CN', {
  timeZone: businessTimeZone,
  hour: '2-digit',
  minute: '2-digit',
  hourCycle: 'h23',
})

const calendar = new Intl.DateTimeFormat('zh-CN', {
  timeZone: businessTimeZone,
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
})

export function overviewBusinessDay(value: number): string {
  return calendar.format(value)
}

export function displayClock(value: number | string): string {
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? '—' : clock.format(date)
}

export function displayTime(value?: string | null): string {
  if (!value) return '—'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? '—' : time.format(date)
}

export function displayCount(value: number | null): string {
  return value === null ? '—' : numbers.format(value)
}

export function displayProgress(progress: ListingProgress): string {
  return displayCount(progress.completedCount) + '/' + displayCount(progress.totalCount)
}

export function reportTitle(event: ReportingEvent): string {
  const title =
    (event.action && actions[event.action]) ||
    (event.status === 'failed' ? '处理失败' : '处理完成')
  return (sourceNames[event.source] ?? event.source) + ' · ' + title
}

function metric(
  id: string,
  label: string,
  value: number | null | undefined,
  detail: string,
  tone?: MetricTone,
): BoardMetric {
  return { id, label, value: value ?? null, detail, tone }
}

function groups(
  rows: GroupRecord[],
  source: string,
  states: ReadonlyMap<string, NonNullable<TrackCard['activity']>>,
): TrackCard[] {
  const priority = (row: GroupRecord) => {
    const index = order.indexOf(row.name ?? '')
    return index < 0 ? order.length : index
  }
  return [...rows]
    .sort((left, right) => {
      return (
        (source === 'operations-center'
          ? priority(left) - priority(right)
          : 0) ||
        right.productCount - left.productCount ||
        (left.name ?? '').localeCompare(right.name ?? '', 'zh-CN')
      )
    })
    .map((row) => ({
      id: row.id,
      label: row.name ?? '未命名分组',
      detail: '当前商品 ' + displayCount(row.productCount),
      snapshotGroup: true,
      productCount: row.productCount,
      activity: states.get(source + ':' + row.id),
    }))
}

export function activeFirst<T>(items: readonly T[], isActive: (item: T) => boolean) {
  return [...items].sort((left, right) => Number(isActive(right)) - Number(isActive(left)))
}

function listingCard(shop: ListingShop, now: number): TrackCard {
  const progress = shop.progress ?? undefined
  const expires = Date.parse(progress?.leaseUntil ?? '')
  return {
    id: shop.id,
    label: shop.name?.trim() || '店铺名称待同步',
    detail: '',
    metrics: shop,
    progress,
    activity: progress ? workActivity(progress.status, expires > now, expires <= now) : undefined,
  }
}

export function retainListingShopNames(
  current: ListingProgressSnapshot,
  previous?: ListingProgressSnapshot,
): ListingProgressSnapshot {
  if (!previous) return current
  if (Date.parse(current.generatedAt) < Date.parse(previous.generatedAt)) return previous
  const previousNames = new Map(previous.shops.map((shop) => [shop.id, shop.name]))
  return {
    ...current,
    shops: current.shops.map((shop) => ({
      ...shop,
      name: shop.name || previousNames.get(shop.id),
    })),
  }
}

function listingShops(report: OverviewReport | undefined, current?: ListingProgressSnapshot): ListingShop[] {
  const resultShops = report?.listingShops ?? []
  if (!current) return resultShops
  const latestByShop = new Map(current.shops.map((shop) => [shop.id, shop]))
  if (report && Date.parse(current.generatedAt) < Date.parse(report.generatedAt)) {
    return resultShops.map((shop) => ({ ...shop, name: shop.name || latestByShop.get(shop.id)?.name }))
  }
  const merged = resultShops.map((shop) => {
    const latest = latestByShop.get(shop.id)
    latestByShop.delete(shop.id)
    return { ...shop, name: latest?.name || shop.name, progress: latest?.progress ?? null }
  })
  for (const latest of latestByShop.values()) {
    merged.push({
      id: latest.id,
      name: latest.name,
      progress: latest.progress ?? null,
      published: 0, warehouse: 0, draft: 0, pending: 0, failed: 0,
    })
  }
  return merged
}

export function createBoards(
  report: OverviewReport | undefined,
  operationGroups: LoadedGroupSnapshot | undefined,
  libraryGroups: LoadedGroupSnapshot | undefined,
  groupStates: ReadonlyMap<string, NonNullable<TrackCard['activity']>>,
  now: number,
  listingProgress?: ListingProgressSnapshot,
): Board[] {
  const operationSnapshot =
    operationGroups?.snapshot ??
    report?.groups.find((item) => item.source === 'operations-center')
  const librarySnapshot =
    libraryGroups?.snapshot ??
    report?.groups.find((item) => item.source === 'product-library')
  return [
    {
      id: 'operations',
      label: boardNames.operations,
      subtitle: '选品、采集、找货源与转库',
      status: operationSnapshot
        ? '组快照 ' + displayTime(operationSnapshot.observedAt)
        : '待回传',
      statusTone: operationSnapshot ? 'info' : 'neutral',
      metrics: [
        metric(
          'candidates',
          '入候选池',
          report?.operations?.candidates,
          '选品结果回写',
        ),
        metric(
          'collected',
          '采集已保存',
          report?.operations?.collected,
          '资料已保存',
          'info',
        ),
        metric(
          'sourced',
          '货源就绪',
          report?.operations?.sourced,
          '货源与定价就绪',
          'success',
        ),
        metric(
          'transferred',
          '转入商品库',
          report?.operations?.transferred,
          '已确认写入',
          'info',
        ),
      ],
      trackLabel: '当前候选分组',
      trackCards: groups(operationGroups?.rows ?? [], 'operations-center', groupStates),
      empty: operationSnapshot?.groupCount
        ? '读取分组快照'
        : operationSnapshot
          ? '暂无分组'
          : '分组快照待回传',
    },
    {
      id: 'library',
      label: boardNames.library,
      subtitle: '商品处理结果与分组存量',
      status: librarySnapshot
        ? '组快照 ' + displayTime(librarySnapshot.observedAt)
        : '待回传',
      statusTone: librarySnapshot ? 'info' : 'neutral',
      metrics: [
        metric(
          'stock',
          '组内商品',
          librarySnapshot?.productCount,
          '当前分组快照',
        ),
        metric(
          'completed',
          '处理成功',
          report?.library?.completed,
          '所选时段',
          'success',
        ),
        metric(
          'failed',
          '处理失败',
          report?.library?.failed,
          '所选时段',
          'warning',
        ),
        metric(
          'groups',
          '实际分组',
          librarySnapshot?.groupCount,
          '当前分组快照',
          'info',
        ),
      ],
      trackLabel: '当前商品分组',
      trackCards: groups(libraryGroups?.rows ?? [], 'product-library', groupStates),
      empty: librarySnapshot?.groupCount
        ? '读取分组快照'
        : librarySnapshot
          ? '暂无分组'
          : '分组快照待回传',
    },
    {
      id: 'afterSales',
      label: boardNames.afterSales,
      subtitle: '店铺工单与超时状态',
      status: '待接入',
      statusTone: 'neutral',
      metrics: [
        metric('backlog', '待处理', null, '待接入'),
        metric('nearDue', '即将超时', null, '待接入'),
        metric('overdue', '已超时', null, '待接入'),
        metric('finished', '处理完成', null, '待接入'),
      ],
      trackLabel: '售后分组 / 店铺',
      trackCards: [],
      empty: '售后卡片待接入',
    },
    {
      id: 'listing',
      label: boardNames.listing,
      subtitle: '逐店结果与平台在售确认',
      status: report?.listing ? '已收到回传' : '待回传',
      statusTone: report?.listing ? 'success' : 'neutral',
      metrics: [
        metric(
          'published',
          '平台已上架',
          report?.listing?.published,
          '确认在售',
          'success',
        ),
        metric(
          'warehouse',
          '已入仓',
          report?.listing?.warehouse,
          '仓库回执',
          'info',
        ),
        metric(
          'pending',
          '待确认',
          report?.listing?.pending,
          '等待平台证据',
          'warning',
        ),
        metric(
          'failed',
          '失败',
          report?.listing?.failed,
          '明确失败结果',
          'error',
        ),
        metric('draft', '已存草稿', report?.listing?.draft, '草稿回执'),
      ],
      trackLabel: '店铺上架结果',
      trackCards: listingShops(report, listingProgress).map((shop) => listingCard(shop, now)),
      empty: report?.listing ? '本期暂无逐店结果' : '店铺结果待回传',
    },
  ]
}

const roleLabels = ['选品 AI', '找货源 AI', '商品完善 AI', '上架 AI']
const roleStates: Record<string, { label: string; tone: MetricTone }> = {
  working: { label: '处理中', tone: 'info' },
  waiting: { label: '等待', tone: 'neutral' },
  completed: { label: '已完成', tone: 'success' },
  failed: { label: '失败', tone: 'error' },
  paused: { label: '暂停', tone: 'warning' },
  offline: { label: '离线', tone: 'warning' },
  idle: { label: '空闲', tone: 'neutral' },
  unknown: { label: '待确认', tone: 'neutral' },
}

function workActivity(status: string, live: boolean, expired = false) {
  const key = expired || (status === 'working' && !live) ? 'unknown' : status
  return {
    ...(roleStates[key] ?? roleStates.unknown),
    active: live && status === 'working',
    live,
  }
}

function reportedActivity(item: ActorReport, now: number) {
  const { status, detail } = item.event
  const expired =
    item.leaseState === 'expired' ||
    (detail.leaseUntil !== undefined && Date.parse(detail.leaseUntil) <= now)
  return workActivity(status, item.leaseState === 'active' && !expired, expired)
}

export function createGroupStates(reports: ActorReport[], now: number) {
  const actorReports = new Map<
    string,
    {
      groupKey: string
      acceptedAt: number
      groupReport: boolean
      item: ActorReport
    }
  >()
  for (const item of reports) {
    const { source, group, actor, eventType } = item.event
    if (!group?.id || !actor) continue
    const groupKey = source + ':' + group.id
    const actorKey = JSON.stringify([groupKey, actor.id])
    const acceptedAt = Date.parse(item.acceptedAt)
    const groupReport = eventType === 'group.status'
    const previous = actorReports.get(actorKey)
    // An actor's general status can mention a group after its group work ends.
    if (
      !previous ||
      (groupReport && !previous.groupReport) ||
      (groupReport === previous.groupReport && acceptedAt > previous.acceptedAt)
    ) {
      actorReports.set(actorKey, { groupKey, acceptedAt, groupReport, item })
    }
  }

  const states = new Map<
    string,
    { acceptedAt: number; activity: ReturnType<typeof reportedActivity> }
  >()
  for (const { groupKey, acceptedAt, item } of actorReports.values()) {
    const activity = reportedActivity(item, now)
    const previous = states.get(groupKey)
    if (
      !previous ||
      (activity.active && !previous.activity.active) ||
      (activity.active === previous.activity.active &&
        acceptedAt > previous.acceptedAt)
    ) {
      states.set(groupKey, { acceptedAt, activity })
    }
  }
  return new Map([...states].map(([key, { activity }]) => [key, activity]))
}

export interface ActorCard {
  id: string
  actorId?: string
  managedRoleId?: string
  name: string
  source?: string
  group?: string | null
  label: string
  tone: MetricTone
  active: boolean
  acceptedAt?: string
  progress?: { completed: number; total: number }
}

export function createActorCards(
  reports: ActorReport[],
  unavailable = false,
  now = Date.now(),
): ActorCard[] {
  const selected = new Map<string, ActorReport>()
  const groupNames = new Map<string, string>()
  const sorted = [...reports].sort(
    (a, b) => Date.parse(b.acceptedAt) - Date.parse(a.acceptedAt),
  )
  for (const item of sorted) {
    if (!item.event.actor) continue
    const id = item.event.source + ':' + item.event.actor.id
    if (!selected.has(id)) selected.set(id, item)
    if (
      !groupNames.has(id) &&
      item.event.group?.name &&
      item.leaseState === 'active'
    ) {
      groupNames.set(id, item.event.group.name)
    }
  }
  if (!selected.size) {
    return roleLabels.map((name, i) => ({
      id: 'expected:' + i,
      name,
      label: unavailable ? '状态暂不可读' : '待上报',
      tone: 'neutral',
      active: false,
    }))
  }
  return [...selected].map(([id, item]) => {
    const { detail, actor, source } = item.event
    const { live, ...state } = reportedActivity(item, now)
    const completed = detail.completedCount,
      total = detail.totalCount
    const verifiedProgress =
      live &&
      typeof completed === 'number' &&
      typeof total === 'number' &&
      Number.isSafeInteger(completed) &&
      Number.isSafeInteger(total) &&
      total > 0 &&
      completed >= 0 &&
      completed <= total
    return {
      id,
      name: actor?.name ?? actor?.id ?? id,
      actorId: actor?.id,
      source,
      group: groupNames.get(id),
      ...state,
      acceptedAt: item.acceptedAt,
      progress: verifiedProgress ? { completed, total } : undefined,
    }
  })
}

export type PreferenceArea = BoardId | 'actors'
export interface DisplayPreference {
  order: string[]
  hidden: string[]
  trackHidden: string[]
  pinned: string[]
}

const emptyPreference = (): DisplayPreference => ({
  order: [],
  hidden: [],
  trackHidden: [],
  pinned: [],
})
const defaultPreferences = () =>
  Object.fromEntries(
    [...boardIds, 'actors'].map((id) => [
      id,
      { ...emptyPreference(), hidden: id === 'listing' ? ['draft'] : [] },
    ]),
  ) as Record<PreferenceArea, DisplayPreference>

export function orderedCards<T extends { id: string }>(
  items: T[],
  pref: DisplayPreference,
  includeHidden = false,
): T[] {
  const ranks = new Map(pref.order.map((id, i) => [id, i]))
  return items
    .filter((card) => includeHidden || !pref.hidden.includes(card.id))
    .sort(
      (a, b) =>
        (ranks.get(a.id) ?? ranks.size) - (ranks.get(b.id) ?? ranks.size),
    )
}

function stringArray(value: unknown): string[] {
  return Array.isArray(value)
    ? [...new Set(value.filter((id): id is string => typeof id === 'string'))]
    : []
}

export function useOverviewPreferences(userId: string) {
  const stored = useStorage<Record<PreferenceArea, DisplayPreference>>(
    'mirgeagent.cards.v1.' + userId,
    defaultPreferences(),
  )
  const preferences = computed(() => {
    const values = defaultPreferences()
    for (const id of [...boardIds, 'actors'] as const) {
      const raw = stored.value?.[id]
      if (!raw) continue
      values[id] = {
        order: stringArray(raw.order),
        hidden: stringArray(raw.hidden),
        trackHidden: stringArray(raw.trackHidden),
        pinned: stringArray(raw.pinned),
      }
    }
    return values
  })
  function update(area: PreferenceArea, value: DisplayPreference) {
    stored.value = { ...preferences.value, [area]: value }
  }
  return { preferences, update }
}
