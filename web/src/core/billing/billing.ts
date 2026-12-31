// Credit and usage charges (12-billing.md sections 6 and 9, ADR-062): the organization's balance and history
// (`GET /v1/orgs/{org}/billing`) and the charges of a task (`GET /v1/tasks/{task}/charges`). Amounts arrive in
// micro-USD. There is no payment method and no top-up: the operator adds credit, the web only shows it. A malformed
// answer is `unavailable` (the hub of an older release has no billing routes and answers `not_found`). The hub computes
// every figure shown here: the total of each consumption row (`total_micro_usd`) and the customer prices of the price
// list in force (`price_list.customer`); the web computes none of them.
//
// Both answers may carry `people` (ADR-083 section 2): the consumption per person who triggered it, `user_id` null for
// unattributed consumption. The charges stay booked to the organization; an older hub sends no `people` (null here,
// nothing shown). The people of a task come with its newest page.
//
// The page "Billing" asks for the figures with the first rows of every list (`limit`); the hub then names the rows of
// each whole list (`totals`) and the amounts of every day of the last 30 (`series`), the course of the chart. A list
// page reads one list alone, page by page (`part`, `loadBillingPage`).
//
// The charges of a task are read page by page (ADR-086 section 2, `core/org/pages.ts`): newest session first, the
// next page as the reader reaches the end; a hub without paging answers the whole list (cut at its cap with
// `truncated`).
import { type HubView, readViewed } from '../lists/view';
import { HubError } from '../net/signedFetch';
import { countedTotal, LIMIT, type ListPage, pageTotal, readHubPage } from '../org/pages';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';

export interface Consumption {
  readonly tokensMicroUsd: number;
  readonly runtimeMicroUsd: number;
  /** The hub's total of the row (tokens plus runtime). */
  readonly totalMicroUsd: number;
  readonly tokens: number;
  readonly runtimeMs: number;
}

export interface CreditEntry {
  readonly at: string;
  readonly kind: string;
  readonly amountMicroUsd: number;
  readonly balanceMicroUsd: number;
  readonly reason: string | null;
}

export interface PriceRow {
  readonly label: string;
  readonly input: number;
  readonly output: number;
}

/** The consumption of one person (`user_id` null: not attributed). */
export interface PersonConsumption extends Consumption {
  readonly userId: string | null;
}

/** The consumption of one day (UTC, YYYY-MM-DD). */
export interface DayConsumption extends Consumption {
  readonly day: string;
}

export interface GroupConsumption extends Consumption {
  readonly wgId: string;
}

/** The lists of an organization's billing the hub pages, by their name in the request (`part`), with their rows. */
export interface BillingParts {
  readonly credits: CreditEntry;
  readonly days: DayConsumption;
  readonly workgroups: GroupConsumption;
  readonly people: PersonConsumption;
  readonly token_prices: PriceRow;
}
export type BillingPart = keyof BillingParts;
const PARTS: readonly BillingPart[] = ['credits', 'days', 'workgroups', 'people', 'token_prices'];

/** The two costs of one day of the chart. */
export interface DayCosts {
  readonly day: string;
  readonly tokensMicroUsd: number;
  readonly runtimeMicroUsd: number;
}

export interface OrgBilling {
  readonly balanceMicroUsd: number;
  readonly exhausted: boolean;
  readonly active: boolean;
  readonly version: number | null;
  readonly tokenPrices: readonly PriceRow[];
  /** USD per package of 1 CPU core, 2 GiB RAM and 15 GiB disk and hour, RAM and disk included (price list key
   *  `runtime.per_package_hour`, owner rule of 2026-12-14); null for a price list without it. */
  readonly packageUsdPerHour: number | null;
  /** USD per hour of a dedicated Mac, the price of `macPackages` packages: both derived by the hub (rule E-58), null
   *  when it names none. */
  readonly macUsdPerHour: number | null;
  readonly macPackages: number | null;
  /** The other hourly prices the hub names: an older list's per-size prices (history). */
  readonly hourly: readonly { readonly size: string; readonly usd: number }[];
  readonly credits: readonly CreditEntry[];
  readonly days: readonly DayConsumption[];
  readonly workgroups: readonly GroupConsumption[];
  /** Absent from an older hub. */
  readonly people: readonly PersonConsumption[] | null;
  /** The rows of each whole list as the hub counted them, as `pageTotal` reads each. */
  readonly totals: Readonly<Partial<Record<BillingPart, number>>>;
  /** Every day of the last 30 with consumption, oldest first. */
  readonly series: readonly DayCosts[];
}

