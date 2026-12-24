// The page "My subscriptions" (`/subscriptions`, rule E-30, KOR-68), the overview of the category "AI subscriptions"
// and the one place of the subscriptions in the app (rule E-61, ADR-642), as a calm page with its full list
// (ADR-796):
//
// - `/subscriptions` (`SubscriptionsScreen`), the landing page as the prototype's: the card "Model availability" with
//   the time of the hub's figures, "Fable only" and "Who used how much" as its tools, the hub's free share of "DFX
//   Workspace" as its head figure ("52% free") with its meter, how many of its subscriptions are usable now and the
//   next release, one row per category (`SectionList`), then, open (owner, 2026-12-11: "Die Diagramme sind ja das
//   Spannende."), below one row with the range and the preview the course of "net x% free" over time (`FreeChart`,
//   ADR-091 section 3c: one line per category and provider, with the preview, ADR-091 section 3d) and beside it from
//   `lg` the token use per hour over the same range (`TokenUseChart`: the whole workspace with `workspace_usage`,
//   ADR-896 section 8; else `HoursChart`, SUB-HOURS), both in one collapsible monitoring section with its lock
//   (`calm/Disclosure.tsx`), opened again by itself while the figures need attention (`countsNeedAttention`). Below it
//   the card table "Subscriptions" (`useOverviewColumns`): every subscription once, the least free first (the hub's
//   order) until a head orders the rows the page holds, the first ten and "Show all {n}"; a subscription that asks its
//   owner for a login or a check says so in its row as a ring with its word, with its action in the row's menu, and the
//   card's head holds the search over the names (in the card's state only, never in the address: the names are
//   e-mail addresses), the way to the full list of exactly the waiting ones
//   (`/subscriptions/all?waiting=1`, the hub's number of them) and "Add subscription". `?charts=1` and `?list=` of
//   older links are ignored. Below the heading, while the hub has
//   the pause by urgency on, one line with how many tasks it holds now per organization and its thresholds
//   (`UrgencyHoldsLine`, ADR-1148 section 7.3).
// - `/subscriptions/all` (`SubscriptionsAllScreen`), the full list in the shell of every full list (`FullListPage`
//   with a body of its own: way back, heading, search over the names of the subscriptions in the page's state only
//   (`localSearch`) and "Sort by" in the address): every subscription once (06-web.md section 12.3b, 2026-12-02), in two categories by its use ("DFX Workspace" – the ones sessions may use – and "View only" –
//   "measure only"), each with its own total, in three levels (`SectionList`: the total of the category, a click its
//   subscriptions, a click on one its windows, its facts – status, note, use, listed, plan, changed – and the way to
//   the settings). "Sort by" (2026-12-04: "Wir brauchen einen Filter, also sortiert nach … am wenigsten frei, wieder
//   nutzbar … und natürlich noch eine Version alphabetisch") orders the subscriptions inside every category and
//   provider – alphabetical (the default: the own subscription first, then by name), least free or usable now first,
//   then the soonest usable again (the hub's orders); it sorts, it never leaves one out. Every figure has its (i): how
//   it is computed, with the numbers of its line (`Why`). Its filter "Action needed" (`?waiting=1`, a chip with
//   "Reset" back to the whole list) makes it the full list of exactly the waiting ones (`WaitingBody`: titled "Waiting
//   for your login or check", one windowed list, with the same search and "Sort by", the least free first by default).
//
// On both: every figure is the hub's, computed once and shown as it is (`useSummary`, `core/subscriptions/summary.ts`,
// ADR-091 sections 3b-3d as of 2026-12-04: "Ich erwarte nicht von dir, dass du das berechnest. Ich erwarte von dir,
// dass du das nachguckst."); the rows of the list (`loadSubscriptions`) add what only the owner can read – name,
// status, use – and are joined with the figures by key. Both are read side by side, and the page stands as soon as
// the figures and the list are there (owner rule 2026-12-12: within 100 ms): the records are opened once the figures
// are there (at once for the holder of the role `operator`, whose figures need their names), and the names follow
// (`opening`, the hidden mark of `SubscriptionsLoadState`), a login only then. "Fable" (off by default, `?fable=1`; on, every figure is the
// one of what is left for Fable – the variant `fable` of the summary –, off no Fable information anywhere: ADR-091
// section 3a); the links between the two pages keep it. Only the user reads the pages (the data are the user's own
// and, apart, those of other owners the user's sessions may use, grouped by organization, one shared with an
// organization named by its owner, one of the operator's pool by nobody: `loadSubscriptions`, ADR-703, ADR-754).
// "Log in now" opens the login dialog of KOR-69 on the page it is clicked on (ADR-090 section 2: the login runs on a
// platform device, the user opens the link and pastes the code) – automatic for a subscription with its own mailbox,
// so the provider's check for humans is shown here –; `?login=<id>` (the home page's "Needs your decision", a
// notification) opens it at once on either page, and the own subscription's login is in its credentials on the page
// "Model access". A subscription is never "not readable" (2026-12-01): one that needs something says what. "Add
// subscription" leads to the page "Manage subscriptions", the one place of its form (ADR-642). "Who used how much"
// (ADR-103) is the page `/subscriptions/usage`, linked below the heading; these pages do not read that overview
// (`GET /v1/me/subscriptions/usage`), only the hub's hourly sums of the bar chart (`HoursChart`).
// ADR-1892 (switch `org_subscriptions`): an active admin of an organization also finds, on the landing page and on the
// full list of the waiting ones (`?waiting=1`), the organization's subscriptions that wait for an admin's login or
// check (`OrgSubscriptions`) - exactly the ones the tile "Needs a decision" adds for the admin -, with "Log in now"
// (whose check for humans is answered here with the admin's own identity) and the own mailbox.
import { type ReactNode, useCallback, useEffect, useMemo, useState } from 'react';
import { Link, Navigate, useNavigate, useSearchParams } from 'react-router-dom';
import { formatNumber } from '../../../core/i18n';
import { formatPercent } from '../../../core/monitoring/units';
import { Card } from '../../calm/Card';
import {
  countsNeedAttention,
  leastFreeFirst,
  overviewCounts,
  waiting,
} from '../../../core/subscriptions/overview-view';
import { LOGIN_PARAM, opening, startLoginPath } from '../../../core/subscriptions/subscriptions';
import {
  DEFAULT_HISTORY_RANGE,
  type Entry,
  historyRange,
  SORT_ORDERS,
  type SortOrder,
  type Variant,
} from '../../../core/subscriptions/summary';
import { Disclosure } from '../../calm/Disclosure';
import type { FilterDef } from '../../calm/FilterBar';
import { useChartCode } from '../../charts/Chart';
import { FullListPage, type ListView, type SortChoice } from '../../calm/FullListPage';
import { OVERVIEW_LIMIT } from '../../calm/Overview';
import { Meter } from '../../calm/Meter';
import { ResponsiveTable } from '../../calm/ResponsiveTable';
import { useTableSort } from '../../calm/useTableSort';
import { TimeLabel } from '../../calm/TimeLabel';
import { useQueryParam } from '../../calm/useQuery';
import { WindowedList } from '../../lists/WindowedList';
import { NetFreeChart, useSubscriptionsRead } from '../../subscriptions/NetFree';
import { AddressNotes, AddressOutcomes, notesById } from '../../subscriptions/AddressOutcomes';
import { OrgSubscriptions } from '../../subscriptions/OrgSubscriptions';
import { SubscriptionLogin } from '../../subscriptions/SubscriptionLogin';
import { SubscriptionsLoadState } from '../../subscriptions/LoadState';
import { type OnLogin, SectionList, shownEntries } from '../../subscriptions/ProviderList';
import {
  overviewAttributes,
  type OverviewEntry,
  overviewKey,
  OverviewRow,
  useOverviewColumns,
} from '../../subscriptions/SubscriptionRows';
import { useTexts } from '../../subscriptions/texts';
import { UrgencyHoldsLine } from '../../subscriptions/UrgencyHolds';
import { type TokenUse, TokenUseChart, useTokenUse } from '../../subscriptions/WorkspaceHoursChart';
import '../../../core/i18n/lazy/subscription-login';
import { Info } from '../../calm/Info';
import { PAGE, PageHead } from '../../calm/Page';

