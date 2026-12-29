// The AI value overview of an organization (ADR-1164; 03-api.md section 4.11b; feature `ai_value`): the tokens of a
// period valued twice, as the API value (list prices) and as the subscription value (the subscription cost of the
// period spread over its tokens). Nothing is charged: both are comparison values. Three routes of the hub:
//
// - `GET /v1/orgs/{org}/costs/value` (both views at once; `?limit=` the first rows of each list, `?part=` one page of
//   one full list, the hub's orders `tasks_sort`, `people_sort`, `models_sort`);
// - `GET /v1/orgs/{org}/costs/value/settings` (an organization admin: the stored prices and tiers);
// - `PUT /v1/orgs/{org}/costs/value/settings` (an organization admin: the monthly price per tier and the tier of each
//   subscription).
//
// Every figure, share, order and count is the hub's (contracts/api/org-costs-value.response.json). This module checks
// the answer and names its fields; it adds, divides and orders nothing (CONTRIBUTING.md "The frontend shows what the
// database holds") and keeps no answer. The view switch of the page only chooses which of the hub's figures it shows.
// A malformed answer as a whole is `unavailable`; a malformed row of a list is left out, and an assumption code this
// client has no sentence for is left out too.
import type { Program } from '../credentials/subscriptions';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';
import { pageReader, partParams } from './pages';
import { hubAddress, type SealedAddress } from '../subscriptions/addresses';
import { type CostQuery, queryParams } from './period';

/** The two views of the page, the default first. */
export const VALUE_VIEWS = ['subscription', 'api'] as const;
export type ValueView = (typeof VALUE_VIEWS)[number];

/** The plans a hub from before 2026-12-27 knows: it counts the subscriptions of their provider only and names no
 *  `offered_tiers`. */
const FIRST_TIERS = ['pro', 'max_5x', 'max_20x', 'team_standard', 'team_premium', 'enterprise'] as const;
/** The plans of each agent program's provider in the order of the hub's tier list (ADR-1164 section 3). A further
 *  program does not compile without its plans here. */
const PROGRAM_PLANS = {
  claude: FIRST_TIERS,
  openai: [
    'openai_plus',
    'openai_pro_100',
    'openai_pro_200',
    'openai_pro_500',
    'openai_business_standard',
    'openai_business_premium',
    'openai_enterprise',
    'openai_edu',
  ],
} as const satisfies Readonly<Record<Program, readonly string[]>>;
export type Tier = (typeof PROGRAM_PLANS)[Program][number];
/** The plans per program: the pages group the tiers by it, each program under its provider's name (`providerName`). */
export const PLANS: Readonly<Record<Program, readonly Tier[]>> = PROGRAM_PLANS;
/** The subscription tiers of every provider in the order of the hub's tier list. */
export const TIERS: readonly Tier[] = Object.values(PLANS).flat();

/** The assumption codes of the contract (closed list, sorted as the hub sends them). */
export const ASSUMPTIONS = [
  'active_until_span_end',
  'all_tokens_denominator',
  'api_value_excludes_compute',
  'api_value_provider_cost',
  'month_is_30_days',
  'no_subscriptions',
  'no_tokens',
  'pool_token_files_not_counted',
  'price_before_first_set',
  'removed_subscriptions_not_counted',
  'rounding_per_part',
  'shared_subscription_full_cost',
  'spread_before_recorded_since',
  'subscription_value_spread_by_tokens',
  'subscriptions_without_tier',
  'tier_assigned_by_admin',
  'tiers_without_price',
  'view_only_not_counted',
] as const;
export type Assumption = (typeof ASSUMPTIONS)[number];

/** The codes the hub sends with every answer: they describe the method, not this period (ADR-1164 section 5). */
export const METHOD_ASSUMPTIONS: readonly Assumption[] = [
  'month_is_30_days',
  'api_value_excludes_compute',
  'subscription_value_spread_by_tokens',
  'all_tokens_denominator',
  'tier_assigned_by_admin',
  'active_until_span_end',
  'removed_subscriptions_not_counted',
  'shared_subscription_full_cost',
  'pool_token_files_not_counted',
  'rounding_per_part',
  'view_only_not_counted',
];

