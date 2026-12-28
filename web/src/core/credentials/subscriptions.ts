// The subscriptions of both providers logged in centrally (KOR-69, ADR-090, rules E-30 and E-31; 03-api.md section
// 4.8; PR-3381; twin of `agent_platform.subscriptions`).
//
// - `loadSubscriptions`: the one list of both providers (`ownList` of `core/subscriptions/onelist.ts`: metadata and the
//   newest reading), then every record (`GET /v1/subscriptions/{id}`), checked like every own record: the answer names
//   the user, the header the record, the user and one of the two kinds; the author is the user or a device the verified
//   logs entitle to the user's `CK`; signature, the user's `CK` of the record's epoch, a body of its kind's contract
//   (`contracts/credentials/claude_subscription.json`, `openai_subscription.json`). Only label, note, address, status,
//   use and the reading leave this module – never the token. Every record is equal:
//   whether it serves the user's own sessions is one of its uses (`ownSessions`, ADR-1882, owner decision of
//   2026-12-27); a record that does not open is `unverifiable` with its code - or `unchecked` when only its author is
//   unknown while a log of the user's orgs, or the platform log one of them needs, is missing (no verdict yet, ADR-082
//   section 9.14), or when the hub does not answer the read of that one record. Each row is handed on as soon as it is
//   read. Most room first, unknown last.
// - `subscriptionDevices`: the devices that may run the login of a subscription – those of `connectDevices`
//   (a fresh organization gets a device first) the hub says can serve it (`can`), in its order, its preferred one
//   preselected (E-58). `loginDevices`: the same with the cause when none can (`noDeviceCause`: `login_cli_missing`
//   when a device announced that its login program is missing, `device_outdated` when no device can run it), for
//   the login of the settings and the flows of "My subscriptions". A login that names no record (the settings, both
//   programs: `plainLoginDevices`, `plainProgramLoginDevices`) goes only to a device that keeps what the record holds
//   (`OWN_RECORDS`) while an older one would drop something of it, the record written anew (`loginLoses`).
// - The owner's order of 2026-12-27: both programs log in alike. Every function of a login takes the program
//   (`LoginInput.program`, `subscriptionDevices(context, program)`); `PURPOSES` names each one's capabilities. Of
//   neither is a record written before its login: the login names what the record holds, its device stores it once the
//   login is done, and its use is set after that (`setSubscriptionUse`).
// - `startSubscriptionLogin`: `claude.login` or `program.login` with `subscription_id` (a new UUIDv7 for
//   `newSubscriptionId`), `name`, `note` and, automatic only, `email`, `account` and `mailbox`; the rest of the flow is
//   the relay of `login.ts` (`sendCode`, `loginProgress`). A login that fails or is given up leaves nothing behind,
//   and a new attempt names the same ID. An own record is logged in by its ID like every other; only a device whose
//   program is older (no `OWN_RECORDS`) refuses that for the record the forms without an ID mean, so there it is logged
//   in without its ID while it holds nothing such a form would lose (`plainLogin`).
// - `changeSubscription`: an own subscription of either provider opened, changed and sealed again under the newest own
//   `CK` (version + 1, author the user), `PUT /v1/subscriptions/{id}` with the mirror of its sealed use
//   (`mirrorOfUse`); one retry after a concurrent write. The second provider's one a form without an ID means is
//   written by its kind (`PUT /v1/me/credentials/{kind}`), which every hub takes, as long as the edit is not about the
//   use, which that route does not know; it says there when the edit left the login alone (`same_login`), so a new name
//   or note never counts as a new login. `labelSubscription`, `logoutSubscription` (drops the token)
//   and `setSubscriptionUse` (only what the person changed, onto the use the record holds then) build on it.
//   The owner's sealed consent to the own sessions (`own_sessions`) stays through every one of them (`keepOwn`).
// - No record is stored without its account's address (ADR-1892 section 6e, `address.ts`) and none is created here: a
//   new one is stored by the device that ran its complete login, with the address the account itself names, never a
//   typed one. A new use brings the address sealed for the organizations it is released to; a changed login that is
//   written by its kind (a logout) brings the account's address again, because the hub takes it for a new login; every
//   other change keeps the stored ones. Without an address, or without the key of such an organization, nothing is sent
//   (`address_required`, `address_key_missing`). A record from before whose body names none is written with the stored
//   one; one without any is in no list (`holdsNone`).
// - `removeSubscription`: `DELETE /v1/subscriptions/{id}` (`404` counts as done; the user's own login of the second
//   provider is refused at a hub that cannot remove it by its ID, `removeById`).
// - KOR-73 (ADR-100): a subscription may hold its own `mailbox` (the body of `credentials/mailbox.json`,
//   sealed like the rest; only its address leaves this module). A device that announced `subscriptions.parallel`
//   (`subscriptionDevices().parallel`) gets the new path: the login of a stored record is automatic with its own
//   mailbox, one of a new subscription may carry the data of a new account (`account`) and its own mailbox (`mailbox`,
//   sealed to the device with the request: the device signs in with it and stores it with the login; it is never kept
//   or logged here), and each is posted with the subscription as its `slot`, so several logins run side by side
//   (`addSubscriptions`: one login per entry, all at once, each with its own outcome). The organizations a new one is
//   for are set once its login is done, by `setSubscriptionUse`. Every login root to such a device says
//   `extended: true` (this client reads `verify`, `reason` and the new stages). `setSubscriptionMailbox` sets or
//   removes the mailbox of an existing one. A login that needs the new path (own mailbox, registration) is refused for
//   an older device (`no_device_available`); otherwise the single login of KOR-69 stays (no slot).
// - ADR-106 (section 3a): an automatic login on a parallel device that can also show its screen
//   (`subscriptionDevices().screen`) says `vnc: true`, so the person can take a waiting check for humans over.
// - ADR-1892: an active admin manages the organization's subscriptions like its own. `openSubscription`,
//   `changeSubscription` and `setSubscriptionMailbox` take the organization (`org`): opened and sealed with its key
//   (`orgkeys.ts`), the user the author; `orgLoginDevices` names the devices that hold its key and
//   `startSubscriptionLogin` with `org` sends the login that names the organization (`owner`, `org_id`), whose
//   check for humans the admin answers with its own identity like an own one (`login.ts`).
import { uuid7 } from '../encoding/ids';
import { bodyJson, parseJson } from '../encoding/json';
import { formatTime } from '../encoding/time';
import { newHeader, openCredential, sealCredential, verifyCredential } from '../crypto/credential';
import type { Fields } from '../crypto/fields';
import type { Identity } from '../crypto/keys';
import {
  isOwnMailbox,
  isProgramSubscriptionBody,
  listOwnKeys,
  loginLoses,
  losesWithoutId,
  type OwnKey,
  ownKeys,
  sealingKey,
} from './records';
import { type OrgKey, orgAuthorKey, orgDeviceKeys, orgKeys } from './orgkeys';
import { isSubscriptionRecord } from './subscription-body';
import { MAX_ORGS, type SubscriptionUse } from './use';
import { authorKey, connectDevices, type DeviceChoice } from '../github/connection';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { type Consent, isLabel } from '../requests/bodies';
import {
  type Capability,
  devicesFor,
  eligibleDevices,
  type PreparedRequest,
  prepareRequest,
  requestErrorCode,
  RequestError,
  type RequestsContext,
  submitRequest,
} from '../requests/client';
import { logsIncomplete } from '../store/slices/orgs';
import type { TasksContext } from '../tasks/pull';
import { meOrgs } from '../account/session';
import {
  addressEntries,
  holdsNone,
  PROGRAM_KIND,
  programEmail,
  readStoredAddress,
  storedAddress,
} from '../subscriptions/addresses';
import { type SubscriptionKind, SUBSCRIPTIONS } from '../subscriptions/kinds';
import {
  NEED_LOADING,
  type NeedFound,
  needIn,
  ownList,
  readById,
  removeById,
  writeSecond,
} from '../subscriptions/onelist';
import { refusalOf } from '../subscriptions/refusals';
import { type Failure, failureOf, inTurn, need as listedNeed, RECORD_READS } from '../subscriptions/subscriptions';
import { ADDRESS_REQUIRED, addressFields, orgAddresses, ownOrgs } from './address';
import { type LoginMode, startLogin, startProgramLogin } from './login';

