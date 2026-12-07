// The page "My subscriptions" (`/subscriptions`, rule E-30, KOR-68): every subscription once (06-web.md section 12.3b,
// 2026-12-02), in two categories by its use ("DFX Workspace" – the ones sessions may use – and "View only" – "measure
// only"), each with its own total, in three levels (`SectionList`: the total of the category, a click its
// subscriptions, a click on one its windows, its facts – status, note, use, listed, plan, changed – and the way to the
// settings; the clicks replace the former switch "detailed"). Every figure is the hub's, computed once and shown as it is
// (`useSummary`, `core/subscriptions/summary.ts`, ADR-091 sections 3b-3d as of 2026-12-04: "Ich erwarte nicht von dir,
// dass du das berechnest. Ich erwarte von dir, dass du das nachguckst."); the rows of the list (`loadSubscriptions`) add
// what only the owner can read – name, status, use – and are joined with the figures by key. Every figure has its (i):
// how it is computed, with the numbers of its line (`Why`). "Fable" at the top (off by default; on, every figure on
// all three levels is the one of what is left for Fable – the variant `fable` of the summary –, off no Fable information
// anywhere: ADR-091 section 3a). "Sorted by" (2026-12-04: "Wir brauchen einen Filter, also sortiert nach … am wenigsten
// frei, wieder nutzbar … und natürlich noch eine Version alphabetisch") orders the subscriptions inside every category
// and provider – alphabetical (the default: the own subscription first, then by name), least free or usable now
// first, then the soonest usable again (the hub's orders); it sorts, it never leaves one out. The table that showed the
// same subscriptions a second time is gone: what only it showed is on the third level. At the very top, above the
// categories, the course of "net x% free" over time (`FreeChart`, ADR-091 section 3c, 2026-12-02): one line per
// category and provider, each the total the categories below show, following the switch "Fable", with the preview as
// long as the range, "now" in the middle (ADR-091 section 3d: how each line recovers without further use, and when it
// reaches 50, 75 and 100 % free within 7 days). Only the user reads it (the data are the user's own).
// "Add subscription" and "Log in now" open the login dialogs of KOR-69 (ADR-090 section 2: the login runs on a
// platform device, the user opens the link and pastes the code). A subscription is never "not readable" (2026-12-01):
// one that needs something says what (`NeedLine`: "Login needed – log in now · for 13 h", why below); the button opens
// its login on this page – automatic for one with its own mailbox, so the provider's check for humans is shown here –,
// `?login=<id>` (the home page's "Needs your decision", a notification) opens it at once, and the own subscription's
// login is in the settings. Name, note, use, log out and remove are in the settings section "Claude subscriptions",
// linked from the third level of each subscription. "Who used how much" (ADR-103: the people who used the user's
// subscriptions, and the user's own use of other people's) is the sub-page `/subscriptions/usage`
// (`SubscriptionUsageScreen`), linked below the heading; this page does not read the usage.
import { useCallback, useEffect, useId, useMemo, useState } from 'react';
import { Link, Navigate, useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { LOGIN_PARAM, loginPath } from '../../../core/subscriptions/subscriptions';
import {
  DEFAULT_HISTORY_RANGE,
  entries,
  historyRange,
  SORT_ORDERS,
  type SortOrder,
} from '../../../core/subscriptions/summary';
import { useNow } from '../../countdown/useNow';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';
import { loginTarget } from '../../shell/guard';
import { AddSeveral } from '../../subscriptions/AddSeveral';
import { AddSubscription } from '../../subscriptions/AddSubscription';
import { FreeChart } from '../../subscriptions/FreeChart';
import { useParallel } from '../../subscriptions/fields';
import { SubscriptionLogin } from '../../subscriptions/SubscriptionLogin';
import { SubscriptionsLoadState } from '../../subscriptions/LoadState';
import { type OnLogin, SectionList } from '../../subscriptions/ProviderList';
import { TICK_MS, useTexts } from '../../subscriptions/texts';
import { useSubscriptions, useSummary } from '../../subscriptions/useSubscriptions';
import '../../../core/i18n/lazy/subscription-login';

export function SubscriptionsScreen() {
  const { app } = useAppEnv();
  const { t, rowName } = useTexts();
  const location = useLocation();
  const unlocked = useStore((state) => state.session.phase === 'unlocked', app.store);
  const { rows, error, reload } = useSubscriptions();
  const now = useNow(true, TICK_MS);
  // "Sorted by" (2026-12-04): alphabetical by default, the page's order before
  const [order, setOrder] = useState<SortOrder>('name');
  const sortId = useId();
  // ADR-091 section 3a: off, no Fable information; on, everything as if only Fable were used
  const [fable, setFable] = useState(false);
  // the range of the chart: the summary is read with its window (ADR-091 section 3c)
  const [rangeId, setRangeId] = useState(DEFAULT_HISTORY_RANGE);
  const read = useSummary(rows, rangeId);
  const [adding, setAdding] = useState<'none' | 'one' | 'several'>('none');
  // KOR-73: several at once only with a device that logs them in side by side
  const parallel = useParallel();
  const variant = read.summary === null ? null : fable ? read.summary.fable : read.summary.general;
  // the list joined with the figures of the variant of the switch "Fable", once both are there
  const page = useMemo(
    () =>
      rows === null || variant === null
        ? null
        : { variant, shown: { entries: entries(rows, variant), order, orders: variant.orders } },
    [rows, variant, order],
  );
  const navigate = useNavigate();
  const [search, setSearch] = useSearchParams();
  // the subscription whose login runs on this page (one at a time), by its key
  const [loginKey, setLoginKey] = useState<string | null>(null);
  // every click starts a new login (a new `claude.login`, so a new check for humans when the provider's one ran out)
  const [round, setRound] = useState(0);
  const onLogin = useCallback<OnLogin>(
    (row) => {
      if (row.primary) {
        void navigate(loginPath(row));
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
  const login = rows?.find((row) => row.key === loginKey && row.source === 'record' && !row.primary) ?? null;
  // the own subscription logs in in the settings: a link to it (the hub's notification names its ID) goes there
  const own = rows?.find((row) => row.key === loginKey && row.source === 'record' && row.primary) ?? null;
  useEffect(() => {
    if (own !== null) void navigate(loginPath(own));
  }, [own, navigate]);
  if (!unlocked) return <Navigate to={loginTarget(location.pathname, location.search)} replace />;
  return (
    <main className="mx-auto flex w-full min-w-0 max-w-5xl flex-col gap-4 p-4" data-testid="subscriptions.page">
      <header className="flex flex-col gap-1">
        <h1 className="text-2xl font-semibold">{t('subscriptions.title')}</h1>
        <p className="text-sm text-gray-700">{t('subscriptions.intro')}</p>
        <Link
          className="inline-flex min-h-11 items-center self-start underline"
          to="/subscriptions/usage"
          data-testid="subscriptions.usage.link"
        >
          {t('subscriptions.usage.link')}
        </Link>
      </header>
      {/* the list and its figures: loading until both are there, a failure of either with "Reload" */}
      <SubscriptionsLoadState
        rows={page === null ? null : rows}
        error={error ?? read.error}
        reload={error !== null ? reload : read.reload}
      />
      {page !== null && page.shown.entries.size === 0 && (
        <p className="text-gray-700" data-testid="subscriptions.empty">
          {t('subscriptions.empty')}
        </p>
      )}
      {page !== null && page.shown.entries.size > 0 && (
        <>
          {/* at the very top, above the list: "net free" per category and provider over time (ADR-091 section 3c) */}
          <FreeChart
            variant={page.variant}
            range={historyRange(rangeId)}
            onRange={setRangeId}
            ready={read.range === rangeId}
            fable={fable}
            now={now}
          />
          <div className="flex flex-wrap gap-x-6">
            <label className="flex min-h-11 items-center gap-2">
              <input
                type="checkbox"
                checked={fable}
                onChange={(event) => setFable(event.target.checked)}
                className="h-4 w-4"
                data-testid="subscriptions.fable"
              />
              {t('subscriptions.fable')}
            </label>
            <span className="flex min-h-11 items-center gap-2">
              <label htmlFor={sortId}>{t('subscriptions.sort')}</label>
              <select
                id={sortId}
                className="min-h-11 rounded border border-gray-300 px-2"
                value={order}
                onChange={(event) => setOrder(event.target.value as SortOrder)}
                data-testid="subscriptions.sort"
              >
                {SORT_ORDERS.map((found) => (
                  <option key={found} value={found}>
                    {t(`subscriptions.sort.${found}`)}
                  </option>
                ))}
              </select>
            </span>
          </div>
          {login !== null && (
            <section
              className="flex flex-col gap-1"
              data-testid="subscriptions.login"
              data-key={login.key}
              data-mode={login.mailbox ? 'automatic' : 'manual'}
            >
              <h2 className="font-semibold">{rowName(login)}</h2>
              <SubscriptionLogin
                key={`${login.key}:${round}`}
                // a subscription with its own mailbox logs in automatically: a check for humans is shown here at once
                input={{
                  subscriptionId: login.key,
                  mode: login.mailbox ? 'automatic' : 'manual',
                  ...(login.mailbox && { ownMailbox: true }),
                }}
                onDone={() => {
                  setLoginKey(null);
                  reload();
                }}
                onClose={() => setLoginKey(null)}
              />
            </section>
          )}
          <SectionList sections={page.variant.sections} shown={page.shown} now={now} fable={fable} onLogin={onLogin} />
        </>
      )}
      {rows !== null && (
        <div className="flex flex-col gap-1">
          {adding === 'none' && (
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                className="min-h-11 self-start rounded border border-gray-400 px-4"
                onClick={() => setAdding('one')}
                data-testid="subscriptions.add"
              >
                {t('subscriptions.add')}
              </button>
              {(parallel === true || parallel === null) && (
                <button
                  type="button"
                  className="min-h-11 self-start rounded border border-gray-400 px-4"
                  onClick={() => setAdding('several')}
                  data-testid="subscriptions.add-several"
                >
                  {t('subscription-login.batch')}
                </button>
              )}
            </div>
          )}
          {adding === 'one' && (
            <AddSubscription
              onAdded={() => {
                setAdding('none');
                reload();
              }}
              onClose={() => setAdding('none')}
            />
          )}
          {adding === 'several' && <AddSeveral onAdded={reload} onClose={() => setAdding('none')} />}
        </div>
      )}
    </main>
  );
}
