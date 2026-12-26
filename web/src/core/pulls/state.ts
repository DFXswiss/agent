// The actions and selectors of the slice `pulls` (`core/store/slices/pulls.ts`, KOR-48): keys of links, lists and
// statuses, the list load states and pages, a new or removed link in every loaded list, and the statuses of pull
// requests (a status that is not `ready` keeps the last checked state), and the hub's auto-fix per pull request
// (ADR-1088). Kept apart from the slice registration so
// that they load with the pull-request code, not with the first screen (06-web.md section 12.2).
import '../i18n/lazy/pulls';
import {
  type AutoFix,
  type AutoMerge,
  type LinkList,
  type PullCounts,
  type PullLink,
  type PullsState,
  type PullStatus,
  type StalePerson,
  supersede,
} from '../store/slices/pulls';
import type { Store } from '../store/store';
import { type PullRef, pullKey } from './address';
import type { PullState } from './checks';

/** The newest checked state of a status (its own, or the one it kept), else null. */
export function lastState(status: PullStatus | null): PullState | null {
  if (status === null) return null;
  return status.status === 'ready' ? status.state : (status.last ?? null);
}

export type {
  LinkList,
  LinkListStatus,
  PullCounts,
  PullLink,
  PullsState,
  PullStatus,
  StalePerson,
} from '../store/slices/pulls';

export const linkId = (wg: string, epoch: number, tag: string): string => `${wg} ${epoch} ${tag}`;
export const listKey = (wg: string, task: string | null): string => `${wg} ${task ?? ''}`;
/** The workgroup's list of the links whose merge obligation is open (ADR-1153, `state=obligation`). */
export const obligationsKey = (wg: string): string => `${wg} obligation`;
/** The workgroup's open list (or with `obligations` its list of open obligations) of one responsible person, as the
 *  hub filters it (the query `person`, contracts/changes/PULLS-ONE-PAGE.md): a list of its own, never a part of the
 *  whole list's IDs or figures. */
export const personListKey = (wg: string, person: string, obligations = false): string =>
  `${wg} ${obligations ? 'obligation' : 'open'} person ${person}`;
/** The workgroup's open list (or its list of open obligations) as the hub filters it by the page's filters at the top:
 *  the responsible person (null: every person) and the age (null: every age, the query `age` of the feature
 *  `pulls_age_filter`, ADR-1516 section 11). Without an age it is `personListKey`; with one a list of its own as well. */
export const filteredListKey = (
  wg: string,
  person: string | null,
  age: string | null,
  obligations = false,
): string | null => {
  if (age === null) return person === null ? null : personListKey(wg, person, obligations);
  return `${wg} ${obligations ? 'obligation' : 'open'} age ${age} person ${person ?? ''}`;
};
/** Whether `key` is a list of `wg` the page's filters at the top keep (`filteredListKey`, the open or the obligations
 *  list). */
export const isPersonListOf = (key: string, wg: string, obligations = false): boolean =>
  key.startsWith(`${wg} ${obligations ? 'obligation' : 'open'} person `) ||
  key.startsWith(`${wg} ${obligations ? 'obligation' : 'open'} age `);
/** The person and the age of a list `filteredListKey` made, null for any other key. */
export function filtersOf(
  key: string,
  wg: string,
  obligations = false,
): { readonly person: string | null; readonly age: string | null } | null {
  const kind = `${wg} ${obligations ? 'obligation' : 'open'} `;
  if (key.startsWith(`${kind}person `)) return { person: key.slice(`${kind}person `.length), age: null };
  const found = key.startsWith(`${kind}age `) ? /^(\S+) person (.*)$/.exec(key.slice(`${kind}age `.length)) : null;
  if (found === null) return null;
  return { age: found[1]!, person: found[2] === '' ? null : found[2]! };
}
/** `wg` and the pull request's key (`core/pulls/address.ts` `pullKey`). */
export const statusKey = (wg: string, key: string): string => `${wg} ${key}`;

export const idOf = (link: PullLink): string => linkId(link.wg, link.epoch, link.tag);

const EMPTY: LinkList = { ids: [], nextCursor: null, status: 'loading', code: null };

/** The list of `key` (an empty loading list while none was asked for). */
export function linkList(state: PullsState, key: string): LinkList {
  return state.lists[key] ?? EMPTY;
}

