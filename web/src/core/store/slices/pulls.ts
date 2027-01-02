// Slice `pulls` (KOR-48, ADR-084): the pull-request links of workgroups and tasks as the browser opened them, and the
// fresh state of each pull request as a device read it.
//
// - `links`: one entry per link (`linkId(wg, epoch, tag)`): the hub's metadata (task, the device's session or the
//   person who linked it, time, the outcome the hub knows) and the pull request opened from the sealed body – null when
//   it could not be opened
//   (`code`: `legacy` for a link without a body, else the crypto code); such a link shows "details unavailable".
// - `lists`: the loaded links of a workgroup (`listKey(wg, null)`) or of one task (`listKey(wg, task)`), newest
//   first, with the cursor of the next page and the load state; the workgroup's list also keeps the hub's figures over
//   every open pull request, its counted link only (`counts`, PR-AGE-RESPONSIBLE, PR-LINK-SAME) and the old ones per
//   responsible person (`stalePeople`, PR-STALE-BY-PERSON).
// - `status`: per workgroup and pull request (`statusKey`): `checking` while a device request runs, `ready` with the
//   checked `pull_state` and the local time of the read, or `failed` with the code of the whole request. A status that
//   is not `ready` keeps the last checked state (`last`), so what was learnt from it (the head branch of the fix
//   feedback) survives a new read.
// - `autoFix`: per organization and pull request (`autoFixKey`: the organization and `pullKey`, the repository in lower
//   case), the hub's `auto_fix` (ADR-1088 sections 10 and 13) as its last read by repository and number answered it:
//   the value, or null when the hub's central state does not hold the pull request. A pull request without an entry
//   was not read (or its read failed) and shows nothing of auto-fix. The link rows and the `pr_watch` frame carry
//   nothing of it (contracts/changes/PR-AUTO-FIX.md).
// - the live frame `pr_watch` (PR-LIST-OPEN) sets the kept state (`watch`) and the `untold` of ADR-608 of a link the
//   browser holds, or clears either when the frame carries none, so its row changes as a device's watch report or the
//   hub's pass over the bound arrives (`frames`); a kept state newer than a device answer wins over it (`supersede`).
//   An end (`merged`, `closed`) it brings after the row was loaded is marked `live` until the hub's next row of the link
//   replaces it. The frame leaves before the hub stored what it says, and it may arrive late: a row of a list always
//   replaces it, what the hub stores after that row is followed by a frame `pr_links` and read again (below), and a
//   frame of a kept state older than the one the link holds (`checked_at`) is dropped, so a late one never takes back
//   what a newer one or a row said.
// - the live frame `pr_links` (contracts/changes/PULLS-LINKS-FRAME.md) says that the lists and figures of a workgroup
//   answer something else than before, a row's kept state or `untold` included: `changes` counts them per workgroup,
//   and the lists on the screen are read again for each (`core/pulls/queries.ts`). Of the kept state and of `untold`
//   only what they say counts. A commit that stores only a newer time of the same facts sends none: `checked_at`,
//   `told_at` and `text` of the watch, `since` of `untold`, and the times, the points left and GitHub's message of its
//   `read`. A row read before such a commit keeps its older time until the list is read again for another reason.
//
// The action functions and selectors live in `core/pulls/state.ts`: slices load with the first screen, the pull-request
// code only when it is shown (06-web.md section 12.2).
import { parseTime } from '../../encoding/time';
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
  /** GitHub's time of the outcome (the hub's time of the conflict watch's read for a merge the hub booked before the
   *  device reported it); null exactly when `outcome` is null. */
  readonly outcomeAt: string | null;
  /** The link's auto-merge as the hub decided it (ADR-695 §10, `core/pulls/autoMerge.ts`); absent from a hub before
   *  it. The client computes none of it (E-58). */
  readonly autoMerge?: AutoMerge;
  /** What holds auto-merge where `autoMerge` cannot say it (contracts/changes/PR-LINK-HELD.md); absent where nothing
   *  does and from a hub before it. */
  readonly autoMergeHeld?: AutoMergeHeld;
  /** The merge state the platform keeps for the link (ADR-608, the row's `watch`); absent before the first report
   *  and from a form of the row without it. Shown at once; a device read replaces it when it arrives (PR-LIST-OPEN). */
  readonly watch?: PullWatch;
  /** The hub's `untold` of the link (ADR-608, amendment of 2026-12-12): since when and why its conflict was not told
   *  to the task's agent, or nobody read it, past the bound; absent within the bound, when told or settled. */
  readonly untold?: PullUntold;
  /** The responsible person a member set for the link by hand (contracts/changes/PR-AGE-RESPONSIBLE.md); absent: the
   *  responsible person of its task (`core/pulls/person.ts`), also from a hub before it or a form without it. */
  readonly assigneeId?: string;
  /** The hub's decision that the link is older than 24 hours (PR-AGE-RESPONSIBLE, E-58); absent from a hub before it
   *  and from a form of the row without it. */
  readonly stale?: boolean;
  /** The link's responsible person by the hub's rule (contracts/changes/PR-STALE-BY-PERSON.md), the person
   *  `stalePeople` counts it for; absent while the hub has the feature `pulls_stale_by_person` off, from a hub before
   *  it and from a form of the row without it. */
  readonly personId?: string;
  /** What the merge of the link left open (ADR-1153, `pr_link_obligation`): "merged, review pending" (`review`),
   *  "merged, fix pending" (`fix`) or `met`; absent for a link without one and from a hub before it. The hub decides
   *  it (E-58). */
  readonly obligation?: PullObligation;
  /** What the hub holds of the pull request (contracts/changes/PULLS-LINK-STATES.md): `open`, `ended` (merged or
   *  closed), or `unknown`, which counts in no open figure and stands in no open list. Absent from a hub before it. */
  readonly state?: LinkState;
  /** `merged` or `closed` of an ended link, why the state is unknown, or null for an open one. */
  readonly stateReason?: string | null;
  /** The time the lists are ordered and filtered by; absent from a hub before it. */
  readonly openedAt?: string | null;
  /** Whether `openedAt` is when GitHub opened the pull request; else it is the time of the link. */
  readonly openedKnown?: boolean;
  /** The open pull request's branch is in a fork, so the hub starts none of its checks and does not merge it
   *  (contracts/changes/PR-LINK-FORK.md); absent for every other link and from an older hub. */
  readonly fork?: true;
}

