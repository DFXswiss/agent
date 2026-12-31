// The two full lists of what a task has consumed (06-web.md section 5.2c; calm pages C4), sub-pages of the task page,
// whose tab "Consumption" shows the ten newest of each. The sessions, `/o/:org/t/:task/consumption/sessions`: every
// session with its figures in words, read in pages as the list is scrolled. The work VMs and test runs,
// `/o/:org/t/:task/consumption/machines`, in one order newest first: the work VMs are pages of the hub, the test runs
// the sealed events the tab reads as well (`useMachines`). While the hub has older work VMs, a test run older than the
// last one read waits for the next page, so a further page only adds rows below. A failed read of a further page is
// said above the list with "Read again", a failed first read instead of the list.
import { type ReactNode, useCallback, useMemo, useState } from 'react';
import {
  loadConsumptionSessions,
  loadConsumptionWorkvms,
  type SessionRow,
  type WorkvmRow,
} from '../../../core/consumption/consumption';
import { rowModel } from '../../../core/chat/claude';
import '../../../core/i18n/lazy/consumption';
import '../../../core/i18n/lazy/watching';
import { shownState } from '../../../core/sessions/shown';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { FullListPage } from '../../calm/FullListPage';
import { useNow } from '../../countdown/useNow';
import { useLiveReload } from '../../hooks/useLiveReload';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { useAppEnv } from '../../shell/context';
import { useServedName } from '../../subscriptions/served';
import {
  BreakdownRow,
  itemKey,
  type MachineItem,
  machineItems,
  MachineNotes,
  roleName,
  type SessionItem,
  SessionText,
  useConsumption,
  useDayNow,
  useMachines,
} from '../../task-tabs/consumption/ConsumptionTab';
import { sameValue } from '../members/lists';
import { type PagedList, usePagedList } from '../members/usePagedList';
import { useTaskWords } from './work/parts';
import { useListSorts } from './work/sorts';
import { FailedRead, TaskOfPage } from './work/TaskOfPage';

const sessionKey = (row: SessionRow): string => row.sessionId;
const workvmKey = (row: WorkvmRow): string => row.workvmId;
const NO_SESSIONS: readonly SessionRow[] = [];
const NO_WORKVMS: readonly WorkvmRow[] = [];

/** The way back to the tab of the task that shows the first ten. */
function useBack(row: TaskRow) {
  const { t } = useI18n();
  return {
    to: `/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(row.task_id)}?tab=consumption`,
    label: t('watching.page.back'),
  };
}

/** The rounds of a page's reads: a reconnect and "Read again" start a new one. */
function useRound(): readonly [number, () => void] {
  const { app } = useAppEnv();
  const [round, setRound] = useState(0);
  const again = useCallback(() => setRound((value) => value + 1), []);
  useLiveReload(app.store, again);
  return [round, again];
}

/** What stands instead of the list: its failed first read with "Read again", else that it loads or is empty. */
function Nothing<T>(props: {
  readonly list: PagedList<T>;
  readonly again: () => void;
  readonly testId: string;
  readonly emptyKey: string;
}) {
  const { list, testId } = props;
  const { t } = useI18n();
  if (list.rows === null && list.code !== null)
    return (
      <FailedRead textKey="consumption.load-failed" code={list.code} retry={props.again} testId={`${testId}.failed`} />
    );
  return (
    <p className="text-sm text-gray-600" data-testid={`${testId}.empty`}>
      {t(list.rows === null ? 'consumption.loading' : props.emptyKey)}
    </p>
  );
}

/** The failed read of a further page, or of the rows shown, above the list (only given with rows and a code). */
function MoreFailed<T>(props: { readonly list: PagedList<T>; readonly again: () => void; readonly testId: string }) {
  const { list } = props;
  return (
    <FailedRead
      textKey="consumption.load-failed"
      code={list.code!}
      retry={list.paging.failed ? list.paging.loadMore : props.again}
      testId={`${props.testId}.more-failed`}
    />
  );
}

/** The props every list of a paged read shares. */
const paged = <T,>(list: PagedList<T>) => ({
  ready: list.rows !== null,
  hasMore: list.more,
  loading: list.paging.loading,
  failed: list.paging.failed,
  onLoadMore: list.paging.loadMore,
});

function SessionLine({ item }: RowProps<SessionItem>) {
  return (
    <p className="text-sm text-gray-900">
      <SessionText item={item} />
    </p>
  );
}

