// The page "My subscriptions" (`/subscriptions`, rule E-30, KOR-68): every subscription once (06-web.md section 12.3b,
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
// "Fable", with the preview of the next 7 days (ADR-091 section 3d: how each line recovers without further use, and
// when it reaches 50, 75 and 100 % free). Only the user reads it (the data are the user's own, `loadSubscriptions`).
// "Add subscription" and "Log in now" open the login dialogs of KOR-69 (ADR-090 section 2: the login runs on a
// platform device, the user opens the link and pastes the code). A subscription is never "not readable" (2026-12-01):
// one that needs something says what (`NeedLine`: "Login needed – log in now · for 13 h", why below); the button opens
// its login on this page – automatic for one with its own mailbox, so the provider's check for humans is shown here –,
// `?login=<id>` (the home page's "Needs your decision", a notification) opens it at once, and the own subscription's
// login is in the settings. Name, note, use, log out and remove are in the
// settings section "Claude subscriptions". Below, "Who used how much" (ADR-103, `UsageOverview`): the people who used
// the user's subscriptions, and the user's own use of other people's.
import { type ReactNode, useCallback, useEffect, useMemo, useState } from 'react';
import { Navigate, useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { forFable, LOGIN_PARAM, loginPath, sections } from '../../../core/subscriptions/subscriptions';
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
import { useSubscriptions } from '../../subscriptions/useSubscriptions';
import '../../../core/i18n/lazy/subscription-login';

const COLUMNS = [
  'provider',
  'account',
  'label',
  'status',
  'note',
  'use',
  'listed',
  'plan',
  'free',
  'reset',
  'device',
  'checked',
  'changed',
] as const;

function useText(row: SubscriptionRow): string {
  const { t } = useTexts();
  if (row.use === null) return '—';
  if (row.use === 'own') return t('subscriptions.use.own');
  const parts = [
    ...(row.use.pool ? [t('subscriptions.use.pool')] : []),
    ...(row.use.orgs.length > 0 ? [t('subscriptions.use.orgs', { n: row.use.orgs.length })] : []),
  ];
  return parts.length === 0 ? t('subscriptions.use.measure') : parts.join(', ');
}

function Row({
  row,
  now,
  onLogin,
}: {
  readonly row: SubscriptionRow;
  readonly now: number;
  readonly onLogin: OnLogin;
}) {
  const { t, age, rowName } = useTexts();
  const when = useWhen();
  // the one figure; the windows one by one are the third level of the provider list (rule of 2026-11-30)
  const figure = accountFree(row, now);
  const only = viewOnly(row);
  const cell = 'px-2 py-1';
  let resetCell: ReactNode = '—';
  if (figure !== null) {
    resetCell = <span className="block whitespace-nowrap">{when(figure, now, only, '—')}</span>;
  }
  return (
    <tr className="border-t border-gray-200 align-top" data-testid="subscriptions.row" data-key={row.key}>
      <td className={cell}>{providerName(row.provider)}</td>
      <td className={cell}>{row.email ?? '—'}</td>
      <td className={cell}>{rowName(row)}</td>
      <td className={cell} data-testid="subscriptions.row.status">
        {/* never "not readable": what is to be done, with its button and since when (2026-12-01) */}
        {row.need !== null ? (
          <NeedLine row={row} now={now} onLogin={onLogin} />
        ) : (
          t(`subscriptions.status.${row.status}`, { code: row.code ?? '' })
        )}
        {/* a further subscription without a token logs in again */}
        {row.status === 'not_logged_in' && row.source === 'record' && !row.primary && (
          <button
            type="button"
            className="ml-2 underline"
            onClick={() => onLogin(row)}
            data-testid="subscriptions.row.login"
          >
            {t('subscriptions.login')}
          </button>
        )}
      </td>
      <td className={cell}>{row.note ?? '—'}</td>
      <td className={cell}>{useText(row)}</td>
      <td className={cell}>{t(`subscriptions.source.${row.source}`)}</td>
      <td className={cell}>{row.state ?? '—'}</td>
      <td className={cell} data-testid="subscriptions.row.free">
        {figure === null ? (
          only ? (
            <ViewOnlyMark testId="subscriptions.row.view-only" />
          ) : (
            '—'
          )
        ) : (
          <span className="block font-semibold whitespace-nowrap" data-testid="subscriptions.row.figure">
            {percent(figure.freePercent)} ·{' '}
            {only ? (
              <ViewOnlyMark testId="subscriptions.row.view-only" />
            ) : (
              t(figure.usable ? 'subscriptions.state.usable' : 'subscriptions.state.unusable')
            )}
          </span>
        )}
      </td>
      <td className={cell} data-testid="subscriptions.row.reset">
        {resetCell}
      </td>
      <td className={cell}>
        {row.source === 'operator'
          ? t('subscriptions.by.file')
          : row.reading === null
            ? '—'
            : t('subscriptions.by.device')}
      </td>
      <td className={cell}>{row.reading === null ? '—' : age(row.reading.fetchedAt, now)}</td>
      <td className={cell}>{row.changedAt === null ? '—' : age(row.changedAt, now)}</td>
    </tr>
  );
}

function Table({
  rows,
  now,
  onLogin,
}: {
  readonly rows: readonly SubscriptionRow[];
  readonly now: number;
  readonly onLogin: OnLogin;
}) {
  const { t } = useTexts();
  return (
    <div
      className="overflow-x-auto rounded border border-gray-200 bg-white"
      // the table scrolls sideways on a phone: keyboard users reach it, and it is named (axe scrollable-region-focusable)
      tabIndex={0}
      role="region"
      aria-label={t('subscriptions.title')}
      data-testid="subscriptions.table"
    >
      <table className="w-full min-w-[56rem] text-left text-sm">
        <thead className="bg-gray-100">
          <tr>
            {COLUMNS.map((column) => (
              <th key={column} scope="col" className="px-2 py-1 font-semibold whitespace-nowrap">
                {t(`subscriptions.col.${column}`)}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <Row key={row.key} row={row} now={now} onLogin={onLogin} />
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function SubscriptionsScreen() {
  const { app } = useAppEnv();
  const { t, rowName } = useTexts();
  const location = useLocation();
  const unlocked = useStore((state) => state.session.phase === 'unlocked', app.store);
  const { rows, error, reload } = useSubscriptions();
  const now = useNow(true, TICK_MS);
  const [sorted, setSorted] = useState(false);
  // ADR-091 section 3a: off, no Fable information; on, everything as if only Fable were used
  const [fable, setFable] = useState(false);
  const [adding, setAdding] = useState<'none' | 'one' | 'several'>('none');
  // KOR-73: several at once only with a device that logs them in side by side
  const parallel = useParallel();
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
  // the own subscription logs in in the settings: a link to it (the hub's notification names its ID) goes there
  const own = rows?.find((row) => row.key === loginKey && row.source === 'record' && row.primary) ?? null;
  useEffect(() => {
    if (own !== null) void navigate(loginPath(own));
  }, [own, navigate]);
  if (!unlocked) return <Navigate to={loginTarget(location.pathname, location.search)} replace />;
  return (
    <main
      className="dw-simple-page mx-auto flex w-full min-w-0 max-w-5xl flex-col gap-4"
      data-testid="subscriptions.page"
    >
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
        <FreeChart rows={rows} fable={fable} now={now} />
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
