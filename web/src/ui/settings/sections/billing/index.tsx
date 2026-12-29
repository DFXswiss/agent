// Settings section "Credit and usage" (12-billing.md section 9, ADR-062 section 7): the active organization's balance,
// a clear notice when the credit is used up, the prices in force, the credit history and the consumption per day, per
// workgroup and, when the hub sends it, per person (ADR-083) (`GET /v1/orgs/{org}/billing`). There is no payment and
// no top-up: the operator adds credit. Of every list the page asks for the first ten rows (`limit=10`) and names the
// hub's total in the link to its list page (`paths.ts`, `screens/billing/BillingLists.tsx`): the newest credit entries
// and days, the workgroups and people with the largest amounts, the first model prices. An admin also sees the newest
// ten market prices of the USD equivalent with the source of each (ADR-477 section 7,
// `GET /v1/orgs/{org}/market-prices`).
//
// The look is the prototype's page "Billing" of the DFX Work design (06-web.md section 12.3a): summary first - the
// balance as a figure, the notice of a used-up credit as a ring with its word -, then the card "Usage by" with one
// segmented control (day, workgroup, person; `?by=`): the days as the design's line chart of the two costs with their
// exact figures behind a closed line, the workgroups and the people as card tables; then the cards of the credit
// history, the prices and the market prices, each a card table; its heads order the rows while every row of the list is
// shown (an order of ten of many would be none). Every figure is the hub's, shown
// as it is (rule E-58): the rows are ordered, never summed.
import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  formatRuntime,
  formatUsd,
  loadOrgBilling,
  type Consumption,
  type CreditEntry,
  type DayConsumption,
  type GroupConsumption,
  type OrgBilling,
  type PersonConsumption,
} from '../../../../core/billing/billing';
import { loadMarketPrices, type MarketPrice, type MarketPrices } from '../../../../core/consumption/prices';
import { parseTime } from '../../../../core/encoding/time';
import { COUNTED_MAX } from '../../../../core/org/pages';
import { TimeLabel } from '../../../calm/TimeLabel';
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
import { usePeople } from '../../../task-tabs/people';
import { useReason } from '../github/reason';
import { Disclosure } from '../../../calm/Disclosure';
import { LineChart } from '../../../calm/LineChart';
import { Overview, OVERVIEW_LIMIT } from '../../../calm/Overview';
import { type Column, ResponsiveTable } from '../../../calm/ResponsiveTable';
import { Segmented } from '../../../calm/Segmented';
import { StateLabel } from '../../../calm/StateLabel';
import { useQueryParam } from '../../../calm/useQuery';
import { useTableSort } from '../../../calm/useTableSort';
import { Card } from '../../../calm/Card';
import { Info } from '../../../calm/Info';
import { ShortId } from '../../../calm/ShortId';
import { selectDirectory } from '../../../../core/tasks/directory';
import type { RowAttributes } from '../../../lists/WindowedList';
import { MarketAmount, MarketSource, useMarketName } from './market';
import { type BillingList, billingListPath } from './paths';

/** A line of the card's own text (a note, a failure), with the card's inset. */
const PAD = 'px-4 pb-4 text-sm text-gray-600';

/** The cost columns every usage table shares: the model, the runtime and the hub's total of the row. */
function useCostColumns<T extends Consumption>(): Column<T>[] {
  const { t, locale } = useI18n();
  return useMemo(
    () => [
      {
        id: 'tokens',
        header: t('billing.usage.tokens'),
        kind: 'num',
        sortable: true,
        cell: (row: T) => formatUsd(row.tokensMicroUsd, locale),
        sortValue: (row: T) => row.tokensMicroUsd,
      },
      {
        id: 'runtime',
        header: t('billing.usage.runtime'),
        kind: 'num',
        sortable: true,
        cell: (row: T) => formatUsd(row.runtimeMicroUsd, locale),
        sortValue: (row: T) => row.runtimeMicroUsd,
      },
      {
        id: 'total',
        header: t('billing.usage.total'),
        kind: 'num',
        sortable: true,
        cell: (row: T) => formatUsd(row.totalMicroUsd, locale),
        sortValue: (row: T) => row.totalMicroUsd,
      },
    ],
    [t, locale],
  );
}

