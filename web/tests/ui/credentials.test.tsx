// Settings sections "Model access", "Credentials" and "Quotas", the usage strip and the credential-rotation toast in
// jsdom (06-web.md sections 5.2, 8.2, 11 job 5): every state of the forms, the device-request flows with sealed device
// responses (Claude login relay and automation, credential and mailbox checks), the list with delete, and that no
// token, key or password reaches the DOM.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { b64uDecode } from '../../src/core/encoding/b64u';
import { fromUtf8 } from '../../src/core/encoding/bytes';
import { bodyJson } from '../../src/core/encoding/json';
import { openRequest, sealResponse } from '../../src/core/crypto/request';
import type { PlatformConfig } from '../../src/core/config/check';
import { HubError } from '../../src/core/net/signedFetch';
import { setConfig } from '../../src/core/store/slices/config';
import { noteCredentialRotation } from '../../src/core/store/slices/credentials';
import { setProfile } from '../../src/core/store/slices/me';
import { setLog } from '../../src/core/store/slices/orgs';
import { noteResponse } from '../../src/core/store/slices/requests';
import { putTasks } from '../../src/core/store/slices/tasks';
import { setLoad } from '../../src/core/store/slices/chat';
import { frames, putTaskTotals, type SessionUsage } from '../../src/core/store/slices/usage';
import { loadTask } from '../../src/core/tasks/send';
import { section as credentialsSection, CredentialsSection } from '../../src/ui/settings/sections/credentials';
import { CredentialList } from '../../src/ui/settings/sections/credentials/CredentialList';
import { SUBSCRIPTION_KINDS, type SubscriptionKind, SUBSCRIPTIONS } from '../../src/core/subscriptions/kinds';
import { providerName } from '../../src/core/subscriptions/subscriptions';
import { CLOCK_MS } from '../../src/ui/calm/TimeLabel';
import { section as modelSection, ModelSection } from '../../src/ui/settings/sections/model';
import { CredentialRotationToasts, headerItem, TOAST_MS } from '../../src/ui/shell/header/credentials';
import { REFRESH_MS as SUBSCRIPTIONS_REFRESH_MS } from '../../src/ui/subscriptions/useSubscriptions';
import { UsageSlot } from '../../src/ui/task-tabs/chat/UsageSlot';
import { UsageStrip } from '../../src/ui/task-tabs/chat/usage-strip';
import { taskRow } from '../core/tasks/world';
import { MAILBOX_FORMS } from '../core/credentials/mailbox-forms';
import { PROGRAM_LOGIN, STORED } from '../core/credentials/stored';
import {
  API_KEY,
  credWorld,
  type CredWorld,
  GITHUB,
  LOGIN_TOKEN,
  MAILBOX,
  seed,
  SUBSCRIPTION,
} from '../core/credentials/world';
import { botBody, TOKEN as TELEGRAM_TOKEN } from '../core/credentials/telegram-hub';
import { actor } from '../core/log/world';
import { SHOWN, TASK_USAGE } from '../core/consumption/world';
import { ownedEntry } from './addresses-world';
import { mount } from './chat-world';
import { explained } from './explained';

afterEach(() => vi.useRealTimers());

interface Sent {
  id: string;
  kind: string;
  follows: string;
  envelope: never;
  bodies: { body: unknown; final: boolean }[];
  state: string;
  /** Grows with every change: the `device_response` hint the watcher reacts to. */
  tick: number;
}

