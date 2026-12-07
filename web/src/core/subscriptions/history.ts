// The course of "net x% free" on "My subscriptions" (ADR-091 section 3c; 2026-12-02: the figure of each provider group
// as a chart over time, at the top of the page, above the categories "DFX Workspace" and "View only").
//
// The figure is the browser's (`sections`: per category and provider the mean of the one figure of its subscriptions,
// `accountFree`; ADR-091 section 3b – only the browser knows which rows are listed and which are only to look at). So
// the hub keeps no figure of its own but, per subscription and measurement, what it is computed from: the reading and
// the hub's states at that time (`GET /v1/me/subscriptions/history`, kept 90 days like the monitoring's rollups). Every
// point of the chart is computed here with the code of the page:
//
// - the ranges and steps (`HISTORY_RANGES`): 1 and 5 hours in 5-minute steps (the step of the hub's samples), 24 h in
//   5-minute steps, 7 days in 30 minutes, 30 days in 2 hours, 90 days in 6 hours (the steps of the monitoring's
//   rollups), the window aligned to the step (`historyWindow`) – the route takes `since`, `until` and `step`;
// - per step, every row of the page as it was then: the row as listed now (provider, name, use – so the category and
//   the provider follow the page) with its newest measurement up to the step's end (`sampleAt`, whatever its age, as
//   the page counts the newest reading of every subscription; the hub also gives the newest one before the range); a
//   subscription without one counts in no total, as on the page; a record's used-up state whose release has passed by
//   then is usable again (`stateAt`, as the page's list computes it at the time it is read);
// - a token file (only for the holder of the platform role `operator`, `operatorOrgs`) is a row of its own unless an
//   own record carries its name: then it is that record (its reading when the record has none of its own), as on the
//   page; with its entry as the hub computes it at that time (`entryAt`: the fullest window and the release for Fable
//   change when a window resets), and per step the newest read of the organizations, as the page keeps it;
// - the switch "Fable" (`forFable`) and the totals per category and provider (`sections`) are the page's, at the step's
//   end (now for the current step) – so the chart follows the switch exactly as the list does, and the hub stores no
//   second series;
// - a step in which no subscription of a line (its category and provider) was measured – none in the step and none at
//   most `STALE_MS` before its end, now for the current step (`measuredLines`) – is null: a gap, never a line over a
//   time in which nothing was measured.
//
// One line per category and provider the page lists (`lineOf`: `<category>:<provider>`), in the page's order.
import { operatorSubscription, type OperatorSubscription } from '../credentials/orgQuotas';
import { formatTime } from '../encoding/time';
import type { ChartData, Range } from '../monitoring/series';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';
import {
  type Category,
  categoryOf,
  forFable,
  operatorOrgs,
  operatorRow,
  type Reading,
  reading,
  sections,
  type SubscriptionRow,
  unloaded,
  unverifiable,
  type Usage,
  usage,
} from './subscriptions';

/** The key of a line of the chart: its category and provider. */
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

/** How old the newest measurement of a line may be at the end of a step for the step to have a point: two
 *  measurement rounds (the devices measure every 15 minutes), so a round that ends just after a step boundary or one
 *  missed report leaves no gap, and a time without any measurement is a gap after half an hour. A time window of its
 *  own: the hub's `stale_at` of a monitoring sample (`agent_hub.monitoring.read.stale_at`, 60 s after it) marks a
 *  live monitoring value as stale. */
export const STALE_MS = 30 * 60 * 1000;

/** One measurement of a subscription record: its time, its reading and the hub's states at that time. */
export interface RecordSample {
  readonly at: number;
  readonly reading: Reading;
  readonly usage: Usage;
  readonly fableUsage: Usage;
}

/** One measurement of a token file: its entry at its time and, as `GET /v1/orgs/{org}/quotas` computes the entry at
 *  the time of the request, the entry from each later reset of its windows on (`later`, oldest first). */
export interface FileSample {
  readonly at: number;
  readonly sub: OperatorSubscription;
  readonly later: readonly { readonly from: number; readonly sub: OperatorSubscription }[];
}

export interface History {
  readonly window: HistoryWindow;
  /** Per record ID its samples, oldest first. */
  readonly records: ReadonlyMap<string, readonly RecordSample[]>;
  /** Per label its samples (the newest of the granted organizations per step), oldest first. */
  readonly files: ReadonlyMap<string, readonly FileSample[]>;
}

