// Settings section "Credit and usage" (12-billing.md section 9, ADR-062 section 7): the active organization's balance,
// a clear notice when the credit is used up, the prices in force, the credit history and the consumption per day, per
// workgroup and, when the hub sends it, per person (ADR-083) (`GET /v1/orgs/{org}/billing`). There is no payment and
// no top-up: the operator adds credit. The lists are small by construction (ADR-086 section 1): the price list in
// force, the newest 100 credit entries (a note says when older ones exist), 30 days, one row per workgroup of the
// organization and one per person. An admin also sees the market price list of the USD equivalent with the source of
// every price (ADR-477 section 7, `GET /v1/orgs/{org}/market-prices`; the operator's list, small by construction).
import { useCallback, useEffect, useState } from 'react';
import {
  formatRuntime,
  formatUsd,
  loadOrgBilling,
  type Consumption,
  type OrgBilling,
} from '../../../../core/billing/billing';
import { loadMarketPrices, type MarketPrices } from '../../../../core/consumption/prices';
import { parseTime } from '../../../../core/encoding/time';
import { formatEventTime, localTimeZone } from '../../../../core/i18n';
import { useNow } from '../../../countdown/useNow';
import { requestErrorCode } from '../../../../core/requests/client';
import type { SettingsSection } from '../../../registries/settings-sections';
import { useFreshReload } from '../../../hooks/useFreshReload';
import { REFRESH_MS as CREDIT_REFRESH_MS } from '../../../shell/header/billing';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import { useAppEnv } from '../../../shell/context';
import { ActiveOrg } from '../../ActiveOrg';
import { MARKET_ANCHOR } from '../../pages';
import { PeopleUsage } from '../../../task-tabs/people';
import { useReason } from '../github/reason';

function UsageRows({
  rows,
  testid,
}: {
  readonly rows: readonly (Consumption & { readonly label: string })[];
  readonly testid: string;
}) {
  const { t, locale } = useI18n();
  if (rows.length === 0) return <p data-testid={`${testid}.empty`}>{t('billing.usage.empty')}</p>;
  return (
    <ul data-testid={testid}>
      {rows.map((row) => (
        <li key={row.label}>
          {t('billing.usage.row', {
            label: row.label,
            total: formatUsd(row.totalMicroUsd, locale),
            tokens: formatUsd(row.tokensMicroUsd, locale),
            runtime: formatUsd(row.runtimeMicroUsd, locale),
          })}
        </li>
      ))}
    </ul>
  );
}

