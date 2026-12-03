// Saved views of the task dashboard (ADR-455 section 6): the org-scope kind `view.profile`, header `ref` = the view ID,
// sealed under the org key, kept on the hub (E-50: the same views in every browser). Body `body_view_profile` of
// contracts/events/objects.json: `{name, shared, mode, filters, columns, sort, widths?, titles?, group_by?, collapsed?,
// deleted?}` (`titles`: column key → display name; `group_by` and `collapsed`: the grouping of section 5a,
// `grouping.ts`).
//
// - Owned by its author: the newest verified event of a `ref` written by the person of the author of the `ref`'s first
//   event wins (an agent of that person writes for it); an event of another member is ignored. `deleted: true` removes
//   the view from the lists.
// - Private or shared: a private view is listed only for its author, a shared one for every member, who may apply it or
//   save it as their own. Private means "not listed for others": the body is sealed under the org key.
// - The filters are the contract's `view_filters`: only the set ones are written; a custom field's filter is
//   `fields[<field id>]` (`min`/`max`, `from`/`to`, `options`, `bool` or `text`); the table's filter of the title
//   column is `title`, its ranges of the number, creation and last activity are `number` (`min`/`max`), `created` and
//   `activity` (`from`/`to`, days), "Only not unique" is `not_unique: true`. The table's filter of the workgroup column
//   is kept as the view's `workgroups` (the screen maps it).
import type { OrgState } from '../log/state';
import { isRecord } from '../registry';
import type { EventEntry } from '../store/slices/events';
import { orgEntry } from '../store/slices/orgs';
import type { StoreState } from '../store/store';
import { codePoints, folded, isDate } from './fields';
import { COARSE, OVERVIEWS } from './filters';
import { collapsedKeys, isGroupBy } from './grouping';
import { changeOrgEvent, readRefToStart, refEntries, writeOrgEvent } from './org-events';
import { pullOnce, type TasksContext } from './pull';
import { SendError } from './send';
import { type ColumnFilter, fieldColumn, fieldOf, isColumn, type TableSort } from './table';
import { GITHUB_ORG_RE, GITHUB_REPO_RE, TOPIC_PAGES } from './tickets';

export const VIEW_KIND = 'view.profile';
export const VIEW_NAME_MAX = 100;
export const SEARCH_MAX = 200;
/** The order of a view without one of its own: the latest activity first (the hub's default order). */
export const DEFAULT_SORT: TableSort = { column: 'activity', direction: 'desc' };
export const VIEW_MODES = ['list', 'table'] as const;
export type ViewMode = (typeof VIEW_MODES)[number];

/** The dashboard's filters as a view keeps them ("" and [] = any). */
export interface ViewFilters {
  readonly orgs: readonly string[];
  readonly workgroups: readonly string[];
  readonly state: string;
  readonly overview: string;
  readonly status: string;
  readonly urgency: string;
  readonly assignee: string;
  readonly topic: string;
  readonly github_org: string;
  readonly github_repo: string;
  /** Tasks that carry every one of these labels. */
  readonly labels: readonly string[];
  /** The filters of custom fields as the table's column filters (`field:<id>` columns). */
  readonly fields: readonly ColumnFilter[];
  /** The table's ranges of the number, creation and last activity (`RANGE_COLUMNS`, column filters of kind range). */
  readonly ranges: readonly ColumnFilter[];
  readonly mine: boolean;
  readonly search: string;
  /** The table's filter of the title column (contained, any case; "" = none). */
  readonly title: string;
  /** Only the tasks whose unique text another task holds as well ("not unique"). */
  readonly notUnique: boolean;
}

export const NO_VIEW_FILTERS: ViewFilters = {
  orgs: [],
  workgroups: [],
  state: '',
  overview: '',
  status: '',
  urgency: '',
  assignee: '',
  topic: '',
  github_org: '',
  github_repo: '',
  labels: [],
  fields: [],
  ranges: [],
  mine: false,
  search: '',
  title: '',
  notUnique: false,
};

