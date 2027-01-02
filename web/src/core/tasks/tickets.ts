// Captured tasks (E-41, ADR-107): a task is captured like a ticket – title, description, person, topic, GitHub
// organisation and repository, urgency – and an agent starts only when someone starts it.
//
// - The fields the hub sees (section 2): `status`, `urgency`, `assignee_id`, `topic_id` of the task row (absent from an
//   older hub: `taskStatus` derives the status from the state – closed is completed, every other state inProgress –
//   and the urgency is normal). Everything else is sealed in `task.meta` (section 4): `title`, `description`,
//   `github_org`, `github_repo`; a reader takes each field from the newest verified `task.meta` of the task that
//   carries it (a device's `task.set_title` writes only `title`), `selectMeta`. Clients write the full current set.
// - `prepareCapture`/`sendCapture`: `POST /v1/tasks` with the sealed `task.meta` only (no prompt, no device, no
//   placement), with the optional `urgency`, `assignee_id`, `topic_id`; the hub answers `session: null`. The prepared
//   body is kept by the caller: a retry sends the identical request (same IDs, same bytes). The answer's row and the
//   capture's own events enter the store (not after a sign-out).
// - `putFields`: `PUT /v1/tasks/{task}/fields` with the changed status, urgency, person or topic (null clears the last
//   two); the answer's row enters the store (not after a sign-out). `completed` closes the task, `todo`/`inProgress`
//   reopen a closed one.
// - `writeMeta`: a new sealed `task.meta` with the full set of the sealed fields (`POST /v1/events`), read into the
//   store at once; the row is loaded again so that it names the new title event. An edit goes through `editMeta`: it
//   reads the task's own newest `task.meta` first (`readMeta`, filter `task=`) and never writes over fields it does
//   not know (none read, or the newest one locked: `meta_locked`).
// - `startAgent`: the first prompt of the task (`POST /v1/tasks/{task}/prompts`, unchanged route; the hub creates the
//   main session and sets `todo` → `inProgress`), after the device step of the send sequence (`ensureDevice`: a
//   captured task never assigned one); `startPrompt` is its default text: the title, a blank line, the description.
// - Topics (section 3): org-scope `topic.profile` events `{name}`, header `ref` = the topic ID, sealed under the org key
//   like `wg.profile`; any member writes one (`createTopic`). The newest verified event of a `ref` names the topic
//   (`selectTopics`); `loadTopics` pulls them (`GET /v1/scopes/{org}/events?kinds=topic.profile`).
import { uuid7 } from '../encoding/ids';
import { type OrgState, USER } from '../log/state';
import { eventsBefore, NEWEST, PAGE_MAX } from '../net/pages';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { memoize } from '../store/selectors';
import type { EventEntry, ScopeEvents } from '../store/slices/events';
import { orgEntry } from '../store/slices/orgs';
import { isTaskRow, putTasks, type TaskRow } from '../store/slices/tasks';
import type { StoreState } from '../store/store';
import { compactionField } from './compaction';
import { TITLE_KIND } from './directory';
import { byCodePoints, codePoints, stripped } from './fields';
import { rowStatus } from './filters';
import { settled, writeOrgEvent } from './org-events';
import type { TasksContext } from './pull';
import { pullEvents, pullOnce } from './pull';
import { queued } from './queue';
import { ensureDevice, loadTask, prepareFollowUp, SendError, sealWg, sendFollowUp } from './send';

export const STATUSES = ['todo', 'inProgress', 'completed'] as const;
export const URGENCIES = ['low', 'normal', 'high', 'urgent'] as const;
export type TaskStatus = (typeof STATUSES)[number];
export type Urgency = (typeof URGENCIES)[number];
/** The urgency of a new task and of a row of an older hub. */
export const DEFAULT_URGENCY: Urgency = 'normal';

export const TOPIC_KIND = 'topic.profile';
export const TITLE_MAX = 120;
export const DESCRIPTION_MAX = 4096;
export const TOPIC_MAX = 100;
/** Topic pages pulled at most (newest first). */
export const TOPIC_PAGES = 5;
/** A GitHub login (`body_task_meta.github_org`). */
export const GITHUB_ORG_RE = /^[A-Za-z0-9][A-Za-z0-9-]{0,38}$/;
/** `owner/name` (`body_task_meta.github_repo`). */
export const GITHUB_REPO_RE = /^[A-Za-z0-9][A-Za-z0-9-]{0,38}\/[A-Za-z0-9_.-]{1,100}$/;

