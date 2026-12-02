// What the monitoring page (`MonitoringScreen`) and the subpage of the unassigned entries (`UnassignedScreen`) share
// (06-web.md section 9.1): the overview with its live frames and reads, the tree with titles, names and staleness, the
// notes of a cut or failed overview and the windowed list of rows. Each page shows one part of the tree (`tree.ts`).
//
// Live: while a page is open the org's channel carries `metrics` frames (`AppSession.watchMonitoring`); values
// older than 60 s are greyed with their age (counted every second). The overview is read again every `POLL_MS` and
// when a live sample names an entity it does not list yet (at most every `RELOAD_MS`).
//
// Volume (ADR-086 sections 1 and 2): the tree is flattened into rows (`tree.ts`, memoized on the overview, the open
// nodes, the names and the titles) and shown through `WindowedList` (`TREE_SIZE` rows at first, `TREE_PAGE` per move,
// at most `TREE_MAX_ROWS`); rows are memoized on their content. The ages count in their own cells (one shared second
// clock); the tree itself is rebuilt only when an entity turns stale. The task titles come from one selector for the
// whole list. A hub that cuts the overview at 2 000 sessions says so with `sessions_total`/`truncated`,
// one that cuts the devices at 10 000 with `devices_truncated`.
import { type ReactNode, useCallback, useEffect, useMemo, useState } from 'react';
import { useParams } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import { buildTree, type MonitoredSession, type Overview, type Tree } from '../../../core/monitoring/overview';
import { selectDeviceLabels, DEVICE_PROFILE } from '../../../core/org/devices';
import {
  linkSessions,
  loadOverview,
  type OrgMonitoring,
  orgMonitoring,
  RELOAD_MS,
} from '../../../core/store/slices/monitoring';
import type { Selector, StoreState } from '../../../core/store/store';
import { selectTitle } from '../../../core/tasks/directory';
import { titles as pullTitles } from '../../../core/tasks/list';
import { pullOnce } from '../../../core/tasks/pull';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { WindowedList } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { useDirectory, useOrgView } from '../tasks/hooks';
import { type TreeActions, TreeContext, TreeRowView, treeRowAttributes } from './rows';
import { nextStaleAt, rowKey, sameRow, type TreePart, type TreeRow, treeRows } from './tree';

/** The overview is read again this often (new devices, VMs, sessions and presence). */
export const POLL_MS = 60_000;

/** Rows of the tree shown at first, added per move, rendered at most. */
export const TREE_SIZE = 100;
export const TREE_PAGE = 50;
export const TREE_MAX_ROWS = 200;

/**
 * Task ID → verified title of the overview's sessions (or work VMs): one selector for the whole list, stable while
 * unchanged.
 */
