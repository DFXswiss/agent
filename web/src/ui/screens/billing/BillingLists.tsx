// The list pages of the billing of an organization (12-billing.md section 9), below its page "Billing": every credit
// entry, day with usage, workgroup, person, model price and market price, each in the order of the hub and read page by
// page as the list is scrolled (`GET /v1/orgs/{org}/billing?part=…`, `GET /v1/orgs/{org}/market-prices`). The figures
// are the hub's; the pages sum nothing. Each has a search, the hub's order first and beside it that order
// the other way round where it is one of time, and the order by name (`useListSorts`: over the whole list, whose further
// pages are read for it). No page orders by another sum: the hub stores none in that order (KONZEPT E-101).
import { type ReactNode, useCallback, useMemo, useState } from 'react';
import { useParams } from 'react-router-dom';
import {
  type BillingPart,
  type BillingParts,
  type Consumption,
  type CreditEntry,
  formatRuntime,
  formatUsd,
  loadBillingPage,
  type PersonConsumption,
  type PriceRow,
} from '../../../core/billing/billing';
import { loadMarketPrices, type MarketPrice, type MarketPrices } from '../../../core/consumption/prices';
import { parseTime } from '../../../core/encoding/time';
import type { ListId } from '../../../core/lists/ids';
import { LIMIT, type ListPage } from '../../../core/org/pages';
import { selectDirectory } from '../../../core/tasks/directory';
import { FullListPage } from '../../calm/FullListPage';
import { ReadState, StaleFailure } from '../../calm/ReadState';
import { ShortId } from '../../calm/ShortId';
import { TimeLabel } from '../../calm/TimeLabel';
import { useNow } from '../../countdown/useNow';
import { useFreshReload } from '../../hooks/useFreshReload';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import type { RowAttributes, RowProps } from '../../lists/WindowedList';
import { MarketAmount, MarketSource, useMarketName } from '../../settings/sections/billing/market';
import { type BillingList, billingPath } from '../../settings/sections/billing/paths';
import { useAppEnv } from '../../shell/context';
import { REFRESH_MS } from '../../shell/header/billing';
import { usePeople } from '../../task-tabs/people';
import { sameValue } from '../members/lists';
import { type PagedList, usePagedList } from '../members/usePagedList';
import { type ListOrders, useListSorts } from '../task/work/sorts';

const useOrg = (): string => (useParams() as { readonly org: string }).org;

type Pages<T, M = unknown> = PagedList<T, M> & { readonly reload: () => void };

/** The list `read` reads page by page, read again as often as the page "Billing" reads its figures. */
function useFreshPages<T, M = unknown>(
  read: (before: string | null) => Promise<ListPage<T, M>>,
  keyOf: (row: T) => string,
): Pages<T, M> {
  const { app } = useAppEnv();
  const [turn, setTurn] = useState(0);
  const reload = useCallback(() => setTurn((value) => value + 1), []);
  useFreshReload(app.store, reload, REFRESH_MS);
  return { ...usePagedList(read, keyOf, turn), reload };
}

function useBillingPart<P extends BillingPart>(org: string, part: P, keyOf: (row: BillingParts[P]) => string) {
  const { app } = useAppEnv();
  const read = useCallback(
    (before: string | null) => loadBillingPage(app.tasks, org, part, before, LIMIT),
    [app, org, part],
  );
  return useFreshPages(read, keyOf);
}

const READ = { failed: 'billing.load-failed', loading: 'billing.loading', testId: 'billing.list' } as const;

interface PageProps<T> {
  readonly org: string;
  readonly list: BillingList;
  readonly listId: ListId;
  readonly title: string;
  /** The one sentence of an empty list. */
  readonly empty: string;
  readonly pages: Pages<unknown>;
  readonly items: readonly T[];
  readonly getKey: (item: T) => string;
  readonly Row: (props: RowProps<T>) => ReactNode;
  readonly rowAttributes?: (item: T) => RowAttributes;
  /** What the search looks through (stable while the texts are the same). */
  readonly text: (item: T) => string;
  /** The orders of the list, the hub's first. */
  readonly orders: ListOrders<T>;
}

