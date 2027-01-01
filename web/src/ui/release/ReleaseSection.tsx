// The release section on the page of the release pull request of DFXswiss/agent (ADR-1821 section 4, on ADR-849's
// mailbox; `core/release/releaseApproval.ts`). Shown once per workgroup where the person holds a live release grant of
// `dfxswiss/agent` into `main` (`useReleaseGrant`, `opensReleaseFlow`), only while the hub serves merge requests and only
// for the pull request `staging` -> `main` of DFXswiss/agent (once closed, its requests show invalid). No task has to
// link the pull request, because the release automation opens it without one: the hub names the workgroups of the
// person's grants (`granted`, from `ReleaseReviews.tsx`) and the one of the person's own act (`own`), and names none for
// a pull request that is no release. A task that links it adds no workgroup: without a grant or an own act nobody
// approves there, so its row would stay empty. The page shows the first ten once the hub answered for the grants; "Show
// all" leads to the list of every one (`…/all?list=release`).
//
// - It is an overview: of every list the first ten entries and one link with the total. Nothing is confirmed or signed
//   here, since a person confirms only what they saw as a whole: the release text (its thirteen lines), the open checks
//   an admin releases in spite of and the approval's button stand on the page of the approval (`ReleaseSign.tsx`), each
//   list on a page or a step of its own.
// - The keys: the first ten, the passkeys the person signs in with, then the dedicated keys they created, with the link to
//   the page of all; the key the person chose there is read before all others. No usable key: why, and the way to create
//   a dedicated one, inline (`ApprovalKeys`), nothing else.
// - Then what the release brings (`ReleaseOverview.tsx`), the newest proposal the workgroup's deploy target
//   `agent-core/agent-hub` signed for exactly this pull request, the compare `base...head`, and the approval as the hub
//   counted it (`GET release-approvals`, `RequestState`). A request the hub voided in the background (a replaced head,
//   base or tree, a closed pull request, its expiry; ADR-1821 section 6) is shown void with the hub's reason and takes no
//   approval; so is an expired one the hub has not voided yet. The device's next proposal is a new request, shown without
//   an approval. A locked button names the one reason that holds the approval (`core/release/overview.ts`, section 12);
//   where only open checks hold it and the person may except them, no button is locked: one leads on with their number.
//   The missing GitHub approval locks nothing, since the platform's App gives it with the approval; no GitHub account of
//   the person is needed (section 7).
// - An ordered request stays approved, whatever its key's state or the count is later: its sentence follows the merge
//   request (merging, merged, ended without a merge), or says that the hub will not merge with an approval that counts
//   no more. A refused one whose cause a person fixed may be approved again (section 7), on the same page.
// - The canary task of the release (`CanaryStep.tsx`, section 13): before the approval a warning when the person has no
//   model access the canary could run on; a missing one is created here as well.
// - Once a request is ordered, its merge, read again by itself until it ended (`useReleaseFlow`), and the steps of its
//   rollout as the target reports them (`RolloutSteps`, section 11): the person does nothing more.
import { useMemo } from 'react';
import { Link } from 'react-router-dom';
import { releaseKeysPath } from '../../core/release/approvalKeys';
import type { PullRef } from '../../core/pulls/address';
import { deepLinkPath, LIST_KEY } from '../../core/pulls/deeplink';
import { addressWith } from '../../core/calm/query';
import { conditionsTotal } from '../../core/release/overview';
import { RELEASE_REPOSITORY } from '../../core/release/releaseText';
import type { GrantPlace } from '../../core/release/reviews';
import { mergeRequestsOn } from '../../core/work/features';
import { CARD_SECTION, CARD_TITLE } from '../calm/Card';
import { Disclosure } from '../calm/Disclosure';
import { Overview, OVERVIEW_LIMIT, OverviewList } from '../calm/Overview';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import type { RowAttributes, RowProps } from '../lists/WindowedList';
import { pullListPath } from '../merges/place';
import { FirstConditions, Unproven } from '../personacts/words';
import { BUTTON as KIT_BUTTON, PRIMARY as KIT_PRIMARY } from '../screens/members/ActionDialog';
import { useAppEnv } from '../shell/context';
import { ApprovalKeys } from './ApprovalKeys';
import { CanaryStep } from './CanaryStep';
import { LockedApproval, OpenChecks, ReleaseOverview, RequiredChecks, useDespite } from './ReleaseOverview';
import type { Granted } from './ReleaseReviews';
import {
  approvalKey,
  ApprovalRow,
  CompareLink,
  givenOf,
  LineRow,
  lineKey,
  NoRequest,
  NO_REQUEST,
  OwnAct,
  RequestState,
  TERM,
} from './ReleaseState';
import { RolloutSteps } from './RolloutSteps';
import {
  gateOf,
  type ReadyView,
  type ReleaseFlow,
  type Rights,
  SIGN_PAGE,
  STEP_KEY,
  useReleaseFlow,
  useReleasePull,
  useReleaseRight,
} from './useReleaseFlow';
import '../../core/i18n/lazy/merge';
import '../../core/i18n/lazy/release';

