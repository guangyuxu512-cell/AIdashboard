import { describe, expect, it } from 'vitest'
import type { OverviewRow } from './device-overview-tree'
import { overviewStatus, overviewStatuses, sourcingSession } from './device-overview-state'

describe('device overview status', () => {
  it('distinguishes a network problem from an offline guard and never reports cached software as running', () => {
    const row = { kind:'software', name:'app', key:'app', item:{ state:'network_error' },
      guard:{ connection_status:'online', last_seen_at:new Date(90_000).toISOString() } } as OverviewRow
    expect(overviewStatus(row, 100_000)).toEqual({ label:'连接异常', tone:'warning' })
    expect(overviewStatus({ ...row, guardUncertain:true }, 100_000)?.label).toBe('未确认')
    expect(overviewStatus(row, 200_001)?.label).toBe('未确认')
    row.guard = { ...row.guard!, connection_status:'offline' }
    expect(overviewStatus(row, 100_000)).toEqual({ label:'未确认', tone:'neutral' })
  })
  it('does not call an unloaded or failed guard unconfigured', () => {
    const row = { kind:'device', name:'pc', key:'pc' } as OverviewRow
    expect(overviewStatus(row)?.label).toBe('守护待确认')
    row.guard = { connection_status:'not_configured' } as OverviewRow['guard']
    expect(overviewStatus(row)?.label).toBe('守护未接入')
    expect(overviewStatus({ ...row, guardUncertain:true })?.label).toBe('守护待确认')
  })
  it('does not present stale sourcing activity as current after a reporting failure', () => {
    const row = { kind:'sourcing', name:'account', key:'account', agent:{ online:true, lastSeenAt:100 },
      account:{ workStatus:'working' } } as OverviewRow
    expect(overviewStatus(row, 110_000)?.label).toBe('工作中')
    expect(overviewStatus(row, 191_000)?.label).toBe('程序待确认')
    expect(overviewStatus({ ...row, sourcingUncertain:true }, 110_000)?.label).toBe('程序待确认')
  })
  it('treats old verification as needing recheck without claiming it expired', () => {
    const row = { kind:'sourcing', name:'account', key:'account', account:{ sessionStatus:'valid', sessionCheckedAt:1000 } } as OverviewRow
    expect(sourcingSession(row, 1100_000)?.label).toBe('有效')
    expect(sourcingSession(row, 3000_000)?.label).toBe('待复验')
  })

  it('does not present a stale or disconnected listing session as a live result', () => {
    const now = Date.parse('2026-12-06T03:20:00Z')
    const row = { kind:'listing_window', name:'窗口', key:'window',
      guard:{ connection_status:'online', last_seen_at:new Date(now).toISOString() },
      item:{ state:'valid', observed_at:new Date(now).toISOString() } } as OverviewRow
    expect(overviewStatus(row, now)?.label).toBe('有效')
    expect(overviewStatus({ ...row, guardUncertain:true }, now)?.label).toBe('未确认')
    expect(overviewStatus({ ...row, guard:{ ...row.guard!, connection_status:'offline' } }, now)?.label).toBe('未确认')
    expect(overviewStatus({ ...row, guard:{ ...row.guard!, last_seen_at:new Date(now + 300_001).toISOString() } }, now + 300_001)?.label).toBe('未确认')
    expect(overviewStatus({ ...row, item:{ ...row.item!, state:'needs_verification' } }, now)?.label).toBe('需验证')
    expect(overviewStatus({ ...row, item:{ ...row.item!, state:'unknown', observed_at:null } }, now)?.label).toBe('未确认')
  })

  it('shows a listing process and its unresolved result together without trusting stale or old reports', () => {
    const row = { kind:'software', name:'上架', key:'listing', item:{ state:'uncertain', process_state:'busy' },
      guard:{ connection_status:'online', last_seen_at:new Date(90_000).toISOString() } } as OverviewRow
    expect(overviewStatuses(row, 100_000)).toEqual([{ label:'工作中', tone:'success' }, { label:'结果待核查', tone:'warning' }])
    expect(overviewStatuses({ ...row, item:{ ...row.item!, process_state:'running' } }, 100_000)[0]?.label).toBe('运行中')
    expect(overviewStatuses({ ...row, item:{ ...row.item!, process_state:'offline' } }, 100_000)[0]?.label).toBe('未运行')
    expect(overviewStatuses({ ...row, item:{ ...row.item!, process_state:'diagnostic' } }, 100_000)[0]?.label).toBe('诊断运行')
    expect(overviewStatuses({ ...row, item:{ ...row.item!, process_state:'starting' } }, 100_000)[0]?.label).toBe('恢复中')
    expect(overviewStatuses({ ...row, item:{ ...row.item!, process_state:null } }, 100_000)).toEqual([{ label:'待核查', tone:'warning' }])
    const stale = [{ label:'未确认', tone:'neutral' }, { label:'上次待核查', tone:'warning' }]
    expect(overviewStatuses(row, 200_001)).toEqual(stale)
    expect(overviewStatuses({ ...row, guardUncertain:true }, 100_000)).toEqual(stale)
  })
})
