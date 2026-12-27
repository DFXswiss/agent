// The figures of "My subscriptions" as the hub computes them (ADR-091 sections 3, 3b-3d as of 2026-12-04; 03-api.md
// section 4.8, `GET /v1/me/subscriptions/summary`; 2026-12-04: "Ich erwarte nicht von dir, dass du das berechnest. Ich
// erwarte von dir, dass du das nachguckst."). The page and its (i) show these figures as they are; the browser
// computes none of its own:
//
// - the figures depend only on the database (owner rule 2026-12-10: "Das Frontend zeigt an, was in der Datenbank
//   steht."): the hub decides itself which records verify; what the browser could open or load is never sent. The query
//   (`summaryTarget`) brings the window of the chart's range (`historyWindow`) and, for the holder of the role
//   `operator`, `names` per opened record with a sealed name `<id>:<key>` (`nameKey`: the first 16 hex digits of the
//   SHA-256 of the name in lower case) – so the hub matches a token file to the record of its name without learning
//   the name (an open case of the rule: the name is stored sealed only);
// - the answer gives the figures twice, with the switch "Fable" off (`general`) and on (`fable`): per subscription its
//   one figure, its counted windows (`factors`) and the ones that are no factor; the totals per category (`sections`)
//   and provider, the orders of "Sort by" that follow a figure (`orders`), the preview of the next 7 days with its
//   milestones and per line the subscriptions that do not recover without an action (`held`), and the course of the
//   range (`history`);
// - once for both variants the keys of the subscriptions that ask the user to act (`owner_requests`, `Summary.asking`)
//   and their number (`Summary.requests`): the overview's "Action needed" is that number as the hub counts it, and the
//   list `/subscriptions/all?waiting=1` shows exactly the rows of these keys (`waiting` of `overview-view.ts`);
// - how many subscriptions a variant and each total holds, how many of them ask and how many a headline leaves out per
//   reason (SUB-OVERVIEW-COUNTS), null from an older hub: the browser counts none in their place;
// - the token files of the holder of the platform role `operator` (KOR-50) come with their entry of `GET
//   /v1/orgs/{org}/quotas` (`operatorSubscription`); a record the hub matched to a file of its name carries the file's
//   reading in the summary.
//
// The parser is strict (`parseSummary`): an answer without its parts is `unavailable` (`HubError`, as the other parsers
// of the hub's answers); a malformed subscription, factor, total, group, section or line is left out.
import { formatTime } from '../encoding/time';
import { toHex, utf8 } from '../encoding/bytes';
import { sha256 } from '../crypto/subtle';
import { operatorSubscription, type OperatorSubscription } from '../credentials/orgQuotas';
import { orderedWindows, WINDOW_RE } from '../credentials/quotas';
import type { ChartData, Range } from '../monitoring/series';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';
import { type UrgencyHolds, urgencyHolds } from '../urgency/hold';
import { ownProgramAddress } from './addresses';
import {
  byName,
  type Failure,
  failureOf,
  need,
  type Need,
  needStatus,
  operatorOrgs,
  FULLEST,
  operatorRow,
  type ProgramLogin,
  programRow,
  type QuotaWindow,
  refusedNeed,
  type SubscriptionRow,
  unloaded,
  unverifiable,
} from './subscriptions';

export const SUMMARY = '/v1/me/subscriptions/summary';

/** The two categories of the page (2026-12-02), by the use: `workspace` – the subscriptions sessions may use – and
 *  `view` – the ones only to look at ("measure only"). The hub names the category of every subscription. */
export type Category = 'workspace' | 'view';
export const CATEGORIES: readonly Category[] = ['workspace', 'view'];

/** The key of a line of the chart and the preview: its category and provider. */
export const lineOf = (category: Category, provider: string): string => `${category}:${provider}`;

/** The category and the provider of a line's key. */
export function lineParts(key: string): { readonly category: Category; readonly provider: string } {
  const at = key.indexOf(':');
  return { category: key.slice(0, at) as Category, provider: key.slice(at + 1) };
}

/** A range of the chart: its length and its step in seconds. */
export interface HistoryRange extends Range {
  readonly seconds: number;
  /** Bucket size in seconds. */
  readonly step: number;
}

/** The ranges of the chart: 1 and 5 hours in the hub's 5-minute samples (its smallest step), then 24 h, 7, 30 and 90
 *  days in the steps of the monitoring's rollups (at most 360 steps each). */
export const HISTORY_RANGES: readonly HistoryRange[] = [
  { id: '1h', seconds: 3600, step: 300 },
  { id: '5h', seconds: 18_000, step: 300 },
  { id: '24h', seconds: 86_400, step: 300 },
  { id: '7d', seconds: 604_800, step: 1800 },
  { id: '30d', seconds: 2_592_000, step: 7200 },
  { id: '90d', seconds: 7_776_000, step: 21_600 },
];
export const DEFAULT_HISTORY_RANGE = '24h';

/** The range with `id` (the default range for an unknown one). */
export const historyRange = (id: string): HistoryRange =>
  HISTORY_RANGES.find((range) => range.id === id) ??
  HISTORY_RANGES.find((range) => range.id === DEFAULT_HISTORY_RANGE)!;

