// The sub-page "Who used how much" of "My subscriptions" (`/subscriptions/usage`, ADR-103, 2026-12-02): the overview
// `UsageOverview` – the people who used the user's subscriptions and the user's own use of other people's – moved off
// the page `/subscriptions`, which links here; a link leads back. The same rule as the page: only the unlocked user,
// and the overview only once the user's subscriptions are read (it names each table by its subscription); the heading
// and the explanation stand at once. Its usage is read only here, when this page is open; the page is loaded lazily
// like the other screens.
import { Link, Navigate, useLocation } from 'react-router-dom';
import { useNow } from '../../countdown/useNow';
import { useStore } from '../../hooks/useStore';
import { useAppEnv } from '../../shell/context';
import { loginTarget } from '../../shell/guard';
import { useReason } from '../../settings/sections/github/reason';
import { TICK_MS, useTexts } from '../../subscriptions/texts';
import { UsageHeader, UsageOverview } from '../../subscriptions/UsageOverview';
import { useSubscriptions } from '../../subscriptions/useSubscriptions';

export function SubscriptionUsageScreen() {
  const { app } = useAppEnv();
  const { t } = useTexts();
  const reason = useReason();
  const location = useLocation();
  const unlocked = useStore((state) => state.session.phase === 'unlocked', app.store);
  const { rows, error, reload } = useSubscriptions();
  const now = useNow(true, TICK_MS);
  if (!unlocked) return <Navigate to={loginTarget(location.pathname, location.search)} replace />;
  return (
    <main className="mx-auto flex w-full min-w-0 max-w-5xl flex-col gap-4 p-4" data-testid="subscriptions.usage.page">
      <Link
        className="inline-flex min-h-11 items-center self-start text-sm text-gray-700 underline"
        to="/subscriptions"
        data-testid="subscriptions.usage.back"
      >
        {t('subscriptions.usage.back')}
      </Link>
      <UsageHeader />
      {error !== null && (
        <p role="alert" data-testid="subscriptions.load-failed" data-code={error}>
          {t('subscriptions.load-failed', { reason: reason(error) })}{' '}
          <button type="button" className="min-h-11 underline" onClick={reload} data-testid="subscriptions.reload">
            {t('subscriptions.reload')}
          </button>
        </p>
      )}
      {rows === null && error === null && <p data-testid="subscriptions.loading">{t('subscriptions.loading')}</p>}
      {rows !== null && <UsageOverview rows={rows} now={now} />}
    </main>
  );
}
