// Moving a subscription between a person and an organization without a new login, for both providers (ADR-1892
// section 4, ADR-1882 as amended on 2026-12-25 and 2026-12-27; the twin of `agent-platform subscriptions transfer`, one
// subscription at a time):
//
// - `moveToOrg`: a subscription of the user of either provider, the one of the own sessions too, moves
//   to an organization the user is an active admin of. `moveBack`: one of the organization's subscriptions the user
//   moved there moves back to the user (the hub refuses any other one, `not_moved_by_you`).
// - The browser opens the record with its present owner's key before anything is sent - a record that does not open
//   starts no job -, records the job (`POST /v1/orgs/{org}/subscription-transfers`), seals the record for the new owner
//   under its newest epoch with the same ID and the next version and stores it (`PUT .../items/{id}`). The hub moves no
//   key and sees no body; there is never a second copy of a login. The sealed body names whom the record serves at its
//   new owner (`servedBy`), and on the way back the item says whether it holds words of its owner (`OWN_FIELDS`).
// - The same write stores the account's address for the new owner and for the members of the organizations that may see
//   the record there (ADR-1892 section 6e, `addressFields`). A record from before whose address nobody can name does
//   not move: `address_required`, before any job is started. Nor does one that holds more than this client writes, such
//   as an own mailbox with further settings (`wholeRefusal`).
// - A login that holds a refresh token and whose access token is renewed within the next minutes does not move
//   (`renewal_due`), of either provider: the provider rotates the refresh token with every renewal, and one written to
//   the former owner after the move would leave the moved record with a dead one. A newer version stored before
//   the write is opened and sealed again, once.
// - One account, one record: a login of either provider whose account the organization already holds is refused before
//   any job (`same_account`), since both would share one quota, and compared again before a second write. The
//   organization's records of the provider that do not open here cannot be compared, nor two logins of which one names
//   no address: the move goes on and names them (`NotCompared`).
// - A move whose answer was lost, or that ended before its write, leaves the job's item pending. The same move started
//   again finds it (`409 conflict` `duplicate` with its `transfer_id`) and goes on with exactly that job when the user
//   started it in the same direction; any other pending move is `transfer_pending`.
// - The write replaces only the record that was opened, by its signature. A hub that does not compare it stores nothing
//   and the move ends `signature_hub_outdated` (`newer.ts`). A second write goes only over a continuation of the login
//   that was opened first (`replaced.ts`), else the move ends `subscription_replaced`.
import { newHeader, sealCredential } from '../crypto/credential';
import { uuid7 } from '../encoding/ids';
import { bodyJson } from '../encoding/json';
import type { Identity } from '../crypto/keys';
import type { Secret } from '../crypto/secret';
import { ADDRESS_REQUIRED, addressFields, orgAddresses, ownOrgs } from '../credentials/address';
import { ensureOrgKey, orgKeys } from '../credentials/orgkeys';
import { currentKey, fetchRecord, ownKeys, wholeRefusal } from '../credentials/records';
import {
  emailOf,
  fetchSubscription,
  isUse,
  kindOfProvider,
  lacksOwnWords,
  mirrorOfUse,
  openSubscription,
  type Program,
} from '../credentials/subscriptions';
import { hasWords, isUseOf, orgsOf, servesOwn, soleUse } from '../credentials/use';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { RequestError, type RequestsContext, requestErrorCode } from '../requests/client';
import { readStoredAddress } from './addresses';
import { putKnown } from './newer';
import { orgList } from './onelist';
import { accountOf, type NotCompared, orgRows, sameAccount } from './orgmanage';
import { detailOf, moveBackRefusal, refusalOf } from './refusals';
import { checkContinues, type Held, heldOf, signedAt } from './replaced';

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
  /** The signature of the record that was opened: the move replaces that one alone. */
  readonly sig: string;
  /** When it was signed: the move signs no earlier (`signedAt`). */
  readonly ts: string;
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
  // the move writes the body again, and only one of the contract is written
  const refusal = wholeRefusal(kindOfProvider(found.provider), found.body);
  if (refusal !== null) throw new RequestError(refusal);
  const version = found.header.version as number;
  const present = toOrg ? { owner: move.userId } : { owner: move.org, org: move.org };
  const email =
    emailOf(found.provider, found.body) ?? (await readStoredAddress(context, { id, version, ...present }, keys));
  if (email === null) throw new RequestError(ADDRESS_REQUIRED);
  const { sig } = (answer as { record: { sig: string } }).record; // checked when the record was opened
  return { id, version, sig, ts: found.header.ts as string, body: { ...found.body }, email };
}