export interface ViewBody {
  readonly name: string;
  readonly shared: boolean;
  readonly mode: ViewMode;
  readonly filters: ViewFilters;
  readonly columns: readonly string[];
  /** null: the default order (`DEFAULT_SORT`). */
  readonly sort: TableSort | null;
  readonly widths: Readonly<Record<string, number>>;
  /** Column key → the name the table shows for it (e.g. "Name" for `title`). */
  readonly titles: Readonly<Record<string, string>>;
  /** The grouping of the list and the table (ADR-455 section 5a; null: none). */
  readonly groupBy: string | null;
  /** The keys of the collapsed groups. */
  readonly collapsed: readonly string[];
}

export interface SavedView extends ViewBody {
  readonly id: string;
  /** The person who owns the view. */
  readonly author: string;
}

const TEXTS = ['state', 'overview', 'status', 'urgency', 'assignee', 'topic', 'github_org', 'github_repo'] as const;
const LISTS = ['orgs', 'workgroups', 'labels'] as const;
/** `view_filters.overview`: the dashboard's situations and the overviews the agent tool filters by (ADR-455 §6). */
export const VIEW_OVERVIEWS: readonly string[] = [...OVERVIEWS, ...COARSE];
/** The bounds of `view_filters` (`maxItems`, `maxProperties`) and of a field filter's text. */
const LIST_MAX: Readonly<Record<(typeof LISTS)[number], number>> = { orgs: 100, workgroups: 100, labels: 20 };
const FIELD_FILTERS_MAX = 50;
const FILTER_OPTIONS_MAX = 100;
const FILTER_TEXT_MAX = 1000;
const COLUMNS_MAX = 100;

const isText = (value: unknown): value is string => typeof value === 'string';
const texts = (value: unknown): string[] => (Array.isArray(value) ? value.filter(isText) : []);
const INTEGER_RE = /^[+-]?\d+$/;

/** The column filter of `fields[id]` of a body (null when it holds nothing the table knows). */
function fieldFilter(id: string, value: unknown): ColumnFilter | null {
  if (!isRecord(value)) return null;
  const column = fieldColumn(id);
  if (isText(value.text)) return { column, kind: 'text', text: value.text };
  if (Array.isArray(value.options)) return { column, kind: 'options', values: texts(value.options) };
  if (value.bool === 'yes' || value.bool === 'no' || value.bool === 'empty') {
    return { column, kind: 'bool', value: value.bool };
  }
  const bound = (item: unknown) => (Number.isSafeInteger(item) || isText(item) ? String(item) : '');
  const [min, max] =
    value.from !== undefined || value.to !== undefined ? [value.from, value.to] : [value.min, value.max];
  const range = { column, kind: 'range' as const, min: bound(min), max: bound(max) };
  return range.min === '' && range.max === '' ? null : range;
}

/** The built-in columns a view keeps a range of: the number (`min`/`max`), creation and last activity (`from`/`to`). */
export const RANGE_COLUMNS: ReadonlySet<string> = new Set(['number', 'created', 'activity']);

/** A bound of the number range as the contract takes it (`view_task_number`: a task number, 1 or more). */
const taskNumber = (value: unknown): boolean => Number.isSafeInteger(value) && (value as number) >= 1;

/** The range filter of a built-in column of a body (null when it holds no well-formed bound). */
function rangeFilter(column: string, value: unknown): ColumnFilter | null {
  if (!isRecord(value)) return null;
  const numbered = column === 'number';
  const bound = (item: unknown) =>
    numbered ? (taskNumber(item) ? String(item) : '') : isText(item) && isDate(item) ? item : '';
  const [min, max] = numbered ? [bound(value.min), bound(value.max)] : [bound(value.from), bound(value.to)];
  return min === '' && max === '' ? null : { column, kind: 'range', min, max };
}

