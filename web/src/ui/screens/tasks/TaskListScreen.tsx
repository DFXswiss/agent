// The tasks of a workgroup (06-web.md section 5.1, right `wg:read`), calm pages (rule E-70, ADR-796):
//
// - `/o/:org/w/:wg`, the landing page (`TaskListScreen`): the heading says these are the tasks of the workgroup; the
//   links to its settings (WEB-09), its pull requests and its whiteboard; the summary of the hub's counters (all tasks
//   and per status); "New task" as one control that opens the composer and "Capture task" (a task without an agent,
//   E-41) for users with `wg:write`, who also get "Optimize processes" (an analysis of this workgroup, ADR-097 section
//   6) under its labelled disclosure; then the ten tasks with the newest activity and "Show all {n}".
// - `/o/:org/w/:wg/all`, the sub-page (`TaskListAllScreen`): every task in the sub-page shell – the title search, the
//   state filter, the order, every other filter behind "More filters" of the shell's filter bar with their number, the
//   active ones as chips, the one "Reset" – and the windowed list with "Load more". Its filters and order stand in the
//   query of its address, the search text in the fragment.
//
// Both are the shared task table (`TaskTable.tsx`, also used by the task overview of the organization), its rows the
// card table of the DFX Work design (`TaskCardTable`: title, state, last activity; each title the link to its task). A
// workgroup
// the user cannot read is "not found" (existence is not revealed, 03-api.md section 1).
import { type ReactNode, useMemo } from 'react';
import { Link, useParams } from 'react-router-dom';
import { SEARCH_KEY, SORT_KEY } from '../../../core/calm/query';
import { formatNumber } from '../../../core/i18n';
import { WG } from '../../../core/log/state';
import { TASK_STATES } from '../../../core/tasks/countdown';
import { ORDERS } from '../../../core/tasks/filters';
import { writableWorkgroups } from '../../../core/tasks/send';
import { STATUSES } from '../../../core/tasks/tickets';
import { startNetFreeOn } from '../../../core/work/features';
import { AnalysisButton } from '../../analysis/AnalysisButton';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';
import { Disclosure } from '../../calm/Disclosure';
import type { FilterDef } from '../../calm/FilterBar';
import { FullListPage } from '../../calm/FullListPage';
import { useUrlFilters } from '../../calm/useQuery';
import { type Figure, Overview, OVERVIEW_LIMIT } from '../../calm/Overview';
import { Composer } from '../../composer/Composer';
import { useI18n } from '../../i18n';
import { Unlocking } from '../../unlock/Unlocking';
import { CaptureForm } from './CaptureForm';
import { useDirectory, useOrgView } from './hooks';
import { CountingNote, CountsFailed, type PickedWorkgroup, showAll, useTaskCounts } from './TaskCounters';
import { TaskTable } from './TaskTable';
import { hubKey, NO_FILTERS, TicketFilters, useTicketChips } from './TicketFilters';
import {
  NO_GITHUB,
  orderOf,
  STATE,
  stateOf,
  STATUS,
  TICKET_KEYS,
  ticketChanges,
  useAddressTickets,
} from './listAddress';
import '../../../core/i18n/lazy/analysis';
import '../../../core/i18n/lazy/wg-settings';
import '../../../core/i18n/lazy/tasks';
import '../../../core/i18n/lazy/tickets';
import { PAGE } from '../../calm/Page';

/** The ticket filters "More filters" holds with their own controls: every one but the status, which is a filter of
 *  the bar. */
const BAR_FILTERS: ReadonlySet<'status'> = new Set(['status'] as const);
/** The state of the list in its address: the search (`#q=`), the order (`?sort=`), the state and the hub's ticket
 *  filters, one key each (`listAddress.ts`). */
const KEYS: readonly string[] = [SEARCH_KEY, SORT_KEY, STATE, ...TICKET_KEYS];
/** What "Reset" clears in the address beyond the search and the two filters of the bar: the other ticket filters. */
const RESET = ticketChanges(NO_FILTERS);

