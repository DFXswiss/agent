// The settings section "Telegram" in jsdom: the notice on end-to-end encryption confirmed before the token form, an
// invalid token and username refused, connecting (the token never in the DOM afterwards), another account's bot
// (`bot_in_use`), the link of a Telegram account (done, expired, other failures with their reason, no hosted
// orchestrator, no username, a refused start; the deep link only while the state is `ok`; "Close" of an open request
// sends its cancel), the state read again while it is `unchecked`, removing a linked account (one write for a double
// click, busy while it
// runs), disconnecting, every state of the bot the hub
// reports (the token form again while it is `token_revoked` or `mismatch`, keeping the linked accounts of the same
// bot), a record that does not open, and a failed load in German. The token canary: the fake token never appears
// in the DOM, the console, an error text, the store, the web storage or a request body after it was typed.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { b64uDecode } from '../../src/core/encoding/b64u';
import { fromUtf8 } from '../../src/core/encoding/bytes';
import { bodyJson } from '../../src/core/encoding/json';
import { openRequest, sealResponse } from '../../src/core/crypto/request';
import { HubError } from '../../src/core/net/signedFetch';
import { noteResponse } from '../../src/core/store/slices/requests';
import { section } from '../../src/ui/settings/sections/telegram';
import { TelegramView } from '../../src/ui/settings/sections/telegram/TelegramView';
import type { CredWorld } from '../core/credentials/world';
import {
  account,
  BOT_ID,
  botBody,
  orchestrator,
  T0,
  type TelegramHub,
  telegramWorld,
  TOKEN,
} from '../core/credentials/telegram-hub';
import { actor } from '../core/log/world';
import { mount } from './chat-world';

const SECRET = TOKEN.split(':')[1]!;
/** The hub's expiry of a link request (10 minutes from now, the window `TTL_BY_KIND` of the hub and `EXPIRY_BY_KIND` of
 *  the runner give `telegram.link`): the flow counts down to it, never to a window of its own. */
const EXPIRES = new Date(Date.now() + 600_000).toISOString();

interface Sent {
  id: string;
  posted: unknown;
  bodies: { body: unknown; final: boolean }[];
  tick: number;
  state: string;
}

/** The device side of device requests: answers are sealed by `t.device` and read by the browser on a frame. */
function device(t: CredWorld) {
  const sent: Sent[] = [];
  const state = { refuse: null as HubError | null, failRead: null as HubError | null, expires: EXPIRES };
  t.client.on('POST /v1/device-requests', (posted) => {
    if (state.refuse !== null) throw state.refuse;
    const header = (posted as { envelope: { header: { id: string; kind: string } } }).envelope.header;
    const request: Sent = { id: header.id, posted, bodies: [], tick: 0, state: 'delivered' };
    sent.push(request);
    t.client.on(`GET /v1/device-requests/${header.id}`, async () => {
      if (state.failRead !== null) throw state.failRead;
      const responses = [];
      for (const [index, item] of request.bodies.entries()) {
        const response = {
          v: 1,
          id: `0190f000-0000-7000-8000-0000000${String(sent.indexOf(request)).padStart(2, '0')}${index}f0`,
          user: t.me.id,
          device: t.device.id,
          kind: header.kind,
          in_reply_to: request.id,
          seq: index + 1,
          final: item.final,
          ts: '2026-11-21T12:00:01.000Z',
          enc_alg: 'HPKE-X25519-A256GCM',
        };
        const envelope = await sealResponse(
          response,
          t.me.identity.kemPublic(),
          bodyJson(item.body),
          t.device.identity.sig.privateKey,
        );
        responses.push({ seq: index + 1, envelope, created_at: response.ts });
      }
      return {
        request_id: request.id,
        kind: header.kind,
        device_id: t.device.id,
        state: request.state,
        created_at: '2026-11-21T12:00:00.000Z',
        expires_at: state.expires,
        responses,
      };
    });
    return { request_id: header.id, state: 'pending' };
  });
  const tick = async (index: number) => {
    const request = sent[index]!;
    request.tick += 1;
    await act(async () => noteResponse(t.store, request.id, request.tick));
  };
  const respond = async (index: number, answer: unknown) => {
    sent[index]!.bodies.push({ body: answer, final: true });
    await tick(index);
  };
  const expire = async (index: number) => {
    sent[index]!.state = 'expired';
    await tick(index);
  };
  return { sent, tick, respond, expire, state };
}

async function page(
  options: { seed?: (hub: TelegramHub, t: CredWorld) => Promise<unknown> | void; locale?: 'en' | 'de' } = {},
) {
  const { t, hub } = await telegramWorld();
  await options.seed?.(hub, t);
  const d = device(t);
  mount(t, [{ path: '/s', element: <TelegramView /> }], '/s', options.locale);
  return { t, hub, d };
}

const noToken = () => expect(document.body.innerHTML).not.toContain(SECRET);

async function confirmNotice() {
  const notice = await screen.findByTestId('telegram.notice');
  expect(screen.queryByTestId('telegram.token')).toBeNull();
  const go = within(notice).getByTestId('telegram.notice.continue');
  expect(go).toBeDisabled();
  fireEvent.click(within(notice).getByTestId('telegram.notice.confirm'));
  expect(go).toBeEnabled();
  fireEvent.click(go);
}

/** The notice and its confirmation in English and German, whatever the language of the interface (ADR-706 §5). */
function bilingualNotice() {
  const en = screen.getByTestId('telegram.notice.en');
  expect(en).toHaveAttribute('lang', 'en');
  expect(en).toHaveTextContent('Before you connect a bot');
  expect(en).toHaveTextContent('Telegram bot chats are not end-to-end encrypted.');
  expect(en).toHaveTextContent('The end-to-end protection of this platform ends at Telegram.');
  const de = screen.getByTestId('telegram.notice.de');
  expect(de).toHaveAttribute('lang', 'de');
  expect(de).toHaveTextContent('Bevor du einen Bot verbindest');
  expect(de).toHaveTextContent('Chats mit Telegram-Bots sind nicht Ende-zu-Ende-verschlüsselt.');
  expect(de).toHaveTextContent('Der Ende-zu-Ende-Schutz dieser Plattform endet bei Telegram.');
  expect(screen.getByTestId('telegram.notice.confirm.en')).toHaveTextContent(
    'I understand that my chat with the bot is not end-to-end encrypted.',
  );
  expect(screen.getByTestId('telegram.notice.confirm.de')).toHaveTextContent(
    'Ich habe verstanden, dass mein Chat mit dem Bot nicht Ende-zu-Ende-verschlüsselt ist.',
  );
  // the button that confirms the notice speaks both languages like the notice
  expect(screen.getByTestId('telegram.notice.continue')).toHaveTextContent('Continue / Weiter');
}

