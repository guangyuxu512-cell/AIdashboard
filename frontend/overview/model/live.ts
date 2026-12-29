import type { ActorReport, Board, LoadedGroupSnapshot, TrackCard } from './contracts'
import { projectActor, latestGroupActorReports, type ActorCard, type DisplayPreference } from './display'

export const sourceForBoard = {
  operations: 'operations-center',
  library: 'product-library',
} as const

export type GroupBoard = Board & { id: keyof typeof sourceForBoard }
export function isGroupBoard(board: Board): board is GroupBoard {
  return Object.hasOwn(sourceForBoard, board.id)
}

// A new snapshot is authoritative only after every page and row count have passed validation.
export function groupChanges(next?: LoadedGroupSnapshot, previous?: LoadedGroupSnapshot) {
  const result = new Map<string, number>()
  if (
    !next ||
    !previous ||
    next.snapshot.source !== previous.snapshot.source ||
    next.snapshot.collection !== previous.snapshot.collection ||
    next.snapshot.snapshotId === previous.snapshot.snapshotId ||
    !(Date.parse(next.snapshot.observedAt) > Date.parse(previous.snapshot.observedAt))
  )
    return result
  const counts = new Map(previous.rows.map((row) => [row.id, row.productCount]))
  for (const row of next.rows) {
    const before = counts.get(row.id)
    if (before !== undefined && before !== row.productCount)
      result.set(next.snapshot.source + ':' + row.id, row.productCount - before)
  }
  return result
}

export function visibleTracks(
  board: Board,
  preference: DisplayPreference,
  changed?: (row: TrackCard) => boolean,
) {
  const pins = new Map(preference.pinned.map((id, i) => [id, i]))
  const hidden = new Set(preference.trackHidden)
  return board.trackCards
    .filter((card) => !hidden.has(card.id))
    .sort(
      (a, b) =>
        (pins.get(a.id) ?? pins.size) - (pins.get(b.id) ?? pins.size) ||
        Number(!!b.activity?.active) - Number(!!a.activity?.active) ||
        Number(!!changed?.(b)) - Number(!!changed?.(a)),
    )
}

export function linkActors(reports: ActorReport[], visible: ActorCard[], now: number, unavailable = false) {
  const byActor = new Map(
    visible
      .filter((actor) => actor.actorId && actor.source)
      .map((actor) => [actor.source + ':' + actor.actorId, actor]),
  )
  const byRole = new Map(
    visible.filter((actor) => actor.managedRoleId).map((actor) => [actor.managedRoleId, actor]),
  )
  const live = new Map<string, ActorCard[]>()
  const linked = new Set<string>()
  // Keep every active group for a multi-group AI. Never join names across systems.
  for (const { groupKey, item } of latestGroupActorReports(reports).values()) {
    const card = projectActor(item, now, unavailable)
    if (!card.active) continue
    const role = byActor.get(card.id) ?? byRole.get(card.actorId)
    if (!role) continue
    const group = live.get(groupKey) ?? []
    group.push({ ...card, name: role.name, managedRoleId: role.managedRoleId })
    live.set(groupKey, group)
    linked.add(role.id)
  }
  const rows = [...live].flatMap(([key, actors]) => actors.map((actor) => ({ key, actor })))
  return {
    live,
    rows: rows
      .concat(
        visible
          .filter((actor) => actor.acceptedAt && !linked.has(actor.id))
          .map((actor) => ({
            key: actor.groupId ? actor.source + ':' + actor.groupId : '',
            actor,
          })),
      )
      .sort(
        (a, b) =>
          Number(b.actor.active) - Number(a.actor.active) ||
          Date.parse(b.actor.acceptedAt!) - Date.parse(a.actor.acceptedAt!),
      ),
  }
}

export function groupIndex(boards: GroupBoard[]) {
  const result = new Map<string, { board: GroupBoard; card: TrackCard }>()
  for (const board of boards)
    for (const card of board.trackCards) result.set(sourceForBoard[board.id] + ':' + card.id, { board, card })
  return result
}

export function trend(values: number[] | undefined) {
  if (!values?.length || values.length < 2 || !values.some((value) => value > 0)) return ''
  let sum = 0
  const totals = values.map((value) => (sum += value))
  return [0, ...totals]
    .map(
      (n, i) =>
        (i ? 'L' : 'M') + ((i * 180) / values.length).toFixed(1) + ' ' + (58 - (n * 54) / sum).toFixed(1),
    )
    .join(' ')
}
