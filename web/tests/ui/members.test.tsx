// U-WEB-ui-members (screens): the member screen, the invitation area, the confirmation dialog ("Saving …", the attempt
// after `seq_conflict`) and the focus trap, in jsdom against the org world of tests/core/org/world.ts (verified log, keys, the
// simulated hub). The Playwright specs run the same screens against the real hub; these tests cover the states that
// are slow or impossible to produce there (refusals, retries, empty and unnamed rows, inherited access).
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { inviteSecrets, openPackage, parseCode } from '../../src/core/crypto/invite';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { createInvite } from '../../src/core/org/invites';
import type { MemberRow } from '../../src/core/org/members';
import { setConfig } from '../../src/core/store/slices/config';
import { WORK_MANAGEMENT } from '../../src/core/work/features';
import { EMPTY_DIRECTORY } from '../../src/core/tasks/directory';
import type { PeopleCounts } from '../../src/core/tasks/people';
import { ActionDialog, advance, NO_PROGRESS, Progress } from '../../src/ui/screens/members/ActionDialog';
import { Dialog } from '../../src/ui/screens/members/Dialog';
import { expiryLabel } from '../../src/ui/screens/members/InviteSection';
import { AllMembersScreen } from '../../src/ui/screens/members/AllMembersScreen';
import { MemberInvitesScreen } from '../../src/ui/screens/members/MemberInvitesScreen';
import { MembersScreen } from '../../src/ui/screens/members/MembersScreen';
import { MemberList } from '../../src/ui/screens/members/MemberTable';
import { I18nProvider } from '../../src/ui/i18n';
import { CONFIG } from '../core/account/hub';
import { idOf } from '../core/log/world';
import { orgWorld } from '../core/org/world';
import { mount, names } from './org-world';

afterEach(() => vi.useRealTimers());

