// U-WEB-ui-members-access (ADR-1811): "Konten und Zugänge" on the members page, in jsdom against the org world of
// tests/core/org/world.ts with the hub's answer of `GET /v1/orgs/{org}/access` simulated: the summary, the columns of
// the member table, a person's details on request, the restricted times, singular and plural in English and German,
// the loading, failure and stale states, the reads on entry and after a change of the log, and nothing at all for a
// member who is no admin.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { MembersScreen } from '../../src/ui/screens/members/MembersScreen';
import { COUNTING_MS, STALE_MS } from '../../src/ui/screens/members/AccessParts';
import { idOf } from '../core/log/world';
import { orgWorld, type OrgWorld } from '../core/org/world';
import { mount, names } from './org-world';

afterEach(() => vi.useRealTimers());

const T = '2026-01-05T09:00:00.000Z';

async function accessWorld(as: 'ada' | 'bob' = 'ada') {
  const one = await idOf('wg one');
  const w = await orgWorld({
    as,
    setup: async (world, a) => {
      await world.batch(a.ada, [{ type: 'wg_create', wg: one, epoch: 1 }]);
      await world.admitUser(a.ada, a.bob, 'member', { [one]: 'read' });
      await world.admitUser(a.ada, a.cy, 'admin', {});
    },
  });
  w.client.on(`GET /v1/scopes/${w.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
  return w;
}

function answer(
  w: OrgWorld,
  asOf: string = new Date().toISOString(),
  options: { counting?: boolean; counted?: boolean } = {},
) {
  const { ada, bob, cy } = w.others;
  const hidden = { started_at: null, expires_at: null };
  const totals = {
    as_of: asOf,
    accounts: { total: 3, admins: 2, members: 1 },
    access: { permanent: 4, passkeys: 3, agents: 1, sessions: 3 },
    inactive: { passkeys: 1, agents: 0 },
    devices: { org: 1, platform: 2 },
  };
  return {
    org_id: w.org,
    as_of: new Date().toISOString(),
    totals: options.counted === false ? null : totals,
    counting: options.counting ?? false,
    members: [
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
        sessions_unlisted: 0,
        passkeys: [
          {
            number: 1,
            created_at: T,
            last_used_at: T,
            sessions: 1,
            session_list: [{ started_at: T, expires_at: '2026-02-04T09:00:00.000Z' }],
          },
        ],
        agents: [{ number: 1, kind: 'remote', created_at: T, activated_at: T, last_used_at: T }],
      },
      {
        user_id: bob.id,
        role: 'member',
        own: false,
        enabled: true,
        joined_at: T,
        registered_at: null,
        restricted: ['registered_at', 'times'],
        // two sessions listed, five more the hub counted but did not list
        counts: { passkeys: 2, agents: 0, permanent: 2, sessions: 7 },
        inactive: { passkeys: 0, agents: 0 },
        sessions_unlisted: 5,
        passkeys: [
          { number: 1, created_at: null, last_used_at: null, sessions: 2, session_list: [hidden, hidden] },
          { number: 2, created_at: null, last_used_at: null, sessions: 0, session_list: [] },
        ],
        agents: [],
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
        sessions_unlisted: 0,
        passkeys: [],
        agents: [],
      },
    ],
    next_after: null,
  };
}

const at = [{ path: '/o/:org/members', element: <MembersScreen /> }];

function row(w: OrgWorld, who: 'ada' | 'bob' | 'cy'): HTMLElement {
  return screen.getAllByTestId('members.item').find((item) => item.getAttribute('data-member') === w.others[who].id)!;
}

describe('accounts and access', () => {
  it('shows the summary with the split, the sessions and the devices apart', async () => {
    const w = await accessWorld();
    w.client.on(`GET /v1/orgs/${w.org}/access`, () => answer(w));
    mount(w, at, `/o/${w.org}/members`);
    const summary = await screen.findByTestId('members.accounts');
    expect(within(summary).getByText('Accounts and access')).toBeInTheDocument();
    await within(summary).findByTestId('members.accounts.meta');
    expect(within(summary).getByTestId('members.accounts.meta')).toHaveTextContent(
      '3 accounts · 2 admins and 1 member',
    );
    expect(within(summary).getByTestId('members.accounts.permanent')).toHaveTextContent('4Permanent access');
    expect(within(summary).getByTestId('members.accounts.split.passkeys')).toHaveTextContent('3 passkeys');
    expect(within(summary).getByTestId('members.accounts.split.agents')).toHaveTextContent('1 agent pairing');
    // two different marks, drawn with theme tokens and hidden from screen readers; the bar is hidden as well
    const marks = within(summary).getByTestId('members.accounts.split');
    expect(within(marks).getByTestId('members.accounts.mark.passkey')).toHaveClass(
      'rounded-full',
      'bg-theme-access-passkey',
    );
    expect(within(marks).getByTestId('members.accounts.mark.agent')).toHaveClass('rounded-sm', 'bg-theme-access-agent');
    expect(within(marks).getByTestId('members.accounts.split.bar')).toHaveAttribute('aria-hidden', 'true');
    expect(within(summary).getByTestId('members.accounts.sessions')).toHaveTextContent('3Browser sessions');
    expect(within(summary).getByTestId('members.accounts.inactive')).toHaveTextContent(
      'Counted apart: 1 removed passkey',
    );
    const devices = within(summary).getByTestId('members.accounts.devices');
    expect(devices).toHaveTextContent('2 platform devices · 1 organization device');
    expect(within(devices).getByRole('link')).toHaveAttribute('href', `/o/${w.org}/devices`);
    expect(within(summary).getByTestId('members.accounts.as-of')).toHaveAttribute('data-stale', 'false');
  });

  it('puts the figures into the member rows and opens a person on request', async () => {
    const w = await accessWorld();
    names(w, { [w.others.bob.id]: 'Bob', [w.others.ada.id]: 'Ada' });
    w.client.on(`GET /v1/orgs/${w.org}/access`, () => answer(w));
    mount(w, at, `/o/${w.org}/members`);
    await screen.findAllByTestId('members.item.permanent');
    const bob = row(w, 'bob');
    expect(within(bob).getByTestId('members.item.passkeys')).toHaveTextContent('2passkeys');
    expect(within(bob).getByTestId('members.item.agents')).toHaveTextContent('0agent pairings');
    expect(within(bob).getByTestId('members.item.permanent')).toHaveTextContent('2permanent');
    expect(within(bob).getByTestId('members.item.sessions')).toHaveTextContent('7sessions');
    expect(within(row(w, 'ada')).getByTestId('members.item.agents')).toHaveTextContent('1agent pairing');
    expect(within(row(w, 'cy')).getByTestId('members.item.permanent')).toHaveTextContent('Disabled');
    // the existing row actions stay
    expect(within(bob).getByTestId('members.item.menu.more')).toBeInTheDocument();
    // the details of another member: numbered passkeys without times, its sessions in a nested disclosure
    const toggle = within(bob).getByTestId('members.item.access-detail.toggle');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(toggle).toHaveTextContent(
      'Access: Bob: 2 permanent accesses, 2 passkeys and 0 agent pairings; 7 valid browser sessions',
    );
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    const body = within(bob).getByTestId('members.accounts.detail.body');
    expect(within(body).getByTestId('members.accounts.detail.registered')).toHaveTextContent(
      'Registration date visible only to the person',
    );
    // the workgroups stay in the row's own column, never a second time in its details (E-61)
    expect(within(body).queryByText(/Workgroups/)).toBeNull();
    const passkeys = within(body).getAllByTestId('members.accounts.detail.passkey');
    expect(passkeys.map((item) => item.textContent)).toEqual([
      expect.stringContaining('Passkey 12 sessions'),
      expect.stringContaining('Passkey 20 sessions'),
    ]);
    expect(within(passkeys[0]!).getAllByText('Private')).toHaveLength(2);
    const sessions = within(body).getByTestId('members.accounts.detail.sessions.toggle');
    expect(sessions).toHaveTextContent('7 valid browser sessions');
    fireEvent.click(sessions);
    expect(within(body).getAllByTestId('members.accounts.detail.session')).toHaveLength(2);
    // the hub's count of the sessions it did not list, never one of the client's own
    expect(within(body).getByTestId('members.accounts.detail.sessions.more')).toHaveTextContent(
      '5 more sessions not listed',
    );
    expect(within(body).getByTestId('members.accounts.detail.inactive')).toHaveTextContent(
      'No removed or revoked access',
    );
    // the own account: every time, the kind of the pairing
    fireEvent.click(within(row(w, 'ada')).getByTestId('members.item.access-detail.toggle'));
    const own = within(row(w, 'ada')).getByTestId('members.accounts.detail.body');
    expect(within(own).getByTestId('members.accounts.detail.agent')).toHaveTextContent('Agent pairing 1');
    expect(within(own).getByTestId('members.accounts.detail.agent')).toHaveTextContent('Paired remotely');
    expect(within(own).queryByText('Private')).toBeNull();
    // a time in a list is relative, its exact local time a button away (keyboard and touch, C7)
    const used = within(own).getByTestId('members.accounts.detail.agent.used');
    fireEvent.click(within(used).getByTestId('members.accounts.detail.agent.used.toggle'));
    expect(within(used).getByTestId('members.accounts.detail.agent.used.exact')).toBeInTheDocument();
    expect(within(own).getByTestId('members.accounts.detail.inactive')).toHaveTextContent('1 removed passkey');
    // a disabled account says so and lists nothing
    fireEvent.click(within(row(w, 'cy')).getByTestId('members.item.access-detail.toggle'));
    expect(within(row(w, 'cy')).getByTestId('members.accounts.detail.disabled')).toBeInTheDocument();
  });

  it('writes singular and plural in German', async () => {
    const w = await accessWorld();
    w.client.on(`GET /v1/orgs/${w.org}/access`, () => answer(w));
    mount(w, at, `/o/${w.org}/members`, {}, 'de');
    const summary = await screen.findByTestId('members.accounts');
    await within(summary).findByTestId('members.accounts.meta');
    expect(within(summary).getByText('Konten und Zugänge')).toBeInTheDocument();
    expect(within(summary).getByTestId('members.accounts.meta')).toHaveTextContent(
      '3 Konten · 2 Admins und 1 Mitglied',
    );
    expect(within(summary).getByTestId('members.accounts.split.agents')).toHaveTextContent('1 Agentenzugang');
    expect(within(summary).getByTestId('members.accounts.devices')).toHaveTextContent(
      '2 Plattformgeräte · 1 Organisationsgerät',
    );
    expect(within(summary).getByTestId('members.accounts.inactive')).toHaveTextContent('1 entfernter Passkey');
    // one term for one thing: the organization, the agent pairing
    expect(summary).not.toHaveTextContent(/Workspace/);
    expect(screen.getAllByText('Agentenzugänge').length).toBeGreaterThan(0);
  });

  it('says the totals are counted before the first count and while a newer one runs, and asks again soon', async () => {
    const w = await accessWorld();
    let state: { counting?: boolean; counted?: boolean } = { counting: true, counted: false };
    w.client.on(`GET /v1/orgs/${w.org}/access`, () => answer(w, undefined, state));
    mount(w, at, `/o/${w.org}/members`);
    expect(await screen.findByTestId('members.accounts.counting')).toHaveTextContent('The totals are being counted');
    // the figures of each person come with the page already
    expect(screen.getAllByTestId('members.item.permanent').length).toBeGreaterThan(0);
    const route = `GET /v1/orgs/${w.org}/access`;
    const before = w.client.of(route).length;
    state = { counting: true };
    await waitFor(() => expect(w.client.of(route).length).toBeGreaterThan(before), { timeout: COUNTING_MS + 2_000 });
    const asOf = await screen.findByTestId('members.accounts.as-of');
    expect(asOf).toHaveAttribute('data-counting', 'true');
    expect(asOf).toHaveTextContent('counting again');
  }, 15_000);

  it('shows loading, then a failure with its reason and reads again on request', async () => {
    const w = await accessWorld();
    let fail = true;
    let release: () => void = () => undefined;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    w.client.on(`GET /v1/orgs/${w.org}/access`, async () => {
      await gate;
      if (fail) throw new HubError('unavailable', 503);
      return answer(w);
    });
    mount(w, at, `/o/${w.org}/members`);
    expect(await screen.findByTestId('members.accounts.loading')).toBeInTheDocument();
    await act(async () => release());
    const failed = await screen.findByTestId('members.accounts.failed');
    expect(within(failed).getByText(/could not be loaded/)).toHaveAttribute('data-code', 'unavailable');
    // a failed read never shows figures of an earlier read
    expect(screen.queryByTestId('members.item.permanent')).toBeNull();
    fail = false;
    fireEvent.click(within(failed).getByRole('button'));
    expect(await screen.findByTestId('members.accounts.meta')).toBeInTheDocument();
  });

  it('says when the data is stale', async () => {
    const w = await accessWorld();
    w.client.on(`GET /v1/orgs/${w.org}/access`, () =>
      answer(w, new Date(Date.now() - STALE_MS - 60_000).toISOString()),
    );
    mount(w, at, `/o/${w.org}/members`);
    const asOf = await screen.findByTestId('members.accounts.as-of');
    expect(asOf).toHaveAttribute('data-stale', 'true');
    expect(asOf).toHaveTextContent('Not counted for a while');
  });

  it('reads on entry and again when the membership log changes', async () => {
    const w = await accessWorld();
    w.client.on(`GET /v1/orgs/${w.org}/access`, () => answer(w));
    mount(w, at, `/o/${w.org}/members`);
    await screen.findByTestId('members.accounts.meta');
    const route = `GET /v1/orgs/${w.org}/access`;
    const before = w.client.of(route).length;
    expect(before).toBeGreaterThanOrEqual(1);
    await act(async () => {
      await w.world.batch(w.others.ada, [{ type: 'role', subject: w.others.bob.id, role: 'admin' }]);
      await w.sync();
    });
    await waitFor(() => expect(w.client.of(route).length).toBeGreaterThan(before));
  });

  it('shows nothing of it to a member who is no admin and never asks the hub', async () => {
    const w = await accessWorld('bob');
    w.client.on(`GET /v1/orgs/${w.org}/access`, () => answer(w));
    mount(w, at, `/o/${w.org}/members`);
    await screen.findAllByTestId('members.item');
    expect(screen.queryByTestId('members.accounts')).toBeNull();
    expect(screen.queryByTestId('members.item.permanent')).toBeNull();
    expect(screen.queryByTestId('members.item.access-detail.toggle')).toBeNull();
    expect(w.client.of(`GET /v1/orgs/${w.org}/access`)).toHaveLength(0);
  });

  it('shows nothing when the hub refuses the reader as no admin of the organization', async () => {
    const w = await accessWorld();
    mount(w, at, `/o/${w.org}/members`);
    await screen.findAllByTestId('members.item');
    await waitFor(() => expect(w.client.of(`GET /v1/orgs/${w.org}/access`).length).toBeGreaterThan(0));
    await waitFor(() => expect(screen.queryByTestId('members.accounts')).toBeNull());
    expect(screen.queryByTestId('members.item.permanent')).toBeNull();
  });
});
