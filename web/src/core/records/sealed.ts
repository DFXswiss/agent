// The sealed texts of the records of a pull request and of the to-dos of a task (docs/platform/pull-request-records.md,
// "What a record is", "The to-do list of a task", "The Agent API": "The texts come through the events of the workgroup,
// which the browser already reads and opens"). No route of the records hands a text: the page reads the events of the
// workgroup scope (`GET /v1/scopes/{wg}/events`, `net/pages.ts`) into the event reader (`context.ingest`), which checks
// each against the verified log and opens it with the key of its epoch, as it does for every other event; the page then
// takes the opened body from the store. An event that did not verify, a missing key or an event not found is no text:
// the page says the text cannot be opened here, never an ID.
//
// - The text of a review record is the summary of the `review.verdict` that gave it: its parameters are sealed in an
//   `operation.params` event of the workgroup (`contracts/ops/objects.json` `params_review_verdict`), written by the
//   device of the reviewing session. The record names no operation, so the event is found by what both name: the
//   session and task of its header, and in its body the type `review.verdict`, repository, number, head and the run of
//   its `record`. A finding has no words of its own in the sealed parameters (`review_record.findings` holds class,
//   harm and the reopened to-do only), so the page shows a finding by its clear facts.
// - The text of a to-do is an event of kind `task.todo` of the workgroup whose `ref` is the to-do and whose `task` is
//   its task (the concept: "Its text is a sealed event of the workgroup"). A person seals it here when adding one
//   (`sealTodo`) and sends it with the request that writes the to-do.
//
// Each read is one bounded walk back over newest-first pages (`TEXT_PAGES` pages of `PAGE_MAX` events at most) and stops
// as soon as every wanted text is in the store.
import { bodyJson } from '../encoding/json';
import { formatTime } from '../encoding/time';
import { uuid7 } from '../encoding/ids';
import { newHeader, sealEvent } from '../crypto/event';
import { epochKey, WG } from '../log/state';
import { eventsBefore, type EventsQuery, NEWEST, PAGE_MAX } from '../net/pages';
import { isRecord } from '../registry';
import type { EventEntry } from '../store/slices/events';
import { orgEntry } from '../store/slices/orgs';
import type { StoreState } from '../store/store';
import type { TasksContext } from '../tasks/pull';
import { SendError } from '../tasks/send';
import type { PullRecord } from './model';

/** The kind of the sealed parameters of an operation (`review.verdict` among them). */
export const OPERATION_PARAMS = 'operation.params';
/** The kind of the text of a to-do. */
export const TASK_TODO = 'task.todo';
/** The type of the operation whose parameters hold the text of a review record. */
const REVIEW_VERDICT = 'review.verdict';

/** The most characters of a to-do's text; a summary is bounded by its writer (`review.verdict`: 4000). */
export const TODO_MAX = 300;
/** The most characters of a text the page shows of a record. */
const TEXT_MAX = 4000;
/** Newest-first pages of events one read of texts walks back at most. */
export const TEXT_PAGES = 3;

/** What a text read needs of the context. */
export type TextContext = Pick<TasksContext, 'client' | 'store' | 'ingest'>;

/** The sealed half of a review record as the browser opened it. */
export interface RecordText {
  readonly summary: string;
}

/** A to-do's text of 1-300 characters. */
export const todoValid = (value: string): boolean => value.trim() !== '' && [...value].length <= TODO_MAX;

function fail(code: string): never {
  throw new SendError(code);
}

/** The text of the to-do `todo` of the task `task` of the workgroup `wg`, sealed for the request that adds it (module
 *  comment). */
export async function sealTodo(
  context: TasksContext,
  org: string,
  wg: string,
  task: string,
  todo: string,
  text: string,
) {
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
    task,
    epoch: found.epoch,
    author: userId,
    kind: TASK_TODO,
    ts: formatTime(now),
    lh: found.log.head.seq,
    ref: todo,
  });
  return sealEvent(found.key, header, bodyJson({ text }), identity.sig.privateKey);
}

/** The verified entries of `kind` of the workgroup `wg` in the store. */
function verified(state: StoreState, wg: string, kind: string): EventEntry[] {
  const scope = state.events[wg];
  if (scope === undefined) return [];
  return [...scope.entries.values()].filter((entry) => entry.status === 'verified' && entry.header!.kind === kind);
}

/**
 * Reads newest-first pages of `query` of the workgroup `wg` into the event reader until `done` holds for the store or
 * `TEXT_PAGES` pages were read or the start is reached (module comment). An answer after a sign-out enters nothing.
 */
