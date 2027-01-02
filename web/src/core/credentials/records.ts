// The user's credential records (06-web.md section 8.2, 03-api.md section 4.8, 04-crypto.md section 4.4): build them
// under the user's current credential key `CK`, store, list, open and delete them. Everything confidential is
// encrypted and opened here; only the non-secret summary of a record (`summarize`) leaves this module – tokens, API
// keys and passwords never reach the store or the UI.
//
// - `ownKeys`/`listOwnKeys`: the user's own `CK` self-wraps (`GET /v1/wraps?scope=cred&scope_id=<me>`): wrapped for the
//   user by the user or its active agent (signature checked with that key), opened with the own X25519 key; newest
//   epoch first, with the hub's `created_at` of the wrap (the start of the epoch, used by the rotation job). An epoch
//   only a former agent of the user wrapped (ADR-082 section 9.5) is taken for opening existing records alone
//   (`opening`: listing them and the rotation that re-encrypts them under a new epoch the user creates), never for new
//   records nor as the current epoch, and only when it is not above the newest own epoch: a former agent never
//   introduces an epoch (`beyond`, ADR-082 section 9.15). Wraps that do not verify or open, or of a stranger, are
//   skipped.
// - `sealingKey`/`currentKey`: the newest of those own epochs, which new and re-sealed records go under; one only an
//   agent of the user wrapped above the user's own newest epoch only while the log of every org of the user is
//   verified and not blocked (`logsIncomplete`: a missing or blocked log may hold that agent's revocation), else
//   `epoch_stale` and nothing is sealed (ADR-082 section 9.15).
// - `sealRecord`: the record of a body (`crypto/credential.ts`): header `{v, alg, id, owner, kind, version, epoch,
//   author, ts}` + fresh salt and nonce, encrypted under `CK_epoch`, signed by the author.
// - `openRecord`: owner = the user, kind as asked, author the user, a device the verified logs entitle to the user's
//   `CK` or the user's active, not revoked agent (ADR-082 section 9.5; a caller may widen this, `AuthorKeys`), signature, `CK` of the record's epoch, and a body exactly as
//   `contracts/credentials/<kind>.json` allows it (`params_invalid` otherwise); a subscription also with any mailbox of
//   its own and with fields of a later version (`readableBody`), which a change never drops (`wholeRefusal`).
// - `putCredential`: `PUT /v1/me/credentials/{kind}` with `expected_version` (0 = create; an update keeps the stored
//   record ID, HUB-13); a `409 version_conflict` (another browser or device wrote in between) is retried once with
//   the stored version, only over the record that was read first (`ReadFirst`): another one in its place is
//   `version_conflict`, and nothing is written. A subscription is written again only over a continuation of the one
//   read first (`repeats`): a login that took its place, or the place of none, is `subscription_replaced`, a removed
//   one `not_found`. A stored subscription without a signature the hub can compare is never replaced
//   (`signature_invalid`). A subscription's record is stored only with its account's address in the same request
//   (`address.ts`, ADR-1892 section 6e): `address_required` without one, and nothing is sent. A new token of a
//   subscription of either kind keeps the owner's words and the mailbox of the record it replaces (`withKept`,
//   PR-3381), as every login on a device does, and names its owner when it has a name or a note and serves them (`withSaidUse`).
//   `storeCredential` says as well whether the stored login serves the own sessions, by the body it sealed, and whether
//   it replaced one that renewed itself, by the body it opened for that.
// - `deleteCredential`: `DELETE /v1/me/credentials/{kind}`; `404` counts as done.
// - `loadCredentials`: the list (`GET /v1/me/credentials`) with every record opened and summarized, into the
//   `credentials` slice; of reads that overlap the one begun last counts, whichever ends last (`setCredentials`).
import { meOrgs } from '../account/session';
import { isUuid7, uuid7 } from '../encoding/ids';
import { bodyJson, parseJson } from '../encoding/json';
import { parseTime } from '../encoding/time';
import { CryptoError } from '../crypto/errors';
import { KINDS, newHeader, openCredential, sealCredential, verifyCredential } from '../crypto/credential';
import type { Fields } from '../crypto/fields';
import type { Identity } from '../crypto/keys';
import type { Secret } from '../crypto/secret';
import type { Sealed } from '../crypto/signed';
import { unwrapKey, verifyWrap } from '../crypto/wrap';
import { authorKey, formerAgentKey, isGithubBody, selfWrapperKey } from '../github/connection';
import { CRED } from '../log/wraps';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { EMAIL_RE } from '../requests/bodies';
import { type RequestsContext, RequestError } from '../requests/client';
import { ADDRESS_REQUIRED, addressFields, bodyEmail, ownOrgs, tokenAddress } from './address';
import { beginCredentials, type CredentialEntry, setCredentials } from '../store/slices/credentials';
import { logsIncomplete } from '../store/slices/orgs';
import type { Store } from '../store/store';
import { ownStored } from '../subscriptions/addresses';
import { isSubscriptionKind, type SubscriptionKind } from '../subscriptions/kinds';
import { putKnown } from '../subscriptions/newer';
import {
  checkContinues,
  hasSignature,
  type Held,
  heldOf,
  NEWER_RECORD,
  NOT_WRITTEN_WHOLE,
  signedAt,
  SUBSCRIPTION_REPLACED,
  unchanged,
} from '../subscriptions/replaced';
import { isInstructionsBody, isMissionBody, isRepositoriesBody, isStateBody, missionEntries } from './mission-body';
import { isTelegramBotBody } from './telegram-body';
import { hasWords, isContractUse, servesOwn, soleUse, type SubscriptionUse } from './use';

export type CredentialKind =
  | 'github'
  | 'anthropic_api_key'
  | 'claude_subscription'
  | 'mailbox'
  | 'dfx_debug'
  | 'personal_rules'
  | 'kas'
  | 'cloudflare_pages'
  | 'telegram_bot'
  | 'openai_api_key'
  | 'openai_subscription'
  | 'orchestrator_mission'
  | 'orchestrator_repositories'
  | 'orchestrator_instructions'
  | 'orchestrator_state';
export const CREDENTIAL_KINDS = KINDS as readonly CredentialKind[];

export const isCredentialKind = (value: unknown): value is CredentialKind =>
  (CREDENTIAL_KINDS as readonly unknown[]).includes(value);

function refuse(code: string): never {
  throw new RequestError(code);
}

// --- bodies (contracts/credentials/*.json) ---

const PRINTABLE_RE = /^[!-~]{1,4096}$/;
const HOST_RE = /^[A-Za-z0-9.-]{1,253}$/;
const IMAP_USER_RE = /^[ -~]{1,256}$/;
const MAILBOX_KEYS = [
  'imap_host',
  'imap_port',
  'imap_user',
  'imap_password',
  'oauth',
  'email',
  'name',
  'purpose',
  'use',
  // ADR-904 stage S2a: the SMTP server of mail.send (set with the agent tool; a change in the web keeps them)
  'smtp_host',
  'smtp_port',
  'smtp_saves_sent',
];

const isPort = (value: unknown): boolean =>
  Number.isSafeInteger(value) && (value as number) >= 1 && (value as number) <= 65535;

/**
 * The optional SMTP fields of a mailbox body (ADR-904 stage S2a): each absent or of its form, and none with `oauth` -
 * the SMTP sign-in is the IMAP password, so only the password form carries them (contracts/credentials/mailbox.json).
 */
const smtpValid = (value: Record<string, unknown>): boolean =>
  (value.smtp_host === undefined || (typeof value.smtp_host === 'string' && HOST_RE.test(value.smtp_host))) &&
  (value.smtp_port === undefined || isPort(value.smtp_port)) &&
  (value.smtp_saves_sent === undefined || typeof value.smtp_saves_sent === 'boolean') &&
  (value.oauth === undefined ||
    (value.smtp_host === undefined && value.smtp_port === undefined && value.smtp_saves_sent === undefined));
