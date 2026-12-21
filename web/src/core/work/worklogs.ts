// Time logging and estimates of a task in the web client (ADR-906 section 9; the hub of WM-16b, the page of WM-17).
//
// - **The figures are the hub's** (invariant 7): `task_row.time {original, remaining, spent}` and, in the per-reader
//   object, `time_children` and `time_total`; the client adds nothing up. Units are presentation: the hub holds seconds,
//   the client writes and reads `2w 3d 4h 30m` with a day of 8 hours and a week of 5 days, as the agent tool does.
// - **A log is never changed and never deleted.** The list (`GET /v1/tasks/{task}/worklogs`) holds every log, live,
//   voided and replaced, newest first; a correction is a new log that names the log it replaces (`replaces_id`), which
//   the hub voids in the same transaction; a void sets `voided_at`. The client shows each as the hub answers it.
// - **The note is sealed** (`task.worklog`, workgroup scope, `ref` the log's ID; ADR-046): the hub never sees it. It is
//   written after the hub accepted the log, so a refused log leaves no note; the newest verified event of a log's ID is
//   its note.
import { uuid7 } from '../encoding/ids';
import { parseTime } from '../encoding/time';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { type EventEntry, type ScopeEvents } from '../store/slices/events';
import { putTasks, type TaskRow, isTaskRow } from '../store/slices/tasks';
import type { StoreState } from '../store/store';
import { NEWEST, PAGE_MAX } from '../net/pages';
import { postEvent, readEvents } from '../tasks/org-events';
import type { TasksContext } from '../tasks/pull';
import { sealWg } from '../tasks/send';
import { TASK_WORKLOG } from './kinds';

/** `task_time` of the contracts: the two estimates (null: none) and the time spent, in seconds. */
export interface TaskTime {
  readonly original: number | null;
  readonly remaining: number | null;
  readonly spent: number;
}

/** `work_log` of the contracts. */
export interface WorkLog {
  readonly worklog_id: string;
  readonly user_id: string;
  readonly started_at: string;
  readonly seconds: number;
  readonly created_at: string;
  readonly created_by: string;
  readonly voided_at: string | null;
  readonly voided_by: string | null;
  readonly replaces_id: string | null;
}

/** The bounds of the hub (`agent_hub.worklogs.store`; `common.json` `work_seconds` and `estimate_seconds`). */
export const LOG_MIN = 60;
export const LOG_MAX = 604800;
export const ESTIMATE_MAX = 999999999;
/** The longest note (`body_task_worklog`). */
export const NOTE_MAX = 500;
/** The largest page of the list (`task-worklogs.request.json`). */
export const WORKLOGS_PAGE_MAX = 200;
/** How many logs the task page shows (calm pages C3): the full list is its sub-page. */
export const WORKLOGS_SHOWN = 5;

const isSeconds = (value: unknown, max: number): value is number =>
  Number.isSafeInteger(value) && (value as number) >= 0 && (value as number) <= max;
const isText = (value: unknown): value is string => typeof value === 'string' && value !== '';
const isTextOrNull = (value: unknown): value is string | null => value === null || isText(value);

/** `task_time` in its form, else null. */
export function parseTaskTime(value: unknown): TaskTime | null {
  if (!isRecord(value)) return null;
  const { original, remaining, spent } = value;
  const estimate = (item: unknown) => item === null || isSeconds(item, ESTIMATE_MAX);
  if (!estimate(original) || !estimate(remaining) || !Number.isSafeInteger(spent) || (spent as number) < 0) return null;
  return { original: original as number | null, remaining: remaining as number | null, spent: spent as number };
}

/** `task_time_sums` of the per-reader object (sums up to 2^53 - 1), else null. */
export function parseSums(value: unknown): TaskTime | null {
  if (!isRecord(value)) return null;
  const { original, remaining, spent } = value;
  const sum = (item: unknown) => item === null || (Number.isSafeInteger(item) && (item as number) >= 0);
  if (!sum(original) || !sum(remaining) || !Number.isSafeInteger(spent) || (spent as number) < 0) return null;
  return { original: original as number | null, remaining: remaining as number | null, spent: spent as number };
}

