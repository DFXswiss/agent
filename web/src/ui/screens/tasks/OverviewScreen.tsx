// The task dashboard (ADR-108; built on the task overview of KOR-32, route `/o/:org/tasks`, right `org:member`):
// every task the user can read, in every organization of `GET /v1/me` whose log is verified and every workgroup there
// the user can read (from the verified membership logs; the others are never requested) – captured tasks without an
// agent and agent tasks in the List | Table | Board view; the board's four columns are the attention overview groups
// waiting, working, no agent and closed. Filters: organization, workgroup (only those lists are loaded), state, the
// hub's nine situations (HOT-53), status, urgency (the priority), person and topic and "My tasks" (hub side), the title
// search and the GitHub organisation and repository (in the browser: sealed; bounded per request, `scan.ts`). Order:
// latest activity, newest, or most urgent first. The closed "More filters and figures" card contains the counters per
// situation, status and urgency (`TaskCounters.tsx`); a click on one filters. "Capture task"
// records a task without an agent in a writable workgroup of the route's organization (E-41). While the hub has the
// feature `task_handling` on, "More filters" also filters by how a task is handled (`HandlingFilter.tsx`, ADR-1012).
// "All tasks | My tasks" (the app's one switch, `ToggleGroup`) narrows the dashboard with one click to the tasks the
// reader created or is assigned to: the hub lists and counts them for the reader of the request (`mine=1`,
// `core/tasks/filters.ts`), in every mode. While it is on, the counters per status and the order stand right below it
// instead of in the closed card - once on the page, never twice.
// While the hub has work management on, the list and the table group also by responsible person (06-web.md section
// 5.1a: the person, else the signed opener; each header with the hub's open tasks of the person and those active now,
// `usePeopleCounts`), and "Only open tasks" narrows to the statuses todo and inProgress; the start page's link opens
// both at once (`?group=person`, read once when the page opens).
// Filters live in the screen's state, not in the URL: a search text in the address would reach the hub on a reload.
// The two exceptions name no content: "My tasks" (`?mine=1`; `?mine=0` switches it off against an applied view that
// keeps it), so a reload and a shared link keep it - each reader sees their own tasks -, and the situation
// (`?situation=mine|blocked|working|done`, `core/attention/situation.ts`): chosen, the list shows exactly the tasks of
// that situation, as the hub's attention list of the route's organization (across the readable workgroups, paged by
// the hub), and the other filters give way to it.
import { useEffect, useId, useMemo, useState } from 'react';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import { meOrgs } from '../../../core/account/session';
import { isSituation, type Situation, SITUATIONS, situationList } from '../../../core/attention/situation';
import { countsScope } from '../../../core/tasks/counts';
import { stripped } from '../../../core/tasks/fields';
import { NONE, ORDERS, type Order, withOpen } from '../../../core/tasks/filters';
import { groupingFor, toggleCollapsed } from '../../../core/tasks/grouping';
import { HANDLING_COLUMN, taskHandlingOn, viewColumns } from '../../../core/tasks/handling';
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
import { useNow } from '../../countdown/useNow';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { ToggleGroup } from '../../responsive/ToggleGroup';
import { useAppEnv } from '../../shell/context';
import { AttentionGroup } from '../home/AttentionGroup';
import { CaptureForm } from './CaptureForm';
import { useDirectories, useDirectory, useOrgView } from './hooks';
import { TaskCounters, type TaskCountersProps, useTaskCounts } from './TaskCounters';
import { StateFilter, TaskTable } from './TaskTable';
import {
  type HiddenFilter,
  hubKey,
  NO_FILTERS,
  type TicketFilterValues,
  TicketFilters,
  ticketFiltered,
} from './TicketFilters';
import { selectLogs, useTopicsOf } from './tickets';
import { useFieldDefs, useFieldNamesOf, useLabelsOf } from './fieldkit';
import { GroupControl, type GroupProps, type Grouping, NO_GROUPING, PeopleStatus, useGroupName } from './Grouping';
import { HandlingFilter } from './HandlingFilter';
import { usePeopleCounts } from './usePeopleCounts';
import { LabelsDialog } from './LabelsDialog';
import { LabelFilter, labelFilters, shownColumns, TableView } from './TableView';
import { useViews, ViewsBar } from './ViewsBar';
import '../../../core/i18n/lazy/ticketing';
import '../../../core/i18n/lazy/tasks';
import '../../../core/i18n/lazy/tickets';

