// Waiting for the responses of a device request (03-api.md sections 4.10 and 5): the `device_response` frame is a hint
// (`requests` slice), pull is the truth. `watchRequest` reads the request once at start, again whenever the announced
// `seq` grows or the announced place in the queue changes, and on a fallback timer (frames can be lost), one read at a time, and stops by itself when the request
// is over: a final verified response, or a hub state that ends it (`answered`, `failed`, `expired`). A failed read is
// reported and tried again on the next tick. The fallback reads of all open watches of a store together stay within
// `FALLBACK_READS_PER_MINUTE` (2026-12-04: "add several" follows up to 200 logins at once): with many open watches each
// one reads only on every `tickEvery`-th tick; a read for a growing `seq` is never held back.
import { subscribe } from '../store/store';
import { type PreparedRequest, readRequest, requestErrorCode, type RequestsContext, type RequestView } from './client';

/** Fallback pull interval while a request is open. */
export const POLL_MS = 3000;
export const ENDED_STATES: ReadonlySet<string> = new Set(['answered', 'failed', 'expired']);
/** The fallback reads of all open watches of one store per minute at most: a quarter of what the hub allows a browser
 *  session (600 a minute, `agent_hub.http.limits`); with the paced starts of a batch (another quarter,
 *  `credentials/subscriptions.ts` `START_REQUESTS_PER_MINUTE`) 200 logins started and followed leave half of it. */
export const FALLBACK_READS_PER_MINUTE = 150;

/** The open watches per store. */
const openWatches = new WeakMap<object, number>();

/** Changes the open watches of `store` by `delta`; the number now. */
function countWatches(store: object, delta: number): number {
  const open = (openWatches.get(store) ?? 0) + delta;
  openWatches.set(store, open);
  return open;
}

/** Every how many ticks of `pollMs` a watch reads while `open` watches of its store are open (module comment). */
export const tickEvery = (open: number, pollMs: number): number =>
  Math.max(1, Math.ceil((open * 60_000) / (pollMs * FALLBACK_READS_PER_MINUTE)));

export interface WatchOptions {
  readonly onView: (view: RequestView) => void;
  readonly onError?: (code: string) => void;
  readonly pollMs?: number;
  readonly timer?: {
    readonly start: (tick: () => void, ms: number) => unknown;
    readonly stop: (handle: unknown) => void;
  };
}

/** Whether the flow of this view is over (module comment). */
export function ended(view: RequestView): boolean {
  return ENDED_STATES.has(view.state) || view.responses.some((item) => item.status === 'verified' && item.final);
}

/** Starts watching; the returned function stops it (also after the flow ended). */
export function watchRequest(context: RequestsContext, prepared: PreparedRequest, options: WatchOptions): () => void {
  const timer = options.timer ?? {
    start: (tick: () => void, ms: number) => setInterval(tick, ms),
    stop: (handle: unknown) => clearInterval(handle as ReturnType<typeof setInterval>),
  };
  const generation = context.store.generation;
  let stopped = false;
  let running = false;
  let again = false;
  const read = async (): Promise<void> => {
    if (stopped) return;
    if (running) {
      again = true;
      return;
    }
    running = true;
    try {
      const view = await readRequest(context, prepared);
      if (stopped || context.store.generation !== generation) return;
      options.onView(view);
      if (ended(view)) stop();
    } catch (error) {
      if (!stopped) options.onError?.(requestErrorCode(error));
    } finally {
      running = false;
      if (again && !stopped) {
        again = false;
        void read();
      }
    }
  };
  const pollMs = options.pollMs ?? POLL_MS;
  const store = context.store;
  countWatches(store, 1);
  let ticks = 0;
  const tick = () => {
    ticks += 1;
    if (ticks < tickEvery(countWatches(store, 0), pollMs)) return;
    ticks = 0;
    void read();
  };
  const handle = timer.start(tick, pollMs);
  const unsubscribe = subscribe(
    context.store,
    ({ requests }) => `${requests.seqs[prepared.id] ?? 0}/${requests.places[prepared.id] ?? 0}`,
    () => void read(),
  );
  function stop(): void {
    if (stopped) return;
    stopped = true;
    countWatches(store, -1);
    timer.stop(handle);
    unsubscribe();
  }
  void read();
  return stop;
}
