// Slice `mergeConstraints`: how many live frames `merge_constraints` each workgroup received: the hub took a settings
// event, accepted a publication of merge rules or recorded a dispute about them. The settings page reads the state again
// (`loadConstraints`) when the number of its workgroup changes; the slice keeps no copy of a hub answer.
import { isRecord } from '../../registry';
import type { Slice, Store } from '../store';

export interface MergeConstraintsState {
  readonly changes: Readonly<Record<string, number>>;
}

declare module '../store' {
  interface StoreState {
    mergeConstraints: MergeConstraintsState;
  }
}

export const slice: Slice<'mergeConstraints'> = { name: 'mergeConstraints', initial: () => ({ changes: {} }) };

export const frames = {
  merge_constraints: (store: Store, data: unknown): void => {
    if (!isRecord(data) || typeof data.wg_id !== 'string') return;
    const wg = data.wg_id;
    store.update('mergeConstraints', ({ changes }) => ({ changes: { ...changes, [wg]: (changes[wg] ?? 0) + 1 } }));
  },
};
