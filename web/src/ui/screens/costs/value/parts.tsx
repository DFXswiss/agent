// The parts of the pages of the AI value overview (ADR-1164 section 7, 06-web.md section 9.3a), built from the calm
// blocks of `ui/calm/` and the parts of the cost monitoring: the view switch "Subscription value" / "API value", the
// state of a read, the headline figures of the chosen view with the comparison of both prices per million tokens and
// the factor, the course of the chosen view per bucket, the rows of tasks, people and models with the chosen view's
// value, the tiers of the subscription assumptions and the assumptions as sentences. Every figure, share, count and
// order is the hub's answer as it is; the view only chooses which of the hub's figures a part shows.
import '../../../../core/i18n/lazy/value';
import { Link } from 'react-router-dom';
import {
  type Assumption,
  METHOD_ASSUMPTIONS,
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
import { formatCompact, formatNumber } from '../../../../core/i18n';
import type { ChartData, Range } from '../../../../core/monitoring/series';
import { NameWithId } from '../../../calm/NameWithId';
import { Overview } from '../../../calm/Overview';
import { type Column, ResponsiveTable } from '../../../calm/ResponsiveTable';
import { UsageBar } from '../../../calm/UsageBar';
import { Chart } from '../../../charts/Chart';
import { RangeSwitch } from '../../../charts/RangeSwitch';
import type { SeriesToken } from '../../../charts/types';
import { useI18n } from '../../../i18n';
import type { RowProps } from '../../../lists/WindowedList';
import { useTaskTitle } from '../../../pulls/hooks';
import { useReason } from '../../../settings/sections/github/reason';
import { useUnits } from '../../monitoring/units';
import { COMPUTED_PALETTE } from '../palette';
import { consumptionPath, LINK, useMoney, usePersonName } from '../parts';
import type { CostRead } from '../useCosts';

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

/** The view switch (`RangeSwitch`: a radio group, arrow keys, one tab stop). */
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
    </div>
  );
}

/** That both are comparison values and nothing is charged: on every page of the overview, below its title. */
export function NotCharged() {
  const { t } = useI18n();
  return (
    <p className="text-sm font-medium text-gray-700" data-testid="value.note">
      {t('value.note')}
    </p>
  );
}

/** While the answer is not there: a failed read with its reason and "Reload", else "Loading"; nothing once it is read,
 *  nothing while the chosen span is no span, and nothing for a refusal of a field of the period (the period switch
 *  says both at their place). */
export function ValueReadState({ read, asked }: { readonly read: CostRead<unknown>; readonly asked: boolean }) {
  const { t } = useI18n();
  const reason = useReason();
  if (!asked || read.refused !== null) return null;
  if (read.error !== null)
    return (
      <p role="alert" className="text-sm text-red-800" data-testid="value.failed" data-code={read.error}>
        {t('value.failed', { reason: reason(read.error) })}{' '}
        <button type="button" className="min-h-11 underline" onClick={read.reload} data-testid="value.reload">
          {t('value.reload')}
        </button>
      </p>
    );
  if (read.answer === null)
    return (
      <p role="status" className={QUIET} data-testid="value.loading">
        {t('value.loading')}
      </p>
    );
  return null;
}

/** A failed read beside the answer a page still shows (an automatic re-read, a save): its reason and "Reload". */
export function ValueStaleFailure({ read }: { readonly read: CostRead<unknown> }) {
  if (read.answer === null || read.error === null) return null;
  return <ValueReadState read={read} asked />;
}

/** Why the answer has no factor: the first code of the period that explains it, else that it has no subscription
 *  cost. */
const FACTOR_REASONS: readonly Assumption[] = [
  'no_tokens',
  'no_subscriptions',
  'subscriptions_without_tier',
  'tiers_without_price',
];

/** The headline: the chosen view's value, its price per million tokens, the tokens and the tasks; the comparison of
 *  both prices per million tokens and the factor (or why there is none), what the view's value is, and the spread
 *  of the hours before the exact recording. */
