// U-WEB-ui-members-access (ADR-1811): "Konten und Zugänge" on the members page, in jsdom against the org world of
// tests/core/org/world.ts with the hub's answer of `GET /v1/orgs/{org}/access` simulated: the summary of five figures
// with its detail closed until asked for, the column of the member table, a person's details on request, the
// restricted times, singular and plural in English and German, the loading, failure, counting and cut-list states,
// the reads on entry and after a change of the log, no read while the page is hidden, the switch to another
// organization (loading, never the earlier organization's figures) and nothing at all for a member who is no admin.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { ACCESS_PAGES, loadEveryAccess } from '../../src/core/org/access-all';
import { AllMembersScreen } from '../../src/ui/screens/members/AllMembersScreen';
import { MemberAccessScreen } from '../../src/ui/screens/members/MemberAccessScreen';
import { MemberInvitesScreen } from '../../src/ui/screens/members/MemberInvitesScreen';
import { MembersScreen } from '../../src/ui/screens/members/MembersScreen';
import { COUNTING_MS, useAccess } from '../../src/ui/screens/members/AccessParts';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { appStandIn } from './app-stand-in';
import { actor, idOf } from '../core/log/world';
import { orgWorld, type OrgWorld } from '../core/org/world';
import { mount, names } from './org-world';
import { readOn } from './reach';

afterEach(() => vi.useRealTimers());

const T = '2026-01-05T09:00:00.000Z';

/** `further`: members by name beside the three. */
async function accessWorld(as: 'ada' | 'bob' = 'ada', further: readonly string[] = []) {
  const one = await idOf('wg one');
  const w = await orgWorld({
    as,
    setup: async (world, a) => {
      await world.batch(a.ada, [{ type: 'wg_create', wg: one, epoch: 1 }]);
      await world.admitUser(a.ada, a.bob, 'member', { [one]: 'read' });
      await world.admitUser(a.ada, a.cy, 'admin', {});
      for (const name of further) await world.admitUser(a.ada, await actor(name), 'member', {});
    },
  });
  w.client.on(`GET /v1/scopes/${w.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
  return w;
}

interface Options {
  readonly counting?: boolean;
  readonly counted?: boolean;
  readonly access?: { permanent: number; passkeys: number; agents: number; sessions: number };
  readonly withoutCy?: boolean;
  /** Cy as an enabled account without any access. */
  readonly cyBare?: boolean;
  readonly inactive?: { passkeys: number; agents: number };
  readonly nextAfter?: string | null;
  /** Ada's own agent never used: its last use is null, nothing withheld. */
  readonly adaUnused?: boolean;
}

const BARE = {
  enabled: true,
  counts: { passkeys: 0, agents: 0, permanent: 0, sessions: 0 },
  inactive: { passkeys: 0, agents: 0 },
};

function answer(w: OrgWorld, options: Options = {}) {
  const { ada, bob, cy } = w.others;
  const totals = {
    as_of: new Date(Date.now() - 120_000).toISOString(),
    accounts: { total: 3, admins: 2, members: 1 },
    access: options.access ?? { permanent: 5, passkeys: 3, agents: 2, sessions: 8 },
    inactive: options.inactive ?? { passkeys: 1, agents: 2 },
    devices: { org: 1, platform: 2 },
  };
  const members = [
    {
      user_id: ada.id,
      role: 'admin',
      own: true,
      enabled: true,
      joined_at: T,
      registered_at: T,
      restricted: [],
      counts: { passkeys: 1, agents: 1, permanent: 2, sessions: 1 },
      inactive: { passkeys: 1, agents: 0 },
      passkeys: [
        {
          number: 1,
          created_at: T,
          last_used_at: T,
          sessions: 1,
        },
      ],
      agents: [
        { number: 1, kind: 'remote', created_at: T, activated_at: T, last_used_at: options.adaUnused ? null : T },
      ],
    },
    {
      user_id: bob.id,
      role: 'member',
      own: false,
      enabled: true,
      joined_at: T,
      registered_at: null,
      restricted: ['registered_at', 'times'],
      // two sessions listed, five more the hub counted but did not list; a hosted pairing without its times
      counts: { passkeys: 2, agents: 1, permanent: 3, sessions: 7 },
      inactive: { passkeys: 0, agents: 2 },
      passkeys: [
        { number: 1, created_at: null, last_used_at: null, sessions: 7 },
        { number: 2, created_at: null, last_used_at: null, sessions: 0 },
      ],
      agents: [{ number: 1, kind: 'hosted', created_at: null, activated_at: null, last_used_at: null }],
    },
    {
      user_id: cy.id,
      role: 'admin',
      own: false,
      enabled: false,
      joined_at: T,
      registered_at: null,
      restricted: ['registered_at', 'times'],
      counts: null,
      inactive: null,
      passkeys: [],
      agents: [],
      ...(options.cyBare === true ? BARE : {}),
    },
  ];
  for (const member of members) {
    const { ada: own } = w.others;
    const mine = member.user_id === own.id;
    const lists: Record<string, readonly unknown[]> = {
      passkey: member.passkeys,
      agent: member.agents,
      session: Array.from({ length: member.counts?.sessions ?? 0 }, () => ({
        passkey: 1,
        started_at: mine ? T : null,
        expires_at: mine ? '2026-02-04T09:00:00.000Z' : null,
      })),
    };
    w.client.on(`GET /v1/orgs/${w.org}/access/${member.user_id}/entries`, (_body, target) => {
      const kind = new URL(`https://hub.invalid${target}`).searchParams.get('kind')!;
      const entries = lists[kind]!;
      return {
        user_id: member.user_id,
        kind,
        restricted: mine ? [] : ['times'],
        entries,
        next_before: null,
        total: entries.length,
      };
    });
  }
  return {
    org_id: w.org,
    as_of: new Date().toISOString(),
    totals: options.counted === false ? null : totals,
    counting: options.counting ?? false,
    // the figures alone (`detail=false`): the single entries are asked for on their own (`entries`)
    members: (options.withoutCy === true ? members.slice(0, 2) : members).map(
      ({ passkeys: _passkeys, agents: _agents, ...figures }) => figures,
    ),
    next_after: options.nextAfter ?? null,
  };
}

