// U-WEB-ui-subscriptions (ADR-1892, ADR-1882 as amended on 2026-12-27): "Manage subscriptions" of an active admin of an
// organization: its subscriptions of both providers stand in one list below the own ones of both, with the same card
// and actions - add, log in, name and note, mailbox, log out, remove and move back - and an own
// subscription of either provider moves to the organization. Every failure says what to do; the full list is the page of
// the own ones with the organization in its address. Nobody but an active admin sees anything of it.
import { act as flush, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { REVOKE_URL, type Subscription } from '../../src/core/credentials/subscriptions';
import { Secret } from '../../src/core/crypto/secret';
import { HubError } from '../../src/core/net/signedFetch';
import { setProfile } from '../../src/core/store/slices/me';
import { setLog } from '../../src/core/store/slices/orgs';
import { setPhase } from '../../src/core/store/slices/session';
import { SubscriptionsAllScreen } from '../../src/ui/screens/subscriptions/SubscriptionsAllScreen';
import { newLogin } from '../../src/ui/subscriptions/AddOrgSubscription';
import { OrgChecks } from '../../src/ui/subscriptions/OrgChecks';
import { OrgPicker } from '../../src/ui/subscriptions/OrgPicker';
import { SubscriptionCard } from '../../src/ui/subscriptions/SubscriptionCard';
import { SubscriptionManager, SubscriptionManagerAll } from '../../src/ui/subscriptions/SubscriptionManager';
import { UnlistedLogin } from '../../src/ui/subscriptions/UnlistedLogin';
import { useSubscriptions } from '../../src/ui/subscriptions/useSubscriptions';
import {
  fill,
  manageDevices,
  type ManageWorld,
  manageWorld,
  MINE,
  P1,
  P2,
  P3,
  programBody,
  SEAT,
} from '../core/credentials/manage-hub';
import { A, B, body } from '../core/credentials/sub-hub';
import { MAILBOX as OWN_MAILBOX } from '../core/credentials/world';
import { TS } from '../core/log/world';
import { putVerified } from '../core/records/fixtures';
import { SUMMARY } from '../core/subscriptions/answer';
import { mount } from './chat-world';
import { device } from './device-requests';
import { readBack, readOn } from './reach';

const SECOND_ORG = '0190f000-0000-7000-8000-0000000000e7';
const NAMELESS = '0190f000-0000-7000-8000-0000000000f7';
/** A login of either provider as its device stores it, a stored record of `fill` and the page that ends the login. */
const BOTH = [
  {
    program: 'claude' as const,
    login: (extra: Record<string, unknown> = {}) => body({ email: null, ...extra }),
    place: {},
    known: A,
    end: REVOKE_URL,
    shown: 'Claude',
  },
  {
    program: 'openai' as const,
    login: programBody,
    place: { program: true },
    known: P2,
    end: 'https://chatgpt.com/',
    shown: 'ChatGPT',
  },
];
const FURTHER = '0190f000-0000-7000-8000-0000000000fb';
const PAGES = [
  { path: '/subscriptions/manage', element: <SubscriptionManager /> },
  { path: '/subscriptions/manage/all', element: <SubscriptionManagerAll /> },
  { path: '/subscriptions/all', element: <SubscriptionsAllScreen /> },
];

/** A device that keeps what a stored record holds; without the parallel purposes it takes new subscriptions only. */
const KEEPING = ['subscription_login', 'subscription_parallel', 'program_login', 'program_parallel'];

afterEach(cleanup);

async function page(
  options: Parameters<typeof manageWorld>[0] = {},
  path: string | ((org: string) => string) = '/subscriptions/manage',
  seed: (w: ManageWorld) => Promise<void> = fill,
  locale: 'en' | 'de' = 'en',
) {
  const w = await manageWorld(options);
  await seed(w);
  manageDevices(w, KEEPING);
  const d = device(w.t);
  const mounted = mount(w.t, PAGES, typeof path === 'string' ? path : path(w.t.org), locale);
  return { ...w, d, router: mounted.router };
}

const card = (id: string) => screen.findByTestId(`subcard.${id}`);
/** Opens an entry of the card's menu (or presses its button). */
async function act(id: string, action: string) {
  const found = within(await card(id));
  if (found.queryByTestId(`subcard.${action}`) === null) fireEvent.click(found.getByTestId('subcard.actions.more'));
  fireEvent.click(found.getByTestId(`subcard.${action}`));
  return found;
}
async function entries(id: string): Promise<string[]> {
  const found = within(await card(id));
  fireEvent.click(found.getByTestId('subcard.actions.more'));
  const names = [...found.getByTestId('subcard.actions.menu').querySelectorAll('button')].map(
    (button) => button.textContent!,
  );
  fireEvent.click(found.getByTestId('subcard.actions.more'));
  return names;
}
const rows = (list: string) =>
  [...screen.getByTestId(list).querySelectorAll<HTMLElement>('[data-testid^="subcard.0190"]')].map((row) =>
    row.dataset.testid!.slice('subcard.'.length),
  );

describe('the list of the organization', () => {
  it('shows both providers in one list with the same card, the ones that need attention first', async () => {
    const { t } = await page();
    await screen.findByTestId('orgmanage.list');
    expect(rows('orgmanage.list')).toEqual([P2, P3, P1, A]);
    // the own ones of both providers, too: the ChatGPT login of the own sessions and a further Claude one
    await waitFor(() => expect(rows('submanage.list')).toEqual([SEAT, MINE]));
    expect(within(await card(MINE)).getByTestId('subcard.title')).toHaveTextContent(/^mine@example\.com$/);
    expect(screen.getByRole('list', { name: /^The organization's subscriptions that need/ })).toBeVisible();
    // the only organization is shown at once, without a choice
    expect(screen.queryByTestId('orgmanage.pick')).toBeNull();
    const second = within(await card(P2));
    expect(second.getByTestId('subcard.title')).toHaveTextContent(/^second@example\.com$/);
    expect(second.getByTestId('subcard.detail')).toHaveTextContent(/^Second$/);
    expect(second.getByTestId('subcard.program')).toHaveTextContent(/^ChatGPT$/);
    expect(second.getByTestId('subcard.state')).toHaveTextContent(/^Login needed$/);
    expect(second.queryByTestId('subcard.use-kind')).toBeNull();
    // the primary one is nobody's "own sessions" and is managed like the others
    const first = within(await card(P1));
    expect(first.queryByTestId('subcard.detail')).toBeNull();
    // the card's own words: this login is stored, so it does not say that it was not kept
    expect(first.getByTestId('subcard.same-account')).toHaveTextContent(
      /^Same account as First@example\.com: both share one quota\. Remove one of them\.$/,
    );
    expect(within(await card(P3)).queryByTestId('subcard.same-account')).toBeNull();
    // the same actions for both providers
    for (const id of [P1, A])
      expect(await entries(id)).toEqual([
        'Log in again',
        'Name and note',
        'Mailbox',
        'Move back to me',
        'Log out',
        'Remove',
      ]);
    expect(await entries(SEAT)).toContain('Move to an organization');
    // every row of both lists names its provider
    for (const [id, provider] of [
      [SEAT, 'Claude'],
      [MINE, 'ChatGPT'],
      [A, 'Claude'],
      [P1, 'ChatGPT'],
    ] as const)
      expect(within(await card(id)).getByTestId('subcard.program')).toHaveTextContent(provider);
    // the user's own one of the second provider is managed on its card like every other, also as the own sessions' one
    expect(within(await card(MINE)).getByTestId('subcard.use-kind')).toHaveAttribute('data-use', 'own');
    expect(await entries(MINE)).toEqual([
      'Log in again',
      'Name and note',
      'Use',
      'Mailbox',
      'Move to an organization',
      'Log out',
      'Remove',
    ]);
    expect(screen.queryByTestId('orgmanage.rotation')).toBeNull();
    expect(t.client.of(`GET /v1/orgs/${t.org}/subscriptions`)).toHaveLength(1);
  });

  it('is not there for a plain member, without an organization or with the switch off', async () => {
    for (const options of [{ member: true }, { on: false }]) {
      await page(options);
      await screen.findByTestId('submanage.list');
      expect(screen.queryByTestId('orgmanage')).toBeNull();
      expect(await entries(SEAT)).not.toContain('Move to an organization');
      cleanup();
    }
  });

  it('says loading, the failure with a retry, an empty list and the due rotation', async () => {
    const w = await manageWorld();
    let answer: () => unknown = () => new Promise(() => undefined);
    w.t.client.on(`GET /v1/orgs/${w.t.org}/subscriptions`, () => answer());
    manageDevices(w);
    mount(w.t, PAGES, '/subscriptions/manage');
    expect(await screen.findByTestId('orgmanage.loading')).toBeVisible();
    expect(screen.queryByTestId('orgmanage.add')).toBeNull();
    cleanup();
    answer = () => {
      throw new HubError('unavailable', 503);
    };
    mount(w.t, PAGES, '/subscriptions/manage');
    expect(await screen.findByTestId('orgmanage.failed')).toHaveAttribute('data-code', 'unavailable');
    answer = () => ({ subscriptions: [], rotation_due: true });
    fireEvent.click(screen.getByTestId('orgmanage.retry'));
    expect(await screen.findByTestId('orgmanage.empty')).toHaveTextContent('has no subscription yet');
    // the command with the organization's ID only behind its copy control (calm pages C9)
    expect(screen.getByTestId('orgmanage.rotation')).toHaveTextContent('waits for a rotation');
    expect(screen.getByTestId('orgmanage.rotation')).not.toHaveTextContent(w.t.org);
  });

  it('asks for the organization when there are several, and reads only the chosen one', async () => {
    const w = await manageWorld();
    await fill(w);
    manageDevices(w);
    // a second organization with the same verified log: the user is an admin of it as well
    setProfile(w.t.store, {
      orgs: [
        { org_id: w.t.org, role: 'admin', private: true, default_wg: w.t.wg },
        { org_id: SECOND_ORG, role: 'admin', private: false, default_wg: w.t.wg },
      ],
    });
    setLog(w.t.store, SECOND_ORG, w.t.world.log!);
    mount(w.t, PAGES, '/subscriptions/manage');
    // one closed line however many organizations there are (calm pages C2)
    const toggle = await screen.findByTestId('orgmanage.choose.toggle');
    expect(toggle).toHaveTextContent(/^Choose an organization$/);
    expect(screen.queryByTestId('orgmanage.pick')).toBeNull();
    fireEvent.click(toggle);
    const picker = screen.getByTestId('orgmanage.pick');
    expect(picker).toHaveAttribute('data-chosen', '');
    expect(picker).toHaveTextContent('(private)');
    expect(w.t.client.of(`GET /v1/orgs/${w.t.org}/subscriptions`)).toHaveLength(0);
    fireEvent.click(within(picker).getByTestId(`orgmanage.pick.${w.t.org}`));
    expect(await screen.findByTestId('orgmanage.list')).toBeVisible();
    expect(screen.getByTestId('orgmanage.pick')).toHaveAttribute('data-chosen', w.t.org);
    expect(w.t.client.of(`GET /v1/orgs/${SECOND_ORG}/subscriptions`)).toHaveLength(0);
    // the chosen one is named, also while the choice is closed again
    fireEvent.click(toggle);
    expect(screen.queryByTestId('orgmanage.pick')).toBeNull();
    expect(screen.getByRole('heading', { name: /^Subscriptions of the organization – ./ })).toBeVisible();
    // the target of a move is chosen the same way
    const seat = await act(SEAT, 'move');
    expect(seat.getByTestId('submove.yes')).toBeDisabled();
    fireEvent.click(seat.getByTestId(`submove.org.${w.t.org}`));
    expect(seat.getByTestId('submove.yes')).toBeEnabled();
  });
});

describe('the choice among many organizations', () => {
  it('is searched by the name', async () => {
    const w = await manageWorld();
    const orgs = Array.from({ length: 60 }, (_, index) => `0190f000-0000-7000-8000-0000000007${10 + index}`);
    const choose = vi.fn();
    mount(
      w.t,
      [{ path: '/', element: <OrgPicker orgs={orgs} value={null} onChange={choose} legend="Which" testId="pick" /> }],
      '/',
    );
    const picker = await screen.findByTestId('pick');
    fireEvent.change(within(picker).getByTestId('pick.list.search'), { target: { value: 'no such organization' } });
    expect(within(picker).queryAllByRole('radio')).toHaveLength(0);
    fireEvent.change(within(picker).getByTestId('pick.list.search'), { target: { value: '' } });
    fireEvent.click(within(picker).getAllByRole('radio')[0]!);
    expect(orgs).toContain(choose.mock.calls[0]![0]);
  });

  it('names the chosen one while the search hides it', async () => {
    const w = await manageWorld();
    const orgs = Array.from({ length: 11 }, (_, index) => `0190f000-0000-7000-8000-0000000007${10 + index}`);
    const pick = <OrgPicker orgs={orgs} value={orgs[0]!} onChange={vi.fn()} legend="Which" testId="pick" />;
    mount(w.t, [{ path: '/', element: pick }], '/');
    fireEvent.change(await screen.findByTestId('pick.list.search'), { target: { value: 'no such organization' } });
    expect(screen.getByTestId('pick.list.chosen')).toHaveTextContent('Chosen (1): Organization');
  });

  it('offers check boxes with the name of each, in words while a name is not known', async () => {
    const w = await manageWorld();
    putVerified(w.t, 'org.profile', { author: w.t.me.id }, { name: 'Acme' }, w.t.org);
    const toggle = vi.fn();
    const checks = <OrgChecks id="use" orgs={[w.t.org, SECOND_ORG]} chosen={[SECOND_ORG]} onToggle={toggle} />;
    mount(w.t, [{ path: '/', element: checks }], '/');
    fireEvent.click(await screen.findByRole('checkbox', { name: 'Acme' }));
    expect(toggle).toHaveBeenCalledExactlyOnceWith(w.t.org);
    expect(screen.getByRole('checkbox', { name: 'Organization' })).toBeChecked();
  });
});

describe('the room both lists share on the landing page', () => {
  const seats = (own: number, org: number) => async (w: ManageWorld) => {
    for (let index = 0; index < own; index += 1)
      await w.put(`0190f000-0000-7000-8000-0000000001${10 + index}`, body({ name: `Own ${index}` }), { own: true });
    for (let index = 0; index < org; index += 1)
      await w.put(`0190f000-0000-7000-8000-0000000002${10 + index}`, body({ name: `Seat ${index}` }));
  };

  it.each([
    // own ones, the organization's, the rows shown of each, and whether each list has more
    [2, 9, 2, 5, false, true],
    [2, 5, 2, 5, false, false],
    [7, 1, 7, 0, false, true],
    [10, 10, 7, 0, true, true],
  ])('with %i own and %i of the organization', async (own, org, ownRows, orgRows, moreOwn, moreOrg) => {
    const { t } = await page({}, undefined, seats(own, org));
    await waitFor(() => expect(rows('submanage.list')).toHaveLength(ownRows));
    const section = await screen.findByTestId('orgmanage.overview');
    await waitFor(() => expect(section.querySelectorAll('[data-calm-item]')).toHaveLength(orgRows));
    if (orgRows === 0) expect(screen.queryByTestId('orgmanage.list')).toBeNull();
    await waitFor(() => expect(screen.queryByTestId('submanage.overview.show-all') !== null).toBe(moreOwn));
    const all = screen.queryByTestId('orgmanage.overview.show-all');
    expect(all?.getAttribute('href') ?? null).toBe(moreOrg ? `/subscriptions/manage/all?org=${t.org}` : null);
    if (all !== null) expect(all).toHaveTextContent(`Show all ${org}`);
    // which ones wait stands beside the way to the whole list, whose order is the status
    if (moreOrg)
      expect(screen.getByTestId('orgmanage.order')).toHaveTextContent(
        /^Waiting for a login: 0\.\s*The full list is ordered by status\.$/,
      );
    else expect(screen.queryByTestId('orgmanage.order')).toBeNull();
    // neither list reads more than ten
    for (const path of ['/v1/me/subscriptions', `/v1/orgs/${t.org}/subscriptions`])
      for (const { target } of t.client.of(`GET ${path}`)) expect(target).toContain('&sort=attention&limit=10');
    // adding stays on the page
    expect(screen.getByTestId('orgmanage.add')).toBeEnabled();
  });

  it.each([
    { provider: 'ChatGPT', id: P3 },
    { provider: 'Claude', id: A },
  ])('keeps an open $provider card of the organization when the own list takes its room', async ({ id }) => {
    const w = await page();
    await screen.findByTestId('orgmanage.list');
    await waitFor(() => expect(rows('submanage.list')).toEqual([SEAT, MINE]));
    const open = await act(id, 'edit');
    fireEvent.change(open.getByTestId('subcard.name'), { target: { value: 'Half typed' } });
    // the own list is read again and holds seven now
    await seats(5, 0)(w);
    const list = 'GET /v1/me/subscriptions';
    const answer = w.t.client.routes.get(list)!;
    let release: () => void = () => undefined;
    const late = new Promise<void>((resolve) => (release = resolve));
    w.t.client.on(list, (...sent) => late.then(() => answer(...sent)));
    fireEvent.click((await act(SEAT, 'edit')).getByTestId('subcard.save'));
    // while it is read, the rows of both lists stay
    expect(await screen.findByTestId('submanage.loading')).toBeVisible();
    expect(rows('submanage.list')).toEqual([SEAT, MINE]);
    expect(rows('orgmanage.list')).toEqual([P2, P3, P1, A]);
    release();
    await waitFor(() => expect(rows('submanage.list')).toHaveLength(7));
    await waitFor(() => expect(rows('orgmanage.list')).toEqual([id]));
    expect(open.getByTestId('subcard.name')).toHaveValue('Half typed');
    fireEvent.click(open.getByTestId('subcard.cancel'));
    expect(screen.queryByTestId('orgmanage.list')).toBeNull();
    expect(screen.getByTestId('orgmanage.overview.show-all')).toHaveTextContent('Show all 4');
  });

  it('keeps ten own ones for a person who manages no organization', async () => {
    await page({ on: false }, undefined, seats(11, 0));
    await waitFor(() => expect(rows('submanage.list')).toHaveLength(10));
  });
});

describe('while the list of the organization is read again', () => {
  /** Eight of the organization, more than the landing page shows, the ones of `fill` first. */
  const eight = async (w: ManageWorld) => {
    await fill(w);
    for (let index = 0; index < 4; index += 1)
      await w.put(`0190f000-0000-7000-8000-00000000001${index}`, body({ name: `Seat ${index}` }));
  };
  /** The answers of the list from now on: each waits for `answer` or `fail`, until `restore`. */
  const held = (w: ManageWorld) => {
    const list = `GET /v1/orgs/${w.t.org}/subscriptions`;
    const route = w.t.client.routes.get(list)!;
    let fail: () => void = () => undefined;
    w.t.client.on(list, () => new Promise((_, reject) => (fail = () => reject(new HubError('unavailable', 503)))));
    return { fail: () => fail(), restore: () => w.t.client.on(list, route) };
  };
  const OPEN = [
    { provider: 'ChatGPT', id: P3 },
    { provider: 'Claude', id: A },
  ];

  it.each(OPEN)('keeps its rows and an open $provider card, also when that fails, without a number', async ({ id }) => {
    const w = await page({}, undefined, eight);
    await screen.findByTestId('orgmanage.list');
    await waitFor(() => expect(rows('orgmanage.list')).toHaveLength(5));
    const before = rows('orgmanage.list');
    const all = () => screen.getByTestId('orgmanage.overview.show-all');
    expect(all()).toHaveTextContent(/^Show all 8$/);
    const open = await act(id, 'edit');
    fireEvent.change(open.getByTestId('subcard.name'), { target: { value: 'Half typed' } });
    const answers = held(w);
    fireEvent.click((await act(P2, 'edit')).getByTestId('subcard.save'));
    expect(await screen.findByTestId('orgmanage.loading')).toBeVisible();
    expect(all()).toHaveTextContent(/^Show all$/);
    answers.fail();
    const failed = await screen.findByTestId('orgmanage.failed');
    expect(failed).toHaveTextContent('Not all subscriptions could be loaded');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(all()).toHaveTextContent(/^Show all$/);
    expect(rows('orgmanage.list')).toEqual(before);
    expect(open.getByTestId('subcard.name')).toHaveValue('Half typed');
    answers.restore();
    fireEvent.click(screen.getByTestId('orgmanage.retry'));
    await waitFor(() => expect(all()).toHaveTextContent(/^Show all 8$/));
    expect(screen.queryByTestId('orgmanage.failed')).toBeNull();
    expect(open.getByTestId('subcard.name')).toHaveValue('Half typed');
  });

  it('says why the card kept for its open form could not be read, and keeps what was typed', async () => {
    const seat = (index: number) => `0190f000-0000-7000-8000-0000000008${String(index).padStart(2, '0')}`;
    const w = await page({}, undefined, async (world) => {
      await fill(world);
      for (let index = 1; index <= 10; index += 1) await world.put(seat(index), body({ name: `Seat ${index}` }));
    });
    await screen.findByTestId('orgmanage.list');
    const open = await act(P2, 'edit');
    fireEvent.change(open.getByTestId('subcard.name'), { target: { value: 'Half typed' } });
    // it waits for nobody any more, so the first ones name it no longer: it is read by its ID, and that fails
    w.needs.clear();
    const handle = w.hub.handle.bind(w.hub);
    let failing = true;
    w.hub.handle = (method, id, sent) => {
      if (failing && method === 'GET' && id === P2) throw new HubError('unavailable', 503);
      return handle(method, id, sent);
    };
    const other = rows('orgmanage.list').find((id) => id !== P2)!;
    fireEvent.click((await act(other, 'edit')).getByTestId('subcard.save'));
    const failed = await screen.findByTestId('orgmanage.failed');
    expect(failed).toHaveTextContent('Not all subscriptions could be loaded');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(rows('orgmanage.list')).toContain(P2);
    expect(open.getByTestId('subcard.name')).toHaveValue('Half typed');
    failing = false;
    fireEvent.click(screen.getByTestId('orgmanage.retry'));
    await waitFor(() => expect(screen.queryByTestId('orgmanage.failed')).toBeNull());
    await waitFor(() => expect(screen.queryByTestId('orgmanage.loading')).toBeNull());
    expect(rows('orgmanage.list')).toContain(P2);
    expect(open.getByTestId('subcard.name')).toHaveValue('Half typed');
  });

  it.each(OPEN)('does the same in the full list, where the $provider card passes the filter', async ({ id }) => {
    const w = await page({}, (org) => `/subscriptions/manage/all?org=${org}&state=logged_in`, eight);
    await screen.findByTestId('orgmanage.all.rows');
    expect(rows('orgmanage.all.rows')).toHaveLength(7);
    expect(screen.queryByTestId('orgmanage.all.count')).toBeNull();
    const open = await act(id, 'edit');
    fireEvent.change(open.getByTestId('subcard.name'), { target: { value: 'Half typed' } });
    const answers = held(w);
    fireEvent.click((await act(P1, 'edit')).getByTestId('subcard.save'));
    expect(await screen.findByTestId('orgmanage.loading')).toBeVisible();
    answers.fail();
    expect(await screen.findByTestId('orgmanage.failed')).toHaveAttribute('data-code', 'unavailable');
    expect(rows('orgmanage.all.rows')).toHaveLength(7);
    // the next read says that its login has to be renewed: the filter leaves it out only once the form is closed
    w.needs.set(id, { cause: 'token_refused', blocker: 'manual', since: '2026-01-01T00:00:00.000Z' });
    answers.restore();
    fireEvent.click(screen.getByTestId('orgmanage.retry'));
    await waitFor(() => expect(open.getByTestId('subcard.state')).toHaveTextContent(/^Login needed$/));
    expect(rows('orgmanage.all.rows')).toHaveLength(7);
    expect(open.getByTestId('subcard.name')).toHaveValue('Half typed');
    fireEvent.click(open.getByTestId('subcard.cancel'));
    await waitFor(() => expect(rows('orgmanage.all.rows')).toHaveLength(6));
    expect(rows('orgmanage.all.rows')).not.toContain(id);
  });

  it.each([
    { provider: 'ChatGPT', content: programBody({ name: 'Open' }), program: true },
    { provider: 'Claude', content: body({ name: 'Open' }), program: false },
  ])('keeps an open $provider card that falls behind the first fifty', async ({ content, program }) => {
    const open = '0190f000-0000-7000-8000-000000000001';
    const beside = '0190f000-0000-7000-8000-000000000190';
    const w = await page(
      {},
      (org) => `/subscriptions/manage/all?org=${org}`,
      async (world) => {
        for (let index = 49; index < 100; index += 1)
          await world.put(`0190f000-0000-7000-8000-0000000001${index}`, body({ name: `Seat ${index}` }));
        await world.put(open, content, { program });
        world.needs.set(open, { cause: 'token_refused', blocker: 'manual', since: '2026-01-01T00:00:00.000Z' });
      },
    );
    // the list arrives in one answer, so it starts with its first fifty rows
    expect(await screen.findByTestId('orgmanage.all.rows')).toHaveAttribute('data-shown', '50');
    expect(screen.getByTestId('orgmanage.all.count')).toHaveTextContent(/^52 entries$/);
    expect(rows('orgmanage.all.rows')[0]).toBe(open);
    const card = await act(open, 'edit');
    fireEvent.change(card.getByTestId('subcard.name'), { target: { value: 'Half typed' } });
    // it needs no login any more: the next read puts it last
    w.needs.clear();
    fireEvent.click((await act(beside, 'edit')).getByTestId('subcard.save'));
    await waitFor(() => expect(rows('orgmanage.all.rows').at(-1)).toBe(open));
    // the fifty of the window and the open one, not the row between them
    expect(rows('orgmanage.all.rows')).toHaveLength(51);
    expect(card.getByTestId('subcard.name')).toHaveValue('Half typed');
  });

  it.each([
    { provider: 'ChatGPT', content: programBody({ name: 'Open' }), program: true },
    { provider: 'Claude', content: body({ name: 'Open' }), program: false },
  ])(
    'keeps an open $provider card that falls below a window the reader moved in 300 rows',
    async ({ content, program }) => {
      const open = '0190f000-0000-7000-8000-000000000001';
      const seat = (index: number) => `0190f000-0000-7000-8000-000000001${index}`;
      const need = { cause: 'token_refused', blocker: 'manual', since: '2026-01-01T00:00:00.000Z' };
      const w = await page(
        {},
        (org) => `/subscriptions/manage/all?org=${org}`,
        async (world) => {
          for (let index = 100; index < 399; index += 1) {
            await world.put(seat(index), body({ name: `Seat ${index}` }));
            if (index >= 370) world.needs.set(seat(index), need);
          }
          await world.put(open, content, { program });
          world.needs.set(open, need);
        },
      );
      const list = await screen.findByTestId('orgmanage.all.rows');
      expect(screen.getByTestId('orgmanage.all.count')).toHaveTextContent(/^300 entries$/);
      // the reader scrolls on until the window has left the first rows; it ends before the last ones
      for (let step = 0; step < 7; step += 1) readOn('orgmanage.all.rows');
      expect(list).toHaveAttribute('data-mode', 'anchored');
      const before = rows('orgmanage.all.rows');
      expect(before).toHaveLength(200);
      expect(before).toContain(open);
      expect(before).not.toContain(seat(100));
      const card = await act(open, 'edit');
      fireEvent.change(card.getByTestId('subcard.name'), { target: { value: 'Half typed' } });
      // an open form renders no row more
      expect(rows('orgmanage.all.rows')).toEqual(before);
      // it needs no login any more: the next read puts it last, far below that window
      w.needs.delete(open);
      const beside = await act(before[100]!, 'edit');
      flush(() => card.getByTestId('subcard.name').focus());
      fireEvent.click(beside.getByTestId('subcard.save'));
      // 300 rows are read and rendered again: a busy machine takes longer than the usual second
      await waitFor(() => expect(rows('orgmanage.all.rows').at(-1)).toBe(open), { timeout: 20_000 });
      expect(rows('orgmanage.all.rows')).toHaveLength(201);
      expect(card.getByTestId('subcard.name')).toHaveValue('Half typed');
      expect(card.getByTestId('subcard.name')).toHaveFocus();
      // neither does scrolling back and on
      for (const read of [readBack, readOn, readOn]) {
        read('orgmanage.all.rows');
        expect(rows('orgmanage.all.rows')).toHaveLength(201);
      }
      expect(card.getByTestId('subcard.name')).toHaveValue('Half typed');
      expect(card.getByTestId('subcard.name')).toHaveFocus();
      // closed, the window alone is left
      flush(() => screen.getByRole('searchbox', { name: 'Search subscriptions' }).focus());
      fireEvent.click(card.getByTestId('subcard.cancel'));
      await waitFor(() => expect(rows('orgmanage.all.rows')).toHaveLength(200));
      expect(rows('orgmanage.all.rows')).not.toContain(open);
      expect(list).toHaveAttribute('data-mode', 'anchored');
    },
    60_000,
  );
});

describe('the full list of the organization', () => {
  const many = async (w: ManageWorld) => {
    await fill(w);
    for (let index = 0; index < 8; index += 1) {
      const seat = body({ name: `Seat ${index}`, email: `seat-${index}@example.com` });
      await w.put(`0190f000-0000-7000-8000-00000000080${index}`, seat);
    }
  };

  it('is reached by "Show all" and has search, order and the filters provider and state', async () => {
    const { t, router } = await page({}, '/subscriptions/manage', many);
    fireEvent.click(await screen.findByTestId('orgmanage.overview.show-all'));
    await screen.findByTestId('orgmanage.all.rows');
    expect(router.state.location.search).toBe(`?org=${t.org}`);
    expect(screen.getByTestId('orgmanage.all.count')).toHaveTextContent(/^12 entries$/);
    expect(rows('orgmanage.all.rows')[0]).toBe(P2);
    // a list of its own beside the one of the own subscriptions, whose filters differ
    expect(screen.getByTestId('orgmanage.all').querySelector('[data-list]')).toHaveAttribute(
      'data-list',
      'subscriptions.manage.org',
    );
    fireEvent.change(screen.getByLabelText('Provider'), { target: { value: 'openai' } });
    expect(new Set(rows('orgmanage.all.rows'))).toEqual(new Set([P1, P2, P3]));
    fireEvent.change(screen.getByLabelText('State'), { target: { value: 'login_needed' } });
    expect(rows('orgmanage.all.rows')).toEqual([P2]);
    fireEvent.change(screen.getByLabelText('State'), { target: { value: '' } });
    fireEvent.change(screen.getByTestId('orgmanage.all.sort'), { target: { value: 'name' } });
    expect(rows('orgmanage.all.rows').at(-1)).toBe(P2);
    fireEvent.change(screen.getByLabelText('Provider'), { target: { value: 'claude' } });
    expect(rows('orgmanage.all.rows')).toHaveLength(9);
  });

  it('orders the ones with neither an address nor a name first', async () => {
    const { t } = await page({}, '/subscriptions/manage', async (w) => {
      await fill(w);
      for (const index of [0, 1, 2])
        await w.put(`0190f000-0000-7000-8000-00000000080${index}`, body({ name: null, email: null }));
    });
    cleanup();
    mount(t, PAGES, `/subscriptions/manage/all?org=${t.org}&sort=name`);
    await screen.findByTestId('orgmanage.all.rows');
    expect(new Set(rows('orgmanage.all.rows').slice(0, 3))).toEqual(
      new Set([0, 1, 2].map((index) => `0190f000-0000-7000-8000-00000000080${index}`)),
    );
  });

  it('shows its load state, the empty one, and nothing to a person who is no admin', async () => {
    const w = await manageWorld();
    let answer: () => unknown = () => new Promise(() => undefined);
    w.t.client.on(`GET /v1/orgs/${w.t.org}/subscriptions`, () => answer());
    const path = `/subscriptions/manage/all?org=${w.t.org}`;
    mount(w.t, PAGES, path);
    expect(await screen.findByTestId('orgmanage.loading')).toBeVisible();
    cleanup();
    answer = () => ({ subscriptions: [], rotation_due: false });
    mount(w.t, PAGES, path);
    expect(await screen.findByTestId('orgmanage.empty')).toBeVisible();
    cleanup();
    mount(w.t, PAGES, `/subscriptions/manage/all?org=${SECOND_ORG}`);
    expect(await screen.findByTestId('orgmanage.not-admin')).toHaveTextContent('Only an active admin');
    expect(w.t.client.of(`GET /v1/orgs/${SECOND_ORG}/subscriptions`)).toHaveLength(0);
  });
});

describe('adding a subscription to the organization', () => {
  const start = async (options: { program?: 'claude' | 'openai'; name?: string; note?: string }) => {
    fireEvent.click(await screen.findByTestId('orgmanage.add'));
    if (options.program !== undefined) fireEvent.click(screen.getByTestId(`orgadd.program.${options.program}`));
    fireEvent.change(screen.getByTestId('orgadd.name'), { target: { value: options.name ?? '' } });
    fireEvent.change(screen.getByTestId('orgadd.note'), { target: { value: options.note ?? '' } });
    if (!screen.getByTestId<HTMLButtonElement>('orgadd.start').disabled)
      fireEvent.click(screen.getByTestId('orgadd.start'));
  };

  it('logs a new one of the first provider in on a device of the key', async () => {
    const w = await page();
    const { t, d } = w;
    // a name is optional for both providers, a malformed one is refused
    await start({ name: 'x'.repeat(65) });
    expect(screen.getByTestId('orgadd.start')).toBeDisabled();
    fireEvent.click(screen.getByTestId('orgadd.close'));
    await start({ program: 'claude', name: 'Docs', note: 'for the docs' });
    await waitFor(() => expect(d.sent).toHaveLength(1));
    expect(await d.opened(0)).toMatchObject({ mode: 'manual', name: 'Docs', note: 'for the docs', owner: t.org });
    const reads = t.client.of(`GET /v1/orgs/${t.org}/subscriptions`).length;
    // the device stores the record with the account's address, then ends the login
    const { subscription_id: id } = (await d.opened(0)) as { subscription_id: string };
    await w.put(id, body({ name: 'Docs', email: 'docs@example.com' }));
    await d.respond(0, { step: 'done', email: 'docs@example.com' }, true);
    await waitFor(() => expect(screen.queryByTestId('sublogin.flow')).toBeNull());
    // once for the check of its account, once for the list with the new one
    await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/subscriptions`)).toHaveLength(reads + 2));
  });

  it('logs a further one of the second provider in by its new ID', async () => {
    const { t, d } = await page();
    await start({ program: 'openai', name: ' Third ' });
    await waitFor(() => expect(d.sent).toHaveLength(1));
    const sent = await d.opened(0);
    expect(sent).toMatchObject({ kind: 'openai_subscription', name: 'Third', owner: t.org });
    expect(sent).not.toHaveProperty('note');
    expect(d.sent[0]!.posted).toMatchObject({ slot: sent.subscription_id, org_id: t.org });
    await d.respond(0, { step: 'authorize', url: 'https://auth.example.com/device', user_code: 'ABCD-1234' });
    expect(await screen.findByTestId('openai-login.code')).toHaveTextContent('ABCD-1234');
    fireEvent.click(screen.getByTestId('sublogin.close'));
    expect(screen.queryByTestId('sublogin.flow')).toBeNull();
  });

  it.each(['claude', 'openai'] as const)('gives every new %s login an ID of its own', (program) => {
    const [plain, other] = [newLogin(program, ' ', ''), newLogin(program, '', '')];
    expect(plain).toEqual({ program, mode: 'manual', subscriptionId: expect.stringMatching(/^[0-9a-f-]{36}$/) });
    expect(other.subscriptionId).not.toBe(plain.subscriptionId);
    expect(newLogin(program, '', ' for reviews ')).toMatchObject({ note: 'for reviews' });
  });

  it.each(BOTH)('never replaces the first $program one by a second, also after a failed read', async (side) => {
    const { program, login, place } = side;
    // an organization without any subscription
    const w = await page({}, undefined, () => Promise.resolve());
    await screen.findByTestId('orgmanage.empty');
    await start({ program });
    await waitFor(() => expect(w.d.sent).toHaveLength(1));
    const first = (await w.d.opened(0)) as { subscription_id: string };
    expect(first.subscription_id).toMatch(/^[0-9a-f-]{36}$/);
    // the device stores it, and the list cannot be read again
    await w.put(first.subscription_id, login({ email: 'one@example.com' }), place);
    w.t.client.on(`GET /v1/orgs/${w.t.org}/subscriptions`, () => {
      throw new HubError('unavailable', 503);
    });
    await w.d.respond(0, { step: 'done', ...(program === 'claude' && { email: 'one@example.com' }) }, true);
    expect(await screen.findByTestId('sublogin.unchecked')).toBeVisible();
    fireEvent.click(screen.getByTestId('sublogin.close'));
    expect(await screen.findByTestId('orgmanage.failed')).toBeVisible();
    // the list shown is still the empty one of before
    expect(screen.queryByTestId(`subcard.${first.subscription_id}`)).toBeNull();
    await start({ program });
    await waitFor(() => expect(w.d.sent).toHaveLength(2));
    const second = (await w.d.opened(1)) as { subscription_id: string };
    expect(second.subscription_id).toMatch(/^[0-9a-f-]{36}$/);
    expect(second.subscription_id).not.toBe(first.subscription_id);
    expect(w.d.sent[1]!.posted).toMatchObject({ org_id: w.t.org });
    // the second provider's names its record to the hub as well
    if (program === 'openai') expect(w.d.sent[1]!.posted).toMatchObject({ slot: second.subscription_id });
  });

  it('offers the first provider alone while the hub has no second one', async () => {
    await page({ multiAgent: false });
    fireEvent.click(await screen.findByTestId('orgmanage.add'));
    expect(screen.queryByTestId('orgadd.program.openai')).toBeNull();
    expect(screen.getByTestId('orgadd.name')).toBeVisible();
  });

  it('says why it does not start: no key, no device, a device without the records by ID, a refusal', async () => {
    const w = await page();
    const wraps = w.t.client.routes.get('GET /v1/wraps')!;
    fireEvent.click(await screen.findByTestId('orgmanage.add'));
    w.t.client.on('GET /v1/wraps', () => {
      throw new HubError('unavailable', 503);
    });
    fireEvent.click(screen.getByTestId('orgadd.program.openai'));
    fireEvent.click(screen.getByTestId('orgadd.start'));
    expect(await screen.findByTestId('orgadd.failed')).toHaveAttribute('data-code', 'unavailable');
    w.t.client.on('GET /v1/wraps', wraps);
    // the device answers the check of its keys, but cannot serve the login
    manageDevices(w, []);
    fireEvent.click(screen.getByTestId('orgadd.start'));
    const none = await screen.findByTestId('sublogin.no-device');
    expect(none).toHaveAttribute('data-code', 'device_outdated');
    expect(none).toHaveTextContent('after their next release');
    w.t.client.on('GET /v1/me/devices', () => ({ devices: [], preferred: null }));
    fireEvent.click(screen.getByTestId('sublogin.retry'));
    await waitFor(() =>
      expect(screen.getByTestId('sublogin.no-device')).toHaveTextContent("holds the organization's key"),
    );
    manageDevices(w);
    w.d.refuse(new HubError('request_invalid', 400, { pointers: ['/slot'] }));
    fireEvent.click(screen.getByTestId('sublogin.retry'));
    const failed = await screen.findByTestId('sublogin.failed');
    expect(failed).toHaveAttribute('data-code', 'program_further_off');
    expect(failed).toHaveTextContent('further ones are not switched on');
    w.d.refuse(new HubError('conflict', 409, { reason: 'in_use' }));
    fireEvent.click(screen.getByTestId('sublogin.retry'));
    await waitFor(() => expect(screen.getByTestId('sublogin.failed')).toHaveAttribute('data-code', 'in_use'));
  });

  it.each([
    { ...BOTH[0]!, locale: 'en' as const, words: ['already has a subscription of this account', 'stays stored'] },
    { ...BOTH[1]!, locale: 'de' as const, words: ['bereits ein Abo dieses Kontos', 'bleibt gespeichert'] },
  ])('says that a second login of an account stays where an older hub takes none back ($program)', async (which) => {
    const { program, login, place, known, locale, words } = which;
    const seed = async (world: ManageWorld) => {
      await fill(world);
      const first = login({ name: 'Second', email: 'second@example.com' });
      await world.put(known, first, { ...place, ts: '2026-01-01T00:00:00.000Z' });
    };
    const w = await page({}, undefined, seed, locale);
    await start({ program, name: 'Twin' });
    await waitFor(() => expect(w.d.sent).toHaveLength(1));
    const { subscription_id: id } = (await w.d.opened(0)) as { subscription_id: string };
    await w.put(id, login({ name: 'Twin', email: 'second@example.com' }), place);
    // it can neither remove one state alone nor compare the signature of a write
    w.hub.older = true;
    w.hub.failPut = Array.from({ length: 4 }, () => new HubError('request_invalid', 400, { pointers: [''] }));
    await w.d.respond(0, { step: 'done' }, true);
    const kept = await screen.findByTestId('sublogin.unchecked');
    expect(kept).toHaveAttribute('data-code', 'signature_hub_outdated');
    for (const text of words) expect(kept).toHaveTextContent(text);
    // the check did find the account
    expect(kept).not.toHaveTextContent(/could not be checked|nicht prüfen/);
    expect(await w.opened(id)).toHaveProperty('token');
  });

  it.each(BOTH)('refuses a login of an account the organization already has ($program)', async (which) => {
    const { program, login, place, known, end } = which;
    const w = await page({}, undefined, async (world) => {
      await fill(world);
      const first = login({ name: 'Second', email: 'second@example.com' });
      await world.put(known, first, { ...place, ts: '2026-01-01T00:00:00.000Z' });
    });
    await start({ program, name: 'Twin' });
    await waitFor(() => expect(w.d.sent).toHaveLength(1));
    const sent = (await w.d.opened(0)) as { subscription_id: string };
    await w.put(sent.subscription_id, login({ name: 'Twin', email: 'Second@example.com' }), place);
    // the check that could not be made is made again
    const list = `GET /v1/orgs/${w.t.org}/subscriptions`;
    const answer = w.t.client.routes.get(list)!;
    w.t.client.on(list, () => {
      throw new HubError('unavailable', 503);
    });
    await w.d.respond(0, { step: 'done' }, true);
    expect(await screen.findByTestId('sublogin.unchecked')).toHaveAttribute('data-code', 'unavailable');
    w.t.client.on(list, answer);
    fireEvent.click(screen.getByTestId('sublogin.check'));
    const refused = await screen.findByTestId('sublogin.refused');
    expect(refused).toHaveTextContent('already has a subscription of this account: second@example.com (Second).');
    expect(refused).toHaveTextContent(end);
    expect(w.hub.rows.has(sent.subscription_id)).toBe(false);
    // closing it reads the list again
    const reads = w.t.client.of(list).length;
    fireEvent.click(screen.getByTestId('sublogin.close'));
    await waitFor(() => expect(w.t.client.of(list).length).toBeGreaterThan(reads));
    expect(screen.queryByTestId('sublogin.flow')).toBeNull();
  });

  it.each(BOTH)('names the ones a login was not compared with, and why ($program)', async (which) => {
    const { program, login, place, known, shown } = which;
    const w = await page({}, undefined, async (world) => {
      await fill(world);
      await world.put(known, login({ email: 'third@example.com' }), { ...place, key: world.t.credKey });
      await world.put(NAMELESS, login(), place);
    });
    await start({ program, name: 'Third' });
    await waitFor(() => expect(w.d.sent).toHaveLength(1));
    const sent = (await w.d.opened(0)) as { subscription_id: string };
    await w.put(sent.subscription_id, login({ name: 'Third', email: 'third@example.com' }), place);
    await w.d.respond(0, { step: 'done' }, true);
    const note = await screen.findByTestId('sublogin.not-compared');
    expect(note).toHaveTextContent('whether one of them is of the same account is unknown');
    const items = within(note).getAllByRole('listitem');
    expect(items.map((item) => item.dataset.code)).toEqual(['decrypt_failed', 'no_address']);
    const [item] = items;
    // the short ID; the whole one is its tooltip and its copy (calm pages C9)
    expect(within(item!).getByTitle(known)).toHaveTextContent(known.slice(0, 8));
    expect(note).not.toHaveTextContent(known);
    expect(within(item!).getByTestId('sublogin.not-compared.provider')).toHaveTextContent(shown);
    // the login stays, and closing the note reads the list with it
    expect(w.hub.rows.has(sent.subscription_id)).toBe(true);
    fireEvent.click(screen.getByTestId('sublogin.close'));
    const list = screen.getByTestId('orgmanage.list');
    expect(await within(list).findByTestId(`subcard.${sent.subscription_id}`)).toBeVisible();
    expect(screen.queryByTestId('sublogin.flow')).toBeNull();
  });

  it('keeps silent when it was closed during the check', async () => {
    const w = await page();
    const list = `GET /v1/orgs/${w.t.org}/subscriptions`;
    const answer = w.t.client.routes.get(list)!;
    for (const fails of [false, true]) {
      const index = w.d.sent.length;
      await start({ program: 'openai' });
      await waitFor(() => expect(w.d.sent).toHaveLength(index + 1));
      await screen.findByTestId('openai-login.waiting');
      let end: () => void = () => undefined;
      w.t.client.on(
        list,
        () =>
          new Promise((resolve, reject) => {
            end = () =>
              fails ? reject(new HubError('unavailable', 503)) : resolve({ subscriptions: [], records: [] });
          }),
      );
      await w.d.respond(index, { step: 'done' }, true);
      await screen.findByTestId('sublogin.checking');
      w.t.client.on(list, answer);
      fireEvent.click(screen.getByTestId('sublogin.close'));
      end();
      await new Promise((resolve) => setTimeout(resolve, 0));
      expect(screen.queryByTestId('sublogin.flow')).toBeNull();
      await screen.findByTestId('orgmanage.list');
    }
  });

  it('starts nothing more after it was closed', async () => {
    const w = await page();
    const held: ((answer: unknown) => void)[] = [];
    w.t.client.on('GET /v1/me/devices', () => new Promise((resolve) => held.push(resolve)));
    const waiting = async () => {
      const before = held.length;
      await start({ program: 'openai' });
      await waitFor(() => expect(held.length).toBeGreaterThan(before));
      fireEvent.click(screen.getByTestId('sublogin.close'));
      return held.at(-1)!;
    };
    (await waiting())({ devices: [], preferred: null });
    (await waiting())(Promise.reject(new HubError('unavailable', 503)));
    // the request itself was on its way
    manageDevices(w);
    let answer: (value: unknown) => void = () => undefined;
    w.t.client.on('POST /v1/device-requests', () => new Promise((resolve) => (answer = resolve)));
    await start({ program: 'openai' });
    await waitFor(() => expect(w.t.client.of('POST /v1/device-requests')).toHaveLength(1));
    fireEvent.click(screen.getByTestId('sublogin.close'));
    answer({ state: 'pending' });
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(screen.queryByTestId('sublogin.flow')).toBeNull();
    expect(w.d.sent).toHaveLength(0);
  });

  it('shows nothing of a login the hub took after it was closed', async () => {
    const w = await page();
    const take = w.t.client.routes.get('POST /v1/device-requests')!;
    let go: () => void = () => undefined;
    const held = new Promise<void>((resolve) => (go = resolve));
    w.t.client.on('POST /v1/device-requests', async (...sent) => {
      await held;
      return take(...sent);
    });
    await start({ program: 'openai' });
    await waitFor(() => expect(w.t.client.of('POST /v1/device-requests')).toHaveLength(1));
    fireEvent.click(screen.getByTestId('sublogin.close'));
    go();
    await waitFor(() => expect(w.d.sent).toHaveLength(1));
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(screen.queryByTestId('sublogin.flow')).toBeNull();
    expect(screen.queryByTestId('openai-login.waiting')).toBeNull();
  });
});

describe("the actions of the organization's subscriptions", () => {
  it('compares the login of the primary one without a name, which names no subscription', async () => {
    const { t, d } = await page();
    await act(P1, 'login');
    await waitFor(() => expect(d.sent).toHaveLength(1));
    expect(await d.opened(0)).toEqual({ kind: 'openai_subscription', owner: t.org });
    await screen.findByTestId('openai-login.waiting');
    await d.respond(0, { step: 'done' }, true);
    await waitFor(() => expect(screen.queryByTestId('sublogin.flow')).toBeNull());
  });

  it('logs the primary one in plainly while it has no name, every other one by its ID', async () => {
    const { t, d, put } = await page();
    for (const [index, id] of [P1, P2].entries()) {
      const found = await act(id, 'login');
      await waitFor(() => expect(d.sent).toHaveLength(index + 1));
      fireEvent.click(await found.findByTestId('sublogin.close'));
    }
    expect(await d.opened(0)).toEqual({ kind: 'openai_subscription', owner: t.org });
    expect(d.sent[0]!.posted).not.toHaveProperty('slot');
    expect(await d.opened(1)).toEqual({
      kind: 'openai_subscription',
      owner: t.org,
      subscription_id: P2,
      mode: 'manual',
      extended: true,
    });
    cleanup();
    await put(P1, programBody({ name: 'Main', email: 'first@example.com' }), { program: true, primary: true });
    mount(t, PAGES, '/subscriptions/manage');
    await act(P1, 'login');
    await waitFor(() => expect(d.sent).toHaveLength(3));
    expect(d.sent[2]!.posted).toMatchObject({ slot: P1 });
    await d.respond(2, { step: 'done' }, true);
    await waitFor(() => expect(screen.queryByTestId('sublogin.flow')).toBeNull());
    await act(A, 'login');
    await waitFor(() => expect(d.sent).toHaveLength(4));
    expect(await d.opened(3)).toMatchObject({ subscription_id: A, owner: t.org });
  });

  it.each([
    ['openai', P1],
    ['openai', P2],
    ['openai', MINE],
    ['claude', A],
    ['claude', SEAT],
  ])('sends the login of a stored one of %s (%s) to no device that would drop its mailbox', async (_name, id) => {
    const w = await page();
    manageDevices(w);
    const found = await act(id, 'login');
    expect(await found.findByTestId('sublogin.no-device')).toHaveAttribute('data-code', 'device_outdated');
    expect(w.d.sent).toEqual([]);
    manageDevices(w, KEEPING);
    fireEvent.click(found.getByTestId('sublogin.retry'));
    await waitFor(() => expect(w.d.sent).toHaveLength(1));
  });

  // only an automatic login of a stored record is compared with the account it had
  it.each(
    [['openai-login', P1] as const, ['claude', A] as const].flatMap(([testId, id]) => [
      ['en', testId, id, 'automatic', 'another account was confirmed'] as const,
      ['de', testId, id, 'automatic', 'ein anderes Konto bestätigt'] as const,
      ['en', testId, id, 'manual', 'the device got no usable login'] as const,
      ['de', testId, id, 'manual', 'Das Gerät erhielt keine brauchbare Anmeldung'] as const,
    ]),
  )('says in %s what to do when the device stored nothing (%s, %s, %s)', async (locale, testId, id, mode, words) => {
    const extra = { name: 'Main', mailbox: OWN_MAILBOX };
    const { d } = await page(
      {},
      undefined,
      async (w) => {
        await fill(w);
        if (mode === 'manual') return;
        if (id === P1) await w.put(id, programBody(extra), { program: true, primary: true });
        else await w.put(id, body(extra));
      },
      locale,
    );
    await act(id, 'login');
    await waitFor(() => expect(d.sent).toHaveLength(1));
    // the plain login names no mode: it is a manual one
    expect((await d.opened(0)).mode ?? 'manual').toBe(mode);
    await screen.findByTestId(`${testId}.waiting`);
    await d.respond(0, { step: 'failed', code: 'token_invalid' }, true);
    const failed = await screen.findByTestId(`${testId}.failed`);
    expect(failed).toHaveAttribute('data-code', 'token_invalid');
    expect(failed).toHaveTextContent(words);
  });

  it('logs the primary one in by its ID once it was named, also before the list is read again', async () => {
    const { t, d } = await page();
    const found = await act(P1, 'edit');
    const request = t.client.request.bind(t.client);
    t.client.request = async (...sent: Parameters<typeof request>) =>
      sent[0] === 'GET' && /\/subscriptions(\?|$)/.test(sent[1]) ? new Promise(() => undefined) : request(...sent);
    fireEvent.change(found.getByTestId('subcard.name'), { target: { value: 'The main one' } });
    fireEvent.click(found.getByTestId('subcard.save'));
    await waitFor(() => expect(screen.queryByTestId('subcard.labels')).toBeNull());
    await act(P1, 'login');
    await waitFor(() => expect(d.sent).toHaveLength(1));
    expect(d.sent[0]!.posted).toMatchObject({ slot: P1 });
  });

  // the plain login of the second provider keeps nothing of the primary record, so it is taken only when it surely has
  // neither a name nor a note nor a mailbox; the first provider's login names the record in every case
  it.each(
    [
      { provider: 'openai', id: P1 },
      { provider: 'claude', id: A },
    ].flatMap((one) =>
      (['name', 'note', 'mailbox'] as const).flatMap((field) =>
        (['runs', 'waits', 'got no answer'] as const).map((save) => ({ ...one, field, save })),
      ),
    ),
  )('logs an unnamed one in by its ID while a save of its $field $save ($provider)', async ({ id, field, save }) => {
    const { t, d } = await page({}, undefined, async (world) => {
      await fill(world);
      await world.put(A, body({ email: 'claude@example.com' }));
    });
    await card(id);
    const request = t.client.request.bind(t.client);
    let release: () => void = () => undefined;
    const released = new Promise<void>((resolve) => (release = resolve));
    let puts = 0;
    t.client.request = async (...sent: Parameters<typeof request>) => {
      const [method, target] = sent;
      if (method === 'GET' && /\/subscriptions(\?|$)/.test(target)) return new Promise(() => undefined);
      if (method !== 'PUT' || !target.endsWith(`/${id}`)) return request(...sent);
      puts += 1;
      if (save === 'got no answer') throw new HubError('unavailable', 0);
      await released;
      return request(...sent);
    };
    const other = field === 'name' ? 'note' : 'name';
    for (const typed of save === 'waits' ? [other, field] : [field]) {
      if (typed === 'mailbox') {
        const box = await act(id, 'mailbox.open');
        for (const [part, value] of [
          ['host', 'imap.example.com'],
          ['user', 'box'],
          ['password', 'not-real'],
          ['email', 'box@example.com'],
        ] as const)
          fireEvent.change(box.getByTestId(`submailbox.fields.${part}`), { target: { value } });
        fireEvent.click(box.getByTestId('submailbox.save'));
        if (save === 'got no answer') await box.findByTestId('submailbox.failed');
        else await waitFor(() => expect(puts).toBe(1));
        fireEvent.click(box.getByTestId('submailbox.close'));
        continue;
      }
      const found = await act(id, 'edit');
      fireEvent.change(found.getByTestId(`subcard.${typed}`), { target: { value: 'The main one' } });
      fireEvent.click(found.getByTestId('subcard.save'));
      if (save === 'got no answer') await found.findByTestId('subcard.failed');
      else await waitFor(() => expect(puts).toBe(1));
      fireEvent.click(found.getByTestId('subcard.cancel'));
    }
    await act(id, 'login');
    await waitFor(() => expect(d.sent).toHaveLength(1));
    expect(await d.opened(0)).toMatchObject({ owner: t.org, subscription_id: id });
    release();
    if (save !== 'got no answer') await waitFor(() => expect(puts).toBe(save === 'waits' ? 2 : 1));
  });

  it('changes name and note; one that never had a name may stay without', async () => {
    const { opened, owner } = await page();
    const found = await act(P1, 'edit');
    expect(found.getByTestId('subcard.save')).toBeEnabled();
    fireEvent.change(found.getByTestId('subcard.note'), { target: { value: 'the main one' } });
    fireEvent.click(found.getByTestId('subcard.save'));
    await waitFor(async () => expect(await opened(P1)).toMatchObject({ note: 'the main one' }));
    expect(await opened(P1)).not.toHaveProperty('name');
    const named = await act(P2, 'edit');
    fireEvent.change(named.getByTestId('subcard.name'), { target: { value: '' } });
    expect(named.getByTestId('subcard.save')).toBeDisabled();
    fireEvent.change(named.getByTestId('subcard.name'), { target: { value: 'Reviews' } });
    fireEvent.click(named.getByTestId('subcard.save'));
    await waitFor(async () => expect(await opened(P2)).toMatchObject({ name: 'Reviews' }));
    expect(owner(P2)).toBe('org');
  });

  it.each([
    { provider: 'claude' as const, id: SEAT, name: 'My seat', note: 'the review seat' },
    { provider: 'openai' as const, id: P2, name: 'Second', note: 'for reviews' },
  ])('writes only the label the person changed in the open form ($provider)', async ({ provider, id, name, note }) => {
    const w = await manageWorld();
    await fill(w);
    const read = {
      id,
      provider,
      primary: false,
      status: 'logged_in' as const,
      code: null,
      name,
      note,
      email: 'seat@example.com',
      use: null,
      reading: null,
      failure: null,
      mailbox: null,
      ...(provider === 'openai' && { owned: { org: w.t.org, sameAs: null } }),
    };
    // the record could not be read first, then it was, then another writer changed its note
    const answers: Subscription[] = [
      { ...read, status: 'unchecked', code: 'unavailable', name: null, note: null, email: null },
      read,
      { ...read, note: 'changed meanwhile' },
    ];
    const Page = () => {
      const [index, setIndex] = useState(0);
      return (
        <>
          <button type="button" data-testid="reread" onClick={() => setIndex(index + 1)} />
          <SubscriptionCard item={answers[index]!} onChanged={() => undefined} />
        </>
      );
    };
    mount(w.t, [{ path: '/s', element: <Page /> }], '/s');
    fireEvent.click(await screen.findByTestId('reread'));
    const rename = async (value: string) => {
      fireEvent.change(screen.getByTestId('subcard.name'), { target: { value } });
      fireEvent.click(screen.getByTestId('subcard.save'));
      await waitFor(() => expect(screen.queryByTestId('subcard.labels')).toBeNull());
    };
    await act(id, 'edit');
    expect(screen.getByTestId('subcard.name')).toHaveValue(name);
    expect(screen.getByTestId('subcard.note')).toHaveValue(note);
    await rename('One');
    expect(await w.opened(id)).toMatchObject({ name: 'One', note });
    // the record is read again below the open form: what the person did not see there is not written over
    await act(id, 'edit');
    const changed = { ...(await w.opened(id)), note: 'changed meanwhile' };
    await w.put(id, changed, provider === 'openai' ? { program: true } : { own: true });
    fireEvent.click(screen.getByTestId('reread'));
    expect(screen.getByTestId('subcard.note')).toHaveValue(note);
    await rename('Two');
    expect(await w.opened(id)).toMatchObject({ name: 'Two', note: 'changed meanwhile' });
  });

  const LABELLED = [
    { provider: 'Claude', id: SEAT, own: true, name: 'My seat', note: 'the review seat' },
    { provider: 'ChatGPT', id: P2, own: false, name: 'Second', note: 'for reviews' },
  ];

  it.each(LABELLED)('stores name and note together or neither ($provider)', async ({ id, name, note }) => {
    const w = await page();
    const found = await act(id, 'edit');
    fireEvent.change(found.getByTestId('subcard.name'), { target: { value: 'New' } });
    fireEvent.change(found.getByTestId('subcard.note'), { target: { value: 'a new note' } });
    w.hub.failPut = [new HubError('forbidden', 403)];
    fireEvent.click(found.getByTestId('subcard.save'));
    expect(await found.findByTestId('subcard.failed')).toHaveAttribute('data-code', 'forbidden');
    expect(await w.opened(id)).toMatchObject({ name, note });
    // the row says the name it still has, below it the form stays as it was
    expect(found.getByTestId('subcard.detail')).toHaveTextContent(new RegExp(`^${name}$`));
    expect(found.getByTestId('subcard.note')).toHaveValue('a new note');
    // a name that is set back is no change
    fireEvent.change(found.getByTestId('subcard.name'), { target: { value: name } });
    fireEvent.click(found.getByTestId('subcard.save'));
    await waitFor(() => expect(screen.queryByTestId('subcard.labels')).toBeNull());
    expect(await w.opened(id)).toMatchObject({ name, note: 'a new note' });
    expect(w.hub.puts.filter((put) => put.id === id)).toHaveLength(2);
  });

  it.each(LABELLED)('keeps the open card in a search its new name leaves ($provider)', async (seat) => {
    const { id, own } = seat;
    const w = await page(
      {},
      (org) => `/subscriptions/manage/all${own ? '' : `?org=${org}`}`,
      async (world) => {
        await fill(world);
        // neither its address nor its note holds the name
        const labels = { name: 'Quokka', note: 'for reviews', email: 'labels@example.com' };
        await world.put(id, own ? body(labels) : programBody(labels), own ? { own: true } : { program: true });
      },
    );
    const list = own ? 'submanage.all.rows' : 'orgmanage.all.rows';
    await card(id);
    const search = screen.getByRole('searchbox', { name: 'Search subscriptions' });
    fireEvent.change(search, { target: { value: 'quokka' } });
    expect(rows(list)).toEqual([id]);
    const held = await holdRead(w, id);
    const found = await act(id, 'edit');
    fireEvent.change(found.getByTestId('subcard.name'), { target: { value: 'New' } });
    fireEvent.click(found.getByTestId('subcard.save'));
    await held.begun();
    fireEvent.click(found.getByTestId('subcard.cancel'));
    await act(id, 'edit');
    fireEvent.change(found.getByTestId('subcard.note'), { target: { value: 'a new note' } });
    held.release();
    // the new name is read below the form opened meanwhile, which the search does not match
    await waitFor(() => expect(found.getByTestId('subcard.detail')).toHaveTextContent(/^New$/));
    expect(rows(list)).toEqual([id]);
    expect(found.getByTestId('subcard.note')).toHaveValue('a new note');
    fireEvent.click(found.getByTestId('subcard.cancel'));
    await waitFor(() => expect(screen.queryByTestId(`subcard.${id}`)).toBeNull());
  });

  const MAILBOX = {
    imap_host: 'imap.example.com',
    imap_port: 993,
    imap_user: 'box',
    imap_password: 'not-real',
    email: 'box@example.com',
  };

  /** The full list the subscription stands in. */
  const fullList = (own: boolean) => (org: string) => `/subscriptions/manage/all${own ? '' : `?org=${org}`}`;
  const search = (value: string) =>
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search subscriptions' }), { target: { value } });
  /** Holds the first read of the record that a write makes; the later ones are answered at once. */
  const holdRead = async (w: ManageWorld, id: string) => {
    // the list reads the record as well: it is there first
    await card(id);
    let release: () => void = () => undefined;
    w.hub.heldGet.set(id, new Promise<void>((resolve) => (release = resolve)));
    const asked = vi.spyOn(w.hub.heldGet, 'get');
    const reads = () => asked.mock.calls.filter(([read]) => read === id).length;
    return {
      release: () => release(),
      begun: async () => {
        await waitFor(() => expect(reads()).toBeGreaterThan(0));
        w.hub.heldGet.clear();
      },
    };
  };
  const settle = () => new Promise((resolve) => setTimeout(resolve, 50));

  it.each(LABELLED)('keeps an open card and its focus in a search and filter without it ($provider)', async (seat) => {
    const { id, own, provider } = seat;
    await page({}, fullList(own));
    const found = await act(id, 'edit');
    const field = found.getByTestId('subcard.name');
    fireEvent.change(field, { target: { value: 'Half typed' } });
    flush(() => field.focus());
    const list = own ? 'submanage.all.rows' : 'orgmanage.all.rows';
    fireEvent.change(screen.getByLabelText('Provider'), {
      target: { value: provider === 'Claude' ? 'openai' : 'claude' },
    });
    expect(rows(list)).toContain(id);
    search('no such subscription');
    expect(rows(list)).toEqual([id]);
    expect(found.getByTestId('subcard.name')).toBe(field);
    expect(field).toHaveValue('Half typed');
    expect(field).toHaveFocus();
    fireEvent.click(found.getByTestId('subcard.cancel'));
    await waitFor(() => expect(screen.queryByTestId(`subcard.${id}`)).toBeNull());
  });

  it.each(LABELLED)('writes the later name last when its card came back meanwhile ($provider)', async ({ id, own }) => {
    const w = await page({}, fullList(own));
    const rename = async (value: string) => {
      const found = await act(id, 'edit');
      fireEvent.change(found.getByTestId('subcard.name'), { target: { value } });
      fireEvent.click(found.getByTestId('subcard.save'));
      return found;
    };
    const held = await holdRead(w, id);
    const first = await rename('Earlier');
    await held.begun();
    fireEvent.click(first.getByTestId('subcard.cancel'));
    search('no such subscription');
    await waitFor(() => expect(screen.queryByTestId(`subcard.${id}`)).toBeNull());
    search('');
    await rename('Later');
    await settle();
    held.release();
    await waitFor(() => expect(w.hub.puts.filter((put) => put.id === id)).toHaveLength(2));
    await waitFor(() => expect(screen.queryByTestId('subcard.labels')).toBeNull());
    await settle();
    expect(await w.opened(id)).toMatchObject({ name: 'Later' });
    expect(within(await card(id)).getByTestId('subcard.detail')).toHaveTextContent(/^Later$/);
    expect(screen.queryByTestId('subcard.failed')).toBeNull();
  });

  it.each(LABELLED)('says on the card that came back that the save failed ($provider)', async ({ id, own }) => {
    const w = await page({}, fullList(own));
    const held = await holdRead(w, id);
    w.hub.failPut = [new HubError('forbidden', 403)];
    const first = await act(id, 'edit');
    fireEvent.change(first.getByTestId('subcard.name'), { target: { value: 'Earlier' } });
    fireEvent.click(first.getByTestId('subcard.save'));
    await held.begun();
    fireEvent.click(first.getByTestId('subcard.cancel'));
    search('no such subscription');
    await waitFor(() => expect(screen.queryByTestId(`subcard.${id}`)).toBeNull());
    search('');
    held.release();
    const failed = await within(await card(id)).findByTestId('subcard.failed');
    expect(failed).toHaveAttribute('data-code', 'forbidden');
    expect(failed).toHaveTextContent('Not saved (name “Earlier”): ');
  });

  // an own further subscription of either provider, and one of the organization
  it.each([
    { what: 'mailbox', id: SEAT },
    { what: 'mailbox', id: FURTHER },
    { what: 'mailbox', id: A },
    { what: 'mailbox', id: P2 },
    { what: 'use', id: SEAT },
    { what: 'use', id: FURTHER },
  ])('writes the $what of a subscription after the name that was sent before ($id)', async ({ what, id }) => {
    const w = await page({}, undefined, async (world) => {
      await fill(world);
      const program = id === FURTHER || id === P2;
      const content = { name: 'Boxed', mailbox: MAILBOX };
      const given = program ? programBody({ ...content, email: 'further@example.com' }) : body(content);
      await world.put(id, given, { program, own: id === SEAT || id === FURTHER });
    });
    const held = await holdRead(w, id);
    const found = await act(id, 'edit');
    fireEvent.change(found.getByTestId('subcard.name'), { target: { value: 'New' } });
    fireEvent.click(found.getByTestId('subcard.save'));
    await held.begun();
    fireEvent.click(found.getByTestId('subcard.cancel'));
    if (what === 'mailbox') {
      await act(id, 'mailbox.open');
      fireEvent.click(found.getByTestId('submailbox.remove'));
      // nothing is typed or sent while it waits, but the form can be closed
      expect(found.getByTestId('submailbox.fields.host')).toBeDisabled();
      expect(found.getByTestId('submailbox.save')).toBeDisabled();
      expect(found.getByTestId('submailbox.remove')).toBeDisabled();
      expect(found.getByTestId('submailbox.close')).toBeEnabled();
    } else {
      await act(id, 'use');
      fireEvent.click(found.getByTestId('subuse.shared'));
      fireEvent.click(found.getByTestId(`subuse.org.${w.t.org}`));
      fireEvent.click(found.getByTestId('subuse.save'));
    }
    await settle();
    expect(w.hub.puts.filter((put) => put.id === id)).toHaveLength(0);
    held.release();
    await waitFor(() => expect(w.hub.puts.filter((put) => put.id === id)).toHaveLength(2));
    if (what === 'mailbox') await waitFor(() => expect(screen.queryByTestId('submailbox')).toBeNull());
    else await found.findByTestId('subuse.saved');
    const stored = await w.opened(id);
    expect(stored).toMatchObject({ name: 'New', ...(what === 'use' && { use: { orgs: [w.t.org] } }) });
    if (what === 'mailbox') expect(stored).not.toHaveProperty('mailbox');
  });

  it.each(LABELLED)('locks name and note while they are saved ($provider)', async ({ id }) => {
    const w = await page();
    const found = await act(id, 'edit');
    const [name, note] = [found.getByTestId('subcard.name'), found.getByTestId('subcard.note')];
    const held = await holdRead(w, id);
    w.hub.failPut = [new HubError('forbidden', 403)];
    fireEvent.change(name, { target: { value: 'New' } });
    fireEvent.click(found.getByTestId('subcard.save'));
    await held.begun();
    // text typed now would go with the form that closes
    expect(name).toBeDisabled();
    expect(note).toBeDisabled();
    expect(found.getByTestId('subcard.cancel')).toBeEnabled();
    held.release();
    expect(await found.findByTestId('subcard.failed')).toHaveAttribute('data-code', 'forbidden');
    // nothing was stored: the form is there again with what was typed
    await waitFor(() => expect(name).toBeEnabled());
    expect(name).toHaveValue('New');
    await userEvent.type(note, '!');
    fireEvent.click(found.getByTestId('subcard.save'));
    await waitFor(() => expect(screen.queryByTestId('subcard.labels')).toBeNull());
    const stored = await w.opened(id);
    expect(stored).toMatchObject({ name: 'New' });
    expect(stored.note).toMatch(/!$/);
  });

  it('gives the fields of two open mailbox forms a label of their own', async () => {
    await page();
    const forms = [];
    for (const id of [SEAT, A]) {
      const found = await act(id, 'mailbox.open');
      forms.push(found);
    }
    const ids = forms.map((form) => form.getByTestId('submailbox.fields.host').id);
    expect(new Set(ids).size).toBe(2);
    for (const form of forms)
      for (const field of ['host', 'user', 'password', 'email']) {
        const input = form.getByTestId<HTMLInputElement>(`submailbox.fields.${field}`);
        await userEvent.click(input.labels![0]!);
        expect(input).toHaveFocus();
      }
  });

  it.each(
    LABELLED.flatMap((seat) => [
      { ...seat, fails: true },
      { ...seat, fails: false },
    ]),
  )('changes no form opened after the one it saves ($provider, it fails: $fails)', async (seat) => {
    const { id, name, note, fails } = seat;
    const w = await page();
    const found = await act(id, 'edit');
    let release: () => void = () => undefined;
    w.hub.heldGet.set(id, new Promise<void>((resolve) => (release = resolve)));
    if (fails) w.hub.failPut = [new HubError('forbidden', 403)];
    fireEvent.change(found.getByTestId('subcard.name'), { target: { value: 'New' } });
    fireEvent.change(found.getByTestId('subcard.note'), { target: { value: 'a new note' } });
    fireEvent.click(found.getByTestId('subcard.save'));
    // closed and opened again before it is written
    fireEvent.click(found.getByTestId('subcard.cancel'));
    await act(id, 'edit');
    expect(found.getByTestId('subcard.name')).toHaveValue(name);
    fireEvent.change(found.getByTestId('subcard.note'), { target: { value: 'typed later' } });
    release();
    w.hub.heldGet.clear();
    if (fails) expect(await found.findByTestId('subcard.failed')).toHaveAttribute('data-code', 'forbidden');
    else await waitFor(() => expect(found.getByTestId('subcard.detail')).toHaveTextContent(/^New$/));
    expect(await w.opened(id)).toMatchObject(fails ? { name, note } : { name: 'New', note: 'a new note' });
    // the later form is still open with what was typed there, and writes that alone
    expect(found.getByTestId('subcard.note')).toHaveValue('typed later');
    fireEvent.click(found.getByTestId('subcard.save'));
    await waitFor(() => expect(screen.queryByTestId('subcard.labels')).toBeNull());
    expect(await w.opened(id)).toMatchObject({ name: fails ? name : 'New', note: 'typed later' });
  });

  it.each(LABELLED)('runs the saves of a card one after the other ($provider)', async ({ id }) => {
    const w = await page();
    const found = await act(id, 'edit');
    let release: () => void = () => undefined;
    w.hub.heldGet.set(id, new Promise<void>((resolve) => (release = resolve)));
    fireEvent.change(found.getByTestId('subcard.name'), { target: { value: 'New' } });
    fireEvent.change(found.getByTestId('subcard.note'), { target: { value: 'the older note' } });
    fireEvent.click(found.getByTestId('subcard.save'));
    // the form that sent it sends no second one, a form opened after it does
    expect(found.getByTestId('subcard.save')).toBeDisabled();
    fireEvent.click(found.getByTestId('subcard.cancel'));
    await act(id, 'edit');
    fireEvent.change(found.getByTestId('subcard.note'), { target: { value: 'the later note' } });
    fireEvent.click(found.getByTestId('subcard.save'));
    expect(found.getByTestId('subcard.save')).toBeDisabled();
    release();
    await waitFor(() => expect(screen.queryByTestId('subcard.labels')).toBeNull());
    expect(await w.opened(id)).toMatchObject({ name: 'New', note: 'the later note' });
    // the name and the note of the first save together, then the note of the second one, none of them repeated
    expect(w.hub.puts.filter((put) => put.id === id)).toHaveLength(2);
    expect(screen.queryByTestId('subcard.failed')).toBeNull();
  });

  /** What the page says of a save whose name and note are not stored, and of one that was to remove the note. */
  const NOT_SAVED = {
    en: ['Not saved (name “New”, note “typed first”): ', 'Not saved (the removal of the note): '],
    de: [
      'Nicht gespeichert (Bezeichnung „New“, Notiz „typed first“): ',
      'Nicht gespeichert (das Entfernen der Notiz): ',
    ],
  } as const;

  it.each(
    LABELLED.flatMap((seat) => [
      { ...seat, locale: 'en' as const },
      { ...seat, locale: 'de' as const },
    ]),
  )('says below a later form which save failed ($provider, $locale)', async ({ id, name, locale }) => {
    const w = await manageWorld();
    await fill(w);
    mount(w.t, PAGES, '/subscriptions/manage', locale);
    const found = await act(id, 'edit');
    let release: () => void = () => undefined;
    w.hub.heldGet.set(id, new Promise<void>((resolve) => (release = resolve)));
    // the first save fails, then the note of the second one
    w.hub.failPut = [new HubError('forbidden', 403), new HubError('unavailable', 503)];
    fireEvent.change(found.getByTestId('subcard.name'), { target: { value: 'New' } });
    fireEvent.change(found.getByTestId('subcard.note'), { target: { value: 'typed first' } });
    fireEvent.click(found.getByTestId('subcard.save'));
    fireEvent.click(found.getByTestId('subcard.cancel'));
    await act(id, 'edit');
    expect(found.getByTestId('subcard.name')).toHaveValue(name);
    fireEvent.change(found.getByTestId('subcard.note'), { target: { value: '' } });
    fireEvent.click(found.getByTestId('subcard.save'));
    release();
    await waitFor(() => expect(found.getAllByTestId('subcard.failed')).toHaveLength(2));
    const [first, second] = found.getAllByTestId('subcard.failed');
    expect(first).toHaveAttribute('data-code', 'forbidden');
    expect(first).toHaveTextContent(NOT_SAVED[locale][0].trim());
    expect(second).toHaveAttribute('data-code', 'unavailable');
    expect(second).toHaveTextContent(NOT_SAVED[locale][1].trim());
    // the later form is still open and saves again
    expect(found.getByTestId('subcard.note')).toHaveValue('');
    fireEvent.click(found.getByTestId('subcard.save'));
    await waitFor(() => expect(screen.queryByTestId('subcard.labels')).toBeNull());
    expect(screen.queryByTestId('subcard.failed')).toBeNull();
    expect(await w.opened(id)).not.toHaveProperty('note');
  });

  it.each(LABELLED)('names a logout and a removal that failed ($provider)', async ({ id }) => {
    const w = await page();
    w.hub.failPut = [new HubError('forbidden', 403)];
    const found = await act(id, 'logout');
    expect(await found.findByTestId('subcard.failed')).toHaveTextContent(/^The logout failed: /);
    w.hub.failDelete = new HubError('forbidden', 403);
    await act(id, 'remove');
    fireEvent.click(found.getByTestId('subcard.remove.yes'));
    await waitFor(() => expect(found.getByTestId('subcard.failed')).toHaveTextContent(/^The removal failed: /));
  });

  // an own subscription and one of the organization, of either provider
  it.each([
    { whose: 'own', id: SEAT, write: 'save', locale: 'en', words: /^The mailbox was not saved: / },
    { whose: 'own', id: SEAT, write: 'remove', locale: 'de', words: /^Das Postfach wurde nicht entfernt: / },
    { whose: 'organization', id: A, write: 'save', locale: 'de', words: /^Das Postfach wurde nicht gespeichert: / },
    { whose: 'organization', id: A, write: 'remove', locale: 'en', words: /^The mailbox was not removed: / },
    { whose: 'own', id: MINE, write: 'save', locale: 'en', words: /^The mailbox was not saved: / },
    { whose: 'own', id: MINE, write: 'remove', locale: 'de', words: /^Das Postfach wurde nicht entfernt: / },
    { whose: 'organization', id: P1, write: 'save', locale: 'de', words: /^Das Postfach wurde nicht gespeichert: / },
    { whose: 'organization', id: P1, write: 'remove', locale: 'en', words: /^The mailbox was not removed: / },
  ] as const)('says a mailbox write that failed after its form was closed ($whose, $id, $write)', async (row) => {
    const { whose, id, write, locale, words } = row;
    const w = await page(
      {},
      undefined,
      async (world) => {
        await fill(world);
        const { login, place } = BOTH[id === MINE || id === P1 ? 1 : 0]!;
        const at = { ...place, own: whose === 'own', primary: id === MINE || id === P1 };
        await world.put(id, login({ name: 'Boxed', email: 'boxed@example.com', mailbox: MAILBOX }), at);
      },
      locale,
    );
    const found = await act(id, 'mailbox.open');
    let release: () => void = () => undefined;
    w.hub.heldGet.set(id, new Promise<void>((resolve) => (release = resolve)));
    w.hub.failPut = [new HubError('forbidden', 403)];
    for (const [field, value] of [
      ['host', 'imap.example.org'],
      ['user', 'other'],
      ['password', 'not-real'],
      ['email', 'other@example.org'],
    ] as const)
      fireEvent.change(found.getByTestId(`submailbox.fields.${field}`), { target: { value } });
    fireEvent.click(found.getByTestId(`submailbox.${write}`));
    fireEvent.click(found.getByTestId('submailbox.close'));
    await act(id, 'edit');
    fireEvent.change(found.getByTestId('subcard.name'), { target: { value: 'Half typed' } });
    release();
    const failed = await found.findByTestId('subcard.failed');
    expect(failed).toHaveAttribute('data-code', 'forbidden');
    expect(failed).toHaveTextContent(words);
    expect(await w.opened(id)).toMatchObject({ mailbox: MAILBOX });
    // the later form stays as it is, and the next write of the mailbox takes the failure away
    expect(found.getByTestId('subcard.name')).toHaveValue('Half typed');
    fireEvent.click(found.getByTestId('subcard.cancel'));
    await act(id, 'mailbox.open');
    fireEvent.click(found.getByTestId('submailbox.remove'));
    await waitFor(() => expect(screen.queryByTestId('submailbox')).toBeNull());
    expect(await w.opened(id)).not.toHaveProperty('mailbox');
    expect(screen.queryByTestId('subcard.failed')).toBeNull();
  });

  it.each(LABELLED)('leaves a label with spaces as it is unless the person edits it ($provider)', async (seat) => {
    const { id, own } = seat;
    /** The labels stored after one field of the form is changed to `value`. */
    const saved = async (note: string, field: string, value: string) => {
      const w = await page({}, undefined, async (world) => {
        await fill(world);
        const labels = { name: ' Spaced ', note, email: 'spaced@example.com' };
        await world.put(id, own ? body(labels) : programBody(labels), own ? { own: true } : { program: true });
      });
      const found = await act(id, 'edit');
      fireEvent.change(found.getByTestId(`subcard.${field}`), { target: { value } });
      expect(found.getByTestId('subcard.save')).toBeEnabled();
      fireEvent.click(found.getByTestId('subcard.save'));
      await waitFor(() => expect(screen.queryByTestId('subcard.labels')).toBeNull());
      const stored = await w.opened(id);
      cleanup();
      return stored;
    };
    for (const note of [' for the docs ', '   ']) {
      // an edited field is stored trimmed, the other one is not written
      expect(await saved(note, 'note', ' edited ')).toMatchObject({ name: ' Spaced ', note: 'edited' });
      expect(await saved(note, 'name', ' New ')).toMatchObject({ name: 'New', note });
    }
  });

  it.each(LABELLED)('opens the form with what was written until the record is read ($provider)', async (seat) => {
    const { id, own } = seat;
    const w = await page();
    const found = await act(id, 'edit');
    const list = own ? 'GET /v1/me/subscriptions' : `GET /v1/orgs/${w.t.org}/subscriptions`;
    const answer = w.t.client.routes.get(list)!;
    let release: () => void = () => undefined;
    const late = new Promise<void>((resolve) => (release = resolve));
    w.t.client.on(list, (...sent) => late.then(() => answer(...sent)));
    fireEvent.change(found.getByTestId('subcard.name'), { target: { value: 'New' } });
    fireEvent.change(found.getByTestId('subcard.note'), { target: { value: 'a new note' } });
    fireEvent.click(found.getByTestId('subcard.save'));
    await waitFor(() => expect(screen.queryByTestId('subcard.labels')).toBeNull());
    await act(id, 'edit');
    expect(found.getByTestId('subcard.name')).toHaveValue('New');
    expect(found.getByTestId('subcard.note')).toHaveValue('a new note');
    fireEvent.click(found.getByTestId('subcard.cancel'));
    // once the record is there it counts, also with what another writer changed meanwhile
    const stored = { ...(await w.opened(id)), name: 'Other', note: 'of another writer' };
    await w.put(id, stored, own ? { own: true } : { program: true });
    release();
    await waitFor(() => expect(found.getByTestId('subcard.detail')).toHaveTextContent(/^Other$/));
    await act(id, 'edit');
    expect(found.getByTestId('subcard.name')).toHaveValue('Other');
    expect(found.getByTestId('subcard.note')).toHaveValue('of another writer');
  });

  it.each(LABELLED)('keeps what was written while a search takes the card away ($provider)', async ({ id, own }) => {
    const w = await page({}, fullList(own));
    const found = await act(id, 'edit');
    // the list is not read again before the end
    w.t.client.on(own ? 'GET /v1/me/subscriptions' : `GET /v1/orgs/${w.t.org}/subscriptions`, () => {
      return new Promise(() => undefined);
    });
    fireEvent.change(found.getByTestId('subcard.name'), { target: { value: 'New' } });
    fireEvent.click(found.getByTestId('subcard.save'));
    await waitFor(() => expect(screen.queryByTestId('subcard.labels')).toBeNull());
    search('no such subscription');
    await waitFor(() => expect(screen.queryByTestId(`subcard.${id}`)).toBeNull());
    search('');
    expect((await act(id, 'edit')).getByTestId('subcard.name')).toHaveValue('New');
  });

  it.each([A, P1])('sets the own mailbox of either provider, and its login runs by itself from it (%s)', async (id) => {
    const w = await page();
    manageDevices(w, KEEPING);
    const box = await act(id, 'mailbox.open');
    for (const [field, value] of [
      ['host', 'imap.example.com'],
      ['user', 'box'],
      ['password', 'not-real'],
      ['email', 'box@example.com'],
    ] as const)
      fireEvent.change(box.getByTestId(`submailbox.fields.${field}`), { target: { value } });
    fireEvent.click(box.getByTestId('submailbox.save'));
    await waitFor(async () => expect(await w.opened(id)).toHaveProperty('mailbox.email', 'box@example.com'));
    await waitFor(() => expect(screen.queryByTestId('submailbox')).toBeNull());
    // the list is read again: the row names its mailbox
    await waitFor(async () => within(await card(id)).getByTestId('subcard.details.toggle'));
    await act(id, 'login');
    await waitFor(() => expect(w.d.sent).toHaveLength(1));
    const kind = id === P1 ? { kind: 'openai_subscription' } : {};
    // the primary one as well: a login by its ID keeps what the record holds
    expect(await w.d.opened(0)).toEqual({
      ...kind,
      mode: 'automatic',
      subscription_id: id,
      extended: true,
      owner: w.t.org,
    });
  });

  it.each([SEAT, MINE])('an own login by its mailbox waits for the person at a check for humans (%s)', async (id) => {
    const own = { imap_host: 'imap.example.com', imap_port: 993, imap_user: 'box', imap_password: 'not-real' };
    const extra = { mailbox: { ...own, email: 'box@example.com' } };
    const second = id === MINE;
    const w = await page({}, undefined, async (world) => {
      await fill(world);
      if (second) await world.put(id, programBody(extra), { program: true, own: true, primary: true });
      else await world.put(id, body(extra), { own: true });
    });
    manageDevices(w, [
      ...['subscription_login', 'subscription_parallel', 'subscription_screen'],
      ...['program_login', 'program_parallel', 'program_screen'],
    ]);
    await act(id, 'login');
    await waitFor(() => expect(w.d.sent).toHaveLength(1));
    // the device finds the primary record of the second provider, its mailbox and its address without an ID
    const named = second ? { kind: 'openai_subscription' } : { subscription_id: id };
    expect(await w.d.opened(0)).toEqual({ ...named, mode: 'automatic', extended: true, vnc: true });
  });

  it('logs out with the address of the right provider and removes', async () => {
    const w = await page();
    await act(P2, 'logout');
    expect(await screen.findByTestId('subcard.revoke')).toHaveTextContent('https://chatgpt.com/');
    expect(await w.opened(P2)).toMatchObject({ relogin: 'logged_out', name: 'Second' });
    const gone = await act(P3, 'remove');
    expect(gone.getByTestId('subcard.confirm')).toHaveTextContent("Its members' sessions can no longer use it");
    fireEvent.click(gone.getByTestId('subcard.remove.yes'));
    await waitFor(() => expect(screen.queryByTestId(`subcard.${P3}`)).toBeNull());
    expect(w.hub.rows.has(P3)).toBe(false);
  });

  it.each([
    ['en', 'The platform must be updated first'],
    ['de', 'Die Plattform muss zuerst aktualisiert werden'],
  ] as const)('says at an older hub why the own login of the second provider stays (%s)', async (locale, words) => {
    const w = await page({ older: true }, '/subscriptions/manage/all', fill, locale);
    const own = await act(MINE, 'remove');
    fireEvent.click(own.getByTestId('subcard.remove.yes'));
    const failed = await own.findByTestId('subcard.failed');
    expect(failed).toHaveAttribute('data-code', 'removal_hub_outdated');
    expect(failed).toHaveTextContent(words);
    expect(w.hub.rows.has(MINE)).toBe(true);
  });

  /** An older hub whose figures answer as `answer` says. */
  const older = (answer: () => unknown, path = '/subscriptions/manage/all') =>
    page({ older: true }, path, async (w) => {
      await fill(w);
      w.needs.set(MINE, { cause: 'token_refused', blocker: 'manual', since: TS });
      const figures = w.t.client.routes.get(SUMMARY)!;
      w.t.client.on(SUMMARY, (sent, target) => answer() ?? figures(sent, target.replace(/\?order=.*/, '')));
      setPhase(w.t.store, 'unlocked');
    });
  const MANAGE = ['Log in again', 'Name and note', 'Use', 'Mailbox', 'Move to an organization', 'Log out', 'Remove'];

  it('shows the list of an older hub before its slow figures, and the need when they arrive', async () => {
    let ready = false;
    await older(() => (ready ? undefined : { order: { id: 'o1' } }));
    const own = within(await card(MINE));
    expect(own.getByTestId('subcard.title')).toHaveTextContent('mine@example.com');
    expect(own.getByTestId('subcard.state')).toHaveTextContent('Not checked yet');
    await waitFor(() => expect(rows('submanage.all.rows')).toHaveLength(2));
    // the list is whole, so it is not said to be read while the figures of the hub are still awaited
    expect(screen.queryByTestId('submanage.loading')).toBeNull();
    ready = true;
    await waitFor(() => expect(own.getByTestId('subcard.state')).toHaveTextContent('Login needed'));
  });

  it('keeps "Login needed" and its button while the list of an older hub is read again', async () => {
    let ready = true;
    const w = await older(() => (ready ? undefined : { order: { id: 'o1' } }));
    const own = within(await card(MINE));
    await waitFor(() => expect(own.getByTestId('subcard.state')).toHaveTextContent('Login needed'));
    ready = false;
    const reads = () => w.t.client.of('GET /v1/me/credentials/openai_subscription').length;
    const before = reads();
    const asked = w.t.client.of(SUMMARY).length;
    fireEvent.click((await act(SEAT, 'edit')).getByTestId('subcard.save'));
    await waitFor(() => expect(reads()).toBeGreaterThan(before + 1));
    await waitFor(() => expect(w.t.client.of(SUMMARY).length).toBeGreaterThan(asked + 1));
    await waitFor(() => expect(screen.queryByTestId('submanage.loading')).toBeNull());
    expect(own.getByTestId('subcard.state')).toHaveTextContent('Login needed');
    expect(own.getByTestId('subcard.login')).toBeVisible();
  });

  it('says at a hub without pages that the first ones could not be read, and counts none itself', async () => {
    const { t } = await older(() => undefined, '/subscriptions/manage');
    for (const list of ['submanage', 'orgmanage'])
      expect(await screen.findByTestId(`${list}.failed`)).toHaveAttribute('data-code', 'request_invalid');
    expect(screen.queryByTestId('submanage.overview')).toBeNull();
    const asked = t.client.of('GET /v1/me/subscriptions').map((call) => call.target);
    expect(asked.every((target) => target.includes('limit=10'))).toBe(true);
  });

  describe('the list of every subscription at an older hub', () => {
    const ALL = '/subscriptions/all';
    const NEED = { cause: 'token_refused', blocker: 'manual', since: TS };
    const plain = async (id: string) => {
      await waitFor(() => expect(bare().map((row) => row.dataset.key)).toContain(id));
      return within(bare().find((row) => row.dataset.key === id)!);
    };
    const bare = () => screen.queryAllByTestId('subscriptions.unfigured');
    const choose = (provider: string) =>
      fireEvent.change(screen.getByLabelText('Provider'), { target: { value: provider } });
    const failing = () => {
      // an answer the page cannot use: a failure the read does not ask again, unlike a 503 (`ordered`)
      throw new HubError('unavailable', 200);
    };

    it.each([
      { state: 'pending', answer: () => ({ order: { id: 'o1' } }) },
      { state: 'failing', answer: failing },
    ])('shows names and actions of both providers while the figures are $state', async ({ state, answer }) => {
      let ready = false;
      const w = await older(() => (ready ? undefined : answer()), ALL);
      const first = await plain(SEAT);
      await waitFor(() =>
        expect(first.getByTestId('subscriptions.unfigured.title')).toHaveTextContent('seat@example.com'),
      );
      expect(first.getByTestId('subscriptions.unfigured.state')).toHaveTextContent('logged in');
      expect(first.getByTestId('subscriptions.unfigured.manage')).toHaveAttribute('href', '/subscriptions/manage');
      expect(first.getByTestId('subscriptions.unfigured.limits')).toBeVisible();
      const second = await plain(MINE);
      expect(second.getByTestId('subscriptions.unfigured.title')).toHaveTextContent('mine@example.com');
      expect(second.getByTestId('subscriptions.unfigured.state')).toHaveTextContent('Not checked yet');
      expect(second.getByTestId('subscriptions.unfigured.manage')).toHaveAttribute(
        'href',
        '/subscriptions/access#settings-credentials',
      );
      expect(second.queryByTestId('subscriptions.unfigured.limits')).toBeNull();
      expect(screen.queryByTestId('subscriptions.account')).toBeNull();
      // both readers of the figures asked: the page and the need of the second provider's login
      await waitFor(() => expect(w.t.client.of(SUMMARY).length).toBeGreaterThan(1));
      if (state === 'failing') {
        expect(await screen.findByTestId('subscriptions.load-failed')).toHaveAttribute('data-code', 'unavailable');
        expect(bare()).toHaveLength(2);
        ready = true;
        fireEvent.click(screen.getByTestId('subscriptions.reload'));
      }
      ready = true;
      // the rows with the figures take their place
      await waitFor(() => expect(screen.getAllByTestId('subscriptions.account')).toHaveLength(2));
      expect(bare()).toHaveLength(0);
      if (state === 'pending')
        await waitFor(() => expect(screen.getByTestId('subscriptions.need')).toHaveTextContent('Login needed'));
    });

    it('starts the login a row asks for, and searches and filters without the figures', async () => {
      const w = await older(failing, `${ALL}?waiting=1`);
      expect(await screen.findByTestId('subscriptions.unfigured.unknown')).toHaveTextContent('It is not known');
      expect(bare()).toHaveLength(0);
      cleanup();
      w.needs.set(SEAT, NEED);
      const { router } = mount(w.t, PAGES, `${ALL}?waiting=1`);
      const row = await plain(SEAT);
      await waitFor(() => expect(row.getByTestId('subscriptions.unfigured.title')).toHaveTextContent('seat@'));
      expect(bare()).toHaveLength(1);
      fireEvent.click(row.getByTestId('subscriptions.need.action'));
      expect(await screen.findByTestId('subscriptions.login')).toHaveAttribute('data-key', SEAT);
      await router.navigate(ALL);
      await waitFor(() => expect(bare()).toHaveLength(2));
      expect(screen.getByTestId('subscriptions.unfigured.status')).toBeEmptyDOMElement();
      const region = screen.getByTestId('subscriptions.unfigured.changed');
      expect(region).toHaveAttribute('aria-live', 'polite');
      // no number of the rows, to a screen reader neither: the hub names none
      expect(bare()[0]!.closest('[aria-setsize]')).toHaveAttribute('aria-setsize', '-1');
      choose('openai');
      await waitFor(() => expect(bare().map((found) => found.dataset.key)).toEqual([MINE]));
      expect(router.state.location.search).toBe('?provider=openai');
      const heard = region.firstElementChild;
      expect(heard).toHaveTextContent(/^The list was updated\.$/);
      choose('claude');
      await waitFor(() => expect(bare().map((found) => found.dataset.key)).toEqual([SEAT]));
      // the same words for the next choice stand in a node of their own, so they are heard again
      expect(region).toHaveTextContent(/^The list was updated\.$/);
      expect(region.firstElementChild).not.toBe(heard);
      // which category one counts in is the hub's word
      await router.navigate(`${ALL}?category=view`);
      await waitFor(() => expect(bare()).toHaveLength(0));
      expect(screen.getByTestId('subscriptions.unfigured.none')).toHaveTextContent('No entry loaded so far');
      // said in the live region that stood there before
      expect(screen.getByTestId('subscriptions.unfigured.changed')).toBe(region);
      expect(region).toHaveTextContent(/^No entry loaded so far matches this selection\.$/);
      await router.navigate(ALL);
      await waitFor(() => expect(bare()).toHaveLength(2));
      const search = screen.getByRole('searchbox');
      fireEvent.change(search, { target: { value: 'mine@' } });
      await waitFor(() => expect(bare().map((found) => found.dataset.key)).toEqual([MINE]));
      fireEvent.change(search, { target: { value: 'nobody' } });
      expect(await screen.findByTestId('subscriptions.unfigured.none')).toBeVisible();
    });

    it.each([
      { state: 'pending', answer: () => ({ order: { id: 'o1' } }) },
      { state: 'failing', answer: failing },
    ])('shows new ones of both providers beside the figures while the next are $state', async ({ state, answer }) => {
      let ready = true;
      const w = await page({ older: true }, ALL, async (world) => {
        await world.put(SEAT, body({ name: 'My seat', email: 'seat@example.com' }), { own: true });
        const figures = world.t.client.routes.get(SUMMARY)!;
        world.t.client.on(SUMMARY, (sent, target) =>
          ready ? figures(sent, target.replace(/\?order=.*/, '')) : answer(),
        );
        setPhase(world.t.store, 'unlocked');
      });
      const shown = () =>
        [
          ...document.querySelectorAll<HTMLElement>(
            '[data-testid="subscriptions.account"], [data-testid="subscriptions.unfigured"]',
          ),
        ].map((row) => row.dataset.key);
      await waitFor(() => expect(screen.getAllByTestId('subscriptions.account')).toHaveLength(1));
      ready = false;
      await w.put(A, body({ name: 'Another', email: 'another@example.com' }), { own: true });
      await w.put(MINE, programBody({ email: 'mine@example.com' }), { program: true, own: true, primary: true });
      w.needs.set(A, NEED);
      flush(() =>
        w.t.store.update('notifications', (notifications) => ({
          ...notifications,
          rows: {
            ...notifications.rows,
            signal: {
              notification_id: 'signal',
              kind: 'subscription.attention',
              created_at: '2099-01-01T00:00:00.000Z',
            } as never,
          },
        })),
      );
      // by name among the rows with their figures, which stay
      await waitFor(() => expect(shown()).toEqual([MINE, A, SEAT]));
      expect(bare().map((row) => row.dataset.key)).toEqual([MINE, A]);
      expect(screen.getByTestId('subscriptions.all.count')).toHaveTextContent(/^3 entries$/);
      expect((await plain(MINE)).getByTestId('subscriptions.unfigured.title')).toHaveTextContent('mine@example.com');
      if (state === 'failing') expect(await screen.findByTestId('subscriptions.load-failed')).toBeVisible();
      // in an order by figures behind every row that has one
      await w.router.navigate(`${ALL}?sort=least-free`);
      await waitFor(() => expect(shown()).toEqual([SEAT, MINE, A]));
      await w.router.navigate(`${ALL}?sort=state`);
      await waitFor(() => expect(shown()).toHaveLength(3));
      // the figures know one provider, the new row the other one
      choose('openai');
      await waitFor(() => expect(shown()).toEqual([MINE]));
      // which category a new one counts in and how many wait the hub has not said yet
      await w.router.navigate(`${ALL}?category=view`);
      await waitFor(() =>
        expect(screen.getByTestId('subscriptions.all.none')).toHaveTextContent(
          'No entry loaded so far matches this selection.',
        ),
      );
      await w.router.navigate(`${ALL}?waiting=1`);
      await waitFor(() => expect(shown()).toEqual([A]));
      expect(screen.getByTestId('subscriptions.all.none')).toHaveTextContent('It is not known');
      await w.router.navigate(ALL);
      ready = true;
      if (state === 'failing') fireEvent.click(screen.getByTestId('subscriptions.reload'));
      await waitFor(() => expect(screen.getAllByTestId('subscriptions.account')).toHaveLength(3));
      expect(bare()).toHaveLength(0);
    });

    it('offers the login of a record without a token', async () => {
      const w = await older(failing, '/subscriptions/manage');
      cleanup();
      const { token: _token, ...without } = body({ name: 'My seat', email: 'seat@example.com' });
      await w.put(SEAT, { ...without, relogin: 'logged_out' }, { own: true });
      mount(w.t, PAGES, ALL);
      const row = await plain(SEAT);
      expect(await row.findByTestId('subscriptions.unfigured.state')).toBeVisible();
      fireEvent.click(await row.findByTestId('subscriptions.unfigured.login'));
      expect(await screen.findByTestId('subscriptions.login')).toHaveAttribute('data-key', SEAT);
    });

    it('opens no record of a current hub before its figures', async () => {
      const w = await page({}, ALL, async (world) => {
        await fill(world);
        world.t.client.on(SUMMARY, () => ({ order: { id: 'o1' } }));
        setPhase(world.t.store, 'unlocked');
      });
      await waitFor(() => expect(w.t.client.of('GET /v1/me/subscriptions')).not.toHaveLength(0));
      await waitFor(() => expect(w.t.client.of(SUMMARY).length).toBeGreaterThan(1));
      expect(w.t.client.of(`GET /v1/subscriptions/${SEAT}`)).toHaveLength(0);
      expect(bare()).toHaveLength(0);
      expect(screen.getByTestId('subscriptions.loading')).toBeVisible();
    });
  });

  it('asks an older hub for its figures no more once the page is left', async () => {
    const { t } = await older(() => ({ order: { id: 'o1' } }));
    await card(MINE);
    cleanup();
    await new Promise((resolve) => setTimeout(resolve, 600));
    const asks = t.client.of(SUMMARY).length;
    await new Promise((resolve) => setTimeout(resolve, 600));
    expect(t.client.of(SUMMARY)).toHaveLength(asks);
  });

  it('manages the login of an older hub whose figures fail, without its verdict alone', async () => {
    const w = await older(() => {
      throw new HubError('unavailable', 503);
    });
    const own = within(await card(MINE));
    expect(own.getByTestId('subcard.title')).toHaveTextContent('mine@example.com');
    expect(own.getByTestId('subcard.state')).toHaveTextContent('Not checked yet');
    expect(await entries(MINE)).toEqual(MANAGE);
    expect(screen.queryByTestId('submanage.failed')).toBeNull();
    // that hub compares no signature: the logout is refused, and the login stays as it is
    await act(MINE, 'logout');
    expect(await own.findByTestId('subcard.failed')).toHaveAttribute('data-code', 'signature_hub_outdated');
    expect(await w.opened(MINE)).toHaveProperty('token');
  });

  it('adds the need to the rows a page reads for itself, and names them before', async () => {
    let ready = false;
    const w = await manageWorld({ older: true });
    await fill(w);
    w.needs.set(MINE, { cause: 'token_refused', blocker: 'manual', since: TS });
    const figures = w.t.client.routes.get(SUMMARY)!;
    w.t.client.on(SUMMARY, (sent, target) =>
      ready ? figures(sent, target.replace(/\?order=.*/, '')) : { order: { id: 'o1' } },
    );
    function Rows() {
      const found = useSubscriptions();
      const mine = found.rows?.find((row) => row.key === MINE);
      return (
        <button type="button" onClick={found.reload} data-testid="rows">
          {`${String(mine?.email)} ${String(mine?.status)}`}
        </button>
      );
    }
    mount(w.t, [{ path: '/', element: <Rows /> }], '/');
    const shown = await screen.findByTestId('rows');
    await waitFor(() => expect(shown).toHaveTextContent('mine@example.com measured'));
    ready = true;
    await waitFor(() => expect(shown).toHaveTextContent('mine@example.com login_needed'));
    // read again while the figures are slow: the same version keeps its verdict
    ready = false;
    const reads = () => w.t.client.of('GET /v1/me/credentials/openai_subscription').length;
    const before = reads();
    fireEvent.click(shown);
    await waitFor(() => expect(reads()).toBeGreaterThan(before + 1));
    expect(shown).toHaveTextContent('mine@example.com login_needed');
  });

  it('adds no need of an earlier list to the rows of the list that came just before it', async () => {
    const w = await manageWorld({ older: true });
    await fill(w);
    w.needs.set(MINE, { cause: 'token_refused', blocker: 'manual', since: TS });
    const figures = w.t.client.routes.get(SUMMARY)!;
    // the figures of each read of the list are answered when the test says so
    const answers: (() => void)[] = [];
    w.t.client.on(SUMMARY, async (sent, target) => {
      await new Promise<void>((resolve) => answers.push(resolve));
      return figures(sent, target);
    });
    const listed = w.t.client.routes.get('GET /v1/me/subscriptions')!;
    let gate: Promise<void> = Promise.resolve();
    w.t.client.on('GET /v1/me/subscriptions', async (sent, target) => {
      await gate;
      return listed(sent, target);
    });
    function Rows() {
      const found = useSubscriptions();
      const mine = found.rows?.find((row) => row.key === MINE);
      return (
        <button type="button" onClick={found.reload} data-testid="rows">
          {`${String(mine?.email)} ${String(mine?.status)}`}
        </button>
      );
    }
    mount(w.t, [{ path: '/', element: <Rows /> }], '/');
    const shown = await screen.findByTestId('rows');
    await waitFor(() => expect(shown).toHaveTextContent('mine@example.com measured'));
    await waitFor(() => expect(answers).toHaveLength(1));
    let release: () => void = () => undefined;
    gate = new Promise((resolve) => (release = resolve));
    fireEvent.click(shown);
    const wait = () => new Promise((resolve) => setTimeout(resolve, 50));
    // the next list and then the need of the one before arrive before the page is drawn again
    await flush(async () => {
      release();
      await wait();
      answers[0]!();
      await wait();
    });
    expect(shown).toHaveTextContent('mine@example.com measured');
    // the need the newer list asked for itself is added
    await waitFor(() => expect(answers).toHaveLength(2));
    await flush(async () => answers[1]!());
    await waitFor(() => expect(shown).toHaveTextContent('mine@example.com login_needed'));
  });

  it('links the limits of an own subscription only where the hub serves them by its ID', async () => {
    await page({ older: true }, '/subscriptions/all', async (w) => {
      await fill(w);
      setPhase(w.t.store, 'unlocked');
    });
    await screen.findByTestId('subscriptions.all.rows');
    await waitFor(() => expect(screen.queryByTestId('subscriptions.opening')).toBeNull());
    const linked = (id: string) => {
      const row = screen.getAllByTestId('subscriptions.account').find((found) => found.dataset.key === id)!;
      const toggle = row.querySelector<HTMLButtonElement>('[aria-expanded]')!;
      if (toggle.getAttribute('aria-expanded') !== 'true') fireEvent.click(toggle);
      expect(within(row).getByTestId('subscriptions.account.manage')).toBeVisible();
      return within(row).queryByTestId('subscriptions.account.limits') !== null;
    };
    // an older hub answers the limits of the second provider's own login with `404`
    expect([linked(SEAT), linked(MINE)]).toEqual([true, false]);
  });

  it('removes one that does not open, and offers nothing else for it', async () => {
    const w = await page({}, '/subscriptions/manage', async (found) => {
      await found.put(B, body(), { key: found.t.credKey });
    });
    expect(await entries(B)).toEqual(['Remove']);
    await act(B, 'remove');
    fireEvent.click(screen.getByTestId('subcard.remove.yes'));
    await waitFor(() => expect(w.hub.rows.has(B)).toBe(false));
  });
});

describe('moving a subscription', () => {
  it('moves an own one to the organization and back, and both lists follow', async () => {
    const { owner } = await page();
    const seat = await act(SEAT, 'move');
    expect(seat.getByTestId('submove.text')).toHaveTextContent('its own mailbox');
    // the only organization is chosen already
    expect(seat.getByTestId('submove.org')).not.toHaveAttribute('data-chosen', '');
    fireEvent.click(seat.getByTestId('submove.yes'));
    await waitFor(() => expect(owner(SEAT)).toBe('org'));
    await waitFor(() => expect(rows('orgmanage.list')).toContain(SEAT));
    await waitFor(() => expect(rows('submanage.list')).toEqual([MINE]));
    const back = await act(SEAT, 'move');
    expect(back.getByTestId('submove.text')).toHaveTextContent('moves back to you');
    fireEvent.click(back.getByTestId('submove.yes'));
    await waitFor(() => expect(rows('submanage.list')).toEqual([SEAT, MINE]));
    await waitFor(() => expect(rows('orgmanage.list')).not.toContain(SEAT));
    expect(owner(SEAT)).toBe('me');
  });

  it.each([
    { provider: 'claude', id: SEAT, other: MINE },
    { provider: 'openai', id: MINE, other: SEAT },
  ])('moves the $provider login of the own sessions from its card, and back', async ({ provider, id, other }) => {
    const w = await page({}, undefined, async (world) => {
      await fill(world);
      if (provider === 'claude') await world.put(id, body({ email: 'mine@example.com' }), { own: true, primary: true });
    });
    const found = await act(id, 'move');
    expect(found.getByTestId('submove.text')).toHaveTextContent('no longer have it as your login');
    fireEvent.click(found.getByTestId('submove.yes'));
    await waitFor(() => expect(rows('orgmanage.list')).toContain(id));
    await waitFor(() => expect(rows('submanage.list')).toEqual([other]));
    expect([w.owner(id), w.hub.rows.get(id)!.primary]).toEqual(['org', false]);
    const back = await act(id, 'move');
    fireEvent.click(back.getByTestId('submove.yes'));
    await waitFor(() => expect(rows('submanage.list')).toEqual([SEAT, MINE]));
    expect([w.owner(id), w.hub.rows.get(id)!.primary]).toEqual(['me', true]);
    expect(within(await card(id)).getByTestId('subcard.use-kind')).toHaveTextContent('own sessions');
  });

  it('says why it did not move, and goes on when it is pressed again', async () => {
    const { fail, owner } = await page();
    const found = await act(P2, 'move');
    fail.start = [new HubError('request_invalid', 400, { pointers: ['/subscriptions'] })];
    fireEvent.click(found.getByTestId('submove.yes'));
    expect(found.getByTestId('submove.running')).toBeVisible();
    expect(found.getByTestId('submove.yes')).toBeDisabled();
    const failed = await found.findByTestId('submove.failed');
    expect(failed).toHaveAttribute('data-code', 'not_moved_by_you');
    expect(failed).toHaveTextContent('Only the person who moved');
    // a hub from before 2026-12-27 takes no second login of the program for a person
    fail.start = [new HubError('conflict', 409, { reason: 'exists' })];
    fireEvent.click(found.getByTestId('submove.yes'));
    await waitFor(() => expect(found.getByTestId('submove.failed')).toHaveAttribute('data-code', 'program_exists'));
    fireEvent.click(found.getByTestId('submove.no'));
    expect(screen.queryByTestId('submove')).toBeNull();
    const seat = await act(SEAT, 'move');
    fireEvent.click(seat.getByTestId('submove.no'));
    expect(owner(SEAT)).toBe('me');
  });

  it.each([
    ['en', 'The platform must be updated first', 'Nothing was changed'],
    ['de', 'Die Plattform muss zuerst aktualisiert werden', 'Es wurde nichts geändert'],
  ] as const)('says at an older hub why it neither moves nor changes one (%s)', async (locale, words, nothing) => {
    const w = await page({ older: true }, '/subscriptions/manage/all', fill, locale);
    const { record } = w.hub.rows.get(SEAT)!;
    const seat = await act(SEAT, 'move');
    fireEvent.click(seat.getByTestId('submove.yes'));
    const refused = await seat.findByTestId('submove.failed');
    expect(refused).toHaveAttribute('data-code', 'signature_hub_outdated');
    expect(refused).toHaveTextContent(words);
    expect(refused).toHaveTextContent(nothing);
    fireEvent.click(seat.getByTestId('submove.no'));
    const named = await act(SEAT, 'edit');
    fireEvent.change(named.getByTestId('subcard.name'), { target: { value: 'Renamed' } });
    fireEvent.click(named.getByTestId('subcard.save'));
    const failed = await named.findByTestId('subcard.failed');
    expect(failed).toHaveAttribute('data-code', 'signature_hub_outdated');
    expect(failed).toHaveTextContent(words);
    expect(w.owner(SEAT)).toBe('me');
    expect(w.hub.rows.get(SEAT)!.record).toBe(record);
  });

  it.each([
    ['en', 'was replaced meanwhile', 'Nothing was changed'],
    ['de', 'wurde inzwischen ersetzt', 'Es wurde nichts geändert'],
  ] as const)('says that a login was replaced while it was changed or moved (%s)', async (locale, words, nothing) => {
    const w = await page({}, '/subscriptions/manage/all', fill, locale);
    // deleted and created again: the same ID and the same version, another login
    const replace = (name: string) => async () => {
      w.hub.rows.delete(SEAT);
      await w.put(SEAT, body({ name, email: 'seat@example.com' }), { own: true });
    };
    const named = await act(SEAT, 'edit');
    fireEvent.change(named.getByTestId('subcard.name'), { target: { value: 'Renamed' } });
    w.hub.meanwhile = replace('Created again');
    fireEvent.click(named.getByTestId('subcard.save'));
    const failed = await named.findByTestId('subcard.failed');
    expect(failed).toHaveAttribute('data-code', 'subscription_replaced');
    for (const text of [words, nothing]) expect(failed).toHaveTextContent(text);
    expect((await w.opened(SEAT)).name).toBe('Created again');
    fireEvent.click(named.getByTestId('subcard.cancel'));
    const seat = await act(SEAT, 'move');
    w.before.item = replace('And again');
    fireEvent.click(seat.getByTestId('submove.yes'));
    const refused = await seat.findByTestId('submove.failed');
    expect(refused).toHaveAttribute('data-code', 'subscription_replaced');
    for (const text of [words, nothing]) expect(refused).toHaveTextContent(text);
    expect([w.owner(SEAT), (await w.opened(SEAT)).name]).toEqual(['me', 'And again']);
  });

  it('says that a way back left the own sessions without a login, until the user closes that', async () => {
    const w = await page({}, undefined, async (world) => {
      await fill(world);
      const named = body({ name: 'My seat', email: 'seat@example.com' });
      await world.put(SEAT, named, { own: true, primary: true });
    });
    w.devices.older = true;
    fireEvent.click((await act(SEAT, 'move')).getByTestId('submove.yes'));
    await waitFor(() => expect(rows('orgmanage.list')).toContain(SEAT));
    await waitFor(() => expect(rows('submanage.list')).toEqual([MINE]));
    fireEvent.click((await act(SEAT, 'move')).getByTestId('submove.yes'));
    const said = await screen.findByTestId('submove.no-own-login');
    expect(said).toHaveTextContent('your own sessions have no login of this provider');
    fireEvent.click(screen.getByTestId('submove.close'));
    await waitFor(() => expect(rows('submanage.list')).toEqual([SEAT, MINE]));
    expect(w.hub.rows.get(SEAT)!.primary).toBe(false);
  });

  it('follows a move with `onChanged` where the caller has one list', async () => {
    const w = await manageWorld();
    await fill(w);
    let changed = 0;
    const item = {
      id: SEAT,
      provider: 'claude',
      primary: false,
      status: 'logged_in',
      code: null,
      name: 'My seat',
      note: null,
      email: 'seat@example.com',
      use: { pool: false, orgs: [] },
      reading: null,
      failure: null,
      mailbox: null,
    } as const;
    mount(w.t, [{ path: '/s', element: <SubscriptionCard item={item} onChanged={() => (changed += 1)} /> }], '/s');
    const found = await act(SEAT, 'move');
    fireEvent.click(found.getByTestId('submove.yes'));
    await waitFor(() => expect(changed).toBe(1));
  });

  it('names no provider for a record of one this version does not know, and offers its removal alone', async () => {
    const w = await manageWorld();
    await fill(w);
    // sealed under another key, so nothing but the list names its provider
    await w.put(A, body(), { key: Secret.random() });
    const path = `GET /v1/orgs/${w.t.org}/subscriptions`;
    const answer = (await w.t.client.request('GET', path.slice('GET '.length))) as { subscriptions: { id: string }[] };
    const subscriptions = answer.subscriptions.map((item) => (item.id === A ? { ...item, provider: 'further' } : item));
    w.t.client.on(path, () => ({ ...answer, subscriptions }));
    mount(w.t, PAGES, '/subscriptions/manage');
    const found = within(await card(A));
    expect(found.getByTestId('subcard.program')).toHaveTextContent(/^Provider not reported$/);
    expect(await entries(A)).toEqual(['Remove']);
  });

  it('moves the own login of the second provider like every own one, from its card', async () => {
    const w = await page();
    const found = await act(MINE, 'move');
    expect(found.getByTestId('submove.text')).toHaveTextContent('no longer have it as your login');
    fireEvent.click(found.getByTestId('submove.yes'));
    await waitFor(() => expect(rows('orgmanage.list')).toContain(MINE));
    await waitFor(() => expect(rows('submanage.list')).toEqual([SEAT]));
    expect(w.owner(MINE)).toBe('org');
    // and logs in, is renamed, logged out and removed there; a person's login is compared with none
    cleanup();
    const again = await page();
    const mine = await act(MINE, 'login');
    await waitFor(() => expect(again.d.sent).toHaveLength(1));
    expect(await again.d.opened(0)).toEqual({ kind: 'openai_subscription' });
    const reads = again.t.client.of(`GET /v1/orgs/${again.t.org}/subscriptions`).length;
    await again.d.respond(0, { step: 'done' }, true);
    await waitFor(() => expect(mine.queryByTestId('sublogin.flow')).toBeNull());
    expect(again.t.client.of(`GET /v1/orgs/${again.t.org}/subscriptions`)).toHaveLength(reads);
    const named = await act(MINE, 'edit');
    fireEvent.change(named.getByTestId('subcard.name'), { target: { value: 'Second' } });
    fireEvent.click(named.getByTestId('subcard.save'));
    await waitFor(async () => expect(await again.opened(MINE)).toMatchObject({ name: 'Second' }));
    // a new name is no new login, and the hub, which cannot open the record, is told so
    const written = () =>
      again.t.client
        .of('PUT /v1/me/credentials/openai_subscription')
        .map((call) => (call.body as Record<string, unknown>).same_login);
    expect(written()).toEqual([true]);
    // the next login names neither words nor a record: the device, which stores it, takes them from the one it replaces
    const next = await act(MINE, 'login');
    await waitFor(() => expect(again.d.sent).toHaveLength(2));
    expect(await again.d.opened(1)).toEqual({ kind: 'openai_subscription' });
    await again.d.respond(1, { step: 'done' }, true);
    await waitFor(() => expect(next.queryByTestId('sublogin.flow')).toBeNull());
    // the page itself writes nothing over the record the device stored
    expect(written()).toEqual([true]);
    await act(MINE, 'logout');
    expect(await screen.findByTestId('subcard.revoke')).toHaveTextContent('https://chatgpt.com/');
    await act(MINE, 'remove');
    fireEvent.click(screen.getByTestId('subcard.remove.yes'));
    await waitFor(() => expect(again.hub.rows.has(MINE)).toBe(false));
  });

  it('logs a further own one of the second provider in by its ID, and offers its use', async () => {
    const further = '0190f000-0000-7000-8000-0000000000fb';
    const w = await page({}, undefined, async (world) => {
      await fill(world);
      await world.put(further, programBody({ email: 'further@example.com' }), { program: true, own: true });
    });
    const found = await act(further, 'login');
    await waitFor(() => expect(w.d.sent).toHaveLength(1));
    // never the plain login, which fills the primary record
    expect(await w.d.opened(0)).toEqual({
      kind: 'openai_subscription',
      subscription_id: further,
      mode: 'manual',
      extended: true,
    });
    await w.d.respond(0, { step: 'done' }, true);
    await waitFor(() => expect(found.queryByTestId('sublogin.flow')).toBeNull());
    const shared = await act(further, 'use');
    expect(shared.getByTestId('subuse')).toBeVisible();
  });

  it('says that no device of the user runs the login of the second provider', async () => {
    const w = await page();
    manageDevices(w, []);
    const found = await act(MINE, 'login');
    expect(await found.findByTestId('sublogin.no-device')).toHaveTextContent('No platform device');
  });

  it.each([
    ['claude', SEAT, 'Claude', 'no_address', 'names no address', [MINE]],
    ['openai', MINE, 'ChatGPT', 'decrypt_failed', 'ChatGPT', [SEAT]],
  ] as const)('names what a move of %s was not compared with, until the user closes that', async (...given) => {
    const [provider, moving, shown, code, words, left] = given;
    const w = await page({}, undefined, async (world) => {
      await fill(world);
      if (provider === 'openai') await world.put(P3, programBody(), { program: true, key: world.t.credKey });
      else await world.put(P3, body({ email: null }));
    });
    const found = await act(moving, 'move');
    fireEvent.click(found.getByTestId('submove.yes'));
    const note = await screen.findByTestId('submove.not-compared');
    expect(note).toHaveTextContent('The subscription was moved.');
    expect(within(note).getByTitle(P3)).toBeVisible();
    expect(within(note).getByRole('listitem')).toHaveAttribute('data-code', code);
    expect(within(note).getByRole('listitem')).toHaveTextContent(words);
    expect(within(note).getByTestId('submove.not-compared.provider')).toHaveTextContent(shown);
    expect(w.owner(moving)).toBe('org');
    expect(rows('submanage.list')).toContain(moving);
    fireEvent.click(screen.getByTestId('submove.close'));
    await waitFor(() => expect(rows('submanage.list')).toEqual(left));
    expect(screen.queryByTestId('submove')).toBeNull();
  });
});

describe('the login of a subscription no list names, opened by its ID', () => {
  it("runs an organization's one without a name on a device of its key, headed by the action", async () => {
    const w = await manageWorld();
    await w.put(A, body({ email: null }));
    manageDevices(w, KEEPING);
    const d = device(w.t);
    let closed = 0;
    const login = <UnlistedLogin id={A} onDone={() => undefined} onClose={() => (closed += 1)} />;
    mount(w.t, [{ path: '/', element: login }], '/');
    const shown = within(await screen.findByTestId('subscriptions.login'));
    // never by its ID
    expect(shown.getByRole('heading', { level: 2 })).toHaveTextContent(/^Log in now$/);
    await waitFor(() => expect(d.sent).toHaveLength(1));
    expect(await d.opened(0)).toEqual({ mode: 'manual', subscription_id: A, extended: true, owner: w.t.org });
    fireEvent.click(shown.getByTestId('sublogin.close'));
    expect(closed).toBe(1);
  });

  it('leads nobody away who left before it was found', async () => {
    const w = await manageWorld();
    // the own login of the provider runs on "Model access", where this one would lead
    await w.put(MINE, programBody(), { program: true, own: true, primary: true });
    let release: () => void = () => undefined;
    w.hub.heldGet.set(MINE, new Promise<void>((resolve) => (release = resolve)));
    const login = <UnlistedLogin id={MINE} onDone={() => undefined} onClose={() => undefined} />;
    const pages = [
      { path: '/', element: login },
      { path: '/other', element: <p data-testid="other" /> },
    ];
    const { router } = mount(w.t, pages, '/');
    await flush(async () => router.navigate('/other'));
    expect(screen.getByTestId('other')).toBeInTheDocument();
    await flush(async () => {
      release();
      await new Promise((resolve) => setTimeout(resolve, 50));
    });
    expect(router.state.location.pathname).toBe('/other');
  });
});
