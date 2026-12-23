// The membership confirmation in the header (KOR-36): it names the org, falls back to a neutral name while the org name
// is not known yet, shows only in the org that was joined, and closes. The browser suite reaches the fallback only when
// the join wins the race against loading the org directory, which depends on the machine; this covers it on every one.
import { act, fireEvent, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { noteCredentialRotation } from '../../src/core/store/slices/credentials';
import { noteJoined } from '../../src/core/store/slices/joined';
import { receive } from '../../src/core/store/slices/notifications';
import { Header } from '../../src/ui/shell/Header';
import { headerItem as bellItem } from '../../src/ui/shell/header/bell';
import { headerItem as credentialsItem } from '../../src/ui/shell/header/credentials';
import { headerItem as joinedItem, JoinedNotice } from '../../src/ui/shell/header/joined';
import { notification } from '../core/notifications/rows';
import { boardWorld } from '../core/whiteboards/world';
import { mount } from './chat-world';

describe('joined notice', () => {
  it('names an org without a known name neutrally, shows only in that org and closes', async () => {
    const w = await boardWorld();
    w.store.update('session', (session) => ({ ...session, activeOrg: w.org }));
    mount(w, [{ path: '/', element: <JoinedNotice /> }], '/');
    expect(screen.queryByTestId('shell.joined')).toBeNull();
    act(() => noteJoined(w.store, { org: 'another org', orgName: 'Other' }));
    expect(screen.queryByTestId('shell.joined')).toBeNull();
    act(() => noteJoined(w.store, { org: w.org, orgName: '' }));
    const notice = screen.getByTestId('shell.joined');
    expect(notice).toHaveAttribute('data-org', w.org);
    expect(notice).toHaveClass('w-full');
    expect(notice).toHaveTextContent('You are now a member of an organization.');
    fireEvent.click(screen.getByTestId('shell.joined.close'));
    expect(screen.queryByTestId('shell.joined')).toBeNull();
  });

  it('puts joined and notification notices below the exact-height header bar', async () => {
    const w = await boardWorld();
    w.store.update('session', (session) => ({ ...session, phase: 'unlocked', activeOrg: w.org }));
    act(() => {
      noteJoined(w.store, { org: w.org, orgName: 'Example' });
      receive(
        w.store,
        notification('n1', {
          org_id: w.org,
          target: { kind: 'board', level: 'org', org: w.org },
        }),
      );
    });
    mount(w, [{ path: '/', element: <Header items={[joinedItem, bellItem]} /> }], '/');
    // the bell's code loads with the first signed-in screen (`ui/shell/header/bell.tsx`)
    await screen.findByTestId('bell.link');
    const bar = screen.getByTestId('shell.header.actions');
    const actions = screen.getByTestId('shell.header.items');
    const notices = screen.getByTestId('shell.header.notices');
    expect(bar).toHaveClass('h-16');
    expect(screen.getByTestId('shell.header')).toHaveClass('h-16', 'border-b');
    expect(bar).not.toHaveClass('min-h-16');
    expect(actions).toContainElement(screen.getByTestId('bell.link'));
    expect(actions).toContainElement(screen.getByTestId('shell.settings'));
    expect(Array.from(actions.querySelectorAll('a, button')).map((item) => item.getAttribute('data-testid'))).toEqual([
      'bell.link',
      'shell.settings',
    ]);
    expect(actions).not.toContainElement(screen.getByTestId('shell.joined'));
    expect(actions).not.toContainElement(screen.getByTestId('bell.toasts'));
    expect(notices).toContainElement(screen.getByTestId('shell.joined'));
    expect(notices).toContainElement(screen.getByTestId('bell.toasts'));
    expect(notices).toHaveClass('row-start-2', 'md:col-start-2');
  });

  it('puts the credential rotation toast in the notice row below the bar', async () => {
    const w = await boardWorld();
    w.store.update('session', (session) => ({ ...session, phase: 'unlocked' }));
    act(() => noteCredentialRotation(w.store, { result: { status: 'blocked', kinds: ['mailbox'] }, at: 0 }));
    mount(w, [{ path: '/', element: <Header items={[credentialsItem]} /> }], '/');
    const actions = screen.getByTestId('shell.header.items');
    const notices = screen.getByTestId('shell.header.notices');
    const rotation = screen.getByTestId('credential-rotation');
    expect(notices).toContainElement(screen.getByTestId('credential-rotation.item'));
    expect(actions).not.toContainElement(rotation);
    expect(rotation).toHaveClass('w-full', 'empty:hidden');
    expect(rotation).not.toHaveClass('fixed');
  });
});
