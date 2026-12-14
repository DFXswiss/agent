// The landing page of the tasks (route `/o/:org/tasks`, right `org:member`; 06-web.md section 5.1a), a calm page
// (rule E-70, ADR-796): what a person sees who opens "Tasks" – the summary, then the ten newest tasks, and the way to
// the full list. Nothing here is a second view of the tasks: the rows are the first rows of the full list
// (`/o/:org/tasks/all`, `OverviewScreen.tsx`), which holds the table, the board, the saved views, every filter and the
// capture form.
//
// - The summary (C14): at most six figures, each the hub's (`useTaskCounts`, rule E-58) over every organization of the
//   user – all tasks, the three ticket statuses and the urgent ones. A figure leads to the full list with that filter
//   set (`?status=`, `?urgency=`).
// - One quiet control, the situation (`?situation=mine|blocked|working|done`, as before): chosen, the list shows the
//   first ten tasks of that situation of the route's organization (the hub's attention list) and "Show all {n}" with
//   the hub's counter of that situation in this organization.
// - The list (C3): the ten tasks with the newest activity across the readable workgroups, one row each (title once,
//   workgroup, the hub's status mark, owner, relative time), then "Show all {n}" with the hub's number.
// - "Capture task" leads to the capture form of the full list (`?capture=1`).
// An address that names a saved view or the grouping by responsible person (`?view=`, `?group=person`) names the
// full list: it opens there, so links and bookmarks from before keep working (C6).
// While the hub has the start page of net free on (ADR-1189), whose page shows no task, the page also keeps what only
// the start page offered (`StartViews`): its lists by situation and by person (links to their sub-pages, the
// situations with the hub's numbers of their tiles and the open total behind one closed control), "Process analysis"
// of the organization for a user who may write a workgroup and the start page's read-only note for one who may write
// none. Its empty state then leads with "Create a task in <workgroup>" to "New task" of the workgroup
// `newTaskTarget` names (the default one first, else the first one the user may write), and offers nothing to create
// for a user who may write none.
import { useMemo } from 'react';
import { Link, Navigate, useParams, useSearchParams } from 'react-router-dom';
import {
  isSituation,
  type Situation,
  SITUATION_FIELD,
  SITUATIONS,
  situationList,
} from '../../../core/attention/situation';
import { tileCount, TILES } from '../../../core/attention/tiles';
import { startNetFreeOn } from '../../../core/work/features';
import { AnalysisButton } from '../../analysis/AnalysisButton';
import { Disclosure } from '../../calm/Disclosure';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';
import { countsScope } from '../../../core/tasks/counts';
import { formatNumber } from '../../../core/i18n';
import type { OrgState } from '../../../core/log/state';
import type { Directory } from '../../../core/tasks/directory';
import { readableWorkgroups } from '../../../core/tasks/overview';
import { newTaskTarget, writableWorkgroups } from '../../../core/tasks/send';
import { STATUSES } from '../../../core/tasks/tickets';
import { FilterBar, type FilterDef } from '../../calm/FilterBar';
import { type Figure, Overview, OVERVIEW_LIMIT } from '../../calm/Overview';
import { useQueryParam } from '../../calm/useQuery';
import { useNow } from '../../countdown/useNow';
import { useI18n } from '../../i18n';
import { AttentionGroup } from '../home/AttentionGroup';
import { useSummary } from '../home/hooks';
import { TileHint, useAcross } from '../home/Overview';
import { useDirectory, useOrgView } from './hooks';
import { CountsFailed, showAll, useTaskCounts } from './TaskCounters';
import { TaskTable } from './TaskTable';
import { useUserOrgs } from './tickets';
import '../../../core/i18n/lazy/analysis';
import '../../../core/i18n/lazy/mainagent';
import '../../../core/i18n/lazy/tasks';
import '../../../core/i18n/lazy/tickets';

const SITUATION = 'situation';
const TEXT_LINK = 'flex min-h-11 items-center text-sm text-blue-800 underline';
/** What the address of the full list carries: a saved view, the grouping by responsible person and "My tasks" (a
 *  link of before the full list had its own address). */
const FULL_LIST_KEYS = ['view', 'group', 'mine'] as const;
const FIGURE_LINK =
  '-my-1 inline-flex min-h-11 min-w-11 items-center underline decoration-gray-400 underline-offset-4 ' +
  'focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700';

