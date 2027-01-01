// Tab "CI" of a task (ADR-691, 06-web.md section 5.6a): the checks of `.agent/ci.json` that the platform's own CI ran
// for the pull request heads of this task - per head (one run) the repository, number and commit, and per check its
// name, state (waiting for Review 1, queued, running, passed, failed, timed out, cancelled, error, superseded), start,
// duration, exit code and test counts, and "Open log" once it ended for a log stored before 2026-12-12 (`ui/logs/LogView`:
// text only, one page at a time) or "Full log not kept by the hub" since then (ADR-080 addendum), with the memory and
// CPU timeline of its job (JOB-TIMELINE, `JobMemoryButton`: the check's one place for it, opened in the row below the
// check's row across the whole table, ADR-3757). The tab shows the ten newest runs as the hub lists them
// (`core/ci/runs.ts`; a run that a later one of the same head replaced says so) and of each its first ten checks; "Show
// all {n}" with the hub's number leads to the list page of the runs, and to the one of the checks of one run (at most
// 20, the limit of `.agent/ci.json`; `ui/screens/task/CiScreen.tsx`), which share the parts of this file.
// `?tab=ci&run=<run>` shows one run alone: the stable address the CI controller gives the head's aggregated
// commit status (`CiConfig.page`). Everything shown comes from verified, decrypted `ci.check` events checked against
// the contract (`core/ci/checks`); React renders it as text, so nothing from a pull request becomes markup or a link.
// The live channel adds new states while the tab is open; a log exists only after its check ended. A red check shows
// its failure tail, the last 8 KiB of its output with secrets masked (ADR-080 clarification of 2026-12-16), as text.
// Above the runs stand the checks that wait for a device of the hub's own queue, with the reason of each device
// (`Waits.tsx`): no event tells of them before a device has them.
import { Card } from '../../calm/Card';
import '../../../core/i18n/lazy/ci';
import { type ReactNode, useCallback, useEffect, useMemo, useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import {
  CI_OPEN,
  type CiCheck,
  type CiRun,
  type CiState,
  ciFailed,
  ciRuns,
  runParam,
  runState,
  selectCiEntries,
} from '../../../core/ci/checks';
import {
  keepCiEvents,
  type LaterRun,
  type ListedRun,
  listedRun,
  readCiRun,
  readCiRuns,
  readLaterRuns,
  RUNS_COUNTED,
} from '../../../core/ci/runs';
import { parseTime } from '../../../core/encoding/time';
import { requestErrorCode } from '../../../core/requests/client';
import type { EventEntry } from '../../../core/store/slices/events';
import { useSummaryText } from '../../chat-items/test.run';
import { useSeconds } from '../../countdown/parts';
import { useStore } from '../../hooks/useStore';
import { Disclosure } from '../../calm/Disclosure';
import { Overview, OVERVIEW_LIMIT, OverviewList } from '../../calm/Overview';
import { NameWithId } from '../../calm/NameWithId';
import type { AskedView } from '../../calm/useHubView';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { OpenLog } from '../../logs/LogView';
import type { TaskTabProps } from '../../registries/task-tabs';
import { LoadError } from '../../screens/errors/pages';
import { usePagedList } from '../../screens/members/usePagedList';
import { JobMemoryButton, JobMemoryPanel } from '../../screens/monitoring/JobMemory';
import { useAppEnv } from '../../shell/context';
import type { RingKind } from '../../calm/ring';
import { StateLabel } from '../../calm/StateLabel';
import { type Column, ResponsiveTable } from '../../calm/ResponsiveTable';
import { EventTime } from '../chat/EventTime';
import { LINK } from '../../screens/task/look';
import { useCiWaits, Waits } from './Waits';

/** The ring of a check's state (the design's ring and word). */
const RING: Readonly<Record<CiState, RingKind>> = {
  held: 'idle',
  queued: 'idle',
  running: 'work',
  passed: 'ok',
  failed: 'bad',
  error: 'bad',
  timed_out: 'bad',
  cancelled: 'cancel',
  superseded: 'cancel',
};

type Load = { readonly status: 'loading' | 'ready' | 'failed'; readonly code: string | null };

/** What is known of a run: every one of its events was read and verified (`whole`), they are being read, or they could
 *  not be read. Only a whole run has a state: a check that is missing may have failed. */
export type Reading = 'whole' | 'reading' | 'unread';

/** What is known of `run` after a read that reached all of its events (`whole`) or not. */
const readingOf = (whole: boolean, run: CiRun | null): Reading =>
  !whole || run === null ? 'unread' : run.known ? 'whole' : run.checking ? 'reading' : 'unread';

/** The run and task pages say with this word that a run has no state yet, in place of the state. */
export function useReadingWord(): (reading: Exclude<Reading, 'whole'>) => string {
  const { t } = useI18n();
  return (reading) => t(`ci.run.state.${reading}`);
}

/** The state of a check with its reason, exit code and test counts (the cell "State" of the card table). */
function CheckState({ check }: { readonly check: CiCheck }) {
  const { t } = useI18n();
  const summary = useSummaryText()(check.summary);
  const reason = check.reason === null ? null : t('ci.reason', { reason: t(`ci.reason.${check.reason}`) });
  return (
    <span className="flex min-w-0 flex-wrap items-center gap-x-2">
      <StateLabel label={t(`ci.state.${check.state}`)} ring={RING[check.state]} testId="ci.check.state" />
      {reason !== null && (
        <span className="text-xs text-gray-500" data-testid="ci.check.reason">
          {reason}
        </span>
      )}
      {check.exit_code !== null && (
        <span className="text-xs text-gray-500" data-testid="ci.check.exit">
          {t('ci.exit', { code: check.exit_code })}
        </span>
      )}
      {summary !== null && (
        <span className="text-xs text-gray-500" data-testid="ci.check.summary">
          {summary}
        </span>
      )}
    </span>
  );
}

/** The duration of a check (the cell "Duration"). */
function CheckDuration({ check }: { readonly check: CiCheck }) {
  const { t } = useI18n();
  const seconds = useSeconds();
  return (
    <span data-testid="ci.check.duration">
      {check.duration_ms === null ? t('ci.none') : t('ci.duration', { seconds: seconds(check.duration_ms) })}
    </span>
  );
}

/** The job of an ended check whose memory and CPU timeline can be opened (none while it runs or without a job). */
const timelineJob = (check: CiCheck): string | null =>
  !CI_OPEN.has(check.state) && check.job_id !== null ? check.job_id : null;

/** The log of a check, the button of its memory and CPU timeline and its failure tail (the cell "Log"); the timeline
 *  itself opens in the row below the check's row, across the whole table (`CheckTable`, ADR-3757). */
function CheckLog({
  run,
  check,
  open,
  onToggle,
}: {
  readonly run: CiRun;
  readonly check: CiCheck;
  readonly open: boolean;
  readonly onToggle: () => void;
}) {
  const { t } = useI18n();
  const job = timelineJob(check);
  return (
    <span className="flex min-w-0 flex-col items-start gap-1" data-testid="ci.check.log">
      {check.log !== null && check.job_id !== null ? (
        <OpenLog source={{ wg: run.wg, task: run.task, ref: check.job_id, log: check.log }} label={t('ci.log.open')} />
      ) : (
        <span className="text-gray-600">{t(CI_OPEN.has(check.state) ? 'ci.log.pending' : 'ci.log.none')}</span>
      )}
      {job !== null && <JobMemoryButton id={job} open={open} onToggle={onToggle} />}
      {check.tail !== null && <FailureTail tail={check.tail} checkId={check.check_id} />}
    </span>
  );
}

export const checkKey = (check: CiCheck): string => check.check;
export const checkAttributes = (check: CiCheck) => ({
  'data-testid': 'ci.check',
  'data-check': check.check,
  'data-state': check.state,
  'data-failed': String(ciFailed(check)),
});

/** The columns of a check: its name, state, start, duration and log; `open` and `onToggle` for its memory and CPU
 *  timeline, which the caller shows across the whole row (`timelinePanel`). */
export function useCheckColumns(
  run: CiRun,
  open: (check: CiCheck) => boolean,
  onToggle: (check: CiCheck) => void,
): readonly Column<CiCheck>[] {
  const { t } = useI18n();
  return [
    {
      id: 'check',
      header: t('ci.col.check'),
      kind: 'title',
      cell: (check) => <span className="font-mono text-xs font-normal text-gray-900">{check.check}</span>,
    },
    { id: 'state', header: t('ci.col.state'), kind: 'status', cell: (check) => <CheckState check={check} /> },
    {
      id: 'started',
      header: t('ci.col.started'),
      kind: 'time',
      cell: (check) => (
        <span data-testid="ci.check.started">
          {check.started_at === null ? t('ci.none') : <EventTime at={parseTime(check.started_at)} />}
        </span>
      ),
    },
    { id: 'duration', header: t('ci.col.duration'), kind: 'num', cell: (check) => <CheckDuration check={check} /> },
    // a line of its own below `md`, so its buttons and the failure tail have the card's width
    {
      id: 'log',
      header: t('ci.col.log'),
      line: true,
      cell: (check) => <CheckLog run={run} check={check} open={open(check)} onToggle={() => onToggle(check)} />,
    },
  ];
}

/** The memory and CPU timeline of a check's job. */
export function timelinePanel(check: CiCheck): ReactNode {
  const job = timelineJob(check);
  return job !== null && <JobMemoryPanel id={job} />;
}

/** The first ten checks of one run as the design's card table; an opened memory and CPU timeline of a check in the row
 *  below its row, across the whole table at every width, so its charts fill the table's width and never share a line
 *  with a cell (ADR-3757). */
function CheckTable({ run }: { readonly run: CiRun }) {
  const { t } = useI18n();
  // the checks whose timeline is open, by their name (the key of a row)
  const [open, setOpen] = useState<ReadonlySet<string>>(() => new Set());
  const toggle = ({ check: name }: CiCheck) =>
    setOpen((before) => {
      const next = new Set(before);
      if (!next.delete(name)) next.add(name);
      return next;
    });
  const columns = useCheckColumns(run, (check) => open.has(check.check), toggle);
  return (
    <ResponsiveTable
      label={t('ci.title')}
      columns={columns}
      rows={run.checks}
      getKey={checkKey}
      rowAttributes={checkAttributes}
      below={(check) => open.has(check.check) && timelinePanel(check)}
      testId="ci.checks"
    />
  );
}

/**
 * The failure tail of a red check (ADR-080 clarification of 2026-12-16): the last 8 KiB of its output, secrets masked
 * by the runner, closed until opened (`Disclosure`, ADR-796); text only, so nothing of the output becomes markup. The
 * check ID - the log reference of its `ci.job` audit row and of `agent-platform task ci --job` - is never on the page,
 * only behind the copy control (`NameWithId`, C9).
 */
function FailureTail({ tail, checkId }: { readonly tail: string; readonly checkId: string | null }) {
  const { t } = useI18n();
  return (
    <Disclosure summary={t('ci.tail.open')} testId="ci.check.tail">
      <p className="text-xs text-gray-600">{t('ci.tail.note')}</p>
      {checkId !== null && <NameWithId name={t('ci.tail.check')} id={checkId} testId="ci.check.tail.id" />}
      <pre
        className="max-h-96 overflow-auto whitespace-pre-wrap break-all rounded-lg border border-gray-100 bg-gray-50 p-4 font-mono text-xs text-gray-600"
        data-testid="ci.check.tail.text"
      >
        {tail}
      </pre>
    </Disclosure>
  );
}

/** A run with where it stands: `org` for the page of its checks, `tab` the path of the task page that holds the tab. */
export interface RunItem {
  readonly run: CiRun;
  readonly reading: Reading;
  readonly org: string;
  readonly tab: string;
}

function RunView({ run, reading, org, tab, single }: RunItem & { readonly single: boolean }) {
  const { t } = useI18n();
  const word = useReadingWord();
  const state = reading === 'whole' ? runState(run) : reading;
  return (
    <section
      // one run alone is a card of its own, in a list its row has the frame
      className={`flex min-w-0 flex-col${single ? ' rounded-xl border border-gray-200 bg-white' : ''}`}
      data-testid="ci.run"
      data-run={run.run}
      data-state={state}
    >
      <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-2 p-4">
        <span className="min-w-0 font-semibold text-gray-900 [overflow-wrap:anywhere]" data-testid="ci.run.head">
          {t('ci.run.head', { repo: run.repo, number: run.number, sha: run.sha.slice(0, 12) })}
        </span>
        {state === 'reading' || state === 'unread' ? (
          <StateLabel label={word(state)} tone={state === 'unread' ? 'warn' : 'neutral'} testId="ci.run.state" wrap />
        ) : (
          <StateLabel label={t(`ci.run.state.${state}`)} ring={RING[state]} testId="ci.run.state" />
        )}
        <span className="text-xs text-gray-500">{t('ci.run.queued')}</span>
        <EventTime at={parseTime(run.queued_at)} />
        {!single && (
          <Link
            to={{ pathname: tab, search: `?tab=ci&run=${run.run}` }}
            className="ml-auto inline-flex min-h-11 items-center text-sm font-medium text-blue-800 hover:underline md:min-h-8"
            data-testid="ci.run.open"
          >
            {t('ci.run.open')}
          </Link>
        )}
      </div>
      {run.replaced_by !== null && (
        <p className="px-4 pb-4 text-sm text-gray-900" data-testid="ci.run.replaced">
          {t('ci.run.replaced')}{' '}
          <Link
            to={{ pathname: tab, search: `?tab=ci&run=${run.replaced_by}` }}
            className="min-h-11 font-medium text-blue-800 hover:underline"
            data-testid="ci.run.newest"
          >
            {t('ci.run.newest')}
          </Link>
        </p>
      )}
      {/* the design's card table, its head on the card's surface with a line below it */}
      <CheckTable run={run} />
      {run.checks.length > OVERVIEW_LIMIT && (
        <div className="px-4">
          <Overview
            total={run.checks.length}
            allTo={`${ciPath(org, run.task)}/checks`}
            filters={{ run: run.run }}
            testId="ci.checks.overview"
          />
        </div>
      )}
    </section>
  );
}

export const runKey = ({ run }: RunItem): string => run.run;

/** One run of a list. */
export function RunRow({ item }: RowProps<RunItem>) {
  return <RunView {...item} single={false} />;
}

/** The list page of the runs of a task; those of the checks of a run and of the waiting checks stand below it. */
const ciPath = (org: string, task: string): string => `/o/${encodeURIComponent(org)}/t/${encodeURIComponent(task)}/ci`;
const waitingPath = (org: string, task: string): string => `${ciPath(org, task)}/waiting`;

/** The workgroup of the task and its checks in the store, which keeps them while the view shows them. */
function useLiveChecks(taskId: string) {
  const { app } = useAppEnv();
  const wg = useStore((state) => state.tasks.tasks[taskId]?.wg_id, app.store);
  useEffect(() => (wg === undefined ? undefined : keepCiEvents(app.store, wg, taskId)), [app, wg, taskId]);
  const select = useMemo(() => selectCiEntries(wg ?? '', taskId), [wg, taskId]);
  return { app, wg, live: useStore(select, app.store) };
}

/** The newest of `runs`, in whatever order the hub listed them; '' for none. */
const newestOf = (runs: readonly Pick<LaterRun, 'run'>[]): string =>
  runs.reduce((newest, { run }) => (run > newest ? run : newest), '');

const NONE: readonly LaterRun[] = [];

/** Told of the runs of each page before their events are kept; false: nobody waits for the read any more. */
type Named = (runs: readonly Pick<LaterRun, 'run'>[]) => boolean;

/** The runs of `task` behind the last loaded page of `rows`, which ends at `behind` (null: nothing is read), as
 *  `read` finds them, and whether their read for these rows has ended. The ones found before stay until then, and after
 *  a failed read: it leaves the rows without a word on what replaced them, never without themselves. `reached`: the
 *  newest run the hub named behind a page so far, also in a read that failed later or that nobody waits for any more;
 *  its events may be in the store. */
function useLaterRuns(
  task: string,
  rows: readonly ListedRun[] | null,
  behind: string | null,
  read: (behind: string, named: Named) => Promise<readonly LaterRun[]>,
): { readonly later: readonly LaterRun[]; readonly settled: boolean; readonly reached: string } {
  const [found, setFound] = useState({ read, rows, runs: NONE });
  const [reached, setReached] = useState({ task, run: '' });
  useEffect(() => {
    if (behind === null) return undefined;
    let current = true;
    const named: Named = (runs) => {
      if (!current) return false;
      const run = newestOf(runs);
      setReached((was) => (was.task === task && was.run >= run ? was : { task, run }));
      return true;
    };
    read(behind, named).then(
      (runs) => current && setFound({ read, rows, runs }),
      () => current && setFound((was) => ({ read, rows, runs: was.read === read ? was.runs : NONE })),
    );
    return () => {
      current = false;
    };
  }, [task, read, rows, behind]);
  return {
    later: behind !== null && found.read === read ? found.runs : NONE,
    settled: behind === null || (found.read === read && found.rows === rows),
    reached: reached.task === task ? reached.run : '',
  };
}

/** The runs of a task as the hub lists them, newest first or in the order the page `asked` for, ten a page, with the
 *  number of them all. The live channel adds new states to the runs shown; a run that begins meanwhile has the pages
 *  read so far read again. With the oldest first the runs behind the last page (`useLaterRuns`) are not shown: they only
 *  name what replaced a run of the pages. */
export function useCiRuns(orgId: string, taskId: string, asked?: AskedView) {
  const { app, wg, live } = useLiveChecks(taskId);
  // the newest run the live channel named that the pages did not hold
  const [begun, setBegun] = useState('');
  const { view, took } = asked ?? {};
  const read = useCallback(
    // read only once the task's row names its workgroup
    async (before: string | null) => {
      const page = await readCiRuns(app.tasks, orgId, wg!, taskId, before, view);
      return took === undefined ? page : took(page);
    },
    [app, orgId, wg, taskId, view, took],
  );
  const list = usePagedList(read, listedRun, begun, wg !== undefined);
  const { rows, code } = list;
  const readBehind = useCallback(
    // only a page asked for with a view names what stands behind it
    (behind: string, named: Named) => readLaterRuns(app.tasks, orgId, wg!, taskId, behind, view!, named),
    [app, orgId, wg, taskId, view],
  );
  const { later, settled, reached } = useLaterRuns(taskId, rows, list.meta, readBehind);
  const known = useMemo(() => {
    const held = [...(rows ?? []), ...later].flatMap((row) => row.entries);
    return ciRuns(held, live, wg ?? '', taskId);
  }, [rows, later, live, wg, taskId]);
  const runs = useMemo(() => {
    const byId = new Map(known.map((run) => [run.run, run]));
    return (rows ?? []).flatMap(({ run: id, whole }) => {
      const run = byId.get(id);
      return run === undefined ? [] : [{ run, reading: readingOf(whole, run) }];
    });
  }, [rows, known]);
  const newest = known[0]?.run ?? '';
  // a run behind the pages is no news, so nothing is judged before their read ended, and never one that read named
  const news = newest > reached && newest !== begun;
  if (rows !== null && settled && news && newest > newestOf([...rows, ...later])) setBegun(newest);
  const status = code !== null && !list.paging.failed ? 'failed' : rows === null ? 'loading' : 'ready';
  const load: Load = { status, code };
  // the hub names runs and none of those read can be opened here
  const unreadable = status === 'ready' && runs.length === 0 && (rows!.length > 0 || (list.total ?? 0) > 0);
  return { load, runs, unreadable, total: list.total, paging: list.paging, again: list.reload };
}

/** One run of a task by its ID, null while nobody knows it; `id` null: the address names none. */
export function useCiRun(orgId: string, taskId: string, id: string | null) {
  const { app, wg, live } = useLiveChecks(taskId);
  const [attempt, setAttempt] = useState(0);
  // the outcome of the read of `key`; another key (task, run, attempt) is loading until its read ends
  const key = `${wg ?? ''} ${id ?? ''} ${attempt}`;
  const [loaded, setLoaded] = useState<
    Load & { readonly key: string; readonly held: readonly EventEntry[]; readonly whole: boolean }
  >({ key: '', status: 'loading', code: null, held: [], whole: false });
  useEffect(() => {
    if (wg === undefined || id === null) return undefined;
    let shown = true;
    readCiRun(app.tasks, orgId, wg, taskId, id).then(
      ({ entries, whole }) => shown && setLoaded({ key, status: 'ready', code: null, held: entries, whole }),
      (failure: unknown) =>
        shown && setLoaded({ key, status: 'failed', code: requestErrorCode(failure), held: [], whole: false }),
    );
    return () => {
      shown = false;
    };
  }, [app, orgId, wg, taskId, id, key]);
  const current = loaded.key === key ? loaded : null;
  const load: Load = current ?? { status: id === null ? 'ready' : 'loading', code: null };
  const run = useMemo(
    () => ciRuns(current?.held ?? [], live, wg ?? '', taskId).find((found) => found.run === id) ?? null,
    [current, live, wg, taskId, id],
  );
  // until the read ended, the run holds only what the live channel and the store happen to have
  const reading = load.status === 'loading' ? 'reading' : readingOf(current?.whole === true, run);
  return { load, run, reading, again: () => setAttempt((count) => count + 1) };
}

/** What stands in place of the runs: their failed read with "Try again", that they load, or `none`. */
export function CiNothing({
  load,
  again,
  none,
}: {
  readonly load: Load;
  readonly again: () => void;
  readonly none: string;
}) {
  const { t } = useI18n();
  if (load.status === 'failed') return <LoadError code={load.code!} testId="ci.failed" retry={again} />;
  if (load.status === 'loading')
    return (
      <p className="text-sm text-gray-600" data-testid="ci.loading">
        {t('ci.loading')}
      </p>
    );
  return (
    // the design's card "CI checks" with its one sentence in place of the rows
    <Card title={t('ci.title')} titleId="ci-empty" headBelow={8} testId="ci.empty.card">
      <p className="px-4 pb-4 text-sm text-gray-600" data-testid="ci.empty">
        {none}
      </p>
    </Card>
  );
}

/** The frame of the tab. */
function TabFrame({ status, children }: { readonly status: Load['status']; readonly children: ReactNode }) {
  const { t } = useI18n();
  return (
    <section
      className="flex min-w-0 flex-col gap-6"
      aria-label={t('ci.title')}
      data-testid="task.ci"
      data-status={status}
    >
      {children}
    </section>
  );
}

/** The checks of the task that wait for a device, read once the task's row names its workgroup, like the runs. */
function useTabWaits(taskId: string, run: string | null) {
  const { app } = useAppEnv();
  return useCiWaits(
    taskId,
    run,
    useStore((state) => state.tasks.tasks[taskId] !== undefined, app.store),
  );
}

/** The failed read of the waiting checks; a failed read of the runs says it for both, with one "Try again". */
function WaitsFailed({
  waiting,
  load,
  again,
}: {
  readonly waiting: Pick<ReturnType<typeof useCiWaits>, 'code'>;
  readonly load: Load;
  readonly again: () => void;
}) {
  if (waiting.code === null || load.status === 'failed') return null;
  return <LoadError code={waiting.code} testId="ci.waits.failed" retry={again} />;
}

/** The ten newest runs with the hub's number of them all. */
function NewestRuns({ orgId, taskId, tab }: { readonly orgId: string; readonly taskId: string; readonly tab: string }) {
  const { t } = useI18n();
  const { load, runs, unreadable, total, paging, again: runsAgain } = useCiRuns(orgId, taskId);
  const waiting = useTabWaits(taskId, null);
  const again = () => {
    runsAgain();
    waiting.reload();
  };
  const items = runs.map((item): RunItem => ({ ...item, org: orgId, tab }));
  return (
    <TabFrame status={load.status}>
      <WaitsFailed waiting={waiting} load={load} again={again} />
      <Waits waits={waiting} run={null} org={orgId} allTo={waitingPath(orgId, taskId)} />
      {items.length > 0 && load.status === 'failed' && <LoadError code={load.code!} testId="ci.failed" retry={again} />}
      {/* the link to every run stands also when none of the newest can be opened here: older ones may */}
      <Overview
        total={total}
        bound={RUNS_COUNTED}
        more={paging.hasMore}
        allTo={ciPath(orgId, taskId)}
        testId="ci.runs.overview"
      >
        {items.length === 0 ? (
          <CiNothing load={load} again={again} none={t(unreadable ? 'ci.unreadable' : 'ci.empty')} />
        ) : (
          <OverviewList items={items} getKey={runKey} Row={RunRow} label={t('ci.title')} testId="ci.runs" />
        )}
      </Overview>
    </TabFrame>
  );
}

/** One run alone, the address the CI controller gives (module comment). */
function OneRun({
  orgId,
  taskId,
  tab,
  id,
}: {
  readonly orgId: string;
  readonly taskId: string;
  readonly tab: string;
  readonly id: string;
}) {
  const { t } = useI18n();
  const { load, run, reading, again: runAgain } = useCiRun(orgId, taskId, id);
  const waiting = useTabWaits(taskId, id);
  const again = () => {
    runAgain();
    waiting.reload();
  };
  // no event tells of a run before a device has one of its checks: while they all wait, the card above says so, and
  // until that list was read, and while its newest read failed, the run is not called unknown
  const waits = waiting.code !== null || (waiting.rows !== null && waiting.rows.length > 0);
  const unasked = waiting.rows === null && waiting.code === null;
  const nothing: Load = load.status === 'ready' && unasked ? { status: 'loading', code: null } : load;
  return (
    <TabFrame status={load.status}>
      <Link to={{ pathname: tab, search: '?tab=ci' }} className={`${LINK} self-start text-sm`} data-testid="ci.all">
        {t('ci.run.all')}
      </Link>
      <WaitsFailed waiting={waiting} load={load} again={again} />
      <Waits waits={waiting} run={id} org={orgId} allTo={waitingPath(orgId, taskId)} />
      {run !== null && load.status === 'failed' && <LoadError code={load.code!} testId="ci.failed" retry={again} />}
      {run === null ? (
        !(waits && load.status === 'ready') && <CiNothing load={nothing} again={again} none={t('ci.run.missing')} />
      ) : (
        <RunView run={run} reading={reading} org={orgId} tab={tab} single />
      )}
    </TabFrame>
  );
}

export function CiTab({ orgId, taskId }: TaskTabProps) {
  const { pathname, search } = useLocation();
  const id = runParam(search);
  if (id !== null) return <OneRun key={id} orgId={orgId} taskId={taskId} tab={pathname} id={id} />;
  return <NewestRuns orgId={orgId} taskId={taskId} tab={pathname} />;
}