/** Whether the page shows every row of a list of `total` rows (undefined: the hub names no number). */
const isWhole = (total: number | undefined): boolean => total !== undefined && total <= OVERVIEW_LIMIT;

/** The way from the first rows of a list to its list page, below the table of a card; nothing for a whole list. */
function ShowAll(props: { readonly org: string; readonly list: BillingList; readonly total: number | undefined }) {
  const { org, list, total } = props;
  if (isWhole(total)) return null;
  return (
    <div className="px-4 pb-2">
      <Overview total={total ?? null} more allTo={billingListPath(org, list)} testId={`billing.all.${list}`} />
    </div>
  );
}

/** A card table of the first usage rows, with the way to all of them. */
function BillingTable<T extends Consumption>(props: {
  readonly label: string;
  readonly first: Column<T>;
  readonly extra?: Column<T>;
  readonly rows: readonly T[];
  readonly getKey: (row: T) => string;
  /** Further `data-*` attributes of a row (the person of a row of the people). */
  readonly rowAttributes?: (row: T) => RowAttributes;
  readonly org: string;
  readonly list: BillingList;
  readonly total: number | undefined;
  readonly testId: string;
}) {
  const { t, locale } = useI18n();
  const costs = useCostColumns<T>();
  const { first, extra } = props;
  const columns = useMemo(
    () => [first, ...costs.slice(0, 2), ...(extra === undefined ? [] : [extra]), costs[2]!],
    [first, extra, costs],
  );
  const sorted = useTableSort(columns, props.rows, { locale });
  if (props.rows.length === 0)
    return (
      <p className={PAD} data-testid={`${props.testId}.empty`}>
        {t('billing.usage.empty')}
      </p>
    );
  return (
    <>
      <ResponsiveTable
        label={props.label}
        columns={columns}
        rows={sorted.rows}
        getKey={props.getKey}
        {...(props.rowAttributes !== undefined && { rowAttributes: props.rowAttributes })}
        limit={OVERVIEW_LIMIT}
        {...(isWhole(props.total) && { sort: sorted.sort, onSort: sorted.onSort })}
        testId={props.testId}
      />
      <ShowAll org={props.org} list={props.list} total={props.total} />
    </>
  );
}

function BillingDays({ billing, org }: { readonly billing: OrgBilling; readonly org: string }) {
  const { t, locale } = useI18n();
  // the chart runs over every day with consumption, from the oldest to the newest; the hub's figures as they are
  const { days, series: course } = billing;
  const first = useMemo<Column<DayConsumption>>(
    () => ({
      id: 'day',
      header: t('billing.usage.day'),
      kind: 'title',
      sortable: true,
      cell: (row) => <span className="font-mono text-xs font-normal">{row.day}</span>,
      sortValue: (row) => row.day,
    }),
    [t],
  );
  if (days.length === 0)
    return (
      <p className={PAD} data-testid="billing.days.empty">
        {t('billing.usage.empty')}
      </p>
    );
  return (
    <div className="flex min-w-0 flex-col gap-4 pb-4" data-testid="billing.usage.days">
      <LineChart
        title={t('billing.days')}
        series={[
          { label: t('billing.usage.tokens'), values: course.map((row) => row.tokensMicroUsd / 1_000_000) },
          { label: t('billing.usage.runtime'), values: course.map((row) => row.runtimeMicroUsd / 1_000_000) },
        ]}
        xLabels={course.map((row) => row.day)}
        format={(value) => formatUsd(value * 1_000_000, locale)}
        testId="billing.days.chart"
      />
      <div className="px-4">
        <Disclosure summary={t('billing.usage.figures')} testId="billing.days.figures">
          <BillingTable
            label={t('billing.days')}
            first={first}
            rows={days}
            getKey={(row) => row.day}
            org={org}
            list="days"
            total={billing.totals.days}
            testId="billing.days"
          />
        </Disclosure>
      </div>
    </div>
  );
}

