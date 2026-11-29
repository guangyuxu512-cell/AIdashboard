import type { WatchdogItemDto } from '@/entities/device'
import type { OverviewRow } from './device-overview-tree'

const states: Record<WatchdogItemDto['state'], { label: string; tone: 'success' | 'warning' | 'error' | 'neutral' }> = {
  running:{ label:'运行中', tone:'success' }, busy:{ label:'工作中', tone:'success' },
  offline:{ label:'未运行', tone:'error' }, network_error:{ label:'连接异常', tone:'warning' },
  starting:{ label:'恢复中', tone:'warning' }, disabled:{ label:'未启用', tone:'neutral' },
  uncertain:{ label:'待核查', tone:'warning' }, error:{ label:'异常', tone:'error' },
  paused:{ label:'已暂停', tone:'neutral' }, unconfigured:{ label:'未配置', tone:'neutral' },
}

export function overviewStatus(row: OverviewRow) {
  if (row.kind === 'device' || row.kind === 'guard') {
    const state = row.guard?.connection_status
    return { label: state === 'online' ? '守护在线' : state === 'offline' ? '守护未连接' : '守护未接入', tone: state === 'online' ? 'success' as const : 'neutral' as const }
  }
  if (row.kind === 'software') return row.guard?.connection_status === 'online' && row.item ? states[row.item.state] : { label:'未确认', tone:'neutral' as const }
  if (row.kind === 'unlinked') return { label:row.ambiguous ? '身份冲突' : '待关联', tone:'warning' as const }
  if (row.kind === 'sourcing' && row.agent) return !row.agent.online ? { label:'程序离线', tone:'neutral' as const }
    : !row.account ? { label:'程序在线', tone:'success' as const }
      : { label:row.account.workStatus === 'working' ? '工作中' : '空闲', tone:'success' as const }
  return null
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
