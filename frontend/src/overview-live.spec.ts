import { afterEach, describe, expect, it, vi } from 'vitest'
import { httpClient } from '@/shared/api'
import { getFlow, readGroupCards, readLedger } from '../overview/model/api'
import type { ActorReport, LoadedGroupSnapshot } from '../overview/model/contracts'
import { createActorCards, createGroupStates } from '../overview/model/display'
import { groupChanges, linkActors, trend } from '../overview/model/live'

const now = Date.parse('2026-12-29T11:30:00Z')
const stamp = (offset: number) => new Date(now + offset).toISOString()
function report(source: string, id: string, name: string, state = 'working', at = 0): ActorReport {
  return {
    acceptedAt: stamp(at),
    leaseState: 'active',
    event: {
      source,
      eventType: 'group.status',
      occurredAt: stamp(at),
      group: { id, name: '重名分组' },
      actor: { id: name, name },
      status: state,
      detail: { leaseUntil: stamp(at + 60000), completedCount: 1, totalCount: 12 },
    },
  }
}
const load = (rows: ActorReport[], time = now) => linkActors(rows, createActorCards(rows, false, time), time)

function frame(id: string, offset: number, n = 10): LoadedGroupSnapshot {
  return {
    snapshot: {
      source: 'product-library',
      snapshotId: id,
      observedAt: stamp(offset),
      completedAt: stamp(offset),
      groupCount: 1,
      productCount: n,
      collection: 'product-groups',
    },
    rows: [{ id: '1', name: '分组' + id, productCount: n, snapshotId: id }],
  }
}

describe('live business board', () => {
  afterEach(() => vi.restoreAllMocks())
  it('separates source and group identity, preserves concurrent work and stops expired activity', () => {
    const a = report('operations-center', '1', 'A')
    const b = report('product-library', '1', 'A')
    const c = report('operations-center', '2', 'A')
    const d = report('operations-center', '2', 'B')
    const rows = [a, b, c, d]
    const before = load(rows)
    expect(before.live.size).toBe(3)
    expect(before.rows).toHaveLength(4)
    expect(before.live.get('operations-center:2')?.map((card) => card.name)).toEqual(['A', 'B'])
    const after = load([...rows, report('operations-center', '2', 'A', 'completed', 1)])
    expect(after.live.get('operations-center:2')?.map((card) => card.name)).toEqual(['B'])
    expect(load(rows, now + 61000).live.size).toBe(0)
  })
  it('keeps group completion authoritative over a general AI heartbeat', () => {
    const a = report('operations-center', 'a', 'A', 'completed')
    const b = report('operations-center', 'a', 'A', 'working', 1)
    b.event.eventType = 'actor.status'
    expect(load([a, b]).live.size).toBe(0)
    expect(createGroupStates([a, b], now).get('operations-center:a')?.active).toBe(false)
    expect(load([a, b]).rows[0]?.key).toBe('')
  })
  it('uses only a valid explicit ledger ID, never an actor name as a log key', () => {
    const a = report('operations-center', '1', 'A')
    a.event.detail.ledgerTaskId = 'not-a-uuid'
    expect(load([a]).rows[0].actor.ledgerTaskId).toBeUndefined()
    a.event.detail.ledgerTaskId = 'c1b141fc-d9c1-491f-af86-2dadf333c9b6'
    expect(load([a]).rows[0].actor.ledgerTaskId).toBe(a.event.detail.ledgerTaskId)
  })
  it('compares counts by group id across complete snapshots and ignores late data', () => {
    const a = frame('one', 0)
    const b = frame('two', 1000, 9)
    expect(groupChanges(b, a).get('product-library:1')).toBe(-1)
    expect(groupChanges(a, b).size).toBe(0)
    expect(groupChanges(b).size).toBe(0)
    b.rows[0].id = 'new'
    expect(groupChanges(b, a).size).toBe(0)
  })
  it('rejects page mixtures, repeated group IDs, invalid totals and old API shapes', async () => {
    const a = frame('one', 0)
    const fake = vi.spyOn(httpClient, 'get')
    fake.mockResolvedValueOnce({ data: { total: 1, items: frame('two', 1).rows } })
    await expect(readGroupCards(a.snapshot)).rejects.toThrow()
    fake.mockResolvedValueOnce({ data: { total: 1, items: frame('one', 0, 11).rows } })
    await expect(readGroupCards(a.snapshot)).rejects.toThrow()
    fake.mockResolvedValueOnce({ data: { total: 2, items: [...a.rows, ...a.rows] } })
    await expect(readGroupCards({ ...a.snapshot, groupCount: 2, productCount: 20 })).rejects.toThrow()
    fake.mockResolvedValueOnce({ data: { generatedAt: stamp(0), items: [] } })
    await expect(getFlow()).rejects.toThrow()
    fake.mockResolvedValueOnce({ data: { coverage: 'partial' } })
    expect((await readLedger()).ledger).toBeUndefined()
  })
  it('never makes a trend from missing or single point data', () => {
    expect(trend(undefined)).toBe('')
    expect(trend([12])).toBe('')
    expect(trend([2, 2])).toContain('90.0 31.0')
  })
})