/** What both pages of a workgroup need: its name and the user's rights, or what to show instead. */
function useWorkgroup(org: string, wg: string) {
  const { t } = useI18n();
  const { state, userId } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  if (state === null) {
    return {
      instead: (
        <p className="p-4" data-testid="tasks.loading">
          {t('tasks.loading')}
        </p>
      ),
    };
  }
  if (userId === null || !state.canRead(userId, WG, wg)) {
    return {
      instead: (
        <p className="p-4" data-testid="tasks.not-found">
          {t('tasks.not-found')}
        </p>
      ),
    };
  }
  const wgName = (id: string) => directory.workgroups.get(id) ?? t('tasks.wg.unnamed');
  return { instead: null, state, userId, wgName, name: wgName(wg), writer: state.canWriteWg(userId, wg) };
}

const LINK = 'flex min-h-11 items-center text-sm text-blue-800 underline';

export function TaskListScreen() {
  const { org, wg } = useParams() as { readonly org: string; readonly wg: string };
  const { t, locale } = useI18n();
  const found = useWorkgroup(org, wg);
  // the hub's counters of this workgroup (rule E-58): all its tasks and per ticket status
  const picked = useMemo((): PickedWorkgroup[] => [{ org, wg }], [org, wg]);
  const orgs = useMemo(() => [org], [org]);
  const wgs = useMemo(() => [wg], [wg]);
  const loaded = useTaskCounts(found.instead === null ? orgs : NO_ORGS, null, picked, wgs);
  const { counts } = loaded;
  const { app } = useAppEnv();
  const netFree = useStore(startNetFreeOn, app.store);
  if (found.instead !== null) return found.instead;
  const { state, userId, wgName, name, writer } = found;
  const base = `/o/${encodeURIComponent(org)}/w/${encodeURIComponent(wg)}`;
  const figure = (id: string, label: string, value: number | undefined): Figure => ({
    id,
    label,
    value: value === undefined ? '–' : formatNumber(value, locale),
  });
  const figures: Figure[] = [
    figure('total', t('tasks.filter.situation.all'), counts?.total),
    ...STATUSES.map((status) => figure(status, t(`tickets.status.${status}`), counts?.byStatus[status])),
  ];
  let create: ReactNode = null;
  if (writer) {
    create = (
      <>
        {/* one control that opens the composer and "Capture task" (`?new=1` names it in the address) */}
        <Disclosure summary={t('tasks.new')} urlKey="new" testId="tasks.new">
          <div className="flex min-w-0 flex-col gap-4">
            {/* the suggestion chips stood on the start page only; while the start page of net free is on (ADR-1189),
                which has no composer, they stand here */}
            <Composer org={org} wg={wg} suggestions={netFree} />
            <CaptureForm org={org} wgs={[wg]} name={wgName} />
          </div>
        </Disclosure>
        <Disclosure summary={t('tasks.analysis')} testId="tasks.analysis">
          <div className="flex min-w-0 flex-col items-start gap-2">
            <p className="text-sm text-gray-700">{t('analysis.intro')}</p>
            <AnalysisButton
              org={org}
              scope="wg"
              workgroups={writableWorkgroups(state, userId)}
              initial={wg}
              name={wgName}
            />
          </div>
        </Disclosure>
      </>
    );
  }
  return (
    <main className={PAGE} data-testid="tasks.screen">
      <div className="flex flex-wrap items-center justify-between gap-x-4">
        <h1 className="text-[26px] leading-8 font-bold tracking-tight" data-testid="tasks.title">
          {t('tasks.wg.title', { name })}
        </h1>
        <nav className="flex flex-wrap items-center gap-x-4" aria-label={t('tasks.wg.links')}>
          <Link className={LINK} to={`${base}/pulls`} data-testid="tasks.pulls">
            {t('tasks.wg.pulls')}
          </Link>
          <Link className={LINK} to={`${base}/whiteboard`} data-testid="tasks.whiteboard">
            {t('tasks.wg.whiteboard')}
          </Link>
          <Link className={LINK} to={`${base}/settings`} data-testid="tasks.settings">
            {t('wg-settings.link')}
          </Link>
        </nav>
      </div>
      <Unlocking org={org} wg={wg} />
      <Overview figures={figures} {...showAll(loaded, `${base}/all`, t('tasks.show-all'))} testId="tasks.summary">
        <CountsFailed loaded={loaded} />
        <CountingNote loaded={loaded} testId="tasks.summary.counting" />
        {create}
        <TaskTable
          org={org}
          wgs={[wg]}
          state={null}
          // the card table of the DFX Work design, as the Tasks page (title, state, last activity: one workgroup)
          layout="list"
          // a row shows its task in the preview, as on the Tasks page: its facts (the ticket fields, "No PR") stand
          // there, not in the row
          preview
          limit={OVERVIEW_LIMIT}
          empty={<p className="text-gray-600">{t('tasks.empty')}</p>}
        />
      </Overview>
    </main>
  );
}

