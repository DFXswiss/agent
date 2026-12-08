// Who started whom (ADR-715, 06-web.md section 5.3a): the start tree of the sessions of an organization, read from the
// hub in one request (`GET /v1/orgs/{org}/session-starts`; its `task` parameter serves the agent tool, the tree of one
// task in the web client is the task's tab "Sessions") and kept up to date by the live channel. No React here; the
// screen is `ui/screens/starts/StartsScreen.tsx`.
//
// - `loadStarts`: the one read; the task rows enter the `tasks` slice like the rows of a task list (their titles come
//   from the event reader), an answer that does not fit the contract is `unavailable`. `setPin` pins a task to the top
//   for the signed-in person (`PUT` / `DELETE /v1/tasks/{task}/pin`), stored on the hub (E-50).
// - `liveSessions`: the sessions the live channel brought (`session` frames into the `tasks` slice) of the tasks the
//   read listed that the read did not have yet - a session started since - and those whose model changed since (the
//   badge and the totals follow it); `unknownTask` tells a session of a task the read did not list that reached the
//   store after the read was sent (a task created since: the view reads again). It compares what the store held, not
//   times: a session committed just after the read's snapshot but started before its `generated_at` counts as well.
// - `startTree`: the nodes. A task's main sessions hang below its creator; a creator is the session the hub named (the
//   asking session of a captured task or an orchestrator; itself a node of the tree when its task is listed, else a
//   node of its own at the top), else the agent or the person, else "not recorded". The order is the read's: pinned tasks first, then the newest activity; the
//   top nodes in the order of the best placed task each holds (also below an orchestrator that is itself a node), a
//   node's subagents oldest first, then the tasks it created in the read's order. `flattenStarts` lists the nodes depth
//   first for the windowed list; `startTotals` counts the sessions shown and the sessions per model.
// - Shown per session: the short ID (`shortId`), the model (`modelName`; its family picks the colour, `modelFamily`),
//   the start time and how many sessions or tasks it started. Nothing of a session's content.
import { modelName } from '../chat/claude';
import { parseTime } from '../encoding/time';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { isTaskRow, putTasks, type SessionEntry, type TaskRow, type TasksState } from '../store/slices/tasks';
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

export interface StartTask {
  readonly task: TaskRow;
  readonly pinned_at: string | null;
  readonly creator: StartCreator | null;
}

