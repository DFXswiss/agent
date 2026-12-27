// Claude subscriptions logged in centrally (KOR-69, ADR-090, rules E-30 and E-31; 03-api.md section 4.8; twin of
// `agent_platform.subscriptions`).
//
// - `loadSubscriptions`: `GET /v1/me/subscriptions` (metadata and the newest reading), then every record (`GET
//   /v1/subscriptions/{id}`), checked like every own record: the answer names the user, the header the record, the
//   user and the kind; the author is the user or a device the verified logs entitle to the user's `CK`; signature, the
//   user's `CK` of the record's epoch, a body of `contracts/credentials/claude_subscription.json`
//   (`isSubscriptionRecord`). Only label, note, address, status, use and the reading leave this module – never the
//   token. The primary record is `own sessions`; a record that does not open is `unverifiable` with its code - or
//   `unchecked` when only its author is unknown while a log of the user's orgs, or the platform log one of them needs,
//   is missing (no verdict yet, ADR-082 section 9.14).
//   Most room first, unknown last.
// - `subscriptionDevices`: the devices that may run the login of a further subscription – those of `connectDevices`
//   (a fresh organization gets a device first) the hub says can serve it (`can`), in its order, its preferred one
//   preselected (E-58). `loginDevices`: the same with the cause when none can (`noDeviceCause`: `login_cli_missing`
//   when a device announced that its login program is missing, `device_outdated` when no device can run it), for
//   the primary login of the settings and the flows of "My subscriptions".
// - The owner's order of 2026-12-27: both programs log in alike. Every function of a login takes the program
//   (`LoginInput.program`, `subscriptionDevices(context, program)`); `PURPOSES` names each one's capabilities. The one
//   difference is where a new record comes from: the first program's is written before its login
//   (`createSubscription`), the second program's login names what the record holds and its device stores it once it is
//   done; its use is sealed then (`finishLogin`).
// - `startSubscriptionLogin`: `claude.login` with `subscription_id` (a new UUIDv7 for `newSubscriptionId`), `name`,
//   `note` and, automatic only, `email`; the rest of the flow is the relay of `login.ts` (`sendCode`, `loginProgress`).
// - `changeSubscription`: an own further subscription opened, changed and sealed again under the newest own `CK`
//   (version + 1, author the user), `PUT /v1/subscriptions/{id}` with the mirror of its sealed use; one retry after a
//   concurrent write. `renameSubscription`, `noteSubscription`, `logoutSubscription` (drops the token) and
//   `setSubscriptionUse` (`null` = measure only) build on it. The primary record is never changed here
//   (`invalid_argument`). All of them take a record of either program: its signed header names the kind it is sealed
//   under again (ADR-1882 as amended on 2026-12-27).
// - `removeSubscription`: `DELETE /v1/subscriptions/{id}` (`404` counts as done).
// - KOR-73 (ADR-100): a further subscription may hold its own `mailbox` (the body of `credentials/mailbox.json`,
//   sealed like the rest; only its address leaves this module). A device that announced `subscriptions.parallel`
//   (`subscriptionDevices().parallel`) gets the new path: `createSubscription` writes the record before its login
//   (no token, kind `oauth_login`, label, note, mailbox and use with its mirror, `expected_version` 0), the login is
//   automatic with the record's own mailbox, may carry the data of a new account (`account`) and is posted with the
//   subscription as its `slot`, so several logins run side by side (`addSubscriptions`: one login per entry, all at
//   once, each with its own outcome). Every login root to such a device says `extended: true` (this client reads
//   `verify`, `reason` and the new stages). `setSubscriptionMailbox` sets or removes the mailbox of an existing one. A
//   login that needs the new path (own mailbox, record first, registration) is refused for an older device
//   (`no_device_available`); otherwise the single login of KOR-69 stays (no record first, no slot).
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
  currentKey,
  isHeaderTime,
  isOwnMailbox,
  isProgramSubscriptionBody,
  listOwnKeys,
  type OwnKey,
  ownKeys,
  sealingKey,
} from './records';
import { type OrgKey, orgAuthorKey, orgDeviceKeys, orgKeys } from './orgkeys';
import { isContractUse, MAX_ORGS, type SubscriptionUse } from './use';
import { authorKey, connectDevices, type DeviceChoice } from '../github/connection';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { PROGRAM_KIND, programEmail } from '../subscriptions/addresses';
import { type Consent, EMAIL_RE, isLabel } from '../requests/bodies';
import {
  type Capability,
  devicesFor,
  eligibleDevices,
  type PreparedRequest,
  prepareRequest,
  RequestError,
  type RequestsContext,
  submitRequest,
} from '../requests/client';
import { logsIncomplete } from '../store/slices/orgs';
import type { TasksContext } from '../tasks/pull';
import { meOrgs } from '../account/session';
import { need as listedNeed } from '../subscriptions/subscriptions';
import { type LoginMode, startProgramLogin } from './login';

