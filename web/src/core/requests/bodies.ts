// The plaintext bodies of device requests and their responses (04-crypto.md section 4.5, `contracts/requests/`): the
// four request kinds, what a user may send for each, and the closed set of response steps a device may answer. A body
// that does not match is refused like a forged response (`params_invalid`): the browser renders only checked bodies.
//
// `github.connect` may carry an existing token (KOR-25, ADR-065); its `done` then names the scopes and the source.
// GitHub identities (KOR-47, ADR-078): the request may name the record to reconnect (`identity_id`), an organization
// (`org_id`: its `done` carries the credential `body`, which only the agent tool stores, and only as the operator's
// account - the browser stores none; a team organization's company account is its GitHub App, ADR-681) and ask for an
// own signing key (`signing_key`, outcome `signing`); `source` adds `operator`.
//
// `telegram.link` (ADR-706): its bodies are checked by `core/credentials/telegram.ts`, which registers itself here
// (`registerKind`) when its code loads – that code is not part of the first load (06-web.md section 12.2), and no such
// request is sent before it registered. Without a registration every body of the kind is refused. `vnc.open` (ADR-106
// section 3a) registers itself the same way (`core/browser/takeover.ts`).
//
// Used by WEB-09 (`github.connect`), WEB-10 (`claude.login`, `credential.check`, `mailbox.check`) and the Telegram link
// (`telegram.link {code_hash}`, answered `done` or failed, `core/credentials/telegram.ts`).
import { isUuid7 } from '../encoding/ids';
import { isRecord } from '../registry';
import { isSubscriptionKind } from '../subscriptions/kinds';

export const REQUEST_KINDS = [
  'github.connect',
  'claude.login',
  'credential.check',
  'mailbox.check',
  'vnc.open',
  'mac.restore',
  'process.profile',
  'terminal.attach',
  'telegram.link',
  // ADR-1027: the check and the subscription login of a model-access record only the central executor opens
  // (`core/credentials/central.ts` registers their bodies)
  'model.check',
  'model.login',
  // the second agent program's subscription login, routed like `claude.login` (the owner decision of 2026-12-14)
  'program.login',
  // the GitHub approval of a release (ADR-1821 section 7), handed in with the release approval only
  // (`core/release/releaseReview.ts` registers its bodies)
  'github.release_review',
  'github.person_act',
  // a person's agent operates a session's browser (ADR-5285)
  'browser.operate',
  // the sign-in of a mailbox and of a Telegram account in phases through a device (ADR-4749 D15)
  'mailbox.signin',
  'telegram.signin',
] as const;
export type RequestKind = (typeof REQUEST_KINDS)[number];

/** Failure codes of device responses (`contracts/requests/objects.json` `failure_code`). */
export const FAILURE_CODES = [
  'timeout',
  'busy',
  'credential_missing',
  'code_invalid',
  'login_cli_failed',
  'token_invalid',
  'upstream_error',
  'upstream_unreachable',
  'device_shutdown',
  'token_refused',
  'scope_missing',
  'sso_required',
  'flow_unavailable',
  'github_not_connected',
  'forbidden',
  'no_screen',
  'no_terminal',
  'screen_gone',
  'screen_unreachable',
  'screen_not_started',
  'no_session',
] as const;
export type FailureCode = (typeof FAILURE_CODES)[number];
/** Client code of a request the hub failed (device no longer eligible, or replaced by a newer one of its kind). */
export const REQUEST_FAILED = 'request_failed';

export const PROGRESS_STAGES = [
  'browser_started',
  'email_entered',
  'magic_link_received',
  'authorized',
  'mail_code_received',
  'registered',
  'verified',
] as const;
/** Why the mailbox automation gave up (`reason` of `authorize`, KOR-73, ADR-100 section 4). */
export const AUTOMATION_REASONS = [
  'disabled',
  'no_sandbox',
  'human_check',
  'consent_missing',
  'account_missing',
  'unknown_page',
  'mail_timeout',
  'browser_failed',
] as const;
/** The reasons of `program.login`: its account must allow the one-time code (`contracts/requests/program.login…`). */
export const PROGRAM_AUTOMATION_REASONS = [...AUTOMATION_REASONS, 'device_code_off'] as const;
export type AutomationReason = (typeof PROGRAM_AUTOMATION_REASONS)[number];
/** The consents an owner can give for a new account (ADR-100 section 5); only these boxes are ever ticked. */
export const CONSENTS = ['terms', 'age', 'marketing'] as const;
export type Consent = (typeof CONSENTS)[number];
/** A date of birth `YYYY-MM-DD`. */
export const BIRTH_DATE_RE = /^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])$/;
/** A picture of a check for humans: JPEG in standard base64, at most 100 KiB. */
const JPEG_B64_RE = /^[A-Za-z0-9+/]+={0,2}$/;
const MAX_JPEG_B64 = 136536;