/** The device double: every posted request gets a route that lists its sealed responses. */
function device(t: CredWorld) {
  const sent: Sent[] = [];
  let refuse: HubError | null = null;
  t.client.on('POST /v1/device-requests', (body) => {
    if (refuse !== null) throw refuse;
    const envelope = (body as { envelope: { header: { id: string; kind: string; follows: string } } }).envelope;
    const header = envelope.header;
    const request: Sent = {
      id: header.id,
      kind: header.kind,
      follows: header.follows,
      envelope: envelope as never,
      bodies: [],
      state: 'delivered',
      tick: 0,
    };
    sent.push(request);
    t.client.on(`GET /v1/device-requests/${header.id}`, async () => {
      if (request.state === 'unreadable') throw new HubError('unavailable', 503);
      const responses = [];
      for (const [index, item] of request.bodies.entries()) {
        const response = {
          v: 1,
          id: `0190f000-0000-7000-8000-0000000${String(sent.indexOf(request)).padStart(2, '0')}${index}f0`,
          user: t.me.id,
          device: t.device.id,
          kind: request.kind,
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
        kind: request.kind,
        device_id: t.device.id,
        state: request.state,
        created_at: '2026-11-21T12:00:00.000Z',
        expires_at: '2026-11-21T12:15:00.000Z',
        responses,
      };
    });
    return { request_id: header.id, state: 'pending' };
  });
  const respond = async (index: number, body: unknown, final = false) => {
    const request = sent[index]!;
    request.bodies.push({ body, final });
    request.tick += 1;
    await act(async () => noteResponse(t.store, request.id, request.tick));
  };
  const setState = async (index: number, state: string) => {
    const request = sent[index]!;
    request.state = state;
    request.tick += 1;
    await act(async () => noteResponse(t.store, request.id, request.tick));
  };
  /** The body of a sent request as the device reads it. */
  const opened = async (index: number) => {
    const signer = b64uDecode(t.me.identity.public().sig);
    const plain = await openRequest(t.device.identity.kem, sent[index]!.envelope, signer);
    return JSON.parse(fromUtf8(plain)) as Record<string, unknown>;
  };
  return {
    sent,
    respond,
    setState,
    opened,
    refuse: (error: HubError | null) => {
      refuse = error;
    },
  };
}

/** What a device that runs the first program's login announces; every login needs the address (ADR-1892 section 6e). */
const LOGIN_ONLY = ['subscriptions', 'subscriptions.addresses'];
/** ... an older one, which takes its options, but would store it without the name and the note of the record it replaces. */
const OLDER_LOGINS = [...LOGIN_ONLY, 'subscriptions.parallel'];
/** ... and one that keeps the name, note, use and mailbox of that record. */
const LOGINS = [...OLDER_LOGINS, 'subscriptions.own_words'];
/** What a device that runs the second program's login alone announces. */
const PROGRAM_ONLY = ['login.program', 'subscriptions.addresses'];

/** The row of the world's device with the features it announced (a device that runs logins by default). */
function deviceRow(t: CredWorld, features: readonly string[] = LOGINS) {
  return {
    device_id: t.device.id,
    kind: 'org',
    org_id: t.org,
    wg_ids: [t.wg],
    online: true,
    last_seen_at: null,
    features,
  };
}

async function world(): Promise<CredWorld> {
  const t = await credWorld();
  t.client.on('GET /v1/me/devices', () => ({ devices: [deviceRow(t)] }));
  return t;
}

const credentialsPage = (t: CredWorld) =>
  mount(t, [{ path: '/settings', element: <CredentialsSection /> }], '/settings');

/** A login with an expiry of each provider, the control of its login, and what the list says of it. */
const EXPIRING: Readonly<Record<SubscriptionKind, { login: object; control: string; origin: string; why: string }>> = {
  claude_subscription: {
    login: LOGIN_TOKEN,
    control: 'claude.connect',
    origin: 'From the Claude Code login',
    why: 'a login of Claude Code is renewed only on the computer it comes from',
  },
  openai_subscription: {
    login: PROGRAM_LOGIN,
    control: 'openai-login.connect',
    origin: 'Login on an execution device',
    why: 'The platform renews such a login by itself when the login can be renewed',
  },
};

/** A login of each provider whose token names another address than its record. */
const TWO_ADDRESSES: Readonly<Record<SubscriptionKind, { login: object; shown: string; other: string }>> = {
  claude_subscription: {
    login: { ...SUBSCRIPTION, token: PROGRAM_LOGIN.token, email: 'own@example.com' },
    shown: 'own@example.com',
    other: 'program@example.com',
  },
  openai_subscription: {
    login: { ...PROGRAM_LOGIN, email: 'own@example.com' },
    shown: 'program@example.com',
    other: 'own@example.com',
  },
};

/** No secret of the fixtures anywhere in the document. */
function noSecrets() {
  const html = document.body.innerHTML;
  for (const secret of [
    API_KEY.key,
    MAILBOX.imap_password,
    SUBSCRIPTION.token,
    LOGIN_TOKEN.token,
    PROGRAM_LOGIN.token,
    GITHUB.token,
  ]) {
    expect(html).not.toContain(secret);
  }
}

describe('registration', () => {
  it('registers the two sections in order, on the page "Model access" (ADR-642)', () => {
    expect(modelSection).toMatchObject({ id: 'model', page: 'access', order: 60, titleKey: 'model.title' });
    expect(credentialsSection).toMatchObject({
      id: 'credentials',
      page: 'access',
      order: 62,
      titleKey: 'credentials.title',
    });
    expect(headerItem).toMatchObject({ id: 'credentials', order: 91 });
  });
});

describe('credentials list', () => {
  it('reports a failed load and loads again', async () => {
    const t = await world();
    let fail = true;
    t.client.on('GET /v1/me/credentials', () => {
      if (fail) throw new HubError('unavailable', 503);
      return t.hub.list();
    });
    credentialsPage(t);
    expect(screen.getByTestId('credentials.loading')).toBeVisible();
    expect(await screen.findByTestId('credentials.load-failed')).toHaveAttribute('data-code', 'unavailable');
    fail = false;
    fireEvent.click(screen.getByTestId('credentials.reload'));
    expect(await screen.findByTestId('credentials.empty')).toHaveTextContent('No credentials are stored.');
  });

  it('reads again while open; a failed re-read keeps the section and says so until the next answer', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    try {
      const t = await world();
      let fail = false;
      t.client.on('GET /v1/me/credentials', () => {
        if (fail) throw new HubError('unavailable', 503);
        return t.hub.list();
      });
      credentialsPage(t);
      expect(await screen.findByTestId('credentials.empty')).toBeVisible();
      const reads = () => t.client.of('GET /v1/me/credentials').length;
      const before = reads();
      // owner rule 2026-12-10: the section reads the hub again while it is open, never only on mount
      act(() => vi.advanceTimersByTime(SUBSCRIPTIONS_REFRESH_MS));
      await waitFor(() => expect(reads()).toBe(before + 1));
      fail = true;
      act(() => vi.advanceTimersByTime(SUBSCRIPTIONS_REFRESH_MS));
      expect(await screen.findByTestId('credentials.refresh-failed')).toHaveAttribute('data-code', 'unavailable');
      // the section stays (a login, the key field or the mailbox in work is never closed by a background read)
      expect(screen.getByTestId('credentials.section')).toBeVisible();
      fail = false;
      act(() => vi.advanceTimersByTime(SUBSCRIPTIONS_REFRESH_MS));
      await waitFor(() => expect(screen.queryByTestId('credentials.refresh-failed')).toBeNull());
    } finally {
      vi.useRealTimers();
    }
  });

  it('shows the section after a failed first read once a re-read answers', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    try {
      const t = await world();
      let fail = true;
      t.client.on('GET /v1/me/credentials', () => {
        if (fail) throw new HubError('unavailable', 503);
        return t.hub.list();
      });
      credentialsPage(t);
      expect(await screen.findByTestId('credentials.load-failed')).toBeVisible();
      fail = false;
      act(() => vi.advanceTimersByTime(SUBSCRIPTIONS_REFRESH_MS));
      expect(await screen.findByTestId('credentials.empty')).toBeVisible();
      expect(screen.queryByTestId('credentials.load-failed')).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it.each([
    { kind: 'claude_subscription', content: { ...SUBSCRIPTION, email: null } },
    { kind: 'openai_subscription', content: { token: 'program-login-not-real' } },
  ])(
    'lists no $kind without an address, and one from before by the address the hub holds',
    async ({ kind, content }) => {
      const t = await world();
      const { header } = await seed(t, kind, content);
      const { id } = header as { id: string };
      t.client.on(`GET /v1/me/credentials/${kind}`, () => ({ record: t.hub.records.get(kind)!.record }));
      let held: unknown[] = [];
      t.client.on('GET /v1/me/subscriptions', () => ({ subscriptions: [], own_addresses: held }));
      credentialsPage(t);
      // the body names none and the hub holds none (ADR-1892 section 6e): not shown, not even as an entry without a text
      expect(await screen.findByTestId('credentials.empty')).toBeVisible();
      expect(screen.queryByTestId(`credentials.item.${kind}`)).toBeNull();
      cleanup();
      held = [await ownedEntry(t.me.id, t.credKey, id, 'stored@example.com', { kind })];
      credentialsPage(t);
      expect(await screen.findByTestId(`credentials.item.${kind}.detail`)).toHaveTextContent('stored@example.com');
    },
  );

  it('lists every kind with its summary, version and codes, never a secret', async () => {
    const t = await world();
    await seed(t, 'github', GITHUB, { author: t.device });
    await seed(t, 'anthropic_api_key', API_KEY, { version: 3 });
    await seed(t, 'claude_subscription', { ...SUBSCRIPTION, email: null }, { author: t.device });
    await seed(t, 'mailbox', MAILBOX);
    await seed(t, 'telegram_bot', botBody());
    // the credential world routes the record reads of the four kinds above; the Telegram bot's read is added here
    t.client.on('GET /v1/me/credentials/telegram_bot', () => ({ record: t.hub.records.get('telegram_bot')!.record }));
    credentialsPage(t);
    expect(await screen.findByTestId('credentials.item.github.detail')).toHaveTextContent('Account octo-cat');
    // the Telegram bot is named only: its one place is the section "Telegram"
    expect(await screen.findByTestId('credentials.item.telegram_bot')).toHaveTextContent('Telegram bot');
    expect(screen.queryByTestId('credentials.item.telegram_bot.detail')).toBeNull();
    // no second control of the bot here: a link to the section "Telegram", which disconnects it
    expect(screen.queryByTestId('credentials.item.telegram_bot.delete')).toBeNull();
    const manage = screen.getByTestId('credentials.item.telegram_bot.manage');
    expect(manage).toHaveAttribute('href', '/settings/connections#settings-telegram');
    expect(manage).toHaveTextContent('Manage it in the section Telegram');
    expect(screen.getByTestId('credentials.item.mailbox.delete')).toBeVisible();
    expect(document.body.innerHTML).not.toContain(TELEGRAM_TOKEN.split(':')[1]);
    expect(screen.getByTestId('credentials.item.anthropic_api_key.version')).toHaveTextContent(/^Version 3, changed /);
    expect(screen.queryByTestId('credentials.item.anthropic_api_key.detail')).toBeNull();
    // a subscription from before whose body names no address: nothing stands in its place
    expect(screen.queryByTestId('credentials.item.claude_subscription.detail')).toBeNull();
    expect(screen.getByTestId('credentials.item.mailbox.detail')).toHaveTextContent(
      'claude@example.com on imap.example.com',
    );
    expect(screen.getByTestId('api-key.input')).toHaveAttribute('type', 'password');
    expect(screen.getByTestId('claude.connect')).toHaveTextContent('Connect again');
    expect(screen.getByTestId('mailbox.save')).toHaveTextContent('Replace mailbox');
    noSecrets();
  });

  it('summarises the personal rules by their length and points to their page', async () => {
    const t = await world();
    await seed(t, 'personal_rules', { text: 'Be brief.' });
    // the credential world routes the record reads of its own kinds; the personal rules' read is added here
    t.client.on('GET /v1/me/credentials/personal_rules', () => ({
      record: t.hub.records.get('personal_rules')!.record,
    }));
    credentialsPage(t);
    expect(await screen.findByTestId('credentials.item.personal_rules.detail')).toHaveTextContent(
      '9 characters (edit them under Personal rules)',
    );
    expect(document.body.innerHTML).not.toContain('Be brief.');
  });

  it.each(SUBSCRIPTION_KINDS)(
    'shows the origin and expiry of a %s, an expired one highlighted with its reason (ADR-056 section 7)',
    async (kind) => {
      const { login, control, origin, why } = EXPIRING[kind];
      const t = await programWorld();
      await seed(t, kind, { ...login, expires_at: '2000-01-01T00:00:00.000Z' });
      credentialsPage(t);
      expect(await screen.findByTestId(`credentials.item.${kind}.origin`)).toHaveTextContent(origin);
      const expiry = screen.getByTestId(`credentials.item.${kind}.expiry`);
      expect(expiry).toHaveAttribute('data-expired', 'true');
      expect(expiry).toHaveTextContent(/^Expired /);
      // why it ended; the one control of the login reads "Log in again"
      expect(screen.getByTestId(`credentials.item.${kind}.why`)).toHaveTextContent(why);
      expect(screen.getByTestId(control)).toHaveTextContent('Log in again');
      expect(screen.getByTestId(control)).toHaveAttribute('data-renew', 'true');
      expect(screen.getAllByRole('button', { name: 'Log in again' })).toHaveLength(1);
      noSecrets();
    },
  );

  it.each(SUBSCRIPTION_KINDS)('shows of a %s the address of the source its provider names it in', async (kind) => {
    const { login, shown, other } = TWO_ADDRESSES[kind];
    const t = await programWorld();
    await seed(t, kind, login);
    credentialsPage(t);
    const detail = await screen.findByTestId(`credentials.item.${kind}.detail`);
    expect(detail).toHaveTextContent(shown);
    expect(detail).not.toHaveTextContent(other);
    noSecrets();
  });

  it('promises no renewal for an expired login that cannot be renewed', async () => {
    const t = await programWorld();
    const { refresh_token: _none, ...partial } = PROGRAM_LOGIN;
    await seed(t, 'openai_subscription', { ...partial, expires_at: '2000-01-01T00:00:00.000Z' });
    credentialsPage(t);
    expect(await screen.findByTestId('credentials.item.openai_subscription.why')).toHaveTextContent(
      'The platform renews such a login by itself when the login can be renewed. If it stays expired, use “Log in again” under “ChatGPT subscription”.',
    );
    expect(screen.getByTestId('openai-login.connect')).toHaveTextContent('Log in again');
    noSecrets();
  });

  it.each(
    SUBSCRIPTION_KINDS.flatMap((kind) => [
      { kind, relogin: 'renewal_refused' as const, words: 'The provider refused to renew this login.' },
      { kind, relogin: 'logged_out' as const, words: 'This login was logged out.' },
    ]),
  )(
    'says of a $kind that ended before its expiry why ($relogin), never "valid until"',
    async ({ kind, relogin, words }) => {
      const t = await world();
      const summary = {
        kind,
        email: null,
        origin: 'oauth_login',
        expiresAt: '2999-01-01T00:00:00.000Z',
        relogin,
      } as const;
      const stored = { kind, version: 1, epoch: 1, updatedAt: '2026-11-21T12:00:00.000Z' };
      const entry = { ...stored, status: 'verified', summary, code: null } as const;
      const element = <CredentialList entries={[entry]} onChanged={() => undefined} now={Date.now()} />;
      mount(t, [{ path: '/settings', element }], '/settings');
      const why = await screen.findByTestId(`credentials.item.${kind}.why`);
      expect(why).toHaveAttribute('role', 'alert');
      expect(why).toHaveTextContent(words);
      expect(why).toHaveTextContent(
        kind === 'claude_subscription' ? 'under “Claude subscription”' : 'under “ChatGPT subscription”',
      );
      expect(screen.queryByTestId(`credentials.item.${kind}.expiry`)).toBeNull();
    },
  );

  it.each([
    { relogin: 'renewal_refused', words: 'The provider refused to renew this login.' },
    { relogin: 'logged_out', words: 'This login was logged out.' },
  ])('offers "Log in again" for a stored login without a token ($relogin)', async ({ relogin, words }) => {
    // the only own record that names such a reason: the web's Claude record is a setup or a login token
    const t = await programWorld();
    await seed(t, 'openai_subscription', { relogin, email: 'own@example.com' });
    credentialsPage(t);
    expect(await screen.findByTestId('credentials.item.openai_subscription.why')).toHaveTextContent(words);
    // the record keeps no word of where the login came from, and no token is stored
    expect(screen.queryByTestId('credentials.item.openai_subscription.origin')).toBeNull();
    expect(screen.getByTestId('credentials.item.openai_subscription.detail')).toHaveTextContent('own@example.com');
    expect(screen.getByTestId('openai-login.connect')).toHaveTextContent('Log in again');
    expect(screen.getByTestId('openai-login.connect')).toHaveAttribute('data-renew', 'true');
  });

  it('logs an expired token in again with "Log in again"; the entry then shows the new login', async () => {
    const t = await world();
    const d = device(t);
    await seed(t, 'claude_subscription', { ...LOGIN_TOKEN, expires_at: '2000-01-01T00:00:00.000Z' });
    credentialsPage(t);
    expect(screen.queryByTestId('claude.flow')).toBeNull();
    fireEvent.click(await screen.findByTestId('claude.connect'));
    expect(await screen.findByTestId('claude.flow')).toBeVisible();
    fireEvent.change(await screen.findByTestId('claude.email'), { target: { value: 'claude@example.com' } });
    fireEvent.click(await screen.findByTestId('claude.start'));
    await screen.findByTestId('claude.waiting');
    expect(d.sent[0]).toMatchObject({ kind: 'claude.login', follows: '' });
    await d.respond(0, { step: 'authorize', url: 'https://claude.ai/x' });
    fireEvent.change(await screen.findByTestId('claude.code'), { target: { value: 'abc' } });
    fireEvent.click(screen.getByTestId('claude.code.send'));
    await screen.findByText('Code sent');
    t.hub.records.set('claude_subscription', {
      record: (await seed(t, 'claude_subscription', SUBSCRIPTION, { author: t.device }))!,
      version: 2,
      epoch: 1,
      updated_at: '2026-11-21T12:00:00.000Z',
    });
    await d.respond(1, { step: 'done', email: 'claude@example.com' }, true);
    expect(await screen.findByTestId('claude.connected')).toBeVisible();
    await waitFor(() =>
      expect(screen.getByTestId('credentials.item.claude_subscription.origin')).toHaveTextContent('Long-lived token'),
    );
    expect(screen.queryByTestId('credentials.item.claude_subscription.expiry')).toBeNull();
    expect(screen.queryByTestId('credentials.item.claude_subscription.why')).toBeNull();
    expect(screen.getByTestId('claude.connect')).toHaveTextContent('Connect again');
    expect(screen.getByTestId('claude.connect')).toHaveAttribute('data-renew', 'false');
    noSecrets();
  });

  it.each(SUBSCRIPTION_KINDS)('shows a %s that ends while the page is open as ended, with its reason', async (kind) => {
    const { login, control } = EXPIRING[kind];
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'Date'] });
    try {
      const t = await programWorld();
      const ends = new Date(Date.now() + CLOCK_MS / 2).toISOString();
      await seed(t, kind, { ...login, expires_at: ends });
      credentialsPage(t);
      const expiry = await screen.findByTestId(`credentials.item.${kind}.expiry`);
      expect(expiry).toHaveAttribute('data-expired', 'false');
      expect(await screen.findByTestId(control)).toHaveTextContent('Connect again');
      act(() => vi.advanceTimersByTime(CLOCK_MS));
      expect(screen.getByTestId(`credentials.item.${kind}.expiry`)).toHaveAttribute('data-expired', 'true');
      expect(screen.getByTestId(`credentials.item.${kind}.why`)).toBeVisible();
      expect(screen.getByTestId(control)).toHaveTextContent('Log in again');
    } finally {
      vi.useRealTimers();
    }
  });

  it.each([
    { renew: '1', opened: 'claude', other: 'openai-login.start' },
    { renew: 'openai', opened: 'openai-login', other: 'claude.flow' },
  ])(
    'opens the login at once from a link that asks for it (`?renew=$renew`), takes the mark once and keeps the anchor',
    async ({ renew, opened, other }) => {
      const t = await programWorld();
      const flow = opened === 'claude' ? 'claude.flow' : 'openai-login.start';
      await seed(t, 'claude_subscription', { ...LOGIN_TOKEN, expires_at: '2000-01-01T00:00:00.000Z' });
      await seed(t, 'openai_subscription', { ...PROGRAM_LOGIN, expires_at: '2000-01-01T00:00:00.000Z' });
      const { router } = mount(
        t,
        [{ path: '/settings', element: <CredentialsSection /> }],
        `/settings?renew=${renew}&x=2#settings-credentials`,
      );
      expect(await screen.findByTestId(flow)).toBeVisible();
      // only the login the link names
      expect(screen.queryByTestId(other)).toBeNull();
      await waitFor(() => expect(router.state.location.search).toBe('?x=2'));
      expect(router.state.location.hash).toBe('#settings-credentials');
      // the mark is gone: closing the login keeps it closed
      fireEvent.click(screen.getByTestId(`${opened}.close`));
      expect(screen.queryByTestId(flow)).toBeNull();
      await waitFor(() => expect(screen.getByTestId(`${opened}.connect`)).toHaveTextContent(/^Log in again$/));
    },
  );

  it.each([
    { state: 'none', expires: undefined, label: 'Connect subscription', renew: 'false' },
    { state: 'a valid one', expires: '2999-01-01T00:00:00.000Z', label: 'Connect again', renew: 'false' },
    { state: 'one that has ended', expires: '2000-01-01T00:00:00.000Z', label: 'Log in again', renew: 'true' },
  ])('names the login of both providers alike: $state', async ({ expires, label, renew }) => {
    const t = await programWorld();
    if (expires !== undefined) {
      await seed(t, 'claude_subscription', { ...LOGIN_TOKEN, expires_at: expires });
      await seed(t, 'openai_subscription', { ...PROGRAM_LOGIN, expires_at: expires });
    }
    credentialsPage(t);
    for (const control of ['claude.connect', 'openai-login.connect']) {
      expect((await screen.findByTestId(control)).textContent).toBe(label);
      expect(screen.getByTestId(control)).toHaveAttribute('data-renew', renew);
    }
  });

  it.each([
    { renew: '1', flow: 'claude.flow', opened: 'claude' },
    { renew: 'openai', flow: 'openai-login', opened: 'openai-login' },
  ])(
    'answers a link that asks for a login once, also over failed loads (`?renew=$renew`)',
    async ({ renew, flow, opened }) => {
      const t = await programWorld();
      let fail = true;
      // a save reads the list first, so only the load after it fails
      t.client.on('PUT /v1/me/credentials/openai_subscription', (body) => {
        fail = true;
        return t.hub.put('openai_subscription', body as never);
      });
      t.client.on('GET /v1/me/credentials', () => {
        if (fail) throw new HubError('unavailable', 503);
        return t.hub.list();
      });
      mount(t, [{ path: '/settings', element: <CredentialsSection /> }], `/settings?renew=${renew}`);
      const retry = async () => {
        expect(await screen.findByTestId('credentials.load-failed')).toBeVisible();
        fail = false;
        fireEvent.click(screen.getByTestId('credentials.reload'));
        await screen.findByTestId('credentials.section');
      };
      // the section could not show the login yet: the request waits for it
      await retry();
      expect(await screen.findByTestId(flow)).toBeVisible();
      fireEvent.click(screen.getByTestId(`${opened}.close`));
      expect(screen.queryByTestId(flow)).toBeNull();
      // a later load of the section fails (after a save) and is tried again: the closed login stays closed
      fireEvent.change(screen.getByTestId('openai-subscription.input'), { target: { value: PROGRAM_LOGIN.token } });
      fireEvent.click(screen.getByTestId('openai-subscription.save'));
      await retry();
      expect(screen.getByTestId(`${opened}.connect`)).toBeVisible();
      expect(screen.queryByTestId(flow)).toBeNull();
    },
  );

  it.each([
    { renew: '1', opened: 'claude', kind: 'claude.login' },
    { renew: 'openai', opened: 'openai-login', kind: 'program.login' },
  ])(
    'keeps a login that is running when a link asks for it again (`?renew=$renew`)',
    async ({ renew, opened, kind }) => {
      const t = await programWorld();
      const d = device(t);
      const { router } = mount(
        t,
        [{ path: '/settings', element: <CredentialsSection /> }],
        `/settings?renew=${renew}#settings-credentials`,
      );
      // the login by link and code of the first provider names no address: its owner does (ADR-1892 section 6e)
      if (opened === 'claude')
        fireEvent.change(await screen.findByTestId('claude.email'), { target: { value: 'claude@example.com' } });
      fireEvent.click(await screen.findByTestId(`${opened}.start`));
      expect(await screen.findByTestId(`${opened}.waiting`)).toBeVisible();
      await waitFor(() => expect(router.state.location.search).toBe(''));
      await act(async () => router.navigate(`/settings?renew=${renew}#settings-credentials`));
      await waitFor(() => expect(router.state.location.search).toBe(''));
      expect(screen.getByTestId(`${opened}.waiting`)).toBeVisible();
      expect(d.sent.map((request) => request.kind)).toEqual([kind]);
      // the second link was answered by the running login: closing it opens no picker
      fireEvent.click(screen.getByTestId(`${opened}.close`));
      expect(screen.getByTestId(`${opened}.connect`)).toBeVisible();
      expect(screen.queryByTestId(`${opened}.start`)).toBeNull();
    },
  );

  it.each(SUBSCRIPTION_KINDS)('shows a valid %s with its expiry', async (kind) => {
    const { login, control } = EXPIRING[kind];
    const t = await programWorld();
    await seed(t, kind, { ...login, expires_at: '2999-01-01T00:00:00.000Z' });
    credentialsPage(t);
    const expiry = await screen.findByTestId(`credentials.item.${kind}.expiry`);
    expect(expiry).toHaveAttribute('data-expired', 'false');
    expect(expiry).toHaveTextContent(/^Valid until /);
    expect(screen.queryByTestId(`credentials.item.${kind}.why`)).toBeNull();
    expect(await screen.findByTestId(control)).toHaveTextContent('Connect again');
  });

  it('shows a long-lived token without expiry', async () => {
    const t = await world();
    await seed(t, 'claude_subscription', SUBSCRIPTION, { author: t.device });
    credentialsPage(t);
    expect(await screen.findByTestId('credentials.item.claude_subscription.origin')).toHaveTextContent(
      'Long-lived token',
    );
    expect(screen.queryByTestId('credentials.item.claude_subscription.expiry')).toBeNull();
  });

  it('shows the e-mail of a subscription and unverifiable records with their code', async () => {
    const t = await world();
    await seed(t, 'claude_subscription', SUBSCRIPTION, { author: t.device });
    t.hub.records.set('mailbox', { ...t.hub.records.get('claude_subscription')!, record: 'junk' as never });
    credentialsPage(t);
    expect(await screen.findByTestId('credentials.item.claude_subscription.detail')).toHaveTextContent(
      'Account claude@example.com',
    );
    expect(screen.getByTestId('credentials.item.mailbox')).toHaveAttribute('data-status', 'unverifiable');
    expect(screen.getByTestId('credentials.item.mailbox.code')).toHaveTextContent('header_invalid');
    expect(screen.getByTestId('credentials.item.mailbox.code')).toHaveTextContent('Delete it and store it again');
    expect(screen.getByTestId('mailbox.save')).toHaveTextContent('Save mailbox');
  });

  it('points an unverifiable Telegram bot to the section "Telegram", which has no "Delete" here', async () => {
    const t = await world();
    await seed(t, 'telegram_bot', botBody());
    t.hub.records.set('telegram_bot', { ...t.hub.records.get('telegram_bot')!, record: 'junk' as never });
    t.client.on('GET /v1/me/credentials/telegram_bot', () => ({ record: t.hub.records.get('telegram_bot')!.record }));
    credentialsPage(t);
    const code = await screen.findByTestId('credentials.item.telegram_bot.code');
    expect(screen.getByTestId('credentials.item.telegram_bot')).toHaveAttribute('data-status', 'unverifiable');
    expect(code).toHaveTextContent('Not verifiable (header_invalid): this record is not used.');
    expect(code).not.toHaveTextContent('Delete it and store it again');
    // the row names the section once: in its link, not again in the code's text
    const row = screen.getByTestId('credentials.item.telegram_bot').textContent ?? '';
    expect(row.split('Manage it in the section Telegram')).toHaveLength(2);
    expect(screen.queryByTestId('credentials.item.telegram_bot.delete')).toBeNull();
    expect(screen.getByTestId('credentials.item.telegram_bot.manage')).toHaveAttribute(
      'href',
      '/settings/connections#settings-telegram',
    );
  });

  it('names the repair for a record whose author is no writer any more', async () => {
    // ADR-082 §9.14: the catalog's text, not "delete it and store it again", which would lose the record
    const t = await world();
    await seed(t, 'mailbox', MAILBOX, { author: await actor('replaced agent') });
    credentialsPage(t);
    const code = await screen.findByTestId('credentials.item.mailbox.code');
    expect(code).toHaveTextContent('Not verifiable (author_not_writer):');
    expect(code).toHaveTextContent('credentials rotate --force');
    expect(code).not.toHaveTextContent('Delete it and store it again');
  });

  it('deletes after confirmation and reports a failure in the dialog', async () => {
    const t = await world();
    await seed(t, 'anthropic_api_key', API_KEY);
    let fail = true;
    t.client.on('DELETE /v1/me/credentials/anthropic_api_key', () => {
      if (fail) throw new HubError('forbidden', 403);
      t.hub.records.delete('anthropic_api_key');
      return {};
    });
    credentialsPage(t);
    fireEvent.click(await screen.findByTestId('credentials.item.anthropic_api_key.delete'));
    expect(screen.getByTestId('credentials.delete.dialog')).toHaveTextContent('Delete Anthropic API key?');
    fireEvent.click(screen.getByTestId('credentials.delete.cancel'));
    expect(screen.queryByTestId('credentials.delete.dialog')).toBeNull();
    fireEvent.click(screen.getByTestId('credentials.item.anthropic_api_key.delete'));
    fireEvent.keyDown(screen.getByTestId('credentials.delete.dialog'), { key: 'Escape' });
    expect(screen.queryByTestId('credentials.delete.dialog')).toBeNull();
    fireEvent.click(screen.getByTestId('credentials.item.anthropic_api_key.delete'));
    fireEvent.click(screen.getByTestId('credentials.delete.confirm'));
    expect(await screen.findByTestId('credentials.delete.failed')).toHaveAttribute('data-code', 'forbidden');
    fail = false;
    fireEvent.click(screen.getByTestId('credentials.delete.confirm'));
    expect(await screen.findByTestId('credentials.empty')).toBeVisible();
    expect(screen.queryByTestId('credentials.delete.dialog')).toBeNull();
  });
});

