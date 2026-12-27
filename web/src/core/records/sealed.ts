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
//   its `record`. Those facts do not tell the accepted verdict from a refused one of the same session, head and run:
//   the record carries no `operation_id` of its verdict. So the page fails closed: it reads every event of the session
//   (a complete walk, below) and opens the text only when they hold exactly one candidate; a walk that hit its bound
//   or failed opens none. A finding has no words of its own in the sealed parameters
//   (`review_record.findings` holds class, harm and the reopened to-do only), so the page shows a finding by its clear
//   facts.
// - The text of a release record is the body of the `github.comment` that gave it (`params_github_comment` with
//   `release_record`), found the same way: the session and task of its header, and in its body repository, number and
//   the facts of `release_record`. `readReleaseTexts` hands every such body, since a refused try carries the same facts.
// - The text of a to-do is an event of the workgroup whose `ref` is the to-do and whose `task` is its task
//   (`contracts/ops/objects.json` `task_todo`), written by the writer that created the to-do: a person's to-do the
//   event `task.todo` whose author is the to-do's `created_by`, which a person seals here when adding one (`sealTodo`)
//   and stores through the event route before the to-do itself; a to-do of a session the `operation.params` of the
//   `task.todo_add` of the to-do's session, whose operation ID is the to-do's ID. An event of another writer is never
//   its text; of the creator's events the earliest counts, and when they carry different words the to-do has none.
//   The operation ID is an authoritative reference: a session's to-do opens with the event found. A person's to-do
//   names no event, so its text opens only after a complete walk. A to-do of origin `order` (the list of the new-task
//   form, switch `task_todos`, hub pull request #2402) names the event its creation stored, `text_event_id` of the list
//   answer (DFXswiss/agent#2412): its text is only that event, a `task.todo` of its ref by its `created_by`; when that
//   event does not open, or the answer names no `text_event_id`, the to-do has no text, never a later event's
//   (`boundText`).
// - An event the reader could not open (`locked`: the key of its epoch is not held yet; `unverifiable`) may be a
//   competing candidate whose body cannot be read. When its clear header matches the candidates - for a review record
//   an `operation.params` of the record's session and task, for a person's to-do a `task.todo` of its task, ref and
//   creator - the text is uncertain: it stays unopened and is not remembered as not found, because a locked event may
//   open later. A session's to-do keeps its authoritative reference and opens with the event its operation names.
//
// Each read is one bounded walk back over newest-first pages (`TEXT_PAGES` pages of `PAGE_MAX` events at most). It is
// complete when it reached the start of the query's events; only a complete walk tells that a text is unique or absent,
// whatever the store already held. The store is bounded and evicts its oldest events first, so the walk keeps each
// event of its pages as the reader entered it and decides from those; an event evicted before it was taken leaves the
// walk incomplete. It ends early only when every wanted text has an authoritative reference and is in
// the store. A record that a complete walk left without one text is remembered for the sign-in (a later event only adds
// candidates), so the page's next check reads no pages for it.
import { bodyJson } from '../encoding/json';
import { formatTime } from '../encoding/time';
import { uuid7 } from '../encoding/ids';
import { newHeader, sealEvent } from '../crypto/event';
import { epochKey, WG } from '../log/state';
import { eventsBefore, type EventsQuery, NEWEST, PAGE_MAX } from '../net/pages';
import { isRecord } from '../registry';
import type { Fields } from '../crypto/fields';
import { type EventEntry, kindOf } from '../store/slices/events';
import { orgEntry } from '../store/slices/orgs';
import type { StoreState } from '../store/store';
import type { TasksContext } from '../tasks/pull';
import { SendError } from '../tasks/send';
import { TASK_TODO } from '../work/kinds';
import type { PullNote, PullRecord, Todo } from './model';

/** The kind of the sealed parameters of an operation (`review.verdict` among them). */
export const OPERATION_PARAMS = 'operation.params';
/** The kind of the text of a person's to-do, a kind of the feature `task_todos` (named only in `work/kinds.ts`). */
export { TASK_TODO };
/** The type of the operation whose parameters hold the text of a review record. */
const REVIEW_VERDICT = 'review.verdict';
/** The type of the operation whose parameters hold the text of a release record. */
const GITHUB_COMMENT = 'github.comment';
/** The type of the operation whose parameters hold the text of a session's to-do. */
const TASK_TODO_ADD = 'task.todo_add';
/** The type of the operation whose parameters hold the text of a note about a pull request (ADR-2925). */
export const PULL_NOTE = 'pull.note';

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

