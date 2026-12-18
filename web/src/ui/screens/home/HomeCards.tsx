// The two cards of Home below the organization card in the DFX Work design (the prototype's `pages/home.js`), from
// lists the client reads already: "Waiting for you" - the hub's attention list of what waits for the reader in this
// organization (the situation `mine` of the tasks page, `core/attention/situation.ts`), its first ten tasks with the
// way to all of them - and "My tasks" - the reader's own tasks of the organization, the hub's filter "My tasks"
// (`mine=1`) of the task list over its readable workgroups, only the open ones while the hub can filter them (work
// management on), the ten with the newest activity first, with the hub's number ("N open") and the way to the Tasks page
// filtered by them. Both as the card table of the task list: title, workgroup, state and "Since" (since when the task
// waits) for "Waiting for you", "Last activity" for "My tasks".
import { useMemo } from 'react';
import { Link } from 'react-router-dom';
import { situationList } from '../../../core/attention/situation';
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
import { useTaskCounts } from '../tasks/TaskCounters';
import { TaskTable } from '../tasks/TaskTable';
import { AttentionGroup } from './AttentionGroup';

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

/** The list key of "My tasks" (the hub resolves the reader of the request). */
const MINE_KEY = filterKey({ mine: MINE });
/** "My tasks" open only (the prototype's `myOpen`): the hub's query of the open statuses, which it takes only while it
 *  has work management on (`withOpen`). */
const MINE_OPEN_KEY = withOpen(MINE_KEY, true);

export function HomeCards({ org, state, userId, directory, now }: HomeCardsProps) {
  const { t, locale } = useI18n();
  const { app } = useAppEnv();
  const waiting = situationList('mine', userId, now);
  const wgs = useMemo(() => readableWorkgroups(state, userId), [state, userId]);
  const tasks = `/o/${encodeURIComponent(org)}/tasks`;
  // only the open ones while the hub can filter them (work management on); without it every own task, as before
  const openOnly = useStore(workManagementOn, app.store);
  const mineKey = openOnly ? MINE_OPEN_KEY : MINE_KEY;
  // the hub's number of them (rule E-58: never a count of the loaded rows), "N open" as the prototype's head
  const { counts } = useTaskCounts([org], mineKey, [], wgs);
  const mineCount =
    counts === null
      ? null
      : openOnly
        ? t('home.org.open', { count: formatNumber(counts.total, locale) })
        : formatNumber(counts.total, locale);
  return (
    <>
      <AttentionGroup
        org={org}
        category={waiting.category}
        filter={waiting.filter}
        title={t('home.card.waiting')}
        empty={t('home.card.waiting.empty')}
        state={state}
        userId={userId}
        directory={directory}
        now={now}
        limit={OVERVIEW_LIMIT}
        allTo={`${tasks}?situation=mine`}
        table
      />
      <section
        className="flex min-w-0 flex-col rounded-lg border border-gray-200 bg-white"
        aria-labelledby="home-card-mine"
        data-testid="home.card.mine"
      >
        <div className="flex min-h-10 min-w-0 flex-wrap items-center gap-x-2 gap-y-1 px-4 pb-2 pt-4">
          <h2 id="home-card-mine" className="min-w-0 text-lg font-bold tracking-tight">
            {t('home.card.mine')}
          </h2>
          {mineCount !== null && (
            <span
              className="font-mono text-xs text-gray-500"
              data-testid="home.card.mine.count"
              data-count={counts!.total}
            >
              {mineCount}
            </span>
          )}
          <span className="ml-auto flex items-center gap-2">
            <Link
              className="inline-flex min-h-11 items-center rounded px-2 text-sm font-medium text-gray-700 hover:bg-gray-100 md:min-h-8"
              to={openOnly ? `${tasks}?mine=1&open=1` : `${tasks}?mine=1`}
              data-testid="home.card.mine.all"
            >
              {t('home.all-tasks')}
            </Link>
          </span>
        </div>
        <div className="max-h-[480px] min-w-0 overflow-y-auto border-t border-gray-200" data-scroll-ok="">
          <TaskTable
            org={org}
            listId="tasks.overview"
            wgs={wgs}
            state={mineKey}
            showWorkgroup
            limit={OVERVIEW_LIMIT}
            layout="list"
            card={false}
            empty={<p className="px-4 py-4 text-sm text-gray-600">{t('home.card.mine.empty')}</p>}
          />
        </div>
      </section>
    </>
  );
}