/** The `number`, `created` or `activity` body of a range filter (null when it narrows nothing well-formed). */
function rangeBody(filter: ColumnFilter): Record<string, unknown> | null {
  if (filter.kind !== 'range') return null;
  const [min, max] = [filter.min.trim(), filter.max.trim()];
  if (filter.column === 'number') {
    const ok = (bound: string) => INTEGER_RE.test(bound) && taskNumber(Number(bound));
    const numbers = { ...(ok(min) && { min: Number(min) }), ...(ok(max) && { max: Number(max) }) };
    return Object.keys(numbers).length === 0 ? null : numbers;
  }
  const dates = { ...(isDate(min) && { from: min }), ...(isDate(max) && { to: max }) };
  return Object.keys(dates).length === 0 ? null : dates;
}

/** The filters of a body (unknown or malformed parts take their default). */
export function parseFilters(value: unknown): ViewFilters {
  if (!isRecord(value)) return NO_VIEW_FILTERS;
  const fields = isRecord(value.fields)
    ? Object.entries(value.fields).flatMap(([id, filter]) => fieldFilter(id, filter) ?? [])
    : [];
  const ranges = [...RANGE_COLUMNS].flatMap((column) => rangeFilter(column, value[column]) ?? []);
  return {
    ...NO_VIEW_FILTERS,
    ...Object.fromEntries(TEXTS.flatMap((name) => (isText(value[name]) ? [[name, value[name]]] : []))),
    // an overview outside the contract's closed list narrows nothing here (the hub would refuse it)
    overview: isText(value.overview) && VIEW_OVERVIEWS.includes(value.overview) ? value.overview : '',
    ...Object.fromEntries(LISTS.map((name) => [name, texts(value[name])])),
    fields,
    ranges,
    mine: value.mine === true,
    search: isText(value.search) ? value.search : '',
    title: isText(value.title) ? value.title : '',
    notUnique: value.not_unique === true,
  };
}

/** The `fields[<id>]` filter of a column filter of a custom field (null when it narrows nothing). */
function fieldBody(filter: ColumnFilter): Record<string, unknown> | null {
  switch (filter.kind) {
    case 'text':
      return filter.text.trim() === '' || /[\r\n]/.test(filter.text) ? null : { text: filter.text.trim() };
    case 'options':
      return filter.values.length === 0 ? null : { options: filter.values };
    case 'bool':
      return { bool: filter.value };
    default: {
      // a range bound must be a safe integer (`ticket_integer`): a larger one is no number the contract takes, and the
      // body is refused before it is sealed (`checkedBody`)
      const [min, max] = [filter.min.trim(), filter.max.trim()];
      if ([min, max].every((bound) => bound === '' || INTEGER_RE.test(bound))) {
        const numbers = { ...(min !== '' && { min: Number(min) }), ...(max !== '' && { max: Number(max) }) };
        return Object.keys(numbers).length === 0 ? null : numbers;
      }
      const dates = { ...(isDate(min) && { from: min }), ...(isDate(max) && { to: max }) };
      return Object.keys(dates).length === 0 ? null : dates;
    }
  }
}

/** The filters as a view writes them (the contract's `view_filters`): only the set and well-formed ones. */
export function filtersBody(filters: ViewFilters): Record<string, unknown> {
  const fields = Object.fromEntries(
    filters.fields.flatMap((filter): [string, unknown][] => {
      const id = fieldOf(filter.column);
      const body = id === null ? null : fieldBody(filter);
      return body === null ? [] : [[id!, body]];
    }),
  );
  const search = filters.search.trim();
  const title = filters.title.trim();
  const ranges = Object.fromEntries(
    filters.ranges.flatMap((filter): [string, unknown][] => {
      const body = RANGE_COLUMNS.has(filter.column) ? rangeBody(filter) : null;
      return body === null ? [] : [[filter.column, body]];
    }),
  );
  return {
    ...ranges,
    ...Object.fromEntries(LISTS.flatMap((name) => (filters[name].length > 0 ? [[name, filters[name]]] : []))),
    ...Object.fromEntries(
      TEXTS.flatMap((name) => {
        const value = filters[name];
        if (value === '') return [];
        if (name === 'github_org' && !GITHUB_ORG_RE.test(value)) return [];
        if (name === 'github_repo' && !GITHUB_REPO_RE.test(value)) return [];
        return [[name, value]];
      }),
    ),
    ...(Object.keys(fields).length > 0 && { fields }),
    ...(filters.mine && { mine: true }),
    ...(search !== '' && codePoints(search) <= SEARCH_MAX && !/[\r\n]/.test(search) && { search }),
    ...(title !== '' && codePoints(title) <= SEARCH_MAX && !/[\r\n]/.test(title) && { title }),
    ...(filters.notUnique && { not_unique: true }),
  };
}

