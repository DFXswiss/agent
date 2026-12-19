// The page "Monitors" (ADR-940 P4, section 8: "the page Monitors is the full list on request", calm pages ADR-796): the
// monitors of the tasks the user reads (`GET /v1/monitors`, the newest change first, at most 100). The landing page
// `/monitors` opens with the hub's six figures (`total` and the number per state, C14), the first ten rows and "Show
// all {total}"; the full list `/monitors/all` has the search (task title or number, state word), the order (the hub's,
// or by state), the filter by state and, when the hub's list leaves monitors out (`truncated`), the line that says so.
// A row names the task as a link to the task page (the hub's `org_id` and `task_id`; its title and number where the
// store holds them), the state in
// words with the hub's reason, the interval, the last run and the number of open hits - the hub's values, nothing
// computed here (CONTRIBUTING.md "The frontend shows what the database holds"). The list is read when the page opens,
// after a reconnect and with "Try again" after a failure; a failed re-read shows its failure, never the older list.
// The task names come from one selector for the whole list, never from a read per row.
import '../../../core/i18n/lazy/monitors';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import { loadMonitors, MONITOR_STATES, type Monitor, type MonitorList } from '../../../core/monitors/monitors';
import { formatDuration } from '../../../core/monitoring/units';
import type { Selector, StoreState } from '../../../core/store/store';
import { selectTitle } from '../../../core/tasks/directory';
import { sendErrorCode } from '../../../core/tasks/send';
import type { FilterDef } from '../../calm/FilterBar';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { type Figure, Overview, OverviewList } from '../../calm/Overview';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { MONITOR_TONE, MonitorStateLabel, MonitorTime } from '../../monitors/parts';
import { useAppEnv } from '../../shell/context';
import { Info } from '../../calm/Info';
import { PAGE, PageHead } from '../../calm/Page';

export const MONITORS = '/monitors';
export const MONITORS_ALL = '/monitors/all';

const MAIN = PAGE;

/** What the store holds of a monitor's task: its number (from the task row) and its verified title (from the events of
 *  the monitor's workgroup); each null while not held. */
export interface NamedTask {
  readonly number: number | null;
  readonly title: string | null;
}

export interface MonitorItem {
  readonly monitor: Monitor;
  readonly task: NamedTask;
}

type Read =
  | { readonly status: 'loading' }
  | { readonly status: 'ready'; readonly list: MonitorList }
  | { readonly status: 'error'; readonly code: string };

/** `GET /v1/monitors` when the page opens, after a reconnect and on `again` (module comment). */
export function useMonitors(): { readonly read: Read; readonly again: () => void } {
  const { app } = useAppEnv();
  const [reload, setReload] = useState(0);
  const again = useCallback(() => setReload((n) => n + 1), []);
  useLiveReload(app.store, again);
  const [read, setRead] = useState<Read>({ status: 'loading' });
  useEffect(() => {
    let live = true;
    const done = (value: Read) => {
      // an answer after the page was left writes nothing
      if (live) setRead(value);
    };
    loadMonitors(app.tasks).then(
      (list) => done({ status: 'ready', list }),
      (failure: unknown) => done({ status: 'error', code: sendErrorCode(failure) }),
    );
    return () => {
      live = false;
    };
  }, [app, reload]);
  return { read, again };
}

/** Task ID → the task as the store holds it (`NamedTask`): one selector for the whole list, stable while unchanged. */
export function selectTasks(monitors: readonly Monitor[]): Selector<ReadonlyMap<string, NamedTask>> {
  let tasks: StoreState['tasks']['tasks'] | null = null;
  let events: StoreState['events'] | null = null;
  let last: ReadonlyMap<string, NamedTask> = new Map();
  return (state) => {
    if (state.tasks.tasks === tasks && state.events === events) return last;
    tasks = state.tasks.tasks;
    events = state.events;
    const next = new Map<string, NamedTask>();
    for (const { task_id: id, wg_id: wg } of monitors) {
      const row = tasks[id];
      const title = selectTitle(wg, id, row?.title_event_id ?? null)(state);
      next.set(id, {
        number: row?.number ?? null,
        title: title.status === 'verified' ? title.text : null,
      });
    }
    const same = [...next].every(([id, task]) => {
      const old = last.get(id);
      return old?.number === task.number && old.title === task.title;
    });
    if (!same) last = next;
    return last;
  };
}