const time = (value: unknown): number | null => {
  const parsed = typeof value === 'string' ? Date.parse(value) : NaN;
  return Number.isFinite(parsed) ? parsed : null;
};

function recordSample(value: unknown): RecordSample | null {
  if (!isRecord(value)) return null;
  const at = time(value.at);
  const read = reading(value.reading);
  const state = usage(value.state);
  const fable = usage(value.fable_state, true);
  return at === null || read === null || state === null || fable === null
    ? null
    : { at, reading: read, usage: state, fableUsage: fable };
}

function laterEntry(value: unknown): { readonly from: number; readonly sub: OperatorSubscription } | null {
  const from = isRecord(value) ? time(value.from) : null;
  const sub = isRecord(value) ? operatorSubscription(value.entry) : null;
  return from === null || sub === null ? null : { from, sub };
}

function fileSample(value: unknown): FileSample | null {
  if (!isRecord(value)) return null;
  const at = time(value.at);
  const sub = operatorSubscription(value.entry);
  const later = samplesOf(value.later, laterEntry).sort((a, b) => a.from - b.from);
  return at === null || sub === null ? null : { at, sub, later };
}

/** A token file's entry at `at`: the newest of its later entries from before `at`, else the one of its time. */
export const entryAt = (sample: FileSample, at: number): OperatorSubscription =>
  sample.later.filter((item) => item.from <= at).at(-1)?.sub ?? sample.sub;

/** The order of two samples of one label in a step, as the page keeps the newest read one: by the time of the read
 *  (a file never read last), then by the measurement. */
const readOrder = (sample: FileSample): readonly [number, number] => [sample.sub.fetchedAt ?? -1, sample.at];
const newer = (a: FileSample, b: FileSample | undefined): boolean => {
  if (b === undefined) return true;
  const [readA, atA] = readOrder(a);
  const [readB, atB] = readOrder(b);
  return readA !== readB ? readA > readB : atA > atB;
};

const samplesOf = <T>(value: unknown, parse: (item: unknown) => T | null): T[] =>
  Array.isArray(value) ? value.map(parse).filter((item) => item !== null) : [];

const stepOf = (window: HistoryWindow, at: number): number => Math.floor((at - window.from) / (window.step * 1000));

/**
 * The answer of `GET /v1/me/subscriptions/history` (module comment): a malformed answer is `unavailable`, a malformed
 * item or sample is left out. Token files only of `granted` organizations; per label and step the newest of them.
 */
export function parseHistory(body: unknown, window: HistoryWindow, granted: readonly string[]): History {
  if (!isRecord(body) || !Array.isArray(body.subscriptions) || !Array.isArray(body.operator)) {
    throw new HubError('unavailable', 200);
  }
  const records = new Map<string, RecordSample[]>();
  // the subscriptions of other owners the user's sessions may use count like the own records (ADR-703; none from an
  // older hub)
  for (const item of [...body.subscriptions, ...(Array.isArray(body.shared) ? body.shared : [])]) {
    if (!isRecord(item) || typeof item.id !== 'string' || records.has(item.id)) continue;
    records.set(
      item.id,
      samplesOf(item.samples, recordSample).sort((a, b) => a.at - b.at),
    );
  }
  const newest = new Map<string, Map<number, FileSample>>();
  for (const org of body.operator) {
    if (!isRecord(org) || typeof org.org_id !== 'string' || !granted.includes(org.org_id)) continue;
    for (const item of Array.isArray(org.subscriptions) ? org.subscriptions : []) {
      if (!isRecord(item) || typeof item.label !== 'string') continue;
      const steps = newest.get(item.label) ?? new Map<number, FileSample>();
      newest.set(item.label, steps);
      for (const sample of samplesOf(item.samples, fileSample)) {
        const step = stepOf(window, sample.at);
        if (newer(sample, steps.get(step))) steps.set(step, sample);
      }
    }
  }
  const files = new Map<string, FileSample[]>();
  for (const [label, steps] of newest)
    files.set(
      label,
      [...steps.values()].sort((a, b) => a.at - b.at),
    );
  return { window, records, files };
}

/** The `cursor` of the first page of a read (`agent_hub.subscriptions.history.FIRST`). */
export const FIRST_PAGE = 'start';