async function pullUntil(
  context: TextContext,
  org: string,
  wg: string,
  query: EventsQuery,
  done: (state: StoreState) => boolean,
): Promise<void> {
  const generation = context.store.generation;
  let before: number | null = NEWEST;
  for (let page = 0; page < TEXT_PAGES && before !== null && !done(context.store.getState()); page += 1) {
    const read = await eventsBefore(context.client, wg, query, before, PAGE_MAX);
    if (context.store.generation !== generation) return;
    await context.ingest(org, wg, read.events);
    if (context.store.generation !== generation) return;
    before = read.nextBefore;
  }
}

const text = (value: unknown, max: number): string | null =>
  typeof value === 'string' && value.trim() !== '' ? value.slice(0, max) : null;

/** The summary of the `review.verdict` that gave `record` of the pull request `repo` among `entries`, the newest. */
function summaryOf(entries: readonly EventEntry[], repo: string, record: PullRecord): string | null {
  let newest: { seq: number; summary: string } | null = null;
  for (const entry of entries) {
    const header = entry.header!;
    if (header.session !== record.session_id || header.task !== record.task_id) continue;
    const body = entry.body;
    if (!isRecord(body) || body.type !== REVIEW_VERDICT || !isRecord(body.params)) continue;
    const params = body.params;
    const facts = isRecord(params.record) ? params.record : null;
    if (
      typeof params.repo !== 'string' ||
      params.repo.toLowerCase() !== repo.toLowerCase() ||
      params.number !== record.number ||
      params.head_sha !== record.head_sha ||
      facts === null ||
      facts.run !== record.review?.run
    )
      continue;
    const summary = text(params.summary, TEXT_MAX);
    if (summary !== null && (newest === null || entry.scopeSeq > newest.seq)) newest = { seq: entry.scopeSeq, summary };
  }
  return newest?.summary ?? null;
}

/**
 * The texts of the review records among `records` of the pull request `repo`, by record (module comment). `wgOf`
 * names the workgroup of a record's task; a record whose workgroup is unknown here has no text. Reads one walk per
 * reviewing session.
 */
export async function readRecordTexts(
  context: TextContext,
  org: string,
  repo: string,
  records: readonly PullRecord[],
  wgOf: (task: string | null) => string | null,
): Promise<Map<string, RecordText>> {
  const reviews = records.filter((record) => record.review !== null && record.session_id !== null);
  const found = new Map<string, RecordText>();
  const sessions = new Map<string, { wg: string; task: string | null; records: PullRecord[] }>();
  for (const record of reviews) {
    const wg = wgOf(record.task_id);
    if (wg === null) continue;
    const key = `${wg} ${record.session_id!}`;
    const known = sessions.get(key);
    if (known === undefined) sessions.set(key, { wg, task: record.task_id, records: [record] });
    else known.records.push(record);
  }
  for (const { wg, task, records: own } of sessions.values()) {
    const session = own[0]!.session_id!;
    const all = (state: StoreState) => {
      const entries = verified(state, wg, OPERATION_PARAMS);
      return own.every((record) => summaryOf(entries, repo, record) !== null);
    };
    const query = { kinds: [OPERATION_PARAMS], session, ...(task !== null && { task }) };
    try {
      await pullUntil(context, org, wg, query, all);
    } catch {
      // the texts of this session stay unopened; the records are shown by their clear facts
    }
    const entries = verified(context.store.getState(), wg, OPERATION_PARAMS);
    for (const record of own) {
      const summary = summaryOf(entries, repo, record);
      if (summary !== null) found.set(record.id, { summary });
    }
  }
  return found;
}

/** The text of each to-do of `todos` of the task `task` among `entries`, the newest event of each. */
function todoTexts(entries: readonly EventEntry[], task: string, todos: ReadonlySet<string>): Map<string, string> {
  const newest = new Map<string, { seq: number; text: string }>();
  for (const entry of entries) {
    const header = entry.header!;
    const ref = header.ref as string;
    if (header.task !== task || !todos.has(ref) || !isRecord(entry.body)) continue;
    const words = text(entry.body.text, TODO_MAX);
    const known = newest.get(ref);
    if (words !== null && (known === undefined || entry.scopeSeq > known.seq))
      newest.set(ref, { seq: entry.scopeSeq, text: words });
  }
  return new Map([...newest].map(([ref, value]) => [ref, value.text]));
}

/** The texts of the to-dos `todos` of the task `task` of the workgroup `wg`, by to-do (module comment). */
export async function readTodoTexts(
  context: TextContext,
  org: string,
  wg: string,
  task: string,
  todos: readonly string[],
): Promise<Map<string, string>> {
  const wanted = new Set(todos);
  if (wanted.size === 0) return new Map();
  const all = (state: StoreState) => todoTexts(verified(state, wg, TASK_TODO), task, wanted).size === wanted.size;
  try {
    await pullUntil(context, org, wg, { kinds: [TASK_TODO], task }, all);
  } catch {
    // the texts stay unopened; the to-dos are shown by their clear facts
  }
  return todoTexts(verified(context.store.getState(), wg, TASK_TODO), task, wanted);
}