export type LinkState = 'open' | 'ended' | 'unknown';

/** Why the hub knows no state of a linked pull request (`state_reason` of an `unknown` link). */
export const UNKNOWN_REASONS = ['not_core', 'not_tied', 'not_read_yet', 'read_failed'] as const;
export type UnknownReason = (typeof UNKNOWN_REASONS)[number];

/** `pr_link_obligation` of contracts/api/objects.json as a row shows it: the state and the hub's time it opened. */
export interface PullObligation {
  readonly state: 'review' | 'fix' | 'met';
  readonly openedAt: string;
}

const OBLIGATION_STATES: readonly unknown[] = ['review', 'fix', 'met'];

/** The `obligation` of a row: null when absent or null, the `pr_link_obligation` it carries, or undefined for another
 *  form (the row is refused). */
export function parseObligation(value: unknown): PullObligation | null | undefined {
  if (value === undefined || value === null) return null;
  if (!isRecord(value) || !OBLIGATION_STATES.includes(value.state) || typeof value.opened_at !== 'string') {
    return undefined;
  }
  return { state: value.state as PullObligation['state'], openedAt: value.opened_at };
}

/** One entry of the hub's `stale_people` (PR-STALE-BY-PERSON): a person and the number of their open pull requests
 *  older than 24 hours. */
export interface StalePerson {
  readonly person: string;
  readonly count: number;
  /** How many of them are older than 24 hours: only in `openPeople` of a read of the first persons (`people`). */
  readonly stale?: number;
}

/** The figures that count open pull requests: every one, and those with a conflict, not told or not read, whose
 *  auto-merge waits, and older than 24 hours. */