/** The time of a task row (`task_row.time`), null where the hub sends none (switch off, an older hub). */
export const rowTime = (row: TaskRow): TaskTime | null => parseTaskTime((row as { time?: unknown }).time);

/** `work_log` in its form. */
export function isWorkLog(value: unknown): value is WorkLog {
  return (
    isRecord(value) &&
    // the log's ID is a UUID (`common.json` `uuid`): the page names a row by it in a selector
    typeof value.worklog_id === 'string' &&
    /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(value.worklog_id) &&
    isText(value.user_id) &&
    isText(value.started_at) &&
    Number.isSafeInteger(value.seconds) &&
    (value.seconds as number) >= LOG_MIN &&
    (value.seconds as number) <= LOG_MAX &&
    isText(value.created_at) &&
    isText(value.created_by) &&
    isTextOrNull(value.voided_at) &&
    isTextOrNull(value.voided_by) &&
    isTextOrNull(value.replaces_id)
  );
}

/** One page of the list: the logs newest first, the cursor of the next page and the task's time. */
export interface WorkLogPage {
  readonly logs: readonly WorkLog[];
  readonly next: string | null;
  readonly time: TaskTime;
}

/** A page of `GET /v1/tasks/{task}/worklogs` in its form, else null. */
export function parseWorkLogPage(body: unknown): WorkLogPage | null {
  if (!isRecord(body) || !Array.isArray(body.worklogs) || body.worklogs.length > WORKLOGS_PAGE_MAX) return null;
  if (!body.worklogs.every(isWorkLog) || !isTextOrNull(body.next_before)) return null;
  const time = parseTaskTime(body.time);
  if (time === null) return null;
  return { logs: body.worklogs, next: body.next_before, time };
}

/** Reads a page of the logs of `task` (module comment). */
export async function loadWorkLogs(
  context: Pick<TasksContext, 'client'>,
  task: string,
  before: string | null,
  limit: number,
): Promise<WorkLogPage> {
  const query = new URLSearchParams({ limit: String(limit), ...(before !== null && { before }) });
  const body = await context.client.request('GET', `/v1/tasks/${encodeURIComponent(task)}/worklogs?${query}`);
  const page = parseWorkLogPage(body);
  if (page === null) throw new HubError('unavailable', 200);
  return page;
}

/** What a log does to the remaining estimate (`worklog_adjust`). */
export type Adjust = 'auto' | 'set' | 'leave';

/** A log the person enters: when, how long, the note (empty: none) and the remaining estimate. */
export interface LogInput {
  readonly startedAt: number;
  readonly seconds: number;
  readonly note: string;
  readonly adjust: Adjust;
  /** The new remaining estimate with `adjust` `set`. */
  readonly remaining?: number;
  /** The log this one replaces (an edit); the hub voids it in the same transaction. */
  readonly replaces?: string;
  /** The person of the log; absent: the writer, or the person of the replaced log for an edit (the hub's rule). */
  readonly userId?: string;
}

/** Why a log cannot be sent as entered (the form says it before anything is sent). */
export type LogProblem = 'seconds' | 'started' | 'note' | 'remaining';

/** The first problem of `input`, null when the hub may take it. */
export function logProblem(input: LogInput): LogProblem | null {
  if (!Number.isSafeInteger(input.seconds) || input.seconds < LOG_MIN || input.seconds > LOG_MAX) return 'seconds';
  const year = new Date(input.startedAt).getUTCFullYear();
  if (!Number.isFinite(input.startedAt) || year < 1900 || year > 2999) return 'started';
  if ([...input.note].length > NOTE_MAX) return 'note';
  if (input.adjust === 'set' && !isSeconds(input.remaining, ESTIMATE_MAX)) return 'remaining';
  return null;
}

