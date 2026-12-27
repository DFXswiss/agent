// Moving a subscription between a person and an organization without a new login, for both agent programs (ADR-1892
// section 4, ADR-1882 as amended on 2026-12-25; the twin of `agent-platform subscriptions transfer`, one subscription
// at a time):
//
// - `moveToOrg`: a further subscription of the first program of the user, or its own login of the second program, moves
//   to an organization the user is an active admin of. `moveBack`: one of the organization's subscriptions the user
//   moved there moves back to the user (the hub refuses any other one, `not_moved_by_you`).
// - The browser opens the record with its present owner's key before anything is sent - a record that does not open
//   starts no job -, records the job (`POST /v1/orgs/{org}/subscription-transfers`), seals the record for the new owner
//   under its newest epoch with the same ID and the next version and stores it (`PUT .../items/{id}`). The hub moves no
//   key and sees no body; there is never a second copy of a login.
// - The same write stores the account's address for the new owner and for the members of the organizations that may see
//   the record there (ADR-1892 section 6e, `addressFields`). A record from before whose address nobody can name does not move: `address_required`,
//   before any job is started.
// - A login of the second program whose access token is renewed within the next minutes does not move (`renewal_due`):
//   the provider rotates the refresh token with every renewal, and one written to the former owner after the move would
//   leave the moved record with a dead one. A newer version stored before the write is opened and sealed again, once.
// - One account, one record: a login of the second program whose account the organization already holds is refused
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
import { ADDRESS_REQUIRED, addressFields, bodyEmail, orgAddresses, ownOrgs } from '../credentials/address';
import { ensureOrgKey, orgKeys } from '../credentials/orgkeys';
import { currentKey, fetchRecord, openRecord, ownKeys } from '../credentials/records';
import { fetchSubscription, KIND, openSubscription, type Program } from '../credentials/subscriptions';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { RequestError, type RequestsContext, requestErrorCode } from '../requests/client';
import { type EpochKey, PROGRAM_KIND, readStoredAddress } from './addresses';
import { accountOf, type NotCompared, programRows, sameAccount } from './orgmanage';
import { openProgramRecord } from './orgs';
import { detailOf, moveBackRefusal, refusalOf } from './refusals';

/** How long before its access token expires the elected device renews a login (`agent_runner.quota.renewal`), and the
 *  time a move must finish in beside it (`RENEW_BEFORE_S` and `MOVE_MARGIN_S` of `agent_platform.orgsubs`). */
export const RENEW_BEFORE_MS = 1_800_000;
export const MOVE_MARGIN_MS = 900_000;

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
  readonly program: Program;
  readonly direction: Direction;
  readonly userId: string;
  readonly identity: Identity;
}

const base = (org: string): string => `/v1/orgs/${encodeURIComponent(org)}/subscription-transfers`;

function moveOf(context: RequestsContext, org: string, program: Program, direction: Direction): Move {
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) throw new RequestError('unauthorized');
  return { org, program, direction, userId, identity };
}

const kindOf = (move: Move): string => (move.program === 'openai' ? PROGRAM_KIND : KIND);

/** The opened record with the address of its account (`address_required` when nobody can name it). */
async function withAddress(
  context: RequestsContext,
  move: Move,
  found: Omit<OpenedLogin, 'email'>,
  keys: readonly EpochKey[],
): Promise<OpenedLogin> {
  const present = move.direction === 'to_org' ? { owner: move.userId } : { owner: move.org, org: move.org };
  const email =
    bodyEmail(kindOf(move), found.body) ??
    (await readStoredAddress(context, { id: found.id, version: found.version, ...present }, keys));
  if (email === null) throw new RequestError(ADDRESS_REQUIRED);
  return { ...found, email };
}

