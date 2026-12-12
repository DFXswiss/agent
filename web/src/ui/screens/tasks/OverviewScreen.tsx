// The task dashboard (ADR-108; built on the task overview of KOR-32, route `/o/:org/tasks`, right `org:member`):
// every task the user can read, in every organization of `GET /v1/me` whose log is verified and every workgroup there
// the user can read (from the verified membership logs; the others are never requested) – captured tasks without an
// agent and agent tasks in the List | Table | Board view; the board's four columns are the attention overview groups
// waiting, working, no agent and closed. Filters: organization, workgroup (only those lists are loaded), state, the
// hub's nine situations (HOT-53), status, urgency (the priority), person and topic (hub side), "only mine", the title
// search and the GitHub organisation and repository (in the browser: sealed; bounded per request, `scan.ts`). Order:
// latest activity, newest, or most urgent first. The closed "More filters and figures" card contains the counters per
// situation, status and urgency (`TaskCounters.tsx`); a click on one filters. "Capture task"
// records a task without an agent in a writable workgroup of the route's organization (E-41).
// While the hub has work management on, the list and the table group also by responsible person (06-web.md section
// 5.1a: the person, else the signed opener; each header with the hub's open tasks of the person and those active now,
// `usePeopleCounts`), and "Only open tasks" narrows to the statuses todo and inProgress; the start page's link opens
// both at once (`?group=person`).
// The state of the list stands in its address (ADR-796 C4 and C5, `useListAddress.ts`), so a reload or a link leads
// to the same view: every filter with closed values or IDs under its own key in the query (`state`, `status`,
// `urgency`, `overview`, `assignee`, `topic`, `mine`, `open`, `org`, `wg`, the order as `sort`, the opened capture
// form as `capture`, the saved view as `view`), the search text in the fragment (`#q=`, which a browser never sends:
// D-796-4), and also the labels (`labels`), "Only not unique" (`not_unique`) and the table's column filters with
// closed values (`f.<column>`: chosen options, valid ranges, yes / no / empty). The sealed free texts – the GitHub
// organisation and repository and the text filters of the table's columns –, a range a person is still typing, the
// mode, the columns and the grouping stay in the page's state.
// The situation (`?situation=mine|blocked|working|done`, `core/attention/situation.ts`): chosen, the list shows
// exactly the tasks of that situation, as the hub's attention list of the route's organization (across the readable
// workgroups, paged by the hub), and the other filters give way to it.
import { useEffect, useId, useMemo, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { SEARCH_KEY, SORT_KEY } from '../../../core/calm/query';
import { isSituation, SITUATIONS, situationList } from '../../../core/attention/situation';
import { countsScope } from '../../../core/tasks/counts';
import { stripped } from '../../../core/tasks/fields';
import { NONE, ORDERS, type Order, withOpen } from '../../../core/tasks/filters';
import { groupingFor, toggleCollapsed } from '../../../core/tasks/grouping';
import { clientFiltered, readableWorkgroups } from '../../../core/tasks/overview';
import { PERSON } from '../../../core/tasks/people';
import { workManagementOn } from '../../../core/work/features';
import { writableWorkgroups } from '../../../core/tasks/send';
import {
  type ColumnFilter,
  DEFAULT_CONFIG,
  fieldOf,
  HUB_COLUMNS,
  hubOrder,
  isColumn,
  type TableConfig,
} from '../../../core/tasks/table';
import {
  loadView,
  RANGE_COLUMNS,
  type SavedView,
  type ViewBody,
  VIEW_MODES,
  type ViewMode,
} from '../../../core/tasks/views';
import { formatNumber } from '../../../core/i18n';
import { Disclosure } from '../../calm/Disclosure';
import type { FilterDef } from '../../calm/FilterBar';
import { FullListPage } from '../../calm/FullListPage';
import { useNow } from '../../countdown/useNow';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { ToggleGroup } from '../../responsive/ToggleGroup';
import { useAppEnv } from '../../shell/context';
import { AttentionGroup } from '../home/AttentionGroup';
import { CaptureForm } from './CaptureForm';
import { ActiveChips, type Chip } from './FilterChips';
import { useDirectories, useDirectory, useOrgView } from './hooks';
import { TaskCounters, useTaskCounts } from './TaskCounters';
import { StateFilter, TaskTable } from './TaskTable';
import { type HiddenFilter, hubKey, NO_FILTERS, TicketFilters, ticketFiltered, useTicketChips } from './TicketFilters';
import { useTopicsOf, useUserOrgs } from './tickets';
import { useFieldDefs, useFieldNamesOf, useLabelsOf } from './fieldkit';
import { GroupControl, type GroupProps, type Grouping, NO_GROUPING, PeopleStatus, useGroupName } from './Grouping';
import { usePeopleCounts } from './usePeopleCounts';
import { LabelsDialog } from './LabelsDialog';
import { LabelFilter, labelFilters, shownColumns, TableView } from './TableView';
import {
  ASSIGNEE,
  changesAddress,
  columnFiltersOf,
  columnParam,
  idsOf,
  LABELS,
  NO,
  NOT_UNIQUE,
  NO_GITHUB,
  orderOf,
  OVERVIEW,
  STATE,
  stateOf,
  STATUS,
  ticketChanges,
  tableChanges,
  TOPIC,
  URGENCY,
  useAddressTickets,
  useColumnParams,
  useListAddress,
  YES,
} from './useListAddress';
import { useViews, ViewsBar } from './ViewsBar';
import '../../../core/i18n/lazy/ticketing';
import '../../../core/i18n/lazy/tasks';
import '../../../core/i18n/lazy/tickets';

const FIELD = 'flex w-full min-w-0 items-center gap-2 sm:w-auto';
/** The choice shown while a saved view picked several organizations or workgroups. */
const SEVERAL = '*several';
const SELECT = 'min-h-11 min-w-0 max-w-full flex-1 rounded border border-gray-300 px-2 sm:flex-none';
const NO_COLUMNS: ReadonlySet<string> = new Set();

interface Place {
  readonly org: string;
  readonly wg: string;
}

/** The keys of the filters the bar shows beside the search: the situation and "My tasks". */
const SITUATION = 'situation';
const MINE = 'mine';
/** The other keys of the list's state in the address (module comment). */
const OPEN = 'open';
const ORG = 'org';
const WG = 'wg';
const CAPTURE = 'capture';
const VIEW = 'view';
const GROUP = 'group';
/** The filters a saved view sets in the address (`viewChanges`). */
const VIEW_KEYS = [
  ORG,
  WG,
  STATE,
  OVERVIEW,
  STATUS,
  URGENCY,
  ASSIGNEE,
  TOPIC,
  MINE,
  LABELS,
  NOT_UNIQUE,
  SORT_KEY,
  SEARCH_KEY,
] as const;
const KEYS: readonly string[] = [...VIEW_KEYS, SITUATION, OPEN, CAPTURE, VIEW, GROUP];
/** The board suspends the situation of the open tasks (its columns show it): no chip names it there. */
const BOARD_SKIP: ReadonlySet<string> = new Set(['overview']);

/** The value of a browser filter of the table in words (the chip of an active filter, `FilterChips.tsx`). */
function columnFilterText(t: (key: string, params?: Record<string, string | number>) => string, filter: ColumnFilter) {
  switch (filter.kind) {
    case 'text':
      return t('ticketing.filters.text', { text: stripped(filter.text) });
    case 'options':
      return t('ticketing.table.chosen', { count: filter.values.length });
    case 'range': {
      // an open side of a range is named by the catalog (no text of the screen's own)
      const side = (text: string) => stripped(text) || t('ticketing.filters.open');
      return t('ticketing.filters.range', { min: side(filter.min), max: side(filter.max) });
    }
    default:
      return t(filter.value === 'empty' ? 'ticketing.value.empty' : `ticketing.bool.${filter.value}`);
  }
}

/** The filters of a saved view that stand in the address (module comment): the value of each of `VIEW_KEYS`, ''
 *  for one the view does not set, and its column filters with closed values under their keys. */
function viewChanges(view: SavedView): Readonly<Record<string, string>> {
  const filters = view.filters;
  const order = hubOrder(view.sort);
  return {
    ...(tableChanges({}, [...filters.fields, ...filters.ranges], filters.notUnique) as Record<string, string>),
    [NOT_UNIQUE]: filters.notUnique ? YES : '',
    [LABELS]: filters.labels.join(','),
    [ORG]: filters.orgs.join(','),
    [WG]: filters.workgroups.join(','),
    [STATE]: filters.state,
    [OVERVIEW]: filters.overview,
    [STATUS]: filters.status,
    [URGENCY]: filters.urgency,
    [ASSIGNEE]: filters.assignee,
    [TOPIC]: filters.topic,
    [MINE]: filters.mine ? YES : '',
    // one search: the field above the list, or the title column's header while that column is shown (`search`); a view
    // of an earlier version may keep it as `title` (the title column's filter then), read as the search
    [SEARCH_KEY]: filters.search !== '' ? filters.search : filters.title,
    // the list's order: the view's order where the hub has it, else the latest activity (the default, no key)
    [SORT_KEY]: order === null || order === ORDERS[0] ? '' : order,
  };
}

export function OverviewScreen() {
  const { org } = useParams() as { readonly org: string };
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const orgId = useId();
  const wgId = useId();
  const captureId = useId();
  const { state, userId } = useOrgView(org);
  const { all, logs } = useUserOrgs(org);
  const directories = useDirectories(all);
  const directory = useDirectory(org, state !== null);
  const now = useNow(true, 30_000);
  // the state of the list in its address (module comment)
  const [keyed, write] = useListAddress(KEYS);
  const columnParams = useColumnParams();
  const stored = useMemo(() => ({ ...columnParams, ...keyed }), [columnParams, keyed]);
  // the applied saved view: the address's `view` (ADR-455 section 6); `appliedId` is the one whose settings are applied
  const activeView = stored[VIEW] === '' ? null : stored[VIEW]!;
  const [appliedId, setAppliedId] = useState<string | null>(null);
  // the filters of a view the address named alone (a link, a bookmark): they apply at once and are written to the
  // address after the render, until the address holds them
  const [adopting, setAdopting] = useState<Readonly<Record<string, string>> | null>(null);
  if (adopting !== null && Object.keys(adopting).every((key) => stored[key] === adopting[key])) setAdopting(null);
  useEffect(() => {
    if (adopting !== null) write(adopting, 'effect');
  }, [adopting, write]);
  const address = useMemo(() => (adopting === null ? stored : { ...stored, ...adopting }), [stored, adopting]);
  const asked = address[SITUATION];
  const situation = isSituation(asked) ? asked : null;
  const chosenOrgs = useMemo(() => idsOf(address[ORG]!), [address]);
  const setChosenOrgs = (ids: readonly string[]) => write({ [ORG]: ids.join(',') });
  const filter = stateOf(address);
  const setFilter = (next: string | null) => write({ [STATE]: next });
  const chosen = useMemo(() => idsOf(address[WG]!), [address]);
  const setChosen = (ids: readonly string[]) => write({ [WG]: ids.join(',') });
  const mine = address[MINE] === YES;
  // the grouping by responsible person and "only open tasks" (06-web.md section 5.1a): only while the hub has work
  // management on; the dashboard's link opens the page with both (`?group=person`: "only open tasks" is set until it
  // is switched off, `open=0`)
  const personOn = useStore(workManagementOn, app.store);
  const personAsked = address[GROUP] === PERSON;
  const open = address[OPEN] === YES || (personAsked && address[OPEN] !== NO);
  const setOpen = (next: boolean) => write({ [OPEN]: next === personAsked ? null : next ? YES : NO });
  const search = address[SEARCH_KEY]!;
  const setSearch = (text: string) => write({ [SEARCH_KEY]: text });
  // the ticket filters: the hub's in the address, the sealed GitHub organisation and repository in the page's state
  const { tickets, setTickets, setGithub } = useAddressTickets(address, write);
  const order = orderOf(address);
  const [mode, setMode] = useState<ViewMode>('list');
  const labels = useMemo(() => idsOf(address[LABELS]!), [address]);
  const setLabels = (ids: readonly string[]) => write({ [LABELS]: ids.join(',') });
  // the table: its columns, sort, widths and the filters that are text (sealed, or a range still being typed) in the
  // page's state; its filters with closed values and "Only not unique" in the address
  const [layout, setLayout] = useState<TableConfig>(DEFAULT_CONFIG);
  const table = useMemo(
    (): TableConfig => ({
      ...layout,
      filters: [...columnFiltersOf(address), ...layout.filters],
      notUnique: address[NOT_UNIQUE] === YES,
    }),
    [layout, address],
  );
  const setTable = (next: TableConfig) => {
    setLayout({ ...next, filters: next.filters.filter((item) => columnParam(item) === null), notUnique: false });
    const changes = tableChanges(address, next.filters, next.notUnique);
    if (changesAddress(address, changes)) write(changes);
  };
  const [grouping, setGrouping] = useState<Grouping>(personAsked ? { by: PERSON, collapsed: [] } : NO_GROUPING);
  const setActiveView = (id: string | null) => {
    // the dashboard's settings are those of `id` now (a view applied or just saved as new); "No saved view": none, so
    // the next view in the address (also the same one, going back) is applied anew
    setAppliedId(id);
    // a step of its own in the history: going back returns to the view of before
    if (id !== activeView) write({ [VIEW]: id }, 'push');
  };
  const [dialog, setDialog] = useState(false);
  const labelsBy = useLabelsOf(all);
  const topicsBy = useTopicsOf(all);
  // the custom fields of the topic filter: its organization is the one whose topics name it
  const topicOrg =
    tickets.topic === '' || tickets.topic === NONE
      ? null
      : ([...topicsBy].find(([, topics]) => topics.some((topic) => topic.id === tickets.topic))?.[0] ?? null);
  const fields = useFieldDefs(topicOrg ?? org, topicOrg === null ? null : tickets.topic);
  // the name of any field of the user's organizations (field IDs are unique): a filter named above the list may be of a
  // field outside the topic filter, or set without one (a view's field filter)
  const fieldNames = useFieldNamesOf(all);
  // the capture form: open while the address says so (`?capture=1`, the link "Capture task" of the landing page)
  const captureOpen = address[CAPTURE] === YES;
  const setCaptureOpen = (next: boolean) => write({ [CAPTURE]: next ? YES : null });
  const [captureOpenCount, setCaptureOpenCount] = useState(0);
  // the organizations with a verified log (the others appear once verified); the chosen ones (one or, from a view,
  // several) when there are some
  const verified = all.filter((id) => logs.has(id));
  const picks = chosenOrgs.filter((id) => verified.includes(id));
  const shown = picks.length === 0 ? verified : picks;
  const places: Place[] =
    userId === null
      ? []
      : shown.flatMap((id) => readableWorkgroups(logs.get(id)!, userId).map((wg) => ({ org: id, wg })));
  // the chosen workgroups still readable and shown (rights or the organization changed meanwhile: else all)
  const picked = places.filter((item) => chosen.includes(item.wg));
  const wgs = (picked.length === 0 ? places : picked).map((item) => item.wg);
  const listOrgs = picked.length === 0 ? shown : [...new Set(picked.map((item) => item.org))];
  // the table orders by its sort (the hub's order where it has one, else the browser's over the latest activity)
  const listOrder = mode === 'table' ? ((hubOrder(table.sort) as Order | null) ?? 'activity') : order;
  // The board columns use each row's overview: suspend the stored situation filter so every column shows its tasks.
  const activeTickets = mode === 'board' ? { ...tickets, overview: '' } : tickets;
  const openOnly = open && personOn;
  const key = withOpen(hubKey(filter, activeTickets, listOrder), openOnly);
  // the list applies every browser filter as well – the labels and every filter of the table (custom fields, the
  // ranges of number, creation and last activity), as a view keeps them (ADR-455 section 6); the list
  // shows them with a button to clear each (`ActiveFilters`)
  const listFilters = useMemo(
    () => [...labelFilters(labels), ...table.filters.filter((item) => !HUB_COLUMNS.has(item.column))],
    [labels, table.filters],
  );
  // the hub counts what the database holds (owner rule 2026-12-10): the chosen workgroups, or the organizations a view
  // chose, or every organization of the user – whether this browser has verified its log yet changes no counter
  // (`countsScope`; over too many organizations left out by a view the listed workgroups); while neither fits one
  // address the counters stay pending (`countsPending`, no request)
  const viewOrgs = chosenOrgs.filter((id) => all.includes(id));
  const countOrgs = picked.length > 0 ? listOrgs : viewOrgs.length > 0 ? viewOrgs : all;
  const scope = countsScope(
    countOrgs,
    picked,
    places,
    all.filter((id) => !countOrgs.includes(id)),
  );
  const loaded = useTaskCounts(countOrgs, key, scope.picked, wgs, scope.excluded);
  // the grouping of the list and the table (ADR-455 section 5a)
  // a field grouping applies only by a single-choice field of the topic filter (a stored view's other one groups nothing)
  // the grouping by responsible person applies only while the hub has work management on
  const groupBy = grouping.by === PERSON ? (personOn ? PERSON : null) : groupingFor(grouping.by, fields);
  const applied: Grouping = groupBy === grouping.by ? grouping : NO_GROUPING;
  const groupName = useGroupName(listOrgs, groupBy ?? '', fields, labelsBy);
  // by person the hub's open tasks per person over the counters' organizations and workgroups (`usePeopleCounts`)
  // the board shows no groups: it reads no figures
  const people = usePeopleCounts(
    mode !== 'board' && groupBy === PERSON,
    countOrgs,
    key,
    scope.picked.map((item) => item.wg),
    wgs,
    scope.excluded,
  );
  // a filter of the browser ("Only my tasks", the search, GitHub, labels, the table's filters, "Only not unique")
  // narrows the rows but not the hub's figures: no group by person without rows then, and the page says so
  const narrowed =
    clientFiltered({
      mine: mine ? userId : null,
      search,
      githubOrg: tickets.githubOrg,
      githubRepo: tickets.githubRepo,
      columns: listFilters,
    }) || table.notUnique;
  const group: GroupProps | null =
    groupBy === null
      ? null
      : {
          by: groupBy,
          collapsed: grouping.collapsed,
          name: groupName,
          onToggle: (item) => setGrouping({ ...grouping, collapsed: toggleCollapsed(grouping.collapsed, item) }),
          people: people.people,
          narrowed,
        };
  // a saved view's settings applied (ADR-455 section 6): here the ones of the page's state – mode, columns, the
  // sealed filters and the grouping; its filters and order of the address are `viewChanges`
  const applySettings = (view: SavedView) => {
    const chosenFilters = view.filters;
    setAppliedId(view.id);
    setMode(view.mode);
    setGithub({ githubOrg: chosenFilters.github_org, githubRepo: chosenFilters.github_repo });
    setLayout({
      columns: view.columns.length === 0 ? DEFAULT_CONFIG.columns : view.columns,
      sort: view.sort,
      widths: view.widths,
      // the text filters of the view's fields; its filters with closed values are the address's
      filters: chosenFilters.fields.filter((item) => columnParam(item) === null),
      titles: view.titles,
      notUnique: false,
    });
    setGrouping({ by: view.groupBy, collapsed: view.collapsed });
  };
  /** A view chosen in the views bar (another one than the applied one, which the bar does not offer): its settings,
   *  and its filters and its ID in the address – a step of its own in the history. */
  const apply = (view: SavedView) => {
    applySettings(view);
    write({ ...viewChanges(view), [VIEW]: view.id }, 'push');
  };
  // the applied view lives in the address (`?view=<id>`): a reload, going back or forward applies it again once the
  // views are read (state derived during render: the address names a view whose settings are not applied yet)
  const views = useViews(org, userId);
  // the view the address names is read by its ref (its whole history), also beyond the bounded pull of the views
  useEffect(() => {
    if (activeView !== null) loadView(app.tasks, org, activeView).catch(() => undefined);
  }, [app, org, activeView]);
  const pending = activeView === null || activeView === appliedId ? null : views.find((item) => item.id === activeView);
  if (pending !== null && pending !== undefined) {
    applySettings(pending);
    // the filters of that view: the address keeps the ones it carries (a reload restores the filters as they were,
    // also ones changed after the view was applied); an address that names the view alone takes the view's
    if (VIEW_KEYS.every((key) => stored[key] === '') && Object.keys(columnParams).length === 0)
      setAdopting(viewChanges(pending));
  }
  // the ticket filters that are set, as chips (the board suspends the situation of the open tasks: no chip for it)
  const ticketChips = useTicketChips(org, tickets, setTickets, mode === 'board' ? BOARD_SKIP : undefined, listOrgs);
  const filterDefs = useMemo(
    (): FilterDef[] => [
      {
        key: SITUATION,
        label: t('tasks.filter.situation'),
        options: SITUATIONS.map((name) => ({ value: name, label: t(`attention.counter.${name}`) })),
      },
      // "My tasks": one of the three visible controls (the tasks the reader owns, filtered over the loaded rows)
      { key: MINE, label: t('tasks.filter.mine.label'), options: [{ value: YES, label: t('tasks.filter.mine') }] },
    ],
    [t],
  );
  // the other filters give way to a situation: the bar then holds the title search of its list and the situation
  const situationDefs = useMemo(() => filterDefs.slice(0, 1), [filterDefs]);
  // the orders of the list (C4, `?sort=`; the first one, the latest activity, is the default)
  const sorts = useMemo(() => ORDERS.map((id) => ({ id, label: t(`tasks.order.${id}`) })), [t]);
  const loading = (
    <p className="p-4" data-testid="tasks.loading">
      {t('tasks.loading')}
    </p>
  );
  // until the route's log is verified and the user is known (two checks, KOR-32: each condition on its own, both
  // reached by the unit tests)
  if (state === null) return loading;
  if (userId === null) return loading;
  const several = verified.length > 1;
  const orgName = (id: string) => directories.get(id)!.orgName ?? t('home.org.unnamed');
  const wgName = (id: string, wg: string) => {
    const label = directories.get(id)!.workgroups.get(wg) ?? t('tasks.wg.unnamed');
    return logs.get(id)!.writable(wg) ? label : t('tasks.overview.archived', { name: label });
  };
  // a workgroup as the dashboard names it: the select above and the workgroup column's header alike
  const placeName = (item: { readonly org: string; readonly wg: string }) =>
    several ? `${orgName(item.org)} · ${wgName(item.org, item.wg)}` : wgName(item.org, item.wg);
  // the filters behind "More filters" and in the table's headers; with the two the shell's bar holds, every filter
  const others =
    shown.length !== verified.length ||
    filter !== null ||
    picked.length > 0 ||
    openOnly ||
    labels.length > 0 ||
    table.filters.length > 0 ||
    table.notUnique ||
    ticketFiltered(activeTickets);
  const filtered = others || mine || search.trim() !== '';
  // every filter cleared: the ones of the address in one change of it, the ones of the page's state beside it
  const reset = () => {
    write({
      [ORG]: null,
      [STATE]: null,
      [WG]: null,
      [MINE]: null,
      [OPEN]: personAsked ? NO : null,
      [SEARCH_KEY]: null,
      [LABELS]: null,
      ...ticketChanges(NO_FILTERS),
      ...tableChanges(address, [], false),
    });
    setGithub(NO_GITHUB);
    setLayout({ ...layout, filters: [] });
  };
  // the view's `workgroups`: the chosen ones (the select above, or the workgroup column's header in the table)
  const viewWgs = picked.map((item) => item.wg);
  // the dashboard as a saved view (ADR-455 section 6) and back: the list keeps its order as the view's order, the table
  // its sort; the table's filters of custom fields are the view's field filters
  const current: Omit<ViewBody, 'name' | 'shared'> = {
    mode,
    filters: {
      orgs: picks,
      workgroups: viewWgs,
      state: filter ?? '',
      overview: tickets.overview,
      status: tickets.status,
      urgency: tickets.urgency,
      assignee: tickets.assignee,
      topic: tickets.topic,
      github_org: tickets.githubOrg,
      github_repo: tickets.githubRepo,
      labels,
      fields: table.filters.filter((item) => fieldOf(item.column) !== null),
      ranges: table.filters.filter((item) => RANGE_COLUMNS.has(item.column)),
      mine,
      // the one search (above the list, or in the title column's header); `title` is only read, never written
      search,
      title: '',
      notUnique: table.notUnique,
    },
    columns: table.columns,
    // a list order that is no column of the contract (`view_column`: an order by consumption) is not kept: the view
    // takes the default order, and the views bar says so (`orderKept`)
    sort: mode === 'table' ? table.sort : isColumn(order) ? { column: order, direction: 'desc' } : null,
    widths: table.widths,
    titles: table.titles,
    // the chosen grouping, also while it does not apply (definitions not loaded yet): saving keeps a stored `group_by`;
    // the grouping by responsible person is no `view_group_by` and is not kept (06-web.md section 5.1a)
    groupBy: grouping.by === PERSON ? null : grouping.by,
    collapsed: grouping.collapsed,
  };
  const allLabels = [...labelsBy.values()].flat();
  const labelOptions = allLabels.filter((item) => !item.archived);
  // the table shows the filters of status, urgency, person, topic, labels and the workgroup in the header of their
  // shown column: the same filter is not offered twice above it
  const inHeader: ReadonlySet<string> =
    mode === 'table'
      ? new Set(
          table.columns.flatMap((column) =>
            HUB_COLUMNS.has(column) || column === 'labels' || column === 'workgroup' || column === 'title'
              ? [column]
              : column === 'github_org'
                ? ['githubOrg']
                : column === 'github_repo'
                  ? ['githubRepo']
                  : [],
          ),
        )
      : NO_COLUMNS;
  // the columns whose filter the table shows in its header (none in the list)
  const headerColumns: ReadonlySet<string> = mode === 'table' ? new Set(shownColumns(table, fields)) : NO_COLUMNS;
  // a shown unique text column carries the box "Only not unique" in its header (`TableView`); else it is named above
  const uniqueShown = [...headerColumns].some((column) => {
    const field = fieldOf(column);
    return field !== null && fields.some((def) => def.id === field && def.unique === true);
  });
  const writable = writableWorkgroups(state, userId);
  const home = `/o/${encodeURIComponent(org)}`;
  // the sub-page shell (ADR-796 C4): the way back to the landing page of the tasks and the heading
  const shell = {
    title: t('tasks.filter.situation.all'),
    back: { to: `${home}/tasks`, label: t('tasks.overview.title') },
    testId: 'tasks.overview',
    searchLabel: t('tasks.search.label'),
  };
  const heading = <p className="text-sm text-gray-700">{t('tasks.overview.intro')}</p>;
  const captureButton = writable.length > 0 && (
    <button
      type="button"
      className="min-h-11 rounded border border-blue-700 px-4 text-blue-800 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700"
      aria-expanded={captureOpen}
      aria-controls={captureId}
      onClick={() => {
        setCaptureOpenCount((value) => value + Number(!captureOpen));
        setCaptureOpen(!captureOpen);
      }}
      data-testid="tickets.capture.open"
    >
      {t('tickets.capture.open')}
    </button>
  );
  const capture = (
    <CaptureForm
      key={captureOpenCount}
      org={org}
      wgs={writable}
      name={(wg) => wgName(org, wg)}
      open={captureOpen}
      onOpenChange={setCaptureOpen}
      id={captureId}
    />
  );
  if (situation !== null) {
    const list = situationList(situation, userId, now);
    return (
      // the other filters give way to a situation: the shell's bar holds the title search of its list and the
      // situation, whose chip and "Reset" return to all tasks
      <FullListPage
        {...shell}
        search
        filters={situationDefs}
        intro={
          <>
            <div className="flex flex-col justify-between gap-3 md:flex-row md:items-start">
              {heading}
              {captureButton}
            </div>
            {capture}
          </>
        }
        body={(view) => (
          <AttentionGroup
            org={org}
            category={list.category}
            filter={list.filter}
            title={t(`attention.counter.${situation}`)}
            empty={t(`tasks.situation.empty.${situation}`)}
            state={state}
            userId={userId}
            directory={directory}
            now={now}
            query={view.query}
          />
        )}
      />
    );
  }
  const empty = filtered ? (
    <p className="text-gray-700">{t('tasks.overview.no-match')}</p>
  ) : (
    <div className="flex flex-col items-start gap-2 text-gray-700">
      <p>{t('tasks.overview.empty')}</p>
      <p>{t('tasks.overview.how')}</p>
      <Link
        className="flex min-h-11 items-center rounded bg-blue-700 px-4 text-white"
        to={home}
        data-testid="tasks.overview.create"
      >
        {t('tasks.overview.create')}
      </Link>
    </div>
  );
  // the filters behind "More filters" that are set (C5): each a chip that removes it. A filter the table shows in the
  // header of a column is named there only, as before; the bar names its own (search, situation, "My tasks")
  const tableFilters = table.filters.filter((item) => !HUB_COLUMNS.has(item.column) && !headerColumns.has(item.column));
  const columnName = (column: string) => {
    const field = fieldOf(column);
    if (field === null) return t(`ticketing.column.${column}`);
    return fieldNames.get(field) ?? t('ticketing.field.unknown');
  };
  const hiddenChips: Chip[] = [
    ...(picks.length > 0
      ? [
          {
            key: 'org',
            label: t('tasks.filter.org'),
            value: picks.length > 1 ? t('ticketing.table.chosen', { count: picks.length }) : orgName(picks[0]!),
            onClear: () => setChosenOrgs([]),
          },
        ]
      : []),
    ...(picked.length > 0 && !inHeader.has('workgroup')
      ? [
          {
            key: 'workgroup',
            label: t('tasks.filter.wg'),
            value: picked.length > 1 ? t('ticketing.table.chosen', { count: picked.length }) : placeName(picked[0]!),
            onClear: () => setChosen([]),
          },
        ]
      : []),
    ...(openOnly
      ? [
          {
            key: 'open',
            label: t('tasks.filter.open'),
            value: t('ticketing.bool.yes'),
            onClear: () => setOpen(false),
          },
        ]
      : []),
    ...(filter !== null
      ? [
          {
            key: 'state',
            label: t('tasks.filter.label'),
            value: t(`tasks.state.${filter}`),
            onClear: () => setFilter(null),
          },
        ]
      : []),
    ...ticketChips.filter((chip) => !inHeader.has(chip.key)),
    ...(labels.length > 0 && !inHeader.has('labels')
      ? [
          {
            key: 'labels',
            label: t('ticketing.labels.filter'),
            value: t('ticketing.table.chosen', { count: labels.length }),
            onClear: () => setLabels([]),
          },
        ]
      : []),
    ...tableFilters.map((item) => ({
      key: item.column,
      label: columnName(item.column),
      value: columnFilterText(t, item),
      onClear: () => setTable({ ...table, filters: table.filters.filter((other) => other !== item) }),
    })),
    ...(table.notUnique && !uniqueShown
      ? [
          {
            key: 'notUnique',
            label: t('ticketing.table.duplicates'),
            value: t('ticketing.bool.yes'),
            onClear: () => setTable({ ...table, notUnique: false }),
          },
        ]
      : []),
  ];
  // the search the bar holds: none while the title column's header is the search (named there only)
  const titleHeader = inHeader.has('title');
  return (
    // the three visible filter controls (C5) are the shell's: the title search (a view's `search`; while the table
    // shows the title column, its header is this search), the situation and "My tasks"; the order of the list is the
    // shell's as well (the table orders by its columns)
    <FullListPage
      {...shell}
      search={!titleHeader}
      filters={filterDefs}
      {...(mode !== 'table' && { sorts })}
      intro={
        <>
          <div className="flex flex-col justify-between gap-3 md:flex-row md:items-start">
            {heading}
            {captureButton}
          </div>
          {capture}
        </>
      }
      body={() => (
        <div className="flex min-w-0 flex-col gap-4" data-testid="tasks.dashboard" data-mode={mode}>
          {/* the filters the bar above does not hold, each a chip; "Reset" clears every filter of the list while one
              of them is set (the bar's own "Reset" clears the search and its two filters) */}
          <ActiveChips
            chips={hiddenChips}
            {...((others || (titleHeader && search.trim() !== '')) && { onReset: reset })}
          />
          {/* every other filter and the counters, closed until they are asked for, with the number of active ones */}
          <Disclosure
            summary={t('tasks.filters.more')}
            {...(hiddenChips.length > 0 && {
              hint: t('tasks.filters.active', { count: formatNumber(hiddenChips.length, locale) }),
            })}
            // `?filters=1` names the opened filters in the address (C6)
            urlKey="filters"
            testId="tasks.filters.more"
          >
            <div className="flex min-w-0 flex-col gap-4">
              <div className="flex flex-wrap items-end gap-x-4 gap-y-3" data-testid="tasks.filters">
                {several && (
                  <div className={FIELD}>
                    <label htmlFor={orgId} className="text-sm">
                      {t('tasks.filter.org')}
                    </label>
                    <select
                      id={orgId}
                      className={SELECT}
                      value={picks.length > 1 ? SEVERAL : shown.length === 1 ? shown[0] : ''}
                      onChange={(event) => setChosenOrgs(event.target.value === '' ? [] : [event.target.value])}
                      data-testid="tasks.filter.org"
                    >
                      <option value="">{t('tasks.filter.org.all')}</option>
                      {picks.length > 1 && (
                        <option value={SEVERAL} disabled>
                          {t('ticketing.table.chosen', { count: picks.length })}
                        </option>
                      )}
                      {verified.map((id) => (
                        <option key={id} value={id}>
                          {orgName(id)}
                        </option>
                      ))}
                    </select>
                  </div>
                )}
                {/* the chosen workgroups: here, or in the workgroup column's header while the table shows it (one control) */}
                {!inHeader.has('workgroup') && (
                  <div className={FIELD}>
                    <label htmlFor={wgId} className="text-sm">
                      {t('tasks.filter.wg')}
                    </label>
                    <select
                      id={wgId}
                      className={SELECT}
                      value={picked.length > 1 ? SEVERAL : (picked[0]?.wg ?? '')}
                      onChange={(event) => setChosen(event.target.value === '' ? [] : [event.target.value])}
                      data-testid="tasks.filter.wg"
                    >
                      <option value="">{t('tasks.filter.wg.all')}</option>
                      {picked.length > 1 && (
                        <option value={SEVERAL} disabled>
                          {t('ticketing.table.chosen', { count: picked.length })}
                        </option>
                      )}
                      {places.map((item) => (
                        <option key={item.wg} value={item.wg}>
                          {placeName(item)}
                        </option>
                      ))}
                    </select>
                  </div>
                )}
                {/* "Only open tasks" of the grouping by responsible person (06-web.md section 5.1a) */}
                {personOn && (
                  <label className="flex min-h-11 items-center gap-2 text-sm">
                    <input
                      type="checkbox"
                      className="h-5 w-5"
                      checked={open}
                      onChange={(event) => setOpen(event.target.checked)}
                      data-testid="tasks.filter.open"
                    />
                    {t('tasks.filter.open')}
                  </label>
                )}
              </div>
              <TaskCounters
                loaded={loaded}
                overview={mode === 'board' ? '' : tickets.overview}
                overviewEnabled={mode !== 'board'}
                status={tickets.status}
                urgency={tickets.urgency}
                onOverview={(overview) => setTickets({ ...tickets, overview })}
                onStatus={(status) => setTickets({ ...tickets, status })}
                onUrgency={(urgency) => setTickets({ ...tickets, urgency })}
              />
              <div className="flex flex-wrap items-end gap-x-4 gap-y-2">
                <StateFilter value={filter} onChange={setFilter} />
                {(labelOptions.length > 0 || labels.length > 0) && !inHeader.has('labels') && (
                  <div className={FIELD}>
                    <span className="text-sm">{t('ticketing.labels.filter')}</span>
                    <LabelFilter
                      label={t('ticketing.labels.filter')}
                      labels={allLabels}
                      values={labels}
                      onChange={setLabels}
                      testId="tasks.filter.label"
                    />
                  </div>
                )}
              </div>
              <TicketFilters
                org={org}
                orgs={listOrgs}
                values={tickets}
                onChange={setTickets}
                hidden={inHeader as ReadonlySet<HiddenFilter>}
                includeOverview={mode !== 'board'}
                overviewCounts={loaded.counts?.byOverview}
              />
            </div>
          </Disclosure>
          <div className="flex flex-wrap items-end gap-x-4 gap-y-2" data-testid="tasks.views">
            <ViewSwitch value={mode} onChange={setMode} />
            {mode !== 'board' && (
              <GroupControl value={applied} onChange={setGrouping} fields={fields} person={personOn} />
            )}
            <ViewsBar
              org={org}
              userId={userId}
              current={current}
              active={activeView}
              onApply={apply}
              onActive={setActiveView}
              orderKept={mode === 'table' || isColumn(order)}
            />
            {!dialog && (
              <button
                type="button"
                className="min-h-11 rounded border border-gray-300 px-3 text-sm"
                onClick={() => setDialog(true)}
                data-testid="tasks.labels.manage"
              >
                {t('ticketing.labels.manage')}
              </button>
            )}
          </div>
          {dialog && <LabelsDialog org={org} onClose={() => setDialog(false)} />}
          {mode !== 'board' && groupBy === PERSON && (
            <PeopleStatus people={people.people} failed={people.failed} narrowed={narrowed} />
          )}
          {mode === 'list' || mode === 'board' ? (
            <TaskTable
              org={org}
              orgs={listOrgs}
              listId="tasks.overview"
              wgs={wgs}
              state={key}
              mine={mine ? userId : null}
              search={search}
              githubOrg={tickets.githubOrg}
              githubRepo={tickets.githubRepo}
              columns={listFilters}
              notUnique={table.notUnique}
              showWorkgroup
              group={mode === 'board' ? null : group}
              layout={mode === 'board' ? 'board' : 'list'}
              empty={empty}
            />
          ) : (
            <TableView
              org={org}
              orgs={listOrgs}
              wgs={wgs}
              listKey={key}
              mine={mine ? userId : null}
              search={search}
              onSearch={setSearch}
              workgroupFilter={viewWgs}
              onWorkgroupFilter={setChosen}
              workgroupOptions={places.map((item) => ({ id: item.wg, label: placeName(item) }))}
              githubOrg={tickets.githubOrg}
              githubRepo={tickets.githubRepo}
              labelFilter={labels}
              onLabelFilter={setLabels}
              config={table}
              onConfig={setTable}
              tickets={tickets}
              onTickets={setTickets}
              fields={fields}
              labels={labelsBy}
              group={group}
              empty={empty}
            />
          )}
        </div>
      )}
    />
  );
}

/** The view switch of the dashboard: list (the default), table or board (ADR-455 section 5). */
export function ViewSwitch({
  value,
  onChange,
}: {
  readonly value: ViewMode;
  readonly onChange: (mode: ViewMode) => void;
}) {
  const { t } = useI18n();
  // the one switch of the app between views (`ToggleGroup`, as the start page's "By situation | By person")
  return (
    <ToggleGroup
      value={value}
      values={VIEW_MODES}
      label={t('ticketing.mode.label')}
      text={(mode) => t(`ticketing.mode.${mode}`)}
      onChange={onChange}
      testId="tasks.mode"
    />
  );
}
