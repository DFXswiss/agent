// What the situation view shows and offers (06-web.md section 4.0, ADR-076 sections 1 and 8):
//
// - the reasons of each category (closed lists of `contracts/enums/attention.json`); an unknown reason is shown with
//   its category's generic text (a newer hub may add reasons);
// - the next step of an entry, as the hub names it on the record (`next_action`, contracts/changes/
//   ATTENTION-STATE.md; the client derives none): an answer field, approve / decline, connect GitHub, assign a
//   computer, the model settings, "Continue" after an empty balance, "Continue with DFX access" while the own
//   subscription is used up (ADR-081 section 5), "Try again" only where a new attempt can help, nothing else (the
//   entry's title is always the link to the task; a task on a failed device moves by itself, rule E-78 point 6);
// - the text of a reason that continues by itself at a time (`quota_wait`, `quota_choice`, `model_retry`) names
//   that time, and that of `github_wait` the time it is checked again (ADR-1051 addendum of 2026-12-21)
//   (`reason-text.ts`, only for the lazily loaded view);
// - the prompt of an approval: exactly `Approved.` or `Declined.` (English in every locale, so the agent reads the
//   same), then a blank line and the comment when one was given;
// - the agent's question of a `question` / `approval` record: the `params.question` of the verified
//   `operation.params` event of the record's operation, and only for the two asking operation types;
// - the window of a list: at most `WINDOW` entries in the DOM, moved by `STEP` (HOT-05).
import { selectOperationParts } from '../operations/parts';
import { type AttentionRow, type Category, type NextAction, PULL_LACKS } from '../store/slices/attention';
import type { TaskRow } from '../store/slices/tasks';
import type { StoreState } from '../store/store';

/** The reasons of each category, in the order of ADR-076 section 1. */
export const REASONS: Readonly<Record<Category, readonly string[]>> = {
  needs_decision: [
    'question',
    'approval',
    'connection_missing',
    'credit_empty',
    'device_missing',
    'quota_choice',
    // a task captured for another person waits for that person (ADR-351); it has no step of its own: the
    // entry's title is the link to the task
    'assigned',
    // its own pull requests are finished and wait for a person's merge (HOT-53); the entry names them (`PullLine`)
    'merge',
    // the model provider refused the request that ended the agent's last turn and the platform does not go on (ADR-4581,
    // ADR-4686): a person signs in again or writes; the "since" line names the time of the stop
    'model_refused',
    // the hub holds a mail or a Telegram message until the person it names confirms it, at most 15 minutes (ADR-4759)
    'confirmation',
  ],
  blocked: [
    'session_failed',
    'guest_error',
    'device_unreachable',
    'model_access_missing',
    'no_capacity',
    'operation_refused',
    'device_failed',
    'limit_reached',
    'vm_set_aside',
    // no agent works while a session waits for model quota: stuck with the time it continues, never "Running"
    'quota_wait',
    // the organization's skill source could not be used (ADR-433): an admin must fix it; the task, which
    // the entry's title links to, shows why
    'skills_unavailable',
    // a merge conflict of its pull request stayed untold past the bound of ADR-608; the link says why
    'conflict_untold',
    // the hub holds the task by its urgency while its organization's free subscription quota is below the threshold
    // (ADR-1148): no agent works, it continues by itself; a higher urgency whose threshold the figure reaches lifts the
    // pause at once, and `urgent` always does
    'urgency_hold',
    // the agent stopped with review work of a pull request it changed for the newest instruction unfinished, and the
    // platform's one wake did not finish it (ADR-1490): a person looks at the task
    'pulls_unfinished',
    // a step the task waited for ended and the platform could not wake its agent for it (ADR-4685): a person looks at
    // the task; the next prompt starts the next turn
    'wake_undelivered',
    // the platform is waking the agent for the end of a step (ADR-4685): it has not begun its turn yet; it ends by
    // itself. `wake_unknown`: its computer is away, so whether it works is unknown
    'wake_pending',
    'wake_unknown',
    // the computer of the agent's session does not take the platform's reminder of an open pull request (ADR-1517
    // section 10): whether the agent still works is unknown; the "since" line names how long the computer is silent
    'pulls_unheard',
    // the platform continues a turn a refusal of the model provider ended at a time (FIX-02): nothing works until then
    // (KONZEPT E-106), so it is no "In progress"
    'model_retry',
    // the early-stop check found that a turn ended with a question, an announced step or open work, and no turn
    // finished that work since (ADR-4681): the hub does not close the task
    'ended_early',
    // the hub cannot prove that the work is finished or that closing the task loses nothing, so the task stays open and
    // its state word is `unknown` (ADR-4681): the end of its last turn was not checked, or one of the causes after it
    'end_unchecked',
    'result_unread',
    'pull_missing',
    'terminal_open',
    'files_unsaved',
    'files_unknown',
  ],
  // the causes of a wait that ends by itself (ADR-4759, `common.json#/$defs/wait_cause`): nothing of the task works now.
  // `github_wait`: an operation waits for the GitHub account's quota and is checked again at a time, when it goes on
  // by itself or is held again (HOT-52, ADR-1051 addendum of 2026-12-21);
  // `model_retry`: the platform continues a turn a model rate limit or overload ended at a time (FIX-02)
  // `repair_place`: the hub starts the task, which repairs an ignored row, once one of the few places for such repairs
  // is free (ADR-5456)
  pending: [
    'queued',
    'starting',
    'operation',
    'test_vm',
    'work_vm',
    'github_wait',
    'checks',
    'mail',
    'host',
    'subagent',
    'quota_wait',
    'urgency_hold',
    'device',
    'repair_place',
  ],
  // the task's device does not answer: the hub cannot see whether it works (ADR-4759)
  unknown: ['device_silent', 'test_unreported'],
  // only what really works: a session in a turn, an operation a machine carries out, a subagent in a turn (ADR-4759)
  working: ['working', 'operation', 'subagents'],
  // `unstarted`: nobody started an agent on the task (HOT-53); `pull_*`: what the own pull request furthest from its
  // merge lacks when it does not wait for a person's merge (`agent_hub.attention.pulls`)
  done: ['idle', 'closed', 'unstarted', ...PULL_LACKS],
};