export { MAX_ORGS, type SubscriptionUse };
export const KIND = 'claude_subscription';
/** A device that runs the login of a subscription (`can`, which the hub computes from `subscriptions`). */
export const LOGIN: Capability = 'subscription_login';
/** A device that runs logins side by side, each with the subscription's own mailbox (KOR-73, ADR-100). */
export const PARALLEL: Capability = 'subscription_parallel';
/** The second agent program's subscription login (`program.login`): a device whose runner announced `login.program` -
 *  it handles the kind and the program's login command is there (`agent_hub.requests.purposes`). */
export const PROGRAM_LOGIN: Capability = 'program_login';
/** ... with the options of `PARALLEL` (`login.program_options`). */
export const PROGRAM_PARALLEL: Capability = 'program_parallel';
/** Where the user revokes a token at the provider (the platform cannot). */
export const REVOKE_URL = 'https://claude.ai/settings';
const CONCURRENT = new Set(['version_conflict', 'epoch_stale']);
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const TOKEN_RE = /^[!-~]{1,4096}$/;
const KINDS = ['setup_token', 'login_token', 'oauth_login'];
const PLAN_RE = /^[A-Za-z0-9_.-]{1,64}$/;
const SCOPE_RE = /^[a-z_:]{1,64}$/;
const MAX_SCOPES = 32;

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
 *  `unchecked`: an author the logs do not name while a log of the user's orgs, or the platform log one of them needs,
 *  is missing - no verdict yet. */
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
  readonly primary: boolean;
  readonly status: SubscriptionStatus;
  /** The crypto or form code of an `unverifiable` record. */
  readonly code: string | null;
  readonly name: string | null;
  readonly note: string | null;
  readonly email: string | null;
  /** `null` for the primary record (own sessions) and for an unverifiable one. */
  readonly use: SubscriptionUse | null;
  readonly reading: SubscriptionReading | null;
  /** The address of the subscription's own mailbox (never its password), null without one. */
  readonly mailbox: string | null;
  /** What only a subscription of an organization carries (`core/subscriptions/orgmanage.ts`); absent for an own one. */
  readonly owned?: OrgOwned;
}

/** The agent program a subscription belongs to, by its provider family (`providerName`). */
export type Program = 'claude' | 'openai';
export const PROGRAMS: readonly Program[] = ['claude', 'openai'];

/** What a device must be able to do for a login of each program: a plain one, and one with the options (own mailbox,
 *  registration, several side by side). */
export const PURPOSES: Readonly<Record<Program, { readonly login: Capability; readonly parallel: Capability }>> = {
  claude: { login: LOGIN, parallel: PARALLEL },
  openai: { login: PROGRAM_LOGIN, parallel: PROGRAM_PARALLEL },
};

