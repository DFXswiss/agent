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
//   column is the search (`search`): `title` is never written - an earlier view's `title` is only read, as the search
//   when the view has none and ignored beside one (the screen maps it); the table's ranges of the number, creation and
//   last activity are `number` (`min`/`max`), `created` and `activity` (`from`/`to`, days), "Only not unique" is `not_unique: true`. The table's filter of the workgroup column
//   is kept as the view's `workgroups` (the screen maps it).
import { isUuid7 } from '../encoding/ids';
import type { OrgState } from '../log/state';
import { isRecord } from '../registry';
import type { EventEntry } from '../store/slices/events';
import { orgEntry } from '../store/slices/orgs';
import type { StoreState } from '../store/store';
import { byCodePoints, codePoints, folded, isDate, stripped } from './fields';
import { COARSE, OVERVIEWS } from './filters';
import { collapsedKeys, isGroupBy } from './grouping';
import { changeOrgEvent, loadKindToStart, readRefToStart, readToStart, refEntries, writeOrgEvent } from './org-events';
import type { TasksContext } from './pull';
import { SendError } from './send';
import {
  checkRange,
  type ColumnFilter,
  fieldColumn,
  fieldOf,
  type HubRangeMode,
  hubRangeMode,
  isColumn,
  type TableSort,
} from './table';
import { GITHUB_ORG_RE, GITHUB_REPO_RE } from './tickets';
import { viewBodyProblem } from './viewcheck';
import { workManagementOn } from '../work/features';
import { ownZone } from '../work/zone';

/** Which ranges the hub evaluates for the person of `state` (`hubRangeMode`): the switch and the browser's own zone. */
export const rangeMode = (state: StoreState): HubRangeMode => hubRangeMode(workManagementOn(state), ownZone());

export const VIEW_KIND = 'view.profile';
export const VIEW_NAME_MAX = 100;
export const SEARCH_MAX = 200;
/** The order of a view without one of its own: the latest activity first (the hub's default order). */
export const DEFAULT_SORT: TableSort = { column: 'activity', direction: 'desc' };
export const VIEW_MODES = ['list', 'table', 'board'] as const;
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
  /** An earlier view's `title` filter, only read (the search when there is none); never written ("" = none). */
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

const isText = (value: unknown): value is string => typeof value === 'string';
const texts = (value: unknown): string[] => (Array.isArray(value) ? value.filter(isText) : []);
/** The IDs of a list (every ID of the contract is a UUIDv7, `common.json#/$defs/uuid`; others are left out). */
const idList = (value: unknown): string[] => (Array.isArray(value) ? value.filter(isUuid7) : []);

