// Usage: node sync-execution-log.mjs [--check] <1688-root> <workstation-root> <listing-root>
import { readFileSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { stripTypeScriptTypes } from 'node:module'
const [, , ...args] = process.argv
const check = args[0] === '--check'
if (check) args.shift()
if (args.length !== 3) throw Error('Expected three checkout roots')
const input = readFileSync(new URL('./execution-log.ts', import.meta.url), 'utf8').replaceAll('\r\n', '\n')
for (const [i, dir] of args.entries()) {
  const file = join(dir, i === 2 ? 'src/execution-log.js' : 'electron/services/execution-log.ts')
  const text = i === 2 ? stripTypeScriptTypes(input, {mode: 'transform'}).replace(/[ \t]+$/gm, '').replace(/\n{3,}/g, '\n\n') : input
  if (!check) writeFileSync(file, text)
  if (readFileSync(file, 'utf8').replaceAll('\r\n', '\n') !== text) throw Error('Out of sync: ' + file)
}
