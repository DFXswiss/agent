// Slice `tasks` (06-web.md sections 4 and 5.1): task and session rows as the hub reports them (`POST /v1/tasks`,
// `GET /v1/workgroups/{wg}/tasks`, `GET /v1/tasks/{task}`, `GET /v1/sessions/{id}`, the `task` and `session` frames of
// `GET /v1/stream`), the session transitions of the countdown, the task lists per workgroup and filter (newest first,
// `next_before`), the launches this browser started (anchor of the countdown) and the hub clock offset from
// `hello.hub_time`. Rows carry metadata only; titles and prompts live encrypted in the `events` slice.
//
// The slice also exports `frames` (the live-channel frames it applies, `core/net/frames.ts`).
import { parseTime } from '../../encoding/time';
import { isRecord } from '../../registry';
import { comesAfter, hubDecides, matchesFilter, orderOf } from '../../tasks/filters';
import type { Slice, Store } from '../store';

/** `task_row` of the contracts (02-data-model.md section 2.4). */
export interface TaskRow {
  readonly task_id: string;
  readonly org_id: string;
  readonly wg_id: string;
  readonly owner_id: string;
  readonly state: string;
  readonly state_reason: string | null;
  readonly created_at: string;
  readonly state_at: string;
  readonly last_activity_at: string;
  readonly closed_at: string | null;
  readonly main_session_id: string | null;
  readonly title_event_id: string | null;
  /** The chosen device and VM (ADR-075 section 6); only present when set. */
  readonly placement?: { readonly device_id: string; readonly vm_id: string | null } | null;
  /** The GitHub identity chosen for the task (ADR-078 section 3); absent from hubs before KOR-47. */
  readonly github_identity?: string | null;
  /** The rights profile of the task's main sessions (ADR-094 section 1); absent from hubs before KOR-51. */
  readonly agent_profile?: unknown;
  /** The task's number in its organization: the handle `#<number>` of its main agent (ADR-095); absent before KOR-52. */
  readonly number?: number;
  /** The hub's newest `task.agent_name` event of the task (ADR-095 section 2); absent before KOR-52. */
  readonly name_event_id?: string | null;
  /** Scope and period of an analysis task (ADR-097 section 1; `core/analysis/`); null or absent for any other. */
  readonly analysis?: unknown;
  /** The working modes that are on (`task_mode` list, ADR-098 section 3; `core/modes/`); absent before KOR-75. */
  readonly modes?: unknown;
  /** `todo`, `inProgress` or `completed` (ADR-107 section 1); absent from an older hub (`tickets.taskStatus`). */
  readonly status?: string;
  /** `low`, `normal`, `high` or `urgent` (ADR-107); absent from an older hub (normal). */
  readonly urgency?: string;
  /** The person of the task, a user or agent of the org (ADR-107); null or absent: nobody. */
  readonly assignee_id?: string | null;
  /** The topic of the task (ADR-107 section 3); null or absent: none. */
  readonly topic_id?: string | null;
  /** The consumption figures of a row of a list ordered by one of them (ADR-477 section 4); kept when a live frame,
   * which never carries them, replaces the row. */
  readonly consumption?: unknown;
  /**
   * The "no PR" mark (contracts/changes/DRAFT-PR.md): from this time on the task list shows "No PR" - ten minutes after
   * the task's first change of a repository without a known pull request, while it has none linked that is open or
   * merged; absent otherwise and from an older hub.
   */
  readonly no_pr_at?: string;
  /** The model of the task (ADR-641 section 1): a person's, its workgroup default's (ADR-1027) or the organization's
   *  role model the hub stored (ADR-1012 section 4); null or absent: the person's default (`settings.model_id`). */
  readonly model_id?: string | null;
  /** The facts the hub computes (contracts/changes/TASK-SESSION-FACTS.md); absent from an older hub, which shows none
   * of them: the later of the last activity and the last state change, */
  readonly last_change_at?: string;
  /** the whole runtime of a closed task (ms), else null, */
  readonly runtime_ms?: number | null;
  /** the start the runtime counts from while the task is open, else null, */
  readonly runtime_since?: string | null;
  /** and what may be done to the task by its state (`core/tasks/details.ts` `taskAction`). */
  readonly actions?: readonly string[];
  /** The step a person may take while the task waits for a place to run (contracts/changes/ATTENTION-STATE.md):
   *  assign a device, or let the platform choose; absent for every other task. */
  readonly waiting_action?: 'assign' | 'automatic';
  /** The number of pull requests linked to the task and of those without an outcome, as the hub counts them
   *  (contracts/changes/PR-LINKS.md); absent from an older hub. */
  readonly pr_links?: number;
  readonly pr_open?: number;
  /** How the task is handled: `todo`, `session` or `orchestrator` (ADR-1012, `core/tasks/handling.ts`); absent from an
   *  older hub. */
  readonly handling?: string;
  /** The state of the task's monitor as the hub names it (ADR-940 section 8; `core/monitors` `rowMonitorState`); absent
   *  for a task that never had the mode monitor and from an older hub. */
  readonly monitor_state?: string;
  /** The pinned agent combination `{agent_program, provider_family, access_kind, model_id}` (ADR-1027;
   *  `core/tasks/combination.ts` checks its form); absent from an older hub. */
  readonly combination?: unknown;
  /** The agent program the task runs, which the hub names for every task (contracts/changes/TASK-AGENT-PROGRAM.md;
   *  `core/tasks/combination.ts` `programOf`); absent from an older hub. */
  readonly agent_program?: string;
  /** The organization whose subscriptions serve a hosted orchestrator that failed for want of a model access (ADR-371
   *  section 1): only a login of one of them continues the task; absent for every other task and from an older hub. */
  readonly serving_org_id?: string;
}