/** The hub's reasons why an answer has no factor (`factor_reason`, the contract's order): no subscription counted in the
 *  span, subscriptions counted but none with a tier that had a price in force, a priced subscription whose cost is 0,
 *  or a subscription cost above 0 in a span without tokens. */
export const FACTOR_REASONS = [
  'no_subscriptions',
  'no_priced_subscription',
  'subscription_cost_zero',
  'no_tokens',
] as const;
/** `other`: a code this client has no sentence for (a newer hub); the page says a generic sentence, never a guess. */
export type FactorReason = (typeof FACTOR_REASONS)[number] | 'other';

/** How a subscription is counted: the organization owns it or its use names the organization, it served one of its
 *  sessions, or both. */
export const COUNTED_BY = ['use', 'served', 'both'] as const;
export type CountedBy = (typeof COUNTED_BY)[number];

/** The two values of a part of the period, with its tokens. */
export interface ValueFigures {
  readonly tokens: number;
  readonly apiMicroUsd: number;
  readonly subscriptionMicroUsd: number;
}

export interface ValueTask extends ValueFigures {
  readonly taskId: string;
  readonly number: number;
  readonly wgId: string;
  /** The caller reads the task's workgroup: its title may be opened and the row links to it. */
  readonly readable: boolean;
  readonly responsibleId: string;
}

export interface ValuePerson extends ValueFigures {
  readonly userId: string;
  readonly tasks: number;
  readonly apiShare: number;
  /** The share of the tokens, which is also the share of the subscription value. */
  readonly tokensShare: number;
}

export interface ValueModel extends ValueFigures {
  /** Null: the model is not known (the hub lists it last). */
  readonly modelId: string | null;
  /** The name of that model in the hub's catalog as the answer carries it (`labelledModel` checks it). */
  readonly modelLabel?: unknown;
  readonly apiShare: number;
  readonly tokensShare: number;
}

export interface ValueTier {
  readonly tier: Tier;
  readonly subscriptions: number;
  readonly activeDays: number;
  /** The monthly price in force at the end of the period; null: without a price. */
  readonly monthlyPriceMicroUsd: number | null;
  readonly priceValidFrom: number | null;
  readonly priceChanges: number;
  readonly costMicroUsd: number;
  readonly share: number;
}

export interface ValueSubscription {
  readonly subscriptionId: string;
  /** The provider family (`claude`, `openai`): `providerName` names it; null when the hub names none (an older one). */
  readonly provider: string | null;
  readonly tier: Tier | null;
  readonly createdAt: number;
  readonly activeDays: number;
  readonly costMicroUsd: number;
  readonly countedBy: CountedBy;
  /** The organization when it holds the record itself, the record's owner while an active member of the organization;
   *  null when the owner is neither (for example a pool record of an operator who never was a member, or a record that
   *  served sessions and whose owner left). */
  readonly ownerId: string | null;
  /** The operator's pool reaches the organization through the record under the one rule of the shared subscriptions. */
  readonly pool: boolean;
  /** The record's e-mail address as the hub returned it with the row, sealed for the reader's organization. */
  readonly address: SealedAddress | null;
  /** The plans of the record's provider: the tiers the hub takes for it. */
  readonly offeredTiers: readonly Tier[];
}

