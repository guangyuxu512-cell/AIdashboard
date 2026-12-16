import type { SourcingProgressDto, SourcingStepDto } from '@/entities/device/api/contracts'
import type { TrackCard } from './contracts'

const waiting = {
  quota: '等额度',
  cooldown: '等间隔',
  queued: '排队中',
  account: '等账号',
  unconfirmed: '待确认',
} as const

export function withSourcingProgress(
  card: TrackCard,
  snapshot: SourcingProgressDto | undefined,
  now: number,
): TrackCard {
  const time = now / 1000
  if (!snapshot || time < snapshot.observedAt || time - snapshot.observedAt >= 90) return card
  const group = snapshot.groups?.[card.id]
  if (!group) return card

  const stages: { label: string; short: string; value: SourcingStepDto }[] = []
  const guest = (label: string, short: string, value?: SourcingStepDto) => {
    if (snapshot.guestState === 'running' && value?.until && value.until > time)
      stages.push({ label, short, value })
  }
  guest('游客图搜', '图搜', group.guestSearch)
  guest('游客详情', '详情', group.guestDetail)
  const guestActive = stages.some(({ value }) => value.done < value.total)
  const login = group.loginDetail
  if (login) stages.push({ label: '登录补价', short: '补价', value: login })
  if (!stages.length) return card
  const active = guestActive || !!(login?.running && login.until && login.until > time)
  const reason = login?.reason && (!login.waitUntil || login.waitUntil > time)
    ? waiting[login.reason] : undefined
  const failed = stages.reduce((n, stage) => n + stage.value.failed, 0)
  const counts = (v: SourcingStepDto) => v.done + '/' + v.total
  const title = stages.map(({ label, value }) =>
    label + ' ' + counts(value) + (value.failed ? '（失败 ' + value.failed + '）' : ''),
  )
  if (reason) title.push(reason)
  if (login) title.push('补价按今日已处理和当前未完成任务统计')
  const line = stages.map(({ label, short, value }) =>
    (stages.length > 1 ? short : label) + ' ' + counts(value),
  ).join(' · ')
  let activity = card.activity
  if (!activity?.active) {
    if (active) activity = { label: guestActive && reason ? '补价' + reason : '找货源中', active: true, tone: 'info' }
    else if (reason || (login && login.done < login.total))
      activity = { label: reason ?? '待确认', active: false, tone: 'warning' }
    else if (failed) activity = { label: '失败 ' + failed, active: false, tone: 'warning' }
  }
  return { ...card, activity, sourcing: { line, title: title.join(' · ') } }
}