export interface HistoryWindow {
  /** Unix ms, inclusive. */
  readonly from: number;
  /** Unix ms, exclusive. */
  readonly to: number;
  readonly step: number;
}

/** The window of `range` that ends with the step holding `now`. */
export function historyWindow(range: HistoryRange, now: number): HistoryWindow {
  const stepMs = range.step * 1000;
  const to = (Math.floor(now / stepMs) + 1) * stepMs;
  return { from: to - range.seconds * 1000, to, step: range.step };
}

/** The one figure of a subscription: what is left (0 % while it is not usable), usable now, and when it is usable
 *  again (not usable) or its tightest counted window resets (usable); null when unknown. */
export interface Figure {
  readonly freePercent: number;
  readonly usable: boolean;
  readonly at: number | null;
}

/** A counted window as a factor of the figure of its subscription. */
export interface Factor extends QuotaWindow {
  /** What is left in percent. */
  readonly free: number;
  /** Its reset has passed since the reading: free again. */
  readonly reset: boolean;
  /** It is multiplied into the figure (of the week and the week of Fable only the fuller one). */
  readonly binds: boolean;
}

/** The hub's verdict from the stored record and keys (`agent_hub.subscriptions.verdict`). */
export type Verdict = 'verified' | 'unverifiable';

/** One subscription as the hub counts it in one variant. */
export interface Account {
  /** The record ID, or `operator:<label>` for a token file. */
  readonly key: string;
  /** `shared`: a subscription of another owner the user's sessions may use (ADR-703), by its record ID; `program`:
   *  the user's own subscription login of the second agent program, by its record ID (only while the hub has
   *  `multi_agent` on), with `program`. */
  readonly source: 'record' | 'operator' | 'shared' | 'program';
  readonly category: Category;
  readonly provider: string;
  readonly verdict: Verdict;
  /** Unix ms of the reading the figure is computed from, null without one. */
  readonly measuredAt: number | null;
  readonly unreadable: boolean;
  /** Why the newest measurement failed: always without a reading (`measuredAt` null), beside one when it failed after
   *  that reading - then the reading and every figure of it stay; else, and from an older hub, null. */
  readonly failure: Failure | null;
  /** The hub's state: `other` a token file that is neither usable nor used up. */
  readonly state: 'usable' | 'exhausted' | 'other' | null;
  readonly release: number | null;
  readonly figure: Figure | null;
  readonly factors: readonly Factor[];
  /** The windows of the reading that are no factor (a week per model limits only its model). */
  readonly uncounted: readonly QuotaWindow[];
  /** A token file's entry of `GET /v1/orgs/{org}/quotas`, null for a record. */
  readonly entry: OperatorSubscription | null;
  /** The second agent program's own login (source `program`) as the page shows it (`programRow`), null for every
   *  other subscription. */
  readonly program: ProgramLogin | null;
  /** Measured by a token file: a token file itself, or a record named like one without a reading of its own – its
   *  figure is the file's one fullest window, also when the file names none (the hub's `by_file`). */
  readonly byFile: boolean;
}

/** Why a subscription is not counted in the headline of its category: it does not verify, it has no reading because its
 *  measurement failed (`Account.failure`; never one with a reading), its reading was refused, or its reading gives no
 *  figure. */
export type LeftOut = 'unverifiable' | 'failed' | 'unreadable' | 'no-figure';
export const LEFT_OUT: readonly LeftOut[] = ['unverifiable', 'failed', 'unreadable', 'no-figure'];
/** What an older hub calls `failed`. */
const OLDER_FAILED = 'unmeasured';

/** One subscription in the mean of a headline: its figure, or why it is left out. */
export interface Part {
  readonly key: string;
  readonly freePercent: number | null;
  readonly left: LeftOut | null;
}

export interface Headline {
  readonly freePercent: number;
  readonly accounts: number;
  /** Unix ms of the oldest reading it counts. */
  readonly measuredAt: number;
}

/** The totals of a set of subscriptions: of a provider or a category. */
export interface Totals {
  readonly headline: Headline | null;
  readonly unreadable: number;
  /** "usable now: x of `counted`": neither only to look at nor not verifiable. */
  readonly counted: number;
  readonly viewOnly: number;
  readonly unverifiable: number;
  readonly usable: number;
  readonly nextRelease: number | null;
  /** How many subscriptions it holds, as the hub counts them (SUB-OVERVIEW-COUNTS); null from an older hub. */
  readonly total: number | null;
  /** How many of them ask the user to act, by the hub's rule of `owner_requests`; null from an older hub. */
  readonly asking: number | null;
  /** How many of them the headline leaves out, per reason; null from an older hub. */
  readonly leftOut: Readonly<Record<LeftOut, number>> | null;
  /** Every subscription it holds with its part in the headline, in the hub's order. */
  readonly parts: readonly Part[];
}

export interface Group extends Totals {
  readonly provider: string;
}

export interface Section extends Totals {
  readonly category: Category;
  readonly groups: readonly Group[];
}

/** When a line reaches a mark of the preview: `at` the first point with at least it, null when not within 7 days. */
export interface Milestone {
  readonly mark: number;
  readonly at: number | null;
}

