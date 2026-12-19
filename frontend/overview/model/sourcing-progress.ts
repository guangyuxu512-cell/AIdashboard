import type { SourcingProgressDto, SourcingStepDto } from '@/entities/device/api/contracts'
import type { TrackCard } from './contracts'

const stepsAndReasons: Record<string, string> = {
  intake: '等待开始', search: '游客图搜', guest_detail: '游客详情', judgment: '等货源判断', price: '登录补价',
  manual: '待人工', moved: '已移出', no_decision: '移出时无明确结论', expired: '登录已失效',
  verify: '账号需验证', account: '暂无可用账号', collection_failed: '采集未成功',
  duplicate: '同一货源存在重复任务', changed: '采集版本变化',
  stalled: '执行中超过 30 分钟无新进展', unconfirmed: '进度中断，结果未确认',
}

export function ledgerBreakdown(values: Record<string, number>): string {
  return Object.entries(values)
    .filter(([, count]) => count > 0)
    .map(([code, count]) => (stepsAndReasons[code] ?? '待核查') + ' ' + count.toLocaleString('zh-CN'))
    .join(' · ')
}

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
  if (group.ledger) {
    const ledger = group.ledger
    const fresh = ledger.available && time >= ledger.checkedAt && time - ledger.checkedAt < 45
    card = {
      ...card,
      ledger: fresh ? ledger : { window: ledger.window, available: false },
    }
  }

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