export { MAX_ORGS, type SubscriptionUse };
export const KIND = 'claude_subscription';
/** A device that runs the login of a subscription (`can`, which the hub computes from `subscriptions`). */
export const LOGIN: Capability = 'subscription_login';
/** A device that runs logins side by side, each with the subscription's own mailbox (KOR-73, ADR-100). */
export const PARALLEL: Capability = 'subscription_parallel';
/** A device that can offer the screen of such a login while its check for humans waits (ADR-106 section 3a). */
export const SCREEN: Capability = 'subscription_screen';
export { isSubscriptionRecord };
/** The second agent program's subscription login (`program.login`): a device whose runner announced `login.program` -
 *  it handles the kind and the program's login command is there (`agent_hub.requests.purposes`). */
export const PROGRAM_LOGIN: Capability = 'program_login';
/** ... with the options of `PARALLEL` (`login.program_options`). */
export const PROGRAM_PARALLEL: Capability = 'program_parallel';
/** ... with the screen of `SCREEN`. */
export const PROGRAM_SCREEN: Capability = 'program_screen';
/** Where the user revokes a token at the provider (the platform cannot). */
export const REVOKE_URL = 'https://claude.ai/settings';
const CONCURRENT = new Set(['version_conflict', 'epoch_stale']);
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;


/** The subscription's own mailbox (`contracts/credentials/mailbox.json`, KOR-73). */
export interface Mailbox {
  readonly imap_host: string;
  readonly imap_port: number;
  readonly imap_user: string;
  readonly imap_password: string;
  readonly email: string;
}

export const isMailbox = (value: unknown): value is Mailbox => isOwnMailbox(value);

/** `login_needed`: the hub's need of the record asks its owner (a blocker; never "not readable", 2026-12-01).
 *  `unchecked`: no verdict yet - an author the logs do not name while a log of the user's orgs, or the platform log one
 *  of them needs, is missing; or a record that could not be read. */
export type SubscriptionStatus = 'logged_in' | 'not_logged_in' | 'login_needed' | 'unverifiable' | 'unchecked';

export interface SubscriptionReading {
  readonly measuredAt: string;
  readonly deviceId: string;
  readonly unreadable: boolean;
  readonly weekPercent: number | null;
  readonly weekResetsAt: string | null;
  readonly windowPercent: number | null;
  readonly windowResetsAt: string | null;
}

export interface Subscription {
  readonly id: string;
  /** Null when the hub names a provider this version does not know (`listedProvider`); never of a record that opened. */
  readonly provider: Program | null;
  /** It serves its owner's own sessions (a use, `use.own`); several may. Never true for an organization's. */
  readonly ownSessions: boolean;
  /** An older device may log it in without its ID (`loginIsPlain`). */
  readonly plainLogin: boolean;
  readonly status: SubscriptionStatus;
  /** The crypto or form code of an `unverifiable` record, or why an `unchecked` one has no verdict. */
  readonly code: string | null;
  /** Why what a login needs is not known although its record opened: `NEED_LOADING` until an older hub's figures are
   *  there, else their code. Only the verdict is missing (`unchecked`, `code` null), or it is the one shown before the
   *  list was read again (`keptNeed`); absent for every other one. */
  readonly needCode?: string;
  /** The version of the record whose need an older hub names in its figures alone; absent for every other one. */
  readonly needVersion?: number;
  readonly name: string | null;
  readonly note: string | null;
  readonly email: string | null;
  /** Which other sessions may use it; `null` for an unverifiable one and an organization's. */
  readonly use: SubscriptionUse | null;
  readonly reading: SubscriptionReading | null;
  /** Why its newest measurement failed, also beside a reading (`failureOf`). */
  readonly failure: Failure | null;
  /** The address of the subscription's own mailbox (never its password), null without one. */
  readonly mailbox: string | null;
  /** What only a subscription of an organization carries (`core/subscriptions/orgmanage.ts`); absent for an own one. */
  readonly owned?: OrgOwned;
  /** When the read of the list that brought this record was started (`subscriptions/order.ts`); a copy of the row keeps
   *  it. Absent where nobody asks for it, which then proves nothing about a write. */
  readonly readAt?: number;
}

/** The provider of a subscription (`providerName`): one of the two whose logins the platform keeps. */
export type Program = 'claude' | 'openai';
export const PROGRAMS: readonly Program[] = ['claude', 'openai'];
export const isProgram = (value: unknown): value is Program => PROGRAMS.some((known) => known === value);

interface Purposes {
  readonly login: Capability;
  readonly parallel: Capability;
  readonly screen: Capability;
}

/** What a device must be able to do for a login of each program: a plain one, one with the options (own mailbox,
 *  registration, several side by side), and one whose screen a person can take over. */
export const PURPOSES: Readonly<Record<Program, Purposes>> = {
  claude: { login: LOGIN, parallel: PARALLEL, screen: SCREEN },
  openai: { login: PROGRAM_LOGIN, parallel: PROGRAM_PARALLEL, screen: PROGRAM_SCREEN },
};

export interface OrgOwned {
  readonly org: string;
  /** The title of an earlier subscription of the same account, whose quota it shares; null without one. */
  readonly sameAs: string | null;
}

function refuse(code: string): never {
  throw new RequestError(code);
}

export const isUse = (value: unknown): value is SubscriptionUse =>
  isRecord(value) &&
  Object.keys(value).length === 2 &&
  typeof value.pool === 'boolean' &&
  Array.isArray(value.orgs) &&
  value.orgs.length <= MAX_ORGS &&
  value.orgs.every((org) => typeof org === 'string' && UUID_RE.test(org)) &&
  new Set(value.orgs).size === value.orgs.length;

// --- the list ---

/** A row of the one list as this module reads it. */
export interface Meta {
  readonly id: string;
  /** The provider as the hub names it; a hub before the providers lists the first one's alone. */
  readonly provider?: unknown;
  /** The record the forms without an ID mean; an older hub names the one of the own sessions so (`servesOwn`). */
  readonly primary: boolean;
  readonly own_use?: unknown;
  readonly reading: unknown;
  /** The hub's `need` of the record (`GET /v1/me/subscriptions`), absent from an older hub. */
  readonly need?: unknown;
  /** Why its newest measurement failed, also beside a reading; absent from an older hub. */
  readonly failure?: unknown;
  /** Why the need could not be read (`ownList`, an older hub alone). */
  readonly need_code?: unknown;
}

const isMeta = (value: unknown): boolean =>
  isRecord(value) &&
  typeof value.id === 'string' &&
  typeof value.primary === 'boolean' &&
  Number.isSafeInteger(value.version) &&
  (value.reading === null || isRecord(value.reading));

/** Whether a listed record serves its owner's own sessions: `own_use`, from an older hub its `primary`. */
export const servesOwn = (meta: { readonly own_use?: unknown; readonly primary?: unknown }): boolean =>
  typeof meta.own_use === 'boolean' ? meta.own_use : meta.primary === true;

