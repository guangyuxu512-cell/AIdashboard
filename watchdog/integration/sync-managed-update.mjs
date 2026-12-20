// node sync-managed-update.mjs [--check] <1688 checkout> <workstation checkout>
import { readFileSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
const args = process.argv.slice(2)
const check = args[0] === '--check'
if (check) args.shift()
if (args.length !== 2) throw Error('Supply both client roots')
const read = path => readFileSync(path, 'utf8').replaceAll('\r\n', '\n')
const input = read(new URL('./managed-update.ts', import.meta.url))
for (const dir of args) {
  const file = join(dir, 'electron/services/managed-update.ts')
  if (!check) writeFileSync(file, input)
  if (read(file) !== input) throw Error('Out of sync: ' + file)
}
