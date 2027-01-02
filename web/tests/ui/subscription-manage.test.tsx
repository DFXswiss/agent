// U-WEB-ui-subscriptions (KOR-69, ADR-090; calm pages ADR-796): "Manage subscriptions" as a calm page – the landing
// page opens with "Add" and the hub's figures (the subscriptions, and how many wait for a login), then at most
// ten subscriptions, read and shown in the hub's order, what waits for a person first, and "Show all {n}"; the full
// list `/subscriptions/manage/all` has every subscription with search, order and the filters provider, use and state,
// keeps its state in the address, and its rows are the same cards with the same actions and forms. The dialogs themselves are the
// subject of `subscription-logins.test.tsx`.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { Profiler } from 'react';
import { describe, expect, it } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { SubscriptionManager, SubscriptionManagerAll } from '../../src/ui/subscriptions/SubscriptionManager';
import { STATUS_TONE } from '../../src/ui/subscriptions/SubscriptionCard';
import { routes } from '../../src/ui/screens/subscriptions/routes';
import { setPhase } from '../../src/core/store/slices/session';
import { programBody } from '../core/credentials/manage-hub';
import { body, ORG, reading, type SubHub, world } from '../core/credentials/sub-hub';
import { mount } from './chat-world';
import { operatorOf } from './operator-world';

const id = (index: number) => `0190f000-0000-7000-8000-0000000009${String(index).padStart(2, '0')}`;

const OWN_LIST = 'GET /v1/me/subscriptions';

const PAGES = [
  { path: '/subscriptions/manage', element: <SubscriptionManager /> },
  { path: '/subscriptions/manage/all', element: <SubscriptionManagerAll /> },
];

/** Twelve subscriptions: nine logged in (the first three shared with an organization, one of them with a note and a
 *  mailbox), one the provider no longer reads, one never logged in and one that does not verify. */
async function seed(hub: SubHub) {
  for (let index = 0; index < 9; index += 1) {
    await hub.add(
      id(index),
      body({
        name: `Seat ${String(index).padStart(2, '0')}`,
        email: `seat-${index}@example.com`,
        ...(index < 3 && { use: { pool: false, orgs: [ORG] } }),
        ...(index === 0 && {
          note: 'the review seat',
          mailbox: {
            imap_host: 'imap.example.com',
            imap_port: 993,
            imap_user: 'box',
            imap_password: 'not-real',
            email: 'box@example.com',
          },
        }),
      }),
      { reading: reading(10 + index) },
    );
  }
  await hub.add(id(9), body({ name: 'Refused' }), { reading: reading(50, true) });
  await hub.add(id(10), { email: null, kind: 'setup_token', name: 'Never' });
  await hub.add(id(11), body(), { owner: ORG });
}

async function page(path: string, fill: (hub: SubHub) => Promise<void> = seed, pages = PAGES) {
  const { t, hub } = await world();
  await fill(hub);
  t.client.on('GET /v1/me/devices', () => ({ devices: [] }));
  const mounted = mount(t, pages, path);
  return { t, hub, ...mounted };
}

const cards = (list: string) =>
  [...screen.getByTestId(list).children].map((row) =>
    row.querySelector<HTMLElement>('[data-testid^="subcard.0190"]')!.dataset.testid!.slice('subcard.'.length),
  );
const figure = (name: string) => screen.getByTestId(`submanage.overview.figure.${name}`);
/** Waits until every subscription is read: only then the page names a number of the list. */
const counted = (count: number) =>
  waitFor(() => expect(figure('all')).toHaveTextContent(new RegExp(`^(Subscriptions|Abos)${count}$`)));
const address = (router: Awaited<ReturnType<typeof page>>['router']) =>
  `${router.state.location.pathname}${router.state.location.search}${router.state.location.hash}`;