function Details({ billing, org }: { readonly billing: OrgBilling; readonly org: string }) {
  const { t, locale } = useI18n();
  return (
    <>
      <p className="text-xl" data-testid="billing.balance" data-exhausted={billing.exhausted ? 'yes' : 'no'}>
        {t('billing.balance')}: {formatUsd(billing.balanceMicroUsd, locale)}
      </p>
      {billing.exhausted && (
        <p role="alert" className="text-red-700" data-testid="billing.exhausted">
          {t('billing.exhausted')}
        </p>
      )}
      {!billing.active && <p data-testid="billing.inactive">{t('billing.inactive')}</p>}
      <p className="text-sm text-gray-600">{t('billing.no-topup')}</p>
      {billing.version !== null && (
        <section data-testid="billing.prices">
          <h3 className="font-semibold">{t('billing.prices')}</h3>
          <p className="text-sm">{t('billing.prices.version', { version: billing.version })}</p>
          <ul>
            {billing.tokenPrices.map((price) => (
              <li key={price.label}>
                {t('billing.prices.tokens', {
                  model: price.label,
                  input: formatUsd(price.input * 1_000_000, locale),
                  output: formatUsd(price.output * 1_000_000, locale),
                })}
              </li>
            ))}
            {billing.packageUsdPerHour !== null && (
              <li data-testid="billing.prices.package">
                {t('billing.prices.package', { amount: formatUsd(billing.packageUsdPerHour * 1_000_000, locale) })}
              </li>
            )}
            {billing.macUsdPerHour !== null && (
              <li data-testid="billing.prices.mac">
                {billing.macPackages === null
                  ? t('billing.prices.mac', { amount: formatUsd(billing.macUsdPerHour * 1_000_000, locale) })
                  : t('billing.prices.mac.packages', {
                      amount: formatUsd(billing.macUsdPerHour * 1_000_000, locale),
                      packages: billing.macPackages,
                    })}
              </li>
            )}
            {billing.hourly.map((price) => (
              <li key={price.size}>
                {t('billing.prices.hour', { size: price.size, amount: formatUsd(price.usd * 1_000_000, locale) })}
              </li>
            ))}
          </ul>
        </section>
      )}
      <section>
        <h3 className="font-semibold">{t('billing.credits')}</h3>
        {billing.credits.length === 0 ? (
          <p data-testid="billing.credits.empty">{t('billing.credits.empty')}</p>
        ) : (
          <ul data-testid="billing.credits">
            {billing.credits.map((entry) => (
              <li key={`${entry.at}-${entry.kind}-${entry.balanceMicroUsd}`}>
                {new Date(entry.at).toLocaleString(locale)}{' '}
                {t('billing.credit.row', {
                  kind: t(`billing.credit.kind.${entry.kind}`),
                  amount: formatUsd(entry.amountMicroUsd, locale),
                  balance: formatUsd(entry.balanceMicroUsd, locale),
                })}
                {entry.reason !== null && ` – ${entry.reason}`}
              </li>
            ))}
          </ul>
        )}
        {billing.creditsTruncated && (
          <p className="text-sm text-gray-600" role="note" data-testid="billing.credits.truncated">
            {t('billing.credits.truncated')}
          </p>
        )}
      </section>
      <section>
        <h3 className="font-semibold">{t('billing.days')}</h3>
        <UsageRows rows={billing.days.map((row) => ({ ...row, label: row.day }))} testid="billing.days" />
      </section>
      <section>
        <h3 className="font-semibold">{t('billing.workgroups')}</h3>
        <UsageRows
          rows={billing.workgroups.map((row) => ({ ...row, label: `${row.wgId} (${formatRuntime(row.runtimeMs)})` }))}
          testid="billing.workgroups"
        />
      </section>
      {billing.people !== null && (
        <section>
          <h3 className="font-semibold">{t('billing.people')}</h3>
          <PeopleUsage org={org} rows={billing.people} testId="billing.people" />
        </section>
      )}
    </>
  );
}

/**
 * The market prices of the USD equivalent (ADR-477 section 7), each with its source, for an admin of the organization:
 * the hub answers `not_found` to anyone else, and then nothing is shown. Read again with the section's "Reload" and its
 * re-reads (`round`); a failed re-read shows the failure, never the list of an earlier read.
 */
