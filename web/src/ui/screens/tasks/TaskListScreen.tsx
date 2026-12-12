// The tasks of a workgroup (06-web.md section 5.1, right `wg:read`), calm pages (rule E-70, ADR-796):
//
// - `/o/:org/w/:wg`, the landing page (`TaskListScreen`): the heading says these are the tasks of the workgroup; the
//   links to its settings (WEB-09), its pull requests and its whiteboard; the summary of the hub's counters (all tasks
//   and per status); "New task" as one control that opens the composer and "Capture task" (a task without an agent,
//   E-41) for users with `wg:write`, who also get "Optimize processes" (an analysis of this workgroup, ADR-097 section
//   6) under its labelled disclosure; then the ten tasks with the newest activity and "Show all {n}".
// - `/o/:org/w/:wg/all`, the sub-page (`TaskListAllScreen`): every task in the sub-page shell – the title search, the
//   state and ticket-status filters, the order, the other filters behind "More filters" with their number, the active
//   ones as chips, "Reset" – and the windowed list with "Load more". Its filters and order stand in the query of its
//   address, the search text in the fragment.
//
// Both are the shared task table (`TaskTable.tsx`, also used by the task overview of the organization). A workgroup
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
import { AnalysisButton } from '../../analysis/AnalysisButton';
import { Disclosure } from '../../calm/Disclosure';
import type { FilterDef } from '../../calm/FilterBar';
import { FullListPage } from '../../calm/FullListPage';
import { type Figure, Overview, OVERVIEW_LIMIT } from '../../calm/Overview';
import { Composer } from '../../composer/Composer';
import { useI18n } from '../../i18n';
import { Unlocking } from '../../unlock/Unlocking';
import { CaptureForm } from './CaptureForm';
import { ActiveChips, type Chip } from './FilterChips';
import { useDirectory, useOrgView } from './hooks';
import { CountsFailed, type PickedWorkgroup, showAll, useTaskCounts } from './TaskCounters';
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
  useListAddress,
} from './useListAddress';
import '../../../core/i18n/lazy/analysis';
import '../../../core/i18n/lazy/wg-settings';
import '../../../core/i18n/lazy/tasks';
import '../../../core/i18n/lazy/tickets';

export interface TaskListProps {
  readonly org: string;
  readonly wg: string;
}

/** The ticket filters "More filters" holds: every one but the status, which the bar shows. */
const BAR_FILTERS: ReadonlySet<'status'> = new Set(['status'] as const);
/** The state of the list in its address: the search (`#q=`), the order (`?sort=`), the state and the hub's ticket
 *  filters, one key each (`useListAddress.ts`). */
const KEYS: readonly string[] = [SEARCH_KEY, SORT_KEY, STATE, ...TICKET_KEYS];

/**
 * Every task of a workgroup with its filters and paging (the body of the sub-page `TaskListAllScreen`, whose shell
 * holds the three visible controls – the title search, the state and the ticket status – and the order): the other
 * ticket filters behind "More filters" with the number of active ones, each active one a chip, and "Reset" (ADR-796
 * C5). The state of the list stands in its address (C4): the filters and the order in the query, the search text in
 * the fragment, which a browser never sends (D-796-4); the GitHub organisation and repository, sealed free texts,
 * stay in the page's state.
 */
export function TaskList({ org, wg }: TaskListProps) {
  const { t, locale } = useI18n();
  const [address, write] = useListAddress(KEYS);
  const search = address[SEARCH_KEY]!;
  const filter = stateOf(address);
  const { tickets, setTickets, setGithub } = useAddressTickets(address, write);
  // every filter cleared: the ones of the address in one change of it
  const reset = () => {
    write({ [SEARCH_KEY]: null, [STATE]: null, ...ticketChanges(NO_FILTERS) });
    setGithub(NO_GITHUB);
  };
  // the filters behind "More filters" that are set, each with the control that clears it
  const hidden: Chip[] = useTicketChips(org, tickets, setTickets, BAR_FILTERS);
  const filtered = search.trim() !== '' || filter !== null || tickets.status !== '' || hidden.length > 0;
  return (
    <div className="flex min-w-0 flex-col gap-3">
      <Disclosure
        summary={t('tasks.filters.more')}
        {...(hidden.length > 0 && { hint: t('tasks.filters.active', { count: formatNumber(hidden.length, locale) }) })}
        // `?filters=1` names the opened filters in the address (C6)
        urlKey="filters"
        testId="tasks.filters.more"
      >
        <TicketFilters org={org} values={tickets} onChange={setTickets} hidden={BAR_FILTERS} />
      </Disclosure>
      {/* "Reset" clears every filter of the list while one behind "More filters" is set (the bar's own "Reset" clears
          the search and its two filters) */}
      <ActiveChips chips={hidden} {...(hidden.length > 0 && { onReset: reset })} />
      <TaskTable
        org={org}
        wgs={[wg]}
        state={hubKey(filter, tickets, orderOf(address))}
        search={search}
        githubOrg={tickets.githubOrg}
        githubRepo={tickets.githubRepo}
        empty={
          filtered ? (
            <p className="text-gray-700">{t('tasks.overview.no-match')}</p>
          ) : (
            <p className="text-gray-600">{t('tasks.empty')}</p>
          )
        }
      />
    </div>
  );
}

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
          <div className="flex min-w-0 flex-col gap-3">
            <Composer org={org} wg={wg} />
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
    <main className="mx-auto flex w-full min-w-0 max-w-3xl flex-col gap-3 p-4" data-testid="tasks.screen">
      <div className="flex flex-wrap items-center justify-between gap-x-4">
        <h1 className="text-xl font-semibold" data-testid="tasks.title">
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
        {create}
        <TaskTable
          org={org}
          wgs={[wg]}
          state={null}
          limit={OVERVIEW_LIMIT}
          empty={<p className="text-gray-600">{t('tasks.empty')}</p>}
        />
      </Overview>
    </main>
  );
}

const NO_ORGS: readonly string[] = [];

/** The sub-page `/o/:org/w/:wg/all`: every task of the workgroup in the sub-page shell. */
export function TaskListAllScreen() {
  const { org, wg } = useParams() as { readonly org: string; readonly wg: string };
  const { t } = useI18n();
  const found = useWorkgroup(org, wg);
  // the three visible filter controls (C5) of the shell: the title search, the state and the ticket status
  const filters = useMemo(
    (): FilterDef[] => [
      {
        key: STATE,
        label: t('tasks.filter.label'),
        options: TASK_STATES.map((name) => ({ value: name, label: t(`tasks.state.${name}`) })),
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
  if (found.instead !== null) return found.instead;
  return (
    <FullListPage
      title={t('tasks.wg.all', { name: found.name })}
      back={{
        to: `/o/${encodeURIComponent(org)}/w/${encodeURIComponent(wg)}`,
        label: t('tasks.wg.title', { name: found.name }),
      }}
      testId="tasks.all"
      search
      searchLabel={t('tasks.search.label')}
      filters={filters}
      sorts={sorts}
      body={() => (
        <>
          <Unlocking org={org} wg={wg} />
          <TaskList org={org} wg={wg} />
        </>
      )}
    />
  );
}
