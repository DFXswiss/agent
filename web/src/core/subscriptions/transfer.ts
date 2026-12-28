// Moving a subscription between a person and an organization without a new login, for both providers (ADR-1892
// section 4, ADR-1882 as amended on 2026-12-25 and 2026-12-27; the twin of `agent-platform subscriptions transfer`, one
// subscription at a time):
//
// - `moveToOrg`: a subscription of the user of either provider moves
//   to an organization the user is an active admin of. `moveBack`: one of the organization's subscriptions the user
//   moved there moves back to the user (the hub refuses any other one, `not_moved_by_you`).
// - The browser opens the record with its present owner's key before anything is sent - a record that does not open
//   starts no job -, records the job (`POST /v1/orgs/{org}/subscription-transfers`), seals the record for the new owner
//   under its newest epoch with the same ID and the next version and stores it (`PUT .../items/{id}`). The hub moves no
//   key and sees no body; there is never a second copy of a login.
// - The same write stores the account's address for the new owner and for the members of the organizations that may see
//   the record there (ADR-1892 section 6e, `addressFields`). A record from before whose address nobody can name does
//   not move: `address_required`, before any job is started.
// - A login of the second provider whose access token is renewed within the next minutes does not move (`renewal_due`):
//   the provider rotates the refresh token with every renewal, and one written to the former owner after the move would
//   leave the moved record with a dead one. A newer version stored before the write is opened and sealed again, once.
// - One account, one record: a login of the second provider whose account the organization already holds is refused
//   before any job (`same_account`), since both would share one quota. The organization's records that do not open here
//   cannot be compared: the move goes on and names them (`NotCompared`).
// - A move whose answer was lost, or that ended before its write, leaves the job's item pending. The same move started
//   again finds it (`409 conflict` `duplicate` with its `transfer_id`) and goes on with exactly that job when the user
//   started it in the same direction; any other pending move is `transfer_pending`.
import { newHeader, sealCredential } from '../crypto/credential';
import { uuid7 } from '../encoding/ids';
import { bodyJson } from '../encoding/json';
import { formatTime } from '../encoding/time';
import type { Identity } from '../crypto/keys';
import type { Secret } from '../crypto/secret';
import { ADDRESS_REQUIRED, addressFields, orgAddresses, ownOrgs } from '../credentials/address';
import { ensureOrgKey, orgKeys } from '../credentials/orgkeys';
import { currentKey, ownKeys } from '../credentials/records';
import {
  emailOf,
  fetchSubscription,
  kindOfProvider,
  openSubscription,
  type Program,
} from '../credentials/subscriptions';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { RequestError, type RequestsContext, requestErrorCode } from '../requests/client';
import { PROGRAM_KIND, readStoredAddress } from './addresses';
import { orgList } from './onelist';
import { accountOf, type NotCompared, orgRows, sameAccount } from './orgmanage';
import { detailOf, moveBackRefusal, refusalOf } from './refusals';

/** How long before its access token expires the elected device renews a login (`agent_runner.quota.renewal`), and the
 *  time a move must finish in beside it (`RENEW_BEFORE_S` and `MOVE_MARGIN_S` of `agent_platform.orgsubs`). */
export const RENEW_BEFORE_MS = 1_800_000;
export const MOVE_MARGIN_MS = 900_000;

/** The subscription a move takes: one whose provider is known, as of every record that opens. */
export interface MoveTarget {
  readonly id: string;
  readonly provider: Program;
}

type Direction = 'to_org' | 'to_user';

/** A record opened where it lies now. */
interface OpenedLogin {
  readonly id: string;
  readonly version: number;
  readonly body: Record<string, unknown>;
  /** The address of its account: the one the body names, else the one the hub holds for the present owner. */
  readonly email: string;
}

interface Move {
  readonly org: string;
  readonly provider: Program;
  readonly direction: Direction;
  readonly userId: string;
  readonly identity: Identity;
}

const base = (org: string): string => `/v1/orgs/${encodeURIComponent(org)}/subscription-transfers`;

function moveOf(context: RequestsContext, org: string, provider: Program, direction: Direction): Move {
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) throw new RequestError('unauthorized');
  return { org, provider, direction, userId, identity };
}

/** Opens the record `id` at its present owner with the address of its account (`address_required` when nobody can name
 *  it). */
