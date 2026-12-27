// The page "My subscriptions" (`/subscriptions`, rule E-30, KOR-68), the overview of the category "AI subscriptions", as
// a calm page (ADR-796). It holds no list: the single subscriptions with their search, order, logins and row menus are
// the page of their own `/subscriptions/all` (`SubscriptionsAllScreen.tsx`, ADR-796 section 13).
//
// - The card "Model availability": the time of the hub's figures, "Fable only" and "Who used how much" as its tools, the
//   hub's free share of "DFX Workspace" as its head figure ("52% free") with its meter, how many of its subscriptions
//   are usable now and the next release, while the hub has the pause by urgency on one line with how many tasks it holds
//   now per organization and its thresholds (`UrgencyHoldsLine`, ADR-1148 section 7.3), the totals of every category
//   with those of its providers (`CategoryTotals`), the one way to the list ("Show all {n} subscriptions"), for an
//   admin beside it the way to the subscriptions of the organizations (`/subscriptions/orgs`), then, open (ADR-796
//   section 8), below one row with the range and the preview the course
//   of "net x% free" over time (`FreeChart`, ADR-091 sections 3c and 3d) and below it, at every width, the token use per
//   hour on the same time axis (ADR-1189 §11; `TokenUseChart`: the whole workspace with `workspace_usage`, ADR-896 section 8; else `HoursChart`, SUB-HOURS), both
//   in one collapsible monitoring section with its lock (`calm/Disclosure.tsx`), opened again by itself while the
//   figures need attention (`countsNeedAttention`). `?charts=1` of older links is ignored.
// - "Action needed: {n}" below the heading while own subscriptions wait for the reader's login or check: the hub's
//   number, straight to exactly them (`/subscriptions/all?waiting=1`). Beside it, while some of an organization wait for
//   the reader as its admin (ADR-1892), the way to those (`/subscriptions/orgs`). Both numbers are the hub's own
//   (`WaitingPlaces`); one that is not known gives no hint, only the plain way to the list.
// - While the newest read of the figures failed, both ways and "Add subscription" stand all the same, without a number.
//   Figures of an earlier read stay in the card with their time, below the reason and "Reload"; nothing of them asks for
//   an action ("Action needed", the "action needed" of a category) and nothing says that there is no subscription.
// - Without a listed subscription no card; an admin of an organization finds both ways here too: what concerns the
//   organization's subscriptions as a whole stands on their page also while none of them waits (`OrgNotices`).
// - An address that named something of the list while it stood here (`?login=`, `?waiting=`, `?sort=`, `?list=`) leads to
//   the list at once with its parameters (`movedToList`).
//
// Every figure is the hub's, computed once and shown as it is (`useSummary`, `core/subscriptions/summary.ts`, ADR-091
// sections 3b-3d). The page reads the hub's summary and no list of the subscriptions, and opens no record
// (`useOverviewRead`, with its one exception for the holder of the role `operator`). "Fable" (off by default,
// `?fable=1`; on, every figure is the one of what is left for Fable – the variant `fable` of the summary –, off no Fable
// information anywhere: ADR-091 section 3a) is kept by the links to the list and back. "Who used how much" (ADR-103) is
// the page `/subscriptions/usage`; this page does not read that overview (`GET /v1/me/subscriptions/usage`), only the
// hub's hourly sums of the bar chart (`HoursChart`).
import { type ReactNode, useState } from 'react';
import { Link, Navigate, useSearchParams } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import { formatPercent } from '../../../core/monitoring/units';
import { countsNeedAttention, movedToList, workspaceOf } from '../../../core/subscriptions/overview-view';
import { DEFAULT_HISTORY_RANGE, historyRange, type Variant } from '../../../core/subscriptions/summary';
import { Card } from '../../calm/Card';
import { Disclosure } from '../../calm/Disclosure';
import { Info } from '../../calm/Info';
import { Meter } from '../../calm/Meter';
import { PAGE, PageHead } from '../../calm/Page';
import { TimeLabel } from '../../calm/TimeLabel';
import { useChartCode } from '../../charts/Chart';
import { SubscriptionsLoadState } from '../../subscriptions/LoadState';
import { NetFreeChart, TokenUseSection } from '../../subscriptions/NetFree';
import { CategoryTotals } from '../../subscriptions/ProviderList';
import { useTexts } from '../../subscriptions/texts';
import { UrgencyHoldsLine } from '../../subscriptions/UrgencyHolds';
import { type OverviewState, useOverviewRead } from '../../subscriptions/useOverviewRead';
import { type TokenUse, useTokenUse } from '../../subscriptions/WorkspaceHoursChart';
import { AddLink, FABLE_KEY, FableSwitch, LINK, useFable, WAITING_KEY } from './parts';

