// The shell in the DFX Work design (06-web.md sections 12.3a and 12.5): the state of the live connection as a ring with
// its words in the header instead of a coloured strip, and the person at the foot of the sidebar.
import { act, render, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import { setLiveState } from '../../../src/core/store/slices/connection';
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
  return { harness, own: within(page.container) };
}

describe('the connection in the header', () => {
  it('is a ring with its words among the header items, never a coloured strip', async () => {
    const { harness, own } = await shell();
    const store = harness.app.store;
    act(() => setLiveState(store, { status: 'live', retryAt: null, attempt: 0, error: null }));
    const items = own.getByTestId('shell.header.items');
    const live = own.getByTestId('shell.connection.live');
    expect(items.firstElementChild).toBe(live);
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
    // the long sentence keeps its whole text, in smaller type within the header, and as the tooltip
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
    // the content column of the layout holds no strip any more: the state is in the header only
    const column = harness.view.container.querySelector('#content')?.parentElement ?? null;
    if (column !== null) expect(column.querySelector('[data-testid^="shell.connection."]')).toBeNull();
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
