import { z } from 'zod'
import { httpClient } from '@/shared/api'

export const sources = {
  'operations-center': '运营中心',
  'product-library': '商品库',
  'control-center': '中控台',
  reporting: '经营汇总',
}
export const categories = {
  interface: '接口',
  operation: '操作',
  runtime: '运行',
  security: '安全',
}
export const levels = { info: '记录', warning: '警告', error: '错误' }
export const areas: Record<string, string> = {
  ledger: '任务账本',
  collection: '采集',
  sourcing: '找货源',
  selection: '选品',
  candidates: '候选',
  products: '商品',
  accounts: '账号授权',
  devices: '设备',
  workstations: '工作站',
  reporting: '经营汇总',
  tasks: '任务',
  groups: '分组',
  other: '其他接口',
}
const events: Record<string, string> = {
  started: '服务启动',
  stopping: '服务停止中',
  warning: '程序警告',
  error: '程序错误',
  'queue.full': '本地日志保存异常',
  'delivery.blocked': '日志发送受阻',
  'http.error': '接口异常',
  'http.slow': '接口响应慢',
  'auth.denied': '访问被拒绝',
  'auth.login': '登录',
  'auth.logout': '退出登录',
  'access.change': '授权变更',
  'source.change': '上报来源授权',
  'device.change': '设备配置',
  'token.change': '令牌变更',
  'token.reveal': '查看令牌',
  'group.change': '修改分组',
  'rule.change': '账本规则变更',
  'candidate.move': '候选移组',
  'product.move': '商品移组',
  'price.change': '调整定价',
  'capture.correct': '补齐采集资料',
  'product.update': '更新商品',
  'product.delete': '删除商品',
  'transfer.request': '申请转入商品库',
  'task.change': '任务操作',
  'ledger.register': '登记账本',
  'ledger.observe': '上报账本状态',
  'ledger.mirror': '上架回执对账',
  'schedule.change': '策略与计划变更',
}
const reasons: Record<string, string> = {
  unauthorized: '未认证',
  forbidden: '无权限',
  throttled: '请求受限',
  slow: '响应慢',
  network: '通信异常',
  system: '系统异常',
  invalid: '参数有误',
  conflict: '记录冲突',
  capacity: '缓冲或容量异常',
  rejected: '请求被拒绝',
  expired: '会话失效',
  verify: '需要验证',
  unconfirmed: '结果待核实',
  missing_data: '缺少资料',
  rule: '规则限制',
}

const source = z.enum([
  'operations-center',
  'product-library',
  'control-center',
  'reporting',
])
const category = z.enum(['runtime', 'operation', 'interface', 'security'])
const level = z.enum(['info', 'warning', 'error'])
const optional = z.string().nullish()
const record = z.object({
  source,
  category,
  level,
  eventId: z.string().uuid(),
  eventType: z.string(),
  operation: optional,
  area: optional,
  occurredAt: z.string(),
  reason: optional,
  method: optional,
  httpStatus: z.number().nullish(),
  durationMs: z.number().nullish(),
  affectedCount: z.number().nullish(),
  count: z.number(),
  softwareVersion: optional,
  actorId: optional,
  requestId: optional,
  objectId: optional,
  objectType: optional,
  groupId: optional,
  previousGroupId: optional,
  ledgerTaskId: optional,
  taskId: optional,
  attemptId: optional,
  shopId: optional,
})
const page = z.object({
  items: z.array(z.object({ event: record, acceptedAt: z.string() })),
  summary: z.array(
    z.object({
      source,
      category,
      level,
      records: z.number(),
      occurrences: z.number(),
    }),
  ),
  start: z.string(),
  end: z.string(),
  nextCursor: optional,
  storageBytes: z.number().nullable(),
  budgetBytes: z.number(),
})
export type ServerLog = z.infer<typeof record>
export const eventLabel = (key: string) => events[key] ?? key
export const reasonLabel = (key: string) => reasons[key] ?? key
export const options = (dict: Record<string, string>) =>
  Object.entries(dict).map(([value, label]) => ({ value, label }))

export interface LogFilters {
  source?: string | null
  category?: string | null
  level?: string | null
  ledgerTaskId?: string
  requestId?: string
  start?: string
  end?: string
  cursor?: string
}
export async function readLogs(params: LogFilters, signal?: AbortSignal) {
  const { data } = await httpClient.get<unknown>('/api/v1/reporting/logs', {
    params,
    signal,
  })
  return page.parse(data)
}