export type OpenFigure = 'open' | 'conflict' | 'untold' | 'waiting' | 'stale';

/** The hub's figures over every open pull request of a workgroup, its counted link only (PR-AGE-RESPONSIBLE,
 *  PR-LINK-SAME, the first page of the open list), not only the loaded ones. */
export interface PullCounts extends Readonly<Record<OpenFigure, number>> {
  /** The linked pull requests whose state the hub does not know, in no figure above, in all and per reason, and the
   *  merged ones with reviews or fixes pending (PULLS-LINK-STATES); absent from a hub before them. */
  readonly unknown?: number;
  readonly unknownReasons?: Readonly<Record<UnknownReason, number>>;
  readonly obligation?: number;
}

/** The setting of a pull request's automatic conflict resolution (ADR-1088 section 7): one without a record is `on`. */
export type AutoFixSetting = 'on' | 'off';

/** `state` of `auto_fix` (`pr_link_auto_fix`): idle, or that of the newest open or blocked order. */
export const AUTO_FIX_STATES = ['idle', 'ordered', 'handed', 'taken', 'blocked'] as const;

/** `reason` of a blocked state (`enums/auto-fix-reasons.json`, ADR-1088 section 8). */
export const AUTO_FIX_REASONS = [
  'fork_unwritable',
  'branch_protected',
  'repo_not_allowed',
  'identity',
  'not_connected',
  'merge_unsupported',
  'no_task',
  'wake_failed',
  'undelivered',
] as const;

/** The states of an order of the hub (`enums/auto-fix-states.json`, ADR-1088 section 13). */
export const AUTO_FIX_ORDER_STATES = [
  'ordered',
  'handed',
  'taken',
  'outdated',
  'superseded',
  'lost',
  'blocked',
] as const;

export type AutoFixReason = (typeof AUTO_FIX_REASONS)[number];

/** The step that unblocks a blocked state, as the hub names it (ADR-1088 section 8): its reason and, for an unwritable
 *  fork, the install link of the platform's GitHub App on the fork's owner (null for every other reason). */
export interface AutoFixStep {
  readonly reason: AutoFixReason;
  readonly url: string | null;
}

/** `auto_fix` (`pr_link_auto_fix` of contracts/api/objects.json) as a row shows it; the client decides none of it
 *  (E-58). */
export interface AutoFix {
  readonly setting: AutoFixSetting;
  /** The hub's decision whether auto-fix is in effect for the pull request. */
  readonly effective: boolean;
  readonly state: (typeof AUTO_FIX_STATES)[number];
  /** The reason of a blocked state, else null. */
  readonly reason: AutoFixReason | null;
  /** When the hub last ordered a fix of the pull request; null when never. */
  readonly lastOrderedAt: string | null;
  /** The newest order, null when there is none. */
  readonly order: {
    readonly id: string;
    readonly state: (typeof AUTO_FIX_ORDER_STATES)[number];
    readonly at: string;
  } | null;
  /** The step that unblocks a blocked state, null otherwise. */
  readonly step: AutoFixStep | null;
}

const AUTO_FIX_KEYS = ['setting', 'effective', 'state', 'reason', 'last_ordered_at', 'order', 'step'];
const ORDER_KEYS = ['id', 'state', 'at'];
const STEP_KEYS = ['reason', 'url'];
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

const isReason = (value: unknown): value is AutoFixReason => (AUTO_FIX_REASONS as readonly unknown[]).includes(value);

function isTime(value: unknown): value is string {
  try {
    parseTime(value);
    return true;
  } catch {
    return false;
  }
}

const exactKeys = (value: Readonly<Record<string, unknown>>, keys: readonly string[]): boolean =>
  Object.keys(value).length === keys.length && keys.every((key) => Object.hasOwn(value, key));

