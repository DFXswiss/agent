// What a pull-request row shows and offers (KOR-48, ADR-084 sections 2 and 3), from the link and the status a device
// read (`status.ts`):
//
// - a link the hub knows as merged or closed (its `outcome`, contracts/changes/PR-LINKS.md) shows that state with the
//   hub's time and the pull request's address (`ended`): the browser never asks a device about it by itself. A device
//   read shows instead only while it runs ("Check again") or when it found the pull request merged or closed as
//   well; an earlier read that still saw it open, or a failed one, never hides the hub's outcome;
// - a link with a merge state the platform keeps (`watch`, ADR-608) shows that state at once (`kept`, with the hub's
//   `current`) until a device read answers, which then replaces it (a failed read leaves it, with the failure's code);
//   a kept state that changes after the answer (`pr_watch`, a reloaded list) shows again (`superseded`); the row never
//   waits for a device
//   (contracts/changes/PR-LIST-OPEN.md). It reads by itself only a link whose kept state the hub does not call current,
//   one without a kept state, and a kept conflict (`readsByItself`);
// - the state: `open`, `draft`, `merged` or `closed` (a merged pull request is closed at GitHub; it shows "merged");
// - for an open or draft pull request the conflict state: `conflict` (GitHub's `mergeable: false` – alone; a draft
//   reports `mergeable_state: "draft"` even with a conflict, so `mergeable_state` is never used), `checking`
//   (`mergeable: null`, never shown as "no conflict") or `clean` (`mergeable: true`); closed and merged pull requests
//   show their state only;
// - a fork: the head branch lives in another repository (`head_repo` differs, or GitHub names none) – "Fix conflicts" is
//   not available there (not supported, ADR-084 section 4);
// - the link to GitHub: the device's `url` when it is https, else the pull request's address built from the repository
//   and number (https only, never a link the session could choose);
// - who opened it: the GitHub login of the account that opened the pull request (`opened_by`, ADR-113) – the person's
//   own account or a company account – null when the device did not name one;
// - `canFix`: only for a conflict of a pull request in the same repository and only for a user who may write prompts
//   to the task (`task:write`);
// - the migration check of an open or draft pull request (HOT-54, ADR-386 section 2, ADR-504 section 6) when the device
//   sent one: blocked ("not mergeable") with the findings and the number or ID each file has to take, else its new
//   migrations (a late one with the ID it applies after), and the other pull requests that take one of its numbers or
//   IDs as a hint; null for a closed or merged one and without a check.
import { httpsUrl } from '../operations/view';
import { FIRST_MIGRATION_ID, type MigrationCheck, type PullCode } from './checks';
import type { PullOutcome, PullWatch } from '../store/slices/pulls';
import type { PullStatus } from './state';
import { type PullRef, pullUrl } from './address';

/** The outcome the hub serves on a link (`PullLink.outcome`, `outcomeAt`). */
export interface Ended {
  readonly outcome: PullOutcome;
  readonly at: string;
}

export type PullDisplay =
  | { readonly kind: 'unchecked' }
  | { readonly kind: 'ended'; readonly state: PullOutcome; readonly at: string; readonly url: string }
  | {
      readonly kind: 'kept';
      readonly state: 'open' | 'merged' | 'closed';
      readonly conflict: 'conflict' | 'checking' | 'clean' | null;
      /** The hub's `watch.current`: false while a device reads the pull request again in the background. */
      readonly current: boolean;
      readonly at: string;
      readonly url: string;
      /** The code of a device read that failed; the kept state stays shown. */
      readonly failed: string | null;
      /** A device read runs (in the background, or "Check again"): the row says it is being read. */
      readonly reading: boolean;
    }
  | { readonly kind: 'checking' }
  | { readonly kind: 'failed'; readonly code: string }
  | { readonly kind: 'missing'; readonly code: PullCode }
  | {
      readonly kind: 'found';
      readonly state: 'open' | 'draft' | 'merged' | 'closed';
      readonly conflict: 'conflict' | 'checking' | 'clean' | null;
      readonly fork: boolean;
      readonly title: string;
      readonly headRef: string;
      readonly url: string;
      readonly openedBy: string | null;
      readonly migrations: MigrationCheck | null;
    };

