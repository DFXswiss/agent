// The forms of a sprint and of its health as the hub answers them (ADR-906 section 4; WM-07's contract
// `objects.json#/$defs/sprint` and `sprint_health`; work package WM-21). Their own module, so the board's view
// (`board.ts`) and the backlog (`sprints.ts`) read them without importing each other.
import { isRecord } from '../registry';
import type { Unit } from './board';

export const SPRINT_STATES = ['planned', 'active', 'closed'] as const;
export type SprintState = (typeof SPRINT_STATES)[number];

/** The units a board counts in (`board.ts`, `UNITS`), as a sprint's health names them. */
const HEALTH_UNITS: readonly string[] = ['points', 'time', 'tasks'];

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const DAY = /^\d{4}-\d{2}-\d{2}$/;

const isCount = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;
const isDayOrNull = (value: unknown): value is string | null =>
  value === null || (typeof value === 'string' && DAY.test(value));
const isTextOrNull = (value: unknown): value is string | null => value === null || typeof value === 'string';

export interface Sprint {
  readonly id: string;
  readonly board: string;
  readonly number: number;
  readonly state: SprintState;
  readonly start: string | null;
  readonly end: string | null;
  readonly archived: boolean;
}

/** A sprint of the hub in its form, or null (an answer of another form is no answer of the hub). */
export function sprintOf(value: unknown): Sprint | null {
  if (!isRecord(value) || typeof value.sprint_id !== 'string' || !UUID.test(value.sprint_id)) return null;
  if (typeof value.board_id !== 'string' || !Number.isSafeInteger(value.number) || (value.number as number) < 1) {
    return null;
  }
  if (!(SPRINT_STATES as readonly unknown[]).includes(value.state)) return null;
  if (!isDayOrNull(value.start_date) || !isDayOrNull(value.end_date) || !isTextOrNull(value.archived_at)) return null;
  return {
    id: value.sprint_id,
    board: value.board_id,
    number: value.number as number,
    state: value.state as SprintState,
    start: value.start_date,
    end: value.end_date,
    archived: value.archived_at !== null,
  };
}

/** The figures of a category split: the total and each category's share, in the board's unit or in tasks. */
export interface Split {
  readonly total: number;
  readonly todo: number;
  readonly inProgress: number;
  readonly completed: number;
}

function splitOf(value: unknown): Split | null {
  if (!isRecord(value)) return null;
  const { total, todo, inProgress, completed } = value;
  if (!isCount(total) || !isCount(todo) || !isCount(inProgress) || !isCount(completed)) return null;
  return { total, todo, inProgress, completed };
}

/** The health of a sprint: the hub's figures over the current tasks of the sprint the reader reads. */
export interface SprintHealth {
  readonly sprint: string;
  readonly state: SprintState;
  readonly unit: Unit;
  readonly estimate: Split;
  readonly tasks: Split;
  /** The sprint's days, those begun on the reader's day and those left; null for a sprint without days. */
  readonly days: { readonly total: number; readonly elapsed: number; readonly remaining: number } | null;
}

export function healthOf(value: unknown): SprintHealth | null {
  if (!isRecord(value) || typeof value.sprint_id !== 'string') return null;
  if (!(SPRINT_STATES as readonly unknown[]).includes(value.state)) return null;
  if (typeof value.unit !== 'string' || !HEALTH_UNITS.includes(value.unit)) return null;
  const estimate = splitOf(value.estimate);
  const tasks = splitOf(value.tasks);
  if (estimate === null || tasks === null) return null;
  let days: SprintHealth['days'] = null;
  if (value.days !== null) {
    if (!isRecord(value.days)) return null;
    const { total, elapsed, remaining } = value.days;
    if (!isCount(total) || !isCount(elapsed) || !isCount(remaining)) return null;
    days = { total, elapsed, remaining };
  }
  return {
    sprint: value.sprint_id,
    state: value.state as SprintState,
    unit: value.unit as Unit,
    estimate,
    tasks,
    days,
  };
}