const BUTTON = `${KIT_BUTTON} self-start disabled:opacity-50`;

/** The lists of the release on the sub-page of the pull request (`…/all`, `LIST_KEY`): every workgroup of the release
 *  action, and every organization with its reviews. */
export const RELEASE_LIST = 'release';
export const REVIEWS_LIST = 'reviews';

/** One workgroup of the release action. */
export interface ReleasePlace {
  readonly org: string;
  readonly wg: string;
  readonly repo: string;
  readonly number: number;
  /** The workgroup of the production target: the person's own act (ADR-3726) opens the action as well. */
  readonly own?: boolean;
}

export const releasePlaceKey = (item: ReleasePlace): string => `${item.org} ${item.wg}`;

/** The workgroups of the release action, each once: first the one the release is approved in, where the hub names it
 *  to the person (`own`), then those the hub names for a grant of the person; none while the hub serves no merge
 *  requests or for another repository. None either until the hub answered for the grants (`granted` null), so no row
 *  gives its place to another. */
export function useReleasePlaces(
  pull: PullRef,
  granted: readonly GrantPlace[] | null,
  own: readonly GrantPlace[],
): readonly ReleasePlace[] {
  const { app } = useAppEnv();
  const on = useStore(mergeRequestsOn, app.store);
  return useMemo(() => {
    if (!on || granted === null || pull.repo.toLowerCase() !== RELEASE_REPOSITORY.toLowerCase()) return [];
    const { repo, number } = pull;
    const places = new Map<string, ReleasePlace>();
    for (const { org, wg } of own) places.set(`${org} ${wg}`, { org, wg, repo, number, own: true });
    for (const { org, wg } of granted)
      if (!places.has(`${org} ${wg}`)) places.set(`${org} ${wg}`, { org, wg, repo, number });
    return [...places.values()];
  }, [on, pull, granted, own]);
}

/** A row without its action (its right is still read, or GitHub refuses the person's own act) takes no space. */
const hiddenWhileEmpty = (): RowAttributes => ({ className: 'empty:hidden' });

/** The hub's total of the workgroups of the release action: that of the person's grants, null while the hub counts it
 *  anew or the workgroup of the person's own act is not one of them, because the page adds nothing up itself. */
export function placesTotal(granted: Granted, own: readonly GrantPlace[]): number | null {
  const named = new Set(granted.places.map(({ org, wg }) => `${org} ${wg}`));
  return own.every(({ org, wg }) => named.has(`${org} ${wg}`)) ? granted.total : null;
}

/** The release action once per workgroup of `useReleasePlaces`: the first `OVERVIEW_LIMIT`, so the page asks for no
 *  more grants than these, then "Show all" to the list of every one, with the total the hub names (`placesTotal`). */
