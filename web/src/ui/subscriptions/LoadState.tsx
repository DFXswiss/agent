// The load state of the user's subscriptions (`useSubscriptions`) on the page "My subscriptions" and its sub-page "Who
// used how much": while they are read "Loading the subscriptions…", a failed read with its reason and "Reload", nothing
// once they are there - but a hidden mark while the records of the list are still opened (`opening`: the rows stand,
// their names follow).
import { opening, type SubscriptionRow } from '../../core/subscriptions/subscriptions';
import { useReason } from '../settings/sections/github/reason';
import { useTexts } from './texts';

export function SubscriptionsLoadState({
  rows,
  error,
  reload,
}: {
  readonly rows: readonly SubscriptionRow[] | null;
  readonly error: string | null;
  readonly reload: () => void;
}) {
  const { t } = useTexts();
  const reason = useReason();
  if (error !== null)
    return (
      <p role="alert" data-testid="subscriptions.load-failed" data-code={error}>
        {t('subscriptions.load-failed', { reason: reason(error) })}{' '}
        <button type="button" className="min-h-11 underline" onClick={reload} data-testid="subscriptions.reload">
          {t('subscriptions.reload')}
        </button>
      </p>
    );
  if (rows === null) return <p data-testid="subscriptions.loading">{t('subscriptions.loading')}</p>;
  if (rows.some(opening)) return <span hidden data-testid="subscriptions.opening" />;
  return null;
}