/** The fields of an own mailbox (`contracts/credentials/mailbox.json`), all required, no other one. */
export const MAILBOX_FIELDS = ['imap_host', 'imap_port', 'imap_user', 'imap_password', 'email'] as const;

/** https URLs, or http on the loopback host (hermetic doubles); at most 2048 characters. */
export const URL_RE = /^(https:\/\/[!-~]{1,2040}|http:\/\/(127\.0\.0\.1|localhost)(:[0-9]{1,5})?(\/[!-~]{0,2000})?)$/;
export const USER_CODE_RE = /^[A-Z0-9-]{4,16}$/;
/** The address and the code of `program.login` `authorize` (`contracts/requests/program.login.response.json`). */
export const PROGRAM_URL_RE = /^https:\/\/[!-~]{1,2040}$/;
export const PROGRAM_CODE_RE = /^[A-Za-z0-9-]{4,32}$/;
export const LOGIN_RE = /^[A-Za-z0-9-]{1,39}$/;
export const EMAIL_RE = /^[!-?A-~]{1,64}@[A-Za-z0-9-]{1,63}(\.[A-Za-z0-9-]{1,63}){0,8}$/;
export const CODE_RE = /^[!-~]+$/;
/** An existing GitHub token (`contracts/requests/github.connect.request.json`): printable ASCII without spaces. */
export const TOKEN_RE = /^[!-~]{1,4096}$/;
/** A scope of a classic token (`X-OAuth-Scopes`). */
export const SCOPE_RE = /^[a-z0-9:_-]{1,64}$/;
export const SOURCES = ['device_flow', 'token', 'operator'] as const;
/** The device flows `github.connect` may name (`app`, KOR-65). */
export const APPS = ['oauth_app', 'github_app'] as const;
export type App = (typeof APPS)[number];
export type Source = (typeof SOURCES)[number];
/** Outcomes of `signing_key` in the final answer of `github.connect` (KOR-47). */
export const SIGNING_OUTCOMES = ['registered', 'scope_missing', 'refused'] as const;
export type SigningOutcome = (typeof SIGNING_OUTCOMES)[number];
/** The display name of a GitHub account (`contracts/credentials/github.json`): printable ASCII without `<` and `>`. */
export const NAME_RE = /^[ -;=?-~]{1,255}$/;
/** b64u of exactly 32 bytes. */
export const B64U_32_RE = /^[A-Za-z0-9_-]{42}[AEIMQUYcgkosw048]$/;
/** The OpenSSH form of an Ed25519 public key with an optional comment. */
const SSH_PUBLIC_RE = /^ssh-ed25519 [A-Za-z0-9+/]{68}( [!-~]{1,64})?$/;

/** The identity's own signing key (`signing_key` of `contracts/credentials/github.json`). */
export interface SigningKey {
  readonly alg: 'ssh-ed25519';
  readonly seed: string;
  readonly public: string;
  readonly github_key_id?: number;
}

/** The plaintext body of a `github` credential record (`contracts/credentials/github.json`). */
export interface GithubBody {
  readonly token: string;
  readonly login: string;
  readonly user_id: number;
  readonly scopes: string[];
  readonly source?: Source;
  readonly created_at: string;
  readonly name?: string;
  readonly signing_key?: SigningKey;
  /** The owner's release to workgroups whose task sessions may act with it (ADR-636). */
  readonly use?: { readonly wgs: readonly string[] };
}

/** The sandbox's picture of a check for humans (`{claude,program}.login.picture`, KOR-73; relayed, never stored). */
export interface VerifyImage {
  readonly width: number;
  readonly height: number;
  /** JPEG, standard base64. */
  readonly data: string;
}

/** Why a VNC connection ended (`reason` of `contracts/requests/vnc.open.response.json`). */
export const VNC_ENDS = ['ended', 'idle', 'closed', 'unpaired', 'timeout', 'broken', 'unreachable'] as const;
export type VncEnd = (typeof VNC_ENDS)[number];

