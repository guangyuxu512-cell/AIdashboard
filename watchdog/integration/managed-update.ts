// Canonical source: AIdashboard/watchdog/integration/managed-update.ts
import { randomUUID } from 'node:crypto'
import { lstat, readFile, rename, unlink, writeFile } from 'node:fs/promises'
import { isAbsolute, join, resolve } from 'node:path'
import { setTimeout as delay } from 'node:timers/promises'
import type { SignedUpdate } from './update-package'

type Product = 'sourcing' | 'workstation'
type Grant = { pid: number; exe: string; until: number; envelope: SignedUpdate; permit?: string }
type Selection = { version: 1; mode: 'local' | 'managed' | 'off'; device: string; revision: number; offer?: Grant }

export function guardRoot(): string | undefined {
  if (process.env.SIYU_GUARD_DATA_ROOT) return process.env.SIYU_GUARD_DATA_ROOT
  return process.env.LOCALAPPDATA && join(process.env.LOCALAPPDATA, 'SiyuWatchdog')
}

// A missing selection is the legacy channel. A missing approval, damaged selection
// or switched-off client must never fall through to the legacy network updater.
export class ManagedUpdate {
  private readonly started = Date.now() / 1000 - process.uptime()
  constructor(private product: Product, private userData: string, private exe: string,
    private appVersion: string, private root = guardRoot()) {}

  private async selection(): Promise<Selection | undefined> {
    if (!this.root) return
    const file = join(this.root, 'managed-' + this.product + '.json')
    const info = await lstat(file).catch((error: NodeJS.ErrnoException) => {
      if (error.code !== 'ENOENT') throw error
    })
    if (!info) return
    if (!info.isFile() || info.size > 131072) throw new Error('UPDATE_SELECTION_INVALID')
    const value = JSON.parse(await readFile(file, 'utf8')) as Selection
    if (value.version !== 1 || !Number.isSafeInteger(value.revision) || !value.device ||
        !['managed', 'local', 'off'].includes(value.mode)) throw new Error('UPDATE_SELECTION_INVALID')
    return value.mode === 'local' ? undefined : value
  }

  async local(): Promise<boolean> { return !(await this.selection()) }

  private async report(idle: boolean, request?: { nonce: string; digest: string; revision: number; device: string }) {
    const target = join(this.userData, 'watchdog-client.json')
    const temp = target + '.' + randomUUID() + '.tmp'
    try {
      await writeFile(temp, JSON.stringify({ version: 1, product: this.product, appVersion: this.appVersion,
        processId: process.pid, processStartedAt: this.started, executablePath: this.exe,
        idle, observedAt: Date.now(), request }), { flag: 'wx', mode: 0o600 })
      // A concurrent Windows reader can briefly deny replacement. Retry the
      // same complete file, never the update request or the application exit.
      for (let attempt = 0; ; attempt++) {
        try { await rename(temp, target); break }
        catch (error) {
          const code = (error as NodeJS.ErrnoException).code
          if (attempt >= 3 || !['EPERM', 'EBUSY', 'EACCES'].includes(code ?? '')) throw error
          await delay(20 * (attempt + 1))
        }
      }
    } catch (error) {
      await unlink(temp).catch(() => undefined)
      throw error
    }
  }

  async offer(idle: boolean) {
    const selected = await this.selection()
    if (!selected) return undefined
    if (selected.mode === 'off') return null
    await this.report(idle)
    const offer = selected.offer
    const mine = (value?: Grant) => value && value.pid === process.pid && isAbsolute(value.exe) &&
      resolve(value.exe).toLowerCase() === resolve(this.exe).toLowerCase() &&
      Number.isFinite(value.until) && value.until * 1000 > Date.now() && value.until * 1000 <= Date.now() + 900000
    if (!idle || !offer || !mine(offer)) return null
    const nonce = randomUUID()
    const accepted = async () => {
      const current = await this.selection()
      const next = current?.offer
      if (current?.mode !== 'managed' || current.revision !== selected.revision || current.device !== selected.device ||
          !next || !mine(next) || next.envelope.manifest !== offer.envelope.manifest ||
          next.envelope.signature !== offer.envelope.signature) return 'revoked'
      return next.permit === nonce ? 'approved' : 'waiting'
    }
    return {
      envelope: offer.envelope,
      connection: { archive: join(this.root!, this.product + '-update.zip') },
      allowed: async () => await accepted() === 'approved',
      confirm: async (digest: string, signal: AbortSignal) => {
        // Require a fresh device plan AFTER local staging. No jobs are paused while waiting.
        await this.report(true, { nonce, digest, revision: selected.revision, device: selected.device })
        const deadline = Date.now() + 45000
        while (!signal.aborted && Date.now() < deadline) {
          const state = await accepted()
          if (state !== 'waiting') return state === 'approved'
          await delay(500, undefined, { signal })
        }
        return false
      },
    }
  }
}
