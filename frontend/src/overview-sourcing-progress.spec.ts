import { describe, expect, it } from 'vitest'
import type { SourcingProgressDto } from '@/entities/device/api/contracts'
import { ledgerBreakdown, withSourcingProgress } from '../overview/model/sourcing-progress'

const now = 1800000000
const card = { id:'group', label:'找货源', detail:'当前商品 9', productCount:9 }
const login = { total:40, done:20, failed:1, running:0, reason:'quota' as const, until:null, waitUntil:now+25 }
const guest = { total:100, done:60, failed:0, until:now+45 }

function snapshot(group: SourcingProgressDto['groups'][string]): SourcingProgressDto {
  return { observedAt:now, guestState:'running', groups:{group} }
}

describe('source stages on existing cards', () => {
  it('keeps the ledger scoped, expires it independently and never manufactures activity', () => {
    const ledger = { window: 13, available: true as const, checkedAt: now, lastProgressAt: null,
      pending: 3, running: 2, completed: 3, review: 1, retry: 1, baseline: 9, enteredToday: 1,
      retried: 1, rejected: 1, reasons: { expired: 1, collection_failed: 1 }, steps: { judgment: 2 } }
    const snap = snapshot({ ledger })
    expect(withSourcingProgress(card, snap, now*1000)).toEqual({ ...card, ledger })
    expect(withSourcingProgress(card, snap, (now+45)*1000).ledger?.available).toBe(false)
    expect(withSourcingProgress(card, snap, (now+90)*1000)).toBe(card)
    expect(withSourcingProgress({ ...card, id: 'other' }, snap, now*1000).ledger).toBeUndefined()
    expect(ledgerBreakdown(ledger.reasons)).toBe('登录已失效 1 · 采集未成功 1')
    expect(ledgerBreakdown({ arbitrary: 3 })).toBe('待核查 3')
    const active = withSourcingProgress(card, snapshot({ ledger, guestSearch: guest }), now*1000)
    expect(active.activity?.active).toBe(true)
    expect(active.ledger).toEqual(ledger)
  })
  it('shows independent denominators and preserves product count and current AI work', () => {
    const snap = snapshot({ guestSearch:guest, loginDetail:login })
    const result = withSourcingProgress(card, snap, now*1000)
    expect(result.activity?.active).toBe(true)
    expect(result.productCount).toBe(9)
    expect(result.sourcing?.line).toBe('图搜 60/100 · 补价 20/40')
    expect(result.sourcing?.title).toContain('游客图搜 60/100')
    expect(result.sourcing?.title).toContain('登录补价 20/40（失败 1）')
    const ai = { label:'AI 处理中', tone:'info' as const, active:true }
    expect(withSourcingProgress({ ...card, activity:ai }, snap, now*1000).activity).toBe(ai)
  })

  it('cannot apply another group or an old or stale snapshot', () => {
    const snap = snapshot({ guestSearch:guest })
    expect(withSourcingProgress(card, undefined, now*1000)).toBe(card)
    expect(withSourcingProgress(card, snap, (now+45)*1000)).toBe(card)
    expect(withSourcingProgress({ ...card, id:'other' }, snap, now*1000).sourcing).toBeUndefined()
    expect(withSourcingProgress(card, snapshot({ loginDetail:login }), (now+90)*1000)).toBe(card)
  })

  it('never interprets the guest detail lane as logged-in work and expires wait and running states', () => {
    expect(withSourcingProgress(card, snapshot({guestDetail: guest}), now*1000).sourcing?.line).toBe('游客详情 60/100')
    const snap = snapshot({ loginDetail:login })
    expect(withSourcingProgress(card, snap, now*1000).activity).toMatchObject({ label:'等额度', active:false })
    expect(withSourcingProgress(card, snap, (now+25)*1000).activity).toMatchObject({ label:'待确认', active:false })
    const active = snapshot({loginDetail:{ ...login, running:1, reason:null, until:now+10 }})
    expect(withSourcingProgress(card, active, now*1000).activity?.active).toBe(true)
    expect(withSourcingProgress(card, active, (now+10)*1000).activity?.active).toBe(false)
  })
})