/** Why a subscription does not recover without further use (the hub's `held`, ADR-091 section 3d as of 2026-12-12):
 *  the provider refused it (a new login is needed, unless for a further record whose block is not confirmed a reading
 *  or an answered request shows its current version works), or it is not usable without any known end. */
export type HeldReason = 'blocked' | 'unknown_release';
export const HELD_REASONS: readonly HeldReason[] = ['blocked', 'unknown_release'];

/** The subscriptions of a line that do not recover without an action, of one reason: they count at now, as on the
 *  page, and are left out of every later point of the preview. */
export interface Held {
  readonly reason: HeldReason;
  readonly count: number;
}

/** The preview of the next 7 days (ADR-091 section 3d). */
export interface Preview {
  /** Unix ms of the hub's now: the first point. */
  readonly from: number;
  readonly to: number;
  /** The points in Unix ms. */
  readonly x: readonly number[];
  /** Per line (`lineOf`) its value at each point, null where it has no figure. */
  readonly lines: ReadonlyMap<string, readonly (number | null)[]>;
  /** Per line its milestones, null for a line without a figure in the whole preview. */
  readonly milestones: ReadonlyMap<string, readonly Milestone[] | null>;
  /** Per line the subscriptions that do not recover without an action (`Held`), empty when none (or an older hub). */
  readonly held: ReadonlyMap<string, readonly Held[]>;
}

/** The orders of "Sort by" that follow a figure (2026-12-04): the rank of every subscription by its key. The
 *  subscriptions of one rank are equal for the order (all used-up ones are rank 0 of `leastFree`, all usable ones
 *  rank 0 of `usableAgain`): the page orders them by name (`sorted`). */
export interface Orders {
  readonly leastFree: ReadonlyMap<string, number>;
  readonly usableAgain: ReadonlyMap<string, number>;
}

/** Every figure with the switch "Fable" off or on. */
export interface Variant {
  /** How many subscriptions it holds, as the hub counts them (SUB-OVERVIEW-COUNTS); null from an older hub. */
  readonly total: number | null;
  readonly accounts: readonly Account[];
  readonly orders: Orders;
  readonly sections: readonly Section[];
  readonly preview: Preview;
  /** The chart's preview, as long as the range asked for ("now" in the middle of the axis, `centred`), null without. */
  readonly ahead: Preview | null;
  /** The course of the range asked for (x the start of each step in Unix seconds, a series per line), null without. */
  readonly history: ChartData | null;
  /** How far the pages of `history` reach (`Summary.coursePage`): with `next` set, or not `prepared`, the course is
   *  incomplete. */
  readonly historyPage: CoursePage | null;
}

export interface Summary {
  /** Unix ms of the hub's clock the figures are computed at. */
  readonly at: number;
  /** The keys of the subscriptions that ask the user to act, as the hub names them (`owner_requests`, the same in both
   *  variants and in an answer of one variant); null from an older hub, which names none, or for a malformed
   *  `owner_requests`. */
  readonly asking: readonly string[] | null;
  /** How many they are, the hub's `count` of `owner_requests`; null whenever `asking` is. */
  readonly requests: number | null;
  /** Null only when the read asked for the other variant (`VariantName`, SUB-VARIANT). */
  readonly general: Variant | null;
  readonly fable: Variant | null;
  /** How many tasks the pause by urgency holds now per organization, with its thresholds (`urgency_holds`, ADR-1148
   *  section 7.3, `core/urgency/hold.ts`); null while the feature is off (the hub names none) or malformed. */
  readonly urgencyHolds: UrgencyHolds | null;
  /** How far the pages of the course reach (`history_page`, SUB-COURSE-PAGED); null without a course and from an
   *  older hub, whose course is complete. */
  readonly coursePage: CoursePage | null;
}

/** The pages of the course (SUB-COURSE-PAGED, ADR-2469): the hub sums the course of its subscriptions page by page, so
 *  the `history` of an answer is the course of the `counted` subscriptions of the pages so far, of `total`; `next` the
 *  cursor of the next page, null once it is complete. The page never shows a course with `next` as complete. */
export interface CoursePage {
  readonly next: string | null;
  readonly counted: number;
  readonly total: number;
  /** False while the hub still prepares the course of older measurements: a step may miss its value
   *  (SUB-COURSE-PREPARED). An older hub names none, and its course misses none. */
  readonly prepared: boolean;
}

/** Whether the course of `summary` is still being read (more pages to come). */
export const courseIncomplete = (summary: Summary): boolean =>
  summary.coursePage !== null && summary.coursePage.next !== null;

/** The one variant of the switch "Fable" a read asks for (SUB-VARIANT): the page shows one at a time, and the hub then
 *  computes and sends only that one (06-web.md section 12.2a); null asks for both. */
export type VariantName = 'general' | 'fable';

// --- the query ---

/** The key a name is recognised by (module comment): the first 16 hex digits of the SHA-256 of the name in lower case
 *  (`name_key` of the hub). */
export async function nameKey(name: string): Promise<string> {
  return toHex(await sha256(utf8(name.toLowerCase()))).slice(0, 16);
}