const isUrgency = (value: unknown): value is Urgency => (URGENCIES as readonly unknown[]).includes(value);

/** The status of a row: the hub's, or derived from the state for an older hub (closed: completed). */
export const taskStatus = (row: TaskRow): TaskStatus => rowStatus(row) as TaskStatus;

/** The urgency of a row (normal for an older hub). */
export const taskUrgency = (row: TaskRow): Urgency => (isUrgency(row.urgency) ? row.urgency : DEFAULT_URGENCY);

/** The person of a row (null: nobody, or an older hub). */
export const taskAssignee = (row: TaskRow): string | null => row.assignee_id ?? null;

/** The topic of a row (null: none, or an older hub). */
export const taskTopic = (row: TaskRow): string | null => row.topic_id ?? null;

// --- the sealed fields ---

/** The sealed fields of a task (`body_task_meta`); an absent field is "". */
export interface TicketMeta {
  readonly title: string;
  readonly description: string;
  readonly github_org: string;
  readonly github_repo: string;
}

const META_FIELDS = ['title', 'description', 'github_org', 'github_repo'] as const;
export const EMPTY_META: TicketMeta = { title: '', description: '', github_org: '', github_repo: '' };

/** Task ID → its sealed fields, each from the newest verified `task.meta` that carries it. */
const metaOf = memoize((scope: ScopeEvents): ReadonlyMap<string, TicketMeta> => {
  const entries = [...scope.entries.values()]
    .filter((entry) => entry.status === 'verified' && entry.header!.kind === TITLE_KIND)
    .sort((a, b) => a.scopeSeq - b.scopeSeq);
  const byTask = new Map<string, TicketMeta>();
  for (const entry of entries) {
    const task = entry.header!.task as string;
    const known: Record<string, string> = { ...(byTask.get(task) ?? EMPTY_META) };
    for (const field of META_FIELDS) {
      const value = isRecord(entry.body) ? entry.body[field] : undefined;
      if (typeof value === 'string') known[field] = value;
    }
    byTask.set(task, known as unknown as TicketMeta);
  }
  return byTask;
});

/** The sealed fields of `task` in workgroup `wg`, null while no verified `task.meta` of it was read. */
export const selectMeta =
  (wg: string, task: string) =>
  (state: StoreState): TicketMeta | null => {
    const scope = state.events[wg];
    return scope === undefined ? null : (metaOf(scope).get(task) ?? null);
  };

/** The form input of the sealed fields. */
export interface MetaInput {
  readonly title: string;
  readonly description: string;
  readonly githubOrg: string;
  readonly githubRepo: string;
}

/**
 * The `task.meta` body of the input (trimmed as the agent tool's `strip()`, `stripped`; the full set, "" clears a
 * field), or `request_invalid`: a title of 1–120 characters (code points, as the tool counts) on one line, a
 * description of at most 4 096 characters, a GitHub login and an `owner/name` whose owner is the organisation when both
 * are set (any case).
 */
export function metaBody(input: MetaInput): TicketMeta {
  const title = stripped(input.title);
  const description = stripped(input.description);
  const org = stripped(input.githubOrg);
  const repo = stripped(input.githubRepo);
  const valid =
    title !== '' &&
    codePoints(title) <= TITLE_MAX &&
    !/[\r\n]/.test(title) &&
    codePoints(description) <= DESCRIPTION_MAX &&
    (org === '' || GITHUB_ORG_RE.test(org)) &&
    (repo === '' || GITHUB_REPO_RE.test(repo)) &&
    (org === '' || repo === '' || repo.split('/')[0]!.toLowerCase() === org.toLowerCase());
  if (!valid) throw new SendError('request_invalid');
  return { title, description, github_org: org, github_repo: repo };
}

/** The body as sent: every field, the empty optional ones as "" only when `clear` (an edit clears, a capture omits). */
export function sealedBody(meta: TicketMeta, clear: boolean): Record<string, string> {
  return Object.fromEntries(META_FIELDS.filter((field) => clear || meta[field] !== '').map((f) => [f, meta[f]]));
}

/** The default text of "Start agent": the title, a blank line and the description. */
export function startPrompt(meta: Pick<TicketMeta, 'title' | 'description'>): string {
  const description = stripped(meta.description);
  return description === '' ? meta.title : `${meta.title}\n\n${description}`;
}

// --- capture ---

/** The hub fields of a task: what `POST /v1/tasks` and `PUT …/fields` take. */
export interface HubFields {
  readonly status?: TaskStatus;
  readonly urgency?: Urgency;
  readonly assignee_id?: string | null;
  readonly topic_id?: string | null;
}