const OAUTH_KEYS = ['token_url', 'authorize_url', 'client_id', 'client_secret', 'refresh_token', 'scope', 'provider'];
const OAUTH_PROVIDERS: readonly unknown[] = ['microsoft', 'google'];
const OAUTH_URL_RE = /^https:\/\/[A-Za-z0-9.-]{1,253}(:[0-9]{1,5})?(\/[!-~]{0,1024})?$/;
const OAUTH_TEXT_RE = /^[!-~]{1,512}$/;
const OAUTH_SCOPE_RE = /^[!-~]([ -~]{0,1022}[!-~])?$/;

const keysAre = (value: Record<string, unknown>, keys: readonly string[]): boolean =>
  Object.keys(value).sort().join(',') === [...keys].sort().join(',');

export const isEmail = (value: unknown): value is string =>
  typeof value === 'string' && value.length <= 254 && EMAIL_RE.test(value);

export interface ApiKeyBody {
  readonly key: string;
}

/**
 * The provider's own sign-in of a mailbox (ADR-904 stage S2c): made once by its owner with `agent-platform mailbox
 * signin`; the web client shows that a mailbox signs in this way and never shows or makes one.
 */
export interface MailboxOAuth {
  readonly token_url: string;
  readonly authorize_url?: string;
  readonly client_id: string;
  readonly client_secret?: string;
  readonly refresh_token: string;
  readonly scope?: string;
  /** The preset of `mailbox signin --provider` (`microsoft`, `google`). */
  readonly provider?: string;
}

export interface MailboxBody {
  readonly imap_host: string;
  readonly imap_port: number;
  readonly imap_user: string;
  /** Exactly one of `imap_password` and `oauth` (ADR-904 stage S2c). */
  readonly imap_password?: string;
  readonly oauth?: MailboxOAuth;
  readonly email: string;
  /** KOR-74 (ADR-099 section 2): optional. */
  readonly name?: string;
  readonly purpose?: string;
  readonly use?: { readonly wgs: readonly string[] };
  /** ADR-904 stage S2a: optional, the SMTP server of `mail.send`. */
  readonly smtp_host?: string;
  readonly smtp_port?: number;
  readonly smtp_saves_sent?: boolean;
}

/** `setup_token`: a long-lived token of `claude setup-token`; `login_token`: the access token of the local Claude Code
 *  login, transferred by the user's agent tool, with its expiry (ADR-056 section 7); `oauth_login`: the full login a
 *  device made (ADR-092). */
export const SUBSCRIPTION_ORIGINS = ['setup_token', 'login_token', 'oauth_login'] as const;
export type SubscriptionOrigin = (typeof SUBSCRIPTION_ORIGINS)[number];

/** The subscription login of the first agent program (`contracts/credentials/claude_subscription.json`): a token its
 *  owner pasted or, as `oauth_login`, the login a device made and renews; no token once it needs a new login. `name`,
 *  `note`, `use` and `mailbox` are the owner's, as in the second program's body (`ProgramSubscriptionBody`). */
export interface SubscriptionBody {
  readonly token?: string;
  readonly email: string | null;
  readonly kind: SubscriptionOrigin;
  readonly expires_at?: string;
  /** When the login itself ends (`loginEndOf`), absent while nobody told it. */
  readonly login_ends_at?: string;
  readonly refresh_token?: string;
  readonly scopes?: readonly string[];
  readonly subscription_type?: string;
  readonly rate_limit_tier?: string;
  readonly relogin?: 'renewal_refused';
  readonly name?: string;
  readonly note?: string;
  readonly use?: SubscriptionUse;
  /** The subscription's own mailbox for the automatic login (`isOwnMailbox`). */
  readonly mailbox?: unknown;
}

/** The user's personal harness rules (ADR-344): Markdown loaded into every new session of the user. */
export interface PersonalRulesBody {
  readonly text: string;
}

/** The `text` bound of `contracts/credentials/personal_rules.json` (characters as JSON Schema counts them). */
export const RULES_MAX_CHARS = 20000;

/** A `text` of the contract: 1 to `RULES_MAX_CHARS` characters (code points), not only white space, no NUL. */
export const isRulesText = (value: unknown): value is string =>
  typeof value === 'string' &&
  [...value].length >= 1 &&
  [...value].length <= RULES_MAX_CHARS &&
  value.trim() !== '' &&
  !value.includes('\u0000');

export const isPersonalRulesBody = (value: unknown): value is PersonalRulesBody =>
  isRecord(value) && keysAre(value, ['text']) && isRulesText(value.text);

export const isApiKeyBody = (value: unknown): value is ApiKeyBody =>
  isRecord(value) && keysAre(value, ['key']) && typeof value.key === 'string' && PRINTABLE_RE.test(value.key);

const isPassword = (value: unknown): boolean =>
  typeof value === 'string' && [...value].length >= 1 && [...value].length <= 1024;

const textOf = (value: Record<string, unknown>, key: string, pattern: RegExp, optional: boolean): boolean => {
  const found = value[key];
  return found === undefined ? optional : typeof found === 'string' && pattern.test(found);
};

/** `oauth` exactly as `contracts/credentials/mailbox.json` allows it (ADR-904 stage S2c). */
export const isOAuth = (value: unknown): value is MailboxOAuth =>
  isRecord(value) &&
  Object.keys(value).every((key) => OAUTH_KEYS.includes(key)) &&
  textOf(value, 'token_url', OAUTH_URL_RE, false) &&
  textOf(value, 'authorize_url', OAUTH_URL_RE, true) &&
  textOf(value, 'client_id', OAUTH_TEXT_RE, false) &&
  textOf(value, 'client_secret', OAUTH_TEXT_RE, true) &&
  textOf(value, 'refresh_token', PRINTABLE_RE, false) &&
  textOf(value, 'scope', OAUTH_SCOPE_RE, true) &&
  (value.provider === undefined || OAUTH_PROVIDERS.includes(value.provider));

/** Exactly one sign-in: an IMAP password or the provider's own (`oauth`). */
const signsIn = (value: Record<string, unknown>): boolean =>
  value.oauth === undefined
    ? isPassword(value.imap_password)
    : value.imap_password === undefined && isOAuth(value.oauth);

/** The name of a mailbox (`contracts/credentials/mailbox.json`, ADR-099 section 2). */
export const MAILBOX_NAME_RE = /^[a-z0-9][a-z0-9._-]{0,63}$/;
export const PURPOSE_MAX = 500;
/** At most this many workgroups in a mailbox's release (`use.wgs`). */
const MAX_MAILBOX_WGS = 50;

const isPurpose = (value: unknown): boolean =>
  typeof value === 'string' && value !== '' && [...value].length <= PURPOSE_MAX;

/** The release of a mailbox: at most `MAX_MAILBOX_WGS` workgroup IDs (the clients write each once). */
export const isMailboxUse = (value: unknown): value is { readonly wgs: readonly string[] } =>
  isRecord(value) &&
  keysAre(value, ['wgs']) &&
  Array.isArray(value.wgs) &&
  value.wgs.length <= MAX_MAILBOX_WGS &&
  value.wgs.every(isUuid7);

