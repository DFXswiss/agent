// The one check of the sealed body of a first-program subscription in this client (`isSubscriptionRecord`): exactly what
// `contracts/credentials/claude_subscription.json` allows. Every reader and writer of such a record uses it, by its ID
// (`subscriptions.ts`) and by its kind (`records.ts`: the list, the login that replaces it and the rotation of the user's
// `CK`), so none of them knows fewer fields than another. A module of its own, because `subscriptions.ts` imports
// `records.ts`.
import { parseTime } from '../encoding/time';
import { isRecord } from '../registry';
import { EMAIL_RE } from '../requests/bodies';

export const MAX_ORGS = 50;
export const HOST_RE = /^[A-Za-z0-9.-]{1,253}$/;
export const IMAP_USER_RE = /^[ -~]{1,256}$/;
const UUID7_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const TOKEN_RE = /^[!-~]{1,4096}$/;
const MAILBOX_KEYS = ['imap_host', 'imap_port', 'imap_user', 'imap_password', 'email'];
const PLAN_RE = /^[A-Za-z0-9_.-]{1,64}$/;
const SCOPE_RE = /^[a-z_:]{1,64}$/;
const MAX_SCOPES = 32;

/** `setup_token`: a long-lived token of `claude setup-token`; `login_token`: the access token of the local Claude Code
 *  login, transferred by the user's agent tool, with its expiry (ADR-056 section 7); `oauth_login`: a full login on a
 *  device, which renews it (ADR-092), also of a record written before its first login. */
export const SUBSCRIPTION_ORIGINS = ['setup_token', 'login_token', 'oauth_login'] as const;
export type SubscriptionOrigin = (typeof SUBSCRIPTION_ORIGINS)[number];

/** A time in the form of a signed header (`parseTime`), as the contracts' `common.json#/$defs/time` names it. */
export const isHeaderTime = (value: unknown): boolean => {
  try {
    parseTime(value);
    return true;
  } catch {
    return false;
  }
};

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

/** `mailbox` of the contract (`$defs/mailbox`): exactly its five fields, each of its form. */
const isContractMailbox = (value: unknown): boolean =>
  isRecord(value) &&
  Object.keys(value).length === MAILBOX_KEYS.length &&
  MAILBOX_KEYS.every((key) => Object.hasOwn(value, key)) &&
  matches(HOST_RE)(value.imap_host) &&
  Number.isSafeInteger(value.imap_port) &&
  (value.imap_port as number) >= 1 &&
  (value.imap_port as number) <= 65535 &&
  matches(IMAP_USER_RE)(value.imap_user) &&
  isText(1, 1024)(value.imap_password) &&
  isAddress(value.email);

/** `use` of the contract: exactly `pool` (a boolean) and `orgs` (at most `MAX_ORGS` UUIDv7, each at most once:
 *  `uniqueItems`). */
const isContractUse = (value: unknown): boolean =>
  isRecord(value) &&
  Object.keys(value).length === 2 &&
  typeof value.pool === 'boolean' &&
  Array.isArray(value.orgs) &&
  value.orgs.length <= MAX_ORGS &&
  value.orgs.every(matches(UUID7_RE)) &&
  new Set(value.orgs).size === value.orgs.length;

/** The check of each field of `contracts/credentials/claude_subscription.json`: its type, pattern, lengths (code
 *  points), enum (never coerced), bounds and, for `use` and `mailbox`, their own fields. */
const CONTRACT: Readonly<Record<string, (value: unknown) => boolean>> = {
  token: matches(TOKEN_RE),
  email: (value) => value === null || isAddress(value),
  kind: (value) => (SUBSCRIPTION_ORIGINS as readonly unknown[]).includes(value),
  expires_at: isHeaderTime,
  refresh_token: matches(TOKEN_RE),
  scopes: (value) => Array.isArray(value) && value.length <= MAX_SCOPES && value.every(matches(SCOPE_RE)),
  subscription_type: matches(PLAN_RE),
  rate_limit_tier: matches(PLAN_RE),
  relogin: (value) => value === 'renewal_refused',
  name: isContractLabel(64),
  note: isContractLabel(500),
  use: isContractUse,
  own_sessions: (value) => typeof value === 'boolean',
  mailbox: isContractMailbox,
};
const REQUIRED = ['email', 'kind'];

/** A body of `contracts/credentials/claude_subscription.json`, every constraint of it: an object with the required
 *  fields, no field the contract does not name and each field as `CONTRACT` checks it (`expires_at` in the time form of
 *  a signed header, `isHeaderTime`). */
export function isSubscriptionRecord(value: unknown): value is Record<string, unknown> {
  return (
    isRecord(value) &&
    REQUIRED.every((key) => Object.hasOwn(value, key)) &&
    Object.entries(value).every(([key, found]) => Object.hasOwn(CONTRACT, key) && CONTRACT[key]!(found))
  );
}

/** Whether a device renews the login of a body by itself (ADR-092): the end of its access token is then no end of the
 *  login. */
export const renewsItself = (body: Readonly<Record<string, unknown>>): boolean =>
  body.kind === 'oauth_login' && body.refresh_token !== undefined && body.relogin === undefined;
