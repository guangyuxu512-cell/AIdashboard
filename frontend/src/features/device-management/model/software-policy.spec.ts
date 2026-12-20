import { describe, expect, it } from 'vitest'
import type { DeviceSoftware } from '@/entities/device'
import { acknowledged, samePolicy, softwareState } from './software-policy'

const now = Date.parse('2026-12-20T01:00:00Z')
const snapshot: DeviceSoftware = {
  policy: { listing: 'managed', revision: 3, auto_update: true, restart: false, guard_update: true },
  latest: { 'siyu-watchdog': '0.1.8', 'listing-tool': '0.3.63' },
  observed_at: new Date(now).toISOString(),
  observed: { revision: 3, guard: '0.1.8', guard_state: 'current',
    listing: '0.3.62', listing_state: 'busy', listing_running: true },
}
describe('per device software state', () => {
  it('distinguishes the actual running build, desired version and pending policy', () => {
    expect(acknowledged(snapshot, now)?.listing).toBe('0.3.62')
    expect(softwareState(acknowledged(snapshot, now)?.listing_state)).toBe('等待任务结束')
    expect(acknowledged(snapshot, now + 120000)).toBeNull()
    expect(acknowledged({ ...snapshot, policy: { ...snapshot.policy, revision: 4 } }, now)).toBeNull()
    expect(acknowledged({ ...snapshot, observed_at: null }, now)).toBeNull()
    expect(softwareState('unknown')).toBe('等待设备回报')
  })
  it('compares restart and both updates independently', () => {
    const policy = snapshot.policy
    expect(samePolicy(policy, { ...policy })).toBe(true)
    for (const key of ['restart', 'auto_update', 'guard_update'] as const)
      expect(samePolicy(policy, { ...policy, [key]: !policy[key] })).toBe(false)
  })
})