describe('API key', () => {
  it('stores the key encrypted, clears the field and reports failures', async () => {
    const t = await world();
    credentialsPage(t);
    const input = await screen.findByTestId('api-key.input');
    expect(screen.getByTestId('api-key.save')).toBeDisabled();
    expect(screen.queryByTestId('api-key.check')).toBeNull();
    fireEvent.change(input, { target: { value: 'has space' } });
    expect(screen.getByTestId('api-key.save')).toBeDisabled();
    fireEvent.change(input, { target: { value: ` ${API_KEY.key} ` } });
    fireEvent.click(screen.getByTestId('api-key.save'));
    expect(await screen.findByTestId('api-key.saved')).toBeVisible();
    expect(input).toHaveValue('');
    expect(await screen.findByTestId('credentials.item.anthropic_api_key')).toBeVisible();
    expect(JSON.stringify(t.hub.records.get('anthropic_api_key'))).not.toContain(API_KEY.key);
    t.client.on('PUT /v1/me/credentials/anthropic_api_key', () => {
      throw new HubError('forbidden', 403);
    });
    fireEvent.change(input, { target: { value: 'sk-ant-another' } });
    fireEvent.click(screen.getByTestId('api-key.save'));
    expect(await screen.findByTestId('api-key.failed')).toHaveAttribute('data-code', 'forbidden');
    noSecrets();
  });

  it('checks the stored key on a device: valid, refused, failures and hub ends', async () => {
    const t = await world();
    await seed(t, 'anthropic_api_key', API_KEY);
    const d = device(t);
    credentialsPage(t);
    fireEvent.click(await screen.findByTestId('api-key.check'));
    expect(screen.getByTestId('api-key.check-flow.devices.loading')).toBeVisible();
    fireEvent.click(await screen.findByTestId('api-key.check-flow.start'));
    expect(await screen.findByTestId('api-key.check-flow.waiting')).toHaveTextContent('Waiting for the execution');
    expect(d.sent[0]).toMatchObject({ kind: 'credential.check' });
    await d.respond(0, { step: 'done', valid: true }, true);
    expect(await screen.findByTestId('api-key.check-flow.result')).toHaveTextContent('The credential works.');
    fireEvent.click(screen.getByTestId('api-key.check-flow.close'));
    expect(screen.queryByTestId('api-key.check-flow')).toBeNull();
    fireEvent.click(screen.getByTestId('api-key.check'));
    fireEvent.click(await screen.findByTestId('api-key.check-flow.start'));
    await screen.findByTestId('api-key.check-flow.waiting');
    await d.setState(1, 'unreadable');
    expect(await screen.findByTestId('api-key.check-flow.waiting')).toHaveAttribute('data-read-error', 'unavailable');
    await d.setState(1, 'delivered');
    await d.respond(1, { step: 'done', valid: false }, true);
    expect(await screen.findByTestId('api-key.check-flow.result')).toHaveTextContent('The credential was refused.');
    fireEvent.click(screen.getByTestId('api-key.check-flow.close'));
    fireEvent.click(screen.getByTestId('api-key.check'));
    fireEvent.click(await screen.findByTestId('api-key.check-flow.start'));
    await screen.findByTestId('api-key.check-flow.waiting');
    await d.respond(2, { step: 'failed', code: 'upstream_unreachable' }, true);
    expect(await screen.findByTestId('api-key.check-flow.failed')).toHaveAttribute('data-code', 'upstream_unreachable');
    fireEvent.click(screen.getByTestId('api-key.check-flow.close'));
    d.refuse(new HubError('device_not_assigned', 403));
    fireEvent.click(screen.getByTestId('api-key.check'));
    fireEvent.click(await screen.findByTestId('api-key.check-flow.start'));
    expect(screen.getByTestId('api-key.check-flow.starting')).toBeVisible();
    expect(await screen.findByTestId('api-key.check-flow.failed')).toHaveAttribute('data-code', 'device_not_assigned');
  });
});

