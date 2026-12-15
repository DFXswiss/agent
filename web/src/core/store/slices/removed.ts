// Slice `removed`: per task the placeholders of its events the hub's cleanup removed (`core/chat/removed.ts`, the
// owner's decision of 2026-12-15, ADR-111 addendum 2026-12-15 on event contents) – the chat shows each where its event stood. A task
// without an entry has not been read (or the hub has none to give).
import type { RemovedEntry } from '../../chat/removed';
import type { Slice, Store } from '../store';

export interface RemovedState {
  readonly byTask: Readonly<Record<string, readonly RemovedEntry[]>>;
}

declare module '../store' {
  interface StoreState {
    removed: RemovedState;
  }
}

export const slice: Slice<'removed'> = { name: 'removed', initial: () => ({ byTask: {} }) };

export function setRemoved(store: Store, task: string, entries: readonly RemovedEntry[]): void {
  store.update('removed', (state) => ({ byTask: { ...state.byTask, [task]: entries } }));
}

/** Drops what the slice holds of `task` (a read that failed: no old copy is shown as the hub's state). */
export function clearRemoved(store: Store, task: string): void {
  store.update('removed', (state) => {
    if (!(task in state.byTask)) return state;
    const { [task]: _dropped, ...rest } = state.byTask;
    return { byTask: rest };
  });
}
