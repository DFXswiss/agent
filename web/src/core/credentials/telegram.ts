// The user's Telegram bot for the hosted orchestrator (settings section "Telegram"). The bot is a `telegram_bot`
// credential record sealed under the user's `CK` like every record (`contracts/credentials/telegram_bot.json`,
// `telegram-body.ts`); the hub never sees the token. The runner of the platform device that runs the hosted
// orchestrator's main session talks to Telegram.
//
// - `parseToken`: the token as typed (trimmed) and the bot ID its prefix names, or null for another form.
// - `readTelegram`: `GET /v1/me/credentials/telegram_bot`, checked like every own record (owner, kind, the author the
//   user, a device the verified logs entitle to the user's `CK` or the user's active agent, signature, `CK` of the
//   record's epoch, a body of the contract). Only the bot ID, the username, the linked accounts (Telegram user ID and
//   the link time) and the notice time leave this module - never the token, never a chat ID.
// - `connectTelegram`: a new body sealed under the `CK` every record goes under (`sealingKey` of `records.ts` through
//   `currentKey`: the newest own epoch; one only an agent of the user wrapped above the user's own newest epoch only
//   while every org log of the user is verified and not blocked, else `epoch_stale` and nothing is written,
//   ADR-082 section 9.15) and `PUT
//   /v1/me/credentials/telegram_bot` with the plaintext `bot_id` next to the record (the hub keeps one user per bot);
//   another user's bot is `409 id_conflict` with `detail.reason` `bot_in_use`, refused here as `bot_in_use`. A new
//   token of the same bot (the stored record opens and its `bot_id` is the new token's) keeps the linked accounts;
//   another bot, no stored record or one that does not open starts with no account.
// - `removeAccount`: the stored record opened, the account left out and sealed again as the next version; nothing is
//   written when the stored record does not name the account (no new version for nothing).
// - Disconnecting is `deleteCredential` of `records.ts` with this kind, as for every record.
// - A write that meets a concurrent one (`version_conflict`, `epoch_stale`) is built once more on the stored record; a
//   new token only over the record that was read first (`ReadFirst`).
// - `loadTelegramStatus`: `GET /v1/me/telegram` - the state the hub keeps of the bot, shown as it is (E-58).
// - The link of a Telegram account (`telegram.link`, a device request to the device of the hosted orchestrator's main
//   session): `linkDevice` names that device from the user's hosted orchestrator (ADR-763, `GET /v1/me/orchestrator`
//   `orchestrator` through `loadHosted`, also when its task is closed). Only a running, connecting or paused one with a
//   device gives its device; none, any other phase (also `closed`), or one without a session or device is
//   `no_orchestrator`.
//   `newLinkCode` draws the 8-character Crockford-32 code, `codeHash` is
//   `b64u(SHA-256("telegram-link\0" || code))`, `startLink` seals and posts `{code_hash}`, `cancelLink` its follow-up
//   `{cancel: true}`; the code itself never leaves
//   the browser except in the deep link the user opens (`deepLink`). The bodies of `telegram.link` are checked here and
//   registered with `requests/bodies.ts` when this module loads (`registerKind`): it is not part of the first load
//   (06-web.md section 12.2), and the link is sent only through it.
import { b64uEncode } from '../encoding/b64u';
import { concat, utf8 } from '../encoding/bytes';
import { uuid7 } from '../encoding/ids';
import { bodyJson, parseJson } from '../encoding/json';
import { formatTime, parseTime } from '../encoding/time';
import { crockford32 } from '../crypto/agent';
import { CryptoError } from '../crypto/errors';
import { newHeader, openCredential, sealCredential, verifyCredential } from '../crypto/credential';
import type { Fields } from '../crypto/fields';
import { random, sha256 } from '../crypto/subtle';
import { loadHosted } from '../agents/hosted';
import { authorKey } from '../github/connection';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import {
  type PreparedRequest,
  prepareRequest,
  RequestError,
  type RequestsContext,
  submitRequest,
} from '../requests/client';
import { B64U_32_RE, keysAre, matches, registerKind } from '../requests/bodies';
import { currentKey, listOwnKeys, ReadFirst } from './records';
import { botIdOf, isTelegramBotBody, type TelegramBotBody, USERNAME_RE } from './telegram-body';

