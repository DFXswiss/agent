// The sealed use of a subscription (`use` of `contracts/credentials/claude_subscription.json` and
// `openai_subscription.json`, ADR-090 section 3; ADR-1882 as amended on 2026-12-27: one form for both programs).
import { isRecord } from '../registry';

export const MAX_ORGS = 50;
const UUID7_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

export interface SubscriptionUse {
  readonly pool: boolean;
  readonly orgs: readonly string[];
}

/** Whether a use of `owner`'s record is one for the owner's own sessions: `orgs` then names the owner itself, as a
 *  release names an organization (ADR-1882, "Built: the clients name the own sessions in a use"). */
export const servesOwn = (use: Pick<SubscriptionUse, 'orgs'>, owner: string | null): boolean =>
  owner !== null && use.orgs.includes(owner);

/** The use that serves `owner` alone: an organization's own, or the permission for a person's own sessions. */
export const soleUse = (owner: string): SubscriptionUse => ({ pool: false, orgs: [owner] });

/** Whether a sealed use is the one that serves `owner` alone (`soleUse`). */
export const isUseOf = (use: unknown, owner: string): boolean =>
  isContractUse(use) && !use.pool && use.orgs.length === 1 && use.orgs[0] === owner;

/** Whether a body holds a name or a note. */
export const hasWords = (body: Readonly<Record<string, unknown>>): boolean => 'name' in body || 'note' in body;

/** The organizations a use of `owner`'s record names: never the owner itself (`servesOwn`). */
export const orgsOf = (use: Pick<SubscriptionUse, 'orgs'>, owner: string | null): string[] =>
  use.orgs.filter((org) => org !== owner);

/** `use` of the contract: exactly `pool` (a boolean) and `orgs` (at most `MAX_ORGS` UUIDv7, each at most once:
 *  `uniqueItems`). */
export const isContractUse = (value: unknown): value is SubscriptionUse =>
  isRecord(value) &&
  Object.keys(value).length === 2 &&
  typeof value.pool === 'boolean' &&
  Array.isArray(value.orgs) &&
  value.orgs.length <= MAX_ORGS &&
  value.orgs.every((org) => typeof org === 'string' && UUID7_RE.test(org)) &&
  new Set(value.orgs).size === value.orgs.length;