/** The body exactly as `contracts/credentials/mailbox.json` allows it (`name`, `purpose`, `use` optional). */
export const isMailboxBody = (value: unknown): value is MailboxBody =>
  isRecord(value) &&
  Object.keys(value).every((key) => MAILBOX_KEYS.includes(key)) &&
  textOf(value, 'name', MAILBOX_NAME_RE, true) &&
  (value.purpose === undefined || isPurpose(value.purpose)) &&
  (value.use === undefined || isMailboxUse(value.use)) &&
  typeof value.imap_host === 'string' &&
  HOST_RE.test(value.imap_host) &&
  isPort(value.imap_port) &&
  smtpValid(value) &&
  typeof value.imap_user === 'string' &&
  IMAP_USER_RE.test(value.imap_user) &&
  signsIn(value) &&
  isEmail(value.email);

/** A time in the form of a signed header (`parseTime`), as the contracts' `common.json#/$defs/time` names it. */
export const isHeaderTime = (value: unknown): boolean => {
  try {
    parseTime(value);
    return true;
  } catch {
    return false;
  }
};

/** When the login in the opened body of a subscription of either program ends (Unix ms, `login_ends_at`), also of one the
 *  provider refused to renew, whose refusal is compared with it; null for a body its owner logged out or that does not
 *  say. */
export const loginEndOf = (body: Readonly<Record<string, unknown>>): number | null =>
  (body.token !== undefined || body.relogin === 'renewal_refused') && isHeaderTime(body.login_ends_at)
    ? Date.parse(String(body.login_ends_at))
    : null;

/** The subscription login of the second agent program (`contracts/credentials/openai_subscription.json`), a record
 *  under `CK` like `claude_subscription` (the owner decision of 2026-12-14, ADR-1027): a token its owner pasted, with
 *  its expiry when the login names one, or the program's device-code login of a device (`kind: "oauth_login"` with
 *  the refresh token and the account), renewed by the measuring device; `relogin` when the renewal was refused or its
 *  owner logged it out (no token then: log in again). `name`, `note` and `email` (ADR-1882 as amended on 2026-12-24)
 *  are the owner's label, remark and account address, kept by every writer that seals the record again. */
export interface ProgramSubscriptionBody {
  readonly token?: string;
  readonly refresh_token?: string;
  readonly account_id?: string;
  readonly expires_at?: string;
  /** When the login itself ends, as in the first program's body (`loginEndOf`). */
  readonly login_ends_at?: string;
  readonly kind?: 'oauth_login';
  readonly relogin?: 'renewal_refused' | 'logged_out';
  readonly name?: string;
  readonly note?: string;
  readonly email?: string;
  /** Whom the subscription also serves, as in the first program's body (ADR-1882 as amended on 2026-12-27). */
  readonly use?: SubscriptionUse;
  /** The subscription's own mailbox for the automatic login, as in the first program's body (`isOwnMailbox`). */
  readonly mailbox?: unknown;
}

/** The own mailbox of a subscription of either program (`contracts/credentials/mailbox.json#/$defs/mailbox`): exactly
 *  its five fields, an IMAP password alone. */
export const isOwnMailbox = (value: unknown): boolean =>
  isRecord(value) &&
  Object.keys(value).length === 5 &&
  typeof value.imap_host === 'string' &&
  HOST_RE.test(value.imap_host) &&
  isPort(value.imap_port) &&
  typeof value.imap_user === 'string' &&
  IMAP_USER_RE.test(value.imap_user) &&
  isPassword(value.imap_password) &&
  isEmail(value.email);

const PROGRAM_SUBSCRIPTION_KEYS = [
  'token',
  'refresh_token',
  'account_id',
  'expires_at',
  'login_ends_at',
  'kind',
  'relogin',
  'name',
  'note',
  'email',
  'use',
  'mailbox',
];
const LONG_TOKEN_RE = /^[!-~]{1,16384}$/;
const ACCOUNT_ID_RE = /^[A-Za-z0-9._:-]{1,128}$/;
/** A text of the contract: 1 to `most` characters (code points) without a control character. */
const isLabelText =
  (most: number) =>
  (found: unknown): boolean =>
    // eslint-disable-next-line no-control-regex
    typeof found === 'string' && found !== '' && [...found].length <= most && !/[\u0000-\u001f]/.test(found);

const optional = (value: unknown, check: (found: unknown) => boolean): boolean => value === undefined || check(value);
const longToken = (found: unknown): boolean => typeof found === 'string' && LONG_TOKEN_RE.test(found);

export const isProgramSubscriptionBody = (value: unknown): value is ProgramSubscriptionBody =>
  isRecord(value) &&
  Object.keys(value).every((key) => PROGRAM_SUBSCRIPTION_KEYS.includes(key)) &&
  (value.token !== undefined || value.relogin !== undefined) &&
  optional(value.token, longToken) &&
  optional(value.refresh_token, longToken) &&
  optional(value.account_id, (found) => typeof found === 'string' && ACCOUNT_ID_RE.test(found)) &&
  optional(value.expires_at, isHeaderTime) &&
  optional(value.login_ends_at, isHeaderTime) &&
  optional(value.kind, (found) => found === 'oauth_login') &&
  optional(value.relogin, (found) => found === 'renewal_refused' || found === 'logged_out') &&
  optional(value.name, isLabelText(64)) &&
  optional(value.note, isLabelText(500)) &&
  optional(value.email, isEmail) &&
  optional(value.use, isContractUse) &&
  optional(value.mailbox, isOwnMailbox);

/** The `openai_subscription` body of a form (the token trimmed, the expiry only when given, the account's address as
 *  the token itself names it), or null when the contract does not allow it or the token names none. */
export function programSubscriptionBody(token: string, expiresAt: string): ProgramSubscriptionBody | null {
  const email = tokenAddress(token.trim());
  if (email === null) return null;
  const expiry = expiresAt.trim();
  const body = {
    token: token.trim(),
    email,
    ...(expiry !== '' && { expires_at: expiry }),
  };
  return isProgramSubscriptionBody(body) ? body : null;
}

const matches =
  (pattern: RegExp) =>
  (found: unknown): boolean =>
    typeof found === 'string' && pattern.test(found);
const PLAN_RE = /^[A-Za-z0-9_.-]{1,64}$/;
const SCOPE_RE = /^[a-z_:]{1,64}$/;
const MAX_SCOPES = 32;

/** The check of each field of `contracts/credentials/claude_subscription.json`: its type, pattern, lengths (code
 *  points), enum (never coerced), bounds and, for `use` and `mailbox`, their own fields. */
const SUBSCRIPTION_CONTRACT: Readonly<Record<string, (value: unknown) => boolean>> = {
  token: matches(PRINTABLE_RE),
  email: (value) => value === null || isEmail(value),
  kind: (value) => (SUBSCRIPTION_ORIGINS as readonly unknown[]).includes(value),
  expires_at: isHeaderTime,
  login_ends_at: isHeaderTime,
  refresh_token: matches(PRINTABLE_RE),
  scopes: (value) => Array.isArray(value) && value.length <= MAX_SCOPES && value.every(matches(SCOPE_RE)),
  subscription_type: matches(PLAN_RE),
  rate_limit_tier: matches(PLAN_RE),
  relogin: (value) => value === 'renewal_refused',
  name: isLabelText(64),
  note: isLabelText(500),
  use: isContractUse,
  mailbox: isOwnMailbox,
};

/** A body of `contracts/credentials/claude_subscription.json`, of the primary and of a further subscription alike: the
 *  required fields, no field the contract does not name and each field as `SUBSCRIPTION_CONTRACT` checks it. The one
 *  check of the contract in this client. */
export const isSubscriptionBody = (value: unknown): value is SubscriptionBody =>
  isRecord(value) &&
  ['email', 'kind'].every((key) => Object.hasOwn(value, key)) &&
  Object.entries(value).every(
    ([key, found]) => Object.hasOwn(SUBSCRIPTION_CONTRACT, key) && SUBSCRIPTION_CONTRACT[key]!(found),
  );