// the request: the hash of the link code the user sends to the bot; its one follow-up `{cancel: true}` (`cancelLink`),
// valid only as a follow-up; the answer: the account is linked (the record's next version, which the runner wrote,
// names it)
registerKind('telegram.link', {
  request: (body, followUp) =>
    followUp
      ? keysAre(body, ['cancel']) && body.cancel === true
      : keysAre(body, ['code_hash']) && matches(body.code_hash, B64U_32_RE),
  response: (body) => body.step === 'done' && keysAre(body, ['step']),
});

export const KIND = 'telegram_bot';
const CONCURRENT = new Set(['version_conflict', 'epoch_stale']);
/** The link code: 8 Crockford-32 characters (40 random bits). */
export const LINK_CODE_LENGTH = 8;
/** The phases of the hosted orchestrator whose main session can take the link. */
export const LINK_PHASES: readonly string[] = ['running', 'connecting', 'paused'];
/** The states of `GET /v1/me/telegram` (`contracts/api/me-telegram-get.response.json`). */
export const STATES = ['unchecked', 'ok', 'token_revoked', 'conflict', 'unreachable', 'mismatch'] as const;
export type TelegramState = (typeof STATES)[number];

function refuse(code: string): never {
  throw new RequestError(code);
}

// --- the form ---

/** The trimmed token and its bot ID, or null when the text is not a token of the form. */
export function parseToken(text: string): { readonly token: string; readonly botId: number } | null {
  const token = text.trim();
  const botId = botIdOf(token);
  return botId === null ? null : { token, botId };
}

/** The username as typed without a leading `@` (empty: none), or false when it is not a bot username of the contract
 *  (`USERNAME_RE`, the same check as the record's body). */
export function parseUsername(text: string): string | null | false {
  const name = text.trim().replace(/^@/, '');
  if (name === '') return null;
  return USERNAME_RE.test(name) ? name : false;
}

// --- reading ---

export interface LinkedAccount {
  readonly userId: number;
  /** Unix ms of the link. */
  readonly linkedAt: number;
}

export type TelegramRecord =
  | { readonly status: 'none' }
  | { readonly status: 'unverifiable'; readonly code: string }
  | {
      readonly status: 'verified';
      readonly version: number;
      readonly botId: number;
      readonly botUsername: string | null;
      readonly accounts: readonly LinkedAccount[];
      readonly noticeConfirmedAt: number;
    };

interface Opened {
  readonly header: Fields;
  readonly body: TelegramBotBody;
}

/** The stored record, or null when there is none. */
async function fetchStored(context: RequestsContext): Promise<unknown> {
  try {
    const answer = await context.client.request('GET', `/v1/me/credentials/${KIND}`);
    return isRecord(answer) ? (answer.record ?? null) : null;
  } catch (error) {
    if (error instanceof HubError && error.code === 'not_found') return null;
    throw error;
  }
}

function me(context: RequestsContext) {
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) refuse('unauthorized');
  return { userId, identity };
}

/** Verifies and opens the stored record (module comment). */
async function openStored(context: RequestsContext, record: unknown): Promise<Opened> {
  const { userId, identity } = me(context);
  const header = isRecord(record) && isRecord(record.header) ? (record.header as Fields) : {};
  if (header.owner !== userId || header.kind !== KIND) refuse('header_invalid');
  const sigKey = authorKey(context.store, userId, identity, header.author) ?? refuse('author_not_writer');
  const checked = await verifyCredential(record, sigKey);
  const keys = (await listOwnKeys(context, userId, identity)).opening;
  const secret = keys.find((item) => item.epoch === checked.epoch)?.key ?? refuse('epoch_stale');
  const body = parseJson(await openCredential(secret, record, sigKey));
  if (!isTelegramBotBody(body)) refuse('params_invalid');
  return { header: checked, body };
}

/** The user's bot as far as it may be shown (module comment). Only a failure of the record itself (its crypto or form)
 *  marks it unverifiable; a refusal of the hub while it is opened fails the read. */
