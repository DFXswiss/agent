// The user's Telegram bot in the browser (settings section "Telegram"): the `telegram_bot` body exactly as the contract
// allows it, the token form and its bot ID, reading the record (verified and opened, never the token), connecting with
// the plaintext `bot_id` (another user's bot is `bot_in_use`; a new token of the same bot keeps the linked accounts),
// removing a linked account as the record's next version, disconnecting, the hub's state of the bot, and the link of a
// Telegram account (`telegram.link {code_hash}` to the device of the hosted orchestrator's main session).
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { b64uDecode } from '../../../src/core/encoding/b64u';
import { fromUtf8 } from '../../../src/core/encoding/bytes';
import { openRequest } from '../../../src/core/crypto/request';
import { CERT_VERSION_REPLACING, CROCKFORD32, signCert } from '../../../src/core/crypto/agent';
import { Secret } from '../../../src/core/crypto/secret';
import { signWrap, wrapKey } from '../../../src/core/crypto/wrap';
import { currentKey, deleteCredential, listOwnKeys } from '../../../src/core/credentials/records';
import { setProfile } from '../../../src/core/store/slices/me';
import { blockOrg, setLog } from '../../../src/core/store/slices/orgs';
import { botIdOf, isTelegramBotBody, MAX_ACCOUNTS, TOKEN_RE } from '../../../src/core/credentials/telegram-body';
import {
  cancelLink,
  codeHash,
  connectTelegram,
  COUNTER_MAX,
  deepLink,
  KIND,
  LINK_CODE_LENGTH,
  linkDevice,
  loadTelegramStatus,
  newLinkCode,
  parseToken,
  parseUsername,
  readTelegram,
  removeAccount,
  startLink,
  STATES,
} from '../../../src/core/credentials/telegram';
import { checkResponseBody, validRequestBody } from '../../../src/core/requests/bodies';
import { HubError } from '../../../src/core/net/signedFetch';
import { RequestError } from '../../../src/core/requests/client';
import { actor } from '../log/world';
import {
  account,
  BOT_ID,
  botBody,
  orchestrator,
  OTHER_TOKEN,
  RECORD_ID,
  T0,
  TOKEN,
  telegramWorld,
} from './telegram-hub';

const NOW = Date.parse('2026-11-21T12:00:00.000Z');

describe('the body', () => {
  it('names the bot ID of a token of the form only', () => {
    expect(TOKEN_RE.test(TOKEN)).toBe(true);
    expect(botIdOf(TOKEN)).toBe(BOT_ID);
    expect(botIdOf(7)).toBeNull();
    expect(botIdOf('1234:FAKE-test-token-not-real-000000000000')).toBeNull(); // 4 digits
    expect(botIdOf('123456789:short')).toBeNull();
    expect(botIdOf(`123456789:${'x'.repeat(65)}`)).toBeNull();
    expect(botIdOf('123456789:FAKE test token not real 0000000000')).toBeNull();
    // a prefix with leading zeros names its number, as the contract's pattern, the runner and the agent tool read it;
    // the ID 0 and more than 15 digits name no bot ID
    const padded = '0123456789:FAKE-test-token-not-real-000000000000';
    expect(botIdOf(padded)).toBe(123456789);
    expect(isTelegramBotBody(botBody({ token: padded, bot_id: 123456789 }))).toBe(true);
    expect(isTelegramBotBody(botBody({ token: padded, bot_id: 1234567890 }))).toBe(false);
    expect(botIdOf('00000:FAKE-test-token-not-real-000000000000')).toBeNull();
    expect(botIdOf('99999999999999999999:FAKE-test-token-not-real-000000000000')).toBeNull();
    // at most 15 digits before the colon: every such number is below the hub's `BotId` bound 2^53-1
    expect(TOKEN_RE.test('999999999999999:FAKE-test-token-not-real-000000000000')).toBe(true);
    expect(botIdOf('999999999999999:FAKE-test-token-not-real-000000000000')).toBe(999999999999999);
    expect(TOKEN_RE.test('1000000000000000:FAKE-test-token-not-real-000000000000')).toBe(false);
  });

  it('accepts exactly the body of the contract', () => {
    expect(isTelegramBotBody(botBody())).toBe(true);
    expect(isTelegramBotBody(botBody({ bot_username: null, accounts: [account(1), account(2)] }))).toBe(true);
    for (const name of ['abcde', `a${'b'.repeat(31)}`, 'Fake_Bot_2'])
      expect(isTelegramBotBody(botBody({ bot_username: name })), name).toBe(true);
    const many = Array.from({ length: MAX_ACCOUNTS }, (_, i) => account(i + 1));
    expect(isTelegramBotBody(botBody({ accounts: many }))).toBe(true);
    for (const broken of [
      { token: 'x' },
      { bot_id: BOT_ID + 1 },
      { bot_id: String(BOT_ID) },
      { bot_username: 7 },
      // the username of the contract: 5 to 32 letters, digits and underscores, starting with a letter, without `@`
      { bot_username: '' },
      { bot_username: 'abcd' },
      { bot_username: '1fake_bot' },
      { bot_username: '@fake_test_bot' },
      { bot_username: 'fake-test-bot' },
      { bot_username: `a${'b'.repeat(32)}` },
      { accounts: 'x' },
      { accounts: [...many, account(MAX_ACCOUNTS + 1)] },
      { accounts: [account(1), account(1)] },
      { accounts: ['x'] },
      { accounts: [{ ...account(1), extra: 1 }] },
      { accounts: [account(0)] },
      { accounts: [{ ...account(1), chat_id: 0 }] },
      { accounts: [account(1, 'yesterday')] },
      { notice_confirmed_at: 'now' },
      { extra: 1 },
    ])
      expect(isTelegramBotBody(botBody(broken)), JSON.stringify(broken)).toBe(false);
    const missing: Record<string, unknown> = botBody();
    delete missing.notice_confirmed_at;
    expect(isTelegramBotBody(missing)).toBe(false);
    expect(isTelegramBotBody(null)).toBe(false);
  });
});

