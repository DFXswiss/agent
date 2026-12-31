// What a pull-request row shows and offers (KOR-48, ADR-084 sections 2 and 3), from the link and the hub's row of the
// pull request (`hubState.readStatuses`, queued by `status.ts`; ADR-1316 P2):
//
// - a link the hub knows as merged or closed (its stored state `ended`, or from a hub without one its `outcome`,
//   contracts/changes/PR-LINKS.md) shows that state with the hub's time and the pull request's address (`ended`): the browser never reads it by itself.
//   A read of the hub's row shows instead only while it runs ("Check again") or when it found that same end; a read that
//   saw it open or ended otherwise, a superseded or a failed one never hides the hub's outcome, and a merge state kept
//   beside it never shows;
// - a link with a merge state the platform keeps (`watch`, ADR-608) shows that state at once (`kept`, with the hub's
//   `current`) until the read of the hub's row answers, which then replaces it (a failed read leaves it, with the
//   failure's code); a kept state that changes after the answer (`pr_watch`, a reloaded list) shows again
//   (`superseded`); the row never waits for the read (contracts/changes/PR-LIST-OPEN.md). It reads by itself only a
//   link whose kept state the hub does not call current, one without a kept state, a kept conflict, and a kept end of a
//   link the hub stores as open (`readsByItself`);
// - a link whose state the hub stores (`state`, contracts/changes/PULLS-LINK-STATES.md) says exactly that: `unknown` with
//   its reason, never read by itself, and `open` also without a kept merge state or after a failed read. An answered
//   read never replaces it: one that found an open link merged or closed, and any one of an unknown link, counts as no
//   read, whichever view asked for it (`contradicts`);
// - an end the live frame `pr_watch` brought after the row was loaded (`PullWatch.live`) shows at once over the state
//   the row was loaded with (`open` or `unknown`, and a merge also over `closed`; a stored merge is final), until the
//   hub's next row of the link replaces both. It is no derivation: the hub stored this end and sent it later than the row, and the frame carries no stored state. An end
//   the row was loaded with is no newer than its stored state, so a pull request opened again stays open;
// - a link whose address does not open shows the same stored state and reason, without a link to GitHub, and is never
//   read;
// - the state: `open`, `draft`, `merged` or `closed` (a merged pull request is closed at GitHub; it shows "merged");
// - for an open or draft pull request the conflict state: `conflict` (GitHub's `mergeable: false` – alone; a draft
//   reports `mergeable_state: "draft"` even with a conflict, so `mergeable_state` is never used), `checking`
//   (`mergeable: null`, never shown as "no conflict") or `clean` (`mergeable: true`); closed and merged pull requests
//   show their state only;
// - a fork: the head branch lives in another repository (`head_repo` differs, or names none) – "Fix conflicts" is not
//   available there (ADR-084 section 4); the hub's row names no head repository, so `checks.fromHub` sets the pull
//   request's own one and a fork's conflict is offered as fixable (the declared limit: its session finds out when it
//   pushes);
// - the link to GitHub: the row's `url` when it is https, else the pull request's address built from the repository
//   and number (https only, never a link the session could choose);
// - who opened it: the GitHub login of the account that opened the pull request (`opened_by`, ADR-113, the hub row's
//   `author`) – the person's own account or a company account – null when the row names none;
// - `canFix`: only for a conflict of a pull request in the same repository and only for a user who may write prompts
//   to the task (`task:write`);
// - the migration check of an open or draft pull request (HOT-54, ADR-386 section 2): the commit status or check run
//   `agent/migrations` of its head from the hub's row (`checks.migrationStatus`: passed, failed - "not mergeable" -
//   or running); null for a closed or merged one and for a head without either.
import { httpsUrl } from '../operations/view';
import type { HubReader, MigrationStatus, PullState } from './checks';
import type { PullOutcome, PullWatch } from '../store/slices/pulls';
import type { PullLink, PullStatus } from './state';
import { type PullRef, pullUrl } from './address';

/** How a link ended by the hub's word (`endedOf`); `at` is null while the hub names no time of it. */
export interface Ended {
  readonly outcome: PullOutcome;
  readonly at: string | null;
}