/** The target of the read (module comment): the course of `window` with a preview of `ahead` seconds for the chart
 *  and, only with `withNames`, the keys of the sealed names (the hub matches token files by them, so they are sent only
 *  to the holder of the platform role `operator` with a granted organization, `operatorOrgs`). Never what the browser
 *  could open or load: that changes no figure (owner rule 2026-12-10). */
export async function summaryTarget(
  rows: readonly SubscriptionRow[],
  window: HistoryWindow | null,
  withNames: boolean,
  ahead: number | null = null,
  only: VariantName | null = null,
  cursor: string | null = null,
): Promise<string> {
  const records = rows.filter((row) => row.source === 'record');
  const named = withNames ? records.filter((row) => !unverifiable(row) && !unloaded(row) && row.name !== null) : [];
  const names = await Promise.all(named.map(async (row) => `${row.key}:${await nameKey(row.name!)}`));
  const query = new URLSearchParams();
  if (names.length > 0) query.set('names', names.join(','));
  if (window !== null) {
    query.set('since', formatTime(window.from));
    query.set('until', formatTime(window.to));
    query.set('step', String(window.step));
    if (ahead !== null) query.set('ahead', String(ahead));
    if (cursor !== null) query.set('cursor', cursor);
  }
  if (only !== null) query.set('variant', only);
  const text = query.toString();
  return text === '' ? SUMMARY : `${SUMMARY}?${text}`;
}

/** The range the chart reads: one step more than `range` at its start (the lead step). The read window ends with the
 *  step that holds now (`historyWindow`), so its first step of the range starts up to one step after now minus the range;
 *  the lead step is the one that holds now minus the range, so the course of a centred axis reaches its left end
 *  (`withPreview`). */
export const leadRange = (range: HistoryRange): HistoryRange => ({ ...range, seconds: range.seconds + range.step });

/** The pauses before the figures are asked for again in ms, the last one for every later time (SUB-SUMMARY-ORDER). */
const ORDER_PAUSES: readonly number[] = [100, 150, 250, 400, 500];
/** How often the figures are asked for again: for about a minute. */
const ORDER_ASKS = 120;
const pause = (ms: number): Promise<void> => new Promise((resolve) => setTimeout(resolve, ms));

/** The order an answer without figures names (SUB-SUMMARY-ORDER), null for one with figures. */
function orderOf(body: unknown): string | null {
  if (!isRecord(body) || body.order === undefined) return null;
  if (!isRecord(body.order) || typeof body.order.id !== 'string') return unavailable();
  return body.order.id;
}

/** The answer with the figures of `target` (SUB-SUMMARY-ORDER): the hub makes them after the request and names an order
 *  until they are there, by which they are asked for again - with every answer's own one, as the hub starts a new order
 *  for one it no longer keeps; `unavailable` after `ORDER_ASKS` times or once the read was replaced (`live`). */
async function ordered(context: RequestsContext, target: string, live: () => boolean): Promise<unknown> {
  let body = await context.client.request('GET', target);
  for (let turn = 0; ; turn += 1) {
    const order = orderOf(body);
    if (order === null) return body;
    if (turn === ORDER_ASKS || !live()) return unavailable();
    await pause(ORDER_PAUSES[Math.min(turn, ORDER_PAUSES.length - 1)]!);
    body = await context.client.request('GET', `${target}${target.includes('?') ? '&' : '?'}order=${order}`);
  }
}

/** The figures of the page for `rows` (module comment), with the course of `range` up to `now` when one is given: read
 *  with its lead step (`leadRange`) and the chart's preview as long as the range (`ahead`). An earlier hub sends the course in
 *  pages (SUB-COURSE-PAGED): the pages are read one after the other with the cursor of the one before, each answer handed to
 *  `onPage` while more follow (its course that of the pages so far, `courseIncomplete`), and the answer of the last
 *  page returned; `live` false stops after the page in flight (the read was replaced). `addressed` false: no address of
 *  the second program's own login is read and opened (the overview `/subscriptions`, which names no subscription). */
export async function loadSummary(
  context: RequestsContext,
  rows: readonly SubscriptionRow[],
  range: HistoryRange | null,
  now: number,
  only: VariantName | null = null,
  onPage: (partial: Summary) => void = () => undefined,
  live: () => boolean = () => true,
  addressed = true,
): Promise<Summary> {
  const window = range === null ? null : historyWindow(leadRange(range), now);
  const named = operatorOrgs(context).length > 0;
  // the address of the second program's own login, opened once for every page of this read
  let opened: Promise<Awaited<ReturnType<typeof ownProgramAddress>>> | null = null;
  const address = () => (opened ??= ownProgramAddress(context));
  let cursor: string | null = null;
  for (;;) {
    const target = await summaryTarget(rows, window, named, range === null ? null : range.seconds, only, cursor);
    const found = parseSummary(await ordered(context, target, live));
    // the variant asked for must be there (the other one is null only when one was asked for)
    if (only !== null ? found[only] === null : found.general === null || found.fable === null) return unavailable();
    const shown = addressed ? await withProgramAddress(found, address) : found;
    if (!courseIncomplete(shown) || !live()) return shown;
    onPage(shown);
    cursor = shown.coursePage!.next;
  }
}

