// Slice `pulls` (KOR-48, ADR-084): the pull-request links of workgroups and tasks as the browser opened them, and the
// fresh state of each pull request as a device read it.
//
// - `links`: one entry per link (`linkId(wg, epoch, tag)`): the hub's metadata (task, the device's session or the
//   person who linked it, time, the outcome the hub knows) and the pull request opened from the sealed body – null when
//   it could not be opened
//   (`code`: `legacy` for a link without a body, else the crypto code); such a link shows "details unavailable".
// - `lists`: the loaded links of a workgroup (`listKey(wg, null)`) or of one task (`listKey(wg, task)`), newest
//   first, with the cursor of the next page and the load state.
// - `status`: per workgroup and pull request (`statusKey`): `checking` while a device request runs, `ready` with the
//   checked `pull_state` and the local time of the read, or `failed` with the code of the whole request. A status that
//   is not `ready` keeps the last checked state (`last`), so what was learnt from it (the head branch of the fix
//   feedback) survives a new read.
// - the live frame `pr_watch` (PR-LIST-OPEN) sets the kept state (`watch`) of a link the browser holds, so its row
//   changes as a device's watch report arrives at the hub (`frames`); a kept state newer than a device answer wins
//   over it (`supersede`).
//
// The action functions and selectors live in `core/pulls/state.ts`: slices load with the first screen, the pull-request
// code only when it is shown (06-web.md section 12.2).
import { type PullRef, pullKey } from '../../pulls/address';
import type { PullState } from '../../pulls/checks';
import { isRecord } from '../../registry';
import type { Slice, Store } from '../store';

export interface PullLink {
  readonly wg: string;
  readonly epoch: number;
  readonly tag: string;
  readonly taskId: string;
  /** The session whose device registered the link after `github.create_pull_request`; null for a person's link. */
  readonly sessionId: string | null;
  /** The person who linked the pull request by its address; null for a device's link. */
  readonly linkedBy: string | null;
  readonly createdAt: string;
  /** The opened pull request; null when the body is missing or could not be opened ("details unavailable"). */
  readonly pull: PullRef | null;
  /** Why the details are unavailable: `legacy` (no body) or the crypto code; null when opened. */
  readonly code: string | null;
  /** Present and true when the session found the pull request open already instead of creating it (CI-02). */
  readonly adopted?: true;
  /** What the hub knows became of the pull request (contracts/changes/PR-LINKS.md): null while it is open or nothing
   *  was reported. A link with an outcome is shown as it is, without a device read. */
  readonly outcome: PullOutcome | null;
  /** GitHub's time of the outcome; null exactly when `outcome` is null. */
  readonly outcomeAt: string | null;
  /** The link's auto-merge as the hub decided it (ADR-695 §10, `core/pulls/autoMerge.ts`); absent from a hub before
   *  it. The client computes none of it (E-58). */
  readonly autoMerge?: AutoMerge;
  /** The merge state the platform keeps for the link (ADR-608, the row's `watch`); absent before the first report
   *  and from a form of the row without it. Shown at once; a device read replaces it when it arrives (PR-LIST-OPEN). */
  readonly watch?: PullWatch;
}

/** `pr_watch` of contracts/api/objects.json as a row shows it: the kept state, the hub's time of the read, and the
 *  hub's decision whether the state may be shown without a fresh read (`current`, E-58). */
export interface PullWatch {
  readonly state: 'clean' | 'conflict' | 'checking' | 'merged' | 'closed';
  readonly checkedAt: string;
  readonly current: boolean;
}

/** The auto-merge setting of a link: on, off, or as the task's working mode (`inherit`, the default). */
export type AutoMergeSetting = 'on' | 'off' | 'inherit';

/** The extra conditions of a link (ADR-695 D1), each optional. */
export interface AutoMergeConditions {
  readonly githubApprovals?: number;
  readonly checks?: readonly string[];
  readonly quietMinutes?: number;
}

/** `pr_link_auto_merge` of contracts/api/objects.json. */
export interface AutoMerge {
  readonly setting: AutoMergeSetting;
  readonly conditions: AutoMergeConditions | null;
  /** The hub's decision whether the link is a candidate. */
  readonly effective: boolean;
  readonly state: 'waiting' | 'merging' | 'merged' | 'stopped' | null;
  /** One of the closed list `enums/auto-merge-reasons.json`, or null. */
  readonly reason: string | null;
  readonly refusals: number;
  readonly updatedAt: string | null;
}

/** `pr_link_outcome` of contracts/api/objects.json. */
export type PullOutcome = 'merged' | 'closed';

export type LinkListStatus = 'loading' | 'ready' | 'error';

export interface LinkList {
  /** Link IDs newest first. */
  readonly ids: readonly string[];
  readonly nextCursor: string | null;
  readonly status: LinkListStatus;
  readonly code: string | null;
}