/** Whether an older device may log a record in without its ID (module comment): the one the forms without an ID
 *  mean (`unnamed`, the hub's `primary`) while such a login loses nothing of it (`losesWithoutId`). */
export const loginIsPlain = (unnamed: boolean, body: Readonly<Record<string, unknown>>): boolean =>
  unnamed && !losesWithoutId(body);

/** Whether a login without an ID exists for the owner of a record: every person's, of an organization's only the second
 *  provider's. */
export const takesPlainLogin = (provider: Program, org?: string): boolean =>
  org === undefined || provider === 'openai';

const numberOr = (value: unknown): number | null => (typeof value === 'number' ? value : null);
const textOr = (value: unknown): string | null => (typeof value === 'string' ? value : null);

/** The reading as the overview shows it: the weekly and the five-hour window (null before the first reading). */
export function readingOf(value: unknown): SubscriptionReading | null {
  if (!isRecord(value) || typeof value.fetched_at !== 'string' || typeof value.device_id !== 'string') return null;
  const windows = Array.isArray(value.windows) ? value.windows.filter(isRecord) : [];
  const week = windows.find((item) => item.window === 'seven_day') ?? {};
  const window = windows.find((item) => item.window === 'five_hour') ?? {};
  return {
    measuredAt: value.fetched_at,
    deviceId: value.device_id,
    unreadable: value.unreadable === true,
    weekPercent: numberOr(week.used_percent),
    weekResetsAt: textOr(week.resets_at),
    windowPercent: numberOr(window.used_percent),
    windowResetsAt: textOr(window.resets_at),
  };
}

/** The user's own subscriptions of both providers (`ownList`); a malformed answer is `unavailable`. */
export async function listSubscriptions(context: RequestsContext): Promise<Meta[]> {
  return (await readList(context)).metas;
}

/** The list with the addresses the hub holds sealed for the own records (`own_addresses`, as answered). */
async function readList(context: RequestsContext): Promise<{ readonly metas: Meta[]; readonly held: unknown }> {
  const body = await ownList(context);
  if (!isRecord(body) || !Array.isArray(body.subscriptions) || !body.subscriptions.every(isMeta)) {
    throw new HubError('unavailable', 200);
  }
  return { metas: body.subscriptions as Meta[], held: body.own_addresses };
}

/** `GET /v1/subscriptions/{id}`, or null when the record is gone; `second`: it may be the user's own login of the
 *  second provider (`readById`). */
export async function fetchSubscription(context: RequestsContext, id: string, second = false): Promise<unknown> {
  try {
    return await readById(context, id, second);
  } catch (error) {
    if (error instanceof HubError && error.code === 'not_found') return null;
    throw error;
  }
}

/** The provider of a record by its signed kind, null for a record that is no subscription. */
export const providerOfKind = (kind: unknown): Program | null =>
  SUBSCRIPTIONS.find((entry) => entry.kind === kind)?.family ?? null;

/** The provider of a row as the hub names it: the first one from a hub before the providers, which names none and lists
 *  that one's alone; null for one this version does not know, never guessed. */
export const listedProvider = (value: unknown): Program | null =>
  value === undefined ? 'claude' : (PROGRAMS.find((known) => known === value) ?? null);

/** The record kind of a provider's subscriptions. */
export const kindOfProvider = (provider: Program): SubscriptionKind =>
  SUBSCRIPTIONS.find((entry) => entry.family === provider)!.kind;

/** Whether `body` passes the contract of its provider's records. */
export const isBodyOf = (provider: Program, body: unknown): body is Record<string, unknown> =>
  provider === 'openai' ? isProgramSubscriptionBody(body) : isSubscriptionRecord(body);

/** The address the body of a record names: the second provider's login may name it in its token (`programEmail`). */
export const emailOf = (provider: Program, body: Readonly<Record<string, unknown>>): string | null =>
  provider === 'openai' ? programEmail(body) : textOr(body.email);

export interface OpenedSubscription {
  readonly header: Fields;
  readonly provider: Program;
  readonly body: Record<string, unknown>;
}

/** Verifies and opens the hub's answer for the own subscription `id` of either provider (module comment), or with `org`
 *  for one of that organization the user is an active admin of (ADR-1892): owned by the organization, written by a
 *  reader of its key (`orgAuthorKey`), opened with its key (`keys` of `orgKeys`). */
export async function openSubscription(
  context: RequestsContext,
  id: string,
  answer: unknown,
  keys: readonly { readonly epoch: number; readonly key: OwnKey['key'] }[],
  org?: string,
): Promise<OpenedSubscription> {
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) refuse('unauthorized');
  const owner = org ?? userId;
  const found = isRecord(answer) ? answer : {};
  const record = found.record;
  const header = isRecord(record) && isRecord(record.header) ? (record.header as Fields) : {};
  const provider = providerOfKind(header.kind);
  if (found.owner_id !== owner || header.id !== id || header.owner !== owner || provider === null)
    refuse('header_invalid');
  const sigKey =
    (org === undefined
      ? authorKey(context.store, userId, identity, header.author)
      : orgAuthorKey(context.store, org, header.author)) ?? refuse('author_not_writer');
  const checked = await verifyCredential(record, sigKey);
  const secret = keys.find((item) => item.epoch === checked.epoch)?.key ?? refuse('epoch_stale');
  const body = parseJson(await openCredential(secret, record, sigKey));
  if (!isBodyOf(provider, body)) refuse('params_invalid');
  return { header: checked, provider, body };
}

const errorCode = (error: unknown): string =>
  error instanceof RequestError || error instanceof HubError ? error.code : 'unverifiable';

/** What the list itself says of a row, whether or not its record opens. */
const baseOf = (meta: Meta, org?: string) => ({
  id: meta.id,
  provider: listedProvider(meta.provider),
  ownSessions: org === undefined && servesOwn(meta),
  plainLogin: false,
  reading: readingOf(meta.reading),
  failure: failureOf(meta.failure),
});

/** What only an opened record says. */
const BLANK = { name: null, note: null, email: null, use: null, mailbox: null };

/** The subscription of a row of the one list from the hub's `answer` for its record, with the opened body (null when it
 *  does not open); with `org` one of that organization. `incomplete`: a log the author's check needs is missing;
 *  `held`: the addresses the hub holds sealed for the records of that list. Null for a record nobody names (module
 *  comment). */