function BillingListPage<T>(props: PageProps<T>) {
  const { org, list, pages } = props;
  const { t } = useI18n();
  const read = { answer: pages.rows, error: pages.code, reload: pages.reload };
  const testId = `billing.list.${list}`;
  const sorts = useListSorts(props.items, props.getKey, props.orders, pages.paging);
  return (
    <FullListPage<T>
      listId={props.listId}
      title={props.title}
      back={{ to: billingPath(org), label: t('billing.title') }}
      intro={<StaleFailure read={read} {...READ} />}
      items={props.items}
      getKey={props.getKey}
      Row={props.Row}
      same={sameValue}
      {...(props.rowAttributes !== undefined && { rowAttributes: props.rowAttributes })}
      text={props.text}
      sorts={sorts}
      ready={pages.rows !== null}
      empty={
        pages.rows === null ? (
          <ReadState read={read} {...READ} />
        ) : (
          <p className="text-sm text-gray-600" data-testid={`${testId}.empty`}>
            {props.empty}
          </p>
        )
      }
      hasMore={pages.paging.hasMore}
      loading={pages.paging.loading}
      failed={pages.paging.failed}
      onLoadMore={pages.paging.loadMore}
      testId={testId}
    />
  );
}

const NAME = 'mr-auto min-w-0 font-semibold [overflow-wrap:anywhere]';
const LINE = 'flex min-w-0 flex-wrap items-baseline gap-x-4 gap-y-1 text-sm';

/** A figure of a row with its name. */
function Amount({ label, value }: { readonly label: string; readonly value: string }) {
  return (
    <span className="text-xs text-gray-600">
      {label}: <span className="font-mono text-gray-900">{value}</span>
    </span>
  );
}

interface UsageItem {
  readonly id: string;
  /** The name of the row; null for a workgroup the client knows by its ID alone. */
  readonly name: string | null;
  readonly usage: Consumption;
}

const usageKey = (item: UsageItem): string => item.id;
/** The name, or the ID the row shows the start of. */
const usageText = (item: UsageItem): string => item.name ?? item.id;

function UsageRow({ item }: RowProps<UsageItem>) {
  const { t, locale } = useI18n();
  const { id, name, usage } = item;
  return (
    <div className={LINE}>
      <span className={NAME}>{name ?? <ShortId id={id} testId="billing.workgroups.id" />}</span>
      <Amount label={t('billing.usage.tokens')} value={formatUsd(usage.tokensMicroUsd, locale)} />
      <Amount label={t('billing.usage.runtime')} value={formatUsd(usage.runtimeMicroUsd, locale)} />
      <Amount label={t('billing.usage.time')} value={formatRuntime(usage.runtimeMs)} />
      <Amount label={t('billing.usage.total')} value={formatUsd(usage.totalMicroUsd, locale)} />
    </div>
  );
}

/** The order of a list of days or bookings: the hub's, the newest first, and the oldest first. */
const BY_TIME = { given: 'newest', back: true } as const;

const dayKey = (row: BillingParts['days']): string => row.day;

export function BillingDaysScreen() {
  const org = useOrg();
  const { t } = useI18n();
  const pages = useBillingPart(org, 'days', dayKey);
  const items = useMemo(
    () => (pages.rows ?? []).map((row): UsageItem => ({ id: row.day, name: row.day, usage: row })),
    [pages.rows],
  );
  return (
    <BillingListPage<UsageItem>
      org={org}
      list="days"
      listId="billing.days"
      title={t('billing.days')}
      empty={t('billing.usage.empty')}
      pages={pages}
      items={items}
      getKey={usageKey}
      Row={UsageRow}
      text={usageText}
      orders={BY_TIME}
    />
  );
}

