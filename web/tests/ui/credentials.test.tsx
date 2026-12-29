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
import { PROFILE_CLAIM } from '../../src/core/credentials/address';
import { HubError } from '../../src/core/net/signedFetch';
import { setConfig } from '../../src/core/store/slices/config';
import { noteCredentialRotation } from '../../src/core/store/slices/credentials';
import { setProfile } from '../../src/core/store/slices/me';
import { noteResponse } from '../../src/core/store/slices/requests';
import { putTasks } from '../../src/core/store/slices/tasks';
import { setLoad } from '../../src/core/store/slices/chat';
import { frames, putTaskTotals, type SessionUsage } from '../../src/core/store/slices/usage';
import { loadTask } from '../../src/core/tasks/send';
import { section as credentialsSection, CredentialsSection } from '../../src/ui/settings/sections/credentials';
import { CredentialList } from '../../src/ui/settings/sections/credentials/CredentialList';
import { SUBSCRIPTION_KINDS, type SubscriptionKind } from '../../src/core/subscriptions/kinds';
import { CLOCK_MS } from '../../src/ui/calm/TimeLabel';
import { section as modelSection, ModelSection } from '../../src/ui/settings/sections/model';
import { CredentialRotationToasts, headerItem, TOAST_MS } from '../../src/ui/shell/header/credentials';
import { REFRESH_MS as SUBSCRIPTIONS_REFRESH_MS } from '../../src/ui/subscriptions/useSubscriptions';
import { UsageSlot } from '../../src/ui/task-tabs/chat/UsageSlot';
import { UsageStrip } from '../../src/ui/task-tabs/chat/usage-strip';
import { taskRow } from '../core/tasks/world';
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

/** What an older device announces that runs the first program's login with its options, but would store it without the
 *  name and the note of the record it replaces; every login needs the address (ADR-1892 section 6e). */
const OLDER_LOGINS = ['subscriptions', 'subscriptions.addresses', 'subscriptions.parallel'];
/** ... and one that keeps them. */
const LOGINS = [...OLDER_LOGINS, 'subscriptions.own_words'];
/** What a device that runs the second program's login alone announces. */
const PROGRAM_ONLY = ['login.program', 'subscriptions.addresses'];
/** ... and one that takes its options and keeps the mailbox of the record it replaces. */
const PROGRAM_KEEPS = [...PROGRAM_ONLY, 'login.program_options'];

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

const part = (value: unknown) => btoa(JSON.stringify(value)).replace(/=+$/, '');

const PROGRAM_LOGIN = {
  // names the address of its account: no login of a subscription is stored without one (ADR-1892 section 6e)
  token: `${part({})}.${part({ [PROFILE_CLAIM]: { email: 'program@example.com' } })}.not-real-0004`,
  refresh_token: 'test-program-refresh-not-real-0005',
  account_id: 'acc-1',
  // never reached: an ended login has another label
  expires_at: '2999-01-01T00:00:00.000Z',
  kind: 'oauth_login',
};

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