function parseOrder(value: unknown): AutoFix['order'] | undefined {
  if (value === null) return null;
  if (!isRecord(value) || !exactKeys(value, ORDER_KEYS)) return undefined;
  const { id, state, at } = value;
  if (typeof id !== 'string' || !UUID.test(id) || !isTime(at)) return undefined;
  if (!(AUTO_FIX_ORDER_STATES as readonly unknown[]).includes(state)) return undefined;
  return { id, state: state as (typeof AUTO_FIX_ORDER_STATES)[number], at };
}

/** `step` of `auto_fix`: null, or `{reason, url}` with a reason of the closed list and the hub's link or null; the
 *  link is kept as the hub sent it, the view shows it only as an `https:` link (`ui/pulls/AutoFix.tsx`). */
function parseStep(value: unknown): AutoFixStep | null | undefined {
  if (value === null) return null;
  if (!isRecord(value) || !exactKeys(value, STEP_KEYS)) return undefined;
  const { reason, url } = value;
  if (!isReason(reason) || !(url === null || typeof url === 'string')) return undefined;
  return { reason, url };
}

/** The hub's `auto_fix` of an item of the read by repository and number or the answer of the setting (ADR-1088
 *  section 13): null when absent or null, the value when it is of the contract's form, undefined for any other form. */
export function parseAutoFix(value: unknown): AutoFix | null | undefined {
  if (value === undefined || value === null) return null;
  if (!isRecord(value) || !exactKeys(value, AUTO_FIX_KEYS)) return undefined;
  const { setting, effective, state, reason, last_ordered_at: lastOrderedAt } = value;
  const order = parseOrder(value.order);
  const step = parseStep(value.step);
  if (
    (setting !== 'on' && setting !== 'off') ||
    typeof effective !== 'boolean' ||
    !(AUTO_FIX_STATES as readonly unknown[]).includes(state) ||
    !(reason === null || isReason(reason)) ||
    !(lastOrderedAt === null || isTime(lastOrderedAt)) ||
    order === undefined ||
    step === undefined
  ) {
    return undefined;
  }
  return {
    setting,
    effective,
    state: state as AutoFix['state'],
    reason,
    lastOrderedAt: lastOrderedAt as string | null,
    order,
    step,
  };
}

/** `pr_untold` of contracts/api/objects.json as a row shows it: the hub's time it counts from, what that time is
 *  (`basis`: the conflict's first report, the last read, or the link's creation) and its reason (one of
 *  `UNTOLD_REASONS`, shown in the catalog's words). The client decides none of it (E-58). */
export interface PullUntold {
  readonly since: string;
  readonly basis: 'conflict' | 'read' | 'linked';
  readonly reason: string;
  /** Only with the reason `reader` (ADR-1316 P3): why the hub's reader does not keep the repository current - its
   *  App, its hold, or its newest failed read with GitHub's code, status, message and the points left. */
  readonly read?: AutoMergeDetail;
}

/** The reasons of `pr_untold` (contracts/api/objects.json): the hub's own first, then the device's. */
export const UNTOLD_REASONS: readonly string[] = [
  'unsealed',
  'no_session',
  'unplaced',
  'device_away',
  'session_ended',
  'reader',
  'untied',
  'unreported',
  'untold',
  'unread',
  'pending',
  'unopened',
  'owner_gone',
  'no_owner',
  'identity',
  'not_connected',
  'repo_not_allowed',
  'quota',
  'github',
  'failed',
  'handed',
  'waiting',
  'in_turn',
  'keeper',
];

const UNTOLD_BASES: readonly unknown[] = ['conflict', 'read', 'linked'];
const TIME = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$/;
const PRINTABLE = /^[ -~]{1,200}$/;
const isCount = (value: unknown): boolean => Number.isSafeInteger(value) && (value as number) >= 0;

/** The `untold` of a row or a `pr_watch` frame: null when absent or null (within the bound), the `pr_untold` it
 *  carries, or undefined for another form (the row or the frame is refused). */