export interface OrgOwned {
  readonly org: string;
  readonly program: Program;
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

/** The length of a text as JSON Schema counts it (code points). */
const chars = (value: string): number => [...value].length;
const matches =
  (pattern: RegExp) =>
  (value: unknown): boolean =>
    typeof value === 'string' && pattern.test(value);
const isAddress = (value: unknown): boolean => typeof value === 'string' && value.length <= 254 && EMAIL_RE.test(value);
const isText =
  (least: number, most: number) =>
  (value: unknown): boolean =>
    typeof value === 'string' && chars(value) >= least && chars(value) <= most;
const isContractLabel =
  (most: number) =>
  (value: unknown): boolean =>
    // eslint-disable-next-line no-control-regex
    isText(1, most)(value) && !/[\u0000-\u001f]/.test(value as string);

/** The check of each field of `contracts/credentials/claude_subscription.json`: its type, pattern, lengths (code
 *  points), enum (never coerced), bounds and, for `use` and `mailbox`, their own fields. */
const CONTRACT: Readonly<Record<string, (value: unknown) => boolean>> = {
  token: matches(TOKEN_RE),
  email: (value) => value === null || isAddress(value),
  kind: (value) => typeof value === 'string' && KINDS.includes(value),
  expires_at: isHeaderTime,
  refresh_token: matches(TOKEN_RE),
  scopes: (value) => Array.isArray(value) && value.length <= MAX_SCOPES && value.every(matches(SCOPE_RE)),
  subscription_type: matches(PLAN_RE),
  rate_limit_tier: matches(PLAN_RE),
  relogin: (value) => value === 'renewal_refused',
  name: isContractLabel(64),
  note: isContractLabel(500),
  use: isContractUse,
  mailbox: isOwnMailbox,
};
const REQUIRED = ['email', 'kind'];

/** A body of `contracts/credentials/claude_subscription.json` (also of a further subscription), every constraint of
 *  it: an object with the required fields, no field the contract does not name and each field as `CONTRACT` checks it
 *  (`expires_at` in the time form of a signed header, `isHeaderTime`). The one check of the contract in this client:
 *  the writers of the addresses admit only such a body. */
export function isSubscriptionRecord(value: unknown): value is Record<string, unknown> {
  return (
    isRecord(value) &&
    REQUIRED.every((key) => Object.hasOwn(value, key)) &&
    Object.entries(value).every(([key, found]) => Object.hasOwn(CONTRACT, key) && CONTRACT[key]!(found))
  );
}

// --- the list ---

interface Meta {
  readonly id: string;
  readonly primary: boolean;
  readonly reading: unknown;
  /** The hub's `need` of the record (`GET /v1/me/subscriptions`), absent from an older hub. */
  readonly need?: unknown;
}

const isMeta = (value: unknown): boolean =>
  isRecord(value) &&
  typeof value.id === 'string' &&
  typeof value.primary === 'boolean' &&
  Number.isSafeInteger(value.version) &&
  (value.reading === null || isRecord(value.reading));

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

/** `GET /v1/me/subscriptions` (its own records only: the rows of other owners without their use and tasks,
 *  `shared=brief`, SUB-SHARED-BRIEF); a malformed answer is `unavailable`. */
export async function listSubscriptions(context: RequestsContext): Promise<Meta[]> {
  const body = await context.client.request('GET', '/v1/me/subscriptions?shared=brief');
  if (!isRecord(body) || !Array.isArray(body.subscriptions) || !body.subscriptions.every(isMeta)) {
    throw new HubError('unavailable', 200);
  }
  return body.subscriptions as Meta[];
}

/** `GET /v1/subscriptions/{id}`, or null when the record is gone. */
export async function fetchSubscription(context: RequestsContext, id: string): Promise<unknown> {
  try {
    return await context.client.request('GET', `/v1/subscriptions/${encodeURIComponent(id)}`);
  } catch (error) {
    if (error instanceof HubError && error.code === 'not_found') return null;
    throw error;
  }
}

/** The check of the sealed body of a subscription of `kind`, null for any other kind. */
function bodyCheck(kind: unknown): ((value: unknown) => boolean) | null {
  if (kind === KIND) return isSubscriptionRecord;
  return kind === PROGRAM_KIND ? isProgramSubscriptionBody : null;
}

export interface OpenedSubscription {
  readonly header: Fields;
  /** The kind the signed header names: `KIND` or `PROGRAM_KIND`. */
  readonly kind: string;
  readonly primary: boolean;
  readonly body: Record<string, unknown>;
}

/** Verifies and opens the hub's answer for the own subscription `id` (module comment), or with `org` for one of that
 *  organization the user is an active admin of (ADR-1892): owned by the organization, written by a reader of its key
 *  (`orgAuthorKey`), opened with its key (`keys` of `orgKeys`). */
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
  const check = bodyCheck(header.kind);
  if (found.owner_id !== owner || header.id !== id || header.owner !== owner || check === null)
    refuse('header_invalid');
  const sigKey =
    (org === undefined
      ? authorKey(context.store, userId, identity, header.author)
      : orgAuthorKey(context.store, org, header.author)) ?? refuse('author_not_writer');
  const checked = await verifyCredential(record, sigKey);
  const secret = keys.find((item) => item.epoch === checked.epoch)?.key ?? refuse('epoch_stale');
  const body = parseJson(await openCredential(secret, record, sigKey));
  if (!check(body)) refuse('params_invalid');
  const kind = checked.kind as string;
  return { header: checked, kind, primary: found.primary === true, body: body as Record<string, unknown> };
}