/** The fields of `session_row` the client uses (the row is kept as received). */
export interface SessionRow {
  readonly session_id: string;
  readonly task_id: string;
  readonly org_id: string;
  readonly wg_id: string;
  readonly device_id: string | null;
  /** The VM the session runs in (from `vm_ready` on, ADR-075). */
  readonly vm_id?: string | null;
  readonly state: string;
  readonly state_reason: string | null;
  /** What the session does, stored by the hub (ADR-4759, `sessions/shown.ts`); absent from an older hub. */
  readonly meaning?: unknown;
  readonly estimate_ms: number | null;
  readonly created_at: string;
  readonly first_working_at: string | null;
  /** When the session ended (absent from an older hub: the runtime of an ended session is then not shown). */
  readonly ended_at?: string | null;
  /** The person whose instruction created the session (ADR-083 section 2); absent from an older hub. */
  readonly triggered_by?: string | null;
  /** The rights profile a child was started with (ADR-094 section 1). */
  readonly agent_profile?: unknown;
  /** The facts the hub computes (contracts/changes/TASK-SESSION-FACTS.md); absent from an older hub, which shows none
   * of them: the session has not ended, */
  readonly running?: boolean;
  /** the actions of `POST /v1/sessions/{session}/control` it takes now (`interrupt`, `stop`), */
  readonly controls?: readonly string[];
  /** its whole runtime once ended (ms), else null, */
  readonly runtime_ms?: number | null;
  /** the start its runtime counts from while its clock runs, else null, */
  readonly runtime_since?: string | null;
  /** the profile it works with (its own, its ancestors' and its task's; ADR-094; `RoleBadge`), */
  readonly effective_profile?: unknown;
  /** and since when its device has failed (ADR-087; null once it ended; `sessions/failover.ts`). */
  readonly interrupted_at?: string | null;
  /** A subagent's place below its main agent, handle `#<number>.<agent_path>` (ADR-095); null for a main session. */
  readonly agent_path?: string | null;
  /** The GitHub identity the session acts with (ADR-078); absent from an older hub. */
  readonly github_identity?: string | null;
  /** The model, its access and the version of Claude Code (the header of the tab "Claude Code"); absent from an older hub. */
  readonly model_id?: string | null;
  /** The name of that model in the hub's model catalog (`labelledModel`); absent from an older hub. */
  readonly model_label?: string | null;
  readonly model_access?: string | null;
  readonly agent_version?: string | null;
  /** What is missing while the session waits or failed with `combination_unavailable` (ADR-1027 section 6:
   *  `device_runtime`, `credential`, `relay`, `feature_off`; section 13: `subagents`, `profile`, `restore`;
   *  `api/objects.json#/$defs/session_row`); absent otherwise and from an older hub. */
  readonly combination_detail?: string;
}