const linked = (hub: TelegramHub, t: CredWorld) => hub.seed(botBody(), { author: t.device });

/** The hub's state of a bot whose token the device accepted (`getMe`): only then the deep link is offered. */
const OK = { telegram: { bot_id: BOT_ID, state: 'ok', state_at: '2026-11-21T11:00:00.000Z', refused: 0, blocked: 0 } };

/** The plaintext body of the `index`th device request the browser posted (opened as the device would). */
async function postedBody(t: CredWorld, d: ReturnType<typeof device>, index: number): Promise<unknown> {
  const envelope = (d.sent[index]!.posted as { envelope: never }).envelope;
  return JSON.parse(
    fromUtf8(await openRequest(t.device.identity.kem, envelope, b64uDecode(t.me.identity.public().sig))),
  );
}

describe('TelegramView', () => {
  it('is the settings section "Telegram" on the page "Connections"', () => {
    expect(section).toMatchObject({
      id: 'telegram',
      page: 'connections',
      order: 64,
      titleKey: 'settings.telegram.title',
    });
  });

  it('loads its view lazily from the entry of the settings registry', async () => {
    const { t } = await telegramWorld();
    const Section = section.Component;
    mount(t, [{ path: '/s', element: <Section /> }], '/s');
    expect(await screen.findByTestId('telegram.section')).toBeVisible();
    expect(await screen.findByTestId('telegram.notice')).toBeVisible();
    expect(screen.queryByTestId('telegram.unavailable')).toBeNull();
  });

  it('asks for the confirmation of the notice before the token and connects the bot', async () => {
    const { t, hub } = await page();
    expect(screen.getByTestId('telegram.reading')).toBeVisible();
    await screen.findByTestId('telegram.notice');
    bilingualNotice();
    await confirmNotice();
    const token = screen.getByTestId('telegram.token');
    expect(token).toHaveAttribute('type', 'password');
    expect(screen.getByTestId('telegram.connect')).toBeDisabled();
    fireEvent.change(token, { target: { value: TOKEN } });
    fireEvent.change(screen.getByTestId('telegram.username'), { target: { value: '@fake_test_bot' } });
    expect(screen.getByTestId('telegram.connect')).toBeEnabled();
    fireEvent.click(screen.getByTestId('telegram.connect'));
    const bot = await screen.findByTestId('telegram.bot');
    expect(bot).toHaveAttribute('data-bot', String(BOT_ID));
    expect(within(bot).getByTestId('telegram.bot.username')).toHaveTextContent('@fake_test_bot');
    expect(within(bot).getByTestId('telegram.bot.notice')).toHaveTextContent(
      'Notice on end-to-end encryption confirmed',
    );
    expect(hub.puts[0]).toMatchObject({ expected_version: 0, bot_id: BOT_ID });
    expect(await hub.opened()).toMatchObject({
      token: TOKEN,
      bot_username: 'fake_test_bot',
      accounts: [],
      notice_confirmed_at: new Date(t.context.now()).toISOString(),
    });
    // the hub's first write inserts the bot's row `unchecked` without a time (`telegram.store.mirror`)
    expect(hub.status).toEqual({
      telegram: { bot_id: BOT_ID, state: 'unchecked', state_at: null, refused: 0, blocked: 0 },
    });
    const status = screen.getByTestId('telegram.status');
    expect(status).toHaveAttribute('data-state', 'unchecked');
    expect(within(status).getByTestId('telegram.status.state')).toHaveTextContent('Waiting for the check');
    expect(screen.queryByTestId('telegram.status.since')).toBeNull();
    // a bot waiting for its check asks for no new token
    expect(screen.queryByTestId('telegram.notice')).toBeNull();
    expect(screen.getByTestId('telegram.accounts.empty')).toHaveTextContent(/^No Telegram account is linked yet\.$/);
    fireEvent.click(screen.getByTestId('telegram.accounts.info'));
    expect(screen.getByTestId('telegram.accounts.info.text')).toHaveTextContent('Only linked accounts reach');
    fireEvent.click(screen.getByTestId('telegram.accounts.info.close'));
    noToken();
  });

  it('says that it connects while the write runs, with the button disabled', async () => {
    const { t, hub } = await page();
    await confirmNotice();
    let write = () => {};
    const writing = new Promise<void>((resolve) => {
      write = resolve;
    });
    t.client.on('PUT /v1/me/credentials/telegram_bot', async (body) => {
      await writing;
      return hub.put(body as Record<string, unknown>);
    });
    fireEvent.change(screen.getByTestId('telegram.token'), { target: { value: TOKEN } });
    expect(screen.queryByTestId('telegram.connecting')).toBeNull();
    fireEvent.click(screen.getByTestId('telegram.connect'));
    expect(await screen.findByTestId('telegram.connecting')).toHaveTextContent('Connecting');
    expect(screen.getByTestId('telegram.connect')).toBeDisabled();
    await act(async () => write());
    expect(await screen.findByTestId('telegram.bot')).toBeVisible();
    expect(screen.queryByTestId('telegram.connecting')).toBeNull();
  });

  it('refuses an invalid token and username, names the bot of another account and clears the token', async () => {
    const { hub } = await page();
    await confirmNotice();
    const token = screen.getByTestId('telegram.token');
    fireEvent.change(token, { target: { value: '12345:short' } });
    expect(screen.getByTestId('telegram.token.invalid')).toBeVisible();
    expect(screen.getByTestId('telegram.connect')).toBeDisabled();
    fireEvent.change(token, { target: { value: TOKEN } });
    expect(screen.queryByTestId('telegram.token.invalid')).toBeNull();
    for (const name of ['a b', 'abcd', '1fake_bot', 'fake-test-bot']) {
      fireEvent.change(screen.getByTestId('telegram.username'), { target: { value: name } });
      expect(screen.getByTestId('telegram.username.invalid')).toBeVisible();
      expect(screen.getByTestId('telegram.connect')).toBeDisabled();
    }
    fireEvent.change(screen.getByTestId('telegram.username'), { target: { value: '' } });
    hub.taken.add(BOT_ID);
    fireEvent.click(screen.getByTestId('telegram.connect'));
    const failed = await screen.findByTestId('telegram.connect.failed');
    expect(failed).toHaveAttribute('data-code', 'bot_in_use');
    expect(failed).toHaveTextContent('This bot is already connected to another account.');
    expect(screen.getByTestId('telegram.token')).toHaveValue('');
    noToken();
    hub.taken.clear();
    hub.failPut = [new HubError('forbidden', 403)];
    fireEvent.change(screen.getByTestId('telegram.token'), { target: { value: TOKEN } });
    fireEvent.submit(screen.getByTestId('telegram.form'));
    await waitFor(() =>
      expect(screen.getByTestId('telegram.connect.failed')).toHaveAttribute('data-code', 'forbidden'),
    );
    // the credential views' own text of a failed write (`credentials.save-failed`)
    expect(screen.getByTestId('telegram.connect.failed')).toHaveTextContent(/^Saving failed: /);
    expect(hub.stored).toBeNull();
  });

  it('links a Telegram account through the device of the orchestrator and shows it from the record', async () => {
    const { t, hub, d } = await page({
      seed: async (h, w) => {
        await linked(h, w);
        h.status = OK;
        h.hosted = orchestrator(w, 'running', w.device.id);
      },
    });
    // nothing is asked of the device before the click: the click sends the request
    const start = await screen.findByTestId('telegram.link');
    expect(screen.queryByTestId('tglink')).toBeNull();
    expect(d.sent).toEqual([]);
    fireEvent.click(start);
    // while the start runs there is no "Close", so no earlier start answers into a later one
    expect(screen.getByTestId('tglink.checking')).toBeVisible();
    expect(screen.queryByTestId('tglink.close')).toBeNull();
    expect(screen.queryByTestId('telegram.link')).toBeNull();
    const flow = await screen.findByTestId('tglink');
    const code = (await within(flow).findByTestId('tglink.code')).textContent!.split('/start ')[1]!;
    expect(code).toMatch(/^[0-9A-HJKMNP-TV-Z]{8}$/);
    expect(within(flow).getByTestId('tglink.deep')).toHaveAttribute('href', `https://t.me/fake_test_bot?start=${code}`);
    expect(await within(flow).findByTestId('tglink.waiting')).toHaveTextContent('Waiting for the bot');
    // the expiry is the hub's `expires_at` of the request, shown once its view was read, with the countdown of
    // GitHub's device code
    const expires = await within(flow).findByTestId('tglink.expires');
    expect(expires).toHaveTextContent(/^The code expires in (?:9|10):\d\d\.$/);
    expect(expires).toHaveAttribute('data-expired', 'false');
    expect(within(flow).getByTestId('tglink.announce')).toHaveTextContent('The code expires in less than 10 min.');
    expect(d.sent[0]!.posted).toMatchObject({ envelope: { header: { kind: 'telegram.link', device: t.device.id } } });
    expect(JSON.stringify(d.sent[0]!.posted)).not.toContain(code);
    // a failed read of the request is said and read again on the next hint
    d.state.failRead = new HubError('unavailable', 503);
    await d.tick(0);
    await waitFor(() =>
      expect(within(flow).getByTestId('tglink.waiting')).toHaveAttribute('data-read-error', 'unavailable'),
    );
    // the credential views' own text for an unread request (`credentials.read-failed`)
    expect(within(flow).getByTestId('tglink.waiting')).toHaveTextContent('The answer could not be read yet: ');
    d.state.failRead = null;
    // the runner writes the record's next version with the account and answers the request
    await hub.seed(botBody({ accounts: [account(42)] }), { author: t.device, version: 2 });
    await d.respond(0, { step: 'done' });
    expect(await within(flow).findByTestId('tglink.done')).toHaveTextContent('The Telegram account is linked.');
    // the countdown belongs to the open request only
    expect(within(flow).queryByTestId('tglink.expires')).toBeNull();
    expect(within(flow).queryByTestId('tglink.announce')).toBeNull();
    expect(await screen.findByTestId('telegram.account.42')).toHaveTextContent('Telegram user 42');
    fireEvent.click(within(screen.getByTestId('tglink')).getByTestId('tglink.close'));
    expect(screen.queryByTestId('tglink')).toBeNull();
    expect(screen.getByTestId('telegram.link')).toBeVisible();
    expect(d.sent).toHaveLength(1);
  });

  it('keeps the section and the outcome of the flow through a second reload while the first one reads', async () => {
    const { t, hub, d } = await page({
      seed: async (h, w) => {
        await h.seed(botBody({ accounts: [account(7)] }), { author: w.device });
        h.status = OK; // no refresh of an `unchecked` state among the counted reads
        h.hosted = orchestrator(w, 'running', w.device.id);
      },
    });
    fireEvent.click(await screen.findByTestId('telegram.link'));
    await screen.findByTestId('tglink.waiting');
    // from now on the hub's state of the bot answers only when the test lets it go: a reload stays in its read
    let release = () => {};
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    let asked = 0;
    t.client.on('GET /v1/me/telegram', async () => {
      asked += 1;
      await held;
      return hub.status;
    });
    // a Remove starts before the load; its write waits until the test lets it go
    let write = () => {};
    const writing = new Promise<void>((resolve) => {
      write = resolve;
    });
    t.client.on('PUT /v1/me/credentials/telegram_bot', async (body) => {
      await writing;
      return hub.put(body as Record<string, unknown>);
    });
    fireEvent.click(screen.getByTestId('telegram.account.7.remove'));
    // the link is done: the first reload starts and waits for the bot's state
    await hub.seed(botBody({ accounts: [account(7), account(42)] }), { author: t.device, version: 2 });
    await d.respond(0, { step: 'done' });
    expect(await screen.findByTestId('tglink.done')).toBeVisible();
    await waitFor(() => expect(asked).toBe(1));
    // while the section reads, no Remove and no Disconnect starts a write on what it shows
    expect(screen.getByTestId('telegram.account.7.remove')).toBeDisabled();
    expect(screen.getByTestId('telegram.disconnect')).toBeDisabled();
    // the Remove finishes before that read ends (built once more on version 2) and reloads a second time
    await act(async () => write());
    await waitFor(() => expect(asked).toBe(2));
    expect(hub.stored!.version).toBe(3);
    // the section keeps what it showed: no "loading" in its place, the flow and its outcome stay
    expect(screen.queryByTestId('telegram.reading')).toBeNull();
    expect(screen.getByTestId('telegram.bot')).toBeVisible();
    expect(screen.getByTestId('tglink.done')).toHaveTextContent('The Telegram account is linked.');
    release();
    await waitFor(() => expect(screen.queryByTestId('telegram.account.7')).toBeNull());
    expect(screen.getByTestId('telegram.account.42')).toHaveTextContent('Telegram user 42');
    expect(screen.getByTestId('tglink.done')).toBeVisible();
    expect(screen.getByTestId('telegram.account.42.remove')).toBeEnabled();
    expect(screen.getByTestId('telegram.disconnect')).toBeEnabled();
  });

  it('keeps the flow of the tenth account open until it is closed, then offers no further link', async () => {
    const nine = Array.from({ length: 9 }, (_, i) => account(i + 1));
    const { t, hub, d } = await page({
      seed: async (h, w) => {
        await h.seed(botBody({ accounts: nine }), { author: w.device });
        h.hosted = orchestrator(w, 'running', w.device.id);
      },
    });
    fireEvent.click(await screen.findByTestId('telegram.link'));
    await screen.findByTestId('tglink.waiting');
    await hub.seed(botBody({ accounts: [...nine, account(10)] }), { author: t.device, version: 2 });
    await d.respond(0, { step: 'done' });
    expect(await screen.findByTestId('telegram.account.10')).toBeVisible();
    expect(screen.getByTestId('tglink.done')).toBeVisible();
    expect(screen.queryByTestId('telegram.accounts.full')).toBeNull();
    fireEvent.click(screen.getByTestId('tglink.close'));
    expect(screen.getByTestId('telegram.accounts.full')).toHaveTextContent('At most 10 accounts');
    expect(screen.queryByTestId('telegram.link')).toBeNull();
  });

  it('says when the code expired and any other failure with its reason', async () => {
    const { hub, d } = await page({
      seed: async (h, w) => {
        await linked(h, w);
        h.hosted = orchestrator(w, 'paused', w.device.id);
      },
    });
    const expired: number[] = [];
    const run = async (index: number, end: () => Promise<void>) => {
      fireEvent.click(await screen.findByTestId('telegram.link'));
      await screen.findByTestId('tglink.waiting');
      await end();
      const failed = await screen.findByTestId('tglink.failed');
      const shown = [failed.getAttribute('data-code'), failed.textContent];
      // the ended request shows its step only, no countdown beside it
      expect(screen.queryByTestId('tglink.expires')).toBeNull();
      expect(screen.queryByTestId('tglink.announce')).toBeNull();
      expired.push((screen.getByTestId('tglink').textContent!.match(/expired/g) ?? []).length);
      fireEvent.click(screen.getByTestId('tglink.close'));
      expect(d.sent).toHaveLength(index + 1);
      return shown;
    };
    // the hub's expiry has passed: the countdown is shown while the request is open, until the request's own end
    // arrives; then the failed step alone says that the code expired
    d.state.expires = new Date(Date.now() - 1_000).toISOString();
    const expireLate = async () => {
      const expires = await screen.findByTestId('tglink.expires');
      expect(screen.getByTestId('tglink.waiting')).toBeVisible();
      expect(expires).toHaveAttribute('data-expired', 'true');
      await d.expire(0);
    };
    // the countdown's own text at its end (`countdown.code.expired`), no text of its own
    expect(await run(0, expireLate)).toEqual(['timeout', 'The code has expired.']);
    // one "expired" only: the failed step's
    expect(expired).toEqual([1]);
    // wrong codes never end the request (the device counts them per sender); a failure the device answers is the
    // generic line with its reason
    const [code, text] = await run(1, () => d.respond(1, { step: 'failed', code: 'busy' }));
    expect(code).toBe('busy');
    expect(text).toContain('The account could not be linked:');
    expect(expired).toEqual([1, 0]);
    expect(hub.puts).toEqual([]);
  });

  it('points to the page "Orchestrator" without a hosted orchestrator and reports a refused start', async () => {
    const { hub, d } = await page({ seed: (h, w) => linked(h, w) });
    fireEvent.click(await screen.findByTestId('telegram.link'));
    expect(await screen.findByTestId('tglink.missing')).toHaveTextContent('Linking needs your hosted orchestrator');
    expect(screen.getByTestId('tglink.orchestrator')).toHaveAttribute('href', '/orchestrator');
    expect(d.sent).toEqual([]);
    fireEvent.click(screen.getByTestId('tglink.close'));
    hub.hosted = new HubError('unavailable', 503);
    fireEvent.click(screen.getByTestId('telegram.link'));
    expect(await screen.findByTestId('tglink.failed')).toHaveAttribute('data-code', 'unavailable');
    fireEvent.click(screen.getByTestId('tglink.close'));
    hub.hosted = orchestrator(hub.t, 'running', hub.t.device.id);
    d.state.refuse = new HubError('rate_limited', 429);
    fireEvent.click(screen.getByTestId('telegram.link'));
    expect(await screen.findByTestId('tglink.failed')).toHaveAttribute('data-code', 'rate_limited');
    expect(screen.queryByTestId('tglink.code')).toBeNull();
  });

  it('asks to send the code by hand when the bot has no username', async () => {
    await page({
      seed: async (h, w) => {
        await h.seed(botBody({ bot_username: null }));
        h.hosted = orchestrator(w, 'connecting', w.device.id);
      },
    });
    expect(screen.queryByTestId('telegram.bot.username')).toBeNull();
    fireEvent.click(await screen.findByTestId('telegram.link'));
    expect(await screen.findByTestId('tglink.no-username')).toBeVisible();
    expect(screen.queryByTestId('tglink.deep')).toBeNull();
  });

  it.each(['unchecked', 'unreachable', 'conflict', 'error', 'none'])(
    'offers no deep link to the username the user typed while the state is %s',
    async (state) => {
      // the record's `bot_username` is what the user entered, never checked by `getMe`: only `ok` vouches for the bot
      await page({
        seed: async (h, w) => {
          await linked(h, w);
          h.status =
            state === 'error'
              ? new HubError('unavailable', 503)
              : state === 'none'
                ? { telegram: null }
                : { telegram: { bot_id: BOT_ID, state, state_at: null, refused: 0, blocked: 0 } };
          h.hosted = orchestrator(w, 'running', w.device.id);
        },
      });
      // the username is still shown as the record names it
      expect(await screen.findByTestId('telegram.bot.username')).toHaveTextContent('@fake_test_bot');
      fireEvent.click(await screen.findByTestId('telegram.link'));
      expect(await screen.findByTestId('tglink.no-username')).toHaveTextContent('send the line above');
      expect(screen.getByTestId('tglink.code')).toHaveTextContent('/start ');
      expect(screen.queryByTestId('tglink.deep')).toBeNull();
    },
  );

  it('reads the state again while it is unchecked, and the deep link appears once it is ok', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    try {
      const { t, hub } = await page({
        seed: async (h, w) => {
          await linked(h, w); // the hub's first row of the bot: `unchecked`
          h.hosted = orchestrator(w, 'running', w.device.id);
        },
      });
      expect(await screen.findByTestId('telegram.status')).toHaveAttribute('data-state', 'unchecked');
      fireEvent.click(await screen.findByTestId('telegram.link'));
      expect(await screen.findByTestId('tglink.no-username')).toBeVisible();
      const reads = () => t.client.of('GET /v1/me/telegram').length;
      const records = () => t.client.of('GET /v1/me/credentials/telegram_bot').length;
      const [before, recordReads] = [reads(), records()];
      const tick = () => act(async () => void vi.advanceTimersByTime(5_000));
      await tick();
      await waitFor(() => expect(reads()).toBe(before + 1));
      // a failed read keeps the shown state, and the next tick asks again
      hub.status = new HubError('unavailable', 503);
      await tick();
      await waitFor(() => expect(reads()).toBe(before + 2));
      expect(screen.getByTestId('telegram.status')).toHaveAttribute('data-state', 'unchecked');
      expect(screen.queryByTestId('telegram.status.failed')).toBeNull();
      // the device accepted the token: the state is `ok`, and the open flow offers the deep link
      hub.status = OK;
      await tick();
      await waitFor(() => expect(screen.getByTestId('telegram.status')).toHaveAttribute('data-state', 'ok'));
      const code = screen.getByTestId('tglink.code').textContent!.split('/start ')[1]!;
      expect(screen.getByTestId('tglink.deep')).toHaveAttribute('href', `https://t.me/fake_test_bot?start=${code}`);
      expect(screen.queryByTestId('tglink.no-username')).toBeNull();
      // only the state was read, never the record; at `ok` the reads stop
      expect(records()).toBe(recordReads);
      const settled = reads();
      await tick();
      await tick();
      expect(reads()).toBe(settled);
    } finally {
      vi.useRealTimers();
    }
  });

  it('stops reading the state when the section goes', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    try {
      const { t } = await page({ seed: (h, w) => linked(h, w) });
      expect(await screen.findByTestId('telegram.status')).toHaveAttribute('data-state', 'unchecked');
      const reads = () => t.client.of('GET /v1/me/telegram').length;
      cleanup();
      const before = reads();
      await act(async () => void vi.advanceTimersByTime(20_000));
      expect(reads()).toBe(before);
    } finally {
      vi.useRealTimers();
    }
  });

  it('reads the state once at a time and drops an answer that comes after the section went', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    try {
      const { t } = await page({ seed: (h, w) => linked(h, w) });
      expect(await screen.findByTestId('telegram.status')).toHaveAttribute('data-state', 'unchecked');
      let release = () => {};
      const held = new Promise<void>((resolve) => {
        release = resolve;
      });
      let asked = 0;
      t.client.on('GET /v1/me/telegram', async () => {
        asked += 1;
        await held;
        return OK;
      });
      await act(async () => void vi.advanceTimersByTime(5_000));
      await act(async () => void vi.advanceTimersByTime(5_000));
      expect(asked).toBe(1);
      cleanup();
      await act(async () => release());
      expect(asked).toBe(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it('drops a read of the state that answers while a reload of the section reads', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    try {
      const { t, hub } = await page({
        seed: async (h) => {
          await h.seed(botBody({ accounts: [account(42), account(43)] }));
          h.status = { telegram: { ...OK.telegram, state: 'unchecked', state_at: null } };
        },
      });
      expect(await screen.findByTestId('telegram.status')).toHaveAttribute('data-state', 'unchecked');
      // the first read (the 5 s tick) and the second (the reload after a removal) each wait for their gate
      const gates: (() => void)[] = [];
      const answers = [{ telegram: { ...OK.telegram, state: 'unreachable' } }, OK];
      t.client.on('GET /v1/me/telegram', async () => {
        const answer = answers.shift();
        await new Promise<void>((resolve) => gates.push(resolve));
        return answer;
      });
      await act(async () => void vi.advanceTimersByTime(5_000));
      // `vi.waitFor` polls on the real timers (the fake `setInterval` would stop `waitFor` while no DOM changes)
      await vi.waitFor(() => expect(gates).toHaveLength(1));
      fireEvent.click(screen.getByTestId('telegram.account.42.remove'));
      await vi.waitFor(() => expect(gates).toHaveLength(2));
      // the tick's answer comes while the reload reads: dropped, the reload's own answer is shown
      await act(async () => gates[0]!());
      expect(screen.getByTestId('telegram.status')).toHaveAttribute('data-state', 'unchecked');
      await act(async () => gates[1]!());
      await waitFor(() => expect(screen.getByTestId('telegram.status')).toHaveAttribute('data-state', 'ok'));
      expect(screen.queryByTestId('telegram.account.42')).toBeNull();
      expect((await hub.opened()).accounts).toEqual([account(43)]);
    } finally {
      vi.useRealTimers();
    }
  });

  it('ends the open request with its follow-up {cancel: true} when the flow is closed', async () => {
    const { t, d } = await page({
      seed: async (h, w) => {
        await linked(h, w);
        h.status = OK;
        h.hosted = orchestrator(w, 'running', w.device.id);
      },
    });
    // closed at once, while the request is open: it is cancelled
    fireEvent.click(await screen.findByTestId('telegram.link'));
    fireEvent.click(await screen.findByTestId('tglink.close'));
    expect(screen.queryByTestId('tglink')).toBeNull();
    expect(screen.getByTestId('telegram.link')).toBeVisible();
    await waitFor(() => expect(d.sent).toHaveLength(2));
    expect(d.sent[1]!.posted).toMatchObject({
      envelope: { header: { kind: 'telegram.link', device: t.device.id, follows: d.sent[0]!.id } },
    });
    expect(await postedBody(t, d, 1)).toEqual({ cancel: true });
    // closed while it waits for the code; the hub refuses the cancel: ignored, the flow goes back to the button
    fireEvent.click(screen.getByTestId('telegram.link'));
    await screen.findByTestId('tglink.waiting');
    expect(d.sent).toHaveLength(3);
    d.state.refuse = new HubError('rate_limited', 429);
    fireEvent.click(screen.getByTestId('tglink.close'));
    expect(screen.queryByTestId('tglink')).toBeNull();
    expect(screen.getByTestId('telegram.link')).toBeVisible();
    await waitFor(() => expect(t.client.of('POST /v1/device-requests')).toHaveLength(4));
    expect(d.sent).toHaveLength(3);
    expect(screen.queryByRole('alert')).toBeNull();
    d.state.refuse = null;
    // an ended request is not cancelled: Close only leads back
    fireEvent.click(screen.getByTestId('telegram.link'));
    await screen.findByTestId('tglink.waiting');
    await d.respond(3, { step: 'failed', code: 'busy' });
    await screen.findByTestId('tglink.failed');
    fireEvent.click(screen.getByTestId('tglink.close'));
    expect(screen.getByTestId('telegram.link')).toBeVisible();
    await act(async () => {});
    expect(d.sent).toHaveLength(4);
  });

  it('removes a linked account as the next version of the record and reports a failure', async () => {
    const { hub } = await page({ seed: (h) => h.seed(botBody({ accounts: [account(42), account(43)] })) });
    await screen.findByTestId('telegram.account.42');
    hub.failPut = [new HubError('forbidden', 403)];
    fireEvent.click(screen.getByTestId('telegram.account.42.remove'));
    expect(await screen.findByTestId('telegram.accounts.failed')).toHaveAttribute('data-code', 'forbidden');
    fireEvent.click(screen.getByTestId('telegram.account.42.remove'));
    await waitFor(() => expect(screen.queryByTestId('telegram.account.42')).toBeNull());
    expect(screen.getByTestId('telegram.account.43')).toBeVisible();
    expect((await hub.opened()).accounts).toEqual([account(43)]);
    expect(hub.stored!.version).toBe(2);
  });

  it('makes one write for a double click on "Remove" and is busy until it ended', async () => {
    const { t, hub } = await page({ seed: (h) => h.seed(botBody({ accounts: [account(42), account(43)] })) });
    await screen.findByTestId('telegram.account.42');
    // each write waits for its gate, so the test sees the buttons while it runs
    const gates: (() => void)[] = [];
    t.client.on('PUT /v1/me/credentials/telegram_bot', async (body) => {
      await new Promise<void>((resolve) => gates.push(resolve));
      return hub.put(body as Record<string, unknown>);
    });
    const removeOf = (id: number) => screen.getByTestId(`telegram.account.${id}.remove`);
    hub.failPut = [new HubError('forbidden', 403)];
    fireEvent.click(removeOf(42));
    fireEvent.click(removeOf(42));
    fireEvent.click(removeOf(43));
    await waitFor(() => expect(gates).toHaveLength(1));
    expect(removeOf(42)).toBeDisabled();
    expect(removeOf(42)).toHaveAttribute('aria-busy', 'true');
    expect(removeOf(42)).toHaveTextContent('Removing…');
    // the other accounts wait as well, without being the one removed
    expect(removeOf(43)).toBeDisabled();
    expect(removeOf(43)).toHaveAttribute('aria-busy', 'false');
    expect(removeOf(43)).toHaveTextContent('Remove');
    await act(async () => gates[0]!());
    expect(await screen.findByTestId('telegram.accounts.failed')).toHaveAttribute('data-code', 'forbidden');
    expect(hub.puts).toHaveLength(1);
    expect(gates).toHaveLength(1);
    // usable again after the failure
    expect(removeOf(42)).toBeEnabled();
    expect(removeOf(42)).toHaveAttribute('aria-busy', 'false');
    expect(removeOf(42)).toHaveTextContent('Remove');
    expect(removeOf(43)).toBeEnabled();
    fireEvent.click(removeOf(42));
    await waitFor(() => expect(gates).toHaveLength(2));
    await act(async () => gates[1]!());
    await waitFor(() => expect(screen.queryByTestId('telegram.account.42')).toBeNull());
    expect(hub.puts).toHaveLength(2);
    expect((await hub.opened()).accounts).toEqual([account(43)]);
  });

  it('offers no further link when ten accounts are linked', async () => {
    const accounts = Array.from({ length: 10 }, (_, i) => account(i + 1));
    await page({ seed: (h) => h.seed(botBody({ accounts })) });
    expect(await screen.findByTestId('telegram.accounts.full')).toHaveTextContent('At most 10 accounts');
    expect(screen.queryByTestId('telegram.link')).toBeNull();
  });

  it('disconnects after one confirmation and reports a failure', async () => {
    const { t, hub } = await page({ seed: (h) => h.seed(botBody()) });
    fireEvent.click(await screen.findByTestId('telegram.disconnect'));
    // the modal dialog of the web (`Dialog`), as "Delete" of the stored credentials
    const dialog = screen.getByRole('dialog', { name: 'Disconnect the bot' });
    expect(dialog).toHaveAttribute('data-testid', 'telegram.disconnect.confirm');
    expect(dialog).toHaveTextContent('Disconnect the bot?');
    fireEvent.click(screen.getByTestId('telegram.disconnect.no'));
    expect(screen.queryByTestId('telegram.disconnect.confirm')).toBeNull();
    fireEvent.click(screen.getByTestId('telegram.disconnect'));
    fireEvent.keyDown(screen.getByTestId('telegram.disconnect.confirm'), { key: 'Escape' });
    expect(screen.queryByTestId('telegram.disconnect.confirm')).toBeNull();
    fireEvent.click(screen.getByTestId('telegram.disconnect'));
    hub.failDelete = new HubError('forbidden', 403);
    fireEvent.click(screen.getByTestId('telegram.disconnect.yes'));
    const failed = await screen.findByTestId('telegram.disconnect.failed');
    expect(failed).toHaveAttribute('data-code', 'forbidden');
    // the stored credentials' own text for a failed delete (`credentials.delete.failed`)
    expect(failed).toHaveTextContent('Deleting failed: ');
    hub.failDelete = null;
    // the reload after the delete waits for its read until the test lets it go: the section stays on screen meanwhile
    let release = () => {};
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    t.client.on('GET /v1/me/credentials/telegram_bot', async () => {
      await held;
      throw new HubError('not_found', 404);
    });
    fireEvent.click(screen.getByTestId('telegram.disconnect.yes'));
    await waitFor(() => expect(hub.stored).toBeNull());
    // the confirmation closed with the delete that went through: no second "Disconnect" while the section reads
    await waitFor(() => expect(screen.queryByTestId('telegram.disconnect.confirm')).toBeNull());
    expect(screen.getByTestId('telegram.disconnect')).toBeVisible();
    release();
    expect(await screen.findByTestId('telegram.notice')).toBeVisible();
    // the hub marks the row removed: its status reads `null` again, as without a record
    expect(hub.status).toEqual({ telegram: null });
  });

  it('closes an open disconnect confirmation when the section reads again, and deletes nothing', async () => {
    const { t, hub, d } = await page({
      seed: async (h, w) => {
        await h.seed(botBody({ accounts: [account(7)] }), { author: w.device });
        h.hosted = orchestrator(w, 'running', w.device.id);
      },
    });
    fireEvent.click(await screen.findByTestId('telegram.link'));
    await screen.findByTestId('tglink.waiting');
    // the confirmation is open while the link is still waiting
    fireEvent.click(screen.getByTestId('telegram.disconnect'));
    expect(screen.getByTestId('telegram.disconnect.yes')).toBeEnabled();
    // from now on the hub's state of the bot answers only when the test lets it go: the reload stays in its read
    let release = () => {};
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    t.client.on('GET /v1/me/telegram', async () => {
      await held;
      return hub.status;
    });
    // the link ends: the section reads again, and the confirmation about what it showed before closes
    await hub.seed(botBody({ accounts: [account(7), account(42)] }), { author: t.device, version: 2 });
    await d.respond(0, { step: 'done' });
    await waitFor(() => expect(screen.queryByTestId('telegram.disconnect.confirm')).toBeNull());
    expect(screen.getByTestId('telegram.disconnect')).toBeDisabled();
    release();
    expect(await screen.findByTestId('telegram.account.42')).toBeVisible();
    expect(screen.getByTestId('telegram.disconnect')).toBeEnabled();
    expect(screen.queryByTestId('telegram.disconnect.confirm')).toBeNull();
    // nothing was deleted: the record of the link stays
    expect(hub.stored!.version).toBe(2);
  });

  it.each([
    ['unchecked', 'Waiting for the check: the device of the orchestrator checks the token with Telegram.'],
    ['ok', 'Connected: the bot receives the messages of linked accounts.'],
    ['token_revoked', 'Telegram no longer accepts the token.'],
    ['conflict', 'Another program reads the messages of this bot.'],
    ['unreachable', 'Telegram cannot be reached at the moment.'],
    ['mismatch', 'The token belongs to another bot than the one stored.'],
  ])('shows the state %s as the hub reports it', async (state, text) => {
    await page({
      seed: async (h) => {
        await h.seed(botBody());
        h.status = {
          telegram: { bot_id: BOT_ID, state, state_at: '2026-11-21T11:00:00.000Z', refused: 4, blocked: 2 },
        };
      },
    });
    const status = await screen.findByTestId('telegram.status');
    expect(status).toHaveAttribute('data-state', state);
    expect(within(status).getByTestId('telegram.status.state')).toHaveTextContent(text);
    expect(within(status).getByTestId('telegram.status.since')).toHaveTextContent('Since');
    expect(within(status).getByTestId('telegram.status.refused')).toHaveTextContent(
      'Messages the bot did not take (accounts not linked, group chats, bots): 4',
    );
    expect(within(status).getByTestId('telegram.status.blocked')).toHaveTextContent(
      'Answers Telegram refused because a linked account blocked the bot: 2',
    );
    // only the states whose text asks to connect the bot again offer the notice and the token form beside the bot
    expect(screen.getByTestId('telegram.bot')).toBeVisible();
    if (state === 'token_revoked' || state === 'mismatch') expect(screen.getByTestId('telegram.notice')).toBeVisible();
    else expect(screen.queryByTestId('telegram.notice')).toBeNull();
  });

  it.each(['token_revoked', 'mismatch'])(
    'connects the same bot again with a new token in the state %s and keeps its linked accounts',
    async (state) => {
      const renewed = `${BOT_ID}:FAKE-test-token-not-real-222222222222`;
      const { hub } = await page({
        seed: async (h, w) => {
          await h.seed(botBody({ accounts: [account(42), account(43)] }), { author: w.device, version: 2 });
          h.status = { telegram: { bot_id: BOT_ID, state, state_at: null, refused: 0, blocked: 0 } };
        },
      });
      expect(await screen.findByTestId('telegram.account.42')).toBeVisible();
      await confirmNotice();
      // the same bot: its username from the stored record is filled in
      expect(screen.getByTestId('telegram.username')).toHaveValue('fake_test_bot');
      fireEvent.change(screen.getByTestId('telegram.token'), { target: { value: renewed } });
      fireEvent.click(screen.getByTestId('telegram.connect'));
      // the hub sets a new version of the same bot `unchecked` (the hub's rule, `telegram.store.mirror`, kept by the
      // test hub): neither the token form nor the notice is offered any more, the view waits for the check
      await waitFor(() => expect(screen.queryByTestId('telegram.form')).toBeNull());
      expect(screen.queryByTestId('telegram.notice')).toBeNull();
      expect(hub.status).toMatchObject({ telegram: { state: 'unchecked', state_at: T0 } });
      const status = screen.getByTestId('telegram.status');
      expect(status).toHaveAttribute('data-state', 'unchecked');
      expect(within(status).getByTestId('telegram.status.state')).toHaveTextContent('Waiting for the check');
      expect(hub.puts[0]).toMatchObject({ expected_version: 2, bot_id: BOT_ID });
      expect(await hub.opened()).toMatchObject({ token: renewed, accounts: [account(42), account(43)] });
      expect(screen.getByTestId('telegram.account.42')).toBeVisible();
      expect(screen.getByTestId('telegram.account.43')).toBeVisible();
      expect(document.body.innerHTML).not.toContain(renewed.split(':')[1]);
    },
  );

  it('shows a state without its time', async () => {
    await page({
      seed: async (h) => {
        await h.seed(botBody());
        h.status = { telegram: { bot_id: BOT_ID, state: 'ok', state_at: null, refused: 0, blocked: 0 } };
      },
    });
    await screen.findByTestId('telegram.status');
    expect(screen.queryByTestId('telegram.status.since')).toBeNull();
  });

  it('shows no state while the hub has none for the record', async () => {
    // the record was read, and the hub's status answers `null` (the record went between the two reads): set explicitly
    await page({
      seed: async (h) => {
        await h.seed(botBody({ accounts: [account(9)] }));
        h.status = { telegram: null };
      },
    });
    expect(await screen.findByTestId('telegram.status.none')).toBeVisible();
    expect(screen.queryByTestId('telegram.status')).toBeNull();
    expect(screen.getByTestId('telegram.account.9')).toBeVisible();
    expect(screen.queryByTestId('telegram.notice')).toBeNull();
  });

  it('shows the bot when the state cannot be read', async () => {
    await page({
      seed: async (h) => {
        await h.seed(botBody({ accounts: [account(9)] }));
        h.status = new HubError('unavailable', 503);
      },
    });
    expect(await screen.findByTestId('telegram.status.failed')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.getByTestId('telegram.account.9')).toBeVisible();
    // a state that cannot be read asks for no new token
    expect(screen.queryByTestId('telegram.notice')).toBeNull();
  });

  it('shows a record that does not open, which can be connected again or disconnected', async () => {
    const { hub } = await page({ seed: (h) => h.seed(botBody({ bot_id: 1 })) });
    expect(await screen.findByTestId('telegram.unverifiable')).toHaveAttribute('data-code', 'params_invalid');
    // the credential list's text of an unverifiable record (`credentials.unverifiable.why`, `telegram-bot.list.unused`)
    expect(screen.getByTestId('telegram.unverifiable')).toHaveTextContent(
      'Not verifiable (params_invalid): this record is not used. Connect the bot again or disconnect it.',
    );
    expect(screen.getByTestId('telegram.notice')).toBeVisible();
    expect(screen.getByTestId('telegram.disconnect')).toBeVisible();
    expect(screen.queryByTestId('telegram.bot')).toBeNull();
    await confirmNotice();
    fireEvent.change(screen.getByTestId('telegram.token'), { target: { value: TOKEN } });
    fireEvent.click(screen.getByTestId('telegram.connect'));
    expect(await screen.findByTestId('telegram.bot')).toBeVisible();
    expect(hub.puts[0]).toMatchObject({ expected_version: 1 });
  });

  it('names the repair for a bot record whose author is no writer any more, as the credential list does', async () => {
    // ADR-082 §9.14: the catalog's text (`credentials rotate --force`), never "connect again or disconnect", which
    // would replace or delete what the rotation re-signs (`useUnverifiable`, shared with the credential list)
    await page({ seed: async (h) => h.seed(botBody(), { author: await actor('replaced agent') }) });
    const shown = await screen.findByTestId('telegram.unverifiable');
    expect(shown).toHaveAttribute('data-code', 'author_not_writer');
    expect(shown).toHaveTextContent('Not verifiable (author_not_writer):');
    expect(shown).toHaveTextContent('credentials rotate --force');
    expect(shown).not.toHaveTextContent('Connect the bot again or disconnect it.');
  });

  it('reports a failed load and loads again, in German', async () => {
    const { hub } = await page({
      locale: 'de',
      seed: (h) => {
        h.failGet = new HubError('unavailable', 503);
      },
    });
    expect(await screen.findByTestId('telegram.failed')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.getByTestId('telegram.failed')).toHaveTextContent('Dein Telegram-Bot konnte nicht gelesen werden');
    hub.failGet = null;
    fireEvent.click(screen.getByTestId('telegram.retry'));
    await screen.findByTestId('telegram.notice');
    // a German interface shows the notice and its button in English and German as well
    bilingualNotice();
  });
});

