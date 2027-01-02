// U-WEB-ui-subscriptions (ADR-1892 section 6f): a subscription whose usage reading the provider refused is a need with
// its cause and since when, never "old", "not measured" or "usable" - the reader's own with its login, one of another
// owner with the same cause and time and that its owner has to log it in, without an action; of both providers,
// from an older hub that names no need of a shared one, and in both languages. "Action needed" counts the reader's own
// alone (the hub's `owner_requests`).
import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Secret } from '../../src/core/crypto/secret';
import { setPhase } from '../../src/core/store/slices/session';
import { KIND } from '../../src/core/credentials/subscriptions';
import { SubscriptionsAllScreen } from '../../src/ui/screens/subscriptions/SubscriptionsAllScreen';
import { SubscriptionsScreen } from '../../src/ui/screens/subscriptions/SubscriptionsScreen';
import { credWorld, storedRecord, SUBSCRIPTION } from '../core/credentials/world';
import { T0 } from '../core/log/world';
import { account as sub, answer, asked, assertServedPair, SUMMARY, variant } from '../core/subscriptions/answer';
import { sealedAddress } from './addresses-world';
import { mount } from './chat-world';

const NOW = T0 + 10 * 60_000;
const H = 3600_000;
const iso = (at: number) => new Date(at).toISOString();
const LIST = 'GET /v1/me/subscriptions';
const id = (n: number) => `0190f000-0000-7000-8000-0000000009${String(n).padStart(2, '0')}`;
const [OWN, PROGRAM, SHARED] = [id(1), id(2), id(3)];
/** The first refusal, and the newest refused reading: both older than what the page marks as old. */
const [SINCE, READ] = [NOW - 5 * H, NOW - 3 * H];
const NEED = { cause: 'unreadable', blocker: 'manual', since: iso(SINCE) };
const REFUSED = { usable: false, binding: null, release: null };

const PAGES = [
  { path: '/subscriptions', element: <SubscriptionsScreen /> },
  { path: '/subscriptions/all', element: <SubscriptionsAllScreen /> },
];

interface Options {
  /** The provider family of the shared one. */
  readonly provider?: string;
  /** The need of the shared one; undefined: an older hub, which names none, nor who has to act, and calls it usable. */
  readonly need?: Record<string, unknown>;
  /** The own one of the second provider does not verify. */
  readonly unverifiable?: boolean;
}

/** An own subscription of each provider and one shared with the organization, each with a refused reading. */
async function refusedWorld({ provider = 'claude', need, unverifiable = false }: Options) {
  const t = await credWorld();
  setPhase(t.store, 'unlocked');
  const reading = { fetched_at: iso(READ), unreadable: true, windows: [] };
  const states = { state: REFUSED, fable_state: REFUSED };
  const address = await sealedAddress(t.store, t.org, SHARED, 'team@example.com');
  const own = {
    id: OWN,
    owner_id: 'x',
    primary: false,
    version: 1,
    epoch: 1,
    created_at: iso(READ),
    updated_at: iso(READ),
    reading: { ...reading, device_id: null },
    need: NEED,
  };
  const shared = {
    id: SHARED,
    provider,
    via: { pool: false, orgs: [t.org] },
    owner_id: t.ada.id,
    address,
    reading,
    ...states,
    ...(need !== undefined && { need }),
  };
  const second = { ...own, id: PROGRAM, provider: 'openai', primary: true };
  t.client.on(LIST, () => ({ subscriptions: [second, own], shared: [shared] }));
  const body = { ...SUBSCRIPTION, name: 'Night', use: { pool: true, orgs: [] } };
  const record = await storedRecord(t, KIND, body, { id: OWN });
  t.client.on(`GET /v1/subscriptions/${OWN}`, () => ({ owner_id: t.me.id, primary: false, record }));
  const login = { token: 'second-token-not-real', kind: 'oauth_login', email: 'second@example.com' };
  const sealing = { id: PROGRAM, ...(unverifiable && { key: Secret.random() }) };
  const other = await storedRecord(t, 'openai_subscription', login, sealing);
  t.client.on(`GET /v1/subscriptions/${PROGRAM}`, () => ({ owner_id: t.me.id, primary: true, record: other }));
  const refused = { measured_at: iso(READ), unreadable: true, state: need === undefined ? 'usable' : 'other' };
  const found = variant(NOW, [
    sub(PROGRAM, { ...refused, provider: 'openai', ...(unverifiable && { verdict: 'unverifiable', state: null }) }),
    sub(OWN, refused),
    sub(SHARED, { ...refused, source: 'shared', provider }),
  ]);
  const asking = [...(unverifiable ? [] : [PROGRAM]), OWN];
  t.client.on(SUMMARY, () => (need === undefined ? answer(NOW, found) : asked(NOW, asking, found)));
  await assertServedPair(t.client);
  return t;
}

const shownKeys = () => screen.queryAllByTestId('subscriptions.account').map((found) => found.dataset.key);
const row = (key: string) => screen.getAllByTestId('subscriptions.account').find((node) => node.dataset.key === key)!;
/** Waits until the list stands with its records opened. */
async function listed(): Promise<void> {
  await screen.findByTestId('subscriptions.all.rows');
  await waitFor(() => expect(screen.queryByTestId('subscriptions.opening')).toBeNull());
}

