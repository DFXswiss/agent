// Saved views of the task dashboard (ADR-455 section 6): the org-scope kind `view.profile`, header `ref` = the view ID,
// sealed under the org key, kept on the hub (E-50: the same views in every browser). Body `{name, shared, mode, filters,
// columns, sort, widths?, deleted?}`.
//
// - Owned by its author: the newest verified event of a `ref` written by the author of the `ref`'s first event wins;
//   an event of another member on that `ref` is ignored. `deleted: true` removes the view from the lists.
// - Private or shared: a private view is listed only for its author, a shared one for every member, who may apply it or
//   save it as their own. Private means "not listed for others": the body is sealed under the org key.
import { isRecord } from '../registry';
import { memoize } from '../store/selectors';
import type { EventEntry } from '../store/slices/events';
import type { StoreState } from '../store/store';
import { refEntries, writeOrgEvent } from './org-events';
import { pullOnce, type TasksContext } from './pull';
import { SendError } from './send';
import { type ColumnFilter, isColumn, type TableSort } from './table';
import { TOPIC_PAGES } from './tickets';

export const VIEW_KIND = 'view.profile';
export const VIEW_NAME_MAX = 60;
export const VIEW_MODES = ['list', 'table'] as const;
export type ViewMode = (typeof VIEW_MODES)[number];

/** The dashboard's filters as a view keeps them ("" = any). */
export interface ViewFilters {
  readonly org: string;
  readonly wg: string;
  readonly state: string;
  readonly overview: string;
  readonly status: string;
  readonly urgency: string;
  readonly assignee: string;
  readonly topic: string;
  readonly github_org: string;
  readonly github_repo: string;
  readonly labels: readonly string[];
  /** Filters of the other columns (labels, custom fields, texts). */
  readonly columns: readonly ColumnFilter[];
  readonly mine: boolean;
  readonly search: string;
  readonly order: string;
}

export const NO_VIEW_FILTERS: ViewFilters = {
  org: '',
  wg: '',
  state: '',
  overview: '',
  status: '',
  urgency: '',
  assignee: '',
  topic: '',
  github_org: '',
  github_repo: '',
  labels: [],
  columns: [],
  mine: false,
  search: '',
  order: 'activity',
};

export interface ViewBody {
  readonly name: string;
  readonly shared: boolean;
  readonly mode: ViewMode;
  readonly filters: ViewFilters;
  readonly columns: readonly string[];
  readonly sort: TableSort | null;
  readonly widths: Readonly<Record<string, number>>;
}

export interface SavedView extends ViewBody {
  readonly id: string;
  readonly author: string;
}

const TEXT_FILTERS = [
  'org',
  'wg',
  'state',
  'overview',
  'status',
  'urgency',
  'assignee',
  'topic',
  'github_org',
  'github_repo',
  'search',
  'order',
] as const;

const isText = (value: unknown): value is string => typeof value === 'string';

function parseColumnFilter(value: unknown): ColumnFilter | null {
  if (!isRecord(value) || !isText(value.column) || !isColumn(value.column)) return null;
  const { column } = value;
  if (value.kind === 'text' && isText(value.text)) return { column, kind: 'text', text: value.text };
  if (value.kind === 'options' && Array.isArray(value.values) && value.values.every(isText)) {
    return { column, kind: 'options', values: value.values };
  }
  if (value.kind === 'range' && isText(value.min) && isText(value.max)) {
    return { column, kind: 'range', min: value.min, max: value.max };
  }
  if (value.kind === 'bool' && (value.value === 'yes' || value.value === 'no' || value.value === 'empty')) {
    return { column, kind: 'bool', value: value.value };
  }
  return null;
}

