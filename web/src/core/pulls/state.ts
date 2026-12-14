// The actions and selectors of the slice `pulls` (`core/store/slices/pulls.ts`, KOR-48): keys of links, lists and
// statuses, the list load states and pages, a new or removed link in every loaded list, and the statuses of pull
// requests (a status that is not `ready` keeps the last checked state). Kept apart from the slice registration so
// that they load with the pull-request code, not with the first screen (06-web.md section 12.2).
import '../i18n/lazy/pulls';
import {
  type AutoMerge,
  type LinkList,
  type PullCounts,
  type PullLink,
  type PullsState,
  type PullStatus,
  supersede,
} from '../store/slices/pulls';
import type { Store } from '../store/store';
import type { PullState } from './checks';

/** The newest checked state of a status (its own, or the one it kept), else null. */
export function lastState(status: PullStatus | null): PullState | null {
  if (status === null) return null;
  return status.status === 'ready' ? status.state : (status.last ?? null);
}

export type { LinkList, LinkListStatus, PullCounts, PullLink, PullsState, PullStatus } from '../store/slices/pulls';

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

/** A page of a list: the links enter `links`; the first page replaces the IDs and the hub's figures (`counts`, absent
 *  from an older hub), a further one appends and keeps them. A link whose kept state changed supersedes the device
 *  answer of its pull request (`supersede`). */
export function listPage(
  store: Store,
  key: string,
  items: readonly PullLink[],
  nextCursor: string | null,
  first: boolean,
  counts: PullCounts | null = null,
): void {
  store.update('pulls', (state) => {
    const links = { ...state.links };
    let status = state.status;
    for (const item of items) {
      status = supersede(status, links[idOf(item)], item);
      links[idOf(item)] = item;
    }
    const before = first ? [] : linkList(state, key).ids;
    const ids = [...new Set([...before, ...items.map(idOf)])];
    const kept = first ? counts : (linkList(state, key).counts ?? null);
    return {
      ...state,
      links,
      status,
      lists: {
        ...state.lists,
        [key]: { ids, nextCursor, status: 'ready', code: null, ...(kept !== null && { counts: kept }) },
      },
    };
  });
}

/** The responsible person a member set for a link (null: the one of its task again) replaces the one it had; a link no
 *  longer loaded stays out. */
export function setLinkAssignee(store: Store, link: PullLink, assignee: string | null): void {
  const id = idOf(link);
  store.update('pulls', (state) => {
    const known = state.links[id];
    if (known === undefined) return state;
    const { assigneeId: _old, ...rest } = known;
    const changed: PullLink = assignee === null ? rest : { ...rest, assigneeId: assignee };
    return { ...state, links: { ...state.links, [id]: changed } };
  });
}

/** The hub's figures of a list with `link` added (`delta` 1) or taken away (-1): every figure whose exact value the
 *  link carries (the same values `core/pulls/order.ts` counts), so the figures follow a link or an unlink on the page
 *  until the next read brings the hub's own. */
function shifted(counts: PullCounts | undefined, link: PullLink, delta: 1 | -1): PullCounts | undefined {
  if (counts === undefined) return undefined;
  const step = (holds: boolean): number => (holds ? delta : 0);
  return {
    open: counts.open + delta,
    conflict: counts.conflict + step(link.watch?.state === 'conflict'),
    untold: counts.untold + step(link.untold !== undefined),
    waiting: counts.waiting + step(link.autoMerge?.state === 'waiting'),
    stale: counts.stale + step(link.stale === true),
  };
}

/** A list with its figures shifted by a link (`shifted`); a list without figures stays as it is. */
const withCounts = (list: LinkList, counts: PullCounts | undefined): LinkList =>
  counts === undefined ? list : { ...list, counts };

/** A new link enters every loaded list it belongs to (the workgroup's and its task's) at the top, and the workgroup's
 *  figures count it. */
export function addLink(store: Store, link: PullLink): void {
  const id = idOf(link);
  store.update('pulls', (state) => {
    const lists = { ...state.lists };
    for (const key of [listKey(link.wg, null), listKey(link.wg, link.taskId)]) {
      const list = state.lists[key];
      if (list === undefined) continue;
      const known = list.ids.includes(id);
      const ids = [id, ...list.ids.filter((other) => other !== id)];
      lists[key] = withCounts({ ...list, ids }, known ? undefined : shifted(list.counts, link, 1));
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

/** A removed link leaves every list, and the figures of a list that held it no longer count it. */
export function removeLink(store: Store, link: PullLink): void {
  const id = idOf(link);
  store.update('pulls', (state) => {
    const links = { ...state.links };
    delete links[id];
    const known = state.links[id] ?? link;
    const lists = Object.fromEntries(
      Object.entries(state.lists).map(([key, list]) => [
        key,
        list.ids.includes(id)
          ? withCounts({ ...list, ids: list.ids.filter((other) => other !== id) }, shifted(list.counts, known, -1))
          : list,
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
