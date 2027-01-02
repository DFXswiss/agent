// The second agent program's credentials in the section "Credentials" (the owner decision of 2026-12-14, ADR-1027):
// its API key and its subscription login are records under the user's `CK` in the same list and flow as the first
// program's - sealed in the browser (`core/crypto/credential.ts`), stored with `PUT /v1/me/credentials/{kind}`, listed
// with version and "Delete", never shown again - and offered only while the hub has `multi_agent` on.
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { PlatformConfig } from '../../src/core/config/check';
import {
  longTokenBody,
  openRecord,
  ownKeys,
  programSubscriptionBody,
  validBody,
} from '../../src/core/credentials/records';
import { PROFILE_CLAIM } from '../../src/core/credentials/address';
import { HubError } from '../../src/core/net/signedFetch';
import { setConfig } from '../../src/core/store/slices/config';
import { CredentialsSection } from '../../src/ui/settings/sections/credentials';
import { credWorld, type CredWorld, seed } from '../core/credentials/world';
import { ownedEntry } from './addresses-world';
import { mount } from './chat-world';

const KEY = 'test-program-key-not-real-0002';
const EMAIL = 'program@example.com';
const part = (value: unknown) => btoa(JSON.stringify(value)).replace(/=+$/, '');
/** A login's token that names the address of its account, and one that names none. */
const TOKEN = `${part({})}.${part({ [PROFILE_CLAIM]: { email: EMAIL } })}.x`;
const NAMELESS = 'test-program-login-not-real-0003';
/** Far ahead: the page compares it with the real clock, so a near date would expire. */
const EXPIRY = '2099-12-31T12:00:00.000Z';
const KINDS = ['openai_api_key', 'openai_subscription'] as const;

/** The world's hub with the routes of the second program's records, as it has them for every other kind. */
async function programWorld(): Promise<CredWorld> {
  const t = await credWorld();
  for (const kind of KINDS) {
    t.client.on(`GET /v1/me/credentials/${kind}`, () => {
      const found = t.hub.records.get(kind);
      if (found === undefined) throw new HubError('not_found', 404);
      return { record: found.record };
    });
    t.client.on(`PUT /v1/me/credentials/${kind}`, (body) => t.hub.put(kind, body as never));
    t.client.on(`DELETE /v1/me/credentials/${kind}`, () => {
      if (!t.hub.records.delete(kind)) throw new HubError('not_found', 404);
      return {};
    });
  }
  return t;
}

/** The section of the user; `stored` is the body of the login their hub holds already. */
async function shown(
  multiAgent = true,
  stored: Record<string, unknown> | null = null,
  locale: 'en' | 'de' = 'en',
): Promise<CredWorld> {
  const t = await programWorld();
  if (stored !== null) await seed(t, 'openai_subscription', stored);
  t.client.on('GET /v1/me/devices', () => ({ devices: [] }));
  t.client.on('GET /v1/me/model-credentials', () => ({ credentials: [], executors: [] }));
  setConfig(t.store, { models: {}, defaults: {}, features: { multi_agent: multiAgent } } as unknown as PlatformConfig);
  mount(t, [{ path: '/settings', element: <CredentialsSection /> }], '/settings', locale);
  await screen.findByTestId('credentials.section');
  return t;
}

/** The body the hub stores for `kind`, opened with the user's `CK` as any device holding it would. */
async function opened(t: CredWorld, kind: (typeof KINDS)[number] | 'claude_subscription'): Promise<unknown> {
  const stored = t.hub.records.get(kind);
  expect(stored).toBeDefined();
  const keys = await ownKeys(t.context, t.me.id, t.me.identity);
  return (await openRecord(t.context, kind, stored!.record, keys)).body;
}

function noSecrets() {
  for (const secret of [KEY, TOKEN]) expect(document.body.innerHTML).not.toContain(secret);
}