/**
 * The remaining estimate a new log `input` leaves on a task whose time was `before` - the hub's rule (`_remaining` of
 * `worklogs/store.py`): `set` its value; `leave` the one before; `auto` the remaining estimate (else the original one)
 * lowered by the logged seconds - by the difference to `replaced`, the seconds of the log a correction replaces -,
 * within 0 and `ESTIMATE_MAX`, none while the task has neither estimate. A repetition of a stored log changes nothing,
 * so where the hub's answer differs, the log was stored by an earlier send (`LogForm`).
 */
export function remainingAfter(before: TaskTime, input: LogInput, replaced: number): number | null {
  if (input.adjust === 'set') return input.remaining!;
  if (input.adjust === 'leave') return before.remaining;
  const start = before.remaining ?? before.original;
  return start === null ? null : Math.min(ESTIMATE_MAX, Math.max(0, start - (input.seconds - replaced)));
}

/** What a write of the time answered: the log (absent for a change of the estimates) and the task's time. */
export interface TimeAnswer {
  readonly log: WorkLog | null;
  readonly time: TaskTime;
  /** Whether the note was stored; false: the log stands without it (the hub refused the sealed note or did not
   *  answer), and the person may write it again. */
  readonly noted: boolean;
}

function answerOf(body: unknown): { log: WorkLog; time: TaskTime } {
  const log = isRecord(body) ? body.worklog : null;
  const time = isRecord(body) ? parseTaskTime(body.time) : null;
  if (!isWorkLog(log) || time === null) throw new HubError('unavailable', 200);
  return { log, time };
}

/** The new time of `row` in the store (the hub also sends the task's frame; this keeps the page from waiting for it). */
function putTime(context: TasksContext, row: TaskRow, time: TaskTime, generation: number): void {
  if (context.store.generation !== generation) return;
  const known = context.store.getState().tasks.tasks[row.task_id] ?? row;
  const next = { ...known, time };
  if (isTaskRow(next)) putTasks(context.store, [next]);
}

/**
 * Logs work on `row` (`POST /v1/tasks/{task}/worklogs`, a client-chosen ID: sent again it changes nothing), then seals
 * its note (module comment). `id` is the log's ID, kept by the caller to send the same log again after a failure.
 */
export async function logWork(context: TasksContext, row: TaskRow, input: LogInput, id: string): Promise<TimeAnswer> {
  const generation = context.store.generation;
  const body = {
    worklog_id: id,
    started_at: new Date(input.startedAt).toISOString(),
    seconds: input.seconds,
    adjust: input.adjust,
    ...(input.adjust === 'set' && { remaining_seconds: input.remaining }),
    ...(input.replaces !== undefined && { replaces_id: input.replaces }),
    ...(input.userId !== undefined && { user_id: input.userId }),
  };
  const answer = answerOf(
    await context.client.request('POST', `/v1/tasks/${encodeURIComponent(row.task_id)}/worklogs`, { body }),
  );
  putTime(context, row, answer.time, generation);
  const note = input.note.trim();
  if (note === '') return { ...answer, noted: true };
  const noted = await writeNote(context, row, answer.log.worklog_id, note).then(
    () => true,
    () => false,
  );
  return { ...answer, noted };
}

/** Seals and sends the note of the log `worklogId` (`task.worklog`, `ref` the log's ID) and reads it into the store. */
export async function writeNote(context: TasksContext, row: TaskRow, worklogId: string, note: string): Promise<void> {
  const generation = context.store.generation;
  const event = await sealWg(context, row.org_id, row.wg_id, row.task_id, TASK_WORKLOG, { note }, worklogId);
  const answer = await postEvent(context, TASK_WORKLOG, event);
  const result = isRecord(answer) && Array.isArray(answer.results) ? answer.results[0] : null;
  if (!isRecord(result) || result.scope_id !== row.wg_id || !Number.isSafeInteger(result.scope_seq)) {
    throw new HubError('unavailable', 200);
  }
  // an answer after a sign-out writes nothing into the next person's store
  if (context.store.generation !== generation) return;
  await context.ingest(row.org_id, row.wg_id, [{ scope_seq: result.scope_seq as number, received_at: null, event }]);
}

/** Voids a log (`POST …/worklogs/{worklog}/void`); `remaining` sets the remaining estimate as well (the hub's rule:
 *  without it a void leaves the estimate). */
