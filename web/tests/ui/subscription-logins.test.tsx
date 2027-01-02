// The dialogs of Claude subscriptions (KOR-69, ADR-090) in jsdom: add and log in with the relay (link, code, done) on a
// device that announced `subscriptions`, no device, a refused start, "log in now" for a subscription that is not
// logged in, name and note, the use (only measure, organizations, the operator pool), log out with the place to revoke,
// remove with a confirmation, failures – and that no token reaches the DOM.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { bodyJson } from '../../src/core/encoding/json';
import { sealResponse } from '../../src/core/crypto/request';
import { HubError } from '../../src/core/net/signedFetch';
import { notePlace, noteResponse } from '../../src/core/store/slices/requests';
import { SubscriptionManager } from '../../src/ui/subscriptions/SubscriptionManager';
import { SubscriptionsAllScreen } from '../../src/ui/screens/subscriptions/SubscriptionsAllScreen';
import { setPhase } from '../../src/core/store/slices/session';
import { blockOrg } from '../../src/core/store/slices/orgs';
import { actor } from '../core/log/world';
import type { CredWorld } from '../core/credentials/world';
import { FORMS_ADDRESS, FORMS_SECRETS, LATER_FIELDS, MAILBOX_FORMS } from '../core/credentials/mailbox-forms';
import { programBody } from '../core/credentials/manage-hub';
import { A, body, ORG, reading, SubHub, TOKEN, world } from '../core/credentials/sub-hub';
import { mount } from './chat-world';
import { adminPrivateTexts, configured } from './admin-private';

interface Sent {
  id: string;
  body: unknown;
  bodies: { body: unknown; final: boolean }[];
  tick: number;
  waits: { since: string; place: number } | null;
}

function device(t: CredWorld) {
  const sent: Sent[] = [];
  let refuse: HubError | null = null;
  t.client.on('POST /v1/device-requests', (posted) => {
    if (refuse !== null) throw refuse;
    const header = (posted as { envelope: { header: { id: string; kind: string } } }).envelope.header;
    const request: Sent = { id: header.id, body: posted, bodies: [], tick: 0, waits: null };
    sent.push(request);
    t.client.on(`GET /v1/device-requests/${header.id}`, async () => {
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
        state: 'delivered',
        created_at: '2026-11-21T12:00:00.000Z',
        expires_at: '2026-11-21T12:15:00.000Z',
        responses,
        waits: request.waits,
      };
    });
    return { request_id: header.id, state: 'pending' };
  });
  const queue = async (index: number, place: number) => {
    const request = sent[index]!;
    request.waits = place === 0 ? null : { since: '2026-11-21T12:00:00.000Z', place };
    await act(async () => notePlace(t.store, request.id, place));
  };
  const respond = async (index: number, answer: unknown, final = false) => {
    const request = sent[index]!;
    request.bodies.push({ body: answer, final });
    request.tick += 1;
    await act(async () => noteResponse(t.store, request.id, request.tick));
  };
  return { sent, respond, queue, refuse: (error: HubError | null) => (refuse = error) };
}

async function page(
  options: { features?: string[]; seed?: (hub: SubHub, t: CredWorld) => Promise<void>; locale?: 'en' | 'de' } = {},
) {
  const { t, hub } = await world();
  await options.seed?.(hub, t);
  t.client.on('GET /v1/me/devices', () => ({
    devices: [
      {
        device_id: t.device.id,
        kind: 'platform',
        org_id: t.org,
        wg_ids: [t.wg],
        online: true,
        last_seen_at: null,
        features: options.features ?? ['subscriptions', 'subscriptions.addresses'],
      },
    ],
  }));
  const d = device(t);
  mount(t, [{ path: '/s', element: <SubscriptionManager /> }], '/s', options.locale);
  return { t, hub, d };
}

const noToken = () => expect(document.body.innerHTML).not.toContain(TOKEN);

/** Opens the quiet menu of a card's actions ("More actions"). */
const openMenu = (card: HTMLElement) => fireEvent.click(within(card).getByTestId('subcard.actions.more'));

/** Chooses an action of a card's menu. */
function choose(card: HTMLElement, action: string) {
  openMenu(card);
  fireEvent.click(within(card).getByTestId(`subcard.${action}`));
}