const at = [
  { path: '/o/:org/members', element: <MembersScreen /> },
  { path: '/o/:org/members/all', element: <AllMembersScreen /> },
  { path: '/o/:org/members/invites', element: <MemberInvitesScreen /> },
  { path: '/o/:org/members/:member/access/:kind', element: <MemberAccessScreen /> },
];
const ROUTE = (w: OrgWorld) => `GET /v1/orgs/${w.org}/access`;

function row(w: OrgWorld, who: 'ada' | 'bob' | 'cy'): HTMLElement {
  return screen.getAllByTestId('members.item').find((item) => item.getAttribute('data-member') === w.others[who].id)!;
}

async function overview(): Promise<HTMLElement> {
  return screen.findByTestId('members.accounts.overview');
}

/** Opens a person's access from the row's menu: the dialog. */
function openAccess(member: HTMLElement): HTMLElement {
  fireEvent.click(within(member).getByTestId('members.item.menu.more'));
  fireEvent.click(within(member).getByTestId('members.item.access-open'));
  return screen.getByTestId('members.accounts.dialog');
}

/** Closes the open dialog with its one button. */
function closeAccess(): void {
  fireEvent.click(screen.getByTestId('members.accounts.dialog.dismiss'));
}

describe('accounts and access', () => {
  it('opens with five figures and keeps the split, the inactive items and the devices closed until asked for', async () => {
    const w = await accessWorld();
    w.client.on(ROUTE(w), () => answer(w));
    mount(w, at, `/o/${w.org}/members`);
    const summary = await screen.findByTestId('members.accounts');
    expect(within(summary).getByText('Accounts and access')).toBeInTheDocument();
    const figures = within(await overview()).getByTestId('members.accounts.overview.figures');
    // at most six figures (C14): accounts with the roles as their hint, permanent, passkeys, agents, sessions
    expect(within(figures).getAllByTestId(/^members\.accounts\.overview\.figure\./)).toHaveLength(5);
    expect(within(figures).getByTestId('members.accounts.overview.figure.accounts')).toHaveTextContent(
      'Accounts32 admins · 1 member',
    );
    expect(within(figures).getByTestId('members.accounts.overview.figure.permanent')).toHaveTextContent(
      'Permanent access5',
    );
    const passkeys = within(figures).getByTestId('members.accounts.overview.figure.passkeys');
    expect(passkeys).toHaveTextContent('Passkeys3');
    expect(within(passkeys).getByTestId('members.accounts.mark.passkey')).toHaveClass(
      'rounded-full',
      'bg-theme-access-passkey',
    );
    const agents = within(figures).getByTestId('members.accounts.overview.figure.agents');
    expect(agents).toHaveTextContent('Agents2');
    expect(within(agents).getByTestId('members.accounts.mark.agent')).toHaveClass(
      'rounded-sm',
      'bg-theme-access-agent',
    );
    expect(within(figures).getByTestId('members.accounts.overview.figure.sessions')).toHaveTextContent(
      'Browser sessions8',
    );
    // the detail is closed (C6) and opens on request
    const toggle = within(summary).getByTestId('members.accounts.overview.remainder.toggle');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(within(summary).queryByTestId('members.accounts.detail')).toBeNull();
    fireEvent.click(toggle);
    const detail = within(summary).getByTestId('members.accounts.detail');
    expect(within(detail).getByTestId('members.accounts.split.bar')).toHaveAttribute('aria-hidden', 'true');
    expect(within(detail).getByTestId('members.accounts.split.passkeys')).toHaveTextContent('Passkeys');
    expect(within(detail).getByTestId('members.accounts.inactive')).toHaveTextContent(
      'Counted apart: 1 removed passkey, 2 agents disconnected or not completed',
    );
    const devices = within(detail).getByTestId('members.accounts.devices');
    expect(devices).toHaveTextContent('2 platform devices · 1 organization device');
    expect(within(devices).getByRole('link')).toHaveAttribute('href', `/o/${w.org}/devices`);
    // the time of the count: relative, the exact time on request; the hub's own state of the count
    const asOf = within(summary).getByTestId('members.accounts.as-of');
    expect(asOf).toHaveAttribute('data-counting', 'false');
    expect(within(asOf).getByTestId('members.accounts.as-of.time.toggle')).toBeInTheDocument();
  });

  it.each([
    [
      'one passkey beside many agents keeps its segment',
      { permanent: 101, passkeys: 1, agents: 100, sessions: 0 },
      1,
      23,
    ],
    [
      'one agent beside many passkeys keeps its segment',
      { permanent: 101, passkeys: 100, agents: 1, sessions: 0 },
      23,
      1,
    ],
    ['no access draws no bar', { permanent: 0, passkeys: 0, agents: 0, sessions: 0 }, 0, 0],
  ])('draws the split bar: %s', async (_name, access, passkey, agent) => {
    const w = await accessWorld();
    w.client.on(ROUTE(w), () => answer(w, { access }));
    mount(w, at, `/o/${w.org}/members`);
    const summary = await screen.findByTestId('members.accounts');
    fireEvent.click(within(await overview()).getByTestId('members.accounts.overview.remainder.toggle'));
    const bar = within(summary).queryByTestId('members.accounts.split.bar');
    if (passkey + agent === 0) {
      expect(bar).toBeNull();
      return;
    }
    const segments = [...bar!.children];
    expect(segments.filter((segment) => segment.className.includes('access-passkey'))).toHaveLength(passkey);
    expect(segments.filter((segment) => segment.className.includes('access-agent'))).toHaveLength(agent);
  });

  it('puts the figures into the member rows and opens a person on request', async () => {
    const w = await accessWorld();
    names(w, { [w.others.bob.id]: 'Bob', [w.others.ada.id]: 'Ada' });
    w.client.on(ROUTE(w), () => answer(w));
    mount(w, at, `/o/${w.org}/members`);
    await screen.findAllByTestId('members.item.permanent');
    const bob = row(w, 'bob');
    // one cell per row: permanent (passkeys + agents) · sessions, named by its own label on a phone (KOR-35)
    const figures = within(bob).getByTestId('members.item.permanent');
    expect(figures).toHaveTextContent(/^3 \(2 \+ 1\) · 7$/);
    expect(figures).toHaveAttribute('data-label', 'Access');
    expect(within(bob).queryByTestId('members.item.passkeys')).toBeNull();
    expect(screen.getAllByRole('columnheader').map((head) => head.textContent)).toContain(
      'Permanent (passkeys + agents) · sessions',
    );
    expect(within(row(w, 'cy')).getByTestId('members.item.permanent')).toHaveTextContent('Disabled');
    // the existing row actions stay
    expect(within(bob).getByTestId('members.item.menu.more')).toBeInTheDocument();
    // the details of another member in a dialog from the row's menu: numbered passkeys without times, its sessions in
    // a disclosure; the row itself holds only the figures (KOR-35)
    expect(within(bob).queryByTestId('members.accounts.detail.body')).toBeNull();
    const dialog = openAccess(bob);
    expect(dialog).toHaveAttribute('role', 'dialog');
    expect(within(dialog).getByText('Access of Bob')).toBeInTheDocument();
    expect(within(dialog).getByTestId('members.accounts.dialog.summary')).toHaveTextContent(
      'Bob: 3 permanent accesses, 2 passkeys and 1 connected agent; 7 valid browser sessions',
    );
    const body = within(dialog).getByTestId('members.accounts.detail.body');
    expect(within(body).getByTestId('members.accounts.detail.registered')).toHaveTextContent(
      'Registration date visible only to the person',
    );
    expect(within(body).getByTestId('members.accounts.detail.joined')).toBeInTheDocument();
    // the workgroups stay in the row's own column, never a second time in its details (E-61)
    expect(within(body).queryByText(/Workgroups/)).toBeNull();
    const passkeys = await within(body).findAllByTestId('members.accounts.detail.passkey');
    expect(passkeys.map((item) => item.textContent)).toEqual([
      expect.stringContaining('Passkey 17 sessions'),
      expect.stringContaining('Passkey 20 sessions'),
    ]);
    expect(within(passkeys[0]!).getAllByText('Private')).toHaveLength(2);
    // each list is the calm card table: a head from `md`, on a phone each time names its column itself
    const entries = within(body).getByTestId('members.accounts.detail.passkey-table');
    expect(entries).toHaveAttribute('data-layout', 'card');
    expect(
      within(entries)
        .getAllByRole('columnheader')
        .map((head) => head.textContent),
    ).toEqual(['Access', 'Set up', 'Last used']);
    expect(within(passkeys[0]!).getByText('Set up')).toHaveClass('md:hidden');
    // an agent whose times the hub withheld: neither activation nor setup is shown
    const pairing = await within(body).findByTestId('members.accounts.detail.agent');
    expect(pairing).toHaveTextContent('Hosted orchestrator');
    expect(within(pairing).getAllByText('Private')).toHaveLength(2);
    const sessions = within(body).getByTestId('members.accounts.detail.sessions.toggle');
    expect(sessions).toHaveTextContent('7 valid browser sessions');
    fireEvent.click(sessions);
    expect(await within(body).findAllByTestId('members.accounts.detail.session')).toHaveLength(7);
    expect(within(body).getByTestId('members.accounts.detail.session-table')).toHaveAttribute('data-layout', 'card');
    // the whole list stands here, so no link leads to another page
    expect(within(body).queryByTestId('members.accounts.sessions.show-all')).toBeNull();
    expect(within(body).getByTestId('members.accounts.detail.inactive')).toHaveTextContent(
      '2 agents disconnected or not completed',
    );
    closeAccess();
    expect(screen.queryByTestId('members.accounts.dialog')).toBeNull();
    // the own account: every time, how the agent is connected
    const own = within(openAccess(row(w, 'ada'))).getByTestId('members.accounts.detail.body');
    expect(await within(own).findByTestId('members.accounts.detail.agent')).toHaveTextContent('Agent 1');
    expect(within(own).getByTestId('members.accounts.detail.agent')).toHaveTextContent('Connected remotely');
    expect(within(own).queryByText('Private')).toBeNull();
    // a time in a list is relative, its exact local time a button away (keyboard and touch, C7)
    const used = within(own).getByTestId('members.accounts.detail.agent.used');
    fireEvent.click(within(used).getByTestId('members.accounts.detail.agent.used.toggle'));
    expect(within(used).getByTestId('members.accounts.detail.agent.used.exact')).toBeInTheDocument();
    expect(within(own).getByTestId('members.accounts.detail.inactive')).toHaveTextContent('1 removed passkey');
    closeAccess();
    // a disabled account says so and lists nothing; when it joined this organization is still given
    const cyDialog = openAccess(row(w, 'cy'));
    expect(within(cyDialog).getByTestId('members.accounts.dialog.summary')).toHaveTextContent('account disabled');
    const disabled = within(cyDialog).getByTestId('members.accounts.detail.body');
    expect(within(disabled).getByTestId('members.accounts.detail.disabled')).toBeInTheDocument();
    expect(within(disabled).getByTestId('members.accounts.detail.joined')).toBeInTheDocument();
  });

  it('says so for an enabled account without any access and for totals without removed access', async () => {
    const w = await accessWorld();
    w.client.on(ROUTE(w), () => answer(w, { cyBare: true, inactive: { passkeys: 0, agents: 0 } }));
    mount(w, at, `/o/${w.org}/members`);
    const summary = await screen.findByTestId('members.accounts');
    fireEvent.click(within(await overview()).getByTestId('members.accounts.overview.remainder.toggle'));
    expect(within(summary).getByTestId('members.accounts.inactive')).toHaveTextContent(
      'No removed passkey and no disconnected agent',
    );
    const cy = row(w, 'cy');
    expect(within(cy).getByTestId('members.item.permanent')).toHaveTextContent('0 (0 + 0) · 0');
    const body = within(openAccess(cy)).getByTestId('members.accounts.detail.body');
    expect(within(body).getByTestId('members.accounts.detail.none')).toHaveTextContent('No active access');
    expect(within(body).getByText('No valid browser session')).toBeInTheDocument();
    expect(within(body).getByTestId('members.accounts.detail.inactive')).toHaveTextContent(
      'No removed passkey and no disconnected agent',
    );
  });

  it('orders every member by a figure of the hub on the list page, an unknown one below every number', async () => {
    const w = await accessWorld();
    w.client.on(ROUTE(w), () => answer(w, { withoutCy: true }));
    mount(w, at, `/o/${w.org}/members/all?sort=access-permanent`);
    await screen.findAllByTestId('members.item.permanent');
    const order = () => screen.getAllByTestId('members.item').map((item) => item.getAttribute('data-member'));
    // a number column orders descending first: Bob 3, Ada 2, Cy not sent
    expect(order()).toEqual([w.others.bob.id, w.others.ada.id, w.others.cy.id]);
  });

  it('asks on the members page for the figures of the rows it shows alone, and offers no order by them', async () => {
    const w = await accessWorld();
    w.client.on(ROUTE(w), () => answer(w));
    mount(w, at, `/o/${w.org}/members`);
    await screen.findAllByTestId('members.item.permanent');
    const query = new URL(`https://hub.invalid${w.client.of(ROUTE(w))[0]!.target}`).searchParams;
    expect(query.get('detail')).toBe('false');
    expect(new Set(query.get('members')!.split(','))).toEqual(
      new Set(screen.getAllByTestId('members.item').map((item) => item.getAttribute('data-member'))),
    );
    expect(
      screen.getAllByTestId('members.list.sort').some((button) => button.dataset.column === 'access-permanent'),
    ).toBe(false);
  });

  it('shows the first ten passkeys of a member and leads to all of them, read page by page', async () => {
    const w = await accessWorld();
    names(w, { [w.others.bob.id]: 'Bob' });
    w.client.on(ROUTE(w), () => answer(w));
    mount(w, at, `/o/${w.org}/members`);
    await screen.findAllByTestId('members.item.permanent');
    const passkey = (number: number) => ({ number, created_at: null, last_used_at: null, sessions: 0 });
    const entries = `GET /v1/orgs/${w.org}/access/${w.others.bob.id}/entries`;
    w.client.on(entries, (_body, target) => {
      const query = new URL(`https://hub.invalid${target}`).searchParams;
      const limit = query.get('limit') === '10' ? 10 : 100;
      const from = query.has('before') ? limit : 0;
      return {
        user_id: w.others.bob.id,
        kind: query.get('kind'),
        restricted: ['times'],
        entries:
          query.get('kind') === 'passkey'
            ? Array.from({ length: Math.min(limit, 120 - from) }, (_, index) => passkey(from + index + 1))
            : [],
        next_before: from === 0 ? 'next' : null,
        total: 120,
      };
    });
    const dialog = openAccess(row(w, 'bob'));
    expect(await within(dialog).findAllByTestId('members.accounts.detail.passkey')).toHaveLength(10);
    const all = within(dialog).getByTestId('members.accounts.passkeys.show-all');
    expect(all).toHaveTextContent('Show all 120');
    fireEvent.click(all);
    expect(await screen.findByTestId('members.access-list.title')).toHaveTextContent(/^Passkeys of Bob/);
    await screen.findAllByTestId('members.accounts.detail.passkey');
    expect(screen.getByTestId('members.access-list.back')).toHaveAttribute('href', `/o/${w.org}/members`);
    for (let step = 0; step < 6 && !w.client.of(entries).at(-1)!.target.includes('before='); step += 1)
      readOn('members.access-list.rows');
    await waitFor(() =>
      expect(w.client.of(entries).at(-1)!.target.split('?')[1]).toBe('kind=passkey&limit=100&sort=oldest&before=next'),
    );
  });

  it('names the total of the hub, also above the bound of the searched lists', async () => {
    const w = await accessWorld();
    w.client.on(ROUTE(w), () => answer(w));
    mount(w, at, `/o/${w.org}/members`);
    await screen.findAllByTestId('members.item.permanent');
    w.client.on(`GET /v1/orgs/${w.org}/access/${w.others.bob.id}/entries`, (_body, target) => ({
      user_id: w.others.bob.id,
      kind: new URL(`https://hub.invalid${target}`).searchParams.get('kind'),
      restricted: ['times'],
      entries: target.includes('kind=passkey')
        ? Array.from({ length: 10 }, (_, at) => ({ number: at + 1, created_at: null, last_used_at: null, sessions: 0 }))
        : [],
      next_before: target.includes('kind=passkey') ? 'next' : null,
      total: target.includes('kind=passkey') ? 10_001 : 0,
    }));
    const all = await within(openAccess(row(w, 'bob'))).findByTestId('members.accounts.passkeys.show-all');
    expect(all).toHaveTextContent(/^Show all 10,001$/);
    fireEvent.click(all);
    expect(await screen.findByTestId('members.access-list.count')).toHaveTextContent(/^10,001 entries$/);
  });

  it('says above every member why the figures did not load, and reads them again', async () => {
    const w = await accessWorld();
    w.client.on(ROUTE(w), () => {
      throw new HubError('unavailable', 503);
    });
    mount(w, at, `/o/${w.org}/members/all`);
    expect(await screen.findByTestId('members.accounts.failed')).toHaveAttribute('data-code', 'unavailable');
    // the members stand in the log: they are listed without the figures
    expect(screen.getAllByTestId('members.item')).toHaveLength(3);
    w.client.on(ROUTE(w), () => answer(w));
    fireEvent.click(screen.getByTestId('members.accounts.failed.retry'));
    await screen.findAllByTestId('members.item.permanent');
    expect(screen.queryByTestId('members.accounts.failed')).toBeNull();
    cleanup();
    // the hub's answer to a reader who is no admin is no failure
    w.client.on(ROUTE(w), () => {
      throw new HubError('not_found', 404);
    });
    mount(w, at, `/o/${w.org}/members/all`);
    await screen.findAllByTestId('members.item');
    await waitFor(() => expect(w.client.of(ROUTE(w)).length).toBeGreaterThan(1));
    expect(screen.queryByTestId('members.accounts.failed')).toBeNull();
  });

  it('keeps the list page of a member for admins and for the lists the hub has', async () => {
    const w = await accessWorld();
    w.client.on(ROUTE(w), () => answer(w));
    mount(w, at, `/o/${w.org}/members/${w.others.bob.id}/access/everything`);
    expect(await screen.findByTestId('members.access-list.not-available')).toBeVisible();
    cleanup();
    const plain = await accessWorld('bob');
    mount(plain, at, `/o/${plain.org}/members/${plain.others.ada.id}/access/passkey`);
    expect(await screen.findByTestId('members.access-list.not-available')).toBeVisible();
    expect(plain.client.of(`GET /v1/orgs/${plain.org}/access/${plain.others.ada.id}/entries`)).toHaveLength(0);
    cleanup();
    const failing = await accessWorld();
    mount(failing, at, `/o/${failing.org}/members/${failing.others.bob.id}/access/session`);
    expect(await screen.findByTestId('members.accounts.entries.failed')).toHaveAttribute('data-code', 'not_found');
    // the list can be read again in place
    answer(failing);
    fireEvent.click(screen.getByTestId('members.accounts.entries.reload'));
    expect(await screen.findAllByTestId('members.accounts.detail.session')).toHaveLength(7);
    expect(screen.queryByTestId('members.accounts.entries.failed')).toBeNull();
  });

  it('waits on the list page of a member for the log of the organization', async () => {
    const w = await accessWorld();
    mount(w, at, '/o/other/members/x/access/passkey');
    expect(screen.getByTestId('members.loading')).toBeVisible();
    expect(screen.queryByTestId('members.access-list.not-available')).toBeNull();
    expect(w.client.of('GET /v1/orgs/other/access/x/entries')).toHaveLength(0);
  });

  it('keeps the entries of a member while a further page fails, and says so', async () => {
    const w = await accessWorld();
    const passkey = (number: number) => ({ number, created_at: null, last_used_at: null, sessions: 0 });
    w.client.on(`GET /v1/orgs/${w.org}/access/${w.others.bob.id}/entries`, (_body, target) => {
      if (target.includes('before=')) throw new HubError('unavailable', 503);
      return {
        user_id: w.others.bob.id,
        kind: 'passkey',
        restricted: ['times'],
        entries: [passkey(1), passkey(2)],
        next_before: 'next',
        total: 3,
      };
    });
    mount(w, at, `/o/${w.org}/members/${w.others.bob.id}/access/passkey`);
    expect(await screen.findAllByTestId('members.accounts.detail.passkey')).toHaveLength(2);
    expect(screen.queryByTestId('members.accounts.entries.failed')).toBeNull();
    readOn('members.access-list.rows');
    expect(await screen.findByTestId('members.accounts.entries.failed')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.getAllByTestId('members.accounts.detail.passkey')).toHaveLength(2);
  });

  it('keeps the own order of a list until the other one is chosen, and names no order by a time', async () => {
    const w = await accessWorld();
    const ROWS = `GET /v1/orgs/${w.org}/access/${w.others.bob.id}/entries`;
    let numbers = [1, 2, 3];
    w.client.on(ROWS, (_body, target) => {
      const kind = new URL(`https://hub.invalid${target}`).searchParams.get('kind');
      const entries = numbers.map((number) =>
        kind === 'session'
          ? { passkey: number, started_at: null, expires_at: null }
          : { number, created_at: null, last_used_at: null, sessions: 0 },
      );
      return { user_id: w.others.bob.id, kind, restricted: ['times'], entries, next_before: null, total: 3 };
    });
    const asked = () => w.client.of(ROWS).at(-1)!.target.split('?')[1];
    for (const [kind, own, other] of [
      ['passkey', 'oldest', 'newest'],
      ['session', 'newest', 'oldest'],
    ] as const) {
      numbers = [1, 2, 3];
      mount(w, at, `/o/${w.org}/members/${w.others.bob.id}/access/${kind}`);
      const rows = () => screen.getAllByTestId(`members.accounts.detail.${kind}`).map((item) => item.textContent);
      await waitFor(() => expect(rows()).toHaveLength(3));
      const first = rows();
      expect(asked()).toBe(`kind=${kind}&limit=100&sort=${own}`);
      const sort = screen.getByTestId('members.access-list.sort') as HTMLSelectElement;
      expect([...sort.options].map((option) => option.value)).toEqual([own, other]);
      numbers = [3, 2, 1];
      fireEvent.change(sort, { target: { value: other } });
      await waitFor(() => expect(rows()).toEqual([...first].reverse()));
      expect(asked()).toBe(`kind=${kind}&limit=100&sort=${other}`);
      expect(screen.getByTestId('members.access-list.count')).toHaveTextContent('3 entries');
      cleanup();
    }
  });

  it.each([
    ['session', 'No valid browser session'],
    ['passkey', 'No active access'],
  ])('says that a member has no entry of the kind %s', async (kind, text) => {
    const w = await accessWorld();
    answer(w, { cyBare: true });
    mount(w, at, `/o/${w.org}/members/${w.others.cy.id}/access/${kind}`);
    expect(await screen.findByTestId('members.access-list.none')).toHaveTextContent(text);
  });

  it('opens another action of a member while the figures are there without their access', async () => {
    const w = await accessWorld();
    w.client.on(ROUTE(w), () => answer(w));
    mount(w, at, `/o/${w.org}/members`);
    await screen.findAllByTestId('members.item.permanent');
    const bob = row(w, 'bob');
    fireEvent.click(within(bob).getByTestId('members.item.menu.more'));
    fireEvent.click(within(bob).getByTestId('members.item.remove'));
    expect(screen.getByTestId('members.remove')).toBeInTheDocument();
    expect(screen.queryByTestId('members.accounts.dialog')).toBeNull();
  });

  it('shows the own sessions with the time until each ends', async () => {
    const w = await accessWorld();
    w.client.on(ROUTE(w), () => answer(w));
    mount(w, at, `/o/${w.org}/members`);
    await screen.findAllByTestId('members.item.permanent');
    const ada = openAccess(row(w, 'ada'));
    fireEvent.click(within(ada).getByTestId('members.accounts.detail.sessions.toggle'));
    const until = await within(ada).findByTestId('members.accounts.detail.session.until');
    expect(within(until).getByTestId('members.accounts.detail.session.until.toggle')).toBeInTheDocument();
  });

  it('shows a time of the own account that does not exist as never used, never as private', async () => {
    const w = await accessWorld();
    w.client.on(ROUTE(w), () => answer(w, { adaUnused: true }));
    mount(w, at, `/o/${w.org}/members`);
    await screen.findAllByTestId('members.item.permanent');
    const ada = openAccess(row(w, 'ada'));
    const used = await within(ada).findByTestId('members.accounts.detail.agent.used');
    expect(used).toHaveTextContent('Not used yet');
    expect(used).toHaveAttribute('data-private', 'false');
    expect(within(ada).queryByText('Private')).toBeNull();
    closeAccess();
    // another member's withheld time stays private, with its reason
    const bob = openAccess(row(w, 'bob'));
    const hidden = await within(bob).findByTestId('members.accounts.detail.agent.used');
    expect(hidden).toHaveTextContent('Private');
    expect(hidden).toHaveAttribute('data-private', 'true');
    expect(within(bob).getByText('Only the person sees these times.')).toBeInTheDocument();
    closeAccess();
    // the full reason is behind the (i) of the card's title
    fireEvent.click(screen.getByTestId('members.accounts.info'));
    expect(screen.getByTestId('members.accounts.info.text')).toHaveTextContent('activity across the whole account');
  });

  it('shows "–" and no details for a member the hub did not send', async () => {
    const w = await accessWorld();
    w.client.on(ROUTE(w), () => answer(w, { withoutCy: true }));
    mount(w, at, `/o/${w.org}/members`);
    await screen.findAllByTestId('members.item.permanent');
    const cy = row(w, 'cy');
    expect(within(cy).getByTestId('members.item.permanent')).toHaveTextContent('–');
    fireEvent.click(within(cy).getByTestId('members.item.menu.more'));
    expect(within(cy).queryByTestId('members.item.access-open')).toBeNull();
  });

  it('says so when the list of members was cut', async () => {
    const w = await accessWorld();
    w.client.on(ROUTE(w), () => answer(w, { nextAfter: w.others.cy.id }));
    mount(w, at, `/o/${w.org}/members/all`);
    expect(await screen.findByTestId('members.accounts.truncated')).toHaveTextContent('Not every member is listed');
    expect(w.client.of(ROUTE(w)).length).toBeGreaterThanOrEqual(ACCESS_PAGES);
  });

  it('writes singular and plural in German', async () => {
    const w = await accessWorld();
    w.client.on(ROUTE(w), () => answer(w));
    mount(w, at, `/o/${w.org}/members`, {}, 'de');
    const summary = await screen.findByTestId('members.accounts');
    await overview();
    expect(within(summary).getByText('Konten und Zugänge')).toBeInTheDocument();
    expect(within(summary).getByTestId('members.accounts.overview.figure.accounts')).toHaveTextContent(
      'Konten32 Admins · 1 Mitglied',
    );
    expect(within(summary).getByTestId('members.accounts.overview.figure.agents')).toHaveTextContent('Agenten2');
    fireEvent.click(within(summary).getByTestId('members.accounts.overview.remainder.toggle'));
    expect(within(summary).getByTestId('members.accounts.devices')).toHaveTextContent(
      '2 Plattformgeräte · 1 Organisationsgerät',
    );
    expect(within(summary).getByTestId('members.accounts.inactive')).toHaveTextContent(
      '1 entfernter Passkey, 2 Agenten getrennt oder nicht abgeschlossen',
    );
    // one term for one thing: the organization, the agent (the terms of the agents page, C10)
    expect(summary).not.toHaveTextContent(/Workspace/);
  });

  it('never shows the access of one organization while the read of the next one runs', async () => {
    // the members page stays mounted when `:org` changes (`MembersScreen`), so the read of the new organization must
    // not show the answer of the earlier one: `useAccess` keys its answer by the organization
    const w = await accessWorld();
    const other = await idOf('org two');
    let release: () => void = () => undefined;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    w.client.on(ROUTE(w), () => answer(w));
    w.client.on(`GET /v1/orgs/${other}/access`, async () => {
      await gate;
      const theirs = answer(w);
      return { ...theirs, org_id: other, totals: { ...theirs.totals!, accounts: { total: 9, admins: 4, members: 5 } } };
    });
    function Probe({ org }: { readonly org: string }) {
      const read = useAccess(org, loadEveryAccess, 0);
      return (
        <p data-testid="probe" data-loading={String(read.loading)}>
          {read.value === null ? 'none' : `${read.value.orgId} ${read.value.totals?.accounts.total ?? ''}`}
        </p>
      );
    }
    const app = appStandIn({ store: w.store, tasks: w.context, client: w.client, userId: w.me.id });
    const frame = (org: string) => (
      <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
        <Probe org={org} />
      </AppEnvProvider>
    );
    const view = render(frame(w.org));
    await waitFor(() => expect(screen.getByTestId('probe')).toHaveTextContent(`${w.org} 3`));
    view.rerender(frame(other));
    // the earlier organization's answer is gone at once: loading, no figure of it
    const probe = screen.getByTestId('probe');
    expect(probe).toHaveAttribute('data-loading', 'true');
    expect(probe).toHaveTextContent('none');
    await act(async () => release());
    await waitFor(() => expect(screen.getByTestId('probe')).toHaveTextContent(`${other} 9`));
    expect(screen.getByTestId('probe')).toHaveAttribute('data-loading', 'false');
  });

  it('shows loading, then a failure with its reason and reads again on request', async () => {
    const w = await accessWorld();
    let fail = true;
    let release: () => void = () => undefined;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    w.client.on(ROUTE(w), async () => {
      await gate;
      if (fail) throw new HubError('unavailable', 503);
      return answer(w);
    });
    mount(w, at, `/o/${w.org}/members`);
    expect(await screen.findByTestId('members.accounts.loading')).toBeInTheDocument();
    await act(async () => release());
    const failed = await screen.findByTestId('members.accounts.failed');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(failed).toHaveTextContent(/could not be loaded/);
    // a failed read never shows figures of an earlier read
    expect(screen.queryByTestId('members.item.permanent')).toBeNull();
    fail = false;
    fireEvent.click(screen.getByTestId('members.accounts.reload'));
    expect(await overview()).toBeInTheDocument();
  });

  it('says the totals are counted before the first count and while a newer one runs, and asks again soon', async () => {
    const w = await accessWorld();
    let state: Options = { counting: true, counted: false };
    w.client.on(ROUTE(w), () => answer(w, state));
    mount(w, at, `/o/${w.org}/members`);
    expect(await screen.findByTestId('members.accounts.counting')).toHaveTextContent('The totals are being counted');
    // the figures of each person come with the page already
    expect(screen.getAllByTestId('members.item.permanent').length).toBeGreaterThan(0);
    const before = w.client.of(ROUTE(w)).length;
    state = { counting: true };
    await waitFor(() => expect(w.client.of(ROUTE(w)).length).toBeGreaterThan(before), {
      timeout: COUNTING_MS + 2_000,
    });
    const asOf = await screen.findByTestId('members.accounts.as-of');
    expect(asOf).toHaveAttribute('data-counting', 'true');
    expect(asOf).toHaveTextContent('counting again');
  }, 15_000);

  it('reads nothing while the page is hidden during a count, and reads at once when it is shown again', async () => {
    const w = await accessWorld();
    w.client.on(ROUTE(w), () => answer(w, { counting: true, counted: false }));
    mount(w, at, `/o/${w.org}/members`);
    await screen.findByTestId('members.accounts.counting');
    const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
    try {
      const before = w.client.of(ROUTE(w)).length;
      await new Promise((resolve) => setTimeout(resolve, COUNTING_MS + 500));
      expect(w.client.of(ROUTE(w)).length).toBe(before);
      visibility.mockReturnValue('visible');
      act(() => {
        document.dispatchEvent(new Event('visibilitychange'));
      });
      await waitFor(() => expect(w.client.of(ROUTE(w)).length).toBeGreaterThan(before));
    } finally {
      visibility.mockRestore();
    }
  }, 15_000);

  it('reads on entry and again when the membership log changes', async () => {
    const w = await accessWorld();
    w.client.on(ROUTE(w), () => answer(w));
    mount(w, at, `/o/${w.org}/members`);
    await overview();
    const before = w.client.of(ROUTE(w)).length;
    expect(before).toBeGreaterThanOrEqual(1);
    await act(async () => {
      await w.world.batch(w.others.ada, [{ type: 'role', subject: w.others.bob.id, role: 'admin' }]);
      await w.sync();
    });
    await waitFor(() => expect(w.client.of(ROUTE(w)).length).toBeGreaterThan(before));
  });

  it('reads the open access of a member who left the first ten on, until the member leaves the organization', async () => {
    const further = ['m1', 'm2', 'm3', 'm4', 'm5', 'm6', 'm7', 'm8'];
    const w = await accessWorld('ada', further);
    const { ada, bob, cy } = w.others;
    const named = await Promise.all(further.map(async (name) => [await idOf(name), `A ${name}`] as const));
    names(w, { ...Object.fromEntries(named), [ada.id]: 'Ada', [bob.id]: 'Bob', [cy.id]: 'Zoe' });
    let options: Options = {};
    w.client.on(ROUTE(w), (_body, target) => {
      const found = answer(w, options);
      const asked = new URL(`https://hub.invalid${target}`).searchParams.get('members')!.split(',');
      return { ...found, members: found.members.filter((member) => asked.includes(member.user_id)) };
    });
    mount(w, at, `/o/${w.org}/members`);
    await screen.findAllByTestId('members.item.permanent');
    const summary = () => screen.getByTestId('members.accounts.dialog.summary');
    openAccess(row(w, 'cy'));
    expect(summary()).toHaveTextContent('account disabled');
    // no admin any more, Zoe is the last one of eleven members, and the hub says something else of the account now
    options = { cyBare: true };
    await act(async () => {
      await w.world.batch(ada, [{ type: 'role', subject: cy.id, role: 'member' }]);
      await w.sync();
    });
    await waitFor(() => expect(row(w, 'cy')).toBeUndefined());
    expect(screen.getAllByTestId('members.item')).toHaveLength(10);
    await waitFor(() => expect(summary()).not.toHaveTextContent('account disabled'));
    await act(async () => {
      await w.world.batch(w.others.ada, [{ type: 'remove', subject: w.others.cy.id }]);
      await w.sync();
    });
    await waitFor(() => expect(screen.queryByTestId('members.accounts.dialog')).toBeNull());
  });

  it('offers the orders of the invitations while the hub has more of them, and reads every one for an order', async () => {
    const w = await accessWorld();
    const list = `GET /v1/orgs/${w.org}/invites`;
    w.client.on(list, (_body, target) => ({
      invites: [],
      next_before: String(target).includes('before=') ? null : 'c1',
    }));
    mount(w, at, `/o/${w.org}/members/invites`);
    const sort = await screen.findByTestId('members.invites-all.sort');
    expect(w.client.of(list)).toHaveLength(1);
    fireEvent.change(sort, { target: { value: 'expires' } });
    await waitFor(() => expect(w.client.of(list).at(-1)!.target).toContain('before=c1'));
  });

  it('shows nothing of it to a member who is no admin and never asks the hub', async () => {
    const w = await accessWorld('bob');
    w.client.on(ROUTE(w), () => answer(w));
    mount(w, at, `/o/${w.org}/members`);
    await screen.findAllByTestId('members.item');
    expect(screen.queryByTestId('members.accounts')).toBeNull();
    expect(screen.queryByTestId('members.item.permanent')).toBeNull();
    fireEvent.click(within(row(w, 'ada')).getByTestId('members.item.menu.more'));
    expect(screen.queryByTestId('members.item.access-open')).toBeNull();
    expect(w.client.of(ROUTE(w))).toHaveLength(0);
  });

  it('shows nothing when the hub refuses the reader as no admin of the organization', async () => {
    const w = await accessWorld();
    mount(w, at, `/o/${w.org}/members`);
    await screen.findAllByTestId('members.item');
    await waitFor(() => expect(w.client.of(ROUTE(w)).length).toBeGreaterThan(0));
    await waitFor(() => expect(screen.queryByTestId('members.accounts')).toBeNull());
    expect(screen.queryByTestId('members.item.permanent')).toBeNull();
  });
});