export type PullDisplay =
  | { readonly kind: 'unchecked' }
  /** `url` here and below: null for a link whose address does not open. */
  | { readonly kind: 'ended'; readonly state: PullOutcome; readonly at: string | null; readonly url: string | null }
  | {
      readonly kind: 'kept';
      readonly state: 'open' | 'merged' | 'closed';
      readonly conflict: 'conflict' | 'checking' | 'clean' | null;
      /** The hub's `watch.current`: false while a device reads the pull request again in the background. */
      readonly current: boolean;
      readonly at: string;
      readonly url: string | null;
      /** The code of a device read that failed; the kept state stays shown. */
      readonly failed: string | null;
    }
  | { readonly kind: 'checking' }
  /** The hub knows no state of the pull request, and why (`Stored`). */
  | { readonly kind: 'unknown'; readonly reason: string; readonly url: string | null }
  | { readonly kind: 'failed'; readonly code: string }
  | {
      readonly kind: 'found';
      readonly state: 'open' | 'draft' | 'merged' | 'closed';
      readonly conflict: 'conflict' | 'checking' | 'clean' | null;
      readonly fork: boolean;
      readonly title: string;
      readonly headRef: string;
      readonly url: string | null;
      readonly openedBy: string | null;
      readonly migrations: MigrationStatus | null;
      /** The hub's reader of the repository when it is not `ok`: the row is its last read (`checks.HubReader`). */
      readonly reader: HubReader | null;
    };

/** What the hub holds of a link that did not end (`PullLink.state`, PULLS-LINK-STATES): open since `at`, or unknown for
 *  `reason`. */
export type Stored =
  { readonly state: 'open'; readonly at: string } | { readonly state: 'unknown'; readonly reason: string };

/** The stored state of a link as `displayOf` takes it; null for an ended one and from a hub that sends none. */
export function storedOf(link: Pick<PullLink, 'state' | 'stateReason' | 'openedAt' | 'createdAt'>): Stored | null {
  if (link.state === 'open') return { state: 'open', at: link.openedAt ?? link.createdAt };
  // an unknown state always names its reason (`isLinkRow`)
  return link.state === 'unknown' ? { state: 'unknown', reason: link.stateReason! } : null;
}

/** How a read found the pull request ended, null for an open one. */
const endOf = (read: PullState): PullOutcome | null =>
  read.merged ? 'merged' : read.state === 'closed' ? 'closed' : null;

/** Whether an answered read says something else than the state the hub stored of the link (module comment). The lists are
 *  then read again (`status.ts`). */
export function contradicts(read: PullState, ended: Ended | null, stored: Stored | null): boolean {
  if (ended !== null) return endOf(read) !== ended.outcome;
  return stored !== null && (stored.state === 'unknown' || endOf(read) !== null);
}

/** A kept merge state of an open pull request. */
const isLive = (kept: PullWatch | null): boolean => kept !== null && kept.state !== 'merged' && kept.state !== 'closed';

/** The display of the state the platform keeps (`watch`): `merged`/`closed` as such, any other state as an open pull
 *  request with that conflict state. */
function keptOf(watch: PullWatch, current: boolean, url: string | null, failed: string | null): PullDisplay {
  const ended = watch.state === 'merged' || watch.state === 'closed';
  return {
    kind: 'kept',
    state: ended ? (watch.state as 'merged' | 'closed') : 'open',
    conflict: ended ? null : (watch.state as 'conflict' | 'checking' | 'clean'),
    current,
    at: watch.checkedAt,
    url,
    failed,
  };
}

/** The display of a pull request from its status, or from what the hub stored of its link (module comment). `ref` is
 *  null for a link whose address does not open: nothing is read of it, and what the hub stored shows without a link. */