const MAIN = PAGE;
const LINK = 'inline-flex min-h-11 items-center text-sm font-medium text-blue-800 hover:underline';
/** The key of the switch "Fable" in the address. */
const FABLE_KEY = 'fable';
/** The key of the waiting ones in the address: on `/subscriptions` the closed line of the waiting list opened, on
 *  `/subscriptions/all` the full list of exactly the waiting ones (`waiting`). */
const WAITING_KEY = 'waiting';

/** What both pages share: the user's subscriptions with the hub's figures in the variant of the switch "Fable", and
 *  the login that runs on the page. `rangeId`: the range of the chart the summary is read with (null: no course). */
function useSubscriptionsPage(rangeId: string | null) {
  // ADR-091 section 3a: off, no Fable information; on, everything as if only Fable were used
  const [fableValue, setFableValue] = useQueryParam(FABLE_KEY);
  const fable = fableValue === '1';
  const setFable = useCallback((on: boolean) => setFableValue(on ? '1' : null), [setFableValue]);
  // the reads the start page of net free shares (`NetFree.tsx`), in the variant of the switch "Fable": only that
  // variant is read (SUB-VARIANT), `page.asking` names the subscriptions that ask their owner to act, as the hub names
  // them, and `listed` holds while a variant just switched to is read
  const { locked, rows, listed, now, page, read, load, reload, addresses } = useSubscriptionsRead(rangeId, fable);
  const notes = useMemo(() => notesById(addresses), [addresses]);
  const navigate = useNavigate();
  const [search, setSearch] = useSearchParams();
  // the subscription whose login runs on this page (one at a time), by its key
  const [loginKey, setLoginKey] = useState<string | null>(null);
  // every click starts a new login (a new `claude.login`, so a new check for humans when the provider's one ran out)
  const [round, setRound] = useState(0);
  const onLogin = useCallback<OnLogin>(
    (row) => {
      // the own subscription and the second agent program's login log in on "Model access" (`startLoginPath`: the own
      // subscription's login opens there at once)
      if (row.primary || row.source === 'program') {
        void navigate(startLoginPath(row));
      } else {
        setLoginKey(row.key);
        setRound((value) => value + 1);
      }
    },
    [navigate],
  );
  // one click from "Needs your decision" or a notification: `?login=<id>` starts that login at once (state derived
  // during render, the link taken once); a new login also starts a new check for humans when the provider's one ran
  // out (2026-12-01)
  const wanted = search.get(LOGIN_PARAM);
  const [taken, setTaken] = useState<string | null>(null);
  if (wanted !== taken) {
    setTaken(wanted);
    if (wanted !== null) setLoginKey(wanted);
  }
  useEffect(() => {
    if (wanted === null) return;
    const next = new URLSearchParams(search);
    next.delete(LOGIN_PARAM);
    setSearch(next, { replace: true });
  }, [wanted, search, setSearch]);
  // a login starts once its record is opened (whether it holds its own mailbox decides how it runs)
  const login =
    rows?.find((row) => row.key === loginKey && row.source === 'record' && !row.primary && !opening(row)) ?? null;
  // the own subscription logs in in its credentials on "Model access": a link to it (the hub's notification names its
  // ID) goes there and opens its login at once ("Log in again")
  const own = rows?.find((row) => row.key === loginKey && row.source === 'record' && row.primary) ?? null;
  useEffect(() => {
    if (own !== null) void navigate(startLoginPath(own));
  }, [own, navigate]);
  return {
    locked,
    rows,
    listed,
    now,
    fable,
    setFable,
    page,
    read,
    load,
    onLogin,
    login,
    round,
    closeLogin: () => setLoginKey(null),
    reload,
    addresses,
    // each own record's outcome for its own row (`AddressNote`), the same object while the outcomes stay
    notes,
  };
}

