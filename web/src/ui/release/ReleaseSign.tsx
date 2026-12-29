// The page a release is approved on (ADR-1821 sections 4 and 12; `/github/:owner/:repo/pull/:number/release-sign/:org/:wg`),
// below the release section of the pull request's page (`ReleaseSection.tsx`), which shows the first ten lines of the
// text and links here. What a person signs or confirms is one whole list, alone on its page: every line of the release
// text with the approval's button above it, and as steps of the same page (`?step=`)
// - `checks`: every check that is open now, with its state (failed, missing, running), and the one button that confirms
//   them, for a head with more than ten. That confirmation lives in the memory of the page: a new head, a further open
//   check or one that got worse takes it away (`covers`).
// - `required`: the checks GitHub itself requires and that did not pass, for which no exception is possible.
// - `approvals`: every approval the hub stored for the request.
// - `conditions`: every open condition the person's own act passes over, to read; the button that waits until they saw
//   all of them stays on the page of the text, which pages through them. Without one to list it says that nothing holds
//   the release only for an open request the hub's overview locks for no reason; else what the page knows instead
//   (`Unlisted`).
//
// Up to ten open checks are named above the one button, which then says "Release anyway" with their number: pressing it is
// the confirmation, and the gesture follows. The approval carries exactly the names and states the page showed, and the hub
// logs them. Only a person who may except them gets that button.
//
// The approval needs no GitHub account of the person: the platform's App gives the review GitHub asks for and merges
// (section 7). Only where that way is closed to a person - no release grant, or a lock no exception lifts - and they
// connected a GitHub account of their own, the page offers what GitHub lets them do (ADR-3726): it lists every open
// condition (`loadSigned`) above the one button, ten at a time, and the button stays off until the person opened every page of them; it
// then says "despite open conditions"; the gesture is the explicit act, and the person's own GitHub account merges. A
// release that was merged on GitHub is rolled out with the same button.
//
// One button: the gesture of one of the person's keys (a passkey they sign in with, or a dedicated key) that has not
// approved this request, over exactly the shown text; the signature goes to the device's mailbox and to the hub, which
// verifies it again. The valid approval is the merge order. There is no second round for a request, with one exception
// (section 7): when its merge request was refused for want of the GitHub approval or because the head did not pass the
// merge assessment, the person fixes the named cause and approves the same request again with one gesture ("Approve
// again") while it is valid, under the same locks and with its own exception. While the person has more than one key,
// either button names the one it asks for (kind and fingerprint), and "Use another key" is offered while there is
// another one to approve with. The page never signs by itself, and a sign-in is never an approval. The page never says
// that a key is allowlisted, since nobody here confirms it; a key the hub refused as not allowlisted gives way to the
// person's next key. Once the hub stored the approval, the page creates the canary task of the release
// (`CanaryStep.tsx`, section 13), a step of its own that never touches the approval.
import { type ReactNode, useId } from 'react';
import { Link } from 'react-router-dom';
import { addressWith } from '../../core/calm/query';
import { type ApprovalKey } from '../../core/release/approvalKeys';
import { loadChecks, loadSigned, MOST_OPEN } from '../../core/release/confirm';
import {
  type Checks,
  type Exception,
  openChecks,
  type ReleaseCheck,
  shownException,
} from '../../core/release/overview';
import { againKey, unusedKeys } from '../../core/release/releaseApproval';
import { RELEASE_REPOSITORY } from '../../core/release/releaseText';
import { pullLabel } from '../../core/pulls/address';
import { deepLinkPath } from '../../core/pulls/deeplink';
import { mergeRequestsOn } from '../../core/work/features';
import { FullListPage } from '../calm/FullListPage';
import { useQueryParam } from '../calm/useQuery';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { useHubPages } from '../merges/pages';
import { ListState } from '../merges/parts';
import { type PullPlace, pullListPath, releasePlace, usePullPlace } from '../merges/place';
import { usePlacePages } from '../lists/PlacePages';
import { conditionAttributes, conditionKey, ConditionRow, Conditions, Unproven } from '../personacts/words';
import { BUTTON as KIT_BUTTON, PRIMARY as KIT_PRIMARY } from '../screens/members/ActionDialog';
import { useAppEnv } from '../shell/context';
import { QUIET } from './ApprovalKeys';
import { CanaryStep } from './CanaryStep';
import { checkKey, CheckRow, LockedApproval, nameKey, NameRow, OpenChecks, useDespite } from './ReleaseOverview';
import {
  approvalKey,
  ApprovalRow,
  CompareLink,
  type Given,
  givenOf,
  type Line,
  LINK,
  lineKey,
  LineRow,
  NO_REQUEST,
  NoRequest,
  NoticeLine,
  OwnAct,
  ReasonWords,
  RequestState,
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
const PRIMARY = `${KIT_PRIMARY} self-start disabled:opacity-50`;
const NONE = { pull: { repo: RELEASE_REPOSITORY, number: 0 }, org: '', wg: '' };
const NO_LINES: readonly Line[] = [];

export function ReleaseSignScreen() {
  const { place, key } = usePullPlace();
  return <Page key={key} place={releasePlace(place)} />;
}

/** The page of one release; `place` null: the address names none. Only a person with a live release grant approves; a
 *  read of the grant or of the pull request that failed is said as such, with its code and "Try again". */
function Page({ place }: { readonly place: PullPlace | null }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const on = useStore(mergeRequestsOn, app.store);
  const { pull, org, wg } = place ?? NONE;
  const asked = on && place !== null;
  const grant = useReleaseRight(wg, pull.number, asked, true);
  const { held } = grant;
  const found = useReleasePull(org, pull.repo, pull.number, held === true);
  const { release } = found;
  if (place !== null && on && held === true && release !== null && release !== undefined)
    return <Signing place={place} open={release.open} rights={grant.rights} />;
  const name = place === null ? '' : pullLabel(pull);
  const loading = held === null || (held && release === undefined);
  const failed = [grant, found].find((read) => read.code !== null);
  return (
    <FullListPage<Line>
      title={t('release.sign.title', { name })}
      back={{
        to: place === null ? '/app' : deepLinkPath(pull),
        label: t(place === null ? 'merge.history.back.app' : 'merge.history.back', { name }),
      }}
      listId="release.sign"
      items={NO_LINES}
      getKey={lineKey}
      Row={LineRow}
      testId="release.sign"
      empty={
        place === null ? (
          <p className="text-sm text-gray-700" data-testid="release.sign.invalid">
            {t('release.brings.invalid')}
          </p>
        ) : grant.unproven ? (
          <Unproven />
        ) : (
          <ListState
            on={on}
            read={
              failed === undefined
                ? { status: loading ? 'loading' : 'ready', code: null }
                : { status: 'failed', code: failed.code, reload: failed.reload }
            }
            words={{
              loading: 'release.approve.loading',
              failed: 'release.approve.failed',
              none: 'release.sign.no_grant',
            }}
            testId="release.sign"
          />
        )
      }
    />
  );
}

function Signing({
  place,
  open,
  rights,
}: {
  readonly place: PullPlace;
  readonly open: boolean;
  readonly rights: Rights;
}) {
  const { t } = useI18n();
  const flow = useReleaseFlow(place.org, place.wg, place.pull.number, loadSigned);
  const [step, setStep] = useQueryParam(STEP_KEY);
  const name = pullLabel(place.pull);
  const signTo = pullListPath(place, SIGN_PAGE);
  const { view } = flow;
  if (step === 'checks')
    return (
      <ChecksStep
        place={place}
        back={signTo}
        onConfirm={(exception) => {
          flow.setException(exception);
          setStep(null);
        }}
      />
    );
  if (step === 'required') return <RequiredStep place={place} back={signTo} />;
  const status = view.kind === 'loading' || view.kind === 'failed' ? view.kind : 'ready';
  const read = { status, code: view.kind === 'failed' ? view.code : null } as const;
  if (step === 'approvals')
    return (
      <FullListPage<Given>
        title={t('release.approve.approvals')}
        back={{ to: signTo, label: t('release.sign.back') }}
        listId="release.sign"
        items={view.kind === 'ready' ? givenOf(view, place.org) : []}
        getKey={approvalKey}
        Row={ApprovalRow}
        ready={status === 'ready'}
        testId="release.sign.approvals"
        empty={
          <ListState
            on
            read={{ ...read, reload: flow.reread }}
            words={{
              loading: 'release.approve.loading',
              failed: 'release.approve.failed',
              none: 'release.approve.missing',
            }}
            testId="release.sign.approvals"
          />
        }
      />
    );
  if (step === 'conditions') {
    // what the person's own act passes over follows from the hub's overview of the release as well
    const { overview, failed } = flow.state;
    const gate = view.kind === 'ready' && overview !== null ? gateOf(view, overview, null, open, rights) : null;
    const items = gate?.own?.conditions ?? [];
    const clear = gate !== null && gate.state === 'open' && gate.wanted && gate.lock === null;
    const waits = status === 'ready' && view.kind === 'ready' && overview === null;
    const state = waits ? ({ status: failed ? 'failed' : 'loading', code: null } as const) : read;
    return (
      <FullListPage<string>
        title={t('release.sign.conditions.title', { name })}
        back={{ to: signTo, label: t('release.sign.back') }}
        listId="release.sign"
        items={items}
        getKey={conditionKey}
        Row={ConditionRow}
        rowAttributes={conditionAttributes}
        // no "0 entries" either where the page does not know that nothing holds the release
        ready={state.status === 'ready' && (clear || items.length > 0)}
        testId="release.sign.conditions"
        empty={
          state.status === 'ready' && !clear ? (
            <Unlisted place={place} view={view} gate={gate} />
          ) : (
            <ListState
              on
              read={{ ...state, reload: flow.reread }}
              words={{
                loading: 'release.approve.loading',
                failed: 'release.approve.failed',
                none: 'release.sign.conditions.none',
              }}
              testId="release.sign.conditions"
            />
          )
        }
      />
    );
  }
  return (
    <FullListPage<Line>
      title={t('release.sign.title', { name })}
      back={{ to: deepLinkPath(place.pull), label: t('merge.history.back', { name }) }}
      listId="release.sign"
      items={view.kind === 'ready' ? view.proposal.request.lines : NO_LINES}
      getKey={lineKey}
      Row={LineRow}
      intro={<Approval place={place} open={open} rights={rights} flow={flow} signTo={signTo} />}
      ready={status === 'ready'}
      testId="release.sign"
      empty={
        <ListState
          on
          read={read}
          words={{ loading: 'release.approve.loading', failed: 'release.approve.failed', none: 'release.sign.none' }}
          testId="release.sign"
        />
      }
    />
  );
}

/** The way to the key step, which stands in the release section of the pull request. */
function KeyStep({ place }: { readonly place: PullPlace }) {
  const { t } = useI18n();
  return (
    <Link className={LINK} to={deepLinkPath(place.pull)} data-testid="release.sign.keys">
      {t('release.keys.open')}
    </Link>
  );
}

/** The step of the conditions with none to list, where that does not mean that nothing holds the release: the state of
 *  the request with the one reason that locks it (`gate`), or why no request is read, with the word that the conditions
 *  are not known then. */
function Unlisted({
  place,
  view,
  gate,
}: {
  readonly place: PullPlace;
  readonly view: ReleaseFlow['view'];
  readonly gate: ReturnType<typeof gateOf> | null;
}) {
  const { t } = useI18n();
  return (
    <div
      className="flex min-w-0 flex-col gap-2"
      role="status"
      data-testid="release.sign.conditions.unlisted"
      data-view={view.kind}
    >
      {view.kind === 'ready' && gate !== null ? (
        // no act and no exception stands on this step, so the reason itself is named
        <RequestState view={view} gate={{ ...gate, own: null, exceptable: false }} />
      ) : (
        <>
          {view.kind === 'keys' && (
            <>
              <p className="m-0 text-sm text-gray-700">{t('release.keys.none')}</p>
              <KeyStep place={place} />
            </>
          )}
          {(view.kind === 'no_target' || view.kind === 'none' || view.kind === 'refused') && <NoRequest view={view} />}
          <p className="m-0 text-sm text-gray-700" data-testid="release.sign.conditions.unread">
            {t('release.sign.conditions.unread')}
          </p>
        </>
      )}
    </div>
  );
}

/** What stands above the lines of the text: the warning, the state of the request, and the approval's button. */
function Approval({
  place,
  open,
  rights,
  flow,
  signTo,
}: {
  readonly place: PullPlace;
  readonly open: boolean;
  readonly rights: Rights;
  readonly flow: ReleaseFlow;
  readonly signTo: string;
}) {
  const { t } = useI18n();
  const { view, notice, busy, reread } = flow;
  return (
    <div className="flex min-w-0 flex-col gap-4">
      <p className="m-0 text-sm font-medium text-amber-900" data-testid="release.approve.warning">
        {t(open ? 'release.approve.warning' : 'release.own.warning')}
      </p>
      <div className="flex min-w-0 flex-col gap-4" data-testid="release.approve.flow" data-view={view.kind}>
        {view.kind === 'keys' && <KeyStep place={place} />}
        {(view.kind === 'no_target' || view.kind === 'none' || view.kind === 'refused') && <NoRequest view={view} />}
        {view.kind === 'ready' && <Ready view={view} open={open} rights={rights} flow={flow} signTo={signTo} />}
        {NO_REQUEST.includes(view.kind) && <LockedApproval code={view.kind} />}
        {notice !== null && <NoticeLine notice={notice} />}
        {view.kind === 'ready' && view.approval?.state === 'ordered' && (
          // the approval is the last step: its merge and the rollout go on here
          <RolloutSteps
            org={place.org}
            wg={place.wg}
            number={place.pull.number}
            refresh={`${flow.attempt} ${view.approval.mergeRequest?.state}`}
          />
        )}
        {view.kind !== 'loading' && (
          <button
            type="button"
            className={BUTTON}
            onClick={reread}
            disabled={busy}
            data-testid="release.approve.reload"
          >
            {t('release.approve.reload')}
          </button>
        )}
      </div>
    </div>
  );
}

function Ready({
  view,
  open,
  rights,
  flow,
  signTo,
}: {
  readonly view: ReadyView;
  readonly open: boolean;
  readonly rights: Rights;
  readonly flow: ReleaseFlow;
  readonly signTo: string;
}) {
  const { exception } = flow;
  const { overview } = flow.state;
  const { request, expired } = view.proposal;
  const gate = gateOf(view, overview, exception, open, rights);
  const { lock, wanted, own } = gate;
  const checksTo = addressWith(signTo, { [STEP_KEY]: 'checks' });
  // the open checks are all that holds the release, and this person may release in spite of them: in one step where the
  // page names every one of them, else once they confirmed the whole list
  const despite = gate.exceptable && lock !== null ? overview : null;
  const shown = despite === null ? null : shownException(despite);
  const words = useDespite();
  // the conditions of the person's own act, ten at a time
  const conditions = usePlacePages(own?.conditions ?? []);
  return (
    <>
      <div className="min-w-0" data-testid="release.approve.text" data-request={request.requestId}>
        <CompareLink request={request} />
      </div>
      <RequestState view={view} gate={gate} />
      <CanaryStep
        requestId={request.requestId}
        facts={view.canary}
        approval={view.approval}
        wanted={wanted}
        expired={expired}
        made={flow.canary.made}
        onCreate={() => flow.canary.create(request.requestId)}
      />
      {gate.exceptable && lock === null && (
        <Confirmed
          count={overview!.totals.open}
          disabled={flow.busy}
          checksTo={checksTo}
          onWithdraw={() => flow.setException(null)}
        />
      )}
      {despite !== null && <OpenChecks overview={despite} allTo={checksTo} />}
      {despite !== null && shown === null && (
        <Link className={PRIMARY} to={checksTo} data-testid="release.exception.open">
          {words(despite.totals.open)}
        </Link>
      )}
      {own !== null && (
        <OwnAct own={own}>
          <Conditions shown={conditions} testId="release.own.conditions" />
        </OwnAct>
      )}
      {wanted && own === null && lock !== null && despite === null && <LockedApproval code={lock} />}
      {/* a rollout shows no conditions: its sentence says that the release was merged already */}
      <Buttons view={view} gate={gate} flow={flow} shown={shown} unseen={own?.act === 'merge' && !conditions.all} />
    </>
  );
}

/** The open checks the person confirmed on their step, with the way back to them. */
function Confirmed({
  count,
  disabled,
  checksTo,
  onWithdraw,
}: {
  readonly count: number;
  readonly disabled: boolean;
  readonly checksTo: string;
  readonly onWithdraw: () => void;
}) {
  const { t } = useI18n();
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-4 text-sm text-red-800" data-testid="release.exception">
      <span className="min-w-0">{t('release.exception.confirmed', { count: String(count) })}</span>
      <Link className={LINK} to={checksTo} data-testid="release.exception.open">
        {t('release.exception.open', { count: String(count) })}
      </Link>
      <button
        type="button"
        className={QUIET}
        disabled={disabled}
        onClick={onWithdraw}
        data-testid="release.exception.withdraw"
      >
        {t('release.exception.withdraw')}
      </button>
    </div>
  );
}