describe('the form', () => {
  it('reads the token and the username as typed', () => {
    expect(parseToken(`  ${TOKEN}\n`)).toEqual({ token: TOKEN, botId: BOT_ID });
    expect(parseToken('not a token')).toBeNull();
    expect(parseUsername('  ')).toBeNull();
    expect(parseUsername('@fake_test_bot')).toBe('fake_test_bot');
    expect(parseUsername('fake_test_bot')).toBe('fake_test_bot');
    expect(parseUsername('ab')).toBe(false);
    expect(parseUsername('1bot_name')).toBe(false);
    expect(parseUsername('fake-test-bot')).toBe(false);
    expect(parseUsername(`a${'b'.repeat(32)}`)).toBe(false);
    // every name the form takes is one the record's body takes
    for (const typed of ['@abcde', ` a${'b'.repeat(31)} `]) {
      const name = parseUsername(typed);
      expect(isTelegramBotBody(botBody({ bot_username: name })), typed).toBe(true);
    }
  });
});

describe('readTelegram', () => {
  it('is none without a record, also when the hub answers without one', async () => {
    const { t, hub } = await telegramWorld();
    expect(await readTelegram(t.context)).toEqual({ status: 'none' });
    t.client.on(`GET /v1/me/credentials/${KIND}`, () => 'odd');
    expect(await readTelegram(t.context)).toEqual({ status: 'none' });
    t.client.on(`GET /v1/me/credentials/${KIND}`, () => ({}));
    expect(await readTelegram(t.context)).toEqual({ status: 'none' });
    expect(hub.stored).toBeNull();
  });

  it('opens the record and shows the bot, the accounts and the notice, never the token or a chat ID', async () => {
    const { t, hub } = await telegramWorld();
    await hub.seed(botBody({ accounts: [account(42, '2026-11-21T12:05:00.000Z')] }), { version: 3 });
    const found = await readTelegram(t.context);
    expect(found).toEqual({
      status: 'verified',
      version: 3,
      botId: BOT_ID,
      botUsername: 'fake_test_bot',
      accounts: [{ userId: 42, linkedAt: Date.parse('2026-11-21T12:05:00.000Z') }],
      noticeConfirmedAt: Date.parse(T0),
    });
    expect(JSON.stringify(found)).not.toContain(TOKEN.split(':')[1]);
    expect(JSON.stringify(found)).not.toContain('chat');
  });

  it('opens a record the device of the orchestrator wrote (the runner adds a linked account)', async () => {
    const { t, hub } = await telegramWorld();
    await hub.seed(botBody({ accounts: [account(7)] }), { author: t.device, version: 2 });
    expect(await readTelegram(t.context)).toMatchObject({ status: 'verified', accounts: [{ userId: 7 }] });
  });

  it('marks a record that does not open with its code', async () => {
    const { t, hub } = await telegramWorld();
    const stranger = await actor('telegram-stranger');
    const cases: [() => Promise<unknown>, string][] = [
      [() => hub.seed(botBody(), { owner: stranger.id }), 'header_invalid'],
      [() => hub.seed(botBody(), { author: stranger }), 'author_not_writer'],
      [() => hub.seed(botBody(), { epoch: 2 }), 'epoch_stale'],
      [() => hub.seed(botBody({ bot_id: 1 })), 'params_invalid'],
    ];
    for (const [seed, code] of cases) {
      await seed();
      expect(await readTelegram(t.context)).toEqual({ status: 'unverifiable', code });
    }
    // another kind under this path, a record without a header, and a record whose signature does not verify
    const other = await hub.seed(botBody());
    hub.stored = { record: { ...other, header: { ...other.header, kind: 'mailbox' } } as never, version: 1 };
    expect(await readTelegram(t.context)).toEqual({ status: 'unverifiable', code: 'header_invalid' });
    for (const record of ['odd', { header: 'odd' }]) {
      hub.stored = { record: record as never, version: 1 };
      expect(await readTelegram(t.context)).toEqual({ status: 'unverifiable', code: 'header_invalid' });
    }
    const good = await hub.seed(botBody());
    const sig = good.sig.replace(/^./, (c) => (c === 'A' ? 'B' : 'A'));
    hub.stored = { record: { ...good, sig } as never, version: 1 };
    expect(await readTelegram(t.context)).toEqual({ status: 'unverifiable', code: 'signature_invalid' });
  });

  it('fails the read for a refusal of the hub while the record is opened (not a fault of the record)', async () => {
    const { t, hub } = await telegramWorld();
    await hub.seed(botBody());
    t.client.on('GET /v1/wraps', () => {
      throw new HubError('rate_limited', 429);
    });
    await expect(readTelegram(t.context)).rejects.toMatchObject({ code: 'rate_limited' });
  });

  it('fails with the hub refusal of the read and needs the signed-in user', async () => {
    const { t, hub } = await telegramWorld();
    hub.failGet = new HubError('unavailable', 503);
    await expect(readTelegram(t.context)).rejects.toMatchObject({ code: 'unavailable' });
    t.store.update('me', (me) => ({ ...me, identity: null }));
    await expect(readTelegram(t.context)).rejects.toMatchObject({ code: 'unauthorized' });
    t.store.update('me', (me) => ({ ...me, userId: null }));
    await expect(readTelegram(t.context)).rejects.toMatchObject({ code: 'unauthorized' });
  });
});