describe('device choice', () => {
  it('offers no device while all are offline, reports failures and tries again', async () => {
    const t = await world();
    await seed(t, 'mailbox', MAILBOX);
    let answer: () => unknown = () => ({
      devices: [
        { device_id: t.device.id, kind: 'org', org_id: t.org, wg_ids: [t.wg], online: false, last_seen_at: null },
      ],
    });
    t.client.on('GET /v1/me/devices', () => answer());
    credentialsPage(t);
    fireEvent.click(await screen.findByTestId('mailbox.check'));
    expect(await screen.findByTestId('mailbox.check-flow.devices.failed')).toHaveTextContent(
      'No execution device is online.',
    );
    answer = () => {
      throw new HubError('unavailable', 503);
    };
    fireEvent.click(screen.getByTestId('mailbox.check-flow.devices.retry'));
    expect(await screen.findByTestId('mailbox.check-flow.devices.failed')).toHaveAttribute('data-code', 'unavailable');
  });

  it('lists offline devices disabled next to the online one', async () => {
    const t = await world();
    await seed(t, 'mailbox', MAILBOX);
    t.client.on('GET /v1/me/devices', () => ({
      devices: [
        { device_id: t.device.id, kind: 'org', org_id: t.org, wg_ids: [t.wg], online: true, last_seen_at: null },
        {
          device_id: t.devices[0]!.id,
          kind: 'platform',
          org_id: t.org,
          wg_ids: [t.wg],
          online: false,
          last_seen_at: null,
        },
      ],
    }));
    await t.world.batch(t.me, [
      {
        type: 'device_assign',
        device: t.devices[0]!.id,
        wg: t.wg,
        platform_seq: t.platform.seqs.get(t.devices[0]!.id)!,
      },
    ]);
    (await import('../../src/core/store/slices/orgs')).setLog(t.store, t.org, t.world.log!);
    const d = device(t);
    credentialsPage(t);
    fireEvent.click(await screen.findByTestId('mailbox.check'));
    const select = await screen.findByTestId('mailbox.check-flow.devices.select');
    const options = within(select).getAllByRole('option');
    expect(options[1]).toBeDisabled();
    expect(options[1]).toHaveTextContent('(offline)');
    fireEvent.change(select, { target: { value: t.device.id } });
    fireEvent.click(screen.getByTestId('mailbox.check-flow.start'));
    await screen.findByTestId('mailbox.check-flow.waiting');
    expect(d.sent[0]).toMatchObject({ kind: 'mailbox.check' });
    await d.setState(0, 'expired');
    expect(await screen.findByTestId('mailbox.check-flow.failed')).toHaveAttribute('data-code', 'timeout');
  });
});

/** The world with the hub's routes of the second program's records and the switch `multi_agent` on (or off). */
async function programWorld(multiAgent = true): Promise<CredWorld> {
  const t = await world();
  for (const kind of ['openai_api_key', 'openai_subscription']) {
    t.client.on(`GET /v1/me/credentials/${kind}`, () => {
      const found = t.hub.records.get(kind);
      if (found === undefined) throw new HubError('not_found', 404);
      return { record: found.record };
    });
  }
  t.client.on('GET /v1/me/model-credentials', () => ({ credentials: [], executors: [] }));
  // the device runs the logins of both programs, with their options
  t.client.on('GET /v1/me/devices', () => ({ devices: [deviceRow(t, BOTH_LOGINS)] }));
  setConfig(t.store, { models: {}, defaults: {}, features: { multi_agent: multiAgent } } as unknown as PlatformConfig);
  return t;
}

/** What a device that runs the logins of both programs with their options announces. */
const BOTH_LOGINS = [...LOGINS, 'login.program', 'login.program_options'];

/** What the providers themselves do differently in a login; everything else is one test for every kind. */
interface ProviderLogin {
  /** The start of its test IDs, and the one of its flow. */
  readonly id: string;
  readonly flow: string;
  readonly request: string;
  /** The login the page opens in a new tab, and its control. */
  readonly authorize: { readonly step: 'authorize'; readonly url: string; readonly user_code?: string };
  readonly open: string;
  /** The words of the code's direction: pasted here, or entered at the provider. */
  readonly manual: string;
  readonly intro: string;
  /** What the automatic request says to the device. */
  readonly automatic: object;
  /** What another program's device alone announces. */
  readonly foreign: readonly string[];
  /** What a device announces that lacks this login program alone. */
  readonly lacking: readonly string[];
  /** What devices announce that run the login and store it without what the record it replaces holds. */
  readonly forgetful: readonly (readonly string[])[];
  /** The person names the address first: the login by link and code names none. */
  readonly typed: string | null;
  /** The person confirms; answers the index of the request the device then ends. */
  readonly confirm: (d: ReturnType<typeof device>) => Promise<number>;
}