export function displayOf(
  ref: PullRef | null,
  asked: PullStatus | null,
  ended: Ended | null = null,
  kept: PullWatch | null = null,
  stored: Stored | null = null,
): PullDisplay {
  const url = ref === null ? null : pullUrl(ref);
  // the hub's stored state wins: an answer that says something else counts as none
  const other = asked?.status === 'ready' && contradicts(asked.state, ended, stored);
  const status = other ? null : asked;
  // the hub's newest word: an end that arrived after the row; over a stored end only a merge, which is final
  const newer = ended === null ? stored !== null : ended.outcome === 'closed' && kept?.state === 'merged';
  if (kept?.live === true && newer) return keptOf(kept, true, url, asked?.status === 'failed' ? asked.code : null);
  // only a read that runs (another view may have asked for it) shows in place of a stored end or of the hub's word that
  // it knows no state; the merge state kept beside either never does
  if (status?.status === 'checking' && (ended !== null || stored?.state === 'unknown')) return { kind: 'checking' };
  // a superseded answer counts as none, also one of the same end
  if (ended !== null && (status?.status !== 'ready' || status.superseded === true))
    return { kind: 'ended', state: ended.outcome, at: ended.at, url };
  if (stored?.state === 'unknown') return { kind: 'unknown', reason: stored.reason, url };
  // the hub holds it open and no merge state of it: open is what the row says, whatever became of a read; a superseded
  // answer is none, or a kept end from before the pull request was opened again would show
  const answered = status?.status === 'ready' && status.superseded !== true;
  if (stored?.state === 'open' && !answered && !isLive(kept))
    return {
      kind: 'kept',
      state: 'open',
      conflict: null,
      current: status?.status !== 'checking',
      at: stored.at,
      url,
      failed: status?.status === 'failed' ? status.code : null,
    };
  // the kept state shows until a device read answered, stays when the read failed, and shows again when it changed
  // after the answer (`superseded`): the list never waits for a device, and a newer kept state wins (PR-LIST-OPEN)
  if (kept !== null && (status?.status !== 'ready' || status.superseded === true)) {
    // no read runs, and none starts, for a link without an address or over an answer that said something else
    const still = ref === null || (other && asked.superseded !== true);
    return keptOf(kept, kept.current || still, url, status?.status === 'failed' ? status.code : null);
  }
  if (status === null) return { kind: 'unchecked' };
  if (status.status === 'checking') return { kind: 'checking' };
  if (status.status === 'failed') return { kind: 'failed', code: status.code };
  const read = status.state;
  const state = endOf(read) ?? (read.draft ? 'draft' : 'open');
  const live = state === 'open' || state === 'draft';
  const conflict = !live
    ? null
    : read.mergeable === false
      ? 'conflict'
      : read.mergeable === null
        ? 'checking'
        : 'clean';
  return {
    kind: 'found',
    state,
    conflict,
    fork: read.head_repo === null || read.head_repo.toLowerCase() !== read.repo.toLowerCase(),
    title: read.title,
    headRef: read.head_ref,
    url: httpsUrl(read.url) ?? url,
    openedBy: read.opened_by ?? null,
    migrations: live ? (read.migrations ?? null) : null,
    reader: read.reader ?? null,
  };
}

/** The state a row names: the pull request's state when it is known (read or from the hub), else the display's kind. */
export const stateOf = (display: PullDisplay): string =>
  display.kind === 'found' || display.kind === 'ended' || display.kind === 'kept' ? display.state : display.kind;

/** Whether a row reads its pull request through a device by itself (`ui/pulls/hooks.ts` `usePull`): never for a link
 *  the hub knows as ended or whose kept state the hub calls current - except a kept conflict, since "Fix conflicts"
 *  needs the pull request itself (a fork is not fixable), as `agent-platform pr show` does. A kept end of a link the hub
 *  stores as open (opened again) is no merge state: such a row reads once, like one without a kept state. Never for one
 *  of an unknown state either: the hub has no row of it to answer with. Nor for an end that arrived after the stored
 *  state (`PullWatch.live`): its list is read again instead. */
export const readsByItself = (ended: Ended | null, kept: PullWatch | null, stored: Stored | null = null): boolean =>
  ended === null &&
  stored?.state !== 'unknown' &&
  !(stored !== null && kept?.live === true) &&
  (kept === null || !kept.current || kept.state === 'conflict' || (stored?.state === 'open' && !isLive(kept)));

/** How a link ended as `displayOf` takes it, null while the hub knows of no end: the stored state decides wherever the
 *  hub sends one - `ended` with its reason, so a merge state kept from before (a conflict) never shows for a merged one,
 *  and any other state also over an outcome a device reported before the pull request was opened again -, the outcome
 *  only without one. The time is the outcome's, so it is named only for that same end. */
export function endedOf(link: Pick<PullLink, 'outcome' | 'outcomeAt' | 'state' | 'stateReason'>): Ended | null {
  if (link.state === undefined) return link.outcome === null ? null : { outcome: link.outcome, at: link.outcomeAt };
  if (link.state !== 'ended') return null;
  // an ended state always names how it ended, `merged` or `closed` (`isLinkRow`)
  const outcome = link.stateReason as PullOutcome;
  return { outcome, at: outcome === link.outcome ? link.outcomeAt : null };
}

/** Whether "Fix conflicts" is offered (module comment). */
export const canFix = (display: PullDisplay, writer: boolean): boolean =>
  writer && display.kind === 'found' && display.conflict === 'conflict' && !display.fork;

/** `aria-current` of a workgroup level in the pull-request view: `page` for the shown workgroup. */
export const levelCurrent = (id: string, shown: string): 'page' | undefined => (id === shown ? 'page' : undefined);