function MarketPriceList({ org, round }: { readonly org: string; readonly round: number }) {
  const { app } = useAppEnv();
  const { t, locale } = useI18n();
  const reason = useReason();
  const now = useNow(false);
  const [read, setRead] = useState<{
    readonly org: string;
    readonly value: MarketPrices | null;
    readonly error: string | null;
  } | null>(null);
  useEffect(() => {
    let live = true;
    loadMarketPrices(app.tasks, org).then(
      (value) => live && setRead({ org, value, error: null }),
      // a failed read shows its failure, never an earlier read as if it were current (owner rule 2026-12-10)
      (error: unknown) => live && setRead({ org, value: null, error: requestErrorCode(error) }),
    );
    return () => {
      live = false;
    };
  }, [app, org, round]);
  if (read === null || read.org !== org || read.error === 'not_found') return null;
  if (read.value === null)
    return (
      <p role="alert" data-testid="billing.market.load-failed" data-code={read.error}>
        {t('billing.market.load-failed', { reason: reason(read.error!) })}
      </p>
    );
  const { prices, inForce } = read.value;
  // a time as the rest of the client shows one (the day only when it is not today)
  const since = (time: string) => formatEventTime(parseTime(time), { locale, timeZone: localTimeZone(), now });
  const missing = Object.entries(inForce)
    .filter(([, id]) => id === null)
    .map(([resource]) => t(`billing.market.resource.${resource}`));
  return (
    // the anchor the info sheets of the cost monitoring link to: the one place of the market price list
    <section id={MARKET_ANCHOR} data-testid="billing.market">
      <h3 className="font-semibold">{t('billing.market.title')}</h3>
      <p className="text-sm text-gray-600">{t('billing.market.intro')}</p>
      {prices.length === 0 ? (
        <p data-testid="billing.market.empty">{t('billing.market.empty')}</p>
      ) : (
        <ul data-testid="billing.market.prices" className="flex flex-col gap-1 text-sm">
          {prices.map((price) => (
            <li key={price.priceId} data-price={price.priceId}>
              {t('billing.market.row', {
                resource: t(`billing.market.resource.${price.resource}`),
                price: price.priceUsd,
                unit: t(`billing.market.unit.${price.unit}`),
                provider: price.provider,
                product: price.product,
                region: price.region,
                readOn: price.readOn,
                validFrom: since(price.validFrom),
                current: inForce[price.resource] === price.priceId ? t('billing.market.current') : '',
              })}{' '}
              <a
                className="text-blue-800 underline"
                href={price.url}
                target="_blank"
                rel="noreferrer noopener"
                aria-label={t('billing.market.source.label', {
                  resource: t(`billing.market.resource.${price.resource}`),
                  provider: price.provider,
                  validFrom: since(price.validFrom),
                })}
              >
                {t('billing.market.source')}
              </a>
            </li>
          ))}
        </ul>
      )}
      {missing.length > 0 && (
        <p className="text-sm" data-testid="billing.market.missing">
          {t('billing.market.missing', { resources: missing.join(', ') })}
        </p>
      )}
    </section>
  );
}

export function BillingSection() {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const org = useStore((state) => state.session.activeOrg, app.store);
  // the answer belongs to its org: after a change of the org the earlier one is not shown
  const [answer, setBilling] = useState<{ org: string; value: OrgBilling } | null>(null);
  const billing = answer !== null && answer.org === org ? answer.value : null;
  const [loadError, setLoadError] = useState<string | null>(null);
  const load = useCallback(() => {
    if (org === null) return;
    loadOrgBilling(app.tasks, org).then(
      (value) => {
        setBilling({ org, value });
        setLoadError(null);
      },
      // a failed read shows its failure, never the balance of an earlier read as if it were current
      (error: unknown) => {
        setBilling(null);
        setLoadError(requestErrorCode(error));
      },
    );
  }, [app, org]);
  useEffect(load, [load]);
  // the market prices read again with every read of the balance (a newly added price, a failure that passed)
  const [round, setRound] = useState(0);
  const refresh = () => {
    load();
    setRound((n) => n + 1);
  };
  const reload = () => {
    setLoadError(null);
    refresh();
  };
  // the balance changes with every booking (`billing.settle`): read again while the page is open, as often as the
  // credit badge reads it (owner rule 2026-12-10, `useFreshReload`), never only on mount and "Reload"
  useFreshReload(app.store, refresh, CREDIT_REFRESH_MS);
  return (
    <div className="flex flex-col gap-3" data-testid="billing.section">
      <ActiveOrg testId="billing.org" />
      {loadError !== null && (
        <p role="alert" data-testid="billing.load-failed" data-code={loadError}>
          {t('billing.load-failed', { reason: reason(loadError) })}
        </p>
      )}
      {org !== null && loadError === null && billing === null && (
        <p data-testid="billing.loading">{t('billing.loading')}</p>
      )}
      {billing !== null && <Details billing={billing} org={org!} />}
      {org !== null && <MarketPriceList org={org} round={round} />}
      <button
        type="button"
        className="min-h-11 self-start rounded border border-gray-400 px-4"
        onClick={reload}
        data-testid="billing.reload"
      >
        {t('billing.reload')}
      </button>
    </div>
  );
}

export const section: SettingsSection = {
  id: 'billing',
  page: 'billing',
  order: 66,
  titleKey: 'billing.title',
  Component: BillingSection,
};