/** `session_transition`: `at` is the device clock, `received_at` the hub clock. */
export interface Transition {
  readonly seq: number;
  readonly state: string;
  readonly reason: string | null;
  readonly at: string;
  readonly received_at: string;
}

export interface SessionEntry {
  readonly row: SessionRow;
  /** Ascending by `seq`, one per `seq`. */
  readonly transitions: readonly Transition[];
  /** Browser time at which a session that waited without an estimate got one (the countdown starts there). */
  readonly estimatedAt: number | null;
  /** The row's VM is the one a frame marked `vm_corrected` named for its newest transition, in this connection of the
   *  live channel (`forgetCorrections`): the number of that correction (`correctionOf`). */
  readonly vmCorrected?: number;
}

/** The number of the correction a `session` frame is (`vm_correction`, the larger one is newer; 0 from a hub that names
 *  none), null for a frame that corrects no VM. */
export function correctionOf(data: Readonly<Record<string, unknown>>): number | null {
  if (data.vm_corrected !== true) return null;
  return typeof data.vm_correction === 'number' ? data.vm_correction : 0;
}

const PROGRESS = ['requested', 'vm_assigning', 'vm_ready', 'sandbox_ready', 'agent_starting', 'prompt_delivering'];

/**
 * A session row older than the stored one (a `GET` answer overtaken by frames, a replayed frame). Rows carry no
 * version, so: a row whose own transitions end below the newest known one; a running row after an ended one (the hub's
 * `running`); a row without `first_working_at` after one with it; a row without a device after one with a device (the
 * hub never takes a session's device away: the answer of `POST /v1/tasks` or of a follow-up names its new session
 * waiting, and the scheduler places it right after the answer, so its `session` frame may arrive first, ADR-2431
 * decision 9); a row without a VM after one with a VM (the hub never takes that away either: the queue's copy of a start
 * step names the VM without a new transition, and its frame may overtake the one of the step itself, ADR-048); a row in
 * the same state with another VM than the corrected one, unless it is a correction itself that is not older (`corrected`,
 * its number, `correctionOf`: the hub corrects a VM without a new transition too); a start-up state before the stored
 * one.
 */
export function staleSession(
  known: SessionEntry | undefined,
  row: SessionRow,
  transitions: readonly Transition[],
  corrected: number | null = null,
): boolean {
  if (known === undefined) return false;
  const newest = known.transitions.at(-1)?.seq ?? 0;
  const own = transitions.reduce((max, item) => Math.max(max, item.seq), 0);
  if (transitions.length > 0 && own < newest) return true;
  if (known.row.running === false && row.running === true) return true;
  if (known.row.first_working_at !== null && row.first_working_at === null) return true;
  if (known.row.device_id !== null && row.device_id === null) return true;
  if (typeof known.row.vm_id === 'string' && row.vm_id === null) return true;
  const same = own <= newest && row.state === known.row.state;
  const overtaken = known.vmCorrected !== undefined && (corrected === null || corrected < known.vmCorrected);
  if (overtaken && same && row.vm_id !== known.row.vm_id) return true;
  const before = PROGRESS.indexOf(known.row.state);
  const after = PROGRESS.indexOf(row.state);
  return after >= 0 && after < before;
}

export type ListStatus = 'idle' | 'loading' | 'ready' | 'error';

