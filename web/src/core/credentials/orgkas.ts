// The organization's KAS login of the mail provider (ADR-418 and ADR-1892 as amended on 2026-12-23, on while the hub
// has both `org_kas` and `org_subscriptions` on, `orgKasOn`; 03-api.md section 4.8; twin of
// `agent_hub.credentials.orgkas`). The login belongs to the company:
// an organization owns at most one `kas` record, sealed under the organization's credential key (`orgkeys.ts`), and
// every active admin stores, replaces, reads, reveals and deletes it. A user stores no new `kas` record while the switch
// is on; a user's record from before stays readable and deletable and its owner moves it to an organization.
//
// - `orgKasOn`: the organization's KAS login is on exactly while both switches `org_kas` and `org_subscriptions` are
//   on (as at the hub and in the agent tool); "the switch" in this module means both.
// - `kasAdminOrgs`: the organizations whose KAS login the signed-in user manages - those it is an active admin of
//   (`adminOrgIds`) while `orgKasOn`; none otherwise, so with either switch off nothing of this module is shown or
//   called.
// - `loadOrgKas`: `GET /v1/orgs/{org}/kas`, opened with the organization's key: the login, version and time of the last
//   change - never the password, which this function drops. `none` without a record, `unverifiable` with its code
//   when it does not open here (its delete stays possible); a failed request of the hub (`HubError`: the wraps or the
//   log not answered) is thrown, as by every other read of this module, and is never taken for such a record.
// - `putOrgKas`: seals a body under the organization's newest epoch (author the user, version + 1, the stored record
//   ID kept), `PUT /v1/orgs/{org}/kas` with `expected_version`; one retry after a concurrent write. A reservation of
//   a running takeover of the agent tool in the stored record (`takeover`, `contracts/credentials/kas.json`) is kept
//   while its `until` lies ahead and dropped once it passed; it is never shown and never part of the password.
// - `deleteOrgKas`: `DELETE /v1/orgs/{org}/kas` (`404` counts as done).
// - `revealOrgKas`: opens the stored record, reports the reveal (`POST /v1/orgs/{org}/kas/reveal` with the opened
//   record's ID and version: the hub writes `credential.reveal` without the value) and only after its answer returns
//   the password to the caller, which shows it on the page alone. A refused report returns nothing; a reveal bound to
//   the record a page shows (`shown`) is `version_conflict` when the stored record is another one or another version.
// - `moveKasToOrg`: the user's own `kas` record opened with the user's `CK` and the same body sealed again under the
//   organization's newest epoch with the same record ID and the version + 1, `POST /v1/orgs/{org}/kas/move`; no
//   password is typed again. `409 conflict` with reason `exists` (the organization holds one already) is `KAS_EXISTS`,
//   and the user's record stays as it is.
// - An organization without a credential key yet gets its first epoch from the admin's store or move
//   (`ensureOrgKey`, as the agent tool's `ensure_key`).
// - `ORG_KEY_MISSING` (ADR-1892, open questions): the organization has an epoch of its key above every epoch this admin
//   holds - its key has not reached the admin yet, or the admin who made the epoch was removed or demoted, so its
//   wraps count for nobody. The load and the reveal name it for a record under such an epoch, and the store and the
//   move for the hub's `epoch_stale` when a fresh read of the wraps (`orgKeysStrict` reads them on every call) still
//   holds no newer epoch; a newer one that arrived meanwhile is a real concurrent rotation, whose refusal stays
//   (`epoch_stale`: the store tries once more, the move reports it). Without any epoch held it comes from
//   `ensureOrgKey`.
//
// No password leaves this module except the return value of `revealOrgKas`; errors carry codes only.
import { uuid7 } from '../encoding/ids';
import { parseJson } from '../encoding/json';
import { formatTime } from '../encoding/time';
import { openCredential, verifyCredential } from '../crypto/credential';
import type { Fields } from '../crypto/fields';
import type { Identity } from '../crypto/keys';
import { anchored, revokedAgents } from '../log/wraps';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { RequestError, requestErrorCode, type RequestsContext } from '../requests/client';
import type { StoreState } from '../store';
import { logsIncomplete } from '../store/slices/orgs';
import { meOrgs } from '../account/session';
import { adminOrgIds, orgSubscriptionsOn } from '../subscriptions/orgs';
import { featureOn } from '../work/features';
import {
  ensureOrgKey,
  kasAuthorKey,
  kasKeys,
  kasLogCurrent,
  type KasTrust,
  kasTrust,
  kasTrustHolds,
  ORG_KEY_MISSING,
  type OrgKey,
  orgKeysStrict,
} from './orgkeys';
import {
  fetchRecord,
  isKasBody,
  type KasBody,
  type KasTakeover,
  listCredentials,
  listOwnKeys,
  openRecord,
  ReadFirst,
  sealRecord,
} from './records';