export type ResponseBody =
  | {
      readonly step: 'device_code';
      readonly user_code: string;
      readonly verification_uri: string;
      readonly expires_in: number;
    }
  | {
      readonly step: 'authorize';
      readonly url: string;
      readonly automation?: 'failed';
      readonly reason?: AutomationReason;
      /** `program.login`: the code to confirm at the address, where the program shows one. */
      readonly user_code?: string;
    }
  | { readonly step: 'progress'; readonly stage: (typeof PROGRESS_STAGES)[number] }
  | { readonly step: 'verify'; readonly frame: number }
  /** `claude.login` with `vnc`: a check for humans waits, and whether the device can show its screen (ADR-106). */
  | { readonly step: 'needs_human'; readonly vnc_available: boolean }
  | {
      readonly step: 'done';
      readonly login?: string;
      readonly email?: string;
      readonly valid?: boolean;
      readonly scopes?: readonly string[];
      readonly source?: Source;
      readonly identity_id?: string;
      readonly signing?: SigningOutcome;
      readonly body?: GithubBody;
      /** `vnc.open`: why the connection ended. */
      readonly reason?: VncEnd;
    }
  /** `vnc.open`: the screen is offered; `key` encrypts the tunnel, `password` is the one-time password of the viewer. */
  | { readonly step: 'vnc'; readonly key: string; readonly password: string; readonly idle_seconds: number }
  | { readonly step: 'failed'; readonly code: FailureCode };

export const isRequestKind = (value: unknown): value is RequestKind =>
  (REQUEST_KINDS as readonly unknown[]).includes(value);

/** Exactly the keys `required` plus any of `optional`. */
export function keysAre(value: Record<string, unknown>, required: readonly string[], optional: readonly string[] = []) {
  const keys = Object.keys(value);
  return (
    required.every((key) => keys.includes(key)) && keys.every((key) => required.includes(key) || optional.includes(key))
  );
}

export const matches = (value: unknown, re: RegExp, max = Infinity): value is string =>
  typeof value === 'string' && value.length <= max && re.test(value);

export const isInt = (value: unknown, min: number, max: number): value is number =>
  Number.isSafeInteger(value) && (value as number) >= min && (value as number) <= max;

/** At most 64 scopes of the contract's form. */
export const isScopes = (value: unknown): value is string[] =>
  Array.isArray(value) && value.length <= 64 && value.every((scope) => matches(scope, SCOPE_RE));

const isPositive = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 1;

const isSigningKey = (value: unknown): value is SigningKey =>
  isRecord(value) &&
  keysAre(value, ['alg', 'seed', 'public'], ['github_key_id']) &&
  value.alg === 'ssh-ed25519' &&
  matches(value.seed, B64U_32_RE) &&
  matches(value.public, SSH_PUBLIC_RE) &&
  (value.github_key_id === undefined || isPositive(value.github_key_id));

/** The release `use` of a `github` body (ADR-636): distinct workgroup IDs, at most 50. */
const isGithubRelease = (value: unknown): boolean =>
  isRecord(value) &&
  keysAre(value, ['wgs']) &&
  Array.isArray(value.wgs) &&
  value.wgs.length <= 50 &&
  value.wgs.every((wg) => isUuid7(wg)) &&
  new Set(value.wgs).size === value.wgs.length;

/** The body exactly as `contracts/credentials/github.json` allows it (`source`, `name`, `signing_key` and the release
 *  `use` of ADR-636 optional). */
export const isGithubBody = (value: unknown): value is GithubBody =>
  isRecord(value) &&
  keysAre(value, ['token', 'login', 'user_id', 'scopes', 'created_at'], ['source', 'name', 'signing_key', 'use']) &&
  matches(value.token, TOKEN_RE) &&
  matches(value.login, LOGIN_RE) &&
  isPositive(value.user_id) &&
  isScopes(value.scopes) &&
  (value.source === undefined || (SOURCES as readonly unknown[]).includes(value.source)) &&
  typeof value.created_at === 'string' &&
  (value.name === undefined || matches(value.name, NAME_RE)) &&
  (value.signing_key === undefined || isSigningKey(value.signing_key)) &&
  (value.use === undefined || isGithubRelease(value.use));

export const optionalUuid = (value: unknown): boolean => value === undefined || isUuid7(value);

/** The checks of a kind whose code registers itself (module comment). */
export interface KindChecks {
  readonly request: (body: Record<string, unknown>, followUp: boolean) => boolean;
  readonly response: (body: Record<string, unknown>) => boolean;
}