/** The text of the to-do `todo` of the task `task` of the workgroup `wg`, sealed as the event `task.todo` the event
 *  route stores before the to-do is added (module comment). */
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

/** The entries a walk took from its pages, by scope sequence (`walk`). */
type Seen = Map<number, EventEntry>;

/**
 * The entries of `kinds` of the workgroup `wg` in every reader state: those a walk took from its pages (`seen`, kept
 * although the store may have evicted them since) and those the store holds now.
 */
function held(
  state: StoreState,
  wg: string,
  kinds: readonly string[],
  seen: ReadonlyMap<number, EventEntry>,
): EventEntry[] {
  const all = new Map(seen);
  const scope = state.events[wg];
  if (scope !== undefined) for (const [seq, entry] of scope.entries) all.set(seq, entry);
  return [...all.values()].filter((entry) => kinds.includes(kindOf(entry) as string));
}

/** Whether the reader opened `entry`; any other entry is unopened (`locked`, `unverifiable`, `pending`). */
const opened = (entry: EventEntry): boolean => entry.status === 'verified';

/** The header fields of `entry` that are readable without opening it: the checked header, else the header received (an
 *  entry of `held` has one of them: its kind stands there). */
const clear = (entry: EventEntry): Fields => entry.header ?? (entry.event as { header: Fields }).header;

/**
 * Reads newest-first pages of `query` of the workgroup `wg` into the event reader until the start of the query's events
 * is reached, `TEXT_PAGES` pages were read, or `enough` holds for the store - only a text with an authoritative
 * reference may end the walk early (module comment). Each returned event is taken into `seen` as the reader entered it,
 * right after its page: the store is bounded and evicts its oldest events first (`store/slices/events.ts`), so a later
 * page or live inflow may evict an older candidate before the texts are decided, and the walk keeps it. True when the
 * walk reached the start with every returned event taken: only then may the absence or the uniqueness of a candidate
 * be told. An event already evicted when its page was entered leaves the walk incomplete, as does an answer after a
 * sign-out (it enters nothing); a failed read rejects, with what `seen` took so far.
 */
async function walk(
  context: TextContext,
  org: string,
  wg: string,
  query: EventsQuery,
  seen: Seen,
  enough: (state: StoreState) => boolean = () => false,
): Promise<boolean> {
  const generation = context.store.generation;
  let before = NEWEST;
  for (let page = 0; page < TEXT_PAGES && !enough(context.store.getState()); page += 1) {
    const read = await eventsBefore(context.client, wg, query, before, PAGE_MAX);
    if (context.store.generation !== generation) return false;
    await context.ingest(org, wg, read.events);
    if (context.store.generation !== generation) return false;
    const entries = context.store.getState().events[wg]?.entries;
    for (const event of read.events) {
      const entry = entries?.get(event.scope_seq);
      // evicted before it could be taken: a candidate may be missing, so nothing is decided from this walk
      if (entry === undefined) return false;
      seen.set(event.scope_seq, entry);
    }
    if (read.nextBefore === null) return true;
    before = read.nextBefore;
  }
  return false;
}

const text = (value: unknown, max: number): string | null =>
  typeof value === 'string' && value.trim() !== '' ? value.slice(0, max) : null;

/** Whether `header` is of the session and task of `record`, the clear part of a verdict's candidate filter. */
const ofSession = (header: Fields, record: PullRecord): boolean =>
  header.session === record.session_id && header.task === record.task_id;

/**
 * The summary of the `review.verdict` that gave `record` of the pull request `repo` among `entries`, or null. The
 * record names no operation (the contract has no `operation_id` of the verdict it records), so a refused verdict of the
 * same session, head and run cannot be told from the accepted one: more than one candidate opens no text (module
 * comment).
 */