export async function readTelegram(context: RequestsContext): Promise<TelegramRecord> {
  me(context);
  const record = await fetchStored(context);
  if (record === null) return { status: 'none' };
  let opened: Opened;
  try {
    opened = await openStored(context, record);
  } catch (error) {
    if (!(error instanceof CryptoError || error instanceof RequestError)) throw error;
    return { status: 'unverifiable', code: error.code };
  }
  const { body, header } = opened;
  return {
    status: 'verified',
    version: header.version as number,
    botId: body.bot_id,
    botUsername: body.bot_username,
    accounts: body.accounts.map((item) => ({ userId: item.user_id, linkedAt: parseTime(item.linked_at) })),
    noticeConfirmedAt: parseTime(body.notice_confirmed_at),
  };
}

// --- writing ---

/** Seals `body` as the version after `stored` (or the first one) and puts it with its plaintext bot ID. */
async function put(context: RequestsContext, stored: Fields | null, body: TelegramBotBody): Promise<void> {
  const { userId, identity } = me(context);
  // the epoch every record is sealed under, with its check of an epoch only an agent of the user wrapped (records.ts)
  const latest = await currentKey(context, userId, identity);
  const expected = stored === null ? 0 : (stored.version as number);
  const header = newHeader({
    id: stored === null ? uuid7(context.now()) : (stored.id as string),
    owner: userId,
    kind: KIND,
    version: expected + 1,
    epoch: latest.epoch,
    author: userId,
    ts: formatTime(context.now()),
  });
  const record = await sealCredential(latest.key, header, bodyJson(body), identity.sig.privateKey);
  let answer: unknown;
  try {
    answer = await context.client.request('PUT', `/v1/me/credentials/${KIND}`, {
      body: { record, expected_version: expected, bot_id: body.bot_id },
    });
  } catch (error) {
    if (
      error instanceof HubError &&
      error.code === 'id_conflict' &&
      isRecord(error.detail) &&
      error.detail.reason === 'bot_in_use'
    )
      refuse('bot_in_use');
    throw error;
  }
  if (!isRecord(answer) || answer.version !== expected + 1) throw new HubError('unavailable', 200);
}

/** Runs `write` once more after a concurrent write. */
async function retried(write: () => Promise<void>): Promise<void> {
  try {
    await write();
  } catch (error) {
    if (!(error instanceof HubError) || !CONCURRENT.has(error.code)) throw error;
    await write();
  }
}

export interface ConnectInput {
  readonly token: string;
  readonly username: string;
  /** Unix ms of the user's confirmation of the notice. */
  readonly noticeConfirmedAt: number;
}

/** Connects the user's bot (module comment); `invalid_token` / `invalid_username` for a form the contract refuses. */
export async function connectTelegram(context: RequestsContext, input: ConnectInput): Promise<void> {
  const parsed = parseToken(input.token) ?? refuse('invalid_token');
  const username = parseUsername(input.username);
  if (username === false) refuse('invalid_username');
  const read = new ReadFirst();
  await retried(async () => {
    const record = await fetchStored(context);
    // a stored record (also one that does not open) is replaced: its ID and version are read from its header, which
    // `newHeader` checks again; the hub refuses a version that is not its stored one
    const header = isRecord(record) && isRecord(record.header) ? (record.header as Fields) : null;
    read.hold(record === null ? null : (header?.id ?? ''));
    await put(context, header, {
      token: parsed.token,
      bot_id: parsed.botId,
      bot_username: username,
      accounts: record === null ? [] : await keptAccounts(context, record, parsed.botId),
      notice_confirmed_at: formatTime(input.noticeConfirmedAt),
    });
  });
}

/** The linked accounts a new token of the same bot keeps: those of the stored record when it opens and names `botId`;
 *  none for another bot or a record that does not open. A refusal of the hub while it is opened fails the write. */
async function keptAccounts(
  context: RequestsContext,
  record: unknown,
  botId: number,
): Promise<TelegramBotBody['accounts']> {
  try {
    const { body } = await openStored(context, record);
    return body.bot_id === botId ? body.accounts : [];
  } catch (error) {
    if (!(error instanceof CryptoError || error instanceof RequestError)) throw error;
    return [];
  }
}

/** Leaves the linked account `telegramUserId` out of the record (its next version); an account the stored record does
 *  not name (removed meanwhile) writes nothing. */