const registered = new Map<RequestKind, KindChecks>();

/** Registers the checks of `kind` (module comment). */
export function registerKind(kind: RequestKind, checks: KindChecks): void {
  registered.set(kind, checks);
}

/** A request body a user may send for `kind` (first request or, with `follows`, a follow-up). */
export function validRequestBody(kind: RequestKind, body: unknown, followUp: boolean): boolean {
  if (!isRecord(body)) return false;
  switch (kind) {
    case 'github.connect':
      // without `token` the device flow runs (of the app `app` names, KOR-65); with it the device checks and stores an
      // existing token (KOR-25), never both; KOR-47 adds the identity, the organization and the signing key, ADR-636
      // the workgroup the stored connection is released to
      return (
        !followUp &&
        keysAre(body, [], ['token', 'app', 'org_id', 'signing_key', 'identity_id', 'release_wg']) &&
        (body.token === undefined || matches(body.token, TOKEN_RE)) &&
        (body.app === undefined || (body.token === undefined && (APPS as readonly unknown[]).includes(body.app))) &&
        optionalUuid(body.org_id) &&
        optionalUuid(body.identity_id) &&
        optionalUuid(body.release_wg) &&
        (body.signing_key === undefined || typeof body.signing_key === 'boolean')
      );
    case 'mailbox.check':
      // without a field: the primary mailbox; with `mailbox`: that mailbox, checked in full by its sender
      // (`core/credentials/mailboxes.ts`, KOR-74, ADR-099 section 9); with `subscription_id`: the own mailbox of a
      // further subscription (KOR-73, ADR-100 section 1)
      // ADR-1892: `owner` names the organization that owns the subscription, only with `subscription_id`
      return (
        !followUp &&
        keysAre(body, [], ['mailbox', 'subscription_id', 'owner']) &&
        Object.keys(body).filter((key) => key !== 'owner').length <= 1 &&
        (body.mailbox === undefined || isRecord(body.mailbox)) &&
        optionalUuid(body.subscription_id) &&
        (body.owner === undefined || (isUuid7(body.owner) && body.subscription_id !== undefined))
      );
    case 'telegram.link':
    case 'model.check':
    case 'model.login':
    case 'github.release_review':
    case 'github.person_act':
    case 'vnc.open':
      return registered.get(kind)?.request(body, followUp) ?? false;
    case 'program.login':
      // `contracts/requests/program.login.request.json`: the second program's subscription with the options of
      // `claude.login` (the owner's order of 2026-12-27) and the record's own mailbox, which its device stores; the
      // program takes no pasted code, so a follow-up is a click or the relay
      if (body.owner !== undefined && !isUuid7(body.owner)) return false;
      if (followUp) return !('code' in body) && isLoginFollowUp(withoutOwner(body));
      return (
        keysAre(body, ['kind'], ['mode', ...LOGIN_OPTIONS]) &&
        body.kind === 'openai_subscription' &&
        (body.mode === undefined || body.mode === 'manual' || body.mode === 'automatic') &&
        (body.subscription_id !== undefined || (body.name === undefined && body.note === undefined)) &&
        // its login names its account itself, so the relay takes no address
        (body.email === undefined || body.mode === 'automatic') &&
        validLoginOptions(body)
      );
    case 'credential.check':
      return (
        !followUp &&
        keysAre(body, ['kind']) &&
        (body.kind === 'anthropic_api_key' ||
          body.kind === 'github' ||
          (typeof body.kind === 'string' && isSubscriptionKind(body.kind)))
      );
    case 'claude.login':
      // ADR-1892: `owner` names the organization that owns the subscription, in the root (with the subscription) and
      // in every follow-up
      if (body.owner !== undefined && !isUuid7(body.owner)) return false;
      if (followUp) return isLoginFollowUp(withoutOwner(body));
      // KOR-69 (ADR-090 section 2): a further subscription, its label and note; the address the automation signs in
      // with, or the account's in the relay (ADR-1892 section 6e);
      // KOR-73 (ADR-100 section 5): automatic only, the data of a new account; ADR-1892 section 6e: automatic and with
      // the subscription only, its own mailbox, which the device stores with the login (its values are checked by the
      // sender, `isMailbox` of `core/credentials/subscriptions.ts`); ADR-106: `vnc`, this client can take
      // the screen of a check for humans over
      return (
        keysAre(body, ['mode'], LOGIN_OPTIONS) &&
        (body.owner === undefined || body.subscription_id !== undefined) &&
        (body.mode === 'manual' || body.mode === 'automatic') &&
        validLoginOptions(body)
      );
    case 'mac.restore':
    case 'process.profile':
    case 'terminal.attach':
    case 'browser.operate':
    case 'mailbox.signin':
    case 'telegram.signin':
      // the agent tool asks for a DFU restore (ADR-325), a profile (ADR-465), a terminal (ADR-544), a conversation
      // with a session's browser (ADR-5285) and a sign-in in phases (ADR-4749 D15); the web client sends none of them
      return false;
  }
}

