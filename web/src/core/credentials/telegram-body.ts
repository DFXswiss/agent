// The body of the `telegram_bot` credential record (`contracts/credentials/telegram_bot.json`): the user's own Telegram
// bot (its token, the bot ID the token names, the bot's username for the deep link), the Telegram accounts linked to
// the user's hosted orchestrator and the time the user confirmed the notice that Telegram bot chats are not end-to-end
// encrypted. A leaf module (no import of the record code), so the closed check of every kind can name it too.
import { parseTime } from '../encoding/time';
import { isRecord } from '../registry';

/** The form of a bot token: the bot's numeric ID, a colon and the secret part. */
export const TOKEN_RE = /^[0-9]{5,15}:[A-Za-z0-9_-]{30,64}$/;
/** A Telegram bot username (without `@`): 5 to 32 letters, digits and underscores, starting with a letter. */
export const USERNAME_RE = /^[A-Za-z][A-Za-z0-9_]{4,31}$/;
/** At most this many linked Telegram accounts. */
export const MAX_ACCOUNTS = 10;

export interface TelegramAccount {
  readonly user_id: number;
  readonly chat_id: number;
  readonly linked_at: string;
}

export interface TelegramBotBody {
  readonly token: string;
  readonly bot_id: number;
  readonly bot_username: string | null;
  readonly accounts: readonly TelegramAccount[];
  readonly notice_confirmed_at: string;
}

const BODY_KEYS = ['accounts', 'bot_id', 'bot_username', 'notice_confirmed_at', 'token'];
const ACCOUNT_KEYS = ['chat_id', 'linked_at', 'user_id'];

const keysAre = (value: Record<string, unknown>, keys: readonly string[]): boolean =>
  Object.keys(value).sort().join(',') === keys.join(',');

const isPositive = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 1;

const isTime = (value: unknown): boolean => {
  try {
    parseTime(value);
    return true;
  } catch {
    return false;
  }
};

/**
 * The bot ID a token of the form names: the number before the colon, as the contract, the runner and the agent tool
 * read it (leading zeros too; at most 15 digits, so always a safe integer), or null for another form or for 0.
 */
export function botIdOf(token: unknown): number | null {
  if (typeof token !== 'string' || !TOKEN_RE.test(token)) return null;
  const id = Number(token.slice(0, token.indexOf(':')));
  return isPositive(id) ? id : null;
}

const isAccount = (value: unknown): value is TelegramAccount =>
  isRecord(value) &&
  keysAre(value, ACCOUNT_KEYS) &&
  isPositive(value.user_id) &&
  isPositive(value.chat_id) &&
  isTime(value.linked_at);

/** The body exactly as the contract allows it: the bot ID is the number before the colon, unique accounts. */
export const isTelegramBotBody = (value: unknown): value is TelegramBotBody =>
  isRecord(value) &&
  keysAre(value, BODY_KEYS) &&
  botIdOf(value.token) !== null &&
  value.bot_id === botIdOf(value.token) &&
  (value.bot_username === null || (typeof value.bot_username === 'string' && USERNAME_RE.test(value.bot_username))) &&
  Array.isArray(value.accounts) &&
  value.accounts.length <= MAX_ACCOUNTS &&
  value.accounts.every(isAccount) &&
  new Set(value.accounts.map((item: TelegramAccount) => item.user_id)).size === value.accounts.length &&
  isTime(value.notice_confirmed_at);
