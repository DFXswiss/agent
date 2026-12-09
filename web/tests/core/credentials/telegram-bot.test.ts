// U-WEB-credentials-telegram-bot: the user's own Telegram bot for the hosted orchestrator (ADR-706) is a credential
// kind of its own; the closed check of every kind (`validBody`) takes the body check of
// `core/credentials/telegram-body` and agrees with every fixture of contracts/credentials/telegram_bot.json, plus the
// two rules the schema cannot state - the bot_id is the number before the colon of the token, no account is linked
// twice. Its summary shows nothing: its one place is the settings section "Telegram" (rule E-61).
import { describe, expect, it } from 'vitest';
import { CREDENTIAL_KINDS, isCredentialKind, summarize, validBody } from '../../../src/core/credentials/records';
import { isTelegramBotBody, MAX_ACCOUNTS } from '../../../src/core/credentials/telegram-body';
import { KINDS } from '../../../src/core/crypto/credential';

const FIXTURES: Record<string, unknown> = import.meta.glob(
  '../../../../contracts/fixtures/credentials/telegram_bot/*/*.json',
  { eager: true, import: 'default' },
);
const TOKEN = '123456789:FAKE-test-token-not-real-000000000000';
const ACCOUNT = { user_id: 100000001, chat_id: 100000001, linked_at: '2026-12-07T10:00:00.000Z' };
const BODY = {
  token: TOKEN,
  bot_id: 123456789,
  bot_username: 'example_orchestrator_bot',
  accounts: [ACCOUNT],
  notice_confirmed_at: '2026-12-07T09:58:00.000Z',
};
const accounts = (count: number) =>
  Array.from({ length: count }, (_, index) => ({ ...ACCOUNT, user_id: index + 1, chat_id: index + 1 }));

describe('the Telegram bot record', () => {
  it('is a known kind', () => {
    expect(KINDS).toContain('telegram_bot');
    expect(CREDENTIAL_KINDS).toContain('telegram_bot');
    expect(isCredentialKind('telegram_bot')).toBe(true);
    expect(MAX_ACCOUNTS).toBe(10);
  });

  it('agrees with every fixture of the contract', () => {
    const fixtures = Object.entries(FIXTURES);
    expect(fixtures.length).toBeGreaterThanOrEqual(8);
    for (const [path, instance] of fixtures) {
      expect(validBody('telegram_bot', instance), path).toBe(path.includes('/valid/'));
    }
  });

  it('accepts exactly the body of the contract and its two rules', () => {
    expect(validBody('telegram_bot', BODY)).toBe(true);
    expect(validBody('telegram_bot', { ...BODY, bot_username: null, accounts: [] })).toBe(true);
    expect(validBody('telegram_bot', { ...BODY, accounts: accounts(MAX_ACCOUNTS) })).toBe(true);
    // the number before the colon, leading zeros too (as the runner and the agent tool read it)
    const padded = '0123456789:FAKE-test-token-not-real-000000000000';
    expect(validBody('telegram_bot', { ...BODY, token: padded })).toBe(true);
    for (const broken of [
      // the rules the schema cannot state
      { bot_id: 123456780 },
      { token: padded, bot_id: 1234567890 },
      { accounts: [ACCOUNT, { ...ACCOUNT, chat_id: 100000002 }] },
      // the token
      { token: 123456789 },
      { token: '1234:FAKE-test-token-not-real-000000000000' },
      { token: '123456789:short' },
      { token: `${TOKEN}\n` },
      // the bot
      { bot_id: true },
      { bot_id: 0 },
      { bot_id: 123456789.5 },
      { bot_username: 'abc' },
      { bot_username: '@example_bot' },
      { bot_username: 7 },
      // the accounts
      { accounts: { user_id: 1 } },
      { accounts: accounts(MAX_ACCOUNTS + 1) },
      { accounts: ['100000001'] },
      { accounts: [{ ...ACCOUNT, first_name: 'Example' }] },
      { accounts: [{ user_id: 100000001, chat_id: 100000001 }] },
      { accounts: [{ ...ACCOUNT, user_id: 0 }] },
      { accounts: [{ ...ACCOUNT, chat_id: -100000001 }] },
      { accounts: [{ ...ACCOUNT, linked_at: 'yesterday' }] },
      // the notice and the key set
      { notice_confirmed_at: '2026-12-07' },
      { notice_confirmed_at: null },
      { webhook: 'https://example.com/hook' },
    ]) {
      expect(validBody('telegram_bot', { ...BODY, ...broken }), JSON.stringify(broken)).toBe(false);
    }
    for (const field of Object.keys(BODY)) {
      const rest = Object.fromEntries(Object.entries(BODY).filter(([key]) => key !== field));
      expect(isTelegramBotBody(rest), field).toBe(false);
    }
    expect(isTelegramBotBody('x')).toBe(false);
    expect(isTelegramBotBody([BODY])).toBe(false);
  });

  it('is summarized without anything of the body', () => {
    expect(summarize('telegram_bot', BODY)).toEqual({ kind: 'telegram_bot' });
  });
});