export function ReleaseSections({
  pull,
  granted,
  own,
}: {
  readonly pull: PullRef;
  readonly granted: Granted | null;
  /** The workgroups a release is approved in, where the person may write (`PersonActs.tsx`). */
  readonly own: readonly GrantPlace[];
}) {
  const { t } = useI18n();
  const places = useReleasePlaces(pull, granted?.places ?? null, own);
  if (granted === null || places.length === 0) return null;
  // without a total a full first page may have more behind it
  const further =
    granted.total === null ? granted.places.length >= OVERVIEW_LIMIT : granted.total > granted.places.length;
  return (
    <Overview
      total={placesTotal(granted, own)}
      more={places.length > OVERVIEW_LIMIT || further}
      allTo={`${deepLinkPath(pull)}/all`}
      filters={{ [LIST_KEY]: RELEASE_LIST }}
      testId="release.places.overview"
    >
      <OverviewList
        items={places}
        getKey={releasePlaceKey}
        Row={ReleasePlaceRow}
        label={t('release.title')}
        rowAttributes={hiddenWhileEmpty}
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

function ReleaseSection({ org, wg, repo, number, own = false }: ReleasePlace) {
  const { t } = useI18n();
  const { held, rights, unproven } = useReleaseRight(wg, number, true, own);
  const { release } = useReleasePull(org, repo, number, held === true);
  if (unproven)
    return (
      <section className={CARD_SECTION} aria-label={t('release.approve.title')} data-testid="release.unproven">
        <h2 className={CARD_TITLE}>{t('release.approve.title')}</h2>
        <Unproven />
      </section>
    );
  if (release === undefined || release === null) return null;
  return (
    <section
      className={CARD_SECTION}
      aria-label={t('release.approve.title')}
      data-testid="release.approve"
      data-wg={wg}
    >
      <h2 className={CARD_TITLE}>{t('release.approve.title')}</h2>
      <p className="m-0 text-sm font-medium text-amber-900" data-testid="release.approve.warning">
        {t(release.open ? 'release.approve.warning' : 'release.own.warning')}
      </p>
      <Flow org={org} wg={wg} number={number} open={release.open} rights={rights} />
    </section>
  );
}

function Flow({
  org,
  wg,
  number,
  open,
  rights,
}: {
  readonly org: string;
  readonly wg: string;
  readonly number: number;
  /** Whether the pull request is open: a closed one's requests are shown invalid and take no approval. */
  readonly open: boolean;
  readonly rights: Rights;
}) {
  const { t } = useI18n();
  const flow = useReleaseFlow(org, wg, number);
  const { view, state, reread } = flow;
  const place = { pull: { repo: RELEASE_REPOSITORY, number }, org, wg };
  const signTo = pullListPath(place, SIGN_PAGE);
  const known = view.kind !== 'loading' && view.kind !== 'failed' && view.kind !== 'keys';
  return (
    <div className="flex min-w-0 flex-col gap-4" data-testid="release.approve.flow" data-view={view.kind}>
      <ReleaseOverview state={state} allTo={pullListPath(place, 'release')} />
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
      {view.kind === 'keys' && <ApprovalKeys allTo={releaseKeysPath(org, wg)} onKeys={flow.takeKeys} />}
      {(view.kind === 'no_target' || view.kind === 'none' || view.kind === 'refused') && <NoRequest view={view} />}
      {view.kind === 'ready' && <Ready org={org} open={open} rights={rights} view={view} flow={flow} signTo={signTo} />}
      {NO_REQUEST.includes(view.kind) && <LockedApproval code={view.kind} />}
      <RolloutSteps
        org={org}
        wg={wg}
        number={number}
        refresh={`${flow.attempt} ${view.kind === 'ready' ? `${view.approval?.state} ${view.approval?.mergeRequest?.state}` : ''}`}
      />
      {known && (
        // the keys stay in reach: their operator details, and a dedicated key for a person who wants one
        <Disclosure summary={t('release.keys.title')} testId="release.approve.keys">
          <ApprovalKeys allTo={releaseKeysPath(org, wg)} onAdded={flow.refresh} />
        </Disclosure>
      )}
      {known && (
        <button type="button" className={BUTTON} onClick={reread} data-testid="release.approve.reload">
          {t('release.approve.reload')}
        </button>
      )}
    </div>
  );
}

/** The request of the release as an overview: the first ten lines of its text and the first ten approvals, each with
 *  the link to all of them, its state, and the way to the page it is approved on. */
function Ready({
  org,
  open,
  rights,
  view,
  flow,
  signTo,
}: {
  readonly org: string;
  readonly open: boolean;
  readonly rights: Rights;
  readonly view: ReadyView;
  readonly flow: ReleaseFlow;
  /** The page of the approval. */
  readonly signTo: string;
}) {
  const { t } = useI18n();
  const { overview } = flow.state;
  const { request } = view.proposal;
  const gate = gateOf(view, overview, null, open, rights);
  const { lock, wanted, own } = gate;
  // the open checks are all that holds the release, and this person may release in spite of them
  const despite = gate.exceptable && lock !== null;
  const words = useDespite();
  const given = givenOf(view, org);
  return (
    <>
      <div className="flex min-w-0 flex-col gap-2">
        <span className={TERM}>{t('release.approve.text')}</span>
        <div className="min-w-0" data-testid="release.approve.text" data-request={request.requestId}>
          <Overview total={request.lines.length} allTo={signTo} testId="release.approve.first">
            <OverviewList
              items={request.lines}
              getKey={lineKey}
              Row={LineRow}
              label={t('release.approve.text')}
              testId="release.approve.lines"
            />
          </Overview>
        </div>
        <CompareLink request={request} />
      </div>
      <RequestState view={view} gate={gate}>
        {given.length > 0 && (
          <Overview
            total={given.length}
            allTo={signTo}
            filters={{ [STEP_KEY]: 'approvals' }}
            testId="release.approve.given"
          >
            <OverviewList
              items={given}
              getKey={approvalKey}
              Row={ApprovalRow}
              label={t('release.approve.approvals')}
              framed={false}
              testId="release.approve.approvals"
            />
          </Overview>
        )}
      </RequestState>
      <CanaryStep
        requestId={request.requestId}
        facts={view.canary}
        approval={view.approval}
        wanted={wanted}
        expired={view.proposal.expired}
        made={flow.canary.made}
        onCreate={() => flow.canary.create(request.requestId)}
      />
      {own !== null && (
        <OwnAct own={own}>
          <FirstConditions
            codes={own.conditions}
            total={conditionsTotal(own)}
            allTo={signTo}
            filters={{ [STEP_KEY]: 'conditions' }}
            testId="release.own.conditions"
          />
        </OwnAct>
      )}
      {own === null && lock === 'github_requires_checks' && overview !== null && (
        <RequiredChecks
          names={overview.exception?.checks ?? []}
          total={overview.totals.required}
          allTo={signTo}
          filters={{ [STEP_KEY]: 'required' }}
        />
      )}
      {wanted && own === null && lock !== null && !despite && <LockedApproval code={lock} />}
      {despite && <OpenChecks overview={overview!} allTo={addressWith(signTo, { [STEP_KEY]: 'checks' })} />}
      {wanted && (own !== null || lock === null || despite) && (
        <Link className={`${KIT_PRIMARY} self-start`} to={signTo} data-testid="release.approve.open">
          {despite
            ? words(overview!.totals.open)
            : t(
                own?.act === 'rollout'
                  ? 'release.own.open.rollout'
                  : own !== null && own.conditions.length > 0
                    ? 'release.own.open'
                    : gate.renews
                      ? 'release.approve.open.again'
                      : 'release.approve.open',
              )}
        </Link>
      )}
    </>
  );
}