export interface SessionCharges extends Consumption {
  readonly sessionId: string;
}

/** One page of the charges of a task; the newest page carries the total of the whole task. */
export interface TaskChargesPage extends ListPage<SessionCharges> {
  /** The total of the whole task (null on an older page that does not say it). */
  readonly totalMicroUsd: number | null;
  /** The number of sessions with charges (null when the hub names none). */
  readonly sessionsTotal: number | null;
  /** The first people of the consumption per person of the whole task (null from an older hub and on an older page). */
  readonly people: readonly PersonConsumption[] | null;
  /** The number of all rows of the consumption per person (null when the hub names none). */
  readonly peopleTotal: number | null;
}

const num = (value: unknown): number => (typeof value === 'number' && Number.isFinite(value) ? value : NaN);

function consumption(value: Record<string, unknown>): Consumption | null {
  const found = {
    tokensMicroUsd: num(value.tokens_micro_usd),
    runtimeMicroUsd: num(value.runtime_micro_usd),
    totalMicroUsd: num(value.total_micro_usd),
    tokens: num(value.tokens),
    runtimeMs: num(value.runtime_ms),
  };
  return Object.values(found).every(Number.isFinite) ? found : null;
}

function rows<T>(value: unknown, make: (row: Record<string, unknown>) => T | null): T[] {
  if (!Array.isArray(value)) return [];
  return value.flatMap((row) => {
    const made = isRecord(row) ? make(row) : null;
    return made === null ? [] : [made];
  });
}

/** One row of each list, or null when it is malformed. */
const ROW: { readonly [P in BillingPart]: (row: Record<string, unknown>) => BillingParts[P] | null } = {
  credits: (row) =>
    typeof row.at === 'string' && typeof row.kind === 'string'
      ? {
          at: row.at,
          kind: row.kind,
          amountMicroUsd: num(row.amount_micro_usd),
          balanceMicroUsd: num(row.balance_micro_usd),
          reason: typeof row.reason === 'string' ? row.reason : null,
        }
      : null,
  days: (row) => {
    const found = consumption(row);
    return found !== null && typeof row.day === 'string' ? { ...found, day: row.day } : null;
  },
  workgroups: (row) => {
    const found = consumption(row);
    return found !== null && typeof row.wg_id === 'string' ? { ...found, wgId: row.wg_id } : null;
  },
  people: (row) => {
    const found = consumption(row);
    const user = row.user_id;
    return found !== null && (user === null || typeof user === 'string') ? { ...found, userId: user } : null;
  },
  token_prices: (row) => {
    const input = num(row.input_usd_per_million);
    const output = num(row.output_usd_per_million);
    return typeof row.model === 'string' && Number.isFinite(input) && Number.isFinite(output)
      ? { label: row.model, input, output }
      : null;
  },
};

/** The `people` list of an answer (rows with a malformed person or amount are left out), null when absent. */
export function people(value: unknown): PersonConsumption[] | null {
  return Array.isArray(value) ? rows(value, ROW.people) : null;
}

/** The customer prices the hub computed for the price list in force (`price_list.customer`): per million tokens, per
 * package (1 CPU core, 2 GiB RAM, 15 GiB disk) and hour (`per_package_hour`), per hour of a dedicated Mac with the
 * packages it costs (`mac_usd_per_hour`, `mac_packages`) and the other hourly rows (an older list's per-size prices,
 * history); malformed values are left out. The web computes none of them (rule E-58). */
