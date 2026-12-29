// The address of a subscription's account in every write that stores its record (ADR-1892 section 6e, contract change
// SUBSCRIPTION-ADDRESS-REQUIRED): no subscription is stored without it. The same request carries, beside the sealed
// record,
//
// - `address`: the address sealed under the credential key and the epoch the record itself is sealed with, for its owner;
// - `addresses`: the address sealed with the member key of each organization whose members may see the record: the
//   owning organization, or every organization of a person's record's owner. The ones that see it from this write on -
//   the owning organization, one the record is newly released to - are required; the others are named where this browser
//   holds their key, else the platform stores theirs with the next measurement.
//
// The hub takes `address` as the account named anew: the stored addresses of the organizations the write leaves out end,
// so no organization reads the address of another account. A new record, an upload and a move therefore name both
// (`addressFields`); a change of a stored record - name, note, mailbox, use - keeps its account and with it the stored
// addresses, and brings only those of the organizations it is newly released to (`orgAddresses`). The logout of the
// primary record names `address` as well, because a hub from before `logout` takes it for a new login.
//
// Both functions refuse before anything is sent (`ADDRESS_REQUIRED` without an address, `ADDRESS_KEY_MISSING` without
// the current member key of an organization that must read it), so no request of this client ever creates, moves or
// releases a record whose address is not stored in the same step.
import { meOrgs } from '../account/session';
import { isAddress, sealAddress, sealOwnerAddress } from '../crypto/subaddress';
import type { Secret } from '../crypto/secret';
import { epochKey, ORG } from '../log/state';
import { isRecord } from '../registry';
import { RequestError } from '../requests/client';
import { orgEntry } from '../store/slices/orgs';
import type { StoreState } from '../store/store';
import { isSubscriptionKind, type Subscription, subscriptionOf } from '../subscriptions/kinds';

export { isAddress };

/** Whether the access token of a provider's login names the account (`tokenAddress`), before its record's `email`. */
const IN_TOKEN: Readonly<Record<Subscription['family'], boolean>> = { claude: false, openai: true };
/** The claim of the provider's access token that names the account's profile (`{email}`), beside a plain `email`. */
export const PROFILE_CLAIM = 'https://api.openai.com/profile';
/** The claim of the provider's access token that names the account it is for (`{chatgpt_account_id}`). */
export const AUTH_CLAIM = 'https://api.openai.com/auth';

/** The refusal of a write without the account's address: the hub's `detail.reason`, and this client's own code. */
export const ADDRESS_REQUIRED = 'address_required';
/** An organization that must read the address has no current member key in this browser: nothing is sent. */
export const ADDRESS_KEY_MISSING = 'address_key_missing';

/** The claims in the payload of the access token, a JWT; null for a token that is none. The payload is only read, not
 *  verified: the record that holds the token is verified and opened with the owner's key before. */
function tokenClaims(token: unknown): Record<string, unknown> | null {
  if (typeof token !== 'string') return null;
  const parts = token.split('.');
  if (parts.length !== 3 || parts[1]!.length > 16384) return null;
  try {
    const base = parts[1]!.replace(/-/g, '+').replace(/_/g, '/');
    const text = new TextDecoder('utf-8', { fatal: true }).decode(
      Uint8Array.from(atob(base + '='.repeat((4 - (base.length % 4)) % 4)), (char) => char.charCodeAt(0)),
    );
    const claims: unknown = JSON.parse(text);
    return isRecord(claims) ? claims : null;
  } catch {
    return null;
  }
}

/**
 * The address the access token of the second program's login names (decision of 2026-12-23: no contract change): the
 * stored record (`openai_subscription`) holds the program's access token, whose payload names the account in
 * `https://api.openai.com/profile`.`email` (else a plain `email` claim). Null for a token that is no JWT or names no
 * address in the form of the record (a token pasted by hand may be neither).
 */
export function tokenAddress(token: unknown): string | null {
  const claims = tokenClaims(token);
  const profile = claims?.[PROFILE_CLAIM];
  const email = isRecord(profile) && isAddress(profile.email) ? profile.email : claims?.email;
  return isAddress(email) ? email : null;
}

/** The account of a login of the second program: the `account_id` its opened record names, else - for a token pasted
 *  by hand, whose record names none - the one the token names; null without one. The twin of
 *  `agent_runner.quota.program_account.account_of`. */