/** `summary` with the address of the owner's own login of the second program, opened from its record at this read
 *  (`ownProgramAddress` through `address`, one more read only when the summary names that login; nothing is kept for a
 *  later read). */
async function withProgramAddress(
  summary: Summary,
  address: () => ReturnType<typeof ownProgramAddress>,
): Promise<Summary> {
  const named = [summary.general, summary.fable].some(
    (item) => item?.accounts.some((account) => account.program !== null) === true,
  );
  if (!named) return summary;
  const opened = await address();
  const addressOf = (key: string) =>
    opened !== null && opened.id === key ? { address: opened.email, missing: opened.missing } : { address: null };
  const variant = (item: Variant | null): Variant | null =>
    item === null
      ? null
      : {
          ...item,
          accounts: item.accounts.map((account) =>
            account.program === null
              ? account
              : { ...account, program: { ...account.program, ...addressOf(account.program.key) } },
          ),
        };
  return { ...summary, general: variant(summary.general), fable: variant(summary.fable) };
}

// --- the answer ---

const unavailable = (): never => {
  throw new HubError('unavailable', 200);
};

/** Unix ms of a time, null when it is no time. */
function time(value: unknown): number | null {
  const parsed = typeof value === 'string' ? Date.parse(value) : NaN;
  return Number.isFinite(parsed) ? parsed : null;
}

/** An optional time: `[well-formed, Unix ms]`. */
function maybe(value: unknown): readonly [boolean, number | null] {
  if (value === null) return [true, null];
  const at = time(value);
  return [at !== null, at];
}

const isPercent = (value: unknown): value is number =>
  typeof value === 'number' && Number.isFinite(value) && value >= 0 && value <= 100;

const isCount = (value: unknown): value is number => typeof value === 'number' && Number.isInteger(value) && value >= 0;

const isCategory = (value: unknown): value is Category => value === 'workspace' || value === 'view';

const isProvider = (value: unknown): value is string =>
  typeof value === 'string' && /^[a-z][a-z0-9_-]{0,31}$/.test(value);

/** The items of a list that parse; a malformed item is left out. */
const each = <T>(value: unknown, parse: (item: unknown) => T | null): T[] =>
  (Array.isArray(value) ? value : unavailable()).flatMap((item) => {
    const found = parse(item);
    return found === null ? [] : [found];
  });

function quotaWindow(value: unknown): QuotaWindow | null {
  if (!isRecord(value) || typeof value.window !== 'string') return null;
  if (value.window !== FULLEST && !WINDOW_RE.test(value.window)) return null;
  const used = value.used_percent;
  if (typeof used !== 'number' || !Number.isFinite(used) || used < 0) return null;
  const [ok, resetsAt] = maybe(value.resets_at);
  return ok ? { window: value.window, usedPercent: used, resetsAt } : null;
}

function factor(value: unknown): Factor | null {
  const window = quotaWindow(value);
  if (window === null || !isRecord(value) || !isPercent(value.free)) return null;
  if (typeof value.reset !== 'boolean' || typeof value.binds !== 'boolean') return null;
  return { ...window, free: value.free, reset: value.reset, binds: value.binds };
}

function figure(value: unknown): Figure | null | undefined {
  if (value === null) return null;
  if (!isRecord(value) || !isPercent(value.free_percent) || typeof value.usable !== 'boolean') return undefined;
  const [ok, at] = maybe(value.at);
  return ok ? { freePercent: value.free_percent, usable: value.usable, at } : undefined;
}

const VERDICTS: readonly string[] = ['verified', 'unverifiable'];
const STATES: readonly (string | null)[] = ['usable', 'exhausted', 'other', null];

const SOURCES: readonly Account['source'][] = ['record', 'operator', 'shared', 'program'];

/** The `program` of the second agent program's own login: its need (null: nothing), undefined when it is
 *  malformed (no object, or a need that is neither null nor one the hub names). */
function programNeed(value: unknown): Need | null | undefined {
  if (!isRecord(value) || !('need' in value)) return undefined;
  if (value.need === null) return null;
  return need(value.need) ?? undefined;
}

/** One subscription, null when it is malformed (a token file needs its entry, the second program's login its
 *  `program`, a record has neither). */