function BillingWorkgroups({ org, billing }: { readonly org: string; readonly billing: OrgBilling }) {
  const { t } = useI18n();
  const { app } = useAppEnv();
  // the names the client already holds for the organization's workgroups; the ID (short) where it holds none
  const names = useStore(selectDirectory(org), app.store).workgroups;
  const first = useMemo<Column<GroupConsumption>>(
    () => ({
      id: 'workgroup',
      header: t('billing.usage.workgroup'),
      kind: 'title',
      sortable: true,
      cell: (row) => {
        const name = names.get(row.wgId);
        return name === undefined ? <ShortId id={row.wgId} testId="billing.workgroups.id" /> : name;
      },
      sortValue: (row) => names.get(row.wgId) ?? row.wgId,
    }),
    [t, names],
  );
  const extra = useMemo<Column<GroupConsumption>>(
    () => ({
      id: 'time',
      header: t('billing.usage.time'),
      kind: 'extra',
      sortable: true,
      cell: (row) => <span className="font-mono text-xs text-gray-500">{formatRuntime(row.runtimeMs)}</span>,
      sortValue: (row) => row.runtimeMs,
    }),
    [t],
  );
  return (
    <BillingTable
      label={t('billing.workgroups')}
      first={first}
      extra={extra}
      rows={billing.workgroups}
      getKey={(row) => row.wgId}
      org={org}
      list="workgroups"
      total={billing.totals.workgroups}
      testId="billing.workgroups"
    />
  );
}

function BillingPeople(props: {
  readonly org: string;
  readonly rows: readonly PersonConsumption[];
  readonly total: number | undefined;
}) {
  const { org, rows, total } = props;
  const { t } = useI18n();
  const { me, name } = usePeople(org);
  const label = useCallback(
    (user: string | null) => {
      if (user === null) return t('billing.people.none');
      return user === me ? t('task.chat.author.you') : name(user);
    },
    [t, me, name],
  );
  const first = useMemo<Column<PersonConsumption>>(
    () => ({
      id: 'person',
      header: t('billing.usage.person'),
      kind: 'title',
      sortable: true,
      cell: (row) => label(row.userId),
      sortValue: (row) => label(row.userId),
    }),
    [t, label],
  );
  return (
    <BillingTable
      label={t('billing.people')}
      first={first}
      rows={rows}
      getKey={(row) => row.userId ?? ''}
      rowAttributes={(row) => ({ 'data-user': row.userId ?? '' })}
      org={org}
      list="people"
      total={total}
      testId="billing.people"
    />
  );
}

/** The ways the usage is grouped (`?by=`): by day (the default), by workgroup and, from a hub that sends it, by person. */
const BY = ['workgroup', 'person', 'day'] as const;
type By = (typeof BY)[number];

function Usage({ billing, org }: { readonly billing: OrgBilling; readonly org: string }) {
  const { t } = useI18n();
  const [value, setValue] = useQueryParam('by');
  const ways = billing.people === null ? BY.filter((way) => way !== 'person') : BY;
  const by: By = ways.find((way) => way === value) ?? 'day';
  return (
    <Card
      title={t(`billing.usage.by.${by}`)}
      count={by === 'person' ? null : t('billing.usage.period')}
      tools={
        <Segmented
          value={by}
          values={ways}
          label={t('billing.usage.by')}
          text={(way) => t(`billing.usage.way.${way}`)}
          onChange={(way) => setValue(way === 'day' ? null : way)}
          testId="billing.usage.by"
        />
      }
      testId="billing.usage"
    >
      {by === 'day' && <BillingDays billing={billing} org={org} />}
      {by === 'workgroup' && <BillingWorkgroups org={org} billing={billing} />}
      {by === 'person' && billing.people !== null && (
        <BillingPeople org={org} rows={billing.people} total={billing.totals.people} />
      )}
    </Card>
  );
}

interface PriceLine {
  readonly id: string;
  readonly item: string;
  readonly price: string;
}

/** One table of the card of the prices: `head` names its items; its heads order the rows only when it is `whole`. */
function PriceTable(props: {
  readonly head: string;
  readonly lines: readonly PriceLine[];
  readonly whole: boolean;
  readonly testId: string;
}) {
  const { t, locale } = useI18n();
  const { head, lines, whole } = props;
  const columns = useMemo<Column<PriceLine>[]>(
    () => [
      {
        id: 'item',
        header: head,
        kind: 'title',
        sortable: true,
        cell: (row) => row.item,
        sortValue: (row) => row.item,
      },
      { id: 'price', header: t('billing.prices.price'), kind: 'num', cell: (row) => row.price },
    ],
    [t, head],
  );
  const sorted = useTableSort(columns, lines, { locale });
  return (
    <ResponsiveTable
      label={head}
      columns={columns}
      rows={sorted.rows}
      getKey={(row) => row.id}
      limit={OVERVIEW_LIMIT}
      {...(whole && { sort: sorted.sort, onSort: sorted.onSort })}
      rowAttributes={(row) => ({ 'data-price': row.id })}
      testId={props.testId}
    />
  );
}

