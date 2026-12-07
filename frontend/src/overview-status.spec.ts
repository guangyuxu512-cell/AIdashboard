import { afterEach, describe, expect, it, vi } from 'vitest'

import { httpClient } from '@/shared/api'
import { readActors } from '../overview/model/api'
import { createManagedActors } from '../overview/model/ai-management'
import type { ActorReport } from '../overview/model/contracts'
import { createActorCards, createGroupStates } from '../overview/model/display'

const now = Date.parse('2026-12-06T00:05:00Z')
function report(group: string, actor: string, status: string, time: string, lease = '2026-12-06T00:10:00Z'): ActorReport {
  return {
    acceptedAt: time,
    leaseState: 'active',
    event: {
      eventType: 'group.status', source: 'operations-center', occurredAt: time,
      actor: { id: actor, name: actor }, group: { id: group, name: group }, status,
      detail: { leaseUntil: lease },
    },
  }
}

describe('AI and group reporting', () => {
  const role = { id: 'ai-1', name: '登记的选品 AI', enabled: true,
    window: 17, revision: 'r', accountName: '', remark: '', systems: '', description: '', work: null }

  it('does not turn old completed reports into current cards and keeps self-reported work active', () => {
    const legacy = report('旧组', 'legacy-ai', 'completed', '2026-12-04T00:00:00Z')
    const live = report('新组', 'ai-1', 'working', '2026-12-06T00:04:00Z')
    const directory = { connected: true, roles: [role, { ...role, id: 'disabled', enabled: false }] }
    const cards = createManagedActors(createActorCards([legacy, live], false, now), directory, false, now)
    expect(cards).toHaveLength(1)
    // An AI's own report is sufficient even without a running dispatch or worker.
    expect(cards[0]).toMatchObject({ name: '登记的选品 AI', active: true, label: '处理中', group: '新组' })
  })

  it('clears old completed state from current roles while preserving recent results and unresolved states', () => {
    const directory = { connected: true, roles: [role] }
    const old = report('旧组', 'ai-1', 'completed', '2026-12-04T00:00:00Z')
    const boundary = report('旧组', 'ai-1', 'completed', '2026-12-05T00:05:00Z')
    const fresh = report('新组', 'ai-1', 'completed', '2026-12-06T00:04:00Z')
    const failed = report('问题组', 'ai-1', 'failed', '2026-12-04T00:00:00Z')
    expect(createManagedActors(createActorCards([old], false, now), directory, false, now)[0]).toMatchObject({
      name: '登记的选品 AI', active: false, label: '待上报', group: null,
    })
    expect(createManagedActors(createActorCards([boundary], false, now), directory, false, now)[0]).toMatchObject({
      active: false, label: '待上报',
    })
    expect(createManagedActors(createActorCards([fresh], false, now), directory, false, now)[0]).toMatchObject({
      active: false, label: '已完成', group: '新组',
    })
    expect(createManagedActors(createActorCards([failed], false, now), directory, false, now)[0]).toMatchObject({
      active: false, label: '失败', group: '问题组',
    })
  })

  it('keeps fresh self-reported work visible while the role directory is unavailable', () => {
    const old = report('旧组', 'legacy-ai', 'completed', '2026-12-04T00:00:00Z')
    const live = report('新组', 'ai-1', 'working', '2026-12-06T00:04:00Z')
    const cards = createManagedActors(createActorCards([old, live], false, now), undefined, true, now)
    expect(cards).toHaveLength(1)
    expect(cards[0]).toMatchObject({ actorId: 'ai-1', active: true, label: '处理中' })
    expect(createManagedActors(createActorCards([old], false, now), { connected: false, roles: [] }, false, now)).toEqual([])
    const recent = report('其他组', 'other-ai', 'completed', '2026-12-06T00:04:00Z')
    expect(createManagedActors(createActorCards([recent], false, now), { connected: false, roles: [] }, false, now))
      .toMatchObject([{ actorId: 'other-ai', label: '已完成' }])
    expect(createManagedActors(createActorCards([recent], false, now), { connected: true, roles: [] }, false, now))
      .toMatchObject([{ actorId: 'other-ai', label: '已完成' }])
  })

  it('keeps an AI working when another of its groups has completed', () => {
    const reports = [
      report('a', 'ai-1', 'working', '2026-12-06T00:04:00Z'),
      report('b', 'ai-1', 'completed', '2026-12-06T00:04:30Z'),
    ]
    const directory = { connected: true, roles: [{ id: 'ai-1', name: 'AI', enabled: true,
      window: 17, revision: 'r', accountName: '', remark: '', systems: '', description: '', work: null }] }
    const card = createManagedActors(createActorCards(reports, false, now), directory, false, now)[0]
    expect(card).toMatchObject({ active: true, label: '处理中', group: 'a' })
    expect(createGroupStates(reports, now).get('operations-center:a')).toMatchObject({ active: true })
  })

  it('preserves terminal results but never lets them resolve an expired unfinished group', () => {
    const expired = report('a', 'ai-1', 'working', '2026-12-06T00:00:00Z', '2026-12-06T00:01:00Z')
    const done = report('b', 'ai-1', 'completed', '2026-12-06T00:04:00Z', '2026-12-06T00:04:30Z')
    expect(createActorCards([expired, done], false, now)[0]).toMatchObject({ active: false, label: '待确认' })
    expect(createActorCards([done], false, now)[0]).toMatchObject({ active: false, label: '已完成' })
    const sameGroup = report('a', 'ai-2', 'completed', '2026-12-06T00:04:00Z')
    expect(createGroupStates([expired, sameGroup], now).get('operations-center:a')).toMatchObject({ label: '待确认' })
  })

  it('does not attach general AI activity to a group already reported complete', () => {
    const completed = report('a', 'ai-1', 'completed', '2026-12-06T00:04:00Z')
    const general = report('a', 'ai-1', 'working', '2026-12-06T00:04:30Z')
    general.event.eventType = 'actor.status'
    const card = createActorCards([completed, general], false, now)[0]
    expect(card).toMatchObject({ active: true, label: '处理中' })
    expect(card.group).toBeUndefined()
    expect(createGroupStates([completed, general], now).get('operations-center:a')).toMatchObject({
      active: false, label: '已完成',
    })
  })

  it('does not let older general activity keep a completed group working', () => {
    const general = report('a', 'ai-1', 'working', '2026-12-06T00:04:00Z')
    general.event.eventType = 'actor.status'
    const completed = report('a', 'ai-1', 'completed', '2026-12-06T00:04:30Z')
    const card = createActorCards([general, completed], false, now)[0]
    expect(card).toMatchObject({ active: false, label: '已完成' })
  })

  it('turns an old working report into pending after three minutes even with a longer lease', () => {
    const fresh = report('a', 'ai-1', 'working', '2026-12-06T00:02:01Z')
    const expired = report('a', 'ai-1', 'working', '2026-12-06T00:02:00Z')
    expect(createActorCards([fresh], false, now)[0]).toMatchObject({ active: true, label: '处理中' })
    expect(createActorCards([expired], false, now)[0]).toMatchObject({ active: false, label: '待确认' })
    const futureClock = report('a', 'ai-1', 'working', '2026-12-06T00:10:00Z', '2026-12-06T00:15:00Z')
    futureClock.acceptedAt = '2026-12-06T00:01:00Z'
    expect(createActorCards([futureClock], false, now)[0]).toMatchObject({ active: false, label: '待确认' })
  })

  it('does not mistake a running dispatch for an AI heartbeat', () => {
    const directory = { connected: true, roles: [{ id: 'ai-1', name: 'AI', enabled: true,
      window: 17, revision: 'r', accountName: '', remark: '', systems: '', description: '',
      work: { state: 'running' as const, updatedAt: Math.floor(now / 1000) } }] }
    const card = createManagedActors([], directory, false, now)[0]
    expect(card).toMatchObject({ active: false, label: '等待上报' })
    const finishedDirectory = { ...directory, roles: [{ ...directory.roles[0],
      work: { ...directory.roles[0].work, state: 'completed' as const } }] }
    expect(createManagedActors([], finishedDirectory, false, now)[0]).toMatchObject({ active: false, label: '待上报' })
  })

  it('does not let another source or a dispatch completion hide an unconfirmed group', () => {
    const expired = report('a', 'ai-1', 'working', '2026-12-06T00:00:00Z', '2026-12-06T00:01:00Z')
    const completed = report('b', 'ai-1', 'completed', '2026-12-06T00:04:00Z')
    completed.event.source = 'product-library'
    const directory = { connected: true, roles: [{ id: 'ai-1', name: 'AI', enabled: true,
      window: 17, revision: 'r', accountName: '', remark: '', systems: '', description: '',
      work: { state: 'completed' as const, updatedAt: Math.floor(now / 1000) } }] }
    const card = createManagedActors(createActorCards([expired, completed], false, now), directory, false, now)[0]
    expect(card).toMatchObject({ active: false, label: '待确认' })
  })

  it('uses the reported group and source timestamp with only supplied progress', () => {
    const item = report('a', 'ai-1', 'working', '2026-12-06T00:04:00Z')
    item.acceptedAt = '2026-12-06T00:04:30Z'
    item.event.detail.completedCount = 3
    item.event.detail.totalCount = 5
    item.event.detail.activity = '核对商品'
    item.event.detail.progressAt = '2026-12-06T00:03:00Z'
    item.event.detail.reasonCode = 'SOURCE_UNAVAILABLE'
    expect(createActorCards([item], false, now)[0]).toMatchObject({
      group: 'a', reportedAt: '2026-12-06T00:04:00Z',
      acceptedAt: '2026-12-06T00:04:30Z', progress: { completed: 3, total: 5 },
      activity: '核对商品', progressAt: '2026-12-06T00:03:00Z',
      reasonCode: 'SOURCE_UNAVAILABLE',
    })
    item.event.detail.progressAt = '2026-12-06T00:09:00Z'
    expect(createActorCards([item], false, now)[0].progressAt).toBeUndefined()
  })
})