function summaryOf(entries: readonly EventEntry[], repo: string, record: PullRecord): string | null {
  let found: string | null = null;
  let candidates = 0;
  for (const entry of entries) {
    if (!ofSession(entry.header!, record)) continue;
    const body = entry.body;
    if (!isRecord(body) || body.type !== REVIEW_VERDICT || !isRecord(body.params)) continue;
    const params = body.params;
    const facts = isRecord(params.record) ? params.record : null;
    if (
      typeof params.repo !== 'string' ||
      params.repo.toLowerCase() !== repo.toLowerCase() ||
      params.number !== record.number ||
      // the verdict of a review carried over names the head that was reviewed (ADR-2930)
      params.head_sha !== (record.review?.carried?.head_sha ?? record.head_sha) ||
      facts === null ||
      facts.run !== record.review?.run
    )
      continue;
    candidates += 1;
    found = text(params.summary, TEXT_MAX);
  }
  return candidates === 1 ? found : null;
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
  const missing = missingOf(context);
  for (const { wg, task, records: own } of sessions.values()) {
    // a record that a complete walk left without a text is not looked for again: the next check reads no pages for it
    const wanted = own.filter((record) => !missing.has(record.id));
    if (wanted.length === 0) continue;
    const session = own[0]!.session_id!;
    const query = { kinds: [OPERATION_PARAMS], session, ...(task !== null && { task }) };
    // the record names no verdict, so a candidate in the store or on the first page proves nothing: the walk always
    // reads to the start of the session's events, and a walk that hit its bound or failed opens no text
    const seen: Seen = new Map();
    let complete: boolean;
    try {
      complete = await walk(context, org, wg, query, seen);
    } catch {
      // the texts of this session stay unopened; the records are shown by their clear facts
      complete = false;
    }
    if (!complete) continue;
    // the candidates the walk took, also those the store evicted since, and those the store holds
    const entries = held(context.store.getState(), wg, [OPERATION_PARAMS], seen);
    const open = entries.filter(opened);
    for (const record of wanted) {
      // an unopened event of the record's session and task may be a competing verdict: uncertain, and not remembered
      // as not found, since a locked event may open later (module comment)
      if (entries.some((entry) => !opened(entry) && ofSession(clear(entry), record))) continue;
      const summary = summaryOf(open, repo, record);
      // a later event only adds candidates: a record without one text after a complete walk never gets one
      if (summary === null) missing.add(record.id);
      else found.set(record.id, { summary });
    }
  }
  return found;
}

/** The words of the `pull.note` that wrote `note` about the pull request `repo` among `entries`, or null. */
function noteWords(entries: readonly EventEntry[], repo: string, note: PullNote): string | null {
  for (const entry of entries) {
    if (!opened(entry)) continue;
    const header = entry.header!;
    if (header.ref !== note.id || header.session !== note.session_id || header.task !== note.task_id) continue;
    const body = entry.body;
    if (!isRecord(body) || body.type !== PULL_NOTE || body.operation_id !== note.id || !isRecord(body.params)) continue;
    const params = body.params;
    if (typeof params.repo !== 'string' || params.repo.toLowerCase() !== repo.toLowerCase()) continue;
    return text(params.text, TEXT_MAX);
  }
  return null;
}

/**
 * The texts of the notes `notes` of tasks about the pull request `repo`, by note (ADR-2925): a note's ID is its
 * operation's ID, so its text is the one `operation.params` event of the author's workgroup with that `ref`. Each is
 * taken from the store or read by that reference alone. A note of a workgroup whose events or keys the browser does not
 * have, and one whose event does not verify, has no text here.
 */
export async function readNoteTexts(
  context: TextContext,
  org: string,
  repo: string,
  notes: readonly PullNote[],
): Promise<Map<string, string>> {
  const found = new Map<string, string>();
  await Promise.all(
    notes.map(async (note) => {
      const kinds = [OPERATION_PARAMS];
      const seen: Seen = new Map();
      const words = (state: StoreState) => noteWords(held(state, note.wg_id, kinds, seen), repo, note);
      try {
        await walk(context, org, note.wg_id, { kinds, ref: note.id }, seen, (state) => words(state) !== null);
      } catch {
        // the note is shown by its clear facts
      }
      const value = words(context.store.getState());
      if (value !== null) found.set(note.id, value);
    }),
  );
  return found;
}

/** Whether `params` are those of the `github.comment` that gave the release record `record` of the pull request `repo`. */
function isReleaseComment(params: Fields, repo: string, record: PullRecord): boolean {
  const facts = isRecord(params.release_record) ? params.release_record : null;
  return (
    typeof params.repo === 'string' &&
    params.repo.toLowerCase() === repo.toLowerCase() &&
    params.number === record.number &&
    facts !== null &&
    facts.head_sha === record.head_sha &&
    facts.type === record.release?.type &&
    facts.outcome === record.release?.outcome &&
    facts.findings === record.release?.findings
  );
}