/** The options a subscription login of either program may carry beside its mode. */
const LOGIN_OPTIONS = ['subscription_id', 'name', 'note', 'email', 'account', 'mailbox', 'extended', 'vnc', 'owner'];

const validLoginOptions = (body: Record<string, unknown>): boolean =>
  (body.extended === undefined || body.extended === true) &&
  (body.vnc === undefined || body.vnc === true) &&
  optionalUuid(body.subscription_id) &&
  (body.name === undefined || isLabel(body.name, 64)) &&
  (body.note === undefined || isLabel(body.note, 500)) &&
  (body.email === undefined || matches(body.email, EMAIL_RE, 254)) &&
  (body.account === undefined || (body.mode === 'automatic' && isAccount(body.account))) &&
  // its values are checked by its sender (`isMailbox` of `core/credentials/subscriptions.ts`)
  (body.mailbox === undefined ||
    (body.mode === 'automatic' &&
      body.subscription_id !== undefined &&
      isRecord(body.mailbox) &&
      keysAre(body.mailbox, MAILBOX_FIELDS)));

/** A fraction of a picture's width or height. */
const isFraction = (value: unknown): boolean => typeof value === 'number' && value >= 0 && value <= 1;

/** The body without the organization it names (ADR-1892), which every kind of follow-up may carry. */
function withoutOwner(body: Record<string, unknown>): Record<string, unknown> {
  return Object.fromEntries(Object.entries(body).filter(([key]) => key !== 'owner'));
}

/** A follow-up of a subscription login: the code (`claude.login` only), a click into the picture of a check for humans,
 *  or giving up (KOR-73). */
function isLoginFollowUp(body: Record<string, unknown>): boolean {
  if ('click' in body)
    return (
      keysAre(body, ['click']) &&
      isRecord(body.click) &&
      keysAre(body.click, ['x', 'y']) &&
      isFraction(body.click.x) &&
      isFraction(body.click.y)
    );
  if ('relay' in body) return keysAre(body, ['relay']) && body.relay === true;
  return keysAre(body, ['code']) && matches(body.code, CODE_RE, 512);
}

/** The data of a new account (`account` of `contracts/requests/claude.login.request.json`). */
export function isAccount(value: unknown): boolean {
  if (!isRecord(value) || !keysAre(value, ['name'], ['birth_date', 'consents'])) return false;
  const consents = value.consents;
  return (
    isLabel(value.name, 100) &&
    (value.birth_date === undefined || matches(value.birth_date, BIRTH_DATE_RE)) &&
    (consents === undefined ||
      (Array.isArray(consents) &&
        consents.every((item) => (CONSENTS as readonly unknown[]).includes(item)) &&
        new Set(consents).size === consents.length))
  );
}

/** A subscription's name or note: 1 to `most` characters without a control character (ADR-090 section 1). */
export function isLabel(value: unknown, most: number): value is string {
  // eslint-disable-next-line no-control-regex
  return typeof value === 'string' && value.length > 0 && value.length <= most && !/[\u0000-\u001f]/.test(value);
}

function failed(body: Record<string, unknown>): boolean {
  return keysAre(body, ['step', 'code']) && (FAILURE_CODES as readonly unknown[]).includes(body.code);
}

/** `verify {frame}` of a subscription login (KOR-73): the stored response names the frame only; its picture comes apart
 * through the hub's relay (`isLoginPicture`, ADR-100 amendment of 2026-12-12: the hub stores no pictures). */
function isVerify(body: Record<string, unknown>): boolean {
  return keysAre(body, ['step', 'frame']) && isInt(body.frame, 1, 100);
}

/** The relayed picture of a check for humans (`contracts/requests/{claude,program}.login.picture.json`). */
export interface LoginPicture {
  readonly frame: number;
  readonly image: VerifyImage;
}