/** The body of a long-lived token of the first provider entered by hand (`setup-token` of its program; both texts
 *  trimmed), or null when the contract does not allow it or no address is entered: such a token names neither its account
 *  nor an expiry, and no subscription is stored without its address (ADR-1892 section 6e). */
export function longTokenBody(token: string, email: string): SubscriptionBody | null {
  const body = { token: token.trim(), email: email.trim(), kind: 'setup_token' };
  return isSubscriptionBody(body) ? body : null;
}

/** The DFX debug sign-in (ADR-110 section 2): wallet address, signature, API URL and the release to workgroups. */
export interface DfxDebugBody {
  readonly address: string;
  readonly signature: string;
  readonly api_url: string;
  readonly use?: { readonly wgs: readonly string[] };
}

const WALLET_RE = /^[!-~]{1,256}$/;
const API_URL_RE = /^https:\/\/[A-Za-z0-9.-]{1,253}(:[0-9]{1,5})?(\/[A-Za-z0-9._~-]{1,64}){0,8}$/;
const UUID7_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

const isRelease = (value: unknown): boolean =>
  isRecord(value) &&
  keysAre(value, ['wgs']) &&
  Array.isArray(value.wgs) &&
  value.wgs.length <= 50 &&
  value.wgs.every((wg) => typeof wg === 'string' && UUID7_RE.test(wg)) &&
  new Set(value.wgs).size === value.wgs.length;

export const isDfxDebugBody = (value: unknown): value is DfxDebugBody =>
  isRecord(value) &&
  (Object.hasOwn(value, 'use')
    ? keysAre(value, ['address', 'signature', 'api_url', 'use']) && isRelease(value.use)
    : keysAre(value, ['address', 'signature', 'api_url'])) &&
  typeof value.address === 'string' &&
  WALLET_RE.test(value.address) &&
  typeof value.signature === 'string' &&
  PRINTABLE_RE.test(value.signature) &&
  typeof value.api_url === 'string' &&
  API_URL_RE.test(value.api_url);

/** The login of the user's KAS account at the mail provider (`subscriptions mailbox --from-kas` of the agent tool,
 *  11-agent-access.md section 8.4): a user's record is written by the agent tool only; the web lists, rotates and
 *  deletes it. While the hub has `org_kas` and `org_subscriptions` on (`orgKasOn`), the login belongs to the organization, whose admins store it in the web
 *  too (`orgkas.ts`). */
export interface KasBody {
  readonly login: string;
  readonly password: string;
  /** Only in an organization's record: the reservation of the login by one running takeover of the agent tool
   *  (`subscriptions mailbox --from-kas`, ADR-418 as amended); no secret, never shown with the password. */
  readonly takeover?: KasTakeover;
}

export interface KasTakeover {
  readonly by: string;
  readonly run: string;
  readonly until: string;
}

/** The bounds of `contracts/credentials/kas.json`: the login's characters and the password's (code points). */
export const KAS_LOGIN_MAX = 32;
export const KAS_PASSWORD_MAX = 1024;
const KAS_LOGIN_RE = new RegExp(`^[a-z0-9]{1,${KAS_LOGIN_MAX}}$`);

/** The field `takeover` of `contracts/credentials/kas.json`; its `until` a header time that is a real calendar date
 *  (`isHeaderTime`, i.e. `parseTime`, as the agent tool's `parse_time` and the contract's pattern of `takeover.until`
 *  take it: no February 30, February 29 only in a leap year). */
const isKasTakeover = (value: unknown): value is KasTakeover =>
  isRecord(value) &&
  keysAre(value, ['by', 'run', 'until']) &&
  typeof value.by === 'string' &&
  UUID7_RE.test(value.by) &&
  typeof value.run === 'string' &&
  UUID7_RE.test(value.run) &&
  typeof value.until === 'string' &&
  isHeaderTime(value.until);

export const isKasBody = (value: unknown): value is KasBody =>
  isRecord(value) &&
  (keysAre(value, ['login', 'password']) ||
    (keysAre(value, ['login', 'password', 'takeover']) && isKasTakeover(value.takeover))) &&
  typeof value.login === 'string' &&
  KAS_LOGIN_RE.test(value.login) &&
  typeof value.password === 'string' &&
  [...value.password].length >= 1 &&
  [...value.password].length <= KAS_PASSWORD_MAX;

/** The Cloudflare API token for Pages deployments (ADR-524 section 2): token, account ID, the projects the platform may
 *  deploy to and the release to workgroups. Written by the agent tool only; the web lists, rotates and deletes it and
 *  never shows the token or the account. */
export interface CloudflarePagesBody {
  readonly api_token: string;
  readonly account_id: string;
  readonly projects: readonly string[];
  readonly use?: { readonly wgs: readonly string[] };
}

const ACCOUNT_RE = /^[0-9a-f]{32}$/;
const PROJECT_RE = /^[a-z0-9][a-z0-9-]{0,57}$/;

const isProjects = (value: unknown): boolean =>
  Array.isArray(value) &&
  value.length >= 1 &&
  value.length <= 50 &&
  value.every((project) => typeof project === 'string' && PROJECT_RE.test(project)) &&
  new Set(value).size === value.length;

export const isCloudflarePagesBody = (value: unknown): value is CloudflarePagesBody =>
  isRecord(value) &&
  (Object.hasOwn(value, 'use')
    ? keysAre(value, ['api_token', 'account_id', 'projects', 'use']) && isRelease(value.use)
    : keysAre(value, ['api_token', 'account_id', 'projects'])) &&
  typeof value.api_token === 'string' &&
  PRINTABLE_RE.test(value.api_token) &&
  typeof value.account_id === 'string' &&
  ACCOUNT_RE.test(value.account_id) &&
  isProjects(value.projects);

export const MAILBOX_FIELDS = ['imap_host', 'imap_port', 'imap_user', 'imap_password', 'email'] as const;
export type MailboxForm = Readonly<Record<(typeof MAILBOX_FIELDS)[number], string>>;

/** The `mailbox` body of a form (texts trimmed except the password, port as a number), or null if not allowed. */
export function mailboxBody(values: MailboxForm): MailboxBody | null {
  const port = values.imap_port.trim();
  const body = {
    imap_host: values.imap_host.trim(),
    imap_port: /^[0-9]{1,5}$/.test(port) ? Number(port) : 0,
    imap_user: values.imap_user.trim(),
    imap_password: values.imap_password,
    email: values.email.trim(),
  };
  return isMailboxBody(body) ? body : null;
}

const BODY_CHECKS: Readonly<Record<CredentialKind, (value: unknown) => boolean>> = {
  github: (value) => isGithubBody(value) && Number.isFinite(Date.parse(value.created_at)),
  anthropic_api_key: isApiKeyBody,
  claude_subscription: isSubscriptionBody,
  mailbox: isMailboxBody,
  dfx_debug: isDfxDebugBody,
  personal_rules: isPersonalRulesBody,
  kas: isKasBody,
  cloudflare_pages: isCloudflarePagesBody,
  telegram_bot: isTelegramBotBody,
  openai_api_key: isApiKeyBody,
  openai_subscription: isProgramSubscriptionBody,
  orchestrator_mission: isMissionBody,
  orchestrator_repositories: isRepositoriesBody,
  orchestrator_instructions: isInstructionsBody,
  orchestrator_state: isStateBody,
};

/** Whether `body` is exactly what `contracts/credentials/<kind>.json` allows. */
export function validBody(kind: CredentialKind, body: unknown): boolean {
  return BODY_CHECKS[kind](body);
}

