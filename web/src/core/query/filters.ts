// Saved filters of the query language in the web client (ADR-906 section 6; work package WM-11): the org-scope kind
// `filter.profile`, header `ref` = the filter ID, sealed under the org key, body `body_filter_profile` of
// contracts/events/objects.json: `{name, shared, query, deleted?}`. The twin of the agent tool's `task filter
// save|list|rename|share|delete` (`agent_platform.tasksearch`), and read by the same rules:
//
// - Owned by its author: the person of the author of the `ref`'s first event (an agent writes for its person); the
//   newest verified event of the owner's person that fits the contract wins; an event of another member is ignored.
//   `deleted: true` removes the filter from the lists; every version stays stored (KONZEPT E-66).
// - Listed for its owner only, or `shared` for every member; a list is in the order of the names (`folded`), then IDs.
// - The text is stored, not the tree: names are resolved when the filter is run.
// - A name is 1-100 characters on one line; the names of a person's own filters are kept apart by the rule names are
//   compared by in a query (`folded`: NFC, trimmed, lower case). A filter is found by its ID, or by its name: the
//   user's own filter of the name wins over a shared one of another member.
//
// This module is code of the feature `work_management`: its reads run only while the hub has it on, and it is one of
// the modules that may name the kind in a read (`tests/core/work/kinds.test.ts`).
import type { OrgState } from '../log/state';
import { isRecord } from '../registry';
import type { EventEntry } from '../store/slices/events';
import { orgEntry } from '../store/slices/orgs';
import type { StoreState } from '../store/store';
import { changeOrgEvent, loadKindToStart, readToStart, refEntries, writeOrgEvent } from '../tasks/org-events';
import type { TasksContext } from '../tasks/pull';
import { SendError } from '../tasks/send';
import { MAX_TEXT } from './parse';
import { compareValues, folded, type Names, pythonStrip } from './plan';
import { isProblem, parsedQuery, planned } from './search';

export const FILTER_KIND = 'filter.profile';
export const FILTER_NAME_MAX = 100;
/** 1-100 characters on one line, counted in code points as the contract's pattern counts them. */
const NAME_RE = /^[^\r\n]{1,100}$/u;
const BODY_KEYS: ReadonlySet<string> = new Set(['name', 'shared', 'query', 'deleted']);

/** A saved filter as its body holds it. */
export interface FilterBody {
  readonly name: string;
  readonly shared: boolean;
  readonly query: string;
}

/** A saved filter listed for the user. */
export interface SavedFilter extends FilterBody {
  readonly id: string;
  /** The person who owns it. */
  readonly author: string;
}

const lone = (text: string): boolean => [...text].some((char) => /^[\ud800-\udfff]$/u.test(char));

/** A body that fits `body_filter_profile` whole, with `deleted`, else null. */
export function parseFilterBody(body: unknown): (FilterBody & { readonly deleted: boolean }) | null {
  if (!isRecord(body) || Object.keys(body).some((key) => !BODY_KEYS.has(key))) return null;
  const { name, shared, query, deleted } = body;
  if (typeof name !== 'string' || !NAME_RE.test(name) || [...name].length > FILTER_NAME_MAX || lone(name)) return null;
  if (typeof shared !== 'boolean' || typeof query !== 'string') return null;
  if ([...query].length > MAX_TEXT || lone(query)) return null;
  if (deleted !== undefined && typeof deleted !== 'boolean') return null;
  return { name, shared, query, deleted: deleted === true };
}

/** The trimmed name of a filter, or null when it is empty, longer than 100 characters, not one line or not text. */
export function filterName(input: string): string | null {
  const name = pythonStrip(input);
  return NAME_RE.test(name) && [...name].length <= FILTER_NAME_MAX && !lone(name) ? name : null;
}

const NO_FILTERS: readonly SavedFilter[] = [];
const listed = new WeakMap<
  object,
  Map<string, { readonly log: OrgState | null; readonly filters: readonly SavedFilter[] }>
>();

const personOf =
  (log: OrgState | null) =>
  (entry: EventEntry): string => {
    const author = entry.header!.author as string;
    return log === null ? author : log.acting(author);
  };

/**
 * The filters `user` sees in `org` (own and shared ones, not deleted), by name; the same array while unchanged. A
 * filter is listed only while its first event is known: the filters of the org were read to the start.
 */
export const selectFilters =
  (org: string, user: string | null) =>
  (state: StoreState): readonly SavedFilter[] => {
    const scope = state.events[org];
    if (scope === undefined || user === null || !readToStart(state, org, FILTER_KIND)) return NO_FILTERS;
    const byRef = refEntries(scope, FILTER_KIND);
    const log = orgEntry(state.orgs, org).log?.state ?? null;
    const byUser = listed.get(byRef) ?? new Map();
    listed.set(byRef, byUser);
    const known = byUser.get(user);
    if (known !== undefined && known.log === log) return known.filters;
    const person = personOf(log);
    const firsts = refEntries(scope, FILTER_KIND, true);
    const found = [...byRef]
      .flatMap(([id, entries]): SavedFilter[] => {
        const owner = person(firsts.get(id)![0]!);
        const own = entries.filter((entry) => person(entry) === owner);
        const fitting = own.map((entry) => parseFilterBody(entry.body)).filter((body) => body !== null);
        const body = fitting.at(-1);
        if (body === undefined || body.deleted || (owner !== user && !body.shared)) return [];
        return [{ id, author: owner, name: body.name, shared: body.shared, query: body.query }];
      })
      .sort((a, b) => compareValues(folded(a.name), folded(b.name)) || compareValues(a.id, b.id));
    byUser.set(user, { log, filters: found });
    return found;
  };

