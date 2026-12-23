// The sealed halves of the records of a pull request and the texts of the to-dos of a task
// (docs/platform/pull-request-records.md, "What a record is", "The to-do list of a task"): each is an event of the
// workgroup whose `ref` is the row's ID, as a milestone's checklist item is kept (`core/milestones/sealed.ts`, the
// twin of this module). The hub stores the events and never opens them; it hands the newest one of each row back with
// its answers (`texts`, by the row's ID), and the browser opens them here.
//
// - `pull.record` (`ref` = the record): the summary and each finding with its file, line and words, written by the
//   session that gave the record. A record of the hub (`closing`, `notice`) has none.
// - `task.todo` (`ref` = the to-do): the words of one to-do; a person seals it here when adding one in the web client
//   (`sealTodo`), sealed under the key of the task's workgroup and sent with the request that writes the to-do.
//
// `openRecord` and `openTodo` open one event the way the event reader opens a streamed one (04-crypto.md section 5.12):
// the reader checks it against the verified log, the header must name the kind and the `ref` it was handed for and a
// workgroup scope (the one asked for, when the page knows it), and the key of its epoch opens it. Anything else - no
// log, no key, a refused check, a body of another form - is null: the page then says that the text cannot be opened
// here, never an ID. Nothing is kept: every load opens what its answer holds.
import { b64uDecode } from '../encoding/b64u';
import { fromUtf8 } from '../encoding/bytes';
import { bodyJson } from '../encoding/json';
import { formatTime } from '../encoding/time';
import { uuid7 } from '../encoding/ids';
import { newHeader, openEvent, sealEvent } from '../crypto/event';
import { checkEvent } from '../log/events';
import { excludedFor } from '../log/platform';
import { epochKey, WG } from '../log/state';
import { isRecord } from '../registry';
import { orgEntry } from '../store/slices/orgs';
import type { Store } from '../store/store';
import { authorsOf } from '../support/names';
import type { TasksContext } from '../tasks/pull';
import { SendError } from '../tasks/send';

/** The kind of the sealed half of a record. */
export const PULL_RECORD = 'pull.record';
/** The kind of the text of a to-do. */
export const TASK_TODO = 'task.todo';

/** The most characters of a to-do's text; a summary and a finding's words are bounded by their writer. */
export const TODO_MAX = 300;
/** The most characters of a text the page shows of a record (a summary, a finding's words). */
const TEXT_MAX = 20_000;

/** A finding's words as its record's sealed half holds them. */
export interface FindingText {
  readonly file: string | null;
  readonly line: number | null;
  readonly text: string;
}

/** The sealed half of a record. */
export interface RecordText {
  readonly summary: string | null;
  /** By the finding's position. */
  readonly findings: ReadonlyMap<number, FindingText>;
}

/** A to-do's text of 1-300 characters. */
export const todoValid = (value: string): boolean => value.trim() !== '' && [...value].length <= TODO_MAX;

function fail(code: string): never {
  throw new SendError(code);
}

/** The text of the to-do `todo` of a task of the workgroup `wg`, sealed for the request that adds it (module
 *  comment). */
export async function sealTodo(context: TasksContext, org: string, wg: string, todo: string, text: string) {
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) fail('unauthorized');
  const blocked = orgEntry(context.store.getState().orgs, org).blocked;
  if (blocked !== null) fail(blocked.code);
  const lookup = () => {
    const entry = orgEntry(context.store.getState().orgs, org);
    const log = entry.log ?? fail('log_empty');
    const epoch = log.state.epoch(WG, wg);
    const key = entry.keys.get(epochKey(WG, wg, epoch));
    return key === undefined ? null : { log, epoch, key };
  };
  let found = lookup();
  if (found === null) {
    // the key of the current epoch is not in memory yet: ask the log job once
    await context.refreshLog(org);
    found = lookup() ?? fail('epoch_stale');
  }
  const now = context.now();
  const header = newHeader({
    id: uuid7(now),
    org,
    scope: WG,
    scope_id: wg,
    wg,
    epoch: found.epoch,
    author: userId,
    kind: TASK_TODO,
    ts: formatTime(now),
    lh: found.log.head.seq,
    ref: todo,
  });
  return sealEvent(found.key, header, bodyJson({ text }), identity.sig.privateKey);
}

/** The body of one event of an answer (module comment), or null. `wg` null: the workgroup the header names. */
async function open(store: Store, org: string, wg: string | null, kind: string, ref: string, raw: unknown) {
  if (raw === undefined || raw === null) return null;
  // the hub may hand the event itself or a stored entry around it (`{scope_seq, received_at, event}`)
  const event = isRecord(raw) && isRecord(raw.event) ? raw.event : raw;
  const state = store.getState();
  const entry = orgEntry(state.orgs, org);
  if (entry.log === null || entry.blocked !== null) return null;
  try {
    const platform = state.orgs.platform?.state ?? null;
    const found = await checkEvent(event, entry.log, {
      excluded: excludedFor(platform, entry.log.state),
      support: authorsOf(platform),
    });
    const { header } = found;
    if (header.kind !== kind || header.ref !== ref || header.scope !== WG || typeof header.scope_id !== 'string') {
      return null;
    }
    if (wg !== null && header.scope_id !== wg) return null;
    const key = entry.keys.get(epochKey(WG, header.scope_id, header.epoch as number));
    if (key === undefined) return null;
    const body: unknown = JSON.parse(fromUtf8(await openEvent(key, event, b64uDecode(found.authorSig))));
    return isRecord(body) ? body : null;
  } catch {
    return null;
  }
}

const text = (value: unknown): string | null =>
  typeof value === 'string' && value.trim() !== '' ? value.slice(0, TEXT_MAX) : null;

function findingText(value: unknown): readonly [number, FindingText] | null {
  if (!isRecord(value) || !Number.isSafeInteger(value.position)) return null;
  const words = text(value.text);
  if (words === null) return null;
  const line = Number.isSafeInteger(value.line) && (value.line as number) > 0 ? (value.line as number) : null;
  return [value.position as number, { file: text(value.file), line, text: words }];
}

/** The sealed half of the record `record` (module comment), null when it does not open. */
export async function openRecord(
  store: Store,
  org: string,
  wg: string | null,
  record: string,
  raw: unknown,
): Promise<RecordText | null> {
  const body = await open(store, org, wg, PULL_RECORD, record, raw);
  if (body === null) return null;
  const findings = new Map<number, FindingText>();
  if (Array.isArray(body.findings)) {
    for (const item of body.findings) {
      const found = findingText(item);
      if (found !== null && !findings.has(found[0])) findings.set(found[0], found[1]);
    }
  }
  return { summary: text(body.summary), findings };
}

/** The text of the to-do `todo` (module comment), null when it does not open. */
export async function openTodo(
  store: Store,
  org: string,
  wg: string | null,
  todo: string,
  raw: unknown,
): Promise<string | null> {
  const body = await open(store, org, wg, TASK_TODO, todo, raw);
  return body === null ? null : text(body.text);
}