describe('the second agent program’s API key', () => {
  it('is sealed under CK, stored, listed with the first program’s records and never shown again', async () => {
    const t = await shown();
    const input = await screen.findByTestId('openai-api-key.input');
    expect(input).toHaveAttribute('type', 'password');
    const save = screen.getByTestId('openai-api-key.save');
    expect(save).toBeDisabled();
    fireEvent.change(input, { target: { value: 'has space' } });
    expect(save).toBeDisabled();
    fireEvent.change(input, { target: { value: ` ${KEY} ` } });
    fireEvent.click(save);
    expect(await screen.findByTestId('openai-api-key.saved')).toBeVisible();
    expect(input).toHaveValue('');
    // the hub holds ciphertext only; the user's CK opens it (every device that holds CK does the same)
    expect(JSON.stringify(t.hub.records.get('openai_api_key'))).not.toContain(KEY);
    expect(await opened(t, 'openai_api_key')).toEqual({ key: KEY });
    // the same list as the first program's records, with version and "Delete"
    const item = await screen.findByTestId('credentials.item.openai_api_key');
    expect(item).toHaveTextContent('OpenAI API key');
    expect(screen.getByTestId('credentials.item.openai_api_key.delete')).toBeVisible();
    // no check of the second program's key on a device yet (its provisioning comes with the devices)
    expect(screen.queryByTestId('openai-api-key.check')).toBeNull();
    t.client.on('PUT /v1/me/credentials/openai_api_key', () => {
      throw new HubError('forbidden', 403);
    });
    fireEvent.change(input, { target: { value: 'test-program-key-another' } });
    fireEvent.click(save);
    expect(await screen.findByTestId('openai-api-key.failed')).toHaveAttribute('data-code', 'forbidden');
    noSecrets();
  });
});

