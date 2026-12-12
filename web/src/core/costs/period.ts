// The period of the cost monitoring (ADR-1010; 03-api.md section 4.11b; 06-web.md section 9.3): Today, 7 days,
// 30 days or a chosen span (two date-time fields), and for every period but 30 days the bucket Hour or Day (the hub
// refuses Hour for a chosen span longer than 7 days, pointer `/bucket`). The choice is part of the address (`?period=&from=&to=&bucket=`), so a link reopens the same view and the sub-pages keep it; the
// viewer's time zone goes to the hub as `tz`. Which span and which buckets that means is the hub's decision: it names
// the span it summed and its bucket in its answer, and refuses a contradictory or too long one (`400
// request_invalid`). The client only turns the fields of a chosen span into the header time format.
import { withAddress } from '../calm/query';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { dayOf } from '../subscriptions/usage';

export const PERIODS = ['today', '7d', '30d', 'range'] as const;
export type CostPeriod = (typeof PERIODS)[number];
export const BUCKETS = ['hour', 'day'] as const;
export type CostBucket = (typeof BUCKETS)[number];

/** The fields of the period a refusal of the hub can name (`400 request_invalid` with the pointer `/<field>`). */
export const PERIOD_FIELDS = ['period', 'from', 'to', 'bucket'] as const;
export type PeriodField = (typeof PERIOD_FIELDS)[number];

/** The field of the period the hub refused (the first pointer of a `request_invalid` that names one), else null. */
export function refusedField(failure: unknown): PeriodField | null {
  if (!(failure instanceof HubError) || failure.code !== 'request_invalid' || !isRecord(failure.detail)) return null;
  const pointers = failure.detail.pointers;
  if (!Array.isArray(pointers)) return null;
  for (const pointer of pointers) {
    const field = typeof pointer === 'string' ? pointer.slice(1) : '';
    if ((PERIOD_FIELDS as readonly string[]).includes(field)) return field as PeriodField;
  }
  return null;
}

/** The period without a choice in the address (the hub's default). */
export const DEFAULT_PERIOD: CostPeriod = 'today';

export const PERIOD_KEY = 'period';
export const FROM_KEY = 'from';
export const TO_KEY = 'to';
export const BUCKET_KEY = 'bucket';
/** The keys of the address that hold the period, in the order they are written. */
export const PERIOD_KEYS = [PERIOD_KEY, FROM_KEY, TO_KEY, BUCKET_KEY] as const;

/** What the hub is asked for. */
export interface CostQuery {
  readonly period: CostPeriod;
  /** Header times (ISO 8601, UTC), only for `range`. */
  readonly from: string | null;
  readonly to: string | null;
  /** Null: the hub's default bucket for the span. */
  readonly bucket: CostBucket | null;
  readonly tz: string;
}

export const periodOf = (value: string | undefined): CostPeriod =>
  (PERIODS as readonly string[]).includes(value ?? '') ? (value as CostPeriod) : DEFAULT_PERIOD;

export const bucketOf = (value: string | undefined): CostBucket | null =>
  (BUCKETS as readonly string[]).includes(value ?? '') ? (value as CostBucket) : null;

const FIELD_RE = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})$/;

/** The value of a local date-time field (`YYYY-MM-DDTHH:mm`) as a header time, null when it is none. */
export function fieldTime(value: string): string | null {
  const match = FIELD_RE.exec(value);
  if (match === null) return null;
  const [year, month, day, hour, minute] = match.slice(1).map(Number) as [number, number, number, number, number];
  const at = new Date(year, month - 1, day, hour, minute);
  // a date that does not exist (the 31st of a short month) is none
  return at.getDate() === day && at.getMonth() === month - 1 ? at.toISOString() : null;
}

/** A time as the value of a local date-time field: its local day as the subscription usage writes it (`dayOf`), then
 *  its local time of day. */
export function fieldValue(at: number): string {
  const date = new Date(at);
  const pad = (value: number) => String(value).padStart(2, '0');
  return `${dayOf(at)}T${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

const WEEK_MS = 7 * 86_400_000;

/** The span the fields propose before the viewer chose one: the last seven days up to `now`. */
export function proposedSpan(now: number): { readonly from: string; readonly to: string } {
  return { from: fieldValue(now - WEEK_MS), to: fieldValue(now) };
}

/** The query of the address `values` (keys of `PERIOD_KEYS`) in the time zone `tz`; null for a chosen span whose
 *  fields are no times (nothing is asked then). */
export function costQuery(values: Readonly<Record<string, string>>, tz: string): CostQuery | null {
  const period = periodOf(values[PERIOD_KEY]);
  const bucket = bucketOf(values[BUCKET_KEY]);
  if (period !== 'range') return { period, from: null, to: null, bucket, tz };
  const from = fieldTime(values[FROM_KEY] ?? '');
  const to = fieldTime(values[TO_KEY] ?? '');
  return from === null || to === null ? null : { period, from, to, bucket, tz };
}

/** The parameters of a request for `query`. */
export function queryParams(query: CostQuery): URLSearchParams {
  const params = new URLSearchParams({ period: query.period });
  if (query.period === 'range' && query.from !== null && query.to !== null) {
    params.set('from', query.from);
    params.set('to', query.to);
  }
  if (query.bucket !== null) params.set('bucket', query.bucket);
  params.set('tz', query.tz);
  return params;
}

/** The query of an address that keeps the period of `values` on another page ('' for the default period), written as
 *  every calm sub-page writes its address (`withAddress`: a key without a value is left out). */
export function periodSearch(values: Readonly<Record<string, string>>): string {
  const changes = Object.fromEntries(PERIOD_KEYS.map((key) => [key, values[key] ?? '']));
  return withAddress({ search: '', hash: '' }, changes).search;
}