type PageState = ReturnType<typeof useSubscriptionsPage>;

/** The switch "Fable" (ADR-091 section 3a). */
function FableSwitch({ state }: { readonly state: PageState }) {
  const { t } = useTexts();
  return (
    <label className="flex min-h-11 items-center gap-2 text-sm text-gray-700">
      <input
        type="checkbox"
        checked={state.fable}
        onChange={(event) => state.setFable(event.target.checked)}
        className="h-4 w-4"
        data-testid="subscriptions.fable"
      />
      {t('subscriptions.fable')}
    </label>
  );
}

/** The login that runs on the page: of one subscription at a time, opened by its row or by `?login=<id>`. */
function LoginSection({ state }: { readonly state: PageState }) {
  const { fullName } = useTexts();
  const { login } = state;
  if (login === null) return null;
  return (
    <section
      className="flex flex-col gap-1"
      data-testid="subscriptions.login"
      data-key={login.key}
      data-mode={login.mailbox ? 'automatic' : 'manual'}
    >
      <h2 className="font-semibold [overflow-wrap:anywhere]">{fullName(login)}</h2>
      <SubscriptionLogin
        key={`${login.key}:${state.round}`}
        // a subscription with its own mailbox logs in automatically: a check for humans is shown here at once
        input={{
          subscriptionId: login.key,
          mode: login.mailbox ? 'automatic' : 'manual',
          ...(login.mailbox && { ownMailbox: true }),
        }}
        onDone={() => {
          state.closeLogin();
          state.reload();
        }}
        onClose={state.closeLogin}
      />
    </section>
  );
}

