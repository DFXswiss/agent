// The market price list of the USD equivalent (ADR-477 section 7; `GET /v1/orgs/{org}/market-prices`, admins): every
// price with its source - provider, product, region, the URL of the provider's price list - the day it was read and its
// valid-from, newest first in pages with the hub's total, and per resource the entry in force now (null: none, that
// consumption has no price). The operator changes the list on the hub (`agent-hub consumption price add`); the web only
// shows it. A malformed answer is `unavailable`. Twin of `agent-platform market-prices`.
import { type HubView, readViewed, requestView } from '../lists/view';
import { HubError } from '../net/signedFetch';
import { pageTotal } from '../org/pages';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';

export interface MarketPrice {
  readonly priceId: number;
  readonly resource: string;
  readonly unit: string;
  /** USD per unit, exact (a decimal string). */
  readonly priceUsd: string;
  readonly provider: string;
  readonly product: string;
  readonly region: string;
  readonly url: string;
  readonly readOn: string;
  readonly validFrom: string;
}

export interface MarketPrices {
  readonly prices: readonly MarketPrice[];
  /** Per resource the ID of the price in force now, null without one. */
  readonly inForce: Readonly<Record<string, number | null>>;
  /** `before` of the next older page; null at the end. */
  readonly nextBefore: string | null;
  /** How many prices the whole list has, as the hub counted them. */
  readonly total?: number;
}

const text = (value: unknown): value is string => typeof value === 'string' && value.length > 0;

function price(value: unknown): MarketPrice | null {
  if (!isRecord(value) || !isRecord(value.source)) return null;
  const { source } = value;
  const id = value.price_id;
  if (typeof id !== 'number' || !Number.isSafeInteger(id) || id < 1) return null;
  const fields = [value.resource, value.unit, value.price_usd, value.read_on, value.valid_from];
  const origin = [source.provider, source.product, source.region, source.url];
  if (!fields.every(text) || !origin.every(text) || !(source.url as string).startsWith('https://')) return null;
  return {
    priceId: id,
    resource: value.resource as string,
    unit: value.unit as string,
    priceUsd: value.price_usd as string,
    provider: source.provider as string,
    product: source.product as string,
    region: source.region as string,
    url: source.url as string,
    readOn: value.read_on as string,
    validFrom: value.valid_from as string,
  };
}

/** The answer of `GET /v1/orgs/{org}/market-prices`, or null when it is malformed. */
export function marketPrices(body: unknown): MarketPrices | null {
  if (!isRecord(body) || !Array.isArray(body.prices) || !isRecord(body.in_force)) return null;
  const prices = body.prices.map(price);
  if (prices.includes(null)) return null;
  const inForce: Record<string, number | null> = {};
  for (const [resource, id] of Object.entries(body.in_force)) {
    if (id !== null && (typeof id !== 'number' || !Number.isSafeInteger(id))) return null;
    inForce[resource] = id;
  }
  return {
    prices: prices as MarketPrice[],
    inForce,
    nextBefore: typeof body.next_before === 'string' ? body.next_before : null,
    ...pageTotal(body),
  };
}

/** The page of the list below `before` (null: the newest), at most `limit` prices; with `view` in its order, where the
 *  hub takes one (`core/lists/view.ts`). */
export async function loadMarketPrices(
  context: RequestsContext,
  org: string,
  before: string | null,
  limit: number,
  view?: HubView,
): Promise<MarketPrices & { readonly viewed?: boolean }> {
  const path = `/v1/orgs/${encodeURIComponent(org)}/market-prices`;
  return readViewed(context.client, path, view, before, async (asked) => {
    const found = marketPrices(await requestView(context.client, path, asked, before, limit));
    if (found === null) throw new HubError('unavailable', 200);
    return found;
  });
}