async function membersWorld(as: 'ada' | 'bob' = 'ada') {
  const one = await idOf('wg one');
  const w = await orgWorld({
    as,
    setup: async (world, a) => {
      await world.batch(a.ada, [{ type: 'wg_create', wg: one, epoch: 1 }]);
      await world.admitUser(a.ada, a.bob, 'member', { [one]: 'read' });
      await world.admitUser(a.ada, a.cy, 'admin', {});
    },
  });
  // the hub's pulls of profiles answer empty pages
  w.client.on(`GET /v1/scopes/${w.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
  return { w, one };
}

/** Chooses the action `id` of a row's menu (`members.item.menu`). */
function rowAction(row: HTMLElement, id: string): void {
  fireEvent.click(within(row).getByTestId('members.item.menu.more'));
  fireEvent.click(within(row).getByTestId(id));
}

const at = (path: string) => [
  { path: '/o/:org/members', element: <MembersScreen /> },
  { path, element: <p /> },
];

describe('member screen', () => {
  it('shows loading, not found and the rows with names, roles and access', async () => {
    const { w, one } = await membersWorld();
    const { ada, bob, cy } = w.others;
    names(w, { [bob.id]: 'Bob', [ada.id]: 'Ada' }, { [w.world.defaultWg]: 'Standard' });
    mount(w, at('/x'), `/o/${w.org}/members`);
    const items = await screen.findAllByTestId('members.item');
    expect(items.map((item) => item.getAttribute('data-member'))).toEqual([ada.id, cy.id, bob.id]);
    // no name known: a sentence, never an ID (ADR-073); the ID on request, copied from the row menu
    expect(within(items[1]!).getByTestId('members.item.name')).toHaveTextContent('Name not known yet');
    expect(within(items[1]!).getByTestId('members.item.name')).toHaveAttribute('data-source', 'none');
    expect(within(items[1]!).queryByText(cy.id)).toBeNull();
    const writeText = vi.fn(async () => undefined);
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
    rowAction(items[1]!, 'members.item.id');
    expect(writeText).toHaveBeenCalledWith(cy.id);
    // a browser that refuses the clipboard: nothing breaks and nothing alarms, the row stays as it is
    writeText.mockRejectedValueOnce(new Error('denied'));
    rowAction(items[1]!, 'members.item.id');
    await waitFor(() => expect(writeText).toHaveBeenCalledTimes(2));
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.getAllByTestId('members.item')).toHaveLength(3);
    // the name opens the person's tasks (the task list filtered by the person)
    expect(within(items[2]!).getByTestId('members.item.name')).toHaveAttribute(
      'href',
      `/o/${w.org}/tasks/all?assignee=${bob.id}`,
    );
    // the role is a plain word, the access a quiet line
    expect(within(items[0]!).getByTestId('members.item.role')).toHaveTextContent('Admin');
    expect(within(items[2]!).getByTestId('members.item.access')).toHaveTextContent('Standard Write');
    expect(within(items[2]!).getByTestId('members.item.access')).toHaveTextContent('Workgroup Read');
    fireEvent.click(within(items[0]!).getByTestId('members.item.menu.more'));
    expect(within(items[0]!).queryByTestId('members.item.remove')).toBeNull();
    // cy is an admin: workgroup one is read as admin, with nothing to ungrant (ADR-058)
    expect(within(items[1]!).getByTestId('members.item.access')).toHaveTextContent('Workgroup reads as admin');
    fireEvent.click(within(items[1]!).getByTestId('members.item.menu.more'));
    expect(within(items[1]!).queryByTestId('members.item.ungrant')).toBeNull();
    expect(within(items[1]!).getByTestId('members.item.remove')).toBeInTheDocument();
    expect(screen.getByTestId('members.leave')).toBeInTheDocument();
    // the hub's counts by person are no column while the hub has work management off
    expect(screen.queryByTestId('members.item.open')).toBeNull();
    expect(one).toBeTruthy();
  });

  it('lays out a member row on a phone as the prototype: the menu top right beside the name, the role below', async () => {
    const { w } = await membersWorld();
    mount(w, at('/x'), `/o/${w.org}/members`);
    const [row] = await screen.findAllByTestId('members.item');
    const cell = (column: string) => row!.querySelector<HTMLElement>(`td[data-column="${column}"]`)!;
    // the row wraps its cells into two lines below `md`
    expect(row!.className).toMatch(/\bflex-wrap\b/);
    // first line: the name takes the rest beside the 44 px menu, never the whole line; the menu at its end
    expect(cell('name').className).toContain('order-1');
    expect(cell('name').className).toContain('basis-[calc(100%-44px-8px)]');
    expect(cell('name').className).not.toMatch(/\bbasis-full\b/);
    expect(cell('menu').className).toContain('order-2');
    expect(cell('menu').className).toContain('ml-auto');
    // no cell keeps the browser's 1 px of a td below `md`, which made the menu too wide to stay beside the name
    for (const column of ['name', 'role', 'menu']) {
      expect(cell(column).className, column).toMatch(/(^|\s)p-0(\s|$)/);
      expect(cell(column).className, column).toContain('md:px-4');
    }
    // second line: the role first
    expect(cell('role').className).toContain('order-3');
    expect(cell('role').className).toContain('mr-auto');
    expect(within(cell('menu')).getByTestId('members.item.menu.more')).toHaveClass('h-11', 'w-11');
  });

  it('says loading before the log and not found for a non-member', async () => {
    const { w } = await membersWorld();
    mount(w, at('/x'), `/o/other/members`);
    expect(screen.getByTestId('members.loading')).toBeInTheDocument();
    const gone = await membersWorld('bob');
    await gone.w.world.batch(gone.w.others.bob, [{ type: 'remove', subject: gone.w.others.bob.id }]);
    await gone.w.sync();
    mount(gone.w, at('/x'), `/o/${gone.w.org}/members`);
    expect(screen.getAllByTestId('members.not-found')).toHaveLength(1);
  });

  it('changes a role, grants with history, ungrants and removes, each through the dialog', async () => {
    const { w, one } = await membersWorld();
    const { bob, cy } = w.others;
    mount(w, at('/x'), `/o/${w.org}/members`);
    const row = () => screen.getAllByTestId('members.item').find((item) => item.dataset.member === bob.id)!;
    // ungranting a member: it loses the workgroup (the dialog says so); cancelled here
    rowAction(row(), 'members.item.ungrant');
    expect(screen.getByTestId('members.ungrant')).toHaveTextContent('they cannot read new content');
    fireEvent.click(screen.getByTestId('members.ungrant.cancel'));
    // role
    rowAction(row(), 'members.item.role-change');
    fireEvent.click(screen.getByTestId('members.role.confirm'));
    await waitFor(() => expect(screen.queryByTestId('members.role')).toBeNull());
    expect(w.world.state.isAdmin(bob.id)).toBe(true);
    // cancel leaves things as they are
    rowAction(row(), 'members.item.role-change');
    fireEvent.click(screen.getByTestId('members.role.cancel'));
    expect(screen.queryByTestId('members.role')).toBeNull();
    // grant: cy has no access to workgroup one
    const cyRow = () => screen.getAllByTestId('members.item').find((item) => item.dataset.member === cy.id)!;
    rowAction(cyRow(), 'members.item.grant');
    fireEvent.change(screen.getByTestId('members.grant.wg'), { target: { value: one } });
    fireEvent.change(screen.getByTestId('members.grant.access'), { target: { value: 'write' } });
    fireEvent.click(screen.getByTestId('members.grant.history'));
    fireEvent.click(screen.getByTestId('members.grant.confirm'));
    await waitFor(() => expect(screen.queryByTestId('members.grant')).toBeNull());
    expect(w.world.state.wgAccess(cy.id, one)).toBe('write');
    // ungrant bob's explicit access to workgroup one: as an admin now, bob keeps reading it as admin
    rowAction(row(), 'members.item.ungrant');
    expect(screen.getByTestId('members.ungrant')).toHaveTextContent('Workgroup');
    expect(screen.getByTestId('members.ungrant')).toHaveTextContent('stays an admin and keeps reading');
    fireEvent.click(screen.getByTestId('members.ungrant.confirm'));
    await waitFor(() => expect(screen.queryByTestId('members.ungrant')).toBeNull());
    expect(w.world.state.explicitAccess(bob.id, one)).toBeNull();
    expect(w.world.state.inherited(bob.id, one)).toBe(true);
    // demoting an admin: one honest sentence, "Saving …", and the rotation is built automatically
    const epoch = w.world.state.epoch('wg', one);
    rowAction(row(), 'members.item.role-change');
    expect(screen.getByTestId('members.role.demote')).toHaveTextContent('Content the person has already read');
    fireEvent.click(screen.getByTestId('members.role.confirm'));
    expect(screen.getByTestId('members.role.progress.save')).toHaveTextContent('Saving …');
    await waitFor(() => expect(screen.queryByTestId('members.role')).toBeNull());
    expect(w.world.state.isAdmin(bob.id)).toBe(false);
    expect(w.world.state.epoch('wg', one)).toBe(epoch + 1);
    // remove
    rowAction(row(), 'members.item.remove');
    fireEvent.click(screen.getByTestId('members.remove.confirm'));
    await waitFor(() => expect(screen.queryByTestId('members.remove')).toBeNull());
    expect(w.world.state.member(bob.id)).toBeNull();
  });

  it('offers no grant when every workgroup is granted, shows refusals and leaves', async () => {
    const { w } = await membersWorld('bob');
    const { ada } = w.others;
    const { router, app } = mount(w, at('/app'), `/o/${w.org}/members`);
    expect(screen.queryByTestId('members.invite.open')).toBeNull();
    expect(screen.queryByTestId('members.item.grant')).toBeNull();
    fireEvent.click(screen.getByTestId('members.leave'));
    w.client.on(`POST /v1/orgs/${w.org}/log`, () => {
      throw new HubError('forbidden', 403);
    });
    fireEvent.click(screen.getByTestId('members.leave-dialog.confirm'));
    expect(await screen.findByTestId('members.leave-dialog.error')).toHaveAttribute('data-code', 'forbidden');
    w.client.on(`POST /v1/orgs/${w.org}/log`, (body) => w.hub.append(w.me.id, body as never));
    fireEvent.click(screen.getByTestId('members.leave-dialog.confirm'));
    await waitFor(() => expect(router.state.location.pathname).toBe('/app'));
    expect(app.loadMe).toHaveBeenCalled();
    expect(ada).toBeTruthy();
  });

  it('says so when there is no workgroup left to grant', async () => {
    const { w } = await membersWorld();
    const { bob } = w.others;
    // workgroup one is archived: nothing can be granted
    await w.world.batch(w.others.ada, [{ type: 'wg_archive', wg: await idOf('wg one') }]);
    await w.sync();
    mount(w, at('/x'), `/o/${w.org}/members`);
    const row = screen.getAllByTestId('members.item').find((item) => item.dataset.member === bob.id)!;
    rowAction(row, 'members.item.grant');
    expect(screen.getByTestId('members.grant.none')).toBeInTheDocument();
    expect(screen.getByTestId('members.grant.confirm')).toBeDisabled();
  });
});

describe('invitations', () => {
  it('creates an invitation with chosen workgroups, shows it once and copies link and code', async () => {
    const { w, one } = await membersWorld();
    const writeText = vi.fn(async () => undefined);
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
    mount(w, at('/x'), `/o/${w.org}/members`);
    expect(await screen.findByTestId('members.invites.empty')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('members.invite.open'));
    fireEvent.change(screen.getByTestId('members.invite.role'), { target: { value: 'admin' } });
    fireEvent.change(screen.getByTestId(`members.invite.wg.${one}`), { target: { value: 'write' } });
    fireEvent.change(screen.getByTestId(`members.invite.wg.${one}`), { target: { value: '' } });
    fireEvent.change(screen.getByTestId(`members.invite.wg.${one}`), { target: { value: 'read' } });
    fireEvent.change(screen.getByTestId('members.invite.expiry'), { target: { value: '720' } });
    expect(screen.getByTestId('members.invite.expiry')).toHaveDisplayValue('30 days');
    fireEvent.change(screen.getByTestId('members.invite.name'), { target: { value: 'Dora' } });
    fireEvent.click(screen.getByTestId('members.invite.submit'));
    const code = (await screen.findByTestId('members.invite.code')).textContent!;
    expect(screen.getByTestId('members.invite.link')).toHaveTextContent(`https://hub.example/invite#${code}`);
    const invite = [...w.world.state.invites.values()].at(-1)!;
    expect(invite).toMatchObject({ role: 'admin', wgs: { [one]: 'read' }, expires: '2026-12-21T12:00:00.000Z' });
    fireEvent.click(screen.getByTestId('members.invite.copy-link'));
    expect(await screen.findByText('Copied')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('members.invite.copy-code'));
    await waitFor(() => expect(writeText).toHaveBeenLastCalledWith(code));
    writeText.mockRejectedValueOnce(new Error('denied'));
    fireEvent.click(screen.getByTestId('members.invite.copy-link'));
    await waitFor(() => expect(screen.queryByText('Copied')).toBeNull());
    fireEvent.click(screen.getByTestId('members.invite.done'));
    expect(screen.queryByTestId('members.invite.code')).toBeNull();
    expect(await screen.findAllByTestId('members.invites.item')).toHaveLength(1);
  });

  it('seals an optional personal message into the invitation and refuses one with control characters (E-28)', async () => {
    const { w } = await membersWorld();
    mount(w, at('/x'), `/o/${w.org}/members`);
    fireEvent.click(await screen.findByTestId('members.invite.open'));
    fireEvent.change(screen.getByTestId('members.invite.message'), { target: { value: 'a\u202eb' } });
    fireEvent.change(screen.getByTestId('members.invite.name'), { target: { value: 'Dora' } });
    fireEvent.click(screen.getByTestId('members.invite.submit'));
    expect(await screen.findByTestId('members.invite.error')).toHaveAttribute('data-code', 'params_invalid');
    fireEvent.change(screen.getByTestId('members.invite.message'), { target: { value: '  Hallo <b>Erin</b>  ' } });
    fireEvent.change(screen.getByTestId('members.invite.name'), { target: { value: 'Dora' } });
    fireEvent.click(screen.getByTestId('members.invite.submit'));
    const code = (await screen.findByTestId('members.invite.code')).textContent!;
    const secrets = await inviteSecrets(parseCode(code));
    const pkg = await openPackage(secrets, w.hub.invites.get(secrets.inviteId)!.package_ct);
    expect(pkg.message).toBe('Hallo <b>Erin</b>');
  });

  it('shows refusals of create, list and revoke and revokes', async () => {
    const { w } = await membersWorld();
    w.client.on(`GET /v1/orgs/${w.org}/invites`, () => {
      throw new HubError('unavailable', 503);
    });
    mount(w, at('/x'), `/o/${w.org}/members`);
    expect(await screen.findByTestId('members.invites.error')).toHaveAttribute('data-code', 'unavailable');
    // create refused
    fireEvent.click(screen.getByTestId('members.invite.open'));
    const route = `POST /v1/orgs/${w.org}/invites`;
    const original = w.client.routes.get(route)!;
    w.client.on(route, () => {
      throw new HubError('forbidden', 403);
    });
    fireEvent.change(screen.getByTestId('members.invite.name'), { target: { value: 'Dora' } });
    fireEvent.click(screen.getByTestId('members.invite.submit'));
    expect(await screen.findByTestId('members.invite.error')).toHaveAttribute('data-code', 'forbidden');
    fireEvent.click(screen.getByTestId('members.invite.cancel'));
    expect(screen.queryByTestId('members.invite.form')).toBeNull();
    expect(screen.queryByTestId('members.add')).toBeNull();
    // create and revoke
    w.client.on(route, original);
    w.client.routes.delete(`GET /v1/orgs/${w.org}/invites`);
    w.client.on(`GET /v1/orgs/${w.org}/invites`, () => ({ invites: [...w.hub.invites.values()] }));
    fireEvent.click(screen.getByTestId('members.invite.open'));
    fireEvent.change(screen.getByTestId('members.invite.name'), { target: { value: 'Dora' } });
    fireEvent.click(screen.getByTestId('members.invite.submit'));
    fireEvent.click(await screen.findByTestId('members.invite.done'));
    expect(await screen.findAllByTestId('members.invites.item')).toHaveLength(1);
    const id = [...w.hub.invites.keys()][0]!;
    w.client.on(`POST /v1/orgs/${w.org}/invites/${id}/revoke`, () => {
      throw new HubError('rate_limited', 429);
    });
    fireEvent.click(screen.getByTestId('members.invites.menu.more'));
    fireEvent.click(screen.getByTestId('members.invites.revoke'));
    expect(await screen.findByTestId('members.invites.revoke-error')).toHaveAttribute('data-code', 'rate_limited');
    w.client.on(`POST /v1/orgs/${w.org}/invites/${id}/revoke`, async (body) => {
      const entry = (body as { entry: { body: { seq: number } } }).entry;
      const result = await w.hub.append(w.me.id, {
        expected_seq: entry.body.seq,
        entries: [entry as never],
        wraps: [],
        events: [],
      });
      Object.assign(w.hub.invites.get(id)!, { state: 'revoked', status: 'revoked' });
      return { seq: result.head.seq };
    });
    fireEvent.click(screen.getByTestId('members.invites.menu.more'));
    fireEvent.click(screen.getByTestId('members.invites.revoke'));
    expect(await screen.findByTestId('members.invites.empty')).toBeInTheDocument();
  });

  it('shows the inviter where each invitation stands (KOR-36)', async () => {
    const { w } = await membersWorld();
    const { bob } = w.others;
    // bob has a name, cy none: the accepted invitations name the member or "the invited person"
    names(w, { [bob.id]: 'Bob' });
    // the hub lists the setup's admissions as accepted by the member who joined (its status)
    w.hub.listAccepted(w.me.id);
    mount(w, at('/x'), `/o/${w.org}/members`);
    const accepted = await screen.findAllByTestId('members.invites.accepted');
    // as the prototype words them: the member who joined in the title (where the page knows it), the status one word
    expect(accepted.map((item) => within(item).getByTestId('members.invites.for').textContent)).toEqual([
      'Invitation without a name',
      'Invitation for Bob',
    ]);
    expect(accepted.map((item) => within(item).getByTestId('members.invites.status').textContent)).toEqual([
      'Accepted',
      'Accepted',
    ]);
    // only accepted ones: "no open invitations"
    expect(screen.getByTestId('members.invites.empty')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('members.invite.open'));
    fireEvent.change(screen.getByTestId('members.invite.name'), { target: { value: 'Dora' } });
    fireEvent.click(screen.getByTestId('members.invite.submit'));
    fireEvent.click(await screen.findByTestId('members.invite.done'));
    const item = await screen.findByTestId('members.invites.item');
    expect(item).toHaveAttribute('data-status', 'open');
    expect(within(item).getByTestId('members.invites.status')).toHaveTextContent('Not opened yet');
    expect(screen.queryByTestId('members.invites.empty')).toBeNull();
  });

  it('labels expiries in hours and days', () => {
    expect(expiryLabel(6)).toEqual({ key: 'members.invite.expiry.hours', count: 6 });
    expect(expiryLabel(72)).toEqual({ key: 'members.invite.expiry.days', count: 3 });
  });
});

