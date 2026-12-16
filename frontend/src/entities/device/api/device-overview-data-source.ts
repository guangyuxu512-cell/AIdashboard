import { apiMode } from '@/shared/api'
import type { DeviceListFilters } from '../model/types'
import { deviceApi } from './device-api'
import { deviceDataSource } from './device-data-source'
import type { DeviceShopOverviewDto, SourcingOverviewDto, WatchdogOverviewDto } from './contracts'

// The explicit Mock mode shares the existing mutable device fixtures. Real
// mode always reads the server and never falls back to fixture data.
async function mockDevices() {
  const filters: DeviceListFilters = { status:null, tag:null, workerVersion:null, capability:null, keyword:'' }
  const rows = []
  for (let page = 1; ; page += 1) {
    const result = await deviceDataSource.list({ page, pageSize:100, filters })
    rows.push(...result.items)
    if (rows.length >= result.total || result.items.length === 0) return rows
  }
}

export const deviceOverviewDataSource = {
  async getShopOverview(): Promise<DeviceShopOverviewDto[]> {
    if (apiMode === 'real') return deviceApi.getShopOverview()
    return (await mockDevices()).map((device) => ({
      device_id:device.deviceId, device_name:device.deviceName, device_enabled:device.enabled,
      worker_runtime:null, available:false, last_discovered_at:null, shops:[],
    }))
  },
  async getWatchdogOverview(): Promise<WatchdogOverviewDto[]> {
    if (apiMode === 'real') return deviceApi.getWatchdogOverview()
    return (await mockDevices()).map((device) => ({
      device_id:device.deviceId, device_name:device.deviceName, device_enabled:device.enabled,
      connection_status:'not_configured', version:null, last_seen_at:null, items:[],
    }))
  },
  async getSourcingSnapshot(): Promise<SourcingOverviewDto> {
    return apiMode === 'real' ? deviceApi.getSourcingSnapshot() : { items: [] }
  },
  async getSourcingOverview() { return apiMode === 'real' ? deviceApi.getSourcingOverview() : [] },
  async getSourcingBindings() { return apiMode === 'real' ? deviceApi.getSourcingBindings() : [] },
  async bindSourcingInstallation(installationId: string, deviceId: string, hostName: string) {
    if (apiMode === 'real') await deviceApi.bindSourcingInstallation(installationId, deviceId, hostName)
  },
}