/** The message key of a reason's plain words (`attention` catalog); `operation` is an action that runs in `working` and
 *  one that waits in `pending`, so the waiting one has words of its own. */
export function reasonKey(category: Category, reason: string): string {
  if (category === 'pending' && reason === 'operation') return 'attention.reason.operation.waits';
  return REASONS[category].includes(reason) ? `attention.reason.${reason}` : `attention.generic.${category}`;
}

/** The operation types with which an agent asks a person (03-api.md section 9). */
export const ASKING_TYPES: Readonly<Record<string, string>> = {
  question: 'human.question',
  approval: 'human.approval',
};

/** The next step of a record: the hub's `next_action` (module comment). */
export type Action = NextAction;

export const APPROVED = 'Approved.';
export const DECLINED = 'Declined.';
/** The prompt that continues after an empty balance was set again. */
export const CONTINUE = 'Continue.';

/** The prompt of an approval (module comment). */
export function approvalText(approve: boolean, comment: string): string {
  const head = approve ? APPROVED : DECLINED;
  const text = comment.trim();
  return text === '' ? head : `${head}\n\n${text}`;
}

/** Why only a person can answer a question or give an approval (ADR-2194): the closed list the agent names in the
 *  operation's `reason`; the web shows only these, an older operation without one as before. No session asks a new
 *  question (ADR-2911); one asked before stays readable. */
export const QUESTION_REASONS = [
  'sign_in',
  'missing_access',
  'reserved_approval',
  'order_conflict',
  'security',
] as const;
export type QuestionReason = (typeof QUESTION_REASONS)[number];

/** The reason of the operation's sealed parameters, null without one of the list (an older operation names none). */
export function questionReason(value: unknown): QuestionReason | null {
  return QUESTION_REASONS.find((reason) => reason === value) ?? null;
}

/** The catalog key of a question reason's label (`attention.question.reason.<reason>`, de and en). */
export function questionReasonKey(reason: QuestionReason): string {
  return `attention.question.reason.${reason}`;
}

/** The agent's question: `verified` with the text and its reason (null without one), `unverifiable` with the code, or
 *  `missing` (not read yet). */
export type Question =
  | { readonly status: 'verified'; readonly text: string; readonly reason: QuestionReason | null }
  | { readonly status: 'unverifiable'; readonly code: string }
  | { readonly status: 'missing' };

const MISSING: Question = { status: 'missing' };

/** A memoized selector of the question behind a record (module comment). */
export function selectQuestion(wg: string, row: Pick<AttentionRow, 'task_id' | 'reason' | 'ref_kind' | 'ref_id'>) {
  const type = ASKING_TYPES[row.reason];
  if (type === undefined || row.ref_kind !== 'operation' || row.ref_id === null) return (): Question => MISSING;
  const operation = selectOperationParts(wg, row.ref_id);
  let last: { view: unknown; question: Question } | null = null;
  return (state: StoreState): Question => {
    const view = operation(state);
    if (last !== null && last.view === view) return last.question;
    let question: Question = MISSING;
    if (view.params.status === 'unverifiable') question = { status: 'unverifiable', code: view.params.code };
    // Shown only with the hub's row of the operation: its device must be the author of the sealed parameters (checked
    // by the operation view), and it must be an asking operation of this record's task.
    if (view.params.status === 'verified' && view.row !== null) {
      const text = view.params.value.params.question;
      const reason = questionReason(view.params.value.params.reason);
      const asked = view.params.value.type === type && view.row.type === type && view.row.task_id === row.task_id;
      question =
        asked && typeof text === 'string' && text !== ''
          ? { status: 'verified', text, reason }
          : { status: 'unverifiable', code: 'params_invalid' };
    }
    last = { view, question };
    return question;
  };
}

/** Entries of a group in the DOM at most (HOT-05: the window keeps the DOM small however long the group is). */
export const WINDOW = 50;
/** The window moves by this many entries. */
export const STEP = 25;

/**
 * A selector of the task rows of `ids` that are known (the shown entries, for their titles and owners); the same array
 * while the task rows are unchanged.
 */
export function selectTaskRows(ids: readonly string[]): (state: StoreState) => readonly TaskRow[] {
  let last: { tasks: unknown; rows: readonly TaskRow[] } | null = null;
  return (state) => {
    const tasks = state.tasks.tasks;
    if (last !== null && last.tasks === tasks) return last.rows;
    const rows = ids.flatMap((id) => (tasks[id] === undefined ? [] : [tasks[id]]));
    last = { tasks, rows };
    return rows;
  };
}

/**
 * Whether the organization shows no task: its counters are known and count no open task and none finished today (the
 * start page shows one list at a time, so its counters answer for all of them).
 */
export const selectNoTask =
  (org: string) =>
  (state: StoreState): boolean => {
    const summary = state.attention.summaries[org];
    if (summary === undefined) return false;
    return summary.open_total === 0 && summary.done_since === 0;
  };

/** The text of a count badge: the number, `99+` above 99. */
export const badgeText = (count: number): string => (count > 99 ? '99+' : String(count));
