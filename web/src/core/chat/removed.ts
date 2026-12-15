// The placeholders of removed events (owner decision of 2026-12-15, ADR-111 addendum 2026-12-15 on event contents): the hub's cleanup
// class `event-contents-2026-12` removed stored tool, operation result, run and file events of before 2026-12-14 above
// today's cap, and keeps for each its place, kind, time and session (`GET /v1/scopes/{scope}/removed-events?task=`,
// 03-api.md section 4.4) – no content, no signature. The chat shows each as „Eintrag entfernt (Aufräumen 2026-12)“
// where the event stood instead of a silent gap (`timeline.ts`, `removedItem`).
//
// `loadRemoved` reads every placeholder of the task when a chat opens and again with every refresh of the chat (after
// the live channel's `resync`, `actions.ts` `openChat`) - pages of at most `REMOVED_MAX` (the hub's largest page),
// newest first, following `next_before` until the hub names none - and keeps them in the slice `removed`; a hub without
// the route, or any failure, drops what the slice held of the task (no old copy stands for the hub's state), and the
// chat then shows its events without placeholders.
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

/** Reads every placeholder of `task` in the workgroup scope `wg`, newest page first and then each older page while the
 *  hub names `next_before`, into the slice `removed` (module comment). A page that fails drops the task's entry; a
 *  store that was reset (sign-out) meanwhile gets nothing. */
export async function loadRemoved(context: TasksContext, wg: string, task: string): Promise<void> {
  const generation = context.store.generation;
  const entries: RemovedEntry[] = [];
  let before: number | null = null;
  try {
    do {
      const query = new URLSearchParams({ task, limit: String(REMOVED_MAX) });
      if (before !== null) query.set('before', String(before));
      const answer = await context.client.request(
        'GET',
        `/v1/scopes/${encodeURIComponent(wg)}/removed-events?${query.toString()}`,
      );
      if (context.store.generation !== generation) return;
      entries.push(...parseRemoved(answer));
      before = nextBefore(answer, before);
    } while (before !== null);
  } catch {
    if (context.store.generation === generation) clearRemoved(context.store, task);
    return;
  }
  setRemoved(context.store, task, entries);
}
