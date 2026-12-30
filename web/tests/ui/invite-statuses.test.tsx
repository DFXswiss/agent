// U-WEB-ui-members (ADR-086 sections 1 and 2, KOR-36): the inviter's invitation list at volume – the hub's status of
// each invitation, checked against the verified log: the members page asks for the ten newest and names the hub's total
// in its one link, the list page reads the hub's pages while the reader scrolls.
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeAll, describe, expect, it, vi } from 'vitest';
import { formatTime } from '../../src/core/encoding/time';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import type { Invite, OrgState, Principal } from '../../src/core/log/state';
import type { InviteRow } from '../../src/core/org/invites';
import { I18nProvider } from '../../src/ui/i18n';
import { InviteStatuses } from '../../src/ui/screens/members/InviteSection';
import { useInviteStatuses } from '../../src/ui/screens/members/invite-list';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { FakeClient } from '../core/tasks/world';
import { type Directory, EMPTY_DIRECTORY } from '../../src/core/tasks/directory';
import { appStandIn } from './app-stand-in';

const ORG_ID = 'org-1';
const NOW = Date.UTC(2026, 10, 24, 12);
const COUNT = 600;
const id = (n: number) => `inv${String(n).padStart(4, '0')}`;

/** A log with `COUNT` open user invitations (seq = n + 10) and two accepted ones (seq 1 and 2). */
function logState(): OrgState {
  const invites = new Map<string, Invite>();
  const invite = (inviteId: string, seq: number, acceptedSeq: number | null): Invite => ({
    inviteId,
    pkInv: 'pk',
    kind: 'user',
    role: 'member',
    wgs: {},
    expires: formatTime(NOW + 3_600_000),
    seq,
    revokedSeq: null,
    acceptedSeq,
    createdBy: 'alice',
    creatorEnded: false,
  });
  invites.set('acc-a', invite('acc-a', 1, 3));
  invites.set('acc-b', invite('acc-b', 2, 4));
  for (let n = 0; n < COUNT; n += 1) invites.set(id(n), invite(id(n), n + 10, null));
  const principals = new Map<string, Principal>([['bob', { id: 'bob', joinedSeq: 3 } as Principal]]);
  return { invites, principals } as unknown as OrgState;
}

const hint = (inviteId: string, extra: Partial<InviteRow> = {}): InviteRow => ({
  invite_id: inviteId,
  kind: 'user',
  state: 'open',
  status: 'open',
  accepted_by: null,
  created_at: formatTime(NOW),
  expires_at: formatTime(NOW + 3_600_000),
  created_by: 'ada',
  ...extra,
});

/** The accepted ones as the hub lists them: acc-a by Bob (the log's accept admitted him), acc-b by someone unnamed. */
const ACC_A = hint('acc-a', { state: 'used', status: 'accepted', accepted_by: 'bob' });
const ACC_B = hint('acc-b', { state: 'used', status: 'accepted', accepted_by: null });

/** The hub's list newest first in pages of `size`, `next_before` the index of the next page. */
function paged(client: FakeClient, rows: InviteRow[], size: number, extra: object = {}) {
  client.on(`GET /v1/orgs/${ORG_ID}/invites`, (_body, target) => {
    const before = new URLSearchParams(String(target).split('?')[1]).get('before');
    const start = before === null ? 0 : Number(before);
    const end = start + size;
    return {
      invites: rows.slice(start, end),
      next_before: end < rows.length ? String(end) : null,
      total: rows.length,
      ...extra,
    };
  });
}

const DIRECTORY: Directory = {
  ...EMPTY_DIRECTORY,
  orgName: 'Org',
  members: new Map([['bob', 'Bob']]),
  sources: new Map([['bob', { source: 'own', by: null }]]),
};

