// The page "My subscriptions" (`/subscriptions`, rule E-30, KOR-68, after the page "Subscriptions" of the local
// dashboard): the provider rows – "detailed" opens all of them and adds the windows one by one, "least free first"
// puts the provider with the least left in its headline (the mean of the one figure of its accounts) first, "Fable"
// (off by default) counts everything as if only Fable were used and shows the week of Fable, off it shows no Fable
// information (`forFable`, ADR-091 section 3a) – and below the table of every subscription: provider, account, name,
// status, note, use, listed, plan, free (the one figure: share left and usable or not; under "detailed" also each
// window, set back), reset (when usable again, or the next reset of the tightest window; under "detailed" each
// window's), device, checked, changed. Only the user reads it (the data are the user's own, `loadSubscriptions`).
// "Add subscription" and "Log in now" open the login dialogs of KOR-69 (ADR-090 section 2: the login runs on a
// platform device, the user opens the link and pastes the code); name, note, use, log out and remove are in the
// settings section "Claude subscriptions". Below, "Who used how much" (ADR-103, `UsageOverview`): the people who used
// the user's subscriptions, and the user's own use of other people's.
import { useMemo, useState } from 'react';
import { Navigate, useLocation } from 'react-router-dom';
import { freePercent } from '../../../core/credentials/quotas';
import {
  accountFree,
  forFable,
  providerGroups,
  providerName,
  type SubscriptionRow,
} from '../../../core/subscriptions/subscriptions';
import { useNow } from '../../countdown/useNow';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';
import { loginTarget } from '../../shell/guard';
import { AddSeveral } from '../../subscriptions/AddSeveral';
import { AddSubscription } from '../../subscriptions/AddSubscription';
import { useParallel } from '../../subscriptions/fields';
import { SubscriptionLogin } from '../../subscriptions/SubscriptionLogin';
import { useReason } from '../../settings/sections/github/reason';
import { ProviderList, percent, TICK_MS, useTexts, useWhen } from '../../subscriptions/ProviderList';
import { UsageOverview } from '../../subscriptions/UsageOverview';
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
  detailed,
  onChanged,
}: {
  readonly row: SubscriptionRow;
  readonly now: number;
  readonly detailed: boolean;
  readonly onChanged: () => void;
}) {
  const { t, age, until, windowName, rowName } = useTexts();
  const when = useWhen();
  const [login, setLogin] = useState(false);
  // the windows one by one only under "detailed", set back below the one figure (rule of 2026-11-30)
  const windows = detailed ? (row.reading?.windows ?? []) : [];
  const figure = accountFree(row, now);
  const minor = 'block whitespace-nowrap text-xs text-gray-600';
  const cell = 'px-2 py-1';
  return (
    <tr className="border-t border-gray-200 align-top" data-testid="subscriptions.row" data-key={row.key}>
      <td className={cell}>{providerName(row.provider)}</td>
      <td className={cell}>{row.email ?? '—'}</td>
      <td className={cell}>{rowName(row)}</td>
      <td className={cell} data-testid="subscriptions.row.status">
        {t(`subscriptions.status.${row.status}`, { code: row.code ?? '' })}
        {row.status === 'not_logged_in' && row.source === 'record' && !row.primary && !login && (
          <button
            type="button"
            className="ml-2 underline"
            onClick={() => setLogin(true)}
            data-testid="subscriptions.row.login"
          >
            {t('subscriptions.login')}
          </button>
        )}
        {login && (
          <SubscriptionLogin
            input={{ subscriptionId: row.key, mode: 'manual' }}
            onDone={() => {
              setLogin(false);
              onChanged();
            }}
            onClose={() => setLogin(false)}
          />
        )}
      </td>
      <td className={cell}>{row.note ?? '—'}</td>
      <td className={cell}>{useText(row)}</td>
      <td className={cell}>{t(`subscriptions.source.${row.source}`)}</td>
      <td className={cell}>{row.state ?? '—'}</td>
      <td className={cell} data-testid="subscriptions.row.free">
        {figure === null ? (
          '—'
        ) : (
          <span className="block font-semibold whitespace-nowrap" data-testid="subscriptions.row.figure">
            {percent(figure.freePercent)} ·{' '}
            {t(figure.usable ? 'subscriptions.state.usable' : 'subscriptions.state.unusable')}
          </span>
        )}
        {windows.map((window) => (
          <span key={window.window} className={minor}>
            {windowName(window.window)}: {percent(freePercent(window.usedPercent, window.resetsAt, now))}
          </span>
        ))}
      </td>
      <td className={cell} data-testid="subscriptions.row.reset">
        {figure === null ? '—' : <span className="block whitespace-nowrap">{when(figure, now) || '—'}</span>}
        {windows.map((window) => (
          <span key={window.window} className={minor}>
            {windowName(window.window)}: {window.resetsAt === null ? '—' : until(window.resetsAt, now)}
          </span>
        ))}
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
  detailed,
  onChanged,
}: {
  readonly rows: readonly SubscriptionRow[];
  readonly now: number;
  readonly detailed: boolean;
  readonly onChanged: () => void;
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
            <Row key={row.key} row={row} now={now} detailed={detailed} onChanged={onChanged} />
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function SubscriptionsScreen() {
  const { app } = useAppEnv();
  const { t } = useTexts();
  const reason = useReason();
  const location = useLocation();
  const unlocked = useStore((state) => state.session.phase === 'unlocked', app.store);
  const { rows, error, reload } = useSubscriptions();
  const now = useNow(true, TICK_MS);
  const [detailed, setDetailed] = useState(false);
  const [sorted, setSorted] = useState(false);
  // ADR-091 section 3a: off, no Fable information; on, everything as if only Fable were used
  const [fable, setFable] = useState(false);
  const [adding, setAdding] = useState<'none' | 'one' | 'several'>('none');
  // KOR-73: several at once only with a device that logs them in side by side
  const parallel = useParallel();
  const shown = useMemo(() => (rows === null ? null : forFable(rows, fable)), [rows, fable]);
  if (!unlocked) return <Navigate to={loginTarget(location.pathname, location.search)} replace />;
  return (
    <main className="mx-auto flex w-full min-w-0 max-w-5xl flex-col gap-4 p-4" data-testid="subscriptions.page">
      <header className="flex flex-col gap-1">
        <h1 className="text-2xl font-semibold">{t('subscriptions.title')}</h1>
        <p className="text-sm text-gray-700">{t('subscriptions.intro')}</p>
      </header>
      {error !== null && (
        <p role="alert" data-testid="subscriptions.load-failed" data-code={error}>
          {t('subscriptions.load-failed', { reason: reason(error) })}{' '}
          <button type="button" className="min-h-11 underline" onClick={reload} data-testid="subscriptions.reload">
            {t('subscriptions.reload')}
          </button>
        </p>
      )}
      {rows === null && error === null && <p data-testid="subscriptions.loading">{t('subscriptions.loading')}</p>}
      {rows !== null && rows.length === 0 && (
        <p className="text-gray-700" data-testid="subscriptions.empty">
          {t('subscriptions.empty')}
        </p>
      )}
      {shown !== null && shown.length > 0 && (
        <>
          <div className="flex flex-wrap gap-x-6">
            <label className="flex min-h-11 items-center gap-2">
              <input
                type="checkbox"
                checked={detailed}
                onChange={(event) => setDetailed(event.target.checked)}
                className="h-4 w-4"
                data-testid="subscriptions.detailed"
              />
              {t('subscriptions.detailed')}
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
          </div>
          <ProviderList groups={providerGroups(shown, now, sorted)} now={now} detailed={detailed} />
          <Table rows={shown} now={now} detailed={detailed} onChanged={reload} />
        </>
      )}
      {rows !== null && <UsageOverview rows={rows} now={now} />}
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