export function parseAccount(value: unknown): Account | null {
  if (!isRecord(value) || typeof value.key !== 'string' || value.key === '') return null;
  const { source, category, provider, verdict } = value;
  if (!SOURCES.includes(source as Account['source']) || !isCategory(category) || !isProvider(provider)) return null;
  if (typeof verdict !== 'string' || !VERDICTS.includes(verdict) || typeof value.unreadable !== 'boolean') return null;
  if (typeof value.by_file !== 'boolean') return null;
  if (!STATES.includes(value.state as string | null)) return null;
  const [measuredOk, measuredAt] = maybe(value.measured_at);
  const [releaseOk, release] = maybe(value.release);
  const found = figure(value.figure);
  if (!measuredOk || !releaseOk || found === undefined) return null;
  if (!Array.isArray(value.factors) || !Array.isArray(value.uncounted)) return null;
  const entry = source === 'operator' ? operatorSubscription(value.entry) : null;
  if (source === 'operator' ? entry === null || value.key !== `operator:${entry.label}` : value.entry !== undefined)
    return null;
  const wanted = source === 'program' ? programNeed(value.program) : null;
  if (wanted === undefined || (source !== 'program' && value.program !== undefined)) return null;
  const program =
    source === 'program'
      ? {
          key: value.key,
          provider,
          measuredAt,
          unreadable: value.unreadable,
          need: wanted,
          verified: verdict === 'verified',
        }
      : null;
  return {
    key: value.key,
    source: source as Account['source'],
    category,
    provider,
    verdict: verdict as Verdict,
    measuredAt,
    unreadable: value.unreadable,
    failure: failureOf(value.failure),
    state: value.state as Account['state'],
    release,
    figure: found,
    factors: orderedWindows(each(value.factors, factor)),
    uncounted: orderedWindows(each(value.uncounted, quotaWindow)),
    entry,
    program,
    byFile: value.by_file,
  };
}

function part(value: unknown): Part | null {
  if (!isRecord(value) || typeof value.key !== 'string') return null;
  const free = value.free_percent;
  const left = value.left === OLDER_FAILED ? 'failed' : value.left;
  if (left === null) return isPercent(free) ? { key: value.key, freePercent: free, left: null } : null;
  return LEFT_OUT.includes(left as LeftOut) && free === null
    ? { key: value.key, freePercent: null, left: left as LeftOut }
    : null;
}

function headline(value: unknown): Headline | null | undefined {
  if (value === null) return null;
  if (!isRecord(value) || !isPercent(value.free_percent) || !isCount(value.accounts) || value.accounts < 1)
    return undefined;
  const measuredAt = time(value.measured_at);
  return measuredAt === null ? undefined : { freePercent: value.free_percent, accounts: value.accounts, measuredAt };
}

/** The counts of `left_out` per reason: null when it is absent (an older hub) or malformed. */
function leftOut(value: unknown): Record<LeftOut, number> | null {
  if (!isRecord(value)) return null;
  const counts = { ...value, failed: value.failed ?? value[OLDER_FAILED] } as Readonly<Record<string, unknown>>;
  if (!LEFT_OUT.every((reason) => isCount(counts[reason]))) return null;
  return Object.fromEntries(LEFT_OUT.map((reason) => [reason, counts[reason]])) as Record<LeftOut, number>;
}

/** A count an older hub does not send: null then, and when it is malformed. */
const optionalCount = (value: unknown): number | null => (isCount(value) ? value : null);

/** The totals of a group or a section, null when they are malformed. */
export function parseTotals(value: unknown): Totals | null {
  if (!isRecord(value) || !Array.isArray(value.subscriptions)) return null;
  const found = headline(value.headline);
  const [releaseOk, nextRelease] = maybe(value.next_release);
  const counts = [value.unreadable, value.counted, value.view_only, value.unverifiable, value.usable];
  if (found === undefined || !releaseOk || !counts.every(isCount)) return null;
  const [unreadable, counted, viewOnly, notVerifiable, usable] = counts as number[];
  return {
    headline: found,
    unreadable: unreadable!,
    counted: counted!,
    viewOnly: viewOnly!,
    unverifiable: notVerifiable!,
    usable: usable!,
    nextRelease,
    total: optionalCount(value.total),
    asking: optionalCount(value.asking),
    leftOut: leftOut(value.left_out),
    parts: each(value.subscriptions, part),
  };
}

function group(value: unknown): Group | null {
  const totals = parseTotals(value);
  return totals === null || !isRecord(value) || !isProvider(value.provider)
    ? null
    : { ...totals, provider: value.provider };
}

function section(value: unknown): Section | null {
  const totals = parseTotals(value);
  if (totals === null || !isRecord(value) || !isCategory(value.category) || !Array.isArray(value.groups)) return null;
  const groups = each(value.groups, group);
  return groups.length === 0 ? null : { ...totals, category: value.category, groups };
}

/** The ranks of an order (`{key, rank}` per subscription): a malformed item is left out, a repeated key keeps its
 *  first rank. */
function ranks(value: unknown): Map<string, number> {
  const found = new Map<string, number>();
  for (const item of Array.isArray(value) ? value : unavailable()) {
    if (isRecord(item) && typeof item.key === 'string' && isCount(item.rank) && !found.has(item.key))
      found.set(item.key, item.rank);
  }
  return found;
}

/** A line's values, one per point (`length`), null when they are malformed. */
function values(value: unknown, length: number): (number | null)[] | null {
  if (!Array.isArray(value) || value.length !== length) return null;
  return value.every((found) => found === null || isPercent(found)) ? (value as (number | null)[]) : null;
}

function times(value: unknown): number[] {
  const found = (Array.isArray(value) ? value : unavailable()).map(time);
  return found.every((at) => at !== null) ? found : unavailable();
}

const MARKS: readonly number[] = [50, 75, 100];

