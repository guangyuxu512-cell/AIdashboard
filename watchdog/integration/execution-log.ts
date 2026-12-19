// Source: AIdashboard/watchdog/integration/execution-log.ts. Sync with sync-execution-log.mjs.
import { randomUUID } from 'node:crypto'
import { readFileSync, mkdirSync } from 'node:fs'
import { join } from 'node:path'

type Source = 'workstation' | 'sourcing-1688' | 'listing-tool'
type Step = 'search' | 'detail' | 'shipping' | 'session' | 'receipt' | 'image' | 'submit' |
  'listing' | 'selection' | 'marketing' | 'precheck' | 'products' | 'skill'
type Outcome = 'start' | 'ok' | 'failed' | 'pending' | 'retry' | 'ack' | 'expired' | 'verify'
type Reason = 'network' | 'missing_data' | 'rejected' | 'rule' | 'conflict' | 'system' |
  'expired' | 'verify' | 'unconfirmed' | 'throttled'
export type LogContext = {
  taskId?: string; attemptId?: string; windowId?: string; shopId?: string
  productId?: string; attempt?: number; ledgerTaskId?: string
}
type Database = {
  exec(sql: string): void
  prepare(sql: string): { run(...params: unknown[]): unknown; get(): Record<string, number> }
  close(): void
}

function uuid(value?: string) {
  if (!value || !/^(?:[a-f0-9]{32}|[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12})$/i.test(value)) return
  return value.toLowerCase().replace(/^(.{8})(.{4})(.{4})(.{4})(.{12})$/, '$1-$2-$3-$4-$5')
}

// No credentials or business payloads. The guard creates the route after an authenticated heartbeat.
export function executionLog(source: Source, step: Step, outcome: Outcome, context: LogContext = {}, reason?: Reason) {
  let db: Database | undefined
  try {
    const env = process.env
    if (!env.SIYU_GUARD_DATA_ROOT && (!process.versions.electron || !env.LOCALAPPDATA)) return false
    const root = env.SIYU_GUARD_DATA_ROOT || join(env.LOCALAPPDATA!, 'SiyuWatchdog')
    const dir = join(root, 'execution-v1')
    const route = JSON.parse(readFileSync(join(dir, 'route.json'), 'utf8'))
    const device = uuid(route.deviceId)
    if (!device || route.version !== 1) return false
    const eventId = randomUUID()
    const productId = String(context.productId || '')
    const shopId = String(context.shopId || '')
    const level = outcome === 'failed' ? 'error' :
      ['pending', 'retry', 'verify', 'expired'].includes(outcome) ? 'warning' : 'info'
    const payload = JSON.stringify({
      schemaVersion: '1.0', category: 'runtime', eventId, source, step, level,
      eventType: 'execution.' + outcome, occurredAt: new Date().toISOString(), reason,
      taskId: uuid(context.taskId), attemptId: uuid(context.attemptId), ledgerTaskId: uuid(context.ledgerTaskId),
      windowId: uuid(context.windowId)?.replaceAll('-', ''),
      attempt: Number.isSafeInteger(context.attempt) && context.attempt! > 0 ? context.attempt : undefined,
      shopId: /^[1-9][0-9]{0,31}$/.test(shopId) ? shopId : undefined,
      ...(/^(?:[a-zA-Z][a-zA-Z0-9_-]{1,63}:)?[0-9]{8,64}$/.test(productId)
        ? { objectType: 'product', objectId: productId } : {}),
    })
    const { DatabaseSync } = (process as unknown as {
      getBuiltinModule(name: string): { DatabaseSync: new(path: string) => Database }
    }).getBuiltinModule('node:sqlite')
    const folder = join(dir, device)
    mkdirSync(folder, { recursive: true })
    db = new DatabaseSync(join(folder, source + '-logs-v1.sqlite3'))
    // Same v1 format as LogBuffer. A short lock or a full disk never blocks a business retry.
    db.exec('PRAGMA busy_timeout=10; BEGIN IMMEDIATE')
    const version = db.prepare('PRAGMA user_version').get().user_version
    if (version === 0) {
      db.exec('CREATE TABLE pending (id TEXT PRIMARY KEY, payload TEXT NOT NULL, priority INTEGER NOT NULL,' +
        'due INTEGER DEFAULT 0, failures INTEGER DEFAULT 0, blocked INTEGER DEFAULT 0);' +
        'CREATE INDEX due_logs ON pending(blocked,due); PRAGMA user_version=1')
    } else if (version !== 1) return false
    if (db.prepare('SELECT count(*) AS n FROM pending').get().n >= 10000) {
      const row = db.prepare('SELECT rowid FROM pending WHERE priority=0 AND blocked=0 ORDER BY rowid LIMIT 1').get()
      if (!row) return false
      db.prepare('DELETE FROM pending WHERE rowid=?').run(row.rowid)
    }
    db.prepare('INSERT INTO pending(id,payload,priority) VALUES(?,?,?)').run(eventId, payload, level === 'info' ? 0 : 1)
    db.exec('COMMIT')
    return true
  } catch {
    return false
  } finally {
    try { db?.close() } catch { /* independent spool */ }
  }
}