/** Reads the filters of `org`, newest first to the start (the owner of a filter is the author of its first event). */
export function loadFilters(context: TasksContext, org: string): Promise<number> {
  return loadKindToStart(context, org, FILTER_KIND);
}

/**
 * The listed filter a text names: its ID, or its name (`folded`) - the user's own of the name wins over shared ones of
 * others; `filter_unknown` for none, `filter_ambiguous` for several shared ones of others.
 */
export function findFilter(filters: readonly SavedFilter[], user: string, ref: string): SavedFilter {
  const byId = filters.find((item) => item.id === ref);
  if (byId !== undefined) return byId;
  const wanted = folded(ref);
  const named = filters.filter((item) => folded(item.name) === wanted);
  const own = named.filter((item) => item.author === user);
  if (own.length > 0) return own[0]!;
  if (named.length === 1) return named[0]!;
  throw new SendError(named.length === 0 ? 'filter_unknown' : 'filter_ambiguous');
}

function checkedBody(filter: FilterBody): FilterBody {
  const name = filterName(filter.name);
  if (name === null) throw new SendError('filter_name_invalid');
  if ([...filter.query].length > MAX_TEXT || lone(filter.query)) throw new SendError('query_invalid');
  return { name, shared: filter.shared, query: filter.query };
}

/** Refuses a name another own listed filter of the user has (`filter_name_taken`); unchecked names: `names_unchecked`. */
function nameFree(state: StoreState, org: string, name: string, except: string | null): void {
  if (!readToStart(state, org, FILTER_KIND)) throw new SendError('names_unchecked');
  const user = state.me.userId;
  const wanted = folded(name);
  const taken = selectFilters(
    org,
    user,
  )(state).some((item) => item.author === user && item.id !== except && folded(item.name) === wanted);
  if (taken) throw new SendError('filter_name_taken');
}

/**
 * Refuses a text the organization's names do not resolve now - one the parser, the resolver or the splitter refuses,
 * or whose hub part outgrows its bound: `query_invalid`, as the agent tool's `task filter save` refuses it.
 */
function checkQuery(query: string, names: Names | null): void {
  const tree = parsedQuery(query);
  if (names === null || isProblem(tree) || isProblem(planned(tree, names))) throw new SendError('query_invalid');
}

/** Saves a query as a new filter of the user; returns its ID. The query must resolve with `names` (`checkQuery`). */
export async function saveFilter(
  context: TasksContext,
  org: string,
  filter: FilterBody,
  names: Names,
): Promise<string> {
  const body = checkedBody(filter);
  checkQuery(body.query, names);
  await loadFilters(context, org);
  nameFree(context.store.getState(), org, body.name, null);
  return writeOrgEvent(context, org, FILTER_KIND, body);
}

/**
 * Writes a newer version of the own filter `id`, built on its newest version as the hub holds it (`changeOrgEvent`
 * with `all`): a filter the user does not see is `not_found`, one of someone else `forbidden`.
 */
async function writeOwn(
  context: TasksContext,
  org: string,
  id: string,
  build: (filter: SavedFilter, state: StoreState) => Record<string, unknown>,
): Promise<void> {
  await changeOrgEvent(
    context,
    org,
    FILTER_KIND,
    id,
    (state) => {
      const user = state.me.userId;
      const filter = selectFilters(org, user)(state).find((item) => item.id === id);
      if (filter === undefined) throw new SendError('not_found');
      if (filter.author !== user) throw new SendError('forbidden');
      return build(filter, state);
    },
    'all',
  );
}

/**
 * Renames the own filter, shares it or makes it private, or changes its query; a new query must resolve with `names`
 * (`checkQuery`), while a rename or a share keeps the stored query as it is, as the agent tool does.
 */
export async function changeFilter(
  context: TasksContext,
  org: string,
  id: string,
  patch: { readonly name?: string; readonly shared?: boolean; readonly query?: string },
  names: Names | null = null,
): Promise<void> {
  if (patch.query !== undefined) checkQuery(patch.query, names);
  if (patch.name !== undefined) await loadFilters(context, org);
  return writeOwn(context, org, id, (filter, state) => {
    const body = checkedBody({ ...filter, ...patch });
    if (folded(body.name) !== folded(filter.name)) nameFree(state, org, body.name, id);
    return { ...body };
  });
}

/** Deletes the own filter: its body with `deleted: true` (every version stays stored). */
export function deleteFilter(context: TasksContext, org: string, id: string): Promise<void> {
  return writeOwn(context, org, id, (filter) => ({
    name: filter.name,
    shared: filter.shared,
    query: filter.query,
    deleted: true,
  }));
}