/** The order of a body (null: the default order, the latest activity first). */
function parseSort(value: unknown): TableSort | null {
  if (!isRecord(value) || !isText(value.column) || !isColumn(value.column)) return null;
  const direction = value.direction;
  if (direction !== 'asc' && direction !== 'desc') return null;
  const sort: TableSort = { column: value.column, direction };
  return sort.column === DEFAULT_SORT.column && sort.direction === DEFAULT_SORT.direction ? null : sort;
}

/** The longest display name of a column. */
export const COLUMN_TITLE_MAX = 60;

/** A column's display name as kept (trimmed, 1-60 characters on one line), null for none. */
export function columnTitle(input: string): string | null {
  const title = input.trim();
  return title.length >= 1 && codePoints(title) <= COLUMN_TITLE_MAX && !/[\r\n]/.test(title) ? title : null;
}

/** The display names of a body or a table (column keys and well-formed names only). */
export function columnTitles(value: unknown): Record<string, string> {
  if (!isRecord(value)) return {};
  return Object.fromEntries(
    Object.entries(value).flatMap(([column, title]): [string, string][] => {
      const kept = isColumn(column) && isText(title) ? columnTitle(title) : null;
      return kept === null ? [] : [[column, kept]];
    }),
  );
}

/** The view of a body, null when it has no name or is deleted. */
export function parseView(body: unknown): ViewBody | null {
  if (!isRecord(body) || !isText(body.name) || body.deleted === true) return null;
  const widths = isRecord(body.widths)
    ? Object.fromEntries(
        Object.entries(body.widths).filter(([column, width]) => isColumn(column) && Number.isSafeInteger(width)),
      )
    : {};
  return {
    name: body.name,
    shared: body.shared === true,
    mode: body.mode === 'table' ? 'table' : 'list',
    filters: parseFilters(body.filters),
    columns: texts(body.columns).filter(isColumn),
    sort: parseSort(body.sort),
    widths: widths as Record<string, number>,
    titles: columnTitles(body.titles),
    groupBy: isGroupBy(body.group_by) ? body.group_by : null,
    collapsed: isGroupBy(body.group_by) ? collapsedKeys(texts(body.collapsed)) : [],
  };
}

const NO_VIEWS: readonly SavedView[] = [];
const listed = new WeakMap<
  object,
  Map<string, { readonly log: OrgState | null; readonly views: readonly SavedView[] }>
>();

/** The person an event's author writes for (an agent writes for its person; the author itself without a log). */
const personOf =
  (log: OrgState | null) =>
  (entry: EventEntry): string => {
    const author = entry.header!.author as string;
    return log === null ? author : log.acting(author);
  };

/**
 * The views `user` sees in `org` (own ones and shared ones), by name; the same array while unchanged. The owner of a
 * view is the person of the author of its first event (an agent of a person writes for that person, as in the agent
 * tool); the newest event of the owner's person wins.
 */
export const selectViews =
  (org: string, user: string | null) =>
  (state: StoreState): readonly SavedView[] => {
    const scope = state.events[org];
    if (scope === undefined || user === null) return NO_VIEWS;
    const byRef = refEntries(scope, VIEW_KIND);
    const log = orgEntry(state.orgs, org).log?.state ?? null;
    const byUser = listed.get(byRef) ?? new Map();
    listed.set(byRef, byUser);
    const known = byUser.get(user);
    if (known !== undefined && known.log === log) return known.views;
    const person = personOf(log);
    const views = [...byRef]
      .flatMap(([id, entries]): SavedView[] => {
        const owner = person(entries[0]!);
        const own = entries.filter((entry) => person(entry) === owner);
        const body = parseView(own.at(-1)!.body);
        return body !== null && (owner === user || body.shared) ? [{ ...body, id, author: owner }] : [];
      })
      // by name in the one rule of case, then by ID: the agent tool's `task view list` (no locale order)
      .sort(
        (a, b) =>
          Number(folded(a.name) > folded(b.name)) - Number(folded(a.name) < folded(b.name)) ||
          Number(a.id > b.id) - Number(a.id < b.id),
      );
    byUser.set(user, { log, views });
    return views;
  };