/** The filters of a body (unknown or malformed parts take their default). */
export function parseFilters(value: unknown): ViewFilters {
  if (!isRecord(value)) return NO_VIEW_FILTERS;
  const texts = Object.fromEntries(
    TEXT_FILTERS.map((name) => [name, isText(value[name]) ? value[name] : NO_VIEW_FILTERS[name]]),
  );
  return {
    ...(texts as Pick<ViewFilters, (typeof TEXT_FILTERS)[number]>),
    labels: Array.isArray(value.labels) ? value.labels.filter(isText) : [],
    columns: Array.isArray(value.columns) ? value.columns.map(parseColumnFilter).filter((f) => f !== null) : [],
    mine: value.mine === true,
  };
}

function parseSort(value: unknown): TableSort | null {
  if (!isRecord(value) || !isText(value.column) || !isColumn(value.column)) return null;
  return value.direction === 'asc' || value.direction === 'desc'
    ? { column: value.column, direction: value.direction }
    : null;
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
    columns: Array.isArray(body.columns) ? body.columns.filter((c): c is string => isText(c) && isColumn(c)) : [],
    sort: parseSort(body.sort),
    widths: widths as Record<string, number>,
  };
}

/** Every view of the org with its owner's newest body (deleted ones are null). */
const viewsOf = memoize((byRef: ReadonlyMap<string, readonly EventEntry[]>) =>
  [...byRef].map(([id, entries]) => {
    const author = entries[0]!.header!.author as string;
    const own = entries.filter((entry) => entry.header!.author === author);
    return { id, author, body: parseView(own.at(-1)!.body) };
  }),
);

const NO_VIEWS: readonly SavedView[] = [];
const listed = new WeakMap<object, Map<string, readonly SavedView[]>>();

/** The views `user` sees in `org` (own ones and shared ones), by name; the same array while unchanged. */
export const selectViews =
  (org: string, user: string | null) =>
  (state: StoreState): readonly SavedView[] => {
    const scope = state.events[org];
    if (scope === undefined || user === null) return NO_VIEWS;
    const all = viewsOf(refEntries(scope, VIEW_KIND));
    const byUser = listed.get(all) ?? new Map<string, readonly SavedView[]>();
    listed.set(all, byUser);
    const known = byUser.get(user);
    if (known !== undefined) return known;
    const views = all
      .flatMap(({ id, author, body }): SavedView[] =>
        body !== null && (author === user || body.shared) ? [{ ...body, id, author }] : [],
      )
      .sort((a, b) => a.name.localeCompare(b.name) || Number(a.id > b.id) - Number(a.id < b.id));
    byUser.set(user, views);
    return views;
  };

/** Pulls the views of `org` once per sign-in (newest pages first). */
export function loadViews(context: TasksContext, org: string): Promise<number> {
  return pullOnce(context, org, org, { kinds: [VIEW_KIND], pages: TOPIC_PAGES });
}

/** The trimmed view name, or null when it is empty, longer than 60 characters or not one line. */
export function viewName(input: string): string | null {
  const name = input.trim();
  return name.length >= 1 && name.length <= VIEW_NAME_MAX && !/[\r\n]/.test(name) ? name : null;
}

/** Saves a view (a new one without `id`, else a newer version of the own view `id`); returns its ID. */
export function saveView(context: TasksContext, org: string, view: ViewBody, id?: string): Promise<string> {
  const name = viewName(view.name);
  if (name === null) throw new SendError('request_invalid');
  return writeOrgEvent(context, org, VIEW_KIND, viewBody({ ...view, name }), id);
}

/** The body as written (exactly the fields of `ViewBody`). */
const viewBody = (view: ViewBody): ViewBody => ({
  name: view.name,
  shared: view.shared,
  mode: view.mode,
  filters: view.filters,
  columns: view.columns,
  sort: view.sort,
  widths: view.widths,
});

/** Deletes the own view (a newer version with `deleted: true`). */
export async function deleteView(context: TasksContext, org: string, view: SavedView): Promise<void> {
  await writeOrgEvent(context, org, VIEW_KIND, { ...viewBody(view), deleted: true }, view.id);
}