describe('SubscriptionManager', () => {
  it('adds a subscription and logs it in with the link and the code', async () => {
    const { hub, d } = await page();
    expect(await screen.findByTestId('submanage.empty')).toBeVisible();
    fireEvent.click(screen.getByTestId('submanage.add'));
    const start = screen.getByTestId('subadd.start');
    // the name is optional: a subscription without one is titled by its address
    expect(start).toBeEnabled();
    fireEvent.change(screen.getByTestId('subadd.name'), { target: { value: 'Team 2' } });
    fireEvent.change(screen.getByTestId('subadd.note'), { target: { value: 'reviews' } });
    fireEvent.click(start);
    expect(await screen.findByTestId('claude.waiting')).toBeVisible();
    await d.respond(0, { step: 'authorize', url: 'https://claude.ai/oauth/authorize?x=1' });
    expect(await screen.findByTestId('claude.authorize.open')).toHaveAttribute('target', '_blank');
    fireEvent.change(screen.getByTestId('claude.code'), { target: { value: 'abc#123' } });
    fireEvent.click(screen.getByTestId('claude.code.send'));
    await screen.findByText('Code sent');
    await hub.add(A, body({ name: 'Team 2', note: 'reviews' }), { reading: reading(25) });
    await d.respond(1, { step: 'done' }, true);
    expect(await screen.findByTestId(`subcard.${A}`)).toHaveTextContent('Team 2');
    expect(screen.queryByTestId('subadd')).toBeNull();
    noToken();
  });

  it.each([
    ['en', 'the account you want to add', 'own account'],
    ['de', 'mit dem Konto, das du hinzufügen willst', 'eigenen Konto'],
  ] as const)('names no own account of a new login that was not stored (%s)', async (locale, words, own) => {
    const { d } = await page({ locale });
    fireEvent.click(await screen.findByTestId('submanage.add'));
    fireEvent.click(screen.getByTestId('subadd.start'));
    await screen.findByTestId('claude.waiting');
    await d.respond(0, { step: 'failed', code: 'token_invalid' }, true);
    const failed = await screen.findByTestId('claude.failed');
    expect(failed).toHaveTextContent(words);
    expect(failed).not.toHaveTextContent(own);
  });

  it.each([
    ['en', 'Place 2 in the queue'],
    ['de', 'Platz 2 in der Warteschlange'],
  ] as const)('shows the place of a login that waits for memory on its device (%s)', async (locale, words) => {
    const { d } = await page({ locale });
    fireEvent.click(await screen.findByTestId('submanage.add'));
    fireEvent.click(screen.getByTestId('subadd.start'));
    await screen.findByTestId('claude.waiting');
    await d.queue(0, 2);
    expect(await screen.findByTestId('claude.queued')).toHaveTextContent(words);
    expect(screen.queryByTestId('claude.waiting')).toBeNull();
    await d.queue(0, 1);
    await waitFor(() => expect(screen.getByTestId('claude.queued')).toHaveAttribute('data-place', '1'));
    await d.queue(0, 0);
    expect(await screen.findByTestId('claude.waiting')).toBeVisible();
    expect(screen.queryByTestId('claude.queued')).toBeNull();
  });

  it('names a missing login program when the only device has none (2026-12-07)', async () => {
    const { d } = await page({ features: ['login.cli_missing'] });
    fireEvent.click(await screen.findByTestId('submanage.add'));
    fireEvent.change(screen.getByTestId('subadd.name'), { target: { value: 'X' } });
    fireEvent.click(screen.getByTestId('subadd.start'));
    const none = await screen.findByTestId('sublogin.no-device');
    expect(none).toHaveAttribute('data-code', 'login_cli_missing');
    expect(none).toHaveTextContent('the login program is missing on the device');
    expect(d.sent).toHaveLength(0);
  });

  it('names no cause while the device that can run the login is offline', async () => {
    const { t, d } = await page();
    t.client.on('GET /v1/me/devices', () => ({
      devices: [
        {
          device_id: t.device.id,
          kind: 'platform',
          org_id: t.org,
          wg_ids: [t.wg],
          online: false,
          last_seen_at: null,
          features: ['subscriptions', 'subscriptions.addresses'],
        },
      ],
    }));
    fireEvent.click(await screen.findByTestId('submanage.add'));
    fireEvent.change(screen.getByTestId('subadd.name'), { target: { value: 'X' } });
    fireEvent.click(screen.getByTestId('subadd.start'));
    const none = await screen.findByTestId('sublogin.no-device');
    expect(none).toHaveAttribute('data-code', '');
    expect(none).toHaveTextContent('No platform device can log a subscription in right now.');
    expect(d.sent).toHaveLength(0);
  });

  it('closes the form, reports a missing device and a refused start', async () => {
    const { d } = await page({ features: [] });
    fireEvent.click(await screen.findByTestId('submanage.add'));
    fireEvent.click(screen.getByTestId('subadd.close'));
    fireEvent.click(screen.getByTestId('submanage.add'));
    fireEvent.change(screen.getByTestId('subadd.name'), { target: { value: 'X' } });
    fireEvent.click(screen.getByTestId('subadd.start'));
    expect(await screen.findByTestId('sublogin.no-device')).toHaveAttribute('data-code', 'device_outdated');
    fireEvent.click(screen.getByTestId('sublogin.close'));
    expect(screen.getByTestId('submanage.add')).toBeVisible();
    expect(d.sent).toHaveLength(0);
  });

  it('retries a refused start', async () => {
    const { d } = await page();
    d.refuse(new HubError('rate_limited', 429));
    fireEvent.click(await screen.findByTestId('submanage.add'));
    fireEvent.change(screen.getByTestId('subadd.name'), { target: { value: 'X' } });
    fireEvent.click(screen.getByTestId('subadd.start'));
    expect(await screen.findByTestId('sublogin.failed')).toHaveAttribute('data-code', 'rate_limited');
    d.refuse(null);
    fireEvent.click(screen.getByTestId('sublogin.retry'));
    expect(await screen.findByTestId('claude.waiting')).toBeVisible();
  });

  it('shows a load failure and tries again', async () => {
    const { t } = await world();
    let fail = true;
    t.client.on('GET /v1/me/subscriptions', () => {
      if (fail) throw new HubError('unavailable', 503);
      return { subscriptions: [] };
    });
    mount(t, [{ path: '/s', element: <SubscriptionManager /> }], '/s');
    expect(await screen.findByTestId('submanage.failed')).toHaveAttribute('data-code', 'unavailable');
    fail = false;
    fireEvent.click(screen.getByTestId('submanage.retry'));
    expect(await screen.findByTestId('submanage.empty')).toBeVisible();
  });
});