export function parseUntold(value: unknown): PullUntold | null | undefined {
  if (value === undefined || value === null) return null;
  if (
    !isRecord(value) ||
    typeof value.since !== 'string' ||
    !UNTOLD_BASES.includes(value.basis) ||
    typeof value.reason !== 'string' ||
    !UNTOLD_REASONS.includes(value.reason)
  ) {
    return undefined;
  }
  const read = parseReadDetail(value.read);
  if (read === undefined) return undefined;
  return {
    since: value.since,
    basis: value.basis as PullUntold['basis'],
    reason: value.reason,
    ...(read === null ? {} : { read }),
  };
}

/**
 * `auto_merge_read_detail` (ADR-1316 P5; the `read` of the untold reason `reader`, ADR-1316 P3): why the hub has no
 * facts of the head, or why its reader does not keep a repository current - the source and GitHub's code, status and
 * message of a failed read, its time, the points remaining, the time the reader reads again and the period of its
 * reconciliation; null when the hub names none (the key is absent), undefined for anything out of the contract's
 * form (also null, which the hub never sends).
 */
export function parseReadDetail(value: unknown): AutoMergeDetail | null | undefined {
  if (value === undefined) return null;
  if (!isRecord(value)) return undefined;
  const {
    source,
    code,
    status,
    message,
    at,
    remaining,
    reset_at: resetAt,
    reconcile_seconds: seconds,
    ...rest
  } = value;
  const ok =
    Object.keys(rest).length === 0 &&
    (source === undefined || source === 'hub' || source === 'device') &&
    (code === undefined || (typeof code === 'string' && /^[a-z_]{1,32}$/.test(code))) &&
    (status === undefined ||
      (Number.isSafeInteger(status) && (status as number) >= 100 && (status as number) <= 599)) &&
    (message === undefined || (typeof message === 'string' && PRINTABLE.test(message))) &&
    (at === undefined || (typeof at === 'string' && TIME.test(at))) &&
    (remaining === undefined || isCount(remaining)) &&
    (resetAt === undefined || (typeof resetAt === 'string' && TIME.test(resetAt))) &&
    (seconds === undefined || seconds === 60 || seconds === 300);
  if (!ok) return undefined;
  return {
    ...(source === undefined ? {} : { source: source as 'hub' | 'device' }),
    ...(code === undefined ? {} : { code: code as string }),
    ...(status === undefined ? {} : { status: status as number }),
    ...(message === undefined ? {} : { message: message as string }),
    ...(at === undefined ? {} : { at: at as string }),
    ...(remaining === undefined ? {} : { remaining: remaining as number }),
    ...(resetAt === undefined ? {} : { resetAt: resetAt as string }),
    ...(seconds === undefined ? {} : { reconcileSeconds: seconds as number }),
  };
}

/** `pr_watch` of contracts/api/objects.json as a row shows it: the kept state, the hub's time of the read, and the
 *  hub's decision whether the state may be shown without a fresh read (`current`, E-58). */
export interface PullWatch {
  readonly state: 'clean' | 'conflict' | 'checking' | 'merged' | 'closed';
  readonly checkedAt: string;
  readonly current: boolean;
  /** Present and true for an end (`merged`, `closed`) the frame `pr_watch` brought after the link's row was loaded: the
   *  frame carries no stored state, so this end is newer than the one the row holds. A row of the hub never has it. */
  readonly live?: true;
}

/** The auto-merge setting of a link: on, off, or the default (`inherit`: the hub merges it once it is finished). */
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
  /** Why the head is in no class while `reason` is `not_eligible` (ADR-1276, `auto_merge_class_reason`), else null. */
  readonly classReason: string | null;
  /** What the hub knows about a reason without facts of the head (ADR-1316 P5); null where it names none. */
  readonly detail: AutoMergeDetail | null;
  readonly refusals: number;
  readonly updatedAt: string | null;
  /** The person's merge order that covers the link (ADR-1433); absent where none does. */
  readonly mergeOrder?: string;
}

/** `pr_link_auto_merge_held` of contracts/api/objects.json: a link of the pull request set `off` (whose link, who set it
 *  and when, whether a session did it for them, null for an older setting, and the task of that link, null for one of
 *  another workgroup), the closed task of the link, or the head whose rules documents an admin releases. `reason` is the
 *  last reason the hub stored before, or null. */
