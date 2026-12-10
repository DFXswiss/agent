// Slice `monitoring` (06-web.md section 9.1, 08-monitoring.md section 6): the overview per org (each session with the
// VM its row names, `vm_id`) and the series of the open charts.
// Live: the `metrics` frames of the active org's channel (only while a monitoring view is open, `monitoring=1`) replace
// the newest sample of the entities they name if they are newer; a sample of an entity the overview does not list marks
// the overview for a reload (a new VM or session), which the screen does at most every `RELOAD_MS` – an entity that a
// reload still does not list (the hub samples more than the overview shows, e.g. a deleted VM) is not asked for again.
// A read keeps the samples the previous overview knew (`carryOver`); only the newest of overlapping reads is applied.
// `session` frames update the VM of a listed session (`withSessionVm`). The memory timeline of an ended job (a test
// run's or a work VM job's) is read into `jobs` only when the user opens it (`loadJob` of `core/monitoring/job.ts`,
// which loads with the timeline panel, not with the first load of the app: 06-web.md section 12.2).
import type { TasksContext } from '../../tasks/pull';
import { sendErrorCode } from '../../tasks/send';
import { isRecord } from '../../registry';
import type { JobTimeline } from '../../monitoring/job';
import {
  applySamples,
  carryOver,
  frameSamples,
  lists,
  type Overview,
  parseOverview,
  withSessionVm,
} from '../../monitoring/overview';
import {
  type ChartData,
  chartData,
  type ChartSpec,
  parseSeries,
  type Point,
  type SeriesRequest,
  seriesKey,
  seriesTarget,
  type HubWindow,
} from '../../monitoring/series';
import type { Selector, Slice, Store } from '../store';

export type MonitoringContext = Pick<TasksContext, 'store' | 'client' | 'now'>;

/**
 * The overview is read again at most this often for entities it does not list yet; "Who started whom" reads its tree
 * again on the same window for sessions of tasks it does not list yet (ADR-715).
 */
export const RELOAD_MS = 15_000;

export type LoadStatus = 'loading' | 'ready' | 'error';

export interface OrgMonitoring {
  readonly status: LoadStatus;
  readonly code: string | null;
  readonly overview: Overview | null;
  /** When the overview was last read (client clock), null before. */
  readonly loadedAt: number | null;
  /** A live sample named an entity the overview does not list (`pending` is not empty). */
  readonly unknown: boolean;
  /** Keys (`<kind> <id>`) of such entities since the last read. */
  readonly pending: readonly string[];
  /** Keys a read did not list although a sample had named them: not asked for again. */
  readonly skip: readonly string[];
}

export interface SeriesEntry {
  readonly status: LoadStatus;
  readonly code: string | null;
  readonly points: readonly Point[];
  /** The window the hub answered (null before its answer). */
  readonly window: HubWindow | null;
}

/** `missing`: the hub has no memory timeline of the job (`404 not_found`). */
export type JobStatus = LoadStatus | 'missing';

export interface JobEntry {
  readonly status: JobStatus;
  readonly code: string | null;
  readonly timeline: JobTimeline | null;
}

export interface MonitoringState {
  readonly orgs: Readonly<Record<string, OrgMonitoring>>;
  readonly series: Readonly<Record<string, SeriesEntry>>;
  /** Job ID (`tr-…`, `j-…`) → its memory timeline, read when the user opens it; an ended job's timeline stays. */
  readonly jobs: Readonly<Record<string, JobEntry>>;
}

declare module '../store' {
  interface StoreState {
    monitoring: MonitoringState;
  }
}

export const slice: Slice<'monitoring'> = {
  name: 'monitoring',
  initial: () => ({ orgs: {}, series: {}, jobs: {} }),
};

const EMPTY: OrgMonitoring = {
  status: 'loading',
  code: null,
  overview: null,
  loadedAt: null,
  unknown: false,
  pending: [],
  skip: [],
};

/** The number of the newest overview read per store and org (only its answer is applied). */
const reads = new WeakMap<Store, Map<string, number>>();

export const orgMonitoring = (state: MonitoringState, org: string): OrgMonitoring => state.orgs[org] ?? EMPTY;