export function programAccount(body: Readonly<Record<string, unknown>>): string | null {
  const auth = tokenClaims(body.token)?.[AUTH_CLAIM];
  const account = body.account_id ?? (isRecord(auth) ? auth.chatgpt_account_id : null);
  return typeof account === 'string' && account !== '' ? account : null;
}

/**
 * The address of a login of the second program: the one its access token names (`tokenAddress`), else the one kept in
 * the opened record (`email`, ADR-1882 as amended on 2026-12-24 - a logged-out record has no token any more). The twin
 * of `agent_platform.subaddresses.program_address`.
 */
export function programEmail(body: unknown): string | null {
  if (!isRecord(body)) return null;
  return tokenAddress(body.token) ?? (isAddress(body.email) ? body.email : null);
}

/** The address the opened body of a record of `kind` names, null when it names none. */
export function bodyEmail(kind: string, body: unknown): string | null {
  if (isSubscriptionKind(kind) && IN_TOKEN[subscriptionOf(kind).family]) return programEmail(body);
  return isRecord(body) && isAddress(body.email) ? body.email : null;
}

/** The member key of `org` at `epoch` the browser holds, null when it holds none (not loaded, or not a member). */
export function memberKey(state: StoreState, org: string, epoch: number): Secret | null {
  return orgEntry(state.orgs, org).keys.get(epochKey(ORG, org, epoch)) ?? null;
}

/** The current epoch of `org`'s member key from its verified log and that key, null when the browser holds no verified
 *  log or key (a log's state answers 0 for a scope it does not know). */
function currentMemberKey(state: StoreState, org: string): { readonly epoch: number; readonly key: Secret } | null {
  const epoch = orgEntry(state.orgs, org).log?.state.epoch(ORG, org) ?? 0;
  if (!Number.isInteger(epoch) || epoch < 1) return null;
  const key = memberKey(state, org, epoch);
  return key === null ? null : { epoch, key };
}

/** What a write seals its record with: the record, its owner (a user or an organization) and the owner's credential key
 *  of the epoch in the record's header. */
export interface SealedFor {
  readonly id: string;
  readonly owner: string;
  readonly epoch: number;
  readonly key: Secret;
}

/** `addresses` of a write (`sealed_subscription_address`), absent without one. */
export interface OrgAddressFields {
  readonly addresses?: readonly { readonly org_id: string; readonly epoch: number; readonly sealed: string }[];
}

/** `address` (`owner_subscription_address`) and `addresses` of a write. */
export interface AddressFields extends OrgAddressFields {
  readonly address: { readonly epoch: number; readonly sealed: string };
}

/** The most organizations one write names an address for (the contract's bound). */
export const MAX_ADDRESSES = 50;

/** The organizations the user is a member of: whose members may see a record of the user. */
export const ownOrgs = (state: StoreState): string[] => meOrgs(state.me.profile).map((org) => org.org_id);

/** `addresses` for the record `id` of the account `email` (module comment): `required` the organizations whose members
 *  see the record from this write on, `further` ones that may see it as well. */
export async function orgAddresses(
  state: StoreState,
  id: string,
  email: string | null,
  required: readonly string[],
  further: readonly string[] = [],
): Promise<OrgAddressFields> {
  if (!isAddress(email)) throw new RequestError(ADDRESS_REQUIRED);
  const addresses = [];
  for (const org of new Set([...required, ...further])) {
    const found = currentMemberKey(state, org);
    if (found === null) {
      if (required.includes(org)) throw new RequestError(ADDRESS_KEY_MISSING);
      continue;
    }
    if (addresses.length === MAX_ADDRESSES) break;
    const sealed = await sealAddress(found.key, { orgId: org, epoch: found.epoch, recordId: id }, email);
    addresses.push({ org_id: org, epoch: found.epoch, sealed });
  }
  return addresses.length > 0 ? { addresses } : {};
}

/** The address fields of a request that names the account of `record` (module comment), with `orgAddresses`. */
export async function addressFields(
  state: StoreState,
  record: SealedFor,
  email: string | null,
  required: readonly string[] = [],
  further: readonly string[] = [],
): Promise<AddressFields> {
  const addresses = await orgAddresses(state, record.id, email, required, further);
  const binding = { ownerId: record.owner, epoch: record.epoch, recordId: record.id };
  // `orgAddresses` refused a missing address
  const sealed = await sealOwnerAddress(record.key, binding, email as string);
  return { address: { epoch: record.epoch, sealed }, ...addresses };
}
