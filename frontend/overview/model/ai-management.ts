import { ApiError, httpClient } from '@/shared/api'

import type { MetricTone } from './contracts'
import type { ActorCard } from './display'

export type AiWorkState =
  'pending' | 'running' | 'completed' | 'failed' | 'interrupted'

export interface AiRole {
  id: string
  window: number
  revision: string
  name: string
  accountName: string
  remark: string
  systems: string
  description: string
  enabled: boolean
  work: { state: AiWorkState; updatedAt: number } | null
}

export interface AiDirectory {
  connected: boolean
  roles: AiRole[]
}

export interface AiMessage {
  seq: number
  role: 'user' | 'assistant'
  text: string
  time: number | null
}

interface HistoryPage {
  messages: AiMessage[]
  has_more: boolean
  next_before: number | null
}

interface MessageReceipt {
  id: string
  status: AiWorkState
}

export const aiStates = {
  pending: { label: '等待中', tone: 'info' },
  running: { label: '处理中', tone: 'info' },
  completed: { label: '已完成', tone: 'success' },
  failed: { label: '出错', tone: 'error' },
  interrupted: { label: '待核对', tone: 'warning' },
} satisfies Record<AiWorkState, { label: string; tone: MetricTone }>

const base = '/api/v1/ai-management/roles'
const rolePath = (role: AiRole) => base + '/' + role.window

export async function getAiDirectory(signal?: AbortSignal) {
  return (await httpClient.get<AiDirectory>(base, { signal })).data
}

export async function getAiHistory(
  role: AiRole,
  before?: number,
  signal?: AbortSignal,
) {
  return (
    await httpClient.get<HistoryPage>(rolePath(role) + '/history', {
      params: { revision: role.revision, before_seq: before },
      signal,
    })
  ).data
}

export async function sendAiMessage(
  role: AiRole,
  message: string,
  requestId: string,
) {
  return (
    await httpClient.post<MessageReceipt>(rolePath(role) + '/messages', {
      revision: role.revision,
      message,
      request_id: requestId,
    })
  ).data
}

export async function getAiMessageStatus(
  role: AiRole,
  id: string,
  signal?: AbortSignal,
) {
  return (
    await httpClient.get<MessageReceipt>(rolePath(role) + '/messages/' + id, {
      params: { revision: role.revision },
      signal,
    })
  ).data
}

export function aiErrorText(error: unknown, fallback: string) {
  if (error instanceof ApiError && error.status === 409)
    return '岗位绑定已变更，请返回并刷新'
  if (error instanceof ApiError && error.status === 403)
    return '岗位或会话暂不可用'
  if (error instanceof ApiError && error.status === 404)
    return '这条记录暂不可读'
  return fallback
}

export const roleName = (role: AiRole) =>
  role.name || role.remark || role.accountName || '未分配岗位'

export function createManagedActors(
  reports: ActorCard[],
  directory: AiDirectory | undefined,
  stale: boolean,
  now: number,
): ActorCard[] {
  // Completed work is a recent result, not a permanent account status.
  // Preserve failures and unresolved states for follow-up.
  const currentReports = reports.filter((card) => {
    if (card.label !== '已完成') return true
    const times = [Date.parse(card.reportedAt ?? ''), Date.parse(card.acceptedAt ?? '')].filter(Number.isFinite)
    return times.length > 0 && Math.min(...times) > now - 24 * 60 * 60_000
  })
  if (!directory?.connected) return currentReports
  const ids = new Set(directory.roles.map((role) => role.id))
  const byId = new Map<string, ActorCard>()
  for (const card of currentReports) {
    if (card.actorId && ids.has(card.actorId)) {
      const previous = byId.get(card.actorId)
      const priority = card.statusPriority ?? (card.active ? 3 : 0)
      const previousPriority = previous?.statusPriority ?? (previous?.active ? 3 : 0)
      if (
        !previous ||
        priority > previousPriority ||
        (priority === previousPriority &&
          (card.acceptedAt ?? '') > (previous.acceptedAt ?? ''))
      )
        byId.set(card.actorId, card)
    }
  }
  const managed = directory.roles
    .filter((role) => role.enabled)
    .map((role): ActorCard => {
      const report = byId.get(role.id)
      const work = role.work
      const running = !stale && work?.state === 'running'
      const unresolved = (report?.statusPriority ?? 0) >= 2
      const reportIsNewer = !!report &&
        Date.parse(report.acceptedAt ?? '') >= (work?.updatedAt ?? 0) * 1000
      const state =
        report &&
        (report.active || unresolved ||
          !running || (reportIsNewer && report.label === '失败'))
          ? report
          : running
          ? {
              // A dispatch can remain running while its AI is blocked; it is
              // not an AI heartbeat or proof of business progress.
              label: '等待上报',
              tone: 'neutral' as const,
              active: false,
              group: null,
            }
          : {
              label: stale ? '状态待确认' : '待上报',
              tone: 'neutral' as const,
              active: false,
              // Registry activity does not count as a received business report.
              group: null,
            }
      return {
        ...state,
        id: role.id,
        managedRoleId: role.id,
        name: roleName(role),
        active:
          state.active &&
          (!running || (work?.updatedAt ?? 0) * 1000 <= now + 300_000),
      }
    })
  return [
    ...managed,
    ...currentReports.filter((card) => card.actorId && !ids.has(card.actorId)),
  ]
}
