// The cost monitoring of an organization (ADR-1010; 03-api.md section 4.11b; feature `cost_monitoring`): who causes
// which costs, and of what kind. Two answers of the hub:
//
// - `GET /v1/orgs/{org}/costs` (the overview; `?limit=` the first rows of each list, beside them the numbers of the
//   whole lists);
// - `GET /v1/orgs/{org}/costs/people/{user}` (one person's figures, with `?limit=` the first tasks and models).
//
// A full list - every person, task or model, of the organization or of one person - is read page by page from the same
// routes (`?part=`, `pages.ts`).
//
// Every figure, share, order, count and bucket is the hub's: it sums them in SQL from one snapshot. This module only
// checks the answer and names its fields; it adds, divides and orders nothing (CONTRIBUTING.md "The frontend shows
// what the database holds", E-58) and keeps no answer between two loads. The real costs (the charges booked to the
// organization's credit) and the computed costs (the equivalent at market prices) are two figures that are never
// added together (ADR-1010 section 1).
//
// A malformed answer as a whole (no totals, no period) is `unavailable`; a malformed row of a list (a person, a task, a
// model, a type, a price) is left out, so nothing is shown that the hub did not send as it is specified.
import { PRICED_RESOURCES } from '../consumption/consumption';
import { marketPrices, type MarketPrice } from '../consumption/prices';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';
import { pageReader, partParams } from './pages';
import { type CostQuery, queryParams } from './period';

/** The computed cost types (the equivalent at market prices), in the order of the page and its charts: the tokens and
 *  the resources a market price is set for (the task's tab "Consumption"). */
export const COMPUTED_TYPES = ['tokens', ...PRICED_RESOURCES] as const;
export type ComputedType = (typeof COMPUTED_TYPES)[number];
/** The real cost types (the charges). */
export const REAL_TYPES = ['tokens', 'runtime'] as const;
export type RealType = (typeof REAL_TYPES)[number];

export type ComputedSplit = Readonly<Record<ComputedType, number>>;
export type RealSplit = Readonly<Record<RealType, number>>;

export interface CostTotals {
  readonly realMicroUsd: number;
  readonly computedMicroUsd: number;
  readonly real: RealSplit;
  readonly computed: ComputedSplit;
  /** The part of `computedMicroUsd` from the hours the migration spread evenly (ADR-1010 section 4). */
  readonly spreadMicroUsd: number;
  readonly heldMs: number;
  readonly tokens: number;
  /** The computed types with a quantity for which no market price was in force. */
  readonly unpriced: readonly string[];
  /** How many tasks (of the organization, or of the one person) have any cost in the span. */
  readonly tasks: number;
  /** How many people have any cost in the span (the overview only; null for one person). */
  readonly people: number | null;
  /** The charges without a task (the overview only; null for one person). */
  readonly withoutTask: { readonly realMicroUsd: number; readonly charges: number } | null;
}

export interface TypeRow {
  readonly type: string;
  readonly amountMicroUsd: number;
  /** 0..1, the hub's share of the kind's total. */
  readonly share: number;
  readonly quantity: number;
  readonly unit: string;
  /** The quantity without a price (computed types only; 0 for the real ones). */
  readonly unpricedQuantity: number;
}

export interface ModelRow {
  /** Null: the model is not known (the hub lists it last). */
  readonly modelId: string | null;
  /** The name of that model in the hub's catalog as the answer carries it (`labelledModel` checks it). */
  readonly modelLabel?: unknown;
  readonly tokens: number;
  readonly computedMicroUsd: number;
  readonly share: number;
  readonly realMicroUsd: number;
}

export interface PersonCosts {
  readonly userId: string;
  readonly realMicroUsd: number;
  readonly computedMicroUsd: number;
  readonly realShare: number;
  readonly computedShare: number;
  readonly tasks: number;
  readonly computed: ComputedSplit;
  readonly real: RealSplit;
}

export interface TaskCosts {
  readonly taskId: string;
  readonly number: number;
  readonly wgId: string;
  /** The caller reads the task's workgroup: its title may be opened and the row links to it. */
  readonly readable: boolean;
  readonly realMicroUsd: number;
  readonly computedMicroUsd: number;
}

export interface TopTask extends TaskCosts {
  /** The person the task belongs to (ADR-1010 section 3). */
  readonly responsibleId: string;
}

