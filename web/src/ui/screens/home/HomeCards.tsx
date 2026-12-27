// The two cards of Home below "Model availability" in the DFX Work design (the prototype's `pages/home.js`), both the
// hub's task list of the organization in one read (`GET /v1/orgs/{org}/tasks`) as the card table of the Tasks page, the
// ten with the newest activity first, with the hub's number in the head (rule E-58: never a count of the loaded rows;
// while the hub counts the tasks again, KEPT-COUNTS, the head says so instead, `CountingNote`) and the way to the Tasks
// page filtered by them, which names that number while there are more than the ten:
//
// - "Waiting for you" (the prototype's `forMe`: the reader's tasks that wait, or wait for the merge): the hub's filter
//   "My tasks" (`mine=1`) with the overview `waiting`, exactly the tasks whose state is "Waiting" or "Waiting for merge"
//   (the hub's `work_state` `waiting` and `merge`, `agent_hub.attention.read.work_state_clause`); the time column is
//   "Since", since when each waits. (Before, the card read the attention list "needs a decision" of the records waiting
//   for the reader by name, `waits_for`: a task of the reader that waits for its result or is stuck - "Waiting" in
//   "My tasks" - stood in none, so the card said 0 beside them.)
// - "My tasks" (the prototype's `myOpen`): the hub's filter "My tasks", only the open ones while the hub can filter them
//   (work management on), with "N open"; without it every own task and its number.
import '../../../core/i18n/lazy/calm';
import '../../../core/i18n/lazy/home';
import { type ReactNode, useMemo } from 'react';
import { Link } from 'react-router-dom';
import type { OrgState } from '../../../core/log/state';
import type { Directory } from '../../../core/tasks/directory';
import { filterKey, MINE, withOpen } from '../../../core/tasks/filters';
import { formatNumber } from '../../../core/i18n';
import { readableWorkgroups } from '../../../core/tasks/overview';
import { workManagementOn } from '../../../core/work/features';
import { OVERVIEW_LIMIT } from '../../calm/Overview';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { CountingNote, type Loaded, useTaskCounts } from '../tasks/TaskCounters';
import { WAITING_KEY } from './waiting';
import { TaskTable } from '../tasks/TaskTable';

export interface HomeCardsProps {
  readonly org: string;
  readonly state: OrgState;
  readonly userId: string;
  readonly directory: Directory;
  readonly now: number;
}

/** A quiet button among the tools of Home's head, and its primary one (06-web.md section 12.3a). */
export const HEAD_BUTTON =
  'inline-flex min-h-11 items-center rounded border border-gray-300 bg-white px-4 text-sm font-medium text-gray-900 ' +
  'hover:bg-gray-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 md:min-h-10';
export const HEAD_PRIMARY =
  'inline-flex min-h-11 items-center rounded bg-blue-700 px-4 text-sm font-medium text-white ' +
  'focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-blue-700 ' +
  'md:min-h-10';
/** The outlined small button of a card's head (the prototype's `btn btn-ghost btn-sm` in a card head). */
export const CARD_BUTTON =
  'inline-flex min-h-11 items-center rounded border border-gray-300 bg-white px-3 text-sm font-medium ' +
  'text-gray-900 hover:bg-gray-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 ' +
  'md:min-h-8';

/** The list key of "My tasks" (the hub resolves the reader of the request). */
const MINE_KEY = filterKey({ mine: MINE });
/** "My tasks" open only (the prototype's `myOpen`): the hub's query of the open statuses, which it takes only while it
 *  has work management on (`withOpen`). */
const MINE_OPEN_KEY = withOpen(MINE_KEY, true);

