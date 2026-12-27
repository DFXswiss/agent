// The parts of the pages of the cost monitoring (ADR-1010, 06-web.md section 9.3), built from the calm blocks of
// `ui/calm/` and the charts of the monitoring screens: the period switch, the state of a read, the two headline
// figures – real and computed costs, side by side and never added together, each with an (i) that names its formula
// and the hub's rates –, the split by cost type with the share of each type as a bar and the split by model, the
// course per bucket as one line chart of the hub's series per type, and the names of people and tasks. Every figure,
// share, count and order is the hub's answer as it is; money is shown in US dollars from the hub's micro-dollars.
import '../../../core/i18n/lazy/costs';
import '../../../core/i18n/lazy/calm';
import { type ReactNode, useCallback, useId, useState } from 'react';
import { Link } from 'react-router-dom';
import { formatUsd } from '../../../core/billing/billing';
import { exactTime } from '../../../core/calm/time';
import { PRICED_RESOURCES } from '../../../core/consumption/consumption';
import {
  COMPUTED_TYPES,
  type CostView,
  type ModelRow,
  REAL_TYPES,
  type TaskCosts,
  type TypeRow,
} from '../../../core/costs/costs';
import { BUCKETS, type CostBucket, type CostPeriod, type PeriodField, PERIODS } from '../../../core/costs/period';
import { formatCompact, formatNumber } from '../../../core/i18n';
import type { ChartData, Range } from '../../../core/monitoring/series';
import { personName } from '../../names/names';
import { Disclosure } from '../../calm/Disclosure';
import { Info } from '../../calm/Info';
import type { RowMenuItem } from '../../calm/RowMenu';
import { ReadState as SharedReadState, StaleFailure as SharedStaleFailure } from '../../calm/ReadState';
import { type Column, ResponsiveTable } from '../../calm/ResponsiveTable';
import { Card } from '../../calm/Card';
import { LineChart } from '../../calm/LineChart';
import { Meter } from '../../calm/Meter';
import { useTableSort } from '../../calm/useTableSort';
import { DataTable } from '../../charts/DataTable';
import { RangeSwitch } from '../../charts/RangeSwitch';
import { useI18n } from '../../i18n';
import { useTaskTitle } from '../../pulls/hooks';
import { keyedWords, useStoredLabel } from '../../work/TaskName';
import { Explain } from '../../responsive/Explain';
import { MARKET_ANCHOR, pagePath } from '../../settings/pages';
import { useUnits } from '../monitoring/units';
import { useDirectory, useOrgView } from '../tasks/hooks';
import type { CostPeriodState, CostRead } from './useCosts';
// the bases of the token values in the words of the task's tab "Consumption" (`consumption.basis.*`)
import '../../../core/i18n/lazy/consumption';
import { PAGE } from '../../calm/Page';

export const MAIN = PAGE;
export const LINK = 'inline-flex min-h-11 min-w-0 items-center text-blue-800 underline [overflow-wrap:anywhere]';
const QUIET = 'text-sm text-gray-600';
const FIELD = 'min-h-11 min-w-0 rounded border bg-white px-2';
/** The tiles of the card "Costs" (the design's KPI tiles: as many in a row as fit, the number at the foot). */
const TILES =
  'grid min-w-0 auto-rows-fr grid-cols-[repeat(auto-fit,minmax(140px,1fr))] gap-2 px-4 pb-4 md:grid-cols-[repeat(auto-fit,minmax(180px,1fr))] md:gap-4';
const TILE = 'flex min-w-0 flex-col gap-1 rounded-lg border border-gray-200 bg-white p-4';
const TILE_VALUE = 'break-words text-xl font-bold tracking-tight md:text-[32px] md:leading-tight';

/** The address of the overview of `org`. */
export const costsPath = (org: string): string => `/o/${encodeURIComponent(org)}/costs`;

/** The address of a task's tab "Consumption" (ADR-477). */
export const consumptionPath = (org: string, task: string): string =>
  `/o/${encodeURIComponent(org)}/t/${encodeURIComponent(task)}?tab=consumption`;

/** US dollars of the hub's micro-dollars, in the locale of the page. */
export function useMoney(): (micro: number) => string {
  const { locale } = useI18n();
  return useCallback((micro: number) => formatUsd(micro, locale), [locale]);
}

/** A person by the organization's member list (`NameWithId`: the name, its ID only on request). */
export function usePersonName(org: string): (id: string) => string {
  const { t } = useI18n();
  const { state } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  return useCallback((id: string) => personName(t, directory, id), [t, directory]);
}

/** The periods of the design's control (the prototype's Day, Week and Month: today, 7 days, 30 days) and, as its last
 *  option, "Custom", a chosen span with its two date-time fields. */
const PERIOD_RANGES: readonly Range[] = PERIODS.map((id) => ({ id }));
const BUCKET_RANGES: readonly Range[] = BUCKETS.map((id) => ({ id }));