/** Pages of one read at most: a page of 4 MiB holds at least two records of below 2 MiB but the last, of the user's at
 *  most 200 own subscriptions and 100 shared ones (ADR-703), so at most 151 pages. */
export const MAX_PAGES = 256;

/** The target of the read of `window`, the page after `cursor` (the first page by default). */
export function historyTarget(window: HistoryWindow, cursor: string = FIRST_PAGE): string {
  const query = new URLSearchParams({
    since: formatTime(window.from),
    until: formatTime(window.to),
    step: String(window.step),
    cursor,
  });
  return `/v1/me/subscriptions/history?${query.toString()}`;
}

/** The `next_cursor` of a page, null on the last one (or when the page names none). */
const nextCursor = (page: unknown): unknown => (isRecord(page) ? (page.next_cursor ?? null) : null);

/**
 * The course of `range` up to `now` (module comment), read page by page (2026-12-04: with up to 200 subscriptions per
 * user one answer would be tens of MiB): the own records and those of `shared` (ADR-703) of every page, the token
 * files of the first. Cursors that do not grow, more than `MAX_PAGES` pages or a malformed page make the read
 * `unavailable`.
 */
export async function loadHistory(context: RequestsContext, range: HistoryRange, now: number): Promise<History> {
  const window = historyWindow(range, now);
  const first = await context.client.request('GET', historyTarget(window));
  const pages = [first];
  let previous = '';
  for (let cursor = nextCursor(first); cursor !== null; cursor = nextCursor(pages.at(-1))) {
    if (typeof cursor !== 'string' || cursor <= previous || pages.length >= MAX_PAGES) {
      throw new HubError('unavailable', 200);
    }
    pages.push(await context.client.request('GET', historyTarget(window, cursor)));
    previous = cursor;
  }
  if (!pages.every((page) => isRecord(page) && Array.isArray(page.subscriptions)))
    throw new HubError('unavailable', 200);
  const subscriptions = pages.flatMap((page) => (page as { readonly subscriptions: unknown[] }).subscriptions);
  // the records of `shared` (ADR-703) of every page: the hub cuts them together with the own ones by ID
  const shared = pages.flatMap((page) => {
    const found = (page as { readonly shared?: unknown }).shared;
    return Array.isArray(found) ? (found as unknown[]) : [];
  });
  return parseHistory({ ...(first as object), subscriptions, shared }, window, operatorOrgs(context));
}

/** The newest sample before `end`, whatever its age (the page counts the newest reading of every subscription); null
 *  without one. `samples` oldest first. */
export function sampleAt<T extends { readonly at: number }>(samples: readonly T[], end: number): T | null {
  let found: T | null = null;
  for (const sample of samples) {
    if (sample.at >= end) break;
    found = sample;
  }
  return found;
}

/** A sample that lies in the step `[start, end)` or is at most `STALE_MS` old at its end: the subscription was being
 *  measured then. */
export const fresh = (sample: { readonly at: number } | null, start: number, end: number): boolean =>
  sample !== null && (sample.at >= start || end - sample.at <= STALE_MS);

/** The hub's state of a record at `at`: a used-up one whose release has passed by then is usable again, as `GET
 *  /v1/me/subscriptions` computes it at the time of the request (its release is the latest reset or limit end; an
 *  unknown release stays used up). */
export function stateAt(usage: Usage | null, at: number): Usage | null {
  return usage?.state === 'exhausted' && usage.release !== null && usage.release <= at
    ? { state: 'usable', binding: null, release: null }
    : usage;
}

/** A row as it was measured by `sample` at `at` (null: not measured then – it counts in no total): a record with its
 *  states at `at` (`stateAt`), a token file with its entry at `at` (`entryAt`: the hub's entry as computed then; its
 *  state is that of its snapshot, as the page shows it). */
function measured(row: SubscriptionRow, sample: RecordSample | FileSample | null, at: number): SubscriptionRow {
  if (sample === null) return { ...row, reading: null, usage: null, fableUsage: null, fableWindows: null };
  if ('sub' in sample) {
    const file = operatorRow(entryAt(sample, at));
    return {
      ...row,
      reading: file.reading,
      usage: file.usage,
      fableUsage: file.fableUsage,
      fableWindows: file.fableWindows,
    };
  }
  return {
    ...row,
    reading: sample.reading,
    usage: stateAt(sample.usage, at),
    fableUsage: stateAt(sample.fableUsage, at),
    fableWindows: null,
  };
}

