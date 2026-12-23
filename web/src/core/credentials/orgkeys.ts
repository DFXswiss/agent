// The credential key of an organization in the browser of an active admin (ADR-1892; twin of `org_cred_keys`,
// `_org_author_key` and `devicereq.org_device_keys` of the agent tool). Every active admin and its agents read the
// organization's `cred` scope (KM-35 as amended), so an admin's browser opens, changes and logs in the organization's
// subscriptions like its own:
//
// - `adminOrg`: the verified, unblocked log of an organization the signed-in user is an active admin of, else null.
// - `orgKeys`: every epoch of the organization's key the user opens - the wraps to the user (`GET /v1/wraps?scope=cred&
//   scope_id=<org>`) that pass W1-W3 of the organization's `cred` scope against its verified log (`checkCredWrap`),
//   newest epoch first; every other wrap is ignored. The newest is the one new versions are sealed under.
// - `orgAuthorKey`: the signing key of the author of an organization's record - a reader of its key in its verified
//   log (an active admin, an admin's agent that is not revoked, a device that holds it), else null.
// - `orgDeviceKeys`: the keys of a device that reads the organization's key in its verified log (the device of a
//   login, mailbox check or screen of the organization's subscription), else null - never from the hub.
// While the organization's log holds a platform device and no platform log is verified, none of them names a reader:
// a decertified device would count as one (`excludedFor`, the rule `deviceKeys` keeps for the user's own key).
import { b64uDecode } from '../encoding/b64u';
import { unwrapKey } from '../crypto/wrap';
import type { Secret } from '../crypto/secret';
import { excludedFor } from '../log/platform';
import { DEVICE } from '../log/state';
import { checkCredWrap, CRED, credReaders, WRAP_KEYS } from '../log/wraps';
import type { VerifiedLog } from '../log/verify';
import { isRecord } from '../registry';
import type { StoreState } from '../store';
import type { Store } from '../store/store';
import type { RequestsContext } from '../requests/client';

/** A key of the organization's `cred` scope the user opens. */
export interface OrgKey {
  readonly epoch: number;
  readonly key: Secret;
}

/** The verified, unblocked log of `org` in `state` when the signed-in user is an active admin of it, else null. */
export function adminLog(state: StoreState, org: string): VerifiedLog | null {
  const { me, orgs } = state;
  const entry = orgs.byId[org];
  if (me.userId === null || entry === undefined || entry.blocked !== null || entry.log === null) return null;
  return entry.log.state.isAdmin(me.userId) ? entry.log : null;
}

/** `adminLog` of the store's state now. */
export const adminOrg = (store: Store, org: string): VerifiedLog | null => adminLog(store.getState(), org);

/** The organization's verified log of an admin with the decertified platform devices it holds (`excludedFor`): null
 *  for a non-admin, and - failing closed, as `deviceKeys` does - while the log holds a platform device and no platform
 *  log is verified, since a decertified device would then count as a reader of the organization's key. */
function trusted(
  store: Store,
  org: string,
): { readonly log: VerifiedLog; readonly excluded: readonly string[] } | null {
  const log = adminOrg(store, org);
  if (log === null) return null;
  try {
    return { log, excluded: excludedFor(store.getState().orgs.platform?.state ?? null, log.state) };
  } catch {
    return null;
  }
}

/** The readers of the organization's key by its verified log (`credReaders` of the organization). */
const readers = (found: { readonly log: VerifiedLog; readonly excluded: readonly string[] }): Set<string> =>
  credReaders([found.log.state], found.log.state.org, found.excluded);

/** The keys of a device that reads the organization's key (module comment), else null. */
export function orgDeviceKeys(
  store: Store,
  org: string,
  device: string,
): { readonly device: string; readonly kem: string; readonly sig: string } | null {
  const found = trusted(store, org);
  const member = found?.log.state.member(device) ?? null;
  if (found === null || member === null || member.kind !== DEVICE || !readers(found).has(device)) return null;
  return { device, kem: member.kem, sig: member.sig };
}

/** The signing key of the author of one of the organization's records (module comment), else null. */
export function orgAuthorKey(store: Store, org: string, author: unknown): Uint8Array | null {
  const found = trusted(store, org);
  if (found === null || typeof author !== 'string') return null;
  const principal = found.log.state.principals.get(author);
  return principal !== undefined && readers(found).has(author) ? b64uDecode(principal.sig) : null;
}

/** Every epoch of the organization's key the user opens (module comment), newest first; none for a non-admin and
 *  none while the readers cannot be told (`trusted`). */
export async function orgKeys(context: RequestsContext, org: string): Promise<OrgKey[]> {
  const { userId, identity } = context.store.getState().me;
  const verified = trusted(context.store, org);
  if (userId === null || identity === null || verified === null) return [];
  const { log } = verified;
  const body = await context.client.request('GET', `/v1/wraps?scope=${CRED}&scope_id=${encodeURIComponent(org)}`);
  const wraps = isRecord(body) && Array.isArray(body.wraps) ? body.wraps.filter(isRecord) : [];
  const found = new Map<number, OrgKey>();
  for (const item of wraps) {
    const epoch = item.epoch;
    if (item.scope !== CRED || item.scope_id !== org || item.recipient_id !== userId) continue;
    if (!Number.isSafeInteger(epoch) || (epoch as number) < 1 || found.has(epoch as number)) continue;
    const record = Object.fromEntries(WRAP_KEYS.map((key) => [key, item[key]]));
    try {
      const slot = await checkCredWrap(record, String(item.wrapped_by), [log], epoch as number, verified.excluded);
      found.set(slot.epoch, { epoch: slot.epoch, key: await unwrapKey(identity.kem, slot, item.wrap as string) });
    } catch {
      // a wrap that does not verify or open is ignored (another one of the epoch may)
    }
  }
  return [...found.values()].sort((a, b) => b.epoch - a.epoch);
}