/** One task list (`listKey(wg, state)`): task IDs newest first (latest activity) and the cursor of the next page. */
export interface TaskList {
  readonly wg: string;
  readonly state: string | null;
  readonly ids: readonly string[];
  readonly nextBefore: string | null;
  readonly status: ListStatus;
  readonly code: string | null;
}

/**
 * A task this browser just created: the countdown starts at `min(estimate_ms, 10 s)` from the moment the
 * `POST /v1/tasks` answer arrived (`localAt`, browser clock), and shows the device assignment it made first.
 */
export interface Launch {
  readonly sessionId: string;
  readonly localAt: number;
  readonly estimateMs: number | null;
  /** Duration of the automatic device assignment before the task was created (null: none was needed). */
  readonly assignedMs: number | null;
}

export interface TasksState {
  readonly tasks: Readonly<Record<string, TaskRow>>;
  readonly sessions: Readonly<Record<string, SessionEntry>>;
  readonly lists: Readonly<Record<string, TaskList>>;
  readonly launches: Readonly<Record<string, Launch>>;
  /** Hub clock minus browser clock (ms) from the last `hello`; null before the first one. */
  readonly hubOffsetMs: number | null;
  /** The newest model switch per task as the hub names it (`model_switch` of `GET /v1/tasks/{task}`, kept as received;
   * `core/credentials/switches.ts` reads it). */
  readonly modelSwitches: Readonly<Record<string, unknown>>;
  /** The open hold by urgency per task as the hub names it (`urgency_hold` of `GET /v1/tasks/{task}`, kept as received;
   * `core/urgency/hold.ts` reads it, ADR-1148). */
  readonly urgencyHolds: Readonly<Record<string, unknown>>;
  /** How many live `session` frames arrived per session in this page's life (only the frame counts, never a `GET`).
   * The hub sends one for every hold by urgency that begins or ends, also when the row and its newest transition stay
   * as they are (ADR-1148 section 7.2); `ui/screens/task/UrgencyHoldLine.tsx` reads the task again on it. */
  readonly sessionFrames: Readonly<Record<string, number>>;
}

declare module '../store' {
  interface StoreState {
    tasks: TasksState;
  }
}

export const slice: Slice<'tasks'> = {
  name: 'tasks',
  initial: () => ({
    tasks: {},
    sessions: {},
    lists: {},
    launches: {},
    hubOffsetMs: null,
    modelSwitches: {},
    urgencyHolds: {},
    sessionFrames: {},
  }),
};

// --- validation of hub rows (malformed rows are ignored, never half-applied) ---

const isText = (value: unknown): value is string => typeof value === 'string';
const isTextOrNull = (value: unknown): value is string | null => value === null || typeof value === 'string';
const isCount = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;

const TASK_TEXT = ['task_id', 'org_id', 'wg_id', 'owner_id', 'state', 'created_at', 'state_at', 'last_activity_at'];
const TASK_NULLABLE = ['state_reason', 'closed_at', 'main_session_id', 'title_event_id'];
const SESSION_TEXT = ['session_id', 'task_id', 'org_id', 'wg_id', 'state', 'created_at'];
const SESSION_NULLABLE = ['device_id', 'state_reason', 'first_working_at'];

export function isTaskRow(value: unknown): value is TaskRow {
  return (
    isRecord(value) &&
    TASK_TEXT.every((field) => isText(value[field])) &&
    TASK_NULLABLE.every((field) => isTextOrNull(value[field]))
  );
}

export function isSessionRow(value: unknown): value is SessionRow {
  return (
    isRecord(value) &&
    SESSION_TEXT.every((field) => isText(value[field])) &&
    SESSION_NULLABLE.every((field) => isTextOrNull(value[field])) &&
    (value.estimate_ms === null || isCount(value.estimate_ms))
  );
}

export function isTransition(value: unknown): value is Transition {
  return (
    isRecord(value) &&
    isCount(value.seq) &&
    isText(value.state) &&
    isTextOrNull(value.reason) &&
    isText(value.at) &&
    isText(value.received_at)
  );
}

// --- lists ---