export function HomeCards({ org, state, userId, now: _now }: HomeCardsProps) {
  const { t, locale } = useI18n();
  const { app } = useAppEnv();
  const wgs = useMemo(() => readableWorkgroups(state, userId), [state, userId]);
  const tasks = `/o/${encodeURIComponent(org)}/tasks`;
  // only the open ones while the hub can filter them (work management on); without it every own task, as before
  const openOnly = useStore(workManagementOn, app.store);
  const mineKey = openOnly ? MINE_OPEN_KEY : MINE_KEY;
  // the hub's numbers of both lists (rule E-58: never a count of the loaded rows)
  const waitingLoaded = useTaskCounts([org], WAITING_KEY, [], wgs);
  const mineLoaded = useTaskCounts([org], mineKey, [], wgs);
  const waiting = waitingLoaded.counts;
  const mine = mineLoaded.counts;
  const number = (value: number) => formatNumber(value, locale);
  return (
    <>
      <TaskCard
        org={org}
        wgs={wgs}
        listKey={WAITING_KEY}
        title={t('home.card.waiting')}
        count={waiting === null ? null : number(waiting.total)}
        loaded={waitingLoaded}
        total={waiting?.total ?? null}
        to={`${tasks}?mine=1&overview=waiting`}
        empty={t('home.card.waiting.empty')}
        since
        testId="home.card.waiting"
      />
      <TaskCard
        org={org}
        wgs={wgs}
        listKey={mineKey}
        title={t('home.card.mine')}
        count={mine === null ? null : openOnly ? t('home.org.open', { count: number(mine.total) }) : number(mine.total)}
        loaded={mineLoaded}
        total={mine?.total ?? null}
        to={openOnly ? `${tasks}?mine=1&open=1` : `${tasks}?mine=1`}
        empty={t('home.card.mine.empty')}
        testId="home.card.mine"
      />
    </>
  );
}

/** One card of Home with the first tasks of a list of the hub as the card table, its number and the way to all. */
function TaskCard({
  org,
  wgs,
  listKey,
  title,
  count,
  loaded,
  total,
  to,
  empty,
  since = false,
  testId,
}: {
  readonly org: string;
  readonly wgs: readonly string[];
  readonly listKey: string | null;
  readonly title: string;
  readonly count: ReactNode;
  /** The card's counters as read (`useTaskCounts`): while the hub counts the tasks the head says so instead of a
   *  number (`CountingNote`). */
  readonly loaded: Loaded;
  readonly total: number | null;
  readonly to: string;
  readonly empty: string;
  readonly since?: boolean;
  readonly testId: string;
}) {
  const { t, locale } = useI18n();
  const titleId = `${testId.replace(/\./g, '-')}-title`;
  return (
    <section
      className="flex min-w-0 flex-col rounded-lg border border-gray-200 bg-white"
      aria-labelledby={titleId}
      data-testid={testId}
    >
      <div className="flex min-h-10 min-w-0 flex-wrap items-center gap-x-2 gap-y-1 px-4 pb-2 pt-4">
        <h2 id={titleId} className="min-w-0 text-lg font-bold tracking-tight">
          {title}
        </h2>
        {count !== null && (
          <span className="font-mono text-xs text-gray-500" data-testid={`${testId}.count`} data-count={total ?? ''}>
            {count}
          </span>
        )}
        <CountingNote loaded={loaded} testId={`${testId}.counting`} />
        <span className="ml-auto flex items-center gap-2">
          <Link
            className="inline-flex min-h-11 items-center rounded px-2 text-sm font-medium text-gray-700 hover:bg-gray-100 md:min-h-8"
            to={to}
            data-testid={`${testId}.all`}
            data-total={total ?? ''}
          >
            {total !== null && total > OVERVIEW_LIMIT
              ? t('calm.overview.show-all', { count: formatNumber(total, locale) })
              : t('home.all-tasks')}
          </Link>
        </span>
      </div>
      {/* at most 480 px high from `md`, the rows scrolling inside (the prototype's `scroll: true`); on a phone the
          page scrolls as a whole and every row stands, as the prototype's phone */}
      <div className="min-w-0 border-t border-gray-200 md:max-h-[480px] md:overflow-y-auto" data-scroll-ok="">
        <TaskTable
          org={org}
          listId="tasks.overview"
          wgs={wgs}
          state={listKey}
          showWorkgroup
          limit={OVERVIEW_LIMIT}
          whole
          layout="list"
          card={false}
          since={since}
          // the titles alone, as the prototype's Home (no key `#n` before them)
          taskKeys={false}
          empty={<p className="px-4 py-4 text-sm text-gray-600">{empty}</p>}
        />
      </div>
    </section>
  );
}