/** The fields of work management (ADR-906 sections 1 and 2; the task page of WM-08), sent only while the hub has it
 *  on: an own status and a resolution, the type and the own type, the parent and an epic's colour. */
export interface WorkFields extends HubFields {
  readonly status_id?: string | null;
  readonly resolution_id?: string | null;
  readonly issue_type?: string;
  readonly type_id?: string | null;
  readonly parent_id?: string | null;
  readonly color?: string | null;
  /** The original and the remaining estimate in seconds, null for none (ADR-906 section 9; WM-16b, the page WM-17). */
  readonly estimate_seconds?: number | null;
  readonly remaining_seconds?: number | null;
  /** The start and the due date, calendar days `YYYY-MM-DD`, null for none (ADR-906 section 5; WM-09, the page WM-22). */
  readonly start_date?: string | null;
  readonly due_date?: string | null;
  /** The write-only move of the task before or after another task (ADR-906 section 3; WM-05): a drop on a board's
   *  column sends it with the status in one request (WM-20). */
  readonly rank?: { readonly before_task_id: string } | { readonly after_task_id: string };
  /** The sprint of the task, null for the backlog, and its story points, null for none (ADR-906 section 4; WM-07, the
   *  pages WM-21). */
  readonly sprint_id?: string | null;
  readonly points?: number | null;
}

/** A captured task ready to send; keep it to retry with the same IDs. */
export interface PreparedCapture {
  readonly org: string;
  readonly wg: string;
  readonly taskId: string;
  readonly body: {
    readonly task_id: string;
    readonly wg_id: string;
    readonly events: readonly unknown[];
    readonly urgency?: Urgency;
    readonly assignee_id?: string;
    readonly topic_id?: string;
    /** `todo` while the hub has the task handling on (ADR-1012); absent otherwise. */
    readonly handling?: 'todo';
    /** The earlier compaction switched off (ADR-5798, `compaction.ts`); absent for the default, on. */
    readonly early_compaction?: false;
    /** The sealed `task.todo` events of the task's first to-dos, origin `order` (`orderTodos.ts`, only while the hub
     *  has `task_todos` on); absent without a list. */
    readonly todos?: readonly unknown[];
  };
}

/** The user and the verified state of `org` (`forbidden` without `wg:write` in `wg`). */
export function writerState(context: TasksContext, org: string, wg: string): OrgState {
  const { userId } = context.store.getState().me;
  const entry = orgEntry(context.store.getState().orgs, org);
  if (userId === null) throw new SendError('unauthorized');
  if (entry.blocked !== null) throw new SendError(entry.blocked.code);
  if (entry.log === null) throw new SendError('log_empty');
  if (!entry.log.state.canWriteWg(userId, wg)) throw new SendError('forbidden');
  return entry.log.state;
}

/** Seals the `task.meta` of a new captured task (module comment). */
export async function prepareCapture(
  context: TasksContext,
  input: {
    readonly org: string;
    readonly wg: string;
    readonly meta: MetaInput;
    readonly urgency?: Urgency;
    readonly assigneeId?: string | null;
    readonly topicId?: string | null;
    /** The task handling's `todo`, named while the hub has the feature on (ADR-1012). */
    readonly handling?: 'todo';
    /** Whether the sessions the task gets once it starts compact earlier (ADR-5798); on when left out. */
    readonly earlyCompaction?: boolean;
  },
): Promise<PreparedCapture> {
  writerState(context, input.org, input.wg);
  const meta = metaBody(input.meta);
  if (input.urgency !== undefined && !isUrgency(input.urgency)) throw new SendError('request_invalid');
  const taskId = uuid7(context.now());
  const event = await sealWg(context, input.org, input.wg, taskId, 'task.meta', sealedBody(meta, false));
  return {
    org: input.org,
    wg: input.wg,
    taskId,
    body: {
      task_id: taskId,
      wg_id: input.wg,
      events: [event],
      ...(input.urgency !== undefined && { urgency: input.urgency }),
      ...(input.assigneeId != null && { assignee_id: input.assigneeId }),
      ...(input.topicId != null && { topic_id: input.topicId }),
      ...(input.handling !== undefined && { handling: input.handling }),
      ...compactionField(input.earlyCompaction ?? true),
    },
  };
}