const errorCode = (error: unknown): string =>
  error instanceof RequestError || error instanceof HubError ? error.code : 'unverifiable';

async function entryOf(
  context: RequestsContext,
  meta: Meta,
  keys: readonly OwnKey[],
  incomplete: boolean,
): Promise<Subscription | null> {
  const answer = await fetchSubscription(context, meta.id);
  if (answer === null) return null;
  const reading = readingOf(meta.reading);
  const base = { id: meta.id, primary: meta.primary, reading };
  let opened: OpenedSubscription;
  try {
    opened = await openSubscription(context, meta.id, answer, keys);
  } catch (error) {
    const blank = { name: null, note: null, email: null, use: null, mailbox: null };
    const code = errorCode(error);
    // an author the logs do not name is no verdict while a log is missing (`unchecked`, ADR-082 section 9.14)
    const status = code === 'author_not_writer' && incomplete ? 'unchecked' : 'unverifiable';
    return { ...base, ...blank, status, code };
  }
  const { body } = opened;
  // whether a login is needed is the hub's `need` (a blocker asks the owner), never a guess from the reading (owner
  // rule 2026-12-10; the hub names the need of an unreadable reading itself, `store.need_of`)
  const found = listedNeed(meta.need);
  let status: SubscriptionStatus = 'logged_in';
  if (body.token === undefined) status = 'not_logged_in';
  else if (found !== null && found.blocker !== null) status = 'login_needed';
  const use = isUse(body.use) ? body.use : { pool: false, orgs: [] };
  return {
    ...base,
    status,
    code: null,
    name: textOr(body.name),
    note: textOr(body.note),
    email: textOr(body.email),
    use: meta.primary ? null : use,
    mailbox: isMailbox(body.mailbox) ? body.mailbox.email : null,
  };
}

/** Every own subscription (module comment), most room first. */
export async function loadSubscriptions(context: RequestsContext): Promise<Subscription[]> {
  const listed = await listSubscriptions(context);
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) refuse('unauthorized');
  const keys = listed.length === 0 ? [] : await ownKeys(context, userId, identity);
  const { me, orgs } = context.store.getState();
  const incomplete = logsIncomplete(
    orgs,
    meOrgs(me.profile).map((item) => item.org_id),
  );
  const found: Subscription[] = [];
  for (const meta of listed) {
    const entry = await entryOf(context, meta, keys, incomplete);
    if (entry !== null) found.push(entry);
  }
  const room = (item: Subscription) => item.reading?.weekPercent ?? Number.POSITIVE_INFINITY;
  return found.sort((a, b) => room(a) - room(b) || Number(a.id > b.id) - Number(a.id < b.id));
}

// --- the login on a device ---

/** The devices that may log a further subscription of `program` in (module comment) and the preselected one. */
export async function subscriptionDevices(
  context: TasksContext,
  program: Program = 'claude',
): Promise<{
  readonly devices: readonly DeviceChoice[];
  readonly preselected: string | null;
  /** The preselected device runs logins side by side with the subscription's own mailbox (KOR-73). */
  readonly parallel: boolean;
}> {
  const { login, parallel } = PURPOSES[program];
  const found = await connectDevices(context, login);
  const devices = found.devices.filter((item) => item.can.includes(login));
  const chosen = devices.find((item) => item.device === found.preselected);
  return { devices, preselected: found.preselected, parallel: chosen?.can.includes(parallel) === true };
}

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
 *  the agent tool chooses alike) and, when none is preselected, why (`noDeviceCause`; read only then). The primary
 *  login of the settings and the login of a further subscription use it. */