type Parts = Readonly<Record<string, readonly string[]>>;
/** Every field the contract of a subscription of any kind names, and the ones inside its parts. */
const NAMED_FIELDS: readonly string[] = [...Object.keys(SUBSCRIPTION_CONTRACT), ...PROGRAM_SUBSCRIPTION_KEYS];
const NAMED_INSIDE: Parts = { use: ['pool', 'orgs'] };
const NAMED_IN_MAILBOX: Parts = { use: ['wgs'], oauth: OAUTH_KEYS };

/** The fields `names` of `value`, and of each of `parts` in it its own ones; what is no object stays for the check. */
const onlyNamed = (value: Record<string, unknown>, names: readonly string[], parts: Parts): Record<string, unknown> =>
  Object.fromEntries(
    Object.entries(value)
      .filter(([name]) => names.includes(name))
      .map(([name, found]) => {
        const inside = parts[name];
        return [name, inside !== undefined && isRecord(found) ? onlyNamed(found, inside, {}) : found];
      }),
  );

/** The body of a subscription without the fields no contract names, those a later version added, also inside `use` and
 *  `mailbox`. One that only the contract of the other kind names stays, so the check of the own kind refuses it. The
 *  twin of `named_part` in `agent_platform.subscriptions`. */
export function namedPart(body: Record<string, unknown>): Record<string, unknown> {
  const found = onlyNamed(body, NAMED_FIELDS, NAMED_INSIDE);
  if (!isRecord(found.mailbox)) return found;
  return { ...found, mailbox: onlyNamed(found.mailbox, MAILBOX_KEYS, NAMED_IN_MAILBOX) };
}

/** Whether a stored body of `kind` can be read: as `validBody`, but the login of a subscription of either kind also with
 *  fields a later version added and with any mailbox of `contracts/credentials/mailbox.json` as its own one (a name, an
 *  SMTP server or the provider's sign-in, say): the agent tool stored such ones, and their logins work. The twin of
 *  `readable` in `agent_platform.subscriptions`. A body is written only as `validBody` allows it. */
export function readableBody(kind: CredentialKind, body: unknown): body is Record<string, unknown> {
  if (!isSubscriptionKind(kind)) return validBody(kind, body);
  if (!isRecord(body)) return false;
  const { mailbox, ...login } = namedPart(body);
  return validBody(kind, login) && (mailbox === undefined || isMailboxBody(mailbox));
}

/** Why a change of the opened `body` of a subscription (`readableBody`) is not written, null for one of the contract,
 *  which this client writes back whole: `NOT_WRITTEN_WHOLE` when its own mailbox alone holds more, so the change can be
 *  made once that mailbox is removed, else `NEWER_RECORD`. */
export function wholeRefusal(kind: CredentialKind, body: Readonly<Record<string, unknown>>): string | null {
  const { mailbox: _mailbox, ...login } = body;
  if (validBody(kind, body)) return null;
  return validBody(kind, login) ? NOT_WRITTEN_WHOLE : NEWER_RECORD;
}

/** Whether a device can sign in with the own mailbox of an opened subscription: every device reads it with its password
 *  (`mailbox_fields` of `agent_runner.login.automation`), none with the provider's sign-in (`oauth`). Without one the
 *  login of the subscription is by link and code. */
export const mailboxSignsIn = (mailbox: unknown): boolean =>
  isRecord(mailbox) && typeof mailbox.imap_password === 'string';

/** Where the login of a subscription comes from: what its record says, a login a device made (`oauth_login`), or
 *  `pasted_token` for a record that says nothing. */
export type LoginOrigin = SubscriptionOrigin | NonNullable<ProgramSubscriptionBody['kind']> | 'pasted_token';

/** What of an opened record may be shown: never a token, key or password. */
export type Summary =
  | { readonly kind: 'github'; readonly login: string }
  | { readonly kind: 'anthropic_api_key' }
  /** The own login of either provider. */
  | {
      readonly kind: SubscriptionKind;
      /** The address of its account (`bodyEmail`), null when the record names none. */
      readonly email: string | null;
      /** Null for a login that ended and whose record keeps no word of where it came from (a logout removes it). */
      readonly origin: LoginOrigin | null;
      /** Header time of the token's expiry, null when the record states none. */
      readonly expiresAt: string | null;
      /** Why the login ended whatever its expiry says, null while the record names no such reason. */
      readonly relogin: NonNullable<ProgramSubscriptionBody['relogin']> | null;
      /** The record holds an own mailbox a device can sign in with (`mailboxSignsIn`); absent otherwise. */
      readonly mailbox?: true;
      /** No device gives it to its person's own sessions (`leavesOwnOut`); else absent. */
      readonly ownSessions?: false;
    }
  | { readonly kind: 'mailbox'; readonly email: string; readonly host: string }
  | { readonly kind: 'dfx_debug'; readonly apiUrl: string; readonly wgs: readonly string[] }
  | { readonly kind: 'personal_rules'; readonly characters: number }
  | { readonly kind: 'kas'; readonly login: string }
  | { readonly kind: 'cloudflare_pages'; readonly projects: readonly string[]; readonly wgs: readonly string[] }
  /** Nothing of the Telegram bot: its one place is the settings section "Telegram" (rule E-61). */
  | { readonly kind: 'telegram_bot' }
  | { readonly kind: 'openai_api_key' }
  /** The mission of the user's orchestrators: the length of a text, the number of entries of a list. */
  | { readonly kind: 'orchestrator_mission' | 'orchestrator_state'; readonly characters: number }
  | { readonly kind: 'orchestrator_repositories' | 'orchestrator_instructions'; readonly entries: number };

/** Whether no device gives the owner's primary record to the owner's own sessions: its stored use does not name the
 *  owner, or a record of the first provider has a name or a note and no use (`operator.serves_owner` of the runner). */
export function leavesOwnOut(kind: SubscriptionKind, body: Readonly<Record<string, unknown>>, owner: string): boolean {
  if (body.use !== undefined) return !servesOwn(body.use as SubscriptionUse, owner);
  return kind === 'claude_subscription' && hasWords(body);
}

/** `body` as a token entered by hand seals it (ADR-1882, "Built: a token entered by hand seals whom it serves"): one
 *  with a name or a note and no use that serves its owner says so with the owner's use, because only there a missing
 *  use means something else for each provider (`leavesOwnOut`). One that serves nobody without a use stays without: a
 *  sealed nobody is a choice of its owner, which a move to an organization keeps, where one without a use serves that
 *  organization (`servedBy` of `subscriptions/transfer.ts`). One without a name, a note and a use serves its owner for
 *  every provider and stays without: a runner from before `own_words` takes a record with a use for a further one. */
function withSaidUse(
  kind: SubscriptionKind,
  body: Readonly<Record<string, unknown>>,
  owner: string,
): Readonly<Record<string, unknown>> {
  if (body.use !== undefined || !hasWords(body) || leavesOwnOut(kind, body, owner)) return body;
  return { ...body, use: soleUse(owner) };
}