/** The column filter of `fields[id]` of a body (null when it holds nothing the table knows). */
function fieldFilter(id: string, value: unknown): ColumnFilter | null {
  if (!isRecord(value) || !isUuid7(id)) return null;
  const column = fieldColumn(id);
  if (isText(value.text)) return { column, kind: 'text', text: value.text };
  if (Array.isArray(value.options)) return { column, kind: 'options', values: idList(value.options) };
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

/**
 * The keys of a range body: of numbers, and of days (template literals: a quoted word `from` before a quote reads as
 * an import to the dependency check of the core, `tests/core/crypto/imports.test.ts`).
 */
const RANGE_NUMBER_KEYS = ['min', 'max'] as const;
const RANGE_DAY_KEYS = [`from`, `to`] as const;

/**
 * The body of a range filter – of `number`, `created` or `activity`, or of a custom field – by the one check of both
 * clients (`checkRange`): `min`/`max` for numbers, `from`/`to` for days; null when it narrows nothing. A range with a
 * problem never gets here: `namedBody` refuses it (`range_invalid`).
 */
function rangeBody(filter: ColumnFilter): Record<string, unknown> | null {
  if (filter.kind !== 'range') return null;
  const { bounds } = checkRange(filter);
  if (bounds === null) return null;
  const [low, high, numbers] = bounds;
  const [lower, upper] = numbers ? RANGE_NUMBER_KEYS : RANGE_DAY_KEYS;
  const value = (side: string) => (numbers ? Number(side) : side);
  return { ...(low !== '' && { [lower]: value(low) }), ...(high !== '' && { [upper]: value(high) }) };
}

/** The filters of a body (unknown or malformed parts take their default). */
export function parseFilters(value: unknown): ViewFilters {
  if (!isRecord(value)) return NO_VIEW_FILTERS;
  const fields = isRecord(value.fields)
    ? Object.entries(value.fields).flatMap(([id, filter]) => fieldFilter(id, filter) ?? [])
    : [];
  const ranges = [...RANGE_COLUMNS].flatMap((column) => rangeFilter(column, value[column]) ?? []);
  // a person or a topic is an ID or `none`; anything else narrows nothing here
  const idOrNone = (item: unknown) => item === 'none' || isUuid7(item);
  return {
    ...NO_VIEW_FILTERS,
    ...Object.fromEntries(
      TEXTS.flatMap((name) =>
        isText(value[name]) && ((name !== 'assignee' && name !== 'topic') || idOrNone(value[name]))
          ? [[name, value[name]]]
          : [],
      ),
    ),
    // an overview outside the contract's closed list narrows nothing here (the hub would refuse it)
    overview: isText(value.overview) && VIEW_OVERVIEWS.includes(value.overview) ? value.overview : '',
    ...Object.fromEntries(LISTS.map((name) => [name, idList(value[name])])),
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
      return stripped(filter.text) === '' || /[\r\n]/.test(filter.text) ? null : { text: stripped(filter.text) };
    case 'options':
      return filter.values.length === 0 ? null : { options: filter.values };
    case 'bool':
      return { bool: filter.value };
    default:
      // integers (safe ones, `ticket_integer`) or days, checked once (`checkRange`)
      return rangeBody(filter);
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
  const search = stripped(filters.search);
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
  const title = stripped(input);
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
    mode: body.mode === 'table' || body.mode === 'board' ? body.mode : 'list',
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
  Map<
    string,
    { readonly log: OrgState | null; readonly pages: StoreState['pages']; readonly views: readonly SavedView[] }
  >
>();

/** The person an event's author writes for (an agent writes for its person; the author itself without a log). */
const personOf =
  (log: OrgState | null) =>
  (entry: EventEntry): string => {
    const author = entry.header!.author as string;
    return log === null ? author : log.acting(author);
  };

/**
 * The owner of the view `id`: the person of the author of its first verified or locked event (`refEntries`). Asked only
 * for a view with a verified event, which is one of those.
 */
const ownerOf = (scope: NonNullable<StoreState['events'][string]>, log: OrgState | null, id: string): string =>
  personOf(log)(refEntries(scope, VIEW_KIND, true).get(id)![0]!);

/**
 * The views `user` sees in `org` (own ones and shared ones), by name; the same array while unchanged. The owner of a
 * view is the person of the author of its first event – verified or locked, as the agent tool counts it (an agent of a
 * person writes for that person); the newest readable event of the owner's person wins. A view is listed only while
 * its first event is known – the views of the org or the view itself were read to the start (`readToStart`): a foreign
 * event that reached the store alone (live, or before the pull) never passes for the first one.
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
    if (known !== undefined && known.log === log && known.pages === state.pages) return known.views;
    const person = personOf(log);
    const all = readToStart(state, org, VIEW_KIND);
    const found = [...byRef]
      .flatMap(([id, entries]): SavedView[] => {
        if (!all && !readToStart(state, org, VIEW_KIND, id)) return [];
        const owner = ownerOf(scope, log, id);
        const own = entries.filter((entry) => person(entry) === owner);
        const body = own.length === 0 ? null : parseView(own.at(-1)!.body);
        return body !== null && (owner === user || body.shared) ? [{ ...body, id, author: owner }] : [];
      })
      // by name in the one rule of case, then by ID, both by code points: the agent tool's `task view list`
      .sort((a, b) => byCodePoints(folded(a.name), folded(b.name)) || byCodePoints(a.id, b.id));
    // the same array while the list is unchanged (a change of another paged list recomputes, never re-renders)
    const views = known !== undefined && JSON.stringify(known.views) === JSON.stringify(found) ? known.views : found;
    byUser.set(user, { log, pages: state.pages, views });
    return views;
  };

/**
 * Reads the views of `org`, newest first to the start (`loadKindToStart`): the owner of a view is the author of its
 * first event, never decided on a bounded pull (a foreign event would else pass for the first).
 */
export function loadViews(context: TasksContext, org: string): Promise<number> {
  return loadKindToStart(context, org, VIEW_KIND);
}

/**
 * Reads every version of the view `id` by its ref (`readRefToStart`): a view the address names is applied on its own
 * history – its author and newest version – also while the views of the org are not read to the start.
 */
export function loadView(context: TasksContext, org: string, id: string): Promise<void> {
  return readRefToStart(context, org, VIEW_KIND, id);
}

/** The trimmed view name, or null when it is empty, longer than 100 characters or not one line. */
export function viewName(input: string): string | null {
  const name = stripped(input);
  return name.length >= 1 && codePoints(name) <= VIEW_NAME_MAX && !/[\r\n]/.test(name) ? name : null;
}

/**
 * The body as written when it fits `body_view_profile` whole (`viewBodyProblem`, the agent tool's `body_problem`: the
 * bounds of the ID lists, field filters, columns, display names and widths, and the forms of every key), else
 * `request_invalid`: a body the contract and the agent tool refuse is never sealed.
 */
function checkedBody(body: ReturnType<typeof viewBody>): ReturnType<typeof viewBody> {
  if (viewBodyProblem(body) !== null) throw new SendError('request_invalid');
  return body;
}

/**
 * The body of `view` as written, or `request_invalid` for a name that is not one or a bound the contract refuses;
 * `range_invalid` for a range with a problem (`checkRange`: a bound not of its form, or a reversed range), as the agent
 * tool refuses it – never saved emptied or widened. A day of a range the hub evaluates in `mode` is one of the hub's
 * years, as the table marks it (`checkRange`, `rangeMode`, WM-25a).
 */
function namedBody(view: ViewBody, mode: HubRangeMode) {
  const name = viewName(view.name);
  if (name === null) throw new SendError('request_invalid');
  const ranges = [...view.filters.ranges, ...view.filters.fields].flatMap((filter) =>
    filter.kind === 'range' ? [filter] : [],
  );
  if (ranges.some((filter) => checkRange(filter, mode).problem !== null)) throw new SendError('range_invalid');
  if (textFilterProblem(view.filters)) throw new SendError('request_invalid');
  return checkedBody(viewBody({ ...view, name }));
}

/**
 * Whether a set text filter does not fit the contract (`filtersBody` would drop it): a field's text over more than one
 * line, a search over `SEARCH_MAX` code points or more than one line, a GitHub organization or repository not of its
 * form. Such a filter is refused (`request_invalid`), never saved emptied. `title` is never written, so never checked.
 */
function textFilterProblem(filters: ViewFilters): boolean {
  const badText = (value: string) => {
    const text = stripped(value);
    return text !== '' && (codePoints(text) > SEARCH_MAX || /[\r\n]/.test(text));
  };
  return (
    filters.fields.some(
      (filter) => filter.kind === 'text' && stripped(filter.text) !== '' && /[\r\n]/.test(filter.text),
    ) ||
    badText(filters.search) ||
    (filters.github_org !== '' && !GITHUB_ORG_RE.test(filters.github_org)) ||
    (filters.github_repo !== '' && !GITHUB_REPO_RE.test(filters.github_repo))
  );
}

/**
 * Saves the dashboard as a new view (a new ID); returns it. The views of the org are read to the start first
 * (`loadViews`); a name of another own listed view is refused (`nameFree`).
 */
export async function saveView(context: TasksContext, org: string, view: ViewBody): Promise<string> {
  const named = namedBody(view, rangeMode(context.store.getState()));
  await loadViews(context, org);
  nameFree(context.store.getState(), org, named.name, null);
  return writeOrgEvent(context, org, VIEW_KIND, named);
}

/**
 * Writes a newer version of the own view `id`: every event of the view is read from the hub to the start first
 * (`changeOrgEvent` with `all`: the owner is the person of the author of its first event, never decided on the bounded
 * pull; refused while unknown or locked), then `build` turns the newest version – parsed and as stored – into the body
 * written. A view the user does not see, or one of someone else, is `not_found` / `forbidden`; a newest version that
 * does not fit the contract whole (`viewBodyProblem`: a key of a newer client, say) is `view_locked`, as in the agent
 * tool – nothing of it is dropped or sealed again unchecked.
 */
async function writeOwnView(
  context: TasksContext,
  org: string,
  id: string,
  build: (view: SavedView, raw: Readonly<Record<string, unknown>>, state: StoreState) => Record<string, unknown>,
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
      const raw = newestOwnBody(state, org, id);
      if (viewBodyProblem(raw) !== null) throw new SendError('view_locked');
      return build(view, raw, state);
    },
    'all',
  );
}

/** The newest body of `id` written by its owner's person (`selectViews`), as stored. */
function newestOwnBody(state: StoreState, org: string, id: string): Readonly<Record<string, unknown>> {
  const scope = state.events[org]!;
  // a writer has a usable log of the org (`changeOrgEvent` checked it)
  const log = orgEntry(state.orgs, org).log!.state;
  const person = personOf(log);
  const owner = ownerOf(scope, log, id);
  const own = refEntries(scope, VIEW_KIND)
    .get(id)!
    .filter((entry) => person(entry) === owner);
  return own.at(-1)!.body as Record<string, unknown>;
}

/**
 * Changes the own view `id` (`writeOwnView`): `change` turns its newest version into the one written; the views of the
 * org are read to the start first (`loadViews`) for the name check (`nameFree`), which runs only when the name changes
 * other than in case (`renamed`) – a change of columns, filters or widths is never refused for names not read.
 */
export async function changeView(
  context: TasksContext,
  org: string,
  id: string,
  change: (view: ViewBody) => ViewBody,
): Promise<void> {
  await loadViews(context, org);
  return writeOwnView(context, org, id, (view, _raw, state) => {
    const body = namedBody(change(view), rangeMode(state));
    if (renamed(view.name, body.name)) nameFree(state, org, body.name, id);
    return body;
  });
}

/** Whether `next` is another name than `current` in the one rule of case (`folded`, ADR-455 section 2). */
function renamed(current: string, next: string): boolean {
  return folded(current) !== folded(next);
}

/**
 * Refuses `name` when another own listed view of the user (`selectViews`, written by the user's person; `except` is the
 * view being changed) has it already in the one rule of case (`folded`, ADR-455 section 2): `view_name_taken`, as the
 * agent tool refuses it – a person's views never share a name. While the views of the org are not read to the start
 * (`loadViews` stopped early: an eviction, or a concurrent read took the list over) the name is never checked on part of
 * them: `names_unchecked`.
 */
function nameFree(state: StoreState, org: string, name: string, except: string | null): void {
  if (!readToStart(state, org, VIEW_KIND)) throw new SendError('names_unchecked');
  const user = state.me.userId;
  const wanted = folded(name);
  const taken = selectViews(
    org,
    user,
  )(state).some((view) => view.author === user && view.id !== except && folded(view.name) === wanted);
  if (taken) throw new SendError('view_name_taken');
}

/**
 * Renames the own view `id` or shares it / makes it private (`writeOwnView`): the stored newest body (which fits the
 * contract whole) with only the name or the sharing changed; a new name reads the views of the org to the start first
 * (`loadViews`) for the name check (`nameFree`).
 */
export async function patchView(
  context: TasksContext,
  org: string,
  id: string,
  patch: { readonly name?: string; readonly shared?: boolean },
): Promise<void> {
  if (patch.name !== undefined) await loadViews(context, org);
  return writeOwnView(context, org, id, (view, raw, state) => {
    const name = patch.name === undefined ? undefined : viewName(patch.name);
    if (name === null) throw new SendError('request_invalid');
    if (name !== undefined && renamed(view.name, name)) nameFree(state, org, name, id);
    return {
      ...searchForTitle(raw),
      ...(name !== undefined && { name }),
      ...(patch.shared !== undefined && { shared: patch.shared }),
    };
  });
}

/**
 * The stored body (which fits the contract whole) as written again: an earlier view's `title` filter becomes its search
 * when it has none and is dropped beside one, as the agent tool writes it – no client writes `title` (ADR-455 section 6).
 */
function searchForTitle(raw: Readonly<Record<string, unknown>>): Record<string, unknown> {
  const filters = raw.filters as Readonly<Record<string, unknown>>;
  if (!('title' in filters)) return { ...raw };
  const { title, ...rest } = filters;
  return { ...raw, filters: 'search' in rest ? rest : { ...rest, search: title } };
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

/** Deletes the own view (its newest body as stored, `searchForTitle`, with `deleted: true`). */
export function deleteView(context: TasksContext, org: string, view: SavedView): Promise<void> {
  return writeOwnView(context, org, view.id, (_view, raw) => ({ ...searchForTitle(raw), deleted: true }));
}