export function Headline({ answer, view }: { readonly answer: ValueAnswer; readonly view: ValueView }) {
  const { t, locale } = useI18n();
  const money = useMoney();
  const per = answer[view].perMillionMicroUsd;
  const prices = [answer.api.perMillionMicroUsd, answer.subscription.perMillionMicroUsd];
  const reason = FACTOR_REASONS.find((code) => answer.assumptions.includes(code)) ?? 'cost';
  const spread = answer.recordedSince !== null && answer.assumptions.includes('spread_before_recorded_since');
  const time = new Intl.DateTimeFormat(locale, { dateStyle: 'medium', timeStyle: 'short', timeZone: answer.timeZone });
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
      <p className="text-sm text-gray-700" data-testid="value.formula">
        {t(`value.formula.${view}`)}
      </p>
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
      {spread && (
        <p className={QUIET} data-testid="value.spread">
          {t('value.spread', { time: time.format(answer.recordedSince!) })}
        </p>
      )}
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
    <section className="flex min-w-0 flex-col gap-3" data-testid="value.course" data-bucket={answer.bucket}>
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
        {t('value.tokens', { tokens: formatCompact(item.row.tokens, locale) })}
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

/** The title of a task the caller reads, read once it is shown. */
function ReadableTitle({ task }: { readonly task: ValueTask }) {
  const { t } = useI18n();
  const title = useTaskTitle(task.taskId);
  const number = t('costs.task.number', { number: task.number });
  return <>{title.status === 'verified' ? t('costs.task.titled', { number, title: title.text }) : number}</>;
}

/** A task by its number and, where the caller reads it, its title with the link to its tab "Consumption"; a task of a
 *  workgroup the caller does not read is its number alone, without a link (as the costs pages show it). */
function TaskName({ task, org }: { readonly task: ValueTask; readonly org: string }) {
  const { t } = useI18n();
  if (!task.readable)
    return (
      <span className="inline-flex min-h-11 flex-wrap items-baseline gap-x-2" data-testid="value.task.hidden">
        <span>{t('costs.task.number', { number: task.number })}</span>
        <span className={QUIET}>{t('costs.task.unreadable')}</span>
      </span>
    );
  return (
    <Link className={LINK} to={consumptionPath(org, task.taskId)} data-testid="value.task.link">
      <ReadableTitle task={task} />
    </Link>
  );
}

/** One task: its name, its responsible person, the chosen view's value and the tokens. */
export function TaskRow({ item }: RowProps<TaskItem>) {
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-x-4" data-testid="value.task.row">
      <span className="flex min-w-0 flex-wrap items-center gap-x-3">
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
  return (row) => row.modelId ?? t('costs.models.unknown');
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

/** A subscription by its short name (`shared-` and the last eight characters of its ID, ADR-703), its ID on request. */
export const subscriptionName = (row: ValueSubscription): string => `shared-${row.subscriptionId.slice(-8)}`;

/** A subscription for an admin: its owner by the organization's member list, the operator's pool, or the plain
 *  wording of a record without an owner in the organization (a former member or a removed record), each with its
 *  short name as the part that tells two of one owner apart. */
export function useSubscriptionLabel(org: string): (row: ValueSubscription) => string {
  const { t } = useI18n();
  const person = usePersonName(org);
  return (row) => {
    const short = subscriptionName(row);
    if (row.pool) return t('value.subscription.pool', { short });
    if (row.ownerId === null) return t('value.subscription.former', { short });
    return t('value.subscription.owner', { name: person(row.ownerId), short });
  };
}

/** While the stored settings of an admin are not read: a failure with its reason and "Reload", else "Loading". */
export function SettingsState({ stored }: { readonly stored: CostRead<unknown> }) {
  const { t } = useI18n();
  const reason = useReason();
  if (stored.error !== null)
    return (
      <p role="alert" className="text-sm text-red-800" data-testid="value.settings.failed" data-code={stored.error}>
        {t('value.settings.failed', { reason: reason(stored.error) })}{' '}
        <button
          type="button"
          className="min-h-11 underline"
          onClick={stored.reload}
          data-testid="value.settings.reload"
        >
          {t('value.reload')}
        </button>
      </p>
    );
  return (
    <p role="status" className={QUIET} data-testid="value.settings.loading">
      {t('value.settings.loading')}
    </p>
  );
}

/** A time in days as the hub computed it. */
function useDays(): (days: number) => string {
  const { t, locale } = useI18n();
  return (days) => t('value.days', { days: formatNumber(days, locale) });
}

/** The tiers of the period: per tier the subscriptions, their active days, the monthly price (with the number of other
 *  prices in force in the period) and the cost with the hub's share; then the counted subscriptions without a tier. */
export function Tiers({ answer }: { readonly answer: ValueAnswer }) {
  const { t, locale } = useI18n();
  const money = useMoney();
  const days = useDays();
  const columns: Column<ValueTier>[] = [
    { id: 'tier', header: t('value.col.tier'), cell: (row) => tierName(t, row.tier) },
    {
      id: 'subscriptions',
      header: t('value.col.subscriptions'),
      align: 'end',
      cell: (row) => formatNumber(row.subscriptions, locale),
    },
    { id: 'days', header: t('value.col.days'), align: 'end', priority: 2, cell: (row) => days(row.activeDays) },
    {
      id: 'price',
      header: t('value.col.price'),
      align: 'end',
      cell: (row) => (
        <span className="flex flex-col" data-testid="value.tier.price">
          <span>{row.monthlyPriceMicroUsd === null ? t('value.price.none') : money(row.monthlyPriceMicroUsd)}</span>
          {row.priceChanges > 0 && (
            <span className={QUIET} data-testid="value.tier.changes">
              {t('value.price.changes', { count: formatNumber(row.priceChanges, locale) })}
            </span>
          )}
        </span>
      ),
    },
    { id: 'cost', header: t('value.col.cost'), align: 'end', cell: (row) => money(row.costMicroUsd) },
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
        {t('value.tiers.cost', {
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
        <ResponsiveTable
          label={t('value.tiers.title')}
          columns={columns}
          rows={answer.tiers}
          getKey={(row) => row.tier}
          rowAttributes={(row) => ({ 'data-tier': row.tier })}
          testId="value.tiers.table"
        />
      )}
      {unassigned.subscriptions > 0 && (
        <p className="text-sm text-gray-700" data-testid="value.unassigned">
          {t('value.unassigned', {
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
      className="flex min-w-0 list-disc flex-col gap-1 pl-5 text-sm text-gray-700"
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