function SessionsPage({ row }: { readonly row: TaskRow }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const task = useTaskWords(row);
  const back = useBack(row);
  const [round, again] = useRound();
  const read = useCallback(
    (before: string | null) => loadConsumptionSessions(app.tasks, row.task_id, before),
    [app, row.task_id],
  );
  const list = usePagedList(read, sessionKey, `${round} ${row.state_at}`);
  const rows = list.rows ?? NO_SESSIONS;
  const blocks = useMemo(() => rows.map((session) => session.subscriptions), [rows]);
  const name = useServedName(blocks);
  const now = useNow(true, 60_000);
  const items = useMemo(
    () => rows.map((session): SessionItem => ({ kind: 'session', row: session, task: row.task_id, name, now })),
    [rows, row.task_id, name, now],
  );
  const sorts = useListSorts(items, itemKey, { given: 'newest', back: true }, list.paging);
  // the search covers what the row says of the session: its role, its ID, its model and its state
  const text = ({ row: session }: SessionItem): string =>
    [
      roleName(t, session),
      session.sessionId,
      rowModel(session, t('consumption.model.none')),
      session.modelId ?? '',
      t(`task.state.${shownState(session.sessionId, session.state, row.waits)}`),
    ].join(' ');
  const testId = 'task.consumption.sessions.page';
  return (
    <FullListPage<SessionItem>
      title={t('consumption.sessions.page', { task })}
      back={back}
      searchLabel={t('consumption.sessions.search')}
      searchPlaceholder={t('consumption.sessions.search')}
      text={text}
      sorts={sorts}
      listId="task.consumption.sessions"
      items={items}
      getKey={itemKey}
      Row={SessionLine}
      {...paged(list)}
      testId={testId}
      {...(list.rows !== null &&
        list.code !== null && { intro: <MoreFailed list={list} again={again} testId={testId} /> })}
      empty={<Nothing list={list} again={again} testId={testId} emptyKey="consumption.sessions.none" />}
    />
  );
}

function MachinesPage({ row }: { readonly row: TaskRow }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const task = useTaskWords(row);
  const back = useBack(row);
  const [round, again] = useRound();
  // the sizes of older test VMs are the hub's: the answer the tab reads names them
  const [figures] = useConsumption(row.task_id, row.state_at, false);
  const machines = useMachines(
    row.org_id,
    row.wg_id,
    row.task_id,
    figures.status === 'ready' ? figures.found : null,
    round,
    false,
  );
  const read = useCallback(
    (before: string | null) => loadConsumptionWorkvms(app.tasks, row.task_id, before),
    [app, row.task_id],
  );
  const list = usePagedList(read, workvmKey, `${round} ${row.state_at}`);
  const vms = list.rows ?? NO_WORKVMS;
  const { testRuns } = machines.figures;
  const now = useDayNow(machines.now);
  const items = useMemo(() => {
    const last = vms.at(-1);
    // rows below the last work VM read are not known yet (module comment)
    const shown = list.more && last !== undefined ? testRuns.filter((run) => run.requestedAt >= last.lastAt) : testRuns;
    return machineItems(vms, shown, now);
  }, [vms, testRuns, list.more, now]);
  const sorts = useListSorts<MachineItem>(items, itemKey, { given: 'newest', back: true }, list.paging);
  const text = (item: MachineItem): string =>
    item.kind === 'test'
      ? `${item.row.runId} ${t(`consumption.result.${item.row.result}`)}`
      : `${item.row.workvmId} ${item.row.sessionId}`;
  const testId = 'task.consumption.machines.page';
  const notes: ReactNode[] = [];
  if (machines.known !== true)
    notes.push(
      <p key="runs" className="text-sm text-gray-700" data-testid={`${testId}.runs`}>
        {t(machines.known === null ? 'consumption.machines.page.loading' : 'consumption.machines.page.unknown')}
      </p>,
    );
  else if (machines.cut || machines.evicted) notes.push(<MachineNotes key="notes" machines={machines} />);
  if (list.rows !== null && list.code !== null)
    notes.push(<MoreFailed key="failed" list={list} again={again} testId={testId} />);
  return (
    <FullListPage<MachineItem>
      title={t('consumption.machines.page', { task })}
      back={back}
      searchLabel={t('consumption.machines.search')}
      searchPlaceholder={t('consumption.machines.search')}
      text={text}
      sorts={sorts}
      listId="task.consumption"
      items={items}
      getKey={itemKey}
      Row={BreakdownRow}
      same={sameValue}
      {...paged(list)}
      testId={testId}
      {...(notes.length > 0 && { intro: <div className="flex flex-col gap-2">{notes}</div> })}
      empty={<Nothing list={list} again={again} testId={testId} emptyKey="consumption.machines.page.none" />}
    />
  );
}

export function ConsumptionSessionsScreen() {
  return (
    <TaskOfPage testId="task.consumption.sessions.page">
      {(row) => <SessionsPage key={row.task_id} row={row} />}
    </TaskOfPage>
  );
}

export function ConsumptionMachinesScreen() {
  return (
    <TaskOfPage testId="task.consumption.machines.page">
      {(row) => <MachinesPage key={row.task_id} row={row} />}
    </TaskOfPage>
  );
}