export interface ValueAnswer {
  readonly orgId: string;
  readonly period: string;
  /** Unix ms. */
  readonly from: number;
  readonly to: number;
  readonly at: number;
  readonly bucket: 'hour' | 'day';
  readonly timeZone: string;
  /** Unix ms of the first exact hour; earlier hours are an even spread (null: the hub names none). */
  readonly recordedSince: number | null;
  readonly totals: {
    readonly tokens: number;
    readonly spreadTokens: number;
    readonly tasks: number;
    readonly people: number;
  };
  readonly api: {
    readonly valueMicroUsd: number;
    readonly perMillionMicroUsd: number | null;
    readonly spreadMicroUsd: number;
    readonly bases: readonly string[];
  };
  readonly subscription: {
    readonly valueMicroUsd: number;
    readonly perMillionMicroUsd: number | null;
    readonly costMicroUsd: number;
    readonly subscriptions: number;
    readonly pricedSubscriptions: number;
  };
  /** How many times the API value exceeds the subscription value; null when it has no subscription cost or tokens. */
  readonly factor: number | null;
  /** The hub's reason why `factor` is null; null while it is a number. */
  readonly factorReason: FactorReason | null;
  readonly tiers: readonly ValueTier[];
  readonly unassigned: { readonly subscriptions: number; readonly activeDays: number };
  /** The counted subscriptions: an admin's answer only (null for every other member, who gets the tiers only). */
  readonly subscriptions: readonly ValueSubscription[] | null;
  readonly subscriptionsTruncated: boolean;
  readonly series: {
    readonly buckets: readonly number[];
    readonly tokens: readonly number[];
    readonly api: readonly number[];
    readonly subscription: readonly number[];
  };
  readonly tasks: readonly ValueTask[];
  readonly tasksMore: number;
  readonly tasksTruncated: boolean;
  readonly people: readonly ValuePerson[];
  readonly peopleMore: number;
  readonly peopleTruncated: boolean;
  readonly models: readonly ValueModel[];
  readonly modelsCount: number;
  readonly modelsTruncated: boolean;
  /** The caps of the hub's lists. */
  readonly limits: {
    readonly tasks: number;
    readonly people: number;
    readonly models: number;
    readonly subscriptions: number;
  };
  readonly assumptions: readonly Assumption[];
}

// --- checks: each returns the value or throws `unavailable` (a row parser's throw leaves the row out) ---

const bad = (): never => {
  throw new HubError('unavailable', 200);
};

const count = (value: unknown): number =>
  typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : bad();

const days = (value: unknown): number =>
  typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : bad();

const share = (value: unknown): number => (days(value) <= 1 ? (value as number) : bad());

const time = (value: unknown): number => {
  const parsed = typeof value === 'string' ? Date.parse(value) : NaN;
  return Number.isFinite(parsed) ? parsed : bad();
};

const text = (value: unknown): string => (typeof value === 'string' && value !== '' ? value : bad());

const flag = (value: unknown): boolean => (typeof value === 'boolean' ? value : bad());

const record = (value: unknown): Record<string, unknown> => (isRecord(value) ? value : bad());

const oneOf =
  <T extends string>(list: readonly T[]) =>
  (value: unknown): T =>
    (list as readonly unknown[]).includes(value) ? (value as T) : bad();

const tier = oneOf(TIERS);

/** A reason of the hub as this client knows it, `other` for a code it has no sentence for. */
const factorReason = (value: unknown): FactorReason =>
  (FACTOR_REASONS as readonly string[]).includes(text(value)) ? (value as FactorReason) : 'other';

/** `parse` of the value, null for null. */
const orNull = <T>(value: unknown, parse: (value: unknown) => T): T | null => (value === null ? null : parse(value));

/** The well-formed rows of a list (a malformed row is left out; no list: none). */
function rows<T>(value: unknown, parse: (item: unknown) => T): T[] {
  if (!Array.isArray(value)) return [];
  return value.flatMap((item) => {
    try {
      return [parse(item)];
    } catch {
      return [];
    }
  });
}

/** A list the answer must carry (a missing one is `unavailable`), its malformed rows left out. */
const list = <T>(value: unknown, parse: (item: unknown) => T): T[] =>
  Array.isArray(value) ? rows(value, parse) : bad();

function figures(row: Record<string, unknown>): ValueFigures {
  return {
    tokens: count(row.tokens),
    apiMicroUsd: count(row.api_micro_usd),
    subscriptionMicroUsd: count(row.subscription_micro_usd),
  };
}

function taskRow(value: unknown): ValueTask {
  const row = record(value);
  return {
    taskId: text(row.task_id),
    number: count(row.number),
    wgId: text(row.wg_id),
    readable: flag(row.readable),
    responsibleId: text(row.responsible_id),
    ...figures(row),
  };
}

