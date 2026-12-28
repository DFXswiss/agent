// The state of a release request in words, for the release section of the pull request's page and for the page the
// approval is given on (ADR-1821): whether it is approved, the hub's reason, what locks the approval, its merge request
// and the GitHub approval; the notice after a step; and the rows of its text and of its approvals.
import type { ReactNode } from 'react';
import { isLive, reasonKey, reasonValues } from '../../core/merges/model';
import { REQUIRED_KEYS } from '../../core/release/approvalKeys';
import { CHECK_LOCKS, EXCEPTION_REASONS, type OwnRelease } from '../../core/release/overview';
import { type ApprovalRequest, type Proposal, UNDELIVERED } from '../../core/release/releaseApproval';
import type { GithubApproval } from '../../core/release/releaseReview';
import { RELEASE_REPOSITORY } from '../../core/release/releaseText';
import { StateLabel } from '../calm/StateLabel';
import { TimeLabel } from '../calm/TimeLabel';
import { useI18n } from '../i18n';
import type { RowProps } from '../lists/WindowedList';
import { PersonName } from '../merges/parts';
import type { PlacePages } from '../lists/PlacePages';
import { ActingAccount, Conditions, OWN, reasonText } from '../personacts/words';
import type { gateOf, Notice, ReadyView, View } from './useReleaseFlow';
import '../../core/i18n/lazy/merge';
import '../../core/i18n/lazy/release';

export const TERM = 'text-xs font-medium text-gray-600';
export const LINK =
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
/** The locks whose refusal says that a signed approval is kept, which a lock before the click has not: other words. */
const LOCK_FIRST = ['facts_missing', 'frozen'];
/** The reasons of the person's own act (ADR-3726). */
const OF_THE_ACT: readonly string[] = OWN;
/** The words of a reason the hub names: the approval's own, the merge executor's (`merge.reason.*`), else "another
 *  reason" with the code. */
export function ReasonWords({ code }: { readonly code: string }) {
  const { t } = useI18n();
  if (REASONS.includes(code)) return <>{t(`release.approve.reason.${code}`)}</>;
  if (LOCKS.includes(code)) return <>{t(`release.lock.${code}`)}</>;
  if (OF_THE_ACT.includes(code)) return <>{reasonText(t, code)}</>;
  const key = reasonKey(code);
  return <>{key === 'merge.reason.other' ? t('release.approve.reason.other', { code }) : t(key, reasonValues(code))}</>;
}

export function NoticeLine({ notice }: { readonly notice: Notice }) {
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
          : OF_THE_ACT.includes(reason)
            ? reasonText(t, reason)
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
export type Line = Proposal['request']['lines'][number];

export const lineKey = ([field]: Line): string => field;

export function LineRow({ item: [field, value] }: RowProps<Line>) {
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
export type Given = ApprovalRequest['approvals'][number] & { readonly org: string };

/** The approvals the hub stored for the shown request. */
export const givenOf = ({ approval }: ReadyView, org: string): readonly Given[] =>
  (approval?.approvals ?? []).map((item): Given => ({ ...item, org }));

export const approvalKey = (item: Given): string => item.fingerprint;

export function ApprovalRow({ item }: RowProps<Given>) {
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

/** The views that say in words what is missing before anything can be approved. */
export const NO_REQUEST: readonly string[] = ['keys', 'no_target', 'none', 'refused'];

/** Why there is no request to approve: no target, no proposal or one the gate would refuse. */
export function NoRequest({
  view,
}: {
  readonly view: Extract<View, { readonly kind: 'no_target' | 'none' | 'refused' }>;
}) {
  const { t } = useI18n();
  if (view.kind === 'no_target')
    return (
      <p className="m-0 text-sm text-gray-700" data-testid="release.approve.no_target">
        {t('release.approve.no_target')}
      </p>
    );
  if (view.kind === 'none')
    return (
      <p className="m-0 text-sm text-gray-700" data-testid="release.approve.none" data-cut={String(view.cut)}>
        {t(view.cut ? 'release.approve.cut' : 'release.approve.none')}
      </p>
    );
  return (
    <p className="m-0 text-sm text-red-800" data-testid="release.approve.refused" data-reason={view.reason}>
      {t('release.approve.refused')}
    </p>
  );
}

/** The link to the comparison of the two commits of the request on GitHub. */
export function CompareLink({ request }: { readonly request: Proposal['request'] }) {
  const { t } = useI18n();
  return (
    <a
      className={LINK}
      href={`https://github.com/${RELEASE_REPOSITORY}/compare/${request.base}...${request.head}`}
      target="_blank"
      rel="noopener noreferrer"
      data-testid="release.approve.compare"
    >
      {t('release.approve.compare')}
    </a>
  );
}

/** The person's own act: what it does, and every condition it passes over (ADR-3726), ten at a time; `confirms`: the
 *  button of the page waits until the person opened all of them. */
export function OwnAct({
  own,
  shown,
  confirms = false,
}: {
  readonly own: OwnRelease;
  /** `usePlacePages` of the act's conditions. */
  readonly shown: PlacePages;
  readonly confirms?: boolean;
}) {
  const { t } = useI18n();
  return (
    <div className="flex min-w-0 flex-col gap-2" data-testid="release.own" data-act={own.act}>
      <p className="m-0 text-sm text-gray-800">{t(`release.own.about.${own.act}`)}</p>
      {own.act === 'merge' && <ActingAccount id={own.right.account_id} />}
      {own.conditions.includes('draft') && (
        <p className="m-0 text-sm text-gray-800" data-testid="release.own.draft">
          {t('release.own.draft')}
        </p>
      )}
      {own.act === 'merge' && own.conditions.length > 0 && (
        <>
          <Conditions shown={shown} confirms={confirms} testId="release.own.conditions" />
          <p className="m-0 text-sm text-amber-900">{t('release.own.logged')}</p>
        </>
      )}
    </div>
  );
}

/** The state of the request (module comment); `children`: what the page shows below it. */
export function RequestState({
  view,
  gate,
  children,
}: {
  readonly view: ReadyView;
  readonly gate: ReturnType<typeof gateOf>;
  readonly children?: ReactNode;
}) {
  const { t } = useI18n();
  const { approval } = view;
  const { request } = view.proposal;
  const { state, count, stalled, renews } = gate;
  // the person's own act names everything that holds the release
  // and so does the warning beside the button that releases in spite of the open checks
  const lock = gate.own === null && !gate.exceptable ? gate.lock : null;
  const byPerson = approval?.ownAct === true;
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
  return (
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
        {t(
          stalled
            ? 'release.approve.state.stalled'
            : byPerson && (told === 'ordered' || told === 'merged')
              ? `release.own.state.${told}`
              : `release.approve.state.${told}`,
        )}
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
      {state === 'ordered' && !byPerson && (merge === null || isLive(merge) || approval!.githubApproval !== null) && (
        <GithubLine
          found={approval!.githubApproval}
          pull={request.pull}
          shown={reason}
          merged={merge?.state === 'merged'}
        />
      )}
      {children}
    </div>
  );
}
