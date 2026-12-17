// The status button of the task page (ADR-906 sections 1 and 10; work package WM-08): the moves a task may take now,
// as the hub answers them, and a move. No client judges a transition: the hub answers the moves
// (`GET /v1/tasks/{task}/transitions`, WM-02) with the conditions that still fail for each (`blocked_by`, each with the
// field of the fields route whose value in the same request can satisfy it), and it judges every move again when it is
// written (`PUT /v1/tasks/{task}/fields`, `status_id` or `status` with an optional `resolution_id`). A move the hub
// refuses comes back as a `409 conflict` with its reason (`transition`, `condition` with the failing codes,
// `hierarchy`, `moving`), which the page says in words (`pageRefusal`).
//
// The read is a route of work management: it is asked only while the hub has the switch on (the page renders the
// button only then), so a hub with the switch off - or one from before it - is never asked.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { TaskRow } from '../store/slices/tasks';
import { type WorkFields, putFields } from '../tasks/tickets';
import type { TasksContext } from '../tasks/pull';
import { type Category, isCategory } from './codes';

/** A condition of the workflow that still fails for a move, with the field that can satisfy it in the same request. */
export interface Blocked {
  readonly condition: string;
  readonly field: string | null;
}

/** One move the task may take now. */
export interface Move {
  /** The transition of the workflow (null: the built-in default workflow, which needs none). */
  readonly transition: string | null;
  /** The own status it leads to (null: the default status of `category`). */
  readonly to: string | null;
  readonly category: Category;
  readonly blockedBy: readonly Blocked[];
}

/** The hub's answer for a task: where it stands and the moves it may take. */
export interface Moves {
  readonly task: string;
  readonly workflow: string | null;
  readonly category: Category;
  readonly status: string | null;
  readonly moves: readonly Move[];
}

/** The most moves an answer may name: a workflow holds at most 200 live transitions (ADR-906 section 1, Bounds). */
export const MOVES_MAX = 200;

const isId = (value: unknown): value is string => typeof value === 'string' && value.length > 0;
const isIdOrNull = (value: unknown): value is string | null => value === null || isId(value);

function blocked(value: unknown): Blocked[] | null {
  if (!Array.isArray(value)) return null;
  const found: Blocked[] = [];
  for (const item of value) {
    if (!isRecord(item) || !isId(item.condition) || !isIdOrNull(item.field)) return null;
    found.push({ condition: item.condition, field: item.field });
  }
  return found;
}

function move(value: unknown): Move | null {
  if (!isRecord(value) || !isIdOrNull(value.transition_id) || !isIdOrNull(value.to_status_id)) return null;
  if (!isCategory(value.category)) return null;
  const blockedBy = blocked(value.blocked_by);
  if (blockedBy === null) return null;
  return { transition: value.transition_id, to: value.to_status_id, category: value.category, blockedBy };
}

/** The moves of an answer for `task`; null when the answer is out of form (never half-applied). */
export function parseMoves(body: unknown, task: string): Moves | null {
  if (!isRecord(body) || body.task_id !== task || !isIdOrNull(body.workflow_id) || !isIdOrNull(body.status_id)) {
    return null;
  }
  if (!isCategory(body.category) || !Array.isArray(body.transitions) || body.transitions.length > MOVES_MAX) {
    return null;
  }
  const moves: Move[] = [];
  for (const item of body.transitions) {
    const found = move(item);
    if (found === null) return null;
    // the status the task stands in is no move
    if (found.to === body.status_id && found.category === body.category) continue;
    moves.push(found);
  }
  return { task, workflow: body.workflow_id, category: body.category, status: body.status_id, moves };
}

/** Reads the moves `task` may take now (module comment); a refusal or an answer out of form throws. */
export async function loadMoves(context: Pick<TasksContext, 'client'>, task: string): Promise<Moves> {
  const body = await context.client.request('GET', `/v1/tasks/${encodeURIComponent(task)}/transitions`);
  const moves = parseMoves(body, task);
  if (moves === null) throw new HubError('unavailable', 200);
  return moves;
}

