// Who started whom (ADR-715, 06-web.md section 5.3a): the start tree of the sessions of an organization, read from the
// hub in one request (`GET /v1/orgs/{org}/session-starts`; its `task` parameter serves the agent tool, the tree of one
// task in the web client is the task's tab "Sessions") and read again when the live channel tells of a change. The page
// shows the hub's read as it is (owner rule 2026-12-10: "Das Frontend zeigt an, was in der Datenbank steht."): no
// session of the live channel is merged into it and no figure is counted here. No React here; the screen is
// `ui/screens/starts/StartsScreen.tsx`.
//
// - `loadStarts`: the one read with the hub's figures of the head (`totals`) and of each creator's card (`creators`);
//   the task rows enter the `tasks` slice like the rows of a task list (their titles come from the event reader), each
//   task's state (its attention record's `work_state`, the ring and word of its row) and group stay with the read and
//   never enter the shared `attention` slice; an answer that does not fit the contract is `unavailable`. `setPin`
//   pins a task for the signed-in person (`PUT` / `DELETE /v1/tasks/{task}/pin`), stored on the hub (E-50): the hub
//   lists it first, so it stands first in its group and its creator's card first.
// - `changedSince`: whether the live channel brought a session the read does not show (`session` frames into the
//   `tasks` slice), changed the model of one it shows, or brought an attention record of a listed task newer than the
//   read's (`attention` frames): the view reads again then, so group, ring and figures change together. It compares
//   what the store held, not times: a session committed just after the read's snapshot but started before its
//   `generated_at` counts as well.
// - `startTree`: the nodes. A task's main sessions hang below its creator; a creator is the session the hub named (the
//   asking session of a captured task or an orchestrator; itself a node of the tree when its task is listed, else a
//   node of its own at the top), else the agent or the person, else "not recorded". The order is the read's: pinned tasks first, then the newest activity; the
//   top nodes in the order of the best placed task each holds (also below an orchestrator that is itself a node), a
//   node's subagents oldest first, then the tasks it created in the read's order.
// - `startLines`: the lines of the windowed list. Below a creator its tasks stand in up to four groups ("Waiting",
//   "Running", "No agent", "Finished", `START_GROUPS`; a group without a task is left out) as the hub names each
//   task's group, in the read's order within a group; while a task of a creator has no group, that creator's tasks
//   stand ungrouped as one list. Open at first: the signed-in person's card (else the first), "Waiting" and "Running"
//   (else the first group). The figures of a card's head and of a group are the hub's (`creators`), none without them.
// - Shown per session: the short ID (`shortId`), the model (`modelName`; its family picks the colour, `modelFamily`),
//   the start time and how many subagents it started. Nothing of a session's content.
import { modelName } from '../chat/claude';
import { parseTime } from '../encoding/time';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { isTaskRow, putTasks, type SessionEntry, type TaskRow, type TasksState } from '../store/slices/tasks';
import { type AttentionRow, type AttentionState, isAttentionRow, type WorkState } from '../store/slices/attention';
import type { StoreState } from '../store/store';
import type { TasksContext } from '../tasks/pull';

/** The most tasks and sessions one read lists (`contracts/api/session-starts.response.json`). */
export const TASKS_MAX = 200;
export const SESSIONS_MAX = 5000;

export interface StartSession {
  readonly session_id: string;
  readonly task_id: string;
  readonly parent_session_id: string | null;
  readonly model_id: string | null;
  readonly created_at: string;
}

export interface StartCreator {
  readonly kind: 'user' | 'agent';
  readonly id: string;
  /**
   * The creator's session - the one that captured the task with `person.request`, or the orchestrator an agent is bound
   * to - only when the signed-in person reads it.
   */
  readonly session: StartSession | null;
}

/** The groups of a creator's tasks on the page as the hub names them (`start_task.group`), in their order. */
export const START_GROUPS = ['waiting', 'running', 'noagent', 'finished'] as const;
export type StartGroup = (typeof START_GROUPS)[number];