describe('connectTelegram', () => {
  it('seals a new record with the plaintext bot ID and no account', async () => {
    const { t, hub } = await telegramWorld();
    await connectTelegram(t.context, { token: ` ${TOKEN} `, username: '@fake_test_bot', noticeConfirmedAt: NOW });
    expect(hub.puts).toHaveLength(1);
    expect(hub.puts[0]).toMatchObject({ expected_version: 0, bot_id: BOT_ID });
    expect(Object.keys(hub.puts[0]!).sort()).toEqual(['bot_id', 'expected_version', 'record']);
    // the token travels only inside the sealed record
    expect(JSON.stringify(t.client.calls)).not.toContain(TOKEN.split(':')[1]);
    expect(await hub.opened()).toEqual({
      token: TOKEN,
      bot_id: BOT_ID,
      bot_username: 'fake_test_bot',
      accounts: [],
      notice_confirmed_at: '2026-11-21T12:00:00.000Z',
    });
    expect(hub.stored!.version).toBe(1);
  });

  it('replaces a stored record (also one that does not open) as its next version under its ID', async () => {
    const { t, hub } = await telegramWorld();
    const stranger = await actor('telegram-stranger');
    await hub.seed(botBody({ accounts: [account(5)] }), { author: stranger, version: 4 });
    await connectTelegram(t.context, { token: OTHER_TOKEN, username: '', noticeConfirmedAt: NOW });
    expect(hub.puts[0]).toMatchObject({ expected_version: 4, bot_id: 987654321 });
    expect((hub.stored!.record.header as Record<string, unknown>).id).toBe(RECORD_ID);
    expect(await hub.opened()).toMatchObject({ bot_username: null, accounts: [], bot_id: 987654321 });
  });

  it('keeps the linked accounts for a new token of the same bot and drops them for another bot', async () => {
    const { t, hub } = await telegramWorld();
    const renewed = `${BOT_ID}:FAKE-test-token-not-real-222222222222`;
    await hub.seed(botBody({ accounts: [account(5), account(6)] }), { author: t.device, version: 2 });
    await connectTelegram(t.context, { token: renewed, username: '', noticeConfirmedAt: NOW });
    expect(await hub.opened()).toEqual({
      token: renewed,
      bot_id: BOT_ID,
      bot_username: null,
      accounts: [account(5), account(6)],
      notice_confirmed_at: '2026-11-21T12:00:00.000Z',
    });
    expect(hub.stored!.version).toBe(3);
    await connectTelegram(t.context, { token: OTHER_TOKEN, username: '', noticeConfirmedAt: NOW });
    expect(await hub.opened()).toMatchObject({ token: OTHER_TOKEN, bot_id: 987654321, accounts: [] });
    expect(hub.stored!.version).toBe(4);
  });

  it('starts a new status row for another record of the same bot, as the hub does', async () => {
    const { t, hub } = await telegramWorld();
    await hub.seed(botBody());
    hub.status = { telegram: { bot_id: BOT_ID, state: 'ok', state_at: T0, refused: 3, blocked: 1 } };
    // the same record and bot: `unchecked` at the write, the counters kept
    await connectTelegram(t.context, { token: TOKEN, username: '', noticeConfirmedAt: NOW });
    expect(hub.status).toEqual({
      telegram: { bot_id: BOT_ID, state: 'unchecked', state_at: T0, refused: 3, blocked: 1 },
    });
    // the record is gone without its delete reaching this browser, and a new one is written under another ID: the
    // hub's `credential_id` differs, so its row starts again (`telegram.store.mirror`)
    hub.status = { telegram: { bot_id: BOT_ID, state: 'ok', state_at: T0, refused: 3, blocked: 1 } };
    hub.stored = null;
    await connectTelegram(t.context, { token: TOKEN, username: '', noticeConfirmedAt: NOW });
    expect((hub.stored!.record.header as Record<string, unknown>).id).not.toBe(RECORD_ID);
    expect(hub.status).toEqual({
      telegram: { bot_id: BOT_ID, state: 'unchecked', state_at: null, refused: 0, blocked: 0 },
    });
  });

  it('starts with no account when the stored record of the same bot does not open', async () => {
    const { t, hub } = await telegramWorld();
    // a signature that does not verify (a fault of the crypto) and an author who is no writer (a refusal of the form)
    const good = await hub.seed(botBody({ accounts: [account(5)] }));
    const sig = good.sig.replace(/^./, (c) => (c === 'A' ? 'B' : 'A'));
    hub.stored = { record: { ...good, sig } as never, version: 1 };
    await connectTelegram(t.context, { token: TOKEN, username: '', noticeConfirmedAt: NOW });
    expect(await hub.opened()).toMatchObject({ bot_id: BOT_ID, accounts: [] });
    await hub.seed(botBody({ accounts: [account(5)] }), { author: await actor('telegram-stranger'), version: 3 });
    await connectTelegram(t.context, { token: TOKEN, username: '', noticeConfirmedAt: NOW });
    expect(await hub.opened()).toMatchObject({ bot_id: BOT_ID, accounts: [] });
    expect(hub.stored!.version).toBe(4);
  });

  it('fails for a refusal of the hub while the stored record is opened, writing nothing', async () => {
    const { t, hub } = await telegramWorld();
    await hub.seed(botBody({ accounts: [account(5)] }));
    t.client.on('GET /v1/wraps', () => {
      throw new HubError('rate_limited', 429);
    });
    await expect(
      connectTelegram(t.context, { token: TOKEN, username: '', noticeConfirmedAt: NOW }),
    ).rejects.toMatchObject({ code: 'rate_limited' });
    expect(hub.puts).toEqual([]);
  });

  it('refuses a token or a username of another form before anything is sent', async () => {
    const { t, hub } = await telegramWorld();
    const input = { token: TOKEN, username: '', noticeConfirmedAt: NOW };
    const before = t.client.calls.length;
    await expect(connectTelegram(t.context, { ...input, token: 'x' })).rejects.toMatchObject({ code: 'invalid_token' });
    await expect(connectTelegram(t.context, { ...input, username: 'a b' })).rejects.toMatchObject({
      code: 'invalid_username',
    });
    expect(hub.puts).toEqual([]);
    expect(t.client.calls.length).toBe(before);
  });

  it('refuses the bot of another user as bot_in_use and keeps every other refusal as it is', async () => {
    const { t, hub } = await telegramWorld();
    const input = { token: TOKEN, username: '', noticeConfirmedAt: NOW };
    hub.taken.add(BOT_ID);
    const error = await connectTelegram(t.context, input).catch((caught: unknown) => caught);
    expect(error).toBeInstanceOf(RequestError);
    expect(error).toMatchObject({ code: 'bot_in_use' });
    // the error names the code only, never the token
    expect(String((error as Error).message)).toBe('bot_in_use');
    hub.taken.clear();
    for (const failure of [
      new HubError('id_conflict', 409, { reason: 'other' }),
      new HubError('id_conflict', 409, null),
      new HubError('forbidden', 403),
    ]) {
      hub.failPut = [failure];
      await expect(connectTelegram(t.context, input)).rejects.toBe(failure);
    }
    expect(hub.stored).toBeNull();
  });

  it('writes once more after a concurrent write, but not twice', async () => {
    const { t, hub } = await telegramWorld();
    const input = { token: TOKEN, username: '', noticeConfirmedAt: NOW };
    hub.failPut = [new HubError('version_conflict', 409)];
    await connectTelegram(t.context, input);
    expect(hub.puts).toHaveLength(2);
    expect(hub.stored!.version).toBe(1);
    hub.failPut = [new HubError('epoch_stale', 400), new HubError('version_conflict', 409)];
    await expect(connectTelegram(t.context, input)).rejects.toMatchObject({ code: 'version_conflict' });
  });

  it('reads the stored ID and version from a record header only when there is one', async () => {
    const { t, hub } = await telegramWorld();
    const input = { token: TOKEN, username: '', noticeConfirmedAt: NOW };
    for (const record of ['odd', { header: 'odd' }]) {
      t.client.on(`GET /v1/me/credentials/${KIND}`, () => ({ record }));
      hub.stored = { record: {} as never, version: 2 };
      // a header the browser cannot read builds the first version; the hub keeps its stored one
      await expect(connectTelegram(t.context, input)).rejects.toMatchObject({ code: 'version_conflict' });
    }
  });

  it('refuses without an own credential key and on a malformed answer', async () => {
    const { t, hub } = await telegramWorld();
    const input = { token: TOKEN, username: '', noticeConfirmedAt: NOW };
    t.client.on(`PUT /v1/me/credentials/${KIND}`, () => ({ version: 7 }));
    await expect(connectTelegram(t.context, input)).rejects.toMatchObject({ code: 'unavailable' });
    t.client.on(`PUT /v1/me/credentials/${KIND}`, () => 'odd');
    await expect(connectTelegram(t.context, input)).rejects.toMatchObject({ code: 'unavailable' });
    t.client.on('GET /v1/wraps', () => ({ wraps: [] }));
    await expect(connectTelegram(t.context, input)).rejects.toMatchObject({ code: 'epoch_stale' });
    expect(hub.stored).toBeNull();
    t.store.update('me', (me) => ({ ...me, userId: null }));
    await expect(connectTelegram(t.context, input)).rejects.toMatchObject({ code: 'unauthorized' });
  });

  it("seals nothing under an epoch only the user's agent wrapped while an org log is missing or blocked", async () => {
    // ADR-082 section 9.15, as every record (`currentKey` of records.ts): a missing or blocked log may hold the agent's
    // revocation, so its epoch is no verdict and the write is `epoch_stale` before anything is sent
    const { t, hub } = await telegramWorld();
    const agent = await actor('the user agent');
    const pub = agent.identity.public();
    const certified = { agent: agent.id, pub, user: t.me.id, gen: 1 };
    const cert = await signCert(t.me.identity.sig.privateKey, certified, CERT_VERSION_REPLACING);
    t.world.add(agent);
    await t.world.batch(t.me, [{ type: 'agent_add', subject: agent.id, user: t.me.id, pub, gen: 1, cert }]);
    setLog(t.store, t.org, t.world.log!);
    // the newest epoch 2 is wrapped for the user by the user's agent only
    const slot = { scope: 'cred', scope_id: t.me.id, epoch: 2, recipient: t.me.id };
    const wrap = await wrapKey(b64uDecode(t.me.identity.public().kem), slot, Secret.of(new Uint8Array(32).fill(2)));
    const sig = await signWrap(agent.identity.sig.privateKey, slot, wrap);
    t.hub.wraps.push({
      ...slot,
      recipient_id: t.me.id,
      wrap,
      sig,
      wrapped_by: agent.id,
      created_at: '2026-11-21T12:10:00.000Z',
    });
    const org = (id: string) => ({ org_id: id, default_wg: `${id} wg`, private: false, role: 'member', name: id });
    const input = { token: TOKEN, username: '', noticeConfirmedAt: NOW };
    // an org of the user whose log the browser has not verified
    setProfile(t.store, { orgs: [org(t.org), org('an org without its log')] });
    const owned = await listOwnKeys(t.context, t.me.id, t.me.identity);
    expect([owned.keys[0]!.epoch, owned.userEpoch]).toEqual([2, 1]);
    await expect(connectTelegram(t.context, input)).rejects.toMatchObject({ code: 'epoch_stale' });
    // an org of the user whose log is blocked
    setProfile(t.store, { orgs: [org(t.org), org('a blocked org')] });
    blockOrg(t.store, 'a blocked org', { code: 'log_chain', stored: null, served: null, lh: null });
    await expect(connectTelegram(t.context, input)).rejects.toMatchObject({ code: 'epoch_stale' });
    expect(hub.puts).toEqual([]);
    expect(hub.stored).toBeNull();
    // with every log verified the agent is active: the epoch the write would go under is its epoch 2
    setProfile(t.store, { orgs: [org(t.org)] });
    expect((await currentKey(t.context, t.me.id, t.me.identity)).epoch).toBe(2);
  });
});