export type PullStatus =
  | { readonly status: 'checking'; readonly last?: PullState }
  | {
      readonly status: 'ready';
      readonly state: PullState;
      readonly at: number;
      /** Present and true when the link's kept state changed after this read (`supersede`): the row shows the kept
       *  state again and reads anew as an unread one would; the state stays the last one checked (fix feedback). */
      readonly superseded?: true;
    }
  | { readonly status: 'failed'; readonly code: string; readonly last?: PullState };

export interface PullsState {
  readonly links: Readonly<Record<string, PullLink>>;
  readonly lists: Readonly<Record<string, LinkList>>;
  readonly status: Readonly<Record<string, PullStatus>>;
}

declare module '../store' {
  interface StoreState {
    pulls: PullsState;
  }
}

export const slice: Slice<'pulls'> = { name: 'pulls', initial: () => ({ links: {}, lists: {}, status: {} }) };

const WATCH_STATES: readonly unknown[] = ['clean', 'conflict', 'checking', 'merged', 'closed'];

/** The `watch` of a `pr_watch` frame: null (no report) or the kept state with the hub's time and `current`;
 *  undefined for another form. */
function watchOf(value: unknown): PullWatch | null | undefined {
  if (value === null) return null;
  if (
    !isRecord(value) ||
    !WATCH_STATES.includes(value.state) ||
    typeof value.checked_at !== 'string' ||
    typeof value.current !== 'boolean'
  ) {
    return undefined;
  }
  return { state: value.state as PullWatch['state'], checkedAt: value.checked_at, current: value.current };
}

/**
 * The frame `pr_watch` `{wg_id, epoch, tag, watch}` (PR-LIST-OPEN): a device's watch report changed the kept state of
 * a link; a link the browser holds takes it at once, so its row shows the new state live (`core/pulls/view.ts`). The
 * key is `linkId` of `core/pulls/state.ts` (kept out of this module: slices load with the first screen). A frame of
 * another form, or of a link the browser does not hold, changes nothing.
 */
function applyWatch(store: Store, data: unknown): void {
  if (!isRecord(data) || typeof data.wg_id !== 'string' || typeof data.tag !== 'string') return;
  if (!Number.isSafeInteger(data.epoch)) return;
  const watch = watchOf(data.watch);
  if (watch === undefined) return;
  const id = `${data.wg_id} ${data.epoch as number} ${data.tag}`;
  store.update('pulls', (state) => {
    const link = state.links[id];
    if (link === undefined) return state;
    const { watch: _old, ...rest } = link;
    const changed: PullLink = watch === null ? rest : laterWatch(link, { ...rest, watch });
    return { ...state, links: { ...state.links, [id]: changed }, status: supersede(state.status, link, changed) };
  });
}

/** Whether kept state `a` was read later than `b` (the hub's `checked_at`). */
const readLater = (a: PullWatch, b: PullWatch): boolean => Date.parse(a.checkedAt) > Date.parse(b.checkedAt);

/**
 * The link as it is held next (PR-LIST-OPEN): `after` as it arrived (a list page or `pr_watch`), but with the kept
 * state the browser holds (`before`) when that one was read later - a list answer or a frame that arrives late never
 * overwrites a newer kept state (overlapping list reads, a list read before a frame that answers after it). The same
 * read again is taken as it arrives: the hub's `current` of it changes with the hub's clock.
 */
export function laterWatch(before: PullLink | undefined, after: PullLink): PullLink {
  const held = before?.watch;
  if (held === undefined || (after.watch !== undefined && !readLater(held, after.watch))) return after;
  return { ...after, watch: held };
}

/**
 * A newer kept state wins over an older device answer (PR-LIST-OPEN, 06-web.md section 12.3b): when a link the
 * browser holds (`before`) gets a kept state read later than its own (`after`, from `pr_watch` or a list page, as
 * `laterWatch` keeps it), the device answer of its pull request in its workgroup is marked `superseded` - the row shows
 * the kept state and reads again only as an unread row would (`readsByItself`). The key is `statusKey` of
 * `core/pulls/state.ts`.
 */
export function supersede(
  status: PullsState['status'],
  before: PullLink | undefined,
  after: PullLink,
): PullsState['status'] {
  if (before === undefined || after.pull === null || after.watch === undefined) return status;
  if (before.watch !== undefined && !readLater(after.watch, before.watch)) return status;
  const id = `${after.wg} ${pullKey(after.pull)}`;
  const read = status[id];
  if (read?.status !== 'ready' || read.superseded === true) return status;
  return { ...status, [id]: { ...read, superseded: true } };
}

/** The frames this slice applies (`core/net/frames.ts`): `pr_watch`. */
export const frames: Readonly<Record<string, (store: Store, data: unknown, now: number) => void>> = {
  pr_watch: (store, data) => applyWatch(store, data),
};