/** Adding one or several is the form of the page "Manage subscriptions", its one place (rule E-61, ADR-642). */
function AddLink() {
  const { t } = useTexts();
  return (
    <Link className={LINK} to="/subscriptions/manage" data-testid="subscriptions.add">
      {t('subscriptions.add')}
    </Link>
  );
}

/** The figures of the landing page (ADR-796 C14): the summary the page opens with, above the charts. */
function Figures({
  state,
  variant,
  found,
  asking,
}: {
  readonly state: PageState;
  readonly variant: Variant;
  readonly found: ReadonlyMap<string, Entry>;
  /** The hub's keys of the subscriptions that ask their owner to act (`Summary.asking`). */
  readonly asking: readonly string[] | null;
}) {
  const { t, locale } = useTexts();
  const { now } = state;
  const counts = overviewCounts(found, variant, asking);
  const { workspace } = counts;
  const release = workspace?.nextRelease ?? null;
  const headline = workspace?.headline ?? null;
  const count = (value: number) => formatNumber(value, locale);
  // the summary of the card "Model availability" as the prototype's `quota-summary`: the hub's free share of the
  // workspace as the head figure ("52% free") with its meter, how many of its subscriptions are usable now and the
  // next release; how many wait for their owner says each row of "Subscriptions", how many are only to look at the
  // category "View only" of the card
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
          <TimeLabel at={release} variant="until" now={now} testId="subscriptions.release" />
        </span>
      )}
    </div>
  );
}

/** The card "Model availability" of the DFX Work design (the prototype's `modelAvailability`) with the hub's figures as
 *  the hub organises them: the summary (the figures of the page), the holds of the pause by urgency, one row per
 *  category of the hub's summary (`SectionList`: "DFX Workspace", "View only", each with its total, opening to its
 *  providers, their subscriptions and the five-hour and weekly windows of each), then the course of net free with its
 *  range, its preview and the milestones of the next seven days, and the token use per hour. The time in the head is
 *  the time of the hub's figures; "Who used how much" is the card's tool. */
function Availability({
  state,
  variant,
  found,
  asking,
  children,
}: {
  readonly state: PageState;
  readonly variant: Variant;
  readonly found: ReadonlyMap<string, Entry>;
  readonly asking: readonly string[] | null;
  readonly children: ReactNode;
}) {
  const { t } = useTexts();
  const { now, fable, onLogin } = state;
  const at = state.read.summary?.at ?? null;
  const shown = useMemo(
    () => ({ entries: found, order: 'name' as SortOrder, orders: variant.orders, query: '', asking }),
    [found, variant, asking],
  );
  return (
    <Card
      title={t('subscriptions.availability')}
      // the time of the hub's figures (relative, the exact time on hover and on request), "Fable only" and "Who used
      // how much" as the card's quiet tools
      tools={
        <>
          {at !== null && <TimeLabel at={at} now={now} testId="subscriptions.availability.at" />}
          {state.listed && <FableSwitch state={state} />}
          <Link className={LINK} to="/subscriptions/usage" data-testid="subscriptions.usage.link">
            {t('subscriptions.usage.link')}
          </Link>
        </>
      }
      testId="subscriptions.availability"
    >
      <div className="flex min-w-0 flex-col gap-4 px-4 pb-4">
        <Figures state={state} variant={variant} found={found} asking={asking} />
        {/* how many tasks the pause by urgency holds now, per organization, and its thresholds (ADR-1148 7.3) */}
        <UrgencyHoldsLine holds={state.read.summary?.urgencyHolds ?? null} />
        <SectionList sections={variant.sections} shown={shown} now={now} fable={fable} onLogin={onLogin} />
        {children}
      </div>
    </Card>
  );
}