export function listLoading(store: Store, key: string): void {
  store.update('pulls', (state) => ({
    ...state,
    lists: { ...state.lists, [key]: { ...linkList(state, key), status: 'loading', code: null } },
  }));
}

export function listFailed(store: Store, key: string, code: string): void {
  store.update('pulls', (state) => ({
    ...state,
    lists: { ...state.lists, [key]: { ...linkList(state, key), status: 'error', code } },
  }));
}

/** The hub's figures of a workgroup's open list (its first page): `counts` and, while the hub has the feature
 *  `pulls_stale_by_person` on, `stalePeople` (PR-STALE-BY-PERSON). */
export interface ListFigures {
  readonly counts: PullCounts | null;
  readonly stalePeople: readonly StalePerson[] | null;
  /** The open pull requests per person (`open_people`, PULLS-ONE-PAGE); absent from a hub without it. */
  readonly openPeople?: readonly StalePerson[] | null;
  /** The total of the whole filtered list and of the persons, only when the read asked for them. */
  readonly total?: number | null;
  readonly openPeopleTotal?: number | null;
}

const NO_FIGURES: ListFigures = { counts: null, stalePeople: null };

/** The figures of `figures` as the fields of a list: each only when the hub sent it. */
const figureFields = ({
  counts,
  stalePeople,
  openPeople = null,
  total = null,
  openPeopleTotal = null,
}: ListFigures) => ({
  ...(counts !== null && { counts }),
  ...(stalePeople !== null && { stalePeople }),
  ...(openPeople !== null && { openPeople }),
  ...(total !== null && { total }),
  ...(openPeopleTotal !== null && { openPeopleTotal }),
});

/** The list that holds only the figures of a workgroup's whole open list, for every person (the one page "Pull
 *  Requests" reads them for its numbers per person, while no person is chosen; PULLS-ONE-PAGE). */
export const figuresKey = (wg: string, age: string | null = null): string =>
  age === null ? `${wg} figures` : `${wg} figures ${age}`;

/** The age of a list of figures (`figuresKey`) of `wg`: null for the figures of every age, undefined for another key. */
export function figuresAgeOf(key: string, wg: string): string | null | undefined {
  if (key === figuresKey(wg)) return null;
  return key.startsWith(`${figuresKey(wg)} `) ? key.slice(figuresKey(wg).length + 1) : undefined;
}

/** A page of a list: the links enter `links`; the first page replaces the IDs and the hub's figures (`counts` and
 *  `stalePeople`, each absent from an older hub), a further one appends and keeps them. A link whose kept state changed
 *  supersedes the device answer of its pull request (`supersede`). */
export function listPage(
  store: Store,
  key: string,
  items: readonly PullLink[],
  nextCursor: string | null,
  first: boolean,
  figures: ListFigures = NO_FIGURES,
): void {
  store.update('pulls', (state) => {
    const links = { ...state.links };
    let status = state.status;
    for (const item of items) {
      status = supersede(status, links[idOf(item)], item);
      links[idOf(item)] = item;
    }
    const known = linkList(state, key);
    const before = first ? [] : known.ids;
    const ids = [...new Set([...before, ...items.map(idOf)])];
    const kept = first
      ? figures
      : {
          counts: known.counts ?? null,
          stalePeople: known.stalePeople ?? null,
          openPeople: known.openPeople ?? null,
          total: known.total ?? null,
          openPeopleTotal: known.openPeopleTotal ?? null,
        };
    return {
      ...state,
      links,
      status,
      lists: {
        ...state.lists,
        [key]: { ids, nextCursor, status: 'ready', code: null, ...figureFields(kept) },
      },
    };
  });
}

/** The responsible person a member set for a link (null: the one of its task again) replaces the one it had, with the
 *  hub's responsible person of the link now (`person`, PR-STALE-BY-PERSON; null from a hub without it, which drops the
 *  one the row had); a link no longer loaded stays out. */
export function setLinkAssignee(store: Store, link: PullLink, assignee: string | null, person: string | null): void {
  const id = idOf(link);
  store.update('pulls', (state) => {
    const known = state.links[id];
    if (known === undefined) return state;
    const { assigneeId: _old, personId: _person, ...rest } = known;
    const changed: PullLink = {
      ...rest,
      ...(assignee !== null && { assigneeId: assignee }),
      ...(person !== null && { personId: person }),
    };
    return { ...state, links: { ...state.links, [id]: changed } };
  });
}