function milestones(value: unknown): Milestone[] | null | undefined {
  if (value === null) return null;
  if (!Array.isArray(value) || value.length !== MARKS.length) return undefined;
  const found = value.map((item, index): Milestone | null => {
    const mark = MARKS[index]!;
    if (!isRecord(item) || item.mark !== mark) return null;
    const [ok, at] = maybe(item.at);
    return ok ? { mark, at } : null;
  });
  return found.every((item) => item !== null) ? found : undefined;
}

const isHeldReason = (value: unknown): value is HeldReason => HELD_REASONS.includes(value as HeldReason);

/** The `held` of a line: absent (an older hub) is none; a part that is not a known reason with a count is left out. */
function held(value: unknown): Held[] {
  if (!Array.isArray(value)) return [];
  return value.flatMap((item): Held[] =>
    isRecord(item) && isHeldReason(item.reason) && Number.isInteger(item.count) && (item.count as number) > 0
      ? [{ reason: item.reason, count: item.count as number }]
      : [],
  );
}

function preview(value: unknown): Preview {
  if (!isRecord(value)) return unavailable();
  const from = time(value.from);
  const to = time(value.to);
  const x = times(value.x);
  if (from === null || to === null) return unavailable();
  const lines = new Map<string, readonly (number | null)[]>();
  const marks = new Map<string, readonly Milestone[] | null>();
  const kept = new Map<string, readonly Held[]>();
  for (const line of Array.isArray(value.lines) ? value.lines : unavailable()) {
    if (!isRecord(line) || !isCategory(line.category) || !isProvider(line.provider)) continue;
    const found = values(line.values, x.length);
    const reached = milestones(line.milestones);
    if (found === null || reached === undefined) continue;
    lines.set(lineOf(line.category, line.provider), found);
    marks.set(lineOf(line.category, line.provider), reached);
    kept.set(lineOf(line.category, line.provider), held(line.held));
  }
  return { from, to, x, lines, milestones: marks, held: kept };
}

/** The course as chart data: x the start of each step in Unix seconds, a series per line (`lineOf`). */
function course(value: unknown): ChartData | null {
  if (value === null) return null;
  if (!isRecord(value)) return unavailable();
  const x = times(value.x);
  return {
    x: x.map((at) => at / 1000),
    series: each(value.lines, (line) => {
      if (!isRecord(line) || !isCategory(line.category) || !isProvider(line.provider)) return null;
      const found = values(line.values, x.length);
      return found === null ? null : { metric: lineOf(line.category, line.provider), values: found };
    }),
  };
}

function variant(value: unknown, page: CoursePage | null): Variant {
  if (!isRecord(value) || !isRecord(value.orders)) return unavailable();
  return {
    total: optionalCount(value.total),
    accounts: each(value.subscriptions, parseAccount),
    orders: { leastFree: ranks(value.orders.least_free), usableAgain: ranks(value.orders.usable_again) },
    sections: each(value.sections, section),
    preview: preview(value.preview),
    ahead: value.ahead === null ? null : preview(value.ahead),
    history: course(value.history),
    historyPage: page,
  };
}

/** The keys of `owner_requests`: null when it is absent (an older hub) or malformed (no list of texts, or a `count`
 *  that is not their number). */
function asking(value: unknown): string[] | null {
  if (!isRecord(value) || !Array.isArray(value.subscriptions) || value.count !== value.subscriptions.length)
    return null;
  const keys: unknown[] = value.subscriptions;
  return keys.every((key): key is string => typeof key === 'string') ? keys : null;
}

const count = (value: unknown): value is number => Number.isInteger(value) && (value as number) >= 0;

/** `history_page`: absent (no course, an older hub) is null; a malformed one makes the answer `unavailable`, so a
 *  course of only some pages is never taken for a complete one. */
function coursePage(value: unknown): CoursePage | null {
  if (value === undefined) return null;
  if (
    !isRecord(value) ||
    !(value.next === null || typeof value.next === 'string') ||
    !count(value.counted) ||
    !count(value.total) ||
    value.counted > value.total ||
    !(value.prepared === undefined || typeof value.prepared === 'boolean')
  )
    return unavailable();
  return { next: value.next, counted: value.counted, total: value.total, prepared: value.prepared !== false };
}

/** The answer of `GET /v1/me/subscriptions/summary` (module comment). */
export function parseSummary(body: unknown): Summary {
  const at = isRecord(body) ? time(body.at) : null;
  if (!isRecord(body) || at === null) return unavailable();
  const page = coursePage(body.history_page);
  const keys = asking(body.owner_requests);
  return {
    at,
    asking: keys,
    requests: keys === null ? null : (body.owner_requests as { readonly count: number }).count,
    general: body.general === null ? null : variant(body.general, page),
    fable: body.fable === null ? null : variant(body.fable, page),
    urgencyHolds: urgencyHolds(body.urgency_holds),
    coursePage: page,
  };
}

// --- what the page shows ---

/** One subscription of the page: what the browser knows of it (`row`: name, status, use, …) and the hub's figures. */
export interface Entry {
  readonly row: SubscriptionRow;
  readonly account: Account;
}

/** The row the summary itself names of `account`: a token file's from its entry (`operatorRow`), the second agent
 *  program's own login from its `program` (`programRow`); null for a record, whose row is the browser's, and for a
 *  login nobody can name (`missing`), which has no row. */
