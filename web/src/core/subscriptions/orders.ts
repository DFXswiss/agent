// The answers the hub makes after the request (SUB-SUMMARY-ORDER, SUB-HOURS-ORDER, SUB-USAGE-ORDER; ADR-2721 point 10,
// the hub's `agent_hub.subscriptions.orders`): the figures of "My subscriptions", the bars "Token use per hour" and who
// used how much in a chosen span. The first answer names an order and holds no figures; the read asks again with that
// order until they are there, and the page shows its loading state meanwhile.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';

/** The pauses before the figures are asked for again in ms, the last one for every later time. */
const ORDER_PAUSES: readonly number[] = [100, 150, 250, 400, 500];
/** How long the figures are asked for again in ms, from the first request on, however long the answers take. */
const ORDER_MS = 60_000;
/** How often they are asked for again at most: the pauses of about a minute. */
const ORDER_ASKS = 120;
const pause = (ms: number): Promise<void> => new Promise((resolve) => setTimeout(resolve, ms));
const unavailable = (): never => {
  throw new HubError('unavailable', 200);
};

/** The order an answer without figures names, null for one with figures. */
function orderOf(body: unknown): string | null {
  if (!isRecord(body) || body.order === undefined) return null;
  if (!isRecord(body.order) || typeof body.order.id !== 'string') return unavailable();
  return body.order.id;
}

/** The answer with the figures of `target`: the hub makes them after the request and names an order until they are
 *  there, by which they are asked for again - with every answer's own one, as the hub starts a new order for one it no
 *  longer keeps; `unavailable` after `ORDER_MS` or `ORDER_ASKS` times, or once the read was replaced (`live`, asked
 *  before and after every pause, so a replaced read sends nothing more). `first`: the `order` of the first request, for
 *  a route that is ordered only when asked to. An older hub names no order: its first answer holds the figures. */
export async function ordered(
  context: RequestsContext,
  target: string,
  live: () => boolean,
  first: string | null = null,
): Promise<unknown> {
  const named = (order: string) => `${target}${target.includes('?') ? '&' : '?'}order=${order}`;
  const end = Date.now() + ORDER_MS;
  let body = await context.client.request('GET', first === null ? target : named(first));
  for (let turn = 0; ; turn += 1) {
    const order = orderOf(body);
    if (order === null) return body;
    const wait = ORDER_PAUSES[Math.min(turn, ORDER_PAUSES.length - 1)]!;
    if (turn === ORDER_ASKS || Date.now() + wait > end || !live()) return unavailable();
    await pause(wait);
    // a pause may end late, as in a tab in the background
    if (Date.now() > end || !live()) return unavailable();
    body = await context.client.request('GET', named(order));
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
