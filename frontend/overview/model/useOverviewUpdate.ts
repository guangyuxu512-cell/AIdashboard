import { useIntervalFn } from '@vueuse/core'
import { onScopeDispose } from 'vue'

import { readOverviewRelease } from './release-manifest'

const checkInterval = 60_000
const requestTimeout = 15_000
const reloadCooldown = 180_000
const historyLimit = 12
const historyKey = 'mirageagent.release-attempts.v1'

interface ReleaseAttempt {
  from: string
  to: string
  at: number
}

function readAttempts(): ReleaseAttempt[] {
  const saved = sessionStorage.getItem(historyKey)
  if (!saved) return []
  try {
    const history: unknown = JSON.parse(saved)
    if (!Array.isArray(history)) return []
    return history.filter((item) =>
      item && typeof item.from === 'string' && typeof item.to === 'string' && Number.isFinite(item.at),
    ).slice(-historyLimit)
  } catch {
    return []
  }
}

function sameReleasePair(attempt: ReleaseAttempt, from: string, to: string): boolean {
  return (attempt.from === from && attempt.to === to) || (attempt.from === to && attempt.to === from)
}

function contentType(response: Response) {
  return response.headers.get('content-type')?.split(';')[0]?.trim().toLowerCase()
}

export function useOverviewUpdate(canReload: () => boolean) {
  const current = readOverviewRelease(document)
  if (!current) return

  const entry = new URL(window.location.href)
  entry.hash = ''
  let pending: AbortController | undefined
  let observed: string | undefined
  onScopeDispose(() => pending?.abort())

  useIntervalFn(async () => {
    if (pending || !canReload()) return
    const controller = new AbortController()
    pending = controller
    const timeout = window.setTimeout(() => controller.abort(), requestTimeout)
    const options = {
      cache: 'no-store',
      credentials: 'same-origin',
      redirect: 'error',
      signal: controller.signal,
    } as const

    try {
      const response = await fetch(entry, options)
      const next = response.ok && contentType(response) === 'text/html'
        ? readOverviewRelease(new DOMParser().parseFromString(await response.text(), 'text/html'))
        : undefined
      const previous = observed
      observed = next?.id
      if (!next || next.id === current.id || next.id !== previous) return

      const attempts = readAttempts()
      const betweenVersions = (attempt: ReleaseAttempt) => sameReleasePair(attempt, current.id, next.id)
      const now = Date.now()
      if (attempts.some((attempt) =>
        betweenVersions(attempt) && Math.abs(now - attempt.at) < reloadCooldown,
      ))
        return

      const available = await Promise.all(next.assets.map(async (path) => {
        const asset = await fetch(new URL(path, entry), { ...options, method: 'HEAD' })
        const type = contentType(asset)
        return asset.ok && (path.endsWith('.css')
          ? type === 'text/css'
          : type === 'text/javascript' || type === 'application/javascript')
      }))
      if (controller.signal.aborted || !canReload() || !available.every(Boolean)) return

      // Persist a bidirectional guard before navigation, including when navigation serves the old HTML.
      const latest = [
        ...attempts.filter((attempt) => !betweenVersions(attempt)),
        { from: current.id, to: next.id, at: Date.now() },
      ].slice(-historyLimit)
      sessionStorage.setItem(historyKey, JSON.stringify(latest))
      window.location.reload()
    } catch {
      // A failed check keeps the current board mounted. The next interval can try again.
      observed = undefined
    } finally {
      window.clearTimeout(timeout)
      controller.abort()
      pending = undefined
    }
  }, checkInterval)
}