/** `renewal_due` for a login that is renewed within the next minutes (module comment). */
function checkRenewal(context: RequestsContext, login: OpenedLogin): void {
  if (typeof login.body.refresh_token !== 'string' || typeof login.body.expires_at !== 'string') return;
  const expiry = Date.parse(login.body.expires_at);
  if (context.now() >= expiry - RENEW_BEFORE_MS - MOVE_MARGIN_MS) throw new RequestError('renewal_due');
}

/** `same_account` when the organization already holds a login of the account (module comment); else its records of the
 *  provider that were not compared. A record that holds no login, on either side, has no account to compare. */
async function checkAccount(context: RequestsContext, move: Move, login: OpenedLogin): Promise<NotCompared[]> {
  if (login.body.token === undefined) return [];
  const { org, provider } = move;
  const ours = { ...accountOf(login.body, provider), email: login.email.toLowerCase() };
  const answer = await orgList(context, org);
  const rows = isRecord(answer) ? orgRows(answer).filter((row) => row.provider === provider) : [];
  if (rows.length === 0) return [];
  const keys = await orgKeys(context, org);
  const notCompared: NotCompared[] = [];
  for (const row of rows) {
    let opened;
    try {
      opened = await openSubscription(context, row.id, { owner_id: org, record: row.record }, keys, org);
    } catch (error) {
      notCompared.push({ id: row.id, provider, code: requestErrorCode(error) });
      continue;
    }
    if (opened.body.token === undefined) continue;
    const theirs = accountOf(opened.body, provider);
    if (theirs.email === null) notCompared.push({ id: row.id, provider, code: 'no_address' });
    else if (sameAccount(ours, theirs)) throw new RequestError('same_account');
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
  const filter = move.provider === 'openai' ? `program=${kindOfProvider(move.provider)}` : 'web';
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

/** Whether a runner from before the one treatment of both providers takes a record of `provider` differently: it refuses
 *  an organization's one that names no use, and takes a user's one with words of its owner for a further one. */
const olderRunnersDiffer = (provider: Program): boolean => provider === 'claude';

/** The body a moved record holds at its new owner (ADR-1882, amendment of 2026-12-27; `_seal_use` of
 *  `agent_platform.orgsubs`). At the organization a record of the first provider without a use names the organization,
 *  because a runner from before that change refuses one that names none; every runner opens an organization's record of
 *  the second provider without one. The use for the user's own sessions ends there: no session of the organization is
 *  one. A use that named nothing else names the organization, else the record would serve nobody there. Back at the user
 *  a use that names this organization alone ends, for both: it is the organization's own, and a person's record serves
 *  others only by the person's choice. Beside the own sessions, which a client from before left in the use on the way to
 *  the organization, it ends as well, and they stay. One with a name or a note then holds the permission for the own
 *  sessions in its place, without which a runner may refuse it as the user's login - but not one that stays a further
 *  one (`staysFurther`): the next name of it would release it to the own sessions. `further` marks that one: its item
 *  names no use, so the hub keeps it a further one whatever changed there since it was asked. */
async function servedBy(
  context: RequestsContext,
  move: Move,
  body: OpenedLogin['body'],
): Promise<{ readonly body: OpenedLogin['body']; readonly further: boolean }> {
  const { use, ...rest } = body;
  // of a use that names the own sessions the places beside them
  const named = isUse(use) && servesOwn(use, move.userId);
  const others = named ? { pool: use.pool, orgs: orgsOf(use, move.userId) } : null;
  const org = soleUse(move.org);
  if (move.direction === 'to_org') {
    if (others !== null) {
      const kept = others.pool || others.orgs.length > 0 ? others : org;
      return { body: { ...body, use: kept }, further: false };
    }
    const unnamed = olderRunnersDiffer(move.provider) && use === undefined;
    return { body: unnamed ? { ...body, use: org } : body, further: false };
  }
  if (use !== undefined && !isUseOf(others ?? use, move.org)) return { body, further: false };
  const own = { ...rest, use: soleUse(move.userId) };
  if (others !== null) return { body: own, further: false };
  if (!hasWords(rest)) return { body: rest, further: false };
  if (await staysFurther(context, move.provider)) return { body: rest, further: true };
  return { body: own, further: false };
}

/** Whether a record with a name or a note that comes back to the user is a further one there (`orgowned.put_item` of the
 *  hub): beside the user's primary record of the provider, also one no list names yet, and for the first provider while
 *  a device of the user would misread it as a further one. */
async function staysFurther(context: RequestsContext, provider: Program): Promise<boolean> {
  if ((await fetchRecord(context, kindOfProvider(provider))) !== null) return true;
  return olderRunnersDiffer(provider) && lacksOwnWords(context);
}

/** The fields with which a runner without `subscriptions.own_words` takes a primary record of the first provider for a
 *  further one (`OWN_FIELDS` of `agent_platform.orgsubs`); the hub cannot read whether a sealed body holds one. */
const OWN_FIELDS: readonly string[] = ['name', 'note', 'use'];

/** What the hub says of a stored item (`Moved`). */
type Stored = Pick<Moved, 'noOwnLogin'>;

/** Seals the opened record for its new owner and stores it as the job's item, only over the record that was opened
 *  (`putKnown`); null when another one is stored. */
async function store(context: RequestsContext, move: Move, job: string, login: OpenedLogin): Promise<Stored | null> {
  const served = await servedBy(context, move, login.body);
  const body: Record<string, unknown> = { ...served.body, email: login.email };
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
    ts: signedAt(kindOfProvider(move.provider), context.now(), login.ts),
  });
  const record = await sealCredential(key, header, bodyJson(body), move.identity.sig.privateKey);
  const path = `${base(move.org)}/${encodeURIComponent(job)}/items/${encodeURIComponent(login.id)}`;
  const item = { record, expected_version: login.version, expected_sig: login.sig, ...address };
  // the mirror of the sealed use, as every write of a record sends it; one that comes back set to measure only names
  // none, so it stays a further one: with the empty use the hub would make it the login of the own sessions, which its
  // sealed use refuses. So does one sealed as a further one without the permission (`servedBy`). One that serves the
  // user's own sessions alone names the empty one: it may become their login
  const measured = !toOrg && isUse(body.use) && !body.use.pool && body.use.orgs.length === 0;
  const mirrored = !toOrg && isUseOf(body.use, move.userId) ? {} : body;
  const use = measured || served.further ? {} : mirrorOfUse(mirrored, toOrg ? move.org : undefined);
  const words = toOrg ? {} : { own_words: OWN_FIELDS.some((field) => field in body) };
  try {
    // a hub from before 2026-12-29 knows no `own_words`
    const answer = await putKnown(context, path, { ...item, ...use, ...words }, ['own_words']);
    if (!isRecord(answer) || answer.state !== 'done') throw new HubError('unavailable', 200);
    return { noOwnLogin: answer.own_sessions === false };
  } catch (error) {
    if (error instanceof HubError && error.code === 'version_conflict') return null;
    throw error instanceof HubError ? exists(error, move) : error;
  }
}