export function TasksLandingScreen() {
  const { org } = useParams() as { readonly org: string };
  const { t, locale } = useI18n();
  const { state, userId } = useOrgView(org);
  const { all, logs } = useUserOrgs(org);
  const directory = useDirectory(org, state !== null);
  const now = useNow(true, 30_000);
  const [params] = useSearchParams();
  const [asked, setSituation] = useQueryParam(SITUATION);
  const situation = isSituation(asked) ? asked : null;
  const { app } = useAppEnv();
  const netFree = useStore(startNetFreeOn, app.store);
  // every readable workgroup of every organization with a verified log, as the full list lists them
  const verified = all.filter((id) => logs.has(id));
  const places =
    userId === null
      ? []
      : verified.flatMap((id) => readableWorkgroups(logs.get(id)!, userId).map((wg) => ({ org: id, wg })));
  const wgs = places.map((item) => item.wg);
  // the hub counts what the database holds over every organization of the user (`countsScope`, as the full list)
  const scope = countsScope(all, [], places, []);
  const loaded = useTaskCounts(all, null, scope.picked, wgs, scope.excluded);
  const { counts } = loaded;
  const filters = useMemo(
    (): FilterDef[] => [
      {
        key: SITUATION,
        label: t('tasks.filter.situation'),
        options: SITUATIONS.map((name) => ({ value: name, label: t(`attention.counter.${name}`) })),
      },
    ],
    [t],
  );
  const loading = (
    <p className="p-4" data-testid="tasks.loading">
      {t('tasks.loading')}
    </p>
  );
  // until the route's log is verified and the user is known (two checks, KOR-32: each condition on its own)
  if (state === null) return loading;
  if (userId === null) return loading;
  const base = `/o/${encodeURIComponent(org)}/tasks`;
  const writable = writableWorkgroups(state, userId);
  const wgName = (id: string) => directory.workgroups.get(id) ?? t('tasks.wg.unnamed');
  // the composer of a first task: on the start page, or – while the start page of net free is on, which has none
  // (ADR-1189) – behind "New task" of the workgroup the start page's composer preselected (`newTaskTarget`); a user
  // who may write no workgroup gets no way there (the note of `StartViews` says why)
  const create = netFree ? newTaskTarget(org, state, userId) : { wg: null, to: `/o/${encodeURIComponent(org)}` };
  if (FULL_LIST_KEYS.some((key) => params.has(key)))
    return <Navigate replace to={`${base}/all?${params.toString()}`} />;
  const figure = (id: string, label: string, value: number | undefined, query: string): Figure => ({
    id,
    label,
    value: (
      <Link className={FIGURE_LINK} to={`${base}/all${query}`} data-testid={`tasks.summary.link.${id}`}>
        {value === undefined ? '–' : formatNumber(value, locale)}
      </Link>
    ),
  });
  const figures: Figure[] = [
    figure('total', t('tasks.filter.situation.all'), counts?.total, ''),
    ...STATUSES.map((status) =>
      figure(status, t(`tickets.status.${status}`), counts?.byStatus[status], `?status=${status}`),
    ),
    figure('urgent', t('tickets.urgency.urgent'), counts?.byUrgency.urgent, '?urgency=urgent'),
  ];
  return (
    <main className="mx-auto flex w-full min-w-0 max-w-5xl flex-col gap-3 p-4" data-testid="tasks.landing">
      <div className="flex flex-col justify-between gap-x-4 gap-y-2 md:flex-row md:items-start">
        <div className="flex min-w-0 flex-col gap-1">
          <h1 className="text-xl font-semibold" data-testid="tasks.landing.title">
            {t('tasks.overview.title')}
          </h1>
          <p className="text-sm text-gray-700">{t('tasks.overview.intro')}</p>
        </div>
        {writable.length > 0 && (
          <Link
            className="flex min-h-11 shrink-0 items-center self-start rounded border border-blue-700 px-4 text-blue-800 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700"
            to={`${base}/all?capture=1`}
            data-testid="tasks.landing.capture"
          >
            {t('tickets.capture.open')}
          </Link>
        )}
      </div>
      <Overview
        figures={figures}
        testId="tasks.summary"
        {...(situation === null && showAll(loaded, `${base}/all`, t('tasks.show-all')))}
      >
        <CountsFailed loaded={loaded} />
        <FilterBar
          filters={filters}
          values={{ [SITUATION]: situation ?? '' }}
          onChange={(_key, value) => setSituation(value)}
          onReset={() => setSituation(null)}
          testId="tasks.bar"
        />
        {situation === null ? (
          <TaskTable
            org={org}
            orgs={verified}
            listId="tasks.overview"
            wgs={wgs}
            state={null}
            showWorkgroup
            limit={OVERVIEW_LIMIT}
            empty={
              <div className="flex flex-col items-start gap-2 text-gray-700">
                <p>{t('tasks.overview.empty')}</p>
                {create !== null && (
                  <>
                    <p>{t(netFree ? 'tasks.overview.how.workgroup' : 'tasks.overview.how')}</p>
                    <Link
                      className="flex min-h-11 items-center rounded bg-blue-700 px-4 text-white"
                      to={create.to}
                      data-testid="tasks.overview.create"
                    >
                      {create.wg === null
                        ? t('tasks.overview.create')
                        : t('tasks.overview.create.workgroup', { wg: wgName(create.wg) })}
                    </Link>
                  </>
                )}
              </div>
            }
          />
        ) : (
          <SituationEntries
            key={situation}
            org={org}
            situation={situation}
            state={state}
            userId={userId}
            directory={directory}
            now={now}
            allTo={`${base}/all?situation=${situation}`}
          />
        )}
      </Overview>
      {netFree && <StartViews org={org} writable={writable} name={wgName} />}
    </main>
  );
}