describe('removeAccount', () => {
  it('seals the record again without the account as its next version', async () => {
    const { t, hub } = await telegramWorld();
    await hub.seed(botBody({ accounts: [account(1), account(2)] }), { author: t.device, version: 2 });
    await removeAccount(t.context, 1);
    expect(hub.puts[0]).toMatchObject({ expected_version: 2, bot_id: BOT_ID });
    expect(await hub.opened()).toEqual(botBody({ accounts: [account(2)] }));
    expect(hub.stored!.version).toBe(3);
    // an account the stored record does not name (removed meanwhile) writes nothing: no new version
    await removeAccount(t.context, 99);
    expect(hub.puts).toHaveLength(1);
    expect(hub.stored!.version).toBe(3);
    expect((await hub.opened()).accounts).toEqual([account(2)]);
  });

  it('builds on the stored record once more after a concurrent write', async () => {
    const { t, hub } = await telegramWorld();
    await hub.seed(botBody({ accounts: [account(1)] }));
    hub.failPut = [new HubError('version_conflict', 409)];
    await removeAccount(t.context, 1);
    expect(hub.puts).toHaveLength(2);
    expect((await hub.opened()).accounts).toEqual([]);
  });

  it('refuses without a record and for a record that does not open', async () => {
    const { t, hub } = await telegramWorld();
    await expect(removeAccount(t.context, 1)).rejects.toMatchObject({ code: 'not_found' });
    await hub.seed(botBody({ bot_id: 1 }));
    await expect(removeAccount(t.context, 1)).rejects.toMatchObject({ code: 'params_invalid' });
    expect(hub.puts).toEqual([]);
  });
});

