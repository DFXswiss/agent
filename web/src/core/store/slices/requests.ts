// Slice `requests`: the newest response `seq` and the newest place in the queue the live channel announced per device
// request (`device_response {request_id, seq, place?}` frames, 03-api.md section 5). The frame is only a hint: a flow
// that waits for a request pulls `GET /v1/device-requests/{id}` when the number grows (and on its own timer, push may be
// lost); a new place of a login that waits is shown as the hub names it (`requests/watch.ts`).
import { isRecord } from '../../registry';
import type { Slice, Store } from '../store';

export interface RequestsState {
  /** Request ID → newest announced response `seq`. */
  readonly seqs: Readonly<Record<string, number>>;
  /** Request ID → newest announced place of an automatic login in the queue of its device; 0: it waits no more. */
  readonly places: Readonly<Record<string, number>>;
}

declare module '../store' {
  interface StoreState {
    requests: RequestsState;
  }
}

export const slice: Slice<'requests'> = { name: 'requests', initial: () => ({ seqs: {}, places: {} }) };

/** Records an announced response (a lower `seq` than known changes nothing). */
export function noteResponse(store: Store, requestId: string, seq: number): void {
  store.update('requests', (state) =>
    (state.seqs[requestId] ?? 0) >= seq ? state : { ...state, seqs: { ...state.seqs, [requestId]: seq } },
  );
}

/** Records an announced place in the queue. */
export function notePlace(store: Store, requestId: string, place: number): void {
  store.update('requests', (state) =>
    state.places[requestId] === place ? state : { ...state, places: { ...state.places, [requestId]: place } },
  );
}

export const frames = {
  device_response: (store: Store, data: unknown) => {
    if (!isRecord(data) || typeof data.request_id !== 'string') return;
    if (Number.isSafeInteger(data.seq)) noteResponse(store, data.request_id, data.seq as number);
    if (Number.isSafeInteger(data.place)) notePlace(store, data.request_id, data.place as number);
  },
};
