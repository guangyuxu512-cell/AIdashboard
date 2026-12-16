import { describe, expect, it } from 'vitest'

import type { OverviewRow } from '@/entities/device/model/device-overview-tree'
import { filterHealth, presentHealth, summarizeHealth } from '../overview/model/control-details'

describe('overview listing watchdog status', () => {
  it('keeps the pending warning visible and abnormal while the process is busy', () => {
    const now = Date.parse('2026-12-07T12:00:00Z')
    const guard = { connection_status:'online', last_seen_at:new Date(now).toISOString() }
    const software = { key:'software', kind:'software', name:'上架软件', guard,
      item:{ state:'uncertain', process_state:'busy' } } as OverviewRow
    const device = { key:'device', kind:'device', name:'测试电脑', guard,
      children:[{ key:'group', kind:'group', name:'软件', children:[software] }] } as OverviewRow
    const panels = presentHealth([device], now)
    expect(panels[0]?.software[0]).toMatchObject({
      statuses:[{ label:'工作中', tone:'success' }, { label:'结果待核查', tone:'warning' }], abnormal:true,
    })
    expect(summarizeHealth(panels).anomalies).toBe(1)
    expect(filterHealth(panels, true)[0]?.software).toHaveLength(1)
    expect(presentHealth([device], now + 91_000)[0]?.software[0]?.statuses)
      .toEqual([{ label:'未确认', tone:'neutral' }, { label:'上次待核查', tone:'warning' }])
  })
  it('counts expired windows and shop sessions even when the device and apps are online', () => {
    const now = Date.parse('2026-12-07T12:00:00Z')
    const guard = { connection_status:'online', last_seen_at:new Date(now).toISOString() }
    const rows = [
      { key:'a', kind:'listing_window', guard, item:{ state:'valid', observed_at:guard.last_seen_at } },
      { key:'b', kind:'listing_window', guard, item:{ state:'needs_verification', observed_at:guard.last_seen_at } },
      { key:'c', kind:'shop', shop:{ session_status:'invalid', compass_session_status:'unknown' } },
    ]
    const panels = presentHealth([{ kind:'device', key:'d', name:'设备', guard,
      device:{ device_id:'d' }, children:[{ kind:'group', children:rows }] } as OverviewRow], now)
    expect(summarizeHealth(panels)).toMatchObject({ online:'1 / 1', accounts:'1 / 3', anomalies:2 })
    expect(filterHealth(panels, true)[0]?.accounts.map((line) => line.key)).toEqual(['b', 'c'])
  })
})
