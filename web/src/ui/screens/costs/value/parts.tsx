// The parts of the pages of the AI value overview (ADR-1164 section 7, 06-web.md section 9.3a), built from the calm
// blocks of `ui/calm/` and the parts of the cost monitoring (the state of a read, `ReadState` with the area `value`,
// and the name of a task, `TaskName`, are theirs): the view switch "Subscription value" / "API value", the way to the
// cost monitoring's page of the same figure, the headline figures of the chosen view with the comparison of both
// prices per million tokens and the factor, the course of the chosen view per bucket, the rows of tasks, people and
// models with the chosen view's value, the tiers of the subscription assumptions and the assumptions as sentences.
// Every figure, share, count, order and reason is the hub's answer as it is; the view only chooses which of the hub's
// figures a part shows.
import '../../../../core/i18n/lazy/value';
import type { ReactNode } from 'react';
import { Link } from 'react-router-dom';
import {
  type Assumption,
  METHOD_ASSUMPTIONS,
  PLANS,
  type Tier,
  VALUE_VIEWS,
  type ValueAnswer,
  type ValueFigures,
  type ValueModel,
  type ValuePerson,
  type ValueSubscription,
  type ValueTask,
  type ValueTier,
  type ValueView,
} from '../../../../core/costs/value';
import { type Program, PROGRAMS } from '../../../../core/credentials/subscriptions';
import { rowModel } from '../../../../core/chat/claude';
import { formatCompact, formatNumber } from '../../../../core/i18n';
import type { ChartData, Range } from '../../../../core/monitoring/series';
import { providerName } from '../../../../core/subscriptions/subscriptions';
import { costMonitoringOn } from '../../../../core/work/features';
import { Info } from '../../../calm/Info';
import { NameWithId } from '../../../calm/NameWithId';
import { Overview } from '../../../calm/Overview';
import { type Column, ResponsiveTable } from '../../../calm/ResponsiveTable';
import { UsageBar } from '../../../calm/UsageBar';
import { Chart } from '../../../charts/Chart';
import { RangeSwitch } from '../../../charts/RangeSwitch';
import type { SeriesToken } from '../../../charts/types';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import type { RowProps } from '../../../lists/WindowedList';
import { useAppEnv } from '../../../shell/context';
import { useOrgLabel } from '../../../subscriptions/orgNames';
import { useRowAddresses, useSubscriptionRows } from '../../../subscriptions/served';
import { useTexts } from '../../../subscriptions/texts';
import { useUnits } from '../../monitoring/units';
import { COMPUTED_PALETTE } from '../palette';
import { LINK, TaskName, useMoney, usePersonName } from '../parts';

export const QUIET = 'text-sm text-gray-600';

/** The field of the hub's row that holds the chosen view's value, and the share that belongs to it (the share of the
 *  subscription value is the share of the tokens, ADR-1164 section 5). */
const AMOUNT = { api: 'apiMicroUsd', subscription: 'subscriptionMicroUsd' } as const;
const SHARE = { api: 'apiShare', subscription: 'tokensShare' } as const;

/** The chosen view's value of a row. */
export const amountOf = (row: ValueFigures, view: ValueView): number => row[AMOUNT[view]];

/** The colour of each view's course (a chart series token of the theme, as the course of the costs). */
const PALETTE: Readonly<Record<ValueView, readonly SeriesToken[]>> = {
  subscription: [COMPUTED_PALETTE[1]!],
  api: [COMPUTED_PALETTE[0]!],
};

const VIEW_RANGES: readonly Range[] = VALUE_VIEWS.map((id) => ({ id }));