const groupKey = (row: BillingParts['workgroups']): string => row.wgId;

export function BillingWorkgroupsScreen() {
  const org = useOrg();
  const { app } = useAppEnv();
  const { t } = useI18n();
  const pages = useBillingPart(org, 'workgroups', groupKey);
  const names = useStore(selectDirectory(org), app.store).workgroups;
  const items = useMemo(
    () => (pages.rows ?? []).map((row): UsageItem => ({ id: row.wgId, name: names.get(row.wgId) ?? null, usage: row })),
    [pages.rows, names],
  );
  return (
    <BillingListPage<UsageItem>
      org={org}
      list="workgroups"
      listId="billing.workgroups"
      title={t('billing.workgroups')}
      empty={t('billing.usage.empty')}
      pages={pages}
      items={items}
      getKey={usageKey}
      Row={UsageRow}
      text={usageText}
      orders={{ given: { label: t('billing.task.people.sort.amount') }, name: usageText }}
    />
  );
}

/** The consumption nobody is named for has no user ID. */
const personKey = (row: PersonConsumption): string => row.userId ?? '';
const personAttributes = (item: UsageItem): RowAttributes => ({ 'data-user': item.id });

export function BillingPeopleScreen() {
  const org = useOrg();
  const { t } = useI18n();
  const pages = useBillingPart(org, 'people', personKey);
  const { me, name } = usePeople(org);
  const items = useMemo(() => {
    const named = (user: string | null): string => {
      if (user === null) return t('billing.people.none');
      return user === me ? t('task.chat.author.you') : name(user);
    };
    return (pages.rows ?? []).map((row): UsageItem => ({ id: personKey(row), name: named(row.userId), usage: row }));
  }, [pages.rows, t, me, name]);
  return (
    <BillingListPage<UsageItem>
      org={org}
      list="people"
      listId="billing.people"
      title={t('billing.people')}
      empty={t('billing.usage.empty')}
      pages={pages}
      items={items}
      getKey={usageKey}
      Row={UsageRow}
      text={usageText}
      orders={{ given: { label: t('billing.task.people.sort.amount') }, name: usageText }}
      rowAttributes={personAttributes}
    />
  );
}

const creditKey = (row: CreditEntry): string => `${row.at}-${row.kind}-${row.balanceMicroUsd}`;

function CreditRow({ item }: RowProps<CreditEntry>) {
  const { t, locale } = useI18n();
  const now = useNow(false);
  return (
    <div className="flex min-w-0 flex-col gap-1">
      <div className={LINE}>
        <span className={NAME}>{t(`billing.credit.kind.${item.kind}`)}</span>
        <TimeLabel at={parseTime(item.at)} now={now} testId="billing.credits.when" />
        <Amount label={t('billing.credits.amount')} value={formatUsd(item.amountMicroUsd, locale)} />
        <Amount label={t('billing.credits.balance')} value={formatUsd(item.balanceMicroUsd, locale)} />
      </div>
      {item.reason !== null && <span className="text-sm text-gray-600 [overflow-wrap:anywhere]">{item.reason}</span>}
    </div>
  );
}

const NO_CREDITS: readonly CreditEntry[] = [];

export function BillingCreditsScreen() {
  const org = useOrg();
  const { t } = useI18n();
  const pages = useBillingPart(org, 'credits', creditKey);
  const text = useCallback((row: CreditEntry) => `${t(`billing.credit.kind.${row.kind}`)} ${row.reason ?? ''}`, [t]);
  return (
    <BillingListPage<CreditEntry>
      org={org}
      list="credits"
      listId="billing.credits"
      title={t('billing.credits')}
      empty={t('billing.credits.empty')}
      pages={pages}
      items={pages.rows ?? NO_CREDITS}
      getKey={creditKey}
      Row={CreditRow}
      text={text}
      orders={BY_TIME}
    />
  );
}

const priceKey = (row: PriceRow): string => row.label;
const NO_PRICES: readonly PriceRow[] = [];