export async function loginDevices(
  context: TasksContext,
  program: Program = 'claude',
): Promise<{
  readonly devices: readonly DeviceChoice[];
  readonly preselected: string | null;
  readonly parallel: boolean;
  readonly cause: NoDeviceCause;
}> {
  const found = await subscriptionDevices(context, program);
  const cause = found.preselected === null ? await noDeviceCause(context, PURPOSES[program].login) : null;
  return { ...found, cause };
}

/** `startProgramLogin` of the user's primary subscription of the second program; automatic (with the stored mailbox)
 *  only on a device that takes the options (`no_device_available` for another one). */
export async function startPrimaryProgramLogin(
  context: RequestsContext,
  device: string,
  mode: LoginMode,
): Promise<PreparedRequest> {
  if (mode === 'manual') return startProgramLogin(context, device);
  const able = (await eligibleDevices(context)).some(
    (item) => item.device_id === device && item.can.includes(PROGRAM_PARALLEL),
  );
  if (!able) refuse('no_device_available');
  return startProgramLogin(context, device, { mode });
}

/** Whether an online eligible device runs logins side by side (KOR-73: the hub prefers one for that purpose), read
 * without assigning a device: the forms of the settings and of "My subscriptions" ask it when they open, which must not
 * place a device (`subscriptionDevices` may, at the start of a login). `null`: no device serves the user yet – the
 * start places one and finds out. */
export async function parallelAvailable(
  context: RequestsContext,
  program: Program = 'claude',
): Promise<boolean | null> {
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

/** What a new further subscription holds (KOR-73): label, note, address, own mailbox and use. Without a label it is
 *  titled by its address. */
export interface NewRecord {
  readonly name?: string;
  readonly note?: string;
  readonly email?: string;
  readonly mailbox?: Mailbox;
  readonly orgs?: readonly string[];
}

export interface LoginInput {
  /** The program of the subscription (default the first one). */
  readonly program?: Program;
  readonly subscriptionId: string;
  readonly mode: LoginMode;
  readonly name?: string;
  readonly note?: string;
  readonly email?: string;
  /** KOR-73, a parallel device only: the data of a new account (automatic). */
  readonly account?: Account;
  /** KOR-73, a parallel device only: the record to write before the login (a new subscription); the second program's
   *  device stores it with the login (module comment), one with a label and a note alone every device takes. */
  readonly create?: NewRecord;
  /** KOR-73: the subscription holds its own mailbox – automatic on a parallel device, the relay otherwise. */
  readonly ownMailbox?: boolean;
}

const trimmed = (value: string | undefined): string | undefined => {
  const text = value?.trim();
  return text === undefined || text === '' ? undefined : text;
};

/** The sealed body of a new record (`createSubscription`); `invalid_argument` when it breaks the contract. */
export function newRecordBody(input: NewRecord): Record<string, unknown> {
  const orgs = [...new Set(input.orgs ?? [])].sort();
  const body: Record<string, unknown> = {
    email: trimmed(input.email) ?? null,
    kind: 'oauth_login',
  };
  const name = trimmed(input.name);
  if (name !== undefined) body.name = name;
  const note = trimmed(input.note);
  if (note !== undefined) body.note = note;
  if (input.mailbox !== undefined) body.mailbox = { ...input.mailbox };
  if (orgs.length > 0) body.use = { pool: false, orgs };
  if (!isSubscriptionRecord(body)) refuse('invalid_argument');
  return body;
}

/** Writes a new further subscription without a token (module comment); `PUT` with `expected_version` 0. A record
 * that exists already (a retry after the write went through) is left as it is. */
export async function createSubscription(context: RequestsContext, id: string, input: NewRecord): Promise<void> {
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) refuse('unauthorized');
  if ((await fetchSubscription(context, id)) !== null) return;
  const body = newRecordBody(input);
  const latest = await currentKey(context, userId, identity);
  const header = newHeader({
    id,
    owner: userId,
    kind: KIND,
    version: 1,
    epoch: latest.epoch,
    author: userId,
    ts: formatTime(context.now()),
  });
  const record = await sealCredential(latest.key, header, bodyJson(body), identity.sig.privateKey);
  const use = isUse(body.use) ? body.use : { pool: false, orgs: [] };
  await context.client.request('PUT', `/v1/subscriptions/${encodeURIComponent(id)}`, {
    body: { record, expected_version: 0, use },
  });
}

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
  program: Program = 'claude',
): Promise<{
  readonly devices: readonly DeviceChoice[];
  readonly preselected: string | null;
  readonly parallel: boolean;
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
  return { devices, preselected, parallel: chosen?.can.includes(PURPOSES[program].parallel) === true, cause };
}