export type AutoMergeHeld =
  | {
      readonly kind: 'off';
      readonly link: 'own' | 'other' | 'other_workgroup';
      /** Null only for a link of another workgroup, for a support person who is no member. */
      readonly by: string | null;
      readonly at: string;
      readonly via: 'person' | 'session' | null;
      readonly taskId: string | null;
      readonly reason: string | null;
    }
  | { readonly kind: 'task_closed'; readonly at: string; readonly reason: string | null }
  | { readonly kind: 'rules_release'; readonly headSha: string };

/** `auto_merge_read_detail` of contracts/api/objects.json: each value only when the hub names it. */
export interface AutoMergeDetail {
  readonly source?: 'hub' | 'device';
  readonly code?: string;
  readonly status?: number;
  readonly message?: string;
  readonly at?: string;
  readonly remaining?: number;
  readonly resetAt?: string;
  readonly reconcileSeconds?: number;
}

/** `pr_link_outcome` of contracts/api/objects.json. */
export type PullOutcome = 'merged' | 'closed';

export type LinkListStatus = 'loading' | 'ready' | 'error';

export interface LinkList {
  /** Link IDs in the hub's order. */
  readonly ids: readonly string[];
  readonly nextCursor: string | null;
  readonly status: LinkListStatus;
  readonly code: string | null;
  /** The hub's figures of the workgroup's open list, from its first page; absent from a hub before them and for a
   *  task's list. */
  readonly counts?: PullCounts;
  /** The hub's open pull requests older than 24 hours per responsible person, from the same first page as `counts`
   *  (PR-STALE-BY-PERSON); absent while the hub has the feature off, from a hub before it and for a task's list. */
  readonly stalePeople?: readonly StalePerson[];
  /** The hub's open pull requests per responsible person, from the same first page (contracts/changes/PULLS-ONE-PAGE.md);
   *  absent while the hub has the feature `pulls_one_page` off and from a hub before it. */
  readonly openPeople?: readonly StalePerson[];
  /** How many persons `openPeople` has in all, only from a read of the first ones (LISTS-LINKED-PULLS). */
  readonly openPeopleTotal?: number;
  /** The hub's stored total of the whole filtered list, only from a read that asked for it; absent where the hub stores
   *  none for the filters (PULLS-LINK-STATES): then no number is shown. */
  readonly total?: number;
  /** Whether the hub took the order the list was read in (`readViewed`); absent for a list that offers none that way. */
  readonly viewed?: boolean;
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
  /** The hub's auto-fix per organization and pull request (`autoFixKey`, module comment); null: the hub holds none. */
  readonly autoFix: Readonly<Record<string, AutoFix | null>>;
  /** How many frames `pr_links` each workgroup received (module comment). */
  readonly changes: Readonly<Record<string, number>>;
}

declare module '../store' {
  interface StoreState {
    pulls: PullsState;
  }
}

export const slice: Slice<'pulls'> = {
  name: 'pulls',
  initial: () => ({ links: {}, lists: {}, status: {}, autoFix: {}, changes: {} }),
};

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

/** Whether the hub's time `at` is before `than`; a time that does not read orders nothing. */
function isOlder(at: string, than: string): boolean {
  const [a, b] = [Date.parse(at), Date.parse(than)];
  return !Number.isNaN(a) && !Number.isNaN(b) && a < b;
}

/**
 * The frame `pr_watch` `{wg_id, epoch, tag, watch, untold}` (PR-LIST-OPEN, ADR-608): a device's
 * watch report or the hub's pass over the bound changed the kept state of a link or its `untold`; a link the browser holds takes both at
 * once - an absent or null `untold` clears the one it held, so the line never mixes a new state with an old reason -
 * and its row shows them live (`core/pulls/view.ts`, `ui/screens/home/PullLine.tsx`). The
 * key is `linkId` of `core/pulls/state.ts` (kept out of this module: slices load with the first screen). A frame of
 * another form, or of a link the browser does not hold, changes nothing: the read that brings the link is followed by
 * another one once the hub stored what the frame says (`pr_links`). An end the link did not hold yet is `live`; the same
 * one sent again (with another `untold`) stays what it was, so an end the row was loaded with never becomes one. A frame
 * without `fork` says nothing of the fork: the row keeps what it knows until it ends (PR-LINK-FORK). The frames of a
 * link are ordered by the state they describe: one whose `checked_at` is before that of the kept state the link holds
 * is dropped whole, with its `untold` and `fork`, so an older one never replaces a newer one. A frame without a kept
 * state (`watch` null) names no time and is taken as before.
 */
