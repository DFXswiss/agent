// The offers and the calculator of the page `/offers` (KONZEPT E-84 point 8, the Mac price E-84 point 10, its 24-hour
// minimum E-86; ADR-1085 D14): everything they show is the answer of the public hub route
// `GET /v1/public/vm-offers?agent_ram_gib=<n>&agents=<n>` (`src/agent_hub/offers/routes.py`,
// `contracts/api/public-vm-offers.response.json`) - the offered sizes of the class sold with their prices, the whole
// Mac mini with its minimum, whether the workgroup booking of a Mac is on (`mac_booking`, the hub switch of E-86) and
// the cost of running a number of agents. The hub computes every figure (rule E-58); the page only checks the answer
// and formats it. An answer of another shape is no answer: the page then shows its neutral notice, nothing invented.
import type { AnonRequest } from '../../../core/account/anon';
import { isRecord } from '../../../core/registry';

/** The route of the offers (anonymous, no sign-in; the hub answers on the page's own origin like every `/v1` route). */
export const OFFERS_PATH = '/v1/public/vm-offers';

/**
 * The RAM one agent may need, in GiB, as the calculator offers it: from the smallest package (2 GiB) up, with 8 GiB,
 * the size of today's session VM (four packages, `DEFAULT_SESSION_CPUS` in `src/agent_hub/vm_size.py`, ADR-1085; one
 * such VM of 8 GiB holds several sessions of a device, `hot-55-guest-memory.md` lines 5-8), and steps between the sizes
 * offered, which the hub rounds up to the next size offered (`rounded_up`). The largest, 24 GiB, is the most the route
 * takes (`agent_ram_gib` 1 to the RAM of its largest offer).
 */
export const AGENT_RAM_PRESETS = [2, 4, 6, 8, 12, 16, 24] as const;
/** The RAM the calculator starts with: today's session VM. */
export const DEFAULT_AGENT_RAM_GIB = 8;
/** The number of agents the calculator starts with, and the bounds of its field (the route's `AGENTS_MAX`). */
export const DEFAULT_AGENTS = 10;
export const MIN_AGENTS = 1;
export const MAX_AGENTS = 1000;

/** The units of the VM runtime for which the page says "billed to the second": a finer unit is that as well. */
export const TO_THE_SECOND: ReadonlySet<string> = new Set(['second', 'millisecond']);

export interface VmOffer {
  readonly cores: number;
  readonly memoryGib: number;
  readonly diskGib: number;
  readonly pricePerHourUsd: number;
}

export interface VmEstimate {
  /** The packages the agent's RAM needs, before the hub rounds them up to a size offered. */
  readonly requestedPackages: number;
  readonly packagesPerAgent: number;
  readonly cores: number;
  readonly memoryGib: number;
  readonly diskGib: number;
  /** The hub rounded the need up to the next size offered. */
  readonly roundedUp: boolean;
  readonly packagesTotal: number;
  readonly costPerHourUsd: number;
  readonly costPerDayUsd: number;
  readonly costPerMonthUsd: number;
  readonly hoursPerMonth: number;
}

/**
 * A whole Mac mini (the dedicated Mac, ADR-325): its hour and its minimum (the macOS licence) as the hub charges it:
 * once per booking while the switch `mac_booking` is on (`agent_hub.billing.mac.minimum_hours`, at least 24 hours),
 * once per assignment while it is off (`agent_hub.billing.outbox.mac_minimum`).
 */
export interface MacOffer {
  readonly perHourUsd: number;
  readonly minimumHours: number;
  readonly minimumChargeUsd: number;
  /**
   * Whether the hub switch `mac_booking` is on (E-86, ADR-1106): only then the workgroup books a Mac and it moves
   * between its agents; while it is off a Mac is held by a task or session (ADR-325). Only the booking sentence
   * depends on it; the minimum shows whenever `minimumHours` is above 0.
   */
  readonly booking: boolean;
}

export interface OffersAnswer {
  readonly perPackageHourUsd: number;
  /** How the runtime of the Ubuntu VMs is metered, as the hub names it (`millisecond` today); never the Mac's. */
  readonly vmBillingGranularity: string;
  /** Whether a price list with these prices is in force; false while billing is off (the advertised list). */
  readonly charged: boolean;
  /** Since when that price list is in force; null while `charged` is false. */
  readonly priceListValidFrom: string | null;
  readonly offers: readonly VmOffer[];
  readonly estimate: VmEstimate;
  readonly mac: MacOffer;
}