/** The key of the list of workgroup `wg` with the state filter `state` (null: all states). */
export const listKey = (wg: string, state: string | null): string => `${wg} ${state ?? ''}`;

const emptyList = (wg: string, state: string | null): TaskList => ({
  wg,
  state,
  ids: [],
  nextBefore: null,
  status: 'idle',
  code: null,
});

const idleLists = new Map<string, TaskList>();

/** The list of `wg`/`state` (an idle empty one when not loaded yet, the same object every time). */
export function taskList(state: TasksState, wg: string, filter: string | null): TaskList {
  const key = listKey(wg, filter);
  const found = state.lists[key];
  if (found !== undefined) return found;
  const idle = idleLists.get(key) ?? emptyList(wg, filter);
  idleLists.set(key, idle);
  return idle;
}

/**
 * Newest first: the latest activity (`last_activity_at`) descending, then `task_id` descending – the hub's order of
 * `order=activity` and its tie-breaker (KOR-32; "newest" is the latest change, CONTRIBUTING.md).
 */
export function newestFirst(tasks: Readonly<Record<string, TaskRow>>, ids: Iterable<string>): string[] {
  const time = (id: string) => parseTime(tasks[id]!.last_activity_at);
  return [...new Set(ids)].sort((a, b) => time(b) - time(a) || Number(b > a) - Number(b < a));
}

/** The IDs in the order of the list key `filter` (`newestFirst` for the latest activity; ADR-108 section 2). */
export function inListOrder(
  tasks: Readonly<Record<string, TaskRow>>,
  ids: Iterable<string>,
  filter: string | null,
): string[] {
  const order = orderOf(filter);
  if (order === 'activity') return newestFirst(tasks, ids);
  return [...new Set(ids)].sort((a, b) => (comesAfter(order, tasks[a]!, tasks[b]!) ? 1 : -1));
}

/** A row older than the stored one (an answer that was overtaken by a frame): by last activity, then state time. */
export function staleTask(known: TaskRow | undefined, row: TaskRow): boolean {
  if (known === undefined) return false;
  const activity = parseTime(row.last_activity_at) - parseTime(known.last_activity_at);
  return activity < 0 || (activity === 0 && parseTime(row.state_at) < parseTime(known.state_at));
}

/** A row without consumption figures keeps those of the stored row (a frame never carries them, ADR-477). */
function keepFigures(known: TaskRow | undefined, row: TaskRow): TaskRow {
  return row.consumption === undefined && known?.consumption !== undefined
    ? { ...row, consumption: known.consumption }
    : row;
}

/**
 * The rows to store: a fresh row (with the stored figures when it carries none); a row older than the stored one only
 * for its figures - the stored row stays, with the figures of a page ordered by them (a frame overtook the page, but
 * the page's figures are the hub's order).
 */
function withRows(state: TasksState, rows: readonly TaskRow[]): Readonly<Record<string, TaskRow>> {
  const applied = rows.flatMap((row): TaskRow[] => {
    const known = state.tasks[row.task_id];
    if (!staleTask(known, row)) return [keepFigures(known, row)];
    return row.consumption === undefined ? [] : [{ ...known!, consumption: row.consumption }];
  });
  if (applied.length === 0) return state.tasks;
  return { ...state.tasks, ...Object.fromEntries(applied.map((row) => [row.task_id, row])) };
}

/** Places a changed task row into every loaded list of its workgroup whose filter it matches (and out of the rest). */
function placeInLists(lists: TasksState['lists'], tasks: TasksState['tasks'], row: TaskRow): TasksState['lists'] {
  let next = lists;
  for (const [key, list] of Object.entries(lists)) {
    if (list.wg !== row.wg_id) continue;
    const present = list.ids.includes(row.task_id);
    // a list by overview or of "My tasks" keeps the rows it holds and takes no new one: the row does not say its
    // overview (ADR-108), and whose task it is the hub decides for the reader (`hubDecides`)
    const matches = matchesFilter(list.state, row) && (present || !hubDecides(list.state));
    if (matches === present && !matches) continue;
    const ids = matches
      ? inListOrder(tasks, [...list.ids, row.task_id], list.state)
      : list.ids.filter((id) => id !== row.task_id);
    next = { ...next, [key]: { ...list, ids } };
  }
  return next;
}