export const ORG_KAS = 'org_kas';
const KIND = 'kas';
/** The code of a move to an organization that holds a KAS login already (`409 conflict`, reason `exists`). */
export const KAS_EXISTS = 'kas_exists';
export { ORG_KEY_MISSING, ORG_READERS_UNKNOWN } from './orgkeys';
const CONCURRENT = new Set(['version_conflict', 'epoch_stale']);
/** A delete while a takeover of the agent tool holds the login (`KasTakeoverRunning`). */
export const KAS_TAKEOVER_RUNNING = 'kas_takeover_running';

function refuse(code: string): never {
  throw new RequestError(code);
}

/** Whether the hub has the organization's KAS login switched on: exactly while both switches `org_kas` and
 *  `org_subscriptions` are on, the one rule of the hub (`routes.org_kas_on`) and the agent tool (`orgkas.org_kas_on`);
 *  with either off everything is as with `org_kas` off. */
export const orgKasOn = (state: StoreState): boolean =>
  featureOn(state.config.config, ORG_KAS) && orgSubscriptionsOn(state);

/** The organizations whose KAS login the user manages (module comment), sorted. */
export function kasAdminOrgs(state: StoreState): string[] {
  return orgKasOn(state) ? adminOrgIds(state) : [];
}

/** The user's private organizations (`GET /v1/me`: `private`). */
export function privateOrgIds(state: StoreState): string[] {
  return meOrgs(state.me.profile)
    .filter((item) => item.private)
    .map((item) => item.org_id);
}

/** Where the user's own KAS login may move (the rule of the agent tool's `orgkas.resolve_org`, ADR-418 as amended on
 *  2026-12-23): the team organizations the user is an active admin of, preselected the only one of them the user joined
 *  by its own act (`joinedItself`; none among several: an explicit choice), and its private organizations only as an
 *  explicit choice, never preselected. */
export interface KasMoveTargets {
  readonly team: readonly string[];
  readonly private: readonly string[];
  readonly preselected: string | null;
}

/** The organizations among `orgs` the user joined by its own act: not by `admit` (ADR-060), and by itself or an agent
 *  that no verified log of the user's organizations revokes, or confirmed since (`anchored`) - the tool's
 *  `trust.agreed`. None while the log of any of the user's organizations, a private one too, is missing or blocked
 *  (`logsIncomplete`): it may hold that agent's revocation. */
function joinedItself(state: StoreState, orgs: readonly string[]): string[] {
  const { userId, profile } = state.me;
  if (userId === null || orgs.length === 0) return [];
  const all = meOrgs(profile).map((item) => item.org_id);
  if (logsIncomplete(state.orgs, all)) return [];
  const logs = Object.values(state.orgs.byId).flatMap((entry) =>
    entry.log === null || entry.blocked !== null ? [] : [entry.log.state],
  );
  const revoked = revokedAgents(logs);
  return orgs.filter((org) => {
    // `orgs` are organizations of the profile the user is an active admin of, and every log of them is there
    const member = state.orgs.byId[org]!.log!.state.member(userId)!;
    return member.consented && anchored(member, revoked);
  });
}

export function kasMoveTargets(state: StoreState): KasMoveTargets {
  const own = new Set(privateOrgIds(state));
  const orgs = kasAdminOrgs(state);
  const team = orgs.filter((org) => !own.has(org));
  const joined = joinedItself(state, team);
  return {
    team,
    private: orgs.filter((org) => own.has(org)),
    preselected: joined.length === 1 ? joined[0]! : null,
  };
}

export type OrgKas =
  | { readonly status: 'none'; readonly org: string }
  | {
      readonly status: 'stored';
      readonly org: string;
      readonly recordId: string;
      readonly login: string;
      readonly version: number;
      readonly updatedAt: string;
    }
  | {
      readonly status: 'unverifiable';
      readonly org: string;
      readonly code: string;
      readonly updatedAt: string;
      // the ID and version its header names, which a delete names (the hub compares both)
      readonly recordId: string;
      readonly version: number;
    };

/** The answer of `GET /v1/orgs/{org}/kas`: the sealed record and the time of its last change. */
interface Fetched {
  readonly record: Record<string, unknown>;
  readonly updated_at: string;
}