describe('the second agent program’s subscription login', () => {
  it('stores the token with its expiry under CK and lists only the expiry', async () => {
    const t = await shown();
    const input = await screen.findByTestId('openai-subscription.input');
    expect(input).toHaveAttribute('type', 'password');
    const save = screen.getByTestId('openai-subscription.save');
    expect(save).toBeDisabled();
    fireEvent.change(input, { target: { value: TOKEN } });
    fireEvent.change(screen.getByTestId('openai-subscription.expires'), { target: { value: 'tomorrow' } });
    expect(save).toBeDisabled(); // an expiry out of form
    fireEvent.change(screen.getByTestId('openai-subscription.expires'), { target: { value: EXPIRY } });
    expect(save).toBeEnabled();
    fireEvent.click(save);
    expect(await screen.findByTestId('openai-subscription.saved')).toBeVisible();
    expect(input).toHaveValue('');
    expect(JSON.stringify(t.hub.records.get('openai_subscription'))).not.toContain(TOKEN);
    expect(await opened(t, 'openai_subscription')).toEqual({ token: TOKEN, email: EMAIL, expires_at: EXPIRY });
    const expiry = await screen.findByTestId('credentials.item.openai_subscription.expiry');
    expect(expiry).toHaveAttribute('data-expired', 'false');
    noSecrets();
  });

  it.each([
    ['en', /names no address of its account/],
    ['de', /Adresse/],
  ] as const)('takes no token without an address and says why, with no field for one (%s)', async (locale, why) => {
    const t = await shown(true, null, locale);
    const input = await screen.findByTestId('openai-subscription.input');
    const save = screen.getByTestId('openai-subscription.save');
    expect(screen.queryByTestId('openai-subscription.email')).toBeNull();
    expect(screen.queryByTestId('openai-subscription.unnamed')).toBeNull(); // nothing is entered yet
    fireEvent.change(input, { target: { value: NAMELESS } });
    expect(save).toBeDisabled();
    expect(screen.getByTestId('openai-subscription.unnamed')).toHaveTextContent(why);
    expect(input).toHaveAccessibleDescription(why);
    fireEvent.submit(input.closest('form')!);
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(t.hub.records.has('openai_subscription')).toBe(false);
    fireEvent.change(input, { target: { value: TOKEN } });
    expect(save).toBeEnabled();
    expect(screen.queryByTestId('openai-subscription.unnamed')).toBeNull();
  });

  it('keeps the name and the note of the stored login when a new token replaces it', async () => {
    const words = { name: 'Seat', note: 'for reviews' };
    const login = {
      token: 'test-program-login-before',
      refresh_token: 'test-program-refresh',
      kind: 'oauth_login',
      account_id: 'account-before',
      expires_at: EXPIRY,
    };
    const t = await shown(true, { ...login, ...words, email: 'seat@example.com' });
    const use = { pool: false, orgs: [t.me.id] }; // whom the login served without one, said from now on
    const save = async (token: string) => {
      fireEvent.change(await screen.findByTestId('openai-subscription.input'), { target: { value: token } });
      fireEvent.click(screen.getByTestId('openai-subscription.save'));
      expect(await screen.findByTestId('openai-subscription.saved')).toBeVisible();
    };
    await save(TOKEN);
    // the login before goes as a whole, and with it its address: the new token names its own
    expect(await opened(t, 'openai_subscription')).toEqual({ ...words, use, token: TOKEN, email: EMAIL });
    expect(t.hub.records.get('openai_subscription')!.version).toBe(2);
    noSecrets();
  });

  it('replaces a stored login that does not open', async () => {
    const t = await shown();
    const record = await seed(t, 'openai_subscription', { token: 'test-program-login-before', name: 'Seat' });
    t.hub.records.set('openai_subscription', {
      ...t.hub.records.get('openai_subscription')!,
      record: { ...record, ct: 'AAAA' },
    });
    fireEvent.change(await screen.findByTestId('openai-subscription.input'), { target: { value: TOKEN } });
    fireEvent.click(screen.getByTestId('openai-subscription.save'));
    expect(await screen.findByTestId('openai-subscription.saved')).toBeVisible();
    expect(await opened(t, 'openai_subscription')).toEqual({ token: TOKEN, email: EMAIL });
  });

  it('keeps the token and shows the reason when the hub refuses the save', async () => {
    const t = await shown();
    let puts = 0;
    t.client.on('PUT /v1/me/credentials/openai_subscription', () => {
      puts += 1;
      throw new HubError('forbidden', 403);
    });
    const input = await screen.findByTestId('openai-subscription.input');
    fireEvent.change(input, { target: { value: TOKEN } });
    fireEvent.click(screen.getByTestId('openai-subscription.save'));
    const failed = await screen.findByTestId('openai-subscription.failed');
    expect(failed).toHaveAttribute('role', 'alert');
    expect(failed).toHaveAttribute('data-code', 'forbidden');
    expect(puts).toBe(1);
    // nothing was stored, the field keeps the token for another try, and no "saved" is shown
    expect(t.hub.records.has('openai_subscription')).toBe(false);
    expect(input).toHaveValue(TOKEN);
    expect(screen.queryByTestId('openai-subscription.saved')).toBeNull();
    expect(screen.getByTestId('openai-subscription.save')).toBeEnabled();
  });

  it.each([
    ['en', 'logged in elsewhere. Nothing was changed'],
    ['de', 'anderswo neu angemeldet. Es wurde nichts geändert'],
  ] as const)('replaces no login stored since the page read that there is none (%s)', async (locale, words) => {
    const t = await shown(true, null, locale);
    let puts = 0;
    t.client.on('PUT /v1/me/credentials/openai_subscription', async () => {
      puts += 1;
      await seed(t, 'openai_subscription', { token: 'test-program-login-other', email: 'other@example.com' });
      throw new HubError('version_conflict', 409);
    });
    fireEvent.change(await screen.findByTestId('openai-subscription.input'), { target: { value: TOKEN } });
    fireEvent.click(screen.getByTestId('openai-subscription.save'));
    const failed = await screen.findByTestId('openai-subscription.failed');
    expect(failed).toHaveAttribute('data-code', 'subscription_replaced');
    expect(failed).toHaveTextContent(words);
    expect(puts).toBe(1);
    expect(await opened(t, 'openai_subscription')).toMatchObject({ email: 'other@example.com' });
  });

  it('sends nothing when the form is submitted with a body out of form', async () => {
    const t = await shown();
    let puts = 0;
    t.client.on('PUT /v1/me/credentials/openai_subscription', () => {
      puts += 1;
      return {};
    });
    const input = await screen.findByTestId('openai-subscription.input');
    fireEvent.change(input, { target: { value: 'has space' } });
    // the button is disabled, but a submit of the form (Enter in a field) reaches `save` all the same
    expect(screen.getByTestId('openai-subscription.save')).toBeDisabled();
    fireEvent.submit(input.closest('form')!);
    fireEvent.change(input, { target: { value: TOKEN } });
    fireEvent.change(screen.getByTestId('openai-subscription.expires'), { target: { value: '2026-12-31' } });
    fireEvent.submit(input.closest('form')!);
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(puts).toBe(0);
    expect(t.hub.records.has('openai_subscription')).toBe(false);
    expect(screen.queryByTestId('openai-subscription.saved')).toBeNull();
    expect(screen.queryByTestId('openai-subscription.failed')).toBeNull();
    expect(input).toHaveValue(TOKEN);
  });

  it('lists a login stored without expiry with no expiry element, by the address the hub holds for it', async () => {
    const t = await programWorld();
    const { header } = await seed(t, 'openai_subscription', { token: NAMELESS });
    const { id } = header as { id: string };
    const held = await ownedEntry(t.me.id, t.credKey, id, 'stored@example.com', { kind: 'openai_subscription' });
    t.client.on('GET /v1/me/subscriptions', () => ({ subscriptions: [], own_addresses: [held] }));
    t.client.on('GET /v1/me/devices', () => ({ devices: [] }));
    setConfig(t.store, { models: {}, defaults: {}, features: { multi_agent: false } } as unknown as PlatformConfig);
    mount(t, [{ path: '/settings', element: <CredentialsSection /> }], '/settings');
    const item = await screen.findByTestId('credentials.item.openai_subscription');
    expect(item).toBeVisible();
    expect(screen.getByTestId('credentials.item.openai_subscription.delete')).toBeVisible();
    expect(screen.queryByTestId('credentials.item.openai_subscription.expiry')).toBeNull();
    expect(item.querySelector('[role="alert"]')).toBeNull();
    // named like every subscription: by its provider, with the account - here the address the hub holds sealed for the
    // owner, since the record names none (ADR-1892 section 6e)
    expect(item).toHaveTextContent('ChatGPT subscription');
    expect(item).toHaveTextContent('stored@example.com');
    expect(document.body.innerHTML).not.toContain(NAMELESS);
  });

  it('marks an expired login and deletes it like every record', async () => {
    const t = await programWorld();
    await seed(t, 'openai_subscription', {
      token: TOKEN,
      expires_at: '2020-01-01T00:00:00.000Z',
      email: 'own@example.com',
    });
    t.client.on('GET /v1/me/devices', () => ({ devices: [] }));
    setConfig(t.store, { models: {}, defaults: {}, features: { multi_agent: false } } as unknown as PlatformConfig);
    mount(t, [{ path: '/settings', element: <CredentialsSection /> }], '/settings');
    const expiry = await screen.findByTestId('credentials.item.openai_subscription.expiry');
    expect(expiry).toHaveAttribute('data-expired', 'true');
    // the address the token names goes before the one kept in the record (`programEmail`)
    const item = screen.getByTestId('credentials.item.openai_subscription');
    expect(item).toHaveTextContent(EMAIL);
    expect(item).not.toHaveTextContent('own@example.com');
    fireEvent.click(screen.getByTestId('credentials.item.openai_subscription.delete'));
    fireEvent.click(await screen.findByTestId('credentials.delete.confirm'));
    await screen.findByTestId('credentials.empty');
    expect(t.hub.records.has('openai_subscription')).toBe(false);
    noSecrets();
  });
});

