import type { TaskLedgerDto } from '@/entities/device/api/contracts'

export type OverviewPeriod = 'today' | 'week' | 'month'
export type BoardId = 'operations' | 'library' | 'afterSales' | 'listing'
export type MetricTone = 'neutral' | 'info' | 'success' | 'warning' | 'error'

export interface ListingCounts {
  published: number
  warehouse: number
  draft: number
  pending: number
  failed: number
}

export interface ListingProgress {
  status: 'working' | 'waiting' | 'paused' | 'unknown'
  completedCount: number
  totalCount: number
  taskCount: number
  leaseUntil: string | null
}

export interface ListingShopProgress {
  id: string
  name?: string | null
  progress?: ListingProgress | null
}

export type ListingShop = ListingShopProgress & ListingCounts

export interface ListingProgressSnapshot {
  generatedAt: string
  shops: ListingShopProgress[]
}

export interface SystemActivityCount {
  working: number
  waiting: number
  unknown: number
  paused: number
}

export interface SystemActivityItem {
  source: 'operations-center' | 'product-library'
  groupId: string | null
  counts: Record<string, SystemActivityCount>
  observedAt: string
  idle: boolean
  workingUntil: string | null
  waitingUntil: string | null
}

export interface SystemActivitySnapshot {
  generatedAt: string
  items: SystemActivityItem[]
}

export interface GroupSnapshot {
  source: string
  collection: string
  snapshotId: string
  observedAt: string
  completedAt: string
  groupCount: number
  productCount: number
}

export interface ReportingEvent {
  id: string
  source: string
  action: string | null
  status: string
  acceptedAt: string
  productId: string
  shopId: string | null
  groupId: string | null
  productLibraryId: string | null
  platformProductId: string | null
  platformShopId: string | null
  reasonCode: string | null
}

export interface OverviewReport {
  logsEnabled?: boolean
  buckets?: Record<string, number[]>
  verifiedPromotions?: number | null
  startDate: string
  endDate: string
  generatedAt: string
  operations: Record<string, number> | null
  library: Record<string, number> | null
  listing: ListingCounts | null
  listingShops: ListingShop[]
  groups: GroupSnapshot[]
  recent: ReportingEvent[]
}

export interface GroupRecord {
  id: string
  name: string | null
  productCount: number
  snapshotId: string
}

export interface LoadedGroupSnapshot {
  snapshot: GroupSnapshot
  rows: GroupRecord[]
}

export interface ActorReport {
  acceptedAt: string
  leaseState: 'active' | 'expired' | 'unknown' | 'not_applicable'
  event: {
    eventType?: 'actor.status' | 'group.status'
    source: string
    occurredAt?: string
    actor: { id: string; name: string | null } | null
    group: { id: string | null; name: string | null } | null
    status: string
    detail: {
      ledgerTaskId?: unknown
      completedCount?: unknown
      totalCount?: unknown
      reasonCode?: unknown
      leaseUntil?: string
      activity?: unknown
      progressAt?: unknown
    }
  }
}

export interface BoardMetric {
  id: string
  label: string
  value: number | null
  detail: string
  tone?: MetricTone
}

export interface TrackCard {
  id: string
  label: string
  detail: string
  snapshotGroup?: boolean
  sourcing?: { line: string; title: string }
  ledger?: TaskLedgerDto
  productCount?: number
  metrics?: ListingCounts
  progress?: ListingProgress
  activity?: { label: string; tone: MetricTone; active: boolean }
}

export interface Board {
  id: BoardId
  label: string
  subtitle: string
  status: string
  statusTone: MetricTone
  metrics: BoardMetric[]
  trackLabel: string
  trackCards: TrackCard[]
  empty: string
}