/** The pages of the cost monitoring as the prototype's tabs: the overview and its three full lists. */
export type CostTab = 'overview' | 'models' | 'people' | 'tasks';
const COST_TABS: readonly CostTab[] = ['overview', 'models', 'people', 'tasks'];

/** The bar of the cost monitoring's pages as the prototype's: its tabs (Overview, By model, By person, By task, each with
 *  the period of the address) at the left, the period and "Reload" at the right, wrapping below the tabs where the
 *  row is too narrow. */
export function CostBar(props: {
  readonly org: string;
  readonly current: CostTab;
  readonly state: CostPeriodState;
  readonly bucket: 'hour' | 'day' | null;
  readonly refused?: PeriodField | null;
  readonly reload?: () => void;
}) {
  const { t } = useI18n();
  const base = costsPath(props.org);
  return (
    <div className="flex min-w-0 flex-wrap items-end justify-between gap-x-4 gap-y-2 border-b border-gray-200">
      {/* the tabs wrap inside their own box where the row is too narrow (a phone, a longer language), never a box that
          scrolls sideways with a hidden scroll bar (ADR-796 C12) */}
      <nav aria-label={t('costs.tabs')} className="-mb-px flex min-w-0 flex-wrap gap-x-1" data-testid="costs.tabs">
        {COST_TABS.map((tab) => (
          <Link
            key={tab}
            to={`${base}${tab === 'overview' ? '' : `/${tab}`}${props.state.search}`}
            aria-current={tab === props.current ? 'page' : undefined}
            className={`flex min-h-11 shrink-0 items-center whitespace-nowrap border-b-2 px-3 text-sm font-medium md:px-4 ${
              tab === props.current
                ? 'border-blue-700 text-gray-900'
                : 'border-transparent text-gray-600 hover:text-gray-900'
            }`}
            data-testid={`costs.tab.${tab}`}
          >
            {t(`costs.tab.${tab}`)}
          </Link>
        ))}
      </nav>
      <div className="flex min-w-0 flex-wrap items-start gap-2 pb-2">
        <PeriodBar state={props.state} bucket={props.bucket} refused={props.refused ?? null} />
        {props.reload !== undefined && (
          <button
            type="button"
            className="inline-flex min-h-11 min-w-11 items-center justify-center rounded-lg border border-gray-300 bg-white text-gray-700 hover:bg-gray-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 md:min-h-10 md:min-w-10"
            aria-label={t('costs.reload')}
            onClick={props.reload}
            data-testid="costs.bar.reload"
          >
            <svg
              viewBox="0 0 16 16"
              width="16"
              height="16"
              aria-hidden="true"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.5"
              strokeLinecap="round"
              strokeLinejoin="round"
            >
              <path d="M13.2 8a5.2 5.2 0 1 1-1.4-3.5" />
              <path d="M13.5 2.2V5.4H10.3" />
            </svg>
          </button>
        )}
      </div>
    </div>
  );
}

/** The hub's refusal of a field of the period, said at that field (`id` names it for `aria-describedby`). */
function Refusal({ field, id }: { readonly field: PeriodField; readonly id: string }) {
  const { t } = useI18n();
  return (
    <p id={id} role="alert" className="text-sm text-red-800" data-testid={`costs.refused.${field}`}>
      {t(`costs.refused.${field}`)}
    </p>
  );
}

/** One date-time field of a chosen span, marked invalid while the hub refused it. */
function SpanField(props: {
  readonly field: 'from' | 'to';
  readonly state: CostPeriodState;
  readonly refused: PeriodField | null;
}) {
  const { t } = useI18n();
  const { field, state } = props;
  const id = useId();
  const refused = props.refused === field;
  return (
    <span className="flex min-w-0 flex-col">
      <label className="flex min-h-11 items-center gap-2 text-sm">
        {t(field === 'from' ? 'costs.from' : 'costs.to')}
        <input
          type="datetime-local"
          className={`${FIELD} ${refused ? 'border-red-700' : 'border-gray-300'}`}
          value={state.span[field]}
          onChange={(event) => state.setSpan({ ...state.span, [field]: event.target.value })}
          aria-invalid={refused}
          {...(refused && { 'aria-describedby': id })}
          data-testid={`costs.${field}`}
        />
      </label>
      {refused && <Refusal field={field} id={id} />}
    </span>
  );
}

/** Hour or Day, the bucket of the course (`RangeSwitch`), for every period but 30 days (the hub refuses Hour for a
 *  chosen span longer than 7 days, said at the period). `bucket`: the bucket of the hub's answer, checked while the
 *  address names none. A page with a course puts it quietly into the tools of the course's card; a page without one
 *  needs none. */