export async function entryFrom(
  context: RequestsContext,
  meta: Meta,
  answer: unknown,
  keys: readonly { readonly epoch: number; readonly key: OwnKey['key'] }[],
  incomplete: boolean,
  held: unknown,
  org?: string,
): Promise<{ readonly item: Subscription; readonly body: Readonly<Record<string, unknown>> | null } | null> {
  const base = baseOf(meta, org);
  let opened: OpenedSubscription;
  try {
    opened = await openSubscription(context, meta.id, answer, keys, org);
  } catch (error) {
    const code = org === undefined ? errorCode(error) : requestErrorCode(error);
    // an author the logs do not name is no verdict while a log is missing (`unchecked`, ADR-082 section 9.14)
    const status = code === 'author_not_writer' && incomplete ? 'unchecked' : 'unverifiable';
    return { item: { ...base, ...BLANK, status, code }, body: null };
  }
  const { body } = opened;
  // whether a login is needed is the hub's `need` (a blocker asks the owner), never a guess from the reading (owner
  // rule 2026-12-10; the hub names the need of an unreadable reading itself, `store.need_of`)
  const found = listedNeed(meta.need);
  // what an older hub says of it is not read (yet): no verdict, never "logged in"
  const unread = body.token !== undefined && typeof meta.need_code === 'string' ? meta.need_code : null;
  let status = statusOf(found);
  if (body.token === undefined) status = 'not_logged_in';
  else if (unread !== null) status = 'unchecked';
  const use = isUse(body.use) ? body.use : { pool: false, orgs: [] };
  // a record that names no address (an earlier setup token) shows the one the hub holds sealed for its owner; without
  // one there it is in no list (`holdsNone`)
  const { owner, version } = opened.header as { owner: string; version: number };
  const stored = addressEntries(held).get(meta.id);
  const email = emailOf(opened.provider, body) ?? (await storedAddress(owner, keys, stored, version));
  if (email === null && holdsNone(held, meta.id)) return null;
  const item = {
    ...base,
    // the signed kind of an opened record names its provider
    provider: opened.provider,
    plainLogin: takesPlainLogin(opened.provider, org) && loginIsPlain(meta.primary, body),
    status,
    code: null,
    ...(unread !== null && { needCode: unread, needVersion: opened.header.version as number }),
    name: textOr(body.name),
    note: textOr(body.note),
    email,
    // an organization's subscription serves its own sessions
    use: org !== undefined ? null : use,
    mailbox: isMailbox(body.mailbox) ? body.mailbox.email : null,
  };
  return { item, body };
}

/** The status of a login by the hub's `need`: a blocker asks the owner. */
const statusOf = (found: ReturnType<typeof listedNeed>): SubscriptionStatus =>
  found !== null && found.blocker !== null ? 'login_needed' : 'logged_in';

/** `item` with what an older hub's figures say it needs; one that waits for no need stays as it is. */
function withNeed(item: Subscription, found: NeedFound): Subscription {
  const { needCode, ...rest } = item;
  if (needCode === undefined) return item;
  return 'need_code' in found
    ? { ...rest, status: 'unchecked', needCode: found.need_code }
    : { ...rest, status: statusOf(listedNeed(found.need)) };
}

/** `item`, whose need is still to come, with the verdict that `before` (an earlier read) has on the same version of its
 *  record, so a page that reads again does not lose it for the time the figures take (`keptNeeds` of "My
 *  subscriptions"). */
function keptNeed(item: Subscription, before: Subscription | undefined): Subscription {
  if (item.needCode !== NEED_LOADING || before === undefined || before.status === 'unchecked') return item;
  return before.needVersion === item.needVersion ? { ...item, status: before.status } : item;
}

/** Every own subscription (module comment), most room first, the records read side by side (at most `RECORD_READS` at
 *  once), so one that is slow holds back no other. `onPart` gets the rows read so far after each record, with the ones
 *  of `shown` (an earlier read) for the listed records that are still to come; one that cannot be read is a row of its
 *  own (`unchecked` with the code), only a list or keys that cannot be read fail the whole. What a login needs that an
 *  older hub names in its figures alone (`needIn`) is read beside the records and holds back none: until it is there
 *  that login is opened and has the verdict of `shown` (`keptNeed`) or none (`needCode`), and `all` says that every
 *  record is read and only such a need was still to come. The figures are asked for only while `live`.
 *  `readAt`: when this read was started (`Subscription.readAt`). */
export async function loadSubscriptions(
  context: RequestsContext,
  onPart: (rows: readonly Subscription[], all: boolean) => void = () => undefined,
  shown: readonly Subscription[] = [],
  live: () => boolean = () => true,
  readAt?: number,
): Promise<Subscription[]> {
  const { metas, held } = await readList(context);
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) refuse('unauthorized');
  const keys = metas.length === 0 ? [] : await ownKeys(context, userId, identity);
  const { me, orgs } = context.store.getState();
  const incomplete = logsIncomplete(
    orgs,
    meOrgs(me.profile).map((item) => item.org_id),
  );
  const before = new Map(shown.map((item) => [item.id, item]));
  const known = new Map<string, Subscription | null>(before);
  const rows = () =>
    metas
      .map((meta) => known.get(meta.id) ?? null)
      .filter((item) => item !== null)
      .sort(byRoom);
  const read = async (meta: Meta): Promise<Subscription | null> => {
    let answer: unknown;
    try {
      answer = await fetchSubscription(context, meta.id, meta.provider === 'openai');
    } catch (error) {
      // a record that cannot be read is no verdict on it, and no reason to hide the others
      return { ...baseOf(meta), ...BLANK, status: 'unchecked', code: requestErrorCode(error) };
    }
    if (answer === null) return null;
    const found = await entryFrom(context, meta, answer, keys, incomplete, held);
    if (found === null) return null;
    return readAt === undefined ? found.item : { ...found.item, readAt };
  };
  const waiting = metas.filter((meta) => meta.need_code === NEED_LOADING);
  const needs = new Map<string, NeedFound>();
  let left = metas.length;
  /** Sets the row `id` with the need read for it so far. */
  const keep = (id: string, item: Subscription | null) => {
    const found = needs.get(id);
    if (item === null) known.set(id, null);
    else known.set(id, found === undefined ? keptNeed(item, before.get(id)) : withNeed(item, found));
    onPart(rows(), left === 0 && waiting.length > 0);
  };
  const records = inTurn(metas, RECORD_READS, async (meta) => {
    const item = await read(meta);
    left -= 1;
    keep(meta.id, item);
  });
  await Promise.all([
    records,
    ...waiting.map(async ({ id }) => {
      needs.set(id, await needIn(context, id, live));
      const item = known.get(id);
      if (item !== undefined) keep(id, item);
    }),
  ]);
  return rows();
}

const room = (item: Subscription): number => item.reading?.weekPercent ?? Number.POSITIVE_INFINITY;

/** The order of the own subscriptions: most room of the week first, unknown last, then by ID. */
export const byRoom = (a: Subscription, b: Subscription): number =>
  room(a) - room(b) || Number(a.id > b.id) - Number(a.id < b.id);

// --- the login on a device ---

/** The devices that may log a subscription of `program` in (module comment) and the preselected one. */
export async function subscriptionDevices(
  context: TasksContext,
  program: Program,
): Promise<{
  readonly devices: readonly DeviceChoice[];
  readonly preselected: string | null;
  /** The preselected device runs logins side by side with the subscription's own mailbox (KOR-73). */
  readonly parallel: boolean;
  /** The preselected device can offer the login's screen (`SCREEN`). */
  readonly screen: boolean;
}> {
  const { login } = PURPOSES[program];
  const found = await connectDevices(context, login);
  const devices = found.devices.filter((item) => item.can.includes(login));
  const chosen = devices.find((item) => item.device === found.preselected);
  return { devices, preselected: found.preselected, ...abilities(chosen, program) };
}

const abilities = (chosen: DeviceChoice | undefined, program: Program) => ({
  parallel: chosen?.can.includes(PURPOSES[program].parallel) === true,
  screen: chosen?.can.includes(PURPOSES[program].screen) === true,
});

/** The feature of a device whose login program is missing (`agent_runner.sync.ws.LOGIN_CLI_MISSING`): it serves no
 *  login (`can` without `subscription_login`). */
export const LOGIN_CLI_MISSING = 'login.cli_missing';

/** Why no device takes a request of `purpose` (the twin of the agent tool's `devicereq.serving_reason`). */
export type NoDeviceCause = 'login_cli_missing' | 'device_outdated' | null;

/** Why no online device serves `purpose`, read with `GET /v1/me/devices`: null when a device can serve it (none of them
 *  is online now) or the user has no device at all; `login_cli_missing` when a device announced `LOGIN_CLI_MISSING`
 *  (install the login program there); else `device_outdated` (no device can serve it). The feature speaks of the first
 *  program's login alone. */