/** Applies task rows (older rows than the stored ones are ignored; lists follow the row's workgroup and state). */
export function putTasks(store: Store, rows: readonly TaskRow[]): void {
  if (rows.length === 0) return;
  store.update('tasks', (state) => {
    const tasks = withRows(state, rows);
    if (tasks === state.tasks) return state;
    let lists = state.lists;
    // a row was applied when the stored row changed (it may carry the figures of the row it replaced)
    for (const row of rows) {
      const applied = tasks[row.task_id]!;
      if (applied !== state.tasks[row.task_id]) lists = placeInLists(lists, tasks, applied);
    }
    return { ...state, tasks, lists };
  });
}

/** A list starts loading (`reset`: the first page again, e.g. after changing the filter). */
export function listLoading(store: Store, wg: string, filter: string | null): void {
  store.update('tasks', (state) => {
    const key = listKey(wg, filter);
    const list = state.lists[key] ?? emptyList(wg, filter);
    return { ...state, lists: { ...state.lists, [key]: { ...list, status: 'loading', code: null } } };
  });
}

/**
 * A loaded page: its rows are stored and appended to the list (`first`: the list starts over with this page;
 * `refresh`: the first page loaded again after a reconnect – it replaces the rows of its time range, and the rows of
 * further pages already loaded, older than the page, stay with their paging position; KOR-11).
 */
export function listPage(
  store: Store,
  page: {
    wg: string;
    state: string | null;
    rows: readonly TaskRow[];
    nextBefore: string | null;
    first: boolean;
    refresh?: boolean;
  },
): void {
  store.update('tasks', (state) => {
    const key = listKey(page.wg, page.state);
    const tasks = withRows(state, page.rows);
    const list = state.lists[key] ?? emptyList(page.wg, page.state);
    const ids = page.rows.map((row) => row.task_id);
    const last = page.rows.at(-1);
    let older: string[] = [];
    if (page.refresh && page.nextBefore !== null && last !== undefined) {
      const ranked = inListOrder(tasks, [...ids, ...list.ids], page.state);
      older = ranked.slice(ranked.indexOf(last.task_id) + 1);
    }
    const merged = inListOrder(tasks, page.first ? [...ids, ...older] : [...list.ids, ...ids], page.state);
    const nextBefore = older.length > 0 ? list.nextBefore : page.nextBefore;
    const updated: TaskList = { ...list, ids: merged, nextBefore, status: 'ready', code: null };
    return { ...state, tasks, lists: { ...state.lists, [key]: updated } };
  });
}

export function listFailed(store: Store, wg: string, filter: string | null, code: string): void {
  store.update('tasks', (state) => {
    const key = listKey(wg, filter);
    const list = state.lists[key] ?? emptyList(wg, filter);
    return { ...state, lists: { ...state.lists, [key]: { ...list, status: 'error', code } } };
  });
}

// --- sessions ---

/**
 * Applies a session row and transitions (duplicates by `seq` are ignored, the order is by `seq`). `now` is the browser
 * time: a known session without an estimate that now has one records it as `estimatedAt`. `corrected`: the frame
 * corrects the session's VM, with that number (`correctionOf`, `staleSession`).
 */