export function BucketSwitch({
  state,
  bucket,
}: {
  readonly state: CostPeriodState;
  readonly bucket: 'hour' | 'day' | null;
}) {
  const { t } = useI18n();
  if (state.period === '30d') return null;
  const shown = state.bucket ?? bucket;
  return (
    <span className="flex flex-wrap items-center gap-1" data-testid="costs.bucket">
      <span className={QUIET} aria-hidden="true">
        {t('costs.bucket.label')}
      </span>
      <RangeSwitch
        ranges={BUCKET_RANGES}
        value={shown === null ? null : { id: shown }}
        onChange={(id) => state.setBucket(id as CostBucket)}
        testId="costs.bucket"
        label={t('costs.bucket.label')}
        text={(id) => t(`costs.bucket.${id}`)}
      />
    </span>
  );
}

/** The period switch (`RangeSwitch`: a radio group, arrow keys, one tab stop): Day, Week, Month and, last, "Custom", a
 *  chosen span with its two date-time fields. `withBucket`: Hour or Day stands beside it (`BucketSwitch`; a page whose
 *  course has a card of its own puts it there instead). `bucket`: the bucket of the hub's answer; `refused`: the field
 *  the hub's pointer names in its refusal of the period (`400 request_invalid`), said at that field. */
export function PeriodBar({
  state,
  bucket,
  refused = null,
  withBucket = false,
}: {
  readonly state: CostPeriodState;
  readonly bucket: 'hour' | 'day' | null;
  readonly refused?: PeriodField | null;
  readonly withBucket?: boolean;
}) {
  const { t } = useI18n();
  const bucketId = useId();
  const periodId = useId();
  return (
    <div className="flex min-w-0 flex-col gap-2" data-testid="costs.period" data-period={state.period}>
      <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-2">
        <RangeSwitch
          ranges={PERIOD_RANGES}
          value={{ id: state.period }}
          onChange={(id) => state.setPeriod(id as CostPeriod)}
          testId="costs.period"
          label={t('costs.period.label')}
          text={(id) => t(`costs.period.${id}`)}
        />
        {withBucket && <BucketSwitch state={state} bucket={bucket} />}
      </div>
      {refused === 'period' && <Refusal field="period" id={periodId} />}
      {refused === 'bucket' && <Refusal field="bucket" id={bucketId} />}
      {state.period === 'range' && (
        <div className="flex min-w-0 flex-wrap gap-x-4 gap-y-1">
          <SpanField field="from" state={state} refused={refused} />
          <SpanField field="to" state={state} refused={refused} />
        </div>
      )}
      {state.query === null && (
        <p role="alert" className="text-sm text-red-800" data-testid="costs.range-invalid">
          {t('costs.range.invalid')}
        </p>
      )}
    </div>
  );
}

/** The texts and test IDs of a read of `area` in the shared `ReadState` of `ui/calm/ReadState.tsx`: `costs` for a cost
 *  read, the AI value overview's own areas for its reads (ADR-1164). */
const readTexts = (area: string) => ({ failed: `${area}.failed`, loading: `${area}.loading`, testId: area }) as const;

/** The shared state of a read (`ui/calm/ReadState.tsx`), and nothing while the chosen span is no span or for a refusal
 *  of a field of the period (the period switch says both at their place). `area`: the text area whose `failed` and
 *  `loading` the line says and names its test IDs after. */
export function ReadState({
  read,
  asked,
  area = 'costs',
}: {
  readonly read: CostRead<unknown>;
  readonly asked: boolean;
  readonly area?: string;
}) {
  if (!asked || read.refused !== null) return null;
  return <SharedReadState read={read} {...readTexts(area)} />;
}

/** The shared failed re-read beside the kept answer (`ui/calm/ReadState.tsx`: an automatic re-read on the interval,
 *  when the page is visible again or after a reconnect, or a further page), and nothing for a refusal of a field of the
 *  period. */
export function StaleFailure({ read, area = 'costs' }: { readonly read: CostRead<unknown>; readonly area?: string }) {
  if (read.refused !== null) return null;
  return <SharedStaleFailure read={read} {...readTexts(area)} />;
}

/** The (i) of a figure: the button and, opened, the sheet with how it is computed. */
export function CostInfo({
  title,
  testId,
  children,
}: {
  readonly title: string;
  readonly testId: string;
  readonly children: ReactNode;
}) {
  const { t } = useI18n();
  return (
    <Explain label={t('costs.info.about', { title })} closeLabel={t('costs.info.close')} title={title} testId={testId}>
      {children}
    </Explain>
  );
}

/** A time of the hub as the app writes an exact time (`exactTime`), in the answer's time zone. */
export function useTimeText(view: CostView): (at: number) => string {
  const { locale } = useI18n();
  return useCallback((at: number) => exactTime(at, { locale, timeZone: view.timeZone }), [locale, view.timeZone]);
}

