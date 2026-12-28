// The one release action on the page of the release pull request of DFXswiss/agent (ADR-1821 section 4, on ADR-849's
// mailbox; `core/release/releaseApproval.ts`). Shown once per workgroup where the person holds a live release grant of
// `dfxswiss/agent` into `main` (`useReleaseGrant`, `opensReleaseFlow`), only while the hub serves merge requests and only
// for the pull request `staging` -> `main` of DFXswiss/agent (once closed, its requests show invalid). No task has to
// link the pull request, because the release automation opens it without one: the hub names the workgroups of the
// person's grants (`granted`, from `ReleaseReviews.tsx`), beside those that link it (`hits`). The page shows the first
// ten, those of a grant before the others, once the hub answered for the grants; "Show all" leads to the list of every one (`…/all?list=release`).
//
// - The keys: the first ten, the passkeys the person signs in with, then the dedicated keys they created; the key the
//   person chose in the full list is read and offered before all others (`first`). No usable key: why, and the way to
//   create a dedicated one, inline (`ApprovalKeys`), nothing else; no other page.
// - Then the workgroup's deploy target `agent-core/agent-hub`, the newest proposal its device signed for exactly this
//   pull request (opened with the reader key, the device's signature checked, the text parsed strictly as
//   `dfx-agent-release-v1`), every line of it, the compare `base...head`, and the approval as the hub counted it
//   (`GET release-approvals`). A request the hub voided in the background (a replaced head, base or tree, a closed pull
//   request, its expiry; ADR-1821 section 6) is shown void with the hub's reason and takes no approval, without a
//   write to find it out; so is an expired one the hub has not voided yet. The device's next proposal is a new
//   request, shown without an approval.
// - One button: the gesture of one of those keys that has not approved this request, over exactly the shown text; the
//   signature goes to the device's mailbox and to the hub, which verifies it again. The
//   valid approval is the merge order: the card then says that the hub merges now, with the
//   merge request's state. There is no second round for a request, with one exception (section 7): when its merge
//   request was refused for want of the GitHub approval or because the head did not pass the merge assessment, the
//   person fixes the named cause and approves the same request again with one gesture ("Approve again") while it is
//   valid, under the same locks and with its own exception. While the person has more than one key, either button names
//   the one it asks for (kind and fingerprint), and "Use another key" is offered while there is another one to approve
//   with. The page never signs by itself, and a sign-in is never an approval. Before the click the section shows what
//   the release brings, and a locked button names the one reason that holds it (`ReleaseOverview.tsx`,
//   `core/release/overview.ts`, ADR-1821 section 12); the missing GitHub approval locks nothing, since the approval
//   gives it. The page never says that a key is allowlisted, since nobody here confirms it; a key the hub refused as
//   not allowlisted gives way to the person's next key.
// - An ordered request stays approved, whatever its key's state or the count is later: its sentence follows the merge
//   request (merging, merged, ended without a merge), or says that the hub will not merge with an approval that counts
//   no more.
// - Once the hub stored the person's approval, the page creates the canary task of the release (`CanaryStep.tsx`,
//   section 13), a step of its own that never touches the approval; before the approval it warns when the person has
//   no model access the canary could run on.
// - Once a request is ordered, the steps of its rollout as the target reports them (`RolloutSteps`, section 11).
import { type ReactNode, useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { CeremonyCancelled } from '../../core/account/ceremony';
import { listTargets } from '../../core/deploy/targets';
import { mergeErrorReason } from '../../core/merges/api';
import { isLive, reasonKey, reasonValues } from '../../core/merges/model';
import { requestErrorCode } from '../../core/requests/client';
import {
  type ApprovalKey,
  type ApprovalKeys as Keys,
  loadApprovalKeys,
  releaseKeysPath,
  REQUIRED_KEYS,
} from '../../core/release/approvalKeys';
import {
  againKey,
  type ApprovalRequest,
  type CanaryFacts,
  counted,
  findProposal,
  isReleasePull,
  listApprovals,
  loadReleasePull,
  type Proposal,
  releaseTarget,
  renewable,
  send,
  type SendFailed,
  sign,
  type Signed,
  UNDELIVERED,
  unusedKeys,
} from '../../core/release/releaseApproval';
import {
  CHECK_LOCKS,
  covers,
  type ExceptedCheck,
  type Exception,
  EXCEPTION_REASONS,
  lockOf,
  openChecks,
} from '../../core/release/overview';
import { type GithubApproval, sealReview } from '../../core/release/releaseReview';
import { HubError } from '../../core/net/signedFetch';
import { RELEASE_REPOSITORY } from '../../core/release/releaseText';
import { type DeepLinkHit, deepLinkPath } from '../../core/pulls/deeplink';
import type { PullRef } from '../../core/pulls/address';
import { mergeRequestsOn } from '../../core/work/features';
import { CARD_SECTION, CARD_TITLE } from '../calm/Card';
import { Disclosure } from '../calm/Disclosure';
import { Overview, OVERVIEW_LIMIT, OverviewList } from '../calm/Overview';
import { StateLabel } from '../calm/StateLabel';
import { TimeLabel } from '../calm/TimeLabel';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import type { RowProps } from '../lists/WindowedList';
import { PersonName } from '../merges/parts';
import { BUTTON as KIT_BUTTON, PRIMARY as KIT_PRIMARY } from '../screens/members/ActionDialog';
import { useAppEnv } from '../shell/context';
import { ApprovalKeys, QUIET } from './ApprovalKeys';
import { CanaryStep, useCanary } from './CanaryStep';
import { useReleaseGrant } from './ReleaseCard';
import {
  LockedApproval,
  type OverviewState,
  ReleaseOverview,
  RequiredChecks,
  useReleaseOverview,
} from './ReleaseOverview';
import type { GrantPlace } from './ReleaseReviews';
import { RolloutSteps } from './RolloutSteps';
import '../../core/i18n/lazy/merge';
import '../../core/i18n/lazy/release';

const BUTTON = `${KIT_BUTTON} self-start disabled:opacity-50`;
const PRIMARY = `${KIT_PRIMARY} self-start disabled:opacity-50`;
const TERM = 'text-xs font-medium text-gray-600';
const LINK =
  'self-start text-sm text-blue-800 underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700';
/** The reasons of the hub's refusals of an approval that have words of their own. */
const REASONS = [
  'no_grant',
  'proposal_unknown',
  'proposal_mismatch',
  'expired',
  'stale_head',
  'stale_base',
  'stale_tree',
  'key_used',
  'request_void',
  'not_open',
  // the refusals of #1830 beyond the first draft of the route
  'key_not_allowlisted',
  'target_untrusted',
  'trust_unavailable',
  'facts_missing',
  'request_ordered',
  'frozen',
  'duplicate',
  UNDELIVERED,
  // a reason of the hub's answer, not a refusal: a stored approval whose key was retired no longer counts
  'key_retired',
];
/** The reasons with a sentence of their own under `release.lock.*`: what locks the approval before the click, and the
 *  hub's refusals with the same reasons (ADR-1821 section 12). */
const LOCKS: readonly string[] = [
  'overview_unread',
  'overview_missing',
  'checks_unread',
  ...CHECK_LOCKS,
  'checks_unclear',
  'exception_mismatch',
  ...EXCEPTION_REASONS,
  'draft',
  'not_mergeable',
  'github_unclear',
  'github_behind',
  'github_blocked',
  'changes_requested',
  'migrations',
  'release_reviews',
  'release_head',
  'fork',
  'merge_method',
  'release_blocked',
  // the workgroup's own merge constraints, as the hub's merge executor judges them
  'merge_criteria',
  'branch_protected',
  'merge_verdicts_unread',
  'separate_duties_unread',
  'facts_unread',
  'checks_not_green',
];
/** The reasons why a stored approval no longer counts: the hub refuses the merge request of an ordered release then. */
const LAPSED: readonly string[] = ['key_not_allowlisted', 'key_retired'];
/** Those whose refusal says that a signed approval is kept, which a lock before the click has not: other words. */
const LOCK_FIRST = ['facts_missing', 'frozen'];
/** The hub's refusals that clear up by themselves (its trust readable again, its facts read, merges unfrozen, the
 *  entry in the mailbox): the signed approval is kept and sent again with the same bytes, never signed anew. */
const PASSING: readonly string[] = [
  'trust_unavailable',
  'facts_missing',
  'facts_unread',
  'frozen',
  'overview_missing',
  'checks_unread',
  'checks_running',
  'github_rules_unread',
  UNDELIVERED,
];

/** What the sub-page of the pull request (`…/all`) lists, by its address: with `?list=release` every workgroup of the
 *  release action, else every link. */
export const LIST_KEY = 'list';
export const RELEASE_LIST = 'release';

/** One workgroup of the release action. */
export interface ReleasePlace {
  readonly org: string;
  readonly wg: string;
  readonly repo: string;
  readonly number: number;
}

export const releasePlaceKey = (item: ReleasePlace): string => `${item.org} ${item.wg}`;

/** The workgroups of the release action, each once: first those the hub names for a grant of the person, then the
 *  others that link the pull request; none while the hub serves no merge requests or for another repository. None
 *  either until the hub answered for the grants (`granted` null): a linked workgroup shown before would ask for its
 *  grant and then give its place to one the hub names. */
export function useReleasePlaces(
  pull: PullRef,
  hits: readonly DeepLinkHit[],
  granted: readonly GrantPlace[] | null,
): readonly ReleasePlace[] {
  const { app } = useAppEnv();
  const on = useStore(mergeRequestsOn, app.store);
  return useMemo(() => {
    if (!on || granted === null || pull.repo.toLowerCase() !== RELEASE_REPOSITORY.toLowerCase()) return [];
    const all = [...granted, ...hits.map(({ org, link }): GrantPlace => ({ org, wg: link.wg }))];
    const places = all.map(({ org, wg }): ReleasePlace => ({ org, wg, repo: pull.repo, number: pull.number }));
    return [...new Map(places.map((place) => [releasePlaceKey(place), place])).values()];
  }, [on, pull, hits, granted]);
}

/** The release action once per workgroup of `useReleasePlaces`: the first `OVERVIEW_LIMIT`, so the page asks for no
 *  more grants than these, then "Show all" to the list of every one, without a number: the hub names no total of them
 *  (module comment). */
export function ReleaseSections({
  pull,
  hits,
  granted,
}: {
  readonly pull: PullRef;
  readonly hits: readonly DeepLinkHit[];
  readonly granted: readonly GrantPlace[] | null;
}) {
  const { t } = useI18n();
  const places = useReleasePlaces(pull, hits, granted);
  if (places.length === 0) return null;
  return (
    <Overview
      more={places.length > OVERVIEW_LIMIT}
      allTo={`${deepLinkPath(pull)}/all`}
      filters={{ [LIST_KEY]: RELEASE_LIST }}
      testId="release.places.overview"
    >
      <OverviewList
        items={places}
        getKey={releasePlaceKey}
        Row={ReleasePlaceRow}
        label={t('release.title')}
        framed={false}
        testId="release.places"
      />
    </Overview>
  );
}

/** The release action of one workgroup, as a row of either list. */
export function ReleasePlaceRow({ item }: RowProps<ReleasePlace>) {
  return <ReleaseSection {...item} />;
}

/** The release pull request `staging` -> `main` as the hub's reader names it, with whether it is open; null until
 *  known, for any other pull request and on failure. */
function useReleasePull(org: string, repo: string, number: number, on: boolean): { readonly open: boolean } | null {
  const { app } = useAppEnv();
  const [found, setFound] = useState<{ readonly open: boolean } | null>(null);
  useEffect(() => {
    if (!on) return undefined;
    let live = true;
    loadReleasePull(app.tasks, org, repo, number).then(
      (pull) => live && setFound(isReleasePull(pull) ? { open: pull.state === 'open' } : null),
      () => live && setFound(null),
    );
    return () => {
      live = false;
    };
  }, [app, org, repo, number, on]);
  return on ? found : null;
}

function ReleaseSection({
  org,
  wg,
  repo,
  number,
}: {
  readonly org: string;
  readonly wg: string;
  readonly repo: string;
  readonly number: number;
}) {
  const { t } = useI18n();
  const held = useReleaseGrant(wg, true);
  const release = useReleasePull(org, repo, number, held);
  if (release === null) return null;
  return (
    <section
      className={CARD_SECTION}
      aria-label={t('release.approve.title')}
      data-testid="release.approve"
      data-wg={wg}
    >
      <h2 className={CARD_TITLE}>{t('release.approve.title')}</h2>
      <p className="m-0 text-sm font-medium text-amber-900" data-testid="release.approve.warning">
        {t('release.approve.warning')}
      </p>
      <Flow org={org} wg={wg} number={number} open={release.open} />
    </section>
  );
}

type View =
  | { readonly kind: 'loading' }
  | { readonly kind: 'failed'; readonly code: string }
  | { readonly kind: 'keys' }
  | { readonly kind: 'no_target' }
  | { readonly kind: 'none'; readonly cut: boolean }
  | { readonly kind: 'refused'; readonly reason: string }
  | {
      readonly kind: 'ready';
      readonly keys: readonly ApprovalKey[];
      readonly rpId: string;
      readonly proposal: Proposal;
      readonly approval: ApprovalRequest | null;
      /** What the hub says of the canary tasks; null from an older hub. */
      readonly canary: CanaryFacts | null;
    };

/** Whether a failed send may have reached the hub (a lost or malformed answer, an outage): then the hub's own state
 *  decides, and the kept approval is sent again unchanged. A refusal of the hub (a 4xx) is definite. */
const unclear = (cause: unknown): boolean =>
  !(cause instanceof HubError) || cause.status >= 500 || cause.code === 'unavailable';

type Notice =
  | { readonly kind: 'done' | 'unsealed' | 'cancelled' | 'unclear' }
  | { readonly kind: 'error'; readonly code: string; readonly reason: string | null };

/** What decides the click of a shown request: `state` and `count` are the hub's as it answered them (a request it voided
 *  counts 0, ADR-1821 section 6), and `lock` the one reason that locks an open one, or one that may be approved again
 *  (`renews`, section 7), the same way (`lockOf`): what the page sees itself
 *  - a closed pull request, a request past its not-after, another head -, then the hub's own; it never relabels the
 *  hub's state or count. */
function gateOf(
  { proposal, approval }: Extract<View, { kind: 'ready' }>,
  overview: OverviewState['overview'],
  exception: Exception | null,
  open: boolean,
) {
  const { head, base } = proposal.request;
  const state = approval?.state ?? 'open';
  const count = approval?.count ?? 0;
  const renews = renewable(approval);
  const asks = state === 'open' || renews;
  const lock = !asks ? null : lockOf({ open, expired: proposal.expired, head, base, overview, exception });
  // open with enough counting approvals but no merge order (a withdrawn key allowlisted again): the hub orders only
  // with a new approval, so nothing more is asked of anyone here - only a fresh proposal of the device can be released
  const stalled = state === 'open' && count >= REQUIRED_KEYS;
  const wanted = asks && !stalled;
  // the box only for a person who may tick it, while nothing but the open checks holds the release (or it is ticked)
  const exceptable = wanted && overview?.exception?.reason === null && (lock === null || CHECK_LOCKS.includes(lock));
  return { state, count, lock, stalled, wanted, renews, exceptable };
}

/** The views that say in words what is missing before anything can be approved. */
const LOCKED_VIEWS: readonly string[] = ['keys', 'no_target', 'none', 'refused'];

function Flow({
  org,
  wg,
  number,
  open,
}: {
  readonly org: string;
  readonly wg: string;
  readonly number: number;
  /** Whether the pull request is open: a closed one's requests are shown invalid and take no approval. */
  readonly open: boolean;
}) {
  const { app, credentials, origin } = useAppEnv();
  const { t } = useI18n();
  const chosen = useStore((state) => state.approvalKey.chosen, app.store);
  const [view, setView] = useState<View>({ kind: 'loading' });
  const [attempt, setAttempt] = useState(0);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<Notice | null>(null);
  const state = useReleaseOverview(wg, number);
  const { reload } = state;
  const [exception, setException] = useState<Exception | null>(null);
  const reread = useCallback(() => {
    setView({ kind: 'loading' });
    setAttempt((value) => value + 1);
    reload();
  }, [reload]);
  // reads again with the page as it stands: the key area keeps its own notice
  const refresh = useCallback(() => setAttempt((value) => value + 1), []);
  // how many approvals this page saw stored: a read that began before the last one knows nothing of it
  const stored = useRef(0);
  const show = useCallback((next: View) => {
    stored.current += 1;
    setView(next);
  }, []);
  useEffect(() => {
    let live = true;
    const before = stored.current;
    const settle = (next: View) => {
      if (!live) return;
      if (before === stored.current) setView(next);
      else refresh();
    };
    const read = async (): Promise<View> => {
      const request = (method: string, target: string, options?: { body: unknown }) =>
        app.tasks.client.request(method, target, options);
      const keys = await loadApprovalKeys(request, chosen);
      if (keys.keys.length < REQUIRED_KEYS) return { kind: 'keys' };
      const target = releaseTarget(await listTargets(app.tasks, org, wg));
      if (target === null) return { kind: 'no_target' };
      const finding = await findProposal(app.tasks, target, number);
      if (finding.kind === 'none') return { kind: 'none', cut: finding.cut };
      if (finding.kind === 'refused') return { kind: 'refused', reason: finding.reason };
      const { proposal } = finding;
      const { requests, canary } = await listApprovals(app.tasks, wg, number);
      const approval = requests.find((item) => item.requestId === proposal.request.requestId) ?? null;
      return { kind: 'ready', keys: keys.keys, rpId: keys.rpId, proposal, approval, canary };
    };
    read().then(settle, (caught: unknown) => settle({ kind: 'failed', code: requestErrorCode(caught) }));
    return () => {
      live = false;
    };
  }, [app, org, wg, number, attempt, refresh, chosen]);
  // the key block reports the keys after every read: a usable key opens the approval
  const takeKeys = useCallback(
    ({ keys }: Keys) => {
      if (keys.length >= REQUIRED_KEYS) reread();
    },
    [reread],
  );

  // the keys passed over (credential IDs), the latest last: refused by the hub as not allowlisted, or set aside by the
  // person with "Use another key"; the person's next key is offered before them
  const [passed, setPassed] = useState<readonly string[]>([]);
  const passOver = useCallback((id: string) => setPassed((list) => [...list.filter((item) => item !== id), id]), []);

  // the approval signed by the person's gesture and not yet taken by the hub: kept in memory, sent again unchanged
  const [kept, setKept] = useState<Signed | null>(null);

  const { made, create } = useCanary(org, wg);
  /** The approval is stored: the canary task follows by itself, unless the request has one or the hub takes none. */
  const follow = (ready: Extract<View, { kind: 'ready' }>, canary = ready.canary) => {
    const { requestId } = ready.proposal.request;
    if (canary !== null && !canary.created.includes(requestId)) void create(requestId);
  };

  /** Sends a kept approval; after an unclear answer the hub's own state decides what the page shows. */
  const deliver = async (ready: Extract<View, { kind: 'ready' }>, signed: Signed) => {
    let sealed = true;
    try {
      const approval = await send(
        app.tasks,
        signed,
        (made) => sealReview(app.tasks, made),
        () => {
          sealed = false;
        },
      );
      setKept(null);
      show({ ...ready, approval });
      // only the approval that orders the merge gives the GitHub approval: before it nothing is missing
      setNotice({ kind: sealed || approval.state !== 'ordered' ? 'done' : 'unsealed' });
      follow(ready);
    } catch (caught) {
      const failed = caught as SendFailed;
      const cause = failed.failure;
      const reason = mergeErrorReason(cause);
      if (reason !== null && PASSING.includes(reason)) {
        // a refusal that clears up by itself: the same approval waits for "Send again" with the same bytes - no new
        // gesture; after `signature_undelivered` it posts the same entry to the mailbox first
        setKept(failed.signed);
        setNotice({ kind: 'error', code: requestErrorCode(cause), reason });
        return;
      }
      if (!unclear(cause)) {
        // the hub refused: the same bytes would be refused again
        setKept(null);
        const { credentialId } = failed.signed.key;
        if (reason === 'key_not_allowlisted') passOver(credentialId);
        setNotice({ kind: 'error', code: requestErrorCode(cause), reason });
        return;
      }
      setKept(failed.signed);
      setNotice({ kind: 'unclear' });
      try {
        const { requests, canary } = await listApprovals(app.tasks, wg, number);
        const approval = requests.find((item) => item.requestId === ready.proposal.request.requestId) ?? null;
        show({ ...ready, approval, canary });
        if (counted(failed.signed, approval)) {
          setKept(null);
          setNotice({ kind: 'done' });
          follow(ready, canary);
        }
      } catch {
        // the hub's state is unknown as well: the kept approval waits for "Send again"
      }
    }
  };

  /** The open checks, all of them ticked by the person; nothing while nothing but a green head is approved. */
  const excepted = (): { readonly exception?: readonly ExceptedCheck[] } => {
    const { overview } = state;
    return overview !== null && covers(exception, overview) ? { exception: openChecks(overview) } : {};
  };

  const give = async (ready: Extract<View, { kind: 'ready' }>, key: ApprovalKey) => {
    setBusy(true);
    setNotice(null);
    try {
      const signed = await sign(app.tasks, credentials, {
        wg,
        proposal: ready.proposal,
        key,
        rpId: ready.rpId,
        origin,
        ...excepted(),
      });
      await deliver(ready, signed);
    } catch (caught) {
      if (caught instanceof CeremonyCancelled) setNotice({ kind: 'cancelled' });
      else setNotice({ kind: 'error', code: requestErrorCode(caught), reason: mergeErrorReason(caught) });
    } finally {
      setBusy(false);
    }
  };

  const resend = async (ready: Extract<View, { kind: 'ready' }>, signed: Signed) => {
    setBusy(true);
    setNotice(null);
    // the exception is no part of the signed bytes: a box ticked since the first send goes along
    await deliver(ready, { ...signed, ...excepted() });
    setBusy(false);
  };

  const exceptable = view.kind === 'ready' && gateOf(view, state.overview, exception, open).exceptable;
  return (
    <div className="flex min-w-0 flex-col gap-4" data-testid="release.approve.flow" data-view={view.kind}>
      <ReleaseOverview
        state={state}
        confirm={exceptable ? { exception, disabled: busy, onTick: setException } : null}
      />
      {view.kind === 'loading' && (
        <p role="status" className="m-0 text-sm text-gray-600" data-testid="release.approve.loading">
          {t('release.approve.loading')}
        </p>
      )}
      {view.kind === 'failed' && (
        <div role="alert" className="flex flex-col gap-2" data-testid="release.approve.failed" data-code={view.code}>
          <p className="m-0 text-sm text-red-800">{t('release.approve.failed')}</p>
          <button type="button" className={BUTTON} onClick={reread} data-testid="release.approve.retry">
            {t('release.approve.retry')}
          </button>
        </div>
      )}
      {view.kind === 'keys' && <ApprovalKeys allTo={releaseKeysPath(org, wg)} onKeys={takeKeys} />}
      {view.kind === 'no_target' && (
        <p className="m-0 text-sm text-gray-700" data-testid="release.approve.no_target">
          {t('release.approve.no_target')}
        </p>
      )}
      {view.kind === 'none' && (
        <p className="m-0 text-sm text-gray-700" data-testid="release.approve.none" data-cut={String(view.cut)}>
          {t(view.cut ? 'release.approve.cut' : 'release.approve.none')}
        </p>
      )}
      {view.kind === 'refused' && (
        <p className="m-0 text-sm text-red-800" data-testid="release.approve.refused" data-reason={view.reason}>
          {t('release.approve.refused')}
        </p>
      )}
      {view.kind === 'ready' && (
        <Ready
          org={org}
          open={open}
          view={view}
          state={state}
          exception={exception}
          busy={busy}
          passed={passed}
          kept={kept !== null && kept.proposal.request.requestId === view.proposal.request.requestId ? kept : null}
          canary={
            <CanaryStep
              requestId={view.proposal.request.requestId}
              facts={view.canary}
              approval={view.approval}
              wanted={gateOf(view, state.overview, exception, open).wanted}
              expired={view.proposal.expired}
              made={made}
              onCreate={() => void create(view.proposal.request.requestId)}
            />
          }
          onApprove={(key) => void give(view, key)}
          onPassOver={(key) => {
            setNotice(null);
            passOver(key.credentialId);
          }}
          onResend={(signed) => void resend(view, signed)}
        />
      )}
      {LOCKED_VIEWS.includes(view.kind) && <LockedApproval code={view.kind} />}
      {notice !== null && <NoticeLine notice={notice} />}
      <RolloutSteps
        org={org}
        wg={wg}
        number={number}
        refresh={`${attempt} ${view.kind === 'ready' ? (view.approval?.state ?? '') : ''}`}
      />
      {view.kind !== 'loading' && view.kind !== 'failed' && view.kind !== 'keys' && (
        // the keys stay in reach: their operator details, and a dedicated key for a person who wants one
        <Disclosure summary={t('release.keys.title')} testId="release.approve.keys">
          <ApprovalKeys allTo={releaseKeysPath(org, wg)} onAdded={refresh} />
        </Disclosure>
      )}
      {view.kind !== 'loading' && view.kind !== 'failed' && view.kind !== 'keys' && (
        <button type="button" className={BUTTON} onClick={reread} disabled={busy} data-testid="release.approve.reload">
          {t('release.approve.reload')}
        </button>
      )}
    </div>
  );
}

/** The words of a reason the hub names: the approval's own, the merge executor's (`merge.reason.*`), else "another
 *  reason" with the code. */
function ReasonWords({ code }: { readonly code: string }) {
  const { t } = useI18n();
  if (REASONS.includes(code)) return <>{t(`release.approve.reason.${code}`)}</>;
  if (LOCKS.includes(code)) return <>{t(`release.lock.${code}`)}</>;
  const key = reasonKey(code);
  return <>{key === 'merge.reason.other' ? t('release.approve.reason.other', { code }) : t(key, reasonValues(code))}</>;
}

function NoticeLine({ notice }: { readonly notice: Notice }) {
  const { t, error } = useI18n();
  if (notice.kind !== 'error') {
    return (
      <p
        role="status"
        className="m-0 text-sm text-gray-800"
        data-testid="release.approve.notice"
        data-kind={notice.kind}
      >
        {t(`release.approve.${notice.kind}`)}
      </p>
    );
  }
  const { reason, code } = notice;
  const words =
    reason !== null
      ? REASONS.includes(reason)
        ? t(`release.approve.reason.${reason}`)
        : LOCKS.includes(reason)
          ? t(`release.lock.${reason}`)
          : t('release.approve.reason.other', { code: reason })
      : error(code).title;
  return (
    <div
      role="alert"
      className="flex flex-col gap-1 text-sm text-red-800"
      data-testid="release.approve.notice"
      data-kind="error"
      data-code={code}
      data-reason={reason ?? ''}
    >
      <p className="m-0">{t('release.approve.error')}</p>
      <p className="m-0">{words}</p>
    </div>
  );
}

/** One line of the release text: its field and value. */
type Line = Proposal['request']['lines'][number];

const lineKey = ([field]: Line): string => field;

function LineRow({ item: [field, value] }: RowProps<Line>) {
  return (
    <div
      className="flex min-w-0 flex-wrap items-baseline gap-x-4 font-mono text-xs"
      data-testid="release.approve.line"
      data-field={field}
    >
      <span className="text-gray-600">{field}</span>
      <span className="min-w-0 [overflow-wrap:anywhere]">{value}</span>
    </div>
  );
}

/** One approval the hub stored, with the organization its person belongs to. */
type Given = ApprovalRequest['approvals'][number] & { readonly org: string };

const approvalKey = (item: Given): string => item.fingerprint;

function ApprovalRow({ item }: RowProps<Given>) {
  const { t } = useI18n();
  return (
    <div className="flex min-w-0 flex-wrap gap-x-2 text-xs text-gray-700" data-testid="release.approve.approval">
      <PersonName org={item.org} id={item.personId} testId="release.approve.approval.person" />
      <span className="font-mono [overflow-wrap:anywhere]">
        {t('release.approve.signed', { fingerprint: item.fingerprint })}
      </span>
      <TimeLabel at={Date.parse(item.at)} testId="release.approve.approval.at" />
    </div>
  );
}

/** The GitHub approval of the ordered release (ADR-1821 section 7): waiting, given with its time, or not given with
 *  what the person does; without a request for one the person approves at GitHub. */
function GithubLine({
  found,
  pull,
  shown,
  merged,
}: {
  readonly found: GithubApproval | null;
  readonly pull: number;
  /** The reason the card shows already: never the same sentence twice. */
  readonly shown: string | null;
  readonly merged: boolean;
}) {
  const { t } = useI18n();
  const state = found?.state ?? 'none';
  const byHand = !merged && (state === 'none' || state === 'refused');
  return (
    <div className="flex min-w-0 flex-col gap-1" data-testid="release.approve.github" data-state={state}>
      <p className="m-0 flex flex-wrap gap-x-2 text-sm text-gray-800">
        <span>{t(`release.approve.github.${state}`)}</span>
        {state === 'given' && <TimeLabel at={Date.parse(found!.at!)} testId="release.approve.github.at" />}
      </p>
      {byHand && found !== null && found.reason !== shown && (
        <p
          className="m-0 text-sm text-amber-900"
          data-testid="release.approve.github.reason"
          data-reason={found.reason}
        >
          <ReasonWords code={found.reason!} />
        </p>
      )}
      {byHand && (
        <a
          className={LINK}
          href={`https://github.com/${RELEASE_REPOSITORY}/pull/${pull}`}
          target="_blank"
          rel="noopener noreferrer"
          data-testid="release.approve.github.open"
        >
          {t('release.approve.github.open')}
        </a>
      )}
    </div>
  );
}

function Ready({
  org,
  open,
  view,
  state: read,
  exception,
  busy,
  passed,
  kept,
  canary,
  onApprove,
  onPassOver,
  onResend,
}: {
  readonly org: string;
  readonly open: boolean;
  readonly view: Extract<View, { kind: 'ready' }>;
  /** What the hub holds of the release (`ReleaseOverview.tsx`). */
  readonly state: OverviewState;
  readonly exception: Exception | null;
  readonly busy: boolean;
  readonly passed: readonly string[];
  readonly kept: Signed | null;
  /** The canary task of the release, right above the approval's button (`CanaryStep`). */
  readonly canary: ReactNode;
  readonly onApprove: (key: ApprovalKey) => void;
  readonly onPassOver: (key: ApprovalKey) => void;
  readonly onResend: (signed: Signed) => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const chosen = useStore((state) => state.approvalKey.chosen, app.store);
  const { proposal, approval, keys } = view;
  const { request } = proposal;
  const { overview } = read;
  const { state, count, lock, stalled, wanted, renews } = gateOf(view, overview, exception, open);
  const merge = approval?.mergeRequest ?? null;
  const ended = state === 'ordered' && merge !== null && !isLive(merge);
  // an ordered request was approved, whatever happened to its key since: its sentence follows the merge request, and
  // once that ended only the merge request's own reason is shown, not that a key no longer counts. While it is live
  // and the approval counts no more, the sentence says so: the hub refuses that merge, it never "merges now"
  const named = approval?.reason ?? null;
  const lapsed = state === 'ordered' && !ended && named !== null && LAPSED.includes(named);
  const settled = renews ? 'refused' : merge?.state === 'merged' ? 'merged' : 'unmerged';
  const told = lapsed ? 'lapsed' : ended ? settled : state;
  const reason = ended && named !== merge.reason ? null : named;
  const offered = state === 'open' && wanted && lock === null;
  // the merge was refused for a cause a person can fix: the same request takes one more approval, with a key not passed
  // over yet, else the one passed over longest ago (a view that is ready has `REQUIRED_KEYS` keys at least)
  const byPassed = (list: readonly ApprovalKey[]) =>
    [...list].sort((a, b) => passed.indexOf(a.credentialId) - passed.indexOf(b.credentialId));
  const fresh = keys.filter((key) => !passed.includes(key.credentialId));
  const again = renews && lock === null ? (againKey(fresh, approval!, chosen) ?? byPassed(keys)[0]!) : null;
  // the key to approve with: one not passed over yet, else the one passed over longest ago (an operator may have
  // allowlisted a refused one since)
  const usable = byPassed(unusedKeys(keys, approval));
  const next = usable[0];
  // the key either button asks for: named below it, and to a screen reader with it, while the person has more than one
  // key, with the way to another one while there is another to approve with
  const asked = again ?? (offered ? next : undefined);
  const another = (again !== null ? keys : usable).length > 1;
  const nameId = useId();
  const describedBy = keys.length > 1 ? nameId : undefined;
  // the approvals the hub stored for this request (at most the hub's bound): one row each of the shared list
  const given = (approval?.approvals ?? []).map((item): Given => ({ ...item, org }));
  return (
    <>
      <div className="flex min-w-0 flex-col gap-2">
        <span className={TERM}>{t('release.approve.text')}</span>
        <div className="min-w-0" data-testid="release.approve.text" data-request={request.requestId}>
          <OverviewList
            items={request.lines}
            getKey={lineKey}
            Row={LineRow}
            label={t('release.approve.text')}
            limit={request.lines.length}
            testId="release.approve.lines"
          />
        </div>
        <a
          className={LINK}
          href={`https://github.com/${RELEASE_REPOSITORY}/compare/${request.base}...${request.head}`}
          target="_blank"
          rel="noopener noreferrer"
          data-testid="release.approve.compare"
        >
          {t('release.approve.compare')}
        </a>
      </div>
      <div
        className="flex min-w-0 flex-col gap-2"
        data-testid="release.approve.count"
        data-count={count}
        data-state={state}
      >
        <StateLabel
          label={t(state === 'ordered' || count >= REQUIRED_KEYS ? 'release.approve.given' : 'release.approve.missing')}
          ring={state === 'ordered' ? 'done' : state === 'void' ? 'cancel' : 'wait'}
          code={state}
          wrap
        />
        <p className="m-0 text-sm text-gray-800" data-testid="release.approve.state">
          {t(stalled ? 'release.approve.state.stalled' : `release.approve.state.${told}`)}
        </p>
        {reason !== null && (
          <p className="m-0 text-sm text-amber-900" data-testid="release.approve.reason" data-reason={reason}>
            <ReasonWords code={reason} />
          </p>
        )}
        {lock !== null && (
          <p className="m-0 text-sm text-amber-900" data-testid="release.approve.withheld" data-reason={lock}>
            {LOCK_FIRST.includes(lock) ? t(`release.lock.${lock}`) : <ReasonWords code={lock} />}
          </p>
        )}
        {state === 'ordered' && !(lapsed && merge === null) && (
          <p className="m-0 text-sm text-gray-800" data-testid="release.approve.merge" data-state={merge?.state ?? ''}>
            {merge === null
              ? t('release.approve.merge.waiting')
              : t('release.approve.merge', { state: t(`merge.state.${merge.state}`) })}
          </p>
        )}
        {state === 'ordered' && (merge === null || isLive(merge) || approval!.githubApproval !== null) && (
          <GithubLine
            found={approval!.githubApproval}
            pull={request.pull}
            shown={reason}
            merged={merge?.state === 'merged'}
          />
        )}
        {given.length > 0 && (
          <OverviewList
            items={given}
            getKey={approvalKey}
            Row={ApprovalRow}
            label={t('release.approve.approvals')}
            limit={given.length}
            framed={false}
            testId="release.approve.approvals"
          />
        )}
      </div>
      {canary}
      {lock === 'github_requires_checks' && <RequiredChecks names={overview?.exception?.checks ?? []} />}
      {wanted && lock !== null && <LockedApproval code={lock} />}
      {kept !== null && (offered || again !== null) && (
        // the kept approval: sent again with the same bytes, no new gesture
        <button
          type="button"
          className={PRIMARY}
          disabled={busy}
          onClick={() => onResend(kept)}
          data-testid="release.approve.resend"
          data-credential={kept.key.credentialId}
        >
          {busy ? t('release.approve.working') : t('release.approve.resend')}
        </button>
      )}
      {kept === null && again !== null && (
        <button
          type="button"
          className={PRIMARY}
          disabled={busy}
          onClick={() => onApprove(again)}
          aria-describedby={describedBy}
          data-testid="release.approve.again"
          data-credential={again.credentialId}
        >
          {busy ? t('release.approve.working') : t('release.approve.again')}
        </button>
      )}
      {kept === null && offered && next !== undefined && (
        <button
          type="button"
          className={PRIMARY}
          disabled={busy}
          onClick={() => onApprove(next)}
          aria-describedby={describedBy}
          data-testid="release.approve.give"
          data-credential={next.credentialId}
        >
          {busy ? t('release.approve.working') : t('release.approve.give')}
        </button>
      )}
      {kept === null && asked !== undefined && keys.length > 1 && (
        // which of the person's keys the button asks for, by its fingerprint as on every page, and the way to another
        <div className="flex min-w-0 flex-wrap items-center gap-x-4 text-sm text-gray-700">
          <span id={nameId} className="min-w-0" data-testid="release.approve.key">
            {t(`release.keys.item.${asked.kind}`)}{' '}
            <code className="font-mono text-xs [overflow-wrap:anywhere]">{asked.fingerprint}</code>
          </span>
          {another && (
            <button
              type="button"
              className={QUIET}
              disabled={busy}
              onClick={() => onPassOver(asked)}
              data-testid="release.approve.other_key"
            >
              {t('release.approve.other_key')}
            </button>
          )}
        </div>
      )}
    </>
  );
}
