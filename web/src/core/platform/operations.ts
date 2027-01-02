// The items of the operations page (06-web.md section 7.8, ADR-4753): `GET /v1/platform/operations`, for platform
// admins only. State, colour, order and the numbers per colour are the hub's; the browser counts and judges nothing
// (E-101). A colour holds until the item's `stale_at`: from then on the item is grey here as in the hub's answer
// (`colourAt`), so a page that stays open never shows old data green. The end of a colour is counted from the moment the
// answer was asked for, by the hub's own clock at the answer (`as_of`): a colour never holds too long, whatever this
// browser's clock says. The time of a measurement is shown, so it stays exactly the hub's, and its age counts on the hub's
// clock as well (`clockAhead`).
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';
import { type Alert, isLabels } from './alerts';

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
  'hub_env',
  'live_tests',
  'alert',
  'alerts',
];
/** The firing alerts and the evaluation of the alert rules (ADR-4754), which have a page of their own. */
const ALERT_KINDS: readonly string[] = ['alert', 'alerts'];
/** The registered operations sources (ADR-4755): one line here, every result on their own page. */
const SOURCE_KINDS: readonly string[] = ['hub_env', 'live_tests'];
/** The results of a hub environment, one of which decides its line. */
const RESULTS: readonly string[] = ['hub', 'postgres', 'tunnel', 'backup', 'host', 'log_access'];
/** The state of a source whose result has ended; it says itself that it is old. */
const OUTDATED = 'outdated';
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
  'not_reported',
  OUTDATED,
  'unreachable',
  'failing',
  'high',
  'full',
  'passed',
  'not_checked',
  'firing',
  'not_judged',
];

/** The code itself where the catalog has a word for it, else `other`. */
export const kindWord = (kind: string): string => (KINDS.includes(kind) ? kind : 'other');
export const stateWord = (state: string): string => (STATES.includes(state) ? state : 'other');
export const isSource = ({ kind }: { readonly kind: string }): boolean => SOURCE_KINDS.includes(kind);
/** The result that decides the line of a source, null where the hub names none the catalog has a word for. */
export const decidingResult = ({ value }: { readonly value: Readonly<Record<string, unknown>> }): string | null =>
  typeof value.result === 'string' && RESULTS.includes(value.result) ? value.result : null;

export interface OperationsItem {
  readonly key: string;
  readonly kind: string;
  readonly ref: string | null;
  readonly name: string | null;
  readonly state: string;
  readonly colour: Colour;
  readonly value: Readonly<Record<string, unknown>>;
  /** When it was measured, as the hub dated it (Unix ms), like every other time a page shows; null while it never was. */
  readonly measuredAt: number | null;
  /** Until when the colour holds, on this browser's clock (Unix ms). */
  readonly staleAt: number | null;
  /** How far the hub's clock was ahead of this browser's when the hub answered (ms): an age counts on the hub's. */
  readonly clockAhead: number;
}

export const isAlerting = ({ kind }: { readonly kind: string }): boolean => ALERT_KINDS.includes(kind);

/** What the line of a firing alert says beside its state. */
export interface FiringAlert extends Pick<Alert, 'rule' | 'title' | 'labels' | 'deviceName'> {
  /** Since when it fires, as the hub dated it; null where that is no time. */
  readonly since: number | null;
  /** More of the same rule fire than the hub lists one by one. */
  readonly more: boolean;
}