function setOrg(store: Store, org: string, change: (previous: OrgMonitoring) => OrgMonitoring): void {
  store.update('monitoring', (state) => {
    const previous = orgMonitoring(state, org);
    const next = change(previous);
    return next === previous ? state : { ...state, orgs: { ...state.orgs, [org]: next } };
  });
}

/** Reads the overview of `org` (`GET /v1/monitoring/overview`); the previous one stays visible while loading. */
export async function loadOverview(context: MonitoringContext, org: string): Promise<void> {
  const { store } = context;
  const generation = store.generation;
  const numbers = reads.get(store) ?? new Map<string, number>();
  reads.set(store, numbers);
  const number = (numbers.get(org) ?? 0) + 1;
  numbers.set(org, number);
  const asked = orgMonitoring(store.getState().monitoring, org).pending;
  const current = () => store.generation === generation && numbers.get(org) === number;
  setOrg(store, org, (previous) => ({ ...previous, status: previous.overview === null ? 'loading' : 'ready' }));
  try {
    const body = await context.client.request('GET', `/v1/monitoring/overview?org=${encodeURIComponent(org)}`);
    const read = parseOverview(body);
    if (!current()) return;
    setOrg(store, org, (previous) => {
      const overview = carryOver(previous.overview, read);
      const skip = [...new Set([...previous.skip, ...asked])].filter((key) => !lists(overview, key));
      const pending = previous.pending.filter((key) => !asked.includes(key) && !lists(overview, key));
      return {
        status: 'ready',
        code: null,
        overview,
        loadedAt: context.now(),
        unknown: pending.length > 0,
        pending,
        skip,
      };
    });
  } catch (error) {
    if (!current()) return;
    setOrg(store, org, (previous) => ({ ...previous, status: 'error', code: sendErrorCode(error) }));
  }
}

/** The series reads in flight per store and key (a second load of a key waits for the first). */
const loading = new WeakMap<Store, Map<string, Promise<void>>>();

/**
 * Reads one series (`GET /v1/monitoring/series`) into the slice under `seriesKey(request)`: by its range, or with
 * `window` (a further metric of a chart, `loadChart`). A key that is loaded already is read again only with `again`
 * (an open chart's re-read, `CHART_POLL_MS`: a range relative to now moves on, owner rule 2026-12-10) - the loaded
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

/** How often an open chart reads its series again: its range is relative to now (the monitoring overview's
 *  interval). */
export const CHART_POLL_MS = 60_000;

const pageVisible = (): boolean => globalThis.document?.visibilityState !== 'hidden';

/** Reads the open `charts` again every `CHART_POLL_MS` while the page is `visible` (owner rule 2026-12-10: a chart
 *  never stays at the time it opened); returns the stop. */
export function pollCharts(
  context: MonitoringContext,
  charts: readonly (readonly SeriesRequest[])[],
  visible: () => boolean = pageVisible,
): () => void {
  const timer = setInterval(() => {
    if (!visible()) return;
    for (const requests of charts) void loadChart(context, requests, true);
  }, CHART_POLL_MS);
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

export const frames = {
  /** `{samples:[{entity_kind, entity_id, sample}]}`: newer samples into the overview of the active org. */
  metrics: (store: Store, data: unknown) => {
    const org = store.getState().session.activeOrg;
    const samples = frameSamples(data);
    if (org === null || samples.length === 0) return;
    setOrg(store, org, (entry) => {
      if (entry.overview === null) return entry;
      const applied = applySamples(entry.overview, samples);
      const added = applied.unknown.filter((key) => !entry.skip.includes(key) && !entry.pending.includes(key));
      if (applied.overview === entry.overview && added.length === 0) return entry;
      const pending = [...entry.pending, ...new Set(added)];
      return { ...entry, overview: applied.overview, pending, unknown: pending.length > 0 };
    });
  },
  /** A session row after a change: the VM of that session in the overview of the active org. */
  session: (store: Store, data: unknown) => {
    const org = store.getState().session.activeOrg;
    if (org === null || !isRecord(data) || !isRecord(data.session)) return;
    const { session_id: session, vm_id: vm } = data.session;
    if (typeof session !== 'string') return;
    setOrg(store, org, (entry) => {
      if (entry.overview === null) return entry;
      const overview = withSessionVm(entry.overview, session, typeof vm === 'string' ? vm : null);
      return overview === entry.overview ? entry : { ...entry, overview };
    });
  },
};
