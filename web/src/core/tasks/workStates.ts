// The seven task states of the design DFX Work (contracts/changes/DFX-WORK-STATES.md and TASK-WAITS.md, 06-web.md
// section 5.1a): "Waiting for merge" (`merge`), "Waiting" (`waiting`), "Running" (`working`), "Goes on by itself"
// (`pending`), "Not known" (`unknown`), "No agent" (`noagent`) and "Finished" (`done`; Home shows "Finished today").
// The hub derives the state of every task (`work_state` of its attention record) and counts them (`by_work_state` and
// `done_today` of `GET /v1/orgs/{org}/tasks/counts` and `GET /v1/me/tasks/counts`, rule E-58); this module reads both and derives and adds up nothing. A list of one state is the hub's filter
// `work_state` (list key `work_state`, `withWorkState`), so its rows are exactly the tasks the counters count for it.
import { isRecord } from '../registry';
import { PULL_LACKS, WORK_STATES, type WorkState } from '../store/slices/attention';
import type { StoreState } from '../store/store';
import { filterKey, parseFilter } from './filters';

export { WORK_STATES, type WorkState };

/** The counters of the seven states as the hub counts them, under the filters of the request. */
export interface WorkStateCounts {
  /** The tasks per state, matching every filter but the overview and the situation (as the situations). */
  readonly byWorkState: Readonly<Record<WorkState, number>>;
  /** The part of `done` closed since the start of the reader's day (the request's `tz`, UTC without one). */
  readonly doneToday: number;
}

/** The states of ADR-4759 (a wait that ends by itself, a device that does not answer): a hub of before it names no such
 *  task and leaves their counters out, which counts as 0. */
export const WAIT_STATES: readonly string[] = ['pending', 'unknown'];

const isCount = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;

/**
 * The counters of the seven states of a counters answer: null when the answer has neither field (a hub of before
 * DFX-WORK-STATES: the page shows no figure, "–"), `undefined` when they are of another form (the answer is refused).
 */
export function readWorkStateCounts(body: Readonly<Record<string, unknown>>): WorkStateCounts | null | undefined {
  const { by_work_state: counts, done_today: today } = body;
  if (counts === undefined && today === undefined) return null;
  if (!isRecord(counts) || !isCount(today)) return undefined;
  const entries = WORK_STATES.map(
    (state) => [state, counts[state] ?? (WAIT_STATES.includes(state) ? 0 : null)] as const,
  );
  if (!entries.every(([, count]) => isCount(count))) return undefined;
  const byWorkState = Object.fromEntries(entries);
  return { byWorkState: byWorkState as Record<WorkState, number>, doneToday: today };
}

/** Whether a text is one of the seven states (a value of the hub's query `work_state`). */
export const isWorkState = (value: unknown): value is WorkState => WORK_STATES.includes(value as WorkState);

/** The list key `key` filtered by the task state `state` (the hub's query `work_state`), or without that filter for
 *  null: the Home tiles and the status select of the task list set it, and the counters of the key take it too. */
export const withWorkState = (key: string | null, state: WorkState | null): string | null =>
  filterKey({ ...parseFilter(key), work_state: state });

/** The zone of the reader's day the hub takes without `tz`. */
const UTC = 'UTC';

/**
 * The list key `key` of "Finished today" (the hub's query `done_today`, DFX-WORK-STATES): only the tasks closed since
 * the start of the reader's day in the zone `tz`, exactly the tasks `done_today` counts for counters read in that zone
 * - so pass the `tz` the counters named, null for counters read without one (the hub's UTC day). `false` clears it.
 * The client computes no day of its own: the hub takes the zone and computes the day as it counts it.
 */
export const withDoneToday = (key: string | null, tz: string | null | false): string | null =>
  filterKey({ ...parseFilter(key), done_today: tz === false ? null : (tz ?? UTC) });

/** The zone of "Finished today" a list key filters by, null when it does not. */
export const doneTodayOf = (key: string | null): string | null => parseFilter(key).done_today ?? null;

/** The task state a list key filters by, null when it filters by none (or by a value that is no state). */
export function workStateOf(key: string | null): WorkState | null {
  const value = parseFilter(key).work_state;
  return isWorkState(value) ? value : null;
}

/**
 * The column of the task state in the table view of the Tasks page (the prototype's "Status": ring and word): a
 * column of the page alone, always shown after the title, never one of a saved view - it is no `view_column` of the
 * contract (`viewColumns` of `./handling` leaves it out, as the handling's).
 */
export const STATE_COLUMN = 'work_state';

/**
 * The catalog key of a task's state word: the word of its state, or - for a task whose own pull request lacks something
 * else than a person's merge - what is missing, as the hub names it in the record's `reason`.
 */
export const workStateKey = (state: WorkState, reason?: string): string =>
  state === 'noagent' && reason !== undefined && PULL_LACKS.includes(reason)
    ? `attention.reason.${reason}`
    : `task.work-state.${state}`;

/** The state of a task as the hub names it on its attention record; null while no record (or no state) is known. */
export function selectWorkState(task: string): (state: StoreState) => WorkState | null {
  return (state) => state.attention.rows[task]?.work_state ?? null;
}
