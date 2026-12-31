// GitHub identities in jsdom (ADR-078, KM-35): the own accounts in the settings (primary badge, make primary,
// reconnect, disconnect a further account, add one with a signing key), the company accounts screen (members read,
// admins see how to register a GitHub App, ADR-681 – no connection of a token –, remove and set the default,
// `peer_outdated` with device names), the workgroup default, the identity of a new task and of a task, and the
// attribution of operations.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { useState } from 'react';
import { describe, expect, it } from 'vitest';
import { releaseGithub } from '../../src/core/github/release';
import { bodyJson } from '../../src/core/encoding/json';
import { sealResponse } from '../../src/core/crypto/request';
import { loadIdentities } from '../../src/core/github/identities';
import { HubError } from '../../src/core/net/signedFetch';
import { putEvents } from '../../src/core/store/slices/events';
import { type OperationRow, putOperations } from '../../src/core/store/slices/operations';
import { setLog } from '../../src/core/store/slices/orgs';
import { noteResponse } from '../../src/core/store/slices/requests';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { Composer } from '../../src/ui/composer/Composer';
import { SETUP_GUIDE } from '../../src/ui/screens/github-accounts/CompanyAccountsScreen';
import { routes as companyRoutes } from '../../src/ui/screens/github-accounts/routes';
import { nav } from '../../src/ui/screens/github-accounts/nav';
import { TaskScreen } from '../../src/ui/screens/task/TaskScreen';
import { routes as wgRoutes } from '../../src/ui/screens/wg-settings/routes';
import { GithubSection } from '../../src/ui/settings/sections/github';
import { GithubAccounts } from '../../src/ui/settings/sections/github/Accounts';
import { AccountsScreen } from '../../src/ui/settings/sections/github/AccountsScreen';
import { signCert } from '../../src/core/crypto/agent';
import type { LogFields } from '../../src/core/log/entries';
import { actor, type Actor, TS } from '../core/log/world';
import { taskRow } from '../core/tasks/world';
import type { CredWorld } from '../core/credentials/world';
import { BODY, company, COMPANY, type IdentityHub, own, OWN, SECOND, sealed, world } from '../core/github/identity-hub';
import { explained } from './explained';
import { MAIN, mount, TASK } from './chat-world';
import { labelDevice } from './device-labels';

type World = { t: CredWorld; hub: IdentityHub };

async function setup(options: { member?: boolean; private?: boolean } = {}): Promise<World> {
  const w = await world(options);
  const { t } = w;
  t.client.on('GET /v1/me/devices', () => ({
    devices: [{ device_id: t.device.id, kind: 'org', org_id: t.org, wg_ids: [t.wg], online: true, last_seen_at: null }],
  }));
  t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
  return w;
}

/** Company record `id` written by an agent the user then revoked, `fine` by its other agent (§9.14, ADR-432). */
async function replacedAuthor(t: CredWorld, hub: IdentityHub, id: string, fine?: string): Promise<void> {
  const [bot, newer] = [await actor(`company bot ${id}`), await actor(`company bot 2 ${id}`)];
  const add = async (agent: Actor, gen: number): Promise<LogFields> => {
    const pub = agent.identity.public();
    const cert = await signCert(t.me.identity.sig.privateKey, { agent: agent.id, pub, user: t.me.id, gen });
    return { type: 'agent_add', subject: agent.id, user: t.me.id, pub, gen, cert, alongside: true };
  };
  t.world.add(bot, newer);
  await t.world.batch(t.me, [await add(bot, 1)]);
  await t.world.batch(t.me, [await add(newer, 2)]);
  // the user revokes bot explicitly; a new pairing supersedes nobody (ADR-432 section 4)
  await t.world.batch(t.me, [{ type: 'remove', subject: bot.id }]);
  act(() => setLog(t.store, t.org, t.world.log!));
  company(hub, id, { record: { header: { author: bot.id } } });
  if (fine !== undefined) company(hub, fine, { record: { header: { author: newer.id } } });
}

/** Serves the request the flow posts, with responses sealed by the device. */
function deviceAnswers(t: CredWorld) {
  const state = { id: '', bodies: [] as { body: unknown; final: boolean }[], posted: [] as unknown[] };
  t.client.on('POST /v1/device-requests', (body) => {
    state.posted.push(body);
    state.bodies = [];
    state.id = (body as { envelope: { header: { id: string } } }).envelope.header.id;
    t.client.on(`GET /v1/device-requests/${state.id}`, async () => {
      const responses = [];
      for (const [index, item] of state.bodies.entries()) {
        const header = {
          v: 1,
          id: `0190f000-0000-7000-8000-00000000f1${index}0`,
          user: t.me.id,
          device: t.device.id,
          kind: 'github.connect',
          in_reply_to: state.id,
          seq: index + 1,
          final: item.final,
          ts: new Date(t.clock.now).toISOString(),
          enc_alg: 'HPKE-X25519-A256GCM',
        };
        const envelope = await sealResponse(
          header,
          t.me.identity.kemPublic(),
          bodyJson(item.body),
          t.device.identity.sig.privateKey,
        );
        responses.push({ seq: index + 1, envelope, created_at: header.ts });
      }
      return {
        request_id: state.id,
        kind: 'github.connect',
        device_id: t.device.id,
        state: 'delivered',
        created_at: TS,
        expires_at: '2026-11-21T12:15:00.000Z',
        responses,
      };
    });
    return { request_id: state.id, state: 'pending' };
  });
  const respond = async (body: unknown, final = true) => {
    state.bodies.push({ body, final });
    await act(async () => noteResponse(t.store, state.id, state.bodies.length));
  };
  return { state, respond };
}

const settings = (t: CredWorld, at = '/settings') =>
  mount(
    t,
    [
      { path: '/settings', element: <GithubSection /> },
      { path: '/settings/connections/github', element: <AccountsScreen /> },
    ],
    at,
  );

const many = (count: number, id = 'd') =>
  Array.from({ length: count }, (_, n) => `0190f000-0000-7000-8000-00000000${id}0${String(n).padStart(2, '0')}`);

/** Opens the row menu of a company account (its actions stand there), unless it is open. */
function menu(row: HTMLElement): HTMLElement {
  const more = within(row).getByTestId('company-github.menu.more');
  if (more.getAttribute('aria-expanded') !== 'true') fireEvent.click(more);
  return row;
}

