// The assumptions of the AI value overview (ADR-1164 sections 3 to 5, 06-web.md section 9.3a, route
// `/o/:org/costs/value/assumptions`), a calm page: the subscription cost of the period with its tiers (subscriptions,
// active days, monthly price, cost) and the counted subscriptions without a tier; the monthly price per tier, which an
// organization admin edits and saves (`PUT /v1/orgs/{org}/costs/value/settings`) - the page then reads the hub's
// answer again and shows only its figures, none computed from the change - and every other member reads; the way to
// the counted subscriptions and their tiers (an admin's); the assumptions that apply to the period as sentences, and,
// closed until asked for (C6), the assumptions of the method. Every figure is the hub's answer for the period of the
// address.
import '../../../../core/i18n/lazy/value';
import { useId, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import {
  priceOf,
  priceText,
  saveValueSettings,
  type StoredSettings,
  type Tier,
  TIERS,
  type ValueAnswer,
  type Written,
} from '../../../../core/costs/value';
import { requestErrorCode } from '../../../../core/requests/client';
import { Disclosure } from '../../../calm/Disclosure';
import { Info, InfoRow } from '../../../calm/Info';
import { useI18n } from '../../../i18n';
import { useReason } from '../../../settings/sections/github/reason';
import { useAppEnv } from '../../../shell/context';
import { useOrgView } from '../../tasks/hooks';
import { LINK, MAIN, PeriodBar, ReadState } from '../parts';
import type { CostRead } from '../useCosts';
import { useCostPeriod } from '../useCosts';
import { Assumptions, methodAssumptions, PeriodAssumptions, QUIET, tierName, Tiers, ValueInfo } from './parts';
import { useStoredSettings, useValueRead, useValueView, valuePath, viewSearch } from './useValue';

/** The page shows none of the answer's lists: the fewest rows the hub sends of each. */
const NO_LIST = 1;

const BUTTON = 'min-h-11 rounded bg-blue-700 px-4 text-white disabled:opacity-50';
const FIELD = 'min-h-11 w-32 min-w-0 rounded border bg-white px-2 text-right';

/** Whether the signed-in person is an admin of `org` (the one who sets the prices and the tiers). */
export function useOrgAdmin(org: string): boolean {
  const { state, userId } = useOrgView(org);
  return state !== null && userId !== null && state.isAdmin(userId);
}

/** The stored price of each tier as a field's value ('' without one). */
const pricesOf = (stored: StoredSettings): Record<Tier, string> =>
  Object.fromEntries(TIERS.map((tier) => [tier, priceText(stored.prices[tier] ?? null)])) as Record<Tier, string>;

/** The outcome of the last save: what the hub wrote, or the reason it refused. */
type Outcome = { readonly written: Written } | { readonly code: string } | null;

/** The editor of the monthly price per tier (an admin): a field in US dollars per tier, prefilled with the stored price
 *  (`GET /v1/orgs/{org}/costs/value/settings`); "Save" sends the tiers whose field changed, then reads the stored
 *  settings and the answer again. */
function PriceEditor({
  org,
  stored,
  read,
}: {
  readonly org: string;
  readonly stored: CostRead<StoredSettings>;
  readonly read: CostRead<ValueAnswer>;
}) {
  const { t } = useI18n();
  const { app } = useAppEnv();
  const reason = useReason();
  const id = useId();
  const shown = pricesOf(stored.answer!);
  // the fields the admin edits; null: the prices as read
  const [form, setForm] = useState<Record<Tier, string> | null>(null);
  const [busy, setBusy] = useState(false);
  const [outcome, setOutcome] = useState<Outcome>(null);
  const values = form ?? shown;
  const invalid = TIERS.filter((tier) => priceOf(values[tier]) === undefined);
  const changed = TIERS.filter((tier) => values[tier] !== shown[tier]);
  const save = async () => {
    setBusy(true);
    setOutcome(null);
    try {
      const prices = changed.map((tier) => ({ tier, monthlyPriceMicroUsd: priceOf(values[tier]) as number | null }));
      const written = await saveValueSettings(app.tasks, org, { prices });
      setForm(null);
      setOutcome({ written });
      // the settings and the figures are the hub's: read them again
      stored.reload();
      read.reload();
    } catch (error) {
      setOutcome({ code: requestErrorCode(error) });
    } finally {
      setBusy(false);
    }
  };
  return (
    <form
      className="flex min-w-0 flex-col gap-4"
      onSubmit={(event) => {
        event.preventDefault();
        void save();
      }}
      data-testid="value.prices.form"
    >
      <div className="grid min-w-0 grid-cols-1 gap-x-6 gap-y-2 sm:grid-cols-2 lg:grid-cols-3">
        {TIERS.map((tier) => (
          <label
            key={tier}
            htmlFor={`${id}-${tier}`}
            className="flex min-h-11 min-w-0 flex-wrap items-center justify-between gap-2 text-sm"
            data-testid="value.prices.tier"
            data-tier={tier}
          >
            {tierName(t, tier)}
            <input
              id={`${id}-${tier}`}
              inputMode="decimal"
              className={`${FIELD} ${invalid.includes(tier) ? 'border-red-700' : 'border-gray-300'}`}
              value={values[tier]}
              placeholder={t('value.prices.placeholder')}
              aria-invalid={invalid.includes(tier)}
              disabled={busy}
              onChange={(event) => {
                setForm({ ...values, [tier]: event.target.value });
                setOutcome(null);
              }}
              data-testid={`value.prices.${tier}`}
            />
          </label>
        ))}
      </div>
      {invalid.length > 0 && (
        <p role="alert" className="text-sm text-red-800" data-testid="value.prices.invalid">
          {t('value.prices.invalid')}
        </p>
      )}
      <div className="flex flex-wrap items-center gap-4">
        <button
          type="submit"
          className={BUTTON}
          disabled={busy || invalid.length > 0 || changed.length === 0}
          data-testid="value.prices.save"
        >
          {t('value.prices.save')}
        </button>
        {outcome !== null && 'written' in outcome && (
          <p role="status" className="text-sm text-gray-700" data-testid="value.prices.saved">
            {t(outcome.written.prices === 0 ? 'value.saved.none' : 'value.saved')}
          </p>
        )}
        {outcome !== null && 'code' in outcome && (
          <p role="alert" className="text-sm text-red-800" data-testid="value.prices.failed" data-code={outcome.code}>
            {t('value.save.failed', { reason: reason(outcome.code) })}
          </p>
        )}
      </div>
    </form>
  );
}

export function ValueAssumptionsScreen() {
  const { org } = useParams() as { org: string };
  const { t } = useI18n();
  const period = useCostPeriod();
  const { view } = useValueView();
  const read = useValueRead(org, period.query, view, NO_LIST);
  const admin = useOrgAdmin(org);
  const stored = useStoredSettings(org, admin);
  const answer = read.answer;
  const search = viewSearch(period.search, view);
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
            <InfoRow
              info={
                admin && (
                  <Info topic={t('value.prices.title')} testId="value.prices.info">
                    {t('value.prices.intro')}
                  </Info>
                )
              }
            >
              <h2 className="font-semibold">{t('value.prices.title')}</h2>
            </InfoRow>
            {admin ? (
              stored.answer === null ? (
                <ReadState read={stored} asked area="value.settings" />
              ) : (
                <PriceEditor org={org} stored={stored} read={read} />
              )
            ) : (
              <p className={QUIET} data-testid="value.prices.readonly">
                {t('value.prices.readonly')}
              </p>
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