/** The version of a task's attention record in the read (`changedSince`: a newer one in the store reads again). */
export interface RecordVersion {
  readonly updatedAt: string;
  readonly seq: number;
}

export interface StartTask {
  readonly task: TaskRow;
  readonly pinned_at: string | null;
  readonly creator: StartCreator | null;
  /** The task's state as this read names it (its attention record's `work_state`): the ring and word of its row;
   *  null without a record, with a state this client does not know, and from an older hub. */
  readonly state: WorkState | null;
  /** The version of that record, null without one; kept also for a record whose state this client does not know. */
  readonly record: RecordVersion | null;
  /** Whether the answer carried the field `attention` at all (an older hub does not: its answers never ask for a new
   *  read because of an attention record, `changedSince`). */
  readonly recorded: boolean;
  /** The task's group as the hub names it, null without one (and from an older hub). */
  readonly group: StartGroup | null;
}

/** The figures of a creator's card as the hub counted them (`start_count`): its distinct tasks and per group its
 *  tasks (null while a task of the creator has no group). */
export interface CardCounts {
  readonly tasks: number;
  readonly groups: Readonly<Record<StartGroup, number>> | null;
}

export interface Starts {
  readonly generatedAt: string;
  readonly tasks: readonly StartTask[];
  /** Tasks the read left out (beyond `TASKS_MAX`). */
  readonly more: number;
  readonly sessions: readonly StartSession[];
  /** The read cut the sessions at `SESSIONS_MAX`. */
  readonly sessionsCut: boolean;
  /** The figures of the head as the hub counted them over every session of the listed tasks (owner rule 2026-12-10:
   *  the client counts nothing): the sessions and per model (null: none known), most used first. */
  readonly totals: StartTotals;
  /** The figures of each creator's card by its key (`originKey`), as the hub counted them; null in a cut read and
   *  from an older hub (the page then shows no figure of a card). */
  readonly creators: ReadonlyMap<string, CardCounts> | null;
  /** The sessions the store held when the read was sent (`changedSince`). */
  readonly seen: ReadonlySet<string>;
  /** The versions of the attention records the store held when the read was sent, by task (`versionKey`). */
  readonly held: ReadonlyMap<string, string>;
}

/** What the store held when a read was sent - its sessions and the versions of its attention records - kept also for a
 *  read that failed, so the next read is asked for only by what came after it (`changedSince`, `sessionSince`). */
export interface Sent {
  readonly sessions: ReadonlySet<string>;
  readonly records: ReadonlyMap<string, string>;
}

/** The version of an attention record as one text (`updated_at` and `seq`), to tell the same version again. */
export const versionKey = (record: { readonly updated_at: string; readonly seq: number }): string =>
  `${record.updated_at} ${record.seq}`;

/** What the store holds now, taken as a read is sent. */
export function sentFrom(state: StoreState): Sent {
  return {
    sessions: new Set(Object.values(state.tasks.sessions).map((entry) => entry.row.session_id)),
    records: new Map(Object.values(state.attention.rows).map((row) => [row.task_id, versionKey(row)])),
  };
}

export interface StartTotals {
  readonly sessions: number;
  readonly models: readonly { readonly model: string | null; readonly count: number }[];
}

const isText = (value: unknown): value is string => typeof value === 'string' && value !== '';
const isTextOrNull = (value: unknown): value is string | null => value === null || isText(value);
const isTime = (value: unknown): value is string => {
  if (!isText(value)) return false;
  try {
    parseTime(value);
    return true;
  } catch {
    return false;
  }
};

export function isStartSession(value: unknown): value is StartSession {
  return (
    isRecord(value) &&
    isText(value.session_id) &&
    isText(value.task_id) &&
    isTextOrNull(value.parent_session_id) &&
    isTextOrNull(value.model_id) &&
    isTime(value.created_at)
  );
}

const isCreator = (value: unknown): value is StartCreator =>
  isRecord(value) &&
  (value.kind === 'user' || value.kind === 'agent') &&
  isText(value.id) &&
  (value.session === null || isStartSession(value.session));