export async function noDeviceCause(context: RequestsContext, purpose: Capability): Promise<NoDeviceCause> {
  const listed = await eligibleDevices(context);
  if (listed.length === 0 || listed.some((item) => item.can.includes(purpose))) return null;
  const first = purpose !== PROGRAM_LOGIN && purpose !== PROGRAM_PARALLEL;
  return first && listed.some((item) => item.features?.includes(LOGIN_CLI_MISSING) === true)
    ? 'login_cli_missing'
    : 'device_outdated';
}

/** The devices that may run a login of `program` (`subscriptionDevices`: never a device whose login program is missing;
 *  the agent tool chooses alike) and, when none is preselected, why (`noDeviceCause`; read only then). The login
 *  of a subscription by its ID uses it, and the one that names none by `plainLoginDevices`. */
export async function loginDevices(
  context: TasksContext,
  program: Program,
): Promise<{
  readonly devices: readonly DeviceChoice[];
  readonly preselected: string | null;
  readonly parallel: boolean;
  readonly screen: boolean;
  readonly cause: NoDeviceCause;
}> {
  const found = await subscriptionDevices(context, program);
  const cause = found.preselected === null ? await noDeviceCause(context, PURPOSES[program].login) : null;
  return { ...found, cause };
}

/** `startProgramLogin` without an ID, the login of the settings of the second program; automatic (with its own or the stored
 *  mailbox) only on a device that takes the options (`no_device_available` for another one): a check for humans then
 *  waits for the person, with the login's screen where the device can offer it. */
export async function startUnnamedProgramLogin(
  context: RequestsContext,
  device: string,
  mode: LoginMode,
): Promise<PreparedRequest> {
  if (mode === 'manual') return startProgramLogin(context, device);
  const able = (await eligibleDevices(context)).find((item) => item.device_id === device)?.can ?? [];
  if (!able.includes(PROGRAM_PARALLEL)) refuse('no_device_available');
  const vnc = able.includes(PURPOSES.openai.screen);
  return startProgramLogin(context, device, { mode, extended: true, ...(vnc && { vnc }) });
}

/** The devices of `loginDevices` for the login of the settings of the first program, which names no record
 *  (`keepingOnly`). */
export async function plainLoginDevices(context: TasksContext): Promise<Offer> {
  return keepingOnly(context, KIND, LOGIN, await loginDevices(context, 'claude'));
}

/** The same for the second program. */
export async function plainProgramLoginDevices(context: TasksContext): Promise<Offer> {
  return keepingOnly(context, PROGRAM_KIND, PROGRAM_LOGIN, await loginDevices(context, 'openai'));
}

/** Devices for a login, the preselected one and why there is none. */
interface Offer {
  readonly devices: readonly DeviceChoice[];
  readonly preselected: string | null;
  readonly cause: NoDeviceCause;
}

/** `found` as it is while a login without the record's ID loses nothing (`loginLoses`); else only its devices that keep
 *  what the record holds (`OWN_RECORDS`), since an older one writes the whole record anew: the preselected one when it is
 *  among them, else the first one online, and `device_outdated` when no device of the user that can run the login keeps
 *  it. */
async function keepingOnly(
  context: RequestsContext,
  kind: SubscriptionKind,
  purpose: Capability,
  found: Offer,
): Promise<Offer> {
  if (found.devices.length === 0 || !(await loginLoses(context, kind))) return found;
  const listed = (await eligibleDevices(context)).filter(
    (item) => item.can.includes(purpose) && item.features?.includes(OWN_RECORDS) === true,
  );
  const devices = found.devices.filter((item) => listed.some((able) => able.device_id === item.device));
  const chosen = devices.find((item) => item.device === found.preselected) ?? devices.find((item) => item.online);
  const cause = chosen === undefined && listed.length === 0 ? 'device_outdated' : null;
  return { devices, preselected: chosen?.device ?? null, cause };
}

/** Whether an online eligible device runs logins side by side (KOR-73: the hub prefers one for that purpose), read
 * without assigning a device: the forms of the settings and of "My subscriptions" ask it when they open, which must not
 * place a device (`subscriptionDevices` may, at the start of a login). `null`: no device serves the user yet – the
 * start places one and finds out. */
export async function parallelAvailable(context: RequestsContext, program: Program): Promise<boolean | null> {
  const found = await devicesFor(context, PURPOSES[program].parallel);
  return found.devices.length === 0 ? null : found.preferred !== null;
}

export const newSubscriptionId = (): string => uuid7();

/** The data of a new account (registration, ADR-100 section 5); never stored. */
export interface Account {
  readonly name: string;
  readonly birth_date?: string;
  readonly consents?: readonly Consent[];
}

export interface LoginInput {
  /** The program of the subscription. */
  readonly program: Program;
  readonly subscriptionId: string;
  readonly mode: LoginMode;
  readonly name?: string;
  readonly note?: string;
  readonly email?: string;
  /** KOR-73, a parallel device only: the data of a new account (automatic). */
  readonly account?: Account;
  /** KOR-73, a parallel device only: the own mailbox of a new subscription, which makes its login automatic; the
   *  device stores it with the login. */
  readonly mailbox?: Mailbox;
  /** KOR-73: the stored record holds its own mailbox, so its login is automatic; a parallel device only. */
  readonly ownMailbox?: boolean;
  /** An older device logs it in without its ID (`Subscription.plainLogin`). */
  readonly plain?: boolean;
  /** The device can offer the login's screen (`SCREEN`): an automatic login on a parallel device then asks for it. */
  readonly screen?: boolean;
}

const trimmed = (value: string | undefined): string | undefined => {
  const text = value?.trim();
  return text === undefined || text === '' ? undefined : text;
};

/** The devices that may log in a subscription of `org` (ADR-1892): those the hub names for an active admin's login of
 *  the organization's subscription (`GET /v1/me/devices?purpose=…&org=`, the devices that hold its key now) whose keys
 *  the organization's verified log confirms (`orgDeviceKeys`), its preferred one preselected; with `parallel` the
 *  purpose of a login of `program` with the subscription's own mailbox (`PURPOSES`). Without one, why:
 *  `login_cli_missing` (the first program's logins only) or `device_outdated` when a device of the key cannot serve it,
 *  else null (none of them is online, or none holds the key - an admin rotates it, `agent-platform subscriptions
 *  org-rotate`). */
export async function orgLoginDevices(
  context: RequestsContext,
  org: string,
  parallel: boolean,
  program: Program,
): Promise<{
  readonly devices: readonly DeviceChoice[];
  readonly preselected: string | null;
  readonly parallel: boolean;
  readonly screen: boolean;
  readonly cause: NoDeviceCause;
}> {
  const purpose = PURPOSES[program][parallel ? 'parallel' : 'login'];
  const listed = await devicesFor(context, purpose, { org });
  const devices: DeviceChoice[] = [];
  for (const item of listed.devices) {
    if (devices.some((known) => known.device === item.device_id)) continue;
    if (!item.can.includes(purpose) || orgDeviceKeys(context.store, org, item.device_id) === null) continue;
    devices.push({ device: item.device_id, kind: item.kind, online: item.online, defaultWg: false, can: item.can });
  }
  const preselected = devices.some((item) => item.device === listed.preferred) ? listed.preferred : null;
  const chosen = devices.find((item) => item.device === preselected);
  // why none: a device of the key whose login program is missing, or none of them can run the login; a device the
  // verified log does not confirm (or none online) names no cause
  let cause: NoDeviceCause = null;
  if (preselected === null && listed.devices.length > 0 && !listed.devices.some((item) => item.can.includes(purpose)))
    cause =
      program === 'claude' && listed.devices.some((item) => item.features?.includes(LOGIN_CLI_MISSING) === true)
        ? 'login_cli_missing'
        : 'device_outdated';
  return { devices, preselected, ...abilities(chosen, program), cause };
}

