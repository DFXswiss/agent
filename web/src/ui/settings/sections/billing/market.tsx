// The parts of a market price (ADR-477 section 7) the section "Credit and usage" and the list page of the market prices
// share: the name of the price - one not in force names itself as the previous rate -, its price and its source.
import { useCallback } from 'react';
import { exactTime } from '../../../../core/calm/time';
import type { MarketPrice, MarketPrices } from '../../../../core/consumption/prices';
import { parseTime } from '../../../../core/encoding/time';
import { localTimeZone } from '../../../../core/i18n';
import { useI18n } from '../../../i18n';

/** The name of a price as the prototype words it. */
export function useMarketName(inForce: MarketPrices['inForce']): (price: MarketPrice) => string {
  const { t } = useI18n();
  return useCallback(
    (price) => {
      const resource = t(`billing.market.resource.${price.resource}`);
      return inForce[price.resource] === price.priceId ? resource : t('billing.market.previous', { resource });
    },
    [t, inForce],
  );
}

export function MarketAmount({ price }: { readonly price: MarketPrice }) {
  const { t } = useI18n();
  const unit = t(`billing.market.unit.${price.unit}`);
  return <>{t('billing.market.price.value', { price: price.priceUsd, unit })}</>;
}

export function MarketSource({ price }: { readonly price: MarketPrice }) {
  const { t, locale } = useI18n();
  return (
    <span className="text-sm">
      {t('billing.market.source.value', {
        provider: price.provider,
        product: price.product,
        region: price.region,
        readOn: price.readOn,
      })}{' '}
      <a
        // underlined: inside the sentence of the source a link must not differ by its colour alone (WCAG 1.4.1, axe
        // `link-in-text-block`, which the dark theme's blue fails against the text)
        className="text-blue-800 underline"
        href={price.url}
        target="_blank"
        rel="noreferrer noopener"
        aria-label={t('billing.market.source.label', {
          resource: t(`billing.market.resource.${price.resource}`),
          provider: price.provider,
          validFrom: exactTime(parseTime(price.validFrom), { locale, timeZone: localTimeZone() }),
        })}
      >
        {t('billing.market.source')}
      </a>
    </span>
  );
}
