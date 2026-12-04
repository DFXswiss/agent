// U-WEB-ui-subscriptions-nav (KOR-68): the navigation entry "Subscriptions" ("Abos") of the page "My subscriptions" –
// discovered right below Orchestrator, in the desktop navigation and on a phone under "More" (the bottom bar keeps its
// fixed slots), marked as the current page on `/subscriptions` and its sub-page `/subscriptions/usage` (not on a path
// that only starts with the same letters, nor elsewhere), labelled in every locale and hidden while signed out.
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { LOCALES, type Locale } from '../../src/core/i18n/locale';
import { createStore } from '../../src/core/store';
import { setSession, signedOut } from '../../src/core/store/slices/me';
import { setActiveOrg, setPhase } from '../../src/core/store/slices/session';
import { I18nProvider } from '../../src/ui/i18n';
import { type NavEntry, navEntries } from '../../src/ui/nav';
import { BAR_IDS, BottomNav } from '../../src/ui/responsive/BottomNav';
import { nav as orchestratorNav } from '../../src/ui/screens/orchestrator/nav';
import { nav } from '../../src/ui/screens/subscriptions/nav';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { Nav } from '../../src/ui/shell/Nav';
import { Sidebar } from '../../src/ui/shell/Sidebar';

const ME = '0190f000-0000-7000-8000-0000000000e1';

/** The discovered entries of the bar plus the new one, without their own badge components (not under test here). */
function entries(): NavEntry[] {
  return navEntries()
    .filter((entry) => ['home', 'orchestrator', 'tasks', 'subscriptions', 'settings'].includes(entry.id))
    .map(({ Badge: _badge, ...entry }) => entry);
}

