import type {
  DeviceLocalShopDto, DeviceShopOverviewDto, SourcingAccountPresenceDto,
  SourcingAgentPresenceDto, SourcingInstallationBindingDto, WatchdogItemDto, WatchdogOverviewDto,
} from '@/entities/device'

export interface OverviewRow {
  key: string
  kind: 'device' | 'group' | 'guard' | 'software' | 'shop' | 'sourcing' | 'listing_window' | 'unlinked'
  name: string
  device?: DeviceShopOverviewDto
  guard?: WatchdogOverviewDto
  item?: WatchdogItemDto
  shop?: DeviceLocalShopDto
  agent?: SourcingAgentPresenceDto
  account?: SourcingAccountPresenceDto
  ambiguous?: boolean
  guardUncertain?: boolean
  sourcingUncertain?: boolean
  children?: OverviewRow[]
}

/** Join only on stable device/installation IDs. Unmatched installations stay visible. */
export function buildOverviewTree(
  devices: DeviceShopOverviewDto[], guards: WatchdogOverviewDto[], agents: SourcingAgentPresenceDto[],
  bindings: SourcingInstallationBindingDto[],
  uncertainty: { guard?: boolean; sourcing?: boolean; includeArchived?: boolean } = {},
): OverviewRow[] {
  if (!uncertainty.includeArchived) {
    const archived = new Set([...devices, ...guards].filter(d => d.device_enabled === false).map(d => d.device_id))
    const hidden = new Set(bindings.filter(b => archived.has(b.device_id)).map(b => b.installation_id))
    devices = devices.filter(d => !archived.has(d.device_id))
    agents = agents.filter(a => !hidden.has(a.installationId))
  }
  const guardsByDevice = new Map(guards.map((guard) => [guard.device_id, guard]))
  const bindingByInstallation = new Map(bindings.map((item) => [item.installation_id, item]))
  const installations = new Map<string, SourcingAgentPresenceDto[]>()
  agents.forEach((agent) => installations.set(agent.installationId, [...(installations.get(agent.installationId) ?? []), agent]))
  const effectiveAgents: SourcingAgentPresenceDto[] = []
  const ambiguous = new Set<string>()
  for (const [id, reports] of installations) {
    const names = new Set(reports.map((report) => report.deviceName.toLocaleLowerCase()))
    if (names.size > 1 || reports.filter((report) => report.online).length > 1) {
      ambiguous.add(id)
      effectiveAgents.push(...reports)
    } else {
      effectiveAgents.push([...reports].sort((a, b) => Number(b.online) - Number(a.online) || b.lastSeenAt - a.lastSeenAt)[0]!)
    }
  }
  const devicesById = new Map(devices.map((device) => [device.device_id, device]))
  const attached = new Map<string, SourcingAgentPresenceDto[]>()
  const unlinked: SourcingAgentPresenceDto[] = []
  for (const agent of effectiveAgents) {
    const binding = bindingByInstallation.get(agent.installationId)
    if (binding && devicesById.has(binding.device_id) && !ambiguous.has(agent.installationId) &&
        binding.host_name.toLocaleLowerCase() === agent.deviceName.toLocaleLowerCase()) {
      attached.set(binding.device_id, [...(attached.get(binding.device_id) ?? []), agent])
    } else unlinked.push(agent)
  }
  const agentRows = (agent: SourcingAgentPresenceDto): OverviewRow[] => agent.accounts.length
    ? agent.accounts.map((account) => ({
      key: `account:${agent.reporterId}:${account.accountId}`, kind: 'sourcing', name: account.name, agent, account,
      sourcingUncertain: uncertainty.sourcing,
    }))
    : [{ key: `account:${agent.reporterId}:empty`, kind: 'sourcing', name: '暂无账号', agent, sourcingUncertain: uncertainty.sourcing }]
  const result: OverviewRow[] = devices.map((device) => {
    const id = device.device_id
    const guard = guardsByDevice.get(id)
    const software: OverviewRow[] = [
      { key: `guard:${id}`, kind: 'guard', name: '思余管家', guard, device, guardUncertain: uncertainty.guard },
      ...(guard?.items ?? []).filter((item) => item.kind !== 'listing_window').map((item): OverviewRow => ({
        key: `software:${id}:${item.id}`, kind: 'software', name: item.name, guard, item, device, guardUncertain: uncertainty.guard,
      })),
    ]
    const shops = device.shops.map((shop): OverviewRow => ({
      key: `shop:${id}:${shop.local_shop_id}`, kind: 'shop', name: shop.shop_name, device, shop,
    }))
    const accounts = (attached.get(id) ?? []).flatMap(agentRows)
    const listingWindows = (guard?.items ?? []).filter((item) => item.kind === 'listing_window')
      .map((item): OverviewRow => ({
        key: `listing-window:${id}:${item.id}`, kind: 'listing_window', name: item.name,
        guard, item, device, guardUncertain: uncertainty.guard,
      }))
    const children: OverviewRow[] = [{ key: `group:${id}:software`, kind: 'group', name: '软件', children: software }]
    if (shops.length) children.push({ key: `group:${id}:shops`, kind: 'group', name: '抖店', children: shops })
    if (accounts.length) children.push({ key: `group:${id}:sourcing`, kind: 'group', name: '1688 账号', children: accounts })
    if (listingWindows.length) children.push({ key: `group:${id}:listing`, kind: 'group', name: '聚水潭窗口', children: listingWindows })
    return { key: `device:${id}`, kind: 'device', name: device.device_name, device, guard, guardUncertain: uncertainty.guard, children }
  })
  for (const agent of unlinked) {
    result.push({
      key: `unlinked:${agent.reporterId}`, kind: 'unlinked', name: agent.deviceName, agent,
      ambiguous: ambiguous.has(agent.installationId),
      children: [{ key: `group:unlinked:${agent.reporterId}`, kind: 'group', name: '1688 账号', children: agentRows(agent) }],
    })
  }
  return result
}

export function filterOverviewTree(rows: OverviewRow[], keyword: string): OverviewRow[] {
  const text = keyword.trim().toLocaleLowerCase()
  if (!text) return rows
  function filter(row: OverviewRow): OverviewRow | null {
    const matched = [row.name, row.shop?.platform_shop_id, row.agent?.deviceName]
      .some((value) => value?.toLocaleLowerCase().includes(text))
    if (matched) return row
    const children = row.children?.map(filter).filter((child): child is OverviewRow => child !== null)
    return children?.length ? { ...row, children } : null
  }
  return rows.map(filter).filter((row): row is OverviewRow => row !== null)
}

export function expandableOverviewKeys(rows: OverviewRow[]): string[] {
  return rows.flatMap((row) => row.children?.length ? [row.key, ...expandableOverviewKeys(row.children)] : [])
}