/** The user's own login of the second program (`program_missing` without one). */
async function openOwnProgram(context: RequestsContext, move: Move): Promise<OpenedLogin> {
  const record = await fetchRecord(context, PROGRAM_KIND);
  if (record === null) throw new RequestError('program_missing');
  const keys = await ownKeys(context, move.userId, move.identity);
  const found = await openRecord(context, PROGRAM_KIND, record, keys);
  const login = {
    id: found.header.id as string,
    version: found.header.version as number,
    body: { ...(found.body as Record<string, unknown>) },
  };
  return withAddress(context, move, login, keys);
}

/** Opens the record `id` at its present owner (module comment). */
async function open(context: RequestsContext, move: Move, id: string): Promise<OpenedLogin> {
  const toOrg = move.direction === 'to_org';
  if (toOrg && move.program === 'openai') {
    const found = await openOwnProgram(context, move);
    if (found.id !== id) throw new RequestError('program_missing');
    return found;
  }
  const answer = await fetchSubscription(context, id);
  if (answer === null) throw new RequestError('not_found');
  const keys = toOrg ? await ownKeys(context, move.userId, move.identity) : await orgKeys(context, move.org);
  const found =
    move.program === 'openai'
      ? await openProgramRecord(context, move.org, isRecord(answer) ? answer.record : null, keys)
      : await openSubscription(context, id, answer, keys, toOrg ? undefined : move.org);
  if (found.header.id !== id) throw new RequestError('header_invalid');
  const login = { id, version: found.header.version as number, body: { ...found.body } };
  return withAddress(context, move, login, keys);
}

/** `renewal_due` for a login of the second program that is renewed within the next minutes (module comment). */
function checkRenewal(context: RequestsContext, move: Move, login: OpenedLogin): void {
  if (move.program !== 'openai' || typeof login.body.expires_at !== 'string') return;
  const expiry = Date.parse(login.body.expires_at);
  if (context.now() >= expiry - RENEW_BEFORE_MS - MOVE_MARGIN_MS) throw new RequestError('renewal_due');
}

/** `same_account` when the organization already holds a login of the account (module comment); else its records that do
 *  not open here, so were not compared. */
async function checkAccount(context: RequestsContext, org: string, login: OpenedLogin): Promise<NotCompared[]> {
  const ours = { ...accountOf(login.body), email: login.email.toLowerCase() };
  const answer = await context.client.request('GET', `/v1/orgs/${encodeURIComponent(org)}/subscriptions`);
  const rows = programRows(isRecord(answer) ? answer.program_records : null);
  if (rows.length === 0) return [];
  const keys = await orgKeys(context, org);
  const notCompared: NotCompared[] = [];
  for (const row of rows) {
    let theirs;
    try {
      theirs = (await openProgramRecord(context, org, row.record, keys)).body;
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
  const filter = move.program === 'openai' ? `program=${PROGRAM_KIND}` : 'web';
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

/** A `conflict` in the words of the direction: the new owner holds a login of the second program and takes no other -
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
    kind: kindOf(move),
    version: login.version + 1,
    epoch,
    author: move.userId,
    ts: formatTime(context.now()),
  });
  const body = bodyJson({ ...login.body, email: login.email });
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

/** Moves a further subscription of the first program (`id`), or the user's own login of the second program, to the
 *  organization (module comment). The answer names the organization's records the login was not compared with. */
export async function moveToOrg(
  context: RequestsContext,
  org: string,
  target: { readonly program: 'claude'; readonly id: string } | { readonly program: 'openai' },
): Promise<readonly NotCompared[]> {
  const move = moveOf(context, org, target.program, 'to_org');
  const login =
    target.program === 'claude' ? await open(context, move, target.id) : await openOwnProgram(context, move);
  checkRenewal(context, move, login);
  const notCompared = target.program === 'openai' ? await checkAccount(context, org, login) : [];
  await run(context, move, login);
  return notCompared;
}

/** Moves one of the organization's subscriptions back to the user who moved it there (module comment). */
export async function moveBack(context: RequestsContext, org: string, program: Program, id: string): Promise<void> {
  const move = moveOf(context, org, program, 'to_user');
  const login = await open(context, move, id);
  checkRenewal(context, move, login);
  await run(context, move, login);
}