/** The card "Subscriptions" of the landing page as the prototype's card table (`subTable`): every subscription once, in
 *  the hub's order (least free first) until a column head orders the rows the page holds, the first ten with "Show
 *  all {n}" to the full list (C3). The ones that wait for their owner's login or check are no list of their own: each
 *  says so in its row, as a ring with its word, and its row menu holds the one action ("Log in now", "Check now").
 *  The card's head holds the search over the names and "Add subscription". */
function Rows({
  state,
  variant,
  found,
  asking,
}: {
  readonly state: PageState;
  readonly variant: Variant;
  readonly found: ReadonlyMap<string, Entry>;
  /** The hub's keys of the subscriptions that ask their owner to act (`Summary.asking`). */
  readonly asking: readonly string[] | null;
}) {
  const { t, locale, fullName } = useTexts();
  const { now, onLogin, fable } = state;
  // the search text stays in the state of the card only, never in the address (module comment)
  const [query, setQuery] = useState('');
  // the search: by the address a row is titled with and its second line (`fullName`), which change with the addresses
  // read and the locale
  const items = useMemo(() => {
    const needle = query.trim().toLocaleLowerCase(locale);
    return leastFreeFirst(found, variant)
      .map((entry): OverviewEntry => ({ entry, now, onLogin }))
      .filter(({ entry }) => needle === '' || fullName(entry.row).toLocaleLowerCase(locale).includes(needle));
  }, [found, variant, now, onLogin, query, locale, fullName]);
  const columns = useOverviewColumns();
  const sorted = useTableSort(columns, items, { locale });
  const all = `/subscriptions/all${fable ? `?${FABLE_KEY}=1` : ''}`;
  // how many wait for their owner's login or check (the hub's set): each says so in its row; the quiet way to the full
  // list of exactly them stays in the card's head
  const waitingCount = useMemo(() => waiting(found, variant, asking).length, [found, variant, asking]);
  return (
    <>
      <ResponsiveTable
        card
        title={t('subscriptions.list.title')}
        // no number beside the title: the rows are narrowed by the search in the browser (rule E-58)
        tools={
          <>
            <input
              type="search"
              className="h-11 w-full min-w-0 max-w-[16rem] rounded border border-gray-300 bg-white px-3 text-sm md:h-10"
              aria-label={t('subscriptions.all.search')}
              placeholder={t('subscriptions.all.search')}
              value={query}
              autoComplete="off"
              onChange={(event) => setQuery(event.target.value)}
              data-testid="subscriptions.search"
            />
            {waitingCount > 0 && (
              <Link
                className={LINK}
                to={`/subscriptions/all?${WAITING_KEY}=1${fable ? `&${FABLE_KEY}=1` : ''}`}
                data-testid="subscriptions.waiting.link"
                data-total={waitingCount}
              >
                {t('subscriptions.waiting.link', { n: formatNumber(waitingCount, locale) })}
              </Link>
            )}
            {items.length <= OVERVIEW_LIMIT && (
              <Link className={LINK} to={all} data-testid="subscriptions.details">
                {t('subscriptions.details')}
              </Link>
            )}
            <AddLink />
          </>
        }
        label={t('subscriptions.list')}
        columns={columns}
        rows={sorted.rows}
        getKey={overviewKey}
        sort={sorted.sort}
        onSort={sorted.onSort}
        rowAttributes={overviewAttributes}
        empty={t('calm.list.none')}
        testId="subscriptions.list"
      />
      {/* the way to every subscription below the card's first ten (C3) */}
      {items.length > OVERVIEW_LIMIT && (
        <Link
          className={`${LINK} self-start text-sm`}
          to={all}
          data-testid="subscriptions.overview.show-all"
          data-total={items.length}
        >
          {t('calm.overview.show-all', { count: formatNumber(items.length, locale) })}
        </Link>
      )}
    </>
  );
}