/** The view switch (`RangeSwitch`: a radio group, arrow keys, one tab stop); its (i) says what each view's value is. */
export function ViewSwitch({
  view,
  setView,
}: {
  readonly view: ValueView;
  readonly setView: (view: ValueView) => void;
}) {
  const { t } = useI18n();
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-2" data-testid="value.view" data-view={view}>
      <RangeSwitch
        ranges={VIEW_RANGES}
        value={{ id: view }}
        onChange={(id) => setView(id as ValueView)}
        testId="value.view"
        label={t('value.view.label')}
        text={(id) => t(`value.view.${id}`)}
      />
      <Info topic={t('value.view.label')} testId="value.view.info">
        {t('value.formula.subscription')}
        {t('value.formula.api')}
      </Info>
    </div>
  );
}

/** The (i) of a page's heading (`topic`): that both are comparison values and nothing is charged, then what else the
 *  page explains (`children`). */
export function ValueInfo({ topic, children }: { readonly topic: string; readonly children?: ReactNode }) {
  const { t } = useI18n();
  return (
    <Info topic={topic} testId="value.info">
      {t('value.note')}
      {children}
    </Info>
  );
}

/** How the hours before the exact recording are spread, for the (i) of a heading; nothing without such hours in the
 *  period. */
export function SpreadNote({ answer }: { readonly answer: ValueAnswer | null }) {
  const { t, locale } = useI18n();
  if (answer === null || answer.recordedSince === null) return null;
  if (!answer.assumptions.includes('spread_before_recorded_since')) return null;
  const time = new Intl.DateTimeFormat(locale, { dateStyle: 'medium', timeStyle: 'short', timeZone: answer.timeZone });
  return <p>{t('value.spread', { time: time.format(answer.recordedSince) })}</p>;
}

/** The way to the page of the cost monitoring that shows the same figure (`to`), while the hub has the cost monitoring
 *  on: the AI value pages keep the figure, because they compare both values under one view switch and work while the
 *  cost monitoring is off (ADR-1164, 06-web.md section 9.3a). */
export function CostsLink({
  to,
  text,
  testId,
}: {
  readonly to: string;
  readonly text: string;
  readonly testId: string;
}) {
  const { app } = useAppEnv();
  const on = useStore(costMonitoringOn, app.store);
  if (!on) return null;
  return (
    <Link className={LINK} to={to} data-testid={testId}>
      {text}
    </Link>
  );
}

/** The headline: the chosen view's value, its price per million tokens, the tokens and the tasks; the comparison of
 *  both prices per million tokens and the factor (or the hub's reason why there is none, `factor_reason`). */
export function ValueHeadline({ answer, view }: { readonly answer: ValueAnswer; readonly view: ValueView }) {
  const { t, locale } = useI18n();
  const money = useMoney();
  const per = answer[view].perMillionMicroUsd;
  const prices = [answer.api.perMillionMicroUsd, answer.subscription.perMillionMicroUsd];
  // a null factor without the hub's reason gets the generic sentence, never a guess
  const reason = answer.factorReason ?? 'other';
  return (
    <div className="flex min-w-0 flex-col gap-2" data-testid="value.headline" data-view={view}>
      <Overview
        figures={[
          { id: 'value', label: t(`value.figure.value.${view}`), value: money(answer[view].valueMicroUsd) },
          {
            id: 'per-million',
            label: t(`value.figure.per-million.${view}`),
            value: per === null ? t('value.figure.none') : money(per),
          },
          { id: 'tokens', label: t('value.figure.tokens'), value: formatCompact(answer.totals.tokens, locale) },
          { id: 'tasks', label: t('value.figure.tasks'), value: formatNumber(answer.totals.tasks, locale) },
        ]}
        testId="value.figures"
      />
      {!prices.includes(null) && (
        <p className="text-sm text-gray-700" data-testid="value.compare">
          {t('value.compare', { api: money(prices[0]!), subscription: money(prices[1]!) })}
        </p>
      )}
      <p
        className="text-sm text-gray-700"
        data-testid="value.factor"
        data-reason={answer.factor === null ? reason : ''}
      >
        {answer.factor === null
          ? t(`value.factor.none.${reason}`)
          : t('value.factor', { factor: formatNumber(answer.factor, locale) })}
      </p>
    </div>
  );
}