/** The rows of the list: each monitor with its task as the store holds it. */
function useItems(monitors: readonly Monitor[]): readonly MonitorItem[] {
  const { app } = useAppEnv();
  const selector = useMemo(() => selectTasks(monitors), [monitors]);
  const tasks = useStore(selector, app.store);
  return useMemo(
    // the selector names every monitor of the list it was made for
    () => monitors.map((monitor) => ({ monitor, task: tasks.get(monitor.task_id)! })),
    [monitors, tasks],
  );
}

/** The task of a row as a link to the task page (the hub's organization and task): its title and number where the
 *  store holds them, "Open the task" while it holds neither. */
function TaskName({ task, monitor }: { readonly task: NamedTask; readonly monitor: Monitor }) {
  const { t } = useI18n();
  const number = task.number === null ? null : t('monitors.task', { number: task.number });
  return (
    <Link
      className="inline-flex min-h-11 min-w-0 items-center break-words font-medium text-blue-800 underline"
      to={`/o/${encodeURIComponent(monitor.org_id)}/t/${encodeURIComponent(monitor.task_id)}`}
      data-testid="monitors.task"
    >
      {task.title ?? number ?? t('monitors.task.unnamed')}
      {task.title !== null && number !== null && <span className="ml-2 text-gray-600">{number}</span>}
    </Link>
  );
}

/** One monitor as a row of the landing page and of the full list. */
export function MonitorRow({ item }: RowProps<MonitorItem>) {
  const { t, locale } = useI18n();
  const { monitor } = item;
  return (
    <div className="grid min-w-0 grid-cols-1 items-center gap-x-4 gap-y-1 md:grid-cols-[minmax(0,4fr)_minmax(0,3fr)_minmax(0,2fr)_minmax(0,3fr)_minmax(0,2fr)]">
      <TaskName task={item.task} monitor={monitor} />
      <MonitorStateLabel monitor={monitor} testId="monitors.state" />
      <span className="text-sm text-gray-700" data-testid="monitors.interval">
        {t('monitors.row.interval', { duration: formatDuration(monitor.interval_s) })}
      </span>
      <span className="inline-flex flex-wrap items-center gap-x-1 text-sm text-gray-700">
        {t('monitors.row.last-run')}
        <MonitorTime at={monitor.last_started_at} testId="monitors.last-run" />
      </span>
      <span className="text-sm text-gray-700" data-testid="monitors.open-hits">
        {t('monitors.row.open-hits', { count: formatNumber(monitor.open_hits.length, locale) })}
      </span>
    </div>
  );
}

const itemKey = (item: MonitorItem): string => item.monitor.task_id;
const itemAttributes = (item: MonitorItem) => ({ 'data-task': item.monitor.task_id, 'data-state': item.monitor.state });

/** Loading, the failure with "Try again", or the empty state; null once there are monitors to show. */
function Status({ read, again }: { readonly read: Read; readonly again: () => void }) {
  const { t, error } = useI18n();
  if (read.status === 'loading') {
    return (
      <p className="text-sm text-gray-600" data-testid="monitors.loading">
        {t('monitors.loading')}
      </p>
    );
  }
  if (read.status === 'error') {
    return (
      <div className="flex flex-col items-start gap-1 text-sm">
        <span role="alert" data-testid="monitors.error" data-code={read.code}>
          {t('monitors.load-failed', { reason: error(read.code).title })}
        </span>
        <button
          type="button"
          className="min-h-11 rounded border border-gray-400 px-4"
          onClick={again}
          data-testid="monitors.reload"
        >
          {t('monitors.reload')}
        </button>
      </div>
    );
  }
  if (read.list.monitors.length > 0) return null;
  return (
    <p className="text-sm text-gray-600" data-testid="monitors.empty">
      {t('monitors.empty')}
    </p>
  );
}

const NONE: readonly Monitor[] = [];