export function selectTitles(
  sessions: readonly Pick<MonitoredSession, 'wg_id' | 'task_id'>[],
): Selector<ReadonlyMap<string, string>> {
  let events: StoreState['events'] | null = null;
  let last: ReadonlyMap<string, string> = new Map();
  return (state) => {
    if (state.events === events) return last;
    events = state.events;
    const next = new Map<string, string>();
    for (const item of sessions) {
      const title = selectTitle(item.wg_id, item.task_id, null)(state);
      if (title.status === 'verified') next.set(item.task_id, title.text);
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
function useStaleNow(overview: Overview | null): number {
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

export interface MonitoringView {
  readonly org: string;
  readonly entry: OrgMonitoring;
  readonly overview: Overview | null;
  /** Null until the overview is loaded. */
  readonly tree: Tree | null;
  /** The rows of the page's part of the tree. */
  readonly rows: readonly TreeRow[];
  readonly actions: TreeActions;
  /** The time staleness is computed at (moves when the next fresh entity turns stale). */
  readonly now: number;
  /** Device ID → label. */
  readonly labels: ReadonlyMap<string, string>;
}

/** The overview of the route's org, live, as the rows of one part of the tree (module comment). */
export function useMonitoringView(part: TreePart): MonitoringView {
  const { org } = useParams() as { org: string };
  const { app } = useAppEnv();
  const { state } = useOrgView(org);
  const ready = state !== null;
  const directory = useDirectory(org, ready);
  useLive(org);
  const entry = useStore((s) => orgMonitoring(s.monitoring, org), app.store);
  const links = useStore((s) => s.monitoring.links, app.store);
  const labels = useStore(selectDeviceLabels(org), app.store);
  const [opened, setOpened] = useState<ReadonlySet<string>>(() => new Set());
  const overview = entry.overview;
  const sessions = overview?.sessions ?? NO_SESSIONS;
  const selectSessionTitles = useMemo(() => selectTitles(sessions), [sessions]);
  const titles = useStore(selectSessionTitles, app.store);
  const now = useStaleNow(overview);
  useEffect(() => {
    if (ready) pullOnce(app.tasks, org, org, { kinds: [DEVICE_PROFILE] }).catch(() => 0);
  }, [app, org, ready]);
  useEffect(() => {
    if (overview === null) return;
    void linkSessions(
      app.tasks,
      overview.sessions.map((item) => item.session_id),
    );
    if (!ready) return;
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
  const tree = useMemo(() => (overview === null ? null : buildTree(overview, links)), [overview, links]);
  const workgroups = directory.workgroups;
  const rows = useMemo(
    () =>
      tree === null
        ? []
        : treeRows({ tree, workvms: overview!.workvms, opened, labels, workgroups, titles, now }, part),
    [tree, overview, opened, labels, workgroups, titles, now, part],
  );
  return { org, entry, overview, tree, rows, actions, now, labels };
}

/** The notes of a failed read and of an overview the hub cut (sessions or devices). */
export function OverviewNotes({ view }: { readonly view: MonitoringView }) {
  const { t, locale } = useI18n();
  const { entry, overview } = view;
  return (
    <>
      {entry.status === 'error' && (
        <p className="text-red-800" role="alert" data-testid="monitoring.error">
          {t('monitoring.failed', { code: entry.code! })}
        </p>
      )}
      {overview?.truncated === true && (
        <p className="rounded bg-gray-100 p-3 text-gray-800" data-testid="monitoring.truncated">
          {t('monitoring.truncated', {
            shown: formatNumber(overview.sessions.length, locale),
            total: formatNumber(overview.sessions_total ?? overview.sessions.length, locale),
          })}
        </p>
      )}
      {overview?.devices_truncated === true && (
        <p className="rounded bg-gray-100 p-3 text-gray-800" data-testid="monitoring.devices-truncated">
          {t('monitoring.devicesTruncated', { shown: formatNumber(overview.devices.length, locale) })}
        </p>
      )}
    </>
  );
}

/** The rows of a page as the windowed list `monitoring.tree`, the loading line while no overview is known. */
export function TreeList(props: { readonly view: MonitoringView; readonly testId: string; readonly empty: ReactNode }) {
  const { t } = useI18n();
  const { view } = props;
  if (view.tree === null)
    return view.entry.status === 'loading' ? (
      <p className="text-gray-600" role="status" data-testid="monitoring.loading">
        {t('monitoring.loading')}
      </p>
    ) : null;
  return (
    <TreeContext.Provider value={view.actions}>
      <WindowedList
        listId="monitoring.tree"
        items={view.rows}
        getKey={rowKey}
        Row={TreeRowView}
        same={sameRow}
        newest="start"
        size={TREE_SIZE}
        page={TREE_PAGE}
        maxRows={TREE_MAX_ROWS}
        testId={props.testId}
        testIds={{
          older: 'monitoring.tree.more',
          newer: 'monitoring.tree.above',
          newest: 'monitoring.tree.top',
          status: 'monitoring.tree.status',
        }}
        labels={{ older: 'monitoring.tree.more', newer: 'monitoring.tree.above', newest: 'monitoring.tree.top' }}
        className="flex flex-col gap-3"
        rowAttributes={treeRowAttributes}
        rowHeight="lg"
        empty={props.empty}
      />
    </TreeContext.Provider>
  );
}
