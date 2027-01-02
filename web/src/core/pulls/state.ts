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
  OpenFigure,
  PullCounts,
  PullLink,
  PullsState,
  PullStatus,
  StalePerson,
} from '../store/slices/pulls';

export const linkId = (wg: string, epoch: number, tag: string): string => `${wg} ${epoch} ${tag}`;
export const listKey = (wg: string, task: string | null): string => `${wg} ${task ?? ''}`;
/** `wg` and the pull request's key (`core/pulls/address.ts` `pullKey`). */
export const statusKey = (wg: string, key: string): string => `${wg} ${key}`;

export const idOf = (link: PullLink): string => linkId(link.wg, link.epoch, link.tag);

const EMPTY: LinkList = { ids: [], nextCursor: null, status: 'loading', code: null };

/** The list of `key` (an empty loading list while none was asked for). */
export function linkList(state: PullsState, key: string): LinkList {
  return state.lists[key] ?? EMPTY;
}

/** A read of the list begins. With `keep` the code of the read that failed before stays until this one answers. */
export function listLoading(store: Store, key: string, keep = false): void {
  store.update('pulls', (state) => {
    const list = linkList(state, key);
    const loading = { ...list, status: 'loading' as const, code: keep ? list.code : null };
    return { ...state, lists: { ...state.lists, [key]: loading } };
  });
}

/** What the last read that wrote a list left in it: its status, never "loading", and the code of a failure. */
export type ListSettled = Pick<LinkList, 'status' | 'code'>;

/** A read of the list was ended before its answer, because nobody needs it any more, and no other read of the list
 *  runs (`core/pulls/links.ts` `ended`): while the list still says that it is being read, it is as the last read that
 *  wrote left it (`settled`; null for a list no read ever wrote, which is gone again), so no list stays "loading" with
 *  no read running. That is not the state the ended read found: it may have found the "loading" of a read before it
 *  that has ended without writing since. */
export function listStopped(store: Store, key: string, settled: ListSettled | null): void {
  store.update('pulls', (state) => {
    const list = state.lists[key];
    if (list === undefined || list.status !== 'loading') return state;
    if (settled === null) {
      return { ...state, lists: Object.fromEntries(Object.entries(state.lists).filter(([name]) => name !== key)) };
    }
    return { ...state, lists: { ...state.lists, [key]: { ...list, status: settled.status, code: settled.code } } };
  });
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
  /** Whether the hub took the order of the read (`LinkList.viewed`). */
  readonly viewed?: boolean | null;
}

const NO_FIGURES: ListFigures = { counts: null, stalePeople: null };

/** The figures of `figures` as the fields of a list: each only when the hub sent it. */
const figureFields = ({
  counts,
  stalePeople,
  openPeople = null,
  total = null,
  openPeopleTotal = null,
  viewed = null,
}: ListFigures) => ({
  ...(viewed !== null && { viewed }),
  ...(counts !== null && { counts }),
  ...(stalePeople !== null && { stalePeople }),
  ...(openPeople !== null && { openPeople }),
  ...(total !== null && { total }),
  ...(openPeopleTotal !== null && { openPeopleTotal }),
});

/** The hub's stored total of a list as a page states it, or null: the hub counts a new link seconds after the list holds
 *  it (PULLS-LINK-STATES), so a total behind the loaded rows, or equal to them while the hub has more, is not shown. */
export function storedTotal({ total, ids, nextCursor }: LinkList): number | null {
  if (total === undefined) return null;
  return total > ids.length || (total === ids.length && nextCursor === null) ? total : null;
}

/** The number of the read that wrote each link of a store last (`listPage` with `read`), of the store's generation
 *  `generation`: the first page after a sign-out drops the links of before, which the store no longer holds. */
const writers = new WeakMap<Store, { generation: number; readonly links: Map<string, number> }>();

/** A page of a list: the links enter `links`; the first page replaces the IDs and the hub's figures (`counts` and
 *  `stalePeople`, each absent from an older hub), a further one appends and keeps them. A link whose kept state changed
 *  supersedes the device answer of its pull request (`supersede`). Each row stands as the hub answered it, also over a
 *  frame `pr_watch` that arrived meanwhile: the frame `pr_links` follows every commit that stores something else a list
 *  or a figure says. The one exception is a newer time of the same facts (`checked_at`, `told_at` and `text` of the
 *  watch, `since` of `untold`, and the times, the points left and GitHub's message of its `read`), for which the hub
 *  sends none (contracts/changes/PULLS-LINKS-FRAME.md): the row keeps the time it was read with until its next read.
 *
 *  Lists share their rows, and each list keeps only its own newest read (`core/pulls/links.ts` `beginRead`). `read` is
 *  the number of the read the page is from, counted over all lists of the store in the order the reads began: a row
 *  that a read which began later wrote is left as it is, so a slow read of one list never puts an older answer of the
 *  hub over the row a later read of another list brought. The list still takes the IDs of its own page. What the hub
 *  stored after the later read began is followed by a frame `pr_links` and read again. */
export function listPage(
  store: Store,
  key: string,
  items: readonly PullLink[],
  nextCursor: string | null,
  first: boolean,
  figures: ListFigures = NO_FIGURES,
  read?: number,
): void {
  let wrote = writers.get(store);
  if (wrote === undefined) {
    wrote = { generation: store.generation, links: new Map() };
    writers.set(store, wrote);
  }
  if (wrote.generation !== store.generation) {
    wrote.links.clear();
    wrote.generation = store.generation;
  }
  const written = wrote.links;
  store.update('pulls', (state) => {
    const known = linkList(state, key);
    const links = { ...state.links };
    let status = state.status;
    for (const item of items) {
      const id = idOf(item);
      // a read that began later answered this row already: its answer is the newer word of the hub
      if (read !== undefined && links[id] !== undefined && (written.get(id) ?? 0) > read) continue;
      status = supersede(status, links[id], item);
      links[id] = item;
      if (read !== undefined) written.set(id, read);
    }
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
          viewed: known.viewed ?? null,
        };
    const lists = {
      ...state.lists,
      [key]: { ids, nextCursor, status: 'ready' as const, code: null, ...figureFields(kept) },
    };
    return { ...state, links, status, lists };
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

/** A new link enters every loaded list it belongs to (the workgroup's and its task's) at the top. A list the hub orders
 *  and filters is read again instead (`core/pulls/queries.ts` `rereadQueries`). */
export function addLink(store: Store, link: PullLink): void {
  const id = idOf(link);
  store.update('pulls', (state) => {
    const lists = { ...state.lists };
    for (const key of [listKey(link.wg, null), listKey(link.wg, link.taskId)]) {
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