/** Seals and posts the login of a further subscription of either program to `device` (module comment); with `org` the
 *  login of that organization's subscription by an active admin (ADR-1892: the request names the organization, its
 *  device holds the organization's key; no record is written here - a new `subscriptionId` is a new subscription of the
 *  organization, which the device stores with its label and note). */
export async function startSubscriptionLogin(
  context: RequestsContext,
  device: string,
  input: LoginInput,
  parallel = false,
  org?: string,
): Promise<PreparedRequest> {
  if (org !== undefined && (input.create !== undefined || input.account !== undefined)) refuse('invalid_argument');
  if (input.program === 'openai') return startSecondLogin(context, device, input, parallel, org);
  // a subscription with its own mailbox, a record written first and a registration need a device that reads them
  const extended = input.ownMailbox === true || input.create !== undefined || input.account !== undefined;
  if (extended && !parallel) refuse('no_device_available');
  const mode: LoginMode = input.ownMailbox === true ? 'automatic' : input.mode;
  const body: Record<string, unknown> = { mode, subscription_id: input.subscriptionId };
  if (parallel) body.extended = true;
  for (const field of ['name', 'note', 'email'] as const) {
    const value = trimmed(input[field]);
    if (value !== undefined && (field !== 'email' || mode === 'automatic')) body[field] = value;
  }
  if (mode === 'automatic' && input.account !== undefined) body.account = accountBody(input.account);
  const request = { device, kind: 'claude.login' as const, body, ...(org !== undefined && { org }) };
  // the body is checked and sealed before the record is written, so a refused body leaves no empty record
  const prepared = await prepareRequest(context, parallel ? { ...request, slot: input.subscriptionId } : request);
  if (input.create !== undefined) await createSubscription(context, input.subscriptionId, input.create);
  await submitRequest(context, prepared);
  return prepared;
}

/** `startSubscriptionLogin` of the second program (module comment): a login with nothing but a label and a note goes to
 *  every device in the form it takes, one with an option only to a device that takes them. */
async function startSecondLogin(
  context: RequestsContext,
  device: string,
  input: LoginInput,
  parallel: boolean,
  org: string | undefined,
): Promise<PreparedRequest> {
  const given = { name: input.name, note: input.note, email: input.email, ...input.create };
  const mailbox = input.create?.mailbox;
  if (mailbox !== undefined && !isMailbox(mailbox)) refuse('invalid_argument');
  const mode: LoginMode = input.ownMailbox === true || mailbox !== undefined ? 'automatic' : input.mode;
  if (mode === 'automatic' && !parallel) refuse('no_device_available');
  const record: Record<string, unknown> = {};
  for (const field of ['name', 'note', 'email'] as const) {
    const value = trimmed(given[field]);
    if (value !== undefined && (field !== 'email' || mode === 'automatic')) record[field] = value;
  }
  if (mailbox !== undefined) record.mailbox = { ...mailbox };
  if (mode === 'automatic' && input.account !== undefined) record.account = accountBody(input.account);
  return startProgramLogin(context, device, {
    ...(org !== undefined && { org }),
    subscriptionId: input.subscriptionId,
    ...(parallel && { mode, extended: true as const }),
    record,
  });
}

