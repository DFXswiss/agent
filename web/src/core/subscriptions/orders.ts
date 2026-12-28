// The answers the hub makes after the request (SUB-SUMMARY-ORDER, SUB-HOURS-ORDER, SUB-USAGE-ORDER; ADR-2721 point 10,
// the hub's `agent_hub.subscriptions.orders`): the figures of "My subscriptions", the bars "Token use per hour" and who
// used how much in a chosen span. The first answer names an order and holds no figures; the read asks again with that
// order until they are there, and the page shows its loading state meanwhile. A passing failure on the way (no answer,
// or a status of 500 and above, as while the hub restarts) is asked again a few times over the whole read before the
// read fails with it.
import { HubError, unverified } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';

/** The pauses before the figures are asked for again in ms, the last one for every later time: short while a quick
 *  order is likely, then once a second, so a page with several reads and a second tab stays well below the hub's limit
 *  of requests per session (`agent_hub.http.limits`, 600 a minute) even while every order takes half a minute. */
const ORDER_PAUSES: readonly number[] = [100, 150, 250, 400, 500, 750, 1000];
/** How long the figures are asked for again in ms, from the first request on, however long the answers take; time in
 *  which the page did not run (a pause that ended later than `LATE_MS` after its time) does not count. */
const ORDER_MS = 60_000;
/** How often they are asked for again at most: the pauses of about a minute. */
const ORDER_ASKS = 60;
/** The pauses after a passing failure in ms, one per failure in a row; the read fails with the next one. A read asks a
 *  passing failure again as often as it has pauses over its whole course, not per failures in a row: the hub answers a
 *  request that names an order whose work failed with a new order, so work that fails every time would otherwise
 *  alternate failure and answer until `ORDER_ASKS`. */
const FAILURE_PAUSES: readonly number[] = [250, 750, 1500, 2500];
/** How long the pauses of the failures in a row may take together in ms, one the answer asks for (`Retry-After`)
 *  included: a longer one is not waited for, and the read fails with that failure. */
const FAILURE_MS = 5_000;
/** How much later than asked a pause may end and still count as time the page ran in ms. */
const LATE_MS = 1_000;
const pause = (ms: number): Promise<void> => new Promise((resolve) => setTimeout(resolve, ms));
const unavailable = (): never => {
  throw new HubError('unavailable', 200);
};

/** Whether a failure may pass: no answer (status 0) or a status of 500 and above. A refusal (4xx, `rate_limited`
 *  included, but see `throttled`), a malformed answer and an aborted request are final, and so is an answer whose
 *  signature or time does not verify (`unverified`), looked at before its status: it keeps its status, also a 5xx one,
 *  and a later answer must not hide the failed check. */
const passing = (failure: unknown): failure is HubError =>
  failure instanceof HubError && !unverified(failure) && (failure.status === 0 || failure.status >= 500);

/** Whether a failure is the hub's limit of requests with the time to wait (429 `Retry-After`): it passes on a request
 *  that names an order, which the hub keeps making meanwhile, and is final on the first one, which leaves no order. */
const throttled = (failure: unknown): failure is HubError =>
  failure instanceof HubError && failure.status === 429 && typeof failure.retryAfter === 'number';

/** The order an answer without figures names, null for one with figures. */
function orderOf(body: unknown): string | null {
  if (!isRecord(body) || body.order === undefined) return null;
  if (!isRecord(body.order) || typeof body.order.id !== 'string') return unavailable();
  return body.order.id;
}