/** `GET /v1/orgs/{org}/kas`, or null without a record. */
async function fetchOrgKas(context: RequestsContext, org: string): Promise<Fetched | null> {
  try {
    const body = await context.client.request('GET', `/v1/orgs/${encodeURIComponent(org)}/kas`);
    // the answer of `org-kas-get.response.json`: the sealed record and the time of its last change
    const time = isRecord(body) && typeof body.updated_at === 'string' ? Date.parse(body.updated_at) : NaN;
    if (!isRecord(body) || !isRecord(body.record) || !Number.isFinite(time)) throw new HubError('unavailable', 200);
    return body as unknown as Fetched;
  } catch (error) {
    if (error instanceof HubError && error.code === 'not_found') return null;
    throw error;
  }
}

/** Verifies and opens the organization's record: owner the organization, kind `kas`, written by a reader of its key
 *  now or, when it left, by its key of the newest state in which it was one (`orgKasAuthorKey`, ADR-418 as amended),
 *  opened with its key of the record's epoch, a body of `contracts/credentials/kas.json`. */
async function openOrgKas(
  org: string,
  record: Record<string, unknown>,
  keys: readonly OrgKey[],
  trust: KasTrust,
): Promise<{ readonly header: Fields; readonly body: KasBody }> {
  const header = isRecord(record.header) ? (record.header as Fields) : {};
  if (header.owner !== org || header.kind !== KIND) refuse('header_invalid');
  // a former reader's record stays readable for the remaining admins (`kasAuthorKey`, the `kas` record only), judged in
  // the one context the keys were read in
  const author = kasAuthorKey(trust, org, header.author) ?? refuse('author_not_writer');
  const sigKey = author.key;
  const checked = await verifyCredential(record, sigKey);
  const newest = Math.max(0, ...keys.map((item) => item.epoch));
  // an epoch of the organization above every one the user holds (module comment)
  if ((checked.epoch as number) > newest) refuse(ORG_KEY_MISSING);
  // a former reader's record only under the newest epoch the user holds (an older one the former reader still holds)
  if (author.former && checked.epoch !== newest) refuse('author_not_writer');
  const key = keys.find((item) => item.epoch === checked.epoch)?.key ?? refuse('epoch_stale');
  const body = parseJson(await openCredential(key, record, sigKey));
  if (!isKasBody(body)) refuse('params_invalid');
  return { header: checked, body };
}

/** The opened record, or the code of a record that does not verify or open here (`RequestError` of `refuse`, a crypto
 *  failure of the record). What the opening depends on is had before, outside that catch: the verification context
 *  (`kasTrust`: the identity, the verified log, the platform log; `kasLogCurrent`: that log not behind the hub's head,
 *  read from `GET /v1/me` now) and the keys (`kasKeys`, a failed or malformed answer
 *  of the wraps). A failure of either, a context that changed during the read (`kasTrustHolds`), and any failed request
 *  of the hub (`HubError`) say nothing about the record and are thrown, as the delete does (`liveTakeover`): the caller
 *  reports the failed read, never an unreadable record. */
async function openedOrCode(
  context: RequestsContext,
  org: string,
  found: Fetched,
): Promise<{ readonly header: Fields; readonly body: KasBody } | { readonly code: string }> {
  const trust = kasTrust(context.store, org);
  await kasLogCurrent(context, org, trust);
  const keys = await kasKeys(context, org, trust);
  let opened: { readonly header: Fields; readonly body: KasBody } | { readonly code: string };
  try {
    // asks the hub nothing, so what fails here is the record
    opened = await openOrgKas(org, found.record, keys, trust);
  } catch (error) {
    opened = { code: requestErrorCode(error) };
  }
  kasTrustHolds(context.store, org, trust);
  return opened;
}

/** The organization's KAS login as an admin sees it (module comment): never the password. A failed request of the hub
 *  is thrown (`openedOrCode`), so the page shows its failed read with a retry, never `unverifiable`. */
export async function loadOrgKas(context: RequestsContext, org: string): Promise<OrgKas> {
  const found = await fetchOrgKas(context, org);
  if (found === null) return { status: 'none', org };
  const updatedAt = found.updated_at;
  const opened = await openedOrCode(context, org, found);
  if ('code' in opened) return { status: 'unverifiable', org, code: opened.code, updatedAt, ...named(found) };
  return {
    status: 'stored',
    org,
    recordId: opened.header.id as string,
    login: opened.body.login,
    version: opened.header.version as number,
    updatedAt,
  };
}

/** The organization's newest key, which new versions are sealed under; the first epoch for an organization without
 *  one (`ensureOrgKey`). */
function newestKey(context: RequestsContext, org: string): Promise<OrgKey> {
  return ensureOrgKey(context, org);
}

