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
// - `connectTelegram`: a new body (no account yet) sealed under the newest own `CK` and `PUT
//   /v1/me/credentials/telegram_bot` with the plaintext `bot_id` next to the record (the hub keeps one user per bot);
//   another user's bot is `409 id_conflict` with `detail.reason` `bot_in_use`, refused here as `bot_in_use`.
// - `removeAccount`: the stored record opened, the account left out and sealed again as the next version.
// - `disconnectTelegram`: `DELETE /v1/me/credentials/telegram_bot` (`404` counts as done).
// - A write that meets a concurrent one (`version_conflict`, `epoch_stale`) is built once more on the stored record.
// - `loadTelegramStatus`: `GET /v1/me/telegram` - the state the hub keeps of the bot, shown as it is (E-58).
// - The link of a Telegram account (`telegram.link`, a device request to the device of the hosted orchestrator's main
//   session): `linkDevice` names that device from the first entry of the list of `GET /v1/me/orchestrator`
//   (`loadHosted`, newest first), the user's newest hosted orchestrator whose task is not closed whatever its phase, as
//   the hub's `newest_main_device` takes it. Only a running, connecting or paused one with a device gives its device;
//   any other phase, or one without a device, is `no_orchestrator` - an older orchestrator never takes the link.
//   `newLinkCode` draws the 8-character Crockford-32 code, `codeHash` is
//   `b64u(SHA-256("telegram-link\0" || code))`, `startLink` seals and posts `{code_hash}`; the code itself never leaves
//   the browser except in the deep link the user opens (`deepLink`).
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
import { listOwnKeys } from './records';
import { botIdOf, isTelegramBotBody, type TelegramBotBody, USERNAME_RE } from './telegram-body';

export const KIND = 'telegram_bot';
const CONCURRENT = new Set(['version_conflict', 'epoch_stale']);
/** The link code: 8 Crockford-32 characters (40 random bits). */
export const LINK_CODE_LENGTH = 8;
/** How long the link request lives at the hub (`telegram.link`). */
export const LINK_TTL_MS = 10 * 60_000;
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
  const latest = (await listOwnKeys(context, userId, identity)).keys[0] ?? refuse('epoch_stale');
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
  const body: TelegramBotBody = {
    token: parsed.token,
    bot_id: parsed.botId,
    bot_username: username,
    accounts: [],
    notice_confirmed_at: formatTime(input.noticeConfirmedAt),
  };
  await retried(async () => {
    const record = await fetchStored(context);
    // a stored record (also one that does not open) is replaced: its ID and version are read from its header, which
    // `newHeader` checks again; the hub refuses a version that is not its stored one
    const header = isRecord(record) && isRecord(record.header) ? (record.header as Fields) : null;
    await put(context, header, body);
  });
}

/** Leaves the linked account `telegramUserId` out of the record (its next version). */
export async function removeAccount(context: RequestsContext, telegramUserId: number): Promise<void> {
  await retried(async () => {
    const record = (await fetchStored(context)) ?? refuse('not_found');
    const opened = await openStored(context, record);
    const accounts = opened.body.accounts.filter((item) => item.user_id !== telegramUserId);
    await put(context, opened.header, { ...opened.body, accounts });
  });
}

/** Deletes the record (`404` counts as done). */
export async function disconnectTelegram(context: RequestsContext): Promise<void> {
  try {
    await context.client.request('DELETE', `/v1/me/credentials/${KIND}`);
  } catch (error) {
    if (!(error instanceof HubError) || error.code !== 'not_found') throw error;
  }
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

const isCount = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;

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
  return crockford32(random(5));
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

/** Names the device of the newest hosted orchestrator of `GET /v1/me/orchestrator` (module comment). */
export async function linkDevice(context: RequestsContext): Promise<LinkDevice> {
  const newest = (await loadHosted(context.client)).entries[0];
  const device = newest?.session?.deviceId ?? null;
  if (newest === undefined || device === null || !LINK_PHASES.includes(newest.status.phase))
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