export function customerPrices(
  customer: unknown,
): Pick<OrgBilling, 'tokenPrices' | 'packageUsdPerHour' | 'macUsdPerHour' | 'macPackages' | 'hourly'> {
  const found = isRecord(customer) ? customer : {};
  const tokenPrices = rows(found.tokens, ROW.token_prices);
  const hourly = rows(found.hourly, (row) =>
    typeof row.size === 'string' && Number.isFinite(num(row.usd_per_hour))
      ? { size: row.size, usd: num(row.usd_per_hour) }
      : null,
  );
  const given = (value: unknown): number | null => (Number.isFinite(num(value)) ? num(value) : null);
  const packages = found.mac_packages;
  return {
    tokenPrices,
    packageUsdPerHour: given(found.per_package_hour),
    macUsdPerHour: given(found.mac_usd_per_hour),
    macPackages: Number.isSafeInteger(packages) && (packages as number) > 0 ? (packages as number) : null,
    hourly,
  };
}

/** The rows of each whole list the hub names (`totals`). */
function totalsOf(value: unknown): OrgBilling['totals'] {
  if (!isRecord(value)) return {};
  return Object.fromEntries(
    PARTS.flatMap((part) => {
      const { total } = pageTotal({ total: value[part] });
      return total === undefined ? [] : [[part, total] as const];
    }),
  );
}

/** The course of the days (`series`): three arrays of one length; none when they do not fit. */
function seriesOf(value: unknown): readonly DayCosts[] {
  if (!isRecord(value)) return [];
  const { days, tokens_micro_usd: tokens, runtime_micro_usd: runtime } = value;
  if (!Array.isArray(days) || !Array.isArray(tokens) || !Array.isArray(runtime)) return [];
  const course = days.map((day, at) => ({
    day: day as string,
    tokensMicroUsd: num(tokens[at]),
    runtimeMicroUsd: num(runtime[at]),
  }));
  const fits = course.every(
    (row) => typeof row.day === 'string' && Number.isFinite(row.tokensMicroUsd) && Number.isFinite(row.runtimeMicroUsd),
  );
  return fits ? course : [];
}

/** The answer of `GET /v1/orgs/{org}/billing`, or null when it is malformed. */
export function orgBilling(body: unknown): OrgBilling | null {
  if (!isRecord(body) || !Number.isFinite(num(body.balance_micro_usd))) return null;
  if (typeof body.exhausted !== 'boolean' || typeof body.billing_active !== 'boolean') return null;
  const list = isRecord(body.price_list) ? body.price_list : null;
  return {
    balanceMicroUsd: num(body.balance_micro_usd),
    exhausted: body.exhausted,
    active: body.billing_active,
    version: list === null ? null : num(list.version),
    ...customerPrices(list === null ? null : list.customer),
    credits: rows(body.credits, ROW.credits),
    days: rows(body.days, ROW.days),
    workgroups: rows(body.workgroups, ROW.workgroups),
    people: people(body.people),
    totals: totalsOf(body.totals),
    series: seriesOf(body.series),
  };
}

/** A session row of `GET /v1/tasks/{task}/charges`, or null when it is malformed. */
export function sessionCharges(row: Record<string, unknown>): SessionCharges | null {
  const found = consumption(row);
  return found !== null && typeof row.session_id === 'string' ? { ...found, sessionId: row.session_id } : null;
}

const billingTarget = (org: string, query: URLSearchParams): string =>
  `/v1/orgs/${encodeURIComponent(org)}/billing?${query.toString()}`;

/** The figures of the organization with at most `limit` rows of every list. */
export async function loadOrgBilling(context: RequestsContext, org: string, limit: number): Promise<OrgBilling> {
  const query = new URLSearchParams({ limit: String(limit) });
  const found = orgBilling(await context.client.request('GET', billingTarget(org, query)));
  if (found === null) throw new HubError('unavailable', 200);
  return found;
}

/** One page of the list `part` below `before` (null: its first page), at most `limit` rows, with the hub's total; with
 *  `view` in its order, where the hub takes one for the part (`core/lists/view.ts`). */
