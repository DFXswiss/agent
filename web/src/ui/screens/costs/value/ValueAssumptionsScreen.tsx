// The assumptions of the AI value overview (ADR-1164 sections 3 to 5, 06-web.md section 9.3a, route
// `/o/:org/costs/value/assumptions`), a calm page: the subscription cost of the period with its tiers, one list per
// provider (subscriptions, active days, monthly price, cost), and the counted subscriptions without a tier; the monthly
// price per tier, closed until asked for (C6), which an organization admin edits and saves
// (`PUT /v1/orgs/{org}/costs/value/settings`) - the page then reads the hub's answer again and shows only its figures,
// none computed from the change - and every other member reads; the way to the counted subscriptions and their tiers
// (an admin's); the assumptions that apply to the period as sentences, and, closed until asked for (C6), the
// assumptions of the method. The tables and the editor show every plan of a provider: none has more than ten (C3). The
// page is mounted anew for another organization, so nothing typed or saved for one is shown or sent for the next. Every
// figure is the hub's answer for the period of the address.
import '../../../../core/i18n/lazy/value';
import { Link, useParams } from 'react-router-dom';
import { Disclosure } from '../../../calm/Disclosure';
import { Info, InfoRow } from '../../../calm/Info';
import { useI18n } from '../../../i18n';
import { useOrgView } from '../../tasks/hooks';
import { LINK, MAIN, PeriodBar, ReadState } from '../parts';
import { useCostPeriod } from '../useCosts';
import { Assumptions, methodAssumptions, PeriodAssumptions, QUIET, Tiers, ValueInfo } from './parts';
import { PriceEditor, usePriceForm } from './prices';
import { useStoredSettings, useValueRead, useValueView, valuePath, viewSearch } from './useValue';

/** The page shows none of the answer's lists: the fewest rows the hub sends of each. */
const NO_LIST = 1;

/** The key of the address that holds the open price editor (`?prices=1`). */
const PRICES_KEY = 'prices';

/** Whether the signed-in person is an admin of `org` (the one who sets the prices and the tiers). */
export function useOrgAdmin(org: string): boolean {
  const { state, userId } = useOrgView(org);
  return state !== null && userId !== null && state.isAdmin(userId);
}

/** The page keyed by its organization: a change of the organization in the address starts it anew. */
export function ValueAssumptionsScreen() {
  const { org } = useParams() as { org: string };
  return <OrgAssumptions key={org} org={org} />;
}

function OrgAssumptions({ org }: { readonly org: string }) {
  const { t } = useI18n();
  const period = useCostPeriod();
  const { view } = useValueView();
  const read = useValueRead(org, period.query, view, NO_LIST);
  const admin = useOrgAdmin(org);
  const stored = useStoredSettings(org, admin);
  const form = usePriceForm(org, stored, read);
  const answer = read.answer;
  const search = viewSearch(period.search, view);
  const pricesInfo = (
    <Info topic={t('value.prices.title')} testId="value.prices.info">
      {t('value.prices.intro')}
    </Info>
  );
  return (
    <main className={MAIN} data-testid="value.assumptions.page">
      <Link className={LINK} to={`${valuePath(org)}${search}`} data-testid="value.assumptions.back">
        {t('value.back')}
      </Link>
      <header className="min-w-0">
        <InfoRow info={<ValueInfo topic={t('value.assumptions.title')} />}>
          <h1 className="text-[26px] leading-8 font-bold tracking-tight" data-testid="value.assumptions.title">
            {t('value.assumptions.title')}
          </h1>
        </InfoRow>
      </header>
      <PeriodBar state={period} bucket={answer?.bucket ?? null} refused={read.refused} />
      {/* a failed re-read stands above the figures still shown */}
      <ReadState read={read} asked={period.query !== null} area="value" />
      {answer !== null && (
        <>
          <section className="flex min-w-0 flex-col gap-2" data-testid="value.assumptions.tiers">
            <h2 className="font-semibold">{t('value.tiers.title')}</h2>
            <Tiers answer={answer} />
            {answer.subscriptions !== null && (
              <Link
                className={LINK}
                to={`${valuePath(org)}/subscriptions${search}`}
                data-testid="value.subscriptions.link"
              >
                {t('value.subscriptions.link')}
              </Link>
            )}
          </section>
          <section className="flex min-w-0 flex-col gap-2" data-testid="value.prices">
            {form !== null ? (
              <Disclosure
                summary={t('value.prices.title')}
                heading={2}
                aside={pricesInfo}
                urlKey={PRICES_KEY}
                testId="value.prices.edit"
              >
                <PriceEditor form={form} />
              </Disclosure>
            ) : (
              <>
                <InfoRow info={admin && pricesInfo}>
                  <h2 className="font-semibold">{t('value.prices.title')}</h2>
                </InfoRow>
                {admin ? (
                  <ReadState read={stored} asked area="value.settings" />
                ) : (
                  <p className={QUIET} data-testid="value.prices.readonly">
                    {t('value.prices.readonly')}
                  </p>
                )}
              </>
            )}
          </section>
          <section className="flex min-w-0 flex-col gap-2" data-testid="value.assumptions">
            <h2 className="font-semibold">{t('value.assumptions.period')}</h2>
            <PeriodAssumptions answer={answer} />
            <Disclosure summary={t('value.assumptions.method')} urlKey="method" testId="value.method">
              <Assumptions
                codes={methodAssumptions(answer)}
                label={t('value.assumptions.method')}
                testId="value.assumptions.method"
              />
            </Disclosure>
          </section>
        </>
      )}
    </main>
  );
}