describe('a token of the first provider entered by hand', () => {
  const LONG = 'test-long-token-not-real-0004';

  it('is stored with the address of its account, which it does not name itself', async () => {
    const t = await shown();
    const input = await screen.findByTestId('claude-subscription.input');
    const address = screen.getByTestId('claude-subscription.email');
    const save = screen.getByTestId('claude-subscription.save');
    expect(input).toHaveAttribute('type', 'password');
    expect(address).toBeRequired();
    // it has no known expiry, so none is asked for
    expect(screen.queryByTestId('claude-subscription.expires')).toBeNull();
    fireEvent.change(input, { target: { value: LONG } });
    expect(save).toBeDisabled();
    fireEvent.submit(input.closest('form')!);
    fireEvent.change(address, { target: { value: 'no address' } });
    expect(save).toBeDisabled();
    fireEvent.change(address, { target: { value: ` ${EMAIL} ` } });
    fireEvent.click(save);
    expect(await screen.findByTestId('claude-subscription.saved')).toBeVisible();
    expect([input, address].map((field) => (field as HTMLInputElement).value)).toEqual(['', '']);
    expect(await opened(t, 'claude_subscription')).toEqual({ token: LONG, email: EMAIL, kind: 'setup_token' });
    expect(t.client.of('PUT /v1/me/credentials/claude_subscription')).toHaveLength(1);
    expect(document.body.innerHTML).not.toContain(LONG);
  });

  it.each([
    ['en', /does not name its account/],
    ['de', /nennt sein Konto nicht/],
  ] as const)('says behind the (i) why the address is asked for (%s)', async (locale, why) => {
    await shown(true, null, locale);
    fireEvent.click(await screen.findByTestId('claude-subscription.email.info'));
    expect(await screen.findByText(why)).toBeVisible();
  });

  it('is offered whatever the switch of the second provider says', async () => {
    await shown(false);
    expect(screen.getByTestId('claude-subscription')).toBeVisible();
  });

  it('makes a body of the contract only', () => {
    expect(longTokenBody(` ${LONG} `, ` ${EMAIL} `)).toEqual({ token: LONG, email: EMAIL, kind: 'setup_token' });
    for (const [token, email] of [
      [LONG, ''],
      [LONG, 'no'],
      ['', EMAIL],
      ['has space', EMAIL],
    ] as const)
      expect(longTokenBody(token, email)).toBeNull();
  });
});

