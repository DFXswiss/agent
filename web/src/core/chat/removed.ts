// The placeholders of removed events (owner decision of 2026-12-15, ADR-111 addendum 2026-12-15): the hub's cleanup
// class `event-contents-2026-12` removed stored tool, operation result, run and file events of before 2026-12-14 above
// today's cap, and keeps for each its place, kind, time and session (`GET /v1/scopes/{scope}/removed-events?task=`,
// 03-api.md section 4.4) – no content, no signature. The chat shows each as „Eintrag entfernt (Aufräumen 2026-12)“
// where the event stood instead of a silent gap (`timeline.ts`, `removedItem`).
//
// `loadRemoved` reads the newest page (at most `REMOVED_MAX` placeholders, the hub's largest page) once per opened chat
// and keeps it in the slice `removed`; a hub without the route, or any failure, leaves the task without placeholders –
// the chat then shows what it showed before.
import { isRecord } from '../registry';
import { setRemoved } from '../store/slices/removed';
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

/** Reads the newest placeholders of `task` in the workgroup scope `wg` into the slice `removed` (module comment). */
export async function loadRemoved(context: TasksContext, wg: string, task: string): Promise<void> {
  const generation = context.store.generation;
  const query = new URLSearchParams({ task, limit: String(REMOVED_MAX) });
  let entries: RemovedEntry[];
  try {
    entries = parseRemoved(
      await context.client.request('GET', `/v1/scopes/${encodeURIComponent(wg)}/removed-events?${query.toString()}`),
    );
  } catch {
    return;
  }
  if (context.store.generation !== generation) return;
  setRemoved(context.store, task, entries);
}