async function withCard(extra: Parameters<SubHub['add']>[2] = {}, content: unknown = body({ name: 'Team' })) {
  return page({ seed: (hub) => hub.add(A, content, { reading: reading(10), ...extra }) });
}

describe('SubscriptionCard', () => {
  it('logs a subscription in that is not logged in, and in again', async () => {
    const { hub, d } = await page({
      // a stored one goes only to a device that keeps its mailbox
      features: ['subscriptions', 'subscriptions.addresses', 'subscriptions.parallel'],
      seed: (seeded) => seeded.add(A, { email: null, kind: 'setup_token', name: 'Out' }),
    });
    const card = await screen.findByTestId(`subcard.${A}`);
    expect(within(card).getByTestId('subcard.status')).toHaveAttribute('data-status', 'not_logged_in');
    expect(within(card).getByTestId('subcard.state')).toHaveTextContent(/^Not logged in$/);
    expect(within(card).getByTestId('subcard.state')).toHaveAttribute('data-tone', 'warn');
    // the one primary action is the login it needs; the menu holds the harmless actions and, apart, "Remove" – no
    // "Log out" of a subscription that is not logged in
    const login = within(card).getByTestId('subcard.login');
    expect(login).toHaveTextContent('Log in now');
    expect(login.className).toContain('bg-blue-700');
    expect(within(card).queryByTestId('subcard.remove')).toBeNull();
    openMenu(card);
    // named by its title (a record from before that names no address: its ID), never by a placeholder
    const menu = within(card).getByRole('menu', { name: `Actions for ${A}` });
    expect(
      within(menu)
        .getAllByRole('menuitem')
        .map((item) => item.dataset.action),
    ).toEqual(['edit', 'use', 'mailbox', 'remove']);
    expect(within(card).queryByTestId('subcard.logout')).toBeNull();
    expect(within(card).getByTestId('subcard.actions.destructive')).toContainElement(
      within(card).getByTestId('subcard.remove'),
    );
    fireEvent.keyDown(menu, { key: 'Escape' });
    // neither a note, a mailbox nor a long explanation: no detail to open
    expect(within(card).queryByTestId('subcard.details')).toBeNull();
    fireEvent.click(login);
    await screen.findByTestId('claude.waiting');
    fireEvent.click(screen.getByTestId('sublogin.close'));
    fireEvent.click(within(card).getByTestId('subcard.login'));
    await screen.findByTestId('claude.waiting');
    await hub.add(A, body({ name: 'Out' }));
    await d.respond(1, { step: 'done' }, true);
    expect(await screen.findByText('Logged in')).toBeVisible();
    // the finished login closes its form and the list is read again: the row says so and has its actions back
    await waitFor(() => expect(screen.queryByTestId('sublogin.flow')).toBeNull());
    const after = await screen.findByTestId(`subcard.${A}`);
    await waitFor(() => expect(within(after).getByTestId('subcard.state')).toHaveTextContent(/^Logged in$/));
    expect(within(after).getByTestId('subcard.actions')).toBeInTheDocument();
  });

  it('changes name and note, the use and logs out', async () => {
    const { t, hub } = await withCard();
    t.store.update('orgs', (orgs) => ({ ...orgs, platform: { state: { hasRole: () => true } } as never }));
    const card = await screen.findByTestId(`subcard.${A}`);
    // logged in: no primary action; "Log in again" is one of the harmless ones, "Log out" and "Remove" stand apart
    expect(within(card).getByTestId('subcard.state')).toHaveAttribute('data-tone', 'good');
    expect(within(card).queryByTestId('subcard.login')).toBeNull();
    expect(within(card).getByTestId('subcard.use-kind')).toHaveTextContent('only measured');
    openMenu(card);
    expect(
      within(card)
        .getAllByRole('menuitem')
        .map((item) => [item.dataset.action, item.dataset.destructive]),
    ).toEqual([
      ['login', 'false'],
      ['edit', 'false'],
      ['use', 'false'],
      ['mailbox', 'false'],
      ['logout', 'true'],
      ['remove', 'true'],
    ]);
    expect(within(card).getByTestId('subcard.login')).toHaveTextContent('Log in again');
    fireEvent.click(within(card).getByTestId('subcard.edit'));
    // while a form is open the actions are away
    expect(within(card).queryByTestId('subcard.actions')).toBeNull();
    fireEvent.click(within(card).getByTestId('subcard.cancel'));
    choose(card, 'edit');
    fireEvent.change(within(card).getByTestId('subcard.name'), { target: { value: 'New' } });
    fireEvent.change(within(card).getByTestId('subcard.note'), { target: { value: 'for reviews' } });
    fireEvent.click(within(card).getByTestId('subcard.save'));
    expect(await screen.findByText('New')).toBeVisible();
    expect(await hub.opened(A)).toMatchObject({ name: 'New', note: 'for reviews' });
    const again = await screen.findByTestId(`subcard.${A}`);
    // the note is a detail, closed until asked for
    expect(within(again).queryByTestId('subcard.note.text')).toBeNull();
    fireEvent.click(await within(again).findByTestId('subcard.details.toggle'));
    expect(within(again).getByTestId('subcard.note.text')).toHaveTextContent('for reviews');
    expect(within(again).queryByTestId('subcard.status.long')).toBeNull();
    choose(again, 'edit');
    const writes = hub.puts.length;
    fireEvent.click(within(again).getByTestId('subcard.save')); // nothing changed: nothing written
    await waitFor(() => expect(screen.queryByTestId('subcard.labels')).toBeNull());
    expect(hub.puts).toHaveLength(writes);
    const fresh = await screen.findByTestId(`subcard.${A}`);
    await within(fresh).findByTestId('subcard.actions.more');
    choose(fresh, 'use');
    const again2 = fresh;
    fireEvent.click(within(again2).getByTestId('subuse.shared'));
    fireEvent.click(within(again2).getByTestId(`subuse.org.${t.org}`));
    fireEvent.click(within(again2).getByTestId(`subuse.org.${t.org}`));
    fireEvent.click(within(again2).getByTestId(`subuse.org.${t.org}`));
    fireEvent.click(within(again2).getByTestId('subuse.pool'));
    fireEvent.click(within(again2).getByTestId('subuse.save'));
    expect(await screen.findByTestId('subuse.saved')).toBeVisible();
    expect((await hub.opened(A)).use).toEqual({ pool: true, orgs: [t.org] });
    const used = await screen.findByTestId(`subcard.${A}`); // the editor stays open after a save
    fireEvent.click(within(used).getByTestId('subuse.measure'));
    hub.failPut = [new HubError('forbidden', 403)];
    fireEvent.click(within(used).getByTestId('subuse.save'));
    expect(await screen.findByTestId('subuse.failed')).toHaveAttribute('data-code', 'forbidden');
    fireEvent.click(within(used).getByTestId('subuse.save'));
    await screen.findByTestId('subuse.saved');
    expect((await hub.opened(A)).use).toEqual({ pool: false, orgs: [] });
    const measured = await screen.findByTestId(`subcard.${A}`);
    fireEvent.click(within(measured).getByTestId('subcard.use.close'));
    choose(measured, 'logout');
    expect(await screen.findByTestId('subcard.revoke')).toHaveTextContent('claude.ai/settings');
    expect('token' in (await hub.opened(A))).toBe(false);
    // logged out: the login is its primary action again
    const card2 = await screen.findByTestId(`subcard.${A}`);
    expect(await within(card2).findByText('Log in now')).toBe(within(card2).getByTestId('subcard.login'));
    noToken();
  });

  it('edits what the record holds after a failed read was tried again, so a new name keeps the note', async () => {
    const { hub } = await page({
      seed: async (seeded) => {
        await seeded.add(A, body({ name: 'Team', note: 'the review seat' }));
        seeded.failGet.set(A, new HubError('unavailable', 503));
      },
    });
    const card = await screen.findByTestId(`subcard.${A}`);
    expect(within(card).getByTestId('subcard.state')).toHaveTextContent(/^Not checked yet$/);
    hub.failGet.clear();
    fireEvent.click(await screen.findByTestId('submanage.retry'));
    await within(card).findByTestId('subcard.actions.more');
    choose(card, 'edit');
    expect(within(card).getByTestId('subcard.name')).toHaveValue('Team');
    expect(within(card).getByTestId('subcard.note')).toHaveValue('the review seat');
    fireEvent.change(within(card).getByTestId('subcard.name'), { target: { value: 'New' } });
    fireEvent.click(within(card).getByTestId('subcard.save'));
    await waitFor(() => expect(screen.queryByTestId('subcard.labels')).toBeNull());
    expect(await hub.opened(A)).toMatchObject({ name: 'New', note: 'the review seat' });
  });

  it('removes after a confirmation and reports a failure', async () => {
    const { t, hub } = await withCard({}, body({ name: 'Team', use: { pool: false, orgs: [ORG] } }));
    t.store.update('orgs', (orgs) => ({ ...orgs, platform: null }));
    const card = await screen.findByTestId(`subcard.${A}`);
    expect(within(card).getByTestId('subcard.use-kind')).toHaveTextContent('shared with sessions');
    choose(card, 'use');
    expect(within(card).queryByTestId('subuse.pool')).toBeNull(); // no verified platform log: no operator pool
    fireEvent.click(within(card).getByTestId('subcard.use.close'));
    // "Remove" asks for confirmation as before
    choose(card, 'remove');
    expect(within(card).getByRole('alertdialog')).toHaveTextContent('Remove this subscription and its readings?');
    fireEvent.click(within(card).getByTestId('subcard.remove.no'));
    choose(card, 'remove');
    hub.failDelete = new HubError('forbidden', 403);
    fireEvent.click(within(card).getByTestId('subcard.remove.yes'));
    expect(await screen.findByTestId('subcard.failed')).toHaveAttribute('data-code', 'forbidden');
    hub.failDelete = null;
    fireEvent.click(within(card).getByTestId('subcard.remove.yes'));
    expect(await screen.findByTestId('submanage.empty')).toBeVisible();
  });

  it.each([
    { kind: 'claude_subscription', login: body },
    { kind: 'openai_subscription', login: programBody },
  ])('offers for a primary $kind what a further one has, and only the removal of an unverifiable', async (one) => {
    const { kind, login } = one;
    const other = '0190f000-0000-7000-8000-0000000000c7';
    const further = '0190f000-0000-7000-8000-0000000000c8';
    await page({
      seed: async (hub) => {
        await hub.add(A, login({ email: 'team@example.com' }), { kind, primary: true });
        await hub.add(further, login({ email: 'further@example.com' }), { kind });
        await hub.add(other, login({ email: 'team@example.com' }), { kind, owner: ORG });
      },
    });
    const primary = await screen.findByTestId(`subcard.${A}`);
    // titled with the address of its account (owner order of 2026-12-23), "own sessions" its second line
    expect(within(primary).getByTestId('subcard.title')).toHaveTextContent(/^team@example\.com$/);
    expect(within(primary).getByTestId('subcard.detail')).toHaveTextContent(/^own sessions$/);
    expect(within(primary).queryByTestId('subcard.login')).toBeNull();
    const offered = (card: HTMLElement) => {
      openMenu(card);
      const found = within(card).getAllByRole('menuitem');
      const names = found.map((item) => item.textContent);
      openMenu(card);
      return names;
    };
    const all = offered(await screen.findByTestId(`subcard.${further}`));
    expect(all.length).toBeGreaterThan(5);
    expect(offered(primary)).toEqual(all);
    // beside them it leads to "Model access"
    expect(within(primary).getByTestId('subcard.access')).toHaveAttribute(
      'href',
      '/subscriptions/access#settings-credentials',
    );
    expect(within(primary).getByTestId('subcard.use-kind')).toHaveTextContent('own sessions');
    // one that does not open says nothing of what it claims: its record ID, no placeholder
    const broken = await screen.findByTestId(`subcard.${other}`);
    expect(within(broken).getByTestId('subcard.title')).toHaveTextContent(new RegExp(`^${other}$`));
    expect(broken).not.toHaveTextContent('team@example.com');
    expect(within(broken).queryByTestId('subcard.detail')).toBeNull();
    expect(within(broken).getByTestId('subcard.status')).toHaveAttribute('data-status', 'unverifiable');
    // the state in a word; its long explanation, its code and the catalog's text of it are a detail on request
    expect(within(broken).getByTestId('subcard.state')).toHaveTextContent(/^Not verifiable$/);
    expect(within(broken).getByTestId('subcard.state')).toHaveAttribute('data-tone', 'bad');
    expect(within(broken).queryByTestId('subcard.use-kind')).toBeNull();
    expect(within(broken).queryByTestId('subcard.unverifiable')).toBeNull();
    fireEvent.click(within(broken).getByTestId('subcard.details.toggle'));
    expect(within(broken).getByTestId('subcard.status.long')).toHaveTextContent('not counted as usable');
    const why = within(broken).getByTestId('subcard.unverifiable');
    expect(why.getAttribute('data-code')).toBeTruthy();
    expect(why).toHaveTextContent(`(${String(why.getAttribute('data-code'))}):`);
    // a record that does not open can still go: "Remove" is its only action
    openMenu(broken);
    expect(within(broken).getAllByRole('menuitem')).toHaveLength(1);
    fireEvent.click(within(broken).getByTestId('subcard.remove'));
    fireEvent.click(within(broken).getByTestId('subcard.remove.yes'));
    await waitFor(() => expect(screen.queryByTestId(`subcard.${other}`)).toBeNull());
  });

  it.each(
    [
      { kind: 'claude_subscription', login: body },
      { kind: 'openai_subscription', login: programBody },
    ].flatMap((one) => MAILBOX_FORMS.map((held) => ({ ...one, ...held }))),
  )('shows a $kind whose own mailbox holds $form, and says why it saves no name', async ({ kind, login, mailbox }) => {
    const content = login({ email: 'team@example.com', name: 'Team', mailbox });
    const { hub } = await withCard({ kind }, content);
    const card = await screen.findByTestId(`subcard.${A}`);
    expect(within(card).getByTestId('subcard.state')).toHaveTextContent(/^Logged in$/);
    fireEvent.click(within(card).getByTestId('subcard.details.toggle'));
    expect(within(card).getByTestId('subcard.mailbox')).toHaveTextContent(FORMS_ADDRESS);
    choose(card, 'edit');
    fireEvent.change(within(card).getByTestId('subcard.name'), { target: { value: 'New' } });
    fireEvent.click(within(card).getByTestId('subcard.save'));
    const failed = await within(card).findByTestId('subcard.failed');
    expect(failed).toHaveAttribute('data-code', 'not_written_whole');
    expect(failed).toHaveTextContent("remove the subscription's own mailbox first");
    expect([await hub.opened(A), hub.puts]).toEqual([content, []]);
    // what it says to do works
    fireEvent.click(within(card).getByTestId('subcard.cancel'));
    choose(card, 'mailbox.open');
    fireEvent.click(await within(card).findByTestId('submailbox.remove'));
    await waitFor(() => expect(hub.puts).toHaveLength(1));
    expect(await hub.opened(A)).toEqual(login({ email: 'team@example.com', name: 'Team' }));
    expect(document.body.innerHTML).not.toMatch(FORMS_SECRETS);
  });

  it.each(
    [
      { kind: 'claude_subscription', login: body },
      { kind: 'openai_subscription', login: programBody },
    ].flatMap((one) => LATER_FIELDS.map((held) => ({ ...one, ...held }))),
  )('says of a $kind with a later field in $place why it saves no name', async ({ kind, login, extra, alone }) => {
    const { hub } = await withCard({ kind }, login({ email: 'team@example.com', name: 'Team', ...extra }));
    const card = await screen.findByTestId(`subcard.${A}`);
    choose(card, 'edit');
    fireEvent.change(within(card).getByTestId('subcard.name'), { target: { value: 'New' } });
    fireEvent.click(within(card).getByTestId('subcard.save'));
    const failed = await within(card).findByTestId('subcard.failed');
    // the removal of the own mailbox is advised only where it is written
    expect(failed).toHaveAttribute('data-code', alone ? 'not_written_whole' : 'newer_record');
    if (alone) expect(failed).toHaveTextContent("remove the subscription's own mailbox first");
    else {
      expect(failed).toHaveTextContent('a newer version of the platform saved this subscription');
      expect(failed).not.toHaveTextContent('mailbox');
    }
    expect(hub.puts).toEqual([]);
  });

  it('names a record from before that has no address by its record ID, also once its login expired', async () => {
    const other = '0190f000-0000-7000-8000-0000000000c9';
    await page({
      seed: async (hub) => {
        // the primary of a setup token stored before the address was required, needing a new login
        await hub.add(A, body({ email: null }), { primary: true, reading: reading(null, true) });
        // another of the user's records names an address: it is never shown for the primary
        await hub.add(other, body({ name: 'Spare' }));
      },
    });
    const card = await screen.findByTestId(`subcard.${A}`);
    expect(within(card).getByTestId('subcard.status')).toHaveAttribute('data-status', 'login_needed');
    expect(within(card).getByTestId('subcard.title')).toHaveTextContent(new RegExp(`^${A}$`));
    expect(card).not.toHaveTextContent('team@example.com');
    expect(card).not.toHaveTextContent(/e-mail unknown/i);
    const spare = await screen.findByTestId(`subcard.${other}`);
    expect(within(spare).getByTestId('subcard.title')).toHaveTextContent(/^team@example\.com$/);
    expect(within(spare).getByTestId('subcard.detail')).toHaveTextContent(/^Spare$/);
  });

  it('keeps the address of a subscription whose login expired or was refused', async () => {
    const expired = '0190f000-0000-7000-8000-0000000000ca';
    await page({
      seed: async (hub) => {
        // its login expired: the hub asks for a new one, the record still names its address
        await hub.add(A, body({ name: 'Team' }), { reading: reading(null, true) });
        // its renewal was refused: no token any more, the address stays
        await hub.add(expired, {
          email: 'night@example.com',
          kind: 'oauth_login',
          name: 'Night',
          relogin: 'renewal_refused',
        });
      },
    });
    const card = await screen.findByTestId(`subcard.${A}`);
    expect(within(card).getByTestId('subcard.status')).toHaveAttribute('data-status', 'login_needed');
    expect(within(card).getByTestId('subcard.title')).toHaveTextContent('team@example.com');
    // the login stays offered
    expect(within(card).getByTestId('subcard.login')).toBeVisible();
    // every record is a card as soon as it is read, so the second one can come after the first
    const refused = await screen.findByTestId(`subcard.${expired}`);
    expect(within(refused).getByTestId('subcard.status')).toHaveAttribute('data-status', 'not_logged_in');
    expect(within(refused).getByTestId('subcard.title')).toHaveTextContent('night@example.com');
  });

  it('offers nothing for a subscription not checked yet', async () => {
    // ADR-091 section 1: an author the logs do not name while a log is missing gets no verdict, no change, no removal
    const ghost = '0190f000-0000-7000-8000-0000000000c8';
    await page({
      seed: async (hub, t) => {
        await hub.add(ghost, body(), { author: await actor('stranger') });
        blockOrg(t.store, t.org, { code: 'log_fork', stored: null, served: null, lh: null });
      },
    });
    const card = await screen.findByTestId(`subcard.${ghost}`);
    expect(within(card).getByTestId('subcard.status')).toHaveAttribute('data-status', 'unchecked');
    expect(within(card).getByTestId('subcard.state')).toHaveTextContent(/^Not checked yet$/);
    expect(within(card).getByTestId('subcard.title')).toHaveTextContent(new RegExp(`^${ghost}$`));
    expect(card).not.toHaveTextContent('team@example.com');
    expect(within(card).getByTestId('subcard.state')).toHaveAttribute('data-tone', 'neutral');
    fireEvent.click(within(card).getByTestId('subcard.details.toggle'));
    expect(within(card).getByTestId('subcard.status.long')).toHaveTextContent('look again later');
    expect(within(card).queryByTestId('subcard.unverifiable')).toBeNull();
    // neither a primary action nor a menu
    expect(within(card).queryByTestId('subcard.actions')).toBeNull();
    for (const action of ['login', 'edit', 'use', 'logout', 'remove']) {
      expect(within(card).queryByTestId(`subcard.${action}`)).toBeNull();
    }
  });
});