/** The non-secret part of a checked body (`validBody`) of a record of `owner`. */
export function summarize(kind: CredentialKind, body: unknown, owner: string | null = null): Summary {
  const value = body as Record<string, unknown>;
  if (isSubscriptionKind(kind)) {
    const login = value as unknown as SubscriptionBody | ProgramSubscriptionBody;
    // the first program's record says no reason after a logout: it holds no token
    const relogin = login.relogin ?? (login.token === undefined ? 'logged_out' : null);
    return {
      kind,
      email: bodyEmail(kind, value),
      origin: login.kind ?? (relogin === null ? 'pasted_token' : null),
      expiresAt: login.expires_at ?? null,
      relogin,
      ...(mailboxSignsIn(value.mailbox) && { mailbox: true }),
      ...(owner !== null && leavesOwnOut(kind, value, owner) && { ownSessions: false }),
    };
  }
  switch (kind) {
    case 'github':
      return { kind, login: value.login as string };
    case 'anthropic_api_key':
    case 'openai_api_key':
    case 'telegram_bot':
      return { kind };
    case 'mailbox':
      return { kind, email: value.email as string, host: value.imap_host as string };
    case 'dfx_debug':
      return { kind, apiUrl: value.api_url as string, wgs: (value as unknown as DfxDebugBody).use?.wgs ?? [] };
    case 'orchestrator_repositories':
    case 'orchestrator_instructions':
      return { kind, entries: missionEntries(value) };
    case 'orchestrator_mission':
    case 'orchestrator_state':
    case 'personal_rules':
      return { kind, characters: [...(value.text as string)].length };
    case 'kas':
      return { kind, login: value.login as string };
    case 'cloudflare_pages': {
      const pages = value as unknown as CloudflarePagesBody;
      return { kind, projects: pages.projects, wgs: pages.use?.wgs ?? [] };
    }
  }
}

// --- the credential key ---

export interface OwnKey {
  readonly epoch: number;
  readonly key: Secret;
  /** Unix ms of the hub's `created_at` of the self-wrap (null when the hub gave none). */
  readonly createdAt: number | null;
}

const createdAt = (value: unknown): number | null => {
  const parsed = typeof value === 'string' ? Date.parse(value) : NaN;
  return Number.isFinite(parsed) ? parsed : null;
};

/** The user's `CK`s as `listOwnKeys` finds them. */
export interface OwnKeys {
  /** Self-wraps by the user or its active agent, newest epoch first: the epochs the browser builds on. */
  readonly keys: OwnKey[];
  /** `keys` and the epochs only a former agent of the user wrapped that are not above the newest of `keys`: for opening
   *  existing records, never for new ones and never as the start of the current epoch (ADR-082 sections 9.5, 9.15). */
  readonly opening: OwnKey[];
  /** The epochs only a former agent of the user wrapped above the newest of `keys`, newest first: they open nothing,
   *  and the rotation deletes a record under one of them (ADR-082 section 9.15). */
  readonly beyond: readonly number[];
  /** The newest epoch of any self-wrap the hub lists (also one this browser does not take; 0 without one). */
  readonly listed: number;
  /** The newest epoch of `keys` the user itself wrapped (0 without one): an epoch above it only an active agent wrapped,
   *  and whether that agent is active is a verdict only over the logs of every org of the user (ADR-082 section 9.15). */
  readonly userEpoch: number;
}

/** The user's `CK` self-wraps that verify and open, by their wrapper (module comment). */
export async function listOwnKeys(context: RequestsContext, userId: string, identity: Identity): Promise<OwnKeys> {
  const body = await context.client.request('GET', `/v1/wraps?scope=cred&scope_id=${encodeURIComponent(userId)}`);
  const wraps = isRecord(body) && Array.isArray(body.wraps) ? body.wraps.filter(isRecord) : [];
  const own = wraps
    .filter((w) => w.scope === CRED && w.scope_id === userId && w.recipient_id === userId)
    .filter((w) => Number.isSafeInteger(w.epoch) && (w.epoch as number) >= 1 && typeof w.wrap === 'string')
    .sort((a, b) => (b.epoch as number) - (a.epoch as number));
  const found = new Map<number, OwnKey>();
  const former = new Map<number, OwnKey>();
  let userEpoch = 0;
  for (const wrap of own) {
    const epoch = wrap.epoch as number;
    if (found.has(epoch)) continue;
    const slot = { scope: CRED, scope_id: userId, epoch, recipient: userId };
    try {
      const trusted = selfWrapperKey(context.store, userId, identity, wrap.wrapped_by);
      const wrapper = trusted ?? formerAgentKey(context.store, userId, wrap.wrapped_by) ?? refuse('author_not_writer');
      await verifyWrap(wrapper, slot, wrap.wrap as string, wrap.sig);
      const key = {
        epoch,
        key: await unwrapKey(identity.kem, slot, wrap.wrap as string),
        createdAt: createdAt(wrap.created_at),
      };
      (trusted === null ? former : found).set(epoch, key);
      if (wrap.wrapped_by === userId) userEpoch = Math.max(userEpoch, epoch);
    } catch {
      // a wrap that does not verify or open is skipped (another one of the epoch may)
    }
  }
  const keys = [...found.values()];
  // a former agent never introduces an epoch: one above the newest own epoch opens nothing (ADR-082 section 9.15)
  const bound = keys[0]?.epoch ?? 0;
  const formerOnly = [...former.values()].filter((key) => !found.has(key.epoch));
  const opening = [...keys, ...formerOnly.filter((key) => key.epoch <= bound)].sort((a, b) => b.epoch - a.epoch);
  const beyond = formerOnly.filter((key) => key.epoch > bound).map((key) => key.epoch);
  return { keys, opening, beyond, listed: (own[0]?.epoch as number | undefined) ?? 0, userEpoch };
}

/** The user's own `CK`s the browser builds on, newest epoch first (`listOwnKeys`). */
export async function ownKeys(context: RequestsContext, userId: string, identity: Identity): Promise<OwnKey[]> {
  return (await listOwnKeys(context, userId, identity)).keys;
}

/** The own `CK` records are sealed under (module comment), or `epoch_stale`. */
export function sealingKey(store: Store, owned: Pick<OwnKeys, 'keys' | 'userEpoch'>): OwnKey {
  const latest = owned.keys[0] ?? refuse('epoch_stale');
  if (latest.epoch > owned.userEpoch) {
    // only an agent of the user wrapped it: whether that agent is still active is a verdict only over every log
    const { me, orgs } = store.getState();
    const ids = meOrgs(me.profile).map((item) => item.org_id);
    if (logsIncomplete(orgs, ids)) refuse('epoch_stale');
  }
  return latest;
}

/** The own `CK` records are sealed under (`sealingKey`), or `epoch_stale` when none opens. */
export async function currentKey(context: RequestsContext, userId: string, identity: Identity): Promise<OwnKey> {
  return sealingKey(context.store, await listOwnKeys(context, userId, identity));
}

// --- records ---

export interface SealInput {
  readonly id: string;
  readonly owner: string;
  readonly kind: CredentialKind;
  readonly version: number;
  readonly epoch: number;
  readonly author: string;
  readonly ts: string;
  readonly key: Secret;
  readonly body: unknown;
  /** The body is the opened one of the record sealed again (a rotation): it is kept as it is, so what can be read
   *  (`readableBody`) is enough. */
  readonly unchanged?: true;
  readonly signer: CryptoKey;
  /** Fixed salt and nonce (test vectors only). */
  readonly saltNonce?: readonly [Uint8Array, Uint8Array];
}

/** A credential record (module comment); `params_invalid` for a body the kind does not allow. */
export function sealRecord(input: SealInput): Promise<Sealed> {
  const allowed = input.unchanged === true ? readableBody : validBody;
  if (!allowed(input.kind, input.body)) refuse('params_invalid');
  const header = newHeader({
    id: input.id,
    owner: input.owner,
    kind: input.kind,
    version: input.version,
    epoch: input.epoch,
    author: input.author,
    ts: input.ts,
  });
  return sealCredential(input.key, header, bodyJson(input.body), input.signer, input.saltNonce);
}

/** The signing key of a record's author, or null when the author may not have written it. */
export type AuthorKeys = (author: unknown, header: Fields) => Uint8Array | null;

export interface Opened {
  readonly header: Fields;
  readonly body: unknown;
  readonly summary: Summary;
}