/** Pulls the views of `org` once per sign-in (newest pages first). */
export function loadViews(context: TasksContext, org: string): Promise<number> {
  return pullOnce(context, org, org, { kinds: [VIEW_KIND], pages: TOPIC_PAGES });
}

/**
 * Reads every version of the view `id` by its ref (`readRefToStart`): a view the address names is applied on its own
 * history – its author and newest version – also when the bounded pull of `loadViews` did not reach it.
 */
export function loadView(context: TasksContext, org: string, id: string): Promise<void> {
  return readRefToStart(context, org, VIEW_KIND, id);
}

/** The trimmed view name, or null when it is empty, longer than 100 characters or not one line. */
export function viewName(input: string): string | null {
  const name = input.trim();
  return name.length >= 1 && codePoints(name) <= VIEW_NAME_MAX && !/[\r\n]/.test(name) ? name : null;
}

const safeInteger = (value: unknown): boolean => Number.isSafeInteger(value);

/**
 * Whether a `fields[<id>]` filter keeps the bounds of `view_field_filter` (options, text, integer bounds; a filter of no
 * option is never written, `fieldBody`).
 */
function fieldFilterFits(filter: Readonly<Record<string, unknown>>): boolean {
  const options = filter.options;
  if (Array.isArray(options) && options.length > FILTER_OPTIONS_MAX) return false;
  if (typeof filter.text === 'string' && codePoints(filter.text) > FILTER_TEXT_MAX) return false;
  return ['min', 'max'].every((bound) => filter[bound] === undefined || safeInteger(filter[bound]));
}

/**
 * The body as written when it keeps the bounds of `body_view_profile` – at most 100 organizations, 100 workgroups and
 * 20 labels, 50 field filters (each with 1–100 options, a text of at most 1000 characters, safe integer bounds), 100
 * columns, display names and widths – else `request_invalid`: a body the contract and the agent tool refuse is never
 * sealed (the tool's `viewcheck.body_problem`).
 */
function checkedBody(body: ReturnType<typeof viewBody>): ReturnType<typeof viewBody> {
  const filters = body.filters as Readonly<Record<string, unknown>>;
  const lists = LISTS.every(
    (name) => !Array.isArray(filters[name]) || (filters[name] as unknown[]).length <= LIST_MAX[name],
  );
  const fields = (filters.fields ?? {}) as Readonly<Record<string, Readonly<Record<string, unknown>>>>;
  const fieldsFit = Object.keys(fields).length <= FIELD_FILTERS_MAX && Object.values(fields).every(fieldFilterFits);
  const titles = (body as { titles?: Record<string, string> }).titles ?? {};
  const sized = [body.columns.length, Object.keys(body.widths).length, Object.keys(titles).length];
  if (!lists || !fieldsFit || sized.some((size) => size > COLUMNS_MAX)) throw new SendError('request_invalid');
  return body;
}

/** The body of `view` as written, or `request_invalid` for a name that is not one or a bound the contract refuses. */
function namedBody(view: ViewBody) {
  const name = viewName(view.name);
  if (name === null) throw new SendError('request_invalid');
  return checkedBody(viewBody({ ...view, name }));
}

/** Saves the dashboard as a new view (a new ID); returns it. */
export function saveView(context: TasksContext, org: string, view: ViewBody): Promise<string> {
  return Promise.resolve()
    .then(() => namedBody(view))
    .then((body) => writeOrgEvent(context, org, VIEW_KIND, body));
}

/** The keys of `body_view_profile` this client writes; any other key of a stored body is kept as it is. */
const BODY_KEYS = new Set([
  'name',
  'shared',
  'mode',
  'filters',
  'columns',
  'sort',
  'widths',
  'titles',
  'group_by',
  'collapsed',
  'deleted',
]);

