// The full lists of the platform's own checks of a task (ADR-691, 06-web.md section 5.6a; calm pages C4), sub-pages of
// the task page, whose tab "CI" shows the ten newest runs and of each its first ten checks. The runs,
// `/o/:org/t/:task/ci`: every run, the newest or the oldest first as the hub orders them (`useHubView`), ten a page
// while scrolling (`useCiRuns`), with a search over the pull request, the commit and the names of the checks. The
// checks of one run, `/o/:org/t/:task/ci/checks?run=<run>`: every check (at most 20) with the same cells as in the tab
// and its memory and CPU timeline across the row (ADR-3757), in the order they were first reported or by name
// (`useCiRun`). The checks that wait for a device, `/o/:org/t/:task/ci/waiting`, of one run alone with `?run=<run>`
// (CI-WAITS): each with what the tab says of it, in the order of the queue, ten a page while scrolling (`useCiWaits`),
// or by name.
import { useMemo, useState } from 'react';
import { useLocation } from 'react-router-dom';
import '../../../core/i18n/lazy/ci';
import { type CiCheck, type CiRun, runParam } from '../../../core/ci/checks';
import { waitKey } from '../../../core/ci/waits';
import type { TaskRow } from '../../../core/store/slices/tasks';
import { ColumnRow } from '../../calm/ColumnRow';
import { FullListPage } from '../../calm/FullListPage';
import { useHubView } from '../../calm/useHubView';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import {
  checkAttributes,
  checkKey,
  CiNothing,
  RunRow,
  type RunItem,
  runKey,
  timelinePanel,
  useCheckColumns,
  useCiRun,
  useCiRuns,
  useReadingWord,
} from '../../task-tabs/ci/CiTab';
import { useCiWaits, type WaitItem, WaitRow } from '../../task-tabs/ci/Waits';
import { LoadError } from '../errors/pages';
import { useTaskWords } from './work/parts';
import { useListSorts } from './work/sorts';
import { TaskOfPage } from './work/TaskOfPage';

/** The most runs rendered: a run is a heavy row, a table of up to ten checks (ADR-086 section 1). */
const MAX_RUNS = 50;

const taskPath = (row: TaskRow): string => `/o/${encodeURIComponent(row.org_id)}/t/${encodeURIComponent(row.task_id)}`;

const runText = ({ run }: RunItem): string =>
  `${run.repo}#${run.number} ${run.sha} ${run.checks.map((check) => check.check).join(' ')}`;

function RunsPage({ row }: { readonly row: TaskRow }) {
  const { t } = useI18n();
  const task = useTaskWords(row);
  const hub = useHubView<RunItem>();
  const { load, runs, unreadable, paging, again } = useCiRuns(row.org_id, row.task_id, hub);
  const tab = taskPath(row);
  const items = useMemo(
    () => runs.map((item): RunItem => ({ ...item, org: row.org_id, tab })),
    [runs, row.org_id, tab],
  );
  return (
    <FullListPage<RunItem>
      title={t('ci.runs.all.title', { task })}
      back={{ to: `${tab}?tab=ci`, label: t('watching.page.back') }}
      searchLabel={t('ci.runs.all.search')}
      searchPlaceholder={t('ci.runs.all.search')}
      text={runText}
      {...(hub.controls.sorts !== undefined && { sorts: hub.controls.sorts })}
      sortStays
      listId="task.ci"
      items={items}
      getKey={runKey}
      Row={RunRow}
      maxRows={MAX_RUNS}
      // a page whose runs cannot be opened here is not the end of the list
      ready={items.length > 0 || paging.hasMore}
      hasMore={paging.hasMore}
      loading={paging.loading}
      failed={paging.failed}
      onLoadMore={paging.loadMore}
      {...(items.length > 0 &&
        load.status === 'failed' && { intro: <LoadError code={load.code!} testId="ci.failed" retry={again} /> })}
      empty={<CiNothing load={load} again={again} none={t(unreadable ? 'ci.unreadable' : 'ci.empty')} />}
      testId="ci.runs.all"
    />
  );
}

interface CheckItem {
  readonly run: CiRun;
  readonly check: CiCheck;
}

const itemKey = ({ check }: CheckItem): string => checkKey(check);
const itemName = ({ check }: CheckItem): string => check.check;
const itemAttributes = ({ check }: CheckItem) => checkAttributes(check);

/** One check with the cells of the tab's table, its timeline below them across the whole row. */
function CheckRow({ item }: RowProps<CheckItem>) {
  const [open, setOpen] = useState(false);
  const columns = useCheckColumns(
    item.run,
    () => open,
    () => setOpen((before) => !before),
  );
  return (
    <>
      <ColumnRow item={{ row: item.check, columns }} />
      {open && timelinePanel(item.check)}
    </>
  );
}

