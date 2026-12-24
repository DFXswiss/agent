// The credential key of an organization in the browser of an active admin (ADR-1892; twin of `org_cred_keys`,
// `_org_author_key` and `devicereq.org_device_keys` of the agent tool). Every active admin and its agents read the
// organization's `cred` scope (KM-35 as amended), so an admin's browser opens, changes and logs in the organization's
// subscriptions like its own:
//
// - `adminOrg`: the verified, unblocked log of an organization the signed-in user is an active admin of, else null.
// - `orgKeys`: every epoch of the organization's key the user opens - the wraps to the user (`GET /v1/wraps?scope=cred&
//   scope_id=<org>`) that pass W1-W3 of the organization's `cred` scope against its verified log (`checkCredWrap`),
//   newest epoch first; every other wrap is ignored. The newest is the one new versions are sealed under.
//   `orgKeysStrict`, for the organization's KAS login only, throws for an answer that is no list of wrap objects.
// - `orgAuthorKey`: the signing key of the author of an organization's record - a reader of its key in its verified
//   log (an active admin, an admin's agent that is not revoked, a device that holds it), else null.
// - `ensureOrgKey`: the newest key, or the first epoch an active admin makes for an organization without one (the
//   agent tool's `orgsubs.ensure_key`: wraps for every reader of the verified log, no record).
// - `orgDeviceKeys`: the keys of a device that reads the organization's key in its verified log (the device of a
//   login, mailbox check or screen of the organization's subscription), else null - never from the hub.
// While the organization's log holds a platform device and no platform log is verified, none of them names a reader:
// a decertified device would count as one (`excludedFor`, the rule `deviceKeys` keeps for the user's own key).
// - `kasTrust`, for the organization's KAS login only: that context read once, and a context that cannot be had - a
//   log behind the hub's head (`kasLogCurrent`) included - or that changes during the read (`kasTrustHolds`) is a failed
//   read, never a refusal of the record.
import { b64uDecode } from '../encoding/b64u';
import { signWrap, unwrapKey, wrapKey } from '../crypto/wrap';
import type { Identity } from '../crypto/keys';
import { Secret } from '../crypto/secret';
import { HubError } from '../net/signedFetch';
import { excludedFor } from '../log/platform';
import { DEVICE } from '../log/state';
import { checkCredWrap, CRED, credReaders, revokedAgents, WRAP_KEYS } from '../log/wraps';
import type { VerifiedLog } from '../log/verify';
import { isRecord } from '../registry';
import type { StoreState } from '../store';
import type { Store } from '../store/store';
import { RequestError, type RequestsContext } from '../requests/client';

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

/**
 * The signing key of the author of the organization's `kas` record only (ADR-418 as amended on 2026-12-23, "The author
 * of the organization's record: a former reader"; twin of the agent tool's `orgsubs.former_reader_key`): never a
 * device; a current reader as `orgAuthorKey` (an active admin or an admin's agent that is not revoked); otherwise - unless the author is an agent the log's current state revokes - the key the
 * author had in the newest state of the verified log in which it was a reader (`credReaders` of that one state, the
 * decertified platform devices left out as now); null when it never was one. A former reader counts only as an admin
 * or an admin's agent then - never a device, which writes no such record - and `former` tells the caller that its
 * record is valid only under the newest epoch the caller holds (`openOrgKas`): a reader that left gets no wrap of an
 * epoch made after it left, and an older epoch it still holds proves nothing. Every other record of the organization
 * keeps the current-reader rule (`orgAuthorKey`).
 */
export function orgKasAuthorKey(
  store: Store,
  org: string,
  author: unknown,
): { readonly key: Uint8Array; readonly former: boolean } | null {
  const found = trusted(store, org);
  return found === null ? null : kasAuthorKey(found, org, author);
}

/** `orgKasAuthorKey` within one verification context (`kasTrust`), which the KAS login's opening reads once. */
export function kasAuthorKey(
  found: { readonly log: VerifiedLog; readonly excluded: readonly string[] },
  org: string,
  author: unknown,
): { readonly key: Uint8Array; readonly former: boolean } | null {
  if (typeof author !== 'string') return null;
  // no device writes the organization's KAS login, as a reader now or before: a principal keeps its kind, and the log's
  // state keeps a removed one (ADR-418 as amended)
  const principal = found.log.state.principals.get(author);
  if (principal?.kind === DEVICE) return null;
  if (principal !== undefined && readers(found).has(author)) return { key: b64uDecode(principal.sig), former: false };
  if (revokedAgents([found.log.state]).has(author)) return null;
  const { states } = found.log;
  for (let index = states.length - 1; index >= 0; index -= 1) {
    const state = states[index]!;
    // a reader of the organization's key that is no device is an active admin or an admin's agent (`credReaders`)
    if (credReaders([state], org, found.excluded).has(author))
      return { key: b64uDecode(state.principals.get(author)!.sig), former: true };
  }
  return null;
}