/** What a device program announces that keeps every subscription by its ID, an own one and an organization's
 *  (`agent_hub.device.features`). */
export const OWN_RECORDS = 'model.own_records';

/** Whether `device` takes the ID of every record: the user's own ones, with `org` that organization's (of the second
 *  provider alone, whose login an older device takes without the ID). */
async function keepsOwnRecords(context: RequestsContext, device: string, org?: string): Promise<boolean> {
  const listed =
    org === undefined ? await eligibleDevices(context) : (await devicesFor(context, PROGRAM_LOGIN, { org })).devices;
  return listed.some((item) => item.device_id === device && item.features?.includes(OWN_RECORDS) === true);
}

/** Seals and posts the login of a subscription of either program to `device` (module comment); with `org` the
 *  login of that organization's subscription by an active admin (ADR-1892: the request names the organization, its
 *  device holds the organization's key). No record is written here: a new `subscriptionId` is a new subscription, which
 *  the device stores with its label, its note, its own mailbox and its account's own address once the login is
 *  complete. */
export async function startSubscriptionLogin(
  context: RequestsContext,
  device: string,
  input: LoginInput,
  parallel = false,
  org?: string,
): Promise<PreparedRequest> {
  if (org !== undefined && input.account !== undefined) refuse('invalid_argument');
  if (input.mailbox !== undefined && !isMailbox(input.mailbox)) refuse('invalid_argument');
  // a subscription with its own mailbox and a registration need a device that reads them
  const own = input.ownMailbox === true || input.mailbox !== undefined;
  if ((own || input.account !== undefined) && !parallel) refuse('no_device_available');
  const mode: LoginMode = own ? 'automatic' : input.mode;
  // only a device that takes no ID gets a login without it (`plainLogin`), where it loses nothing
  const plain = input.plain === true && !(await keepsOwnRecords(context, device, org));
  if (input.program === 'openai') return startSecondLogin(context, device, { ...input, mode, plain }, parallel, org);
  if (plain) return startLogin(context, device, mode, trimmed(input.email));
  const body: Record<string, unknown> = { mode, subscription_id: input.subscriptionId };
  if (parallel) body.extended = true;
  // only an automatic login has a sandbox with a screen, and only `extended` waits for a person there
  if (parallel && mode === 'automatic' && input.screen === true) body.vnc = true;
  for (const field of ['name', 'note', 'email'] as const) {
    const value = trimmed(input[field]);
    if (value !== undefined && (field !== 'email' || mode === 'automatic')) body[field] = value;
  }
  if (mode === 'automatic' && input.account !== undefined) body.account = accountBody(input.account);
  if (input.mailbox !== undefined) body.mailbox = { ...input.mailbox };
  const request = { device, kind: 'claude.login' as const, body, ...(org !== undefined && { org }) };
  const prepared = await prepareRequest(context, parallel ? { ...request, slot: input.subscriptionId } : request);
  await submitRequest(context, prepared);
  return prepared;
}

/** `startSubscriptionLogin` of the second program (module comment), its mode decided and its own mailbox checked there:
 *  a login with nothing but a label and a note goes to every device in the form it takes, one with an option only to a
 *  device that takes them. */
async function startSecondLogin(
  context: RequestsContext,
  device: string,
  input: LoginInput,
  parallel: boolean,
  org: string | undefined,
): Promise<PreparedRequest> {
  const { mode, mailbox } = input;
  if (mode === 'automatic' && !parallel) refuse('no_device_available');
  const record: Record<string, unknown> = {};
  for (const field of ['name', 'note', 'email'] as const) {
    const value = trimmed(input[field]);
    if (value !== undefined && (field !== 'email' || mode === 'automatic')) record[field] = value;
  }
  if (mailbox !== undefined) record.mailbox = { ...mailbox };
  if (mode === 'automatic' && input.account !== undefined) record.account = accountBody(input.account);
  if (input.plain === true) {
    const vnc = mode === 'automatic' && input.screen === true;
    return startProgramLogin(context, device, {
      ...(org !== undefined && { org }),
      // the device takes the record's own mailbox and address itself, and a check for humans waits for the person
      ...(mode === 'automatic' && { mode, extended: true as const }),
      ...(vnc && { vnc }),
    });
  }
  return startProgramLogin(context, device, {
    ...(org !== undefined && { org }),
    subscriptionId: input.subscriptionId,
    ...(parallel && { mode, extended: true as const }),
    ...(parallel && mode === 'automatic' && input.screen === true && { vnc: true as const }),
    record,
  });
}

function accountBody(account: Account): Record<string, unknown> {
  const body: Record<string, unknown> = { name: account.name.trim() };
  const birth = trimmed(account.birth_date);
  if (birth !== undefined) body.birth_date = birth;
  if (account.consents !== undefined && account.consents.length > 0) body.consents = [...new Set(account.consents)];
  return body;
}

/** One entry of "add several subscriptions" (KOR-73). */
export interface BatchEntry {
  readonly program: Program;
  /** Without one the subscription is titled by its address. */
  readonly name?: string;
  readonly note?: string;
  /** Signed in through the user's own mailbox (`automatic`), else on the page the device opens (`manual`). */
  readonly automatic?: boolean;
  /** Automatic only: the address to sign in with; the record names the one the account itself has. */
  readonly email?: string;
  readonly account?: Account;
  /** Its own mailbox, which makes the login automatic (`LoginInput.mailbox`). */
  readonly mailbox?: Mailbox;
  /** The organizations it serves, set once the login is done (`setSubscriptionUse`). */
  readonly orgs?: readonly string[];
}

export type BatchStarted =
  | { readonly subscriptionId: string; readonly prepared: PreparedRequest }
  | { readonly subscriptionId: string; readonly error: string };

/** The rows of one batch at most: the subscriptions a user may hold (`agent_hub.credentials.records`). */
export const MAX_BATCH = 200;

/** The requests of one entry of a batch at most: the login posted, the first read of its row (`watchRequest`) and,
 *  once the login is done, those of its use (`setSubscriptionUse`): the record read (`GET /v1/subscriptions/{id}`), the
 *  own keys (`GET /v1/wraps`) and the record written. Nothing is written before the login; an entry without
 *  organizations writes nothing at all. */
export const START_REQUESTS = 5;

/** The starts of a batch per minute at most, in requests: a quarter of what the hub allows a browser session (600,
 *  `agent_hub.http.limits`). With the fallback reads of the open rows (`FALLBACK_READS_PER_MINUTE`, another quarter)
 *  the planned requests stay at half of it; the rest carries the reads of pushed responses and the list reloads. */
export const START_REQUESTS_PER_MINUTE = 150;

/** The pause between two starts of a batch (2 s). */
export const START_SPACING_MS = (START_REQUESTS * 60_000) / START_REQUESTS_PER_MINUTE;

/** Attempts of one start the hub refuses for the rate (`rate_limited`): each waits its `Retry-After` first. */
export const START_ATTEMPTS = 3;

/** The wait before the next attempt when a `rate_limited` refusal names no `Retry-After` (seconds): the session
 *  bucket refills 10 requests a second, so one second frees two starts (the agent tool waits the same,
 *  `agent_platform.hub.RATE_FALLBACK_S`; `community/engine.ts` `RETRY_FALLBACK_S` waits 6 s for the
 *  community bucket, which refills one post every 6 s, ADR-069). */
