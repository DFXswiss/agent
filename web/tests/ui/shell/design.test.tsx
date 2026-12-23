// The shell in the DFX Work design (06-web.md sections 12.3a and 12.5): the state of the live connection as a ring with
// its words in the account menu instead of a coloured strip, and the person at the foot of the sidebar.
import { act, fireEvent, render, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import { setLiveState } from '../../../src/core/store/slices/connection';
import { CATEGORIES } from '../../../src/ui/categories';
import { currentCategory, inCategory, isCurrent } from '../../../src/ui/nav';
import { sidebarOrder } from '../../../src/ui/responsive/Workgroups';
import { Tabs } from '../../../src/ui/screens/task/Tabs';
import { CONNECTION_RING } from '../../../src/ui/shell/ConnectionBanner';
import { AppEnvProvider } from '../../../src/ui/shell/context';
import { Header } from '../../../src/ui/shell/Header';
import { initials, Nav } from '../../../src/ui/shell/Nav';
import { ORIGIN } from '../../core/account/hub';
import { renderApp } from '../harness';

async function shell(path = '/o/o1') {
  const harness = await renderApp('/login');
  const env = { app: harness.app, credentials: harness.auth, origin: ORIGIN };
  const entries = [{ id: 'home', order: 1, to: '/o/:org', labelKey: 'shell.brand' }];
  const page = render(
    <AppEnvProvider value={env}>
      <MemoryRouter initialEntries={[path]}>
        <Header items={[]} />
        <Nav entries={entries} />
      </MemoryRouter>
    </AppEnvProvider>,
  );
  act(() => {
    harness.app.store.update('session', (session) => ({ ...session, phase: 'unlocked', activeOrg: 'o1' }));
  });
  const own = within(page.container);
  // the account entry loads with the first signed-in screen (`src/ui/shell/HeaderSignedIn.tsx`)
  await own.findByTestId('shell.settings');
  return { harness, own };
}

describe('the connection in the account menu', () => {
  it('is a ring with its words under the person, announced and described while the menu is closed', async () => {
    const { harness, own } = await shell();
    const store = harness.app.store;
    act(() => setLiveState(store, { status: 'live', retryAt: null, attempt: 0, error: null }));
    const items = own.getByTestId('shell.header.items');
    // the header shows no state: only its live region, which says each change
    expect(items.querySelector('[data-ring]')).toBeNull();
    expect(own.getByTestId('shell.connection.announce')).toHaveTextContent('Connection is live');
    const button = own.getByTestId('shell.settings');
    // while Live the account button has no description; the state is in the menu
    expect(button).not.toHaveAttribute('aria-describedby');
    expect(own.queryByTestId('shell.connection.live')).toBeNull();
    act(() => setLiveState(store, { status: 'idle', retryAt: null, attempt: 0, error: null }));
    Object.defineProperty(navigator, 'onLine', { value: false, configurable: true });
    act(() => {
      window.dispatchEvent(new Event('offline'));
    });
    expect(button).toHaveAccessibleDescription('You are offline');
    expect(button).toHaveAttribute('title', 'Account and settings – You are offline');
    Object.defineProperty(navigator, 'onLine', { value: true, configurable: true });
    act(() => {
      window.dispatchEvent(new Event('online'));
    });
    act(() => setLiveState(store, { status: 'live', retryAt: null, attempt: 0, error: null }));
    fireEvent.click(button);
    const menu = own.getByTestId('shell.account.menu');
    const live = within(menu).getByTestId('shell.connection.live');
    // directly under the person, before the first separator
    expect(own.getByTestId('shell.account.person').nextElementSibling).toBe(
      own.getByTestId('shell.account.connection'),
    );
    expect(live).toHaveTextContent(/^Live$/);
    expect(live).toHaveAttribute('data-ring', 'ok');
    expect(live.querySelector('svg[data-ring="ok"]')).not.toBeNull();
    expect(live.className).not.toMatch(/\bbg-/);
    // the live region stays, announcing the state, not the seconds
    expect(own.getByTestId('shell.connection.announce')).toHaveAttribute('aria-live', 'polite');
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'Date'] });
    act(() =>
      setLiveState(store, {
        status: 'reconnecting',
        retryAt: Date.now() + 15_000,
        attempt: 1,
        error: 'stream_limited',
      }),
    );
    const limited = own.getByTestId('shell.connection.limited');
    // the long sentence keeps its whole text, in smaller type within the menu, and as the tooltip
    expect(limited).toHaveTextContent(
      'Too many open windows or devices – the live connection waits for a free place (15 s left)',
    );
    expect(limited).toHaveAttribute('title', limited.textContent);
    expect(limited).toHaveAttribute('data-ring', 'wait');
    expect(limited.className).toContain('text-xs');
    vi.useRealTimers();
    act(() => setLiveState(store, { status: 'connecting', retryAt: null, attempt: 0, error: null }));
    expect(own.getByTestId('shell.connection.connecting')).toHaveAttribute('data-ring', 'work');
    expect(CONNECTION_RING).toEqual({
      live: 'ok',
      connecting: 'work',
      reconnecting: 'wait',
      limited: 'wait',
      offline: 'bad',
    });
    // the content column of the layout holds no strip any more: the state is in the account menu only
    const column = harness.view.container.querySelector('#content')?.parentElement ?? null;
    if (column !== null) expect(column.querySelector('[data-testid^="shell.connection."]')).toBeNull();
  });
});