const PROVIDER_LOGIN: Readonly<Record<SubscriptionKind, ProviderLogin>> = {
  claude_subscription: {
    id: 'claude',
    flow: 'claude.flow',
    request: 'claude.login',
    authorize: { step: 'authorize', url: 'https://claude.ai/oauth/authorize?code=true' },
    open: 'claude.authorize.open',
    manual: 'Manual: confirm in your browser and paste the code shown there',
    intro: 'Open the login page and confirm the login there. Then paste the code shown there.',
    automatic: { mode: 'automatic', extended: true },
    foreign: PROGRAM_ONLY,
    lacking: ['login.cli_missing', 'login.program_options'],
    forgetful: [
      LOGIN_ONLY,
      [...LOGIN_ONLY, 'subscriptions.own_words'],
      // the purpose alone does not leave it out: a runner from before the feature serves it too
      OLDER_LOGINS,
    ],
    typed: 'claude@example.com',
    confirm: async (d) => {
      const root = d.sent.at(-1)!;
      fireEvent.change(await screen.findByLabelText('Code from the login page'), { target: { value: ' abc#123 ' } });
      fireEvent.click(screen.getByTestId('claude.code.send'));
      expect(await screen.findByText('Code sent')).toBeVisible();
      expect(screen.getByTestId('claude.code')).toBeDisabled();
      expect(d.sent.at(-1)).toMatchObject({ kind: 'claude.login', follows: root.id });
      return d.sent.length - 1;
    },
  },
  openai_subscription: {
    id: 'openai-login',
    flow: 'openai-login',
    request: 'program.login',
    authorize: { step: 'authorize', url: 'https://auth.example.com/codex/device', user_code: 'ABCD-1234' },
    open: 'openai-login.open',
    manual: 'Manual: confirm in your browser with the code shown here',
    intro: 'Open the login page and confirm the login there.',
    automatic: { kind: 'openai_subscription', mode: 'automatic', extended: true },
    foreign: LOGINS,
    lacking: [...LOGINS, 'login.program_options'],
    forgetful: [PROGRAM_ONLY],
    typed: null,
    confirm: async (d) => {
      expect(await screen.findByTestId('openai-login.code')).toHaveTextContent('ABCD-1234');
      return d.sent.length - 1;
    },
  },
};

