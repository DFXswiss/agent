// The row of an epic a part names (ADR-906 sections 2 and 10; work packages WM-06 and WM-20): the epic badge of a card
// (`EpicBadge.tsx`) and the lane of an epic on the status board (`screens/board/parts.tsx`). The row comes from the
// store; where the store does not hold it, it is read with `GET /v1/tasks/{task}` (the hub-call inventory's violation
// V60) at most once per sign-in and epic, whichever part asks first: a failed read is remembered for the sign-in and
// never repeated, and the part says it then (`unreadable`), naming nothing of a task the reader cannot read (invariant
// 2).
import { useEffect, useState } from 'react';
import type { TaskRow } from '../../core/store/slices/tasks';
import type { StoreState } from '../../core/store/store';
import { loadTask } from '../../core/tasks/send';
import { useStore } from '../hooks/useStore';
import { useAppEnv } from '../shell/context';

/** The read of an epic: under way, its row, or read in vain (gone, or not readable for this reader). */
export type EpicRead =
  | { readonly status: 'loading' }
  | { readonly status: 'ready'; readonly row: TaskRow }
  | { readonly status: 'unreadable' };

/** The reads asked per store and sign-in (`generation`) and epic: true once read, false once failed. */
const asked = new WeakMap<object, Map<string, Promise<boolean>>>();
/** The reads that ended, per store, sign-in and epic: a part that asks after the end knows it at once. */
const ended = new WeakMap<object, Map<string, boolean>>();

const none = (): null => null;

/** The read of the epic `epic` (null: no epic, and nothing is read). */
export function useEpic(epic: string | null): EpicRead | null {
  const { app } = useAppEnv();
  const row = useStore(
    epic === null ? none : (state: StoreState): TaskRow | null => state.tasks.tasks[epic] ?? null,
    app.store,
  );
  const key = epic === null ? null : `${app.store.generation} ${epic}`;
  const [failed, setFailed] = useState<string | null>(null);
  useEffect(() => {
    if (epic === null || key === null || row !== null) return;
    const reads = asked.get(app.store) ?? new Map<string, Promise<boolean>>();
    asked.set(app.store, reads);
    let read = reads.get(key);
    if (read === undefined) {
      const outcomes = ended.get(app.store) ?? new Map<string, boolean>();
      ended.set(app.store, outcomes);
      read = loadTask(app.tasks, epic).then(
        () => true,
        () => false,
      );
      void read.then((ok) => outcomes.set(key, ok));
      reads.set(key, read);
    }
    let live = true;
    void read.then((ok) => {
      if (live && !ok) setFailed(key);
    });
    return () => {
      live = false;
    };
  }, [app, epic, key, row]);
  if (epic === null) return null;
  if (row !== null) return { status: 'ready', row };
  const unreadable = failed === key || (key !== null && ended.get(app.store)?.get(key) === false);
  return unreadable ? { status: 'unreadable' } : { status: 'loading' };
}