describe('Manage subscriptions: the landing page', () => {
  it('opens with the figures of the hub and reads ten subscriptions alone, what waits for a person first', async () => {
    const { t, router } = await page('/subscriptions/manage');
    await screen.findByTestId('submanage.list');
    await counted(12);
    // adding stays first and prominent
    const manager = screen.getByTestId('submanage.manager');
    expect(manager.querySelector('button')).toBe(screen.getByTestId('submanage.add'));
    expect(screen.getByTestId('submanage.add').className).toContain('bg-blue-700');
    // one request for the first ten; the numbers of all are the hub's
    expect(t.client.of(OWN_LIST).map((call) => call.target)).toEqual([
      '/v1/me/subscriptions?shared=brief&list=one&part=subscriptions&sort=attention&limit=10',
    ]);
    expect([...screen.getByTestId('submanage.overview.figures').children].map((node) => node.textContent)).toEqual([
      'Subscriptions12',
      'Waiting for a login1',
    ]);
    expect(within(figure('waiting')).getByText('1')).toHaveAttribute('data-tone', 'bad');
    // at most ten rows: the login the provider asks for, then the newest change; what only an opened record says is
    // known on the full list alone, and the page says so
    expect(screen.getByRole('list', { name: 'The subscriptions that need attention first' })).toBe(
      screen.getByTestId('submanage.list'),
    );
    expect(cards('submanage.list')).toEqual([9, 11, 10, 8, 7, 6, 5, 4, 3, 2].map(id));
    expect(screen.getByTestId('submanage.order')).toHaveTextContent(/^The full list is ordered by status\.$/);
    const refused = screen.getByTestId(`subcard.${id(9)}`);
    expect(within(refused).getByTestId('subcard.state')).toHaveTextContent(/^Login needed$/);
    expect(within(refused).getByTestId('subcard.state')).toHaveAttribute('data-tone', 'bad');
    expect(within(refused).getByTestId('subcard.login')).toHaveTextContent('Log in now');
    // the long explanation only on request
    expect(refused).not.toHaveTextContent('no longer accepts');
    fireEvent.click(within(refused).getByTestId('subcard.details.toggle'));
    expect(within(refused).getByTestId('subcard.status.long')).toHaveTextContent(
      'the provider no longer accepts the login',
    );
    // the detail, one button and one quiet menu per row instead of six buttons of equal rank
    expect(
      within(refused)
        .getAllByRole('button')
        .map((button) => button.dataset.testid),
    ).toEqual(['subcard.details.toggle', 'subcard.login', 'subcard.actions.more']);
    const all = screen.getByTestId('submanage.overview.show-all');
    expect(all).toHaveTextContent('Show all 12');
    fireEvent.click(all);
    expect(address(router)).toBe('/subscriptions/manage/all');
    await waitFor(() => expect(screen.getByTestId('submanage.all.rows')).toHaveAttribute('data-total', '12'));
  });

  it('shows the note and the mailbox of a subscription as a detail, and no "show all" for a short list', async () => {
    await page('/subscriptions/manage', async (hub) => {
      await hub.add(
        id(0),
        body({
          name: 'Seat',
          note: 'the review seat',
          mailbox: {
            imap_host: 'imap.example.com',
            imap_port: 993,
            imap_user: 'box',
            imap_password: 'not-real',
            email: 'box@example.com',
          },
        }),
      );
    });
    const card = await screen.findByTestId(`subcard.${id(0)}`);
    await counted(1);
    expect(card).toHaveTextContent('team@example.com');
    expect(card).not.toHaveTextContent('the review seat');
    fireEvent.click(within(card).getByTestId('subcard.details.toggle'));
    expect(within(card).getByTestId('subcard.note.text')).toHaveTextContent('the review seat');
    expect(within(card).getByTestId('subcard.mailbox')).toHaveTextContent('Mailbox: box@example.com');
    expect(document.body.innerHTML).not.toContain('not-real');
    expect(screen.queryByTestId('submanage.overview.show-all')).toBeNull();
    expect(screen.queryByTestId('submanage.order')).toBeNull();
    expect(within(figure('waiting')).getByText('0')).toHaveAttribute('data-tone', 'neutral');
  });

  it('names the end of a login as a detail, only where the record of the login names it', async () => {
    await page('/subscriptions/manage', async (hub) => {
      await hub.add(id(0), body({ name: 'Ending', login_ends_at: '2026-12-26T06:00:00.000Z' }));
      await hub.add(id(1), body({ name: 'Open', note: 'n' }));
    });
    const card = async (index: number) => within(await screen.findByTestId(`subcard.${id(index)}`));
    await counted(2);
    for (const index of [0, 1]) fireEvent.click((await card(index)).getByTestId('subcard.details.toggle'));
    expect((await card(0)).getByTestId('subcard.login-ends')).toHaveTextContent(/^The login ends: .+ \d\d:\d\d$/);
    expect((await card(1)).queryByTestId('subcard.login-ends')).toBeNull();
  });

  it('keeps the way to a valid subscription behind ten that no one can name', async () => {
    await page('/subscriptions/manage', async (hub) => {
      await hub.add(id(0), body({ name: 'Valid' }));
      for (let index = 1; index <= 10; index += 1)
        await hub.add(id(index), { email: null, kind: 'setup_token', name: `Nameless ${index}` });
      const list = hub.list.bind(hub);
      // the hub says that it holds no address of any of them
      hub.list = () => ({ ...list(), own_addresses: [] });
    });
    const all = await screen.findByTestId('submanage.overview.show-all');
    await waitFor(() => expect(all).toHaveTextContent('Show all 11'));
    expect(screen.queryByTestId('submanage.empty')).toBeNull();
    fireEvent.click(all);
    expect(await screen.findByTestId(`subcard.${id(0)}`)).toBeVisible();
  });

  it('gives every state its tone', () => {
    expect(STATUS_TONE).toEqual({
      logged_in: 'good',
      not_logged_in: 'warn',
      login_needed: 'bad',
      unverifiable: 'bad',
      unchecked: 'neutral',
    });
  });

  it('speaks German with "du" and "Session"', async () => {
    const { t, hub } = await world();
    await hub.add(id(0), body(), { primary: true });
    await hub.add(id(1), body({ name: 'Team', use: { pool: false, orgs: [ORG] } }));
    t.client.on('GET /v1/me/devices', () => ({ devices: [] }));
    const { SubscriptionLoginsSection } = await import('../../src/ui/settings/sections/subscription-logins');
    mount(t, [{ path: '/s', element: <SubscriptionLoginsSection /> }], '/s', 'de');
    const own = await screen.findByTestId(`subcard.${id(0)}`);
    await counted(2);
    // the card's title is the subscription's address, the use of the own sessions its second line (ADR-1892 §6b)
    expect(within(own).getByTestId('subcard.title')).toHaveTextContent(/^team@example\.com$/);
    expect(within(own).getByTestId('subcard.detail')).toHaveTextContent(/^eigene Sessions$/);
    expect(within(own).getByTestId('subcard.use-kind')).toHaveTextContent('eigene Sessions');
    // the design's card: no sentence under the heading
    expect(screen.getByTestId('subscription-logins.section')).not.toHaveTextContent('auf deinem Rechner läuft nichts');
    expect(screen.getByTestId('subscription-logins.section')).not.toHaveTextContent(/Sitzung|Ihre|Sie /);
    const team = screen.getByTestId(`subcard.${id(1)}`);
    expect(within(team).getByTestId('subcard.use-kind')).toHaveTextContent('für Sessions freigegeben');
    // the actions are named by the card's title, the address
    expect(within(team).getByRole('button', { name: 'Aktionen für team@example.com' })).toBeInTheDocument();
    expect(figure('all')).toHaveTextContent('Abos2');
    expect(figure('waiting')).toHaveTextContent('Warten auf Anmeldung0');
  });
});

/** The subscription of the own sessions of `provider`, whose login the provider refuses (`refused`) or not, beside a
 *  further one of the first provider: rows of the one list. */
const ownSessions = (provider: string, refused: boolean) => async (hub: SubHub) => {
  await hub.add(id(1), body({ name: 'Further', email: 'further@example.com' }));
  const email = 'own@example.com';
  const login = { token: 'own-not-real', kind: 'oauth_login', refresh_token: 'not-real-either', email };
  await hub.add(id(0), provider === 'claude' ? body({ email }) : login, {
    primary: true,
    ...(provider === 'openai' && { kind: 'openai_subscription' }),
    ...(refused && { reading: reading(50, true) }),
  });
};