describe.each(SUBSCRIPTIONS)('the login of a $kind on a device', ({ kind, family }) => {
  const p = PROVIDER_LOGIN[kind];
  const { email, body } = STORED[kind];
  const at = (part: string) => `${p.id}.${part}`;

  /** Starts the login by link and code. */
  const start = async () => {
    const button = await screen.findByTestId(at('start'));
    if (p.typed !== null) fireEvent.change(screen.getByTestId(at('email')), { target: { value: p.typed } });
    fireEvent.click(button);
    expect(await screen.findByTestId(at('waiting'))).toBeVisible();
  };
  const open = async () => fireEvent.click(await screen.findByTestId(at('connect')));
  /** Every read of the list from here on waits for its own answer (`true`: it fails). */
  const heldReads = (t: CredWorld) => {
    const answers: ((fail: boolean) => Promise<void>)[] = [];
    t.client.on('GET /v1/me/credentials', async () => {
      const failed = await new Promise<boolean>((resolve) =>
        answers.push((value) => act(async () => resolve(value)) as Promise<void>),
      );
      if (failed) throw new HubError('unavailable', 503);
      return t.hub.list();
    });
    return answers;
  };

  it.each([{ form: 'no mailbox', mailbox: undefined, signsIn: false }, ...MAILBOX_FORMS])(
    'counts the mailbox of its own record for the automatic login when a device can sign in to it ($form)',
    async ({ mailbox, signsIn }) => {
      const t = await programWorld();
      await seed(t, kind, { ...body, ...(mailbox && { mailbox }) });
      credentialsPage(t);
      await screen.findByTestId(`credentials.item.${kind}`);
      await open();
      const automatic = await screen.findByTestId(at('mode.automatic'));
      if (signsIn) expect(automatic).toBeEnabled();
      else expect(automatic).toBeDisabled();
    },
  );

  it('offers no device that cannot run it, names the cause and starts once one can', async () => {
    const t = await programWorld();
    const d = device(t);
    const devices = (features: readonly string[], online = true) =>
      t.client.on('GET /v1/me/devices', () => ({ devices: [{ ...deviceRow(t, features), online }] }));
    const refused = async (code: string, text: string) => {
      await waitFor(() => expect(screen.getByTestId(at('devices.failed'))).toHaveAttribute('data-code', code));
      expect(screen.getByTestId(at('devices.failed'))).toHaveTextContent(text);
      expect(screen.queryByTestId(at('start'))).toBeNull();
    };
    const again = () => fireEvent.click(screen.getByTestId(at('devices.retry')));
    // the login program is missing there (2026-12-07): the same cause for every kind
    devices(['login.cli_missing']);
    credentialsPage(t);
    await open();
    await refused('login_cli_missing', 'The next release or maintenance run of the device installs it');
    // its own login program alone is missing
    devices(p.lacking);
    again();
    await refused('login_cli_missing', 'The next release or maintenance run of the device installs it');
    // an online device that runs no login at all, only another program's, or would store it without its address
    // (ADR-1892 section 6e): it is not called offline
    for (const features of [[], p.foreign, ['subscriptions', 'login.program']]) {
      devices(features);
      again();
      await refused('device_outdated', 'needs a newer release of the device');
    }
    devices(BOTH_LOGINS, false);
    again();
    await refused('', 'No execution device is online.');
    devices(BOTH_LOGINS);
    again();
    await start();
    expect(d.sent).toHaveLength(1);
    expect(d.sent[0]).toMatchObject({ kind: p.request, follows: '' });
  });

  // the rule of the agent tool (`devicereq.serving_device`), whether or not a login is stored: the record may get a
  // name or a mailbox while the login runs
  it.each([true, false])('goes only to a device that keeps what its record holds (stored: %s)', async (held) => {
    const t = await programWorld();
    const d = device(t);
    if (held) await seed(t, kind, { ...body, mailbox: MAILBOX });
    const only = (features: readonly string[]) =>
      t.client.on('GET /v1/me/devices', () => ({ devices: [deviceRow(t, features)] }));
    const oldest = p.forgetful.at(-1)!;
    only(oldest);
    credentialsPage(t);
    if (held) await screen.findByTestId(`credentials.item.${kind}`);
    await open();
    for (const features of p.forgetful) {
      const reads = t.client.of('GET /v1/me/devices').length;
      only(features);
      fireEvent.click(await screen.findByTestId(at('devices.retry')));
      await waitFor(() => expect(t.client.of('GET /v1/me/devices').length).toBeGreaterThan(reads));
      const failed = await screen.findByTestId(at('devices.failed'));
      expect(failed).toHaveAttribute('data-code', 'device_outdated');
      expect(failed).toHaveTextContent('needs a newer release of the device');
      expect(screen.queryByTestId(at('start'))).toBeNull();
    }
    // beside a device that keeps it, also when the hub names the other one first
    const other = await actor('cred-other-device');
    await t.world.admitDevice(t.me, other, [t.wg]);
    setLog(t.store, t.org, t.world.log!);
    const [first, second] = [t.device.id, other.id].sort() as [string, string];
    const rows = (features: readonly string[]) => [
      { ...deviceRow(t, oldest), device_id: first },
      { ...deviceRow(t, features), device_id: second },
    ];
    t.client.on('GET /v1/me/devices', () => ({ devices: rows(BOTH_LOGINS) }));
    fireEvent.click(screen.getByTestId(at('devices.retry')));
    const select = await screen.findByTestId(at('devices.select'));
    expect(select).toHaveValue(second);
    expect(within(select).getAllByRole('option')).toHaveLength(1);
    // the chosen device runs an older release by now: nothing is sent to it
    t.client.on('GET /v1/me/devices', () => ({ devices: rows(oldest) }));
    fireEvent.click(screen.getByTestId(at('mode.manual')));
    if (p.typed !== null) fireEvent.change(screen.getByTestId(at('email')), { target: { value: p.typed } });
    fireEvent.click(screen.getByTestId(at('start')));
    expect(await screen.findByTestId(at('failed'))).toHaveAttribute('data-code', 'no_device_available');
    expect(d.sent).toEqual([]);
  });

  it('says the same words, and where the login is stored behind the (i)', async () => {
    const t = await programWorld();
    const d = device(t);
    credentialsPage(t);
    // the provider's one name, also in the heading of the section
    const name = `${providerName(family)} subscription`;
    expect((await screen.findAllByRole('heading', { name })).length).toBeGreaterThan(0);
    expect(screen.getByTestId(at('connect'))).toHaveTextContent(/^Connect subscription$/);
    await open();
    const flow = screen.getByTestId(p.flow);
    expect(within(flow).getByRole('heading')).toHaveTextContent(`Connect a ${name}`);
    expect(await screen.findByTestId(at('start'))).toHaveTextContent(/^Start login$/);
    expect(screen.getByLabelText(p.manual)).toBeChecked();
    // without a stored mailbox the automatic mode is shown and cannot be chosen
    expect(screen.getByTestId(at('mode.automatic'))).toBeDisabled();
    expect(screen.getByTestId(at('mode'))).toHaveTextContent('store a mailbox below first');
    await start();
    await d.respond(0, p.authorize);
    const page = await screen.findByTestId(p.open);
    expect(page).toHaveTextContent(/^Open the login page$/);
    expect(page).toHaveAttribute('href', p.authorize.url);
    expect(page).toHaveAttribute('target', '_blank');
    expect(page).toHaveAttribute('rel', 'noopener noreferrer');
    expect(screen.getByText(p.intro)).toBeVisible();
    expect(screen.queryByTestId(at('automation-failed'))).toBeNull();
    fireEvent.click(within(flow).getByTestId('login-stored.info'));
    expect(screen.getByTestId('login-stored.info.text')).toHaveTextContent(
      'The device itself stores the login, encrypted. It never reaches this page.',
    );
  });

  it.each([true, false])(
    'closes once it is done and names the address, whether the device names it (%s) or the record',
    async (named) => {
      const t = await programWorld();
      const d = device(t);
      credentialsPage(t);
      await open();
      await start();
      await d.respond(0, p.authorize);
      const last = await p.confirm(d);
      // a read that fails says so and keeps the login page
      await d.setState(last, 'unreadable');
      expect(await screen.findByTestId(at('read-failed'))).toHaveAttribute('data-code', 'unavailable');
      expect(screen.getByTestId(p.open)).toBeVisible();
      await d.setState(last, 'delivered');
      // the device stored the record under CK itself
      await seed(t, kind, body, { author: t.device });
      let answer: () => void = () => {};
      const read = new Promise<void>((resolve) => (answer = resolve));
      t.client.on('GET /v1/me/credentials', async () => {
        await read;
        return t.hub.list();
      });
      await d.respond(last, { step: 'done', ...(named && { email }) }, true);
      const as = `The subscription ${email} is connected.`;
      const connected = await screen.findByTestId(at('connected'));
      // an address the device did not name waits for the record
      expect(connected.textContent).toBe(named ? as : 'The subscription is connected.');
      expect(screen.queryByTestId(p.flow)).toBeNull();
      await act(async () => answer());
      await waitFor(() => expect(screen.getByTestId(at('connected')).textContent).toBe(as));
      expect(await screen.findByTestId(`credentials.item.${kind}`)).toBeVisible();
      expect(screen.getByTestId(at('connect'))).toHaveTextContent(/^Connect again$/);
      noSecrets();
      expect(document.body.innerHTML).not.toContain(PROGRAM_LOGIN.refresh_token);
      // the next login ends what was said of this one
      await open();
      expect(screen.queryByTestId(at('connected'))).toBeNull();
      fireEvent.click(screen.getByTestId(at('close')));
      expect(screen.queryByTestId(p.flow)).toBeNull();
      expect(screen.queryByTestId(at('connected'))).toBeNull();
    },
  );

  it.each(['a retry', 'the next background read'])('names the address after a failed read, by %s', async (way) => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const t = await programWorld();
    const d = device(t);
    let fail = false;
    t.client.on('GET /v1/me/credentials', () => {
      if (fail) throw new HubError('unavailable', 503);
      return t.hub.list();
    });
    credentialsPage(t);
    await open();
    await start();
    await seed(t, kind, body, { author: t.device });
    fail = true;
    await d.respond(0, { step: 'done' }, true);
    expect(await screen.findByTestId('credentials.load-failed')).toHaveAttribute('data-code', 'unavailable');
    if (way === 'a retry') {
      // a retry that fails as well loses nothing
      const reads = t.client.of('GET /v1/me/credentials').length;
      fireEvent.click(screen.getByTestId('credentials.reload'));
      await waitFor(() => expect(t.client.of('GET /v1/me/credentials').length).toBe(reads + 1));
      expect(await screen.findByTestId('credentials.load-failed')).toBeVisible();
      fail = false;
      fireEvent.click(screen.getByTestId('credentials.reload'));
    } else {
      fail = false;
      act(() => vi.advanceTimersByTime(SUBSCRIPTIONS_REFRESH_MS));
    }
    await waitFor(() =>
      expect(screen.getByTestId(at('connected')).textContent).toBe(`The subscription ${email} is connected.`),
    );
  });

  it('takes the address of a second login from a read after its own end, never from the one of the first', async () => {
    const t = await programWorld();
    const d = device(t);
    credentialsPage(t);
    await open();
    await start();
    await seed(t, kind, body, { author: t.device });
    const answers = heldReads(t);
    await d.respond(0, { step: 'done' }, true);
    await waitFor(() => expect(answers).toHaveLength(1));
    await open();
    await start();
    await d.respond(1, { step: 'done' }, true);
    await waitFor(() => expect(answers).toHaveLength(2));
    // the read of the first login brings the record of the first one
    await answers[0]!(false);
    expect(await screen.findByTestId(`credentials.item.${kind}`)).toBeVisible();
    expect(screen.getByTestId(at('connected')).textContent).toBe('The subscription is connected.');
    // the own read of the second fails, and the retry finds what it stored
    const { next } = STORED[kind];
    await seed(t, kind, next.body, { author: t.device });
    await answers[1]!(true);
    fireEvent.click(await screen.findByTestId('credentials.reload'));
    await waitFor(() => expect(answers).toHaveLength(3));
    await answers[2]!(false);
    await waitFor(() =>
      expect(screen.getByTestId(at('connected')).textContent).toBe(`The subscription ${next.email} is connected.`),
    );
  });

  it.each([
    { state: 'leaves the own sessions out', own: false, named: false },
    { state: 'names the own sessions', own: true, named: false },
    // a runner gives the own sessions no named login of the first provider without a use
    { state: 'is missing beside a name', own: kind === 'openai_subscription', named: true },
  ])('says that its use must be chosen again when the kept one $state', async ({ own, named }) => {
    const t = await programWorld();
    const d = device(t);
    credentialsPage(t);
    await open();
    await start();
    // the device keeps the use the record had
    const kept = named ? { name: 'Mine' } : { use: { pool: false, orgs: own ? [t.me.id] : [] } };
    await seed(t, kind, { ...body, ...kept }, { author: t.device });
    await d.respond(0, { step: 'done', email }, true);
    expect(await screen.findByTestId(at('connected'))).toBeVisible();
    expect(await screen.findByTestId(`credentials.item.${kind}`)).toBeVisible();
    if (own) expect(screen.queryByTestId(at('choose-use'))).toBeNull();
    else
      expect(await screen.findByTestId(at('choose-use'))).toHaveTextContent(
        'Your own sessions do not use this subscription yet',
      );
    // the next login ends what was said of this one
    await open();
    expect(screen.queryByTestId(at('choose-use'))).toBeNull();
  });

  it.each([true, false])('keeps the use of a new login when an older read ends last (own: %s)', async (own) => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const t = await programWorld();
    const d = device(t);
    // the former login and the new one serve the opposite
    const use = (serves: boolean) => ({ ...body, use: { pool: false, orgs: serves ? [t.me.id] : [] } });
    await seed(t, kind, use(!own), { author: t.device });
    credentialsPage(t);
    await open();
    await start();
    // a background read that begins before the login ends has the former record and waits for its answer
    const late: (() => void)[] = [];
    t.client.on(`GET /v1/me/credentials/${kind}`, async () => {
      const { record } = t.hub.records.get(kind)!;
      if (late.length === 0) await new Promise<void>((resolve) => late.push(resolve));
      return { record };
    });
    act(() => vi.advanceTimersByTime(SUBSCRIPTIONS_REFRESH_MS));
    // the intervals of `waitFor` stand still here, and nothing on the page changes
    await vi.waitFor(() => expect(late).toHaveLength(1));
    await seed(t, kind, use(own), { author: t.device, version: 2 });
    await d.respond(0, { step: 'done', email }, true);
    const chosen = () => {
      if (own) expect(screen.queryByTestId(at('choose-use'))).toBeNull();
      else expect(screen.getByTestId(at('choose-use'))).toBeVisible();
    };
    const version = () => t.store.getState().credentials.entries!.find((entry) => entry.kind === kind)!.version;
    await vi.waitFor(() => expect(version()).toBe(2));
    await vi.waitFor(chosen);
    await act(async () => {
      late[0]!();
      // the overtaken read is opened and dropped; it leaves nothing to wait for
      await new Promise((resolve) => setTimeout(resolve, 100));
    });
    expect(version()).toBe(2);
    chosen();
  });

  it.each([
    { read: 'the first read', before: 0 },
    { read: 'a background read', before: 1 },
  ])('keeps what is open when $read fails after a newer one has succeeded', async ({ before }) => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const t = await programWorld();
    device(t);
    await seed(t, kind, body);
    const answers = heldReads(t);
    const version = () => t.store.getState().credentials.entries?.find((entry) => entry.kind === kind)?.version;
    // the intervals of `waitFor` stand still here
    const begun = (count: number) => vi.waitFor(() => expect(answers).toHaveLength(count));
    const next = async () => {
      const count = answers.length + 1;
      act(() => vi.advanceTimersByTime(SUBSCRIPTIONS_REFRESH_MS));
      await begun(count);
    };
    credentialsPage(t);
    await begun(1);
    if (before === 1) {
      await answers[0]!(false);
      await vi.waitFor(() => expect(version()).toBe(1));
      await next();
    }
    // the read begun after it succeeds first
    await next();
    await seed(t, kind, body, { version: 2 });
    await answers[before + 1]!(false);
    await vi.waitFor(() => expect(version()).toBe(2));
    await open();
    await start();
    fireEvent.change(screen.getByTestId('api-key.input'), { target: { value: 'half typed' } });
    const kept = () => {
      expect(screen.queryByTestId('credentials.load-failed')).toBeNull();
      expect(screen.getByTestId(`credentials.item.${kind}`)).toBeVisible();
      expect(screen.getByTestId(at('waiting'))).toBeVisible();
      expect(screen.getByTestId('api-key.input')).toHaveValue('half typed');
      expect(version()).toBe(2);
    };
    await answers[before]!(true);
    // the overtaken failure is dropped; it leaves nothing to wait for
    await act(async () => new Promise((resolve) => setTimeout(resolve, 50)));
    kept();
    expect(screen.queryByTestId('credentials.refresh-failed')).toBeNull();
    // the failure of the newest read is said, until the next answer
    await next();
    await answers.at(-1)!(true);
    expect(await screen.findByTestId('credentials.refresh-failed')).toHaveAttribute('data-code', 'unavailable');
    kept();
    await next();
    await answers.at(-1)!(false);
    await waitFor(() => expect(screen.queryByTestId('credentials.refresh-failed')).toBeNull());
    kept();
  });

  it('says that it is connected without an address no one names', async () => {
    const t = await programWorld();
    const d = device(t);
    credentialsPage(t);
    await open();
    await start();
    const reads = t.client.of('GET /v1/me/credentials').length;
    await d.respond(0, { step: 'done' }, true);
    expect((await screen.findByTestId(at('connected'))).textContent).toBe('The subscription is connected.');
    await waitFor(() => expect(t.client.of('GET /v1/me/credentials').length).toBeGreaterThan(reads));
    expect(screen.getByTestId(at('connected')).textContent).toBe('The subscription is connected.');
  });

  it('runs by itself with the stored mailbox, shows its progress and goes on by hand when it gives up', async () => {
    const t = await programWorld();
    await seed(t, 'mailbox', MAILBOX);
    const d = device(t);
    credentialsPage(t);
    await open();
    const automatic = await screen.findByTestId(at('mode.automatic'));
    expect(automatic).toBeChecked();
    // the address is the mailbox's own: only the login by hand may ask for it
    expect(screen.queryByTestId(at('email'))).toBeNull();
    fireEvent.click(screen.getByTestId(at('mode.manual')));
    expect(screen.queryByTestId(at('email')) !== null).toBe(p.typed !== null);
    fireEvent.click(automatic);
    fireEvent.click(await screen.findByTestId(at('start')));
    await screen.findByTestId(at('waiting'));
    expect(await d.opened(0)).toEqual(p.automatic);
    await d.respond(0, { step: 'progress', stage: 'mail_code_received' });
    expect(await screen.findByTestId(at('progress'))).toHaveAttribute('data-stage', 'mail_code_received');
    await d.respond(0, { ...p.authorize, automation: 'failed', reason: 'mail_timeout' });
    expect(await screen.findByTestId(at('automation-failed'))).toHaveTextContent('Automatic login failed');
    expect(screen.getByTestId(at('automation-reason'))).toHaveTextContent('did not arrive in time');
    expect(screen.getByTestId(p.open)).toHaveAttribute('href', p.authorize.url);
    await d.respond(await p.confirm(d), { step: 'done', email }, true);
    expect(await screen.findByTestId(at('connected'))).toHaveTextContent(email);
  });

  it.each([true, false])('waits for the person at a check for humans (with a screen: %s)', async (screened) => {
    const t = await programWorld();
    const features = [...BOTH_LOGINS, ...(screened ? ['vnc'] : [])];
    t.client.on('GET /v1/me/devices', () => ({ devices: [deviceRow(t, features)] }));
    await seed(t, 'mailbox', MAILBOX);
    const d = device(t);
    credentialsPage(t);
    await open();
    expect(await screen.findByTestId(at('mode.automatic'))).toBeChecked();
    fireEvent.click(await screen.findByTestId(at('start')));
    await screen.findByTestId(at('waiting'));
    // without `extended` the device gives the login up at the check at once
    expect(await d.opened(0)).toEqual({ ...p.automatic, ...(screened && { vnc: true }) });
    if (screened) await d.respond(0, { step: 'needs_human', vnc_available: true });
    else await d.respond(0, { step: 'verify', frame: 1 });
    expect(await screen.findByTestId('claude.verify.loading')).toBeVisible();
    expect(screen.getByTestId('claude.verify.relay')).toBeEnabled();
    expect(screen.queryByTestId('browser.takeover.start') !== null).toBe(screened);
    await d.respond(0, { step: 'done', email }, true);
    expect(await screen.findByTestId(at('connected'))).toHaveTextContent(email);
  });

  // only an automatic login of a stored record is compared with the account it had
  it.each([
    [true, 'automatic', 'own account'],
    [true, 'manual', 'the account you want to add'],
    [false, 'automatic', 'the account you want to add'],
    [false, 'manual', 'the account you want to add'],
  ] as const)('names the way after a login the device did not store (stored: %s, %s)', async (held, mode, words) => {
    const t = await programWorld();
    const d = device(t);
    await seed(t, 'mailbox', MAILBOX);
    if (held) await seed(t, kind, body);
    credentialsPage(t);
    await screen.findByTestId('credentials.item.mailbox');
    if (held) await screen.findByTestId(`credentials.item.${kind}`);
    await open();
    fireEvent.click(await screen.findByTestId(at(`mode.${mode}`)));
    const address = screen.queryByTestId(at('email'));
    if (address !== null) fireEvent.change(address, { target: { value: 'seat@example.com' } });
    fireEvent.click(await screen.findByTestId(at('start')));
    await screen.findByTestId(at('waiting'));
    await d.respond(0, { step: 'failed', code: 'token_invalid' }, true);
    expect(await screen.findByTestId(at('failed'))).toHaveTextContent(words);
  });

  it('reports failures of the device, of the start and of the hub, and tries again', async () => {
    const t = await programWorld();
    const d = device(t);
    credentialsPage(t);
    await open();
    await start();
    await d.respond(0, p.authorize);
    await d.respond(await p.confirm(d), { step: 'failed', code: 'login_cli_failed' }, true);
    expect(await screen.findByTestId(at('failed'))).toHaveAttribute('data-code', 'login_cli_failed');
    expect(screen.queryByTestId(p.open)).toBeNull();
    fireEvent.click(screen.getByTestId(at('retry')));
    d.refuse(new HubError('device_not_assigned', 403));
    fireEvent.click(await screen.findByTestId(at('start')));
    expect(await screen.findByTestId(at('failed'))).toHaveAttribute('data-code', 'device_not_assigned');
    expect(screen.queryByTestId(at('starting'))).toBeNull();
    d.refuse(null);
    for (const [state, code] of [
      ['failed', 'request_failed'],
      ['expired', 'timeout'],
    ] as const) {
      fireEvent.click(screen.getByTestId(at('retry')));
      fireEvent.click(await screen.findByTestId(at('start')));
      expect(screen.getByTestId(at('starting'))).toBeVisible();
      await screen.findByTestId(at('waiting'));
      expect(d.sent.at(-1)).toMatchObject({ kind: p.request, follows: '' });
      await d.setState(d.sent.length - 1, state);
      expect(await screen.findByTestId(at('failed'))).toHaveAttribute('data-code', code);
    }
  });
});

