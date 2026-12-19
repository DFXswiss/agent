// The public page of the offers and prices at `/offers` (06-web.md section 2.4b, KONZEPT E-84 point 8), linked from the
// hero and the header of the landing page: what an agent gets to work on its own (an Ubuntu VM on request, a whole Mac
// mini, more than one's own hardware) and what it costs - the sizes, the Mac and the calculator, every figure from the
// hub's public route (`Offers.tsx`). One purpose, in the app's shell like the security page; nothing of a user is read.
import '../../../core/i18n/lazy/offers';
import { useI18n } from '../../i18n';
import { VmOffers } from './Offers';

const ENVIRONMENTS = ['ubuntu', 'mac', 'scale'] as const;

/** What an agent gets to work on its own: three short items, without prices (those follow below). */
function Environments() {
  const { t } = useI18n();
  return (
    <section className="flex flex-col gap-4" aria-labelledby="offers-environments" data-testid="offers.environments">
      <h2 id="offers-environments" className="text-xl font-semibold">
        {t('offers.environments.title')}
      </h2>
      <ul className="grid gap-4 md:grid-cols-3">
        {ENVIRONMENTS.map((id) => (
          <li
            key={id}
            className="flex flex-col gap-1 rounded-lg border border-gray-200 bg-white p-4"
            data-testid={`offers.environments.${id}`}
          >
            <h3 className="font-semibold">{t(`offers.environments.${id}.title`)}</h3>
            <p className="text-gray-700">{t(`offers.environments.${id}.body`)}</p>
          </li>
        ))}
      </ul>
    </section>
  );
}

export function OffersScreen() {
  const { t } = useI18n();
  return (
    <main className="mx-auto flex w-full max-w-4xl flex-col gap-6 p-4" data-testid="offers.screen">
      <div className="flex flex-col gap-2">
        <h1 className="text-2xl font-bold tracking-tight">{t('offers.title')}</h1>
        <p className="text-gray-700">{t('offers.lead')}</p>
      </div>
      <Environments />
      <section className="flex flex-col gap-4" aria-labelledby="offers-prices" data-testid="offers.prices">
        <h2 id="offers-prices" className="text-xl font-semibold">
          {t('offers.prices.title')}
        </h2>
        <VmOffers />
      </section>
    </main>
  );
}