describe('settings section', () => {
  it('shows the manager under its title', async () => {
    const { t } = await world();
    const { section, SubscriptionLoginsSection } = await import('../../src/ui/settings/sections/subscription-logins');
    expect(section).toMatchObject({ id: 'subscription-logins', titleKey: 'subscription-login.title' });
    mount(t, [{ path: '/s', element: <SubscriptionLoginsSection /> }], '/s');
    expect(await screen.findByTestId('submanage.empty')).toBeVisible();
    // no sentence explains the section (the DFX Work design)
    expect(screen.getByTestId('subscription-logins.section')).not.toHaveTextContent('platform device');
  });
});

describe('the list of the subscriptions', () => {
  it('logs one in from its row and leads "Add subscription" to the page "Manage subscriptions"', async () => {
    const { t, hub } = await world();
    await hub.add(A, { email: null, kind: 'setup_token', name: 'Out' });
    t.client.on('GET /v1/me/devices', () => ({
      devices: [
        {
          device_id: t.device.id,
          kind: 'platform',
          org_id: t.org,
          wg_ids: [t.wg],
          online: true,
          last_seen_at: null,
          features: ['subscriptions', 'subscriptions.addresses', 'subscriptions.parallel'],
        },
      ],
    }));
    const d = device(t);
    setPhase(t.store, 'unlocked');
    // the whole list: a further subscription that is not logged in asks its owner for nothing, so it is not among the
    // waiting ones (`?waiting=1`)
    mount(t, [{ path: '/subscriptions/all', element: <SubscriptionsAllScreen /> }], '/subscriptions/all');
    // the row of a subscription that is not logged in offers its login in its menu
    fireEvent.click(await screen.findByTestId('subscriptions.row.actions.more'));
    fireEvent.click(screen.getByTestId('subscriptions.row.login'));
    await waitFor(() => expect(d.sent).toHaveLength(1));
    await hub.add(A, body({ name: 'Out' }));
    await d.respond(0, { step: 'done' }, true);
    await waitFor(() => expect(screen.queryByTestId('subscriptions.row.actions.more')).toBeNull());
    // the form to add one is on "Manage subscriptions" only (ADR-642)
    expect(screen.getByTestId('subscriptions.add')).toHaveAttribute('href', '/subscriptions/manage');
    expect(screen.queryByTestId('subadd.name')).toBeNull();
  });
});