/** Every epoch of the organization's key the user opens (module comment), newest first; none for a non-admin and
 *  none while the readers cannot be told (`trusted`). */
export function orgKeys(context: RequestsContext, org: string): Promise<OrgKey[]> {
  return readOrgKeys(context, org, false);
}

/** `orgKeys` for the organization's KAS login (`orgkas.ts`, `ensureOrgKey`): an answer that is no `{wraps: [...]}`
 *  whose every element is an object (the shape rule of the agent tool's `Account.wraps`; also a body that is no JSON,
 *  which the signed client returns as null) is `HubError` `unavailable`, a failed read
 *  like any other - never an organization whose key the user does not hold, so a reservation of a running takeover is
 *  never dropped and no record is called unreadable for it (ADR-418 as amended). `orgKeys` keeps its answer of before
 *  (none) for its other readers. */
export function orgKeysStrict(context: RequestsContext, org: string): Promise<OrgKey[]> {
  return readOrgKeys(context, org, true);
}

/**
 * The verification context the opening of the organization's KAS login reads once (ADR-418 as amended): the user, the
 * organization's verified log and the decertified platform devices. A context that cannot be had is a failed read,
 * never a refusal of the record - so a reservation of a running takeover is never dropped and no readable record is
 * deleted or called unreadable because of it: no signed-in identity is `RequestError` `unauthorized`; no verified,
 * unblocked log of an organization the user is an active admin of (not loaded yet or blocked), a log behind the head
 * the page's `GET /v1/me` names, or a log with a platform device while no platform log is verified (`excludedFor`), is
 * `HubError` `unavailable`. A log behind the hub's head now is found by `kasLogCurrent`, which every opening calls.
 */
export interface KasTrust {
  readonly log: VerifiedLog;
  readonly excluded: readonly string[];
  readonly userId: string;
  readonly identity: Identity;
  /** the platform log the excluded devices come from, compared after the read (`kasTrustHolds`) */
  readonly platform: unknown;
}

export function kasTrust(store: Store, org: string): KasTrust {
  const state = store.getState();
  const { userId, identity } = state.me;
  if (userId === null || identity === null) throw new RequestError('unauthorized');
  const log = adminLog(state, org);
  if (log === null) throw new HubError('unavailable', 200);
  // a log behind the head the page's `GET /v1/me` names (the rule of `holderLosses`); `kasLogCurrent` asks the hub again
  const head = hubHead(state.me.profile, org);
  if (typeof head === 'number' && head > log.head.seq) throw new HubError('unavailable', 200);
  const platform = state.orgs.platform;
  try {
    return { log, excluded: excludedFor(platform?.state ?? null, log.state), userId, identity, platform };
  } catch {
    throw new HubError('unavailable', 200);
  }
}

/** Ends with `HubError` `unavailable` when the context of `kasTrust` changed while the read awaited the hub (another
 *  user, another verified log or platform log): the result belongs to a context the page no longer has, so it is a
 *  failed read and the next read decides. */
export function kasTrustHolds(store: Store, org: string, trust: KasTrust): void {
  const state = store.getState();
  const same =
    state.me.userId === trust.userId &&
    state.me.identity === trust.identity &&
    adminLog(state, org) === trust.log &&
    state.orgs.platform === trust.platform;
  if (!same) throw new HubError('unavailable', 200);
}

/** The sequence number of the head of `org`'s log in a `GET /v1/me` body (`orgs[].log_head.seq`, 03-api.md section
 *  4.1): undefined when the organization is not listed, else its `seq` as given. */
function hubHead(profile: Readonly<Record<string, unknown>> | null, org: string): unknown {
  const orgs = profile?.orgs;
  const found = Array.isArray(orgs) ? orgs.find((item) => isRecord(item) && item.org_id === org) : undefined;
  return isRecord(found) && isRecord(found.log_head) ? found.log_head.seq : undefined;
}