// what one provider alone does: a code that is pasted here, and one that is shown here
describe('the code of a login', () => {
  it('is pasted for Claude: nothing starts without the address, no bad code is sent, a refused one is sent again', async () => {
    const t = await world();
    const d = device(t);
    credentialsPage(t);
    fireEvent.click(await screen.findByTestId('claude.connect'));
    // its login by link and code names no account (ADR-1892 section 6e)
    const start = await screen.findByTestId('claude.start');
    expect(start).toBeDisabled();
    fireEvent.change(screen.getByTestId('claude.email'), { target: { value: 'claude' } });
    expect(start).toBeDisabled();
    fireEvent.change(screen.getByTestId('claude.email'), { target: { value: ' claude@example.com ' } });
    fireEvent.click(start);
    await screen.findByTestId('claude.waiting');
    await d.respond(0, { step: 'authorize', url: 'https://claude.ai/x' });
    const code = await screen.findByTestId('claude.code');
    const send = screen.getByTestId('claude.code.send');
    expect(send).toBeDisabled();
    fireEvent.change(code, { target: { value: 'x'.repeat(513) } });
    expect(send).toBeDisabled();
    fireEvent.change(code, { target: { value: 'abc' } });
    d.refuse(new HubError('rate_limited', 429));
    fireEvent.click(send);
    expect(await screen.findByTestId('claude.code.failed')).toHaveAttribute('data-code', 'rate_limited');
    d.refuse(null);
    fireEvent.submit(screen.getByTestId('claude.authorize'));
    await screen.findByText('Code sent');
    expect(screen.queryByTestId('claude.code.failed')).toBeNull();
    await d.respond(1, { step: 'failed', code: 'code_invalid' }, true);
    expect(await screen.findByTestId('claude.failed')).toHaveTextContent('The code was not accepted.');
  });

  it('offers only a device that keeps the record’s mailbox, name and note, also when the hub prefers another', async () => {
    const t = await world();
    const older = t.devices[0]!;
    await t.world.batch(t.me, [
      { type: 'device_assign', device: older.id, wg: t.wg, platform_seq: t.platform.seqs.get(older.id)! },
    ]);
    (await import('../../src/core/store/slices/orgs')).setLog(t.store, t.org, t.world.log!);
    const d = device(t);
    const old = { ...deviceRow(t, OLDER_LOGINS), device_id: older.id, kind: 'platform' };
    // alone it cannot run this login, although it serves the purpose
    t.client.on('GET /v1/me/devices', () => ({ devices: [old], preferred: older.id }));
    credentialsPage(t);
    fireEvent.click(await screen.findByTestId('claude.connect'));
    expect(await screen.findByTestId('claude.devices.failed')).toHaveAttribute('data-code', 'device_outdated');
    t.client.on('GET /v1/me/devices', () => ({ devices: [old, deviceRow(t)], preferred: older.id }));
    fireEvent.click(screen.getByTestId('claude.devices.retry'));
    const select = await screen.findByTestId('claude.devices.select');
    expect(select).toHaveValue(t.device.id);
    expect(within(select).getAllByRole('option')).toHaveLength(1);
    fireEvent.change(screen.getByTestId('claude.email'), { target: { value: 'claude@example.com' } });
    fireEvent.click(screen.getByTestId('claude.start'));
    await screen.findByTestId('claude.waiting');
    expect(await d.opened(0)).toEqual({ mode: 'manual', email: 'claude@example.com' });
    // one that lost its runner's word since the choice is asked nothing
    fireEvent.click(screen.getByTestId('claude.close'));
    fireEvent.click(screen.getByTestId('claude.connect'));
    fireEvent.change(await screen.findByTestId('claude.email'), { target: { value: 'claude@example.com' } });
    t.client.on('GET /v1/me/devices', () => ({ devices: [deviceRow(t, OLDER_LOGINS)] }));
    fireEvent.click(screen.getByTestId('claude.start'));
    expect(await screen.findByTestId('claude.failed')).toHaveAttribute('data-code', 'no_device_available');
    expect(d.sent).toHaveLength(1);
  });

  it('is shown for ChatGPT, and the login page alone where the program shows none', async () => {
    const t = await programWorld();
    const d = device(t);
    credentialsPage(t);
    fireEvent.click(await screen.findByTestId('openai-login.connect'));
    fireEvent.click(await screen.findByTestId('openai-login.start'));
    await screen.findByTestId('openai-login.waiting');
    await d.respond(0, { step: 'authorize', url: 'https://auth.example.com/codex/device' });
    expect(await screen.findByTestId('openai-login.open')).toBeVisible();
    expect(screen.queryByTestId('openai-login.code')).toBeNull();
  });

  it('names an account of ChatGPT that does not allow it yet', async () => {
    const t = await programWorld();
    await seed(t, 'mailbox', MAILBOX);
    const d = device(t);
    credentialsPage(t);
    fireEvent.click(await screen.findByTestId('openai-login.connect'));
    fireEvent.click(await screen.findByTestId('openai-login.start'));
    await screen.findByTestId('openai-login.waiting');
    const { authorize } = PROVIDER_LOGIN.openai_subscription;
    await d.respond(0, { ...authorize, automation: 'failed', reason: 'device_code_off' });
    expect(await screen.findByTestId('openai-login.automation-reason')).toHaveTextContent('security settings');
  });
});

describe('the login of the ChatGPT subscription', () => {
  it('is not shown while multi_agent is off', async () => {
    await programWorld(false).then(credentialsPage);
    await screen.findByTestId('credentials.section');
    expect(screen.queryByTestId('openai-login.connect')).toBeNull();
  });
});

describe('mailbox', () => {
  it('stores the mailbox from a valid form, reports failures and checks it', async () => {
    const t = await world();
    const d = device(t);
    credentialsPage(t);
    const save = await screen.findByTestId('mailbox.save');
    expect(screen.getByTestId('mailbox.imap_password')).toHaveAttribute('type', 'password');
    expect(screen.getByTestId('mailbox.imap_port')).toHaveValue(993);
    expect(save).toBeDisabled();
    for (const [field, value] of Object.entries({
      imap_host: 'imap.example.com',
      imap_user: 'claude@example.com',
      imap_password: MAILBOX.imap_password,
      email: 'claude@example.com',
    })) {
      fireEvent.change(screen.getByTestId(`mailbox.${field}`), { target: { value } });
    }
    expect(save).toBeEnabled();
    t.client.on('PUT /v1/me/credentials/mailbox', () => {
      throw new HubError('epoch_stale', 400);
    });
    fireEvent.click(save);
    expect(await screen.findByTestId('mailbox.failed')).toHaveAttribute('data-code', 'epoch_stale');
    t.client.on('PUT /v1/me/credentials/mailbox', (body) => t.hub.put('mailbox', body as never));
    fireEvent.click(save);
    expect(await screen.findByTestId('mailbox.saved')).toBeVisible();
    expect(screen.getByTestId('mailbox.imap_password')).toHaveValue('');
    expect(await screen.findByTestId('credentials.item.mailbox.detail')).toBeVisible();
    noSecrets();
    fireEvent.click(screen.getByTestId('mailbox.check'));
    fireEvent.click(await screen.findByTestId('mailbox.check-flow.start'));
    await screen.findByTestId('mailbox.check-flow.waiting');
    await d.respond(0, { step: 'done', valid: true }, true);
    expect(await screen.findByTestId('mailbox.check-flow.result')).toHaveAttribute('data-valid', 'true');
    fireEvent.click(screen.getByTestId('mailbox.check-flow.close'));
    expect(screen.getByTestId('mailbox.check')).toBeVisible();
  });
});