export interface PersonTask extends TaskCosts {
  /** The task's state and status where `readable`, else null. */
  readonly state: string | null;
  readonly status: string | null;
  readonly computed: ComputedSplit | null;
  readonly real: RealSplit | null;
  readonly heldMs: number | null;
  readonly tokens: number | null;
}

export interface CostSeries {
  /** Unix ms of the start of every bucket of the span, oldest first. */
  readonly buckets: readonly number[];
  readonly computed: Readonly<Record<ComputedType, readonly number[]>>;
  readonly real: Readonly<Record<RealType, readonly number[]>>;
}

export interface CostRates {
  /** The market prices in force in the span; null where the hub sends none - it sends them to an admin of the
   *  organization only (ADR-477 section 7: the market price list is the admins'), and the page then shows no list. */
  readonly marketPrices: readonly MarketPrice[] | null;
  readonly tokenBases: readonly string[];
  readonly priceListVersions: readonly number[];
}

/** The caps of the hub's lists: at most this many rows of each (null: the answer names none). */
export interface CostLimits {
  readonly people: number | null;
  readonly tasks: number | null;
  readonly models: number | null;
}

/** What both answers share: the span the hub summed, the totals, the split by type, by model and the course. */
export interface CostView {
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
  /** Unix ms of the egress fold: egress after it is not in the figures yet (null: none). */
  readonly egressThrough: number | null;
  readonly totals: CostTotals;
  readonly byType: { readonly computed: readonly TypeRow[]; readonly real: readonly TypeRow[] };
  readonly models: readonly ModelRow[];
  /** The span has more models than the hub lists (`models_truncated`, at most 1000 listed). */
  readonly modelsTruncated: boolean;
  /** The models with tokens or a charge in the span, before the hub's cut (`models_count`; 0 where it names none). */
  readonly modelsCount: number;
  /** The caps of the hub's lists (`limits`), for the hints of a cut list. */
  readonly limits: CostLimits;
  readonly series: CostSeries;
  /** The rates in force in the span (the overview's; null for one person's page, which names none). */
  readonly rates: CostRates | null;
}

export interface CostOverview extends CostView {
  readonly people: readonly PersonCosts[];
  /** How many people the answer left out (`totals.people` counts them all). */
  readonly peopleMore: number;
  readonly peopleTruncated: boolean;
  readonly topTasks: readonly TopTask[];
  readonly tasksMore: number;
  readonly tasksTruncated: boolean;
}

export interface PersonView extends CostView {
  readonly userId: string;
  readonly tasks: readonly PersonTask[];
  /** The cursor of the next page (`?before=`), null at the end. */
  readonly next: string | null;
}

// --- checks of single values ---

const amount = (value: unknown): number | null =>
  typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : null;

/** A quantity in the unit of its price (vCPU hours, GiB months …): any number of at least 0. */
const measure = (value: unknown): number | null =>
  typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : null;

const shareOf = (value: unknown): number | null =>
  typeof value === 'number' && Number.isFinite(value) && value >= 0 && value <= 1 ? value : null;

const time = (value: unknown): number | null => {
  const parsed = typeof value === 'string' ? Date.parse(value) : NaN;
  return Number.isFinite(parsed) ? parsed : null;
};

const textOf = (value: unknown): string | null => (typeof value === 'string' && value !== '' ? value : null);

/** Every value of `keys` in `value` as an amount, or null when one is missing or malformed. */
function split<K extends string>(value: unknown, keys: readonly K[], suffix = ''): Record<K, number> | null {
  if (!isRecord(value)) return null;
  const found = {} as Record<K, number>;
  for (const key of keys) {
    const item = amount(value[`${key}${suffix}`]);
    if (item === null) return null;
    found[key] = item;
  }
  return found;
}

/** The well-formed rows of a list (a malformed row is left out; no list: none). */
function rows<T>(value: unknown, parse: (item: unknown) => T | null): T[] {
  if (!Array.isArray(value)) return [];
  return value.flatMap((item) => {
    const found = parse(item);
    return found === null ? [] : [found];
  });
}

// --- the parts of an answer ---

