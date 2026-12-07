// The page "My subscriptions" (`/subscriptions`, rule E-30, KOR-68), the overview of the category "AI subscriptions" and
// the one place of the subscriptions in the app (rule E-61, ADR-642): every subscription once (06-web.md section 12.3b,
// 2026-12-02), in two categories by its use (`sections`: "DFX Workspace" – the ones sessions may use – and "View only"
// – "measure only"), each with its own total, in three levels (`SectionList`: the total of the category, a click its
// subscriptions, a click on one its windows, its facts – status, note, use, listed, plan, changed – and the way to the
// settings; the clicks replace the former switch "detailed"). Every figure has its (i): how it is computed, with the
// numbers of its line (`Why`). "Fable" at the top (off by default; on, every figure on all three levels is computed only
// on what is left for Fable – 5 hours × the fuller of the week and the week of Fable –, off no Fable information
// anywhere: `forFable`, ADR-091 section 3a); "least free first" puts the provider and the subscription with the least
// left first. The table that showed the same subscriptions a second time is gone: what only it showed is on the third
// level. At the very top, above the categories, the course of "net x% free" over time (`FreeChart`, ADR-091 section
// 3c, 2026-12-02): one line per category and provider, each the total the categories below show, following the switch
// "Fable", with the preview as long as the range, "now" in the middle (ADR-091 section 3d: how each line recovers
// without further use, and when it reaches 50, 75 and 100 % free within 7 days). Only the user reads it (the data are
// the user's own and, apart, those of other owners the user's sessions may use, grouped by organization, one shared
// with an organization named by its owner, one of the operator's pool by nobody: `loadSubscriptions`, ADR-703,
// ADR-754). Below it the token use per hour as bars over the range of its switch (`HoursChart`, SUB-HOURS: the hub's
// hourly sums of the tokens the usage overview counts).
// "Log in now" opens the login dialog of KOR-69 (ADR-090 section 2: the login runs on a platform device, the user opens
// the link and pastes the code); "Add subscription" leads to the page "Manage subscriptions", the one place of its form
// (ADR-642). A subscription is never "not readable" (2026-12-01):
// one that needs something says what (`NeedLine`: "Login needed – log in now · for 13 h", why below); the button opens
// its login on this page – automatic for one with its own mailbox, so the provider's check for humans is shown here –,
// `?login=<id>` (the home page's "Needs your decision", a notification) opens it at once, and the own subscription's
// login is in its credentials on the page "Model access". Name, note, use, log out and remove are on the page "Manage
// subscriptions", linked from the third level of each subscription. "Who used how much" (ADR-103: the people who used the user's
// subscriptions, and the user's own use of other people's) is the sub-page `/subscriptions/usage`
// (`SubscriptionUsageScreen`), linked below the heading; this page does not read that overview
// (`GET /v1/me/subscriptions/usage`), only the hub's hourly sums of the bar chart (`HoursChart`).
import { useCallback, useEffect, useMemo, useState } from 'react';
import { Link, Navigate, useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { DEFAULT_HISTORY_RANGE, historyRange } from '../../../core/subscriptions/history';
import { forFable, LOGIN_PARAM, loginPath, sections } from '../../../core/subscriptions/subscriptions';
import { useNow } from '../../countdown/useNow';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';
import { loginTarget } from '../../shell/guard';
import { FreeChart } from '../../subscriptions/FreeChart';
import { HoursChart } from '../../subscriptions/HoursChart';
import { SubscriptionLogin } from '../../subscriptions/SubscriptionLogin';
import { SubscriptionsLoadState } from '../../subscriptions/LoadState';
import { type OnLogin, SectionList } from '../../subscriptions/ProviderList';
import { TICK_MS, useTexts } from '../../subscriptions/texts';
import { useSubscriptions } from '../../subscriptions/useSubscriptions';
import '../../../core/i18n/lazy/subscription-login';

export function SubscriptionsScreen() {
  const { app } = useAppEnv();
  const { t, rowName } = useTexts();
  const location = useLocation();
  const unlocked = useStore((state) => state.session.phase === 'unlocked', app.store);
  const { rows, error, reload } = useSubscriptions();
  const now = useNow(true, TICK_MS);
  const [sorted, setSorted] = useState(false);
  // the range of the course of "net free", which the bars of the token use per hour follow
  const [rangeId, setRangeId] = useState(DEFAULT_HISTORY_RANGE);
  // ADR-091 section 3a: off, no Fable information; on, everything as if only Fable were used
  const [fable, setFable] = useState(false);
  const shown = useMemo(() => (rows === null ? null : forFable(rows, fable)), [rows, fable]);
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
  // the own subscription logs in in its credentials on "Model access": a link to it (the hub's notification names its
  // ID) goes there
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
      <SubscriptionsLoadState rows={rows} error={error} reload={reload} />
      {rows !== null && rows.length === 0 && (
        <p className="text-gray-700" data-testid="subscriptions.empty">
          {t('subscriptions.empty')}
        </p>
      )}
      {rows !== null && rows.length > 0 && (
        // at the very top, above the list: "net free" per category and provider over time (ADR-091 section 3c)
        <FreeChart rows={rows} fable={fable} now={now} rangeId={rangeId} onRange={setRangeId} />
      )}
      {rows !== null && (
        // below it the token use per hour over the same range (SUB-HOURS); when the page lists no subscription (no
        // course) the use of other people's, with the range switch of its own
        <HoursChart range={historyRange(rangeId)} onRange={rows.length > 0 ? undefined : setRangeId} />
      )}
      {shown !== null && shown.length > 0 && (
        <>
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
            <label className="flex min-h-11 items-center gap-2">
              <input
                type="checkbox"
                checked={sorted}
                onChange={(event) => setSorted(event.target.checked)}
                className="h-4 w-4"
                data-testid="subscriptions.sort"
              />
              {t('subscriptions.sort')}
            </label>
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
          <SectionList sections={sections(shown, now, sorted)} now={now} fable={fable} onLogin={onLogin} />
        </>
      )}
      {rows !== null && (
        // adding one or several is the form of the page "Manage subscriptions", its one place (rule E-61, ADR-642)
        <Link
          className="inline-flex min-h-11 items-center self-start underline"
          to="/subscriptions/manage"
          data-testid="subscriptions.add"
        >
          {t('subscriptions.add')}
        </Link>
      )}
    </main>
  );
}
