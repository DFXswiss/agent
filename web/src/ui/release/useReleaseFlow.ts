// What the release section of the pull request's page (`ReleaseSection.tsx`) and the page the approval is given on
// (`ReleaseSign.tsx`) know and do of the one-step release (ADR-1821): the person's approval keys, the workgroup's target,
// its newest proposal and the approval as the hub counted it, read when the page opens and on "Read again"; the overview
// (`useReleaseOverview`); and the gesture with its delivery. A signed approval the hub has not taken yet, the keys passed
// over and the checks the person confirmed live in the memory of the page alone, never in the address.
import { useCallback, useEffect, useMemo, useState } from 'react';
import { CeremonyCancelled } from '../../core/account/ceremony';
import { findTarget } from '../../core/deploy/targets';
import { mergeErrorReason } from '../../core/merges/api';
import { isLive } from '../../core/merges/model';
import {
  type ApprovalKey,
  type ApprovalKeys as Keys,
  loadApprovalKeys,
  REQUIRED_KEYS,
} from '../../core/release/approvalKeys';
import {
  covers,
  type ExceptedCheck,
  type Exception,
  liftable,
  loadOverview,
  lockOf,
  ownOffer,
} from '../../core/release/overview';
import {
  type ApprovalRequest,
  type CanaryFacts,
  counted,
  findProposal,
  isReleasePull,
  isReleaseTarget,
  listApprovals,
  loadReleasePull,
  type OwnAct,
  type Proposal,
  renewable,
  send,
  type SendFailed,
  sign,
  type Signed,
  UNDELIVERED,
} from '../../core/release/releaseApproval';
import { sealRelease } from '../../core/release/releaseOwn';
import { sealReview } from '../../core/release/releaseReview';
import { HubError } from '../../core/net/signedFetch';
import { RequestError, requestErrorCode } from '../../core/requests/client';
import { useFreshReload } from '../hooks/useFreshReload';
import { useStore } from '../hooks/useStore';
import { useOwnAccount } from '../personacts/useOwnAccount';
import { useProof } from '../personacts/useProof';
import { useAppEnv } from '../shell/context';
import { useCanary } from './CanaryStep';
import { type ReleaseRead, useReleaseGrant } from './ReleaseCard';
import { type OverviewState, useReleaseOverview } from './ReleaseOverview';

/** How often the page reads an ordered release again until its merge ended: the person does nothing more. */
export const FOLLOW_MS = 5_000;

/** The list page the approval is given on, and the key of its steps in the address (`ReleaseSign.tsx`). */
export const SIGN_PAGE = 'release-sign';
export const STEP_KEY = 'step';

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
  'no_device',
  UNDELIVERED,
];

/** How often the offer is read again while the hub does not know the person's right on GitHub yet. */
export const RIGHT_MS = 15_000;

/** The release pull request `staging` -> `main` as the hub's reader names it, with whether it is open; undefined until
 *  known, null for any other pull request and on failure, which `code` names. */
export function useReleasePull(
  org: string,
  repo: string,
  number: number,
  on: boolean,
): ReleaseRead & { readonly release: { readonly open: boolean } | null | undefined } {
  const { app } = useAppEnv();
  const [found, setFound] = useState<{
    readonly release: { readonly open: boolean } | null;
    readonly code: string | null;
  } | null>(null);
  const [round, setRound] = useState(0);
  useEffect(() => {
    if (!on) return undefined;
    let live = true;
    loadReleasePull(app.tasks, org, repo, number).then(
      (pull) => live && setFound({ release: isReleasePull(pull) ? { open: pull.state === 'open' } : null, code: null }),
      (error: unknown) => live && setFound({ release: null, code: requestErrorCode(error) }),
    );
    return () => {
      live = false;
    };
  }, [app, org, repo, number, on, round]);
  const reload = useCallback(() => {
    setFound(null);
    setRound((before) => before + 1);
  }, []);
  const known = on ? found : null;
  return { release: known?.release, code: known?.code ?? null, reload };
}

/** What the person may do with a release: the platform's own way (`granted`), and the merge with their own account. */
export interface Rights {
  /** The person holds a live merge grant of the platform. */
  readonly granted: boolean;
  /** The person connected a GitHub account of their own; false while unknown. */
  readonly connected: boolean;
}