/** Verifies the author and the signature of a record of `kind`: its owner, its header and the author's key. */
async function verified(
  context: RequestsContext,
  kind: CredentialKind,
  record: unknown,
  authors?: AuthorKeys,
): Promise<{ readonly owner: string; readonly header: Fields; readonly sigKey: Uint8Array }> {
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) refuse('unauthorized');
  const header = isRecord(record) && isRecord(record.header) ? (record.header as Fields) : {};
  if (header.owner !== userId || header.kind !== kind) refuse('header_invalid');
  const resolve: AuthorKeys = authors ?? ((author) => authorKey(context.store, userId, identity, author));
  const sigKey = resolve(header.author, header) ?? refuse('author_not_writer');
  return { owner: userId, header: await verifyCredential(record, sigKey), sigKey };
}

/** Verifies and opens a record of `kind` (module comment); `keys` are the user's own `CK`s by epoch. */
export async function openRecord(
  context: RequestsContext,
  kind: CredentialKind,
  record: unknown,
  keys: readonly OwnKey[],
  authors?: AuthorKeys,
): Promise<Opened> {
  const { owner, header: checked, sigKey } = await verified(context, kind, record, authors);
  const key = keys.find((item) => item.epoch === checked.epoch)?.key ?? refuse('epoch_stale');
  const body = parseJson(await openCredential(key, record, sigKey));
  if (!readableBody(kind, body)) refuse('params_invalid');
  return { header: checked, body, summary: summarize(kind, body, owner) };
}

/** An item of `GET /v1/me/credentials`. */
export interface ListedCredential {
  readonly kind: CredentialKind;
  readonly version: number;
  readonly epoch: number;
  readonly updatedAt: string;
}

const isListed = (
  value: unknown,
): value is { kind: CredentialKind; version: number; epoch: number; updated_at: string } =>
  isRecord(value) &&
  isCredentialKind(value.kind) &&
  Number.isSafeInteger(value.version) &&
  (value.version as number) >= 1 &&
  Number.isSafeInteger(value.epoch) &&
  (value.epoch as number) >= 1 &&
  typeof value.updated_at === 'string';

/** `GET /v1/me/credentials`, sorted by kind; a malformed answer is `unavailable`. */
export async function listCredentials(context: RequestsContext): Promise<ListedCredential[]> {
  const body = await context.client.request('GET', '/v1/me/credentials');
  if (!isRecord(body) || !Array.isArray(body.credentials) || !body.credentials.every(isListed)) {
    throw new HubError('unavailable', 200);
  }
  return body.credentials
    .map((item) => ({ kind: item.kind, version: item.version, epoch: item.epoch, updatedAt: item.updated_at }))
    .sort((a, b) => CREDENTIAL_KINDS.indexOf(a.kind) - CREDENTIAL_KINDS.indexOf(b.kind));
}

/** `GET /v1/me/credentials/{kind}`: the stored record, or null when there is none. */
export async function fetchRecord(context: RequestsContext, kind: CredentialKind): Promise<unknown> {
  try {
    const body = await context.client.request('GET', `/v1/me/credentials/${kind}`);
    return isRecord(body) ? (body.record ?? null) : null;
  } catch (error) {
    if (error instanceof HubError && error.code === 'not_found') return null;
    throw error;
  }
}

/** The code of a record that could not be opened (crypto and refusals keep theirs). */
export const openCode = (error: unknown): string =>
  error instanceof CryptoError || error instanceof RequestError ? error.code : 'unavailable';

/** The summary of an opened subscription login by its account's address: the one the hub holds when the body names none
 *  (`ownStored`), null when it holds none either - such a login is not listed (ADR-1892 section 6e). An address that
 *  could not be read is not "none". */
async function namedSummary(
  context: RequestsContext,
  kind: CredentialKind,
  { header, body, summary }: Awaited<ReturnType<typeof openRecord>>,
  keys: readonly OwnKey[],
): Promise<Summary | null> {
  if (!isSubscriptionKind(kind) || bodyEmail(kind, body) !== null) return summary;
  const record = { id: String(header.id), version: header.version as number, owner: String(header.owner) };
  const found = await ownStored(context, record, keys).catch(() => ({ email: null, missing: false }));
  if (found.missing) return null;
  // the summary of a subscription of either provider has its address (`summarize`)
  const named = summary as Extract<Summary, { kind: SubscriptionKind }>;
  return { ...named, email: found.email };
}

/** Loads, opens and summarizes every record into the `credentials` slice (module comment). The answer is what the slice
 *  holds then: a read that a later one overtook answers what that one found (`setCredentials`). */
export async function loadCredentials(context: RequestsContext): Promise<readonly CredentialEntry[]> {
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) refuse('unauthorized');
  const read = beginCredentials(context.store);
  const listed = await listCredentials(context);
  const keys = listed.length === 0 ? [] : (await listOwnKeys(context, userId, identity)).opening;
  const entries: CredentialEntry[] = [];
  for (const item of listed) {
    const record = await fetchRecord(context, item.kind);
    if (record === null) continue;
    try {
      const opened = await openRecord(context, item.kind, record, keys);
      const summary = await namedSummary(context, item.kind, opened, keys);
      if (summary !== null) entries.push({ ...item, status: 'verified', summary, code: null });
    } catch (error) {
      entries.push({ ...item, status: 'unverifiable', summary: null, code: openCode(error) });
    }
  }
  return setCredentials(context.store, read, entries);
}

/** What a new login of either subscription kind keeps of the record it replaces: its owner's words and its own mailbox,
 *  as on a device (`KEPT` in `agent_runner.credentials.subscriptions`). The account's address is the one the new token
 *  names, never the replaced record's. */
const KEPT: readonly string[] = ['name', 'note', 'use', 'mailbox'];

/** Whether the subscription `body` holds a login that renews itself: one made on a device, with its refresh token. */
const renews = (body: Record<string, unknown>): boolean =>
  body.kind === 'oauth_login' && typeof body.refresh_token === 'string';

/** What a write seals (`content`), and whether it takes the place of a login that renewed itself while the new one does
 *  not (`replacedLogin`). */
interface Content {
  readonly content: unknown;
  readonly replacedLogin: boolean;
}

/** `body` with the words of the stored record it replaces (`KEPT`) and whom it serves by them (`withSaidUse`), never
 *  more: one with a name and no use may be measured only, and a new token does not release it. A record that does not
 *  open is replaced, as a device's login does it, unless only a missing log keeps it closed: then nothing is stored, so no
 *  word is lost. */
async function withKept(
  context: RequestsContext,
  kind: CredentialKind,
  body: unknown,
  stored: unknown,
  { keys, owner }: { readonly keys: readonly OwnKey[]; readonly owner: string },
): Promise<Content> {
  const alone = { content: body, replacedLogin: false };
  if (!isSubscriptionKind(kind) || stored === null) return alone;
  let previous: Record<string, unknown>;
  try {
    previous = (await openRecord(context, kind, stored, keys)).body as Record<string, unknown>;
  } catch (error) {
    const { me, orgs } = context.store.getState();
    const ids = meOrgs(me.profile).map((item) => item.org_id);
    if (openCode(error) === 'author_not_writer' && logsIncomplete(orgs, ids)) throw error;
    return alone;
  }
  const refusal = wholeRefusal(kind, previous);
  if (refusal !== null) refuse(refusal);
  const login = body as Record<string, unknown>;
  const kept = Object.entries(previous).filter(([name]) => KEPT.includes(name));
  const content = withSaidUse(kind, { ...Object.fromEntries(kept), ...login }, owner);
  return { content, replacedLogin: renews(previous) && !renews(login) };
}

/** The record a write read first, over all its attempts: a later attempt that finds another record in its place is
 *  `version_conflict` and writes nothing, since this write was never meant for that one. One that finds none creates. */
export class ReadFirst {
  private first: unknown = undefined;

