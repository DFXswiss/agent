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
// The charges of a task are read page by page (ADR-086 section 2, `core/org/pages.ts`): newest session first, the
// next page as the reader reaches the end; a hub without paging answers the whole list (cut at its cap with
// `truncated`).
import { HubError } from '../net/signedFetch';
import { countedTotal, LIMIT, type ListPage, readHubPage } from '../org/pages';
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
  readonly days: readonly (Consumption & { readonly day: string })[];
  readonly workgroups: readonly (Consumption & { readonly wgId: string })[];
  /** Absent from an older hub. */
  readonly people: readonly PersonConsumption[] | null;
  /** Older credit entries exist than the newest ones in `credits`. */
  readonly creditsTruncated: boolean;
}

export interface SessionCharges extends Consumption {
  readonly sessionId: string;
}

/** One page of the charges of a task; the newest page carries the total of the whole task. */
export interface TaskChargesPage extends ListPage<SessionCharges> {
  /** The total of the whole task (null on an older page that does not say it). */
  readonly totalMicroUsd: number | null;
  /** The number of sessions with charges (null when the hub names none). */
  readonly total: number | null;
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

/** The `people` list of an answer (rows with a malformed person or amount are left out), null when absent. */
export function people(value: unknown): PersonConsumption[] | null {
  if (!Array.isArray(value)) return null;
  return rows(value, (row) => {
    const found = consumption(row);
    const user = row.user_id;
    return found !== null && (user === null || typeof user === 'string') ? { ...found, userId: user } : null;
  });
}

/** The customer prices the hub computed for the price list in force (`price_list.customer`): per million tokens, per
 * package (1 CPU core, 2 GiB RAM, 15 GiB disk) and hour (`per_package_hour`), per hour of a dedicated Mac with the
 * packages it costs (`mac_usd_per_hour`, `mac_packages`) and the other hourly rows (an older list's per-size prices,
 * history); malformed values are left out. The web computes none of them (rule E-58). */
export function customerPrices(
  customer: unknown,
): Pick<OrgBilling, 'tokenPrices' | 'packageUsdPerHour' | 'macUsdPerHour' | 'macPackages' | 'hourly'> {
  const found = isRecord(customer) ? customer : {};
  const tokenPrices = rows(found.tokens, (row) => {
    const input = num(row.input_usd_per_million);
    const output = num(row.output_usd_per_million);
    return typeof row.model === 'string' && Number.isFinite(input) && Number.isFinite(output)
      ? { label: row.model, input, output }
      : null;
  });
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
    credits: rows(body.credits, (row) =>
      typeof row.at === 'string' && typeof row.kind === 'string'
        ? {
            at: row.at,
            kind: row.kind,
            amountMicroUsd: num(row.amount_micro_usd),
            balanceMicroUsd: num(row.balance_micro_usd),
            reason: typeof row.reason === 'string' ? row.reason : null,
          }
        : null,
    ),
    days: rows(body.days, (row) => {
      const found = consumption(row);
      return found !== null && typeof row.day === 'string' ? { ...found, day: row.day } : null;
    }),
    workgroups: rows(body.workgroups, (row) => {
      const found = consumption(row);
      return found !== null && typeof row.wg_id === 'string' ? { ...found, wgId: row.wg_id } : null;
    }),
    people: people(body.people),
    creditsTruncated: body.credits_truncated === true,
  };
}

/** A session row of `GET /v1/tasks/{task}/charges`, or null when it is malformed. */
export function sessionCharges(row: Record<string, unknown>): SessionCharges | null {
  const found = consumption(row);
  return found !== null && typeof row.session_id === 'string' ? { ...found, sessionId: row.session_id } : null;
}

export async function loadOrgBilling(context: RequestsContext, org: string): Promise<OrgBilling> {
  const found = orgBilling(await context.client.request('GET', `/v1/orgs/${encodeURIComponent(org)}/billing`));
  if (found === null) throw new HubError('unavailable', 200);
  return found;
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
    total: countedTotal(page.body.total),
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
