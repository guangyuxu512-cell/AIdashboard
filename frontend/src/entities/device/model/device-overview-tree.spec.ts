import { describe, expect, it } from 'vitest'
import type { DeviceShopOverviewDto, SourcingAgentPresenceDto, WatchdogOverviewDto } from '@/entities/device'
import { buildOverviewTree, filterOverviewTree } from './device-overview-tree'

const devices: DeviceShopOverviewDto[] = [
  { device_id:'one', device_name:'自动化2号', device_enabled:true, available:true, worker_runtime:null, last_discovered_at:null,
    shops:[{ local_shop_id:'shop1', platform_shop_id:'11', shop_name:'水物语', platform:'douyin', session_status:'valid', status_observed_at:null }] },
  { device_id:'two', device_name:'SY0005', device_enabled:true, available:false, worker_runtime:null, last_discovered_at:null, shops:[] },
]
const guards: WatchdogOverviewDto[] = [
  { device_id:'one', device_name:'自动化2号', device_enabled:true, connection_status:'online', version:'1', last_seen_at:null,
    items:[{ id:'rpa', name:'RPA', kind:'rpa', state:'running' }] },
  { device_id:'two', device_name:'SY0005', device_enabled:true, connection_status:'offline', version:'1', last_seen_at:null,
    items:[{ id:'source', name:'1688 采集', kind:'sourcing', state:'running' }] },
]
const agent: SourcingAgentPresenceDto = { reporterId:'reporter', installationId:'installation', deviceName:'PC-HOST',
  appVersion:'1', lastSeenAt:0, online:true, accounts:[{ accountId:'account', name:'供应商', sessionStatus:'valid', sessionCheckedAt:0, workStatus:'idle' }] }

describe('device overview hierarchy', () => {
  it('uses stable explicit associations and never guesses from names or software type', () => {
    const without = buildOverviewTree(devices, guards, [agent], [])
    expect(without.map((row) => row.key)).toEqual(['device:one','device:two','unlinked:reporter'])
    const withBinding = buildOverviewTree(devices, guards, [agent], [{ installation_id:'installation', device_id:'two', host_name:'PC-HOST' }])
    expect(withBinding).toHaveLength(2)
    expect(withBinding[1]!.children?.find((row) => row.name === '1688 账号')?.children?.[0]?.name).toBe('供应商')
    expect(withBinding[0]!.children?.find((row) => row.name === '抖店')?.children?.[0]?.name).toBe('水物语')
    expect(withBinding[0]!.children?.[0]?.children?.map((row) => row.name)).toEqual(['思余管家', 'RPA'])
    expect(filterOverviewTree(withBinding, '水物语').map((row) => row.name)).toEqual(['自动化2号'])
  })

  it('does not associate duplicated installation identities or devices outside the visible scope', () => {
    const duplicate = { ...agent, reporterId:'second', deviceName:'OTHER' }
    const bindings = [{ installation_id:'installation', device_id:'two', host_name:'PC-HOST' }]
    const result = buildOverviewTree(devices, guards, [agent, duplicate], bindings)
    expect(result.filter((row) => row.kind === 'unlinked').every((row) => row.ambiguous)).toBe(true)
    const unavailable = buildOverviewTree([devices[0]!], guards, [agent], bindings)
    expect(unavailable.at(-1)?.kind).toBe('unlinked')
  })

  it('keeps a binding after token rotation when the old report is offline on the same machine', () => {
    const old = { ...agent, reporterId:'old', online:false, lastSeenAt:1 }
    const current = { ...agent, online:true, lastSeenAt:10 }
    const result = buildOverviewTree(devices, guards, [old, current], [{ installation_id:'installation', device_id:'two', host_name:'PC-HOST' }])
    expect(result).toHaveLength(2)
    expect(result[1]!.children?.find((row) => row.name === '1688 账号')).toBeTruthy()
  })

  it('requires a fresh association when an installation reports from a different computer', () => {
    const moved = { ...agent, deviceName:'ANOTHER-PC' }
    const result = buildOverviewTree(devices, guards, [moved], [{ installation_id:'installation', device_id:'two', host_name:'PC-HOST' }])
    expect(result.at(-1)?.kind).toBe('unlinked')
  })

  it('shows listing windows as separate account rows under their reporting device', () => {
    const window = { id:'window-a', name:'同名窗口', kind:'listing_window' as const, state:'valid' as const,
      observed_at:'2026-12-06T03:20:00Z' }
    const items = [{ id:'listing', name:'上架软件', kind:'listing' as const, state:'running' as const }, window]
    const result = buildOverviewTree(devices, guards.map((guard) => ({ ...guard, items })), [], [])
    for (const row of result) {
      expect(row.children?.find((group) => group.name === '软件')?.children?.map((entry) => entry.name))
        .toEqual(['思余管家', '上架软件'])
      expect(row.children?.find((group) => group.name === '聚水潭窗口')?.children?.[0]?.name).toBe('同名窗口')
    }
    expect(result[0]?.children?.at(-1)?.children?.[0]?.key).not.toBe(result[1]?.children?.at(-1)?.children?.[0]?.key)
    expect(filterOverviewTree(result, '同名窗口')).toHaveLength(2)
  })
})

it('hides disabled devices and linked installations without deleting the management view', () => {
  const inactive = { ...devices[0]!, device_enabled:false }
  const binding = { installation_id:agent.installationId, device_id:inactive.device_id, host_name:agent.deviceName }
  expect(buildOverviewTree([inactive], guards, [agent], [binding])).toEqual([])
  expect(buildOverviewTree([inactive], guards, [agent], [binding], {includeArchived:true})[0]?.device).toBe(inactive)
  expect(buildOverviewTree(devices,guards,[],[])[0]?.children?.[0]?.children?.[0]?.name).toBe('思余管家')
})