export async function removeAccount(context: RequestsContext, telegramUserId: number): Promise<void> {
  await retried(async () => {
    const record = (await fetchStored(context)) ?? refuse('not_found');
    const opened = await openStored(context, record);
    const accounts = opened.body.accounts.filter((item) => item.user_id !== telegramUserId);
    if (accounts.length === opened.body.accounts.length) return;
    await put(context, opened.header, { ...opened.body, accounts });
  });
}

// --- the hub's state of the bot ---

export interface TelegramStatus {
  readonly botId: number;
  readonly state: TelegramState;
  /** Unix ms since the state holds, null when the hub names none. */
  readonly stateAt: number | null;
  /** Messages the bot did not take (senders not linked, group chats, bots), as the device counted them. */
  readonly refused: number;
  /** Messages to a linked chat Telegram refused because the account blocked the bot, as the device counted them. */
  readonly blocked: number;
}

/** The bound of `$defs/telegram_counter` (`contracts/common.json`): the hub's integer columns. */
export const COUNTER_MAX = 2147483647;

const isCount = (value: unknown): value is number =>
  Number.isSafeInteger(value) && (value as number) >= 0 && (value as number) <= COUNTER_MAX;

/** `GET /v1/me/telegram`: the state the hub keeps, or null without a bot; a malformed answer is `unavailable`. */
export async function loadTelegramStatus(context: RequestsContext): Promise<TelegramStatus | null> {
  const answer = await context.client.request('GET', '/v1/me/telegram');
  if (!isRecord(answer) || !('telegram' in answer)) throw new HubError('unavailable', 200);
  const found = answer.telegram;
  if (found === null) return null;
  if (
    !isRecord(found) ||
    !Number.isSafeInteger(found.bot_id) ||
    (found.bot_id as number) < 1 ||
    !(STATES as readonly unknown[]).includes(found.state) ||
    !isCount(found.refused) ||
    !isCount(found.blocked)
  )
    throw new HubError('unavailable', 200);
  let stateAt: number | null;
  try {
    stateAt = found.state_at === null ? null : parseTime(found.state_at);
  } catch {
    throw new HubError('unavailable', 200);
  }
  return {
    botId: found.bot_id as number,
    state: found.state as TelegramState,
    stateAt,
    refused: found.refused,
    blocked: found.blocked,
  };
}

// --- linking a Telegram account ---

/** A fresh link code (module comment). */
export function newLinkCode(): string {
  // five bits per Crockford-32 character: 8 characters are 5 random bytes, no padding bit
  return crockford32(random((LINK_CODE_LENGTH * 5) / 8));
}

/** `b64u(SHA-256("telegram-link\0" || code))`. */
export async function codeHash(code: string): Promise<string> {
  return b64uEncode(await sha256(concat(utf8('telegram-link\u0000'), utf8(code))));
}

/** The deep link that sends `/start <code>` to the bot. */
export const deepLink = (username: string, code: string): string =>
  `https://t.me/${encodeURIComponent(username)}?start=${encodeURIComponent(code)}`;

/** The device of the hosted orchestrator's main session that takes the link, or why there is none. */
export type LinkDevice = { readonly device: string } | { readonly missing: 'no_orchestrator' };

/** Names the device of the user's hosted orchestrator of `GET /v1/me/orchestrator` (module comment). */
export async function linkDevice(context: RequestsContext): Promise<LinkDevice> {
  const found = await loadHosted(context.client);
  const device = found?.session?.deviceId ?? null;
  if (found === null || device === null || !LINK_PHASES.includes(found.status.phase))
    return { missing: 'no_orchestrator' };
  return { device };
}

/** Seals and posts `telegram.link {code_hash}` to `device`. */
export async function startLink(context: RequestsContext, device: string, code: string): Promise<PreparedRequest> {
  const prepared = await prepareRequest(context, {
    device,
    kind: 'telegram.link',
    body: { code_hash: await codeHash(code) },
  });
  await submitRequest(context, prepared);
  return prepared;
}

/** Seals and posts the follow-up `{cancel: true}` of the link request `original` (the user closed the flow): the device
 *  ends the open request (`failed` `timeout`) and drops its code, so a later `/start` with it links nothing. */
export async function cancelLink(context: RequestsContext, original: PreparedRequest): Promise<void> {
  const prepared = await prepareRequest(context, {
    device: original.device.device,
    kind: 'telegram.link',
    body: { cancel: true },
    follows: original,
  });
  await submitRequest(context, prepared);
}