const NO_ORGS: readonly string[] = [];

/**
 * The sub-page `/o/:org/w/:wg/all`: every task of the workgroup in the sub-page shell, whose one filter bar holds
 * every filter (ADR-796 C5) – the title search, the state and "More filters" with the ticket status, the other ticket
 * filters with their own controls and the number of active ones; each active filter a chip, and the one "Reset". The
 * state of the list stands in its address (C4): the filters and the order in the query, the opened "More filters" as
 * `?filters=1`, the search text in the fragment, which a browser never sends (D-796-4); the GitHub organisation and
 * repository, sealed free texts, stay in the page's state.
 */
export function TaskListAllScreen() {
  const { org, wg } = useParams() as { readonly org: string; readonly wg: string };
  const found = useWorkgroup(org, wg);
  if (found.instead !== null) return found.instead;
  return <AllTasks org={org} wg={wg} name={found.name} />;
}

function AllTasks({ org, wg, name }: { readonly org: string; readonly wg: string; readonly name: string }) {
  const { t } = useI18n();
  const { values: address, write } = useUrlFilters(KEYS);
  const search = address[SEARCH_KEY]!;
  const filter = stateOf(address);
  const { tickets, setTickets, setGithub } = useAddressTickets(address, write);
  // the filters with controls of their own that are set, each a chip of the bar
  const chips = useTicketChips(org, tickets, setTickets, BAR_FILTERS);
  // the filters of the bar itself (C5): the state beside the title search, the ticket status behind "More filters"
  const filters = useMemo(
    (): FilterDef[] => [
      {
        key: STATE,
        label: t('tasks.filter.label'),
        options: TASK_STATES.map((value) => ({ value, label: t(`tasks.state.${value}`) })),
      },
      {
        key: STATUS,
        label: t('tickets.field.status'),
        options: STATUSES.map((value) => ({ value, label: t(`tickets.status.${value}`) })),
      },
    ],
    [t],
  );
  // the orders of the list (C4, `?sort=`), the ones the task list of the organization offers
  const sorts = useMemo(() => ORDERS.map((id) => ({ id, label: t(`tasks.order.${id}`) })), [t]);
  const filtered = search.trim() !== '' || filter !== null || tickets.status !== '' || chips.length > 0;
  return (
    <FullListPage
      title={t('tasks.wg.all', { name })}
      back={{
        to: `/o/${encodeURIComponent(org)}/w/${encodeURIComponent(wg)}`,
        label: t('tasks.wg.title', { name }),
      }}
      testId="tasks.all"
      search
      searchLabel={t('tasks.search.label')}
      searchPlaceholder={t('tasks.search.placeholder')}
      filters={filters}
      custom={{
        controls: <TicketFilters org={org} values={tickets} onChange={setTickets} hidden={BAR_FILTERS} />,
        chips,
        reset: RESET,
        onReset: () => setGithub(NO_GITHUB),
      }}
      // `?filters=1` names the opened filters in the address (C6)
      moreKey="filters"
      sorts={sorts}
      body={() => (
        <>
          <Unlocking org={org} wg={wg} />
          <TaskTable
            org={org}
            wgs={[wg]}
            state={hubKey(filter, tickets, orderOf(address))}
            search={search}
            githubOrg={tickets.githubOrg}
            githubRepo={tickets.githubRepo}
            layout="list"
            preview
            empty={
              filtered ? (
                <p className="text-gray-700">{t('tasks.overview.no-match')}</p>
              ) : (
                <p className="text-gray-600">{t('tasks.empty')}</p>
              )
            }
          />
        </>
      )}
    />
  );
}
