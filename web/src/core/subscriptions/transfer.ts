// Moving a subscription between a person and an organization without a new login, for both agent programs (ADR-1892
// section 4, ADR-1882 as amended on 2026-12-25; the twin of `agent-platform subscriptions transfer`, one subscription
// at a time):
//
// - `moveToOrg`: a further subscription of the user of either program, or its primary login of the second program, moves
//   to an organization the user is an active admin of. `moveBack`: one of the organization's subscriptions the user
//   moved there moves back to the user (the hub refuses any other one, `not_moved_by_you`).
// - The browser opens the record with its present owner's key before anything is sent - a record that does not open
//   starts no job -, records the job (`POST /v1/orgs/{org}/subscription-transfers`), seals the record for the new owner
//   under its newest epoch with the same ID and the next version and stores it (`PUT .../items/{id}`). The hub moves no
//   key and sees no body; there is never a second copy of a login. The sealed body names whom the record serves at its
//   new owner (`servedBy`).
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
import { ensureOrgKey, orgKeys } from '../credentials/orgkeys';
import { currentKey, fetchRecord, openRecord, ownKeys } from '../credentials/records';
import {
  fetchSubscription,
  isUse,
  KIND,
  mirrorOfUse,
  openSubscription,
  type Program,
} from '../credentials/subscriptions';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { RequestError, type RequestsContext, requestErrorCode } from '../requests/client';
import { PROGRAM_KIND } from './addresses';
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
}

/** What moves to an organization: a subscription by its ID; the second program's without one is the user's primary
 *  login. */
export type MoveTarget =
  { readonly program: Program; readonly id: string } | { readonly program: 'openai'; readonly id?: undefined };

interface Move {
  readonly org: string;
  readonly program: Program;
  readonly direction: Direction;
  readonly userId: string;
  readonly identity: Identity;
}

const kindOf = (move: Move): string => (move.program === 'openai' ? PROGRAM_KIND : KIND);

const base = (org: string): string => `/v1/orgs/${encodeURIComponent(org)}/subscription-transfers`;

function moveOf(context: RequestsContext, org: string, program: Program, direction: Direction): Move {
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) throw new RequestError('unauthorized');
  return { org, program, direction, userId, identity };
}

/** The user's own primary login of the second program (`program_missing` without one). */
async function openOwnProgram(context: RequestsContext, move: Move): Promise<OpenedLogin> {
  const record = await fetchRecord(context, PROGRAM_KIND);
  if (record === null) throw new RequestError('program_missing');
  const found = await openRecord(context, PROGRAM_KIND, record, await ownKeys(context, move.userId, move.identity));
  return {
    id: found.header.id as string,
    version: found.header.version as number,
    body: { ...(found.body as Record<string, unknown>) },
  };
}