describe.each([
  { provider: 'claude', shown: 'Claude' },
  { provider: 'openai', shown: 'ChatGPT' },
])('Manage subscriptions: the $shown subscription of the own sessions', ({ provider, shown }) => {
  it.each([
    { refused: false, state: 'Logged in' },
    { refused: true, state: 'Login needed' },
  ])('is a counted row with its provider, changed here like every other: $state', async ({ refused, state }) => {
    await page('/subscriptions/manage', ownSessions(provider, refused));
    const own = within(await screen.findByTestId(`subcard.${id(0)}`));
    await counted(2);
    expect(figure('waiting')).toHaveTextContent(refused ? /1$/ : /0$/);
    expect(own.getByTestId('subcard.title')).toHaveTextContent(/^own@example\.com$/);
    expect(own.getByTestId('subcard.program')).toHaveTextContent(shown);
    expect(own.getByTestId('subcard.use-kind')).toHaveTextContent('own sessions');
    expect(own.getByTestId('subcard.state')).toHaveTextContent(state);
    // the link to "Model access", and every action of a further one
    expect(own.getByTestId('subcard.access')).toHaveTextContent('Model access');
    expect(own.getByTestId('subcard.access')).toHaveAttribute('href', '/subscriptions/access#settings-credentials');
    fireEvent.click(own.getByTestId('subcard.actions.more'));
    for (const action of ['use', 'edit', 'mailbox.open', 'logout', 'remove'])
      expect(own.getByTestId(`subcard.${action}`)).toBeVisible();
    expect(own.getByTestId('subcard.login')).toHaveTextContent(refused ? 'Log in now' : 'Log in again');
    expect(document.body.innerHTML).not.toContain('not-real');
    // a further one is changed here
    const further = within(screen.getByTestId(`subcard.${id(1)}`));
    expect(further.queryByTestId('subcard.access')).toBeNull();
    expect(further.getByTestId('subcard.actions')).toBeVisible();
  });

  it('gets its use here, and is a subscription like any other after it', async () => {
    const { t, hub } = await page('/subscriptions/manage', ownSessions(provider, false));
    const own = () => within(screen.getByTestId(`subcard.${id(0)}`));
    await counted(2);
    fireEvent.click(own().getByTestId('subcard.actions.more'));
    fireEvent.click(own().getByTestId('subcard.use'));
    // the own sessions are chosen, as they use it now, and nothing is to be saved before another choice
    expect(own().getByTestId('subuse.own')).toHaveTextContent('Your own sessions use it now, and they go on');
    expect(own().getByTestId('subuse.measure')).not.toBeChecked();
    expect(own().getByTestId('subuse.shared')).toBeChecked();
    expect(own().getByTestId('subuse.own-sessions')).toBeChecked();
    expect(own().getByTestId('subuse.save')).toBeDisabled();
    // no place at all is no choice either: it would end the own sessions like "Only measure"
    fireEvent.click(own().getByTestId('subuse.own-sessions'));
    expect(own().getByTestId('subuse.place')).toHaveTextContent('at least one more place');
    expect(own().getByTestId('subuse.save')).toBeDisabled();
    fireEvent.click(own().getByTestId('subuse.measure'));
    expect(own().queryByTestId('subuse.own')).toBeNull();
    expect(own().queryByTestId('subuse.place')).toBeNull();
    expect(own().getByTestId('subuse.save')).toBeEnabled();
    fireEvent.click(own().getByTestId('subuse.shared'));
    fireEvent.click(own().getByTestId('subuse.own-sessions'));
    fireEvent.click(own().getByTestId(`subuse.org.${t.org}`));
    expect(own().queryByTestId('subuse.own')).toBeNull();
    // a device renews the login just now: the hub stores nothing, the form says when to try again and keeps the choice
    hub.failPut.push(new HubError('conflict', 409, { reason: 'in_use' }));
    fireEvent.click(own().getByTestId('subuse.save'));
    const failed = await own().findByTestId('subuse.failed');
    expect(failed).toHaveAttribute('data-code', 'in_use');
    expect(failed).toHaveTextContent('A device may still store a renewed login of this subscription.');
    fireEvent.click(own().getByTestId('subuse.save'));
    expect(await screen.findByTestId('subuse.saved')).toBeVisible();
    // the organization is added, and the own sessions go on using it
    const both = [t.me.id, t.org].sort();
    expect((await hub.opened(id(0))).use).toEqual({ pool: false, orgs: both });
    expect(hub.puts.at(-1)!.body.use).toEqual({ pool: false, orgs: both, own: true });
    await waitFor(() => expect(own().getByTestId('subcard.use-kind')).toHaveTextContent('own sessions and shared'));
    expect(own().queryByTestId('subcard.access')).toBeNull();
    fireEvent.click(own().getByTestId('subcard.use.close'));
    fireEvent.click(own().getByTestId('subcard.actions.more'));
    expect(own().getByTestId('subcard.edit')).toBeVisible();
  });

  it('is only measured where it leaves the own sessions out, and gets them alone when chosen', async () => {
    const { t, hub } = await page('/subscriptions/manage', async (hub) => {
      const login = { token: 'own-not-real', kind: 'oauth_login', refresh_token: 'not-real-either' };
      const words = { email: 'own@example.com', use: { pool: false, orgs: [] } };
      await hub.add(id(0), provider === 'claude' ? body(words) : { ...login, ...words }, {
        primary: true,
        ...(provider === 'openai' && { kind: 'openai_subscription' }),
      });
    });
    const own = () => within(screen.getByTestId(`subcard.${id(0)}`));
    await counted(1);
    expect(own().getByTestId('subcard.use-kind')).toHaveAttribute('data-use', 'measure');
    fireEvent.click(own().getByTestId('subcard.actions.more'));
    fireEvent.click(own().getByTestId('subcard.use'));
    expect(own().getByTestId('subuse.measure')).toBeChecked();
    fireEvent.click(own().getByTestId('subuse.shared'));
    expect(own().getByTestId('subuse.own-sessions')).not.toBeChecked();
    fireEvent.click(own().getByTestId('subuse.own-sessions'));
    fireEvent.click(own().getByTestId('subuse.save'));
    expect(await screen.findByTestId('subuse.saved')).toBeVisible();
    expect(hub.puts.at(-1)!.body.use).toEqual({ pool: false, orgs: [t.me.id], own: true });
  });

  it('can be released to the pool of an operator alone, which is a place like an organization', async () => {
    const { hub } = await page('/subscriptions/manage', async (hub) => {
      await ownSessions(provider, false)(hub);
      await operatorOf(hub.t);
    });
    const own = () => within(screen.getByTestId(`subcard.${id(0)}`));
    await counted(2);
    fireEvent.click(own().getByTestId('subcard.actions.more'));
    fireEvent.click(own().getByTestId('subcard.use'));
    fireEvent.click(own().getByTestId('subuse.own-sessions'));
    // no place at all is nothing to save, neither before the pool is chosen nor after it is taken away again
    expect(own().getByTestId('subuse.save')).toBeDisabled();
    fireEvent.click(own().getByTestId('subuse.pool'));
    expect(own().getByTestId('subuse.save')).toBeEnabled();
    fireEvent.click(own().getByTestId('subuse.pool'));
    expect(own().getByTestId('subuse.save')).toBeDisabled();
    fireEvent.click(own().getByTestId('subuse.pool'));
    expect(own().queryByTestId('subuse.own')).toBeNull();
    fireEvent.click(own().getByTestId('subuse.save'));
    expect(await screen.findByTestId('subuse.saved')).toBeVisible();
    expect((await hub.opened(id(0))).use).toEqual({ pool: true, orgs: [] });
    expect(hub.puts.at(-1)!.body.use).toEqual({ pool: true, orgs: [] });
  });

  it('is there beside the others while the rest is still read, without a number of the list', async () => {
    await page('/subscriptions/manage/all', async (hub) => {
      await ownSessions(provider, false)(hub);
      hub.heldGet.set(id(1), new Promise(() => undefined));
    });
    const own = within(await screen.findByTestId(`subcard.${id(0)}`));
    expect(own.getByTestId('subcard.state')).toHaveTextContent('Logged in');
    expect(screen.getByTestId('submanage.loading')).toBeVisible();
    expect(screen.queryByTestId('submanage.all.count')).toBeNull();
    expect(screen.queryByTestId(`subcard.${id(1)}`)).toBeNull();
  });

  it('stays when the list cannot be read again, with a way to try again', async () => {
    const { t, hub } = await page('/subscriptions/manage', async (hub) => {
      await ownSessions(provider, false)(hub);
      hub.failGet.set(id(1), new HubError('unavailable', 503));
    });
    await counted(2);
    t.client.on('GET /v1/me/subscriptions', () => {
      throw new HubError('unavailable', 503);
    });
    fireEvent.click(await screen.findByTestId('submanage.retry'));
    // no number of a list that is not read, neither while it is read again nor after the failure
    await waitFor(() => expect(figure('all')).toHaveTextContent(/^Subscriptions–$/));
    expect(await screen.findByTestId('submanage.failed')).toHaveTextContent('Not all subscriptions could be loaded');
    expect(figure('waiting')).toHaveTextContent(/–$/);
    expect(screen.getByTestId('submanage.failed')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.getByTestId(`subcard.${id(0)}`)).toBeVisible();
    hub.failGet.clear();
    t.client.on(OWN_LIST, () => ({ ...hub.list(), total: 2 }));
    fireEvent.click(screen.getByTestId('submanage.retry'));
    await counted(2);
    await waitFor(() => expect(screen.queryByTestId('submanage.failed')).toBeNull());
    expect(screen.queryByTestId('submanage.loading')).toBeNull();
    expect(screen.getByTestId(`subcard.${id(0)}`)).toBeVisible();
  });

  it('is found by the filter of its provider', async () => {
    const { router } = await page('/subscriptions/manage/all', ownSessions(provider, false));
    await waitFor(() => expect(screen.getByTestId('submanage.all.rows')).toHaveAttribute('data-total', '2'));
    fireEvent.change(screen.getByLabelText('Provider'), { target: { value: provider } });
    expect(address(router)).toBe(`/subscriptions/manage/all?program=${provider}`);
    expect([...cards('submanage.all.rows')].sort()).toEqual(provider === 'claude' ? [id(0), id(1)] : [id(0)]);
    // with the other filters, behind "More filters": its use is the own sessions
    fireEvent.click(screen.getByTestId('calm.filter.more'));
    fireEvent.change(screen.getByLabelText('Use'), { target: { value: 'own' } });
    expect(cards('submanage.all.rows')).toEqual([id(0)]);
  });
});