/**
 * What the start page offered beyond the figure of net free, while the hub has the start page of net free on (ADR-1189:
 * the start page shows that figure and its course only), so nothing becomes unreachable: the lists of the start page
 * by situation and by person on their sub-pages (`/o/:org/situation?show=…`, `/o/:org/people`), each situation with
 * the hub's number of its tile and what it means (`TileHint`), and the open total behind one closed control, and "Process analysis" of the whole
 * organization for a user who writes in a workgroup – the start page's note for one who writes none.
 */
function StartViews(props: {
  readonly org: string;
  readonly writable: readonly string[];
  readonly name: (id: string) => string;
}) {
  const { org, writable } = props;
  const { t, locale } = useI18n();
  // the counters of the start page's tiles over every org of the user, kept current as there (`useAcross`)
  const across = useAcross();
  const counts = across?.total ?? null;
  const requests = across?.subscription_requests ?? 0;
  return (
    <div className="flex min-w-0 flex-wrap items-start gap-x-6 gap-y-1" data-testid="tasks.start-views">
      <Disclosure summary={t('mainagent.switch.situation')} inline testId="tasks.situations">
        {/* the hub's numbers of the start page's tiles (`tileCount`): the open tasks over every org of the user, and
            each situation with its number – "Needs a decision" with the subscriptions that need their owner */}
        <p className="text-sm text-gray-700" data-testid="tasks.situations.total" data-count={counts?.open_total ?? ''}>
          {counts === null
            ? t('attention.overview.scope')
            : t('attention.overview.total', { count: formatNumber(counts.open_total, locale) })}
        </p>
        <ul className="grid min-w-0 grid-cols-1 gap-x-6 sm:grid-cols-2" aria-label={t('mainagent.switch.situation')}>
          {TILES.map((tile) => {
            const count = tileCount(tile, counts, requests);
            return (
              // beside the link what the situation means, as the start page said it (`TileHint`)
              <li key={tile} className="flex min-w-0 flex-wrap items-center gap-x-3">
                <Link
                  className={TEXT_LINK}
                  to={`/o/${encodeURIComponent(org)}/situation?show=${tile}`}
                  data-testid="tasks.situation.link"
                  data-tile={tile}
                  data-count={count ?? ''}
                >
                  {t(`attention.overview.${tile}`)}: {count === null ? '–' : formatNumber(count, locale)}
                </Link>
                <TileHint name={tile} testId="tasks.situation.hint" />
              </li>
            );
          })}
        </ul>
      </Disclosure>
      <Link className={TEXT_LINK} to={`/o/${encodeURIComponent(org)}/people`} data-testid="tasks.people">
        {t('mainagent.switch.person')}
      </Link>
      {writable.length > 0 ? (
        <Disclosure summary={t('tasks.analysis')} inline testId="tasks.org-analysis">
          <div className="flex min-w-0 flex-col items-start gap-2">
            <p className="text-sm text-gray-700">{t('analysis.intro')}</p>
            <AnalysisButton org={org} scope="org" workgroups={writable} initial={writable[0]!} name={props.name} />
          </div>
        </Disclosure>
      ) : (
        // the note the start page gave a user who may write no workgroup, instead of "New task"
        <p className="flex min-h-11 items-center text-sm text-gray-700" data-testid="home.read-only">
          {t('home.read-only')}
        </p>
      )}
    </div>
  );
}

/**
 * The first ten entries of a chosen situation with "Show all {n}": the number is the hub's counter of that situation
 * in the route's organization (`SITUATION_FIELD` of its attention summary, rule E-58), kept current as the counters
 * of the start page are (`useSummary`); while the hub has not answered, the link names no number.
 */
function SituationEntries(props: {
  readonly org: string;
  readonly situation: Situation;
  readonly state: OrgState;
  readonly userId: string;
  readonly directory: Directory;
  readonly now: number;
  readonly allTo: string;
}) {
  const { org, situation } = props;
  const { t } = useI18n();
  const summary = useSummary(org);
  const list = situationList(situation, props.userId, props.now);
  return (
    <AttentionGroup
      org={org}
      category={list.category}
      filter={list.filter}
      title={t(`attention.counter.${situation}`)}
      empty={t(`tasks.situation.empty.${situation}`)}
      state={props.state}
      userId={props.userId}
      directory={props.directory}
      now={props.now}
      limit={OVERVIEW_LIMIT}
      allTo={props.allTo}
      total={summary?.[SITUATION_FIELD[situation]] ?? null}
    />
  );
}
