// Slice `orgModels`: the live signal of the model list of an organization (ADR-5092, 03-api.md section 5). The frame
// `org_models` names the organization whose list the hub stored anew for the person and the time of that computation,
// never a model: the slice counts the frames per organization and keeps nothing else. A view that shows the list reads
// it again from the hub when the count of its organization moves (push is a hint, pull is the truth;
// `ui/hooks/useLiveReload.ts` covers a reconnect).
import { isRecord } from '../../registry';
import type { Slice, Store } from '../store';

/** Frames since the sign-in, by organization. */
export type OrgModelsState = Readonly<Record<string, number>>;

declare module '../store' {
  interface StoreState {
    orgModels: OrgModelsState;
  }
}

export const slice: Slice<'orgModels'> = { name: 'orgModels', initial: () => ({}) };

/** The frames this slice applies (`core/net/frames.ts`): `org_models`; one that names no organization changes
 *  nothing. */
export const frames = {
  org_models: (store: Store, data: unknown) => {
    if (!isRecord(data) || typeof data.org_id !== 'string' || data.org_id === '') return;
    const org = data.org_id;
    store.update('orgModels', (state) => ({ ...state, [org]: (state[org] ?? 0) + 1 }));
  },
};