export async function voidWorkLog(
  context: TasksContext,
  row: TaskRow,
  worklogId: string,
  remaining?: number,
): Promise<TimeAnswer> {
  const generation = context.store.generation;
  const path = `/v1/tasks/${encodeURIComponent(row.task_id)}/worklogs/${encodeURIComponent(worklogId)}/void`;
  const answer = answerOf(
    await context.client.request('POST', path, {
      body: remaining === undefined ? {} : { remaining_seconds: remaining },
    }),
  );
  putTime(context, row, answer.time, generation);
  return { ...answer, noted: true };
}

/** A new log ID (the hub takes a repetition of the same ID as the same log). */
export const newLogId = (context: Pick<TasksContext, 'now'>): string => uuid7(context.now());

/** The note of a log: the newest verified `task.worklog` of its ID in the workgroup's scope; null without one,
 *  `locked` while the newest one is not opened (a reader without the key, an event that did not verify). */
export function noteOf(scope: ScopeEvents | undefined, worklogId: string): string | null | 'locked' {
  if (scope === undefined) return null;
  let newest: EventEntry | null = null;
  for (const entry of scope.entries.values()) {
    if (entry.status === 'pending' || entry.header?.kind !== TASK_WORKLOG || entry.header.ref !== worklogId) continue;
    if (newest === null || entry.scopeSeq > newest.scopeSeq) newest = entry;
  }
  if (newest === null) return null;
  if (newest.status !== 'verified' || !isRecord(newest.body) || typeof newest.body.note !== 'string') return 'locked';
  return newest.body.note;
}

/** The notes of `ids` in the workgroup `wg` of the store (a stable selector per list for `useStore`). */
export function notesOf(
  wg: string,
  ids: readonly string[],
): (state: StoreState) => ReadonlyMap<string, string | null | 'locked'> {
  let last: { scope: ScopeEvents | undefined; notes: ReadonlyMap<string, string | null | 'locked'> } | null = null;
  return (state) => {
    const scope = state.events[wg];
    if (last !== null && last.scope === scope) return last.notes;
    const notes = new Map(ids.map((id) => [id, noteOf(scope, id)]));
    last = { scope, notes };
    return notes;
  };
}

/** The most notes read by their log's ID side by side (one request each); more go batch after batch. */
export const NOTE_REFS_MAX = 20;

/** What is known of the notes of a task's logs: whether the newest page of notes held every note of the task, and the
 *  logs whose notes were read - in the store, or known to have none. */
export interface NotesKnown {
  readonly complete: boolean;
  readonly ids: ReadonlySet<string>;
}

/**
 * Reads the notes of the logs `ids` a list shows from the hub into the store, only what `known` does not hold yet
 * (null: nothing read): once the newest page of notes of `task` (`task.worklog` of the workgroup's scope with the task's
 * header, the hub's bound of a page); then, for a shown log not known before whose note the store does not hold - a note
 * older than that page -, its newest note by the log's ID (`ref`), `NOTE_REFS_MAX` side by side, batch after batch, so
 * a shown log never stands without its stored note. Where the newest page held every note of the task (the hub names no
 * older page), a log without a note in the store has none, and nothing is read by ID. Answers what is known then; after
 * a sign-out, when nothing was written, `known` as it was.
 */
export async function loadNotes(
  context: TasksContext,
  org: string,
  wg: string,
  task: string,
  ids: readonly string[],
  known: NotesKnown | null,
): Promise<NotesKnown | null> {
  const generation = context.store.generation;
  const read = async (query: { kinds: string[]; task: string; ref?: string }, limit: number) => {
    const page = await readEvents(context, wg, query, NEWEST, limit);
    // an answer after a sign-out writes nothing into the next person's store
    if (context.store.generation !== generation) return null;
    await context.ingest(org, wg, page.events);
    return page;
  };
  let complete: boolean;
  if (known === null) {
    const first = await read({ kinds: [TASK_WORKLOG], task }, PAGE_MAX);
    if (first === null) return known;
    complete = first.nextBefore === null;
  } else {
    complete = known.complete;
  }
  const fresh = ids.filter((id) => known === null || !known.ids.has(id));
  if (!complete) {
    const scope = context.store.getState().events[wg];
    const missing = fresh.filter((id) => noteOf(scope, id) === null);
    for (let start = 0; start < missing.length; start += NOTE_REFS_MAX) {
      const batch = missing.slice(start, start + NOTE_REFS_MAX);
      const pages = await Promise.all(batch.map((ref) => read({ kinds: [TASK_WORKLOG], task, ref }, 1)));
      if (pages.includes(null)) return known;
    }
  }
  return { complete, ids: new Set([...(known?.ids ?? []), ...fresh]) };
}

