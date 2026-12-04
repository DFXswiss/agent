// Joining an organization from an invitation shows a confirmation in the shell (KOR-36).
// It stays in the desktop sidebar footer or smaller-screen header until the user dismisses it or switches organizations.
// The name comes from the invitation package ('' if none).
import type { Slice, Store } from '../store';

export interface JoinedNotice {
  readonly org: string;
  readonly orgName: string;
}

export interface JoinedState {
  readonly notice: JoinedNotice | null;
}

declare module '../store' {
  interface StoreState {
    joined: JoinedState;
  }
}

export const slice: Slice<'joined'> = { name: 'joined', initial: () => ({ notice: null }) };

export function noteJoined(store: Store, notice: JoinedNotice): void {
  store.update('joined', () => ({ notice }));
}

export function dismissJoined(store: Store): void {
  store.update('joined', (state) => (state.notice === null ? state : { notice: null }));
}
