import type { WatchdogItemDto } from '@/entities/device'
import type { OverviewRow } from './device-overview-tree'

const states: Record<WatchdogItemDto['state'], { label: string; tone: 'success' | 'warning' | 'error' | 'neutral' }> = {
  running:{ label:'运行中', tone:'success' }, busy:{ label:'工作中', tone:'success' },
  offline:{ label:'未运行', tone:'error' }, network_error:{ label:'连接异常', tone:'warning' },
  starting:{ label:'恢复中', tone:'warning' }, disabled:{ label:'未启用', tone:'neutral' },
  uncertain:{ label:'待核查', tone:'warning' }, error:{ label:'异常', tone:'error' },
  paused:{ label:'已暂停', tone:'neutral' }, unconfigured:{ label:'未配置', tone:'neutral' },
  valid:{ label:'有效', tone:'success' }, expired:{ label:'已失效', tone:'error' },
  needs_verification:{ label:'需验证', tone:'warning' }, unknown:{ label:'未确认', tone:'neutral' },
}

const uncertainProcesses: Record<NonNullable<WatchdogItemDto['process_state']>, { label: string; tone: 'success' | 'warning' | 'error' }> = {
  running: { label:'运行中', tone:'success' }, busy: { label:'工作中', tone:'success' },
  offline: { label:'未运行', tone:'error' }, diagnostic: { label:'诊断运行', tone:'warning' },
  starting: { label:'恢复中', tone:'warning' }, error: { label:'启动失败', tone:'error' },
}

export function overviewStatus(row: OverviewRow, now = Date.now()) {
  const seen = row.guard?.last_seen_at ? Date.parse(row.guard.last_seen_at) : NaN
  const guardUnknown = !row.guard || row.guardUncertain || (row.guard.connection_status === 'online' &&
    (!Number.isFinite(seen) || now - seen > 90_000 || now - seen < -300_000))
  if (row.kind === 'device' || row.kind === 'guard') {
    if (guardUnknown) return { label:'守护待确认', tone:'neutral' as const }
    const state = row.guard?.connection_status
    return { label: state === 'online' ? '守护在线' : state === 'offline' ? '守护未连接' : '守护未接入', tone: state === 'online' ? 'success' as const : 'neutral' as const }
  }
  if (row.kind === 'software') return !guardUnknown && row.guard?.connection_status === 'online' && row.item ? states[row.item.state] : { label:'未确认', tone:'neutral' as const }
  if (row.kind === 'listing_window') {
    const observed = row.item?.observed_at ? Date.parse(row.item.observed_at) : NaN
    if (guardUnknown || row.guard?.connection_status !== 'online' || !row.item ||
        !Number.isFinite(observed) || now - observed > 300_000 || now - observed < -30_000) {
      return { label:'未确认', tone:'neutral' as const }
    }
    return states[row.item.state]
  }
  if (row.kind === 'unlinked') return { label:row.ambiguous ? '身份冲突' : '待关联', tone:'warning' as const }
  if (row.kind === 'sourcing' && row.agent) return row.sourcingUncertain || (row.agent.online &&
    (now / 1000 - row.agent.lastSeenAt > 90 || now / 1000 - row.agent.lastSeenAt < -300))
    ? { label:'程序待确认', tone:'neutral' as const }
    : !row.agent.online ? { label:'程序离线', tone:'neutral' as const }
    : !row.account ? { label:'程序在线', tone:'success' as const }
      : { label:row.account.workStatus === 'working' ? '工作中' : '空闲', tone:'success' as const }
  return null
}

export function overviewStatuses(row: OverviewRow, now = Date.now()) {
  const status = overviewStatus(row, now)
  if (!status) return []
  if (row.kind === 'software' && row.item?.state === 'uncertain' && status.label === '未确认') {
    return [status, { label:'上次待核查', tone:'warning' as const }]
  }
  if (row.kind === 'software' && status === states.uncertain && row.item?.process_state) {
    const process = uncertainProcesses[row.item.process_state]
    const isWorking = row.item.process_state === 'running' || row.item.process_state === 'busy'
    if (process) return [process, { label:isWorking ? '结果待核查' : '任务待核查', tone:'warning' as const }]
  }
  return [status]
}

export function sourcingSession(row: OverviewRow, now = Date.now()) {
  const account = row.account
  if (!account) return null
  if (account.sessionStatus === 'valid') return account.sessionCheckedAt && now / 1000 - account.sessionCheckedAt <= 1800
    ? { label:'有效', tone:'success' as const } : { label:'待复验', tone:'warning' as const }
  if (account.sessionStatus === 'expired') return { label:'已失效', tone:'error' as const }
  if (account.sessionStatus === 'needs_verification') return { label:'需验证', tone:'warning' as const }
  return { label:'未确认', tone:'neutral' as const }
}
