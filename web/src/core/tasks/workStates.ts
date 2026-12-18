// The five task states of the design DFX Work (contracts/changes/DFX-WORK-STATES.md, 06-web.md section 5.1a): "Waiting
// for merge" (`merge`), "Waiting" (`waiting`), "Running" (`working`), "No agent" (`noagent`) and "Finished" (`done`;
// Home shows "Finished today"). The hub derives the state of every task (`work_state` of its attention record) and
// counts them (`by_work_state` and `done_today` of `GET /v1/orgs/{org}/tasks/counts` and `GET /v1/me/tasks/counts`,
// rule E-58); this module reads both and derives and adds up nothing.
import { isRecord } from '../registry';
import { WORK_STATES, type WorkState } from '../store/slices/attention';
import type { StoreState } from '../store/store';

export { WORK_STATES, type WorkState };

/** The counters of the five states as the hub counts them, under the filters of the request. */
export interface WorkStateCounts {
  /** The tasks per state, matching every filter but the overview and the situation (as the situations). */
  readonly byWorkState: Readonly<Record<WorkState, number>>;
  /** The part of `done` closed since the start of the reader's day (the request's `tz`, UTC without one). */
  readonly doneToday: number;
}

const isCount = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;

/**
 * The counters of the five states of a counters answer: null when the answer has neither field (a hub of before
 * DFX-WORK-STATES: the page shows no figure, "–"), `undefined` when they are of another form (the answer is refused).
 */
export function readWorkStateCounts(body: Readonly<Record<string, unknown>>): WorkStateCounts | null | undefined {
  const { by_work_state: counts, done_today: today } = body;
  if (counts === undefined && today === undefined) return null;
  if (!isRecord(counts) || !WORK_STATES.every((state) => isCount(counts[state])) || !isCount(today)) return undefined;
  const byWorkState = Object.fromEntries(WORK_STATES.map((state) => [state, counts[state] as number]));
  return { byWorkState: byWorkState as Record<WorkState, number>, doneToday: today };
}

/** The state of a task as the hub names it on its attention record; null while no record (or no state) is known. */
export function selectWorkState(task: string): (state: StoreState) => WorkState | null {
  return (state) => state.attention.rows[task]?.work_state ?? null;
}
