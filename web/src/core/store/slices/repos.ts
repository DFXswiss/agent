// Slice `repos`: how many live frames `pulls` (ADR-1137 section 7, 03-api.md section 5) each organization received.
// The pages of the repository overview read the hub again when the number of their org changes; the slice keeps no
// copy of a hub answer (owner rule 2026-12-10: the page shows what the database holds and reloads it with the data).
import { isRecord } from '../../registry';
import type { Slice, Store } from '../store';

export interface ReposState {
  readonly changes: Readonly<Record<string, number>>;
}

declare module '../store' {
  interface StoreState {
    repos: ReposState;
  }
}

export const slice: Slice<'repos'> = { name: 'repos', initial: () => ({ changes: {} }) };

/** Counts a change of `org`'s pull requests (a frame, or a change the page made itself). */
export function countChange(store: Store, org: string): void {
  store.update('repos', (state) => ({ changes: { ...state.changes, [org]: (state.changes[org] ?? 0) + 1 } }));
}

export const frames = {
  pulls: (store: Store, data: unknown): void => {
    if (isRecord(data) && typeof data.org_id === 'string') countChange(store, data.org_id);
  },
};