function ChecksPage({ row }: { readonly row: TaskRow }) {
  const { t } = useI18n();
  const id = runParam(useLocation().search);
  const { load, run, reading, again } = useCiRun(row.org_id, row.task_id, id);
  const word = useReadingWord();
  const items = useMemo(() => (run === null ? [] : run.checks.map((check) => ({ run, check }))), [run]);
  const sorts = useListSorts(items, itemKey, { given: { label: t('ci.checks.all.sort.given') }, name: itemName });
  const tab = `${taskPath(row)}?tab=ci`;
  return (
    <FullListPage<CheckItem>
      title={
        run === null
          ? t('ci.title')
          : t('ci.run.head', { repo: run.repo, number: run.number, sha: run.sha.slice(0, 12) })
      }
      back={{ to: id === null ? tab : `${tab}&run=${id}`, label: t('watching.page.back') }}
      searchLabel={t('ci.checks.all.search')}
      searchPlaceholder={t('ci.checks.all.search')}
      text={itemName}
      sorts={sorts}
      listId="task.ci.checks"
      items={items}
      getKey={itemKey}
      Row={CheckRow}
      rowAttributes={itemAttributes}
      ready={run !== null}
      {...(run !== null &&
        reading !== 'whole' && {
          intro: (
            <>
              {load.status === 'failed' && <LoadError code={load.code!} testId="ci.failed" retry={again} />}
              {/* a check that is missing below may have failed */}
              <p className="text-sm text-gray-600" data-testid="ci.checks.reading" data-state={reading}>
                {word(reading)}
              </p>
            </>
          ),
        })}
      empty={<CiNothing load={load} again={again} none={t('ci.run.missing')} />}
      testId="ci.checks.all"
    />
  );
}

const waitItemKey = ({ group }: WaitItem): string => waitKey(group.first);
const waitName = ({ group }: WaitItem): string => group.first.check;
const waitText = ({ group: { first } }: WaitItem): string =>
  `${first.repo}#${first.number} ${first.head_sha} ${first.check}`;

function WaitingPage({ row }: { readonly row: TaskRow }) {
  const { t } = useI18n();
  const task = useTaskWords(row);
  const run = runParam(useLocation().search);
  const { rows, code, paging, reload } = useCiWaits(row.task_id, run, true);
  const org = row.org_id;
  const items = useMemo(
    () => (rows ?? []).map((wait): WaitItem => ({ group: { id: waitKey(wait), first: wait, checks: [wait] }, org })),
    [rows, org],
  );
  const orders = { given: { label: t('ci.waits.all.sort.given') }, name: waitName };
  const sorts = useListSorts(items, waitItemKey, orders, paging);
  const tab = `${taskPath(row)}?tab=ci`;
  const failed = code !== null && !paging.failed;
  return (
    <FullListPage<WaitItem>
      title={t('ci.waits.all.title', { task })}
      back={{ to: run === null ? tab : `${tab}&run=${run}`, label: t('watching.page.back') }}
      searchLabel={t('ci.runs.all.search')}
      searchPlaceholder={t('ci.runs.all.search')}
      text={waitText}
      sorts={sorts}
      listId="task.ci.waiting"
      items={items}
      getKey={waitItemKey}
      Row={WaitRow}
      uncounted
      ready={rows !== null}
      hasMore={paging.hasMore}
      loading={paging.loading}
      failed={paging.failed}
      onLoadMore={paging.loadMore}
      {...(rows !== null && failed && { intro: <LoadError code={code} testId="ci.waits.failed" retry={reload} /> })}
      empty={
        <CiNothing
          load={{ status: rows !== null ? 'ready' : failed ? 'failed' : 'loading', code }}
          again={reload}
          none={t('ci.waits.all.empty')}
        />
      }
      testId="ci.waiting.all"
    />
  );
}

export function CiRunsScreen() {
  return <TaskOfPage testId="ci.runs.all">{(row) => <RunsPage key={row.task_id} row={row} />}</TaskOfPage>;
}

export function CiChecksScreen() {
  return <TaskOfPage testId="ci.checks.all">{(row) => <ChecksPage key={row.task_id} row={row} />}</TaskOfPage>;
}

export function CiWaitingScreen() {
  return <TaskOfPage testId="ci.waiting.all">{(row) => <WaitingPage key={row.task_id} row={row} />}</TaskOfPage>;
}