/** The two charts, open at the top of the landing page (owner, 2026-12-11: "Die Diagramme sind ja das Spannende. Die
 *  müssen nach oben."): below one row with the range and the preview, "net free" per category and provider over time
 *  (ADR-091 section 3c) and, below it on the same time axis, the token use per hour (SUB-HOURS), each in the full
 *  width (owner, 2026-12-11, ADR-796 section 8). */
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
    // while calm (the owner's decision of 2026-12-11, "Die Diagramme sind ja das Spannende"), and opened again by a
    // warning in red of the figures (`countsNeedAttention`) after the person closed it
    <Disclosure
      summary={label}
      heading={3}
      attention={attention}
      lockId="subscriptions.charts"
      defaultOpen
      testId="subscriptions.charts.section"
    >
      {/* the course with its controls in the full form (`NetFree.tsx`; the start page of net free shows the compact
          one), the token use below it */}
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
        side
        testId="subscriptions.charts"
        below={(course, range) => (
          // the bars in the positions and colours of the course's lines (ADR-896)
          <TokenUseChart
            range={range}
            course={variant.history?.series.map((series) => series.metric)}
            axis={course.axis}
            hours={use.hours}
            workspace={use.workspace}
          />
        )}
      />
    </Disclosure>
  );
}

export function SubscriptionsScreen() {
  const { t } = useTexts();
  // the range of the chart: the summary is read with its window (ADR-091 section 3c)
  const [rangeId, setRangeId] = useState(DEFAULT_HISTORY_RANGE);
  // the preview (ADR-091 section 3d): on by default, off the chart is the course alone; kept here, beside the range, so
  // it stays while a variant just switched to is read
  const [foresee, setForesee] = useState(true);
  const state = useSubscriptionsPage(rangeId);
  // the token use per hour is read with the list and the figures, not once the charts stand (owner rule 2026-12-12)
  // (the whole workspace's with `workspace_usage`, else the listed subscriptions' - `useTokenUse`)
  const use = useTokenUse(historyRange(rangeId));
  // the charts' code is read beside their data, not after it (06-web.md section 12.2a)
  useChartCode();
  const { page, rows } = state;
  if (state.locked !== null) return <Navigate to={state.locked} replace />;
  return (
    <main className={MAIN} data-testid="subscriptions.page">
      {/* the design's head: the heading alone, "Who used how much" (its one link on the page) and, once there is
          something to switch, "Fable" as its tools (owner, 2026-12-11) - no sentence below the heading */}
      {/* "Who used how much" is the tool of the card "Model availability"; while the page shows no card, of the head */}
      <PageHead
        info={
          <Info topic={t('subscriptions.title')} testId="subscriptions.info">
            {t('subscriptions.intro')}
          </Info>
        }
        title={t('subscriptions.title')}
        tools={
          <>
            {!(page !== null && page.entries.size > 0) && (
              <Link className={LINK} to="/subscriptions/usage" data-testid="subscriptions.usage.link">
                {t('subscriptions.usage.link')}
              </Link>
            )}
            {/* "Fable only" is the tool of the card "Model availability"; while the page shows no card, of the head */}
            {state.listed && !(page !== null && page.entries.size > 0) && <FableSwitch state={state} />}
          </>
        }
        testId="subscriptions.head"
      />
      <SubscriptionsLoadState {...state.load} />
      {page !== null && page.entries.size === 0 && (
        <>
          <p className="text-gray-700" data-testid="subscriptions.empty">
            {t('subscriptions.empty')}
          </p>
          <UrgencyHoldsLine holds={state.read.summary?.urgencyHolds ?? null} />
          {/* the page lists no subscription (no course): the token use per hour of other people's subscriptions, with
              the range switch of its own (SUB-HOURS), open like the charts of a page with subscriptions; the page's
              only chart, so no section of its own around it */}
          <section
            className="flex min-w-0 flex-col"
            aria-label={t('subscriptions.hours.title')}
            data-testid="subscriptions.charts"
          >
            <TokenUseChart
              range={historyRange(rangeId)}
              onRange={setRangeId}
              hours={use.hours}
              workspace={use.workspace}
            />
          </section>
        </>
      )}
      {/* the login stays while a variant just switched to is read: it depends on the rows, not on a variant */}
      {state.listed && <LoginSection state={state} />}
      {/* the members' addresses of the own records this load could not store: one line per kind with how many and
          the step, each record's own row says why (ADR-1892 section 6c, `AddressOutcomes`) */}
      <AddressOutcomes outcomes={state.addresses} testId="subscriptions.addresses" />
      {/* the subscriptions of the user's organizations that wait for an admin's login or check (ADR-1892): the first
          ten, then the way to the full list of the waiting ones */}
      <OrgSubscriptions now={state.now} />
      {page !== null && page.entries.size > 0 && (
        // owner, 2026-12-11 (amends ADR-796 C6 for this page): the figures, then the charts open at the top, then only
        // the subscriptions that need an action; the list itself is closed (`?charts=1` of older links is ignored)
        <AddressNotes.Provider value={state.notes}>
          <Availability state={state} variant={page.variant} found={page.entries} asking={page.asking}>
            <Charts
              state={state}
              variant={page.variant}
              rangeId={rangeId}
              onRange={setRangeId}
              use={use}
              foresee={foresee}
              onForesee={setForesee}
              attention={countsNeedAttention(overviewCounts(page.entries, page.variant, page.asking))}
            />
          </Availability>
          <Rows state={state} variant={page.variant} found={page.entries} asking={page.asking} />
        </AddressNotes.Provider>
      )}
      {/* with subscriptions listed, "Add subscription" stands on the row of the closed list (`Rows`) */}
      {rows !== null && (page === null || page.entries.size === 0) && <AddLink />}
    </main>
  );
}