/** The refusals the hub's own jobs lift. */
const WAITING: readonly string[] = ['right_unread', 'account_unknown', 'facts_missing'];

/** Whether the person may use the release action of the workgroup: with a live merge grant of the platform (`granted`),
 *  or, where the page asks for it (`own`), because the hub offers them their own act (ADR-3726), also once it was taken;
 *  a merge only with a GitHub account of their own. Null while unknown; a failed read says no, with its code. While the
 *  hub has not read the person's right on GitHub or not worked out the offer, it is read again every `RIGHT_MS`. */
export function useReleaseRight(
  wg: string,
  number: number,
  on: boolean,
  own: boolean,
): ReleaseRead & {
  readonly held: boolean | null;
  readonly rights: Rights;
  /** GitHub did not confirm the connected account as the person's, so the rollout stays closed to them. */
  readonly unproven: boolean;
} {
  const { app } = useAppEnv();
  const grant = useReleaseGrant(wg, on);
  // a failed read of the grant is said as such
  const asks = own && grant.held === false && grant.code === null;
  const account = useOwnAccount(on);
  const [found, setFound] = useState<{
    readonly held: boolean;
    /** The act is written with the person's own account. */
    readonly merges: boolean;
    readonly code: string | null;
    readonly waits?: boolean;
    readonly unproven?: boolean;
  } | null>(null);
  const [round, setRound] = useState(0);
  useEffect(() => {
    if (!asks) return undefined;
    let live = true;
    loadOverview(app.tasks, wg, number, 1).then(
      (overview) => {
        const refusal = overview.own === null ? 'none' : overview.own.refusal;
        const held = refusal === null || refusal === 'request_ordered';
        const waits = refusal !== null && WAITING.includes(refusal);
        const unproven = refusal === 'account_unconfirmed';
        if (live) setFound({ held, merges: overview.own?.act === 'merge', code: null, waits, unproven });
      },
      (error: unknown) => {
        // a failed read ends no wait: the next one may answer
        const code = requestErrorCode(error);
        if (live) setFound((before) => ({ held: false, merges: false, code, waits: before?.waits === true }));
      },
    );
    return () => {
      live = false;
    };
  }, [app, wg, number, asks, round]);
  const waits = asks && found?.waits === true;
  useEffect(() => {
    if (!waits) return undefined;
    const timer = setInterval(() => setRound((before) => before + 1), RIGHT_MS);
    return () => clearInterval(timer);
  }, [waits]);
  const { reload: again } = grant;
  const reload = useCallback(() => {
    setFound(null);
    setRound((before) => before + 1);
    again();
  }, [again]);
  // the rollout of a release merged on GitHub takes an account GitHub confirmed (ADR-3819); without one the person
  // connected themselves there is nothing to ask GitHub
  const place = useMemo(() => ({ wg }), [wg]);
  const connected = account?.connected === true;
  const unproven = useProof(asks && connected && found?.unproven === true, place, reload);
  if (!asks) return { ...grant, rights: { granted: grant.held === true, connected }, unproven, reload };
  const held = found?.held === true && found.merges ? (account?.connected ?? null) : (found?.held ?? null);
  return { held, code: found?.code ?? null, rights: { granted: false, connected }, unproven, reload };
}

/** What the page knows of the request it offers. */
export type View =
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

export type ReadyView = Extract<View, { kind: 'ready' }>;

/** Whether a failed send may have reached the hub (a lost or malformed answer, an outage): then the hub's own state
 *  decides, and the kept approval is sent again unchanged. A refusal of the hub (a 4xx) is definite. */
const unclear = (cause: unknown): boolean =>
  !(cause instanceof HubError) || cause.status >= 500 || cause.code === 'unavailable';

export type Notice =
  | { readonly kind: 'done' | 'unsealed' | 'cancelled' | 'unclear' }
  | { readonly kind: 'error'; readonly code: string; readonly reason: string | null };