/** A device read that runs, or that found the pull request merged or closed: it shows over the hub's outcome. */
const readsEnd = (status: PullStatus | null): boolean =>
  status?.status === 'checking' ||
  (status?.status === 'ready' && status.state.found && (status.state.merged || status.state.state === 'closed'));

/** The display of the state the platform keeps (`watch`): `merged`/`closed` as such, any other state as an open pull
 *  request with that conflict state. */
function keptOf(ref: PullRef, watch: PullWatch, status: PullStatus | null): PullDisplay {
  const ended = watch.state === 'merged' || watch.state === 'closed';
  return {
    kind: 'kept',
    state: ended ? (watch.state as 'merged' | 'closed') : 'open',
    conflict: ended ? null : (watch.state as 'conflict' | 'checking' | 'clean'),
    current: watch.current,
    at: watch.checkedAt,
    url: pullUrl(ref),
    failed: status?.status === 'failed' ? status.code : null,
    reading: status?.status === 'checking',
  };
}

/** The display of a pull request from its status, or from the hub's outcome or kept state (module comment). */
export function displayOf(
  ref: PullRef,
  status: PullStatus | null,
  ended: Ended | null = null,
  kept: PullWatch | null = null,
): PullDisplay {
  if (ended !== null && !readsEnd(status))
    return { kind: 'ended', state: ended.outcome, at: ended.at, url: pullUrl(ref) };
  // the kept state shows until a device read answered, stays when the read failed, and shows again when it changed
  // after the answer (`superseded`): the list never waits for a device, and a newer kept state wins (PR-LIST-OPEN); a
  // link the hub knows as ended shows a running read as such ("Check again"), never its last kept state
  if (ended === null && kept !== null && (status?.status !== 'ready' || status.superseded === true))
    return keptOf(ref, kept, status);
  if (status === null) return { kind: 'unchecked' };
  if (status.status === 'checking') return { kind: 'checking' };
  if (status.status === 'failed') return { kind: 'failed', code: status.code };
  const read = status.state;
  if (!read.found) return { kind: 'missing', code: read.code };
  const state = read.merged ? 'merged' : read.state === 'closed' ? 'closed' : read.draft ? 'draft' : 'open';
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
    url: httpsUrl(read.url) ?? pullUrl(ref),
    openedBy: read.opened_by ?? null,
    migrations: live ? (read.migrations ?? null) : null,
  };
}

/** The state a row names: the pull request's state when it is known (read or from the hub), else the display's kind. */
export const stateOf = (display: PullDisplay): string =>
  display.kind === 'found' || display.kind === 'ended' || display.kind === 'kept' ? display.state : display.kind;

/** Whether a row reads its pull request through a device by itself (`ui/pulls/hooks.ts` `usePull`): never for a link
 *  the hub knows as ended or whose kept state the hub calls current - except a kept conflict, since "Fix conflicts"
 *  needs the pull request itself (a fork is not fixable), as `agent-platform pr show` does. */
export const readsByItself = (ended: Ended | null, kept: PullWatch | null): boolean =>
  ended === null && (kept === null || !kept.current || kept.state === 'conflict');

/** The outcome of a link as `displayOf` takes it, null while the hub knows none (`outcomeAt` is set with it). */
export const endedOf = (link: {
  readonly outcome: PullOutcome | null;
  readonly outcomeAt: string | null;
}): Ended | null => (link.outcome === null ? null : { outcome: link.outcome, at: link.outcomeAt! });

/** A migration number or ID as the files spell it: four digits for a number, fourteen for an ID (ADR-504). */
export const migrationNumber = (version: number): string =>
  String(version).padStart(version >= FIRST_MIGRATION_ID ? 14 : 4, '0');

/** Whether a version is a migration ID (ADR-504), not a number. */
export const isMigrationId = (version: number | null): boolean => version !== null && version >= FIRST_MIGRATION_ID;

/** Whether "Fix conflicts" is offered (module comment). */
export const canFix = (display: PullDisplay, writer: boolean): boolean =>
  writer && display.kind === 'found' && display.conflict === 'conflict' && !display.fork;

/** `aria-current` of a workgroup level in the pull-request view: `page` for the shown workgroup. */
export const levelCurrent = (id: string, shown: string): 'page' | undefined => (id === shown ? 'page' : undefined);
