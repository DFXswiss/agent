// Slice `ciWaits`: how many live frames `ci_waits` (03-api.md section 5, contracts/changes/CI-WAITS.md) each task
// received. The frame has no content: the CI tab of the task reads the checks that wait for a device again when the
// number changes, and the slice keeps no copy of the hub's answer.
import { isRecord } from '../../registry';
import type { Slice, Store } from '../store';

export interface CiWaitsState {
  readonly changes: Readonly<Record<string, number>>;
}

declare module '../store' {
  interface StoreState {
    ciWaits: CiWaitsState;
  }
}

export const slice: Slice<'ciWaits'> = { name: 'ciWaits', initial: () => ({ changes: {} }) };

export const frames = {
  ci_waits: (store: Store, data: unknown): void => {
    if (!isRecord(data) || typeof data.task_id !== 'string') return;
    const task = data.task_id;
    store.update('ciWaits', ({ changes }) => ({ changes: { ...changes, [task]: (changes[task] ?? 0) + 1 } }));
  },
};