export async function loadBillingPage<P extends BillingPart>(
  context: RequestsContext,
  org: string,
  part: P,
  before: string | null,
  limit: number,
  view?: HubView,
): Promise<ListPage<BillingParts[P]>> {
  const list = billingTarget(org, new URLSearchParams({ part }));
  return readViewed(context.client, list, view, before, (asked) =>
    billingPage(context, org, part, before, limit, asked),
  );
}

async function billingPage<P extends BillingPart>(
  context: RequestsContext,
  org: string,
  part: P,
  before: string | null,
  limit: number,
  view: HubView | null,
): Promise<ListPage<BillingParts[P]>> {
  const query = new URLSearchParams({ part, limit: String(limit) });
  if (view !== null) query.set('sort', view.sort);
  if (before !== null) query.set('before', before);
  const body = await context.client.request('GET', billingTarget(org, query));
  if (!isRecord(body) || !Array.isArray(body[part])) throw new HubError('unavailable', 200);
  return {
    rows: rows(body[part], ROW[part]),
    nextBefore: typeof body.next_before === 'string' ? body.next_before : null,
    truncated: false,
    ...pageTotal(body),
  };
}

/** The sessions and the people the tab "Costs" shows of a task's charges; their list pages have them all. */
export const CHARGES_FIRST = 10;

/** The page of the task's charges below `before` (null: the newest), or the whole list on a hub without paging; its
 *  `people` are at most the first `CHARGES_FIRST`, the others are the pages of `loadTaskChargesPeople`. */
export async function loadTaskChargesPage(
  context: RequestsContext,
  task: string,
  before: string | null,
  limit: number = LIMIT,
): Promise<TaskChargesPage> {
  const page = await readHubPage(
    context.client,
    `/v1/tasks/${encodeURIComponent(task)}/charges`,
    'sessions',
    before,
    limit,
    { people: String(CHARGES_FIRST) },
  );
  const total = num(page.body.total_micro_usd);
  // the newest page must say the total (the older page of a hub without paging is empty and says nothing)
  if (before === null && !Number.isFinite(total)) throw new HubError('unavailable', 200);
  return {
    rows: rows(page.items, sessionCharges),
    nextBefore: page.nextBefore,
    truncated: page.truncated,
    totalMicroUsd: Number.isFinite(total) ? total : null,
    sessionsTotal: countedTotal(page.body.total),
    people: people(page.body.people),
    peopleTotal: countedTotal(page.body.people_total),
  };
}

/** The page of the consumption per person of a task below `before` (null: the first), the highest amount first. */
export async function loadTaskChargesPeople(
  context: RequestsContext,
  task: string,
  before: string | null,
): Promise<ListPage<PersonConsumption>> {
  const path = `/v1/tasks/${encodeURIComponent(task)}/charges/people`;
  const { items, nextBefore, truncated } = await readHubPage(context.client, path, 'people', before, LIMIT);
  return { rows: people(items)!, nextBefore, truncated };
}

/** micro-USD as dollars: two decimals, four below one cent so small charges are not shown as $0.00. */
export function formatUsd(micro: number, locale: string): string {
  const usd = micro / 1_000_000;
  const small = usd !== 0 && Math.abs(usd) < 0.01;
  return new Intl.NumberFormat(locale, {
    style: 'currency',
    currency: 'USD',
    minimumFractionDigits: small ? 4 : 2,
    maximumFractionDigits: small ? 4 : 2,
  }).format(usd);
}

/** A runtime in milliseconds as `1 h 2 min 3 s` (seconds below a minute). */
export function formatRuntime(ms: number): string {
  const total = Math.round(ms / 1000);
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const seconds = total % 60;
  const parts = [hours > 0 ? `${hours} h` : '', minutes > 0 ? `${minutes} min` : '', seconds > 0 ? `${seconds} s` : ''];
  const text = parts.filter((part) => part !== '').join(' ');
  return text === '' ? '0 s' : text;
}