/** The course of the chosen view per bucket: one bar chart over the hub's buckets. */
export function ValueCourse({ answer, view }: { readonly answer: ValueAnswer; readonly view: ValueView }) {
  const { t, locale } = useI18n();
  const units = useUnits();
  const money = useMoney();
  const data: ChartData = {
    x: answer.series.buckets.map((at) => at / 1000),
    series: [{ metric: view, values: answer.series[view] }],
  };
  const time = new Intl.DateTimeFormat(locale, {
    dateStyle: 'medium',
    ...(answer.bucket === 'hour' && { timeStyle: 'short' }),
    timeZone: answer.timeZone,
  });
  const title = t(`value.course.${view}`, { per: t(`costs.bucket.per.${answer.bucket}`) });
  return (
    <section className="flex min-w-0 flex-col gap-4" data-testid="value.course" data-bucket={answer.bucket}>
      <Chart
        id={`value-${view}`}
        title={title}
        data={data}
        labels={[t(`value.view.${view}`)]}
        palette={PALETTE[view]}
        format={money}
        formatTime={(value: number) => time.format(value * 1000)}
        formatTick={units.tick}
        bars={answer.bucket === 'hour' ? 3600 : 86_400}
        // the value axis in short dollars ("1.2K")
        formatAxis={(value: number) => formatCompact(value / 1_000_000, locale)}
      />
    </section>
  );
}

/** A row of a list with the view it is shown in. */
export interface ViewItem<T> {
  readonly row: T;
  readonly view: ValueView;
}

/** A task of a list with the organization its link leads into and the name of its responsible person. */
export interface TaskItem extends ViewItem<ValueTask> {
  readonly org: string;
  readonly responsible: string;
}

/** A person of a list with the name of the member list. */
export interface PersonItem extends ViewItem<ValuePerson> {
  readonly name: string;
}

/** The chosen view's value of a row, labeled, and its tokens. */
function Amount({ item }: { readonly item: ViewItem<ValueFigures> }) {
  const { t, locale } = useI18n();
  const money = useMoney();
  return (
    <span className="ml-auto flex min-w-0 flex-wrap items-center gap-x-4 text-sm">
      <span data-testid="value.row.amount">
        {t(`value.row.${item.view}`, { amount: money(amountOf(item.row, item.view)) })}
      </span>
      <span className="text-gray-600" data-testid="value.row.tokens">
        {item.row.tokens === 1
          ? t('value.tokens.one')
          : t('value.tokens.many', { tokens: formatCompact(item.row.tokens, locale) })}
      </span>
    </span>
  );
}

/** The hub's share of a row in the chosen view, as a bar. */
function Share({ item, name }: { readonly item: ViewItem<ValuePerson | ValueModel>; readonly name: string }) {
  const { t } = useI18n();
  return (
    <span className="flex w-28 shrink-0">
      <UsageBar
        share={item.row[SHARE[item.view]]}
        label={t(`value.share.${item.view}`, { name })}
        testId="value.row.share"
      />
    </span>
  );
}

/** One task: its name as the costs pages show it (`TaskName`), its responsible person, the chosen view's value and the
 *  tokens. */
export function TaskRow({ item }: RowProps<TaskItem>) {
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-4" data-testid="value.task.row">
      <span className="flex min-w-0 flex-wrap items-center gap-x-4">
        <TaskName task={item.row} org={item.org} />
        <span className="min-w-0 text-sm">
          <NameWithId name={item.responsible} id={item.row.responsibleId} testId="value.task.person" />
        </span>
      </span>
      <Amount item={item} />
    </div>
  );
}