function Prices(props: { readonly billing: OrgBilling; readonly org: string; readonly version: number }) {
  const { billing, org, version } = props;
  const { t, locale } = useI18n();
  const usd = (value: number) => formatUsd(value * 1_000_000, locale);
  const models: PriceLine[] = billing.tokenPrices.map((price) => ({
    id: `tokens-${price.label}`,
    item: price.label,
    price: t('billing.prices.tokens.price', { input: usd(price.input), output: usd(price.output) }),
  }));
  // at most seven: the package, the Mac and the five sizes of an older price list
  const computers: PriceLine[] = [
    ...(billing.packageUsdPerHour === null
      ? []
      : [
          {
            id: 'package',
            item: t('billing.prices.package.item'),
            price: t('billing.prices.package.price', { amount: usd(billing.packageUsdPerHour) }),
          },
        ]),
    ...(billing.macUsdPerHour === null
      ? []
      : [
          {
            id: 'mac',
            item: t('billing.prices.mac.item'),
            price:
              billing.macPackages === null
                ? t('billing.prices.hour.price', { amount: usd(billing.macUsdPerHour) })
                : t('billing.prices.mac.packages.price', {
                    amount: usd(billing.macUsdPerHour),
                    packages: billing.macPackages,
                  }),
          },
        ]),
    ...billing.hourly.map((price) => ({
      id: `hour-${price.size}`,
      item: t('billing.prices.hour.item', { size: price.size }),
      price: t('billing.prices.hour.price', { amount: usd(price.usd) }),
    })),
  ];
  return (
    <Card
      title={t('billing.prices')}
      // the version of the price list in words behind the card's (i): a calm card shows no sentence under its title,
      // and its count slot holds the number of rows only
      info={
        <Info topic={t('billing.prices')} testId="billing.prices.info">
          {t('billing.prices.version', { version })}
        </Info>
      }
      testId="billing.prices"
    >
      {models.length > 0 && (
        <PriceTable
          head={t('billing.usage.tokens')}
          lines={models}
          whole={isWhole(billing.totals.token_prices)}
          testId="billing.prices.models"
        />
      )}
      {models.length > 0 && <ShowAll org={org} list="prices" total={billing.totals.token_prices} />}
      {computers.length > 0 && (
        <PriceTable head={t('billing.usage.runtime')} lines={computers} whole testId="billing.prices.computers" />
      )}
    </Card>
  );
}

function Credits({ billing, org }: { readonly billing: OrgBilling; readonly org: string }) {
  const { t, locale } = useI18n();
  // one clock for every row's relative time (`TimeLabel`, the exact time on hover and on request)
  const now = useNow(false);
  const when = useCallback(
    (time: string) => <TimeLabel at={parseTime(time)} now={now} testId="billing.credits.when" />,
    [now],
  );
  const columns = useMemo<Column<CreditEntry>[]>(
    () => [
      {
        id: 'kind',
        header: t('billing.credits.entry'),
        kind: 'title',
        sortable: true,
        cell: (row) => t(`billing.credit.kind.${row.kind}`),
        sortValue: (row) => t(`billing.credit.kind.${row.kind}`),
      },
      {
        id: 'reason',
        header: t('billing.credits.reason'),
        kind: 'extra',
        cell: (row) => row.reason ?? '',
      },
      {
        id: 'when',
        header: t('billing.credits.when'),
        kind: 'time',
        sortable: true,
        cell: (row) => when(row.at),
        sortValue: (row) => row.at,
      },
      {
        id: 'amount',
        header: t('billing.credits.amount'),
        kind: 'num',
        sortable: true,
        cell: (row) => formatUsd(row.amountMicroUsd, locale),
        sortValue: (row) => row.amountMicroUsd,
      },
      {
        id: 'balance',
        header: t('billing.credits.balance'),
        kind: 'extra',
        sortable: true,
        cell: (row) => formatUsd(row.balanceMicroUsd, locale),
        sortValue: (row) => row.balanceMicroUsd,
      },
    ],
    [t, locale, when],
  );
  const sorted = useTableSort(columns, billing.credits, { locale });
  return (
    // no number beside the card's title: the hub sends the newest credits only (rule E-58)
    <Card title={t('billing.credits')} testId="billing.history">
      {billing.credits.length === 0 ? (
        <p className={PAD} data-testid="billing.credits.empty">
          {t('billing.credits.empty')}
        </p>
      ) : (
        <ResponsiveTable
          label={t('billing.credits')}
          columns={columns}
          rows={sorted.rows}
          getKey={(row) => `${row.at}-${row.kind}-${row.balanceMicroUsd}`}
          limit={OVERVIEW_LIMIT}
          {...(isWhole(billing.totals.credits) && { sort: sorted.sort, onSort: sorted.onSort })}
          testId="billing.credits"
        />
      )}
      {billing.credits.length > 0 && <ShowAll org={org} list="credits" total={billing.totals.credits} />}
    </Card>
  );
}