describe('disconnecting', () => {
  it('is deleteCredential of the kind: a missing record counts as done, any other failure is reported', async () => {
    const { t, hub } = await telegramWorld();
    await hub.seed(botBody());
    await deleteCredential(t.context, KIND);
    expect(hub.stored).toBeNull();
    await deleteCredential(t.context, KIND);
    expect(hub.deleted).toBe(1);
    hub.failDelete = new HubError('forbidden', 403);
    await expect(deleteCredential(t.context, KIND)).rejects.toMatchObject({ code: 'forbidden' });
  });
});

describe('loadTelegramStatus', () => {
  it('shows the state the hub keeps as it is', async () => {
    const { t, hub } = await telegramWorld();
    expect(await loadTelegramStatus(t.context)).toBeNull();
    const state = { bot_id: BOT_ID, state: 'ok', state_at: T0, refused: 3, blocked: 1 };
    hub.status = { telegram: state };
    expect(await loadTelegramStatus(t.context)).toEqual({
      botId: BOT_ID,
      state: 'ok',
      stateAt: Date.parse(T0),
      refused: 3,
      blocked: 1,
    });
    for (const value of ['unchecked', 'token_revoked', 'conflict', 'unreachable', 'mismatch']) {
      hub.status = { telegram: { ...state, state: value, state_at: null } };
      expect(await loadTelegramStatus(t.context)).toMatchObject({ state: value, stateAt: null });
    }
  });

  it('refuses a malformed answer as unavailable', async () => {
    const { t, hub } = await telegramWorld();
    const state = { bot_id: BOT_ID, state: 'ok', state_at: T0, refused: 0, blocked: 0 };
    for (const answer of [
      'odd',
      {},
      { telegram: 'odd' },
      { telegram: { ...state, bot_id: '1' } },
      { telegram: { ...state, bot_id: 0 } },
      { telegram: { ...state, state: 'fine' } },
      { telegram: { ...state, refused: -1 } },
      // above the bound of `$defs/telegram_counter`
      { telegram: { ...state, refused: COUNTER_MAX + 1 } },
      { telegram: { ...state, blocked: COUNTER_MAX + 1 } },
      { telegram: { ...state, blocked: 'x' } },
      { telegram: { ...state, state_at: 'now' } },
    ]) {
      hub.status = answer;
      await expect(loadTelegramStatus(t.context), JSON.stringify(answer)).rejects.toMatchObject({
        code: 'unavailable',
      });
    }
  });
});