describe.each([
  { provider: 'claude', kind: 'claude_subscription', token: 'test-long-token-not-real-0005' },
  { provider: 'openai', kind: 'openai_subscription', token: TOKEN },
] as const)('the use a token of $provider entered by hand keeps', ({ provider, kind, token }) => {
  const at = (part: string) => `${provider}-subscription.${part}`;
  const PUT = `PUT /v1/me/credentials/${kind}`;
  const login = { token: 'test-login-before', email: EMAIL, ...(provider === 'claude' && { kind: 'setup_token' }) };
  const keptUse = (t: CredWorld, own: boolean) => ({ pool: false, orgs: own ? [t.me.id] : [] });

  /** The section of a user whose hub holds `login` with `kept` beside it. */
  async function page(kept: (t: CredWorld) => object, locale: 'en' | 'de' = 'en'): Promise<CredWorld> {
    const t = await programWorld();
    await seed(t, kind, { ...login, ...kept(t) });
    t.client.on('GET /v1/me/devices', () => ({ devices: [] }));
    t.client.on('GET /v1/me/model-credentials', () => ({ credentials: [], executors: [] }));
    setConfig(t.store, { models: {}, defaults: {}, features: { multi_agent: true } } as unknown as PlatformConfig);
    mount(t, [{ path: '/settings', element: <CredentialsSection /> }], '/settings', locale);
    fireEvent.change(await screen.findByTestId(at('input')), { target: { value: token } });
    const email = screen.queryByTestId(at('email')); // only where the token names no address
    if (email !== null) fireEvent.change(email, { target: { value: EMAIL } });
    return t;
  }

  async function save(): Promise<void> {
    fireEvent.click(screen.getByTestId(at('save')));
    expect(await screen.findByTestId(at('saved'))).toBeVisible();
  }

  /** What the page says of a saved token whose record serves the own sessions (`own`) or not. */
  function says(own: boolean): void {
    const notice = screen.queryByTestId(at('choose-use'));
    if (own) expect(notice).toBeNull();
    else expect(notice).toHaveTextContent('Your own sessions do not use this subscription yet');
  }

  /** Whether the stored record serves the own sessions, as the list of the credentials says it. */
  async function serves(t: CredWorld): Promise<boolean> {
    const keys = await ownKeys(t.context, t.me.id, t.me.identity);
    return !('ownSessions' in (await openRecord(t.context, kind, t.hub.records.get(kind)!.record, keys)).summary);
  }

  it.each([
    { state: 'names nobody', kept: () => ({ use: { pool: false, orgs: [] } }) },
    { state: 'names the pool', kept: () => ({ use: { pool: true, orgs: [] } }) },
    { state: 'names the own sessions', kept: (t: CredWorld) => ({ use: keptUse(t, true) }) },
    { state: 'is missing beside a name', kept: () => ({ name: 'Mine' }) },
    { state: 'is missing', kept: () => ({}) },
  ])('says whom the login served before, and the page says it too, when it $state', async ({ kept }) => {
    const t = await page(kept);
    const [before, words] = [await serves(t), kept(t)];
    // nothing is said before a token is saved
    expect(screen.queryByTestId(at('choose-use'))).toBeNull();
    await save();
    expect(screen.queryByTestId(at('replaced'))).toBeNull(); // the login before did not renew itself
    // a name without a use that serves nobody stays so: a move to an organization then names that one
    const said = 'name' in words && before ? { use: keptUse(t, true) } : {};
    expect(await opened(t, kind)).toMatchObject({ ...words, ...said, token });
    expect('use' in ((await opened(t, kind)) as object)).toBe('use' in { ...words, ...said });
    expect(await serves(t)).toBe(before);
    says(before);
    expect(document.body.innerHTML).not.toContain(token);
  });

  it('is to be chosen again in German as well', async () => {
    await page((t) => ({ use: keptUse(t, false) }), 'de');
    await save();
    expect(screen.getByTestId(at('choose-use'))).toHaveTextContent('Deine eigenen Sitzungen');
  });

  it.each([
    ['en', 'The token replaced a login that renewed itself. This subscription no longer renews itself.'],
    ['de', 'Das Token hat einen Login ersetzt, der sich selbst erneuerte. Dieses Abo erneuert sich nicht mehr selbst.'],
  ] as const)('stands beside the notice that a login that renewed itself is gone (%s)', async (locale, words) => {
    const full = { kind: 'oauth_login', refresh_token: 'test-refresh-before' };
    const t = await page((world) => ({ ...full, use: keptUse(world, false) }), locale);
    expect(screen.queryByTestId(at('replaced'))).toBeNull();
    await save();
    expect(screen.getByTestId(at('replaced'))).toHaveTextContent(words);
    expect(screen.getByTestId(at('replaced'))).toHaveAttribute('role', 'status');
    expect(screen.getByTestId(at('choose-use'))).toBeVisible();
    expect(await opened(t, kind)).not.toHaveProperty('refresh_token');
    // the next token replaces this one, which never renewed itself
    fireEvent.change(screen.getByTestId(at('input')), { target: { value: token } });
    const email = screen.queryByTestId(at('email'));
    if (email !== null) fireEvent.change(email, { target: { value: EMAIL } });
    fireEvent.click(screen.getByTestId(at('save')));
    await waitFor(() => expect(t.hub.records.get(kind)!.version).toBe(3));
    expect(await screen.findByTestId(at('saved'))).toBeVisible();
    expect(screen.queryByTestId(at('replaced'))).toBeNull();
  });

  it.each([true, false])('is said of the saved token when the records cannot be read again (own: %s)', async (own) => {
    const t = await page((world) => ({ use: keptUse(world, own) }));
    let fail = false;
    t.client.on(PUT, (body) => {
      fail = true;
      return t.hub.put(kind, body as never);
    });
    t.client.on('GET /v1/me/credentials', () => {
      if (fail) throw new HubError('unavailable', 503);
      return t.hub.list();
    });
    await save();
    expect(await screen.findByTestId('credentials.refresh-failed')).toBeVisible();
    expect(screen.getByTestId(at('saved'))).toBeVisible();
    says(own);
  });

  it.each([true, false])('is said of the saved token when another login replaces it at once (own: %s)', async (own) => {
    const t = await page((world) => ({ use: keptUse(world, own) }));
    t.client.on(PUT, async (body) => {
      const answer = t.hub.put(kind, body as never);
      const other = { ...login, token: 'test-login-other', email: 'other@example.com', use: keptUse(t, !own) };
      await seed(t, kind, other, { version: 3 });
      return answer;
    });
    await save();
    await waitFor(() => expect(screen.getByTestId(`credentials.item.${kind}`)).toHaveTextContent('other@example.com'));
    says(own);
  });

  it.each([true, false])('is the one of the last attempt after a conflict (own: %s)', async (own) => {
    const t = await page((world) => ({ use: keptUse(world, !own) }));
    let puts = 0;
    t.client.on(PUT, async (body) => {
      puts += 1;
      if (puts > 1) return t.hub.put(kind, body as never);
      // the owner chose another use since the page read the login
      await seed(t, kind, { ...login, use: keptUse(t, own) }, { version: 2 });
      throw new HubError('version_conflict', 409);
    });
    await save();
    expect(puts).toBe(2);
    expect(await opened(t, kind)).toMatchObject({ token, use: keptUse(t, own) });
    says(own);
  });
});