function summaryRow(account: Account): SubscriptionRow | null {
  const { entry, program } = account;
  if (entry !== null) return operatorRow(entry);
  return program === null || program.missing === true ? null : programRow(program);
}

/** `row` with the need of the refused reading the summary names (`Account.unreadable`) when the list names none: the
 *  list and the summary are two reads, and the provider may have refused the reading between them. One that does not
 *  verify stays as it is: the page says nothing else of it (ADR-082 section 9.14). */
function withRefusal(row: SubscriptionRow, { unreadable, measuredAt }: Account): SubscriptionRow {
  if (!unreadable || measuredAt === null || row.need !== null || unverifiable(row)) return row;
  const found = refusedNeed(measuredAt);
  return { ...row, need: found, status: needStatus(found) };
}

/** The subscriptions of `variant` joined with the rows of the page by key, in the hub's order: a token file is shown
 *  from its entry and the second agent program's own login from its `program` (`summaryRow`); a record the browser
 *  has not listed (yet) is left out until the next read. Every one with a refused reading has a need (`withRefusal`). */
export function entries(rows: readonly SubscriptionRow[], variant: Variant): Map<string, Entry> {
  const byKey = new Map(rows.map((row) => [row.key, row]));
  return new Map(
    variant.accounts.flatMap((account): [string, Entry][] => {
      const row = summaryRow(account) ?? byKey.get(account.key);
      return row === undefined ? [] : [[account.key, { row: withRefusal(row, account), account }]];
    }),
  );
}

/** The own records, the second agent program's own login and the token files of the summary (`summaryRow`, with the
 *  switch "Fable" off: the entries are the same in both variants): every subscription that may need its owner ("Needs
 *  your decision" of the home page). */
export function withFiles(rows: readonly SubscriptionRow[], summary: Summary | null): SubscriptionRow[] {
  const named = (summary?.general?.accounts ?? []).flatMap((account) => {
    const row = summaryRow(account);
    return row === null ? [] : [row];
  });
  return [...rows, ...named];
}

/** The orders of "Sort by" (2026-12-04): `name` alphabetical (the own subscription first, then by name, then by key:
 *  the names are sealed, so this order is the browser's), `least-free` and `usable-again` the hub's (`Orders`). */
export type SortOrder = 'name' | 'least-free' | 'usable-again';
export const SORT_ORDERS: readonly SortOrder[] = ['name', 'least-free', 'usable-again'];

/** The entries of `keys` in `order` (sorting only, nothing is left out): alphabetical (`byName`), or by the hub's rank
 *  and within one rank alphabetical; a key without a rank last (as `_order` of the tool, `agent_platform/subsummary.py`). */
export function sorted(
  found: ReadonlyMap<string, Entry>,
  keys: readonly string[],
  order: SortOrder,
  orders: Orders,
): Entry[] {
  const shown = keys.flatMap((key) => {
    const entry = found.get(key);
    return entry === undefined ? [] : [entry];
  });
  if (order === 'name') return shown.sort((a, b) => byName(a.row, b.row));
  const ranks = order === 'least-free' ? orders.leastFree : orders.usableAgain;
  const rank = (entry: Entry) => ranks.get(entry.row.key) ?? ranks.size;
  return shown.sort((a, b) => rank(a) - rank(b) || byName(a.row, b.row));
}

/** The time axis of a chart with `found` as its preview, in Unix seconds: as much before now as the preview lasts
 *  after it, so "now" is its middle (2026-12-04: "Wenn ich 24 Stunden auswähle, will ich 24 Stunden links, 24 Stunden
 *  rechts."). */
export const centred = (found: Preview): readonly [number, number] => [
  (2 * found.from - found.to) / 1000,
  found.to / 1000,
];

/** The course without its lead step (`leadRange`): the chart without a preview, exactly the steps of its range. */
export const withoutLead = (chart: ChartData): ChartData => ({
  x: chart.x.slice(1),
  series: chart.series.map((series) => ({ metric: series.metric, values: series.values.slice(1) })),
});

/** The chart of the course continued by the preview on the same time axis: its steps in the left half of the axis
 *  (`centred`: from now minus the length of the preview up to now) and the step before them that holds the left end
 *  (the chart draws it from there, cut at the end), then the points of the preview (x in Unix seconds), each series
 *  with the values of its line. */
export function withPreview(chart: ChartData, found: Preview): ChartData {
  const from = found.from / 1000;
  const [start] = centred(found);
  // the step that holds the left end starts at or before it; the steps after it start inside the left half
  const edge = chart.x.findLastIndex((x) => x <= start);
  const inside = chart.x.flatMap((x, index) => (x > start && x < from ? [index] : []));
  const past = edge < 0 ? inside : [edge, ...inside];
  return {
    x: [...past.map((index) => chart.x[index]!), ...found.x.map((at) => at / 1000)],
    series: chart.series.map((series) => ({
      metric: series.metric,
      values: [
        ...past.map((index) => series.values[index]!),
        ...(found.lines.get(series.metric) ?? found.x.map(() => null)),
      ],
    })),
  };
}