function totals(value: unknown, overview: boolean): CostTotals | null {
  if (!isRecord(value)) return null;
  const real = split(value.real, REAL_TYPES, '_micro_usd');
  const computed = split(value.computed, COMPUTED_TYPES, '_micro_usd');
  const spread = isRecord(value.computed) ? amount(value.computed.spread_micro_usd) : null;
  const sums = [amount(value.real_micro_usd), amount(value.computed_micro_usd), amount(value.held_ms)];
  const [tokens, tasks] = [amount(value.tokens), amount(value.tasks)];
  if (real === null || computed === null || spread === null || tokens === null || tasks === null) return null;
  if (sums.includes(null)) return null;
  const unpriced = Array.isArray(value.unpriced) ? value.unpriced.filter((item) => typeof item === 'string') : [];
  let counts: Pick<CostTotals, 'people' | 'withoutTask'> = { people: null, withoutTask: null };
  if (overview) {
    const without = isRecord(value.without_task) ? value.without_task : {};
    const people = amount(value.people);
    const [withoutReal, charges] = [amount(without.real_micro_usd), amount(without.charges)];
    if (people === null || withoutReal === null || charges === null) return null;
    counts = { people, withoutTask: { realMicroUsd: withoutReal, charges } };
  }
  return {
    realMicroUsd: sums[0]!,
    computedMicroUsd: sums[1]!,
    real,
    computed,
    spreadMicroUsd: spread,
    heldMs: sums[2]!,
    tokens,
    unpriced,
    tasks,
    ...counts,
  };
}

function typeRow(value: unknown): TypeRow | null {
  if (!isRecord(value)) return null;
  const type = textOf(value.type);
  const [money, share, quantity] = [amount(value.amount_micro_usd), shareOf(value.share), measure(value.quantity)];
  const unit = textOf(value.unit);
  // the real types carry no quantity without a price
  const unpriced = value.unpriced_quantity === undefined ? 0 : measure(value.unpriced_quantity);
  if (type === null || money === null || share === null || quantity === null || unit === null || unpriced === null)
    return null;
  return { type, amountMicroUsd: money, share, quantity, unit, unpricedQuantity: unpriced };
}

function modelRow(value: unknown): ModelRow | null {
  if (!isRecord(value)) return null;
  const modelId = value.model_id === null ? null : textOf(value.model_id);
  const figures = [amount(value.tokens), amount(value.computed_micro_usd), amount(value.real_micro_usd)];
  const share = shareOf(value.share);
  if ((value.model_id !== null && modelId === null) || figures.includes(null) || share === null) return null;
  return {
    modelId,
    modelLabel: value.model_label,
    tokens: figures[0]!,
    computedMicroUsd: figures[1]!,
    share,
    realMicroUsd: figures[2]!,
  };
}

function personRow(value: unknown): PersonCosts | null {
  if (!isRecord(value)) return null;
  const userId = textOf(value.user_id);
  const figures = [amount(value.real_micro_usd), amount(value.computed_micro_usd), amount(value.tasks)];
  const shares = [shareOf(value.real_share), shareOf(value.computed_share)];
  const computed = split(value.computed, COMPUTED_TYPES);
  const real = split(value.real, REAL_TYPES);
  if (userId === null || figures.includes(null) || shares.includes(null) || computed === null || real === null)
    return null;
  return {
    userId,
    realMicroUsd: figures[0]!,
    computedMicroUsd: figures[1]!,
    realShare: shares[0]!,
    computedShare: shares[1]!,
    tasks: figures[2]!,
    computed,
    real,
  };
}

function taskBase(value: unknown): (TaskCosts & { readonly raw: Record<string, unknown> }) | null {
  if (!isRecord(value)) return null;
  const [taskId, wgId] = [textOf(value.task_id), textOf(value.wg_id)];
  const number = amount(value.number);
  const [real, computed] = [amount(value.real_micro_usd), amount(value.computed_micro_usd)];
  if (taskId === null || wgId === null || number === null || real === null || computed === null) return null;
  if (typeof value.readable !== 'boolean') return null;
  return { taskId, number, wgId, readable: value.readable, realMicroUsd: real, computedMicroUsd: computed, raw: value };
}

function topTask(value: unknown): TopTask | null {
  const base = taskBase(value);
  if (base === null) return null;
  const { raw, ...task } = base;
  const responsibleId = textOf(raw.responsible_id);
  return responsibleId === null ? null : { ...task, responsibleId };
}