/** Hands own sealed events with the positions the hub gave them to the reader. */
async function readOwn(
  context: TasksContext,
  org: string,
  wg: string,
  events: readonly unknown[],
  results: readonly unknown[],
) {
  const items = results.flatMap((result, index) =>
    isRecord(result) && result.scope_id === wg && Number.isSafeInteger(result.scope_seq) && index < events.length
      ? [{ scope_seq: result.scope_seq as number, received_at: null, event: events[index] }]
      : [],
  );
  if (items.length > 0) await context.ingest(org, wg, items);
}

/**
 * Sends a prepared capture (send it again unchanged to retry); the row and its own events enter the store (not after a
 * sign-out).
 */
export async function sendCapture(context: TasksContext, prepared: PreparedCapture): Promise<TaskRow> {
  const generation = context.store.generation;
  const answer = await context.client.request('POST', '/v1/tasks', { body: prepared.body });
  if (!isRecord(answer) || !isTaskRow(answer.task) || answer.session !== null) throw new HubError('unavailable', 200);
  if (answer.task.task_id !== prepared.taskId) throw new HubError('unavailable', 200);
  // an answer after a sign-out writes nothing into the next person's store
  if (context.store.generation !== generation) return answer.task;
  putTasks(context.store, [answer.task]);
  // the task's own events and the texts of the order's to-dos (`orderTodos.ts`) with the positions of the answer's
  // `events` and `todos`, in one ingestion under the generation checked above: a sign-out while it runs adds no event
  // of this session to the next one's store
  const events = prepared.body.events;
  const todos = prepared.body.todos ?? [];
  const results = (list: unknown, count: number): unknown[] =>
    Array.from({ length: count }, (_, index) => (Array.isArray(list) ? list[index] : undefined));
  await readOwn(
    context,
    prepared.org,
    prepared.wg,
    [...events, ...todos],
    [...results(answer.events, events.length), ...results(answer.todos, todos.length)],
  );
  return answer.task;
}

// --- edit ---

/**
 * `PUT /v1/tasks/{task}/fields` with the given hub fields; the answer's row enters the store (not after a sign-out).
 */
export async function putFields(context: TasksContext, task: TaskRow, fields: WorkFields): Promise<TaskRow> {
  if (Object.keys(fields).length === 0) return task;
  const generation = context.store.generation;
  const answer = await context.client.request('PUT', `/v1/tasks/${encodeURIComponent(task.task_id)}/fields`, {
    body: fields,
  });
  if (!isRecord(answer) || !isTaskRow(answer.task) || answer.task.task_id !== task.task_id) {
    throw new HubError('unavailable', 200);
  }
  // an answer after a sign-out writes nothing into the next person's store
  if (context.store.generation === generation) putTasks(context.store, [answer.task]);
  return answer.task;
}

/** The hub fields of `next` that differ from `row`. */
export function changedFields(row: TaskRow, next: Required<HubFields>): HubFields {
  return {
    ...(next.status !== taskStatus(row) && { status: next.status }),
    ...(next.urgency !== taskUrgency(row) && { urgency: next.urgency }),
    ...(next.assignee_id !== taskAssignee(row) && { assignee_id: next.assignee_id }),
    ...(next.topic_id !== taskTopic(row) && { topic_id: next.topic_id }),
  };
}

/** Whether the sealed fields differ. */
export const metaChanged = (a: TicketMeta, b: TicketMeta): boolean =>
  META_FIELDS.some((field) => a[field] !== b[field]);

/** Writes the full set of the sealed fields as a new `task.meta` (module comment); returns its `scope_seq`. */
export async function writeMeta(context: TasksContext, task: TaskRow, input: MetaInput): Promise<number> {
  const generation = context.store.generation;
  writerState(context, task.org_id, task.wg_id);
  const meta = metaBody(input);
  const event = await sealWg(context, task.org_id, task.wg_id, task.task_id, 'task.meta', sealedBody(meta, true));
  const answer = await context.client.request('POST', '/v1/events', { body: { events: [{ event }] } });
  const result = isRecord(answer) && Array.isArray(answer.results) ? answer.results[0] : null;
  if (!isRecord(result) || result.scope_id !== task.wg_id || !Number.isSafeInteger(result.scope_seq)) {
    throw new HubError('unavailable', 200);
  }
  const seq = result.scope_seq as number;
  // an answer after a sign-out writes nothing into the next person's store: no own event, no reload of the row
  if (context.store.generation !== generation) return seq;
  await context.ingest(task.org_id, task.wg_id, [{ scope_seq: seq, received_at: null, event }]);
  await loadTask(context, task.task_id).catch(() => null);
  return seq;
}

