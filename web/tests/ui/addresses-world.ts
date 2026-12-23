// The sealed addresses of subscriptions in a test world (`subscription.address`, ADR-1892 amendment of 2026-12-23): the
// verified events of an organization's scope as the reader holds them once it opened them. Every address is invented.
import type { Store } from '../../src/core/store';
import type { EventEntry } from '../../src/core/store/slices/events';
import { ADDRESS_KIND } from '../../src/core/subscriptions/addresses';

let seq = 900_000;

/** Puts the addresses `byRef` (record ID → [address, author]) into the org scope `org` of the store, as verified
 *  events of their authors; later calls add newer events. */
export function addresses(store: Store, org: string, byRef: Record<string, readonly [string, string]>): void {
  store.update('events', (state) => {
    const next = new Map(state[org]?.entries ?? new Map<number, EventEntry>());
    for (const [ref, [email, author]] of Object.entries(byRef)) {
      seq += 1;
      next.set(seq, {
        org,
        scopeId: org,
        scopeSeq: seq,
        receivedAt: null,
        event: { header: { id: `addr-${seq}`, kind: ADDRESS_KIND } },
        status: 'verified',
        code: null,
        header: { id: `addr-${seq}`, kind: ADDRESS_KIND, ref, author },
        body: { email },
      });
    }
    return { ...state, [org]: { entries: next } };
  });
}