/** What decides the click of a shown request: `state` and `count` are the hub's as it answered them (a request it voided
 *  counts 0, ADR-1821 section 6), and `lock` the one reason that locks an open one, or one that may be approved again
 *  (`renews`, section 7), the same way (`lockOf`): what the page sees itself
 *  - a closed pull request, a request past its not-after, another head -, then the hub's own; it never relabels the
 *  hub's state or count. `exceptable` is the way past open checks with the approval itself; `own` the person's own act
 *  where that way is closed to them (`ownOffer`): after it nothing is locked. A release merged on GitHub takes it also
 *  after a merge of the hub that ended without merging. */
export function gateOf(
  { proposal, approval }: ReadyView,
  overview: OverviewState['overview'],
  exception: Exception | null,
  open: boolean,
  rights: Rights,
) {
  const { head, base } = proposal.request;
  const state = approval?.state ?? 'open';
  const count = approval?.count ?? 0;
  const merge = approval?.mergeRequest ?? null;
  const ended = merge !== null && !isLive(merge) && merge.state !== 'merged';
  const renews = renewable(approval) || (ended && overview?.own?.act === 'rollout');
  const asks = state === 'open' || renews;
  const lock = !asks ? null : lockOf({ open, expired: proposal.expired, head, base, overview, exception });
  // open with enough counting approvals but no merge order (a withdrawn key allowlisted again): the hub orders only
  // with a new approval, so nothing more is asked of anyone here - only a fresh proposal of the device can be released
  const stalled = state === 'open' && count >= REQUIRED_KEYS;
  const wanted = asks && !stalled;
  const { expired } = proposal;
  const own = wanted ? ownOffer({ open, expired, head, base, overview, lock, ...rights }) : null;
  // only for a person who may except them, while nothing but the open checks holds the release (or they confirmed them)
  const exceptable = own === null && wanted && liftable(overview, lock);
  return { state, count, lock, stalled, wanted, renews, exceptable, own };
}

/** The release was ordered and its merge has not ended. */
const underWay = (view: View): boolean =>
  view.kind === 'ready' &&
  view.approval?.state === 'ordered' &&
  (view.approval.mergeRequest === null || isLive(view.approval.mergeRequest));

/** The release of pull request `number` in one workgroup as the page shows it, and what the person may do; `load`: how
 *  its overview is read (`useReleaseOverview`). */