type PageState = OverviewState;

/** The figures of the page (ADR-796 C14): the summary it opens with, above the charts. */
function Figures({ state, variant }: { readonly state: PageState; readonly variant: Variant }) {
  const { t, locale } = useTexts();
  const workspace = workspaceOf(variant);
  const release = workspace?.nextRelease ?? null;
  const headline = workspace?.headline ?? null;
  const count = (value: number) => formatNumber(value, locale);
  // the summary of the card "Model availability" as the prototype's `quota-summary`: the hub's free share of the
  // workspace as the head figure ("52% free") with its meter, how many of its subscriptions are usable now and the
  // next release; how many are only to look at says the category "View only" of the card
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-6 gap-y-2" data-testid="subscriptions.overview.figures">
      <strong
        className="text-[32px] font-bold leading-none tracking-tight tabular-nums text-gray-900"
        data-testid="subscriptions.overview.figure.free"
      >
        <span className="sr-only">{`${t('subscriptions.figure.free')}: `}</span>
        {headline === null
          ? '–'
          : t('subscriptions.free.head', { p: formatPercent(headline.freePercent / 100, locale) })}
      </strong>
      {headline !== null && (
        <Meter
          value={Math.round(headline.freePercent)}
          max={100}
          label={t('subscriptions.figure.free')}
          testId="subscriptions.overview.meter"
        />
      )}
      {workspace !== null && workspace.counted > 0 && (
        <span className="text-sm text-gray-700" data-testid="subscriptions.overview.figure.usable">
          {t('subscriptions.usable.line', { n: count(workspace.usable), total: count(workspace.counted) })}
        </span>
      )}
      {release !== null && (
        <span
          className="inline-flex items-center gap-2 text-sm text-gray-700"
          data-testid="subscriptions.overview.figure.release"
        >
          {t('subscriptions.release.line')}
          <TimeLabel at={release} variant="until" now={state.now} testId="subscriptions.release" />
        </span>
      )}
    </div>
  );
}

/** The one way to the list with every subscription, named by the hub's number of them (`total`), by the list alone
 *  without one or while the number is not known (null: no figures, or an older hub); it keeps the switch "Fable". */
function AllLink({ total, fable }: { readonly total: number | null; readonly fable: boolean }) {
  const { t, locale } = useTexts();
  return (
    <Link
      className={`${LINK} self-start`}
      to={`/subscriptions/all${fable ? `?${FABLE_KEY}=1` : ''}`}
      data-testid="subscriptions.all.link"
      data-total={total ?? undefined}
    >
      {total === null || total === 0
        ? t('subscriptions.all.link.none')
        : total === 1
          ? t('subscriptions.all.link.one')
          : t('subscriptions.all.link', { n: formatNumber(total, locale) })}
    </Link>
  );
}

/** The ways of the page to the subscriptions: the list and, for an admin, those of the organizations - while some of
 *  them wait, the hint in red above leads there (`WaitingLinks`), so the plain link does not stand twice. */
function Ways({ state, total }: { readonly state: PageState; readonly total: number | null }) {
  const { t } = useTexts();
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-6">
      <AllLink total={total} fable={state.fable} />
      {state.admin && (state.waiting.orgs ?? 0) === 0 && (
        <Link className={LINK} to="/subscriptions/orgs" data-testid="subscriptions.orgs.link">
          {t('subscriptions.orgs.link')}
        </Link>
      )}
    </div>
  );
}

const WAITING = 'inline-flex min-h-11 items-center text-sm font-semibold text-red-800 underline';

/** While subscriptions wait for the reader's login or check: how many of the own ones, straight to exactly them, and the
 *  way to those of the organizations. */