/** One person: the name, the number of tasks, the chosen view's value, the tokens and the hub's share as a bar. */
export function PersonRow({ item }: RowProps<PersonItem>) {
  const { t, locale } = useI18n();
  const { row } = item;
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-4" data-testid="value.person.row">
      <span className="flex min-w-0 flex-wrap items-center gap-x-2">
        <NameWithId name={item.name} id={row.userId} testId="value.person.name" />
        <span className={QUIET} data-testid="value.person.tasks">
          {row.tasks === 1 ? t('costs.tasks.one') : t('costs.tasks.many', { count: formatNumber(row.tasks, locale) })}
        </span>
      </span>
      <Amount item={item} />
      <Share item={item} name={item.name} />
    </div>
  );
}

/** A model by its name ("Model not known" for the hub's unknown model). */
export const useModelName = (): ((row: ValueModel) => string) => {
  const { t } = useI18n();
  return (row) => rowModel(row, t('costs.models.unknown'));
};

/** One model: its name, the chosen view's value, the tokens and the hub's share as a bar. */
export function ModelRow({ item }: RowProps<ViewItem<ValueModel>>) {
  const name = useModelName()(item.row);
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-4" data-testid="value.model.row">
      <span className="min-w-0 break-words" data-testid="value.model.name">
        {name}
      </span>
      <Amount item={item} />
      <Share item={item} name={name} />
    </div>
  );
}

export const taskKey = (item: TaskItem): string => item.row.taskId;
export const taskAttributes = (item: TaskItem) => ({
  'data-task': item.row.taskId,
  'data-readable': item.row.readable ? 'yes' : 'no',
});
export const personKey = (item: PersonItem): string => item.row.userId;
export const personAttributes = (item: PersonItem) => ({ 'data-user': item.row.userId });
export const modelKey = (item: ViewItem<ValueModel>): string => item.row.modelId ?? '';
export const modelAttributes = (item: ViewItem<ValueModel>) => ({ 'data-model': item.row.modelId ?? '' });

/** A tier in words. */
export const tierName = (t: (key: string) => string, tier: Tier | null): string =>
  t(tier === null ? 'value.tier.none' : `value.tier.${tier}`);

/** A counted subscription as its row names it. */
export interface SubscriptionLabel {
  /** Its e-mail address (`titleById`). */
  readonly title: string;
  /** Whose it is: the organization when it holds the record itself (`owner_id` is `org`), its owner by the
   *  organization's member list, the operator's pool, or the plain wording of a record whose owner is no active
   *  member of the organization (`owner_id` null). */
  readonly owner: string;
}

/** The counted `subscriptions` for an admin by the one name every place uses (`subscriptionNames`): the e-mail address.
 *  A record of the reader's own list "My subscriptions" (read only when the answer lists subscriptions) is named as
 *  that list names it; every other one by the address its row carried, opened for the reader (`useRowAddresses`). */
export function useSubscriptionLabel(
  org: string,
  subscriptions: readonly ValueSubscription[],
): {
  readonly label: (row: ValueSubscription) => SubscriptionLabel;
  /** The rows the page lists: one without an address is left out (ADR-1892 section 6e), one whose address only does not
   *  open here stays, and so does every one while the reader's own list is not known. */
  readonly listed: readonly ValueSubscription[];
} {
  const { t } = useI18n();
  const { title, titleById } = useTexts();
  const person = usePersonName(org);
  const organization = useOrgLabel(org, false);
  const rows = useSubscriptionRows(subscriptions.length > 0);
  const addressOf = useRowAddresses(subscriptions);
  const titleOf = (row: ValueSubscription): string => {
    const found = rows?.get(row.subscriptionId);
    return found === undefined ? titleById(row.subscriptionId, addressOf(row)) : title(found);
  };
  const ownerOf = (row: ValueSubscription): string => {
    if (row.ownerId === org) return organization;
    if (row.pool) return t('value.subscription.pool');
    if (row.ownerId === null) return t('value.subscription.no-member');
    return person(row.ownerId);
  };
  return {
    listed: subscriptions.filter((row) => row.address !== null || rows === null || rows.has(row.subscriptionId)),
    label: (row) => ({
      title: titleOf(row),
      owner: ownerOf(row),
    }),
  };
}