/** Every string reachable from `value` (objects, arrays, maps and sets; each object once). */
function strings(value: unknown, seen = new WeakSet<object>()): string[] {
  if (typeof value === 'string') return [value];
  if (typeof value !== 'object' || value === null || seen.has(value)) return [];
  seen.add(value);
  const items =
    value instanceof Map
      ? [...value.keys(), ...value.values()]
      : value instanceof Set
        ? [...value]
        : Object.entries(value).flat();
  return items.flatMap((item) => strings(item, seen));
}

describe('the token canary', () => {
  it('keeps the token out of the DOM, the console, error texts, the store and every request but the sealed write', async () => {
    const consoleSpies = (['log', 'info', 'warn', 'error', 'debug', 'trace'] as const).map((name) =>
      vi.spyOn(console, name),
    );
    const { t, hub } = await page();
    await confirmNotice();
    const typeAndConnect = () => {
      fireEvent.change(screen.getByTestId('telegram.token'), { target: { value: TOKEN } });
      fireEvent.click(screen.getByTestId('telegram.connect'));
    };
    const failedWith = async (code: string) => {
      await waitFor(() => expect(screen.getByTestId('telegram.connect.failed')).toHaveAttribute('data-code', code));
      // the field is cleared after every attempt, so the token is no longer part of the page
      expect(screen.getByTestId('telegram.token')).toHaveValue('');
      return screen.getByTestId('telegram.connect.failed').textContent!;
    };
    // the refusals: another account's bot, a refusal of the hub, a concurrent write twice (the retry also fails)
    hub.taken.add(BOT_ID);
    typeAndConnect();
    const texts = [await failedWith('bot_in_use')];
    hub.taken.clear();
    hub.failPut = [new HubError('forbidden', 403)];
    typeAndConnect();
    texts.push(await failedWith('forbidden'));
    hub.failPut = [new HubError('version_conflict', 409), new HubError('version_conflict', 409)];
    typeAndConnect();
    texts.push(await failedWith('version_conflict'));
    // the write that is taken
    typeAndConnect();
    await screen.findByTestId('telegram.bot');

    const secretless = (where: string, found: readonly string[]) => {
      for (const text of found) {
        expect(text.includes(SECRET), where).toBe(false);
        expect(text.includes(TOKEN), where).toBe(false);
      }
    };
    // the DOM after the save, also every field's value
    secretless('dom', [document.documentElement.outerHTML]);
    secretless(
      'fields',
      [...document.querySelectorAll('input')].map((input) => input.value),
    );
    // the error texts of every refusal
    expect(texts).toHaveLength(3);
    expect(texts[0]).toContain('This bot is already connected to another account.');
    secretless('error texts', texts);
    // the console
    secretless(
      'console',
      consoleSpies.flatMap((spy) => spy.mock.calls.flatMap((args) => args.map((arg) => String(arg)))),
    );
    secretless('console values', strings(consoleSpies.map((spy) => spy.mock.calls)));
    // the store and the web storage
    secretless('store', strings(t.store.getState()));
    secretless(
      'web storage',
      [window.localStorage, window.sessionStorage].flatMap((storage) =>
        Array.from(
          { length: storage.length },
          (_, index) => `${storage.key(index)}=${storage.getItem(storage.key(index)!)}`,
        ),
      ),
    );
    // every request: the token travels only inside the sealed record of `PUT /v1/me/credentials/telegram_bot`, whose
    // plaintext part is the bot ID; no other request carries anything of it
    expect(t.client.calls.length).toBeGreaterThan(0);
    for (const call of t.client.calls) secretless(`${call.method} ${call.target}`, strings(call.body));
    const writes = t.client.calls.filter((call) => call.method === 'PUT');
    expect(writes.map((call) => call.target)).toEqual(Array(writes.length).fill('/v1/me/credentials/telegram_bot'));
    expect(writes).toHaveLength(5);
    for (const call of writes)
      expect(Object.keys(call.body as object).sort()).toEqual(['bot_id', 'expected_version', 'record']);
    // and the sealed record holds it (so the canary looked at the right value)
    expect((await hub.opened()).token).toBe(TOKEN);
  });
});
