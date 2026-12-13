import { ApiError, httpClient } from '@/shared/api'
import { z } from 'zod'
import type {
  ActorReport,
  GroupRecord,
  GroupSnapshot,
  ListingProgressSnapshot,
  OverviewPeriod,
  OverviewReport,
  ReportingEvent,
  SystemActivitySnapshot,
} from './contracts'

interface ReportPage<T> {
  items: T[]
  total: number
}
const path = '/api/v1/reporting'
const pageSize = 100
const maxActorRows = 5000

export async function getOverview(
  period: OverviewPeriod,
  signal?: AbortSignal,
): Promise<OverviewReport> {
  return (
    await httpClient.get<OverviewReport>(path + '/overview', {
      params: { period },
      signal,
    })
  ).data
}

export async function getListingProgress(signal?: AbortSignal): Promise<ListingProgressSnapshot> {
  const { data } = await httpClient.get<ListingProgressSnapshot | OverviewReport>(path + '/overview', {
    params: { view: 'listing-progress' },
    signal,
  })
  if (typeof data !== 'object' || !data || !('shops' in data) || !Array.isArray(data.shops)) {
    throw new ApiError({ message: '独立上架进度暂不可用', code: 'LISTING_PROGRESS_UNAVAILABLE' })
  }
  return data
}

const activityCount = z.object({
  working: z.number().int().min(0).max(2147483647),
  waiting: z.number().int().min(0).max(2147483647),
  unknown: z.number().int().min(0).max(2147483647),
  paused: z.number().int().min(0).max(2147483647),
})
const activityTime = z.string().datetime({ offset: true })
const systemActivityResponse = z.object({
  generatedAt: activityTime,
  items: z.array(z.object({
    source: z.enum(['operations-center', 'product-library']),
    groupId: z.string().nullable(),
    counts: z.record(z.string(), activityCount),
    observedAt: activityTime,
    idle: z.boolean(),
    workingUntil: activityTime.nullable(),
    waitingUntil: activityTime.nullable(),
  })),
})

export async function getSystemActivity(signal?: AbortSignal): Promise<SystemActivitySnapshot> {
  const result = systemActivityResponse.safeParse((await httpClient.get<unknown>(
    path + '/overview', { params: { view: 'system-activity' }, signal },
  )).data)
  if (!result.success) throw new ApiError({ message: '系统状态暂不可读', code: 'SYSTEM_ACTIVITY_INVALID' })
  return result.data
}

export async function readGroupCards(
  snapshot: GroupSnapshot,
  signal?: AbortSignal,
): Promise<GroupRecord[]> {
  const items: GroupRecord[] = []
  for (let page = 1; items.length < snapshot.groupCount; page++) {
    const { data } = await httpClient.get<ReportPage<GroupRecord>>(
      path + '/groups',
      {
        params: {
          source: snapshot.source,
          collection: snapshot.collection,
          page,
          pageSize,
        },
        signal,
      },
    )
    if (
      data.total !== snapshot.groupCount ||
      !data.items.length ||
      data.items.some((item) => item.snapshotId !== snapshot.snapshotId)
    ) {
      throw new ApiError({
        message: '分组快照正在更新',
        code: 'OVERVIEW_SNAPSHOT_CHANGED',
      })
    }
    items.push(...data.items)
  }
  return items
}

export async function readActors(signal?: AbortSignal): Promise<ActorReport[]> {
  const result = await Promise.all(
    ['actors', 'group-actors'].map(async (route) => {
      const items: ActorReport[] = []
      const identities = new Set<string>()
      let total: number | undefined
      for (let page = 1; page <= 10_000; page++) {
        const response = await httpClient.get<ReportPage<ActorReport>>(
          path + '/' + route,
          { params: { page, pageSize, sortBy: 'identity' }, signal },
        )
        const { data } = response
        if (total === undefined) total = data.total
        if (
          !Number.isSafeInteger(data.total) || data.total < 0 || data.total > maxActorRows || data.total !== total ||
          !Array.isArray(data.items) ||
          (data.total > pageSize && response.headers?.['x-reporting-sort'] !== 'identity') ||
          (!data.items.length && items.length < total)
        ) throw new ApiError({ message: 'AI 状态正在更新', code: 'OVERVIEW_ACTORS_CHANGED' })
        for (const item of data.items) {
          const actor = item.event.actor?.id
          const group = route === 'group-actors' ? item.event.group?.id : null
          if (!actor || (route === 'group-actors' && !group))
            throw new ApiError({ message: 'AI 状态暂不可读', code: 'OVERVIEW_ACTORS_INVALID' })
          const identity = JSON.stringify([item.event.source, group, actor])
          if (identities.has(identity))
            throw new ApiError({ message: 'AI 状态正在更新', code: 'OVERVIEW_ACTORS_CHANGED' })
          identities.add(identity)
          items.push(item)
        }
        if (items.length === total) return items
        if (items.length > total)
          throw new ApiError({ message: 'AI 状态正在更新', code: 'OVERVIEW_ACTORS_CHANGED' })
      }
      throw new ApiError({ message: 'AI 状态暂不可读', code: 'OVERVIEW_ACTORS_INVALID' })
    }),
  )
  return result.flat()
}

export interface DetailFilter {
  result?: string
  source?: string
  groupId?: string
  shopId?: string
  action?: string
  status?: string
  start: string
  end: string
  cursor?: string
}

interface RawEvent {
  acceptedAt: string
  event: {
    eventId: string
    source: string
    action?: string
    status: string
    subject: { id: string }
    shopId?: string
    group?: { id: string }
    detail?: Record<string, unknown>
  }
}

export async function readEventDetails(
  filter: DetailFilter,
  signal?: AbortSignal,
) {
  if (filter.source === 'listing-tool') {
    const { start, end, shopId, result, cursor } = filter
    const { data } = await httpClient.get<{ items: ReportingEvent[]; nextCursor: string | null }>(
      path + '/overview', {
        params: { view: 'listing-results', start, end, shopId, result, cursor, pageSize: 20 },
        signal,
      },
    )
    return data
  }
  const { data } = await httpClient.get<
    ReportPage<RawEvent> & { nextCursor: string | null }
  >(path + '/events', {
    params: { ...filter, eventType: 'item.result', pageSize: 20 },
    signal,
  })
  const items = data.items.map(({ acceptedAt, event }): ReportingEvent => {
    const field = (key: string) =>
      typeof event.detail?.[key] === 'string' ? event.detail[key] : null
    return {
      id: event.eventId,
      source: event.source,
      action: event.action ?? null,
      status: event.status,
      acceptedAt,
      productId: event.subject.id,
      shopId: event.shopId ?? null,
      groupId: event.group?.id ?? null,
      productLibraryId: field('productLibraryId'),
      platformShopId: field('platformShopId'),
      platformProductId: field('platformProductId'),
      reasonCode: field('reasonCode'),
    }
  })
  return { items, nextCursor: data.nextCursor }
}
