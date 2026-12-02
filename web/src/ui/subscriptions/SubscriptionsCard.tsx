// The card "My subscriptions" on the home page and in the settings section "Model access and quotas" (rule E-30,
// KOR-68): the provider rows of every subscription of the user, measured centrally, collapsed and opened per provider;
// a link to the full page. Its provider line is the one count of the subscriptions (ADR-091 section 3b). Without any subscription it
// shows the way to add one. Hidden while the first load runs and when the hub cannot answer (an older release has no
// such route): the situation view stays as it was. A subscription that needs something says what, with the link to its
// login and since when (`NeedLine`), never "not readable".
import { Link } from 'react-router-dom';
import { forFable, providerGroups } from '../../core/subscriptions/subscriptions';
import { useNow } from '../countdown/useNow';
import { ProviderList } from './ProviderList';
import { TICK_MS, useTexts } from './texts';
import { type SubscriptionsState, useSubscriptions } from './useSubscriptions';

/** `state`: the subscriptions the home page loads once for the card and for "Needs your decision"; without it the
 *  card loads them itself. */
export function SubscriptionsCard({ state }: { readonly state?: SubscriptionsState }) {
  return state === undefined ? <OwnCard /> : <Card state={state} />;
}

function OwnCard() {
  return <Card state={useSubscriptions()} />;
}

function Card({ state }: { readonly state: SubscriptionsState }) {
  const { t } = useTexts();
  const { rows } = state;
  const now = useNow(true, TICK_MS);
  if (rows === null) return null;
  return (
    <section
      className="flex flex-col gap-2 rounded border border-gray-200 bg-gray-50 p-3"
      aria-labelledby="home-subscriptions"
      data-testid="subscriptions.card"
    >
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 id="home-subscriptions" className="text-lg font-semibold">
          {t('subscriptions.title')}
        </h2>
        <Link to="/subscriptions" className="flex min-h-11 items-center underline" data-testid="subscriptions.card.all">
          {t('subscriptions.all')}
        </Link>
      </div>
      {rows.length === 0 ? (
        <div className="flex flex-col gap-1 text-gray-700" data-testid="subscriptions.card.empty">
          <p>{t('subscriptions.empty')}</p>
          {/* a full touch target on a phone, not a link inside the sentence */}
          <Link
            to="/subscriptions"
            className="flex min-h-11 items-center self-start underline"
            data-testid="subscriptions.card.add"
          >
            {t('subscriptions.add')}
          </Link>
        </div>
      ) : (
        // the card has no switch "Fable": it shows what the page shows with it off (ADR-091 section 3a)
        <ProviderList groups={providerGroups(forFable(rows, false), now)} now={now} />
      )}
    </section>
  );
}