/** A time in days as the hub computed it ("1 day" for exactly one). */
export function useDays(): (days: number) => string {
  const { t, locale } = useI18n();
  return (days) => (days === 1 ? t('value.days.one') : t('value.days.many', { days: formatNumber(days, locale) }));
}

/** The monthly price of a tier at the end of the period, with the number of other prices in force in it. */
function TierPrice({ row }: { readonly row: ValueTier }) {
  const { t, locale } = useI18n();
  const money = useMoney();
  return (
    // the note of the other prices beside the price: left of it in the table, so the prices stay in one column
    <span className="inline-flex flex-wrap gap-x-2 md:flex-row-reverse" data-testid="value.tier.price">
      <span>{row.monthlyPriceMicroUsd === null ? t('value.price.none') : money(row.monthlyPriceMicroUsd)}</span>
      {row.priceChanges > 0 && (
        <span className="font-sans text-xs text-gray-600" data-testid="value.tier.changes">
          {row.priceChanges === 1
            ? t('value.price.changes.one')
            : t('value.price.changes.many', { count: formatNumber(row.priceChanges, locale) })}
        </span>
      )}
    </span>
  );
}

/** `items` per provider in the order of the subscription pages (`PROGRAMS`), each item with its plan's provider; a
 *  provider without an item is left out. */
export const byProvider = <T,>(items: readonly T[], tierOf: (item: T) => Tier) =>
  PROGRAMS.map((provider) => ({
    provider,
    items: items.filter((item) => PLANS[provider].includes(tierOf(item))),
  })).filter((group) => group.items.length > 0);

/** The entries of one provider's plans under its name. Its test id ends with the provider, so every group is a list of
 *  its own. */
export function ProviderGroup({
  provider,
  testId,
  children,
}: {
  readonly provider: Program;
  readonly testId: string;
  readonly children: ReactNode;
}) {
  return (
    <div className="flex min-w-0 flex-col gap-2" data-testid={`${testId}.${provider}`} data-provider={provider}>
      <h3 className="text-sm font-semibold">{providerName(provider)}</h3>
      {children}
    </div>
  );
}

/** A figure of a tier with its column's name before it below `md`, where the card table has no head row. */
function Named({ name, children }: { readonly name: string; readonly children: ReactNode }) {
  return (
    <>
      <span className="mr-1 font-sans md:hidden">{name}</span>
      {children}
    </>
  );
}

/** The tiers of the period, one card table per provider with every plan of it: per tier the subscriptions, their active
 *  days, the monthly price (with the number of other prices in force in the period) and the cost with the hub's share;
 *  then the counted subscriptions without a tier. On a phone a tier is its name and one line of figures, which keeps
 *  the page within its height with every plan of both providers priced (C2). */
