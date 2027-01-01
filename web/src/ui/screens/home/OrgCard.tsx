// The organization card of Home in the DFX Work design (the prototype's `PROTO.tileCard`, `pages/home.js`): the
// heading "Organization <name>", the hub's number of the organization's open tasks beside it and the way to its
// members, then five task states as tiles, as many in a row as fit (at least 180 px each, 140 px below `md`):
// "Waiting for merge", "Waiting", "Running", "No agent" and "Finished today", and below them one line with the two of
// ADR-4759, "Goes on by itself" and "Not known" (the page's summary stays at six figures, C14), each with its ring, its
// word and the hub's number (`counts.workStates` of `GET /v1/orgs/{org}/tasks/counts`: `by_work_state`, and
// `done_today` for the last tile; rule E-58 - the client adds nothing up). A hub of before DFX-WORK-STATES names none: every tile then shows "–".
// While the hub counts the tasks again (KEPT-COUNTS, `counting`) every tile shows "–" too, and the card says that the
// tasks are being counted (`CountingNote`), never an earlier figure; after a failed read it says that they could not be
// read (`CountsFailed`).
// A tile is the link to the tasks it counts (ADR-3861: the start page lists no task): the list page narrowed to this
// organization (`org`; without it that page lists every organization of the user) with the hub's filter `work_state`,
// and for "Finished today" its filter `done_today`, so the rows there are the tasks the hub counts for it.
import '../../../core/i18n/lazy/home';
import { useId, useMemo } from 'react';
import { Link } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import type { OrgState } from '../../../core/log/state';
import type { Directory } from '../../../core/tasks/directory';
import { readableWorkgroups } from '../../../core/tasks/overview';
import { WAIT_STATES, WORK_STATES, type WorkState } from '../../../core/tasks/workStates';
import { RingMark } from '../../calm/ring';
import { useI18n } from '../../i18n';
import { CountingNote, CountsFailed, useTaskCounts } from '../tasks/TaskCounters';
import { WORK_RING } from '../tasks/WorkStateLabel';
import { CARD_BUTTON } from './HomeCards';
import { useAcross } from './Overview';
import { SummaryTile } from './SummaryTile';
import '../../../core/i18n/lazy/tasks';

/** The states of the line below the tiles (ADR-4759), and the five that are tiles: with the first tile of the page they
 *  are its summary of six figures (C14). */
const LINE_STATES = WORK_STATES.filter((name) => WAIT_STATES.includes(name));
const TILE_STATES = WORK_STATES.filter((name) => !WAIT_STATES.includes(name));

/** The word of a tile: "Finished today" for the finished tasks, else the state's word. */
const tileLabel = (t: (key: string) => string, state: WorkState): string =>
  state === 'done' ? t('attention.overview.done') : t(`task.work-state.${state}`);

/** The list page of the tasks of this organization with the filter of a tile (`OverviewScreen`). */
const tileList = (org: string, state: WorkState): string => {
  const id = encodeURIComponent(org);
  return state === 'done'
    ? `/o/${id}/tasks/all?org=${id}&done_today=1`
    : `/o/${id}/tasks/all?org=${id}&work_state=${state}`;
};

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
  const across = useAcross();
  const wgs = useMemo(() => readableWorkgroups(state, userId), [state, userId]);
  // the hub's counters of the organization, as the task list reads them (no filter: every task of the organization)
  const loaded = useTaskCounts([org], null, [], wgs);
  const { counts } = loaded;
  const states = counts?.workStates ?? null;
  const count = (name: WorkState): number | null =>
    states === null ? null : name === 'done' ? states.doneToday : states.byWorkState[name];
  // the hub's number of the organization's open tasks (its attention summary), never a sum of the tiles
  const open = across?.orgs.find((entry) => entry.org_id === org)?.summary.open_total ?? null;
  const name = directory.orgName ?? t('home.org.unnamed');
  return (
    <section
      className="flex min-w-0 flex-col rounded-lg border border-gray-200 bg-white"
      aria-labelledby={titleId}
      data-testid="home.org-card"
    >
      <div className="flex min-h-10 min-w-0 flex-wrap items-center gap-x-2 gap-y-1 px-4 pb-2 pt-4">
        <h2 id={titleId} className="min-w-0 text-lg font-bold tracking-tight [overflow-wrap:anywhere]">
          {t('home.org.card', { name })}
        </h2>
        {open !== null && (
          <span className="font-mono text-xs text-gray-500" data-testid="home.org-card.open" data-count={open}>
            {t('home.org.open', { count: formatNumber(open, locale) })}
          </span>
        )}
        <span className="ml-auto flex items-center gap-2">
          <Link
            className={CARD_BUTTON}
            to={`/o/${encodeURIComponent(org)}/members`}
            data-testid="home.org-card.members"
          >
            {t('home.org.members')}
          </Link>
        </span>
      </div>
      <div
        role="group"
        aria-label={t('home.org.tiles')}
        // as many tiles as fit (180 px each, 140 px below `md`); from `lg` the five stand in one row
        className="grid min-w-0 auto-rows-fr grid-cols-[repeat(auto-fit,minmax(140px,1fr))] gap-2 px-4 pb-4 pt-2 md:grid-cols-[repeat(auto-fit,minmax(180px,1fr))] md:gap-4 lg:grid-cols-5"
        data-testid="home.org-card.tiles"
      >
        {TILE_STATES.map((name) => (
          <SummaryTile
            key={name}
            label={tileLabel(t, name)}
            mark={<RingMark kind={WORK_RING[name]} />}
            count={count(name)}
            to={tileList(org, name)}
            testId={`home.org-card.tile.${name}`}
          />
        ))}
      </div>
      <p
        className="-mt-2 flex min-w-0 flex-wrap items-center gap-x-4 px-4 pb-4 text-sm text-gray-600"
        data-testid="home.org-card.waits"
      >
        {LINE_STATES.map((name) => {
          const found = count(name);
          return (
            <Link
              key={name}
              className="inline-flex min-h-11 items-center gap-2 hover:underline md:min-h-8"
              to={tileList(org, name)}
              data-testid={`home.org-card.line.${name}`}
              data-count={found ?? ''}
            >
              <RingMark kind={WORK_RING[name]} />
              {tileLabel(t, name)}
              <span className="font-mono">{found === null ? '–' : formatNumber(found, locale)}</span>
            </Link>
          );
        })}
      </p>
      {/* every tile shows a dash while the hub counts the tasks again (KEPT-COUNTS) and after a failed read: the card
          says why */}
      <CountingNote loaded={loaded} testId="home.org-card.counting" className="-mt-2 px-4 pb-4" />
      <CountsFailed loaded={loaded} testId="home.org-card.failed" className="-mt-2 px-4 pb-4" />
    </section>
  );
}