/** `claude.login.picture` and `program.login.picture` `{frame, image}`, the plaintext of the relayed picture, or null when it is not one. */
export function checkLoginPicture(body: unknown): LoginPicture | null {
  if (!isRecord(body) || !keysAre(body, ['frame', 'image']) || !isInt(body.frame, 1, 100)) return null;
  const image = body.image;
  const valid =
    isRecord(image) &&
    keysAre(image, ['width', 'height', 'data']) &&
    isInt(image.width, 1, 4096) &&
    isInt(image.height, 1, 4096) &&
    matches(image.data, JPEG_B64_RE, MAX_JPEG_B64) &&
    (image.data as string).length >= 4;
  return valid ? (body as unknown as LoginPicture) : null;
}

/** The steps a subscription login of either program answers alike: the check for humans, a stage, done. */
function isLoginStep(body: Record<string, unknown>): boolean {
  if (body.step === 'verify') return isVerify(body);
  if (body.step === 'needs_human')
    return keysAre(body, ['step', 'vnc_available']) && typeof body.vnc_available === 'boolean';
  if (body.step === 'progress')
    return keysAre(body, ['step', 'stage']) && (PROGRESS_STAGES as readonly unknown[]).includes(body.stage);
  return (
    body.step === 'done' &&
    keysAre(body, ['step'], ['email']) &&
    (body.email === undefined || matches(body.email, EMAIL_RE, 254))
  );
}

/** The response body of a device for `kind`, or null when it is not one the contracts allow. */
export function checkResponseBody(kind: RequestKind, body: unknown): ResponseBody | null {
  if (!isRecord(body)) return null;
  const ok = ((): boolean => {
    if (body.step === 'failed') return failed(body);
    switch (kind) {
      case 'github.connect':
        if (body.step === 'device_code')
          return (
            keysAre(body, ['step', 'user_code', 'verification_uri', 'expires_in']) &&
            matches(body.user_code, USER_CODE_RE) &&
            matches(body.verification_uri, URL_RE, 2048) &&
            isInt(body.expires_in, 1, 3600)
          );
        return (
          body.step === 'done' &&
          keysAre(body, ['step', 'login'], ['scopes', 'source', 'identity_id', 'signing', 'body']) &&
          matches(body.login, LOGIN_RE) &&
          (body.scopes === undefined || isScopes(body.scopes)) &&
          (body.source === undefined || (SOURCES as readonly unknown[]).includes(body.source)) &&
          optionalUuid(body.identity_id) &&
          (body.signing === undefined || (SIGNING_OUTCOMES as readonly unknown[]).includes(body.signing)) &&
          (body.body === undefined || isGithubBody(body.body))
        );
      case 'claude.login':
        if (body.step === 'authorize')
          return (
            keysAre(body, ['step', 'url'], ['automation', 'reason']) &&
            matches(body.url, URL_RE, 2048) &&
            (body.automation === undefined || body.automation === 'failed') &&
            (body.reason === undefined || (AUTOMATION_REASONS as readonly unknown[]).includes(body.reason))
          );
        return isLoginStep(body);
      case 'credential.check':
      case 'mailbox.check':
        return body.step === 'done' && keysAre(body, ['step', 'valid']) && typeof body.valid === 'boolean';
      case 'telegram.link':
      case 'model.check':
      case 'model.login':
      case 'github.release_review':
      case 'github.person_act':
      case 'vnc.open':
        return registered.get(kind)?.response(body) ?? false;
      case 'program.login':
        // the device-code login: the address and, where the program shows one, its code; the rest as `claude.login`
        if (body.step === 'authorize')
          return (
            keysAre(body, ['step', 'url'], ['user_code', 'automation', 'reason']) &&
            matches(body.url, PROGRAM_URL_RE, 2048) &&
            (body.user_code === undefined || matches(body.user_code, PROGRAM_CODE_RE, 32)) &&
            (body.automation === undefined || body.automation === 'failed') &&
            (body.reason === undefined || (PROGRAM_AUTOMATION_REASONS as readonly unknown[]).includes(body.reason))
          );
        return isLoginStep(body);
      case 'mac.restore':
      case 'process.profile':
      case 'terminal.attach':
      case 'browser.operate':
      case 'mailbox.signin':
      case 'telegram.signin':
        // only its failure is shown (the agent tool reads the rest; mac.restore: ADR-325 section 6b; terminal.attach:
        // ADR-544; browser.operate: ADR-5285; the sign-ins in phases: ADR-4749 D15)
        return false;
    }
  })();
  return ok ? (body as ResponseBody) : null;
}