export function Tiers({ answer }: { readonly answer: ValueAnswer }) {
  const { t, locale } = useI18n();
  const money = useMoney();
  const days = useDays();
  const columns: Column<ValueTier>[] = [
    { id: 'tier', header: t('value.col.tier'), kind: 'title', cell: (row) => tierName(t, row.tier) },
    {
      id: 'subscriptions',
      header: t('value.col.subscriptions'),
      kind: 'num',
      cell: (row) => <Named name={t('value.col.subscriptions')}>{formatNumber(row.subscriptions, locale)}</Named>,
    },
    { id: 'days', header: t('value.col.days'), kind: 'num', priority: 2, cell: (row) => days(row.activeDays) },
    {
      id: 'price',
      header: t('value.col.price'),
      kind: 'num',
      cell: (row) => (
        <Named name={t('value.col.price')}>
          <TierPrice row={row} />
        </Named>
      ),
    },
    {
      id: 'cost',
      header: t('value.col.cost'),
      kind: 'num',
      cell: (row) => <Named name={t('value.col.cost')}>{money(row.costMicroUsd)}</Named>,
    },
    {
      id: 'share',
      header: t('value.col.share'),
      priority: 3,
      cell: (row) => (
        <UsageBar
          share={row.share}
          label={t('value.share.tier', { tier: tierName(t, row.tier) })}
          testId="value.tier.share"
        />
      ),
    },
  ];
  const { unassigned } = answer;
  return (
    <section className="flex min-w-0 flex-col gap-2" aria-label={t('value.tiers.title')} data-testid="value.tiers">
      <p className="text-sm text-gray-700" data-testid="value.tiers.cost">
        {t(answer.subscription.subscriptions === 1 ? 'value.tiers.cost.one' : 'value.tiers.cost.many', {
          cost: money(answer.subscription.costMicroUsd),
          priced: formatNumber(answer.subscription.pricedSubscriptions, locale),
          count: formatNumber(answer.subscription.subscriptions, locale),
        })}
      </p>
      {answer.tiers.length === 0 ? (
        <p className={QUIET} data-testid="value.tiers.none">
          {t('value.tiers.none')}
        </p>
      ) : (
        byProvider(answer.tiers, (row) => row.tier).map(({ provider, items }) => (
          <ProviderGroup key={provider} provider={provider} testId="value.tiers">
            <ResponsiveTable
              label={`${t('value.tiers.title')} · ${providerName(provider)}`}
              columns={columns}
              rows={items}
              card
              getKey={(row) => row.tier}
              rowAttributes={(row) => ({ 'data-tier': row.tier })}
              testId={`value.tiers.table.${provider}`}
            />
          </ProviderGroup>
        ))
      )}
      {unassigned.subscriptions > 0 && (
        <p className="text-sm text-gray-700" data-testid="value.unassigned">
          {t(unassigned.subscriptions === 1 ? 'value.unassigned.one' : 'value.unassigned.many', {
            count: formatNumber(unassigned.subscriptions, locale),
            days: days(unassigned.activeDays),
          })}
        </p>
      )}
    </section>
  );
}

/** The assumptions of `codes` as sentences, in the hub's order. */
export function Assumptions({
  codes,
  label,
  testId,
}: {
  readonly codes: readonly Assumption[];
  readonly label: string;
  readonly testId: string;
}) {
  const { t } = useI18n();
  return (
    <ul
      aria-label={label}
      className="flex min-w-0 list-disc flex-col gap-1 pl-6 text-sm text-gray-700"
      data-calm-list=""
      data-testid={testId}
    >
      {codes.map((code) => (
        <li key={code} data-calm-item="" data-testid="value.assumption" data-code={code}>
          {t(`value.assumption.${code}`)}
        </li>
      ))}
    </ul>
  );
}

/** The codes of the answer that apply to this period (not the method's, which every answer carries). */
export const periodAssumptions = (answer: ValueAnswer): Assumption[] =>
  answer.assumptions.filter((code) => !METHOD_ASSUMPTIONS.includes(code));

/** The codes of the method the answer names. */
export const methodAssumptions = (answer: ValueAnswer): Assumption[] =>
  answer.assumptions.filter((code) => METHOD_ASSUMPTIONS.includes(code));

/** The assumptions of this period as sentences, or the line that none applies beyond the method. */
export function PeriodAssumptions({ answer }: { readonly answer: ValueAnswer }) {
  const { t } = useI18n();
  const codes = periodAssumptions(answer);
  if (codes.length === 0)
    return (
      <p className={QUIET} data-testid="value.assumptions.period.none">
        {t('value.assumptions.period.none')}
      </p>
    );
  return <Assumptions codes={codes} label={t('value.assumptions.period')} testId="value.assumptions.period" />;
}