async function open(context: RequestsContext, move: Move, id: string): Promise<OpenedLogin> {
  const toOrg = move.direction === 'to_org';
  const answer = await fetchSubscription(context, id, toOrg && move.provider === 'openai');
  if (answer === null) throw new RequestError('not_found');
  const keys = toOrg ? await ownKeys(context, move.userId, move.identity) : await orgKeys(context, move.org);
  const found = await openSubscription(context, id, answer, keys, toOrg ? undefined : move.org);
  if (found.provider !== move.provider) throw new RequestError('header_invalid');
  const version = found.header.version as number;
  const present = toOrg ? { owner: move.userId } : { owner: move.org, org: move.org };
  const email =
    emailOf(found.provider, found.body) ?? (await readStoredAddress(context, { id, version, ...present }, keys));
  if (email === null) throw new RequestError(ADDRESS_REQUIRED);
  return { id, version, body: { ...found.body }, email };
}

/** `renewal_due` for a login of the second provider that is renewed within the next minutes (module comment). */
function checkRenewal(context: RequestsContext, move: Move, login: OpenedLogin): void {
  if (move.provider !== 'openai' || typeof login.body.expires_at !== 'string') return;
  const expiry = Date.parse(login.body.expires_at);
  if (context.now() >= expiry - RENEW_BEFORE_MS - MOVE_MARGIN_MS) throw new RequestError('renewal_due');
}

/** `same_account` when the organization already holds a login of the account (module comment); else its records that do
 *  not open here, so were not compared. */
async function checkAccount(context: RequestsContext, org: string, login: OpenedLogin): Promise<NotCompared[]> {
  const ours = { ...accountOf(login.body), email: login.email.toLowerCase() };
  const answer = await orgList(context, org);
  const rows = isRecord(answer) ? orgRows(answer).filter((row) => row.provider === 'openai') : [];
  if (rows.length === 0) return [];
  const keys = await orgKeys(context, org);
  const notCompared: NotCompared[] = [];
  for (const row of rows) {
    let theirs;
    try {
      const held = { owner_id: org, record: row.record };
      theirs = (await openSubscription(context, row.id, held, keys, org)).body;
    } catch (error) {
      notCompared.push({ id: row.id, code: requestErrorCode(error) });
      continue;
    }
    // one that holds no login shares no quota
    if (theirs.token !== undefined && sameAccount(ours, accountOf(theirs))) throw new RequestError('same_account');
  }
  return notCompared;
}

/** The pending job of `id` a refused start names, when it is this very move of the user (module comment). */
async function pendingJob(context: RequestsContext, move: Move, id: string, job: string): Promise<string> {
  // a job of another organization is `not_found` below this one: it is not this move
  const view = await context.client
    .request('GET', `${base(move.org)}/${encodeURIComponent(job)}`)
    .catch((error: unknown) => {
      if (error instanceof HubError && error.code === 'not_found') return null;
      throw error;
    });
  const found = isRecord(view) && isRecord(view.transfer) ? view.transfer : {};
  const items = isRecord(view) && Array.isArray(view.items) ? view.items.filter(isRecord) : [];
  const ours =
    found.started_by === move.userId &&
    found.direction === move.direction &&
    items.some((item) => item.subscription_id === id && item.state === 'pending');
  if (!ours) throw new RequestError('transfer_pending');
  return job;
}

/** Records the job of one subscription, or finds the pending one of the same move; its ID. */
async function startJob(context: RequestsContext, move: Move, id: string): Promise<string> {
  const job = uuid7(context.now());
  const filter = move.provider === 'openai' ? `program=${PROGRAM_KIND}` : 'web';
  try {
    await context.client.request('POST', base(move.org), {
      body: { id: job, direction: move.direction, filter, subscriptions: [id] },
    });
    return job;
  } catch (error) {
    if (!(error instanceof HubError) || error.code !== 'conflict')
      throw move.direction === 'to_user' ? moveBackRefusal(error) : refusalOf(error);
    const detail = detailOf(error);
    if (detail.reason === 'duplicate' && typeof detail.transfer_id === 'string')
      return pendingJob(context, move, id, detail.transfer_id);
    throw exists(error, move);
  }
}

/** A `conflict` in the words of the direction: the new owner holds a login of the second provider and takes no other -
 *  a person never, an organization while further ones are switched off. */