/** The answer with the figures of `target`: the hub makes them after the request and names an order until they are
 *  there, by which they are asked for again - with every answer's own one, as the hub starts a new order for one it no
 *  longer keeps; `unavailable` after `ORDER_MS` or `ORDER_ASKS` times, or once the read was replaced (`live`, asked
 *  before and after every pause, so a replaced read sends nothing more). A passing failure (`passing`) of any request
 *  is asked again with the same order after the pauses of `FAILURE_PAUSES`, or the longer one of its `Retry-After`
 *  while it fits in `FAILURE_MS` and in the time left; so is the hub's limit of requests (`throttled`) on a request that
 *  names an order of an answer, after its `Retry-After` while that fits in the time left. A passing failure is asked
 *  again at most `FAILURE_PAUSES.length` times over the whole read; an answer starts anew only the pauses and the time of
 *  `FAILURE_MS` of the failures in a row, and the count of the hub's limit. A failure that lasts, or any other one,
 *  fails the read with itself (`rate_limited` too). A pause that ends late (a tab in the background, a
 *  computer that slept) does not count against `ORDER_MS`. `first`: the `order` of the first request, for a route that
 *  is ordered only when asked to. An older hub names no order: its first answer holds the figures. */
export async function ordered(
  context: RequestsContext,
  target: string,
  live: () => boolean,
  first: string | null = null,
): Promise<unknown> {
  const named = (order: string) => `${target}${target.includes('?') ? '&' : '?'}order=${order}`;
  let end = Date.now() + ORDER_MS;
  /** Pauses `ms`; false, without a pause or after it, once the time is up or the read was replaced. */
  const rest = async (ms: number): Promise<boolean> => {
    if (Date.now() + ms > end || !live()) return false;
    const before = Date.now();
    await pause(ms);
    // the time the page did not run is not the hub's: a late end moves the end of the read by as much
    const late = Date.now() - before - ms;
    if (late > LATE_MS) end += late;
    return Date.now() <= end && live();
  };
  let asked = first === null ? target : named(first);
  let asks = 0;
  let turn = 0;
  let failures = 0;
  let retries = 0;
  let failed = 0;
  let naming = false;
  for (;;) {
    let body: unknown;
    try {
      body = await context.client.request('GET', asked);
    } catch (failure) {
      // a failed check of the answer ends the read with its code, before its status is looked at
      if (unverified(failure)) throw failure;
      const limited = naming && throttled(failure);
      if (!(failure instanceof HubError) || !(limited || passing(failure))) throw failure;
      const spent = failures === FAILURE_PAUSES.length || (!limited && retries === FAILURE_PAUSES.length);
      if (spent || asks === ORDER_ASKS) throw failure;
      const wait = Math.max(FAILURE_PAUSES[failures]!, (failure.retryAfter ?? 0) * 1000);
      // the hub's limit holds only the time left of the read; every other failure also the time of `FAILURE_MS`
      if ((!limited && failed + wait > FAILURE_MS) || !(await rest(wait))) throw failure;
      failures += 1;
      if (!limited) {
        failed += wait;
        retries += 1;
      }
      asks += 1;
      continue;
    }
    failures = 0;
    failed = 0;
    const order = orderOf(body);
    if (order === null) return body;
    const wait = ORDER_PAUSES[Math.min(turn, ORDER_PAUSES.length - 1)]!;
    turn += 1;
    if (asks === ORDER_ASKS || !(await rest(wait))) return unavailable();
    asks += 1;
    asked = named(order);
    naming = true;
  }
}

/** Reads `load` now and every `every` ms, and hands each result to `shown` or `failed`, until the returned function is
 *  called. A read may take longer than `every` while it waits for its order, so the next one can end first: from then on
 *  the older one is replaced (`live` false), asks for nothing more, and neither its figures nor its failure are shown.
 *  A read that is only slower than the next one's start still ends, so the page never waits without an end. */
export function refreshed<T>(
  load: (live: () => boolean) => Promise<T>,
  every: number,
  shown: (found: T) => void,
  failed: (failure: unknown) => void,
): () => void {
  let begun = 0;
  let ended = 0;
  let left = false;
  const read = () => {
    begun += 1;
    const turn = begun;
    const live = () => !left && turn > ended;
    const end = (show: () => void) => {
      if (!live()) return;
      ended = turn;
      show();
    };
    void load(live).then(
      (found) => end(() => shown(found)),
      (failure: unknown) => end(() => failed(failure)),
    );
  };
  read();
  const timer = setInterval(read, every);
  return () => {
    left = true;
    clearInterval(timer);
  };
}