const isOrder = (value: string | null): value is SortOrder =>
  value !== null && (SORT_ORDERS as readonly string[]).includes(value);

/** The body of the full list for the view of its address: the categories in three levels, or why there are none. */
function AllBody({ state, view }: { readonly state: PageState; readonly view: ListView }) {
  const { t } = useTexts();
  const { page, rows, now, fable } = state;
  // "Sort by" (2026-12-04): alphabetical by default; the search narrows the subscriptions of the second level
  const order: SortOrder = isOrder(view.sort) ? view.sort : 'name';
  // the hub's keys of the ones that ask their owner: the number "action needed" of every line counts by them
  const shown = useMemo(
    () =>
      page === null
        ? null
        : { entries: page.entries, order, orders: page.variant.orders, query: view.query, asking: page.asking },
    [page, order, view.query],
  );
  return (
    <>
      <SubscriptionsLoadState {...state.load} />
      {page !== null && page.entries.size === 0 && (
        <p className="text-gray-700" data-testid="subscriptions.empty">
          {t('subscriptions.empty')}
        </p>
      )}
      {state.listed && <LoginSection state={state} />}
      {page !== null && shown !== null && page.entries.size > 0 && (
        <SectionList sections={page.variant.sections} shown={shown} now={now} fable={fable} onLogin={state.onLogin} />
      )}
      {rows !== null && <AddLink />}
    </>
  );
}

/** The rows a move of the window of the waiting ones adds, and the most it renders (as `FullListPage` does). */
const WAITING_PAGE = 25;
const WAITING_MAX_ROWS = 200;

/** The order of the full list of the waiting ones without `?sort=`: the hub's order of "least free first", in which
 *  the landing page lists them, as its first choice of "Sort by". */
const WAITING_SORTS: readonly SortOrder[] = ['least-free', 'name', 'usable-again'];

/** The full list filtered to exactly the waiting ones (`/subscriptions/all?waiting=1`, ADR-796 C3–C5): every
 *  subscription the figure "Action needed" counts (`waiting`: the page's rows whose key the hub names in
 *  `owner_requests`), searched and ordered as the three levels are (`shownEntries`; the least free first without a
 *  choice), windowed (`WindowedList`), each with its action. The way to it is "Show all {n}" beside the closed line of
 *  the waiting list of `/subscriptions`, shown when more wait than that line holds. */
