// Slice `opsSources`: the live signal of the operations sources (ADR-4755). The frame `platform_ops_sources` names
// nothing: it tells the open clients of the people with a platform role that the hub stored a result. The slice counts
// the frames and keeps nothing else; the page reads the list again from the hub when the count moves (push is a hint,
// pull is the truth; `ui/hooks/useLiveReload.ts` covers a reconnect).
import type { Slice, Store } from '../store';

export interface OpsSourcesState {
  readonly pulses: number;
}

declare module '../store' {
  interface StoreState {
    opsSources: OpsSourcesState;
  }
}

export const slice: Slice<'opsSources'> = { name: 'opsSources', initial: () => ({ pulses: 0 }) };

/** The frames this slice applies (`core/net/frames.ts`): `platform_ops_sources`. */
export const frames = {
  platform_ops_sources: (store: Store) => {
    store.update('opsSources', (state) => ({ pulses: state.pulses + 1 }));
  },
};
