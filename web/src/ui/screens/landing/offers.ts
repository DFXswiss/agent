// The offers and the calculator of the public page (KONZEPT E-83, ADR-1085 D14): everything they show is the answer of
// the public hub route `GET /api/public/vm-offers?agent_ram_gib=<n>&agents=<n>` - the 12 packages with their prices and
// the cost of running a number of agents. The hub computes every figure (rule E-58); the page only checks the answer
// and formats it. An answer of another shape is no answer: the page then shows its neutral notice, nothing invented.
import type { AnonRequest } from '../../../core/account/anon';
import { isRecord } from '../../../core/registry';

/** The route of the offers (anonymous, no sign-in). */
export const OFFERS_PATH = '/api/public/vm-offers';

/**
 * The RAM one agent may need, in GiB, as the calculator offers it: the smallest package (2 GiB), two steps up, and 8
 * GiB, what the platform gives a session VM today (one session VM of 8 GiB per session: `hot-55-guest-memory.md` line
 * 5, ADR-471 line 173; four packages, the cores a workgroup gets by default, ADR-1085), and twice that for heavy work.
 */
export const AGENT_RAM_PRESETS = [2, 4, 8, 16] as const;
/** The RAM the calculator starts with: today's session VM. */
export const DEFAULT_AGENT_RAM_GIB = 8;
/** The number of agents the calculator starts with, and the bounds of its field. */
export const DEFAULT_AGENTS = 10;
export const MIN_AGENTS = 1;
export const MAX_AGENTS = 1000;

export interface VmOffer {
  readonly cores: number;
  readonly memoryGib: number;
  readonly diskGib: number;
  readonly pricePerHourUsd: number;
}

export interface VmEstimate {
  readonly packagesPerAgent: number;
  readonly cores: number;
  readonly memoryGib: number;
  readonly diskGib: number;
  readonly packagesTotal: number;
  readonly costPerHourUsd: number;
  readonly costPerDayUsd: number;
  readonly costPerMonthUsd: number;
  readonly hoursPerMonth: number;
}

export interface OffersAnswer {
  readonly perPackageHourUsd: number;
  /** How runtime is metered, as the hub names it (`second`, …). */
  readonly billingGranularity: string;
  /** What is charged, as the hub names it. */
  readonly charged: string;
  readonly offers: readonly VmOffer[];
  readonly estimate: VmEstimate;
  /** The hour of a whole Mac mini; null while the hub names no price for it. */
  readonly macPerHourUsd: number | null;
}

const isAmount = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value) && value >= 0;
const isCount = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;
const isWord = (value: unknown): value is string => typeof value === 'string' && /^[a-z_]{1,40}$/.test(value);

function offerOf(value: unknown): VmOffer | null {
  if (!isRecord(value)) return null;
  const { cores, memory_gib, disk_gib, price_per_hour_usd } = value;
  if (!isCount(cores) || !isAmount(memory_gib) || !isAmount(disk_gib) || !isAmount(price_per_hour_usd)) return null;
  return { cores, memoryGib: memory_gib, diskGib: disk_gib, pricePerHourUsd: price_per_hour_usd };
}

function estimateOf(value: unknown): VmEstimate | null {
  if (!isRecord(value)) return null;
  const counts = [value.packages_per_agent, value.cores, value.packages_total];
  const amounts = [
    value.memory_gib,
    value.disk_gib,
    value.cost_per_hour_usd,
    value.cost_per_day_usd,
    value.cost_per_month_usd,
    value.hours_per_month,
  ];
  if (!counts.every(isCount) || !amounts.every(isAmount)) return null;
  return {
    packagesPerAgent: value.packages_per_agent as number,
    cores: value.cores as number,
    memoryGib: value.memory_gib as number,
    diskGib: value.disk_gib as number,
    packagesTotal: value.packages_total as number,
    costPerHourUsd: value.cost_per_hour_usd as number,
    costPerDayUsd: value.cost_per_day_usd as number,
    costPerMonthUsd: value.cost_per_month_usd as number,
    hoursPerMonth: value.hours_per_month as number,
  };
}

/** The answer of the route, checked field by field; null for anything else (another currency included). */
export function parseOffers(value: unknown): OffersAnswer | null {
  if (!isRecord(value) || value.currency !== 'USD' || !Array.isArray(value.offers)) return null;
  const { per_package_hour_usd, billing_granularity, charged, mac_per_hour_usd } = value;
  if (!isAmount(per_package_hour_usd) || !isWord(billing_granularity) || !isWord(charged)) return null;
  if (mac_per_hour_usd !== null && !isAmount(mac_per_hour_usd)) return null;
  const offers = value.offers.map(offerOf);
  const estimate = estimateOf(value.estimate);
  if (offers.length === 0 || offers.some((offer) => offer === null) || estimate === null) return null;
  return {
    perPackageHourUsd: per_package_hour_usd,
    billingGranularity: billing_granularity,
    charged,
    offers: offers as VmOffer[],
    estimate,
    macPerHourUsd: mac_per_hour_usd,
  };
}

/** The address of the route for `agentRamGib` GiB per agent and `agents` agents. */
export function offersTarget(agentRamGib: number, agents: number): string {
  return `${OFFERS_PATH}?${new URLSearchParams({ agent_ram_gib: String(agentRamGib), agents: String(agents) })}`;
}

/** The offers and the estimate from the hub; null when the hub does not answer or answers something else. */
export async function loadOffers(anon: AnonRequest, agentRamGib: number, agents: number): Promise<OffersAnswer | null> {
  try {
    return parseOffers(await anon('GET', offersTarget(agentRamGib, agents)));
  } catch {
    return null;
  }
}

/** A typed number of agents within the bounds; null for anything else (empty, a fraction, out of range). */
export function agentsOf(text: string): number | null {
  if (!/^\s*[0-9]{1,4}\s*$/.test(text)) return null;
  const agents = Number(text.trim());
  return agents >= MIN_AGENTS && agents <= MAX_AGENTS ? agents : null;
}
