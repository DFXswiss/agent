// The one state of a task card on the start page (06-web.md section 4.0, "One state per card"): a small vocabulary
// of what the agent of a task is doing, derived from the real data – the hub's attention record of the task, the state
// of its main session and the task row – and never from the ticket status of ADR-107 (a person's bookkeeping, not
// the agent's state).
//
// - `working` "Agent is working" only while a session really works: the record's phase `working` while the main
//   session is not known or works, `operation` (the platform executes an action of the agent), `subagents`
//   (helpers work) and `github_wait` (an action waits for the GitHub account's quota and the platform goes on with it
//   by itself; the card names the time next to the word, HOT-52);
// - `result` "Result ready – waiting for you": the agent ended its turn (`done/idle`, a main session that is idle or
//   ended);
// - `question` "Question for you": every record of `needs_decision` (a question, an approval or another decision)
//   except `assigned` and `merge`;
// - `merge` "Waiting for the merge": `needs_decision/merge`, the task's own pull request waits for its merge (HOT-53);
// - `assigned` "Waiting for the assigned person": `needs_decision/assigned`, the task waits for its person;
// - `starting` "Starting": waiting for a computer or starting (`queued`, `starting`, the start states of a session);
// - `failed` "Failed": every record of `blocked` except `quota_wait`;
// - `paused` "Paused": waiting for model quota (`blocked/quota_wait`, before ADR-081's move `working/quota_wait`) or a
//   suspended session;
// - `closed` "Closed": a closed task (a `done/closed` record of a row that is open again gives way to the row);
// - `none` "No agent started": a captured task without a main session (E-41): the hub's `done/unstarted` (HOT-53), from
//   an older hub `done/idle`.
//
// The same word stands on the cards of the start page, in the rows of the task lists, in the head of a task and in
// its tab "Details" (06-web.md sections 4.0, 5.1, 5.2b); the card's "since" line follows the word (`SINCE`). A list
// row uses the task's record where the browser holds it, else what its overview filter says (`overviewHint`), else
// the row.
//
// Next to the state word the card shows the reason in plain words (`reason-text.ts`) only where it says more than the
// word (`agentDetail`): "Frage an dich" needs no "The agent has a question" beside it, "Failed" needs the cause.
import type { AttentionRow } from '../store/slices/attention';
import type { TaskRow } from '../store/slices/tasks';
import { REASONS } from './view';

/** The vocabulary of the card (the order of the module comment). */
export const AGENT_STATES = [
  'working',
  'result',
  'question',
  'merge',
  'assigned',
  'starting',
  'failed',
  'paused',
  'closed',
  'none',
] as const;
export type AgentState = (typeof AGENT_STATES)[number];

/** What the state is derived from. */
export interface AgentStateInput {
  /** The task's attention record, null when none is known. */
  readonly attention: Pick<AttentionRow, 'category' | 'reason'> | null;
  /** The task row, null while it is not loaded. */
  readonly task: Pick<TaskRow, 'state' | 'main_session_id'> | null;
  /** The state of the task's main session, null while it is not known. */
  readonly session: string | null;
}

/** The phases of `working` in which a session works whatever the main session's own state is. */
const BUSY: ReadonlySet<string> = new Set(['operation', 'subagents', 'github_wait']);
/** The phases of `working` before the agent works. */
const BEFORE: ReadonlySet<string> = new Set(['queued', 'starting']);

/** The state of a known main session (06-web.md section 5.3, `task.state.*`). */
const SESSION: Readonly<Record<string, AgentState>> = {
  requested: 'starting',
  vm_assigning: 'starting',
  vm_ready: 'starting',
  sandbox_ready: 'starting',
  agent_starting: 'starting',
  prompt_delivering: 'starting',
  resuming: 'starting',
  working: 'working',
  idle: 'result',
  stopping: 'result',
  stopped: 'result',
  suspended: 'paused',
  failed: 'failed',
};

/** The state of a task row alone (`tasks.state.*`). */
const TASK: Readonly<Record<string, AgentState>> = {
  scheduling: 'starting',
  starting: 'starting',
  working: 'working',
  idle: 'result',
  failed: 'failed',
  closed: 'closed',
};

/**
 * What a list filtered by an overview of the open tasks (`?overview=`, ADR-108) or a situation (HOT-53) knows of a row's record without
 * having it: its category (the hub listed the row there), so the row's word never contradicts the counter it was
 * chosen by ("Needs a decision" never lists "Result ready"); null for any other list. The reason is taken from the row
 * where it tells one ("" otherwise): a row still waiting for a computer or starting is never "Agent is working", a
 * captured task of a person never "Question for you".
 */