describe('Claude subscription', () => {
  it('offers no device whose login program is missing and names the cause (2026-12-07)', async () => {
    const t = await world();
    const d = device(t);
    t.client.on('GET /v1/me/devices', () => ({ devices: [deviceRow(t, ['login.cli_missing'])] }));
    credentialsPage(t);
    fireEvent.click(await screen.findByTestId('claude.connect'));
    const failed = await screen.findByTestId('claude.devices.failed');
    expect(failed).toHaveAttribute('data-code', 'login_cli_missing');
    expect(failed).toHaveTextContent('the login program is missing on the device');
    expect(screen.queryByTestId('claude.start')).toBeNull();
    // an online device that runs no login at all (an older runner): it is not called offline
    t.client.on('GET /v1/me/devices', () => ({ devices: [deviceRow(t, [])] }));
    fireEvent.click(screen.getByTestId('claude.devices.retry'));
    expect(await screen.findByTestId('claude.devices.failed')).toHaveAttribute('data-code', 'device_outdated');
    expect(screen.getByTestId('claude.devices.failed')).toHaveTextContent('needs a newer release of the device');
    // a device that can run it but is offline: no device is online
    t.client.on('GET /v1/me/devices', () => ({ devices: [{ ...deviceRow(t), online: false }] }));
    fireEvent.click(screen.getByTestId('claude.devices.retry'));
    await waitFor(() => expect(screen.getByTestId('claude.devices.failed')).toHaveAttribute('data-code', ''));
    expect(screen.getByTestId('claude.devices.failed')).toHaveTextContent('No execution device is online.');
    // once the program is there, the device is offered and the login goes to it
    t.client.on('GET /v1/me/devices', () => ({ devices: [deviceRow(t)] }));
    fireEvent.click(screen.getByTestId('claude.devices.retry'));
    fireEvent.change(await screen.findByTestId('claude.email'), { target: { value: 'claude@example.com' } });
    fireEvent.click(await screen.findByTestId('claude.start'));
    await screen.findByTestId('claude.waiting');
    expect(d.sent[0]).toMatchObject({ kind: 'claude.login', follows: '' });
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

  it('connects through the relay: link, pasted code as follow-up, e-mail; the token never shows', async () => {
    const t = await world();
    const d = device(t);
    credentialsPage(t);
    fireEvent.click(await screen.findByTestId('claude.connect'));
    expect(await screen.findByTestId('claude.mode.automatic')).toBeDisabled();
    expect(screen.getByTestId('claude.mode')).toHaveTextContent('store a mailbox below first');
    expect(screen.getByTestId('claude.mode.manual')).toBeChecked();
    // the relay's login names no account: nothing starts without its address (ADR-1892 section 6e)
    const start = await screen.findByTestId('claude.start');
    expect(start).toBeDisabled();
    fireEvent.change(screen.getByTestId('claude.email'), { target: { value: 'claude' } });
    expect(start).toBeDisabled();
    fireEvent.change(screen.getByTestId('claude.email'), { target: { value: ' claude@example.com ' } });
    fireEvent.click(start);
    expect(await screen.findByTestId('claude.waiting')).toBeVisible();
    expect(d.sent[0]).toMatchObject({ kind: 'claude.login', follows: '' });
    await d.respond(0, { step: 'authorize', url: 'https://claude.ai/oauth/authorize?code=true' });
    const open = await screen.findByTestId('claude.authorize.open');
    expect(open).toHaveAttribute('href', 'https://claude.ai/oauth/authorize?code=true');
    expect(open).toHaveAttribute('target', '_blank');
    expect(open).toHaveAttribute('rel', 'noopener noreferrer');
    expect(screen.queryByTestId('claude.automation-failed')).toBeNull();
    const send = screen.getByTestId('claude.code.send');
    expect(send).toBeDisabled();
    fireEvent.change(screen.getByTestId('claude.code'), { target: { value: 'x'.repeat(513) } });
    expect(send).toBeDisabled();
    fireEvent.change(screen.getByTestId('claude.code'), { target: { value: ' abc#123 ' } });
    fireEvent.click(send);
    expect(await screen.findByText('Code sent')).toBeVisible();
    expect(screen.getByTestId('claude.code')).toBeDisabled();
    expect(d.sent[1]).toMatchObject({ kind: 'claude.login', follows: d.sent[0]!.id });
    await d.setState(1, 'unreadable');
    expect(await screen.findByTestId('claude.read-failed')).toHaveAttribute('data-code', 'unavailable');
    await d.setState(1, 'delivered');
    t.hub.records.set('claude_subscription', {
      record: (await seed(t, 'claude_subscription', SUBSCRIPTION, { author: t.device }))!,
      version: 1,
      epoch: 1,
      updated_at: '2026-11-21T12:00:00.000Z',
    });
    await d.respond(1, { step: 'done', email: 'claude@example.com' }, true);
    expect(await screen.findByTestId('claude.connected')).toHaveTextContent(
      'The subscription claude@example.com is connected.',
    );
    expect(screen.queryByTestId('claude.flow')).toBeNull();
    expect(await screen.findByTestId('credentials.item.claude_subscription')).toBeVisible();
    noSecrets();
    fireEvent.click(screen.getByTestId('claude.connect'));
    expect(screen.queryByTestId('claude.connected')).toBeNull();
    fireEvent.click(screen.getByTestId('claude.close'));
    expect(screen.queryByTestId('claude.flow')).toBeNull();
  });

  it('runs the automation with progress, falls back to the relay and connects without an e-mail', async () => {
    const t = await world();
    await seed(t, 'mailbox', MAILBOX);
    const d = device(t);
    credentialsPage(t);
    fireEvent.click(await screen.findByTestId('claude.connect'));
    expect(await screen.findByTestId('claude.mode.automatic')).toBeChecked();
    expect(screen.queryByTestId('claude.email')).toBeNull();
    fireEvent.click(screen.getByTestId('claude.mode.manual'));
    expect(screen.getByTestId('claude.email')).toBeVisible();
    fireEvent.click(screen.getByTestId('claude.mode.automatic'));
    fireEvent.click(await screen.findByTestId('claude.start'));
    await screen.findByTestId('claude.waiting');
    await d.respond(0, { step: 'progress', stage: 'magic_link_received' });
    expect(await screen.findByTestId('claude.progress')).toHaveTextContent('The login e-mail arrived');
    await d.respond(0, { step: 'authorize', url: 'https://claude.ai/x', automation: 'failed' });
    expect(await screen.findByTestId('claude.automation-failed')).toHaveTextContent('Automatic login failed');
    fireEvent.change(screen.getByTestId('claude.code'), { target: { value: 'abc' } });
    fireEvent.submit(screen.getByTestId('claude.authorize'));
    await screen.findByText('Code sent');
    await d.respond(1, { step: 'done' }, true);
    expect(await screen.findByTestId('claude.connected')).toHaveTextContent('The subscription is connected.');
  });

  it('reports failures of the device, of sending the code and of the start, and tries again', async () => {
    const t = await world();
    const d = device(t);
    credentialsPage(t);
    fireEvent.click(await screen.findByTestId('claude.connect'));
    fireEvent.change(await screen.findByTestId('claude.email'), { target: { value: 'claude@example.com' } });
    fireEvent.click(await screen.findByTestId('claude.start'));
    await screen.findByTestId('claude.waiting');
    await d.respond(0, { step: 'authorize', url: 'https://claude.ai/x' });
    d.refuse(new HubError('rate_limited', 429));
    fireEvent.change(await screen.findByTestId('claude.code'), { target: { value: 'abc' } });
    fireEvent.click(screen.getByTestId('claude.code.send'));
    expect(await screen.findByTestId('claude.code.failed')).toHaveAttribute('data-code', 'rate_limited');
    d.refuse(null);
    fireEvent.click(screen.getByTestId('claude.code.send'));
    await screen.findByText('Code sent');
    expect(screen.queryByTestId('claude.code.failed')).toBeNull();
    await d.respond(1, { step: 'failed', code: 'code_invalid' }, true);
    expect(await screen.findByTestId('claude.failed')).toHaveTextContent('The code was not accepted.');
    fireEvent.click(screen.getByTestId('claude.retry'));
    d.refuse(new HubError('device_not_assigned', 403));
    fireEvent.click(await screen.findByTestId('claude.start'));
    expect(await screen.findByTestId('claude.failed')).toHaveAttribute('data-code', 'device_not_assigned');
    expect(screen.queryByTestId('claude.starting')).toBeNull();
    d.refuse(null);
    fireEvent.click(screen.getByTestId('claude.retry'));
    fireEvent.click(await screen.findByTestId('claude.start'));
    expect(screen.getByTestId('claude.starting')).toBeVisible();
    await screen.findByTestId('claude.waiting');
    await d.setState(2, 'failed');
    expect(await screen.findByTestId('claude.failed')).toHaveAttribute('data-code', 'request_failed');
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
  // the device runs the second program's login as well (`login.program`)
  t.client.on('GET /v1/me/devices', () => ({ devices: [deviceRow(t, [...LOGINS, ...PROGRAM_KEEPS])] }));
  setConfig(t.store, { models: {}, defaults: {}, features: { multi_agent: multiAgent } } as unknown as PlatformConfig);
  return t;
}

describe('the second agent program’s login on a device', () => {
  it('sends program.login to the chosen device, shows the address and the code, then lists the stored login', async () => {
    const t = await programWorld();
    const d = device(t);
    credentialsPage(t);
    const connect = await screen.findByTestId('openai-login.connect');
    expect(connect).toHaveTextContent(/^Connect subscription$/);
    fireEvent.click(connect);
    fireEvent.click(await screen.findByTestId('openai-login.start'));
    expect(await screen.findByTestId('openai-login.waiting')).toBeVisible();
    expect(d.sent[0]).toMatchObject({ kind: 'program.login', follows: '' });
    await d.respond(0, { step: 'authorize', url: 'https://auth.example.com/codex/device', user_code: 'ABCD-1234' });
    const open = await screen.findByTestId('openai-login.open');
    expect(open).toHaveAttribute('href', 'https://auth.example.com/codex/device');
    expect(open).toHaveAttribute('target', '_blank');
    expect(open).toHaveAttribute('rel', 'noopener noreferrer');
    expect(screen.getByTestId('openai-login.code')).toHaveTextContent('ABCD-1234');
    // who stores the login is behind the (i) beside the step
    fireEvent.click(screen.getByTestId('openai-login.info'));
    expect(screen.getByTestId('openai-login.info.text')).toHaveTextContent('It never reaches this page.');
    fireEvent.click(screen.getByTestId('openai-login.info.close'));
    // a read that fails says so and keeps the address
    await d.setState(0, 'unreadable');
    expect(await screen.findByTestId('openai-login.read-failed')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.getByTestId('openai-login.open')).toBeVisible();
    await d.setState(0, 'delivered');
    // the device stored the record under CK itself and answers `done`: the list reads it again
    await seed(t, 'openai_subscription', PROGRAM_LOGIN, { author: t.device });
    await d.respond(0, { step: 'done' }, true);
    expect(await screen.findByTestId('openai-login.done')).toBeVisible();
    expect(await screen.findByTestId('credentials.item.openai_subscription')).toBeVisible();
    expect(screen.queryByTestId('openai-login.read-failed')).toBeNull();
    expect(document.body.innerHTML).not.toContain(PROGRAM_LOGIN.token);
    expect(document.body.innerHTML).not.toContain(PROGRAM_LOGIN.refresh_token);
    fireEvent.click(screen.getByTestId('openai-login.close'));
    expect(screen.queryByTestId('openai-login')).toBeNull();
    expect(screen.getByTestId('openai-login.connect')).toHaveTextContent(/^Connect again$/);
  });

  it('runs by itself with the stored mailbox, as the first program’s login does', async () => {
    const t = await programWorld();
    const d = device(t);
    credentialsPage(t);
    fireEvent.click(await screen.findByTestId('openai-login.connect'));
    await screen.findByTestId('openai-login.start');
    // without a stored mailbox the automatic mode is shown and cannot be chosen
    expect(screen.getByTestId('openai-login.mode.manual')).toBeChecked();
    expect(screen.getByTestId('openai-login.mode.automatic')).toBeDisabled();
    cleanup();
    await seed(t, 'mailbox', MAILBOX);
    credentialsPage(t);
    // the list of the first visit is shown until the new one, which names the mailbox, is read
    await screen.findByTestId('credentials.item.mailbox');
    fireEvent.click(await screen.findByTestId('openai-login.connect'));
    fireEvent.click(await screen.findByTestId('openai-login.start'));
    await screen.findByTestId('openai-login.waiting');
    expect(await d.opened(0)).toEqual({ kind: 'openai_subscription', mode: 'automatic', extended: true });
    await d.respond(0, { step: 'progress', stage: 'mail_code_received' });
    expect(await screen.findByTestId('openai-login.progress')).toHaveAttribute('data-stage', 'mail_code_received');
    const url = 'https://auth.example.com/codex/device';
    await d.respond(0, { step: 'authorize', url, automation: 'failed', reason: 'device_code_off' });
    expect(await screen.findByTestId('openai-login.automation-reason')).toHaveTextContent('security settings');
    expect(screen.getByTestId('openai-login.open')).toHaveAttribute('href', url);
  });

  it.each([true, false])('counts the mailbox of its own record for the automatic login (%s)', async (own) => {
    const t = await programWorld();
    await seed(t, 'openai_subscription', { ...PROGRAM_LOGIN, ...(own && { mailbox: MAILBOX }) });
    // a device that would store the login without a mailbox the record holds, or gets meanwhile, is not offered
    t.client.on('GET /v1/me/devices', () => ({ devices: [deviceRow(t, PROGRAM_ONLY)] }));
    credentialsPage(t);
    await screen.findByTestId('credentials.item.openai_subscription');
    fireEvent.click(screen.getByTestId('openai-login.connect'));
    const failed = await screen.findByTestId('openai-login.devices.failed');
    expect(failed).toHaveAttribute('data-code', 'device_outdated');
    t.client.on('GET /v1/me/devices', () => ({ devices: [deviceRow(t, PROGRAM_KEEPS)] }));
    fireEvent.click(screen.getByTestId('openai-login.devices.retry'));
    const automatic = await screen.findByTestId('openai-login.mode.automatic');
    if (own) expect(automatic).toBeEnabled();
    else expect(automatic).toBeDisabled();
  });

  it.each([
    [true, 'own account'],
    [false, 'the account you want to add'],
  ])('names the way after a login the device did not store (stored: %s)', async (held, words) => {
    const t = await programWorld();
    const d = device(t);
    if (held) await seed(t, 'openai_subscription', PROGRAM_LOGIN);
    credentialsPage(t);
    if (held) await screen.findByTestId('credentials.item.openai_subscription');
    fireEvent.click(await screen.findByTestId('openai-login.connect'));
    fireEvent.click(await screen.findByTestId('openai-login.start'));
    await screen.findByTestId('openai-login.waiting');
    await d.respond(0, { step: 'failed', code: 'token_invalid' }, true);
    expect(await screen.findByTestId('openai-login.failed')).toHaveTextContent(words);
  });

  it('shows an address without a code, the failures of the device, of the start and of the hub, and tries again', async () => {
    const t = await programWorld();
    const d = device(t);
    credentialsPage(t);
    fireEvent.click(await screen.findByTestId('openai-login.connect'));
    fireEvent.click(await screen.findByTestId('openai-login.start'));
    await screen.findByTestId('openai-login.waiting');
    await d.respond(0, { step: 'authorize', url: 'https://auth.example.com/codex/device' });
    expect(await screen.findByTestId('openai-login.open')).toBeVisible();
    expect(screen.queryByTestId('openai-login.code')).toBeNull();
    await d.respond(0, { step: 'failed', code: 'login_cli_failed' }, true);
    expect(await screen.findByTestId('openai-login.failed')).toHaveAttribute('data-code', 'login_cli_failed');
    expect(screen.queryByTestId('openai-login.open')).toBeNull();
    fireEvent.click(screen.getByTestId('openai-login.retry'));
    d.refuse(new HubError('device_not_assigned', 403));
    fireEvent.click(await screen.findByTestId('openai-login.start'));
    expect(await screen.findByTestId('openai-login.failed')).toHaveAttribute('data-code', 'device_not_assigned');
    expect(screen.queryByTestId('openai-login.starting')).toBeNull();
    d.refuse(null);
    fireEvent.click(screen.getByTestId('openai-login.retry'));
    fireEvent.click(await screen.findByTestId('openai-login.start'));
    expect(screen.getByTestId('openai-login.starting')).toBeVisible();
    await screen.findByTestId('openai-login.waiting');
    expect(d.sent[1]).toMatchObject({ kind: 'program.login', follows: '' });
    await d.setState(1, 'expired');
    expect(await screen.findByTestId('openai-login.failed')).toHaveAttribute('data-code', 'timeout');
  });

  it('offers no device that cannot run this login, and nothing while multi_agent is off', async () => {
    const t = await programWorld();
    const d = device(t);
    // the device runs the first program's login only (no `login.program`): it is no choice, and the cause is named
    t.client.on('GET /v1/me/devices', () => ({ devices: [deviceRow(t, LOGINS)] }));
    credentialsPage(t);
    fireEvent.click(await screen.findByTestId('openai-login.connect'));
    const failed = await screen.findByTestId('openai-login.devices.failed');
    expect(failed).toHaveAttribute('data-code', 'device_outdated');
    expect(failed).toHaveTextContent('needs a newer release of the device');
    expect(screen.queryByTestId('openai-login.start')).toBeNull();
    // nor is a device whose runner would store the login without its address (ADR-1892 section 6e)
    t.client.on('GET /v1/me/devices', () => ({ devices: [deviceRow(t, ['subscriptions', 'login.program'])] }));
    fireEvent.click(screen.getByTestId('openai-login.devices.retry'));
    expect(await screen.findByTestId('openai-login.devices.failed')).toHaveAttribute('data-code', 'device_outdated');
    expect(screen.queryByTestId('openai-login.start')).toBeNull();
    // a device that runs it but is offline: no device is online
    t.client.on('GET /v1/me/devices', () => ({ devices: [{ ...deviceRow(t, PROGRAM_KEEPS), online: false }] }));
    fireEvent.click(screen.getByTestId('openai-login.devices.retry'));
    await waitFor(() => expect(screen.getByTestId('openai-login.devices.failed')).toHaveAttribute('data-code', ''));
    // once it is online it is offered, and the login goes to it
    t.client.on('GET /v1/me/devices', () => ({ devices: [deviceRow(t, PROGRAM_KEEPS)] }));
    fireEvent.click(screen.getByTestId('openai-login.devices.retry'));
    expect(await screen.findByTestId('openai-login.start')).toBeVisible();
    expect(d.sent).toEqual([]);
    cleanup();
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