function WaitingLinks({ waiting, fable }: { readonly waiting: PageState['waiting']; readonly fable: boolean }) {
  const { t, locale } = useTexts();
  const own = waiting.own ?? 0;
  const orgs = (waiting.orgs ?? 0) > 0;
  if (own === 0 && !orgs) return null;
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-6" data-testid="subscriptions.waiting">
      {own > 0 && (
        <Link
          className={WAITING}
          to={`/subscriptions/all?${WAITING_KEY}=1${fable ? `&${FABLE_KEY}=1` : ''}`}
          data-testid="subscriptions.waiting.link"
          data-total={own}
        >
          {t('subscriptions.waiting.link', { n: formatNumber(own, locale) })}
        </Link>
      )}
      {orgs && (
        <Link className={WAITING} to="/subscriptions/orgs" data-testid="subscriptions.waiting.orgs">
          {t('subscriptions.orgs.waiting.link')}
        </Link>
      )}
    </div>
  );
}

/** The card "Model availability" (module comment). The time in the head is the time of the hub's figures. */
function Availability({
  state,
  variant,
  onFable,
  children,
}: {
  readonly state: PageState;
  readonly variant: Variant;
  readonly onFable: (on: boolean) => void;
  readonly children: ReactNode;
}) {
  const { t } = useTexts();
  const { now, fable } = state;
  // the card stands only while the page has its figures
  const at = state.read.summary!.at;
  return (
    <Card
      title={t('subscriptions.availability')}
      // the time of the hub's figures (relative, the exact time on hover and on request), "Fable only" and "Who used
      // how much" as the card's quiet tools
      tools={
        <>
          {at !== null && <TimeLabel at={at} now={now} testId="subscriptions.availability.at" />}
          <FableSwitch fable={fable} onFable={onFable} />
          <Link className={LINK} to="/subscriptions/usage" data-testid="subscriptions.usage.link">
            {t('subscriptions.usage.link')}
          </Link>
        </>
      }
      testId="subscriptions.availability"
    >
      <div className="flex min-w-0 flex-col gap-4 px-4 pb-4">
        <Figures state={state} variant={variant} />
        {/* how many tasks the pause by urgency holds now, per organization, and its thresholds (ADR-1148 7.3) */}
        <UrgencyHoldsLine holds={state.read.summary?.urgencyHolds ?? null} />
        <CategoryTotals
          sections={variant.sections}
          found={state.found}
          now={now}
          fable={fable}
          current={!state.failed}
        />
        <Ways state={state} total={state.failed ? null : variant.total} />
        {children}
      </div>
    </Card>
  );
}

/** The two charts, open at the top of the landing page: below one row with the range and the preview, "net free" per category and provider over time
 *  (ADR-091 section 3c) and, below it on the same time axis, the token use per hour (SUB-HOURS), each in the full
 *  width at every width of the page (ADR-796 section 8, ADR-1189 §11). */
function Charts({
  state,
  variant,
  rangeId,
  onRange,
  use,
  foresee,
  onForesee,
  attention,
}: {
  readonly state: PageState;
  readonly variant: Variant;
  readonly rangeId: string;
  readonly onRange: (id: string) => void;
  readonly use: TokenUse;
  /** The switch "Preview" (ADR-091 section 3d), kept by the page: it stays while a switched variant is read. */
  readonly foresee: boolean;
  readonly onForesee: (on: boolean) => void;
  /** The figures carry a warning in red: the section opens by itself. */
  readonly attention: boolean;
}) {
  const { t } = useTexts();
  const label = t('subscriptions.charts');
  return (
    // a collapsible monitoring section with its lock (`calm/Disclosure.tsx`), the figures always in sight: open, also
    // while calm (ADR-796 section 8), and opened again by a warning in red of the figures (`countsNeedAttention`) after the person closed it
    <Disclosure
      summary={label}
      heading={3}
      attention={attention}
      lockId="subscriptions.charts"
      defaultOpen
      testId="subscriptions.charts.section"
    >
      {/* the course with its controls in the full form (`NetFree.tsx`; the start page shows the compact one), the token use below it */}
      <NetFreeChart
        variant={variant}
        ready={state.read.range === rangeId}
        rangeId={rangeId}
        onRange={onRange}
        foresee={foresee}
        onForesee={onForesee}
        now={state.now}
        fable={state.fable}
        label={label}
        testId="subscriptions.charts"
        use={use}
      />
    </Disclosure>
  );
}