const isAmount = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value) && value >= 0;
const isCount = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;
const isPositive = (value: unknown): value is number => isCount(value) && value > 0;
const isWord = (value: unknown): value is string => typeof value === 'string' && /^[a-z_]{1,40}$/.test(value);
const isTime = (value: unknown): value is string =>
  typeof value === 'string' && value.length <= 40 && /^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+Z$/.test(value);

function offerOf(value: unknown): VmOffer | null {
  if (!isRecord(value)) return null;
  const { cores, memory_gib, disk_gib, price_per_hour_usd } = value;
  if (!isPositive(cores) || !isPositive(memory_gib) || !isPositive(disk_gib) || !isAmount(price_per_hour_usd)) {
    return null;
  }
  return { cores, memoryGib: memory_gib, diskGib: disk_gib, pricePerHourUsd: price_per_hour_usd };
}

function estimateOf(value: unknown): VmEstimate | null {
  if (!isRecord(value)) return null;
  const counts = [
    value.requested_packages,
    value.packages_per_agent,
    value.cores,
    value.memory_gib,
    value.disk_gib,
    value.packages_total,
    value.hours_per_month,
  ];
  const amounts = [value.cost_per_hour_usd, value.cost_per_day_usd, value.cost_per_month_usd];
  if (!counts.every(isPositive) || !amounts.every(isAmount) || typeof value.rounded_up !== 'boolean') return null;
  return {
    requestedPackages: value.requested_packages as number,
    packagesPerAgent: value.packages_per_agent as number,
    cores: value.cores as number,
    memoryGib: value.memory_gib as number,
    diskGib: value.disk_gib as number,
    roundedUp: value.rounded_up,
    packagesTotal: value.packages_total as number,
    costPerHourUsd: value.cost_per_hour_usd as number,
    costPerDayUsd: value.cost_per_day_usd as number,
    costPerMonthUsd: value.cost_per_month_usd as number,
    hoursPerMonth: value.hours_per_month as number,
  };
}

/** The whole Mac mini of an answer: its hour, minimum hours, minimum charge and the booking switch, all required. */
function macOf(value: Record<string, unknown>): MacOffer | null {
  const { mac_per_hour_usd, mac_minimum_hours, mac_minimum_charge_usd, mac_booking } = value;
  if (!isAmount(mac_per_hour_usd) || !isCount(mac_minimum_hours) || !isAmount(mac_minimum_charge_usd)) return null;
  if (typeof mac_booking !== 'boolean') return null;
  return {
    perHourUsd: mac_per_hour_usd,
    minimumHours: mac_minimum_hours,
    minimumChargeUsd: mac_minimum_charge_usd,
    booking: mac_booking,
  };
}

/**
 * The answer of the route, checked field by field against its contract; null for anything else (another currency or
 * class, a missing estimate - the page always asks with both parameters - or a field of another type).
 */
export function parseOffers(value: unknown): OffersAnswer | null {
  if (!isRecord(value) || value.currency !== 'USD' || value.vm_class !== 'M6' || !Array.isArray(value.offers)) {
    return null;
  }
  const { per_package_hour_usd, vm_billing_granularity, charged, price_list_valid_from } = value;
  if (!isAmount(per_package_hour_usd) || !isWord(vm_billing_granularity) || typeof charged !== 'boolean') return null;
  const validFrom = price_list_valid_from === null || (charged && isTime(price_list_valid_from));
  const mac = macOf(value);
  const offers = value.offers.map(offerOf);
  const estimate = estimateOf(value.estimate);
  if (!validFrom || mac === null || offers.length === 0 || offers.some((offer) => offer === null) || !estimate) {
    return null;
  }
  return {
    perPackageHourUsd: per_package_hour_usd,
    vmBillingGranularity: vm_billing_granularity,
    charged,
    priceListValidFrom: price_list_valid_from as string | null,
    offers: offers as VmOffer[],
    estimate,
    mac,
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