/** A cost type in words: a resource with a market price in the words of the price list (`billing.market.resource.*`),
 *  the tokens and the runtime in the words of the cost monitoring. */
const typeName = (t: (key: string) => string, type: string): string =>
  (PRICED_RESOURCES as readonly string[]).includes(type)
    ? t(`billing.market.resource.${type}`)
    : t(`costs.type.${type}`);

/** The units of the hub's quantities (contracts/api/org-costs.response.json). */
const UNITS: readonly string[] = ['tokens', 'vcpu_hour', 'gib_hour', 'gib_month', 'hour', 'gib'];

/** The unit of a quantity in words ("vCPU hours"); a unit this client has no word for is shown as the hub names it. */
export const unitText = (t: (key: string) => string, unit: string): string =>
  UNITS.includes(unit) ? t(`costs.unit.${unit}`) : unit;

/** The market prices of the span, of one resource or of all: the hub sends them to an admin only (ADR-477 section 7),
 *  and the one place of the list with its sources is the section "Credit and usage" - an admin gets the link to it (or
 *  the line that no market price was in force), anyone else the formula alone. */
function MarketPrices({ view, resource }: { readonly view: CostView; readonly resource: string | null }) {
  const { t } = useI18n();
  // one person's page names no rates (they are the overview's), and a member who is no admin gets no market prices
  if (view.rates === null || view.rates.marketPrices === null) return null;
  const prices = view.rates.marketPrices.filter((price) => resource === null || price.resource === resource);
  if (prices.length === 0)
    return (
      <p className={QUIET} data-testid="costs.rates.none">
        {t('costs.rates.none')}
      </p>
    );
  return (
    <p data-testid="costs.rates.market">
      <Link className={LINK} to={`${pagePath('billing', view.orgId)!}#${MARKET_ANCHOR}`} data-testid="costs.rates.link">
        {t('costs.rates.market')}
      </Link>
    </p>
  );
}

/** The bases of the token values of the span (`provider`, `list_price`, `subscription_equivalent`). */
function TokenBases({ view }: { readonly view: CostView }) {
  const { t } = useI18n();
  if (view.rates === null || view.rates.tokenBases.length === 0) return null;
  const bases = view.rates.tokenBases.map((basis) => t(`consumption.basis.${basis}`)).join(', ');
  return <p data-testid="costs.rates.bases">{t('costs.rates.bases', { bases })}</p>;
}

/** The price list versions of the charges of the span. */
function PriceLists({ view }: { readonly view: CostView }) {
  const { t, locale } = useI18n();
  if (view.rates === null || view.rates.priceListVersions.length === 0) return null;
  const versions = view.rates.priceListVersions.map((version) => formatNumber(version, locale)).join(', ');
  return <p data-testid="costs.rates.versions">{t('costs.rates.versions', { versions })}</p>;
}

/** What the computed costs are, with every rate of the span. */
export function ComputedFormula({ view }: { readonly view: CostView }) {
  const { t } = useI18n();
  return (
    <>
      <p data-testid="costs.formula.computed">{t('costs.formula.computed')}</p>
      <TokenBases view={view} />
      <MarketPrices view={view} resource={null} />
    </>
  );
}

/** What the real costs are, with the price lists of the span. */
export function RealFormula({ view }: { readonly view: CostView }) {
  const { t } = useI18n();
  return (
    <>
      <p data-testid="costs.formula.real">{t('costs.formula.real')}</p>
      <PriceLists view={view} />
    </>
  );
}

