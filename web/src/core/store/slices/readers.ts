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

/** `task_reader` of the contracts: its fields are the packages' (watching: WM-16a, children: WM-03). */
export interface TaskReader {
  readonly task_id: string;
  readonly watching?: boolean;
  readonly children?: TaskChildren;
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
const READER_FIELDS = new Set(['task_id', 'watching', 'children']);

/** `task_children`: closed, four counts of at most 500 whose parts add up to the total. */
export function isTaskChildren(value: unknown): value is TaskChildren {
  if (!isRecord(value) || Object.keys(value).some((key) => !(CHILD_FIELDS as readonly string[]).includes(key))) {
    return false;
  }
  if (!CHILD_FIELDS.every((field) => isCount(value[field]))) return false;
  const { total, todo, inProgress, completed } = value as unknown as TaskChildren;
  return todo + inProgress + completed === total;
}

/** `task_reader`: closed, a task ID and the optional fields of the packages in their form. */
export function isTaskReader(value: unknown): value is TaskReader {
  return (
    isRecord(value) &&
    typeof value.task_id === 'string' &&
    Object.keys(value).every((key) => READER_FIELDS.has(key)) &&
    (value.watching === undefined || typeof value.watching === 'boolean') &&
    (value.children === undefined || isTaskChildren(value.children))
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
