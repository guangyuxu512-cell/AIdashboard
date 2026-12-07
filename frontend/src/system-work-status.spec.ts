import { afterEach, describe, expect, it, vi } from 'vitest'

import { httpClient } from '@/shared/api'
import { getSystemActivity } from '../overview/model/api'
import type { ListingProgressSnapshot, SystemActivitySnapshot } from '../overview/model/contracts'
import { activeFirst, createBoards, mergeSystemGroupStates, systemBoardStatus } from '../overview/model/display'

const now = Date.parse('2026-12-07T01:00:00Z')
const count = (working = 0, waiting = 0, unknown = 0) => ({ working, waiting, unknown, paused: 0 })

afterEach(() => vi.restoreAllMocks())

it('rejects a malformed response instead of breaking the dashboard', async () => {
  vi.spyOn(httpClient, 'get').mockResolvedValue({ data: { items: 'not-a-list' } } as never)
  await expect(getSystemActivity()).rejects.toMatchObject({ code: 'SYSTEM_ACTIVITY_INVALID' })
})

describe('system activity is separate from AI and expires locally', () => {
  const snapshot: SystemActivitySnapshot = {
    generatedAt: '2026-12-07T01:00:00Z',
    items: [
      { source: 'operations-center', groupId: 'a', counts: { selection: count(1), writeback: count(0, 1) },
        observedAt: '2026-12-07T01:00:00Z', idle: false, workingUntil: '2026-12-07T01:00:30Z', waitingUntil: '2026-12-07T01:01:00Z' },
      { source: 'product-library', groupId: 'b', counts: { product: count(1) },
        observedAt: '2026-12-07T01:00:00Z', idle: false, workingUntil: '2026-12-07T01:00:20Z', waitingUntil: null },
    ],
  }

  it('keeps a group moving even when a different actor completed and preserves source isolation', () => {
    const actors = new Map([['operations-center:a', { label: '已完成', tone: 'success' as const, active: false }]])
    const result = mergeSystemGroupStates(actors, snapshot, now)
    expect(result.get('operations-center:a')).toMatchObject({ label: '选品中', active: true })
    expect(result.get('product-library:b')).toMatchObject({ label: '商品处理中', active: true })
    expect(result.has('operations-center:b')).toBe(false)
    expect(systemBoardStatus(snapshot, 'operations-center', now)).toBe('选品中')
  })

  it('stops animation after the evidence expires, including during a network failure', () => {
    const result = mergeSystemGroupStates(new Map(), snapshot, now + 31_000)
    expect(result.get('operations-center:a')).toMatchObject({ label: '待确认', active: false })
    expect(result.get('product-library:b')).toMatchObject({ label: '待确认', active: false })
    expect(systemBoardStatus(snapshot, 'operations-center', now + 31_000, true)).toBe('系统状态待确认')
  })
})

describe('listing shop activity uses the same animation and active ordering', () => {
  it('moves a live shop forward and stops after its lease expires', () => {
    const listing: ListingProgressSnapshot = { generatedAt: '2026-12-07T01:00:00Z', shops: [
      { id: 'quiet', name: '甲店' },
      { id: 'active', name: '乙店', progress: { status: 'working', completedCount: 1, totalCount: 3,
        taskCount: 1, leaseUntil: '2026-12-07T01:01:00Z' } },
    ] }
    const board = createBoards(undefined, undefined, undefined, new Map(), now, listing).find((item) => item.id === 'listing')!
    expect(activeFirst(board.trackCards, (item) => item.activity?.active === true)[0].id).toBe('active')
    expect(board.trackCards.find((item) => item.id === 'active')?.activity?.active).toBe(true)
    const expired = createBoards(undefined, undefined, undefined, new Map(), now + 61_000, listing).find((item) => item.id === 'listing')!
    expect(expired.trackCards.find((item) => item.id === 'active')?.activity).toMatchObject({ active: false, label: '待确认' })
  })
})