/** The two headline figures, side by side and never added: real (charged) and computed (equivalent). */
export function Headline({ view }: { readonly view: CostView }) {
  const { t, locale } = useI18n();
  const money = useMoney();
  const time = useTimeText(view);
  const { totals } = view;
  const realTitle = t('costs.real.title');
  const computedTitle = t('costs.computed.title');
  const without = totals.withoutTask;
  const figures = t('costs.figures');
  // the hours before the exact recording: how they are spread, behind the (i) of the figures
  const spread =
    view.recordedSince !== null && view.from < view.recordedSince ? (
      <Info topic={figures} testId="costs.figures.info">
        {t('costs.spread', { time: time(view.recordedSince) })}
      </Info>
    ) : undefined;
  return (
    // the prototype's card "Costs" with its figures as tiles: real and computed costs (never added), the tokens and the
    // tasks, each the hub's
    <Card title={figures} info={spread} testId="costs.headline">
      <dl className={TILES}>
        <div className={TILE} data-testid="costs.real">
          <dt className="flex items-center gap-1 text-sm text-gray-700">
            <span data-testid="costs.real.label">{realTitle}</span>
            <CostInfo title={realTitle} testId="costs.real.info">
              <RealFormula view={view} />
            </CostInfo>
          </dt>
          <dd className={TILE_VALUE} data-testid="costs.real.value">
            {money(totals.realMicroUsd)}
          </dd>
          {without !== null && without.realMicroUsd > 0 && (
            <dd className={QUIET} data-testid="costs.without-task">
              {without.charges === 1
                ? t('costs.without-task.one', { amount: money(without.realMicroUsd) })
                : t('costs.without-task', {
                    amount: money(without.realMicroUsd),
                    count: formatNumber(without.charges, locale),
                  })}
            </dd>
          )}
        </div>
        <div className={TILE} data-testid="costs.computed">
          <dt className="flex items-center gap-1 text-sm text-gray-700">
            <span data-testid="costs.computed.label">{computedTitle}</span>
            <CostInfo title={computedTitle} testId="costs.computed.info">
              <ComputedFormula view={view} />
            </CostInfo>
          </dt>
          <dd className={TILE_VALUE} data-testid="costs.computed.value">
            {money(totals.computedMicroUsd)}
          </dd>
        </div>
        <div className={TILE} data-testid="costs.tokens">
          <dt className="text-sm text-gray-700">{t('costs.col.tokens')}</dt>
          <dd className={TILE_VALUE}>{formatCompact(totals.tokens, locale)}</dd>
          <dd className={QUIET} data-testid="costs.quantities">
            {t('costs.quantities', { tokens: formatCompact(totals.tokens, locale) })}
          </dd>
        </div>
        <div className={TILE} data-testid="costs.tasks-count">
          <dt className="text-sm text-gray-700">{t('costs.col.tasks')}</dt>
          <dd className={TILE_VALUE}>{totals.tasks === null ? '–' : formatNumber(totals.tasks, locale)}</dd>
        </div>
      </dl>
      {/* what the figures leave out stays in sight (06-web.md section 12.3c, C15), across the card to stay low */}
      {view.egressThrough !== null && (
        <p className={`-mt-2 px-4 pb-4 ${QUIET}`} data-testid="costs.egress-through">
          {t('costs.egress.through', { time: time(view.egressThrough) })}
        </p>
      )}
    </Card>
  );
}

/** The compact rows of one kind of the split by type: each type (with the (i) of its formula and rates), the hub's
 *  share as a bar with its percent, and the amount – one line per type. */
function TypeList({
  view,
  rows,
  kind,
}: {
  readonly view: CostView;
  readonly rows: readonly TypeRow[];
  readonly kind: 'computed' | 'real';
}) {
  const { t } = useI18n();
  const money = useMoney();
  return (
    <ul
      aria-label={t(`costs.types.${kind}`)}
      className="flex min-w-0 flex-col divide-y divide-gray-100 rounded-lg border border-gray-200 bg-white"
      data-calm-list=""
      data-testid={`costs.types.${kind}`}
    >
      {rows.map((row) => (
        <li
          key={row.type}
          className="grid min-h-11 min-w-0 grid-cols-[minmax(7.5rem,2fr)_minmax(0,3fr)_minmax(4.5rem,2fr)] items-center gap-x-4 px-4 py-1"
          data-calm-item=""
          data-testid="costs.type"
          data-type={row.type}
        >
          <span className="inline-flex min-w-0 items-center gap-1">
            <span className="min-w-0 break-words text-sm" data-testid="costs.type.name">
              {typeName(t, row.type)}
            </span>
            <CostInfo title={typeName(t, row.type)} testId={`costs.type.info.${kind}.${row.type}`}>
              <p data-testid="costs.type.formula">{t(`costs.formula.${kind}.${row.type}`)}</p>
              {kind === 'computed' && row.type !== 'tokens' && <MarketPrices view={view} resource={row.type} />}
              {kind === 'computed' && row.type === 'tokens' && <TokenBases view={view} />}
              {kind === 'real' && <PriceLists view={view} />}
            </CostInfo>
          </span>
          <Meter
            value={Math.round(row.share * 100)}
            max={100}
            label={t('costs.share.type', { type: typeName(t, row.type), kind: t(`costs.kind.${kind}`) })}
            testId="costs.type.share"
          />
          <span className="text-right text-sm tabular-nums" data-testid="costs.type.amount">
            {money(row.amountMicroUsd)}
          </span>
        </li>
      ))}
    </ul>
  );
}

/** The quantities of every type beside their amounts (closed until asked for): the quantity with its unit and, for a
 *  computed type, the quantity for which no market price was in force ("without a price"). */