/** Whatever its owner: its need is its state, nothing says old, not measured or usable, also opened. */
function expectRefused(key: string) {
  const found = row(key);
  expect(found.closest('[data-state]')).toHaveAttribute('data-state', 'needs');
  expect(found).toHaveAttribute('data-status', 'login_needed');
  expect(found).toHaveAttribute('data-usable', 'unknown');
  fireEvent.click(within(found).getByTestId('subscriptions.account.toggle'));
  expect(within(found).getByTestId('subscriptions.account.age')).toHaveAttribute('data-old', 'no');
  for (const name of ['old', 'state', 'free', 'fact.status'])
    expect(within(found).queryByTestId(`subscriptions.account.${name}`)).toBeNull();
  expect(found).not.toHaveTextContent(/\bold\b|\balt\b|not measured|nicht gemessen/);
}

beforeEach(() => vi.useFakeTimers({ now: NOW, toFake: ['Date'] }));
afterEach(() => vi.useRealTimers());

describe('a subscription whose reading the provider refused', () => {
  it.each([
    [
      'en',
      'claude',
      'Login needed – log in now · for 5 hthe provider does not show the quota · this subscription is logged in your own way',
      'Login needed – its owner has to log it in · for 5 hthe provider does not show the quota',
    ],
    [
      'de',
      'openai',
      'Anmeldung nötig – jetzt anmelden · seit 5 hder Anbieter zeigt das Kontingent nicht · dieses Abo meldest du auf deinem eigenen Weg an',
      'Anmeldung nötig – der Inhaber muss es anmelden · seit 5 hder Anbieter zeigt das Kontingent nicht',
    ],
  ] as const)('says its need and since when (%s, the shared one of %s)', async (language, provider, own, shared) => {
    const t = await refusedWorld({ provider, need: NEED });
    mount(t, PAGES, '/subscriptions/all', language);
    await listed();
    expect(new Set(shownKeys())).toEqual(new Set([OWN, PROGRAM, SHARED]));
    // the reader's own of both providers: with the login, on the line and in the menu
    for (const key of [OWN, PROGRAM]) {
      expectRefused(key);
      const found = within(row(key));
      expect(found.getByTestId('subscriptions.need').textContent).toBe(own);
      expect(found.getByTestId('subscriptions.need.action')).toBeVisible();
      expect(found.queryByTestId('subscriptions.need.owner')).toBeNull();
      fireEvent.click(found.getByTestId('subscriptions.row.actions.more'));
      expect(found.getByTestId('subscriptions.row.login')).toBeEnabled();
    }
    // the one of another owner: the same cause and time, and nothing to click but its ID
    expectRefused(SHARED);
    const found = within(row(SHARED));
    expect(found.getByTestId('subscriptions.need').textContent).toBe(shared);
    expect(found.queryByTestId('subscriptions.need.action')).toBeNull();
    fireEvent.click(found.getByTestId('subscriptions.row.actions.more'));
    expect(found.getByTestId('subscriptions.row.copy-id')).toBeEnabled();
    expect(found.queryByTestId('subscriptions.row.login')).toBeNull();
    // "Action needed" counts and lists the reader's own alone
    cleanup();
    mount(t, PAGES, '/subscriptions', language);
    expect(await screen.findByTestId('subscriptions.waiting.link')).toHaveAttribute('data-total', '2');
    cleanup();
    mount(t, PAGES, '/subscriptions/all?waiting=1', language);
    await listed();
    expect(new Set(shownKeys())).toEqual(new Set([OWN, PROGRAM]));
  });

  it.each(['claude', 'openai'])('says it of a shared one of %s from an older hub without it', async (provider) => {
    const t = await refusedWorld({ provider });
    mount(t, PAGES, '/subscriptions/all');
    await listed();
    expectRefused(SHARED);
    // since the refused reading, the only time an older hub names
    expect(within(row(SHARED)).getByTestId('subscriptions.need').textContent).toBe(
      'Login needed – its owner has to log it in · for 3 hthe provider does not show the quota',
    );
    // that hub names nobody who has to act: the statuses do, never the one of another owner
    cleanup();
    mount(t, PAGES, '/subscriptions/all?waiting=1');
    await listed();
    expect(new Set(shownKeys())).toEqual(new Set([OWN, PROGRAM]));
  });

  it.each([
    [
      'human_check',
      'Check needed – its owner has to pass the check',
      'the provider asks for a check for humans, so the platform no longer logs it in by itself',
    ],
    ['mailbox_missing', 'Login needed – its owner has to log it in', 'no mailbox stored for an automatic login'],
    // the platform at work: nobody has to act
    [null, 'Login being renewed', 'the platform logs it in again by itself'],
  ])('says what stops the platform at a shared one (%s)', async (blocker, status, why) => {
    const t = await refusedWorld({ need: { ...NEED, cause: 'token_refused', blocker } });
    mount(t, PAGES, '/subscriptions/all');
    await listed();
    expect(within(row(SHARED)).getByTestId('subscriptions.need').textContent).toBe(
      `${status} · for 5 hthe provider refuses the login · ${why}`,
    );
    expect(within(row(SHARED)).queryByTestId('subscriptions.need.action')).toBeNull();
  });

  it('marks a refused reading as old also not where the subscription does not verify', async () => {
    const t = await refusedWorld({ need: NEED, unverifiable: true });
    mount(t, PAGES, '/subscriptions/all');
    await listed();
    const found = within(row(PROGRAM));
    expect(found.getByTestId('subscriptions.account.none')).toHaveTextContent(/^not verifiable \([a-z_]+\)$/);
    expect(found.queryByTestId('subscriptions.account.old')).toBeNull();
    expect(found.queryByTestId('subscriptions.need')).toBeNull();
  });
});
