import { ApiError, httpClient } from '@/shared/api'
import type {
  ActorReport,
  GroupRecord,
  GroupSnapshot,
  ListingProgressSnapshot,
  OverviewPeriod,
  OverviewReport,
  ReportingEvent,
} from './contracts'

interface ReportPage<T> {
  items: T[]
  total: number
}
const path = '/api/v1/reporting'
const pageSize = 100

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
      const { data } = await httpClient.get<ReportPage<ActorReport>>(
        path + '/' + route,
        {
          params: { pageSize },
          signal,
        },
      )
      return data.items
    }),
  )
  return result.flat()
}

export interface DetailFilter {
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