describe('the workgroups of the sidebar', () => {
  it('lists the default workgroup first, then the others by name, an unnamed one last', () => {
    const row = (id: string, name: string | null, isDefault = false) => ({
      id,
      name,
      isDefault,
      archived: false,
      myAccess: 'write' as const,
      devices: [],
    });
    const rows = [row('w1', 'standard team'), row('w2', null), row('w3', 'Backend'), row('w4', 'Zeta', true)];
    expect(sidebarOrder(rows, 'en').map((r) => r.id)).toEqual(['w4', 'w3', 'w1', 'w2']);
    // equal names keep the order of their IDs
    expect(sidebarOrder([row('b', 'Ops'), row('a', 'ops')], 'en').map((r) => r.id)).toEqual(['a', 'b']);
  });
});

describe('the person at the foot of the sidebar', () => {
  it('leads to the account and is current there', async () => {
    const { own } = await shell('/settings');
    const link = own.getByTestId('shell.sidebar.person.link');
    expect(link).toHaveAttribute('href', '/settings');
    expect(link).toHaveAttribute('aria-current', 'page');
    // without a known own name the entry is named like the account
    expect(link).toHaveAccessibleName('Account and settings');
    expect(own.getByTestId('shell.sidebar.person').className).toContain('mt-auto');
    expect(own.getByTestId('shell.sidebar.person.initials')).toHaveClass('rounded-full', 'h-8', 'w-8');
  });

  it('is not current elsewhere and writes the initials of a name', async () => {
    const { own } = await shell('/o/o1');
    expect(own.getByTestId('shell.sidebar.person.link')).not.toHaveAttribute('aria-current');
    expect(initials('Ada Lovelace King')).toBe('AL');
    expect(initials('  émile  ')).toBe('É');
    expect(initials('')).toBe('');
  });
});

describe('the account menu', () => {
  it('opens from the account entry with the person, the account places and Sign out, without the theme', async () => {
    const { harness, own } = await shell('/o/o1');
    const me = '0190f000-0000-7000-8000-0000000000e1';
    act(() => harness.app.store.update('me', (state) => ({ ...state, userId: me })));
    const button = own.getByTestId('shell.settings');
    expect(own.queryByTestId('shell.account.menu')).toBeNull();
    act(() => button.click());
    expect(button).toHaveAttribute('aria-expanded', 'true');
    const menu = own.getByRole('menu', { name: 'Account and settings' });
    expect(menu).toHaveAttribute('id', button.getAttribute('aria-controls'));
    // the design's menu: 288 px, radius 12, a line, no shadow
    expect(menu).toHaveClass('w-72', 'rounded-lg', 'border', 'p-2');
    expect(menu.className).not.toContain('shadow');
    const person = own.getByTestId('shell.account.person');
    expect(within(person).getByTestId('shell.account.initials')).toHaveClass('rounded-full');
    // the short user ID in the monospace, the whole ID as its tooltip
    // as the prototype: an "@" before the short ID
    expect(within(person).getByTitle(me)).toHaveTextContent(/^@0190f000$/);
    expect(within(person).getByTitle(me)).toHaveClass('font-mono');
    const items = within(menu).getAllByRole('menuitem');
    expect(items.map((item) => item.textContent)).toEqual([
      'Profile',
      'Settings',
      'AI subscriptions',
      'Devices',
      'Sign out',
    ]);
    expect(items.slice(0, 4).map((item) => item.getAttribute('href'))).toEqual([
      '/settings',
      '/settings/preferences',
      '/subscriptions',
      '/o/o1/devices',
    ]);
    expect(within(menu).getAllByRole('separator')).toHaveLength(2);
    expect(menu).not.toHaveTextContent(/Light|Dark|System|Appearance/);
    // the first entry has the focus; the arrows move, Escape closes with the focus back on the button
    expect(document.activeElement).toBe(items[0]);
    act(() => {
      menu.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowUp', bubbles: true }));
    });
    expect(document.activeElement).toBe(items[4]);
    act(() => {
      menu.dispatchEvent(new KeyboardEvent('keydown', { key: 'Home', bubbles: true }));
    });
    expect(document.activeElement).toBe(items[0]);
    act(() => {
      menu.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    });
    expect(own.queryByTestId('shell.account.menu')).toBeNull();
    expect(document.activeElement).toBe(button);
  });

  it('signs out as the account page does', async () => {
    const { harness, own } = await shell('/o/o1');
    const signOut = vi.spyOn(harness.app, 'signOut').mockResolvedValue(undefined);
    act(() => own.getByTestId('shell.settings').click());
    await act(async () => own.getByTestId('shell.account.signout').click());
    expect(signOut).toHaveBeenCalledOnce();
    expect(own.queryByTestId('shell.account.menu')).toBeNull();
  });

  it('leaves the devices out without an active organization and is current on the account pages', async () => {
    const { harness, own } = await shell('/settings/preferences');
    act(() => harness.app.store.update('session', (session) => ({ ...session, activeOrg: null })));
    expect(own.getByTestId('shell.settings')).toHaveAttribute('aria-current', 'page');
    act(() => own.getByTestId('shell.settings').click());
    expect(own.queryByTestId('shell.account.devices')).toBeNull();
    expect(own.getByTestId('shell.account.subscriptions')).toBeInTheDocument();
  });
});