export const RATE_RETRY_FALLBACK_S = 1;

const pause = (ms: number): Promise<void> => new Promise((resolve) => setTimeout(resolve, ms));

export interface BatchOptions {
  /** How a pause is waited (tests). */
  readonly wait?: (ms: number) => Promise<void>;
  /** Called with each start as soon as it is known, so its progress can be shown at once. */
  readonly onStarted?: (started: BatchStarted) => void;
  /** Asked before each start: false starts no further login (the dialog was closed). */
  readonly active?: () => boolean;
}

/** The device that takes the logins of one provider in a batch; `screen`: it can offer a login's screen
 *  (`LoginInput.screen`). */
export interface BatchPlace {
  readonly device: string;
  readonly screen: boolean;
}

/** The login of a batch entry; a new attempt of its row sends the same one again, with the same ID. */
export const batchLogin = (id: string, entry: BatchEntry): LoginInput => ({
  program: entry.program,
  subscriptionId: id,
  mode: entry.automatic === true ? 'automatic' : 'manual',
  ...(entry.name !== undefined && { name: entry.name }),
  ...(entry.note !== undefined && { note: entry.note }),
  ...(entry.email !== undefined && { email: entry.email }),
  ...(entry.account !== undefined && { account: entry.account }),
  ...(entry.mailbox !== undefined && { mailbox: entry.mailbox }),
});

/** One start of a batch: refused for the rate (`rate_limited`), it waits the refusal's `Retry-After` and tries again,
 *  `START_ATTEMPTS` times in all. */
async function startOne(
  context: RequestsContext,
  device: string,
  input: LoginInput,
  wait: (ms: number) => Promise<void>,
): Promise<BatchStarted> {
  for (let attempt = 1; ; attempt += 1) {
    try {
      return {
        subscriptionId: input.subscriptionId,
        prepared: await startSubscriptionLogin(context, device, input, true),
      };
    } catch (error) {
      const limited = error instanceof HubError && error.code === 'rate_limited';
      if (!limited || attempt >= START_ATTEMPTS)
        return { subscriptionId: input.subscriptionId, error: errorCode(refusalOf(error)) };
      await wait((error.retryAfter ?? RATE_RETRY_FALLBACK_S) * 1000);
    }
  }
}

/** Starts one login per entry on the parallel device of its provider (`places`; module comment), one after another
 *  `START_SPACING_MS` apart; each entry has its own outcome, reported as it is known (`onStarted`); once `active` says
 *  false no further one starts. */
export async function addSubscriptions(
  context: RequestsContext,
  places: Readonly<Partial<Record<Program, BatchPlace>>>,
  entries: readonly BatchEntry[],
  options: BatchOptions = {},
): Promise<BatchStarted[]> {
  const wait = options.wait ?? pause;
  const found: BatchStarted[] = [];
  for (const [index, entry] of entries.entries()) {
    if (index > 0) await wait(START_SPACING_MS);
    if (options.active?.() === false) break;
    const place = places[entry.program] ?? refuse('no_device_available');
    const input: LoginInput = {
      ...batchLogin(newSubscriptionId(), entry),
      ...(place.screen && { screen: true }),
    };
    const started = await startOne(context, place.device, input, wait);
    found.push(started);
    options.onStarted?.(started);
  }
  return found;
}

// --- changes by the owner ---

/** The keys a change opens and seals with: the own `CK`s (`sealingKey` the newest the browser builds on), or for an
 *  organization's subscription its key, sealed under its newest epoch (ADR-1892). */
async function changeKeys(
  context: RequestsContext,
  userId: string,
  identity: Identity,
  org: string | undefined,
): Promise<{ readonly opening: readonly OrgKey[]; readonly latest: OrgKey }> {
  if (org !== undefined) {
    const keys = await orgKeys(context, org);
    return { opening: keys, latest: keys[0] ?? refuse('org_key_missing') };
  }
  const owned = await listOwnKeys(context, userId, identity);
  return { opening: owned.keys, latest: sealingKey(context.store, owned) };
}

/** The mirror of the sealed use a write sends: the use the body names; a person's record without one serves nobody (the
 *  empty use), an organization's without one keeps the mirror the hub holds. `own`: whether it then serves the user's
 *  own sessions, left out as it is. */
export function mirrorOfUse(
  body: Readonly<Record<string, unknown>>,
  org: string | undefined,
  own?: boolean,
): { readonly use?: SubscriptionUse & { readonly own?: boolean } } {
  const said = own === undefined ? {} : { own };
  if (isUse(body.use)) return { use: { ...body.use, ...said } };
  return org === undefined ? { use: { pool: false, orgs: [], ...said } } : {};
}

/** The body fields that are no part of the login: its owner's name, note, use, consent to the own sessions and own
 *  mailbox. */
const OWNERS_WORDS: readonly string[] = ['name', 'note', 'use', 'own_sessions', 'mailbox'];

/** The login of a body without its owner's words, to tell whether an edit left it alone. */
const loginOf = (body: Readonly<Record<string, unknown>>): string =>
  JSON.stringify(Object.entries(body).filter(([name]) => !OWNERS_WORDS.includes(name)));

/** The words whose absence is the consent of a body from before `own_sessions` (`further` of the runner's provision):
 *  the first provider's holds none of the three, the second one's no use. */
const CONSENTING: Readonly<Record<Program, readonly string[]>> = { claude: ['name', 'note', 'use'], openai: ['use'] };

/** Applies `edit` and keeps the owner's sealed consent that the record serves the owner's own sessions, or that it does
 *  not (the twin of `_keep_own` of the agent tool): a body from before the field says it by holding none of `CONSENTING`
 *  or one, so the field is written once an edit changes that. `own` sets it. An organization's record has no such
 *  consent. */
function keepOwn(
  body: Record<string, unknown>,
  edit: Edit,
  provider: Program,
  own: boolean | undefined,
  org: string | undefined,
): void {
  const consents = () => !CONSENTING[provider].some((key) => Object.hasOwn(body, key));
  const before = org === undefined && !Object.hasOwn(body, 'own_sessions') ? consents() : null;
  edit(body, provider);
  if (own !== undefined) body.own_sessions = own;
  else if (before !== null && before !== consents()) body.own_sessions = before;
}

/** An edit that is about the use: written by the record's ID, with whether it serves the user's own sessions (`own`,
 *  left out as it is). */
interface UseEdit {
  readonly own?: boolean;
}