export function overviewHint(
  overview: string | null | undefined,
  row: Pick<TaskRow, 'state' | 'main_session_id' | 'assignee_id'>,
): Pick<AttentionRow, 'category' | 'reason'> | null {
  if (overview === 'waiting')
    return {
      category: 'needs_decision',
      reason: row.main_session_id === null && (row.assignee_id ?? null) !== null ? 'assigned' : '',
    };
  if (overview === 'working') return { category: 'working', reason: WORKING_PHASE[row.state] ?? '' };
  // "No agent": stuck (a failed or waiting row) or finished (an idle row)
  if (overview === 'no_agent') return { category: row.state === 'idle' ? 'done' : 'blocked', reason: '' };
  // a situation of the open tasks (HOT-53, the dashboard's filter): its category and, where it has one, its reason
  const situation = SITUATION_HINT[overview ?? ''];
  if (situation !== undefined) return situation(row);
  return null;
}

type Hint = (row: Pick<TaskRow, 'state'>) => Pick<AttentionRow, 'category' | 'reason'>;

/**
 * What a list filtered by a situation (HOT-53, `?situation=`) knows of a row's record. The situation `working` has the
 * name of the overview `working` and comes through the same parameter, so `overviewHint` answers it before this table.
 */
const SITUATION_HINT: Readonly<Record<string, Hint>> = {
  answer: () => ({ category: 'needs_decision', reason: 'question' }),
  person: () => ({ category: 'needs_decision', reason: 'assigned' }),
  merge: () => ({ category: 'needs_decision', reason: 'merge' }),
  decision: () => ({ category: 'needs_decision', reason: '' }),
  stuck: () => ({ category: 'blocked', reason: '' }),
  paused: () => ({ category: 'blocked', reason: 'quota_wait' }),
  result: () => ({ category: 'done', reason: 'idle' }),
  todo: () => ({ category: 'done', reason: 'unstarted' }),
};

/** The phase of `working` a task row tells by itself (the start before the agent works). */
const WORKING_PHASE: Readonly<Record<string, string>> = { scheduling: 'queued', starting: 'starting' };

/** Without a usable record: the main session's state, else the task row's, else nothing started. */
function fromRows(task: AgentStateInput['task'], session: string | null): AgentState {
  if (task === null || task.main_session_id === null) return 'none';
  const known = session === null ? undefined : SESSION[session];
  return known ?? TASK[task.state] ?? 'none';
}

/** The one state of a card (module comment). */
export function agentState({ attention, task, session }: AgentStateInput): AgentState {
  if (task?.state === 'closed') return 'closed';
  switch (attention?.category) {
    case 'needs_decision':
      if (attention!.reason === 'assigned') return 'assigned';
      return attention!.reason === 'merge' ? 'merge' : 'question';
    case 'blocked':
      // waiting for model quota is no failure: the task continues by itself at the record's time (ADR-081 section 5)
      return attention!.reason === 'quota_wait' ? 'paused' : 'failed';
    case 'done':
      // `done/closed` of a row that is open again (reopened, before the next frame): the row is the newer word
      if (attention!.reason === 'closed') return task === null ? 'closed' : fromRows(task, session);
      // a captured task whose agent never started (`done/unstarted`; an older hub derives `done/idle`): no result
      if (attention!.reason === 'unstarted') return 'none';
      return task !== null && task.main_session_id === null ? 'none' : 'result';
    case 'working': {
      const reason = attention!.reason;
      if (BEFORE.has(reason)) return 'starting';
      if (reason === 'quota_wait') return 'paused';
      if (BUSY.has(reason) || session === null || session === 'working') return 'working';
      // the record says "working", the main session says otherwise: the session is the newer word
      return SESSION[session] ?? 'working';
    }
    default:
      // no record, or a category this release does not know
      return fromRows(task, session);
  }
}

/**
 * The "since" line of a card for each state (`attention.since.*`): its words follow the state word, never the list the
 * card stands in, so "Result ready" is never followed by "Running for …". `done` and `none` name a time, the others a
 * duration.
 */
export const SINCE: Readonly<Record<AgentState, string>> = {
  working: 'working',
  result: 'done',
  question: 'needs_decision',
  merge: 'needs_decision',
  assigned: 'needs_decision',
  starting: 'starting',
  failed: 'blocked',
  paused: 'paused',
  closed: 'done',
  none: 'none',
};

/** Reasons whose words say no more than the state word of their category. */
const PLAIN: ReadonlySet<string> = new Set([
  'question',
  'assigned',
  'merge',
  'idle',
  'unstarted',
  'closed',
  'working',
  'starting',
]);

/**
 * Whether the card shows the reason's words next to the state word: a known reason of its category that says more
 * than the word; never on a closed task.
 */
export function agentDetail(
  attention: Pick<AttentionRow, 'category' | 'reason'> | null,
  state: AgentState,
): attention is Pick<AttentionRow, 'category' | 'reason'> {
  if (attention === null || state === 'closed' || PLAIN.has(attention.reason)) return false;
  // an older hub's `working/quota_wait` names when it continues like `blocked/quota_wait`
  if (attention.reason === 'quota_wait') return true;
  const reasons = (REASONS as Readonly<Record<string, readonly string[]>>)[attention.category];
  return reasons !== undefined && reasons.includes(attention.reason);
}