const isGroup = (value: unknown): value is StartGroup => START_GROUPS.includes(value as StartGroup);

/** A task of the answer: its row (with its attention record, `task_row.attention`), pin, creator and group. */
interface ListedStart {
  readonly task: TaskRow & { readonly attention?: unknown };
  readonly pinned_at: string | null;
  readonly creator: StartCreator | null;
  readonly group?: StartGroup | null;
}

const isListedStart = (value: unknown): value is ListedStart =>
  isRecord(value) &&
  isTaskRow(value.task) &&
  (value.pinned_at === null || isTime(value.pinned_at)) &&
  (value.creator === null || isCreator(value.creator)) &&
  (value.group === undefined || value.group === null || isGroup(value.group));

const isCount = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;

const isGroups = (value: unknown): value is Record<StartGroup, number> =>
  isRecord(value) &&
  Object.keys(value).length === START_GROUPS.length &&
  START_GROUPS.every((group) => isCount(value[group]));

const isStartCount = (value: unknown): value is { readonly creator: StartCreator | null } & CardCounts =>
  isRecord(value) &&
  (value.creator === null || isCreator(value.creator)) &&
  isCount(value.tasks) &&
  value.tasks > 0 &&
  (value.groups === null || isGroups(value.groups));

/** The `creators` of an answer: absent (an older hub) or null (a cut read) is no figure, a list of `start_count`s
 *  the figures by card key; `undefined` for another form (the answer is refused). */
function readCreators(value: unknown): ReadonlyMap<string, CardCounts> | null | undefined {
  if (value === undefined || value === null) return null;
  if (!Array.isArray(value) || !value.every(isStartCount)) return undefined;
  return new Map(value.map((item) => [originKey(item.creator), { tasks: item.tasks, groups: item.groups }]));
}

/** The task's own record of an answer by its version alone (its task, `updated_at` and `seq`), whatever its state. */
const ownVersion = (attention: unknown, task: string): RecordVersion | null =>
  isRecord(attention) && attention.task_id === task && isTime(attention.updated_at) && isCount(attention.seq)
    ? { updatedAt: attention.updated_at, seq: attention.seq }
    : null;

/** A task of the answer as the page uses it: the row without its record, the record's state and version, the group;
 *  a record of another task names nothing, one with a state this client does not know names its version only. */
function startTask(item: ListedStart): StartTask {
  const { task, pinned_at, creator, group } = item;
  const { attention, ...row } = task;
  const record = ownVersion(attention, row.task_id);
  return {
    task: row,
    pinned_at,
    creator,
    state: record !== null && isAttentionRow(attention) ? (attention.work_state ?? null) : null,
    record,
    recorded: Object.prototype.hasOwnProperty.call(task, 'attention'),
    group: group ?? null,
  };
}

const isModelTotal = (value: unknown): boolean =>
  isRecord(value) && isTextOrNull(value.model) && isCount(value.count) && value.count > 0;

const isTotals = (value: unknown): value is StartTotals =>
  isRecord(value) && isCount(value.sessions) && Array.isArray(value.models) && value.models.every(isModelTotal);

/**
 * The start tree of `org`; the task rows enter the store (not after a sign-out), their attention records do not: the
 * page groups, rings and counts from this answer alone, never from a record another page left in the store. A hub
 * must not slip in another org's task or a session of a task it did not list: such rows are left out.
 */