function WaitingBody({ state, view }: { readonly state: PageState; readonly view: ListView }) {
  const { t, locale, fullName } = useTexts();
  const { page, now, onLogin } = state;
  const order: SortOrder = isOrder(view.sort) ? view.sort : WAITING_SORTS[0]!;
  // the hub's set; the search only narrows it and the order only orders it
  const named = useMemo(
    () => (page === null ? [] : waiting(page.entries, page.variant, page.asking).map((entry) => entry.account.key)),
    [page],
  );
  const items = useMemo(
    () =>
      page === null
        ? []
        : shownEntries(
            { entries: page.entries, order, orders: page.variant.orders, query: view.query, asking: page.asking },
            named,
            fullName,
            locale,
          ).map((entry): OverviewEntry => ({ entry, now, onLogin })),
    [page, order, view.query, named, fullName, locale, now, onLogin],
  );
  const orgView = useMemo(() => ({ query: view.query, order }), [view.query, order]);
  const count = (value: number) => formatNumber(value, locale);
  return (
    <>
      <SubscriptionsLoadState {...state.load} />
      {state.listed && <LoginSection state={state} />}
      {/* every subscription of the user's organizations that waits for an admin's login or check (ADR-1892), with
          the search and the order of this page */}
      <OrgSubscriptions now={now} view={orgView} />
      {page !== null && (
        <>
          <p className="text-sm text-gray-600" role="status" data-testid="subscriptions.waiting.count">
            {view.query !== ''
              ? t('calm.list.count.filtered', { shown: count(items.length), total: count(named.length) })
              : named.length === 1
                ? t('calm.list.count.one')
                : t('calm.list.count', { count: count(named.length) })}
          </p>
          <WindowedList
            listId="subscriptions.waiting"
            items={items}
            getKey={overviewKey}
            Row={OverviewRow}
            rowAttributes={overviewAttributes}
            newest="start"
            page={WAITING_PAGE}
            maxRows={WAITING_MAX_ROWS}
            testId="subscriptions.waiting.list"
            className="flex flex-col divide-y divide-gray-100 rounded-lg border border-gray-200 bg-white"
            rowClassName="min-w-0 px-4 py-2"
            empty={
              <p className="text-sm text-gray-600" data-testid="subscriptions.waiting.none">
                {t(named.length > 0 ? 'calm.list.none' : 'subscriptions.waiting.none')}
              </p>
            }
          />
        </>
      )}
    </>
  );
}

export function SubscriptionsAllScreen() {
  const { t } = useTexts();
  // the full list shows no chart: its figures are read without a course
  const state = useSubscriptionsPage(null);
  const { fable } = state;
  // the filter "Action needed" (`?waiting=1`, ADR-796 C5): the full list of exactly the waiting ones (`WaitingBody`)
  // in place of the three levels; its chip and "Reset" lead back to the whole full list
  const [waitingValue] = useQueryParam(WAITING_KEY);
  const only = waitingValue === '1';
  const sorts = useMemo<readonly SortChoice[]>(
    () => (only ? WAITING_SORTS : SORT_ORDERS).map((id) => ({ id, label: t(`subscriptions.sort.${id}`) })),
    [t, only],
  );
  const filters = useMemo<readonly FilterDef[]>(
    () => [
      {
        key: WAITING_KEY,
        label: t('subscriptions.figure.asking'),
        options: [{ value: '1', label: t('subscriptions.acting') }],
      },
    ],
    [t],
  );
  if (state.locked !== null) return <Navigate to={state.locked} replace />;
  // the search, the order, the filter and the switch "Fable" only once there is something to search, order, filter and
  // switch
  const { listed } = state;
  return (
    // the shell of every full list (ADR-796: way back, heading, marker, search, filter and order in the address) around
    // a body of its own – the three levels are no flat list of rows
    <FullListPage
      title={t(only ? 'subscriptions.acting' : 'subscriptions.all.title')}
      back={{ to: `/subscriptions${fable ? `?${FABLE_KEY}=1` : ''}`, label: t('subscriptions.title') }}
      search={listed}
      searchLabel={t('subscriptions.all.search')}
      localSearch
      {...(listed && { sorts, filters, intro: <FableSwitch state={state} /> })}
      // each own record's row says why its address was not stored for the members (`AddressNote`), as on the landing
      // page
      body={(view) => (
        <AddressNotes.Provider value={state.notes}>
          {only ? <WaitingBody state={state} view={view} /> : <AllBody state={state} view={view} />}
        </AddressNotes.Provider>
      )}
      testId="subscriptions.all"
    />
  );
}