describe('the list pages of the members and their invitations', () => {
  const pages = [
    { path: '/o/:org/members/all', element: <AllMembersScreen /> },
    { path: '/o/:org/members/invites', element: <MemberInvitesScreen /> },
  ];

  it('lists every member with the facts and the row menu of the members page', async () => {
    const { w } = await membersWorld();
    const { ada, bob, cy } = w.others;
    names(w, { [ada.id]: 'Ada', [bob.id]: 'Bob', [cy.id]: 'Cy' });
    mount(w, pages, `/o/${w.org}/members/all`);
    const order = () => screen.getAllByTestId('members.item').map((item) => item.getAttribute('data-member'));
    // the admins first, then by name
    expect(order()).toEqual([ada.id, cy.id, bob.id]);
    expect(screen.getByTestId('members.all.count')).toHaveTextContent('3');
    expect(screen.getByTestId('members.all.back')).toHaveAttribute('href', `/o/${w.org}/members`);
    const row = screen.getAllByTestId('members.item').at(-1)!;
    expect(within(row).getByTestId('members.item.role')).toHaveTextContent('Member');
    // the row menu opens the same dialogs
    rowAction(row, 'members.item.remove');
    expect(screen.getByTestId('members.remove')).toHaveTextContent('Bob');
  });

  it('orders and searches every member', async () => {
    const { w } = await membersWorld();
    const { ada, bob, cy } = w.others;
    names(w, { [ada.id]: 'Ada', [bob.id]: 'Bob', [cy.id]: 'Cy' });
    const { router } = mount(w, pages, `/o/${w.org}/members/all?sort=name`);
    const order = () => screen.getAllByTestId('members.item').map((item) => item.getAttribute('data-member'));
    expect(order()).toEqual([ada.id, bob.id, cy.id]);
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'bo' } });
    await waitFor(() => expect(order()).toEqual([bob.id]));
    // a name never stands in the address
    expect(`${router.state.location.search}${router.state.location.hash}`).toBe('?sort=name');
  });

  it('shows the invitations to admins only and asks the hub for none for anyone else', async () => {
    const { w } = await membersWorld('bob');
    mount(w, pages, `/o/${w.org}/members/invites`);
    expect(screen.getByTestId('members.not-found')).toBeInTheDocument();
    expect(w.client.of(`GET /v1/orgs/${w.org}/invites`)).toHaveLength(0);
  });

  it('lists the current invitations the hub keeps, an accepted one without an expiry', async () => {
    const { w } = await membersWorld();
    names(w, { [w.others.bob.id]: 'Bob' });
    w.hub.listAccepted(w.me.id);
    mount(w, pages, `/o/${w.org}/members/invites`);
    const rows = await screen.findAllByTestId('members.invites.accepted');
    expect(rows.map((row) => within(row).getByTestId('members.invites.for').textContent)).toEqual([
      'Invitation without a name',
      'Invitation for Bob',
    ]);
    expect(rows[0]).not.toHaveTextContent('Expires');
    expect(w.client.of(`GET /v1/orgs/${w.org}/invites`)[0]!.target).toBe(
      `/v1/orgs/${w.org}/invites?kind=user&state=current&limit=100`,
    );
    expect(screen.getByTestId('members.invites-all.back')).toHaveAttribute('href', `/o/${w.org}/members`);
  });

  it('orders the invitations by who is invited, where each stands and when it expires', async () => {
    const { w } = await membersWorld();
    names(w, { [w.others.bob.id]: 'Bob' });
    w.hub.listAccepted(w.me.id);
    const invite = (hours: number, fill: number) =>
      createInvite(w.context, w.org, {
        request: { kind: 'user', role: 'member', wgs: {}, hours },
        directory: EMPTY_DIRECTORY,
        hubKey: { id: 'hub-test', public_key: 'A'.repeat(43) },
        origin: 'https://hub.example',
        code: () => new Uint8Array(16).fill(fill),
      });
    const day = await invite(24, 3);
    const week = await invite(168, 4);
    w.hub.invites.get(day.inviteId)!.status = 'opened';
    const { router } = mount(w, pages, `/o/${w.org}/members/invites`);
    const statuses = () =>
      screen.getAllByTestId(/^members\.invites\.(accepted|item)$/).map((node) => node.dataset.status);
    const order = (sort: string) =>
      act(async () => void (await router.navigate(`/o/${w.org}/members/invites?sort=${sort}`)));
    // the newest first
    await waitFor(() => expect(statuses()).toEqual(['open', 'opened', 'accepted', 'accepted']));
    await order('invitation');
    expect(screen.getAllByTestId('members.invites.for')[0]).toHaveTextContent(/^Invitation for Bob$/);
    // "Accepted", "Link opened – not joined yet", "Not opened yet"
    await order('status');
    expect(statuses()).toEqual(['accepted', 'accepted', 'opened', 'open']);
    // the last to expire first; an accepted one no longer expires and stands last
    await order('expires');
    expect(Date.parse(week.expires)).toBeGreaterThan(Date.parse(day.expires));
    expect(statuses()).toEqual(['open', 'opened', 'accepted', 'accepted']);
  });

  it('tells a failed read of the invitations from an empty list', async () => {
    const { w } = await membersWorld();
    w.client.on(`GET /v1/orgs/${w.org}/invites`, () => {
      throw new HubError('unavailable', 503);
    });
    mount(w, pages, `/o/${w.org}/members/invites`);
    expect(await screen.findByTestId('members.invites.error')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.queryByTestId('lists.loading')).toBeNull();
    expect(screen.queryByTestId('members.invites.empty')).toBeNull();
    w.client.on(`GET /v1/orgs/${w.org}/invites`, () => ({ invites: [], next_before: null, total: 0 }));
    fireEvent.click(screen.getByTestId('members.invites.error.retry'));
    expect(await screen.findByTestId('members.invites.empty')).toBeVisible();
    expect(screen.queryByTestId('members.invites.error')).toBeNull();
  });

  it.each(['all', 'invites'])('waits for the log of the organization on the page "%s"', async (page) => {
    const { w } = await membersWorld();
    mount(w, pages, `/o/other/members/${page}`);
    expect(screen.getByTestId('members.loading')).toBeVisible();
    expect(screen.queryByTestId('members.not-found')).toBeNull();
  });

  it('says above every member that the tasks per person are being counted, or that the hub cut its people', async () => {
    const { w } = await membersWorld();
    setConfig(w.store, { ...CONFIG, features: { [WORK_MANAGEMENT]: true } });
    w.client.on(`GET /v1/orgs/${w.org}/tasks/counts`, () => ({ counting: { reason: 'building' } }));
    mount(w, pages, `/o/${w.org}/members/all`);
    expect(await screen.findByTestId('tasks.group.person.counting')).toBeVisible();
    expect(screen.queryByTestId('members.item.open')).toBeNull();
    cleanup();
    const { w: cut } = await membersWorld();
    setConfig(cut.store, { ...CONFIG, features: { [WORK_MANAGEMENT]: true } });
    cut.client.on(`GET /v1/orgs/${cut.org}/tasks/counts`, () => ({
      people: { items: [{ person_id: cut.others.bob.id, open: 3, active: 1 }], complete: false },
    }));
    mount(cut, pages, `/o/${cut.org}/members/all`);
    expect(await screen.findByTestId('tasks.group.person.incomplete')).toHaveTextContent(
      'The figures name the 1 people',
    );
    expect(screen.queryByTestId('tasks.group.person.counting')).toBeNull();
    expect(screen.getAllByTestId('members.item.open').map((cell) => cell.textContent)).toContain('3 open');
  });
});