export async function loadStarts(
  context: TasksContext,
  org: string,
  sent: Sent = sentFrom(context.store.getState()),
): Promise<Starts> {
  const generation = context.store.generation;
  const body = await context.client.request('GET', `/v1/orgs/${encodeURIComponent(org)}/session-starts`);
  const creators = isRecord(body) ? readCreators(body.creators) : undefined;
  const valid =
    isRecord(body) &&
    isTime(body.generated_at) &&
    Array.isArray(body.tasks) &&
    body.tasks.every(isListedStart) &&
    isCount(body.more) &&
    Array.isArray(body.sessions) &&
    body.sessions.every(isStartSession) &&
    typeof body.sessions_cut === 'boolean' &&
    isTotals(body.totals) &&
    creators !== undefined;
  if (!valid) throw new HubError('unavailable', 200);
  const tasks = (body.tasks as ListedStart[]).filter((item) => item.task.org_id === org).map(startTask);
  const listed = new Set(tasks.map((item) => item.task.task_id));
  // an answer after a sign-out writes nothing into the next person's store
  if (context.store.generation === generation) {
    putTasks(
      context.store,
      tasks.map((item) => item.task),
    );
  }
  return {
    generatedAt: body.generated_at as string,
    tasks,
    more: body.more as number,
    sessions: (body.sessions as StartSession[]).filter((item) => listed.has(item.task_id)),
    sessionsCut: body.sessions_cut as boolean,
    totals: body.totals as StartTotals,
    creators,
    seen: sent.sessions,
    held: sent.records,
  };
}

/** Pins `task` for the signed-in person (`pinned` true: first in its group, its creator's card first) or removes the
 *  pin. */
export async function setPin(context: TasksContext, task: string, pinned: boolean): Promise<void> {
  if (pinned) await context.client.request('PUT', `/v1/tasks/${encodeURIComponent(task)}/pin`, { body: {} });
  else await context.client.request('DELETE', `/v1/tasks/${encodeURIComponent(task)}/pin`);
}

/** A session row of the store as a node of the tree. */
export function fromEntry(entry: SessionEntry): StartSession {
  const row = entry.row as unknown as Readonly<Record<string, unknown>>;
  return {
    session_id: entry.row.session_id,
    task_id: entry.row.task_id,
    parent_session_id: typeof row.parent_session_id === 'string' ? row.parent_session_id : null,
    model_id: entry.row.model_id ?? null,
    created_at: entry.row.created_at,
  };
}

/** Whether the record `row` is newer than the read's version `read` (by `updated_at`, then `seq`; none: any is). */
const newer = (row: AttentionRow, read: RecordVersion | null): boolean => {
  if (read === null) return true;
  const delta = parseTime(row.updated_at) - parseTime(read.updatedAt);
  return delta > 0 || (delta === 0 && row.seq > read.seq);
};

/** Whether the store holds a session of `org` that it did not hold when a read was sent (also a read that failed). */
export function sessionSince(sent: Sent, org: string, sessions: TasksState['sessions']): boolean {
  return Object.values(sessions).some((entry) => entry.row.org_id === org && !sent.sessions.has(entry.row.session_id));
}

/**
 * Whether the live channel brought a change of `org` the read does not show (module comment), so the view reads the
 * hub again: a session that reached the store after the read was sent and that the read does not list (started since,
 * also in a task created since), a listed session whose model changed since, or an attention record of a listed task
 * that reached the store after the read was sent and is newer than the answer's (an `attention` frame: its group, ring
 * and the hub's counts change together with the next read). A session or record the store held already in that version
 * when the read was sent asks nothing, so an answer without a record (an explicit null) or with a state this client
 * does not know never asks again and again; an answer of an older hub, without the field, asks nothing for a record.
 */
export function changedSince(
  starts: Starts,
  org: string,
  sessions: TasksState['sessions'],
  records: AttentionState['rows'],
): boolean {
  const known = new Map(starts.sessions.map((item) => [item.session_id, item]));
  const session = Object.values(sessions).some((entry) => {
    if (entry.row.org_id !== org) return false;
    const read = known.get(entry.row.session_id);
    if (read === undefined) return !starts.seen.has(entry.row.session_id);
    const model = fromEntry(entry).model_id;
    return model !== null && model !== read.model_id;
  });
  return (
    session ||
    starts.tasks.some((item) => {
      if (!item.recorded) return false;
      const stored = records[item.task.task_id];
      if (stored === undefined || starts.held.get(item.task.task_id) === versionKey(stored)) return false;
      return newer(stored, item.record);
    })
  );
}

