// The placeholders of removed events (owner decision of 2026-12-15, ADR-111 addendum 2026-12-15 on event contents): the hub's cleanup
// class `event-contents-2026-12` removed stored tool, operation result, run and file events of before 2026-12-14 above
// today's cap, and keeps for each its place, kind, time and session (`GET /v1/scopes/{scope}/removed-events?task=`,
// 03-api.md section 4.4) – no content, no signature. The chat shows each as „Eintrag entfernt (Aufräumen 2026-12)“
// where the event stood instead of a silent gap (`timeline.ts`, `removedItem`).
//
// Like the chat's events (ADR-086 section 1), the placeholders are read only for the range the chat shows, never every
// page in a loop: `loadRemoved` reads the task's placeholders at or above the chat's floor (`boundaryOf` of its page,
// the oldest event seq it shows) when a chat opens and again with every refresh of the chat (after the live channel's
// `resync`, `actions.ts` `openChat`) - pages of at most `REMOVED_MAX` (the hub's largest page), newest first, following
// `next_before` only while it lies above the floor - and keeps them in the slice `removed`. When "Earlier" lowers the
// floor, `loadRemovedBelow` reads the range between the old and the new floor and adds it. The reads of one task run
// one after another, so a read for a higher floor never overwrites a range added below it. A hub without the route, or
// any failure, drops what the slice held of the task (no old copy stands for the hub's state), and the chat then shows
// its events without placeholders.
import { isRecord } from '../registry';
import { clearRemoved, setRemoved } from '../store/slices/removed';
import type { TasksContext } from '../tasks/pull';

export const REMOVED_MAX = 1000;
/** The only reason the hub gives (`hub.event_removed.reason`). */
export const CLEANUP_2026_12 = 'cleanup-2026-12';

export interface RemovedEntry {
  readonly scopeSeq: number;
  readonly kind: string;
  readonly ts: string;
  readonly session: string | null;
  readonly reason: string;
}

const isText = (value: unknown): value is string => typeof value === 'string' && value !== '';

/** One placeholder of the answer, or null when it is not one. */
export function parseRemovedEntry(value: unknown): RemovedEntry | null {
  if (!isRecord(value)) return null;
  const { scope_seq: seq, kind, ts, session, reason } = value;
  if (!Number.isSafeInteger(seq) || (seq as number) < 1 || !isText(kind) || !isText(ts) || !isText(reason)) return null;
  if (session !== null && !isText(session)) return null;
  return { scopeSeq: seq as number, kind, ts, session, reason };
}

/** The placeholders of an answer of the route (unknown items left out). */
export function parseRemoved(answer: unknown): RemovedEntry[] {
  if (!isRecord(answer) || !Array.isArray(answer.removed)) return [];
  return answer.removed.map(parseRemovedEntry).filter((entry): entry is RemovedEntry => entry !== null);
}

/** The `next_before` of an answer: a seq below `before` (null when nothing older is left or the answer names none). */
export function nextBefore(answer: unknown, before: number | null): number | null {
  if (!isRecord(answer)) return null;
  const next = answer.next_before;
  if (!Number.isSafeInteger(next) || (next as number) < 1) return null;
  // a hub that names no seq below the last `before` would page for ever: stop there
  return before === null || (next as number) < before ? (next as number) : null;
}

/** The placeholders of `task` below `from` (null: from the newest) down to `floor`, newest page first; a page is read
 *  only while the hub's `next_before` lies above the floor (older placeholders are below it). Null when the store left
 *  `generation` (a sign-out) meanwhile; a failed page throws. */
async function readRange(
  context: TasksContext,
  generation: number,
  wg: string,
  task: string,
  from: number | null,
  floor: number,
): Promise<RemovedEntry[] | null> {
  const entries: RemovedEntry[] = [];
  let before = from;
  do {
    const query = new URLSearchParams({ task, limit: String(REMOVED_MAX) });
    if (before !== null) query.set('before', String(before));
    const answer = await context.client.request(
      'GET',
      `/v1/scopes/${encodeURIComponent(wg)}/removed-events?${query.toString()}`,
    );
    if (context.store.generation !== generation) return null;
    entries.push(...parseRemoved(answer).filter((entry) => entry.scopeSeq >= floor));
    before = nextBefore(answer, before);
  } while (before !== null && before > floor);
  return entries;
}

const chains = new WeakMap<object, Map<string, Promise<void>>>();

/** Runs the placeholder reads of one task one after another (per store): a read started for a higher floor never
 *  writes after the range "Earlier" added below it, so no shown placeholder is lost (`work` never rejects). A read
 *  whose store left `generation` (the one of its call) while it waited is skipped: it sends nothing and writes nothing
 *  (`Store.reset` keeps the store object). */
function serial(context: TasksContext, task: string, generation: number, work: () => Promise<void>): Promise<void> {
  const map = chains.get(context.store) ?? new Map<string, Promise<void>>();
  chains.set(context.store, map);
  const run = (map.get(task) ?? Promise.resolve()).then(() =>
    context.store.generation === generation ? work() : undefined,
  );
  map.set(task, run);
  void run.then(() => {
    if (map.get(task) === run) map.delete(task);
  });
  return run;
}

/** Replaces the slice's entry of `task` with the placeholders at or above `floor`. */
async function replace(
  context: TasksContext,
  generation: number,
  wg: string,
  task: string,
  floor: number,
): Promise<void> {
  try {
    const entries = await readRange(context, generation, wg, task, null, floor);
    if (entries !== null) setRemoved(context.store, task, entries);
  } catch {
    if (context.store.generation === generation) clearRemoved(context.store, task);
  }
}

/** Adds the placeholders below `above` down to `floor` to the slice's entry of `task` (without one: `replace`). */
async function add(
  context: TasksContext,
  generation: number,
  wg: string,
  task: string,
  above: number,
  floor: number,
): Promise<void> {
  if (context.store.getState().removed.byTask[task] === undefined) {
    return replace(context, generation, wg, task, floor);
  }
  try {
    const entries = await readRange(context, generation, wg, task, above, floor);
    const known = context.store.getState().removed.byTask[task];
    // an entry dropped meanwhile (a sign-out) is not rebuilt from this range alone
    if (entries !== null && known !== undefined) setRemoved(context.store, task, [...known, ...entries]);
  } catch {
    if (context.store.generation === generation) clearRemoved(context.store, task);
  }
}

/** Reads the placeholders of `task` in the workgroup scope `wg` at or above `floor` (the chat's floor; 0: the chat shows
 *  every event) into the slice `removed`, replacing what it held (module comment), after the task's earlier reads. A
 *  page that fails drops the task's entry; a store that was reset (sign-out) meanwhile gets nothing. */
export function loadRemoved(context: TasksContext, wg: string, task: string, floor = 0): Promise<void> {
  const generation = context.store.generation;
  return serial(context, task, generation, () => replace(context, generation, wg, task, floor));
}

/** "Earlier" lowered the chat's floor from `above` to `floor`: after the task's earlier reads, reads the placeholders of
 *  that range and adds them to the ones the slice holds of `task`. Without an entry then (none read yet, or the last
 *  read failed) the whole shown range is read; a failure drops the task's entry, as for `loadRemoved`. */
export function loadRemovedBelow(
  context: TasksContext,
  wg: string,
  task: string,
  above: number,
  floor: number,
): Promise<void> {
  if (floor >= above) return Promise.resolve();
  const generation = context.store.generation;
  return serial(context, task, generation, () => add(context, generation, wg, task, above, floor));
}
