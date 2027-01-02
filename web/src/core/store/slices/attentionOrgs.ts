// Slice `attentionOrgs`: the live signal of the other organizations with tasks of a situation
// (contracts/changes/LISTS-ELSEWHERE.md). The frame `attention_orgs` names nothing: it tells the user that the hub
// counted a change. The slice counts the frames and keeps nothing else; the page reads the list again from the hub when
// the count moves (push is a hint, pull is the truth; `ui/hooks/useLiveReload.ts` covers a reconnect).
import type { Slice, Store } from '../store';

export interface AttentionOrgsState {
  readonly pulses: number;
}

declare module '../store' {
  interface StoreState {
    attentionOrgs: AttentionOrgsState;
  }
}

export const slice: Slice<'attentionOrgs'> = { name: 'attentionOrgs', initial: () => ({ pulses: 0 }) };

/** The frames this slice applies (`core/net/frames.ts`): `attention_orgs`. */
export const frames = {
  attention_orgs: (store: Store) => {
    store.update('attentionOrgs', (state) => ({ pulses: state.pulses + 1 }));
  },
};