function personRow(value: unknown): ValuePerson {
  const row = record(value);
  return {
    userId: text(row.user_id),
    tasks: count(row.tasks),
    apiShare: share(row.api_share),
    tokensShare: share(row.tokens_share),
    ...figures(row),
  };
}

function modelRow(value: unknown): ValueModel {
  const row = record(value);
  return {
    modelId: orNull(row.model_id, text),
    modelLabel: row.model_label,
    apiShare: share(row.api_share),
    tokensShare: share(row.tokens_share),
    ...figures(row),
  };
}

function tierRow(value: unknown): ValueTier {
  const row = record(value);
  return {
    tier: tier(row.tier),
    subscriptions: count(row.subscriptions),
    activeDays: days(row.active_days),
    monthlyPriceMicroUsd: orNull(row.monthly_price_micro_usd, count),
    priceValidFrom: orNull(row.price_valid_from, time),
    priceChanges: count(row.price_changes),
    costMicroUsd: count(row.cost_micro_usd),
    share: share(row.share),
  };
}

function subscriptionRow(value: unknown): ValueSubscription {
  const row = record(value);
  return {
    subscriptionId: text(row.subscription_id),
    // an older hub names none: never guessed
    provider: typeof row.provider === 'string' ? row.provider : null,
    tier: orNull(row.tier, tier),
    createdAt: time(row.created_at),
    activeDays: days(row.active_days),
    costMicroUsd: count(row.cost_micro_usd),
    countedBy: oneOf(COUNTED_BY)(row.counted_by),
    ownerId: orNull(row.owner_id, text),
    pool: flag(row.pool),
    address: hubAddress(row.address),
    offeredTiers: row.offered_tiers === undefined ? FIRST_TIERS : rows(row.offered_tiers, tier),
  };
}

/** One column of the course: a value per bucket. */
const column = (value: unknown, length: number): number[] =>
  Array.isArray(value) && value.length === length ? value.map(count) : bad();

/** The checked answer (module comment). */
export function parseValue(body: unknown): ValueAnswer {
  const raw = record(body);
  const totals = record(raw.totals);
  const api = record(raw.api);
  const subscription = record(raw.subscription);
  const unassigned = record(raw.unassigned);
  const series = record(raw.series);
  const limits = record(raw.limits);
  const buckets = list(series.buckets, time);
  return {
    orgId: text(raw.org_id),
    period: text(raw.period),
    from: time(raw.from),
    to: time(raw.to),
    at: time(raw.at),
    bucket: oneOf(['hour', 'day'] as const)(raw.bucket),
    timeZone: text(raw.time_zone),
    recordedSince: orNull(raw.recorded_since, time),
    totals: {
      tokens: count(totals.tokens),
      spreadTokens: count(totals.spread_tokens),
      tasks: count(totals.tasks),
      people: count(totals.people),
    },
    api: {
      valueMicroUsd: count(api.value_micro_usd),
      perMillionMicroUsd: orNull(api.per_million_micro_usd, count),
      spreadMicroUsd: count(api.spread_micro_usd),
      bases: rows(api.bases, text),
    },
    subscription: {
      valueMicroUsd: count(subscription.value_micro_usd),
      perMillionMicroUsd: orNull(subscription.per_million_micro_usd, count),
      costMicroUsd: count(subscription.cost_micro_usd),
      subscriptions: count(subscription.subscriptions),
      pricedSubscriptions: count(subscription.priced_subscriptions),
    },
    factor: orNull(raw.factor, days),
    // a required field: a missing one is no text and makes the answer malformed
    factorReason: orNull(raw.factor_reason, factorReason),
    tiers: list(raw.tiers, tierRow),
    unassigned: { subscriptions: count(unassigned.subscriptions), activeDays: days(unassigned.active_days) },
    // absent for a member who is no admin: none, not an empty list
    subscriptions: raw.subscriptions === undefined ? null : list(raw.subscriptions, subscriptionRow),
    subscriptionsTruncated: raw.subscriptions_truncated === true,
    series: {
      buckets,
      tokens: column(series.tokens, buckets.length),
      api: column(series.api, buckets.length),
      subscription: column(series.subscription, buckets.length),
    },
    tasks: list(raw.tasks, taskRow),
    tasksMore: count(raw.tasks_more),
    tasksTruncated: raw.tasks_truncated === true,
    people: list(raw.people, personRow),
    peopleMore: count(raw.people_more),
    peopleTruncated: raw.people_truncated === true,
    models: list(raw.models, modelRow),
    modelsCount: count(raw.models_count),
    modelsTruncated: raw.models_truncated === true,
    limits: {
      tasks: count(limits.tasks),
      people: count(limits.people),
      models: count(limits.models),
      subscriptions: count(limits.subscriptions),
    },
    assumptions: rows(raw.assumptions, oneOf(ASSUMPTIONS)),
  };
}

