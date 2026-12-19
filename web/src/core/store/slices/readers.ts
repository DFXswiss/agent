// Slice `readers` (ADR-906 sections 11 and 13, "the per-reader object"; work package WM-06): what a task answer holds
// for the caller alone - `task_reader` of `api/objects.json`, answered beside the row (`reader` of
// `GET /v1/tasks/{task}`, `readers` of `GET /v1/workgroups/{wg}/tasks`) and never in a frame. The slice keeps the
// newest answer per task. A `task` frame changes the row and not the reader, so it marks the reader of that task and
// of its parent stale (a child's status is a part of its parent's `children`): a stale reader is shown as loading until
// the next answer (`core/work/reader.ts` reads it again), never as the value read before.
import { isRecord } from '../../registry';
import type { Slice, Store } from '../store';

/** `task_children` of the contracts: the hub's count of a task's children by category. */
export interface TaskChildren {
  readonly total: number;
  readonly todo: number;
  readonly inProgress: number;
  readonly completed: number;
}

/**
 * `task_reader` of the contracts: its fields are the packages' (watching: WM-16a, children: WM-03). The per-reader
 * object is an extension point - each later package adds its fields (WM-16b its time sums, WM-07, WM-09) to the
 * contract and to the hub, which then answers them to every client - so this client checks only the fields it reads
 * and keeps every other field of the answer as it came, for the package that reads it: a reader with a field this
 * client does not know is stored, never dropped (a dropped reader would stay "loading" and be read again in each round).
 */
export interface TaskReader {
  readonly task_id: string;
  readonly watching?: boolean;
  readonly children?: TaskChildren;
  /** Whether the task is overdue on the reader's day of the read's `tz` (ADR-906 section 5, WM-09). */
  readonly overdue?: boolean;
  /** The time sums of the direct children and of the task with them (WM-16b, `task_time_sums`; read by WM-17). */
  readonly time_children?: TimeSums;
  readonly time_total?: TimeSums;
  /** The fields of later packages, kept unread. */
  readonly [field: string]: unknown;
}

export interface ReadersState {
  /** The newest answered reader per task. */
  readonly byTask: Readonly<Record<string, TaskReader>>;
  /** Tasks whose reader a frame made stale: shown as loading until the next answer. */
  readonly stale: Readonly<Record<string, true>>;
}

declare module '../store' {
  interface StoreState {
    readers: ReadersState;
  }
}

export const slice: Slice<'readers'> = {
  name: 'readers',
  initial: () => ({ byTask: {}, stale: {} }),
};

/** The most a child count can be (the hub's bound of children per parent, ADR-906 section 2). */
export const CHILDREN_MAX = 500;

const isCount = (value: unknown): value is number =>
  Number.isSafeInteger(value) && (value as number) >= 0 && (value as number) <= CHILDREN_MAX;

const CHILD_FIELDS = ['total', 'todo', 'inProgress', 'completed'] as const;

/** `task_children`: four counts of at most 500 whose parts add up to the total (a later field is kept unread). */
export function isTaskChildren(value: unknown): value is TaskChildren {
  if (!isRecord(value) || !CHILD_FIELDS.every((field) => isCount(value[field]))) return false;
  const { total, todo, inProgress, completed } = value as unknown as TaskChildren;
  return todo + inProgress + completed === total;
}

/** `task_time_sums` of the contracts: the estimates summed (null: none holds one) and the time spent, in seconds. */
export interface TimeSums {
  readonly original: number | null;
  readonly remaining: number | null;
  readonly spent: number;
}

const isSum = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;

/** `task_time_sums` in its form. */
export function isTimeSums(value: unknown): value is TimeSums {
  return (
    isRecord(value) &&
    (value.original === null || isSum(value.original)) &&
    (value.remaining === null || isSum(value.remaining)) &&
    isSum(value.spent)
  );
}

/**
 * `task_reader`: a task ID and the fields this client reads in their form; every other field is a later package's and
 * is kept as it came (the interface's comment). A field this client reads that is out of its form still refuses the
 * reader: it is never half-applied.
 */
export function isTaskReader(value: unknown): value is TaskReader {
  return (
    isRecord(value) &&
    typeof value.task_id === 'string' &&
    (value.watching === undefined || typeof value.watching === 'boolean') &&
    (value.overdue === undefined || typeof value.overdue === 'boolean') &&
    (value.children === undefined || isTaskChildren(value.children)) &&
    (value.time_children === undefined || isTimeSums(value.time_children)) &&
    (value.time_total === undefined || isTimeSums(value.time_total))
  );
}

/** Stores answered readers (a malformed one is ignored, never half-applied); each is no longer stale. */
export function putReaders(store: Store, readers: readonly TaskReader[]): void {
  if (readers.length === 0) return;
  store.update('readers', (state) => {
    const stale = { ...state.stale };
    for (const reader of readers) delete stale[reader.task_id];
    const byTask = { ...state.byTask, ...Object.fromEntries(readers.map((reader) => [reader.task_id, reader])) };
    return { byTask, stale };
  });
}

/** Marks the readers of `tasks` stale (module comment); a task without a stored reader stays as it is. */
export function staleReaders(store: Store, tasks: readonly string[]): void {
  store.update('readers', (state) => {
    const marked = tasks.filter((task) => Object.hasOwn(state.byTask, task) && !Object.hasOwn(state.stale, task));
    if (marked.length === 0) return state;
    return { ...state, stale: { ...state.stale, ...Object.fromEntries(marked.map((task) => [task, true as const])) } };
  });
}

/** The frames this slice applies (`core/net/frames.ts`): a `task` frame makes its reader and its parent's stale. */
export const frames: Readonly<Record<string, (store: Store, data: unknown) => void>> = {
  task: (store, data) => {
    if (!isRecord(data) || typeof data.task_id !== 'string') return;
    const parent = typeof data.parent_id === 'string' ? [data.parent_id] : [];
    staleReaders(store, [data.task_id, ...parent]);
  },
};