describe('the parts of the second program', () => {
  it('are offered only while the hub has multi_agent on', async () => {
    await shown(false);
    expect(screen.queryByTestId('openai-api-key')).toBeNull();
    expect(screen.queryByTestId('openai-subscription')).toBeNull();
    // the first program's key is there whatever the switch says
    expect(screen.getByTestId('api-key')).toBeVisible();
  });

  it('builds the body of the contract only', () => {
    expect(programSubscriptionBody(` ${TOKEN} `, '')).toEqual({ token: TOKEN, email: EMAIL });
    expect(programSubscriptionBody(TOKEN, ` ${EXPIRY} `)).toEqual({
      token: TOKEN,
      email: EMAIL,
      expires_at: EXPIRY,
    });
    // a token that names no address of its account makes no body
    expect(programSubscriptionBody(NAMELESS, '')).toBeNull();
    expect(programSubscriptionBody('has space', '')).toBeNull();
    expect(programSubscriptionBody(TOKEN, '2026-12-31')).toBeNull();
    expect(programSubscriptionBody('', '')).toBeNull();
    // the program's device-code login of a device and its record after a refused renewal open in the browser too
    const login = { token: TOKEN, refresh_token: 'r', account_id: 'acc-1', expires_at: EXPIRY, kind: 'oauth_login' };
    expect(validBody('openai_subscription', login)).toBe(true);
    const rest = { account_id: 'acc-1', expires_at: EXPIRY, kind: 'oauth_login' };
    expect(validBody('openai_subscription', { ...rest, relogin: 'renewal_refused' })).toBe(true);
    expect(validBody('openai_subscription', rest)).toBe(false);
    expect(validBody('openai_subscription', { ...login, kind: 'setup_token' })).toBe(false);
    expect(validBody('openai_subscription', { ...login, account_id: 'a b' })).toBe(false);
  });
});