// --- the requests ---

/** The full lists with an order of the hub; the counted subscriptions have one order only. */
export type ValuePart = 'tasks' | 'people' | 'models';

/** The hub's orders a full list offers in `view` (its default first): the view's value, in the API view also the
 *  tokens (in the subscription view the tokens give the same order, ADR-1164 section 5), then `extra`. */
function sortsOf(view: ValueView, extra: readonly string[]): readonly string[] {
  const own = [`${view}_desc`, `${view}_asc`];
  return view === 'api' ? [...own, 'tokens_desc', 'tokens_asc', ...extra] : [...own, ...extra];
}

/** The orders of the full list `part` in `view`, the default first. */
export function valueSorts(view: ValueView, part: ValuePart): readonly string[] {
  const extra = { tasks: ['number_desc', 'number_asc'], people: ['tasks_desc', 'tasks_asc'], models: [] };
  return sortsOf(view, extra[part]);
}

/** The hub's default order, never sent. */
const HUB_DEFAULT = 'api_desc';

const valuePath = (org: string) => `/v1/orgs/${encodeURIComponent(org)}/costs/value`;

/** The request target of the answer for `query` in `view`: its figures and the first `limit` rows of each list in the
 *  view's order. The hub orders, the client never. */
export function valueTarget(org: string, query: CostQuery, view: ValueView, limit: number): string {
  const params = queryParams(query);
  const order = `${view}_desc`;
  if (order !== HUB_DEFAULT) for (const name of ['tasks', 'people', 'models']) params.set(`${name}_sort`, order);
  params.set('limit', String(limit));
  return `${valuePath(org)}?${params.toString()}`;
}

/** The request target of one page of the full list `part` for `query` in the hub's order `sort`, from the cursor
 *  `before` on (null: the first page). */
export function valuePartTarget(
  org: string,
  query: CostQuery,
  part: ValuePart,
  sort: string,
  before: string | null = null,
): string {
  const params = partParams(query, part, `${part}_sort`, sort === HUB_DEFAULT ? null : sort, before);
  return `${valuePath(org)}?${params.toString()}`;
}

/** The request target of one page of the counted subscriptions (an organization admin; another member is refused),
 *  most cost first. */
export const subscriptionsTarget = (org: string, query: CostQuery, before: string | null = null): string =>
  `${valuePath(org)}?${partParams(query, 'subscriptions', '', null, before).toString()}`;

type Reader = Pick<RequestsContext, 'client'>;

/** The answer at a target of `valueTarget`. */
export async function readValue(context: Reader, target: string): Promise<ValueAnswer> {
  return parseValue(await context.client.request('GET', target));
}

/** One page of a full list at a target of `valuePartTarget` or `subscriptionsTarget`; a malformed row is left out. */
export const readValueTasks = pageReader('tasks', (found) => rows(found, taskRow));
export const readValuePeople = pageReader('people', (found) => rows(found, personRow));
export const readValueModels = pageReader('models', (found) => rows(found, modelRow));
export const readValueSubscriptions = pageReader('subscriptions', (found) => rows(found, subscriptionRow));

