// Slice `platformOperations`: the live signal of the operations page (08-monitoring.md section 8.4, ADR-4753). The
// frame `platform_operations` is content-free and tells every open client of a person with a platform role that a
// stored item changed or was measured again; the slice counts the frames and nothing else. The page reads the items again from the hub when
// the count moves (push is a hint, pull is the truth; `ui/hooks/useLiveReload.ts` covers a reconnect).
import type { Slice, Store } from '../store';

export interface PlatformOperationsState {
  /** Frames since the sign-in. */
  readonly pulse: number;
}

declare module '../store' {
  interface StoreState {
    platformOperations: PlatformOperationsState;
  }
}

export const slice: Slice<'platformOperations'> = { name: 'platformOperations', initial: () => ({ pulse: 0 }) };

/** The frames this slice applies (`core/net/frames.ts`): `platform_operations`. */
export const frames = {
  platform_operations: (store: Store) => store.update('platformOperations', ({ pulse }) => ({ pulse: pulse + 1 })),
};