function applyWatch(store: Store, data: unknown): void {
  if (!isRecord(data) || typeof data.wg_id !== 'string' || typeof data.tag !== 'string') return;
  if (!Number.isSafeInteger(data.epoch)) return;
  const watch = watchOf(data.watch);
  const untold = parseUntold(data.untold);
  if (watch === undefined || untold === undefined) return;
  const id = `${data.wg_id} ${data.epoch as number} ${data.tag}`;
  store.update('pulls', (state) => {
    const link = state.links[id];
    if (link === undefined) return state;
    const { watch: old, untold: _oldUntold, fork: known, ...rest } = link;
    // the frame says what the hub kept at `checked_at`: one of a state before the one the link holds arrived late and
    // changes nothing, so a closed pull request that was opened again never shows as closed once more
    if (watch !== null && old !== undefined && isOlder(watch.checkedAt, old.checkedAt)) return state;
    const again = watch !== null && old?.state === watch.state && old.checkedAt === watch.checkedAt;
    const ends = !again && (watch?.state === 'merged' || watch?.state === 'closed');
    const live = ends || (again && old.live === true);
    const changed: PullLink = {
      ...rest,
      ...(watch === null ? {} : { watch: live ? { ...watch, live } : watch }),
      ...(untold === null ? {} : { untold }),
      // a frame without it says nothing of the fork: the row keeps what it knows until it ends (PR-LINK-FORK)
      ...(!ends && (data.fork === true || known === true) ? { fork: true as const } : {}),
    };
    return {
      ...state,
      links: { ...state.links, [id]: changed },
      status: supersede(state.status, link, changed),
    };
  });
}

/**
 * A newer kept state wins over an older device answer (PR-LIST-OPEN, 06-web.md section 12.3b): when a link the
 * browser holds (`before`) gets a kept state of another `checked_at` (`after`, from `pr_watch` or a list page), the
 * device answer of its pull request in its workgroup is marked `superseded` - the row shows the kept state and reads
 * again only as an unread row would (`readsByItself`). A changed stored state of the link (`state`, `stateReason`;
 * PULLS-LINK-STATES) marks it alike: the answer was given for the state before. The key is `statusKey` of
 * `core/pulls/state.ts`.
 */
export function supersede(
  status: PullsState['status'],
  before: PullLink | undefined,
  after: PullLink,
): PullsState['status'] {
  if (before === undefined || after.pull === null) return status;
  const watched = after.watch !== undefined && before.watch?.checkedAt !== after.watch.checkedAt;
  if (!watched && before.state === after.state && before.stateReason === after.stateReason) return status;
  const id = `${after.wg} ${pullKey(after.pull)}`;
  const read = status[id];
  if (read?.status !== 'ready' || read.superseded === true) return status;
  return { ...status, [id]: { ...read, superseded: true } };
}

/** The frame `pr_links` `{org_id, wg_id}` (module comment). */
function countChange(store: Store, data: unknown): void {
  if (!isRecord(data) || typeof data.wg_id !== 'string') return;
  const wg = data.wg_id;
  store.update('pulls', (state) => ({ ...state, changes: { ...state.changes, [wg]: (state.changes[wg] ?? 0) + 1 } }));
}

/** The frames this slice applies (`core/net/frames.ts`). */
export const frames: Readonly<Record<string, (store: Store, data: unknown, now: number) => void>> = {
  pr_watch: (store, data) => applyWatch(store, data),
  pr_links: (store, data) => countChange(store, data),
};
