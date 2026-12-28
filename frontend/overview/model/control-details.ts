import type { DeviceStatusMeta } from '@/entities/device/model/status-meta'
import { workerShopSessionStatusMeta } from '@/entities/device/model/status-meta'
import {
  overviewStatus,
  overviewStatuses,
  sourcingSession,
} from '@/entities/device/model/device-overview-state'
import type { OverviewRow } from '@/entities/device/model/device-overview-tree'

export interface HealthLine {
  key: string
  name: string
  meta?: string
  statuses: DeviceStatusMeta[]
  time?: string | null
  abnormal: boolean
}

export interface HealthPanel {
  key: string
  name: string
  deviceId?: string
  state: DeviceStatusMeta
  time?: string | null
  software: HealthLine[]
  accounts: HealthLine[]
  abnormal: boolean
}

function present(row: OverviewRow, now: number): HealthLine {
  const runtime = overviewStatus(row, now)
  const runtimeStatuses = overviewStatuses(row, now)
  if (row.kind === 'listing_window') {
    return {
      key: row.key,
      name: row.name,
      meta: '聚水潭',
      statuses: runtime ? [{ ...runtime, label: '会话 ' + runtime.label }] : [],
      time: row.item?.observed_at,
      abnormal: runtime?.tone !== 'success',
    }
  }
  if (row.shop) {
    const session = workerShopSessionStatusMeta(
      row.shop.session_status,
      row.shop.status_observed_at,
    )
    const compass = workerShopSessionStatusMeta(
      row.shop.compass_session_status ?? 'unknown',
      row.shop.compass_status_observed_at,
      row.shop.compass_session_verified,
    )
    return {
      key: row.key,
      name: row.name,
      meta: '抖店',
      statuses: [
        { ...session, label: '会话 ' + session.label },
        { ...compass, label: '罗盘 ' + compass.label },
      ],
      time: [row.shop.status_observed_at, row.shop.compass_status_observed_at]
        .filter((timestamp): timestamp is string => !!timestamp)
        .sort()
        .at(-1),
      abnormal: session.tone !== 'success' || compass.tone !== 'success',
    }
  }
  if (row.agent) {
    const session = sourcingSession(row, now)
    return {
      key: row.key,
      name: row.name,
      meta: '1688',
      statuses: [
        session ? { ...session, label: '会话 ' + session.label } : null,
        runtime,
      ].filter((status) => status !== null),
      time: row.account?.sessionCheckedAt
        ? new Date(row.account.sessionCheckedAt * 1000).toISOString()
        : null,
      abnormal: runtime?.tone !== 'success' || session?.tone !== 'success',
    }
  }
  return {
    key: row.key,
    name: row.name,
    meta: row.kind === 'guard' ? (row.guard?.version ?? undefined) : undefined,
    statuses: runtimeStatuses,
    time: row.guard?.last_seen_at,
    abnormal:
      runtimeStatuses.length === 0 || runtimeStatuses.some((status) => status.tone !== 'success' &&
        !['未启用', '未配置', '已暂停'].includes(status.label)),
  }
}

export function presentHealth(rows: OverviewRow[], now: number): HealthPanel[] {
  return rows.map((row) => {
    const entries = row.children?.flatMap((group) => group.children ?? []) ?? []
    const software = entries
      .filter((entry) => entry.kind === 'software' || entry.kind === 'guard')
      .map((entry) => present(entry, now))
    const accounts = entries
      .filter((entry) => entry.kind === 'shop' || entry.kind === 'sourcing' || entry.kind === 'listing_window')
      .map((entry) => present(entry, now))
    const state = overviewStatus(row, now) ?? {
      label: '未确认',
      tone: 'neutral',
    }
    return {
      key: row.key,
      name: row.name,
      deviceId: row.device?.device_id,
      state,
      time: row.guard?.last_seen_at,
      software,
      accounts,
      abnormal: state.tone !== 'success',
    }
  })
}

export function filterHealth(
  rows: HealthPanel[],
  onlyAbnormal: boolean,
): HealthPanel[] {
  if (!onlyAbnormal) return rows
  return rows
    .filter(
      (row) =>
        row.abnormal ||
        [...row.software, ...row.accounts].some((line) => line.abnormal),
    )
    .map((row) => ({
      ...row,
      software: row.software.filter((line) => line.abnormal),
      accounts: row.accounts.filter((line) => line.abnormal),
    }))
}

export function summarizeHealth(all: HealthPanel[]) {
  const devices = all.filter((row) => row.deviceId)
  const software = all.flatMap((row) => row.software)
  const accounts = all.flatMap((row) => row.accounts)
  const count = (rows: typeof software) =>
    rows.filter(
      (item) =>
        item.statuses.length &&
        item.statuses.every((status) => status.tone === 'success'),
    ).length +
    ' / ' +
    rows.length
  return {
    online:
      devices.filter((row) => !row.abnormal).length + ' / ' + devices.length,
    software: count(software),
    accounts: count(accounts),
    anomalies: all.reduce(
      (n, row) =>
        n +
        Number(row.abnormal) +
        [...row.software, ...row.accounts].filter((line) => line.abnormal)
          .length,
      0,
    ),
  }
}
