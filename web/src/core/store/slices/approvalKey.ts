// Slice `approvalKey`: the approval key the person chose in the full list of their keys
// (`ui/screens/pulls/ReleaseKeysScreen.tsx`), so the approval pages, which read the first ten only, offer it before the
// others (`first` of `GET /v1/me/approval-passkeys`, 03-api.md section 4.1b). Only in memory: a reload and a sign-out
// forget it. It is a wish about the order and decides nothing: the hub ignores a key that is no active one of the person.
import type { Slice, Store } from '../store';

/** A chosen key: its b64u credential ID and its number in the full list, which the first ten alone cannot tell. */
export interface ChosenKey {
  readonly credentialId: string;
  readonly n: number;
}

export interface ApprovalKeyState {
  readonly chosen: ChosenKey | null;
}

declare module '../store' {
  interface StoreState {
    approvalKey: ApprovalKeyState;
  }
}

export const slice: Slice<'approvalKey'> = { name: 'approvalKey', initial: () => ({ chosen: null }) };

/** Chooses `key`, or none with null. */
export function chooseApprovalKey(store: Store, key: ChosenKey | null): void {
  store.update('approvalKey', () => ({ chosen: key }));
}
