// The rows of open invitations as a card table (`InviteList`, 06-web.md section 7.3) without words of their own: each is
// called "Invitation", an order by that word leaves them as they are, and the one by the expiry does not.
import { fireEvent, render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { formatTime } from '../../src/core/encoding/time';
import { createI18n } from '../../src/core/i18n';
import type { InviteRow } from '../../src/core/org/invites';
import { I18nProvider } from '../../src/ui/i18n';
import { InviteList } from '../../src/ui/screens/members/OpenInvites';

const NOW = Date.now();
const row = (id: string, hours: number): InviteRow => ({
  invite_id: id,
  kind: 'user',
  state: 'open',
  status: 'open',
  accepted_by: null,
  created_at: formatTime(NOW),
  expires_at: formatTime(NOW + hours * 3_600_000),
  created_by: 'someone',
});

it('keeps invitations without words of their own in their order, and orders them by their expiry', () => {
  const onRevoke = vi.fn();
  render(
    <I18nProvider value={createI18n('en')}>
      <InviteList prefix="members.invites" rows={[row('soon', 1), row('late', 9)]} busy={false} onRevoke={onRevoke} />
    </I18nProvider>,
  );
  const labels = screen.getAllByTestId('members.invites.label').map((label) => label.textContent);
  expect(labels).toEqual(['Invitation', 'Invitation']);
  const orderBy = (column: string) =>
    fireEvent.click(screen.getAllByTestId('members.invites.rows.sort').find((head) => head.dataset.column === column)!);
  /** Revokes the first row, which says which invitation it is. */
  const first = () => {
    fireEvent.click(screen.getAllByTestId('members.invites.menu.more')[0]!);
    fireEvent.click(screen.getByTestId('members.invites.revoke'));
    return onRevoke.mock.lastCall;
  };
  orderBy('invitation');
  expect(first()).toEqual(['soon']);
  // the longest valid first
  orderBy('expires');
  expect(first()).toEqual(['late']);
});