/** The task's own `task.meta` entries the reader has (verified or locked), oldest first. */
function ownMeta(state: StoreState, task: TaskRow): EventEntry[] {
  const scope = state.events[task.wg_id];
  if (scope === undefined) return [];
  return [...scope.entries.values()]
    .filter(
      (entry) =>
        (entry.status === 'verified' || entry.status === 'locked') &&
        entry.header!.kind === TITLE_KIND &&
        entry.header!.task === task.task_id,
    )
    .sort((a, b) => a.scopeSeq - b.scopeSeq);
}

/** Whether every sealed field of the task is named by one of its verified `task.meta` the reader has. */
function metaComplete(entries: readonly EventEntry[]): boolean {
  const carried = new Set(
    entries.flatMap((entry) =>
      entry.status === 'verified' && isRecord(entry.body)
        ? META_FIELDS.filter((field) => typeof (entry.body as Record<string, unknown>)[field] === 'string')
        : [],
    ),
  );
  return carried.size === META_FIELDS.length;
}

/** Whether the newest `task.meta` of `task` is locked (this browser holds no key for it): its fields are unknown. */
export const selectMetaLocked =
  (task: TaskRow) =>
  (state: StoreState): boolean =>
    ownMeta(state, task).at(-1)?.status === 'locked';

/**
 * The current sealed fields of `task`, read from the hub before an edit: its own `task.meta` (filter `task=`), newest
 * first, until every field is named (a device's title carries the title only) or the start is reached. `meta_locked`
 * when the newest one cannot be opened or did not verify; `unauthorized` when a sign-out came while it read (nothing of
 * that read enters the store); any failure to read is passed on – nothing is written over unknown fields.
 */
export async function readMeta(context: TasksContext, task: TaskRow): Promise<TicketMeta> {
  const generation = context.store.generation;
  const query = { kinds: [TITLE_KIND], task: task.task_id };
  let found = false;
  for (let before: number | null = NEWEST; before !== null;) {
    // a page that leads no further back is `unavailable` (`eventsBefore`): the loop always ends
    const read = await eventsBefore(context.client, task.wg_id, query, before, PAGE_MAX);
    // a page read after a sign-out enters nothing into the next person's store, and no edit is built on it
    if (context.store.generation !== generation) throw new SendError('unauthorized');
    await context.ingest(task.org_id, task.wg_id, read.events);
    // a sign-out while the page entered the store: nothing is judged or built on the next person's store
    if (context.store.generation !== generation) throw new SendError('unauthorized');
    // the newest task.meta read must have verified (or be locked): one that did not leaves its fields unknown, and an
    // edit built on an older one would write over them (as `readTaskFields`)
    const newest = read.events.at(-1);
    if (!found && newest !== undefined && !settled(context.store.getState(), task.wg_id, newest.scope_seq)) {
      throw new SendError('meta_locked');
    }
    found ||= newest !== undefined;
    before = metaComplete(ownMeta(context.store.getState(), task)) ? null : read.nextBefore;
  }
  const state = context.store.getState();
  if (selectMetaLocked(task)(state)) throw new SendError('meta_locked');
  return selectMeta(task.wg_id, task.task_id)(state) ?? EMPTY_META;
}

const INPUT_OF = {
  title: 'title',
  description: 'description',
  github_org: 'githubOrg',
  github_repo: 'githubRepo',
} as const satisfies Record<(typeof META_FIELDS)[number], keyof MetaInput>;

/**
 * The input of an edit whose form showed `shown`: each field the person left as shown takes the `current` value (read
 * from the hub just before), each field the person changed keeps the input.
 */
export function keepUnchanged(current: TicketMeta, shown: TicketMeta, input: MetaInput): MetaInput {
  const pick = (field: (typeof META_FIELDS)[number]) =>
    input[INPUT_OF[field]] === shown[field] ? current[field] : input[INPUT_OF[field]];
  return {
    title: pick('title'),
    description: pick('description'),
    githubOrg: pick('github_org'),
    githubRepo: pick('github_repo'),
  };
}

/**
 * Changes the sealed fields of `task`: reads the current ones first (`readMeta`), then writes the full changed set –
 * only when it differs; returns the new `scope_seq`, or null when nothing changed. Edits of one task run one at a
 * time, each on a fresh read after the one before was written (`queued`, as `editTaskFields`).
 */