/** A write sealed under the epoch `used`: the hub's `epoch_stale` is `ORG_KEY_MISSING` while a fresh read of the
 *  wraps holds no epoch above `used` (module comment); any other answer passes. */
async function written(
  context: RequestsContext,
  org: string,
  used: number,
  send: () => Promise<unknown>,
): Promise<unknown> {
  try {
    return await send();
  } catch (error) {
    if (!(error instanceof HubError) || error.code !== 'epoch_stale') throw error;
    const held = await orgKeysStrict(context, org);
    if ((held[0]?.epoch ?? 0) <= used) refuse(ORG_KEY_MISSING);
    throw error;
  }
}

function signer(context: RequestsContext): {
  readonly userId: string;
  readonly identity: Identity;
  readonly key: CryptoKey;
} {
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) refuse('unauthorized');
  return { userId, identity, key: identity.sig.privateKey };
}

/** The reservation of a running takeover of the agent tool in the record a store replaces, while its `until` lies ahead
 *  (`contracts/credentials/kas.json`, `takeover`): the new login keeps it, so the run that holds it is not overtaken by
 *  a second one; one that ran out is dropped, and a record that does not open here keeps nothing. A failed request of
 *  the hub is thrown (`openedOrCode`): the store sends nothing then, so a live reservation is never dropped because of
 *  a passing failure. */
async function keptTakeover(
  context: RequestsContext,
  org: string,
  stored: Fetched,
): Promise<Pick<KasBody, 'takeover'>> {
  const opened = await openedOrCode(context, org, stored);
  if ('code' in opened) return {};
  const held = opened.body.takeover;
  return held !== undefined && Date.parse(held.until) > context.now() ? { takeover: held } : {};
}

async function putOnce(context: RequestsContext, org: string, given: KasBody, read: ReadFirst): Promise<ShownKas> {
  const me = signer(context);
  const stored = await fetchOrgKas(context, org);
  // the stored ID and version as the hub holds them: the hub checks both (an update keeps the record ID)
  const header = stored !== null && isRecord(stored.record.header) ? stored.record.header : {};
  read.hold(stored === null ? null : (header.id ?? ''));
  const expected = typeof header.version === 'number' ? header.version : 0;
  const body: KasBody = {
    login: given.login,
    password: given.password,
    ...(stored === null ? {} : await keptTakeover(context, org, stored)),
  };
  const latest = await newestKey(context, org);
  const recordId = typeof header.id === 'string' ? header.id : uuid7(context.now());
  const record = await sealRecord({
    id: recordId,
    owner: org,
    kind: KIND,
    version: expected + 1,
    epoch: latest.epoch,
    author: me.userId,
    ts: formatTime(context.now()),
    key: latest.key,
    body,
    signer: me.key,
  });
  const answer = await written(context, org, latest.epoch, () =>
    context.client.request('PUT', `/v1/orgs/${encodeURIComponent(org)}/kas`, {
      body: { record, expected_version: expected },
    }),
  );
  if (!isRecord(answer) || answer.version !== expected + 1) throw new HubError('unavailable', 200);
  return { recordId, version: expected + 1 };
}

/** Stores or replaces the organization's KAS login (module comment); returns the ID and version of the record written
 *  (a page shows its "stored" note only when its next read shows that record and version). */
export async function storeOrgKas(context: RequestsContext, org: string, body: KasBody): Promise<ShownKas> {
  if (!isKasBody(body)) refuse('invalid_argument');
  const read = new ReadFirst(); // the retry never replaces another login stored meanwhile
  try {
    return await putOnce(context, org, body, read);
  } catch (error) {
    if (!(error instanceof HubError) || !CONCURRENT.has(error.code)) throw error;
    return putOnce(context, org, body, read);
  }
}

/** `storeOrgKas` with the new version alone. */
export async function putOrgKas(context: RequestsContext, org: string, body: KasBody): Promise<number> {
  return (await storeOrgKas(context, org, body)).version;
}

/** The record a page shows (`loadOrgKas`): a reveal and a delete are bound to it. */
export interface ShownKas {
  readonly recordId: string;
  readonly version: number;
}

/** The ID and version a fetched record's header names, as the hub stored them (it compares both). */
function named(found: Fetched): ShownKas {
  const header = isRecord(found.record.header) ? found.record.header : {};
  return {
    recordId: typeof header.id === 'string' ? header.id : '',
    version: typeof header.version === 'number' ? header.version : 0,
  };
}

/** A delete refused because a takeover of the agent tool holds the login until `until` (`contracts/credentials/kas.json`
 *  `takeover`; the tool's `kas_takeover_running`). */
export class KasTakeoverRunning extends RequestError {
  readonly until: string;