/**
 * The logs of a list after the hub answered a change of one of them (`logWork`, `voidWorkLog`): the answered log takes
 * its place, or stands first when it is new (the list is newest first), and a log the answered one replaces is voided
 * as the hub voided it in the same transaction (`replaces_id`; WM-16b). Every other log of the pages read so far stays
 * as it is: a change never drops the pages read.
 */
export function applyLogChange(logs: readonly WorkLog[], log: WorkLog): WorkLog[] {
  const known = logs.some((item) => item.worklog_id === log.worklog_id);
  const next = known ? logs.map((item) => (item.worklog_id === log.worklog_id ? log : item)) : [log, ...logs];
  if (log.replaces_id === null) return next;
  return next.map((item) =>
    item.worklog_id === log.replaces_id && item.voided_at === null
      ? { ...item, voided_at: log.created_at, voided_by: log.created_by }
      : item,
  );
}

/** What a log is: live, voided, or voided because a correction replaced it (the replacing log names it). */
export type LogState = 'live' | 'voided' | 'replaced';

/** The state of `log` among `logs` (the replacing log may be on another page: then it reads as voided). */
export function logState(log: WorkLog, logs: readonly WorkLog[]): LogState {
  if (log.voided_at === null) return 'live';
  return logs.some((other) => other.replaces_id === log.worklog_id) ? 'replaced' : 'voided';
}

/** Whether the signed-in person may void or correct `log`: their own log as a writer, another person's only as an admin
 *  of the organization who may write the task (D-906-2; the hub judges again). A voided log takes neither. */
export function mayCorrect(log: WorkLog, me: string | null, writer: boolean, admin: boolean): boolean {
  if (log.voided_at !== null || !writer || me === null) return false;
  return log.user_id === me || admin;
}

// --- units ---

const UNITS = [
  ['w', 5 * 8 * 3600],
  ['d', 8 * 3600],
  ['h', 3600],
  ['m', 60],
] as const;

/** `seconds` as `2w 3d 4h 30m` (a week of 5 days, a day of 8 hours; seconds below a minute are left out, 0 is `0m`). */
export function formatDuration(seconds: number): string {
  let rest = Math.max(0, Math.floor(seconds));
  const parts: string[] = [];
  for (const [unit, size] of UNITS) {
    const count = Math.floor(rest / size);
    rest -= count * size;
    if (count > 0) parts.push(`${count}${unit}`);
  }
  return parts.length === 0 ? '0m' : parts.join(' ');
}

const DURATION_RE = /^(?:\s*(\d+)\s*([wdhm]))+\s*$/i;
const PART_RE = /(\d+)\s*([wdhm])/gi;

/** A written duration (`1h 30m`, `2d`, `45m`, a bare number of minutes) in seconds; null for anything else. */
export function parseDuration(text: string): number | null {
  const trimmed = text.trim();
  if (/^\d+$/.test(trimmed)) return Number(trimmed) * 60;
  if (!DURATION_RE.test(trimmed)) return null;
  let total = 0;
  for (const [, count, unit] of trimmed.matchAll(PART_RE)) {
    total += Number(count) * UNITS.find(([name]) => name === unit!.toLowerCase())![1];
  }
  return Number.isSafeInteger(total) ? total : null;
}

/** The start of a log as the hub holds it, in ms (NaN for a malformed time). */
export const startedAt = (log: WorkLog): number => parseTime(log.started_at);