/** The alert an item is, null for every other item. */
export function firingAlert({ kind, ref, name, value }: OperationsItem): FiringAlert | null {
  if (kind !== 'alert' || ref === null) return null;
  const since = typeof value.since === 'string' ? Date.parse(value.since) : NaN;
  return {
    rule: ref,
    title: name ?? ref,
    labels: isLabels(value.labels) ? value.labels : {},
    deviceName: typeof value.device_name === 'string' ? value.device_name : null,
    since: Number.isFinite(since) ? since : null,
    more: value.more === true,
  };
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
  const measuredAt = value.measured_at === null ? null : timeOf(value.measured_at);
  const staleAt = value.stale_at === null ? null : timeOf(value.stale_at) + offset;
  // a colour without an end would hold for good
  const colour = staleAt === null ? 'grey' : (value.colour as Colour);
  return { key, kind, ref, name, state, colour, value: value.value, measuredAt, staleAt, clockAhead: -offset };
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
  const summary = summaryOf(body.summary, offset);
  const items = body.items.map((item: unknown) => itemOf(item, offset));
  // the numbers hold no longer than an item they count in a colour; those of an older hub can outlive one
  const ends = items.flatMap(({ colour, staleAt }) => (colour === 'grey' || staleAt === null ? [] : [staleAt]));
  return {
    summary: summary && { ...summary, staleAt: Math.min(summary.staleAt, ...ends) },
    items,
    truncated: body.truncated,
  };
}

/** A search of the items: the text, and the codes whose words on the page hold it, for the hub knows no words. */
export interface OperationsSearch {
  readonly text: string;
  /** The text as `numberedText` has it, where that is another one: a hit of either counts. */
  readonly numbered?: string;
  readonly kinds: readonly string[];
  readonly states: readonly string[];
  readonly rules: readonly string[];
}

/** `text` as the hub finds a numbered name: one that ends with what the page shows of the number (`mark` and the number,
 *  "device-a · no. 1,234") becomes the name and its bare number ("device-a 1234"); every other text stays. The page calls
 *  a device without a name `unnamed`, which the hub does not know, so of such a one the number alone is left. */
export function numberedText(text: string, mark: string, unnamed: string): string {
  const at = text.toLowerCase().lastIndexOf(mark.trim().toLowerCase());
  if (at < 0) return text;
  const number = text.slice(at + mark.trim().length);
  if (!/^[\d\s.,'’]*\d\s*$/.test(number)) return text;
  const shown = text.slice(0, at).trim();
  const name = shown.toLowerCase() === unnamed.toLowerCase() ? '' : shown;
  return `${name} ${number.replace(/\D/g, '')}`.trim();
}

/** The search for `text`: `says` tells whether the page's word of a text key holds it, `rules` are the alert rules the
 *  page has names for. `quiet` is the hub's search word for the evaluation of the rules while nothing fires, which has a
 *  word of its own on the page. */
export function operationsSearch(
  text: string,
  rules: readonly string[],
  says: (key: string) => boolean,
): OperationsSearch {
  return {
    text,
    kinds: KINDS.filter((kind) => says(`platform-operations.kind.${kind}`)),
    states: [...STATES, 'quiet'].filter((state) => says(`platform-operations.state.${state}`)),
    rules: rules.filter((rule) => says(`platform-alerts.rule.${rule}`)),
  };
}

/** The first `limit` items in the order `order` of the hub, with a search of those that fit it. The hub searches all its
 *  items; the text goes in the body of a request of its own, never in an address (`core/lists/view.ts`). */
export async function loadOperations(
  context: Pick<RequestsContext, 'client'>,
  order: OperationsOrder,
  limit: number,
  search: OperationsSearch | null = null,
): Promise<Operations> {
  const askedAt = Date.now();
  if (search === null) {
    const target = `/v1/platform/operations?order=${order}&limit=${limit}`;
    return parseOperations(await context.client.request('GET', target), askedAt);
  }
  const { text, ...codes } = search;
  const body = { q: text, order, limit, ...codes };
  return parseOperations(await context.client.request('POST', '/v1/platform/operations/search', { body }), askedAt);
}

/** Whether what was measured no longer holds at `now`. */
export const isOld = ({ staleAt }: { readonly staleAt: number | null }, now: number): boolean =>
  staleAt !== null && staleAt <= now;

/** Whether the state of an item is only its last known one at `now`; "out of date" is no state that was once known. */
export const isLastKnown = (item: OperationsItem, now: number): boolean => isOld(item, now) && item.state !== OUTDATED;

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