export function editMeta(
  context: TasksContext,
  task: TaskRow,
  change: (current: TicketMeta) => MetaInput,
): Promise<number | null> {
  return queued(context.store, `meta ${task.task_id}`, async () => {
    writerState(context, task.org_id, task.wg_id);
    const current = await readMeta(context, task);
    const next = change(current);
    return metaChanged(metaBody(next), current) ? writeMeta(context, task, next) : null;
  });
}

/**
 * "Start agent": `text` as the task's first prompt – after the execution device step of the send sequence (a workgroup
 * without a device gets one where the user may assign it, `ensureDevice`) – returns the new main session's ID and
 * reloads the row. `onAssigning` is called when an assignment starts, `onPosting` right before the prompt goes to the
 * hub (`POST /v1/tasks/{task}/prompts`), after the device step, and awaited: what it throws ends the start with nothing
 * sent. A failure before it sent nothing, one after it may have started the agent (`answerInDoubt` of `send.ts`).
 */
export async function startAgent(
  context: TasksContext,
  task: TaskRow,
  text: string,
  onAssigning?: () => void,
  onPosting?: () => void | Promise<void>,
): Promise<string> {
  writerState(context, task.org_id, task.wg_id);
  const event = await prepareFollowUp(context, task, text);
  await ensureDevice(context, task.org_id, task.wg_id, onAssigning);
  await onPosting?.();
  const session = await sendFollowUp(context, task, event);
  await loadTask(context, task.task_id).catch(() => null);
  return session;
}

// --- people ---

/**
 * The members that may be a task's person: the active users of the org – people and agent accounts (ADR-071) – by ID.
 * A user's own-identity agent (ADR-082) is no member of its own; the hub refuses it.
 */
export function assignablePeople(state: OrgState): string[] {
  return [...state.principals.values()]
    .filter((p) => p.kind === USER && p.removedSeq === null)
    .sort((a, b) => Number(a.id > b.id) - Number(a.id < b.id))
    .map((p) => p.id);
}

// --- topics ---

/** A topic of the organization. */
export interface Topic {
  readonly id: string;
  readonly name: string;
}

const topicsOf = memoize((scope: ScopeEvents): readonly Topic[] => {
  const names = new Map<string, string>();
  const entries = [...scope.entries.values()]
    .filter((entry) => entry.status === 'verified' && entry.header!.kind === TOPIC_KIND)
    .sort((a, b) => a.scopeSeq - b.scopeSeq);
  for (const entry of entries) {
    const name = isRecord(entry.body) ? entry.body.name : undefined;
    if (typeof name === 'string') names.set(entry.header!.ref as string, name);
  }
  return (
    [...names]
      .map(([id, name]) => ({ id, name }))
      // by the raw name in code-point order, as the agent tool sorts them (never by the browser's locale)
      .sort((a, b) => byCodePoints(a.name, b.name) || byCodePoints(a.id, b.id))
  );
});

const NO_TOPICS: readonly Topic[] = [];

/** The topics of `org` by name (the newest verified `topic.profile` of each `ref`). */
export const selectTopics =
  (org: string) =>
  (state: StoreState): readonly Topic[] => {
    const scope = state.events[org];
    return scope === undefined ? NO_TOPICS : topicsOf(scope);
  };

/** Pulls the topics of `org` once per sign-in (newest pages first). */
export function loadTopics(context: TasksContext, org: string): Promise<number> {
  return pullOnce(context, org, org, { kinds: [TOPIC_KIND], pages: TOPIC_PAGES });
}

/** Reads the topics of `org` again (newest pages first): at every visit of a page whose content they are - the list of
 *  topics and the shell of a topic (WM-18; 06-web.md section 12.2a: a page reads what it shows at every visit). */
export function readTopics(context: TasksContext, org: string): Promise<number> {
  return pullEvents(context, org, org, { kinds: [TOPIC_KIND], pages: TOPIC_PAGES });
}

/**
 * The topic name trimmed as the agent tool's `strip()` (`stripped`), or null when it is empty, longer than 100
 * characters (code points, as the tool counts) or not one line.
 */
export function topicName(input: string): string | null {
  const name = stripped(input);
  return name !== '' && codePoints(name) <= TOPIC_MAX && !/[\r\n]/.test(name) ? name : null;
}

/** Creates a topic (`ref` = a new topic ID) or renames `id`; returns the topic ID. Any member of the org. */
export async function createTopic(context: TasksContext, org: string, input: string, id?: string): Promise<string> {
  const name = topicName(input);
  if (name === null) throw new SendError('request_invalid');
  return writeOrgEvent(context, org, TOPIC_KIND, { name }, id);
}
