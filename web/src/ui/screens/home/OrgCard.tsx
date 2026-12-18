// The organization card of Home in the DFX Work design (the prototype's `PROTO.tileCard`, `pages/home.js`): the
// heading "Organization <name>", the hub's number of the organization's open tasks beside it and the way to its
// members, then the five task states as tiles in one row where they fit (at least 180 px each, 140 px below `md`):
// "Waiting for merge", "Waiting", "Running", "No agent" and "Finished today", each with its ring, its word and the hub's
// number (`counts.workStates` of `GET /v1/orgs/{org}/tasks/counts`: `by_work_state`, and `done_today` for the last
// tile; rule E-58 - the client adds nothing up). A hub of before DFX-WORK-STATES names none: every tile then shows "–".
// A tile is a switch: pressed, the tasks of that state stand below the tiles in the same card (the hub's filter
// `work_state`, `withWorkState`, so the rows are the tasks the hub counts for it), newest activity first, as the card
// table of the task list; "Finished today" lists the tasks closed since the start of the reader's day (the hub's
// attention list `situation=closed` with that `since`). A second click on the tile or "Clear" hides them.
import { useId, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import type { OrgState } from '../../../core/log/state';
import type { Directory } from '../../../core/tasks/directory';
import { readableWorkgroups } from '../../../core/tasks/overview';
import { WORK_STATES, type WorkState, withWorkState } from '../../../core/tasks/workStates';
import { RingMark } from '../../calm/ring';
import { useI18n } from '../../i18n';
import { useTaskCounts } from '../tasks/TaskCounters';
import { TaskTable } from '../tasks/TaskTable';
import { WORK_RING } from '../tasks/WorkStateLabel';
import { tileList } from '../../../core/attention/tiles';
import { useNow } from '../../countdown/useNow';
import { AttentionGroup } from './AttentionGroup';
import { useAcross } from './Overview';
import '../../../core/i18n/lazy/tasks';

const GHOST =
  'inline-flex min-h-11 items-center rounded px-2 text-sm font-medium text-gray-700 hover:bg-gray-100 ' +
  'focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 md:min-h-8';

/** The word of a tile: "Finished today" for the finished tasks, else the state's word. */
const tileLabel = (t: (key: string) => string, state: WorkState): string =>
  state === 'done' ? t('attention.overview.done') : t(`task.work-state.${state}`);

export interface OrgCardProps {
  readonly org: string;
  /** The organization's verified state and the user, as the page read them (`useOrgView`). */
  readonly state: OrgState;
  readonly userId: string;
  readonly directory: Directory;
}

export function OrgCard({ org, state, userId, directory }: OrgCardProps) {
  const { t, locale } = useI18n();
  const titleId = useId();
  const resultId = useId();
  const across = useAcross();
  const [shown, setShown] = useState<WorkState | null>(null);
  const wgs = useMemo(() => readableWorkgroups(state, userId), [state, userId]);
  // the hub's counters of the organization, as the task list reads them (no filter: every task of the organization)
  const { counts } = useTaskCounts([org], null, [], wgs);
  const states = counts?.workStates ?? null;
  const count = (name: WorkState): number | null =>
    states === null ? null : name === 'done' ? states.doneToday : states.byWorkState[name];
  const shownNumber = (value: number | null) => (value === null ? '–' : formatNumber(value, locale));
  // the hub's number of the organization's open tasks (its attention summary), never a sum of the tiles
  const open = across?.orgs.find((entry) => entry.org_id === org)?.summary.open_total ?? null;
  const name = directory.orgName ?? t('home.org.unnamed');
  const now = useNow(true, 30_000);
  const done = tileList('done', userId, now);
  const clear = (
    <button type="button" className={GHOST} onClick={() => setShown(null)} data-testid="home.org-card.clear">
      {t('home.org.clear')}
    </button>
  );
  return (
    <section
      className="flex min-w-0 flex-col rounded-lg border border-gray-200 bg-white"
      aria-labelledby={titleId}
      data-testid="home.org-card"
    >
      <div className="flex min-h-10 min-w-0 flex-wrap items-center gap-x-2 gap-y-1 px-4 pb-2 pt-4">
        <h2 id={titleId} className="min-w-0 text-base font-bold tracking-tight [overflow-wrap:anywhere]">
          {t('home.org.card', { name })}
        </h2>
        {open !== null && (
          <span className="font-mono text-xs text-gray-500" data-testid="home.org-card.open" data-count={open}>
            {t('home.org.open', { count: formatNumber(open, locale) })}
          </span>
        )}
        <span className="ml-auto flex items-center gap-2">
          <Link className={GHOST} to={`/o/${encodeURIComponent(org)}/members`} data-testid="home.org-card.members">
            {t('home.org.members')}
          </Link>
        </span>
      </div>
      <div
        role="group"
        aria-label={t('home.org.tiles')}
        // as many tiles as fit (180 px each, 140 px below `md`); from `lg` the five in one row: beside the full sidebar
        // the card is 762 px inside at 1100 px, too narrow for five of 180 px, so each takes a fifth (139 px there)
        className="grid min-w-0 auto-rows-fr grid-cols-[repeat(auto-fit,minmax(140px,1fr))] gap-2 px-4 pb-4 pt-2 md:grid-cols-[repeat(auto-fit,minmax(180px,1fr))] md:gap-4 lg:grid-cols-5"
        data-testid="home.org-card.tiles"
      >
        {WORK_STATES.map((name) => {
          const value = count(name);
          const pressed = shown === name;
          return (
            <button
              key={name}
              type="button"
              className="grid min-h-11 min-w-0 grid-cols-[minmax(0,1fr)_auto] items-center gap-2 rounded-lg border border-gray-200 bg-white px-4 py-2 text-left hover:border-gray-400 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 aria-pressed:border-blue-700 aria-pressed:bg-blue-50 md:min-h-24 md:grid-cols-1 md:grid-rows-[auto_1fr] md:items-stretch md:p-4"
              aria-pressed={pressed}
              aria-controls={pressed ? resultId : undefined}
              onClick={() => setShown(pressed ? null : name)}
              data-testid={`home.org-card.tile.${name}`}
              data-count={value ?? ''}
            >
              <span className="flex min-w-0 items-start gap-2 text-xs leading-4 text-gray-600 md:min-h-8">
                <RingMark kind={WORK_RING[name]} />
                <span className="min-w-0">{tileLabel(t, name)}</span>
              </span>
              <span
                className={`font-bold tabular-nums tracking-tight text-xl md:self-end md:text-[32px] md:leading-none ${
                  value === 0 || value === null ? 'text-gray-500' : 'text-gray-900'
                }`}
              >
                {shownNumber(value)}
              </span>
            </button>
          );
        })}
      </div>
      {shown === 'done' && (
        // "Finished today": the tasks of the organization closed since the start of the reader's day, the hub's list
        // `situation=closed` with that `since` (the attention list "Finished today" reads): the task list cannot
        // filter by the time of the close (`GET /v1/workgroups/{wg}/tasks` has no such parameter)
        <div
          id={resultId}
          className="flex min-w-0 flex-col border-t border-gray-200"
          data-testid="home.org-card.result"
        >
          <AttentionGroup
            org={org}
            category={done.category}
            filter={done.filter}
            title={tileLabel(t, 'done')}
            empty={t('home.org.empty')}
            state={state}
            userId={userId}
            directory={directory}
            now={now}
            total={count('done')}
            extra={clear}
            table="bare"
          />
        </div>
      )}
      {shown !== null && shown !== 'done' && (
        <div
          id={resultId}
          className="flex min-w-0 flex-col border-t border-gray-200"
          data-testid="home.org-card.result"
        >
          <div className="flex min-h-10 min-w-0 flex-wrap items-center gap-x-2 gap-y-1 px-4 pb-2 pt-4">
            <h2 className="min-w-0 text-base font-bold tracking-tight">{tileLabel(t, shown)}</h2>
            <span className="font-mono text-xs text-gray-500">{shownNumber(count(shown))}</span>
            <span className="ml-auto flex items-center gap-2">{clear}</span>
          </div>
          {/* at most 480 px high, the rows scroll inside (the prototype's `scroll: true`) */}
          <div className="max-h-[480px] min-w-0 overflow-y-auto" data-scroll-ok="">
            <TaskTable
              key={shown}
              org={org}
              listId="tasks.overview"
              wgs={wgs}
              state={withWorkState(null, shown)}
              showWorkgroup
              owner
              layout="list"
              card={false}
              empty={<p className="px-4 pb-4 text-sm text-gray-600">{t('home.org.empty')}</p>}
            />
          </div>
        </div>
      )}
    </section>
  );
}