/** What is left once a login of `input` is done: the use of a new subscription of the second program, whose record its
 *  device stored just now (the first program's was written with it). A repetition changes nothing. */
export async function finishLogin(context: RequestsContext, input: LoginInput): Promise<void> {
  const orgs = input.create?.orgs ?? [];
  if (input.program === 'openai' && orgs.length > 0)
    await setSubscriptionUse(context, input.subscriptionId, { pool: false, orgs });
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
  readonly program?: Program;
  readonly record: NewRecord;
  readonly account?: Account;
}

export type BatchStarted =
  | { readonly subscriptionId: string; readonly prepared: PreparedRequest }
  | { readonly subscriptionId: string; readonly error: string };

/** The rows of one batch at most: the subscriptions a user may hold (`agent_hub.credentials.records`). */
export const MAX_BATCH = 200;

/** The requests of one start of a batch: the record read (`GET /v1/subscriptions/{id}`), the own keys
 *  (`GET /v1/wraps`), the record written, the login posted and the first read of its row (`watchRequest`). */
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

/** One start of a batch: refused for the rate (`rate_limited`), it waits the refusal's `Retry-After` and tries again,
 *  `START_ATTEMPTS` times in all (the record is written once: a further attempt finds it, `createSubscription`). */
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
        return { subscriptionId: input.subscriptionId, error: errorCode(error) };
      await wait((error.retryAfter ?? RATE_RETRY_FALLBACK_S) * 1000);
    }
  }
}

/** The login of one entry of a batch: automatic with its own mailbox, else by the person. */
export function batchInput(subscriptionId: string, entry: BatchEntry): LoginInput {
  return {
    ...(entry.program !== undefined && { program: entry.program }),
    subscriptionId,
    mode: entry.record.mailbox === undefined ? 'manual' : 'automatic',
    create: entry.record,
    ...(entry.account !== undefined && { account: entry.account }),
  };
}

/** Starts one login per entry on a parallel device (module comment), one after another `START_SPACING_MS` apart; each
 *  entry has its own outcome, reported as it is known (`onStarted`); once `active` says false no further one starts. */
export async function addSubscriptions(
  context: RequestsContext,
  device: string,
  entries: readonly BatchEntry[],
  options: BatchOptions = {},
): Promise<BatchStarted[]> {
  const wait = options.wait ?? pause;
  const found: BatchStarted[] = [];
  for (const [index, entry] of entries.entries()) {
    if (index > 0) await wait(START_SPACING_MS);
    if (options.active?.() === false) break;
    const started = await startOne(context, device, batchInput(newSubscriptionId(), entry), wait);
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
 *  empty use), an organization's without one keeps the mirror the hub holds (it serves that organization). */
export function useMirror(
  body: Readonly<Record<string, unknown>>,
  org: string | undefined,
): { readonly use?: SubscriptionUse } {
  if (isUse(body.use)) return { use: body.use };
  return org === undefined ? { use: { pool: false, orgs: [] } } : {};
}

async function changeOnce(
  context: RequestsContext,
  id: string,
  edit: Edit,
  org?: string,
): Promise<boolean> {
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) refuse('unauthorized');
  const answer = (await fetchSubscription(context, id)) ?? refuse('not_found');
  const keys = await changeKeys(context, userId, identity, org);
  const opened = await openSubscription(context, id, answer, keys.opening, org);
  if (opened.primary || (answer as Record<string, unknown>).primary !== false) refuse('invalid_argument');
  const body = { ...opened.body };
  edit(body, opened.kind);
  // an edit the kind's contract does not allow is never sealed
  if (bodyCheck(opened.kind)?.(body) !== true) refuse('invalid_argument');
  const latest = keys.latest;
  const version = opened.header.version as number;
  const header = newHeader({
    id,
    owner: org ?? userId,
    kind: opened.kind,
    version: version + 1,
    epoch: latest.epoch,
    author: userId,
    ts: formatTime(context.now()),
  });
  const record = await sealCredential(latest.key, header, bodyJson(body), identity.sig.privateKey);
  try {
    await context.client.request('PUT', `/v1/subscriptions/${encodeURIComponent(id)}`, {
      body: { record, expected_version: version, ...useMirror(body, org) },
    });
    return true;
  } catch (error) {
    if (error instanceof HubError && CONCURRENT.has(error.code)) return false;
    throw error;
  }
}