/** The card "This month" the page opens with (the prototype's billing): the credit left and the way the account is paid
 *  (account credit that DFX adds, no payment in the interface), the used-up credit as a ring with its words, an inactive
 *  billing. "Spent so far" of the prototype is no figure of the hub: the client sums nothing (E-58). */
function Summary({ billing }: { readonly billing: OrgBilling }) {
  const { t, locale } = useI18n();
  return (
    <Card title={t('billing.month')} testId="billing.month">
      <div className="flex min-w-0 flex-col gap-4 px-4 pb-4">
        <Overview
          figures={[
            {
              id: 'balance',
              label: t('billing.balance'),
              value: (
                <span data-testid="billing.balance" data-exhausted={billing.exhausted ? 'yes' : 'no'}>
                  {formatUsd(billing.balanceMicroUsd, locale)}
                </span>
              ),
              ...(billing.exhausted && { tone: 'bad' as const }),
            },
            {
              id: 'payment',
              label: t('billing.payment'),
              value: t('billing.payment.value'),
              hint: t('billing.no-topup'),
            },
          ]}
          inline
          testId="billing.summary"
        />
        {billing.exhausted && (
          <div className="flex min-w-0 flex-col gap-2" role="alert" data-testid="billing.exhausted">
            <StateLabel label={t('billing.exhausted.header')} tone="bad" testId="billing.exhausted.state" />
            <p className="text-sm text-gray-700">{t('billing.exhausted')}</p>
          </div>
        )}
        {!billing.active && (
          <p className="text-sm text-gray-700" data-testid="billing.inactive">
            {t('billing.inactive')}
          </p>
        )}
      </div>
    </Card>
  );
}

function BillingMarket({ prices, inForce, total }: MarketPrices) {
  const { t, locale } = useI18n();
  const now = useNow(false);
  const named = useMarketName(inForce);
  const columns = useMemo<Column<MarketPrice>[]>(
    () => [
      {
        id: 'resource',
        header: t('billing.market.resource'),
        kind: 'title',
        sortable: true,
        cell: (price) => (
          <span data-in-force={inForce[price.resource] === price.priceId ? 'yes' : 'no'}>{named(price)}</span>
        ),
        sortValue: named,
      },
      {
        id: 'price',
        header: t('billing.market.price'),
        kind: 'num',
        sortable: true,
        cell: (price) => <MarketAmount price={price} />,
        sortValue: (price) => Number(price.priceUsd),
      },
      {
        id: 'source',
        header: t('billing.market.source.title'),
        kind: 'extra',
        cell: (price) => <MarketSource price={price} />,
      },
      {
        id: 'from',
        header: t('billing.market.from'),
        kind: 'time',
        sortable: true,
        cell: (price) => <TimeLabel at={parseTime(price.validFrom)} now={now} testId="billing.market.from" />,
        sortValue: (price) => price.validFrom,
      },
    ],
    [t, inForce, named, now],
  );
  const sorted = useTableSort(columns, prices, { locale });
  return (
    <ResponsiveTable
      label={t('billing.market.title')}
      columns={columns}
      rows={sorted.rows}
      getKey={(price) => String(price.priceId)}
      limit={OVERVIEW_LIMIT}
      {...(isWhole(total) && { sort: sorted.sort, onSort: sorted.onSort })}
      rowAttributes={(price) => ({ 'data-price': String(price.priceId) })}
      testId="billing.market.prices"
    />
  );
}

