// The figures the hub makes after the request (SUB-SUMMARY-ORDER, SUB-USAGE-ORDER; the hub's
// `agent_hub.subscriptions.orders`): an answer without figures names an `order`, by which they are asked for again.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';

/** The pauses before the figures are asked for again in ms, the last one for every later time. */
const ORDER_PAUSES: readonly number[] = [100, 150, 250, 400, 500];
/** How often the figures are asked for again: for about a minute. */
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
 *  longer keeps; `unavailable` after `ORDER_ASKS` times or once the read was replaced (`live`). `first`: the `order` of
 *  the first request, for a route that is ordered only when asked to. */
export async function ordered(
  context: RequestsContext,
  target: string,
  live: () => boolean,
  first: string | null = null,
): Promise<unknown> {
  const named = (order: string) => `${target}${target.includes('?') ? '&' : '?'}order=${order}`;
  let body = await context.client.request('GET', first === null ? target : named(first));
  for (let turn = 0; ; turn += 1) {
    const order = orderOf(body);
    if (order === null) return body;
    if (turn === ORDER_ASKS || !live()) return unavailable();
    await pause(ORDER_PAUSES[Math.min(turn, ORDER_PAUSES.length - 1)]!);
    body = await context.client.request('GET', named(order));
  }
}
