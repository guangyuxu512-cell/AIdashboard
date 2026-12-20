import type { DeviceSoftware, SoftwarePolicy } from '@/entities/device'

export function samePolicy(a: SoftwarePolicy, b: SoftwarePolicy) {
  return a.revision === b.revision && a.listing === b.listing && a.restart === b.restart &&
    a.auto_update === b.auto_update && a.guard_update === b.guard_update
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
  unverified: '安装身份待核实',
}
export function softwareState(state?: string) {
  return (state && labels[state]) || '等待设备回报'
}