export function useReleaseFlow(org: string, wg: string, number: number, load = loadOverview) {
  const { app, credentials, origin } = useAppEnv();
  // the key the person chose on the page of all their keys: read and offered before the others
  const chosen = useStore((state) => state.approvalKey.chosen, app.store);
  const [view, setView] = useState<View>({ kind: 'loading' });
  const [attempt, setAttempt] = useState(0);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<Notice | null>(null);
  const state = useReleaseOverview(wg, number, load);
  const { reload } = state;
  const [exception, setException] = useState<Exception | null>(null);
  const reread = useCallback(() => {
    setView({ kind: 'loading' });
    setAttempt((value) => value + 1);
    reload();
  }, [reload]);
  // reads again with the page as it stands: the key area keeps its own notice
  const refresh = useCallback(() => setAttempt((value) => value + 1), []);
  useEffect(() => {
    let live = true;
    // no approval is given while the page reads (`reread` takes the button away), so no answer is older than one
    const settle = (next: View) => live && setView(next);
    const read = async (): Promise<View> => {
      const request = (method: string, target: string, options?: { body: unknown }) =>
        app.tasks.client.request(method, target, options);
      const keys = await loadApprovalKeys(request, chosen);
      if (keys.keys.length < REQUIRED_KEYS) return { kind: 'keys' };
      const target = await findTarget(app.tasks, org, wg, isReleaseTarget);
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
  }, [app, org, wg, number, attempt, chosen]);
  // an ordered release is followed by itself until its merge ended; a failed read keeps what the page shows
  useFreshReload(
    app.store,
    () => {
      if (!underWay(view)) return;
      listApprovals(app.tasks, wg, number).then(
        ({ requests }) =>
          setView((now) => {
            if (now !== view || now.kind !== 'ready') return now;
            const approval = requests.find((item) => item.requestId === now.proposal.request.requestId);
            return approval === undefined ? now : { ...now, approval };
          }),
        () => undefined,
      );
    },
    FOLLOW_MS,
  );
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
  const follow = (ready: ReadyView, canary = ready.canary) => {
    const { requestId } = ready.proposal.request;
    if (canary !== null && !canary.created.includes(requestId)) void create(requestId);
  };

  /** Sends a kept approval; after an unclear answer the hub's own state decides what the page shows. */
  const deliver = async (ready: ReadyView, signed: Signed) => {
    let sealed = true;
    try {
      const approval = await send(
        app.tasks,
        signed,
        (made) => (made.own === undefined ? sealReview(app.tasks, made) : sealRelease(app.tasks, made)),
        () => {
          sealed = false;
        },
      );
      setKept(null);
      setView({ ...ready, approval });
      // only the approval that orders the merge gives the GitHub approval: before it nothing is missing
      setNotice({ kind: sealed || approval.state !== 'ordered' ? 'done' : 'unsealed' });
      follow(ready);
    } catch (caught) {
      const failed = caught as SendFailed;
      const cause = failed.failure;
      // no central executor is online for the person's own merge: the signed approval waits for one
      const reason = cause instanceof RequestError ? cause.code : mergeErrorReason(cause);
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
        // other checks are open than the person confirmed: they look at them again
        if (reason === 'exception_mismatch') {
          setException(null);
          reload();
        }
        // more is open than the page showed, or another account writes: it reads what holds now, and the person decides
        if (reason === 'conditions_changed' || reason === 'account_changed') reload();
        setNotice({ kind: 'error', code: requestErrorCode(cause), reason });
        return;
      }
      setKept(failed.signed);
      setNotice({ kind: 'unclear' });
      try {
        const { requests, canary } = await listApprovals(app.tasks, wg, number);
        const approval = requests.find((item) => item.requestId === ready.proposal.request.requestId) ?? null;
        setView({ ...ready, approval, canary });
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

  /** The checks the person confirmed, each as they saw it: `shown`, the ones named beside the button they pressed, or
   *  those of the step that lists more; nothing while nothing but a green head is approved. The hub asks that they name
   *  every open check, none in a worse state now, and takes one that passed since. */
  const excepted = (shown: Exception | null): { readonly exception?: readonly ExceptedCheck[] } => {
    const { overview } = state;
    const given = shown ?? exception;
    return given !== null && overview !== null && covers(given, overview) ? { exception: given.checks } : {};
  };

  const give = async (ready: ReadyView, key: ApprovalKey, own: OwnAct | null, shown: Exception | null) => {
    setBusy(true);
    setNotice(null);
    try {
      const signed = await sign(app.tasks, credentials, {
        wg,
        proposal: ready.proposal,
        key,
        rpId: ready.rpId,
        origin,
        ...(own === null ? excepted(shown) : { own }),
      });
      await deliver(ready, signed);
    } catch (caught) {
      if (caught instanceof CeremonyCancelled) setNotice({ kind: 'cancelled' });
      else setNotice({ kind: 'error', code: requestErrorCode(caught), reason: mergeErrorReason(caught) });
    } finally {
      setBusy(false);
    }
  };

  const resend = async (ready: ReadyView, signed: Signed, shown: Exception | null) => {
    setBusy(true);
    setNotice(null);
    // the exception is no part of the signed bytes: checks confirmed since the first send go along
    await deliver(ready, signed.own === undefined ? { ...signed, ...excepted(shown) } : signed);
    setBusy(false);
  };

  return {
    view,
    state,
    busy,
    notice,
    exception,
    setException,
    attempt,
    reread,
    refresh,
    takeKeys,
    chosen,
    passed,
    /** The approval kept for the shown request, null for none. */
    kept:
      kept !== null && view.kind === 'ready' && kept.proposal.request.requestId === view.proposal.request.requestId
        ? kept
        : null,
    canary: { made, create: (requestId: string) => void create(requestId) },
    /** `shown`: the open checks the page names beside the button, null for none. */
    give: (ready: ReadyView, key: ApprovalKey, own: OwnAct | null, shown: Exception | null) =>
      void give(ready, key, own, shown),
    resend: (ready: ReadyView, signed: Signed, shown: Exception | null) => void resend(ready, signed, shown),
    /** Sets a key aside: the person's next one is offered. */
    passOver: (key: ApprovalKey) => {
      setNotice(null);
      passOver(key.credentialId);
    },
  };
}

export type ReleaseFlow = ReturnType<typeof useReleaseFlow>;