/**
 * Why a creator's session created tasks: an orchestrator an agent is bound to, or a session that asked a person with
 * `person.request` (the creator is that person, `user`).
 */
export type SessionRole = 'orchestrator' | 'asking';

/** Who a top node is: a creator's session, an agent, a person, or nobody the hub recorded. */
export type Origin =
  | { readonly kind: 'session'; readonly session: StartSession; readonly role: SessionRole }
  | { readonly kind: 'agent' | 'user'; readonly id: string }
  | { readonly kind: 'unknown' };

export type StartNode =
  | {
      readonly kind: 'session';
      readonly key: string;
      readonly session: StartSession;
      /** The task row when the session is a main session of a listed task. */
      readonly task: StartTask | null;
      /** The role of a creator's session at the top (its own task is not listed), null on every other node. */
      readonly role: SessionRole | null;
      readonly children: readonly StartNode[];
    }
  | { readonly kind: 'origin'; readonly key: string; readonly origin: Origin; readonly children: readonly StartNode[] };

const byStart = (a: StartSession, b: StartSession): number =>
  parseTime(a.created_at) - parseTime(b.created_at) ||
  Number(a.session_id > b.session_id) - Number(a.session_id < b.session_id);

/** The key of a creator's card: its session where named, else its kind and ID, else `unknown` (the hub's
 *  `creator_key`, so the hub's figures of a card find it). */
function originKey(creator: StartCreator | null): string {
  if (creator === null) return 'unknown';
  return creator.session === null ? `${creator.kind}:${creator.id}` : `session:${creator.session.session_id}`;
}

const originOf = (creator: StartCreator | null): Origin => {
  if (creator === null) return { kind: 'unknown' };
  return creator.session === null
    ? { kind: creator.kind, id: creator.id }
    : { kind: 'session', session: creator.session, role: creator.kind === 'agent' ? 'orchestrator' : 'asking' };
};

/** The tree (module comment) of the read, exactly as the hub answered it. */
export function startTree(starts: Starts): StartNode[] {
  const sessions = [...starts.sessions].sort(byStart);
  const ids = new Set(sessions.map((item) => item.session_id));
  const children = new Map<string, StartSession[]>();
  const mains = new Map<string, StartSession[]>();
  for (const item of sessions) {
    if (item.parent_session_id === null) mains.set(item.task_id, [...(mains.get(item.task_id) ?? []), item]);
    else children.set(item.parent_session_id, [...(children.get(item.parent_session_id) ?? []), item]);
  }
  const taskOf = new Map(starts.tasks.map((item) => [item.task.task_id, item]));
  // the main sessions each origin started, in the order of the read's tasks
  const started = new Map<string, StartSession[]>();
  const origins: { readonly key: string; readonly origin: Origin }[] = [];
  for (const item of starts.tasks) {
    const key = originKey(item.creator);
    if (!started.has(key)) {
      started.set(key, []);
      origins.push({ key, origin: originOf(item.creator) });
    }
    started.get(key)!.push(...(mains.get(item.task.task_id) ?? []));
  }
  const placed = new Set<string>();
  // each session is built once: the descent into one sibling may place a later sibling (a cycle of creators), so
  // `placed` is checked again right before each one is built, never only before the descent
  const buildAll = (list: readonly StartSession[]): StartNode[] => {
    const built: StartNode[] = [];
    for (const session of list) if (!placed.has(session.session_id)) built.push(build(session));
    return built;
  };
  const build = (session: StartSession): StartNode => {
    placed.add(session.session_id);
    const own = children.get(session.session_id) ?? [];
    // tasks this session created (an orchestrator that is itself a node), after its own subagents
    const tasks = started.get(`session:${session.session_id}`) ?? [];
    // a main session reaches `build` only as a main session of a listed task
    const main = session.parent_session_id === null ? taskOf.get(session.task_id)! : null;
    return {
      kind: 'session',
      key: session.session_id,
      session,
      task: main,
      role: null,
      children: buildAll([...own, ...tasks]),
    };
  };
  // origins whose session is a node of the tree hang there; build the others' trees first so that a task an inner
  // orchestrator created is found below it, never twice
  const inside = (origin: Origin): boolean => origin.kind === 'session' && ids.has(origin.session.session_id);
  const roots: StartNode[] = [];
  for (const { key, origin } of origins) {
    if (inside(origin)) continue;
    const nodes = buildAll(started.get(key)!);
    if (origin.kind === 'session')
      roots.push({ kind: 'session', key, session: origin.session, task: null, role: origin.role, children: nodes });
    else roots.push({ kind: 'origin', key, origin, children: nodes });
  }
  // an orchestrator inside the tree whose own task was not reached from any root (a cycle of creators): its tasks
  // become a top node, so nothing the read listed is left out
  for (const { key, origin } of origins) {
    if (!inside(origin)) continue;
    const left = buildAll(started.get(key)!);
    if (left.length > 0) roots.push({ kind: 'origin', key, origin, children: left });
  }
  // the top nodes in the order of the best placed task each holds (a pinned task below an orchestrator that is itself
  // a node of another task's tree still brings that tree to the top)
  const rank = new Map(starts.tasks.map((item, index) => [item.task.task_id, index]));
  const best = (node: StartNode): number =>
    Math.min(
      node.kind === 'session' && node.task !== null ? rank.get(node.task.task.task_id)! : Infinity,
      ...node.children.map(best),
    );
  const order = new Map(roots.map((root) => [root, best(root)]));
  // top nodes without a session (their tasks' sessions were cut) keep their order at the end
  return roots.sort((a, b) => order.get(a)! - order.get(b)! || 0);
}

