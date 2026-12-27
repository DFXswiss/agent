// Every plan of one provider (ADR-1164 section 4, 06-web.md section 9.3a), the full list (C4) behind "Show all {n}" of
// a provider with more than ten plans on the assumptions page, at that page's address with `?plans=<provider>`: each
// plan with its subscriptions, active days, monthly price, cost and share of the period as the hub answers them. An
// organization admin sees every plan of the provider, also one the period does not name, with the field of its stored
// price and the save above the list; every other member reads the plans of the hub's answer.
import '../../../../core/i18n/lazy/value';
import { createContext, type ReactNode, useContext } from 'react';
import { PLANS, type Tier, type ValueAnswer, type ValueTier } from '../../../../core/costs/value';
import type { Program } from '../../../../core/credentials/subscriptions';
import { formatNumber } from '../../../../core/i18n';
import { providerName } from '../../../../core/subscriptions/subscriptions';
import { FullListPage } from '../../../calm/FullListPage';
import { UsageBar } from '../../../calm/UsageBar';
import { useI18n } from '../../../i18n';
import type { RowProps } from '../../../lists/WindowedList';
import { PeriodBar, ReadState, StaleFailure, useMoney } from '../parts';
import type { CostPeriodState, CostRead } from '../useCosts';
import { QUIET, tierName, TierPrice, useDays, ValueInfo } from './parts';
import { PriceField, type PriceForm, PricesForm } from './prices';

/** A plan with its row of the hub's answer (null: the period names it not). */
interface PlanItem {
  readonly tier: Tier;
  readonly row: ValueTier | null;
}

/** The admin's price fields, provided by the page around its rows (null: the prices are only read). */
const FormContext = createContext<PriceForm | null>(null);

function Fact({ label, children }: { readonly label: string; readonly children: ReactNode }) {
  return (
    <span className="inline-flex min-w-0 items-baseline gap-1">
      <span className="text-gray-600">{label}</span> {children}
    </span>
  );
}

function PlanRow({ item }: RowProps<PlanItem>) {
  const { t, locale } = useI18n();
  const money = useMoney();
  const days = useDays();
  const form = useContext(FormContext);
  const { tier, row } = item;
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1" data-testid="value.plan.row">
      {form === null ? <span className="text-sm">{tierName(t, tier)}</span> : <PriceField form={form} tier={tier} />}
      {row !== null && (
        <span className="ml-auto flex min-w-0 flex-wrap items-center gap-x-4 text-sm" data-testid="value.plan.facts">
          <Fact label={t('value.col.subscriptions')}>{formatNumber(row.subscriptions, locale)}</Fact>
          <Fact label={t('value.col.days')}>{days(row.activeDays)}</Fact>
          <Fact label={t('value.col.price')}>
            <TierPrice row={row} />
          </Fact>
          <Fact label={t('value.col.cost')}>{money(row.costMicroUsd)}</Fact>
          <span className="flex w-28 shrink-0">
            <UsageBar
              share={row.share}
              label={t('value.share.tier', { tier: tierName(t, tier) })}
              testId="value.plan.share"
            />
          </span>
        </span>
      )}
    </div>
  );
}

export function ValuePlansPage({
  provider,
  period,
  read,
  stored,
  admin,
  form,
  back,
}: {
  readonly provider: Program;
  readonly period: CostPeriodState;
  readonly read: CostRead<ValueAnswer>;
  readonly stored: CostRead<unknown>;
  readonly admin: boolean;
  readonly form: PriceForm | null;
  /** The address of the assumptions page. */
  readonly back: string;
}) {
  const { t } = useI18n();
  const answer = read.answer;
  const rows = new Map((answer?.tiers ?? []).map((row) => [row.tier, row]));
  const plans = PLANS[provider].map((tier): PlanItem => ({ tier, row: rows.get(tier) ?? null }));
  const title = `${t('value.tiers.title')} · ${providerName(provider)}`;
  return (
    <FormContext.Provider value={form}>
      <FullListPage<PlanItem>
        title={title}
        info={<ValueInfo topic={title}>{admin && t('value.prices.intro')}</ValueInfo>}
        back={{ to: back, label: t('value.assumptions.title') }}
        listId="value.plans"
        items={admin ? plans : plans.filter((item) => item.row !== null)}
        getKey={(item) => item.tier}
        Row={PlanRow}
        rowAttributes={(item) => ({ 'data-tier': item.tier })}
        ready={answer !== null}
        intro={
          <>
            <PeriodBar state={period} bucket={answer?.bucket ?? null} refused={read.refused} />
            <StaleFailure read={read} area="value" />
            {admin && <ReadState read={stored} asked area="value.settings" />}
            {form !== null && <PricesForm form={form} />}
          </>
        }
        empty={
          answer === null ? (
            <ReadState read={read} asked={period.query !== null} area="value" />
          ) : (
            <p className={QUIET} data-testid="value.plans.none">
              {t('value.tiers.none')}
            </p>
          )
        }
        testId="value.plans.page"
      />
    </FormContext.Provider>
  );
}