/** The newest measurement of a row of the page before `end` (module comment). */
function sampleOf(history: History, row: SubscriptionRow, end: number): RecordSample | FileSample | null {
  if (row.source === 'operator') return fileAt(history.files.get(row.key.slice('operator:'.length)) ?? [], end);
  const own = sampleAt(history.records.get(row.key) ?? [], end);
  // a token file named like the record is that subscription: its reading when the record has none of its own
  return own ?? (row.name === null ? null : fileByName(history, row.name, end));
}

/** The newest read sample of a token file before `end`, a sample of a device that never read it only without one:
 *  the page keeps the newest read of a label, whatever came after it. */
const fileAt = (samples: readonly FileSample[], end: number): FileSample | null =>
  sampleAt(
    samples.filter((sample) => sample.sub.fetchedAt !== null),
    end,
  ) ?? sampleAt(samples, end);

function fileByName(history: History, name: string, end: number): FileSample | null {
  for (const [label, samples] of history.files) {
    if (label.toLowerCase() === name.toLowerCase()) return fileAt(samples, end);
  }
  return null;
}

/** Every row of the page as it was at `at`: with its newest measurement before it (module comment). A record the
 *  browser could not load now keeps its reading but no use, as on the page (`unloaded`, ADR-082 section 9.14). */
export function rowsAt(history: History, rows: readonly SubscriptionRow[], at: number): SubscriptionRow[] {
  return rows.map((row) => {
    const found = measured(row, sampleOf(history, row, at), at);
    return unloaded(row) ? { ...found, usage: null, fableUsage: null, fableWindows: null } : found;
  });
}

/** A measurement: a token file's sample of a device that never read the file is none (it adds no figure). */
const measurement = (sample: RecordSample | FileSample | null): RecordSample | FileSample | null =>
  sample !== null && 'sub' in sample && sample.sub.fetchedAt === null ? null : sample;

/** The lines (`lineOf`) with a subscription measured in the step `[start, end)` or at most `STALE_MS` before `end`
 *  (the step's end, or now for the step that holds now): the others have a gap there, as in the CLI. */
export function measuredLines(
  history: History,
  rows: readonly SubscriptionRow[],
  start: number,
  end: number,
): Set<string> {
  return new Set(
    rows
      .filter((row) => fresh(measurement(sampleOf(history, row, end)), start, end))
      .map((row) => lineOf(categoryOf(row), row.provider)),
  );
}

/** The totals of the page per line (`sections`: per category and provider) at `now`; also the value of the preview
 *  (`preview.ts`). */
export function lineTotals(rows: readonly SubscriptionRow[], now: number): Map<string, number | null> {
  return new Map(
    sections(rows, now).flatMap((section) =>
      section.groups.map((group) => [lineOf(section.category, group.provider), group.headline?.freePercent ?? null]),
    ),
  );
}

/** The chart data: per step (x: its start in Unix seconds) the total of every category and provider the page lists
 *  (`series`: one per line, `metric` its key `lineOf`), null for a step without a measurement (module comment). */
export function historyChart(
  history: History,
  rows: readonly SubscriptionRow[],
  fable: boolean,
  now: number,
): ChartData {
  // a record that does not verify counts in no total and measures no line (ADR-082 section 9.14), as in the CLI
  const counted = rows.filter((row) => !unverifiable(row));
  const lines = [...lineTotals(counted, now).keys()];
  const { from, to, step } = history.window;
  const x: number[] = [];
  const values = lines.map((): (number | null)[] => []);
  for (let start = from; start < to; start += step * 1000) {
    // the step that holds now ends in the future: it is computed, and its age measured, at now
    const at = Math.min(start + step * 1000, now);
    const totals = lineTotals(forFable(rowsAt(history, counted, at), fable), at);
    const measuring = measuredLines(history, counted, start, at);
    x.push(start / 1000);
    // the totals name every line of the rows (`sections` over the same rows)
    lines.forEach((line, index) => values[index]!.push(measuring.has(line) ? totals.get(line)! : null));
  }
  return { x, series: lines.map((line, index) => ({ metric: line, values: values[index]! })) };
}