describe('own accounts in the settings', () => {
  it('lists the accounts with the primary badge and details, makes one primary and removes a further one', async () => {
    const { t, hub } = await setup();
    const key = { alg: 'ssh-ed25519', seed: `${'A'.repeat(42)}w`, public: `ssh-ed25519 ${'A'.repeat(68)}` };
    own(hub, OWN, await sealed(t), { primary: true });
    own(
      hub,
      SECOND,
      await sealed(t, {
        id: SECOND,
        body: { ...BODY, token: 'ghp_transferred', login: 'octo-two', name: 'Octo Two', signing_key: key },
      }),
    );
    t.client.on(`PUT /v1/github-identities/${SECOND}/primary`, () => ({}));
    let deletes = 0;
    t.client.request = (
      (original) =>
      async (method: string, target: string, options: { body?: unknown } = {}) => {
        if (method === 'DELETE' && target === `/v1/github-identities/${SECOND}`) {
          deletes += 1;
          if (deletes === 1) throw new HubError('unavailable', 503);
          hub.records.delete(SECOND);
          return {};
        }
        return original(method, target, options);
      }
    )(t.client.request);
    settings(t);
    const items = await screen.findAllByTestId('github.accounts.item');
    expect(items.map((item) => within(item).getByTestId('github.accounts.login').textContent)).toEqual([
      'octo-cat',
      'octo-two (Octo Two)',
    ]);
    expect(within(items[0]!).getByTestId('github.accounts.primary')).toHaveTextContent('Primary');
    expect(within(items[0]!).queryByTestId('github.accounts.remove')).toBeNull();
    expect(within(items[1]!).getByTestId('github.accounts.signing')).toHaveAttribute('data-signing', 'true');
    expect(within(items[0]!).getByTestId('github.accounts.scopes')).toHaveTextContent('repo');
    fireEvent.click(within(items[1]!).getByTestId('github.accounts.make-primary'));
    await waitFor(() => expect(t.client.of(`PUT /v1/github-identities/${SECOND}/primary`)).toHaveLength(1));
    fireEvent.click(within(screen.getAllByTestId('github.accounts.item')[1]!).getByTestId('github.accounts.remove'));
    const dialog = screen.getByTestId('github.accounts.remove.dialog');
    expect(dialog).toHaveTextContent('stays valid at GitHub');
    fireEvent.click(within(dialog).getByTestId('github.accounts.remove.cancel'));
    fireEvent.click(within(screen.getAllByTestId('github.accounts.item')[1]!).getByTestId('github.accounts.remove'));
    fireEvent.click(screen.getByTestId('github.accounts.remove.confirm'));
    expect(await screen.findByTestId('github.accounts.remove.failed')).toHaveTextContent('Service unavailable');
    fireEvent.click(screen.getByTestId('github.accounts.remove.confirm'));
    await waitFor(() => expect(screen.getAllByTestId('github.accounts.item')).toHaveLength(1));
  });

  it('reads only the page shown after a change, never every account', async () => {
    const { t, hub } = await setup();
    own(hub, OWN, await sealed(t), { primary: true });
    own(hub, SECOND, await sealed(t, { id: SECOND, body: { ...BODY, login: 'octo-two' } }));
    t.client.on(`PUT /v1/github-identities/${SECOND}/primary`, () => ({}));
    settings(t);
    await screen.findAllByTestId('github.accounts.item');
    const lists = () => t.client.of('GET /v1/me/github-identities').map(({ target }) => target);
    const read = lists().length;
    fireEvent.click(screen.getByTestId('github.accounts.make-primary'));
    await waitFor(() => expect(lists().length).toBeGreaterThan(read));
    expect(t.store.getState().githubIdentities).toMatchObject({ status: 'unknown', changes: 1 });
    // each one the first ten of the person's own accounts, never another bound
    const shown = `/v1/me/github-identities?owner=${t.me.id}&limit=10`;
    expect(new Set(lists().slice(read))).toEqual(new Set([shown]));
  });

  it('keeps a sign-in opened while "make primary" of another account runs, with its draft', async () => {
    const { t, hub } = await setup();
    own(hub, OWN, await sealed(t), { primary: true });
    own(hub, SECOND, await sealed(t, { id: SECOND, body: { ...BODY, login: 'octo-two' } }));
    let done!: (value: unknown) => void;
    t.client.on(`PUT /v1/github-identities/${SECOND}/primary`, () => new Promise((resolve) => (done = resolve)));
    settings(t);
    const items = await screen.findAllByTestId('github.accounts.item');
    fireEvent.click(within(items[1]!).getByTestId('github.accounts.make-primary'));
    await waitFor(() => expect(done).toBeDefined());
    fireEvent.click(within(screen.getAllByTestId('github.accounts.item')[0]!).getByTestId('github.accounts.reconnect'));
    fireEvent.click(screen.getByTestId('github.accounts.reconnect-panel.token'));
    const input = await screen.findByTestId('github.token.input');
    fireEvent.change(input, { target: { value: 'draft' } });
    await act(async () => done({}));
    await waitFor(() => expect(t.store.getState().githubIdentities.changes).toBe(1));
    expect(screen.getByTestId('github.token.input')).toBe(input);
    expect(input).toHaveValue('draft');
  });

  it('names the release that could not follow the primary mark (ADR-636)', async () => {
    const { t, hub } = await setup();
    const primary = await sealed(t, { body: { ...BODY, use: { wgs: [t.wg] } } });
    own(hub, OWN, primary, { primary: true });
    own(hub, SECOND, await sealed(t, { id: SECOND, body: { ...BODY, login: 'octo-two' } }));
    let stored: unknown = primary;
    const puts: unknown[] = [];
    t.client.on('GET /v1/me/credentials/github', () => ({ record: stored }));
    t.client.on('PUT /v1/me/credentials/github', (body) => {
      puts.push(body);
      if (puts.length > 1) throw new HubError('forbidden', 403); // the release given to the new primary record
      stored = (body as { record: unknown }).record;
      return { version: 2 };
    });
    t.client.on(`PUT /v1/github-identities/${SECOND}/primary`, () => ({}));
    settings(t);
    const items = await screen.findAllByTestId('github.accounts.item');
    fireEvent.click(within(items[1]!).getByTestId('github.accounts.make-primary'));
    expect(await screen.findByTestId('github.accounts.release-not-moved')).toHaveTextContent(
      'the connection acts in no',
    );
    // each workgroup to release it to again, by its name
    expect(screen.getByTestId(`github.accounts.release-not-moved.${t.wg}`).textContent).not.toBe('');
    expect(t.client.of(`PUT /v1/github-identities/${SECOND}/primary`)).toHaveLength(1);
    expect(screen.queryByTestId('github.accounts.failed')).toBeNull();
  });

  it('names the release that could not be given back after a refused promotion (ADR-636)', async () => {
    const { t, hub } = await setup();
    const primary = await sealed(t, { body: { ...BODY, use: { wgs: [t.wg] } } });
    own(hub, OWN, primary, { primary: true });
    own(hub, SECOND, await sealed(t, { id: SECOND, body: { ...BODY, login: 'octo-two' } }));
    let stored: unknown = primary;
    const puts: unknown[] = [];
    t.client.on('GET /v1/me/credentials/github', () => ({ record: stored }));
    t.client.on('PUT /v1/me/credentials/github', (body) => {
      puts.push(body);
      if (puts.length > 1) throw new HubError('forbidden', 403); // the give-back
      stored = (body as { record: unknown }).record;
      return { version: 2 };
    });
    t.client.on(`PUT /v1/github-identities/${SECOND}/primary`, () => {
      throw new HubError('forbidden', 403);
    });
    const { router } = settings(t);
    const items = await screen.findAllByTestId('github.accounts.item');
    fireEvent.click(within(items[1]!).getByTestId('github.accounts.make-primary'));
    const alert = await screen.findByTestId('github.accounts.release-not-moved');
    expect(alert).toHaveAttribute('data-promoted', 'false');
    expect(alert).toHaveTextContent('did not become primary');
    expect(screen.getByTestId(`github.accounts.release-not-moved.${t.wg}`).textContent).not.toBe('');
    // the page of every workgroup to release it to again says the same, and names each with its organization
    await act(async () => router.navigate('/settings/connections/github?list=release-again'));
    expect(await screen.findByTestId('github.release-again.intro')).toHaveTextContent('did not become primary');
    const waiting = screen.getByTestId('github.release-again.item');
    expect(waiting).toHaveAttribute('data-wg', t.wg);
    expect(waiting).toHaveTextContent(`${t.wg.slice(0, 8)} (${t.org.slice(0, 8)})`);
  });

  it.each(['a release that did not follow', 'a refusal', 'a change'])(
    'keeps nothing of "make primary" that ends after a sign-out: %s',
    async (end) => {
      const { t, hub } = await setup();
      const primary = await sealed(t, { body: { ...BODY, use: { wgs: [t.wg] } } });
      own(hub, OWN, primary, { primary: true });
      own(hub, SECOND, await sealed(t, { id: SECOND, body: { ...BODY, login: 'octo-two' } }));
      let stored: unknown = primary;
      let puts = 0;
      let settle!: () => void;
      const held = new Promise<void>((resolve) => (settle = resolve));
      t.client.on('GET /v1/me/credentials/github', () => ({ record: stored }));
      t.client.on('PUT /v1/me/credentials/github', async (body) => {
        puts += 1;
        stored = (body as { record: unknown }).record;
        if (puts === 1) return { version: 2 };
        // the release given to the new primary record, or given back
        await held;
        if (end === 'a release that did not follow') throw new HubError('forbidden', 403);
        return { version: 3 };
      });
      t.client.on(`PUT /v1/github-identities/${SECOND}/primary`, () => {
        if (end === 'a refusal') throw new HubError('forbidden', 403);
        return {};
      });
      settings(t);
      const items = await screen.findAllByTestId('github.accounts.item');
      fireEvent.click(within(items[1]!).getByTestId('github.accounts.make-primary'));
      await waitFor(() => expect(puts).toBe(2));
      act(() => t.store.reset());
      await act(async () => {
        settle();
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
      expect(t.store.getState().githubIdentities).toMatchObject({ notMoved: null, changes: 0 });
      expect(screen.queryByTestId('github.accounts.failed')).toBeNull();
    },
  );

  it("lists only the user's own accounts, never a company account of the organization", async () => {
    const { t, hub } = await setup();
    own(hub, OWN, await sealed(t), { primary: true });
    company(hub, COMPANY);
    settings(t);
    const items = await screen.findAllByTestId('github.accounts.item');
    expect(items.map((item) => item.dataset.identity)).toEqual([OWN]);
    expect(items[0]).toHaveAttribute('data-status', 'verified');
  });

  it('says a minted token is revoked, shows unverifiable accounts and a failed change', async () => {
    const { t, hub } = await setup();
    own(hub, OWN, await sealed(t, { body: { ...BODY, token: 'ghu_minted' } }));
    own(hub, SECOND, await sealed(t, { id: SECOND, epoch: 2 }));
    own(hub, COMPANY, await sealed(t, { id: COMPANY, body: { ...BODY, scopes: [] } }));
    let lists = 0;
    t.client.on('GET /v1/me/credentials', () => {
      lists += 1;
      if (lists > 1) throw new HubError('unavailable', 503);
      return { credentials: [] };
    });
    t.client.on(`PUT /v1/github-identities/${COMPANY}/primary`, () => ({}));
    t.client.on(`PUT /v1/github-identities/${OWN}/primary`, () => {
      throw new HubError('forbidden', 403);
    });
    settings(t);
    const items = await screen.findAllByTestId('github.accounts.item');
    expect(items[1]).toHaveAttribute('data-status', 'unverifiable');
    // not verifiable, with the error catalog's text of its code (ADR-082 section 9.14)
    expect(within(items[1]!).getByTestId('github.accounts.login')).toHaveTextContent('An account – not verifiable (');
    const why = within(items[1]!).getByTestId('github.accounts.unverifiable');
    const code = why.getAttribute('data-code')!;
    expect(code).not.toBe('');
    expect(within(items[1]!).getByTestId('github.accounts.login')).toHaveTextContent(`(${code})`);
    expect(why.textContent!.length).toBeGreaterThan(0);
    expect(within(items[0]!).queryByTestId('github.accounts.unverifiable')).toBeNull();
    expect(within(items[1]!).queryByTestId('github.accounts.make-primary')).toBeNull();
    fireEvent.click(within(items[0]!).getByTestId('github.accounts.make-primary'));
    expect(await screen.findByTestId('github.accounts.failed')).toBeVisible();
    expect(within(items[2]!).getByTestId('github.accounts.scopes')).toHaveTextContent('those of the GitHub App');
    fireEvent.click(within(items[0]!).getByTestId('github.accounts.remove'));
    expect(screen.getByTestId('github.accounts.remove.dialog')).toHaveTextContent('revokes it there');
    fireEvent.keyDown(screen.getByTestId('github.accounts.remove.dialog'), { key: 'Escape' });
    expect(screen.queryByTestId('github.accounts.remove.dialog')).toBeNull();
    // a change reloads the identities and the primary connection (whose failure the section does not show here)
    fireEvent.click(within(items[2]!).getByTestId('github.accounts.make-primary'));
    await waitFor(() => expect(lists).toBe(2));
    expect(screen.queryByTestId('github.load-failed')).toBeNull();
  });

  it('adds another account with a signing key and reconnects a listed one', async () => {
    const { t, hub } = await setup();
    own(hub, OWN, await sealed(t), { primary: true });
    const answers = deviceAnswers(t);
    settings(t);
    fireEvent.click(await screen.findByTestId('github.accounts.add'));
    const panel = screen.getByTestId('github.accounts.add-panel');
    fireEvent.click(within(panel).getByTestId('github.accounts.add-panel.close'));
    fireEvent.click(screen.getByTestId('github.accounts.add'));
    // who can use the key stays on the page; what the key does stands behind the (i)
    expect(screen.getByTestId('github.accounts.add-panel')).toHaveTextContent('can use the key');
    fireEvent.click(screen.getByTestId('github.accounts.add-panel.signing.info'));
    expect(screen.getByTestId('github.accounts.add-panel.signing.info.text')).toHaveTextContent(
      'signs commits with it',
    );
    fireEvent.click(screen.getByTestId('github.accounts.add-panel.signing.info.close'));
    fireEvent.click(screen.getByTestId('github.accounts.add-panel.signing'));
    fireEvent.click(screen.getByTestId('github.accounts.add-panel.device-flow'));
    fireEvent.click(await screen.findByTestId('github.start'));
    await waitFor(() => expect(answers.state.posted).toHaveLength(1));
    own(hub, SECOND, await sealed(t, { id: SECOND, body: { ...BODY, login: 'octo-two' } }));
    await answers.respond({ step: 'done', login: 'octo-two', identity_id: SECOND, signing: 'scope_missing' });
    await waitFor(() => expect(screen.getAllByTestId('github.accounts.item')).toHaveLength(2));
    fireEvent.click(within(screen.getAllByTestId('github.accounts.item')[0]!).getByTestId('github.accounts.reconnect'));
    const reconnect = screen.getByTestId('github.accounts.reconnect-panel');
    fireEvent.click(within(reconnect).getByTestId('github.accounts.reconnect-panel.token'));
    expect(await screen.findByTestId('github.token.input')).toBeVisible();
    fireEvent.click(screen.getByTestId('github.flow.close'));
    expect(screen.queryByTestId('github.flow')).toBeNull();
  });

  it('shows the signing outcome of a connection', async () => {
    const { t, hub } = await setup();
    own(hub, OWN, await sealed(t), { primary: true });
    const answers = deviceAnswers(t);
    settings(t);
    fireEvent.click(await screen.findByTestId('github.accounts.reconnect'));
    fireEvent.click(screen.getByTestId('github.accounts.reconnect-panel.device-flow'));
    fireEvent.click(await screen.findByTestId('github.start'));
    await waitFor(() => expect(answers.state.posted).toHaveLength(1));
    // an answer whose flow stays mounted: a done with a signing outcome renders it before the reload
    await answers.respond({ step: 'done', login: 'octo-cat', signing: 'registered' });
    await waitFor(() => expect(t.client.of('GET /v1/me/github-identities').length).toBeGreaterThan(1));
  });

  it('reports a failed load and loads again; shows nothing without any account', async () => {
    const { t, hub } = await setup();
    let fail = true;
    t.client.on('GET /v1/me/github-identities', () => {
      if (fail) throw new HubError('unavailable', 503);
      return hub.list();
    });
    settings(t);
    expect(await screen.findByTestId('github.accounts.load-failed')).toBeVisible();
    fail = false;
    fireEvent.click(screen.getByTestId('github.accounts.reload'));
    await waitFor(() => expect(screen.queryByTestId('github.accounts.load-failed')).toBeNull());
    expect(screen.queryByTestId('github.accounts')).toBeNull();
  });

  it('shows ten accounts and leads to the page of all of them, with a search and the same actions', async () => {
    const { t, hub } = await setup();
    const ids = many(12);
    for (const [n, id] of ids.entries())
      own(hub, id, await sealed(t, { id, body: { ...BODY, login: `octo-${String(n).padStart(2, '0')}` } }), {
        primary: n === 0,
      });
    const { router } = settings(t);
    await waitFor(() => expect(screen.getAllByTestId('github.accounts.item')).toHaveLength(10));
    // the hub is asked for ten of the user's own, and says how many there are
    expect(t.client.of('GET /v1/me/github-identities').map(({ target }) => target)).toContain(
      `/v1/me/github-identities?owner=${t.me.id}&limit=10`,
    );
    expect(screen.getByTestId('github.accounts.overview.show-all')).toHaveTextContent('Show all 12');
    fireEvent.click(screen.getByTestId('github.accounts.overview.show-all'));
    await waitFor(() => expect(router.state.location.pathname).toBe('/settings/connections/github'));
    await waitFor(() => expect(screen.getAllByTestId('github.accounts.item')).toHaveLength(12));
    expect(screen.queryByTestId('github.accounts.add')).toBeNull(); // an account is added in the section
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: 'octo-11' } });
    await waitFor(() => expect(screen.getAllByTestId('github.accounts.item')).toHaveLength(1));
    fireEvent.click(screen.getByTestId('github.accounts.remove'));
    expect(screen.getByTestId('github.accounts.remove.dialog')).toHaveTextContent('octo-11');
  });

  it('shows as many accounts as the hub lets a person have, all of one answer', async () => {
    const { t, hub } = await setup();
    const ids = many(20);
    for (const [n, id] of ids.entries())
      own(hub, id, await sealed(t, { id, body: { ...BODY, login: `octo-${String(n).padStart(2, '0')}` } }));
    settings(t, '/settings/connections/github');
    await waitFor(() => expect(screen.getAllByTestId('github.accounts.item')).toHaveLength(20));
    expect(screen.getAllByTestId('github.accounts.item').map((item) => item.dataset.identity)).toEqual(ids);
    // a page holds more than the 20 accounts, so the search and the order cover them all and none is read later
    const reads = t.client.of('GET /v1/me/github-identities').map(({ target }) => target);
    expect(reads).toContain(`/v1/me/github-identities?owner=${t.me.id}&limit=25`);
    expect(reads.filter((target) => target.includes('before='))).toEqual([]);
  });

  it('keeps the account being connected again among the ten when a later read moves it behind them', async () => {
    const { t, hub } = await setup();
    const ids = many(12);
    for (const [n, id] of ids.entries())
      own(hub, id, await sealed(t, { id, body: { ...BODY, login: `octo-${String(n).padStart(2, '0')}` } }), {
        primary: n === 0,
      });
    function Section() {
      const [changes, setChanges] = useState(0);
      return (
        <>
          <button data-testid="change" onClick={() => setChanges((count) => count + 1)} />
          <GithubAccounts primaryConnected changes={changes} />
        </>
      );
    }
    mount(t, [{ path: '/settings', element: <Section /> }], '/settings');
    const shown = () => screen.getAllByTestId('github.accounts.item').map((item) => item.dataset.identity);
    await waitFor(() => expect(shown()).toEqual(ids.slice(0, 10)));
    fireEvent.click(within(screen.getAllByTestId('github.accounts.item')[4]!).getByTestId('github.accounts.reconnect'));
    fireEvent.click(screen.getByTestId('github.accounts.reconnect-panel.token'));
    const input = await screen.findByTestId('github.token.input');
    fireEvent.change(input, { target: { value: 'draft' } });
    // the account goes to the end of the hub's list, behind the ten the section reads
    const moved = hub.records.get(ids[4]!)!;
    hub.records.delete(ids[4]!);
    hub.records.set(ids[4]!, moved);
    fireEvent.click(screen.getByTestId('change'));
    const others = ids.filter((id) => id !== ids[4]);
    await waitFor(() => expect(shown()).toEqual([...others.slice(0, 9), ids[4]]));
    // the same field with its draft: the sign-in was never unmounted
    expect(screen.getByTestId('github.token.input')).toBe(input);
    expect(input).toHaveValue('draft');
    fireEvent.click(screen.getByTestId('github.flow.close'));
    expect(shown()).toEqual(others.slice(0, 10));
  });

  it('keeps the accounts on their page when a later read fails, and says when there is none', async () => {
    const { t, hub } = await setup();
    own(hub, OWN, await sealed(t), { primary: true });
    own(hub, SECOND, await sealed(t, { id: SECOND, body: { ...BODY, login: 'octo-two' } }));
    let fail = false;
    const list = () => {
      if (fail) throw new HubError('unavailable', 503);
      return hub.list();
    };
    t.client.on('GET /v1/me/github-identities', list);
    t.client.on(`PUT /v1/github-identities/${SECOND}/primary`, () => ({}));
    settings(t, '/settings/connections/github');
    await waitFor(() => expect(screen.getAllByTestId('github.accounts.item')).toHaveLength(2));
    fail = true;
    fireEvent.click(screen.getByTestId('github.accounts.make-primary'));
    expect(await screen.findByTestId('github.accounts.load-failed')).toBeVisible();
    expect(screen.getAllByTestId('github.accounts.item')).toHaveLength(2);
    fail = false;
    hub.records.clear();
    fireEvent.click(screen.getByTestId('github.accounts.reload'));
    expect(await screen.findByTestId('github.accounts.all.empty')).toBeVisible();
    expect(screen.queryByTestId('github.accounts.load-failed')).toBeNull();
  });

  it('names ten workgroups whose release did not follow and leads to all of them until it is given again', async () => {
    const { t, hub } = await setup();
    const wgs = many(12, 'c');
    const primary = await sealed(t, { body: { ...BODY, use: { wgs } } });
    own(hub, OWN, primary, { primary: true });
    own(hub, SECOND, await sealed(t, { id: SECOND, body: { ...BODY, login: 'octo-two' } }));
    let stored: unknown = primary;
    let puts = 0;
    t.client.on('GET /v1/me/credentials/github', () => ({ record: stored }));
    t.client.on('PUT /v1/me/credentials/github', (body) => {
      puts += 1;
      if (puts > 1) throw new HubError('forbidden', 403);
      stored = (body as { record: unknown }).record;
      return { version: 2 };
    });
    t.client.on(`PUT /v1/github-identities/${SECOND}/primary`, () => ({}));
    const { router } = settings(t);
    const items = await screen.findAllByTestId('github.accounts.item');
    fireEvent.click(within(items[1]!).getByTestId('github.accounts.make-primary'));
    await screen.findByTestId('github.accounts.release-not-moved');
    const named = () => wgs.filter((wg) => screen.queryByTestId(`github.accounts.release-not-moved.${wg}`) !== null);
    expect(named()).toHaveLength(10);
    const all = screen.getByTestId('github.accounts.release-not-moved.overview.show-all');
    expect(all).toHaveTextContent('Show all 12');
    fireEvent.click(all);
    const rows = await screen.findAllByTestId('github.release-again.item');
    expect(rows.map((row) => row.dataset.wg).sort()).toEqual([...wgs].sort());
    expect(within(screen.getByTestId('github.release-again.sort')).getAllByRole('option')).toHaveLength(2);
    // back on the settings the notice still stands, until the release is saved
    await act(() => router.navigate('/settings'));
    expect(await screen.findByTestId('github.accounts.release-not-moved')).toBeVisible();
    t.client.on('PUT /v1/me/credentials/github', () => ({ version: 3 }));
    await act(() => releaseGithub(t.context, []));
    expect(screen.queryByTestId('github.accounts.release-not-moved')).toBeNull();
    await act(() => router.navigate('/settings/connections/github?list=release-again'));
    expect(await screen.findByTestId('github.release-again.empty')).toBeVisible();
  });

  it('sets no state of a view that closed before its load ended', async () => {
    const { t } = await setup();
    let release!: () => void;
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    let asked = 0;
    t.client.on('GET /v1/me/github-identities', async () => {
      asked += 1;
      await held;
      throw new HubError('unavailable', 503);
    });
    const { router } = settings(t);
    await waitFor(() => expect(asked).toBeGreaterThan(0));
    await act(async () => {
      await router.navigate('/elsewhere');
    });
    expect(screen.getByTestId('elsewhere')).toBeVisible();
    // the load of the closed view fails only now: nothing of the view is set or shown again
    await act(async () => {
      release();
      await held;
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(screen.queryByTestId('github.accounts.load-failed')).toBeNull();
    expect(screen.getByTestId('elsewhere')).toBeVisible();
  });
});

const companyPage = (t: CredWorld) => mount(t, companyRoutes as never, `/o/${t.org}/github`);
const everyAccount = (t: CredWorld) => mount(t, companyRoutes as never, `/o/${t.org}/github/all`);

describe('company accounts', () => {
  it('is in the navigation and shows members the accounts without controls', async () => {
    expect(nav).toEqual([
      {
        id: 'github',
        order: 63,
        to: '/o/:org/github',
        also: ['/o/:org/github/all'],
        labelKey: 'githubnav.nav',
        category: 'org',
      },
    ]);
    const { t, hub } = await setup({ member: true });
    company(hub, COMPANY);
    hub.defaults = [{ scope: 'org', scope_id: t.org, identity_id: COMPANY, set_by: t.ada.id, set_at: TS }];
    companyPage(t);
    const item = await screen.findByTestId('company-github.item');
    expect(within(item).getByTestId('company-github.label')).toHaveTextContent(
      'Company account of the organization · connected',
    );
    expect(within(item).getByTestId('company-github.default')).toBeVisible();
    expect(screen.queryByTestId('company-github.register')).toBeNull();
    expect(within(item).queryByTestId('company-github.remove')).toBeNull();
  });

  it('shows ten accounts and leads to the page of all of them, with the same row menu', async () => {
    const { t, hub } = await setup();
    const ids = many(12);
    for (const [n, id] of ids.entries())
      company(hub, id, { app: { app_id: n + 1, slug: `bot-${String(n).padStart(2, '0')}` } });
    const { router } = companyPage(t);
    await waitFor(() => expect(screen.getAllByTestId('company-github.item')).toHaveLength(10));
    // ten of the organization's own are read, no other list and no other record
    expect(t.client.of('GET /v1/me/github-identities').map(({ target }) => target)).toEqual([
      `/v1/me/github-identities?owner=${t.org}&limit=10`,
    ]);
    expect(t.client.calls.filter(({ target }) => target.startsWith('/v1/github-identities/'))).toHaveLength(10);
    expect(screen.getByTestId('company-github.card')).toHaveTextContent('12');
    // ten of more are not put in another order
    expect(screen.queryByTestId('company-github.list.sort')).toBeNull();
    expect(screen.getByTestId('company-github.overview.show-all')).toHaveTextContent('Show all 12');
    fireEvent.click(screen.getByTestId('company-github.overview.show-all'));
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${t.org}/github/all`));
    await waitFor(() => expect(screen.getAllByTestId('company-github.item')).toHaveLength(12));
    expect(screen.getByTestId('company-github.all.back')).toHaveAttribute('href', `/o/${t.org}/github`);
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: 'bot-11' } });
    await waitFor(() => expect(screen.getAllByTestId('company-github.item')).toHaveLength(1));
    const item = screen.getByTestId('company-github.item');
    fireEvent.click(within(menu(item)).getByTestId('company-github.app-key.open'));
    expect(screen.getByTestId('company-github.app-key.command')).toHaveTextContent('--app-id 12 ');
  });

  it('shows admins how to register a GitHub App and offers no connection of a token (ADR-681)', async () => {
    const { t } = await setup();
    putEvents(t.store, t.org, [
      {
        org: t.org,
        scopeId: t.org,
        scopeSeq: 1,
        receivedAt: null,
        event: {},
        status: 'verified',
        code: null,
        header: { id: 'p1', kind: 'org.profile', author: t.me.id },
        body: { name: 'Acme' },
      },
    ]);
    companyPage(t);
    expect(await screen.findByTestId('company-github.empty')).toBeVisible();
    const register = screen.getByTestId('company-github.register');
    expect(within(register).getByTestId('company-github.register.command')).toHaveTextContent(
      `agent-platform github connect --org ${t.org} --app-id <app_id> --private-key <file>`,
    );
    const guide = within(register).getByTestId('company-github.register.guide');
    expect(guide).toHaveAttribute('href', SETUP_GUIDE);
    expect(guide).toHaveAttribute('target', '_blank');
    expect(SETUP_GUIDE).toBe('https://github.com/DFXswiss/agent/blob/develop/docs/github-app-company-identity.md');
    expect(screen.queryByTestId('company-github.add')).toBeNull();
    expect(screen.queryByTestId('github.flow')).toBeNull();
  });

  it('names a GitHub App by its bot and offers admins the agent tool for a new key (ADR-681)', async () => {
    const { t, hub } = await setup();
    company(hub, COMPANY, { app: { app_id: 4242, slug: 'acme-agent' } });
    company(hub, SECOND);
    companyPage(t);
    await waitFor(() => expect(screen.getAllByTestId('company-github.item')).toHaveLength(2));
    const [app, token] = screen.getAllByTestId('company-github.item');
    // one label: kind, bot and organization; no second rendering of the same account
    expect(within(app!).getByTestId('company-github.label')).toHaveTextContent(
      'GitHub App acme-agent[bot] of the organization · connected',
    );
    // "New key" of the row menu: the agent tool's command in a read-only dialog
    fireEvent.click(within(menu(app!)).getByTestId('company-github.app-key.open'));
    expect(screen.getByTestId('company-github.app-key')).toHaveTextContent('a new key with the agent tool:');
    // the command with the IDs is its own element, no message of the catalog (rule E-19)
    expect(screen.getByTestId('company-github.app-key.command')).toHaveTextContent(
      `agent-platform github connect --org ${t.org} --app-id 4242 --private-key <file> --identity ${COMPANY}`,
    );
    fireEvent.click(screen.getByTestId('company-github.app-key.dismiss'));
    expect(within(menu(app!)).getByTestId('company-github.make-default')).toBeVisible();
    expect(within(token!).getByTestId('company-github.label')).toHaveTextContent('Company account of the organization');
    // no company account is reconnected in the browser (ADR-681): neither an App nor any other record
    expect(screen.queryByTestId('company-github.reconnect')).toBeNull();
    expect(within(menu(token!)).queryByTestId('company-github.app-key.open')).toBeNull();
  });

  it('shows members a GitHub App without the command for admins', async () => {
    const { t, hub } = await setup({ member: true });
    company(hub, COMPANY, { app: { app_id: 4242, slug: 'acme-agent' } });
    companyPage(t);
    const item = await screen.findByTestId('company-github.item');
    expect(within(item).getByTestId('company-github.label')).toHaveTextContent('GitHub App acme-agent[bot]');
    expect(within(item).queryByTestId('company-github.menu.more')).toBeNull();
  });

  it('says "not verifiable" for an account a revoked agent wrote (ADR-082 §9.14)', async () => {
    const { t, hub } = await setup();
    await replacedAuthor(t, hub, COMPANY, SECOND);
    companyPage(t);
    await waitFor(() => expect(screen.getAllByTestId('company-github.item')).toHaveLength(2));
    const [refused, fine] = screen.getAllByTestId('company-github.item');
    expect(within(refused!).getByTestId('company-github.unverifiable')).toHaveTextContent('Not verifiable');
    expect(within(refused!).getByTestId('company-github.unverifiable.reason')).toHaveTextContent(
      'Not verifiable (author_not_writer)',
    );
    expect(within(refused!).getByTestId('company-github.unverifiable.reason')).toHaveTextContent('with the agent tool');
    expect(within(menu(refused!)).queryByTestId('company-github.make-default')).toBeNull(); // never made the default
    expect(within(fine!).queryByTestId('company-github.unverifiable')).toBeNull();
    expect(within(menu(fine!)).getByTestId('company-github.make-default')).toBeVisible();
  });

  it('lets an admin clear a default that is not verifiable', async () => {
    const { t, hub } = await setup();
    await replacedAuthor(t, hub, COMPANY);
    hub.defaults = [{ scope: 'org', scope_id: t.org, identity_id: COMPANY, set_by: t.me.id, set_at: TS }];
    companyPage(t);
    const item = await screen.findByTestId('company-github.item');
    await waitFor(() => expect(within(menu(item)).getByTestId('company-github.clear-default')).toBeVisible());
    expect(within(item).getByTestId('company-github.unverifiable')).toBeVisible();
  });

  it('sets and clears the default, removes and names outdated devices', async () => {
    const { t, hub } = await setup();
    company(hub, COMPANY);
    labelDevice(t.store, t.org, t.device.id, 'Build box');
    const outcomes: unknown[] = [
      new HubError('peer_outdated', 409, { devices: [t.device.id] }),
      new HubError('peer_outdated', 409),
      new HubError('identity_forbidden', 403),
      {},
    ];
    t.client.on(`PUT /v1/github-defaults/org/${t.org}`, (body) => {
      const next = outcomes.shift();
      if (next instanceof HubError) throw next;
      hub.defaults =
        (body as { identity_id: string | null }).identity_id === null
          ? []
          : [{ scope: 'org', scope_id: t.org, identity_id: COMPANY, set_by: t.me.id, set_at: TS }];
      return {};
    });
    companyPage(t);
    const item = await screen.findByTestId('company-github.item');
    fireEvent.click(within(menu(item)).getByTestId('company-github.make-default'));
    expect(await screen.findByTestId('company-github.failed')).toHaveTextContent(
      'Some devices of this organization must be updated first: Build box.',
    );
    fireEvent.click(within(menu(item)).getByTestId('company-github.make-default'));
    await waitFor(() =>
      expect(screen.getByTestId('company-github.failed')).toHaveTextContent(
        'Some devices of this organization must be updated first.',
      ),
    );
    fireEvent.click(within(menu(item)).getByTestId('company-github.make-default'));
    await waitFor(() =>
      expect(screen.getByTestId('company-github.failed')).toHaveAttribute('data-code', 'identity_forbidden'),
    );
    fireEvent.click(within(menu(item)).getByTestId('company-github.make-default'));
    expect(await screen.findByTestId('company-github.default')).toBeVisible();
    outcomes.push({});
    fireEvent.click(
      within(menu(screen.getByTestId('company-github.item'))).getByTestId('company-github.clear-default'),
    );
    await waitFor(() => expect(screen.queryByTestId('company-github.default')).toBeNull());
    let removes = 0;
    t.client.request = (
      (original) =>
      async (method: string, target: string, options: { body?: unknown } = {}) => {
        if (method === 'DELETE') {
          removes += 1;
          if (removes === 1) throw new HubError('unavailable', 503);
          hub.records.delete(COMPANY);
          return {};
        }
        return original(method, target, options);
      }
    )(t.client.request);
    fireEvent.click(within(menu(screen.getByTestId('company-github.item'))).getByTestId('company-github.remove'));
    fireEvent.keyDown(screen.getByTestId('company-github.remove.dialog'), { key: 'Escape' });
    expect(screen.queryByTestId('company-github.remove.dialog')).toBeNull();
    fireEvent.click(within(menu(screen.getByTestId('company-github.item'))).getByTestId('company-github.remove'));
    fireEvent.click(screen.getByTestId('company-github.remove.cancel'));
    fireEvent.click(within(menu(screen.getByTestId('company-github.item'))).getByTestId('company-github.remove'));
    fireEvent.click(screen.getByTestId('company-github.remove.confirm'));
    expect(await screen.findByTestId('company-github.remove.failed')).toBeVisible();
    fireEvent.click(screen.getByTestId('company-github.remove.confirm'));
    expect(await screen.findByTestId('company-github.empty')).toBeVisible();
  });

  it('waits for the verified org and reports a failed load', async () => {
    const { t } = await setup();
    let fail = true;
    t.client.on('GET /v1/me/github-identities', () => {
      if (fail) throw new HubError('unavailable', 503);
      return { identities: [], defaults: [], choices: [] };
    });
    companyPage(t);
    expect(await screen.findByTestId('company-github.load-failed')).toBeVisible();
    fail = false;
    fireEvent.click(screen.getByTestId('company-github.reload'));
    expect(await screen.findByTestId('company-github.empty')).toBeVisible();
    const other = await setup();
    mount(other.t, companyRoutes as never, '/o/0190f000-0000-7000-8000-00000000eeee/github');
    expect(await screen.findByTestId('company-github.unverified')).toBeVisible();
    expect(screen.getAllByTestId('company-github.screen')).toHaveLength(1);
  });

  it('says on the page of all of them why it lists nothing, and reads them again after a failed load', async () => {
    const { t, hub } = await setup();
    company(hub, COMPANY);
    const answered = t.client.routes.get('GET /v1/me/github-identities')!;
    t.client.on('GET /v1/me/github-identities', () => {
      throw new HubError('unavailable', 503);
    });
    const view = everyAccount(t);
    expect(await screen.findByTestId('company-github.load-failed')).toBeVisible();
    // the failed read is no read in progress
    expect(screen.queryByTestId('company-github.loading')).toBeNull();
    expect(screen.queryByTestId('company-github.failed')).toBeNull();
    t.client.on('GET /v1/me/github-identities', answered);
    fireEvent.click(screen.getByTestId('company-github.reload'));
    expect(await screen.findByTestId('company-github.item')).toBeVisible();
    expect(screen.queryByTestId('company-github.load-failed')).toBeNull();
    await act(async () => view.router.navigate('/o/0190f000-0000-7000-8000-00000000eeee/github/all'));
    expect(await screen.findByTestId('company-github.unverified')).toBeVisible();
    expect(screen.queryByTestId('company-github.all')).toBeNull();
    const closed = await setup({ private: true });
    everyAccount(closed.t);
    expect(await screen.findByTestId('company-github.private')).toHaveTextContent('private organization');
  });

  it('says a refused change above the page of all of them and keeps the accounts', async () => {
    const { t, hub } = await setup();
    company(hub, COMPANY);
    t.client.on(`PUT /v1/github-defaults/org/${t.org}`, () => {
      throw new HubError('identity_forbidden', 403);
    });
    everyAccount(t);
    const item = await screen.findByTestId('company-github.item');
    expect(screen.queryByTestId('company-github.failed')).toBeNull();
    fireEvent.click(within(menu(item)).getByTestId('company-github.make-default'));
    expect(await screen.findByTestId('company-github.failed')).toHaveAttribute('data-code', 'identity_forbidden');
    expect(screen.queryByTestId('company-github.load-failed')).toBeNull();
    expect(screen.getByTestId('company-github.item')).toBeVisible();
  });

  it('lists no record under the organization that the hub names as a record of a person', async () => {
    const { t, hub } = await setup();
    company(hub, COMPANY);
    // the browser trusts no kind the hub claims: opened as a person's record, this one does not verify
    company(hub, SECOND, { owner_kind: 'user' });
    companyPage(t);
    await screen.findByTestId('company-github.item');
    expect(screen.getAllByTestId('company-github.item').map((row) => row.dataset.identity)).toEqual([COMPANY]);
  });
});

describe('which account writes (ADR-113)', () => {
  it('lets admins enable a company account for workgroups and shows members where it is enabled', async () => {
    const { t, hub } = await setup();
    company(hub, COMPANY);
    hub.enablement = [];
    // a second workgroup without a name, and the name of the default one: the options are sorted by name
    const unnamed = '0190f000-0000-7000-8000-0000000000f8';
    await t.world.batch(t.me, [{ type: 'wg_create', wg: unnamed, epoch: 1 }]);
    setLog(t.store, t.org, t.world.log!);
    putEvents(t.store, t.org, [
      {
        org: t.org,
        scopeId: t.org,
        scopeSeq: 1,
        receivedAt: null,
        event: {},
        status: 'verified',
        code: null,
        header: { id: 'w1', kind: 'wg.profile', wg: t.wg, author: t.me.id },
        body: { name: 'Main' },
      },
    ]);
    companyPage(t);
    const item = await screen.findByTestId('company-github.item');
    await waitFor(() =>
      expect(within(item).getByTestId('company-github.workgroups')).toHaveTextContent('Not enabled for any workgroup'),
    );
    fireEvent.click(
      within(menu(screen.getByTestId('company-github.item'))).getByTestId('company-github.workgroups.edit'),
    );
    fireEvent.click(screen.getByTestId('company-github.workgroups.cancel'));
    expect(screen.queryByTestId('company-github.workgroups.form')).toBeNull();
    fireEvent.click(
      within(menu(screen.getByTestId('company-github.item'))).getByTestId('company-github.workgroups.edit'),
    );
    const options = screen.getAllByTestId('company-github.workgroups.option');
    expect(options.map((option) => option.dataset.wg)).toEqual([unnamed, t.wg]); // the ID of the unnamed one sorts first
    const main = options.find((option) => option.dataset.wg === t.wg)!;
    fireEvent.click(main);
    fireEvent.click(main);
    fireEvent.click(main);
    fireEvent.click(screen.getByTestId('company-github.workgroups.save'));
    await waitFor(() => expect(screen.getByTestId('company-github.workgroups')).toHaveTextContent(/^Main$/));
    const puts = t.client.of(`PUT /v1/github-identities/${COMPANY}/workgroups`);
    expect(puts.at(-1)!.body).toEqual({ wg_ids: [t.wg] });
  });

  it('opens the choice of workgroups with those the account is enabled for already chosen', async () => {
    const { t, hub } = await setup();
    company(hub, COMPANY);
    hub.enablement = [{ identity_id: COMPANY, wg_id: t.wg }];
    companyPage(t);
    fireEvent.click(
      within(menu(await screen.findByTestId('company-github.item'))).getByTestId('company-github.workgroups.edit'),
    );
    const option = screen.getAllByTestId('company-github.workgroups.option').find((item) => item.dataset.wg === t.wg)!;
    expect(option).toBeChecked();
    // saved unchanged: the same workgroups again
    fireEvent.click(screen.getByTestId('company-github.workgroups.save'));
    await waitFor(() =>
      expect(t.client.of(`PUT /v1/github-identities/${COMPANY}/workgroups`).at(-1)!.body).toEqual({ wg_ids: [t.wg] }),
    );
  });

  it('chooses none for an account every workgroup uses, says a refused save and closes with Escape', async () => {
    const { t, hub } = await setup();
    company(hub, COMPANY);
    // the simulated hub serves this route itself: refuse it in front of the hub
    t.client.request = (
      (original) =>
      async (method: string, target: string, options: { body?: unknown } = {}) => {
        if (method === 'PUT' && target.endsWith('/workgroups')) throw new HubError('identity_forbidden', 403);
        return original(method, target, options);
      }
    )(t.client.request);
    companyPage(t);
    const item = await screen.findByTestId('company-github.item');
    expect(within(item).getByTestId('company-github.workgroups')).toHaveTextContent('Every workgroup');
    fireEvent.click(within(menu(item)).getByTestId('company-github.workgroups.edit'));
    for (const option of screen.getAllByTestId('company-github.workgroups.option')) expect(option).not.toBeChecked();
    fireEvent.click(screen.getByTestId('company-github.workgroups.save'));
    const form = screen.getByTestId('company-github.workgroups.form');
    expect(await within(form).findByTestId('company-github.failed')).toHaveAttribute('data-code', 'identity_forbidden');
    fireEvent.keyDown(form, { key: 'Escape' });
    expect(screen.queryByTestId('company-github.workgroups.form')).toBeNull();
  });

  it('orders the company accounts by name, status and workgroups', async () => {
    const { t, hub } = await setup();
    company(hub, COMPANY, { app: { app_id: 4242, slug: 'acme-agent' } });
    company(hub, SECOND);
    hub.defaults = [{ scope: 'org', scope_id: t.org, identity_id: SECOND, set_by: t.me.id, set_at: TS }];
    // the workgroup has no name here: its ID stands before "Not enabled for any workgroup"
    hub.enablement = [{ identity_id: SECOND, wg_id: t.wg }];
    companyPage(t);
    await waitFor(() => expect(screen.getAllByTestId('company-github.item')).toHaveLength(2));
    const order = () => screen.getAllByTestId('company-github.item').map((row) => row.dataset.identity);
    const sortBy = (column: string) =>
      fireEvent.click(
        screen.getAllByTestId('company-github.list.sort').find((button) => button.dataset.column === column)!,
      );
    sortBy('name'); // "Company account …" before "GitHub App …"
    expect(order()).toEqual([SECOND, COMPANY]);
    sortBy('status'); // "connected" before "default"
    expect(order()).toEqual([COMPANY, SECOND]);
    sortBy('workgroups');
    expect(order()).toEqual([SECOND, COMPANY]);
    sortBy('workgroups');
    expect(order()).toEqual([COMPANY, SECOND]);
  });

  it('orders workgroups of the same name by their ID', async () => {
    const { t, hub } = await setup();
    company(hub, COMPANY);
    hub.enablement = [];
    // two workgroups named alike: the ID decides, whichever order the log and the names come in
    const twin = '0190f000-0000-7000-8000-000000000001';
    await t.world.batch(t.me, [{ type: 'wg_create', wg: twin, epoch: 1 }]);
    setLog(t.store, t.org, t.world.log!);
    const profile = (seq: number, wg: string) => ({
      org: t.org,
      scopeId: t.org,
      scopeSeq: seq,
      receivedAt: null,
      event: {},
      status: 'verified' as const,
      code: null,
      header: { id: `w${seq}`, kind: 'wg.profile', wg, author: t.me.id },
      body: { name: 'Main' },
    });
    putEvents(t.store, t.org, [profile(1, t.wg), profile(2, twin)]);
    companyPage(t);
    fireEvent.click(
      within(menu(await screen.findByTestId('company-github.item'))).getByTestId('company-github.workgroups.edit'),
    );
    const options = screen.getAllByTestId('company-github.workgroups.option');
    expect(options.map((option) => option.dataset.wg)).toEqual([twin, t.wg].sort());
    expect(options.map((option) => option.closest('label')!.textContent)).toEqual(['Main', 'Main']);
  });

  it('shows members the enabled workgroups without controls', async () => {
    const { t, hub } = await setup({ member: true });
    company(hub, COMPANY);
    companyPage(t);
    const item = await screen.findByTestId('company-github.item');
    expect(within(item).getByTestId('company-github.workgroups')).toHaveTextContent('Every workgroup');
    expect(within(item).queryByTestId('company-github.workgroups.edit')).toBeNull();
    hub.enablement = [{ identity_id: COMPANY, wg_id: t.wg }];
    const other = await setup({ member: true });
    company(other.hub, COMPANY);
    other.hub.enablement = [{ identity_id: COMPANY, wg_id: other.t.wg }];
    companyPage(other.t);
    await waitFor(() =>
      expect(screen.getAllByTestId('company-github.workgroups').at(-1)).toHaveTextContent(other.t.wg),
    );
  });

  it('offers no company account in a private organization and says so', async () => {
    const { t, hub } = await world({ private: true });
    t.client.on('GET /v1/me/devices', () => ({ devices: [] }));
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
    own(hub, OWN, await sealed(t), { primary: true });
    company(hub, COMPANY);
    companyPage(t);
    expect(await screen.findByTestId('company-github.private')).toHaveTextContent('private organization');
    fireEvent.click(screen.getByTestId('company-github.private.info'));
    expect(screen.getByTestId('company-github.private.info.text')).toHaveTextContent('the own GitHub account');
    fireEvent.click(screen.getByTestId('company-github.private.info.close'));
    expect(screen.queryByTestId('company-github.register')).toBeNull();
    mount(t, wgRoutes as never, `/o/${t.org}/w/${t.wg}/settings`);
    expect(await screen.findByTestId('wg-settings.github.private')).toBeVisible();
    expect(screen.queryByTestId('wg-settings.github.select')).toBeNull();
    t.client.on(`GET /v1/workgroups/${t.wg}`, () => ({ devices: [{}] }));
    mount(t, [{ path: '/', element: <Composer org={t.org} wg={t.wg} /> }], '/');
    const select = await screen.findByTestId('composer.identity');
    expect(within(select).getAllByRole('option')).toHaveLength(2); // Automatic and the own account
    fireEvent.click(screen.getByTestId('composer.identity.info'));
    expect(screen.getByTestId('composer.identity.info.text')).toHaveTextContent(
      "always use the task owner's own GitHub account, where the owner released it",
    );
  });

  it('says what a company account does and offers only the accounts enabled for the workgroup', async () => {
    const { t, hub } = await setup();
    own(hub, OWN, await sealed(t), { primary: true });
    company(hub, COMPANY);
    company(hub, SECOND);
    hub.enablement = [{ identity_id: COMPANY, wg_id: t.wg }];
    t.client.on(`GET /v1/workgroups/${t.wg}`, () => ({ devices: [{}] }));
    mount(t, [{ path: '/', element: <Composer org={t.org} wg={t.wg} /> }], '/');
    const select = await screen.findByTestId('composer.identity');
    await waitFor(() => expect(within(select).getAllByRole('option')).toHaveLength(3));
    expect(screen.queryByTestId('composer.identity.info')).toBeNull();
    expect(screen.queryByTestId('composer.identity.co-author')).toBeNull();
    fireEvent.change(select, { target: { value: COMPANY } });
    // whose name the choice shows at GitHub is said in the open, also for a typed text, the rest behind the (i)
    expect(screen.queryByTestId('composer.identity.info.text')).toBeNull();
    const named = screen.getByTestId('composer.identity.co-author');
    expect(named).toHaveTextContent('Whoever gives the instruction is named as co-author');
    expect(named).toHaveTextContent("For text typed into the task's window it is the task owner, whoever types it.");
    fireEvent.click(screen.getByTestId('composer.identity.info'));
    const text = screen.getByTestId('composer.identity.info.text');
    expect(text).toHaveTextContent('The company account commits and opens the pull requests.');
    expect(text).not.toHaveTextContent('co-author');
  });
});

describe('workgroup default', () => {
  it('lets writers choose a company account of the org and names outdated devices', async () => {
    const { t, hub } = await setup();
    company(hub, COMPANY);
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null }));
    let fail = true;
    t.client.on(`PUT /v1/github-defaults/wg/${t.wg}`, (body) => {
      if (fail) throw new HubError('peer_outdated', 409);
      hub.defaults = [
        {
          scope: 'wg',
          scope_id: t.wg,
          identity_id: (body as { identity_id: string }).identity_id,
          set_by: t.me.id,
          set_at: TS,
        },
      ];
      return {};
    });
    mount(t, wgRoutes as never, `/o/${t.org}/w/${t.wg}/settings`);
    const select = await screen.findByTestId('wg-settings.github.select');
    expect(select).toHaveValue('');
    fireEvent.change(select, { target: { value: COMPANY } });
    expect(await screen.findByTestId('wg-settings.github.failed')).toHaveTextContent('updated first');
    fail = false;
    fireEvent.change(select, { target: { value: COMPANY } });
    await waitFor(() => expect(screen.getByTestId('wg-settings.github.select')).toHaveValue(COMPANY));
    fireEvent.change(select, { target: { value: '' } });
    await waitFor(() =>
      expect(t.client.of(`PUT /v1/github-defaults/wg/${t.wg}`).at(-1)!.body).toEqual({ identity_id: null }),
    );
  });

  it('offers no account that is not verifiable and says so for the current default (ADR-082 §9.14)', async () => {
    const { t, hub } = await setup();
    await replacedAuthor(t, hub, COMPANY, SECOND);
    hub.defaults = [{ scope: 'wg', scope_id: t.wg, identity_id: COMPANY, set_by: t.me.id, set_at: TS }];
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null }));
    t.client.on(`PUT /v1/github-defaults/wg/${t.wg}`, () => {
      hub.defaults = [];
      return {};
    });
    mount(t, wgRoutes as never, `/o/${t.org}/w/${t.wg}/settings`);
    const select = await screen.findByTestId('wg-settings.github.select');
    await waitFor(() => expect(select).toHaveValue(COMPANY)); // the current default stays shown
    expect(screen.getByTestId('wg-settings.github.unverifiable')).toHaveTextContent('Not verifiable');
    const values = () =>
      within(select)
        .getAllByRole('option')
        .map((option) => option.getAttribute('value'));
    expect(values()).toEqual(['', COMPANY, SECOND]);
    fireEvent.change(select, { target: { value: '' } });
    await waitFor(() => expect(values()).toEqual(['', SECOND])); // once cleared, it is not offered again
    expect(screen.queryByTestId('wg-settings.github.unverifiable')).toBeNull();
  });

  it.each([
    [true, 'Company account of'],
    [false, 'No default'],
  ])('shows readers the choice without a control (default %s)', async (chosen, text) => {
    const { t, hub } = await setup({ member: true });
    company(hub, COMPANY);
    const readOnly = '0190f000-0000-7000-8000-0000000000f9';
    await t.world.batch(t.ada, [
      { type: 'wg_create', wg: readOnly, epoch: 1 },
      { type: 'grant', subject: t.me.id, wg: readOnly, access: 'read' },
    ]);
    setLog(t.store, t.org, t.world.log!);
    t.client.on(`GET /v1/scopes/${readOnly}/events`, () => ({ events: [], next_after: null }));
    hub.workgroups.push(readOnly);
    if (chosen)
      hub.defaults = [{ scope: 'wg', scope_id: readOnly, identity_id: COMPANY, set_by: t.ada.id, set_at: TS }];
    mount(t, wgRoutes as never, `/o/${t.org}/w/${readOnly}/settings`);
    expect(await screen.findByTestId('wg-settings.github.view')).toHaveTextContent(text);
    // what applies without a default is behind the (i) of the heading, not part of the value
    fireEvent.click(screen.getByTestId('wg-settings.github.info'));
    expect(screen.getByTestId('wg-settings.github.info.text')).toHaveTextContent('Without a default the one of');
  });
});

describe('the identity of a task', () => {
  it('sends the chosen account with a new task', async () => {
    const { t, hub } = await setup();
    own(hub, OWN, await sealed(t), { primary: true });
    company(hub, COMPANY);
    t.client.on(`GET /v1/workgroups/${t.wg}`, () => ({ devices: [{}] }));
    t.client.on('POST /v1/tasks', (body) => ({
      task: taskRow(t, { task_id: (body as { task_id: string }).task_id }),
      session: { session_id: 's1', state: 'requested', device_id: 'd', estimate_ms: 3000 },
      events: [],
    }));
    mount(t, [{ path: '/', element: <Composer org={t.org} wg={t.wg} /> }], '/');
    const select = await screen.findByTestId('composer.identity');
    expect(
      within(select)
        .getAllByRole('option')
        .map((option) => option.textContent),
    ).toEqual(['Automatic', 'octo-cat', expect.stringContaining('Company account of')]);
    fireEvent.change(select, { target: { value: COMPANY } });
    fireEvent.change(screen.getByTestId('composer.prompt'), { target: { value: 'Open a PR' } });
    fireEvent.click(screen.getByTestId('composer.send'));
    await waitFor(() => expect(t.client.of('POST /v1/tasks')).toHaveLength(1));
    expect(t.client.of('POST /v1/tasks')[0]!.body).toMatchObject({ github_identity: COMPANY });
  });

  async function taskPage(row: Partial<TaskRow>, options: { member?: boolean; private?: boolean } = {}) {
    const w = await setup(options);
    const { t, hub } = w;
    own(hub, OWN, await sealed(t), { primary: true });
    company(hub, COMPANY);
    const task = taskRow(t, row) as TaskRow;
    t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task, sessions: [] }));
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
    t.client.on(`GET /v1/tasks/${TASK}/operations`, () => ({ operations: [], next_before: null }));
    putTasks(t.store, [task]);
    // the identity is a part of the card "Agent" of the tab "Details" (the DFX Work design)
    mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${TASK}?tab=details`);
    await screen.findByTestId('task.screen');
    return w;
  }

  it('shows the identity and lets a writer change and clear it', async () => {
    const { t } = await taskPage({ github_identity: null });
    expect(await screen.findByTestId('task.identity.automatic')).toBeVisible();
    let fail = true;
    t.client.on(`PUT /v1/tasks/${TASK}/github-identity`, () => {
      if (fail) throw new HubError('identity_forbidden', 403);
      return {};
    });
    fireEvent.click(screen.getByTestId('task.identity.change'));
    fireEvent.click(screen.getByTestId('task.identity.cancel'));
    fireEvent.click(screen.getByTestId('task.identity.change'));
    fireEvent.change(await screen.findByTestId('task.identity.select'), { target: { value: OWN } });
    fireEvent.click(screen.getByTestId('task.identity.save'));
    expect(await screen.findByTestId('task.identity.failed')).toBeVisible();
    fail = false;
    fireEvent.click(screen.getByTestId('task.identity.save'));
    await waitFor(() => expect(screen.getByTestId('identities.name')).toHaveTextContent('octo-cat'));
    fireEvent.click(screen.getByTestId('task.identity.change'));
    fireEvent.change(await screen.findByTestId('task.identity.select'), { target: { value: '' } });
    fireEvent.click(screen.getByTestId('task.identity.save'));
    expect(await screen.findByTestId('task.identity.automatic')).toBeVisible();
  });

  it("offers a writer of another person's task no own account, only the company accounts (ADR-628)", async () => {
    await taskPage({ github_identity: null, owner_id: '01930001-0000-7000-8000-0000000000ff' });
    fireEvent.click(await screen.findByTestId('task.identity.change'));
    const select = await screen.findByTestId('task.identity.select');
    expect(
      within(select)
        .getAllByRole('option')
        .map((option) => option.textContent),
    ).toEqual(['Automatic', expect.stringContaining('Company account of')]);
  });

  it.each([
    ['a team', false, ['Automatic', 'octo-cat', expect.stringContaining('Company account of')]],
    ['a private', true, ['Automatic', 'octo-cat']],
  ])(
    'keeps a stored choice that is not offered until a writer clears it in %s organization (ADR-628)',
    async (_kind, isPrivate, options) => {
      const { t } = await taskPage(
        { github_identity: OWN, owner_id: '01930001-0000-7000-8000-0000000000ff' },
        { private: isPrivate },
      );
      t.client.on(`PUT /v1/tasks/${TASK}/github-identity`, () => ({}));
      fireEvent.click(await screen.findByTestId('task.identity.change'));
      const select = await screen.findByTestId('task.identity.select');
      await waitFor(() =>
        expect(
          within(select)
            .getAllByRole('option')
            .map((option) => option.textContent),
        ).toEqual(options),
      );
      expect(select).toHaveValue(OWN);
      // saving without a change sends nothing and keeps the stored choice
      fireEvent.click(screen.getByTestId('task.identity.save'));
      expect(await screen.findByTestId('task.identity.change')).toBeVisible();
      expect(t.client.of(`PUT /v1/tasks/${TASK}/github-identity`)).toHaveLength(0);
      expect(screen.queryByTestId('task.identity.automatic')).toBeNull();
      // choosing "Automatic" clears it
      fireEvent.click(screen.getByTestId('task.identity.change'));
      fireEvent.change(await screen.findByTestId('task.identity.select'), { target: { value: '' } });
      fireEvent.click(screen.getByTestId('task.identity.save'));
      await waitFor(() => expect(t.client.of(`PUT /v1/tasks/${TASK}/github-identity`)).toHaveLength(1));
      expect(t.client.of(`PUT /v1/tasks/${TASK}/github-identity`)[0]!.body).toEqual({ identity_id: null });
      expect(await screen.findByTestId('task.identity.automatic')).toBeVisible();
    },
  );

  it('names the account "Automatic" acts with: the enabled workgroup default, else the own account', async () => {
    const { t, hub } = await taskPage({ github_identity: null });
    expect(await screen.findByTestId('task.identity.own')).toHaveTextContent('own GitHub account');
    expect(screen.getByTestId('task.identity')).toHaveAttribute('data-company', 'false');
    expect(screen.getByTestId('task.identity')).toHaveAttribute('data-private', 'false');
    expect(screen.queryByTestId('task.identity.info')).toBeNull();
    hub.defaults = [{ scope: 'wg', scope_id: t.wg, identity_id: COMPANY, set_by: t.me.id, set_at: TS }];
    fireEvent.click(screen.getByTestId('task.identity.change')); // the choice loads the identities again
    await waitFor(() => expect(screen.getByTestId('task.identity')).toHaveAttribute('data-company', 'true'));
    // what a company account does stands behind the (i) of the title; while the account is changed the choice says it
    expect(screen.queryByTestId('task.identity.info')).toBeNull();
    fireEvent.click(screen.getByTestId('task.identity.cancel'));
    expect(screen.getByTestId('task.identity')).not.toHaveTextContent('co-author');
    expect(explained('task.identity.info')).toContain('co-author');
  });

  it('says "not verifiable" when the account that acts was written by a replaced agent (ADR-082 §9.14)', async () => {
    const { t, hub } = await taskPage({ github_identity: null });
    expect(await screen.findByTestId('task.identity.own')).toBeVisible();
    await replacedAuthor(t, hub, COMPANY);
    hub.defaults = [{ scope: 'wg', scope_id: t.wg, identity_id: COMPANY, set_by: t.me.id, set_at: TS }];
    fireEvent.click(screen.getByTestId('task.identity.change')); // the choice loads the identities again
    expect(await screen.findByTestId('task.identity.unverifiable')).toHaveTextContent(
      'Not verifiable (author_not_writer)',
    );
    expect(screen.getByTestId('task.identity')).toHaveAttribute('data-company', 'true');
  });

  it('names company accounts and accounts the browser cannot name', async () => {
    const { t } = await taskPage({ github_identity: COMPANY }, { member: true });
    await waitFor(() => expect(screen.getByTestId('identities.name')).toHaveAttribute('data-kind', 'company'));
    expect(screen.getByTestId('identities.name')).toHaveTextContent('a company account of the organization');
    expect(explained('task.identity.info')).toContain('The company account commits');
    act(() => putTasks(t.store, [{ ...t.store.getState().tasks.tasks[TASK]!, github_identity: SECOND }]));
    expect(screen.getByTestId('identities.name')).toHaveTextContent('another account');
  });

  it('names a GitHub App of the task by its bot login (ADR-681)', async () => {
    const { t, hub } = await taskPage({ github_identity: COMPANY });
    // the page's own load has named the company account before the App is registered
    await waitFor(() => expect(screen.getByTestId('identities.name')).toHaveAttribute('data-kind', 'company'));
    expect(screen.getByTestId('identities.name')).not.toHaveTextContent('acme-agent[bot]');
    company(hub, COMPANY, { app: { app_id: 4242, slug: 'acme-agent' } });
    await act(async () => {
      await loadIdentities(t.context); // the identities as the next view loads them
    });
    await waitFor(() =>
      expect(screen.getByTestId('identities.name')).toHaveTextContent('acme-agent[bot], a company account of'),
    );
  });

  it('says in a private organization that the own account always acts', async () => {
    await taskPage({ github_identity: null }, { private: true });
    await screen.findByTestId('task.identity.info');
    expect(explained('task.identity.info')).toContain("always use the task owner's own GitHub account");
    expect(screen.getByTestId('task.identity')).toHaveAttribute('data-private', 'true');
    expect(screen.getByTestId('task.identity.own')).toBeVisible();
  });

  it('claims neither a private organization nor the own account while the log is not verified', async () => {
    const { t } = await taskPage({ github_identity: null });
    expect(await screen.findByTestId('task.identity.own')).toBeVisible();
    act(() =>
      t.store.update('orgs', (orgs) => ({
        ...orgs,
        byId: { ...orgs.byId, [t.org]: { ...orgs.byId[t.org]!, log: null } },
      })),
    );
    await waitFor(() => expect(screen.queryByTestId('task.identity.own')).toBeNull());
    expect(screen.getByTestId('task.identity')).toHaveAttribute('data-private', 'false');
    expect(screen.getByTestId('task.identity.automatic')).toBeVisible();
  });
});

describe('operations', () => {
  const row = (t: CredWorld, overrides: Partial<OperationRow>): OperationRow => ({
    operation_id: '0190f000-0000-7000-8000-0000000000b1',
    org_id: t.org,
    wg_id: t.wg,
    task_id: TASK,
    session_id: MAIN,
    device_id: t.device.id,
    actor_id: t.me.id,
    type: 'github.create_pull_request',
    state: 'succeeded',
    error_code: null,
    retryable: false,
    duplicate_of: null,
    attempt: 1,
    params_event_id: null,
    result_event_id: null,
    created_at: '2026-11-21T12:00:01.000Z',
    decided_at: null,
    started_at: null,
    finished_at: null,
    ...overrides,
  });

  it('says as which account and on whose instruction an operation ran', async () => {
    const { t, hub } = await setup();
    own(hub, OWN, await sealed(t), { primary: true });
    const task = taskRow(t) as TaskRow;
    t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task, sessions: [] }));
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
    const rows = [
      row(t, { github_identity: OWN, triggered_by: t.me.id }),
      row(t, {
        operation_id: 'op-2',
        github_identity: SECOND,
        triggered_by: null,
        created_at: '2026-11-21T12:00:00.000Z',
      }),
      row(t, { operation_id: 'op-3', triggered_by: 'stranger', created_at: '2026-11-21T11:59:00.000Z' }),
      row(t, { operation_id: 'op-4', created_at: '2026-11-21T11:58:00.000Z' }),
    ];
    t.client.on(`GET /v1/tasks/${TASK}/operations`, () => ({ operations: rows, next_before: null }));
    putTasks(t.store, [task]);
    putOperations(t.store, rows);
    putEvents(t.store, t.org, [
      {
        org: t.org,
        scopeId: t.org,
        scopeSeq: 3,
        receivedAt: null,
        event: {},
        status: 'verified',
        code: null,
        header: { id: 'm1', kind: 'member.profile', ref: t.me.id, author: t.me.id },
        body: { display_name: 'Ada <b>' },
      },
    ]);
    for (const item of rows)
      t.client.on(`GET /v1/operations/${item.operation_id}`, () => ({ operation: item, transitions: [] }));
    mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${TASK}?tab=operations`);
    // the dialog of each row ("Details" of its menu) says it
    const said = async (operation: string): Promise<string | null> => {
      const item = (await screen.findAllByTestId('operations.item')).find(
        (node) => node.dataset.operation === operation,
      )!;
      fireEvent.click(within(item).getByTestId('operations.menu.more'));
      fireEvent.click(within(item).getByTestId('operations.open'));
      const detail = await screen.findByTestId('operations.detail');
      const text = within(detail).queryByTestId('operations.attribution')?.textContent ?? null;
      fireEvent.click(within(detail).getByTestId('operations.detail.close'));
      await waitFor(() => expect(screen.queryByTestId('operations.detail')).toBeNull());
      return text;
    };
    await waitFor(async () => expect(await said(rows[0]!.operation_id)).toBe('as octo-cat, triggered by Ada <b>'));
    expect(await said('op-2')).toBe('as another account');
    expect(await said('op-3')).toBe('triggered by an unknown member');
    expect(await said('op-4')).toBeNull();
  });
});