/**
 * Ends with `HubError` `unavailable` unless the hub's current head of the organization's log (`GET /v1/me`, read now)
 * is at most the head of the verified log of `trust`: the organization's KAS login is opened against the log as the
 * hub holds it, as the agent tool verifies the current log per command (`Account.org_log`). The page's profile can be
 * older than a promotion, a rotation or a takeover another admin started (it is read at unlock and on a reconnect), so
 * every opening asks the hub - the read `rotateCredentialKey` makes before its rotation (`holderLosses`). An answer
 * that does not name the organization with a whole `seq` is a failed read as well, never a log that is current. The
 * page's log catches up by its own refresh; the next read decides.
 */
export async function kasLogCurrent(context: RequestsContext, org: string, trust: KasTrust): Promise<void> {
  const me = await context.client.request('GET', '/v1/me');
  const head = isRecord(me) ? hubHead(me, org) : undefined;
  if (!Number.isSafeInteger(head) || (head as number) > trust.log.head.seq) throw new HubError('unavailable', 200);
}

/** `orgKeysStrict` within one context of `kasTrust`. */
export function kasKeys(context: RequestsContext, org: string, trust: KasTrust): Promise<OrgKey[]> {
  return readOrgKeys(context, org, true, trust);
}

async function readOrgKeys(
  context: RequestsContext,
  org: string,
  strict: boolean,
  given?: KasTrust,
): Promise<OrgKey[]> {
  const { userId, identity } = given ?? context.store.getState().me;
  const verified = given ?? trusted(context.store, org);
  if (userId === null || identity === null || verified === null) return [];
  const { log } = verified;
  const body = await context.client.request('GET', `/v1/wraps?scope=${CRED}&scope_id=${encodeURIComponent(org)}`);
  const listed: unknown[] | null = isRecord(body) && Array.isArray(body.wraps) ? body.wraps : null;
  // strict: every element an object, as the agent tool's `Account.wraps` requires (`response_invalid` there)
  if (strict && (listed === null || !listed.every(isRecord))) throw new HubError('unavailable', 200);
  const wraps = (listed ?? []).filter(isRecord);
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

/** The code of an organization whose key, or whose current epoch of it, the user does not hold: not reached yet
 *  (catch-up, 04-crypto.md §5.11), or the admin who made the epoch was removed or demoted (ADR-1892, open questions;
 *  `orgkas.ts`). */
export const ORG_KEY_MISSING = 'org_key_missing';

/** The code of a first epoch that cannot be made here: the user is no active admin by the verified log, or the readers
 *  cannot be told (`trusted`). */
export const ORG_READERS_UNKNOWN = 'org_readers_unknown';

/**
 * The organization's newest key the user holds (`orgKeys`), or - for an organization that has none yet - its first
 * epoch, made by this active admin as the agent tool's `orgsubs.ensure_key` makes it: a fresh key wrapped for every
 * reader of the verified log (`credReaders` without the decertified platform devices, `trusted`), each wrap signed by
 * the user, `POST /v1/orgs/{org}/credentials/rotate` with epoch 1 and no record. The key is then read back like every
 * other (`orgKeys`, W1-W3 of the wrap). When another admin made the first epoch meanwhile (`version_conflict`), that
 * epoch is read; one that has not reached the user yet is `ORG_KEY_MISSING`.
 */
export async function ensureOrgKey(context: RequestsContext, org: string): Promise<OrgKey> {
  const held = await orgKeysStrict(context, org);
  if (held[0] !== undefined) return held[0];
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) throw new RequestError('unauthorized');
  const verified = trusted(context.store, org);
  if (verified === null) throw new RequestError(ORG_READERS_UNKNOWN);
  const key = Secret.random();
  const wraps: Record<string, unknown>[] = [];
  for (const reader of [...readers(verified)].sort()) {
    // every reader is a principal of the verified log (`credReaders` names principals only)
    const principal = verified.log.state.principals.get(reader)!;
    const slot = { scope: CRED, scope_id: org, epoch: 1, recipient: reader };
    const wrap = await wrapKey(b64uDecode(principal.kem), slot, key);
    const sig = await signWrap(identity.sig.privateKey, slot, wrap);
    wraps.push({ scope: CRED, scope_id: org, epoch: 1, recipient_id: reader, wrap, sig });
  }
  try {
    await context.client.request('POST', `/v1/orgs/${encodeURIComponent(org)}/credentials/rotate`, {
      body: { epoch: 1, wraps, records: [] },
    });
  } catch (error) {
    // another admin made the first epoch meanwhile: its wrap for the user is read below
    if (!(error instanceof HubError) || error.code !== 'version_conflict') throw error;
  }
  const found = await orgKeysStrict(context, org);
  if (found[0] === undefined) throw new RequestError(ORG_KEY_MISSING);
  return found[0];
}