const CONFIG = {
  models: {
    platform: ['deepseek/deepseek-v4.1-flash-1017'],
    api_key: ['claude-sonnet-4-5', 'claude-opus-4-1'],
    subscription: ['claude-opus-4-1'],
  },
  defaults: { platform: 'deepseek/deepseek-v4.1-flash-1017' },
} as unknown as PlatformConfig;

describe('model access', () => {
  it('saves the preference and a configured model; the model falls back when the preference does not allow it', async () => {
    const t = await world();
    setConfig(t.store, CONFIG);
    t.client.on('PUT /v1/me/settings', (body) => body);
    mount(t, [{ path: '/settings', element: <ModelSection /> }], '/settings');
    expect(screen.getByTestId('model.access.auto')).toBeChecked();
    expect(screen.getByTestId('model.model.none')).toBeVisible();
    // what each access means stands behind the (i) of the question, one paragraph each
    expect(explained('model.access.info')).toMatch(/^Automatic: Your subscription, /);
    // when the platform's access is not there is a state and stays on the page
    expect(screen.getByTestId('model.platform-note')).toHaveTextContent('only on DFX execution devices');
    fireEvent.click(screen.getByTestId('model.access.api_key'));
    const model = screen.getByTestId('model.model');
    expect(
      within(model)
        .getAllByRole('option')
        .map((option) => option.textContent),
    ).toEqual(['Default of the access', 'claude-sonnet-4-5', 'claude-opus-4-1']);
    fireEvent.change(model, { target: { value: 'claude-opus-4-1' } });
    fireEvent.click(screen.getByTestId('model.access.subscription'));
    expect(model).toHaveValue('claude-opus-4-1');
    fireEvent.click(screen.getByTestId('model.access.platform'));
    expect(model).toHaveValue('');
    expect(within(model).getAllByRole('option')[0]).toHaveTextContent('Default (deepseek/deepseek-v4.1-flash-1017)');
    fireEvent.change(model, { target: { value: 'deepseek/deepseek-v4.1-flash-1017' } });
    fireEvent.change(model, { target: { value: '' } });
    fireEvent.click(screen.getByTestId('model.save'));
    expect(await screen.findByTestId('model.saved')).toBeVisible();
    expect(t.client.of('PUT /v1/me/settings')[0]!.body).toEqual({
      model_access: 'platform',
      model_id: null,
      locale: 'en',
    });
    t.client.on('PUT /v1/me/settings', () => {
      throw new HubError('unavailable', 503);
    });
    fireEvent.click(screen.getByTestId('model.save'));
    expect(await screen.findByTestId('model.failed')).toHaveAttribute('data-code', 'unavailable');
  });

  it('starts from the stored settings', async () => {
    const t = await world();
    setConfig(t.store, CONFIG);
    setProfile(t.store, { settings: { model_access: 'api_key', model_id: 'claude-sonnet-4-5', locale: 'de' } });
    mount(t, [{ path: '/settings', element: <ModelSection /> }], '/settings', 'de');
    expect(screen.getByTestId('model.access.api_key')).toBeChecked();
    expect(screen.getByTestId('model.model')).toHaveValue('claude-sonnet-4-5');
    fireEvent.click(screen.getByTestId('model.access.auto'));
    expect(screen.getByTestId('model.model')).toHaveValue('');
  });
});

const usage = (overrides: Partial<SessionUsage> = {}): SessionUsage => ({
  requests: 2,
  input_tokens: 12_345,
  output_tokens: 678,
  cache_read_tokens: 100,
  cache_write_tokens: 0,
  thinking_tokens: 0,
  cost_micro_usd: 1300,
  cost_basis: 'provider',
  context_used_tokens: 30_000,
  context_window_tokens: 120_000,
  last_provider: 'DeepInfra',
  updated_at: '2026-11-21T12:00:00.000Z',
  ...overrides,
});

describe('usage strip', () => {
  it("shows the hub's figures of the shared fixture from the task answer and the live frames, reading nothing itself", async () => {
    const t = await world();
    const task = taskRow(t, { main_session_id: 's-main' }) as never;
    putTasks(t.store, [task]);
    const id = (task as { task_id: string }).task_id;
    render(<UsageSlot orgId={t.org} taskId={id} strip={null} />);
    expect(screen.getByTestId('chat.usage')).toBeEmptyDOMElement();
    // before the chat's task answer the figures are being read - never "no usage"
    mount(t, [{ path: '/', element: <UsageStrip orgId={t.org} taskId={id} /> }], '/');
    expect(screen.getByTestId('usage.loading')).toHaveTextContent('Reading the model usage');
    // the task answer of the same data as the hub test and the tool test: the hub's sums, shown unchanged
    t.client.on(`GET /v1/tasks/${id}`, () => ({ task, sessions: [], transitions: [], usage: TASK_USAGE.usage }));
    await act(() => loadTask(t.context, id));
    expect(screen.getByTestId('usage.tokens')).toHaveTextContent('13,000 in, 1,000 out, 400 cache');
    expect(screen.getByTestId('usage.cost')).toHaveTextContent('$2.00 (provider, subscription equivalent)');
    expect(screen.getByTestId('usage.cost')).toHaveAttribute('data-basis', 'provider subscription_equivalent');
    expect(screen.getByTestId('usage.context')).toHaveTextContent('25%');
    // the strip's figures equal the consumption summary of the same data (one hub function)
    const summary = SHOWN.total as Record<string, unknown>;
    for (const name of ['input_tokens', 'output_tokens', 'cache_tokens', 'value_micro_usd', 'context_share'])
      expect(TASK_USAGE.usage[name]).toBe(summary[name]);
    // a usage item's frame brings the task's new totals; an older or another task's frame changes nothing
    const frame = (totals: Record<string, unknown>, task = id) => ({
      session: { session_id: 's-main', task_id: task },
      transition: null,
      usage: usage(),
      task_usage: { ...TASK_USAGE.usage, ...totals },
    });
    act(() => frames.session!(t.store, frame({ input_tokens: 14_000, updated_at: '2026-12-02T11:00:00.000Z' })));
    expect(screen.getByTestId('usage.tokens')).toHaveTextContent('14,000 in');
    act(() => frames.session!(t.store, frame({ input_tokens: 1, updated_at: '2026-12-02T10:00:00.000Z' })));
    act(() => frames.session!(t.store, frame({ input_tokens: 2, updated_at: '2026-12-02T12:00:00.000Z' }, 't-other')));
    expect(screen.getByTestId('usage.tokens')).toHaveTextContent('14,000 in');
    // no read of the consumption answer, however many frames come
    expect(t.client.of(`GET /v1/tasks/${id}/consumption`)).toHaveLength(0);
  });

  it("drops the former main session's context share when a new main session is created", async () => {
    const t = await world();
    mount(t, [{ path: '/', element: <UsageStrip orgId={t.org} taskId="t-n" /> }], '/');
    act(() => putTaskTotals(t.store, 't-n', TASK_USAGE.usage));
    expect(screen.getByTestId('usage.context')).toHaveTextContent('25%');
    // the frame that creates the new main session: the same counters (same `updated_at`), no context share yet
    const created = {
      session: { session_id: 's-next', task_id: 't-n' },
      transition: null,
      task_usage: { ...TASK_USAGE.usage, context_share: null },
    };
    act(() => frames.session!(t.store, created));
    expect(screen.getByTestId('usage.context')).toHaveTextContent('unknown');
    expect(screen.getByTestId('usage.tokens')).toHaveTextContent('13,000 in');
  });

  it('says there is no usage yet before the first counter, and when the context is unknown', async () => {
    const t = await world();
    mount(t, [{ path: '/', element: <UsageStrip orgId={t.org} taskId="t-x" /> }], '/', 'de');
    act(() => putTaskTotals(t.store, 't-x', { ...TASK_USAGE.usage, value_bases: [], updated_at: null }));
    expect(screen.getByTestId('usage.none')).toHaveTextContent('Noch kein Modellverbrauch.');
    act(() => putTaskTotals(t.store, 't-x', { ...TASK_USAGE.usage, context_share: null, value_bases: ['list_price'] }));
    expect(screen.getByTestId('usage.context')).toHaveTextContent('unbekannt');
    expect(screen.getByTestId('usage.cost')).toHaveTextContent('Listenpreis');
  });

  it('says the figures could not be read, and keeps figures once shown after a failed re-read', async () => {
    const t = await world();
    mount(t, [{ path: '/', element: <UsageStrip orgId={t.org} taskId="t-y" /> }], '/');
    act(() => setLoad(t.store, 't-y', 'loading'));
    expect(screen.getByTestId('usage.loading')).toBeInTheDocument();
    // the chat's read failed, or brought no totals (a malformed object is not stored)
    act(() => setLoad(t.store, 't-y', 'error', 'unavailable'));
    expect(screen.getByTestId('usage.unreadable')).toHaveTextContent('The model usage could not be read.');
    act(() => setLoad(t.store, 't-y', 'ready'));
    act(() => putTaskTotals(t.store, 't-y', { ...TASK_USAGE.usage, input_tokens: -1 }));
    expect(screen.getByTestId('usage.unreadable')).toBeInTheDocument();
    act(() => putTaskTotals(t.store, 't-y', TASK_USAGE.usage));
    act(() => setLoad(t.store, 't-y', 'error', 'unavailable'));
    expect(screen.getByTestId('usage.tokens')).toHaveTextContent('13,000 in');
    expect(screen.queryByTestId('usage.unreadable')).toBeNull();
  });
});

describe('rotation toast', () => {
  it('shows one plain sentence only when the renewal is blocked, closes by itself or with its button', async () => {
    const t = await world();
    vi.useFakeTimers();
    mount(t, [{ path: '/', element: <CredentialRotationToasts /> }], '/');
    const blocked = { status: 'blocked' as const, kinds: ['mailbox' as const, 'anthropic_api_key' as const] };
    act(() => noteCredentialRotation(t.store, { result: blocked, at: 0 }));
    expect(screen.getByTestId('credential-rotation.item')).toHaveTextContent(
      'Some stored credentials can no longer be opened (Mailbox for the automatic login, Anthropic API key).',
    );
    act(() => vi.advanceTimersByTime(TOAST_MS));
    expect(screen.queryByTestId('credential-rotation.item')).toBeNull();
    act(() => noteCredentialRotation(t.store, { result: blocked, at: 0 }));
    fireEvent.click(screen.getByTestId('credential-rotation.close'));
    expect(screen.queryByTestId('credential-rotation.item')).toBeNull();
  });
});