/** What the hub's answers wait for (`until`), until `release`. */
function late() {
  let release: () => void = () => undefined;
  const until = new Promise<void>((resolve) => (release = resolve));
  return { until, release: () => release() };
}

/** Chooses an action of the menu of the card `index`. */
function choose(index: number, action: string) {
  const card = within(screen.getByTestId(`subcard.${id(index)}`));
  fireEvent.click(card.getByTestId('subcard.actions.more'));
  fireEvent.click(card.getByTestId(`subcard.${action}`));
  return card;
}

describe('Manage subscriptions: while the list is read', () => {
  it('keeps a card with an open form among the ten until it is closed, whatever comes before it', async () => {
    const { hub } = await page('/subscriptions/manage', async (first) => {
      for (let index = 1; index <= 10; index += 1) await first.add(id(index), body({ name: `Seat ${index}` }));
    });
    const ids = (...from: number[]) => from.map(id);
    await screen.findByTestId('submanage.list');
    await counted(10);
    expect(cards('submanage.list')).toEqual(ids(10, 9, 8, 7, 6, 5, 4, 3, 2, 1));
    const last = choose(1, 'edit');
    fireEvent.change(last.getByTestId('subcard.name'), { target: { value: 'Half typed' } });
    // another one arrives, so the hub's first ten no longer name the one with the open form, whose record another
    // device has changed: the card shows what the hub holds now, not what it held when the form was opened
    await hub.add(id(11), body({ name: 'Seat 11' }));
    await hub.add(id(1), body({ name: 'Seat 1', email: 'anew@example.com' }));
    fireEvent.click(choose(5, 'edit').getByTestId('subcard.save'));
    await counted(11);
    expect(cards('submanage.list')).toEqual(ids(11, 10, 9, 8, 7, 6, 5, 4, 3, 1));
    expect(last.getByTestId('subcard.title')).toHaveTextContent('anew@example.com');
    expect(last.getByTestId('subcard.state')).toHaveTextContent(/^Logged in$/);
    expect(last.getByTestId('subcard.name')).toHaveValue('Half typed');
    fireEvent.click(last.getByTestId('subcard.cancel'));
    expect(cards('submanage.list')).toEqual(ids(11, 10, 9, 8, 7, 6, 5, 4, 3, 2));
  });

  it('takes a card with an open form away once the hub holds its subscription no more', async () => {
    const { hub } = await page('/subscriptions/manage', async (first) => {
      for (let index = 1; index <= 11; index += 1) await first.add(id(index), body({ name: `Seat ${index}` }));
    });
    await screen.findByTestId('submanage.list');
    await counted(11);
    choose(2, 'edit');
    await hub.add(id(12), body({ name: 'Seat 12' }));
    fireEvent.click(choose(5, 'edit').getByTestId('subcard.save'));
    await counted(12);
    expect(cards('submanage.list')).toContain(id(2));
    hub.rows.delete(id(2));
    fireEvent.click(choose(5, 'edit').getByTestId('subcard.save'));
    await counted(11);
    expect(cards('submanage.list')).toEqual([12, 11, 10, 9, 8, 7, 6, 5, 4, 3].map(id));
  });

  it.each([
    { what: 'the list', slow: null },
    { what: 'the Claude record', slow: 1 },
    { what: 'the ChatGPT record', slow: 0 },
  ])('keeps the rows and names no number until $what is read again', async ({ slow }) => {
    const { t, hub } = await page('/subscriptions/manage', ownSessions('openai', false));
    await screen.findByTestId('submanage.list');
    await counted(2);
    const { until, release } = late();
    if (slow === null) t.client.on(OWN_LIST, () => until.then(() => ({ ...hub.list(), total: 2 })));
    else hub.heldGet.set(id(slow), until);
    fireEvent.click(choose(1, 'edit').getByTestId('subcard.save'));
    await waitFor(() => expect(figure('all')).toHaveTextContent(/^Subscriptions–$/));
    expect(figure('waiting')).toHaveTextContent(/–$/);
    expect(screen.getByTestId('submanage.loading')).toBeVisible();
    expect(cards('submanage.list')).toEqual([id(1), id(0)]);
    release();
    await counted(2);
    expect(screen.queryByTestId('submanage.loading')).toBeNull();
  });

  it.each([
    { provider: 'Claude', broken: 1, slow: 0 },
    { provider: 'ChatGPT', broken: 0, slow: 1 },
  ])('offers to try a failed $provider record again while another read hangs', async ({ broken, slow }) => {
    const { hub } = await page('/subscriptions/manage', async (hub) => {
      await ownSessions('openai', false)(hub);
      hub.heldGet.set(id(slow), new Promise(() => undefined));
      hub.failGet.set(id(broken), new HubError('unavailable', 503));
    });
    expect(await screen.findByTestId('submanage.failed')).toHaveAttribute('data-code', 'unavailable');
    expect(figure('all')).toHaveTextContent(/^Subscriptions–$/);
    hub.heldGet.clear();
    hub.failGet.clear();
    fireEvent.click(screen.getByTestId('submanage.retry'));
    // the old failure is over at once, not only with the next answer
    expect(screen.queryByTestId('submanage.failed')).toBeNull();
    await counted(2);
    expect(figure('waiting')).toHaveTextContent(/0$/);
  });

  /** A further subscription of either provider as the row `id(0)`, beside one of the first provider, `id(1)`. */
  const further = (provider: string) => async (hub: SubHub) => {
    const login = { token: 'not-real', kind: 'oauth_login', name: 'Open', email: 'open@example.com' };
    await hub.add(id(0), provider === 'claude' ? body({ name: 'Open' }) : login, {
      ...(provider === 'openai' && { kind: 'openai_subscription' }),
    });
    await hub.add(id(1), body({ name: 'Beside' }));
  };
  const PROVIDERS = [{ provider: 'claude' }, { provider: 'openai' }];

  it.each([
    { provider: 'claude', path: PAGES[0]!.path, count: 'submanage.overview.figure.all', none: 'Subscriptions–' },
    { provider: 'openai', path: PAGES[0]!.path, count: 'submanage.overview.figure.all', none: 'Subscriptions–' },
    { provider: 'claude', path: PAGES[1]!.path, count: 'submanage.all.count', none: null },
    { provider: 'openai', path: PAGES[1]!.path, count: 'submanage.all.count', none: null },
  ])('names no number from the first render of a new read on ($provider, $path)', async (view) => {
    // what each render of the page has put into the document
    let seen: (string | null)[] = [];
    const number = () => screen.queryByTestId(view.count)?.textContent ?? null;
    const watched = PAGES.map(({ path, element }) => ({
      path,
      element: (
        <Profiler id={path} onRender={() => seen.push(number())}>
          {element}
        </Profiler>
      ),
    }));
    const fill = async (hub: SubHub) => {
      await further(view.provider)(hub);
      hub.failGet.set(id(0), new HubError('unavailable', 503));
    };
    const { t, hub } = await page(view.path, fill, watched);
    await waitFor(() => expect(number()).toMatch(/2/));
    const { until, release } = late();
    t.client.on(OWN_LIST, () => until.then(() => ({ ...hub.list(), total: 2 })));
    const retry = await screen.findByTestId('submanage.retry');
    seen = [];
    fireEvent.click(retry);
    expect(await screen.findByTestId('submanage.loading')).toBeVisible();
    expect(new Set(seen)).toEqual(new Set([view.none]));
    hub.failGet.clear();
    release();
    await waitFor(() => expect(number()).toMatch(/2/));
  });

  it.each(PROVIDERS)(
    'keeps the form "Use" and its choices when the record cannot be read again ($provider)',
    async ({ provider }) => {
      const { t, hub } = await page('/subscriptions/manage', further(provider));
      await screen.findByTestId('submanage.list');
      await counted(2);
      const card = choose(0, 'use');
      fireEvent.click(card.getByTestId('subuse.shared'));
      fireEvent.click(card.getByTestId(`subuse.org.${t.org}`));
      const chosen = () => {
        expect(card.getByTestId('subuse.shared')).toBeChecked();
        expect(card.getByTestId(`subuse.org.${t.org}`)).toBeChecked();
      };
      chosen();
      hub.failGet.set(id(0), new HubError('unavailable', 503));
      fireEvent.click(choose(1, 'edit').getByTestId('subcard.save'));
      await waitFor(() => expect(card.getByTestId('subcard.state')).toHaveTextContent(/^Not checked yet$/));
      chosen();
      hub.failGet.clear();
      fireEvent.click(await screen.findByTestId('submanage.retry'));
      await counted(2);
      await waitFor(() => expect(card.getByTestId('subcard.state')).toHaveTextContent(/^Logged in$/));
      chosen();
      fireEvent.click(card.getByTestId('subcard.use.close'));
      expect(card.getByTestId('subcard.actions')).toBeVisible();
    },
  );

  /** Another device writes the record of the row `id(0)` anew with this use. */
  const elsewhere = (hub: SubHub, ...orgs: string[]) =>
    hub.add(id(0), body({ name: 'Open', ...(orgs.length > 0 && { use: { pool: false, orgs } }) }));
  const useOf = async (hub: SubHub) => (await hub.opened(id(0))).use;

  it.each([
    { what: 'withdrawn', before: [ORG], now: [] },
    { what: 'added', before: [], now: [ORG] },
  ])('keeps a release another device has $what while "Use" was open', async ({ before, now }) => {
    const { t, hub } = await page('/subscriptions/manage', async (hub) => {
      await elsewhere(hub, ...before);
      await hub.add(id(1), body({ name: 'Beside' }));
    });
    await counted(2);
    const card = choose(0, 'use');
    if (before.length === 0) fireEvent.click(card.getByTestId('subuse.shared'));
    fireEvent.click(card.getByTestId(`subuse.org.${t.org}`));
    await elsewhere(hub, ...now);
    fireEvent.click(card.getByTestId('subuse.save'));
    expect(await card.findByTestId('subuse.saved')).toBeVisible();
    expect(await useOf(hub)).toEqual({ pool: false, orgs: [...now, t.org].sort() });
    // the form shows what the record holds now
    expect(card.getByTestId(`subuse.org.${t.org}`)).toBeChecked();
    if (now.length > 0) expect(card.getByTestId(`subuse.org.${ORG}`)).toBeChecked();
    else expect(card.queryByTestId(`subuse.org.${ORG}`)).toBeNull();
  });

  it('refuses "only measure" when another device released the subscription further, and shows it', async () => {
    const { t, hub } = await page('/subscriptions/manage', async (hub) => {
      await elsewhere(hub, ORG);
      await hub.add(id(1), body({ name: 'Beside' }));
    });
    await counted(2);
    const card = choose(0, 'use');
    fireEvent.click(card.getByTestId('subuse.measure'));
    await elsewhere(hub, ORG, t.org);
    fireEvent.click(card.getByTestId('subuse.save'));
    const failed = await card.findByTestId('subuse.failed');
    expect(failed).toHaveAttribute('data-code', 'use_changed');
    expect(failed).toHaveTextContent('The use was changed elsewhere meanwhile');
    expect(hub.puts).toEqual([]);
    expect(card.getByTestId('subuse.shared')).toBeChecked();
    for (const org of [ORG, t.org]) expect(card.getByTestId(`subuse.org.${org}`)).toBeChecked();
    // chosen again with the current use in sight, it is written
    fireEvent.click(card.getByTestId('subuse.measure'));
    fireEvent.click(card.getByTestId('subuse.save'));
    expect(await card.findByTestId('subuse.saved')).toBeVisible();
    expect(await useOf(hub)).toEqual({ pool: false, orgs: [] });
  });

  it("writes the use of the second provider's onto its record as another device left it", async () => {
    const { t, hub } = await page('/subscriptions/manage', further('openai'));
    await counted(2);
    const card = choose(0, 'use');
    fireEvent.click(card.getByTestId('subuse.shared'));
    fireEvent.click(card.getByTestId(`subuse.org.${t.org}`));
    const login = { token: 'not-real', kind: 'oauth_login', name: 'Renamed', email: 'open@example.com' };
    await hub.add(id(0), login, { kind: 'openai_subscription' });
    fireEvent.click(card.getByTestId('subuse.save'));
    expect(await card.findByTestId('subuse.saved')).toBeVisible();
    expect(card.getByTestId(`subuse.org.${t.org}`)).toBeChecked();
    const use = { pool: false, orgs: [t.org] };
    expect(hub.puts.map((put) => put.body.use)).toEqual([use]);
    expect(await hub.opened(id(0))).toEqual({ ...login, use });
  });

  it.each(PROVIDERS)('shows a use for the own sessions as that, never as an organization ($provider)', async (one) => {
    const { t, hub } = await page('/subscriptions/manage', (hub) => {
      const own = { email: 'open@example.com', use: { pool: false, orgs: [hub.t.me.id] } };
      const login = one.provider === 'claude' ? body(own) : programBody(own);
      return hub.add(id(0), login, { kind: `${one.provider}_subscription` });
    });
    await counted(1);
    const card = choose(0, 'use');
    expect(card.getByTestId('subcard.use-kind')).toHaveTextContent('own sessions');
    expect(card.getByTestId('subuse.own-sessions')).toBeChecked();
    expect(card.getByLabelText('Your own sessions')).toBe(card.getByTestId('subuse.own-sessions'));
    expect(card.queryByTestId(`subuse.org.${t.me.id}`)).toBeNull();
    // another choice leaves them as they are
    fireEvent.click(card.getByTestId(`subuse.org.${t.org}`));
    fireEvent.click(card.getByTestId('subuse.save'));
    expect(await card.findByTestId('subuse.saved')).toBeVisible();
    expect(await useOf(hub)).toEqual({ pool: false, orgs: [t.me.id, t.org].sort() });
    expect(card.getByTestId('subuse.own-sessions')).toBeChecked();
    // and only the person takes them away
    fireEvent.click(card.getByTestId('subuse.own-sessions'));
    fireEvent.click(card.getByTestId('subuse.save'));
    await waitFor(async () => expect(await useOf(hub)).toEqual({ pool: false, orgs: [t.org] }));
  });

  it.each(PROVIDERS)('gives a further one to the own sessions as well ($provider)', async ({ provider }) => {
    const { t, hub } = await page('/subscriptions/manage', further(provider));
    await counted(2);
    const card = choose(0, 'use');
    fireEvent.click(card.getByTestId('subuse.shared'));
    expect(card.getByTestId('subuse.own-sessions')).not.toBeChecked();
    fireEvent.click(card.getByTestId('subuse.own-sessions'));
    fireEvent.click(card.getByTestId('subuse.save'));
    expect(await card.findByTestId('subuse.saved')).toBeVisible();
    expect(hub.puts.map((put) => put.body.use)).toEqual([{ pool: false, orgs: [t.me.id], own: true }]);
    await waitFor(() => expect(card.getByTestId('subcard.use-kind')).toHaveTextContent(/^own sessions$/));
  });

  it.each(PROVIDERS)('says on the card that a use was not saved, its form closed ($provider)', async ({ provider }) => {
    const { hub } = await page('/subscriptions/manage', further(provider));
    await counted(2);
    const card = choose(0, 'use');
    const { until, release } = late();
    hub.heldGet.set(id(0), until);
    hub.failPut = [new HubError('forbidden', 403)];
    fireEvent.click(card.getByTestId('subuse.save'));
    fireEvent.click(card.getByTestId('subcard.use.close'));
    choose(0, 'edit');
    fireEvent.change(card.getByTestId('subcard.name'), { target: { value: 'Half typed' } });
    release();
    const failed = await card.findByTestId('subcard.failed');
    expect(failed).toHaveAttribute('data-code', 'forbidden');
    expect(failed).toHaveTextContent(/^The use was not saved: /);
    // the later form stays as it is, and the next save of the use takes the failure away
    expect(card.getByTestId('subcard.name')).toHaveValue('Half typed');
    fireEvent.click(card.getByTestId('subcard.cancel'));
    choose(0, 'use');
    fireEvent.click(card.getByTestId('subuse.save'));
    expect(card.queryByTestId('subcard.failed')).toBeNull();
    expect(await card.findByTestId('subuse.saved')).toBeVisible();
    expect(card.queryByTestId('subcard.failed')).toBeNull();
  });

  it.each(PROVIDERS)('keeps an open card in the filtered full list ($provider)', async ({ provider }) => {
    const { hub } = await page('/subscriptions/manage/all?state=logged_in&use=measure', further(provider));
    await waitFor(() => expect(cards('submanage.all.rows')).toHaveLength(2));
    const open = choose(0, 'edit');
    fireEvent.change(open.getByTestId('subcard.name'), { target: { value: 'Half typed' } });
    // without its record neither its state nor its use is known
    hub.failGet.set(id(0), new HubError('unavailable', 503));
    fireEvent.click(choose(1, 'edit').getByTestId('subcard.save'));
    await waitFor(() => expect(open.getByTestId('subcard.state')).toHaveTextContent(/^Not checked yet$/));
    expect(open.getByTestId('subcard.name')).toHaveValue('Half typed');
    fireEvent.click(open.getByTestId('subcard.cancel'));
    await waitFor(() => expect(cards('submanage.all.rows')).toEqual([id(1)]));
  });

  it('shows an own login that does not verify as "Not verifiable", also while the hub names its need', async () => {
    await page('/subscriptions/manage', async (hub) => {
      await ownSessions('openai', true)(hub);
      hub.rows.get(id(0))!.owner = ORG;
    });
    const own = within(await screen.findByTestId(`subcard.${id(0)}`));
    await counted(2);
    expect(own.getByTestId('subcard.state')).toHaveTextContent(/^Not verifiable$/);
    // the hub names the need of the row, whatever the browser says of its record
    expect(figure('waiting')).toHaveTextContent(/1$/);
    expect(own.getByTestId('subcard.title')).toHaveTextContent(new RegExp(`^${id(0)}$`));
    expect(own.queryByTestId('subcard.login')).toBeNull();
  });
});