export interface Starts {
  readonly generatedAt: string;
  readonly tasks: readonly StartTask[];
  /** Tasks the read left out (beyond `TASKS_MAX`). */
  readonly more: number;
  readonly sessions: readonly StartSession[];
  /** The read cut the sessions at `SESSIONS_MAX`. */
  readonly sessionsCut: boolean;
  /** The sessions the store held when the read was sent (`unknownTask`). */
  readonly seen: ReadonlySet<string>;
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

const isStartTask = (value: unknown): value is StartTask =>
  isRecord(value) &&
  isTaskRow(value.task) &&
  (value.pinned_at === null || isTime(value.pinned_at)) &&
  (value.creator === null || isCreator(value.creator));

const isCount = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;

/**
 * The start tree of `org`; the task rows enter the store. A hub must not slip in another org's task or a session of a
 * task it did not list: such rows are left out.
 */
export async function loadStarts(context: TasksContext, org: string): Promise<Starts> {
  const seen = new Set(Object.values(context.store.getState().tasks.sessions).map((entry) => entry.row.session_id));
  const body = await context.client.request('GET', `/v1/orgs/${encodeURIComponent(org)}/session-starts`);
  const valid =
    isRecord(body) &&
    isTime(body.generated_at) &&
    Array.isArray(body.tasks) &&
    body.tasks.every(isStartTask) &&
    isCount(body.more) &&
    Array.isArray(body.sessions) &&
    body.sessions.every(isStartSession) &&
    typeof body.sessions_cut === 'boolean';
  if (!valid) throw new HubError('unavailable', 200);
  const tasks = (body.tasks as StartTask[]).filter((item) => item.task.org_id === org);
  const listed = new Set(tasks.map((item) => item.task.task_id));
  putTasks(
    context.store,
    tasks.map((item) => item.task),
  );
  return {
    generatedAt: body.generated_at as string,
    tasks,
    more: body.more as number,
    sessions: (body.sessions as StartSession[]).filter((item) => listed.has(item.task_id)),
    sessionsCut: body.sessions_cut as boolean,
    seen,
  };
}

/** Pins `task` to the top of the view for the signed-in person (`pinned` true) or removes the pin. */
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

/**
 * The sessions of the store of tasks the read listed that the read did not have, and those it had whose model the live
 * channel changed since (module comment).
 */
export function liveSessions(starts: Starts, sessions: TasksState['sessions']): StartSession[] {
  const listed = new Set(starts.tasks.map((item) => item.task.task_id));
  const known = new Map(starts.sessions.map((item) => [item.session_id, item]));
  return Object.values(sessions)
    .filter((entry) => listed.has(entry.row.task_id))
    .map(fromEntry)
    .filter((item) => {
      const read = known.get(item.session_id);
      return read === undefined || (item.model_id !== null && item.model_id !== read.model_id);
    })
    .filter(isStartSession);
}

/**
 * Whether the store holds a session of `org` in a task the read did not list that reached the store after the read was
 * sent (module comment); one that was there already is in a task the read left out on purpose (closed long ago, or
 * beyond its limit).
 */
export function unknownTask(starts: Starts, org: string, sessions: TasksState['sessions']): boolean {
  const listed = new Set(starts.tasks.map((item) => item.task.task_id));
  return Object.values(sessions).some(
    (entry) => entry.row.org_id === org && !listed.has(entry.row.task_id) && !starts.seen.has(entry.row.session_id),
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

const originKey = (creator: StartCreator | null): string => {
  if (creator === null) return 'unknown';
  return creator.session === null ? `${creator.kind}:${creator.id}` : `session:${creator.session.session_id}`;
};

const originOf = (creator: StartCreator | null): Origin => {
  if (creator === null) return { kind: 'unknown' };
  return creator.session === null
    ? { kind: creator.kind, id: creator.id }
    : { kind: 'session', session: creator.session, role: creator.kind === 'agent' ? 'orchestrator' : 'asking' };
};

/** The tree (module comment) of the read and the sessions the live channel added or changed (a live row wins). */
export function startTree(starts: Starts, live: readonly StartSession[] = []): StartNode[] {
  const sessions = [...new Map([...starts.sessions, ...live].map((item) => [item.session_id, item])).values()].sort(
    byStart,
  );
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
  const build = (session: StartSession): StartNode => {
    placed.add(session.session_id);
    const own = (children.get(session.session_id) ?? []).filter((child) => !placed.has(child.session_id));
    // tasks this session created (an orchestrator that is itself a node), after its own subagents
    const tasks = (started.get(`session:${session.session_id}`) ?? []).filter((main) => !placed.has(main.session_id));
    // a main session reaches `build` only as a main session of a listed task
    const main = session.parent_session_id === null ? taskOf.get(session.task_id)! : null;
    return {
      kind: 'session',
      key: session.session_id,
      session,
      task: main,
      role: null,
      children: [...own, ...tasks].map(build),
    };
  };
  // origins whose session is a node of the tree hang there; build the others' trees first so that a task an inner
  // orchestrator created is found below it, never twice
  const inside = (origin: Origin): boolean => origin.kind === 'session' && ids.has(origin.session.session_id);
  const roots: StartNode[] = [];
  for (const { key, origin } of origins) {
    if (inside(origin)) continue;
    const nodes = started
      .get(key)!
      .filter((main) => !placed.has(main.session_id))
      .map(build);
    if (origin.kind === 'session')
      roots.push({ kind: 'session', key, session: origin.session, task: null, role: origin.role, children: nodes });
    else roots.push({ kind: 'origin', key, origin, children: nodes });
  }
  // an orchestrator inside the tree whose own task was not reached from any root (a cycle of creators): its tasks
  // become a top node, so nothing the read listed is left out
  for (const { key, origin } of origins) {
    if (!inside(origin)) continue;
    const left = started.get(key)!.filter((main) => !placed.has(main.session_id));
    if (left.length > 0) roots.push({ kind: 'origin', key, origin, children: left.map(build) });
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

/** Every node, depth first. */
export function flattenStarts(nodes: readonly StartNode[], depth = 0): StartRow[] {
  return nodes.flatMap((node) => [{ node, depth }, ...flattenStarts(node.children, depth + 1)]);
}

/** The sessions shown and their number per model (null: no model known), most used first, then by name. */
export function startTotals(rows: readonly StartRow[]): {
  readonly sessions: number;
  readonly models: readonly { readonly model: string | null; readonly count: number }[];
} {
  const counts = new Map<string | null, number>();
  let sessions = 0;
  for (const { node } of rows) {
    if (node.kind !== 'session') continue;
    sessions += 1;
    counts.set(node.session.model_id, (counts.get(node.session.model_id) ?? 0) + 1);
  }
  const name = (model: string | null): string => model ?? '';
  const models = [...counts]
    .map(([model, count]) => ({ model, count }))
    .sort((a, b) => b.count - a.count || name(a.model).localeCompare(name(b.model)));
  return { sessions, models };
}

/** The time of the data: the read's, or the start of the newest session the live channel added after it. */
export function dataTime(starts: Starts, live: readonly StartSession[]): number {
  return Math.max(parseTime(starts.generatedAt), ...live.map((item) => parseTime(item.created_at)));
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
