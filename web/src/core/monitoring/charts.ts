// The series of the open charts of a device, VM or work VM (08-monitoring.md section 6): read into the slice
// `monitoring` (`series`) by range, re-read while open, dropped when closed, and the state of one chart from them.
//
// The module loads with the charts (`ui/screens/monitoring/EntityCharts.tsx`), not with the first load of the app
// (06-web.md section 12.2), like `loadJob` of `job.ts`: the slice keeps only its state and the live frames.
import type { Selector, Store } from '../store/store';
import type { LoadStatus, MonitoringContext, SeriesEntry } from '../store/slices/monitoring';
import { sendErrorCode } from '../tasks/send';
import {
  type ChartData,
  chartData,
  type ChartSpec,
  parseSeries,
  type SeriesRequest,
  seriesKey,
  seriesTarget,
  type HubWindow,
} from './series';

/** The series reads in flight per store and key (a second load of a key waits for the first). */
const loading = new WeakMap<Store, Map<string, Promise<void>>>();

/**
 * Reads one series (`GET /v1/monitoring/series`) into the slice under `seriesKey(request)`: by its range, or with
 * `window` (a further metric of a chart, `loadChart`). A key that is loaded already is read again only with `again`
 * (an open chart's re-read, `pollCharts`: a range relative to now moves on, owner rule 2026-12-10) - the loaded
 * points stay shown until the answer replaces them, a failed re-read shows its failure; one that is loading is waited
 * for.
 */
export function loadSeries(
  context: MonitoringContext,
  request: SeriesRequest,
  window: HubWindow | null = null,
  again = false,
): Promise<void> {
  const { store } = context;
  const key = seriesKey(request);
  const reading = loading.get(store) ?? new Map<string, Promise<void>>();
  loading.set(store, reading);
  const previous = store.getState().monitoring.series[key];
  if (previous?.status === 'ready' && !again) return Promise.resolve();
  // an entry is `loading` only while its read is in flight (the read ends with `ready`, `error` or no entry); a re-read
  // in flight is waited for as well
  if (previous?.status === 'loading') return reading.get(key)!;
  const running = reading.get(key);
  if (previous?.status === 'ready' && running !== undefined) return running;
  const generation = store.generation;
  const put = (entry: SeriesEntry) =>
    store.update('monitoring', (state) => ({ ...state, series: { ...state.series, [key]: entry } }));
  // a re-read keeps the loaded points shown until its answer
  const pending: SeriesEntry =
    previous?.status === 'ready' ? previous : { status: 'loading', code: null, points: [], window: null };
  if (pending !== previous) put(pending);
  // a chart that closed meanwhile dropped its entry (and one that opened again made a new one): the answer is not stored
  const wanted = () => store.generation === generation && store.getState().monitoring.series[key] === pending;
  const run = async (): Promise<void> => {
    try {
      const answer = parseSeries(await context.client.request('GET', seriesTarget(request, window)));
      if (wanted()) put({ status: 'ready', code: null, points: answer.points, window: answer.window });
    } catch (error) {
      if (wanted()) put({ status: 'error', code: sendErrorCode(error), points: [], window: null });
    }
  };
  const read: Promise<void> = run().finally(() => {
    if (reading.get(key) === read) reading.delete(key);
  });
  reading.set(key, read);
  return read;
}

/**
 * Reads the series of one chart (one request per metric, same range): the first by its range, every further one with
 * the window the hub answered for the first, so all metrics of the chart have the same buckets (a range read at a step
 * boundary would otherwise answer the next window for one of them). Without the first series none of the others.
 * `again`: an open chart's re-read (`loadSeries`).
 */
export async function loadChart(
  context: MonitoringContext,
  requests: readonly SeriesRequest[],
  again = false,
): Promise<void> {
  const [first, ...rest] = requests;
  if (first === undefined) return;
  await loadSeries(context, first, null, again);
  const entry = context.store.getState().monitoring.series[seriesKey(first)];
  if (entry?.status !== 'ready') return;
  await Promise.all(rest.map((request) => loadSeries(context, request, entry.window, again)));
}

const pageVisible = (): boolean => globalThis.document?.visibilityState !== 'hidden';

/** Reads the open `charts` again every `every` ms - the interval of the monitoring overview (`POLL_MS` of
 *  `ui/screens/monitoring/view.tsx`): a chart's range is relative to now - while the page is `visible` (owner rule
 *  2026-12-10: a chart never stays at the time it opened); returns the stop. */
export function pollCharts(
  context: MonitoringContext,
  charts: readonly (readonly SeriesRequest[])[],
  every: number,
  visible: () => boolean = pageVisible,
): () => void {
  const timer = setInterval(() => {
    if (!visible()) return;
    for (const requests of charts) void loadChart(context, requests, true);
  }, every);
  return () => clearInterval(timer);
}

/** Drops the series under `keys` (a chart panel closed or moved to another window). */
export function dropSeries(store: Store, keys: Iterable<string>): void {
  const gone = new Set(keys);
  store.update('monitoring', (state) => {
    const kept = Object.entries(state.series).filter(([key]) => !gone.has(key));
    return kept.length === Object.keys(state.series).length ? state : { ...state, series: Object.fromEntries(kept) };
  });
}

export interface ChartView {
  readonly status: LoadStatus;
  /** The code of the first failed series. */
  readonly code: string | null;
  /** The chart data once every series is loaded. */
  readonly data: ChartData | null;
  /** The window the hub answered for the chart's first series (null until it is loaded). */
  readonly window: HubWindow | null;
}

/**
 * The state of one chart (`spec`, one request per metric): loading until every series is loaded, the first failure,
 * or the aligned data. The selector returns the same object while the series entries stay the same.
 */
export function selectChart(spec: ChartSpec, requests: readonly SeriesRequest[]): Selector<ChartView> {
  let last: { readonly entries: readonly (SeriesEntry | undefined)[]; readonly view: ChartView } | null = null;
  return (state) => {
    const entries = requests.map((request) => state.monitoring.series[seriesKey(request)]);
    if (last !== null && entries.every((entry, index) => entry === last!.entries[index])) return last.view;
    const failed = entries.find((entry) => entry?.status === 'error');
    const ready = entries.every((entry) => entry?.status === 'ready');
    const points = Object.fromEntries(requests.map((request, index) => [request.metric, entries[index]?.points ?? []]));
    const view: ChartView = failed
      ? { status: 'error', code: failed.code, data: null, window: null }
      : ready
        ? { status: 'ready', code: null, data: chartData(spec, points), window: entries[0]!.window }
        : { status: 'loading', code: null, data: null, window: null };
    last = { entries, view };
    return view;
  };
}
