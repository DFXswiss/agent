// The task dashboard (ADR-108; built on the task overview of KOR-32, route `/o/:org/tasks`, right `org:member`):
// every task the user can read, in every organization of `GET /v1/me` whose log is verified and every workgroup there
// the user can read (from the verified membership logs; the others are never requested) – captured tasks without an
// agent and agent tasks in the List | Table | Board view; the board's four columns are the attention overview groups
// waiting, working, no agent and closed. Filters: organization, workgroup (only those lists are loaded), state, the
// hub's nine situations (HOT-53), status, urgency (the priority), person and topic and "My tasks" (hub side), the title
// search and the GitHub organisation and repository (in the browser: sealed; bounded per request, `scan.ts`). Order:
// latest activity, newest, or most urgent first. The page is the Tasks page of the DFX Work design (the prototype's
// `pages/tasks.js`; `/o/:org/tasks` and `/o/:org/tasks/all` show it alike): the head "Tasks" with "Capture task" and
// the view switch, the filter card (`TasksFilterCard`: the title search, the workgroup, the task state in the five
// words of the design, "Only my tasks" and "Reset" while a filter is set; every field applies on change), and below
// it "More filters and counts" with every other filter, the order and the counters per situation, status and urgency
// (`TaskCounters.tsx`; a click on one filters). No filter is a chip. "My tasks" (`?mine=1`) narrows the dashboard to
// the tasks the reader created or is assigned to: the hub lists and counts them for the reader of the request
// (`core/tasks/filters.ts`), in every mode, so the counters count the same set and a shared link shows each reader
// their own tasks. The list is the design's card table with the preview of the chosen task from 1100 px
// (`TaskPreview`). "Capture task" records a task without an agent in a writable workgroup of the route's organization
// (E-41).
// While the hub has the feature `task_handling` on, "More filters" also filters by how a task is handled
// (`HandlingFilter.tsx`, ADR-1012).
// While the hub has work management on, the list and the table group also by responsible person (06-web.md section
// 5.1a: the person, else the signed opener; each header with the hub's open tasks of the person and those active now,
// `usePeopleCounts`), and "Only open tasks" narrows to the statuses todo and inProgress; the start page's link opens
// both at once (`?group=person`).
// The state of the list stands in its address (ADR-796 C4 and C5, `listAddress.ts`), so a reload or a link leads
// to the same view: every filter with closed values or IDs under its own key in the query (`state`, `status`,
// `urgency`, `overview`, `assignee`, `topic`, `mine`, `open`, `org`, `wg`, the order as `sort`, the opened capture
// form as `capture`, the saved view as `view` – with `kept=1` once the address keeps the view's filters itself, which
// every address the page writes under a view does, `KEPT`), the search text in the fragment (`#q=`, which a browser never sends:
// D-796-4), and also the labels (`labels`), "Only not unique" (`not_unique`) and the table's column filters with
// closed values (`f.<column>`: chosen options, yes / no / empty, and valid ranges of the columns the hub knows –
// number, creation, last activity). What a person types about sealed content – the GitHub organisation and
// repository, the text filters of the table's columns and the range of a custom field –, a range a person is still
// typing, the mode, the columns and the grouping stay in the page's state (`columnParam`, `listAddress.ts`).
// The situation (`?situation=mine|blocked|working|done`, `core/attention/situation.ts`): chosen, the list shows
// exactly the tasks of that situation, as the hub's attention list of the route's organization (across the readable
// workgroups, paged by the hub), searched by the title of the filter card; the other filters give way to it.
import '../../../core/i18n/lazy/home';
import { useEffect, useId, useMemo, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { QUERY_TEXT_KEY, SEARCH_KEY, SORT_KEY } from '../../../core/calm/query';
import { isSituation, SITUATIONS, situationList } from '../../../core/attention/situation';
import { countsScope } from '../../../core/tasks/counts';
import { isWorkState, withDoneToday, withWorkState } from '../../../core/tasks/workStates';
import { NONE, ORDERS, type Order, parseFilter, withOpen, withQuery } from '../../../core/tasks/filters';
import { groupingFor, toggleCollapsed } from '../../../core/tasks/grouping';
import { HANDLING_COLUMN, taskHandlingOn, viewColumns } from '../../../core/tasks/handling';
import { clientFiltered, readableWorkgroups } from '../../../core/tasks/overview';
import { PERSON } from '../../../core/tasks/people';
import { startNetFreeOn, workManagementOn } from '../../../core/work/features';
import { writableWorkgroups } from '../../../core/tasks/send';
import { stripped } from '../../../core/tasks/fields';
import {
  type ColumnFilter,
  DEFAULT_CONFIG,
  fieldOf,
  HUB_COLUMNS,
  hubOrder,
  hubRangesFit,
  leftToHub,
  withTableQuery,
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
import { AnalysisButton } from '../../analysis/AnalysisButton';
import { Disclosure } from '../../calm/Disclosure';
import { Page, PageHead } from '../../calm/Page';
import { useQueryParam, useUrlFilters } from '../../calm/useQuery';
import { useNow } from '../../countdown/useNow';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { ToggleGroup } from '../../responsive/ToggleGroup';
import { useAppEnv } from '../../shell/context';
import { AttentionGroup } from '../home/AttentionGroup';
import { DeployApprovalList } from '../home/DeployApprovals';
import { CaptureForm } from './CaptureForm';
import { FirstTask, workgroupLabel } from './FirstTask';
import { useDirectories, useDirectory, useOrgView } from './hooks';
import { useRangeMode } from './useRangeMode';
import { TaskCounters, useTaskCounts } from './TaskCounters';
import { StateFilter, TaskTable } from './TaskTable';
import { type HiddenFilter, hubKey, NO_FILTERS, TicketFilters, ticketFiltered } from './TicketFilters';
import { useTopicsOf, useUserOrgs } from './tickets';
import { useFieldDefs, useFieldNamesOf, useLabelsOf } from './fieldkit';
import { FIELD_CONTROL, FIELD_LABEL, MoreFilters, SELECT_FIELD, TasksFilterCard } from './TasksFilterCard';
import { GroupControl, type GroupProps, type Grouping, NO_GROUPING, PeopleStatus, useGroupName } from './Grouping';
import { HandlingFilter } from './HandlingFilter';
import { usePeopleCounts } from './usePeopleCounts';
import { LabelsDialog } from './LabelsDialog';
import { LabelFilter, labelFilters, shownColumns, TableView } from './TableView';
import {
  ASSIGNEE,
  changesAddress,
  COLUMN_PREFIX,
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
  YES,
} from './listAddress';
import { useViews, ViewsBar } from './ViewsBar';
import { QueryBar } from './QueryBar';
import { useQuery } from './useQuery';
import '../../../core/i18n/lazy/analysis';
import '../../../core/i18n/lazy/calm';
import '../../../core/i18n/lazy/mainagent';
import '../../../core/i18n/lazy/ticketing';
import '../../../core/i18n/lazy/tasks';
import '../../../core/i18n/lazy/tickets';

/** The choice shown while a saved view picked several organizations or workgroups. */
const SEVERAL = '*several';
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
/**
 * Beside a saved view (`?view=<id>&kept=1`): the address keeps the filters and the order of the list itself, completely
 * – a filter it does not name is not set, also one the view sets. Without it the address means the view as it is
 * stored, changed by the filters the address names (`adoption`). The page writes it with every view it applies, so an
 * address it wrote restores exactly its list, also after a filter of the view was removed or "Reset".
 */
const KEPT = 'kept';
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
/** The task state (`?work_state=`, one of the five states of the DFX Work design, `core/tasks/workStates.ts`). */
const WORK_STATE = 'work_state';
/** "Finished today" (`?done_today=1`): the tasks the tile of the organization's card counts, in the hub's UTC day
 *  (`withDoneToday`). It has no field of its own: the page names it in words with what clears it (`active`). */
const DONE_TODAY = 'done_today';
/** The text of a query of the query language (`#query=`, ADR-906 section 6, WM-11): in the fragment, like the search
 *  text, because it names sealed names and title words (`FRAGMENT_KEYS`); only while the hub has work management on; a
 *  saved view keeps none (the saved filter keeps a query, `QueryBar`). */
const QUERY = QUERY_TEXT_KEY;
const KEYS: readonly string[] = [
  ...VIEW_KEYS,
  SITUATION,
  OPEN,
  CAPTURE,
  VIEW,
  GROUP,
  KEPT,
  WORK_STATE,
  DONE_TODAY,
  QUERY,
];
/** A button among the tools of the page's head (the design's quiet button). */
const HEAD_BUTTON =
  'inline-flex min-h-11 items-center rounded border border-gray-300 bg-white px-4 text-sm font-medium text-gray-900 ' +
  'hover:bg-gray-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 md:min-h-10';

/** The value of a browser filter of the table in words (a filter of a column the table does not show). */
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

/** A filter without a field of its own on the page (a filter of a column the table does not show): its name, its
 *  value in words and what clears it. */
interface ActiveFilter {
  readonly key: string;
  readonly label: string;
  readonly value: string;
  readonly onRemove: () => void;
}

/** The filters of a saved view as changes of the address that holds `address` (module comment): the value of each of
 *  `VIEW_KEYS`, '' for one the view does not set, its column filters with closed values under their keys, and ''
 *  for every column filter of the address the view does not set – a view replaces the filters of before completely. */
function viewChanges(view: SavedView, address: Readonly<Record<string, string>>): Readonly<Record<string, string>> {
  const filters = view.filters;
  const order = hubOrder(view.sort);
  const columns = tableChanges(address, [...filters.fields, ...filters.ranges], filters.notUnique);
  return {
    ...Object.fromEntries(Object.entries(columns).map(([key, value]) => [key, value ?? ''])),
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

/**
 * What an address that names a saved view without `kept` becomes (a link, a bookmark, an address of before): the view
 * as it is stored, changed by what the address names itself – a filter or the order it carries wins over the view's,
 * and `mine=0` (or any value that is not the choice) switches "My tasks" off against a view that keeps it – and
 * `kept`, so that the address holds the whole state from then on.
 */
function adoption(view: SavedView, stored: Readonly<Record<string, string>>): Readonly<Record<string, string>> {
  const named = Object.entries(stored).filter(
    ([key, value]) => value !== '' && ((VIEW_KEYS as readonly string[]).includes(key) || key.startsWith(COLUMN_PREFIX)),
  );
  return {
    ...viewChanges(view, stored),
    ...Object.fromEntries(named),
    ...(stored[MINE] !== '' && { [MINE]: stored[MINE] === YES ? YES : '' }),
    [KEPT]: YES,
  };
}

export function OverviewScreen() {
  const { org } = useParams() as { readonly org: string };
  const { app } = useAppEnv();
  const { t } = useI18n();
  const orgId = useId();
  const situationId = useId();
  const captureId = useId();
  const { state, userId } = useOrgView(org);
  const handlingOn = useStore(taskHandlingOn, app.store);
  const { all, logs } = useUserOrgs(org);
  const directories = useDirectories(all);
  const directory = useDirectory(org, state !== null);
  const now = useNow(true, 30_000);
  // the open deploy requests that lead "Waiting for me" (ADR-849 section 7), as `DeployApprovalList` read them
  const [deploys, setDeploys] = useState(0);
  // the state of the list in its address (module comment)
  const { values: keyed, write } = useUrlFilters(KEYS);
  const columnParams = useColumnParams();
  const stored = useMemo(() => ({ ...columnParams, ...keyed }), [columnParams, keyed]);
  // the applied saved view: the address's `view` (ADR-455 section 6); `appliedId` is the one whose settings are applied
  const activeView = stored[VIEW] === '' ? null : stored[VIEW]!;
  const [appliedId, setAppliedId] = useState<string | null>(null);
  // the filters of a view the address named without keeping the state itself (`KEPT`: a link, a bookmark): they apply
  // at once and are written to the address after the render, until the address holds them
  const [adopting, setAdopting] = useState<Readonly<Record<string, string>> | null>(null);
  // (a key the write removes is absent from the address afterwards – a column filter the address named without a value,
  // `f.<column>=` – which is the empty value the adoption asked for)
  if (adopting !== null && Object.keys(adopting).every((key) => (stored[key] ?? '') === adopting[key]))
    setAdopting(null);
  useEffect(() => {
    if (adopting !== null) write(adopting, 'effect');
  }, [adopting, write]);
  const address = useMemo(() => (adopting === null ? stored : { ...stored, ...adopting }), [stored, adopting]);
  // a value of `mine` that is not the choice is no filter - a person named there (the hub resolves the reader itself),
  // or `mine=0` ("My tasks" off): it leaves the address, so the bar names no filter that is none. Beside a view the
  // address names without keeping the state itself, `mine=0` is the change against that view and is taken with the
  // view (`adoption`), which writes the address
  const strayMine = (activeView === null || stored[KEPT] === YES) && stored[MINE] !== '' && stored[MINE] !== YES;
  useEffect(() => {
    if (strayMine) write({ [MINE]: null }, 'effect');
  }, [strayMine, write]);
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
  const netFree = useStore(startNetFreeOn, app.store);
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
  // the table: its columns, sort, widths and the filters that are free input (a text, the range of a custom field, a
  // range still being typed) in the page's state; its filters with closed values and "Only not unique" in the address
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
    // a step of its own in the history: going back returns to the view of before. The address holds what the
    // dashboard shows (a view just saved from it, or "No saved view"): beside a view it says so (`KEPT`)
    if (id !== activeView) write({ [VIEW]: id, [KEPT]: id === null ? null : YES }, 'push');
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
  // the name of any field of the user's organizations (field IDs are unique): a filter of a column the table does not
  // show may be of a field outside the topic filter, or set without one (a view's field filter)
  const fieldNames = useFieldNamesOf(all);
  // the capture form: open while the address says so (`?capture=1`, the link "Capture task" of Home)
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
  // the task state of the filter bar (`?work_state=`): the hub's filter of the list key, so the list and the counters
  // hold exactly the tasks of that state (`withWorkState`)
  const workState = isWorkState(address[WORK_STATE]) ? address[WORK_STATE] : null;
  // "Finished today" is a filter of the list alone: the counters leave it out (`countsTarget`)
  const doneToday = address[DONE_TODAY] === YES;
  // the query of the query language (ADR-906 section 6, WM-11): its hub part joins the list key, its browser part
  // narrows the loaded rows (`useQuery`); a text that is no query applies nothing and says why
  const queryText = personOn ? address[QUERY]! : '';
  const query = useQuery(org, queryText, userId, personOn);
  // the ranges over the number, the creation and the last activity join the query's hub part while the hub has work
  // management on (WM-25a): the hub lists and counts them, for the reader's zone - a day range only while that zone is
  // the browser's own (`useRangeMode`), else it stays the browser's and the counters count without it, as before;
  // joined beyond the bounds of a hub tree they stay the browser's (`hubRangesFit`)
  const rangeMode = useRangeMode();
  const states = withWorkState(withOpen(hubKey(filter, activeTickets, listOrder, mine), openOnly), workState);
  const key = withQuery(
    withDoneToday(states, doneToday ? null : false),
    withTableQuery(query.hub, table.filters, rangeMode, openOnly),
  );
  // the fit counts what the list and the counters send: the open clause the key adds is part of the hub's tree
  const rangesSent = hubRangesFit(query.hub, table.filters, rangeMode, openOnly);
  // the list applies every browser filter as well – the labels and every filter of the table (custom fields, the
  // ranges of number, creation and last activity), as a view keeps them (ADR-455 section 6); the filter bar
  // shows each as a chip that clears it
  const listFilters = useMemo(
    () => [
      ...labelFilters(labels),
      ...table.filters.filter((item) => !HUB_COLUMNS.has(item.column) && !leftToHub(item, rangeMode, rangesSent)),
    ],
    [labels, table.filters, rangeMode, rangesSent],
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
  // a filter of the browser (the search, GitHub, labels, the table's filters, "Only not unique") narrows the rows but
  // not the hub's figures: no group by person without rows then, and the page says so. "My tasks" is none of them: it
  // is in the hub's list key, so the figures per person count under it as well
  const narrowed =
    clientFiltered({
      search,
      githubOrg: tickets.githubOrg,
      githubRepo: tickets.githubRepo,
      columns: listFilters,
      query: query.part,
    }) || table.notUnique;
  // the board's number per column is the hub's `by_work_state` of the counters above, only where they count exactly
  // the board's list: the same organizations, no filter of the browser, and none the counters leave out (the situation,
  // "Finished today", the chosen task state: `by_work_state` counts every state while the board then holds the cards of
  // one); else the columns name no number - never the length of the loaded window (rule E-58)
  const keyFilter = parseFilter(key);
  const sameOrgs = countOrgs.length === listOrgs.length && countOrgs.every((id) => listOrgs.includes(id));
  const boardCounts =
    mode === 'board' && sameOrgs && !narrowed && !keyFilter.overview && !keyFilter.done_today && !keyFilter.work_state
      ? loaded.counts?.workStates?.byWorkState
      : undefined;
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
      // the text filters and the ranges of the view's fields; its filters with closed values are the address's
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
    write({ ...viewChanges(view, address), [VIEW]: view.id, [KEPT]: YES }, 'push');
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
    // the filters of that view: an address that keeps the state itself (`KEPT`: every address the page wrote under a
    // view) is the list as it was left – a reload restores it exactly, also a filter of the view that was removed and
    // "Reset"; any other address is the view as stored, changed by what the address names (`adoption`)
    if (stored[KEPT] !== YES) setAdopting(adoption(pending, stored));
  }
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
  // the filters with controls of their own (behind "More filters" and in the table's headers); with the search, the
  // situation and "My tasks", every filter
  const others =
    shown.length !== verified.length ||
    filter !== null ||
    picked.length > 0 ||
    openOnly ||
    labels.length > 0 ||
    table.filters.length > 0 ||
    table.notUnique ||
    doneToday ||
    ticketFiltered(activeTickets);
  const filtered =
    others || mine || workState !== null || situation !== null || search.trim() !== '' || queryText.trim() !== '';
  // "Reset" of the filter card clears every filter in one change of the address - the search, the situation, the task
  // state, "My tasks", the order and every other filter - and the ones of the page's state
  const resetChanges = {
    [ORG]: null,
    [STATE]: null,
    [WG]: null,
    [OPEN]: personAsked ? NO : null,
    [SEARCH_KEY]: null,
    [LABELS]: null,
    [MINE]: null,
    [SITUATION]: null,
    [WORK_STATE]: null,
    [DONE_TODAY]: null,
    [SORT_KEY]: null,
    [QUERY]: null,
    ...ticketChanges(NO_FILTERS),
    ...tableChanges(address, [], false),
  };
  const reset = () => {
    write(resetChanges);
    setGithub(NO_GITHUB);
    setLayout({ ...layout, filters: [] });
  };
  // the view's `workgroups`: the chosen ones (the select of the filter card, or the workgroup column's header)
  const viewWgs = picked.map((item) => item.wg);
  // the table's order as a view keeps it: an order by a column of the contract, else none (the task state's column is
  // the page's alone, `STATE_COLUMN`)
  const tableSortKept = table.sort !== null && isColumn(table.sort.column) ? table.sort : null;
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
      // the one search (the filter card, or the title column's header); `title` is only read, never written
      search,
      title: '',
      notUnique: table.notUnique,
    },
    // without the column of the handling (ADR-1012: no column of a view, `viewColumns`)
    ...viewColumns(table),
    // a list order that is no column of the contract (`view_column`: an order by consumption) is not kept: the view
    // takes the default order, and the views bar says so (`orderKept`)
    // (the table's order by a column of the page alone, the task state, is not kept either)
    sort: mode === 'table' ? tableSortKept : isColumn(order) ? { column: order, direction: 'desc' } : null,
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
  // a shown unique text column carries the box "Only not unique" in its header (`TableView`); else it is named below
  const uniqueShown = [...headerColumns].some((column) => {
    const field = fieldOf(column);
    return field !== null && fields.some((def) => def.id === field && def.unique === true);
  });
  const columnName = (column: string) => {
    const field = fieldOf(column);
    if (field === null) return t(`ticketing.column.${column}`);
    return fieldNames.get(field) ?? t('ticketing.field.unknown');
  };
  // the filters without a field of their own on the page - "Finished today", a filter of a column the table does not
  // show (a saved view's, or of a column taken out of the table), and "Only not unique" without its column: each named
  // in words with what clears it, above "More filters and counts" (no chips: the design has none)
  const active: readonly ActiveFilter[] = [
    ...(doneToday
      ? [
          {
            key: DONE_TODAY,
            label: t('attention.overview.done'),
            value: t('ticketing.bool.yes'),
            onRemove: () => write({ [DONE_TODAY]: null }),
          },
        ]
      : []),
    ...table.filters
      .filter((item) => !HUB_COLUMNS.has(item.column) && !headerColumns.has(item.column))
      .map((item) => ({
        key: item.column,
        label: columnName(item.column),
        value: columnFilterText(t, item),
        onRemove: () => setTable({ ...table, filters: table.filters.filter((other) => other !== item) }),
      })),
    ...(table.notUnique && !uniqueShown
      ? [
          {
            key: 'notUnique',
            label: t('ticketing.table.duplicates'),
            value: t('ticketing.bool.yes'),
            onRemove: () => setTable({ ...table, notUnique: false }),
          },
        ]
      : []),
  ];
  const writable = writableWorkgroups(state, userId);
  const captureButton = writable.length > 0 && (
    <button
      type="button"
      className={HEAD_BUTTON}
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
  // the search of the filter card: none while the title column's header is the search (named there only)
  const titleHeader = inHeader.has('title');
  // every other filter, the order and the counters, behind "More filters and counts" below the filter card
  const moreControls = (
    <>
      <div className="flex min-w-0 flex-wrap items-end gap-4" data-testid="tasks.filters">
        {several && (
          <span className={SELECT_FIELD}>
            <label htmlFor={orgId} className={FIELD_LABEL}>
              {t('tasks.filter.org')}
            </label>
            <select
              id={orgId}
              className={`${FIELD_CONTROL} truncate pr-10`}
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
          </span>
        )}
        {/* the situation of the start page (`?situation=`): chosen, the list is the hub's list of that situation */}
        <span className={SELECT_FIELD}>
          <label htmlFor={situationId} className={FIELD_LABEL}>
            {t('tasks.filter.situation')}
          </label>
          <select
            id={situationId}
            className={`${FIELD_CONTROL} truncate pr-10`}
            value={situation ?? ''}
            onChange={(event) => write({ [SITUATION]: event.target.value === '' ? null : event.target.value })}
            data-testid="tasks.filter.situation"
          >
            <option value="">{t('tasks.filter.all')}</option>
            {SITUATIONS.map((name) => (
              <option key={name} value={name}>
                {t(`attention.counter.${name}`)}
              </option>
            ))}
          </select>
        </span>
        {/* the table orders by its columns instead */}
        {mode !== 'table' && <OrderSelect sorts={sorts} />}
        {/* "Only open tasks" of the grouping by responsible person (06-web.md section 5.1a) */}
        {personOn && (
          <label className="inline-flex h-11 flex-none items-center gap-2 self-end whitespace-nowrap text-sm md:h-10">
            <input
              type="checkbox"
              className="h-4 w-4"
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
          <div className="flex min-w-0 items-center gap-2">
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
      {/* how the tasks are handled (ADR-1012; while the table shows its column, in that column's header) */}
      {handlingOn && !headerColumns.has(HANDLING_COLUMN) && (
        <HandlingFilter
          filters={table.filters}
          onFilters={(filters) => setTable({ ...table, filters: [...filters] })}
        />
      )}
      {/* the grouping, the saved views and "Manage labels" (ADR-455), behind "More filters and counts" as well: the
          prototype has no row of their own above the list (at 390 px they stacked above it); not for a situation of
          the start page, whose list is the hub's attention list */}
      {situation === null && (
        <div className="flex min-w-0 flex-wrap items-end gap-x-4 gap-y-2" data-testid="tasks.views">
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
            orderKept={mode === 'table' ? tableSortKept === table.sort : isColumn(order)}
          />
          {!dialog && (
            <button
              type="button"
              className="min-h-11 rounded border border-gray-300 px-4 text-sm md:min-h-10"
              onClick={() => setDialog(true)}
              data-testid="tasks.labels.manage"
            >
              {t('ticketing.labels.manage')}
            </button>
          )}
        </div>
      )}
    </>
  );
  // while the hub has the start page of net free on (ADR-1189), whose page shows no person and no analysis: what only
  // that start page offered - its list by person and "Process analysis" of the organization for a user who may write
  // a workgroup, the start page's read-only note for one who may write none (the landing page of before kept them)
  const startViews = netFree && (
    <div className="flex min-w-0 flex-wrap items-start gap-x-6 gap-y-1" data-testid="tasks.start-views">
      <Link
        className="flex min-h-11 items-center text-sm text-blue-800 hover:underline"
        to={`/o/${encodeURIComponent(org)}/people`}
        data-testid="tasks.people"
      >
        {t('mainagent.switch.person')}
      </Link>
      {writable.length > 0 ? (
        <Disclosure summary={t('tasks.analysis')} inline testId="tasks.org-analysis">
          <div className="flex min-w-0 flex-col items-start gap-2">
            <AnalysisButton
              org={org}
              scope="org"
              workgroups={writable}
              initial={writable[0]!}
              name={(wg) => wgName(org, wg)}
            />
          </div>
        </Disclosure>
      ) : (
        <p className="flex min-h-11 items-center text-sm text-gray-700" data-testid="home.read-only">
          {t('home.read-only')}
        </p>
      )}
    </div>
  );
  // no task yet: the empty state of the tasks (`FirstTask`), also while the start page of net free is on (ADR-1189)
  const empty = filtered ? (
    <p className="text-gray-700">{t('tasks.overview.no-match')}</p>
  ) : (
    <FirstTask org={org} state={state} userId={userId} directory={directory} />
  );
  const list = situation === null ? null : situationList(situation, userId, now);
  return (
    // the Tasks page of the DFX Work design (the prototype's `pages/tasks.js`; `/o/:org/tasks` and `/o/:org/tasks/all`
    // are this one page): the head with "Capture task" and the view switch, the capture form, the filter card, "More
    // filters and counts", then the list with its preview from 1100 px, the table or the board. The page may be long:
    // it is the full list of the tasks.
    <Page fullList testId="tasks.overview">
      <PageHead
        title={t('tasks.overview.title')}
        tools={
          <>
            {captureButton}
            <ViewSwitch value={mode} onChange={setMode} />
          </>
        }
        testId="tasks.overview.head"
      />
      {capture}
      <TasksFilterCard
        search={search}
        onSearch={setSearch}
        showSearch={!titleHeader}
        workgroup={picked.length > 1 ? SEVERAL : (picked[0]?.wg ?? '')}
        workgroups={places.map((item) => ({ value: item.wg, label: placeName(item) }))}
        several={
          picked.length > 1 ? { value: SEVERAL, label: t('ticketing.table.chosen', { count: picked.length }) } : null
        }
        onWorkgroup={(wg) => setChosen(wg === '' ? [] : [wg])}
        showWorkgroup={!inHeader.has('workgroup')}
        state={workState}
        onState={(next) => write({ [WORK_STATE]: next })}
        mine={mine}
        onMine={(next) => write({ [MINE]: next ? YES : null })}
        active={filtered || order !== ORDERS[0]}
        onReset={reset}
      />
      {personOn && (
        <QueryBar
          org={org}
          userId={userId}
          text={queryText}
          // the names of the route's organization: read while the hub has work management on (`useQuery`)
          names={query.names!}
          problem={query.problem}
          pending={query.pending}
          scanning={query.part !== null && query.part.where !== null}
          onApply={(next) => write({ [QUERY]: next })}
        />
      )}
      {active.length > 0 && (
        // the filters without a field of their own: in words, each a quiet button that clears it
        <p className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 text-sm" data-testid="tasks.filter.actives">
          {active.map((item) => (
            <button
              key={item.key}
              type="button"
              className="inline-flex min-h-11 min-w-0 items-center text-left text-gray-700 [overflow-wrap:anywhere] hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 md:min-h-8"
              aria-label={t('calm.filter.chip.remove', { label: item.label, value: item.value })}
              onClick={item.onRemove}
              data-testid="tasks.filter.active"
              data-key={item.key}
            >
              {t('calm.filter.chip', { label: item.label, value: item.value })}
            </button>
          ))}
        </p>
      )}
      <MoreFilters>{moreControls}</MoreFilters>
      {/* above the tasks: their list reads on while it is scrolled, so nothing stands below it */}
      {startViews}
      {list !== null && situation !== null ? (
        // a situation of the start page: its tasks as the hub's attention list of the route's organization, searched
        // by the title of the filter card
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
          query={search}
          // "Waiting for me" starts with the open deploy requests that wait for the reader (ADR-849 section 7), which
          // the hub counts in it
          // and stands for them, so once they were read the list says nothing waits only while neither waits
          {...(situation === MINE && {
            lead: (
              <DeployApprovalList
                org={org}
                wgName={(id) => workgroupLabel(t, directory, state, id)}
                onCount={setDeploys}
                testId="tasks.situation.deploys"
              />
            ),
            leading: deploys,
          })}
        />
      ) : (
        <div className="flex min-w-0 flex-col gap-4" data-testid="tasks.dashboard" data-mode={mode}>
          {dialog && <LabelsDialog org={org} onClose={() => setDialog(false)} />}
          {mode !== 'board' && groupBy === PERSON && (
            <PeopleStatus
              people={people.people}
              failed={people.failed}
              narrowed={narrowed}
              counting={people.counting !== undefined}
            />
          )}
          {mode === 'list' || mode === 'board' ? (
            <TaskTable
              org={org}
              orgs={listOrgs}
              listId="tasks.overview"
              wgs={wgs}
              state={key}
              search={search}
              githubOrg={tickets.githubOrg}
              githubRepo={tickets.githubRepo}
              columns={listFilters}
              query={query.part}
              notUnique={table.notUnique}
              showWorkgroup
              group={mode === 'board' ? null : group}
              layout={mode === 'board' ? 'board' : 'list'}
              {...(boardCounts !== undefined && { boardCounts })}
              preview
              empty={empty}
            />
          ) : (
            <TableView
              org={org}
              orgs={listOrgs}
              wgs={wgs}
              listKey={key}
              search={search}
              onSearch={setSearch}
              workgroupFilter={viewWgs}
              onWorkgroupFilter={setChosen}
              workgroupOptions={places.map((item) => ({ id: item.wg, label: placeName(item) }))}
              githubOrg={tickets.githubOrg}
              githubRepo={tickets.githubRepo}
              query={query.part}
              rangesSent={rangesSent}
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
    </Page>
  );
}

/** The order of the list (`?sort=`; the first one, the latest activity, is the default and leaves the address as it
 *  is), among the further filters (the prototype's "Sort"); the table orders by its columns instead. */
function OrderSelect({ sorts }: { readonly sorts: readonly { readonly id: string; readonly label: string }[] }) {
  const { t } = useI18n();
  const id = useId();
  const [value, setSort] = useQueryParam(SORT_KEY);
  const chosen = sorts.find((item) => item.id === value) ?? sorts[0]!;
  return (
    <span className={SELECT_FIELD}>
      <label htmlFor={id} className={FIELD_LABEL}>
        {t('calm.list.sort')}
      </label>
      <select
        id={id}
        className={`${FIELD_CONTROL} truncate pr-10`}
        value={chosen.id}
        onChange={(event) => setSort(event.target.value === sorts[0]!.id ? null : event.target.value)}
        data-testid="tasks.overview.sort"
      >
        {sorts.map((item) => (
          <option key={item.id} value={item.id}>
            {item.label}
          </option>
        ))}
      </select>
    </span>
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
  // while the hub has work management on, a topic has its status board (WM-20): the board of this switch is then named
  // the situation board, so that "Board" names one thing (ADR-906 section 3); its mode and its code stay `board`
  const { app } = useAppEnv();
  const work = useStore(workManagementOn, app.store);
  // the one switch of the app between views (`ToggleGroup`, as the start page's "By situation | By person")
  return (
    <ToggleGroup
      value={value}
      values={VIEW_MODES}
      label={t('ticketing.mode.label')}
      text={(mode) => t(work && mode === 'board' ? 'ticketing.mode.situation' : `ticketing.mode.${mode}`)}
      onChange={onChange}
      testId="tasks.mode"
    />
  );
}