/** A change of the settings: monthly prices per tier (micro-USD, null: no price) and tiers per subscription. */
export interface ValueSettings {
  readonly prices?: readonly { readonly tier: Tier; readonly monthlyPriceMicroUsd: number | null }[];
  readonly assignments?: readonly { readonly subscriptionId: string; readonly tier: Tier | null }[];
}

/** How many rows the hub added (an entry equal to the newest stored value adds none). */
export interface Written {
  readonly prices: number;
  readonly assignments: number;
}

/** `PUT /v1/orgs/{org}/costs/value/settings` (an organization admin); the answer names the rows written. The page
 *  reads the overview again afterwards: the figures are the hub's, never computed from the change. */
export async function saveValueSettings(context: Reader, org: string, change: ValueSettings): Promise<Written> {
  const body = {
    ...(change.prices !== undefined && {
      prices: change.prices.map((item) => ({ tier: item.tier, monthly_price_micro_usd: item.monthlyPriceMicroUsd })),
    }),
    ...(change.assignments !== undefined && {
      assignments: change.assignments.map((item) => ({ subscription_id: item.subscriptionId, tier: item.tier })),
    }),
  };
  const answer = record(await context.client.request('PUT', `${valuePath(org)}/settings`, { body }));
  const written = record(answer.written);
  return { prices: count(written.prices), assignments: count(written.assignments) };
}

/** The stored settings (`GET /v1/orgs/{org}/costs/value/settings`, an organization admin only): the newest price of
 *  every tier that has a price row, and the newest tier of every subscription that has an assignment row. */
export interface StoredSettings {
  /** The newest monthly price per tier (null: "no price" was stored); a tier without a row is absent. */
  readonly prices: Readonly<Partial<Record<Tier, number | null>>>;
  /** The newest tier per subscription ID (null: "no tier" was stored); a subscription without a row is absent. */
  readonly tiers: Readonly<Record<string, Tier | null>>;
  /** The e-mail address of each of these subscriptions as the hub returned it with its row, as
   *  `ValueSubscription.address`. */
  readonly addresses: Readonly<Record<string, SealedAddress | null>>;
}

/** The checked answer of the stored settings; a malformed row is left out. */
export function parseStoredSettings(body: unknown): StoredSettings {
  const raw = record(body);
  const prices = list(raw.prices, (item) => {
    const row = record(item);
    return [tier(row.tier), orNull(row.monthly_price_micro_usd, count)] as const;
  });
  const assigned = list(raw.assignments, (item) => {
    const row = record(item);
    return { id: text(row.subscription_id), tier: orNull(row.tier, tier), address: hubAddress(row.address) };
  });
  return {
    prices: Object.fromEntries(prices),
    tiers: Object.fromEntries(assigned.map((row) => [row.id, row.tier])),
    addresses: Object.fromEntries(assigned.map((row) => [row.id, row.address])),
  };
}

/** `GET /v1/orgs/{org}/costs/value/settings` (an organization admin; a member is refused and never asks). */
export async function readStoredSettings(context: Reader, org: string): Promise<StoredSettings> {
  return parseStoredSettings(await context.client.request('GET', `${valuePath(org)}/settings`));
}

const PRICE_RE = /^(\d{1,9})(?:[.,](\d{1,6}))?$/;

/**
 * A monthly price typed in US dollars as the hub's micro-USD ("200", "19.99", "19,99"): null for an empty field (no
 * price), undefined for a text that is no price. The digits are moved, not multiplied, so no rounding enters.
 */
export function priceOf(input: string): number | null | undefined {
  const trimmed = input.trim();
  if (trimmed === '') return null;
  const match = PRICE_RE.exec(trimmed);
  if (match === null) return undefined;
  return Number(`${match[1]}${(match[2] ?? '').padEnd(6, '0')}`);
}

/** A price of the hub as the value of a field in US dollars ("200", "19.99"; '' without a price). */
export function priceText(micro: number | null): string {
  if (micro === null) return '';
  const whole = Math.floor(micro / 1_000_000);
  const fraction = String(micro % 1_000_000)
    .padStart(6, '0')
    .replace(/0+$/, '');
  return fraction === '' ? String(whole) : `${whole}.${fraction}`;
}