function personTask(value: unknown): PersonTask | null {
  const base = taskBase(value);
  if (base === null) return null;
  const { raw, ...task } = base;
  // a task of a workgroup the caller does not read carries no further fields (03-api.md section 4.11b)
  const computed = split(raw.computed, COMPUTED_TYPES);
  const real = split(raw.real, REAL_TYPES);
  return {
    ...task,
    state: textOf(raw.state),
    status: textOf(raw.status),
    computed,
    real,
    heldMs: amount(raw.held_ms),
    tokens: amount(raw.tokens),
  };
}

function series(value: unknown): CostSeries | null {
  if (!isRecord(value) || !Array.isArray(value.buckets) || !isRecord(value.computed) || !isRecord(value.real))
    return null;
  const buckets = value.buckets.map(time);
  if (buckets.includes(null)) return null;
  const line = (item: unknown): number[] | null =>
    Array.isArray(item) && item.length === buckets.length && item.every((part) => amount(part) !== null)
      ? (item as number[])
      : null;
  const computed = {} as Record<ComputedType, readonly number[]>;
  for (const type of COMPUTED_TYPES) {
    const found = line(value.computed[type]);
    if (found === null) return null;
    computed[type] = found;
  }
  const real = {} as Record<RealType, readonly number[]>;
  for (const type of REAL_TYPES) {
    const found = line(value.real[type]);
    if (found === null) return null;
    real[type] = found;
  }
  return { buckets: buckets as number[], computed, real };
}

/** The rates of the span; null where the answer names none (one person's page carries no rates). */
function rates(value: unknown): CostRates | null {
  if (!isRecord(value)) return null;
  const found = value;
  return {
    // each entry as the market price list checks it (`core/consumption/prices.ts`); a malformed one is left out; an
    // answer without the field (a member who is no admin) has none
    marketPrices:
      found.market_prices === undefined
        ? null
        : rows(found.market_prices, (item) => marketPrices({ prices: [item], in_force: {} })?.prices[0] ?? null),
    tokenBases: rows(found.token_bases, textOf),
    priceListVersions: rows(found.price_list_versions, amount),
  };
}

/** The hub's caps of its lists (`limits`); a cap it does not name is null (no hint can name it then). */
function limitsOf(value: unknown): CostLimits {
  const found = isRecord(value) ? value : {};
  return { people: amount(found.people), tasks: amount(found.tasks), models: amount(found.models) };
}

/** The fields both answers share, or `unavailable`. */
function view(body: unknown, overview: boolean): CostView & { readonly raw: Record<string, unknown> } {
  if (!isRecord(body)) throw new HubError('unavailable', 200);
  const [orgId, period, timeZone] = [textOf(body.org_id), textOf(body.period), textOf(body.time_zone)];
  const [from, to, at] = [time(body.from), time(body.to), time(body.at)];
  const bucket = body.bucket === 'hour' || body.bucket === 'day' ? body.bucket : null;
  const found = totals(body.totals, overview);
  const course = series(body.series);
  const types = isRecord(body.by_type) ? body.by_type : null;
  if (orgId === null || period === null || timeZone === null || from === null || to === null || at === null)
    throw new HubError('unavailable', 200);
  if (bucket === null || found === null || course === null || types === null) throw new HubError('unavailable', 200);
  return {
    orgId,
    period,
    from,
    to,
    at,
    bucket,
    timeZone,
    recordedSince: time(body.recorded_since),
    egressThrough: time(body.egress_through),
    totals: found,
    byType: { computed: rows(types.computed, typeRow), real: rows(types.real, typeRow) },
    models: rows(body.models, modelRow),
    modelsCount: amount(body.models_count) ?? 0,
    modelsTruncated: body.models_truncated === true,
    limits: limitsOf(body.limits),
    series: course,
    rates: rates(body.rates),
    raw: body,
  };
}

/** The checked overview (module comment). */
export function parseOverview(body: unknown): CostOverview {
  const { raw, ...shared } = view(body, true);
  const peopleMore = amount(raw.people_more) ?? 0;
  const tasksMore = amount(raw.tasks_more) ?? 0;
  return {
    ...shared,
    people: rows(raw.by_person, personRow),
    peopleMore,
    peopleTruncated: raw.people_truncated === true,
    topTasks: rows(raw.top_tasks, topTask),
    tasksMore,
    tasksTruncated: raw.tasks_truncated === true,
  };
}