function OverviewPage() {
  const { t } = useTexts();
  const [fable, setFable] = useFable();
  // the range of the chart: the summary is read with its window (ADR-091 section 3c)
  const [rangeId, setRangeId] = useState(DEFAULT_HISTORY_RANGE);
  // the preview (ADR-091 section 3d): on by default, off the chart is the course alone; kept here, beside the range, so
  // it stays while a variant just switched to is read
  const [foresee, setForesee] = useState(true);
  const state = useOverviewRead(rangeId, fable);
  // the token use per hour is read with the figures, not once the charts stand
  // (the whole workspace's with `workspace_usage`, else the listed subscriptions' - `useTokenUse`)
  const use = useTokenUse(historyRange(rangeId));
  // the charts' code is read beside their data, not after it (06-web.md section 12.2a)
  useChartCode();
  const { variant } = state;
  const card = variant !== null && variant.accounts.length > 0;
  if (state.locked !== null) return <Navigate to={state.locked} replace />;
  return (
    <main className={PAGE} data-testid="subscriptions.page">
      {/* the design's head: the heading alone, no sentence below it. "Who used how much" and "Fable
          only" are tools of the card "Model availability"; while the page shows no card, of the head */}
      <PageHead
        info={
          <Info topic={t('subscriptions.title')} testId="subscriptions.info">
            {t('subscriptions.intro')}
          </Info>
        }
        title={t('subscriptions.title')}
        tools={
          <>
            {!card && (
              <Link className={LINK} to="/subscriptions/usage" data-testid="subscriptions.usage.link">
                {t('subscriptions.usage.link')}
              </Link>
            )}
            {state.listed && !card && <FableSwitch fable={fable} onFable={setFable} />}
          </>
        }
        testId="subscriptions.head"
      />
      {/* outside the card: also while the figures are read or failed, and without a subscription of one's own (an
          admin's organization, ADR-1892) */}
      <WaitingLinks waiting={state.waiting} fable={fable} />
      <SubscriptionsLoadState {...state.load} />
      {/* the newest read of the figures failed: what needs none of them stands, the ways without a number (those of the
          card in the card, whose figures stay with their time) */}
      {state.failed && (
        <>
          <AddLink />
          {!card && <Ways state={state} total={null} />}
        </>
      )}
      {variant !== null && !card && (
        <>
          {/* an earlier answer without a subscription says nothing about now */}
          {!state.failed && (
            <>
              <p className="text-gray-700" data-testid="subscriptions.empty">
                {t('subscriptions.empty')}
              </p>
              <AddLink />
              {state.admin && <Ways state={state} total={0} />}
              <UrgencyHoldsLine holds={state.read.summary?.urgencyHolds ?? null} />
            </>
          )}
          {/* the page lists no subscription (no course): the token use per hour of other people's subscriptions, with
              the range switch of its own (SUB-HOURS), open like the charts of a page with subscriptions; the page's
              only chart, so no section of its own around it */}
          <TokenUseSection rangeId={rangeId} onRange={setRangeId} use={use} testId="subscriptions.charts" />
        </>
      )}
      {card && (
        <Availability state={state} variant={variant} onFable={setFable}>
          <Charts
            state={state}
            variant={variant}
            rangeId={rangeId}
            onRange={setRangeId}
            use={use}
            foresee={foresee}
            onForesee={setForesee}
            // by the numbers as last read: a failed read and the next good one never reopen a section the reader closed
            attention={countsNeedAttention(workspaceOf(variant), state.last)}
          />
        </Availability>
      )}
    </main>
  );
}

/** The overview, or the list for an address that named something of it while it stood here (`movedToList`): decided
 *  before anything is read. */
export function SubscriptionsScreen() {
  const [search] = useSearchParams();
  const moved = movedToList(search);
  return moved === null ? <OverviewPage /> : <Navigate to={moved} replace />;
}
