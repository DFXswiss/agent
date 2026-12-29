// The reader's own numbers on Home, below the organization card (ADR-3861): three tiles, each the hub's number (rule
// E-58: never a count of loaded rows) and as a whole the link to the page that lists what it counts. The start page
// lists no task itself.
//
// - "Tasks assigned to you" (`StepTile`, ADR-2911): what only the reader can do, across every organization, to the
//   sub-page `/o/:org/situation?show=steps`.
// - "Waiting for you" (the prototype's `forMe`: the reader's tasks that wait, or wait for the merge): the hub's filter
//   "My tasks" (`mine=1`) with the overview `waiting`, exactly the tasks whose state is "Waiting" or "Waiting for merge"
//   (the hub's `work_state` `waiting` and `merge`, `agent_hub.attention.read.work_state_clause`), to the Tasks page
//   filtered by them.
// - "My open tasks" (the prototype's `myOpen`): the hub's filter "My tasks", only the open ones while the hub can filter
//   them (work management on); without it "My tasks", every own task, to the Tasks page filtered the same way.
//
// The last two count this organization alone, so their links narrow the Tasks page to it as well (`org`; without it that
// page lists every organization of the user).
//
// The tiles always stand, also with 0, so the page does not move when a number comes. A number that is not known is a
// dash: while the hub counts the tasks again (KEPT-COUNTS) one note says so for both (`CountingNote`), and a failed read
// says that the numbers could not be read (`CountsFailed`).
import '../../../core/i18n/lazy/home';
import { useMemo } from 'react';
import type { OrgState } from '../../../core/log/state';
import { filterKey, MINE, withOpen } from '../../../core/tasks/filters';
import { readableWorkgroups } from '../../../core/tasks/overview';
import { workManagementOn } from '../../../core/work/features';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { CountingNote, CountsFailed, useTaskCounts } from '../tasks/TaskCounters';
import { StepTile } from './OpenSteps';
import { SummaryTile } from './SummaryTile';
import { WAITING_KEY } from './waiting';

export interface HomeCardsProps {
  readonly org: string;
  readonly state: OrgState;
  readonly userId: string;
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

export function HomeCards({ org, state, userId }: HomeCardsProps) {
  const { t } = useI18n();
  const { app } = useAppEnv();
  const wgs = useMemo(() => readableWorkgroups(state, userId), [state, userId]);
  const id = encodeURIComponent(org);
  // only the open ones while the hub can filter them (work management on); without it every own task, as before
  const openOnly = useStore(workManagementOn, app.store);
  const waiting = useTaskCounts([org], WAITING_KEY, [], wgs);
  const mine = useTaskCounts([org], openOnly ? MINE_OPEN_KEY : MINE_KEY, [], wgs);
  return (
    <div className="flex min-w-0 flex-col gap-2" data-testid="home.work">
      <div
        role="group"
        aria-label={t('home.work.tiles')}
        className="grid min-w-0 gap-2 md:grid-cols-3 md:gap-4"
        data-testid="home.work.tiles"
      >
        <StepTile org={org} />
        <SummaryTile
          label={t('home.card.waiting')}
          count={waiting.counts?.total ?? null}
          to={`/o/${id}/tasks?org=${id}&mine=1&overview=waiting`}
          testId="home.card.waiting"
        />
        <SummaryTile
          label={t(openOnly ? 'home.card.mine.open' : 'home.card.mine')}
          count={mine.counts?.total ?? null}
          to={openOnly ? `/o/${id}/tasks?org=${id}&mine=1&open=1` : `/o/${id}/tasks?org=${id}&mine=1`}
          testId="home.card.mine"
        />
      </div>
      <CountingNote loaded={waiting.counting === undefined ? mine : waiting} testId="home.work.counting" />
      <CountsFailed loaded={waiting.failed ? waiting : mine} testId="home.work.failed" />
    </div>
  );
}