  /** `id`: the ID of the record this attempt read, null without one. */
  hold(id: unknown): void {
    if (this.first === undefined) this.first = id;
    else if (id !== null && id !== this.first) refuse('version_conflict');
  }
}

/** The hub refused a write because another record is stored than the one it names (HUB-13). */
export const isAnotherRecord = (error: unknown): boolean =>
  error instanceof HubError &&
  error.code === 'request_invalid' &&
  isRecord(error.detail) &&
  Array.isArray(error.detail.pointers) &&
  error.detail.pointers.length === 1 &&
  error.detail.pointers[0] === '/record/header/id';

/** The record a write replaces, as it was read: `stored` null and `version` 0 when there is none. */
interface ReadRecord {
  readonly version: number;
  readonly stored: unknown;
}

/** The ID of the record that was read: null without one, '' for one that names none. */
const idOf = ({ stored }: ReadRecord): unknown =>
  stored === null ? null : ((isRecord(stored) && isRecord(stored.header) ? stored.header.id : undefined) ?? '');

/** Reads the stored record of `kind` for a write; a subscription's only with a signature the hub can compare (module
 *  comment). */
async function readStored(context: RequestsContext, kind: CredentialKind): Promise<ReadRecord> {
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) refuse('unauthorized');
  const listed = (await listCredentials(context)).find((item) => item.kind === kind);
  const stored = listed === undefined ? null : await fetchRecord(context, kind);
  if (stored === null) return { version: 0, stored };
  if (isSubscriptionKind(kind) && !hasSignature(stored)) refuse('signature_invalid');
  // the version of the record that was read: one stored after the list was read has another
  const read = isRecord(stored) && isRecord(stored.header) ? stored.header.version : undefined;
  return { version: typeof read === 'number' ? read : listed!.version, stored };
}

/** Refuses the second try of a write unless `now` continues `before`, the record the first try read (module comment):
 *  the same record of any other kind (`ReadFirst`), a continuation of the login of a subscription. A later version of
 *  that is opened with the one before, and either one that does not open shows no continuation. */
async function repeats(
  context: RequestsContext,
  kind: CredentialKind,
  before: ReadRecord,
  now: ReadRecord,
): Promise<void> {
  if (!isSubscriptionKind(kind)) {
    const read = new ReadFirst();
    for (const one of [before, now]) read.hold(idOf(one));
    return;
  }
  if (before.stored === null && now.stored === null) return;
  if (now.stored === null) refuse('not_found');
  if (before.stored === null || idOf(before) !== idOf(now)) refuse(SUBSCRIPTION_REPLACED);
  // `readStored` took both only with their signatures
  const sigOf = ({ stored }: ReadRecord) => (stored as { sig: string }).sig;
  if (unchanged({ version: before.version, sig: sigOf(before) }, { version: now.version, sig: sigOf(now) })) return;
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) refuse('unauthorized');
  const keys = (await listOwnKeys(context, userId, identity)).opening;
  const held = async (read: ReadRecord): Promise<Held> => {
    const { body } = await openRecord(context, kind, read.stored, keys).catch(() => refuse(SUBSCRIPTION_REPLACED));
    return heldOf({ kind, version: read.version, sig: sigOf(read) }, body as Record<string, unknown>);
  };
  checkContinues(await held(before), await held(now));
}

/** The signed time of the subscription a write replaces (`signedAt`), null without one. A record that does not verify
 *  counts for nothing: its time would be the hub's word, which this write would sign for good. */
async function signedTime(context: RequestsContext, kind: CredentialKind, stored: unknown): Promise<unknown> {
  if (!isSubscriptionKind(kind) || stored === null) return null;
  return verified(context, kind, stored).then(
    ({ header }) => header.ts,
    () => null,
  );
}

/** What a write stored: the new version, and for a subscription whether the body it sealed serves the own sessions of
 *  its owner (`leavesOwnOut`), so nobody reads the record again to say so; true for every other kind. `replacedLogin`: it
 *  took the place of a login that renewed itself, which the new one does not (`Content`). */
export interface StoredCredential {
  readonly version: number;
  readonly ownSessions: boolean;
  readonly replacedLogin: boolean;
}

/** Stores `body` over the record that was read. */
async function putOver(
  context: RequestsContext,
  kind: CredentialKind,
  body: unknown,
  read: ReadRecord,
): Promise<StoredCredential> {
  const { version: expected, stored } = read;
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) refuse('unauthorized');
  const owned = await listOwnKeys(context, userId, identity);
  const key = sealingKey(context.store, owned);
  const storedId = idOf(read);
  const id = typeof storedId === 'string' && storedId !== '' ? storedId : uuid7(context.now());
  const sealedFor = { id, owner: userId, epoch: key.epoch, key: key.key };
  const state = context.store.getState();
  const address = isSubscriptionKind(kind)
    ? await addressFields(state, sealedFor, bodyEmail(kind, body), [], ownOrgs(state))
    : {};
  const sealing = { keys: owned.opening, owner: userId };
  const { content, replacedLogin } = await withKept(context, kind, body, stored, sealing);
  const record = await sealRecord({
    id,
    owner: userId,
    kind,
    version: expected + 1,
    epoch: key.epoch,
    author: userId,
    ts: signedAt(kind, context.now(), await signedTime(context, kind, stored)),
    key: key.key,
    body: content,
    signer: identity.sig.privateKey,
  });
  // only over the record that was read: one deleted and created again may have its ID and its version; a hub that does
  // not compare the signature stores nothing (`putKnown`), a first login names none and is stored there
  const signed = isSubscriptionKind(kind) && hasSignature(stored) ? { expected_sig: stored.sig } : {};
  const put = { record, expected_version: expected, ...signed, ...address };
  const answer = await putKnown(context, `/v1/me/credentials/${kind}`, put);
  if (!isRecord(answer) || answer.version !== expected + 1) throw new HubError('unavailable', 200);
  const leftOut = isSubscriptionKind(kind) && leavesOwnOut(kind, content as Record<string, unknown>, userId);
  return { version: expected + 1, ownSessions: !leftOut, replacedLogin };
}

/** Stores `body` as the user's `kind` credential (module comment); returns the new version. */
export async function putCredential(context: RequestsContext, kind: CredentialKind, body: unknown): Promise<number> {
  return (await storeCredential(context, kind, body)).version;
}

/** `putCredential` that says what was stored (`StoredCredential`), of the last attempt after a conflict. */
export async function storeCredential(
  context: RequestsContext,
  kind: CredentialKind,
  body: unknown,
): Promise<StoredCredential> {
  if (!validBody(kind, body)) refuse('params_invalid');
  if (isSubscriptionKind(kind) && bodyEmail(kind, body) === null) refuse(ADDRESS_REQUIRED);
  const read = await readStored(context, kind);
  try {
    try {
      return await putOver(context, kind, body, read);
    } catch (error) {
      if (!(error instanceof HubError) || (error.code !== 'version_conflict' && error.code !== 'epoch_stale'))
        throw error;
      const now = await readStored(context, kind);
      await repeats(context, kind, read, now);
      return await putOver(context, kind, body, now);
    }
  } catch (error) {
    // another record took the place of the one that was read: nothing is written, and the page reads it again
    if (isAnotherRecord(error)) refuse(isSubscriptionKind(kind) ? SUBSCRIPTION_REPLACED : 'version_conflict');
    throw error;
  }
}

/** `DELETE /v1/me/credentials/{kind}` (`404` counts as done). */
export async function deleteCredential(context: RequestsContext, kind: CredentialKind): Promise<void> {
  try {
    await context.client.request('DELETE', `/v1/me/credentials/${kind}`);
  } catch (error) {
    if (!(error instanceof HubError) || error.code !== 'not_found') throw error;
  }
}
