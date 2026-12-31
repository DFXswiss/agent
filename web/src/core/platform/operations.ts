// The items of the operations page (06-web.md section 7.7, ADR-4753): `GET /v1/platform/operations`, for platform
// admins only. State, colour, order and the numbers per colour are the hub's; the browser counts and judges nothing
// (E-101). A colour holds until the item's `stale_at`: from then on the item is grey here as in the hub's answer
// (`colourAt`), so a page that stays open never shows old data green. The times of an answer are counted from the
// moment it was asked for, by the hub's own clock at the answer (`as_of`): a colour never holds too long, whatever this
// browser's clock says.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';

export const COLOURS = ['red', 'yellow', 'green', 'grey'] as const;
export type Colour = (typeof COLOURS)[number];
/** The orders the hub gives the items in: the worst first, or by kind. */
export type OperationsOrder = 'state' | 'kind';
/** The most items the hub answers. */
export const OPERATIONS_MAX = 500;
/** The kinds and the states the page has words for; any other - of a newer hub or a further writer - reads as "other". */
const KINDS: readonly string[] = [
  'device',
  'hub',
  'database',
  'volume',
  'backup',
  'subscriptions',
  'log_access',
];
const STATES: readonly string[] = [
  'ok',
  'online',
  'offline',
  'paused',
  'restricted',
  'warning',
  'critical',
  'degraded',
  'stale',
  'failed',
  'waiting',
  'unknown',
  'not_measured',
];

/** The code itself where the catalog has a word for it, else `other`. */
export const kindWord = (kind: string): string => (KINDS.includes(kind) ? kind : 'other');
export const stateWord = (state: string): string => (STATES.includes(state) ? state : 'other');

export interface OperationsItem {
  readonly key: string;
  readonly kind: string;
  readonly ref: string | null;
  readonly name: string | null;
  readonly state: string;
  readonly colour: Colour;
  readonly value: Readonly<Record<string, unknown>>;
  /** Unix ms on this browser's clock; null while it never was measured. */
  readonly measuredAt: number | null;
  /** Until when the colour holds, the same way. */
  readonly staleAt: number | null;
}

/** The number of items per colour as the hub keeps it. */
export interface OperationsSummary extends Readonly<Record<Colour, number>> {
  readonly total: number;
  readonly staleAt: number;
}

export interface Operations {
  readonly summary: OperationsSummary | null;
  readonly items: readonly OperationsItem[];
  /** The hub has more items than it answered. */
  readonly truncated: boolean;
}

const malformed = (): never => {
  throw new HubError('unavailable', 200);
};

const isCount = (value: unknown): value is number =>
  typeof value === 'number' && Number.isSafeInteger(value) && value >= 0;
const isText = (value: unknown): value is string => typeof value === 'string' && value !== '';
const isName = (value: unknown): value is string | null => value === null || isText(value);

function timeOf(value: unknown): number {
  const at = typeof value === 'string' ? Date.parse(value) : NaN;
  return Number.isFinite(at) ? at : malformed();
}

function itemOf(value: unknown, offset: number): OperationsItem {
  if (
    !isRecord(value) ||
    !isText(value.key) ||
    !isText(value.kind) ||
    !isName(value.ref) ||
    !isName(value.name) ||
    !isText(value.state) ||
    !(COLOURS as readonly unknown[]).includes(value.colour) ||
    !isRecord(value.value)
  )
    return malformed();
  const { key, kind, ref, name, state } = value;
  const at = (time: unknown) => (time === null ? null : timeOf(time) + offset);
  const [measuredAt, staleAt] = [at(value.measured_at), at(value.stale_at)];
  // a colour without an end would hold for good
  const colour = staleAt === null ? 'grey' : (value.colour as Colour);
  return { key, kind, ref, name, state, colour, value: value.value, measuredAt, staleAt };
}

function summaryOf(value: unknown, offset: number): OperationsSummary | null {
  if (value === null) return null;
  if (!isRecord(value)) return malformed();
  const { total, red, yellow, green, grey } = value;
  if (!isCount(total) || !isCount(red) || !isCount(yellow) || !isCount(green) || !isCount(grey)) return malformed();
  return { total, red, yellow, green, grey, staleAt: timeOf(value.stale_at) + offset };
}

/** The hub's answer to a request of `askedAt` (Unix ms); a malformed one is `unavailable`. */
export function parseOperations(body: unknown, askedAt: number): Operations {
  if (!isRecord(body) || !Array.isArray(body.items) || typeof body.truncated !== 'boolean') return malformed();
  const offset = askedAt - timeOf(body.as_of);
  return {
    summary: summaryOf(body.summary, offset),
    items: body.items.map((item: unknown) => itemOf(item, offset)),
    truncated: body.truncated,
  };
}

/** The first `limit` items in the order `order` of the hub. */
export async function loadOperations(
  context: Pick<RequestsContext, 'client'>,
  order: OperationsOrder,
  limit: number,
): Promise<Operations> {
  const askedAt = Date.now();
  return parseOperations(
    await context.client.request('GET', `/v1/platform/operations?order=${order}&limit=${limit}`),
    askedAt,
  );
}

/** Whether what was measured no longer holds at `now`. */
export const isOld = ({ staleAt }: { readonly staleAt: number | null }, now: number): boolean =>
  staleAt !== null && staleAt <= now;

/** The colour of an item at `now`: grey once its end has passed. */
export const colourAt = (item: OperationsItem, now: number): Colour => (isOld(item, now) ? 'grey' : item.colour);

/** When the first of what an answer shows in a colour, or its numbers, ends after `now`; null when nothing does. */
export function nextEnd({ summary, items }: Operations, now: number): number | null {
  const ends = [
    ...(summary === null ? [] : [summary.staleAt]),
    ...items.flatMap(({ colour, staleAt }) => (colour === 'grey' || staleAt === null ? [] : [staleAt])),
  ].filter((end) => end > now);
  return ends.length === 0 ? null : Math.min(...ends);
}