describe('the link of a Telegram account', () => {
  it('registers the checks of telegram.link: the hash of the code only, answered done', () => {
    // loaded with this module (`registerKind`), not with the first load: requests/bodies.ts refuses the kind before
    const HASH = 'q'.repeat(42) + 'A';
    expect(validRequestBody('telegram.link', { code_hash: HASH }, false)).toBe(true);
    expect(validRequestBody('telegram.link', { code_hash: HASH }, true)).toBe(false);
    expect(validRequestBody('telegram.link', { code_hash: 'q'.repeat(42) + 'B' }, false)).toBe(false);
    expect(validRequestBody('telegram.link', { code_hash: 'ABCD2345' }, false)).toBe(false);
    expect(validRequestBody('telegram.link', { code_hash: HASH, code: 'ABCD2345' }, false)).toBe(false);
    expect(validRequestBody('telegram.link', {}, false)).toBe(false);
    // the follow-up `{cancel: true}` (`cancelLink`), valid only as a follow-up
    expect(validRequestBody('telegram.link', { cancel: true }, true)).toBe(true);
    expect(validRequestBody('telegram.link', { cancel: true }, false)).toBe(false);
    for (const other of [{ cancel: false }, { cancel: 'true' }, { cancel: 1 }, {}, { cancel: true, code_hash: HASH }])
      expect(validRequestBody('telegram.link', other, true), JSON.stringify(other)).toBe(false);
    expect(checkResponseBody('telegram.link', { step: 'done' })).toEqual({ step: 'done' });
    expect(checkResponseBody('telegram.link', { step: 'done', valid: true })).toBeNull();
    expect(checkResponseBody('telegram.link', { step: 'progress', stage: 'verified' })).toBeNull();
    expect(checkResponseBody('telegram.link', { step: 'failed', code: 'credential_missing' })).toEqual({
      step: 'failed',
      code: 'credential_missing',
    });
  });

  it('draws an 8-character Crockford-32 code and hashes it with its label', async () => {
    const code = newLinkCode();
    expect(code).toHaveLength(LINK_CODE_LENGTH);
    expect([...code].every((char) => CROCKFORD32.includes(char))).toBe(true);
    expect(new Set(Array.from({ length: 20 }, newLinkCode)).size).toBeGreaterThan(1);
    const expected = createHash('sha256')
      .update(Buffer.concat([Buffer.from('telegram-link\u0000', 'utf8'), Buffer.from('ABCD2345', 'utf8')]))
      .digest('base64url');
    expect(await codeHash('ABCD2345')).toBe(expected);
    expect(validRequestBody('telegram.link', { code_hash: expected }, false)).toBe(true);
    expect(deepLink('fake_test_bot', 'ABCD2345')).toBe('https://t.me/fake_test_bot?start=ABCD2345');
  });

  it('names the device of the hosted orchestrator only while it is running, connecting or paused', async () => {
    const { t, hub } = await telegramWorld();
    expect(await linkDevice(t.context)).toEqual({ missing: 'no_orchestrator' }); // none
    for (const phase of ['running', 'connecting', 'paused']) {
      hub.hosted = orchestrator(t, phase, t.device.id);
      expect(await linkDevice(t.context)).toEqual({ device: t.device.id });
    }
    for (const phase of ['ended', 'starting', 'stopping', 'waiting']) {
      hub.hosted = orchestrator(t, phase, t.device.id);
      expect(await linkDevice(t.context), phase).toEqual({ missing: 'no_orchestrator' });
    }
    hub.hosted = orchestrator(t, 'closed', t.device.id, true, 'closed'); // named also when its task is closed
    expect(await linkDevice(t.context)).toEqual({ missing: 'no_orchestrator' });
    hub.hosted = orchestrator(t, 'running', null); // no device
    expect(await linkDevice(t.context)).toEqual({ missing: 'no_orchestrator' });
    hub.hosted = orchestrator(t, 'running', t.device.id, false); // no session
    expect(await linkDevice(t.context)).toEqual({ missing: 'no_orchestrator' });
    hub.hosted = { orchestrators: [] }; // no `orchestrator`
    await expect(linkDevice(t.context)).rejects.toMatchObject({ code: 'header_invalid' });
    hub.hosted = new HubError('unavailable', 503);
    await expect(linkDevice(t.context)).rejects.toMatchObject({ code: 'unavailable' });
  });

  it('seals the hash of the code to the device; the code itself is never sent', async () => {
    const { t } = await telegramWorld();
    t.client.on('POST /v1/device-requests', (sent) => ({
      request_id: (sent as { envelope: { header: { id: string } } }).envelope.header.id,
      state: 'pending',
    }));
    const prepared = await startLink(t.context, t.device.id, 'ABCD2345');
    expect(prepared.kind).toBe('telegram.link');
    const envelope = (t.client.of('POST /v1/device-requests')[0]!.body as { envelope: never }).envelope;
    const plain = await openRequest(t.device.identity.kem, envelope, b64uDecode(t.me.identity.public().sig));
    expect(JSON.parse(fromUtf8(plain))).toEqual({ code_hash: await codeHash('ABCD2345') });
    expect(JSON.stringify(t.client.calls)).not.toContain('ABCD2345');
    const stranger = await actor('telegram-stranger');
    await expect(startLink(t.context, stranger.id, 'ABCD2345')).rejects.toMatchObject({
      code: 'device_not_assigned',
    });
  });

  it('cancels an open link with the follow-up {cancel: true} to the same device', async () => {
    const { t } = await telegramWorld();
    t.client.on('POST /v1/device-requests', (sent) => ({
      request_id: (sent as { envelope: { header: { id: string } } }).envelope.header.id,
      state: 'pending',
    }));
    const prepared = await startLink(t.context, t.device.id, 'ABCD2345');
    await cancelLink(t.context, prepared);
    const posted = t.client.of('POST /v1/device-requests');
    expect(posted).toHaveLength(2);
    const envelope = (posted[1]!.body as { envelope: { header: Record<string, unknown> } }).envelope;
    expect(envelope.header).toMatchObject({ kind: 'telegram.link', device: t.device.id, follows: prepared.id });
    const plain = await openRequest(t.device.identity.kem, envelope as never, b64uDecode(t.me.identity.public().sig));
    expect(JSON.parse(fromUtf8(plain))).toEqual({ cancel: true });
  });
});

describe('the state list', () => {
  it('equals the states of the contract of GET /v1/me/telegram', () => {
    const schema = JSON.parse(
      readFileSync(new URL('../../../../contracts/api/me-telegram-get.response.json', import.meta.url), 'utf8'),
    ) as { $defs: { telegram: { properties: { state: { enum: string[] } } } } };
    expect([...STATES]).toEqual(schema.$defs.telegram.properties.state.enum);
  });
});
