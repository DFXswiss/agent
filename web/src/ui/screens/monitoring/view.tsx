// What the monitoring page (`MonitoringScreen`, its warnings) and the list of a device's VMs
// (`devices/DeviceVmsScreen.tsx`) share (06-web.md sections 7.3 and 9.1, ADR-760): the overview with its live frames and reads and the notes of a cut
// or failed overview; and, with the page of the unassigned entries (`UnassignedScreen`) and the detail of a device
// (`devices/useDeviceDetail.ts`), which read their own pages, what the rows are built from (titles, names, open nodes,
// staleness; `tree.ts`).
//
// Live: while a page is open the org's channel carries `metrics` frames (`AppSession.watchMonitoring`); values are
// greyed with their age once the client clock is past the hub's `stale_at` of their sample (counted every second). The
// overview is read again every `POLL_MS` and when a live sample names an entity it does not list yet (at most every
// `RELOAD_MS`).
//
// Volume (ADR-086 sections 1 and 2): the tree is flattened into rows (`tree.ts`, memoized on the overview, the open
// nodes, the names and the titles); rows are memoized on their content. The ages count in their own cells (one shared
// second clock); the tree itself is rebuilt only when an entity turns stale. The task titles come from one selector for
// the whole list. A hub that cuts the overview at 2 000 sessions says so with `sessions_total`/`truncated`, one that
// cuts the devices at 10 000 with `devices_truncated`.
import '../../../core/i18n/lazy/monitoring';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { useParams } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import {
  buildTree,
  type Entities,
  type MonitoredSession,
  type Overview,
  type Tree,
} from '../../../core/monitoring/overview';
import { loadOverview, type OrgMonitoring, orgMonitoring, RELOAD_MS } from '../../../core/store/slices/monitoring';
import type { Selector, StoreState } from '../../../core/store/store';
import { selectTitle } from '../../../core/tasks/directory';
import { keyedTitle } from '../../../core/work/label';
import { titles as pullTitles } from '../../../core/tasks/list';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { useWorkTasksOf } from '../../work/hooks';
import { useDirectory, useOrgView } from '../tasks/hooks';
import type { TreeActions } from './rows';
import { nextStaleAt, type TreeInput } from './tree';

/** The overview is read again this often (new devices, VMs, sessions and presence). */
export const POLL_MS = 60_000;

/** Task ID → verified title of the overview's sessions - while work management is on with the task's key (or handle)
 *  before it (ADR-906 section 2; WM-06) -: one selector for the whole list, stable while unchanged. */
export function selectTitles(sessions: readonly MonitoredSession[]): Selector<ReadonlyMap<string, string>> {
  let events: StoreState['events'] | null = null;
  let rows: StoreState['tasks']['tasks'] | null = null;
  let config: StoreState['config'] | undefined;
  let orgs: StoreState['orgs'] | null = null;
  let last: ReadonlyMap<string, string> = new Map();
  return (state) => {
    // the keys depend on the switch and on the organizations' logs (who can open the sealed names) as well
    if (state.events === events && state.tasks.tasks === rows && state.config === config && state.orgs === orgs)
      return last;
    events = state.events;
    rows = state.tasks.tasks;
    config = state.config;
    orgs = state.orgs;
    const next = new Map<string, string>();
    for (const item of sessions) {
      const title = selectTitle(item.wg_id, item.task_id, null)(state);
      if (title.status === 'verified') next.set(item.task_id, keyedTitle(state, item.task_id, title.text));
    }
    if (next.size !== last.size || [...next].some(([task, text]) => last.get(task) !== text)) last = next;
    return last;
  };
}

const NO_SESSIONS: readonly MonitoredSession[] = [];

/**
 * The time the tree's staleness is computed at: moves on when the next fresh entity turns stale (a timer), not every
 * second; an entity already stale at the shown time is caught at once.
 */
function useStaleNow(overview: Entities | null): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (overview === null) return;
    const at = nextStaleAt([...overview.devices, ...overview.vms, ...overview.sessions, ...overview.workvms], now);
    if (at === null) return;
    const timer = setTimeout(() => setNow(Math.max(at, Date.now())), Math.max(0, at - Date.now()));
    return () => clearTimeout(timer);
  }, [overview, now]);
  return now;
}

/** Live `metrics` frames and the overview reads while a page is open (module comment). */
function useLive(org: string): void {
  const { app } = useAppEnv();
  const unknown = useStore((state) => orgMonitoring(state.monitoring, org).unknown, app.store);
  const loadedAt = useStore((state) => orgMonitoring(state.monitoring, org).loadedAt, app.store);
  useEffect(() => app.watchMonitoring(org), [app, org]);
  useEffect(() => {
    void loadOverview(app.tasks, org);
    const timer = setInterval(() => void loadOverview(app.tasks, org), POLL_MS);
    return () => clearInterval(timer);
  }, [app, org]);
  useEffect(() => {
    if (!unknown) return;
    // `unknown` is only set on a loaded overview, so `loadedAt` is known
    const wait = Math.max(0, loadedAt! + RELOAD_MS - app.tasks.now());
    const timer = setTimeout(() => void loadOverview(app.tasks, org), wait);
    return () => clearTimeout(timer);
  }, [app, org, unknown, loadedAt]);
}