/** The one button of the approval (module comment), and which key it asks for. */
function Buttons({
  view,
  gate,
  flow,
  shown,
  unseen,
}: {
  readonly view: ReadyView;
  readonly gate: ReturnType<typeof gateOf>;
  readonly flow: ReleaseFlow;
  /** The open checks named above the button, which it releases in spite of; null for none. */
  readonly shown: Exception | null;
  /** The person has not opened every condition of their own act yet: the button waits. */
  readonly unseen: boolean;
}) {
  const { t } = useI18n();
  const words = useDespite();
  const { approval, keys } = view;
  const { state, wanted, renews, own } = gate;
  // the person's own act passes the lock, and so does the exception for every check the page names
  const lock = own === null && shown === null ? gate.lock : null;
  const { passed, kept, busy, chosen } = flow;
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
  // what the button does with the person's own account; without it the approval's own words
  const open = own === null ? 0 : own.conditions.length;
  const named =
    own === null
      ? shown && words(flow.state.overview!.totals.open)
      : own.act === 'rollout'
        ? t('release.own.rollout')
        : open === 0
          ? t('release.own.give')
          : t('release.own.despite', { count: String(open) });
  const describedBy = keys.length > 1 ? nameId : undefined;
  return (
    <>
      {kept !== null && (offered || again !== null) && (
        // the kept approval: sent again with the same bytes, no new gesture
        <button
          type="button"
          className={PRIMARY}
          disabled={busy}
          onClick={() => flow.resend(view, kept, shown)}
          data-testid="release.approve.resend"
          data-credential={kept.key.credentialId}
        >
          {busy ? t('release.approve.working') : ((shown && named) ?? t('release.approve.resend'))}
        </button>
      )}
      {kept === null && again !== null && (
        <button
          type="button"
          className={PRIMARY}
          disabled={busy || unseen}
          onClick={() => flow.give(view, again, own, shown)}
          aria-describedby={describedBy}
          data-testid="release.approve.again"
          data-credential={again.credentialId}
        >
          {busy ? t('release.approve.working') : (named ?? t('release.approve.again'))}
        </button>
      )}
      {kept === null && offered && next !== undefined && (
        <button
          type="button"
          className={PRIMARY}
          disabled={busy || unseen}
          onClick={() => flow.give(view, next, own, shown)}
          aria-describedby={describedBy}
          data-testid="release.approve.give"
          data-credential={next.credentialId}
        >
          {busy ? t('release.approve.working') : (named ?? t('release.approve.give'))}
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
              onClick={() => flow.passOver(asked)}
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

/** The checks of the release, read when the step opens: what the person confirms is what the hub says then. */
function useChecks(place: PullPlace) {
  const { app } = useAppEnv();
  const read = useHubPages<{ readonly checks: Checks; readonly next: null }>('release', async () => ({
    checks: await loadChecks(app.tasks, place.wg, place.pull.number),
    next: null,
  }));
  return { read, found: read.pages[0]?.checks ?? null };
}

/** The state of a step whose checks are read from the hub, in place of its rows. */
function StepState({ read, testId }: { readonly read: ReturnType<typeof useChecks>['read']; readonly testId: string }) {
  return (
    <ListState
      on
      read={read}
      words={{
        loading: 'release.overview.loading',
        failed: 'release.overview.failed',
        none: 'release.sign.checks.none',
      }}
      testId={testId}
    />
  );
}

const NO_CHECKS: readonly ReleaseCheck[] = [];

function ChecksStep({
  place,
  back,
  onConfirm,
}: {
  readonly place: PullPlace;
  readonly back: string;
  readonly onConfirm: (exception: Exception) => void;
}) {
  const { t } = useI18n();
  const { read, found } = useChecks(place);
  const items = found === null ? NO_CHECKS : found.checks.filter((check) => found.open.includes(check.name));
  const reason = found?.exception?.reason ?? null;
  // every open check is on the page: a check the hub names without its state is never confirmed unseen
  const confirmable =
    found !== null && found.exception?.reason === null && items.length > 0 && items.length === found.open.length;
  const intro: ReactNode = confirmable ? (
    <button
      type="button"
      className={PRIMARY}
      onClick={() => onConfirm({ head: found.head, checks: openChecks(found) })}
      data-testid="release.exception.confirm"
    >
      {t('release.exception.confirm', { count: String(items.length) })}
    </button>
  ) : reason !== null ? (
    <p className="m-0 text-sm text-amber-900" data-testid="release.sign.checks.reason" data-reason={reason}>
      <ReasonWords code={reason} />
    </p>
  ) : undefined;
  return (
    <FullListPage<ReleaseCheck>
      title={t('release.sign.checks.title', { name: pullLabel(place.pull) })}
      back={{ to: back, label: t('release.sign.back') }}
      listId="release.sign"
      items={items}
      getKey={checkKey}
      Row={CheckRow}
      {...(intro !== undefined && { intro })}
      ready={read.status === 'ready'}
      page={MOST_OPEN}
      testId="release.sign.checks"
      empty={<StepState read={read} testId="release.sign.checks" />}
    />
  );
}

function RequiredStep({ place, back }: { readonly place: PullPlace; readonly back: string }) {
  const { t } = useI18n();
  const { read, found } = useChecks(place);
  return (
    <FullListPage<string>
      title={t('release.exception.required')}
      back={{ to: back, label: t('release.sign.back') }}
      listId="release.sign"
      items={found?.exception?.checks ?? []}
      getKey={nameKey}
      Row={NameRow}
      ready={read.status === 'ready'}
      testId="release.sign.required"
      empty={<StepState read={read} testId="release.sign.required" />}
    />
  );
}