describe('dialog and progress', () => {
  it('traps the focus, closes on Escape unless busy and returns the focus', async () => {
    const opener = document.createElement('button');
    document.body.append(opener);
    opener.focus();
    const close = vi.fn();
    const view = render(
      <Dialog title="T" testId="d" onClose={close}>
        <button type="button">first</button>
        <button type="button">last</button>
      </Dialog>,
    );
    const [first, last] = within(screen.getByTestId('d')).getAllByRole('button');
    expect(first).toHaveFocus();
    fireEvent.keyDown(first!, { key: 'Tab', shiftKey: true });
    expect(last).toHaveFocus();
    fireEvent.keyDown(last!, { key: 'Tab' });
    expect(first).toHaveFocus();
    fireEvent.keyDown(first!, { key: 'Tab' });
    fireEvent.keyDown(first!, { key: 'a' });
    expect(first).toHaveFocus();
    fireEvent.keyDown(first!, { key: 'Escape' });
    expect(close).toHaveBeenCalledTimes(1);
    view.rerender(
      <Dialog title="T" testId="d" busy onClose={close}>
        <p>nothing focusable</p>
      </Dialog>,
    );
    fireEvent.keyDown(screen.getByTestId('d'), { key: 'Escape' });
    fireEvent.keyDown(screen.getByTestId('d'), { key: 'Tab' });
    expect(close).toHaveBeenCalledTimes(1);
    view.unmount();
    expect(opener).toHaveFocus();
    opener.remove();
  });

  it('shows "Saving …" and the attempt after seq_conflict', () => {
    const { rerender } = render(
      <I18nProvider value={createI18n('en')}>
        <Progress view={NO_PROGRESS} testId="p" />
      </I18nProvider>,
    );
    expect(screen.getByTestId('p.progress')).toHaveTextContent('Saving …');
    expect(screen.queryByTestId('p.progress.attempt')).toBeNull();
    rerender(
      <I18nProvider value={createI18n('en')}>
        <Progress view={advance({ step: 'retry', attempt: 2 })} testId="p" />
      </I18nProvider>,
    );
    expect(screen.getByTestId('p.progress.attempt')).toHaveTextContent('attempt 2 of 3');
    expect(screen.getByTestId('p.progress.save')).toBeInTheDocument();
  });

  it('runs, reports progress, shows a refusal and retries', async () => {
    let release: () => void = () => undefined;
    const run = vi.fn(
      (progress: (step: never) => void) =>
        new Promise<void>((resolve, reject) => {
          progress({ step: 'retry', attempt: 2 } as never);
          if (run.mock.calls.length === 1) reject(new HubError('last_admin', 403));
          else release = resolve;
        }),
    );
    const done = vi.fn();
    render(
      <I18nProvider value={createI18n('en')}>
        <ActionDialog title="T" testId="a" confirmLabel="Go" run={run} onDone={done} onClose={() => undefined} />
      </I18nProvider>,
    );
    fireEvent.click(screen.getByTestId('a.confirm'));
    expect(await screen.findByTestId('a.error')).toHaveAttribute('data-code', 'last_admin');
    fireEvent.click(screen.getByTestId('a.confirm'));
    expect(await screen.findByTestId('a.progress.attempt')).toBeInTheDocument();
    expect(screen.getByTestId('a.confirm')).toBeDisabled();
    expect(screen.getByTestId('a.cancel')).toBeDisabled();
    await act(async () => release());
    expect(done).toHaveBeenCalled();
  });
});

