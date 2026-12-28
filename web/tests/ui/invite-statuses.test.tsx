// U-WEB-ui-members (ADR-086 sections 1 and 2, KOR-36): the inviter's invitation list at volume – the hub's status of
// each invitation, read page by page and checked against the verified log, rendered as a window of at most `MAX_ROWS`
// rows of the card table; rows of hub pages not read yet wait for "Load more".
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeAll, describe, expect, it, vi } from 'vitest';
import { formatTime } from '../../src/core/encoding/time';
import { createI18n } from '../../src/core/i18n';
import type { Invite, OrgState, Principal } from '../../src/core/log/state';
import type { InviteRow } from '../../src/core/org/invites';
import { I18nProvider } from '../../src/ui/i18n';
import { InviteStatuses } from '../../src/ui/screens/members/InviteSection';
import { MAX_ROWS } from '../../src/ui/screens/members/lists';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { FakeClient } from '../core/tasks/world';
import { EMPTY_DIRECTORY } from '../../src/core/tasks/directory';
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
    return { invites: rows.slice(start, end), next_before: end < rows.length ? String(end) : null, ...extra };
  });
}

function show(client: FakeClient, state: OrgState = logState()) {
  const app = { store: {}, tasks: { client, now: () => NOW }, config: {} };
  return render(
    <AppEnvProvider value={{ app: appStandIn(app), credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n('en')}>
        <InviteStatuses
          org={ORG_ID}
          version={0}
          state={state}
          directory={{
            ...EMPTY_DIRECTORY,
            orgName: 'Org',
            members: new Map([['bob', 'Bob']]),
            sources: new Map([['bob', { source: 'own', by: null }]]),
          }}
        />
      </I18nProvider>
    </AppEnvProvider>,
  );
}

const rows = () => screen.queryByTestId('members.invites.rows')?.querySelectorAll('tbody > tr[data-status]') ?? [];

describe('the inviter’s invitation list at volume', () => {
  // jsdom has no layout
  beforeAll(() => {
    Element.prototype.scrollIntoView = vi.fn();
  });

  it('windows 600 invitations and shows older ones only after their hub page was read', async () => {
    const client = new FakeClient();
    // newest first; the accepted ones are the oldest rows of the hub's list
    const all = [...Array.from({ length: COUNT }, (_, n) => hint(id(COUNT - 1 - n))), ACC_B, ACC_A];
    all[0] = hint(id(COUNT - 1), { status: 'opened', opened_at: '2026-11-24T11:00:00.000Z' });
    all[1] = hint(id(COUNT - 2), { status: 'registered' });
    paged(client, all, 100);
    show(client);
    // the first hub page names 100 invitations: nothing older is shown yet
    await waitFor(() => expect(rows()).toHaveLength(100));
    expect(rows()[0]).toHaveAttribute('data-status', 'opened');
    expect(rows()[1]).toHaveAttribute('data-status', 'registered');
    expect(rows()[2]).toHaveAttribute('data-testid', 'members.invites.item');
    expect(screen.queryByTestId('members.invites.empty')).toBeNull();
    fireEvent.click(screen.getByTestId('members.invites.load-more'));
    await waitFor(() => expect(rows()).toHaveLength(MAX_ROWS));
    // read to the end: at most `MAX_ROWS` rows stand in the window at any time
    for (let i = 0; i < 10 && screen.queryByTestId('members.invites.load-more') !== null; i += 1) {
      const button = screen.getByTestId('members.invites.load-more');
      await waitFor(() => expect(button).not.toBeDisabled());
      fireEvent.click(button);
      await waitFor(() =>
        expect(screen.queryByTestId('members.invites.load-more')?.hasAttribute('disabled') ?? false).toBe(false),
      );
      expect(rows().length).toBeLessThanOrEqual(MAX_ROWS);
    }
    // the window moves to the end: the accepted ones follow at their place, named by the member who joined
    for (let i = 0; i < 20 && screen.queryByTestId('members.invites.below') !== null; i += 1)
      fireEvent.click(screen.getByTestId('members.invites.below'));
    const accepted = await screen.findAllByTestId('members.invites.accepted');
    // as the prototype words them: the member who joined in the title (where the page knows it), the status one word
    expect(accepted.map((row) => within(row).getByTestId('members.invites.for').textContent)).toEqual([
      'Invitation without a name',
      'Invitation for Bob',
    ]);
    expect(accepted.map((row) => within(row).getByTestId('members.invites.status').textContent)).toEqual([
      'Accepted',
      'Accepted',
    ]);
    expect(rows().length).toBeLessThanOrEqual(MAX_ROWS);
    expect(screen.getByTestId('members.invites.above')).toHaveTextContent(`${COUNT + 2 - MAX_ROWS} invitations above`);
  });

  it('offers "Load more" while the read pages name no invitation of the log, and says when the hub cut its list', async () => {
    const client = new FakeClient();
    // the newest page names only invitations the log does not know (device invitations of another kind, forged)
    paged(client, [hint('forged'), hint(id(5)), ACC_A], 1, { truncated: true });
    show(client);
    const more = await screen.findByTestId('members.invites.load-more');
    expect(screen.getByTestId('members.invites.truncated')).toBeInTheDocument();
    expect(screen.queryByTestId('members.invites.empty')).toBeNull();
    fireEvent.click(more);
    await waitFor(() => expect(rows()).toHaveLength(1));
    expect(rows()[0]).toHaveAttribute('data-status', 'open');
  });

  it('orders the invitations by title, status and expiry, an accepted one without an expiry last', async () => {
    const client = new FakeClient();
    paged(client, [hint(id(5), { status: 'opened' }), hint(id(4), { status: 'registered' }), ACC_A], 100);
    const state = logState();
    // the expiry is the signed entry's: the registered one ends first
    const sooner = { ...state.invites.get(id(4))!, expires: formatTime(NOW + 1_800_000) };
    show(client, { ...state, invites: new Map(state.invites).set(id(4), sooner) } as unknown as OrgState);
    const statuses = () => [...rows()].map((row) => row.getAttribute('data-status'));
    await waitFor(() => expect(statuses()).toEqual(['opened', 'registered', 'accepted']));
    const orderBy = (column: string) =>
      fireEvent.click(
        screen.getAllByTestId('members.invites.rows.sort').find((head) => head.getAttribute('data-column') === column)!,
      );
    // Accepted, Account created, Link opened
    orderBy('status');
    expect(statuses()).toEqual(['accepted', 'registered', 'opened']);
    orderBy('expires');
    expect(statuses()).toEqual(['opened', 'registered', 'accepted']);
    orderBy('expires');
    expect(statuses()).toEqual(['registered', 'opened', 'accepted']);
    // "Invitation for Bob" before the ones without a name
    orderBy('invitation');
    expect(statuses()[0]).toBe('accepted');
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
    expect(await screen.findByTestId('members.invites.error')).toBeInTheDocument();
    expect(screen.getAllByTestId('members.invites.item')).toHaveLength(1);
  });
});