describe('the tab bar of "Tasks" on the task and session pages', () => {
  it('stands above them with the category current and no tab marked, as the prototype', () => {
    const entries = [
      { id: 'tasks', order: 15, to: '/o/:org/tasks', labelKey: 'shell.page.tasks', category: 'work' },
      { id: 'pulls', order: 16, to: '/o/:org/pulls', labelKey: 'shell.page.tasks', category: 'work' },
    ];
    const work = CATEGORIES.find((category) => category.id === 'work')!;
    for (const path of ['/o/o1/t/t1', '/o/o1/t/t1/pulls', '/o/o1/s/s1']) {
      expect(currentCategory(entries, path)?.category.id).toBe('work');
      expect(currentCategory(entries, path)?.pages.map((page) => page.id)).toEqual(['tasks', 'pulls']);
      expect(entries.some((entry) => isCurrent(entry, path))).toBe(false);
      expect(inCategory(work, path)).toBe(true);
    }
    // a page of its own category keeps it, and a page of no category has none
    expect(currentCategory(entries, '/o/o1/pulls')?.category.id).toBe('work');
    expect(currentCategory(entries, '/o/o1/members')).toBeNull();
    expect(inCategory(work, '/o/o1/tasks')).toBe(false);
  });
});

describe('a tab bar wider than its place', () => {
  it('never cuts a tab without a sign: the edge with more tabs fades out, read again on scroll', () => {
    const tabs = ['Details', 'Chat', 'Sessions', 'Audit'].map((label) => ({ id: label.toLowerCase(), label }));
    const view = render(
      <MemoryRouter initialEntries={['/o/o1/t/t1']}>
        <Tabs tabs={tabs} label="Task" testId="cue" />
      </MemoryRouter>,
    );
    const bar = view.getByTestId('cue');
    // jsdom lays nothing out: the bar is told its sizes and scrolled by hand
    Object.defineProperty(bar, 'clientWidth', { value: 300, configurable: true });
    Object.defineProperty(bar, 'scrollWidth', { value: 500, configurable: true });
    act(() => {
      bar.scrollLeft = 0;
      bar.dispatchEvent(new Event('scroll'));
    });
    expect(bar).toHaveAttribute('data-more', 'end');
    expect(bar.className).toContain('data-[more=end]:[mask-image:');
    act(() => {
      bar.scrollLeft = 100;
      bar.dispatchEvent(new Event('scroll'));
    });
    expect(bar).toHaveAttribute('data-more', 'both');
    act(() => {
      bar.scrollLeft = 200;
      bar.dispatchEvent(new Event('scroll'));
    });
    expect(bar).toHaveAttribute('data-more', 'start');
    Object.defineProperty(bar, 'scrollWidth', { value: 300, configurable: true });
    act(() => {
      bar.scrollLeft = 0;
      bar.dispatchEvent(new Event('scroll'));
    });
    expect(bar).not.toHaveAttribute('data-more');
  });
});