/** The hub's figures of a loaded list read anew (`core/pulls/links.ts` `refreshCounts`); a list not loaded stays out. */
export function setListCounts(store: Store, key: string, figures: ListFigures): void {
  store.update('pulls', (state) => {
    const list = state.lists[key];
    if (list === undefined) return state;
    const { counts: _counts, stalePeople: _people, openPeople: _open, ...rest } = list;
    return { ...state, lists: { ...state.lists, [key]: { ...rest, ...figureFields(figures) } } };
  });
}

/** A new link enters every loaded list it belongs to (the workgroup's, its task's and, when the hub named its person,
 *  that person's open list) at the top. */
export function addLink(store: Store, link: PullLink): void {
  const id = idOf(link);
  store.update('pulls', (state) => {
    const lists = { ...state.lists };
    const own = link.personId === undefined ? [] : [personListKey(link.wg, link.personId)];
    for (const key of [listKey(link.wg, null), listKey(link.wg, link.taskId), ...own]) {
      const list = state.lists[key];
      if (list !== undefined) lists[key] = { ...list, ids: [id, ...list.ids.filter((other) => other !== id)] };
    }
    return { ...state, links: { ...state.links, [id]: link }, lists };
  });
}

/** The hub's new auto-merge of a link (ADR-695) replaces the one it had; a link no longer loaded stays out. */
export function setLinkAutoMerge(store: Store, link: PullLink, autoMerge: AutoMerge): void {
  const id = idOf(link);
  store.update('pulls', (state) => {
    const known = state.links[id];
    if (known === undefined) return state;
    return { ...state, links: { ...state.links, [id]: { ...known, autoMerge } } };
  });
}

/** The key of a pull request's auto-fix: the organization and `pullKey` (`owner/name#n`, the repository in lower case,
 *  as the hub answers `pull`). */
export const autoFixKey = (org: string, ref: PullRef): string => `${org} ${pullKey(ref)}`;

/** The hub's answers of a read by repository and number or of the setting (ADR-1088 section 13) replace what the
 *  browser held for those pull requests of `org`: the value, null (the hub holds none), or undefined - no answer (a
 *  failed read): the entry is removed, so nothing older is shown. */
export function setAutoFixes(
  store: Store,
  org: string,
  entries: readonly (readonly [PullRef, AutoFix | null | undefined])[],
): void {
  if (entries.length === 0) return;
  store.update('pulls', (state) => {
    const autoFix = { ...state.autoFix };
    for (const [ref, value] of entries) {
      const key = autoFixKey(org, ref);
      if (value === undefined) delete autoFix[key];
      else autoFix[key] = value;
    }
    return { ...state, autoFix };
  });
}

/** The auto-fix of a pull request of `org` as the hub last answered it: the value, null when the hub holds none,
 *  undefined while it was not read. */
export function autoFixOf(state: PullsState, org: string, ref: PullRef): AutoFix | null | undefined {
  return state.autoFix[autoFixKey(org, ref)];
}

/** A removed link leaves every list. */
export function removeLink(store: Store, link: PullLink): void {
  const id = idOf(link);
  store.update('pulls', (state) => {
    const links = { ...state.links };
    delete links[id];
    const lists = Object.fromEntries(
      Object.entries(state.lists).map(([key, list]) => [
        key,
        { ...list, ids: list.ids.filter((other) => other !== id) },
      ]),
    );
    return { ...state, links, lists };
  });
}

/** Sets the status of several pull requests of a workgroup (`keys`: `pullKey`s). */
export function setStatuses(store: Store, wg: string, entries: readonly (readonly [string, PullStatus])[]): void {
  if (entries.length === 0) return;
  store.update('pulls', (state) => {
    const status = { ...state.status };
    for (const [key, value] of entries) {
      const id = statusKey(wg, key);
      const last = lastState(status[id] ?? null);
      status[id] = value.status === 'ready' || last === null ? value : { ...value, last };
    }
    return { ...state, status };
  });
}

const NONE: PullStatus | null = null;

/** Whether a pull request counts as unread: never asked for, or its answer gave way to a newer kept state
 *  (`superseded`, PR-LIST-OPEN). */
export const unread = (status: PullStatus | null): boolean =>
  status === null || (status.status === 'ready' && status.superseded === true);

/** The status of a pull request of a workgroup, null while it was never asked for. */
export function pullStatus(state: PullsState, wg: string, key: string): PullStatus | null {
  return state.status[statusKey(wg, key)] ?? NONE;
}