/** Opens the record `id` at its present owner (module comment). */
async function open(context: RequestsContext, move: Move, id: string): Promise<OpenedLogin> {
  const toOrg = move.direction === 'to_org';
  const answer = await fetchSubscription(context, id);
  if (answer === null) throw new RequestError('not_found');
  const keys = toOrg ? await ownKeys(context, move.userId, move.identity) : await orgKeys(context, move.org);
  const found = await openSubscription(context, id, answer, keys, toOrg ? undefined : move.org);
  if (found.kind !== kindOf(move)) throw new RequestError('header_invalid');
  return { id, version: found.header.version as number, body: { ...found.body } };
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
  const ours = accountOf(login.body);
  if (ours.email === null) return [];
  const answer = await context.client.request('GET', `/v1/orgs/${encodeURIComponent(org)}/subscriptions`);
  const rows = programRows(isRecord(answer) ? answer.program_records : null);
  if (rows.length === 0) return [];
  const keys = await orgKeys(context, org);
  const notCompared: NotCompared[] = [];
  for (const row of rows) {
    let theirs;
    try {
      theirs = accountOf((await openProgramRecord(context, org, row.record, keys)).body);
    } catch (error) {
      notCompared.push({ id: row.id, code: requestErrorCode(error) });
      continue;
    }
    if (sameAccount(ours, theirs)) throw new RequestError('same_account');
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
 *  an organization while further ones are switched off, a person at a hub from before 2026-12-27. */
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

/** Whether the hub refused the field `use` of a request. */
function namesUse(error: HubError): boolean {
  const { pointers } = detailOf(error);
  return error.code === 'request_invalid' && Array.isArray(pointers) && pointers.includes('/use');
}

/** The body a moved record holds at its new owner (ADR-1882, amendment of 2026-12-27; `_seal_use` of
 *  `agent_platform.orgsubs`). At the organization a record of the first program without a use names the organization,
 *  because a runner from before that change refuses one that names none; every runner opens an organization's record of
 *  the second program without one. Back at the user a use that names this organization alone ends, for both programs:
 *  it is the organization's own, and a person's record serves others only by the person's choice. */
function servedBy(move: Move, body: OpenedLogin['body']): OpenedLogin['body'] {
  if (move.direction === 'to_org') {
    if (move.program !== 'claude' || body.use !== undefined) return body;
    return { ...body, use: { pool: false, orgs: [move.org] } };
  }
  const { use, ...rest } = body;
  const own = isUse(use) && !use.pool && use.orgs.length === 1 && use.orgs[0] === move.org;
  return own ? rest : body;
}

/** Seals the opened record for its new owner and stores it as the job's item; false when a newer version is stored. */
async function store(context: RequestsContext, move: Move, job: string, login: OpenedLogin): Promise<boolean> {
  const body = servedBy(move, login.body);
  const { epoch, key } = await targetKey(context, move);
  const header = newHeader({
    id: login.id,
    owner: move.direction === 'to_org' ? move.org : move.userId,
    kind: kindOf(move),
    version: login.version + 1,
    epoch,
    author: move.userId,
    ts: formatTime(context.now()),
  });
  const record = await sealCredential(key, header, bodyJson(body), move.identity.sig.privateKey);
  const path = `${base(move.org)}/${encodeURIComponent(job)}/items/${encodeURIComponent(login.id)}`;
  const item = { record, expected_version: login.version };
  // the mirror of the sealed use, as every write of a record sends it
  const use = mirrorOfUse(body, move.direction === 'to_org' ? move.org : undefined);
  const put = (sent: unknown): Promise<unknown> => context.client.request('PUT', path, { body: sent });
  try {
    const answer = await put({ ...item, ...use }).catch((error: unknown) => {
      // a hub from before 2026-12-27 knows no `use` here
      if (use.use !== undefined && error instanceof HubError && namesUse(error)) return put(item);
      throw error;
    });
    if (!isRecord(answer) || answer.state !== 'done') throw new HubError('unavailable', 200);
    return true;
  } catch (error) {
    if (error instanceof HubError && error.code === 'version_conflict') return false;
    throw error instanceof HubError ? exists(error, move) : error;
  }
}

/** Opens what moves, where it lies now: again after a newer version was stored. */
type Open = () => Promise<OpenedLogin>;

async function run(context: RequestsContext, move: Move, login: OpenedLogin, open: Open): Promise<void> {
  // the organization's first key is made before the job, as the agent tool makes it
  if (move.direction === 'to_org') await ensureOrgKey(context, move.org);
  const job = await startJob(context, move, login.id);
  if (await store(context, move, job, login)) return;
  // a renewal or another change stored a newer version meanwhile: opened and sealed again, once
  const newest = await open();
  if (newest.id !== login.id) throw new RequestError('program_missing');
  checkRenewal(context, move, newest);
  if (!(await store(context, move, job, newest))) throw new RequestError('version_conflict');
}

/** Moves a further subscription of the user (`id`, of either program), or without an `id` the user's own primary login of
 *  the second program, to the organization (module comment). The answer names the organization's records the login was
 *  not compared with. */
export async function moveToOrg(
  context: RequestsContext,
  org: string,
  target: MoveTarget,
): Promise<readonly NotCompared[]> {
  const move = moveOf(context, org, target.program, 'to_org');
  const { id } = target;
  const present: Open = () => (id === undefined ? openOwnProgram(context, move) : open(context, move, id));
  const login = await present();
  checkRenewal(context, move, login);
  const notCompared = target.program === 'openai' ? await checkAccount(context, org, login) : [];
  await run(context, move, login, present);
  return notCompared;
}

/** Moves one of the organization's subscriptions back to the user who moved it there (module comment). */
export async function moveBack(context: RequestsContext, org: string, program: Program, id: string): Promise<void> {
  const move = moveOf(context, org, program, 'to_user');
  const present: Open = () => open(context, move, id);
  const login = await present();
  checkRenewal(context, move, login);
  await run(context, move, login, present);
}
