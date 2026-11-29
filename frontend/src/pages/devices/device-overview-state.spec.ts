import { describe, expect, it } from 'vitest'
import type { OverviewRow } from './device-overview-tree'
import { overviewStatus, sourcingSession } from './device-overview-state'

describe('device overview status', () => {
  it('distinguishes a network problem from an offline guard and never reports cached software as running', () => {
    const row = { kind:'software', name:'app', key:'app', item:{ state:'network_error' }, guard:{ connection_status:'online' } } as OverviewRow
    expect(overviewStatus(row)).toEqual({ label:'连接异常', tone:'warning' })
    row.guard = { ...row.guard!, connection_status:'offline' }
    expect(overviewStatus(row)).toEqual({ label:'未确认', tone:'neutral' })
  })
  it('treats old verification as needing recheck without claiming it expired', () => {
    const row = { kind:'sourcing', name:'account', key:'account', account:{ sessionStatus:'valid', sessionCheckedAt:1000 } } as OverviewRow
    expect(sourcingSession(row, 1100_000)?.label).toBe('有效')
    expect(sourcingSession(row, 3000_000)?.label).toBe('待复验')
  })
})