function Quantities({ view }: { readonly view: CostView }) {
  const { t, locale } = useI18n();
  const money = useMoney();
  const rows = [
    ...view.byType.computed.map((row) => ({ row, kind: 'computed' as const })),
    ...view.byType.real.map((row) => ({ row, kind: 'real' as const })),
  ];
  const columns: Column<(typeof rows)[number]>[] = [
    {
      id: 'type',
      header: t('costs.col.type'),
      // the kind as a label of its own ("berechnet"), not the inflected word of the share's sentence ("berechneten")
      cell: ({ row, kind }) =>
        t('costs.type.of-kind', { type: typeName(t, row.type), kind: t(`costs.kind.label.${kind}`) }),
    },
    { id: 'amount', header: t('costs.col.amount'), align: 'end', cell: ({ row }) => money(row.amountMicroUsd) },
    {
      id: 'quantity',
      header: t('costs.col.quantity'),
      cell: ({ row }) => (
        <span className="flex flex-col">
          <span data-testid="costs.type.quantity">
            {t('costs.quantity', { quantity: formatNumber(row.quantity, locale), unit: unitText(t, row.unit) })}
          </span>
          {row.unpricedQuantity > 0 && (
            <span className={QUIET} data-testid="costs.type.unpriced">
              {t('costs.unpriced', {
                quantity: formatNumber(row.unpricedQuantity, locale),
                unit: unitText(t, row.unit),
              })}
            </span>
          )}
        </span>
      ),
    },
  ];
  return (
    <Disclosure summary={t('costs.quantities.title')} urlKey="quantities" testId="costs.quantities-detail">
      <ResponsiveTable
        label={t('costs.quantities.title')}
        columns={columns}
        rows={rows}
        getKey={({ row, kind }) => `${kind}.${row.type}`}
        testId="costs.quantities.table"
      />
    </Disclosure>
  );
}

/** The rows of the models an overview shows; the rest is the full list's (`/o/:org/costs/models`). */
export const MODELS_SHOWN = 5;

/** The columns of the models: model, computed amount, the hub's share as a bar, real amount, tokens. */
export function useModelColumns(): Column<ModelRow>[] {
  const { t, locale } = useI18n();
  const money = useMoney();
  return [
    {
      id: 'model',
      header: t('costs.col.model'),
      kind: 'title',
      sortable: true,
      cell: (row) => (row.modelId === null ? t('costs.models.unknown') : row.modelId),
      sortValue: (row) => row.modelId ?? '',
    },
    {
      id: 'computed',
      header: t('costs.col.computed'),
      kind: 'num',
      sortable: true,
      cell: (row) => money(row.computedMicroUsd),
      sortValue: (row) => row.computedMicroUsd,
    },
    {
      id: 'share',
      header: t('costs.col.share'),
      kind: 'extra',
      numeric: true,
      sortable: true,
      cell: (row) => (
        <Meter
          value={Math.round(row.share * 100)}
          max={100}
          label={t('costs.share.model', { model: row.modelId ?? t('costs.models.unknown') })}
          testId="costs.model.share"
        />
      ),
      sortValue: (row) => row.share,
    },
    {
      id: 'real',
      header: t('costs.col.real'),
      kind: 'num',
      sortable: true,
      cell: (row) => money(row.realMicroUsd),
      sortValue: (row) => row.realMicroUsd,
    },
    {
      id: 'tokens',
      header: t('costs.col.tokens'),
      kind: 'extra',
      numeric: true,
      sortable: true,
      cell: (row) => <span className="font-mono text-xs text-gray-500">{formatCompact(row.tokens, locale)}</span>,
      sortValue: (row) => row.tokens,
    },
  ];
}

/** The key of a model row (the model not known: ''). */
export const modelKey = (row: ModelRow): string => row.modelId ?? '';

/** The split by model of the token costs: the hub's rows, the first `shown` (`MODELS_SHOWN` unless the page asks for
 *  fewer), then "Show all {n}" (n: the hub's `models_count`, the models with tokens or a charge in the span, before the
 *  hub's cut) to the full list `allTo`. */
function ModelsTable({
  view,
  allTo,
  shown = MODELS_SHOWN,
}: {
  readonly view: CostView;
  readonly allTo: string;
  readonly shown?: number;
}) {
  const { t, locale } = useI18n();
  const columns = useModelColumns();
  // a head orders the first rows the overview shows (the hub's order without a choice)
  const sorted = useTableSort(columns, view.models.slice(0, shown), { locale });
  if (view.models.length === 0)
    return (
      <p className={`${QUIET} px-4 pb-4`} data-testid="costs.models.none">
        {t('costs.models.none')}
      </p>
    );
  return (
    <>
      <ResponsiveTable
        label={t('costs.models.title')}
        columns={columns}
        rows={sorted.rows}
        getKey={modelKey}
        limit={shown}
        sort={sorted.sort}
        onSort={sorted.onSort}
        testId="costs.models.table"
      />
      {view.modelsCount > shown && (
        <div className="border-t border-gray-200 px-4 py-2">
          <Link
            className="inline-flex min-h-11 items-center text-sm font-medium text-blue-800 hover:underline md:min-h-8"
            to={allTo}
            data-testid="costs.models.overview.show-all"
            data-total={view.modelsCount}
          >
            {t('calm.overview.show-all', { count: formatNumber(view.modelsCount, locale) })}
          </Link>
        </div>
      )}
    </>
  );
}