function ModelPriceRow({ item }: RowProps<PriceRow>) {
  const { t, locale } = useI18n();
  const usd = (value: number) => formatUsd(value * 1_000_000, locale);
  return (
    <div className={LINE}>
      <span className={NAME}>{item.label}</span>
      <span className="text-gray-700">
        {t('billing.prices.tokens.price', { input: usd(item.input), output: usd(item.output) })}
      </span>
    </div>
  );
}

export function BillingPricesScreen() {
  const org = useOrg();
  const { t } = useI18n();
  const pages = useBillingPart(org, 'token_prices', priceKey);
  return (
    <BillingListPage<PriceRow>
      org={org}
      list="prices"
      listId="billing.prices"
      title={t('billing.prices')}
      empty={t('billing.prices.empty')}
      pages={pages}
      items={pages.rows ?? NO_PRICES}
      getKey={priceKey}
      Row={ModelPriceRow}
      text={priceKey}
      orders={{ given: { label: t('calm.list.sort.given') }, name: priceKey }}
    />
  );
}

interface MarketItem {
  readonly price: MarketPrice;
  readonly name: string;
}

const marketKey = (price: MarketPrice): string => String(price.priceId);
const marketItemKey = (item: MarketItem): string => marketKey(item.price);
const marketName = (item: MarketItem): string => item.name;
const marketText = ({ price, name }: MarketItem): string =>
  `${name} ${price.provider} ${price.product} ${price.region} ${price.readOn}`;
const marketAttributes = (item: MarketItem): RowAttributes => ({ 'data-price': marketKey(item.price) });

function MarketRow({ item }: RowProps<MarketItem>) {
  const { t } = useI18n();
  const now = useNow(false);
  const { price, name } = item;
  return (
    <div className="flex min-w-0 flex-col gap-1">
      <div className={LINE}>
        <span className={NAME}>{name}</span>
        <span className="font-mono text-xs text-gray-900">
          <MarketAmount price={price} />
        </span>
        <span className="text-xs text-gray-600">
          {t('billing.market.from')}:{' '}
          <TimeLabel at={parseTime(price.validFrom)} now={now} testId="billing.market.from" />
        </span>
      </div>
      <MarketSource price={price} />
    </div>
  );
}

const NONE_IN_FORCE: MarketPrices['inForce'] = {};

export function MarketPricesScreen() {
  const org = useOrg();
  const { app } = useAppEnv();
  const { t } = useI18n();
  const read = useCallback(
    async (before: string | null): Promise<ListPage<MarketPrice, MarketPrices['inForce']>> => {
      const page = await loadMarketPrices(app.tasks, org, before, LIMIT);
      return {
        rows: [...page.prices],
        nextBefore: page.nextBefore,
        truncated: false,
        ...(page.total !== undefined && { total: page.total }),
        // every page names the prices in force of the whole list
        meta: page.inForce,
      };
    },
    [app, org],
  );
  const found = useFreshPages(read, marketKey);
  // a failed read is an alert, never the list of an earlier read (12-billing.md section 9)
  const gone = found.code !== null && !found.paging.failed;
  const pages = gone ? { ...found, rows: null, paging: { ...found.paging, hasMore: false } } : found;
  const named = useMarketName(pages.meta ?? NONE_IN_FORCE);
  const items = useMemo(
    () => (pages.rows ?? []).map((price): MarketItem => ({ price, name: named(price) })),
    [pages.rows, named],
  );
  return (
    <BillingListPage<MarketItem>
      org={org}
      list="market-prices"
      listId="billing.market"
      title={t('billing.market.title')}
      empty={t('billing.market.empty')}
      pages={pages}
      items={items}
      getKey={marketItemKey}
      Row={MarketRow}
      text={marketText}
      orders={{ given: 'newest', back: true, name: marketName }}
      rowAttributes={marketAttributes}
    />
  );
}