export function putSession(
  store: Store,
  row: SessionRow,
  transitions: readonly Transition[],
  now: number,
  corrected: number | null = null,
): void {
  store.update('tasks', (state) => {
    const known = state.sessions[row.session_id];
    const bySeq = new Map((known?.transitions ?? []).map((item) => [item.seq, item]));
    for (const item of transitions) if (!bySeq.has(item.seq)) bySeq.set(item.seq, item);
    const sorted = [...bySeq.values()].sort((a, b) => a.seq - b.seq);
    const stale = staleSession(known, row, transitions, corrected);
    const current = stale ? known!.row : row;
    // the correction holds for the newest transition it came with; the next one names the session's VM itself
    const newer = (sorted.at(-1)?.seq ?? 0) > (known?.transitions.at(-1)?.seq ?? 0);
    const kept = newer ? undefined : known?.vmCorrected;
    const vmCorrected = corrected === null || stale ? kept : Math.max(corrected, kept ?? 0);
    const estimated = known !== undefined && known.row.estimate_ms === null && current.estimate_ms !== null;
    const estimatedAt = known?.estimatedAt ?? (estimated ? now : null);
    const entry: SessionEntry = {
      row: current,
      transitions: sorted,
      estimatedAt,
      ...(vmCorrected === undefined ? {} : { vmCorrected }),
    };
    return { ...state, sessions: { ...state.sessions, [row.session_id]: entry } };
  });
}

/** Stores the newest model switch the hub names for `task` (null: none; absent from an older hub: none). */
export function putModelSwitch(store: Store, task: string, found: unknown): void {
  store.update('tasks', (state) =>
    state.modelSwitches[task] === found
      ? state
      : { ...state, modelSwitches: { ...state.modelSwitches, [task]: found } },
  );
}

/** Stores the hold by urgency the hub names for `task` (null: none; absent while the feature is off or from an older
 *  hub: none). */
export function putUrgencyHold(store: Store, task: string, found: unknown): void {
  store.update('tasks', (state) =>
    state.urgencyHolds[task] === found ? state : { ...state, urgencyHolds: { ...state.urgencyHolds, [task]: found } },
  );
}

/** Records the launch of a task created by this browser (the countdown's anchor). */
export function putLaunch(store: Store, taskId: string, launch: Launch): void {
  store.update('tasks', (state) => ({ ...state, launches: { ...state.launches, [taskId]: launch } }));
}

// --- live-channel frames ---

export function setHubOffset(store: Store, offsetMs: number): void {
  store.update('tasks', (state) => (state.hubOffsetMs === offsetMs ? state : { ...state, hubOffsetMs: offsetMs }));
}

/**
 * Forgets which VMs were corrected (`SessionEntry.vmCorrected`). The mark only orders the frames of one connection: after
 * `hello` and `resync` a further correction may have been among the row frames the hub never repeats (`connection.ts`),
 * so the next row of the session, of a `GET` or of any frame, names its VM again.
 */
function forgetCorrections(store: Store): void {
  store.update('tasks', (state) => {
    const marked = Object.entries(state.sessions).filter(([, entry]) => entry.vmCorrected !== undefined);
    if (marked.length === 0) return state;
    const plain = marked.map(([id, { row, transitions, estimatedAt }]) => [id, { row, transitions, estimatedAt }]);
    return { ...state, sessions: { ...state.sessions, ...Object.fromEntries(plain) } };
  });
}

/** The frames this slice applies (`core/net/frames.ts`): `hello` (clock offset, and as `resync` `forgetCorrections`),
 *  `task`, `session`. */
export const frames: Readonly<Record<string, (store: Store, data: unknown, now: number) => void>> = {
  resync: forgetCorrections,
  hello: (store, data, now) => {
    forgetCorrections(store);
    if (!isRecord(data) || !isText(data.hub_time)) return;
    const hubTime = Date.parse(data.hub_time);
    if (Number.isFinite(hubTime)) setHubOffset(store, hubTime - now);
  },
  task: (store, data) => {
    if (isTaskRow(data)) putTasks(store, [data]);
  },
  session: (store, data, now) => {
    if (!isRecord(data) || !isSessionRow(data.session)) return;
    const transitions = isTransition(data.transition) ? [data.transition] : [];
    putSession(store, data.session, transitions, now, correctionOf(data));
    const id = data.session.session_id;
    store.update('tasks', (state) => ({
      ...state,
      sessionFrames: { ...state.sessionFrames, [id]: (state.sessionFrames[id] ?? 0) + 1 },
    }));
  },
};