const FIELD = 'flex w-full min-w-0 items-center gap-2 sm:w-auto';
/** The choice shown while a saved view picked several organizations or workgroups. */
const SEVERAL = '*several';
const SELECT = 'min-h-11 min-w-0 max-w-full flex-1 rounded border border-gray-300 px-2 sm:flex-none';
const NO_COLUMNS: ReadonlySet<string> = new Set();
/** "My tasks" in the address: `1` on, `0` off (against an applied view that keeps it); absent: as the view says. */
const MINE_PARAM = 'mine';
/** The two sides of the switch "All tasks | My tasks". */
const WHOSE = ['all', 'mine'] as const;

interface Place {
  readonly org: string;
  readonly wg: string;
}

/** The existing hub situation view selector. */
function SituationFilter({
  value,
  onChange,
}: {
  readonly value: Situation | null;
  readonly onChange: (value: Situation | null) => void;
}) {
  const { t } = useI18n();
  const id = useId();
  return (
    <div className={FIELD}>
      <label htmlFor={id} className="text-sm">
        {t('tasks.filter.situation')}
      </label>
      <select
        id={id}
        className={SELECT}
        value={value ?? ''}
        onChange={(event) => onChange(isSituation(event.target.value) ? event.target.value : null)}
        data-testid="tasks.filter.situation"
      >
        <option value="">{t('tasks.filter.situation.all')}</option>
        {SITUATIONS.map((name) => (
          <option key={name} value={name}>
            {t(`attention.counter.${name}`)}
          </option>
        ))}
      </select>
    </div>
  );
}

/**
 * The browser filters of the table the list applies as well (list mode), each named, with a button to clear it; with
 * `onClearNotUnique` also "Only not unique" (on in the list, or in the table while no unique column shows its box).
 */
function ActiveFilters({
  filters,
  name,
  onClear,
  onClearNotUnique,
}: {
  readonly filters: readonly ColumnFilter[];
  readonly name: (column: string) => string;
  readonly onClear: (filter: ColumnFilter) => void;
  readonly onClearNotUnique: (() => void) | null;
}) {
  const { t } = useI18n();
  if (filters.length === 0 && onClearNotUnique === null) return null;
  const notUniqueName = t('ticketing.table.duplicates');
  const value = (filter: ColumnFilter): string => {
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
  };
  return (
    <div className="flex flex-wrap items-center gap-2 text-sm" data-testid="tasks.active-filters">
      <span className="text-gray-700">{t('ticketing.filters.active')}</span>
      {/* at most one filter per column of the table: the built-ins and the fields of one topic (at most 50) */}
      <ul className="flex flex-wrap gap-2">
        {filters.map((filter) => (
          <li
            key={filter.column}
            className="flex items-center gap-1 rounded border border-gray-300 pl-2"
            data-testid="tasks.active-filters.item"
            data-column={filter.column}
          >
            <span>
              {name(filter.column)}: {value(filter)}
            </span>
            <button
              type="button"
              className="min-h-11 min-w-11 underline"
              aria-label={t('ticketing.filters.clear-named', { name: name(filter.column) })}
              onClick={() => onClear(filter)}
              data-testid="tasks.active-filters.clear"
            >
              {t('ticketing.filters.clear')}
            </button>
          </li>
        ))}
        {onClearNotUnique !== null && (
          <li
            className="flex items-center gap-1 rounded border border-gray-300 pl-2"
            data-testid="tasks.active-filters.item"
            data-column="notUnique"
          >
            <span>{notUniqueName}</span>
            <button
              type="button"
              className="min-h-11 min-w-11 underline"
              aria-label={t('ticketing.filters.clear-named', { name: notUniqueName })}
              onClick={onClearNotUnique}
              data-testid="tasks.active-filters.clear"
            >
              {t('ticketing.filters.clear')}
            </button>
          </li>
        )}
      </ul>
    </div>
  );
}