/**
 * The market prices of the USD equivalent (ADR-477 section 7), each with its source, for an admin of the organization:
 * the hub answers `not_found` to anyone else, and then nothing is shown. Read again with the section's "Reload" and its
 * re-reads (`round`); a failed re-read shows the failure, never the list of an earlier read.
 */
function MarketPriceList({ org, round }: { readonly org: string; readonly round: number }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const [read, setRead] = useState<{
    readonly org: string;
    readonly value: MarketPrices | null;
    readonly error: string | null;
  } | null>(null);
  useEffect(() => {
    let live = true;
    loadMarketPrices(app.tasks, org, null, OVERVIEW_LIMIT).then(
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
      <p role="alert" className="text-sm text-red-800" data-testid="billing.market.load-failed" data-code={read.error}>
        {t('billing.market.load-failed', { reason: reason(read.error!) })}
      </p>
    );
  const { prices, inForce, total } = read.value;
  const missing = Object.entries(inForce)
    .filter(([, id]) => id === null)
    .map(([resource]) => t(`billing.market.missing.${resource}`));
  return (
    // the anchor the info sheets of the cost monitoring link to: the one place of the market price list
    <div id={MARKET_ANCHOR} className="min-w-0" data-testid="billing.market">
      <Card
        title={t('billing.market.title')}
        info={
          <Info topic={t('billing.market.title')} testId="billing.market.info">
            {t('billing.market.about')}
          </Info>
        }
        // the hub's number of the whole list
        // past the bound of the hub's count it is no number of the list: the link below says "more than"
        count={total !== undefined && total <= COUNTED_MAX ? total : null}
        testId="billing.market.card"
      >
        <p className={PAD}>{t('billing.market.intro')}</p>
        {prices.length === 0 ? (
          <p className={PAD} data-testid="billing.market.empty">
            {t('billing.market.empty')}
          </p>
        ) : (
          <BillingMarket {...read.value} />
        )}
        {prices.length > 0 && <ShowAll org={org} list="market-prices" total={total} />}
        {missing.length > 0 && (
          <p className={`${PAD} pt-4`} data-testid="billing.market.missing">
            {t('billing.market.missing', { resources: missing.join(', ') })}
          </p>
        )}
      </Card>
    </div>
  );
}

function Details({ billing, org }: { readonly billing: OrgBilling; readonly org: string }) {
  return (
    <>
      <Summary billing={billing} />
      <Usage billing={billing} org={org} />
      <Credits billing={billing} org={org} />
      {billing.version !== null && <Prices billing={billing} org={org} version={billing.version} />}
    </>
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
    loadOrgBilling(app.tasks, org, OVERVIEW_LIMIT).then(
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
  // the balance changes with every booking (`billing.settle`): read again while the page is open, as often as the
  // credit badge reads it (owner rule 2026-12-10, `useFreshReload`), when the page is visible again and after a
  // reconnect - the prototype's page has no "Reload" of its own
  useFreshReload(app.store, refresh, CREDIT_REFRESH_MS);
  return (
    <div className="flex min-w-0 flex-col gap-4 md:gap-6" data-testid="billing.section">
      {/* the organization is the header's switch (the prototype's page names none); only without an active one is it
          chosen in place, which the header cannot do */}
      {org === null && <ActiveOrg testId="billing.org" />}
      {loadError !== null && (
        <p role="alert" className="text-sm text-red-800" data-testid="billing.load-failed" data-code={loadError}>
          {t('billing.load-failed', { reason: reason(loadError) })}
        </p>
      )}
      {org !== null && loadError === null && billing === null && (
        <p className="text-sm text-gray-600" data-testid="billing.loading">
          {t('billing.loading')}
        </p>
      )}
      {billing !== null && <Details billing={billing} org={org!} />}
      {org !== null && <MarketPriceList org={org} round={round} />}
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