function exists(error: HubError, move: Move): unknown {
  if (error.code === 'conflict' && detailOf(error).reason === 'exists')
    return new RequestError(move.direction === 'to_org' ? 'program_further_off' : 'program_exists');
  return refusalOf(error);
}

/** The new owner's newest key. */
async function targetKey(context: RequestsContext, move: Move): Promise<{ epoch: number; key: Secret }> {
  return move.direction === 'to_org'
    ? ensureOrgKey(context, move.org)
    : currentKey(context, move.userId, move.identity);
}

/** The body for the new owner: a move ends the use for the former owner's own sessions, so the sealed consent to them
 *  (`own_sessions`) goes. A body of the first program without a name, a note and a use would consent by holding none of
 *  them, so it says no (the twin of `_ended_own` of `agent_platform.orgsubs`). */
function movedBody(move: Move, body: Readonly<Record<string, unknown>>): Record<string, unknown> {
  const moved = { ...body };
  if (move.provider === 'openai') return moved;
  delete moved.own_sessions;
  if (!('name' in moved || 'note' in moved || 'use' in moved)) moved.own_sessions = false;
  return moved;
}

/** Seals the opened record for its new owner and stores it as the job's item; false when a newer version is stored. */
async function store(context: RequestsContext, move: Move, job: string, login: OpenedLogin): Promise<boolean> {
  const { epoch, key } = await targetKey(context, move);
  const toOrg = move.direction === 'to_org';
  const owner = toOrg ? move.org : move.userId;
  const sealedFor = { id: login.id, owner, epoch, key };
  const state = context.store.getState();
  const address = await (toOrg
    ? addressFields(state, sealedFor, login.email, [move.org])
    : addressFields(state, sealedFor, login.email, [], ownOrgs(state)));
  const header = newHeader({
    id: login.id,
    owner,
    kind: kindOfProvider(move.provider),
    version: login.version + 1,
    epoch,
    author: move.userId,
    ts: formatTime(context.now()),
  });
  const body = bodyJson({ ...movedBody(move, login.body), email: login.email });
  const record = await sealCredential(key, header, body, move.identity.sig.privateKey);
  const path = `${base(move.org)}/${encodeURIComponent(job)}/items/${encodeURIComponent(login.id)}`;
  try {
    const answer = await context.client.request('PUT', path, {
      body: { record, expected_version: login.version, ...address },
    });
    if (!isRecord(answer) || answer.state !== 'done') throw new HubError('unavailable', 200);
    return true;
  } catch (error) {
    if (error instanceof HubError && error.code === 'version_conflict') return false;
    throw error instanceof HubError ? exists(error, move) : error;
  }
}

async function run(context: RequestsContext, move: Move, login: OpenedLogin): Promise<void> {
  if (move.direction === 'to_org') {
    // the organization's first key is made before the job, as the agent tool makes it, and no job starts whose record
    // this browser cannot seal the address of for the members
    await ensureOrgKey(context, move.org);
    await orgAddresses(context.store.getState(), login.id, login.email, [move.org]);
  }
  const job = await startJob(context, move, login.id);
  if (await store(context, move, job, login)) return;
  // a renewal or another change stored a newer version meanwhile: opened and sealed again, once
  const newest = await open(context, move, login.id);
  checkRenewal(context, move, newest);
  if (!(await store(context, move, job, newest))) throw new RequestError('version_conflict');
}

/** Moves a subscription of the user to the organization (module comment). The answer names the organization's records
 *  the login was not compared with. */
export async function moveToOrg(
  context: RequestsContext,
  org: string,
  target: MoveTarget,
): Promise<readonly NotCompared[]> {
  const move = moveOf(context, org, target.provider, 'to_org');
  const login = await open(context, move, target.id);
  checkRenewal(context, move, login);
  const notCompared = target.provider === 'openai' ? await checkAccount(context, org, login) : [];
  await run(context, move, login);
  return notCompared;
}

/** Moves one of the organization's subscriptions back to the user who moved it there (module comment). */
export async function moveBack(context: RequestsContext, org: string, provider: Program, id: string): Promise<void> {
  const move = moveOf(context, org, provider, 'to_user');
  const login = await open(context, move, id);
  checkRenewal(context, move, login);
  await run(context, move, login);
}