async function changeOnce(
  context: RequestsContext,
  id: string,
  edit: Edit,
  org?: string,
  uses?: UseEdit,
): Promise<boolean> {
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) refuse('unauthorized');
  const answer = (await fetchSubscription(context, id, org === undefined)) ?? refuse('not_found');
  const keys = await changeKeys(context, userId, identity, org);
  const opened = await openSubscription(context, id, answer, keys.opening, org);
  const { provider } = opened;
  // the record the forms without an ID mean, which every hub takes by its kind
  const unnamed = (answer as Record<string, unknown>).primary !== false;
  const latest = keys.latest;
  const version = opened.header.version as number;
  const owner = org ?? userId;
  // a record from before may name no address: it is stored again only with the one the hub holds for its owner
  const email =
    emailOf(provider, opened.body) ??
    (await readStoredAddress(context, { id, version, owner, org }, keys.opening)) ??
    refuse(ADDRESS_REQUIRED);
  const body: Record<string, unknown> = { ...opened.body, email };
  const login = loginOf(body);
  keepOwn(body, edit, provider, uses?.own, org);
  // an edit the provider's contract does not allow is never sealed
  if (!isBodyOf(provider, body)) refuse('invalid_argument');
  const use = isUse(body.use) ? body.use : { pool: false, orgs: [] };
  const before = isUse(opened.body.use) ? opened.body.use.orgs : [];
  // the account stays, and with it the stored addresses: the organizations this write releases it to read the address
  // from the same step, and a use that is set again also stores it for the ones it was released to before
  const released = use.orgs.filter((item) => !before.includes(item));
  const kept = body.use === opened.body.use ? [] : use.orgs;
  const state = context.store.getState();
  // written by its kind: a changed login is a new one to the hub (`writeSecond`); that route knows no use
  const second = org === undefined && provider === 'openai' && unnamed && uses === undefined;
  const same = loginOf(body) === login;
  const addresses =
    second && !same
      ? await addressFields(state, { id, owner, epoch: latest.epoch, key: latest.key }, email, [], ownOrgs(state))
      : await orgAddresses(state, id, email, released, kept);
  const header = newHeader({
    id,
    owner,
    kind: kindOfProvider(provider),
    version: version + 1,
    epoch: latest.epoch,
    author: userId,
    ts: formatTime(context.now()),
  });
  const record = await sealCredential(latest.key, header, bodyJson(body), identity.sig.privateKey);
  const put = { record, expected_version: version, ...addresses };
  try {
    if (second) await writeSecond(context, kindOfProvider(provider), put, same);
    else
      await context.client.request('PUT', `/v1/subscriptions/${encodeURIComponent(id)}`, {
        body: { ...put, ...mirrorOfUse(body, org, uses?.own) },
      });
    return true;
  } catch (error) {
    if (error instanceof HubError && CONCURRENT.has(error.code)) return false;
    throw error;
  }
}

/** Changes an own subscription (module comment), or with `org` one of that organization the user is an active admin of
 *  (ADR-1892: sealed under the organization's newest epoch, the user its author). `uses` marks an edit
 *  of the use, which may also set whether the own record serves the user's own sessions, sealed and in the mirror. */
export async function changeSubscription(
  context: RequestsContext,
  id: string,
  edit: Edit,
  org?: string,
  uses?: UseEdit,
): Promise<void> {
  if (await changeOnce(context, id, edit, org, uses)) return;
  if (!(await changeOnce(context, id, edit, org, uses))) refuse('version_conflict');
}

/** A change of the sealed body of a provider's subscription. */
export type Edit = (body: Record<string, unknown>, provider: Program) => void;

/** What its owner calls a subscription and notes of it, '' for no note. */
export interface Labels {
  readonly name: string;
  readonly note: string;
}

/** The edit of the name and the note, or of the one of them that is given (both providers' records hold them alike); an
 *  empty note removes it. `invalid_argument` for one the contract refuses. */
export function labelEdit({ name, note }: Partial<Labels>): Edit {
  const [label, text] = [name?.trim(), note?.trim()];
  if (label !== undefined && !isLabel(label, 64)) refuse('invalid_argument');
  if (text !== undefined && text !== '' && !isLabel(text, 500)) refuse('invalid_argument');
  return (body) => {
    if (label !== undefined) body.name = label;
    if (text === undefined) return;
    delete body.note;
    if (text !== '') body.note = text;
  };
}

/** The edit of the own mailbox: sets it, or removes it (`null`). */
export function mailboxEdit(mailbox: Mailbox | null): Edit {
  if (mailbox !== null && !isMailbox(mailbox)) refuse('invalid_argument');
  return (body) => {
    delete body.mailbox;
    if (mailbox !== null) body.mailbox = { ...mailbox };
  };
}

/** Writes the name, the note or both at once. */
export function labelSubscription(
  context: RequestsContext,
  id: string,
  labels: Partial<Labels>,
  org?: string,
): Promise<void> {
  return changeSubscription(context, id, labelEdit(labels), org);
}

/** The body of a logged-out login: nothing is left that a device could renew (ADR-092). Of the second provider's only
 *  the owner's words and the account's address stay, with why there is no token (`logged_out`, which its contract asks
 *  for; the tool's `subscriptions logout`). */
export const loggedOut: Edit = (body, provider) => {
  if (provider === 'claude') {
    delete body.token;
    delete body.refresh_token;
    delete body.relogin;
    return;
  }
  const email = programEmail(body);
  wordsOnly(body);
  if (email !== null) body.email = email;
};

/** Leaves of a login of the second provider only its owner's words, logged out. */
function wordsOnly(body: Record<string, unknown>): void {
  for (const key of Object.keys(body)) if (!OWNERS_WORDS.includes(key)) delete body[key];
  body.relogin = 'logged_out';
}

export function logoutSubscription(context: RequestsContext, id: string, org?: string): Promise<void> {
  return changeSubscription(context, id, loggedOut, org);
}

/** Sets the own mailbox of a subscription, or removes it (`null`); with `org` of that organization's
 *  subscription (ADR-1892: every active admin changes it alike). */
export function setSubscriptionMailbox(
  context: RequestsContext,
  id: string,
  mailbox: Mailbox | null,
  org?: string,
): Promise<void> {
  return changeSubscription(context, id, mailboxEdit(mailbox), org);
}

/** The use was changed elsewhere so that the person's choice does not hold any more; `use` is the current one. */
export class UseChanged extends RequestError {
  constructor(readonly use: SubscriptionUse) {
    super('use_changed');
  }
}

/** Writes what the person changed of the use of an own subscription onto the one its record holds at the write:
 *  `seen` is the use the person started from, `wanted` the chosen one, `null` "only measure". An organization or the pool
 *  the person left alone stays as another device set it meanwhile. "Only measure" with a release the person has not seen
 *  is refused (`UseChanged`): neither withdrawing it unseen nor leaving it would be what was chosen. A choice both sides
 *  changed is the same one on both, as each is only on or off. `own`: whether it serves the user's own sessions (several
 *  subscriptions may), left out as it is. Returns the use the record then holds. */
export async function setSubscriptionUse(
  context: RequestsContext,
  id: string,
  seen: SubscriptionUse,
  wanted: SubscriptionUse | null,
  own?: boolean,
): Promise<SubscriptionUse> {
  const mine: SubscriptionUse = wanted ?? { pool: false, orgs: [] };
  if (!isUse({ ...mine, orgs: [...new Set(mine.orgs)] })) refuse('invalid_argument');
  let written = mine;
  await changeSubscription(
    context,
    id,
    (body) => {
      const now: SubscriptionUse = isUse(body.use) ? body.use : { pool: false, orgs: [] };
      const unseen = now.orgs.filter((org) => !seen.orgs.includes(org));
      if (wanted === null && (unseen.length > 0 || (now.pool && !seen.pool))) throw new UseChanged(now);
      const kept = now.orgs.filter((org) => seen.orgs.includes(org) && mine.orgs.includes(org));
      const added = mine.orgs.filter((org) => !seen.orgs.includes(org));
      written = {
        pool: mine.pool === seen.pool ? now.pool : mine.pool,
        orgs: [...new Set([...kept, ...unseen, ...added])].sort(),
      };
      if (!isUse(written)) refuse('invalid_argument');
      delete body.use;
      if (written.pool || written.orgs.length > 0) body.use = written;
    },
    undefined,
    { ...(own !== undefined && { own }) },
  );
  return written;
}

/** Removes a subscription (`404` counts as done); `second` as `fetchSubscription` has it. */
export const removeSubscription = (context: RequestsContext, id: string, second = false): Promise<void> =>
  removeById(context, id, second);