/** The overview of the route's org as it is loaded and kept live. */
export interface OverviewData {
  readonly org: string;
  readonly entry: OrgMonitoring;
  readonly overview: Overview | null;
}

/** The overview of the route's org, live, and nothing more: what the monitoring page's warnings need (no titles, names
 *  or rows, which only the pages with rows read). */
export function useOverview(): OverviewData {
  const { org } = useParams() as { org: string };
  const { app } = useAppEnv();
  useLive(org);
  const entry = useStore((s) => orgMonitoring(s.monitoring, org), app.store);
  return { org, entry, overview: entry.overview };
}

/** What the rows of a tree are built from and act through. */
export interface TreeData {
  /** Null until the entities are loaded. */
  readonly tree: Tree | null;
  readonly actions: TreeActions;
  /** What the rows are built from, null until the entities are loaded (`tree.ts`). */
  readonly input: TreeInput | null;
}

export interface MonitoringData extends OverviewData, TreeData {}

/** What the rows of the measured entities `overview` of `org` are built from, with the open drill-downs (module
 *  comment); null before they are loaded. */
export function useTreeData(org: string, overview: Entities | null): TreeData {
  const { app } = useAppEnv();
  const { state } = useOrgView(org);
  const ready = state !== null;
  const directory = useDirectory(org, ready);
  const [opened, setOpened] = useState<ReadonlySet<string>>(() => new Set());
  const sessions = overview?.sessions ?? NO_SESSIONS;
  const selectSessionTitles = useMemo(() => selectTitles(sessions), [sessions]);
  const titles = useStore(selectSessionTitles, app.store);
  // the sessions' tasks are named by their keys while work management is on (ADR-906 section 2; WM-06): the names of
  // the org and the rows of the tasks, also of a task no list has loaded
  useWorkTasksOf(useMemo(() => sessions.map((item) => ({ org, task: item.task_id })), [org, sessions]));
  const now = useStaleNow(overview);
  useEffect(() => {
    if (overview === null || !ready) return;
    // the titles once per list (newest `task.meta` pages per workgroup), never a pull per row
    void pullTitles(
      app.tasks,
      overview.sessions.map((item) => ({
        org_id: org,
        wg_id: item.wg_id,
        task_id: item.task_id,
        title_event_id: null,
      })),
    );
  }, [app, org, ready, overview]);
  const flip = useCallback(
    (key: string) =>
      setOpened((previous) => {
        const next = new Set(previous);
        if (!next.delete(key)) next.add(key);
        return next;
      }),
    [],
  );
  const actions = useMemo(() => ({ org, flip }), [org, flip]);
  const tree = useMemo(() => (overview === null ? null : buildTree(overview)), [overview]);
  const workgroups = directory.workgroups;
  const input = useMemo(
    () => (tree === null ? null : { tree, workvms: overview!.workvms, opened, workgroups, titles, now }),
    [tree, overview, opened, workgroups, titles, now],
  );
  return { tree, actions, input };
}

/** The overview of the route's org, live, with what the rows are built from. */
export function useMonitoringData(): MonitoringData {
  const data = useOverview();
  return { ...data, ...useTreeData(data.org, data.overview) };
}

/** The note of a failed read of the overview. */
export function OverviewError({ view }: { readonly view: OverviewData }) {
  const { t } = useI18n();
  const { entry } = view;
  return entry.status === 'error' ? (
    <p className="text-red-800" role="alert" data-testid="monitoring.error">
      {t('monitoring.failed', { code: entry.code! })}
    </p>
  ) : null;
}

/** The notes of a failed read and of an overview the hub cut (sessions or devices). */
export function OverviewNotes({ view }: { readonly view: MonitoringData }) {
  const { t, locale } = useI18n();
  const { overview } = view;
  return (
    <>
      <OverviewError view={view} />
      {overview?.truncated === true && (
        <p className="rounded bg-gray-100 p-4 text-gray-800" data-testid="monitoring.truncated">
          {t('monitoring.truncated', {
            shown: formatNumber(overview.sessions.length, locale),
            total: formatNumber(overview.sessions_total ?? overview.sessions.length, locale),
          })}
        </p>
      )}
      {overview?.devices_truncated === true && (
        <p className="rounded bg-gray-100 p-4 text-gray-800" data-testid="monitoring.devices-truncated">
          {t('monitoring.devicesTruncated', { shown: formatNumber(overview.devices.length, locale) })}
        </p>
      )}
    </>
  );
}