/** The opened login as `replaced.ts` compares it. */
const held = (move: Move, { version, sig, body }: OpenedLogin): Promise<Held> =>
  heldOf({ kind: kindOfProvider(move.provider), version, sig }, body);

/** The move of an opened login. `before`: the records it was not compared with; a second write is compared again. */
async function run(
  context: RequestsContext,
  move: Move,
  login: OpenedLogin,
  before: readonly NotCompared[],
): Promise<Moved> {
  if (move.direction === 'to_org') {
    // the organization's first key is made before the job, as the agent tool makes it, and no job starts whose record
    // this browser cannot seal the address of for the members
    await ensureOrgKey(context, move.org);
    await orgAddresses(context.store.getState(), login.id, login.email, [move.org]);
  }
  const job = await startJob(context, move, login.id);
  const stored = await store(context, move, job, login);
  if (stored !== null) return { notCompared: before, ...stored };
  // a renewal or another change stored a newer version meanwhile: opened and sealed again, once
  const newest = await open(context, move, login.id);
  checkContinues(await held(move, login), await held(move, newest));
  checkRenewal(context, newest);
  const notCompared = move.direction === 'to_org' ? await checkAccount(context, move, newest) : [];
  const again = await store(context, move, job, newest);
  if (again === null) throw new RequestError('version_conflict');
  return { notCompared, ...again };
}

/** What a finished move leaves to say. */
export interface Moved {
  /** The organization's records of the provider the login was not compared with. */
  readonly notCompared: readonly NotCompared[];
  /** It came back and the user's own sessions have no login of its provider: it serves others, or it has a name or a
   *  note and a device of the user runs an older runner. */
  readonly noOwnLogin: boolean;
}

/** Moves a subscription of the user to the organization (module comment). */
export async function moveToOrg(context: RequestsContext, org: string, target: MoveTarget): Promise<Moved> {
  const move = moveOf(context, org, target.provider, 'to_org');
  const login = await open(context, move, target.id);
  checkRenewal(context, login);
  return run(context, move, login, await checkAccount(context, move, login));
}

/** Moves one of the organization's subscriptions back to the user who moved it there (module comment). The hub compares
 *  the accounts of a person's subscriptions (`account_ref`), so nothing is left uncompared here. */
export async function moveBack(context: RequestsContext, org: string, provider: Program, id: string): Promise<Moved> {
  const move = moveOf(context, org, provider, 'to_user');
  const login = await open(context, move, id);
  checkRenewal(context, login);
  return run(context, move, login, []);
}