/** The split by model of the token costs as the prototype's card "By model": the hub's rows, the first `shown`
 *  (`MODELS_SHOWN` unless the page asks for fewer), then "Show all {n}" (n: the hub's `models_count`) to the full list
 *  `allTo`. */
export function ModelsCard({
  view,
  allTo,
  shown = MODELS_SHOWN,
}: {
  readonly view: CostView;
  readonly allTo: string;
  readonly shown?: number;
}) {
  const { t } = useI18n();
  return (
    <section className="min-w-0" data-testid="costs.models">
      <Card title={t('costs.models.title')} count={view.modelsCount}>
        <ModelsTable view={view} allTo={allTo} shown={shown} />
      </Card>
    </section>
  );
}

/** The split by model in "By cost type" of a person's page: closed until asked for. */
function Models({ view, allTo }: { readonly view: CostView; readonly allTo: string }) {
  const { t } = useI18n();
  return (
    <Disclosure summary={t('costs.models.title')} urlKey="models" testId="costs.models">
      <ModelsTable view={view} allTo={allTo} />
    </Disclosure>
  );
}

/** The line of a full list the hub cut at its cap (`limits`): "The list shows the first {n} in this order." - the hub
 *  cuts in the chosen order, so the line names no measure; without a cap of the hub the line names no number. */
export function Truncated({ cap, testId }: { readonly cap: number | null; readonly testId: string }) {
  const { t, locale } = useI18n();
  return (
    <p className={QUIET} data-testid={testId}>
      {cap === null ? t('costs.truncated.some') : t('costs.truncated', { count: formatNumber(cap, locale) })}
    </p>
  );
}

/** "By cost type": the computed and the real split, each with amount, share, quantity; tokens by model and the
 *  quantities on request. `modelsTo`: the full list of the models. The disclosure that holds it names it; the section
 *  carries the name for assistive technology. */
export function ByType({
  view,
  modelsTo,
  models = true,
}: {
  readonly view: CostView;
  readonly modelsTo: string;
  /** The split by model inside (a person's page); the overview shows it as a card of its own. */
  readonly models?: boolean;
}) {
  const { t } = useI18n();
  return (
    <section className="flex min-w-0 flex-col gap-4" aria-label={t('costs.types.title')} data-testid="costs.types">
      <p className="text-sm font-medium text-gray-700">{t('costs.types.computed')}</p>
      <TypeList view={view} rows={view.byType.computed} kind="computed" />
      <p className="text-sm font-medium text-gray-700">{t('costs.types.real')}</p>
      <TypeList view={view} rows={view.byType.real} kind="real" />
      {models && <Models view={view} allTo={modelsTo} />}
      <Quantities view={view} />
    </section>
  );
}

/** The two kinds of the course: the computed costs (the default, as the page's first figure) and the real ones. */
const COURSE_KINDS: readonly Range[] = [{ id: 'computed' }, { id: 'real' }];

/** The course as the prototype's chart card: one line chart (`calm/LineChart`) of the hub's series per type of the
 *  chosen kind over the hub's buckets – the first type in the primary colour, the second in the tertiary, every further
 *  one in a muted tone, each named at its end; a type the hub has only zeros for in the span draws no line. The card's
 *  tools: the (i) of the kind's formula, the kind (computed or real costs) and, quietly, Hour or Day
 *  (`BucketSwitch`). Below the chart the exact values of every bucket on request (the accessible data table). The
 *  client draws the hub's figures and adds none up (E-58). */