function show(client: FakeClient, state: OrgState = logState()) {
  const app = { store: {}, tasks: { client, now: () => NOW }, config: {} };
  return render(
    <AppEnvProvider value={{ app: appStandIn(app), credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n('en')}>
        <MemoryRouter>
          <InviteStatuses org={ORG_ID} version={0} state={state} directory={DIRECTORY} allTo="/all" />
        </MemoryRouter>
      </I18nProvider>
    </AppEnvProvider>,
  );
}

const rows = () => screen.queryByTestId('members.invites.rows')?.querySelectorAll('tbody > tr[data-status]') ?? [];

/** The hook of the list page over the same client (the page itself: `members.test.tsx`). */
function Listed({ state }: { readonly state: OrgState }) {
  const { list, entries } = useInviteStatuses({ org: ORG_ID, state, version: 0, directory: DIRECTORY });
  return (
    <button data-testid="listed" onClick={list.paging.loadMore}>
      {`${entries.length} ${list.more}`}
    </button>
  );
}

describe('the inviter’s invitation list at volume', () => {
  // jsdom has no layout
  beforeAll(() => {
    Element.prototype.scrollIntoView = vi.fn();
  });

  it('asks for the ten newest and names the total of the hub in its one link', async () => {
    const client = new FakeClient();
    // newest first; the accepted ones are the oldest rows of the hub's list
    const all = [...Array.from({ length: COUNT }, (_, n) => hint(id(COUNT - 1 - n))), ACC_B, ACC_A];
    all[0] = hint(id(COUNT - 1), { status: 'opened', opened_at: '2026-11-24T11:00:00.000Z' });
    all[1] = hint(id(COUNT - 2), { status: 'registered' });
    paged(client, all, 10);
    show(client);
    await waitFor(() => expect(rows()).toHaveLength(10));
    expect(client.of(`GET /v1/orgs/${ORG_ID}/invites`).map((call) => call.target)).toEqual([
      `/v1/orgs/${ORG_ID}/invites?kind=user&state=current&limit=10`,
    ]);
    expect(rows()[0]).toHaveAttribute('data-status', 'opened');
    expect(rows()[1]).toHaveAttribute('data-status', 'registered');
    expect(rows()[2]).toHaveAttribute('data-testid', 'members.invites.item');
    expect(screen.queryByTestId('members.invites.empty')).toBeNull();
    const link = screen.getByTestId('members.invites-list.show-all');
    expect(link).toHaveAttribute('href', '/all');
    expect(link).toHaveAttribute('data-total', String(COUNT + 2));
  });

  it('leads to the whole list while the log confirms none of the read ones, and says when the hub cut it', async () => {
    const client = new FakeClient();
    // the newest page names only an invitation the log does not know (a forged one)
    paged(client, [hint('forged'), hint(id(5)), ACC_A], 1, { truncated: true, total: undefined });
    show(client);
    const link = await screen.findByTestId('members.invites-list.show-all');
    expect(link).not.toHaveAttribute('data-total');
    expect(screen.getByTestId('members.invites.truncated')).toBeInTheDocument();
    expect(screen.queryByTestId('members.invites.empty')).toBeNull();
    expect(rows()).toHaveLength(0);
  });

  it('shows the invitations in the order of the hub, without an order of these ten', async () => {
    const client = new FakeClient();
    paged(client, [hint(id(5), { status: 'opened' }), hint(id(4), { status: 'registered' }), ACC_A], 100);
    show(client);
    const statuses = () => [...rows()].map((row) => row.getAttribute('data-status'));
    await waitFor(() => expect(statuses()).toEqual(['opened', 'registered', 'accepted']));
    // the orders by title, status and expiry are the list page's, once it is read whole
    expect(screen.queryByTestId('members.invites.rows.sort')).toBeNull();
  });

  it('says "no open invitations" when every listed one is accepted and keeps the rows after a failed revocation', async () => {
    const client = new FakeClient();
    paged(client, [ACC_B, ACC_A], 100);
    const view = show(client);
    expect(await screen.findByTestId('members.invites.empty')).toBeInTheDocument();
    expect(screen.getAllByTestId('members.invites.accepted')).toHaveLength(2);
    view.unmount();
    paged(client, [hint(id(1))], 100);
    show(client);
    fireEvent.click(await screen.findByTestId('members.invites.menu.more'));
    const revoke = screen.getByTestId('members.invites.revoke');
    // the revocation reads the store's log; the stub has none: refused, the row stays
    await act(async () => fireEvent.click(revoke));
    expect(await screen.findByTestId('members.invites.revoke-error')).toBeInTheDocument();
    // reading the list again would not revoke anything: the refusal offers no "Try again"
    expect(screen.queryByTestId('members.invites.error.retry')).toBeNull();
    expect(screen.getAllByTestId('members.invites.item')).toHaveLength(1);
  });

  it('says why the list did not load and reads it again', async () => {
    const client = new FakeClient();
    client.on(`GET /v1/orgs/${ORG_ID}/invites`, () => {
      throw new HubError('unavailable', 503);
    });
    show(client);
    const failed = await screen.findByTestId('members.invites.error');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(screen.queryByTestId('members.invites.revoke-error')).toBeNull();
    paged(client, [hint(id(1))], 100);
    fireEvent.click(screen.getByTestId('members.invites.error.retry'));
    expect(await screen.findAllByTestId('members.invites.item')).toHaveLength(1);
    expect(screen.queryByTestId('members.invites.error')).toBeNull();
  });

  it('shows older ones only after their hub page was read', async () => {
    const client = new FakeClient();
    const all = [...Array.from({ length: 150 }, (_, n) => hint(id(149 - n))), ACC_B, ACC_A];
    paged(client, all, 100);
    const app = { store: {}, tasks: { client, now: () => NOW }, config: {} };
    render(
      <AppEnvProvider value={{ app: appStandIn(app), credentials: {} as never, origin: 'https://hub.example' }}>
        <I18nProvider value={createI18n('en')}>
          <Listed state={logState()} />
        </I18nProvider>
      </AppEnvProvider>,
    );
    await waitFor(() => expect(screen.getByTestId('listed')).toHaveTextContent('100 true'));
    fireEvent.click(screen.getByTestId('listed'));
    await waitFor(() => expect(screen.getByTestId('listed')).toHaveTextContent('152 false'));
  });
});