/** Changes an own further subscription (module comment), or with `org` one of that organization the user is an
 *  active admin of (ADR-1892: sealed under the organization's newest epoch, the user its author). */
export async function changeSubscription(
  context: RequestsContext,
  id: string,
  edit: Edit,
  org?: string,
): Promise<void> {
  if (await changeOnce(context, id, edit, org)) return;
  if (!(await changeOnce(context, id, edit, org))) refuse('version_conflict');
}

/** A change of a subscription's sealed body; `kind` is the kind of its record. */
export type Edit = (body: Record<string, unknown>, kind?: string) => void;

/** What the owner set and the login did not: a logged-out record of the second program keeps it. */
const OWNER_FIELDS = ['name', 'note', 'use', 'mailbox'];

/** Drops everything of a login of the second program but what its owner set, with why there is no token. */
export const refusedLogin: Edit = (body) => {
  for (const key of Object.keys(body)) if (!OWNER_FIELDS.includes(key)) delete body[key];
  body.relogin = 'logged_out';
};

/** The body of a logged-out login of the second program: what its owner set and the account's address stay (the tool's
 *  `subscriptions logout`). */
export const loggedOut: Edit = (body) => {
  const email = programEmail(body);
  refusedLogin(body);
  if (email !== null) body.email = email;
};

/** The edit of a new name (both programs' records hold it alike); `invalid_argument` for one the contract refuses. */
export function nameEdit(name: string): Edit {
  if (!isLabel(name.trim(), 64)) refuse('invalid_argument');
  return (body) => {
    body.name = name.trim();
  };
}

/** The edit of the note: sets it, or removes it for an empty text. */
export function noteEdit(note: string): Edit {
  const text = note.trim();
  if (text !== '' && !isLabel(text, 500)) refuse('invalid_argument');
  return (body) => {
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

export function renameSubscription(context: RequestsContext, id: string, name: string, org?: string): Promise<void> {
  return changeSubscription(context, id, nameEdit(name), org);
}

/** Sets the note, or removes it for an empty text. */
export function noteSubscription(context: RequestsContext, id: string, note: string, org?: string): Promise<void> {
  return changeSubscription(context, id, noteEdit(note), org);
}

export function logoutSubscription(context: RequestsContext, id: string, org?: string): Promise<void> {
  return changeSubscription(
    context,
    id,
    (body, kind) => {
      if (kind === PROGRAM_KIND) return loggedOut(body);
      // nothing left that a device could renew (ADR-092)
      delete body.token;
      delete body.refresh_token;
      delete body.relogin;
    },
    org,
  );
}

/** Sets the own mailbox of a further subscription, or removes it (`null`); with `org` of that organization's
 *  subscription (ADR-1892: every active admin changes it alike). */
export function setSubscriptionMailbox(
  context: RequestsContext,
  id: string,
  mailbox: Mailbox | null,
  org?: string,
): Promise<void> {
  return changeSubscription(context, id, mailboxEdit(mailbox), org);
}

/** The use of a further subscription; `null` or nothing allowed = measure only. */
export function setSubscriptionUse(context: RequestsContext, id: string, use: SubscriptionUse | null): Promise<void> {
  const orgs = [...new Set(use?.orgs ?? [])].sort();
  const wanted = { pool: use?.pool ?? false, orgs };
  if (!isUse(wanted)) refuse('invalid_argument');
  return changeSubscription(context, id, (body) => {
    delete body.use;
    if (wanted.pool || wanted.orgs.length > 0) body.use = wanted;
  });
}

export async function removeSubscription(context: RequestsContext, id: string): Promise<void> {
  try {
    await context.client.request('DELETE', `/v1/subscriptions/${encodeURIComponent(id)}`);
  } catch (error) {
    if (!(error instanceof HubError) || error.code !== 'not_found') throw error;
  }
}
