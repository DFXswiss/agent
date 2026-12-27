// Slice `approvalKey`: the approval key the person chose in the full list of their keys
// (`ui/screens/pulls/ReleaseKeysScreen.tsx`), so the approval pages, which read the first ten only, offer it before the
// others (`first` of `GET /v1/me/approval-passkeys`, 03-api.md section 4.1b). Only in memory: a reload and a sign-out
// forget it. It is a wish about the order and decides nothing: the hub ignores a key that is no active one of the person.
import type { Slice, Store } from '../store';

export interface ApprovalKeyState {
  /** The b64u credential ID of the chosen key. */
  readonly chosen: string | null;
}

declare module '../store' {
  interface StoreState {
    approvalKey: ApprovalKeyState;
  }
}

export const slice: Slice<'approvalKey'> = { name: 'approvalKey', initial: () => ({ chosen: null }) };

/** Chooses the key of this credential ID, or none with null. */
export function chooseApprovalKey(store: Store, credentialId: string | null): void {
  store.update('approvalKey', () => ({ chosen: credentialId }));
}