export interface StartRow {
  readonly node: StartNode;
  readonly depth: number;
}

export interface TaskGroup {
  readonly group: StartGroup;
  /** The nodes of the group in the read's order (pinned first, then the newest activity). */
  readonly nodes: readonly StartNode[];
}

/**
 * The nodes below a creator in the groups the hub named for their tasks (`StartTask.group`): only groups with a node,
 * in the order of `START_GROUPS`; null while one of them has no group (no record, a state the hub does not group, an
 * older hub, or a node without a task), so the creator's tasks stand ungrouped as one list, never one of them in a
 * wrong group. Every main session stays a row: a task with two main sessions has both in its group.
 */
export function groupTasks(nodes: readonly StartNode[]): TaskGroup[] | null {
  const by = new Map<StartGroup, StartNode[]>();
  for (const node of nodes) {
    const group = node.kind === 'session' && node.task !== null ? node.task.group : null;
    if (group === null) return null;
    by.set(group, [...(by.get(group) ?? []), node]);
  }
  return START_GROUPS.filter((group) => by.has(group)).map((group) => ({ group, nodes: by.get(group)! }));
}

/**
 * The cards (by key, `originKey`) of which a listed task has no group: decided over every task the read lists for the
 * creator, also one whose sessions a cut left out, so such a card stands ungrouped although its rows that are left all
 * have a group (06-web.md section 5.3a).
 */
export function ungroupedCards(tasks: readonly StartTask[]): ReadonlySet<string> {
  return new Set(tasks.filter((item) => item.group === null).map((item) => originKey(item.creator)));
}

const NO_CARDS: ReadonlySet<string> = new Set();

/** The groups open at first: "Waiting" and "Running"; a creator with neither, its first group. */
export function groupsOpenAtFirst(groups: readonly StartGroup[]): ReadonlySet<StartGroup> {
  const open = groups.filter((group) => group === 'waiting' || group === 'running');
  return new Set(open.length > 0 ? open : groups.slice(0, 1));
}

/** The creator's card open at first: the signed-in person's own, else the first card; null without a card. */
export function cardOpenAtFirst(roots: readonly StartNode[], me: string | null): string | null {
  const own = roots.find((root) => root.kind === 'origin' && root.origin.kind === 'user' && root.origin.id === me);
  return (own ?? roots[0])?.key ?? null;
}