describe('Manage subscriptions: the full list', () => {
  it('lists every subscription with search, order and filters in its address', async () => {
    const { router } = await page('/subscriptions/manage/all');
    await waitFor(() => expect(screen.getByTestId('submanage.all.count')).toHaveTextContent(/^12 entries$/));
    expect(screen.getByTestId('submanage.all.rows')).toHaveAttribute('data-total', '12');
    expect(screen.getByRole('main')).toHaveAttribute('data-calm-page', 'full-list');
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Manage all subscriptions');
    const back = screen.getByTestId('submanage.all.back');
    expect(back).toHaveTextContent('Manage subscriptions');
    expect(back).toHaveAttribute('href', '/subscriptions/manage');
    expect(screen.getByTestId('submanage.all.rows').closest('[data-list]')).toHaveAttribute(
      'data-list',
      'subscriptions.manage',
    );
    // the ones that need attention first
    expect(cards('submanage.all.rows').slice(0, 4)).toEqual([id(9), id(10), id(11), id(0)]);
    // search: name, address, note and mailbox
    const search = screen.getByRole('searchbox', { name: 'Search subscriptions' });
    fireEvent.change(search, { target: { value: 'review' } });
    // in the state of the page only, never in the address (review of pull request 2260)
    expect(address(router)).toBe('/subscriptions/manage/all');
    expect(cards('submanage.all.rows')).toEqual([id(0)]);
    fireEvent.change(search, { target: { value: 'box@' } });
    expect(cards('submanage.all.rows')).toEqual([id(0)]);
    fireEvent.change(search, { target: { value: 'seat-4@' } });
    expect(cards('submanage.all.rows')).toEqual([id(4)]);
    fireEvent.click(screen.getByTestId('calm.filter.reset'));
    // the filters: provider (above, over both), and behind "More filters" use and state
    fireEvent.click(screen.getByTestId('calm.filter.more'));
    fireEvent.change(screen.getByLabelText('Use'), { target: { value: 'shared' } });
    expect(address(router)).toBe('/subscriptions/manage/all?use=shared');
    expect(cards('submanage.all.rows')).toEqual([id(0), id(1), id(2)]);
    fireEvent.change(screen.getByLabelText('Use'), { target: { value: '' } });
    fireEvent.change(screen.getByLabelText('State'), { target: { value: 'not_logged_in' } });
    expect(cards('submanage.all.rows')).toEqual([id(10)]);
    expect(screen.queryByTestId('submanage.all.count')).toBeNull();
    fireEvent.change(screen.getByLabelText('Use'), { target: { value: 'own' } });
    expect(screen.getByTestId('submanage.all.none')).toBeVisible();
    fireEvent.click(screen.getByTestId('calm.filter.reset'));
    // the orders
    fireEvent.change(screen.getByTestId('submanage.all.sort'), { target: { value: 'name' } });
    expect(address(router)).toBe('/subscriptions/manage/all?sort=name');
    expect(cards('submanage.all.rows').slice(0, 3)).toEqual([id(11), id(10), id(0)]);
    fireEvent.change(screen.getByTestId('submanage.all.sort'), { target: { value: 'room' } });
    expect(cards('submanage.all.rows').slice(0, 2)).toEqual([id(0), id(1)]);
  });

  it('lists the subscriptions of both providers in one list and filters by the provider', async () => {
    const { router } = await page('/subscriptions/manage/all', async (hub) => {
      await hub.add(id(0), body({ name: 'First' }));
      const login = { token: 'not-real', name: 'Second', email: 'second@example.com' };
      await hub.add(id(1), login, { kind: 'openai_subscription' });
    });
    await waitFor(() => expect(screen.getByTestId('submanage.all.rows')).toHaveAttribute('data-total', '2'));
    fireEvent.change(screen.getByLabelText('Provider'), { target: { value: 'openai' } });
    expect(address(router)).toBe('/subscriptions/manage/all?program=openai');
    expect(cards('submanage.all.rows')).toEqual([id(1)]);
    fireEvent.change(screen.getByLabelText('Provider'), { target: { value: 'claude' } });
    expect(cards('submanage.all.rows')).toEqual([id(0)]);
  });

  it('orders the ones of one address by their name, the ones without a name first', async () => {
    await page('/subscriptions/manage/all?sort=name', async (hub) => {
      await hub.add(id(0), body({ name: 'Beta' }));
      await hub.add(id(1), body());
      await hub.add(id(2), body({ name: 'Alpha' }));
      await hub.add(id(3), body());
    });
    await waitFor(() => expect(screen.getByTestId('submanage.all.rows')).toHaveAttribute('data-total', '4'));
    expect(new Set(cards('submanage.all.rows').slice(0, 2))).toEqual(new Set([id(1), id(3)]));
    expect(cards('submanage.all.rows').slice(2)).toEqual([id(2), id(0)]);
  });

  it('orders no part of the list by name while the rest is still read', async () => {
    let read!: (value: undefined) => void;
    const { t, hub } = await page('/subscriptions/manage/all?sort=name', async (first) => {
      await ownSessions('claude', false)(first);
      first.heldGet.set(id(1), new Promise((resolve) => (read = resolve)));
    });
    await screen.findByTestId(`subcard.${id(0)}`);
    expect(screen.getByTestId('submanage.all.reading')).toBeVisible();
    await act(async () => read(undefined));
    // "further@…" before "own@…"
    await waitFor(() => expect(cards('submanage.all.rows')).toEqual([id(1), id(0)]));
    expect(screen.queryByTestId('submanage.all.reading')).toBeNull();
    // the whole list stays in the chosen order while it is read again
    const { until, release } = late();
    t.client.on(OWN_LIST, () => until.then(() => hub.list()));
    fireEvent.click(choose(0, 'edit').getByTestId('subcard.save'));
    expect(await screen.findByTestId('submanage.loading')).toBeVisible();
    expect(cards('submanage.all.rows')).toEqual([id(1), id(0)]);
    expect(screen.queryByTestId('submanage.all.reading')).toBeNull();
    release();
    await waitFor(() => expect(screen.queryByTestId('submanage.loading')).toBeNull());
    expect(cards('submanage.all.rows')).toEqual([id(1), id(0)]);
  });

  it('puts new ones behind the list ordered by name until every one of them is read', async () => {
    const { hub } = await page('/subscriptions/manage/all?sort=name', ownSessions('claude', false));
    await waitFor(() => expect(cards('submanage.all.rows')).toEqual([id(1), id(0)]));
    // two more begin meanwhile; both come first by name, and one of them is read late
    await hub.add(id(2), body({ name: 'Alpha', email: 'alpha@example.com' }));
    await hub.add(id(3), body({ name: 'Beta', email: 'beta@example.com' }));
    const { until, release } = late();
    hub.heldGet.set(id(3), until);
    fireEvent.click(choose(0, 'edit').getByTestId('subcard.save'));
    await screen.findByTestId(`subcard.${id(2)}`);
    expect(screen.queryByTestId(`subcard.${id(3)}`)).toBeNull();
    expect(cards('submanage.all.rows')).toEqual([id(1), id(0), id(2)]);
    release();
    await waitFor(() => expect(cards('submanage.all.rows')).toEqual([id(2), id(3), id(1), id(0)]));
  });

  it('keeps the places by name of the ones whose address changed until every one of them is read', async () => {
    const { hub } = await page('/subscriptions/manage/all?sort=name', async (first) => {
      await ownSessions('claude', false)(first);
      await first.add(id(2), body({ name: 'Last', email: 'zz@example.com' }));
    });
    await waitFor(() => expect(cards('submanage.all.rows')).toEqual([id(1), id(0), id(2)]));
    // both get a new address meanwhile, and the second one is read late
    await hub.add(id(1), body({ name: 'Further', email: 'xx@example.com' }));
    await hub.add(id(0), body({ email: 'yy@example.com' }), { primary: true });
    const { until, release } = late();
    hub.heldGet.set(id(0), until);
    fireEvent.click(choose(2, 'edit').getByTestId('subcard.save'));
    await waitFor(() => expect(screen.getByTestId(`subcard.${id(1)}`)).toHaveTextContent('xx@example.com'));
    expect(screen.getByTestId(`subcard.${id(0)}`)).toHaveTextContent('own@example.com');
    expect(cards('submanage.all.rows')).toEqual([id(1), id(0), id(2)]);
    release();
    await waitFor(() => expect(screen.getByTestId(`subcard.${id(0)}`)).toHaveTextContent('yy@example.com'));
    expect(cards('submanage.all.rows')).toEqual([id(1), id(0), id(2)]);
  });

  it('works on a row as on the landing page: an action of its menu changes the subscription', async () => {
    const { hub } = await page('/subscriptions/manage/all?state=not_logged_in');
    const card = await screen.findByTestId(`subcard.${id(10)}`);
    fireEvent.click(within(card).getByTestId('subcard.actions.more'));
    fireEvent.click(within(card).getByTestId('subcard.remove'));
    fireEvent.click(within(card).getByTestId('subcard.remove.yes'));
    await waitFor(() => expect(hub.rows.has(id(10))).toBe(false));
    // the list is read again; the filter of the address stays
    expect(await screen.findByTestId('submanage.all.none')).toBeVisible();
    fireEvent.click(screen.getByTestId('calm.filter.reset'));
    expect(screen.getByTestId('submanage.all.count')).toHaveTextContent(/^11 entries$/);
  });

  it('shows loading, a failure with a retry and the empty state instead of a count', async () => {
    const { t } = await world();
    let answer: () => unknown = () => new Promise(() => undefined);
    t.client.on('GET /v1/me/subscriptions', () => answer());
    mount(t, PAGES, '/subscriptions/manage/all');
    expect(await screen.findByTestId('submanage.loading')).toBeVisible();
    expect(screen.queryByTestId('submanage.all.count')).toBeNull();
    cleanup();
    answer = () => {
      throw new HubError('unavailable', 503);
    };
    mount(t, PAGES, '/subscriptions/manage/all');
    expect(await screen.findByTestId('submanage.failed')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.queryByTestId('submanage.all.count')).toBeNull();
    answer = () => ({ subscriptions: [] });
    fireEvent.click(screen.getByTestId('submanage.retry'));
    expect(await screen.findByTestId('submanage.empty')).toHaveTextContent('No subscription yet.');
    expect(screen.getByTestId('submanage.all.count')).toHaveTextContent(/^0 entries$/);
  });

  it.each([
    { path: '/subscriptions/manage', all: false },
    { path: '/subscriptions/manage/all', all: true },
  ])('keeps a record that cannot be read to its own row, with a way to try again ($path)', async ({ path, all }) => {
    const { hub } = await page(path, async (hub) => {
      await hub.add(id(0), body({ name: 'Read' }));
      await hub.add(id(1), body({ name: 'Unread' }));
      hub.failGet.set(id(1), new HubError('unavailable', 503));
    });
    // the row counts: only its record is missing
    const two = () =>
      all
        ? expect(screen.getByTestId('submanage.all.count')).toHaveTextContent(/^2 entries$/)
        : expect(figure('all')).toHaveTextContent(/^Subscriptions2$/);
    await waitFor(two);
    const card = within(screen.getByTestId(`subcard.${id(1)}`));
    expect(card.getByTestId('subcard.state')).toHaveTextContent('Not checked yet');
    expect(card.queryByTestId('subcard.actions')).toBeNull();
    expect(within(screen.getByTestId(`subcard.${id(0)}`)).getByTestId('subcard.actions')).toBeVisible();
    const failed = await screen.findByTestId('submanage.failed');
    expect(failed).toHaveTextContent('Not all subscriptions could be loaded');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    hub.failGet.clear();
    fireEvent.click(screen.getByTestId('submanage.retry'));
    await waitFor(() =>
      expect(within(screen.getByTestId(`subcard.${id(1)}`)).getByTestId('subcard.state')).toHaveTextContent(
        /^Logged in$/,
      ),
    );
    expect(screen.queryByTestId('submanage.failed')).toBeNull();
    // the number comes back when that read has ended
    await waitFor(two);
  });

  it('opens through its lazy route', async () => {
    const { t, hub } = await world();
    await seed(hub);
    setPhase(t.store, 'unlocked');
    t.client.on('GET /v1/me/devices', () => ({ devices: [] }));
    mount(t, routes as never, '/subscriptions/manage/all');
    expect(await screen.findByTestId('submanage.all')).toBeVisible();
    await waitFor(() => expect(screen.getByTestId('submanage.all.rows')).toHaveAttribute('data-total', '12'));
  });
});