describe('the login dialog', () => {
  it('offers the mailbox with an optional address', async () => {
    const { d } = await page();
    fireEvent.click(await screen.findByTestId('submanage.add'));
    fireEvent.change(screen.getByTestId('subadd.name'), { target: { value: 'Mail' } });
    fireEvent.click(screen.getByTestId('subadd.automatic'));
    fireEvent.change(screen.getByTestId('subadd.email'), { target: { value: 'bad' } });
    expect(screen.getByTestId('subadd.start')).toBeDisabled();
    fireEvent.change(screen.getByTestId('subadd.email'), { target: { value: '' } });
    expect(screen.getByTestId('subadd.start')).toBeEnabled();
    fireEvent.change(screen.getByTestId('subadd.email'), { target: { value: 'alias+2@example.com' } });
    fireEvent.click(screen.getByTestId('subadd.start'));
    await waitFor(() => expect(d.sent).toHaveLength(1));
  });

  it('starts nothing more once it is closed while it starts', async () => {
    const { t, d } = await page();
    const gate: { open?: (() => void) | undefined; fail?: (() => void) | undefined } = {};
    const devices = t.client.request.bind(t.client);
    // the form asks for the devices itself first (whether they run logins side by side, KOR-73): that is let through
    let mode: 'hold' | 'fail' | 'post' | 'pass' = 'pass';
    const settled = () => act(() => new Promise<void>((resolve) => setTimeout(resolve, 20)));
    t.client.request = async (method: string, target: string, options?: { body?: unknown }) => {
      const held = mode === 'post' ? target === '/v1/device-requests' : target.startsWith('/v1/me/devices');
      if (held && mode !== 'pass' && gate.open === undefined) {
        await new Promise<void>((resolve, reject) => {
          gate.open = resolve;
          gate.fail = () => reject(new Error('gone'));
        });
      }
      return devices(method, target, options);
    };
    fireEvent.click(await screen.findByTestId('submanage.add'));
    await settled();
    mode = 'hold';
    fireEvent.change(screen.getByTestId('subadd.name'), { target: { value: 'X' } });
    fireEvent.click(screen.getByTestId('subadd.start'));
    await waitFor(() => expect(gate.open).toBeDefined());
    fireEvent.click(screen.getByTestId('sublogin.close'));
    await act(async () => gate.open!());
    gate.open = undefined;
    gate.fail = undefined;
    mode = 'pass';
    fireEvent.click(screen.getByTestId('submanage.add'));
    await settled();
    mode = 'hold';
    fireEvent.change(screen.getByTestId('subadd.name'), { target: { value: 'Y' } });
    fireEvent.click(screen.getByTestId('subadd.start'));
    await waitFor(() => expect(gate.fail).toBeDefined());
    mode = 'fail';
    fireEvent.click(screen.getByTestId('sublogin.close'));
    await act(async () => gate.fail!());
    expect(d.sent).toHaveLength(0);
    // closed while the request is posted: the answer opens no dialog
    gate.open = undefined;
    mode = 'post';
    fireEvent.click(screen.getByTestId('submanage.add'));
    fireEvent.change(screen.getByTestId('subadd.name'), { target: { value: 'Z' } });
    fireEvent.click(screen.getByTestId('subadd.start'));
    await waitFor(() => expect(gate.open).toBeDefined());
    fireEvent.click(screen.getByTestId('sublogin.close'));
    await act(async () => gate.open!());
    expect(screen.queryByTestId('claude.waiting')).toBeNull();
    mode = 'pass';
  });

  it('keeps an organization the user left and the pool switchable', async () => {
    await page({
      seed: (hub) => hub.add(A, body({ name: 'Team', use: { pool: true, orgs: [ORG] } })),
    });
    const card = await screen.findByTestId(`subcard.${A}`);
    choose(card, 'use');
    expect(within(card).getByTestId(`subuse.org.${ORG}`)).toBeChecked();
    expect(within(card).getByTestId('subuse.pool')).toBeChecked();
  });
});

describe("the note on a release for an admin's private organization (ADR-1907)", () => {
  for (const [locale, text] of adminPrivateTexts) {
    it(`editing the use shows it only while the hub has the switch on (${locale})`, async () => {
      const { t } = await withCardIn(locale);
      const card = await screen.findByTestId(`subcard.${A}`);
      choose(card, 'use');
      fireEvent.click(within(card).getByTestId('subuse.shared'));
      expect(within(card).getByTestId(`subuse.org.${t.org}`)).toBeVisible();
      // an older hub's configuration names no such switch, and a hub with it off: no note
      for (const on of [undefined, false] as const) {
        configured(t, on);
        expect(within(card).queryByTestId('subuse.admin-private')).toBeNull();
      }
      configured(t, true);
      expect(within(card).getByTestId('subuse.admin-private')).toHaveTextContent(text);
      configured(t, false);
      expect(within(card).queryByTestId('subuse.admin-private')).toBeNull();
    });
  }
});

/** `withCard` in the locale `locale`. */
function withCardIn(locale: 'en' | 'de') {
  return page({ seed: (hub) => hub.add(A, body({ name: 'Team' }), { reading: reading(10) }), locale });
}