/** The checked answer of one person's tasks (module comment). */
export function parsePerson(body: unknown): PersonView {
  const { raw, ...shared } = view(body, false);
  const userId = textOf(raw.user_id);
  if (userId === null) throw new HubError('unavailable', 200);
  const next = textOf(raw.next);
  return { ...shared, userId, tasks: rows(raw.tasks, personTask), next };
}

/** The orders of the people the hub takes (`people_sort`, 03-api.md section 4.11b), its default first. */
export const PEOPLE_SORTS = [
  'computed_desc',
  'computed_asc',
  'real_desc',
  'real_asc',
  'tasks_desc',
  'tasks_asc',
] as const;
/** The orders of the tasks the hub takes (`tasks_sort` of the overview, `sort` of one person), its default first. */
export const TASK_SORTS = [
  'computed_desc',
  'computed_asc',
  'real_desc',
  'real_asc',
  'number_desc',
  'number_asc',
] as const;
/** The orders of the models the hub takes (`models_sort` of the overview), its default first. */
export const MODEL_SORTS = [
  'computed_desc',
  'computed_asc',
  'real_desc',
  'real_asc',
  'tokens_desc',
  'tokens_asc',
] as const;
export type PeopleSort = (typeof PEOPLE_SORTS)[number];
export type TaskSort = (typeof TASK_SORTS)[number];
export type ModelSort = (typeof MODEL_SORTS)[number];

/** The order `value` of `orders`, the hub's default (the first) for any other value. */
export const sortOf = <T extends string>(orders: readonly T[], value: string): T =>
  (orders as readonly string[]).includes(value) ? (value as T) : orders[0]!;

const orgPath = (org: string) => `/v1/orgs/${encodeURIComponent(org)}/costs`;

/** The request target of the overview for `query`: its figures and the first `limit` rows of each list, in the hub's
 *  default order. */
export function overviewTarget(org: string, query: CostQuery, limit: number): string {
  const params = queryParams(query);
  params.set('limit', String(limit));
  return `${orgPath(org)}?${params.toString()}`;
}

const personPath = (org: string, user: string) => `${orgPath(org)}/people/${encodeURIComponent(user)}`;

/** The request target of one person's figures for `query`, with the first `limit` tasks and models. */
export function personTarget(org: string, user: string, query: CostQuery, limit: number): string {
  const params = queryParams(query);
  params.set('limit', String(limit));
  return `${personPath(org, user)}?${params.toString()}`;
}

/** The lists the hub answers page by page (`?part=`). */
export type CostPart = 'people' | 'tasks' | 'models';

/** The hub's default order of every list, never sent. */
const HUB_DEFAULT = 'computed_desc';

/** The request target of one page of the full list `part` of the organization, or of one person (`user`), for `query`
 *  in the hub's order `sort`, from the cursor `before` on (null: the first page). The hub orders, the client never. */
export function partTarget(
  org: string,
  user: string | null,
  query: CostQuery,
  part: CostPart,
  sort: PeopleSort | TaskSort | ModelSort,
  before: string | null = null,
): string {
  // one person's tasks take their order as `sort`, every other list as `<part>_sort`
  const key = user !== null && part === 'tasks' ? 'sort' : `${part}_sort`;
  const params = partParams(query, part, key, sort === HUB_DEFAULT ? null : sort, before);
  return `${user === null ? orgPath(org) : personPath(org, user)}?${params.toString()}`;
}

type Reader = Pick<RequestsContext, 'client'>;

/** The overview at a target of `overviewTarget`. */
export async function readOverview(context: Reader, target: string): Promise<CostOverview> {
  return parseOverview(await context.client.request('GET', target));
}

/** One person's figures at a target of `personTarget`. */
export async function readPerson(context: Reader, target: string): Promise<PersonView> {
  return parsePerson(await context.client.request('GET', target));
}

/** One page of a full list at a target of `partTarget`; a malformed row is left out. */
export const readPeople = pageReader('by_person', (list) => rows(list, personRow));
export const readTasks = pageReader('top_tasks', (list) => rows(list, topTask));
export const readModels = pageReader('models', (list) => rows(list, modelRow));
export const readPersonTasks = pageReader('tasks', (list) => rows(list, personTask));