  constructor(until: string) {
    super(KAS_TAKEOVER_RUNNING);
    this.until = until;
  }
}

/** The reservation of a running takeover in a record while its `until` lies ahead, null without one; a record that does
 *  not open here shows none (the takeover's reservation cannot be read). */
async function liveTakeover(context: RequestsContext, org: string, found: Fetched): Promise<KasTakeover | null> {
  const opened = await openedOrCode(context, org, found);
  if ('code' in opened) return null;
  const held = opened.body.takeover;
  return held !== undefined && Date.parse(held.until) > context.now() ? held : null;
}

/** `DELETE /v1/orgs/{org}/kas` of the record the page shows (`shown`), by its ID and version: another record or version
 *  stored meanwhile is `version_conflict` before anything is sent (and the hub compares both once more under the
 *  organization's lock), a record a takeover of the agent tool holds is refused (`KasTakeoverRunning`), and a record
 *  that is gone already counts as done. */
export async function deleteOrgKas(context: RequestsContext, org: string, shown: ShownKas): Promise<void> {
  const found = await fetchOrgKas(context, org);
  if (found === null) return;
  const stored = named(found);
  if (stored.recordId !== shown.recordId || stored.version !== shown.version) refuse('version_conflict');
  const held = await liveTakeover(context, org, found);
  if (held !== null) throw new KasTakeoverRunning(held.until);
  const query = `record_id=${encodeURIComponent(stored.recordId)}&version=${stored.version}`;
  try {
    await context.client.request('DELETE', `/v1/orgs/${encodeURIComponent(org)}/kas?${query}`);
  } catch (error) {
    if (!(error instanceof HubError) || error.code !== 'not_found') throw error;
  }
}

/** The password of the organization's KAS login, returned only after the hub recorded its reveal (module comment).
 *  `shown` binds the reveal to the record the page displays: when the stored record is another one or another version
 *  (replaced, or deleted and stored anew meanwhile) it is `version_conflict` before any report, so a login, version
 *  and password on the page always belong to one record; the hub checks the same ID and version once more. */
export async function revealOrgKas(
  context: RequestsContext,
  org: string,
  shown?: ShownKas,
): Promise<{ readonly login: string; readonly password: string } & ShownKas> {
  const found = (await fetchOrgKas(context, org)) ?? refuse('not_found');
  const trust = kasTrust(context.store, org);
  await kasLogCurrent(context, org, trust);
  const opened = await openOrgKas(org, found.record, await kasKeys(context, org, trust), trust);
  kasTrustHolds(context.store, org, trust);
  const recordId = opened.header.id as string;
  const version = opened.header.version as number;
  if (shown !== undefined && (shown.recordId !== recordId || shown.version !== version)) refuse('version_conflict');
  await context.client.request('POST', `/v1/orgs/${encodeURIComponent(org)}/kas/reveal`, {
    body: { record_id: recordId, version },
  });
  return { login: opened.body.login, password: opened.body.password, recordId, version };
}

/** Moves the user's own KAS login to `org` without typing the password again (module comment); returns the version
 *  of the organization's record. */
export async function moveKasToOrg(context: RequestsContext, org: string): Promise<number> {
  const me = signer(context);
  const listed = (await listCredentials(context)).find((item) => item.kind === KIND);
  const record = listed === undefined ? null : await fetchRecord(context, KIND);
  if (record === null) refuse('not_found');
  const own = await listOwnKeys(context, me.userId, me.identity);
  const opened = await openRecord(context, KIND, record, own.opening);
  const version = opened.header.version as number;
  const latest = await newestKey(context, org);
  const sealed = await sealRecord({
    id: opened.header.id as string,
    owner: org,
    kind: KIND,
    version: version + 1,
    epoch: latest.epoch,
    author: me.userId,
    ts: formatTime(context.now()),
    key: latest.key,
    body: opened.body,
    signer: me.key,
  });
  let answer: unknown;
  try {
    answer = await written(context, org, latest.epoch, () =>
      context.client.request('POST', `/v1/orgs/${encodeURIComponent(org)}/kas/move`, {
        body: { record: sealed, expected_version: version },
      }),
    );
  } catch (error) {
    if (exists(error)) refuse(KAS_EXISTS);
    throw error;
  }
  if (!isRecord(answer) || !Number.isSafeInteger(answer.version)) throw new HubError('unavailable', 200);
  return answer.version as number;
}

/** The hub's `409 conflict` with reason `exists`: the organization holds a KAS login already. */
const exists = (error: unknown): boolean =>
  error instanceof HubError && error.code === 'conflict' && isRecord(error.detail) && error.detail.reason === 'exists';