function shell(path: string, options: { signedIn?: boolean; locale?: Locale } = {}) {
  const store = createStore();
  if (options.signedIn ?? true) setSession(store, ME, { keyId: 'k', expiresAt: Date.now() + 3_600_000 });
  setPhase(store, 'unlocked');
  setActiveOrg(store, 'o1');
  const list = entries();
  const element = (
    <>
      <Nav entries={list} />
      <BottomNav entries={list} />
    </>
  );
  const router = createMemoryRouter(
    [
      { path: '/subscriptions', element },
      { path: '/subscriptions/usage', element },
      { path: '/subscriptionsx', element },
      { path: '/orchestrator', element },
      { path: '/o/:org', element },
      { path: '/o/:org/tasks', element },
    ],
    { initialEntries: [path] },
  );
  render(
    <AppEnvProvider value={{ app: { store } as never, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n(options.locale ?? 'en')}>
        <RouterProvider router={router} />
      </I18nProvider>
    </AppEnvProvider>,
  );
  return { router };
}

function desktopSidebar(path: string) {
  const store = createStore();
  setSession(store, ME, { keyId: 'k', expiresAt: Date.now() + 3_600_000 });
  setPhase(store, 'unlocked');
  setActiveOrg(store, 'o1');
  const element = <Sidebar entries={entries()} items={[]} />;
  const router = createMemoryRouter([{ path: '*', element }], { initialEntries: [path] });
  render(
    <AppEnvProvider value={{ app: { store } as never, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n('en')}>
        <RouterProvider router={router} />
      </I18nProvider>
    </AppEnvProvider>,
  );
  return router;
}

describe('subscriptions navigation entry', () => {
  it('is discovered right below Orchestrator and links to /subscriptions', () => {
    expect(nav).toEqual([
      {
        id: 'subscriptions',
        order: 17,
        group: 'work',
        to: '/subscriptions',
        labelKey: 'subscriptionsnav.nav',
        hidden: signedOut,
        nested: true,
      },
    ]);
    // one signed-in check for both entries of signed-in users
    expect(orchestratorNav[0]!.hidden).toBe(signedOut);
    const ids = navEntries().map((entry) => entry.id);
    expect(ids.indexOf('subscriptions')).toBe(ids.indexOf('orchestrator') + 1);
    expect(BAR_IDS).not.toContain('subscriptions');
  });

  it('has a label in every locale', () => {
    const labels = Object.fromEntries(LOCALES.map((locale) => [locale, createI18n(locale).t('subscriptionsnav.nav')]));
    expect(labels).toEqual({ de: 'Abos', en: 'Subscriptions' });
  });

  it('is current in the desktop navigation on /subscriptions and its sub-page, the others stay exact', async () => {
    const { router } = shell('/subscriptions');
    const desktop = screen.getByTestId('shell.nav');
    const link = within(desktop).getByTestId('shell.nav.subscriptions');
    expect(link).toHaveAttribute('href', '/subscriptions');
    expect(link).toHaveTextContent('Subscriptions');
    expect(link).toHaveAttribute('aria-current', 'page');
    expect(within(desktop).getByTestId('shell.nav.home')).not.toHaveAttribute('aria-current');
    expect(within(desktop).getByTestId('shell.nav.orchestrator')).not.toHaveAttribute('aria-current');
    // the entries keep their order: Home, Tasks, Orchestrator, Subscriptions, then the settings
    expect(
      within(desktop)
        .getAllByRole('link')
        .map((item) => item.dataset.testid),
    ).toEqual([
      'shell.nav.home',
      'shell.nav.tasks',
      'shell.nav.orchestrator',
      'shell.nav.subscriptions',
      'shell.settings',
    ]);
    // the sub-page "Who used how much" keeps the entry current
    await act(async () => router.navigate('/subscriptions/usage'));
    expect(screen.getByTestId('shell.nav.subscriptions')).toHaveAttribute('aria-current', 'page');
    expect(screen.getByTestId('shell.nav.home')).not.toHaveAttribute('aria-current');
    // a path that only starts with the same letters is no sub-page
    await act(async () => router.navigate('/subscriptionsx'));
    expect(screen.getByTestId('shell.nav.subscriptions')).not.toHaveAttribute('aria-current');
    await act(async () => router.navigate('/orchestrator'));
    expect(screen.getByTestId('shell.nav.subscriptions')).not.toHaveAttribute('aria-current');
    expect(screen.getByTestId('shell.nav.orchestrator')).toHaveAttribute('aria-current', 'page');
    // an entry without `nested` stays current only on its own path: Home is not current on an org page below it
    await act(async () => router.navigate('/o/o1/tasks'));
    expect(screen.getByTestId('shell.nav.home')).not.toHaveAttribute('aria-current');
    expect(screen.getByTestId('shell.nav.tasks')).toHaveAttribute('aria-current', 'page');
  });

  it('is current in "More" on a phone on the sub-page too', () => {
    shell('/subscriptions/usage');
    fireEvent.click(screen.getByTestId('shell.bottom.more'));
    expect(screen.getByTestId('shell.more.subscriptions')).toHaveAttribute('aria-current', 'page');
  });

  it('is current in the desktop sidebar on the sub-page while exact entries stay exact', async () => {
    const router = desktopSidebar('/subscriptions/usage');
    expect(screen.getByTestId('shell.nav.subscriptions')).toHaveAttribute('aria-current', 'page');
    expect(screen.getByTestId('shell.nav.home')).not.toHaveAttribute('aria-current');

    await act(async () => router.navigate('/subscriptionsx'));
    expect(screen.getByTestId('shell.nav.subscriptions')).not.toHaveAttribute('aria-current');
  });

  it('is under "More" on a phone, current on /subscriptions, and opens the page', async () => {
    const { router } = shell('/o/o1');
    const bar = screen.getByTestId('shell.bottom');
    expect(within(bar).queryByTestId('shell.bottom.subscriptions')).toBeNull();
    fireEvent.click(within(bar).getByTestId('shell.bottom.more'));
    const sheet = screen.getByTestId('shell.more');
    const entry = within(sheet).getByTestId('shell.more.subscriptions');
    expect(entry).toHaveAttribute('href', '/subscriptions');
    expect(entry).toHaveTextContent('Subscriptions');
    expect(entry).not.toHaveAttribute('aria-current');
    fireEvent.click(entry);
    expect(router.state.location.pathname).toBe('/subscriptions');
    expect(screen.queryByTestId('shell.more')).toBeNull();
    fireEvent.click(screen.getByTestId('shell.bottom.more'));
    expect(screen.getByTestId('shell.more.subscriptions')).toHaveAttribute('aria-current', 'page');
  });

  it('shows the German label "Abos"', () => {
    shell('/subscriptions', { locale: 'de' });
    expect(screen.getByTestId('shell.nav.subscriptions')).toHaveTextContent('Abos');
    fireEvent.click(screen.getByTestId('shell.bottom.more'));
    expect(screen.getByTestId('shell.more.subscriptions')).toHaveTextContent('Abos');
  });

  it('is hidden while signed out', () => {
    expect(signedOut(createStore().getState())).toBe(true);
    shell('/o/o1', { signedIn: false });
    // the navigation itself is there (Home, Tasks), only the entries of signed-in users are not
    const desktop = screen.getByTestId('shell.nav');
    expect(within(desktop).getByTestId('shell.nav.home')).toBeInTheDocument();
    expect(within(desktop).getByTestId('shell.nav.tasks')).toBeInTheDocument();
    expect(within(desktop).queryByTestId('shell.nav.orchestrator')).toBeNull();
    expect(within(desktop).queryByTestId('shell.nav.subscriptions')).toBeNull();
    fireEvent.click(screen.getByTestId('shell.bottom.more'));
    const sheet = screen.getByTestId('shell.more');
    expect(within(sheet).getByTestId('shell.more.settings')).toBeInTheDocument();
    expect(within(sheet).queryByTestId('shell.more.subscriptions')).toBeNull();
  });
});