/**
 * Writes a newer version of the own view `id`: every event of the view is read from the hub to the start first
 * (`changeOrgEvent` with `all`: the owner is the person of the author of its first event, never decided on the bounded
 * pull; refused while unknown or locked), then `build` turns the newest version – parsed and as stored – into the body
 * written. A view the user does not see, or one of someone else, is `not_found` / `forbidden`.
 */
async function writeOwnView(
  context: TasksContext,
  org: string,
  id: string,
  build: (view: SavedView, raw: Readonly<Record<string, unknown>>) => Record<string, unknown>,
): Promise<void> {
  await changeOrgEvent(
    context,
    org,
    VIEW_KIND,
    id,
    (state) => {
      const user = state.me.userId;
      const view = selectViews(org, user)(state).find((item) => item.id === id);
      if (view === undefined) throw new SendError('not_found');
      if (view.author !== user) throw new SendError('forbidden');
      return build(view, newestOwnBody(state, org, id));
    },
    'all',
  );
}

/** The newest body of `id` written by its owner's person (`selectViews`), as stored. */
function newestOwnBody(state: StoreState, org: string, id: string): Readonly<Record<string, unknown>> {
  const entries = refEntries(state.events[org]!, VIEW_KIND).get(id)!;
  // a writer has a usable log of the org (`changeOrgEvent` checked it)
  const person = personOf(orgEntry(state.orgs, org).log!.state);
  const owner = person(entries[0]!);
  return entries.filter((entry) => person(entry) === owner).at(-1)!.body as Record<string, unknown>;
}

/**
 * Changes the own view `id` (`writeOwnView`): `change` turns its newest version into the one written; keys of the stored
 * body this client does not know are kept.
 */
export function changeView(
  context: TasksContext,
  org: string,
  id: string,
  change: (view: ViewBody) => ViewBody,
): Promise<void> {
  return writeOwnView(context, org, id, (view, raw) => ({
    ...Object.fromEntries(Object.entries(raw).filter(([key]) => !BODY_KEYS.has(key))),
    ...namedBody(change(view)),
  }));
}

/**
 * Renames the own view `id` or shares it / makes it private (`writeOwnView`): the stored newest body with only the name
 * or the sharing changed – every other key as it is stored, also one this client does not know.
 */
export function patchView(
  context: TasksContext,
  org: string,
  id: string,
  patch: { readonly name?: string; readonly shared?: boolean },
): Promise<void> {
  return writeOwnView(context, org, id, (_view, raw) => {
    const name = patch.name === undefined ? undefined : viewName(patch.name);
    if (name === null) throw new SendError('request_invalid');
    return {
      ...raw,
      ...(name !== undefined && { name }),
      ...(patch.shared !== undefined && { shared: patch.shared }),
    };
  });
}

/** The body as written: the fields of `ViewBody`, the contract's filters and an order always (the default one). */
function viewBody(view: ViewBody) {
  // the grouping only when one of the contract is chosen, its collapsed groups (contract keys, each once, at most
  // COLLAPSED_MAX) only when there are some
  const grouped = isGroupBy(view.groupBy);
  const collapsed = grouped ? collapsedKeys(view.collapsed) : [];
  const titles = columnTitles(view.titles);
  return {
    name: view.name,
    shared: view.shared,
    mode: view.mode,
    filters: filtersBody(view.filters),
    columns: view.columns,
    // only a column of the contract (`view_column`) is an order; any other (a list order by consumption) is the default
    sort: view.sort !== null && isColumn(view.sort.column) ? view.sort : DEFAULT_SORT,
    widths: view.widths,
    ...(Object.keys(titles).length > 0 && { titles }),
    ...(grouped && { group_by: view.groupBy }),
    ...(collapsed.length > 0 && { collapsed }),
  };
}

/** Deletes the own view (its newest body as stored with `deleted: true`). */
export function deleteView(context: TasksContext, org: string, view: SavedView): Promise<void> {
  return writeOwnView(context, org, view.id, (_view, raw) => ({ ...raw, deleted: true }));
}