export function OverviewScreen() {
  const { org } = useParams() as { readonly org: string };
  const { app } = useAppEnv();
  const { t } = useI18n();
  const orgId = useId();
  const wgId = useId();
  const searchId = useId();
  const orderId = useId();
  const captureId = useId();
  const { state, userId } = useOrgView(org);
  const profile = useStore((store) => store.me.profile, app.store);
  const handlingOn = useStore(taskHandlingOn, app.store);
  const allKey = [org, ...meOrgs(profile).flatMap((item) => (item.org_id === org ? [] : [item.org_id]))].join(',');
  const all = useMemo(() => allKey.split(','), [allKey]);
  const selectAll = useMemo(() => selectLogs(allKey), [allKey]);
  const logs = useStore(selectAll, app.store);
  const directories = useDirectories(all);
  const [chosenOrgs, setChosenOrgs] = useState<readonly string[]>([]);
  const directory = useDirectory(org, state !== null);
  const now = useNow(true, 30_000);
  const [params, setParams] = useSearchParams();
  const asked = params.get('situation');
  const situation = isSituation(asked) ? asked : null;
  const [filter, setFilter] = useState<string | null>(null);
  const [chosen, setChosen] = useState<readonly string[]>([]);
  // the grouping by responsible person and "only open tasks" (06-web.md section 5.1a): only while the hub has work
  // management on; the dashboard's link opens the page with both (`?group=person`, read once when the page opens)
  const personOn = useStore(workManagementOn, app.store);
  const [personAsked] = useState(() => params.get('group') === PERSON);
  const [open, setOpen] = useState(personAsked);
  const [search, setSearch] = useState('');
  const [tickets, setTickets] = useState<TicketFilterValues>(NO_FILTERS);
  const [order, setOrder] = useState<Order>('activity');
  const [mode, setMode] = useState<ViewMode>('list');
  const [labels, setLabels] = useState<readonly string[]>([]);
  const [table, setTable] = useState<TableConfig>(DEFAULT_CONFIG);
  const [grouping, setGrouping] = useState<Grouping>(personAsked ? { by: PERSON, collapsed: [] } : NO_GROUPING);
  // the applied saved view: the address's `view` (ADR-455 section 6); `appliedId` is the one whose settings are applied
  const activeView = params.get('view');
  const [appliedId, setAppliedId] = useState<string | null>(null);
  // the view the dashboard moved the address to, until the address shows it: the router changes the address in a
  // transition, and until then the old address must not apply its view again (`undefined`: no move under way)
  const [moving, setMoving] = useState<string | null | undefined>(undefined);
  if (moving !== undefined && moving === activeView) setMoving(undefined);
  const views = useViews(org, userId);
  // "My tasks": the address decides when it says so (`?mine=1|0`: a reload and a shared link keep the choice), else
  // the applied saved view as it is stored now (`viewMine`, its filter `mine` - also right after "Save" or "Save as",
  // which write it; a view that kept "only mine" of an earlier version keeps working: its `mine` is "My tasks" now).
  // The view counts while the address names it (or is on its way there, `moving`): going back to an address without
  // it leaves no "My tasks" the address does not say
  const namedView = moving !== undefined ? moving : activeView;
  const viewMine =
    namedView !== null && namedView === appliedId && views.find((item) => item.id === appliedId)?.filters.mine === true;
  const mineAsked = params.get(MINE_PARAM);
  const mine = mineAsked === '1' ? true : mineAsked === '0' ? false : viewMine;
  const setActiveView = (id: string | null, applied = false) => {
    // the dashboard's settings are those of `id` now (a view applied or just saved as new); "No saved view": none, so
    // the next view in the address (also the same one, going back) is applied anew
    setAppliedId(id);
    const changed = new URLSearchParams(params);
    if (id === null) changed.delete('view');
    else changed.set('view', id);
    // "My tasks" in the address: a view chosen in the bar decides it itself (`applied`); else - "No saved view", or a
    // view just saved from what the dashboard shows - the address keeps what is shown, so a reload shows the same
    if (applied || !mine) changed.delete(MINE_PARAM);
    else changed.set(MINE_PARAM, '1');
    if (changed.toString() === params.toString()) return;
    setMoving(id);
    setParams(changed);
  };
  /** "My tasks" switched on or off: kept in the address unless the applied view says the same. */
  const chooseMine = (next: boolean) => {
    const changed = new URLSearchParams(params);
    if (next === viewMine) changed.delete(MINE_PARAM);
    else changed.set(MINE_PARAM, next ? '1' : '0');
    setParams(changed, { replace: true });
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
  const [captureOpen, setCaptureOpen] = useState(false);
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
  const key = withOpen(hubKey(filter, activeTickets, listOrder, mine), openOnly);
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
  // a filter of the browser (the search, GitHub, labels, the table's filters, "Only not unique") narrows the rows but
  // not the hub's figures: no group by person without rows then, and the page says so. "My tasks" is none of them: it
  // is in the hub's list key, so the figures per person count under it as well
  const narrowed =
    clientFiltered({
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
  // a saved view's settings applied: its filters, mode, columns, order and grouping (ADR-455 section 6)
  const applySettings = (view: SavedView) => {
    const chosenFilters = view.filters;
    setAppliedId(view.id);
    setMode(view.mode);
    // every organization and workgroup of the view (a view may name several)
    setChosenOrgs(chosenFilters.orgs);
    setChosen(chosenFilters.workgroups);
    setFilter(chosenFilters.state === '' ? null : chosenFilters.state);
    setTickets({
      overview: chosenFilters.overview,
      status: chosenFilters.status,
      urgency: chosenFilters.urgency,
      assignee: chosenFilters.assignee,
      topic: chosenFilters.topic,
      githubOrg: chosenFilters.github_org,
      githubRepo: chosenFilters.github_repo,
    });
    setLabels(chosenFilters.labels);
    // one search: the field above the list, or the title column's header while that column is shown (`search`); a view
    // of an earlier version may keep it as `title` (the title column's filter then), read as the search
    setSearch(chosenFilters.search !== '' ? chosenFilters.search : chosenFilters.title);
    // the list's order: the view's order where the hub has it, else the latest activity
    setOrder((hubOrder(view.sort) as Order | null) ?? 'activity');
    setTable({
      columns: view.columns.length === 0 ? DEFAULT_CONFIG.columns : view.columns,
      sort: view.sort,
      widths: view.widths,
      filters: [...chosenFilters.fields, ...chosenFilters.ranges],
      titles: view.titles,
      notUnique: chosenFilters.notUnique,
    });
    setGrouping({ by: view.groupBy, collapsed: view.collapsed });
  };
  /** A view chosen in the views bar: its settings, and its ID in the address. */
  const apply = (view: SavedView) => {
    applySettings(view);
    setActiveView(view.id, true);
  };
  // the applied view lives in the address (`?view=<id>`): a reload, going back or forward applies it again once the
  // views are read (state derived during render: the address names a view whose settings are not applied yet)
  // the view the address names is read by its ref (its whole history), also beyond the bounded pull of the views
  useEffect(() => {
    if (activeView !== null) loadView(app.tasks, org, activeView).catch(() => undefined);
  }, [app, org, activeView]);
  const pending =
    moving !== undefined || activeView === null || activeView === appliedId
      ? null
      : views.find((item) => item.id === activeView);
  if (pending !== null && pending !== undefined) applySettings(pending);
  // until the route's log is verified and the user is known (two checks, KOR-32: each condition on its own, both
  // reached by the unit tests)
  const chooseSituation = (next: Situation | null) => {
    const changed = new URLSearchParams(params);
    if (next === null) changed.delete('situation');
    else changed.set('situation', next);
    setParams(changed, { replace: true });
  };
  const loading = (
    <p className="p-4" data-testid="tasks.loading">
      {t('tasks.loading')}
    </p>
  );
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
  const filtered =
    shown.length !== verified.length ||
    filter !== null ||
    picked.length > 0 ||
    mine ||
    openOnly ||
    search.trim() !== '' ||
    labels.length > 0 ||
    table.filters.length > 0 ||
    table.notUnique ||
    ticketFiltered(activeTickets);
  const reset = () => {
    setChosenOrgs([]);
    setFilter(null);
    setChosen([]);
    if (mine) chooseMine(false);
    setOpen(false);
    setSearch('');
    setTickets(NO_FILTERS);
    setLabels([]);
    setTable({ ...table, filters: [], notUnique: false });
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
    // without the column of the handling (ADR-1012: no column of a view, `viewColumns`)
    ...viewColumns(table),
    // a list order that is no column of the contract (`view_column`: an order by consumption) is not kept: the view
    // takes the default order, and the views bar says so (`orderKept`)
    sort: mode === 'table' ? table.sort : isColumn(order) ? { column: order, direction: 'desc' } : null,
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
  const heading = (
    <div className="flex min-w-0 flex-col gap-1">
      <h1 className="text-xl font-semibold" data-testid="tasks.overview.title">
        {t('tasks.overview.title')}
      </h1>
      <p className="text-sm text-gray-700">{t('tasks.overview.intro')}</p>
    </div>
  );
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
      <main className="mx-auto flex w-full max-w-screen-2xl flex-col gap-4 p-4" data-testid="tasks.overview">
        <div className="flex flex-col justify-between gap-3 md:flex-row md:items-start">
          {heading}
          {captureButton}
        </div>
        {capture}
        <div className="rounded-lg border border-gray-200 bg-white p-4" data-testid="tasks.filters">
          <SituationFilter value={situation} onChange={chooseSituation} />
        </div>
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
        />
      </main>
    );
  }
  // the order of the list and the board (the table orders by its sort): in the closed card, or beside the status
  // counters of "My tasks"
  const orderSelect = mode !== 'table' && (
    <div className={FIELD}>
      <label htmlFor={orderId} className="text-sm">
        {t('tasks.order.label')}
      </label>
      <select
        id={orderId}
        className={SELECT}
        value={order}
        onChange={(event) => setOrder(event.target.value as Order)}
        data-testid="tasks.order"
      >
        {ORDERS.map((value) => (
          <option key={value} value={value}>
            {t(`tasks.order.${value}`)}
          </option>
        ))}
      </select>
    </div>
  );
  // the hub's counters and what a click on one sets: the same in the closed card and, for the status of "My tasks",
  // right below the switch (`TaskCounters` shows the part each place asks for)
  const counters: Omit<TaskCountersProps, 'part'> = {
    loaded,
    overview: mode === 'board' ? '' : tickets.overview,
    overviewEnabled: mode !== 'board',
    status: tickets.status,
    urgency: tickets.urgency,
    onOverview: (overview) => setTickets({ ...tickets, overview }),
    onStatus: (status) => setTickets({ ...tickets, status }),
    onUrgency: (urgency) => setTickets({ ...tickets, urgency }),
  };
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
  return (
    <main
      className={`mx-auto flex w-full ${mode === 'list' ? 'max-w-3xl' : 'max-w-6xl'} min-w-0 flex-col gap-4 p-4`}
      data-testid="tasks.overview"
      data-mode={mode}
    >
      <div className="flex flex-col justify-between gap-3 md:flex-row md:items-start">
        {heading}
        {captureButton}
      </div>
      {capture}
      <div
        className="flex flex-wrap items-end gap-x-4 gap-y-3 rounded-lg border border-gray-200 bg-white p-4"
        data-testid="tasks.filters"
      >
        {/* the search (a view's `search`); while the table shows the title column, its header is this search */}
        {!inHeader.has('title') && (
          <div className="flex w-full flex-col gap-1 sm:w-auto">
            <label htmlFor={searchId} className="text-sm">
              {t('tasks.search.label')}
            </label>
            <input
              id={searchId}
              type="search"
              className="min-h-11 rounded border border-gray-300 px-2"
              value={search}
              placeholder={t('tasks.search.placeholder')}
              onChange={(event) => setSearch(event.target.value)}
              data-testid="tasks.search"
            />
          </div>
        )}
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
        {/* one click narrows the dashboard to the reader's own tasks (the hub's filter `mine=1`), in every mode */}
        <ToggleGroup
          value={mine ? 'mine' : 'all'}
          values={WHOSE}
          label={t('tasks.whose.label')}
          text={(whose) => t(`tasks.whose.${whose}`)}
          onChange={(whose) => chooseMine(whose === 'mine')}
          testId="tasks.whose"
        />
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
        {filtered && (
          <button
            type="button"
            className="min-h-11 text-blue-800 underline"
            onClick={reset}
            data-testid="tasks.filter.reset"
          >
            {t('tasks.filter.reset')}
          </button>
        )}
        {/* "My tasks": their status at a glance (the hub's counters of the same set; a click filters) and the order */}
        {mine && (
          <div className="flex w-full flex-wrap items-end gap-x-4 gap-y-3" data-testid="tasks.mine">
            <TaskCounters part="status" {...counters} />
            {orderSelect}
          </div>
        )}
      </div>
      <details className="rounded-lg border border-gray-200 bg-white" data-testid="tasks.filters.more">
        <summary className="flex min-h-11 cursor-pointer items-center px-4 py-2 font-medium">
          {t('tasks.filters.more')}
        </summary>
        <div className="flex flex-col gap-4 border-t border-gray-200 p-4">
          <TaskCounters part={mine ? 'others' : 'all'} {...counters} />
          <div className="flex flex-wrap items-end gap-x-4 gap-y-2">
            <SituationFilter value={null} onChange={chooseSituation} />
            <StateFilter value={filter} onChange={setFilter} />
            {/* the order stands beside the status counters while "My tasks" is on (one control, never both) */}
            {!mine && orderSelect}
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
          {/* how the tasks are handled (ADR-1012; while the table shows its column, in that column's header) */}
          {handlingOn && !headerColumns.has(HANDLING_COLUMN) && (
            <HandlingFilter
              filters={table.filters}
              onFilters={(filters) => setTable({ ...table, filters: [...filters] })}
            />
          )}
        </div>
      </details>
      <div className="flex flex-wrap items-end gap-x-4 gap-y-2" data-testid="tasks.views">
        <ViewSwitch value={mode} onChange={setMode} />
        {mode !== 'board' && <GroupControl value={applied} onChange={setGrouping} fields={fields} person={personOn} />}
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
      {/* the list shows every browser filter here; the table those of a column it does not show (hidden, or a field of
          another topic), which apply all the same */}
      <ActiveFilters
        filters={table.filters.filter((item) => !HUB_COLUMNS.has(item.column) && !headerColumns.has(item.column))}
        name={(column) => {
          const field = fieldOf(column);
          if (field === null) return t(`ticketing.column.${column}`);
          return fieldNames.get(field) ?? t('ticketing.field.unknown');
        }}
        onClear={(filter) => setTable({ ...table, filters: table.filters.filter((item) => item !== filter) })}
        onClearNotUnique={table.notUnique && !uniqueShown ? () => setTable({ ...table, notUnique: false }) : null}
      />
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
    </main>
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