afterEach(() => vi.restoreAllMocks())

describe('AI status pagination', () => {
  it('reads all stable identity pages rather than dropping entry 101', async () => {
    const actors = Array.from({ length: 101 }, (_, index) =>
      report('a', 'ai-' + index, 'working', '2026-12-06T00:04:00Z'))
    const get = vi.spyOn(httpClient, 'get').mockImplementation(async (url, config) => {
      const page = Number((config?.params as { page?: number } | undefined)?.page ?? 1)
      const values = url.endsWith('/group-actors') ? [] : actors
      return { data: { items: values.slice((page - 1) * 100, page * 100), total: values.length },
        headers: { 'x-reporting-sort': 'identity' } } as never
    })
    expect(await readActors()).toHaveLength(101)
    expect(get).toHaveBeenCalledWith('/api/v1/reporting/actors', expect.objectContaining({
      params: { page: 2, pageSize: 100, sortBy: 'identity' },
    }))
  })

  it('rejects an incomplete or changing multi-page snapshot', async () => {
    const actors = Array.from({ length: 101 }, (_, index) =>
      report('a', 'ai-' + index, 'working', '2026-12-06T00:04:00Z'))
    vi.spyOn(httpClient, 'get').mockImplementation(async (url, config) => {
      if (url.endsWith('/group-actors')) return { data: { items: [], total: 0 }, headers: {} } as never
      const page = Number((config?.params as { page?: number } | undefined)?.page ?? 1)
      return { data: { items: actors.slice((page - 1) * 100, page * 100), total: page === 1 ? 101 : 102 },
        headers: { 'x-reporting-sort': 'identity' } } as never
    })
    await expect(readActors()).rejects.toMatchObject({ code: 'OVERVIEW_ACTORS_CHANGED' })
  })

  it('does not treat an older server single page as a complete list', async () => {
    vi.spyOn(httpClient, 'get').mockImplementation(async (url) => {
      if (url.endsWith('/group-actors')) return { data: { items: [], total: 0 }, headers: {} } as never
      return { data: { items: [], total: 101 }, headers: {} } as never
    })
    await expect(readActors()).rejects.toMatchObject({ code: 'OVERVIEW_ACTORS_CHANGED' })
  })
})
