// The shared read of the per-reader object in the web client (ADR-906 sections 11 and 13; work package WM-06): the
// one module that takes `task_reader` out of the hub's task answers and that a part of the pages asks for it. The hub
// answers it only while work management is on (WM-01), so a hub with the switch off, or an older hub, sends none and
// nothing is stored: every part that shows a per-reader value shows nothing then.
//
// - `GET /v1/workgroups/{wg}/tasks`: `readers`, at most one per row, in the order of `tasks` (`listReaders`);
// - `GET /v1/tasks/{task}`: `reader` beside `task` (`taskReader`);
// - both enter the slice `readers` (`core/store/slices/readers.ts`), which a `task` frame marks stale;
// - `selectReader` answers what a part shows: the reader, or loading while none is stored or it is stale. A stale
//   reader is read again through `core/work/refresh.ts`, never shown as the value read before.
//
// A field of `task_reader` this client does not read is kept as it came (the slice's `TaskReader`), so a hub that
// answers a later package's field before this client reads it changes nothing here; the package that reads a field adds
// its check to `isTaskReader` of the slice. The reads that bring the readers (the list read and `GET /v1/tasks/{task}`)
// name the reader's time zone in `tz` while the hub has work management on (`core/work/zone.ts`, WM-09), so `overdue`
// is the hub's state for the reader's day (work-management-work-packages.md, section 4, "The time zone of a request").
import { isRecord } from '../registry';
import { isTaskReader, putReaders, type TaskReader } from '../store/slices/readers';
import type { Store, StoreState } from '../store/store';

export type { TaskChildren, TaskReader } from '../store/slices/readers';

/** What a part shows of the reader of a task. */
export type ReaderState = { readonly status: 'loading' } | { readonly status: 'ready'; readonly reader: TaskReader };

const LOADING: ReaderState = { status: 'loading' };
const ready = new WeakMap<TaskReader, ReaderState>();

/** The reader of `task` as a part shows it (the same object while it does not change). */
export const selectReader =
  (task: string) =>
  (state: StoreState): ReaderState => {
    const reader = state.readers.byTask[task];
    if (reader === undefined || Object.hasOwn(state.readers.stale, task)) return LOADING;
    let found = ready.get(reader);
    if (found === undefined) {
      found = { status: 'ready', reader };
      ready.set(reader, found);
    }
    return found;
  };

/** Whether the reader of `task` is stale (a frame changed the task after its reader was read). */
export const selectReaderStale =
  (task: string) =>
  (state: StoreState): boolean =>
    Object.hasOwn(state.readers.stale, task);

/**
 * The readers of a list answer: `readers` beside `tasks`, each a `task_reader` of a task of the page (anything else -
 * a reader of another task, a malformed one, a list of another form - is left out, never half-applied). An older hub
 * and a hub with the switch off send none.
 */
export function listReaders(body: unknown, taskIds: readonly string[]): TaskReader[] {
  if (!isRecord(body) || !Array.isArray(body.readers)) return [];
  const ids = new Set(taskIds);
  return body.readers.filter((reader): reader is TaskReader => isTaskReader(reader) && ids.has(reader.task_id));
}

/** The reader of a task answer (`reader` beside `task`), null when there is none or it names another task. */
export function taskReader(body: unknown, task: string): TaskReader | null {
  if (!isRecord(body) || !isTaskReader(body.reader) || body.reader.task_id !== task) return null;
  return body.reader;
}

/** Stores the readers of a list answer (`listReaders`). */
export function putListReaders(store: Store, body: unknown, taskIds: readonly string[]): void {
  putReaders(store, listReaders(body, taskIds));
}

/** Stores the reader of a task answer (`taskReader`). */
export function putTaskReader(store: Store, body: unknown, task: string): void {
  const reader = taskReader(body, task);
  if (reader !== null) putReaders(store, [reader]);
}