describe("the hub's counts per member while the hub counts them (KEPT-COUNTS)", () => {
  it('says calmly that the tasks per person are being counted, with no column and no figure meanwhile', async () => {
    const { w } = await membersWorld();
    setConfig(w.store, { ...CONFIG, features: { [WORK_MANAGEMENT]: true } });
    w.client.on(`GET /v1/orgs/${w.org}/tasks/counts`, () => ({ counting: { reason: 'building' } }));
    mount(w, at('/x'), `/o/${w.org}/members`);
    expect(await screen.findByTestId('tasks.group.person.counting')).toHaveTextContent(
      'The tasks per person are being counted. The figures appear shortly.',
    );
    expect(screen.getAllByTestId('members.item').length).toBeGreaterThan(0);
    expect(screen.queryByTestId('members.item.open')).toBeNull();
    expect(screen.queryByTestId('tasks.group.person.failed')).toBeNull();
  });
});

describe("the hub's counts per member", () => {
  const row = (id: string, i: number): MemberRow => ({
    id,
    name: `Member ${i}`,
    role: 'member',
    access: [],
    isMe: false,
    lastAdmin: false,
    joinedSeq: i + 1,
    nameSource: { source: 'own', by: null },
  });
  const rows = ['u1', 'u2'].map(row);
  const showList = (people: PeopleCounts, locale: 'en' | 'de' = 'en') =>
    render(
      <I18nProvider value={createI18n(locale)}>
        <MemoryRouter>
          <MemberList
            rows={rows}
            admin={false}
            directory={EMPTY_DIRECTORY}
            onOpen={vi.fn()}
            people={people}
            allTo="/all"
          />
        </MemoryRouter>
      </I18nProvider>,
    );
  const cells = (id: string) => screen.getAllByTestId(id).map((cell) => cell.textContent);
  const states = { merge: 0, waiting: 2, working: 0, pending: 0, unknown: 0, noagent: 0, done: 0 };

  it('shows "–" for a member the hub did not name when it cut its people, and says so', () => {
    showList({
      order: ['u2'],
      counts: new Map([['u2', { open: 3, active: 1, byWorkState: states }]]),
      complete: false,
      workStates: true,
    });
    expect(cells('members.item.open')).toEqual(['– open', '3 open']);
    expect(cells('members.item.waiting')).toEqual(['– waiting', '2 waiting']);
    expect(cells('members.item.running')).toEqual(['– running agents', '1 running agents']);
    expect(screen.getByTestId('tasks.group.person.incomplete')).toHaveTextContent('The figures name the 1 people');
    // a figure that is not known sorts below every number, also below a 0
    fireEvent.click(screen.getAllByTestId('members.list.sort').find((button) => button.dataset.column === 'open')!);
    expect(cells('members.item.open')).toEqual(['3 open', '– open']);
  });

  it('shows 0 for a member the hub did not name when its people are complete, and no note', () => {
    showList({ order: ['u2'], counts: new Map([['u2', { open: 3, active: 1 }]]), complete: true });
    expect(cells('members.item.open')).toEqual(['0 open', '3 open']);
    expect(screen.queryByTestId('tasks.group.person.incomplete')).toBeNull();
  });

  it('keeps the column "Waiting" when nobody has an open task, from the form of the answer', () => {
    showList({ order: [], counts: new Map(), complete: true, workStates: true });
    expect(cells('members.item.waiting')).toEqual(['0 waiting', '0 waiting']);
  });

  it('orders the members by each column, and counts no waiting task where the hub names none', () => {
    const access = [{ wg: 'w1', access: 'read' as const, isDefault: false, inherited: false }];
    const zed: MemberRow = { ...row('u1', 0), name: 'Zed', access };
    const amy: MemberRow = { ...row('u2', 1), name: 'Amy', role: 'admin' };
    const nobody: MemberRow = { ...row('u3', 2), name: null, nameSource: null };
    const people: PeopleCounts = {
      order: ['u1', 'u2'],
      counts: new Map([
        ['u1', { open: 5, active: 1 }],
        ['u2', { open: 2, active: 2, byWorkState: states }],
      ]),
      complete: true,
      workStates: true,
    };
    render(
      <I18nProvider value={createI18n('en')}>
        <MemoryRouter>
          <MemberList
            rows={[zed, amy, nobody]}
            allTo="/o/o1/members/all"
            admin={false}
            directory={EMPTY_DIRECTORY}
            onOpen={vi.fn()}
            people={people}
          />
        </MemoryRouter>
      </I18nProvider>,
    );
    expect(cells('members.item.waiting')).toEqual(['0 waiting', '2 waiting', '0 waiting']);
    // no name: a sentence, marked as none
    expect(screen.getAllByTestId('members.item.name').map((name) => name.dataset.source)).toEqual([
      'own',
      'own',
      'none',
    ]);
    const order = (column: string) => {
      fireEvent.click(screen.getAllByTestId('members.list.sort').find((head) => head.dataset.column === column)!);
      return screen.getAllByTestId('members.item').map((item) => item.dataset.member);
    };
    expect(order('name')).toEqual(['u2', 'u3', 'u1']);
    expect(order('open')).toEqual(['u1', 'u2', 'u3']);
    expect(order('role')).toEqual(['u2', 'u1', 'u3']);
    expect(order('workgroups').at(-1)).toBe('u1');
    expect(order('running')).toEqual(['u2', 'u1', 'u3']);
    expect(order('open')).toEqual(['u1', 'u2', 'u3']);
    expect(order('waiting')).toEqual(['u2', 'u1', 'u3']);
  });

  it("writes the figures in the reader's locale", () => {
    const people: PeopleCounts = {
      order: ['u1'],
      counts: new Map([['u1', { open: 1234, active: 1001, byWorkState: { ...states, waiting: 1200 } }]]),
      complete: true,
      workStates: true,
    };
    const { unmount } = showList(people);
    expect(cells('members.item.open')[0]).toBe('1,234 open');
    expect(cells('members.item.waiting')[0]).toBe('1,200 waiting');
    expect(cells('members.item.running')[0]).toBe('1,001 running agents');
    unmount();
    showList(people, 'de');
    expect(cells('members.item.open')[0]).toMatch(/^1\.234 /);
    expect(cells('members.item.running')[0]).toMatch(/^1\.001 /);
  });
});