/** The summary of the landing page: the hub's `total` and its number per state (six figures, ADR-796 C14). */
function useFigures(list: MonitorList): readonly Figure[] {
  const { t, locale } = useI18n();
  return useMemo(
    () => [
      { id: 'total', label: t('monitors.figure.total'), value: formatNumber(list.total, locale) },
      ...MONITOR_STATES.map((state) => ({
        id: state,
        label: t(`monitors.state.${state}`),
        value: formatNumber(list.byState[state], locale),
        // a broken or silent monitor stands out while there is one
        ...(list.byState[state] > 0 && { tone: MONITOR_TONE[state] }),
      })),
    ],
    [list, t, locale],
  );
}

/** The figures and the first rows of the hub's list, with "Show all {total}". */
function Landing({ list, items }: { readonly list: MonitorList; readonly items: readonly MonitorItem[] }) {
  const { t } = useI18n();
  const figures = useFigures(list);
  return (
    <Overview figures={figures} total={list.total} allTo={MONITORS_ALL} testId="monitors.overview">
      <OverviewList<MonitorItem>
        items={items}
        getKey={itemKey}
        Row={MonitorRow}
        rowAttributes={itemAttributes}
        label={t('monitors.list.label')}
        testId="monitors.row"
      />
    </Overview>
  );
}

export function MonitorsScreen() {
  const { t } = useI18n();
  const { read, again } = useMonitors();
  const items = useItems(read.status === 'ready' ? read.list.monitors : NONE);
  return (
    <main className={MAIN} data-testid="monitors.screen">
      <PageHead
        title={t('monitors.title')}
        info={
          <Info topic={t('monitors.title')} testId="monitors.info">
            {t('monitors.intro')}
          </Info>
        }
        testId="monitors.head"
      />
      <Status read={read} again={again} />
      {read.status === 'ready' && items.length > 0 && <Landing list={read.list} items={items} />}
    </main>
  );
}

const matchesState = (item: MonitorItem, values: Readonly<Record<string, string>>): boolean =>
  values.state === '' || item.monitor.state === values.state;

/** The line that says the hub's list leaves monitors out (`truncated`). */
function CutNote({ list }: { readonly list: MonitorList }) {
  const { t, locale } = useI18n();
  return (
    <p className="text-sm text-gray-700" role="note" data-testid="monitors.truncated">
      {t('monitors.truncated', {
        shown: formatNumber(list.monitors.length, locale),
        total: formatNumber(list.total, locale),
      })}
    </p>
  );
}

const STATE_RANK: Readonly<Record<string, number>> = Object.fromEntries(
  MONITOR_STATES.map((state, rank) => [state, rank]),
);

export function MonitorsAllScreen() {
  const { t } = useI18n();
  const { read, again } = useMonitors();
  const items = useItems(read.status === 'ready' ? read.list.monitors : NONE);
  const filters = useMemo<readonly FilterDef[]>(
    () => [
      {
        key: 'state',
        label: t('monitors.filter.state'),
        options: MONITOR_STATES.map((state) => ({ value: state, label: t(`monitors.state.${state}`) })),
      },
    ],
    [t],
  );
  const sorts = useMemo<readonly SortDef<MonitorItem>[]>(
    () => [
      // the hub's order (the newest change first): the list is given in it and a stable sort keeps it
      { id: 'newest', label: t('monitors.sort.newest'), compare: () => 0 },
      {
        id: 'state',
        label: t('monitors.sort.state'),
        compare: (a, b) => STATE_RANK[a.monitor.state]! - STATE_RANK[b.monitor.state]!,
      },
    ],
    [t],
  );
  // the search finds a row by the task's title or number and by the state word it shows
  const text = useCallback(
    (item: MonitorItem): string =>
      [
        item.task.title ?? '',
        item.task.number === null ? '' : t('monitors.task', { number: item.task.number }),
        t(`monitors.state.${item.monitor.state}`),
      ].join(' '),
    [t],
  );
  return (
    <FullListPage<MonitorItem>
      title={t('monitors.all.title')}
      back={{ to: MONITORS, label: t('monitors.title') }}
      listId="monitors"
      items={items}
      getKey={itemKey}
      Row={MonitorRow}
      rowAttributes={itemAttributes}
      text={text}
      searchLabel={t('monitors.all.search')}
      sorts={sorts}
      filters={filters}
      matches={matchesState}
      {...(read.status === 'ready' && read.list.truncated && { intro: <CutNote list={read.list} /> })}
      ready={read.status === 'ready'}
      empty={<Status read={read} again={again} />}
      testId="monitors.all"
    />
  );
}