/**
 * The default statuses of a workflow (`GET /v1/orgs/{org}/workflows/{workflow}`, org:member): the status of each
 * category a task holds as `status_id` null. A task in a default status shows its category (WM-06, `statusLabel`), so
 * the status button names a move into one by the same words - the words the lozenge shows once the hub moved it.
 */
export async function loadDefaults(
  context: Pick<TasksContext, 'client'>,
  org: string,
  workflow: string,
): Promise<ReadonlySet<string>> {
  const body = await context.client.request(
    'GET',
    `/v1/orgs/${encodeURIComponent(org)}/workflows/${encodeURIComponent(workflow)}`,
  );
  const found = isRecord(body) && isRecord(body.workflow) ? body.workflow.statuses : undefined;
  if (!Array.isArray(found)) throw new HubError('unavailable', 200);
  return new Set(
    found.flatMap((status) =>
      isRecord(status) && status.category_default === true && isId(status.status_id) ? [status.status_id] : [],
    ),
  );
}

/** Whether a move asks for a resolution first: the hub names `resolution_required` among its failing conditions. */
export const needsResolution = (move: Move): boolean =>
  move.blockedBy.some((item) => item.condition === 'resolution_required');

/** The conditions of a move that no choice on the status button can satisfy (all but a resolution). */
export const otherBlocks = (move: Move): readonly Blocked[] =>
  move.blockedBy.filter((item) => item.condition !== 'resolution_required');

/**
 * The fields of a move: an own status by its ID (its category follows it), the default status of a category by the
 * category alone ("`status` alone means the default status of that category"); `resolution` a resolution of the
 * organization, null or absent for the built-in one.
 */
export function moveFields(move: Move, resolution: string | null = null): WorkFields {
  return {
    ...(move.to === null ? { status: move.category } : { status_id: move.to }),
    ...(resolution !== null && { resolution_id: resolution }),
  };
}

/** Writes a move; the store holds the hub's row once it answers. */
export function moveTask(
  context: TasksContext,
  row: TaskRow,
  move: Move,
  resolution: string | null = null,
): Promise<TaskRow> {
  return putFields(context, row, moveFields(move, resolution));
}

/** Why the hub refused a write of the task page, in the words the page says (`work.page.refused.*`). */
export type PageRefusal =
  | 'transition'
  | 'condition'
  | 'hierarchy'
  | 'moving'
  | 'conflict'
  | 'invalid'
  | 'quota'
  | 'forbidden'
  | 'not_found'
  | 'failed';

/** A refusal of the hub with the failing condition codes it named. */
export interface Refused {
  readonly reason: PageRefusal;
  readonly conditions: readonly string[];
}

const CONFLICTS: readonly string[] = ['transition', 'condition', 'hierarchy', 'moving'];

/** The refusal of a failed write (module comment); a failure that is no answer of the hub is `failed`. */
export function pageRefusal(error: unknown): Refused {
  if (!(error instanceof HubError)) return { reason: 'failed', conditions: [] };
  const detail = isRecord(error.detail) ? error.detail : {};
  if (error.code === 'conflict') {
    const reason = typeof detail.reason === 'string' && CONFLICTS.includes(detail.reason) ? detail.reason : 'conflict';
    const conditions = Array.isArray(detail.conditions)
      ? detail.conditions.filter((code): code is string => typeof code === 'string')
      : [];
    return { reason: reason as PageRefusal, conditions: reason === 'condition' ? conditions : [] };
  }
  if (error.code === 'request_invalid') return { reason: 'invalid', conditions: [] };
  if (error.code === 'quota_exceeded') return { reason: 'quota', conditions: [] };
  if (error.code === 'forbidden' || error.code === 'not_found') return { reason: error.code, conditions: [] };
  return { reason: 'failed', conditions: [] };
}
