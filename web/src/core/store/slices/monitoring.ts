// Slice `monitoring` (06-web.md section 9.1, 08-monitoring.md section 6): the overview per org (each session with the
// VM its row names, `vm_id`) and the series of the open charts.
// Live: the `metrics` frames of the active org's channel (only while a monitoring view is open, `monitoring=1`) replace
// the newest sample of the entities they name if they are newer; a sample of an entity the overview does not list marks
// the overview for a reload (a new VM or session), which the screen does at most every `RELOAD_MS` – an entity that a
// reload still does not list (the hub samples more than the overview shows, e.g. a deleted VM) is not asked for again.
// A read keeps the samples the previous overview knew (`carryOver`); only the newest of overlapping reads is applied.
// `session` frames update the VM of a listed session (`withSessionVm`), also in the answer of a read that was under way
// when they came (`OverviewRead`). The memory timeline of an ended job (a test
// run's or a work VM job's) is read into `jobs` only when the user opens it (`loadJob` of `core/monitoring/job.ts`,
// which loads with the timeline panel, not with the first load of the app: 06-web.md section 12.2); the series of the
// open charts likewise (`loadChart`, `pollCharts`, `dropSeries` and `selectChart` of `core/monitoring/charts.ts`, which
// load with the charts).
import type { TasksContext } from '../../tasks/pull';
import { sendErrorCode } from '../../tasks/send';
import { isRecord } from '../../registry';
import type { JobTimeline } from '../../monitoring/job';
import {
  applySamples,
  carryOver,
  carrySamples,
  type Entities,
  frameSamples,
  lists,
  type Overview,
  parseOverview,
  withSessionVm,
} from '../../monitoring/overview';
import type { Point, HubWindow } from '../../monitoring/series';
import type { Slice, Store } from '../store';
import { frameOrg } from './session';
import { correctionOf, isSessionRow, isTransition, staleSession } from './tasks';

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
  /** What the open page of the unassigned entries or the open detail of a device has loaded, which read no whole
   *  overview; null while both are closed. */
  readonly shown: { readonly org: string; readonly entities: Entities } | null;
}

declare module '../store' {
  interface StoreState {
    monitoring: MonitoringState;
  }
}

export const slice: Slice<'monitoring'> = {
  name: 'monitoring',
  initial: () => ({ orgs: {}, series: {}, jobs: {}, shown: null }),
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

/** An overview read under way. `vms`: the VM each `session` frame named since it was asked, by session: the hub may have
 *  read its answer before the change, so these go before what the answer says. */
interface OverviewRead {
  readonly vms: Map<string, string | null>;
}

/** The newest overview read under way per store and org (only its answer is applied). */
const reads = new WeakMap<Store, Map<string, OverviewRead>>();

/** After `hello` and `resync` a later change may be among the frames that were lost, and only an answer may know it. */
function forgetVms(store: Store): void {
  for (const read of reads.get(store)?.values() ?? []) read.vms.clear();
}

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
  const open = reads.get(store) ?? new Map<string, OverviewRead>();
  reads.set(store, open);
  const own: OverviewRead = { vms: new Map() };
  open.set(org, own);
  const asked = orgMonitoring(store.getState().monitoring, org).pending;
  /** Ends this read; false when a newer one took its place or the person signed out. */
  const ended = () => open.get(org) === own && open.delete(org) && store.generation === generation;
  setOrg(store, org, (previous) => ({ ...previous, status: previous.overview === null ? 'loading' : 'ready' }));
  try {
    const body = await context.client.request('GET', `/v1/monitoring/overview?org=${encodeURIComponent(org)}`);
    const answer = parseOverview(body);
    if (!ended()) return;
    const read = [...own.vms].reduce((overview, [session, vm]) => withSessionVm(overview, session, vm), answer);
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
    if (!ended()) return;
    setOrg(store, org, (previous) => ({ ...previous, status: 'error', code: sendErrorCode(error) }));
  }
}

/** What the open page of the unassigned entries of `org`, or the open detail of a device, has loaded (null: nothing, or
 *  it is closed), so the `metrics` frames reach it; the newer live samples of the entities before stay. */
export function showEntities(store: Store, org: string, entities: Entities | null): void {
  store.update('monitoring', (state) => {
    const before = state.shown;
    if (entities === null) return before === null ? state : { ...state, shown: null };
    const next = before?.org === org ? carrySamples(before.entities, entities) : entities;
    return { ...state, shown: { org, entities: next } };
  });
}

export const frames = {
  hello: forgetVms,
  resync: forgetVms,
  /** `{samples:[{entity_kind, entity_id, sample}]}`: newer samples into the overview of the channel's org (`frameOrg`)
   *  and what the open page of the unassigned entries or the open detail of a device has loaded (`shown`). */
  metrics: (store: Store, data: unknown) => {
    const org = frameOrg(store.getState());
    const samples = frameSamples(data);
    if (org === null || samples.length === 0) return;
    store.update('monitoring', (state) => {
      const { shown } = state;
      if (shown?.org !== org) return state;
      const { overview: entities } = applySamples(shown.entities, samples);
      return entities === shown.entities ? state : { ...state, shown: { org, entities } };
    });
    setOrg(store, org, (entry) => {
      if (entry.overview === null) return entry;
      const applied = applySamples(entry.overview, samples);
      const added = applied.unknown.filter((key) => !entry.skip.includes(key) && !entry.pending.includes(key));
      if (applied.overview === entry.overview && added.length === 0) return entry;
      const pending = [...entry.pending, ...new Set(added)];
      return { ...entry, overview: applied.overview, pending, unknown: pending.length > 0 };
    });
  },
  /** A session row after a change: the VM of that session in the overview of the channel's org (`frameOrg`). A row
   *  without a VM, and one older than the slice `tasks` knows (`staleSession`), leaves the VM as it is: the frame of a
   *  step may arrive after the one that named its VM. */
  session: (store: Store, data: unknown) => {
    const org = frameOrg(store.getState());
    if (org === null || !isRecord(data) || !isRecord(data.session)) return;
    const { session_id: session, vm_id: vm } = data.session;
    if (typeof session !== 'string' || vm === null) return;
    const known = store.getState().tasks.sessions[session];
    const transitions = isTransition(data.transition) ? [data.transition] : [];
    if (isSessionRow(data.session) && staleSession(known, data.session, transitions, correctionOf(data))) return;
    const named = typeof vm === 'string' ? vm : null;
    reads.get(store)?.get(org)?.vms.set(session, named);
    setOrg(store, org, (entry) => {
      if (entry.overview === null) return entry;
      const overview = withSessionVm(entry.overview, session, named);
      return overview === entry.overview ? entry : { ...entry, overview };
    });
  },
};
