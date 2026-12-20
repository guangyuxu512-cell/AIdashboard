import type { DeviceSoftware, ManagedClient, SoftwarePolicy, SoftwareSelection } from '@/entities/device'

export const clients = [
  { id: 'sourcing', name: '1688 采集' },
  { id: 'workstation', name: '工作站' },
  { id: 'douyin-collector', name: '抖音采集插件' },
] as const
export function selection(form: SoftwarePolicy, id: ManagedClient): SoftwareSelection {
  return form.clients?.[id] ?? { mode: 'local', auto_update: false, restart: false }
}

export function samePolicy(a: SoftwarePolicy, b: SoftwarePolicy) {
  return a.revision === b.revision && a.listing === b.listing && a.restart === b.restart &&
    a.auto_update === b.auto_update && a.guard_update === b.guard_update && clients.every(({ id }) => {
      const x = selection(a, id), y = selection(b, id)
      return x.mode === y.mode && x.auto_update === y.auto_update && x.restart === y.restart
    })
}

export function acknowledged(snapshot: DeviceSoftware, now: number) {
  const at = Date.parse(snapshot.observed_at ?? '')
  return snapshot.observed?.revision === snapshot.policy.revision && now >= at && now - at < 120000
    ? snapshot.observed : null
}

const labels: Record<string, string> = {
  local: '沿用本机', off: '未管理', missing: '未安装', ready: '运行中', current: '已是最新',
  waiting: '等待发布', busy: '等待任务结束', review: '待核查', pending_exit: '等待程序正常退出',
  updating: '更新中', rolled_back: '已回退', failed: '更新失败', not_running: '未运行',
  unverified: '安装身份待核实', bootstrap: '需首次升级客户端',
}
export function softwareState(state?: string, id?: ManagedClient) {
  if (id === 'douyin-collector') {
    if (state === 'bootstrap') return '需首次绑定本地插件'
    if (state === 'pending_exit') return '等待比特窗口正常重开'
    if (state === 'review') return '等待核对各窗口版本'
  }
  return (state && labels[state]) || '等待设备回报'
}