/**
 * The texts of the comments that may have given the release record `record` of the pull request `repo`, a task of the
 * workgroup `wg` (module comment): none when one of them is uncertain - an incomplete or failed walk, or an unopened
 * event of the record's session. A refused try and the accepted one carry the same facts, so there may be several; the
 * caller takes only what all of them say.
 */
export async function readReleaseTexts(
  context: TextContext,
  org: string,
  wg: string,
  repo: string,
  record: PullRecord,
): Promise<string[]> {
  const { session_id: session, task_id: task } = record;
  if (session === null || task === null) return [];
  const seen: Seen = new Map();
  try {
    if (!(await walk(context, org, wg, { kinds: [OPERATION_PARAMS], session, task }, seen))) return [];
  } catch {
    // no access to the workgroup's events, or the hub did not answer: no text
    return [];
  }
  const own = held(context.store.getState(), wg, [OPERATION_PARAMS], seen).filter((entry) =>
    ofSession(clear(entry), record),
  );
  if (!own.every(opened)) return [];
  return own.flatMap(({ body }) =>
    isRecord(body) &&
    body.type === GITHUB_COMMENT &&
    isRecord(body.params) &&
    typeof body.params.body === 'string' &&
    isReleaseComment(body.params, repo, record)
      ? [body.params.body]
      : [],
  );
}

/** The records a complete walk left without one text, per store and sign-in (a new sign-in starts empty). */
const MISSING = new WeakMap<object, { generation: number; ids: Set<string> }>();
/** The most record IDs remembered as not found; beyond it the set starts again. */
const MISSING_MAX = 1000;

function missingOf(context: TextContext): Set<string> {
  const known = MISSING.get(context.store);
  if (known !== undefined && known.generation === context.store.generation && known.ids.size < MISSING_MAX)
    return known.ids;
  const ids = new Set<string>();
  MISSING.set(context.store, { generation: context.store.generation, ids });
  return ids;
}

/**
 * The ID of the event that is the text of a to-do of origin `order` (switch `task_todos`, hub pull request #2402): the
 * `text_event_id` of the list answer (DFXswiss/agent#2412), the event `task.todo` the task's creation stored, written by
 * the to-do's `created_by` (the person, or the person's agent with its own identity). Null for every other origin and
 * for an answer that does not name it: such a to-do of an order has no text, and no other event takes its place.
 */
const boundText = (todo: Todo): string | null =>
  todo.origin === 'order' && typeof todo.text_event_id === 'string' ? todo.text_event_id : null;

/** Whether a text of `todo` can be found at all: not for a to-do of an order whose answer names no event. */
const findable = (todo: Todo): boolean => todo.origin !== 'order' || boundText(todo) !== null;

/**
 * The words of `todo` in an opened event, only from the writer that created it: a person's to-do the `task.todo` whose
 * author is the to-do's `created_by`; an order's to-do only the event its creation stored (`boundText`), which must
 * also be a `task.todo` by its `created_by` - a later event of the same author is never its text; every other origin
 * the `operation.params` of the `task.todo_add` of the to-do's session (`{operation_id, type, params: {text}}`, the
 * to-do's ID the operation's). An event of any other writer is no text of the to-do.
 */
function todoWords(entry: EventEntry, todo: Todo): string | null {
  const header = entry.header!;
  const body = entry.body;
  if (!isRecord(body)) return null;
  if (todo.origin === 'person' || todo.origin === 'order') {
    if (header.kind !== TASK_TODO || todo.created_by === null || header.author !== todo.created_by) return null;
    if (todo.origin === 'order' && (boundText(todo) === null || header.id !== boundText(todo))) return null;
    return text(body.text, TODO_MAX);
  }
  if (header.kind !== OPERATION_PARAMS || todo.session_id === null || header.session !== todo.session_id) return null;
  if (body.type !== TASK_TODO_ADD || body.operation_id !== todo.id || !isRecord(body.params)) return null;
  return text(body.params.text, TODO_MAX);
}