/** The key of a group row: its card's key and the group (never the key of a node, which is a session ID or a kind). */
export const groupKey = (card: string, group: StartGroup): string => `group:${card}:${group}`;

/** A line of the flat list: a node of the tree, or the row of a group below a creator. */
export type StartLine =
  | {
      readonly kind: 'node';
      readonly row: StartRow;
      /** The head of a creator's card (depth 0): the hub's figures of the card; null on every other row, in a cut read
       *  and from an older hub. */
      readonly counts: CardCounts | null;
      /** Whether what the row started is shown (a row without children: true). */
      readonly open: boolean;
    }
  | {
      readonly kind: 'group';
      readonly key: string;
      readonly card: string;
      readonly group: StartGroup;
      /** The group's tasks as the hub counted them; null without the hub's figures. */
      readonly count: number | null;
      /** The place of the group in its card (0: the first, which has no divider above it). */
      readonly index: number;
      readonly open: boolean;
    };

/**
 * The lines of the page: per creator its head, then its groups (only those with a task) each with the tasks below it
 * when the group is open, each task with its subtree as far as it is open; while a task of the creator has no group,
 * its tasks follow the head ungrouped (`groupTasks` null, or the card in `ungrouped`: a listed task of the creator
 * without a group, also one without a row, `ungroupedCards`). The figures are the hub's (`creators`, by the card's
 * key; none without them), never counted here. `isOpen` takes a row's key and whether it is open at first
 * (`cardOpenAtFirst`, `groupsOpenAtFirst`; what a session started is closed at first) and answers what the person
 * chose, so a choice holds over a new read.
 */
export function startLines(
  roots: readonly StartNode[],
  creators: Starts['creators'],
  me: string | null,
  isOpen: (key: string, atFirst: boolean) => boolean,
  ungrouped: ReadonlySet<string> = NO_CARDS,
): StartLine[] {
  const lines: StartLine[] = [];
  const subtree = (node: StartNode, depth: number): void => {
    const open = node.children.length === 0 || isOpen(node.key, false);
    lines.push({ kind: 'node', row: { node, depth }, counts: null, open });
    if (node.children.length > 0 && open) for (const child of node.children) subtree(child, depth + 1);
  };
  const own = cardOpenAtFirst(roots, me);
  for (const root of roots) {
    const groups = ungrouped.has(root.key) ? null : groupTasks(root.children);
    const counts = creators?.get(root.key) ?? null;
    const open = root.children.length === 0 || isOpen(root.key, root.key === own);
    lines.push({ kind: 'node', row: { node: root, depth: 0 }, counts, open });
    if (root.children.length === 0 || !open) continue;
    if (groups === null) {
      // a task without a group: the creator's tasks as one list
      for (const node of root.children) subtree(node, 1);
      continue;
    }
    const atFirst = groupsOpenAtFirst(groups.map((item) => item.group));
    groups.forEach(({ group, nodes }, index) => {
      const key = groupKey(root.key, group);
      const open = isOpen(key, atFirst.has(group));
      const count = counts?.groups?.[group] ?? null;
      lines.push({ kind: 'group', key, card: root.key, group, count, index, open });
      if (open) for (const node of nodes) subtree(node, 1);
    });
  }
  return lines;
}

/** `0193000a-1b2c`: the first two groups of a session ID. */
export const shortId = (id: string): string => id.split('-').slice(0, 2).join('-');

export type ModelFamily = 'fable' | 'opus' | 'sonnet' | 'haiku' | 'other';

/** The family of a model (it picks the colour of the model's badge; the badge always names the model). */
export function modelFamily(model: string | null): ModelFamily {
  const family = model === null ? null : (/^claude-([a-z]+)-/.exec(model)?.[1] ?? null);
  return family === 'fable' || family === 'opus' || family === 'sonnet' || family === 'haiku' ? family : 'other';
}

/** The name of a model as Claude Code shows it, null when no model is known. */
export const modelLabel = (model: string | null): string | null => (model === null ? null : modelName(model));