export function CourseCard({ view, state }: { readonly view: CostView; readonly state: CostPeriodState }) {
  const { t, locale } = useI18n();
  const units = useUnits();
  const money = useMoney();
  const [kind, setKind] = useState<'computed' | 'real'>('computed');
  const types: readonly string[] = kind === 'computed' ? COMPUTED_TYPES : REAL_TYPES;
  const values = (type: string): readonly number[] =>
    kind === 'computed'
      ? view.series.computed[type as (typeof COMPUTED_TYPES)[number]]
      : view.series.real[type as (typeof REAL_TYPES)[number]];
  const drawn = types.filter((type) => values(type).some((value) => value > 0));
  const x = view.series.buckets.map((at) => at / 1000);
  const data: ChartData = { x, series: types.map((type) => ({ metric: type, values: values(type) })) };
  const time = new Intl.DateTimeFormat(locale, {
    dateStyle: 'medium',
    ...(view.bucket === 'hour' && { timeStyle: 'short' }),
    timeZone: view.timeZone,
  });
  const tick = new Intl.DateTimeFormat(locale, {
    ...(view.bucket === 'hour' ? { hour: '2-digit', minute: '2-digit' } : { day: 'numeric', month: 'short' }),
    timeZone: view.timeZone,
  });
  const per = t(`costs.bucket.per.${view.bucket}`);
  const title = t(`costs.course.${kind}`, { per });
  return (
    <Card
      title={title}
      testId="costs.course-card"
      tools={
        <>
          <CostInfo title={title} testId={`costs.course.${kind}.info`}>
            {kind === 'computed' ? <ComputedFormula view={view} /> : <RealFormula view={view} />}
          </CostInfo>
          <RangeSwitch
            ranges={COURSE_KINDS}
            value={{ id: kind }}
            onChange={(id) => setKind(id as 'computed' | 'real')}
            testId="costs.course.kind"
            label={t('costs.course.title')}
            text={(id) => t(`costs.col.${id}`)}
          />
          <BucketSwitch state={state} bucket={view.bucket} />
        </>
      }
    >
      <section
        className="flex min-w-0 flex-col gap-2 pb-4"
        aria-label={title}
        data-testid="costs.course"
        data-bucket={view.bucket}
        data-kind={kind}
      >
        {drawn.length === 0 ? (
          <p className={`${QUIET} px-4`} data-testid="costs.course.empty">
            {t('monitoring.chart.empty')}
          </p>
        ) : (
          <LineChart
            title={title}
            series={drawn.map((type) => ({ label: typeName(t, type), values: values(type) }))}
            xLabels={view.series.buckets.map((at) => tick.format(at))}
            yUnit="USD"
            // the value axis in short dollars ("1.2K")
            format={(value) => formatCompact(value / 1_000_000, locale)}
            testId="costs.course.chart"
          />
        )}
        <div className="px-4">
          <Disclosure summary={t('monitoring.chart.table')} urlKey="course-table" testId="costs.course.table">
            <DataTable
              title={title}
              data={data}
              labels={types.map((type) => typeName(t, type))}
              format={money}
              formatTime={(value) => time.format(value * 1000)}
              formatTick={units.tick}
              timeLabel={t('monitoring.chart.time')}
            />
          </Disclosure>
        </div>
      </section>
    </Card>
  );
}

/** A person's name as plain text whose name is the link to the person's page; the ID is copied in the row's menu
 *  (`copyAction`), never beside the name. */
export function PersonLink({ name, id, to }: { readonly name: string; readonly id: string; readonly to: string }) {
  return (
    <Link className={CELL_LINK} to={to} data-testid="costs.person.link" data-user={id}>
      {name}
    </Link>
  );
}

/** A link in a table cell (the design's: the text colour, underlined on hover). */
export const CELL_LINK =
  'inline-flex min-h-11 min-w-0 items-center [overflow-wrap:anywhere] hover:underline md:min-h-0';

/** The row menu's action that copies an ID to the clipboard ("Copy ID", or "Copy the ID of {name}" for a second thing
 *  of the row). */
export function useCopyAction(): (id: string, testId: string, name?: string) => RowMenuItem {
  const { t } = useI18n();
  return useCallback(
    (id: string, testId: string, name?: string) => ({
      id: testId,
      label: name === undefined ? t('calm.copy-id') : t('calm.copy-id.named', { name }),
      onSelect: () => void navigator.clipboard.writeText(id).catch(() => undefined),
      testId,
    }),
    [t],
  );
}

/** What `TaskName` needs of a task: the cost monitoring's row and the AI value overview's (ADR-1164) both carry it. */
type NamedTask = Pick<TaskCosts, 'taskId' | 'number' | 'readable'>;

/** The title of a task the caller reads, read once it is shown. */
function ReadableTitle({ task }: { readonly task: NamedTask }) {
  const { t } = useI18n();
  const title = useTaskTitle(task.taskId);
  // work management on: a task with a key is named by its key before its title (ADR-906 section 2; WM-06)
  const label = useStoredLabel(task.taskId);
  const number = t('costs.task.number', { number: task.number });
  if (title.status !== 'verified') return <>{label?.kind === 'key' ? label.text : number}</>;
  return <>{keyedWords(label, title.text, t('costs.task.titled', { number, title: title.text }))}</>;
}

/** A task by its number and, where the caller reads it, its title, linking to its tab "Consumption"; a task of a
 *  workgroup the caller does not read is its number alone, without a link (ADR-1010 section 5). */
export function TaskName({ task, org }: { readonly task: NamedTask; readonly org: string }) {
  const { t } = useI18n();
  if (!task.readable)
    return (
      <span className="inline-flex min-h-11 flex-wrap items-baseline gap-x-2" data-testid="costs.task.hidden">
        <span>{t('costs.task.number', { number: task.number })}</span>
        <span className={QUIET}>{t('costs.task.unreadable')}</span>
      </span>
    );
  return (
    <Link className={CELL_LINK} to={consumptionPath(org, task.taskId)} data-testid="costs.task.link">
      <ReadableTitle task={task} />
    </Link>
  );
}