/**
 * Whether the text of `todo` has an authoritative reference: a session's to-do is the ID of its `task.todo_add`, which
 * names exactly one operation, so the event found is its text; an order's to-do names the event its creation stored
 * (`boundText`; without it there is no text to wait for); a person's to-do names no event, so only the complete set of
 * its creator's events tells its text.
 */
const referenced = (todo: Todo): boolean => todo.origin !== 'person';

/**
 * The text of each to-do of `todos` of the task `task` among `entries`: the words of the earliest event of its writer
 * (the one that created it, `todoWords`); when an event of the same writer carries other words, which one created the
 * to-do is not certain and the to-do has no text. Unless `complete` (the walk reached the start of the task's events), a
 * to-do without an authoritative reference (`referenced`) has no text: an unread page may hold another event of its
 * writer. A person's to-do whose clear candidate fields an unopened event of `entries` matches (`unopenedTodo`) has no
 * text either: that event may carry other words of its creator.
 */
function todoTexts(
  entries: readonly EventEntry[],
  task: string,
  todos: ReadonlyMap<string, Todo>,
  complete: boolean,
): Map<string, string> {
  const earliest = new Map<string, { seq: number; text: string; other: boolean }>();
  const uncertain = new Set<string>();
  for (const entry of entries) {
    if (!opened(entry)) {
      const id = unopenedTodo(clear(entry), task, todos);
      if (id !== null) uncertain.add(id);
      continue;
    }
    const header = entry.header!;
    const todo = todos.get(header.ref as string);
    if (header.task !== task || todo === undefined) continue;
    const words = todoWords(entry, todo);
    if (words === null) continue;
    const known = earliest.get(todo.id);
    if (known === undefined) earliest.set(todo.id, { seq: entry.scopeSeq, text: words, other: false });
    else
      earliest.set(todo.id, {
        ...(entry.scopeSeq < known.seq ? { seq: entry.scopeSeq, text: words } : known),
        other: known.other || words !== known.text,
      });
  }
  const found = new Map<string, string>();
  for (const [id, value] of earliest)
    if (!value.other && !uncertain.has(id) && (complete || referenced(todos.get(id)!))) found.set(id, value.text);
  return found;
}

/**
 * The to-do of `todos` whose candidate the clear `header` of an unopened event is, or null: for a person's to-do a
 * `task.todo` of the task `task` whose `ref` is the to-do and whose author is its creator; for an order's to-do the
 * event its creation stored (`boundText`), which then stays without text. A session's to-do is never one: the
 * operation its ID names is its text (`referenced`).
 */
function unopenedTodo(header: Fields, task: string, todos: ReadonlyMap<string, Todo>): string | null {
  const todo = todos.get(header.ref as string);
  if (todo === undefined || header.kind !== TASK_TODO || header.task !== task) return null;
  if (todo.origin === 'person') return todo.created_by !== null && header.author === todo.created_by ? todo.id : null;
  return boundText(todo) !== null && header.id === boundText(todo) ? todo.id : null;
}

/**
 * The texts of the to-dos `todos` of the task `task` of the workgroup `wg`, by to-do (module comment). While a person's
 * to-do is wanted the walk always reads to the start of the task's events; with only sessions' and orders' to-dos it
 * ends as soon as each that can have a text (`findable`) has its referenced event, and reads nothing when the store
 * holds them all.
 */
export async function readTodoTexts(
  context: TextContext,
  org: string,
  wg: string,
  task: string,
  todos: readonly Todo[],
): Promise<Map<string, string>> {
  const wanted = new Map(todos.map((todo) => [todo.id, todo]));
  if (wanted.size === 0) return new Map();
  const kinds = [TASK_TODO, OPERATION_PARAMS];
  // the events the walk took, also those the store evicted since (`walk`), and those the store holds
  const seen: Seen = new Map();
  const of = (state: StoreState) => held(state, wg, kinds, seen);
  // an order's to-do whose answer names no event never gets a text: it is not waited for
  const findableCount = todos.filter(findable).length;
  const enough = (state: StoreState) =>
    todos.every(referenced) && todoTexts(of(state), task, wanted, false).size === findableCount;
  let complete = false;
  try {
    complete = await walk(context, org, wg, { kinds, task }, seen, enough);
  } catch {
    // the texts without an authoritative reference stay unopened; the to-dos are shown by their clear facts
  }
  return todoTexts(of(context.store.getState()), task, wanted, complete);
}
