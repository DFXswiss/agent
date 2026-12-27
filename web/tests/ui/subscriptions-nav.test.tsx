// U-WEB-ui-subscriptions-nav (KOR-68, ADR-642): the category "AI subscriptions" ("KI-Abos") of the navigation tree –
// its pages (overview, who used how much, manage, model access) discovered right below Orchestrator; the main
// navigation shows the category once and leads to its first page, on a phone under "More" (the bottom bar keeps its
// fixed slots); the category is the current item on every page of it (not on a path that only starts with the same
// letters, nor elsewhere); the sub-navigation of its pages marks the current page; labelled in every locale and hidden
// while signed out.
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { LOCALES, type Locale } from '../../src/core/i18n/locale';
import { createStore } from '../../src/core/store';
import { setSession, signedOut } from '../../src/core/store/slices/me';
import { setActiveOrg, setPhase } from '../../src/core/store/slices/session';
import { I18nProvider } from '../../src/ui/i18n';
import { isCurrent, type NavEntry, navEntries } from '../../src/ui/nav';
import { BAR_IDS, BottomNav } from '../../src/ui/responsive/BottomNav';
import { nav as orchestratorNav } from '../../src/ui/screens/orchestrator/nav';
import { nav } from '../../src/ui/screens/subscriptions/nav';
import { CategoryNav } from '../../src/ui/shell/CategoryNav';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { Nav } from '../../src/ui/shell/Nav';
import { appStandIn } from './app-stand-in';

const ME = '0190f000-0000-7000-8000-0000000000e1';
const PAGES = ['subscriptions', 'subscriptions-usage', 'subscriptions-manage', 'subscriptions-access'];

/** The discovered entries of the bar and of the category, without their own badge components (not under test here). */
function entries(): NavEntry[] {
  return navEntries()
    .filter((entry) => ['home', 'orchestrator', 'tasks', ...PAGES].includes(entry.id))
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
      <CategoryNav entries={list} />
      <BottomNav entries={list} />
    </>
  );
  const router = createMemoryRouter(
    [
      { path: '/subscriptions', element },
      { path: '/subscriptions/usage', element },
      { path: '/subscriptions/manage', element },
      { path: '/subscriptions/access', element },
      { path: '/subscriptionsx', element },
      { path: '/orchestrator', element },
      { path: '/o/:org', element },
      { path: '/o/:org/tasks', element },
    ],
    { initialEntries: [path] },
  );
  render(
    <AppEnvProvider
      value={{ app: appStandIn({ store, userId: null }), credentials: {} as never, origin: 'https://hub.example' }}
    >
      <I18nProvider value={createI18n(options.locale ?? 'en')}>
        <RouterProvider router={router} />
      </I18nProvider>
    </AppEnvProvider>,
  );
  return { router };
}

describe('the category "AI subscriptions"', () => {
  it('has its four pages, discovered right below Orchestrator', () => {
    expect(nav.map(({ id, to, labelKey, category, hidden }) => ({ id, to, labelKey, category, hidden }))).toEqual([
      {
        id: 'subscriptions',
        to: '/subscriptions',
        labelKey: 'shell.tab.subscriptions',
        category: 'ai',
        hidden: signedOut,
      },
      {
        id: 'subscriptions-usage',
        to: '/subscriptions/usage',
        labelKey: 'shell.tab.usage',
        category: 'ai',
        hidden: signedOut,
      },
      {
        id: 'subscriptions-manage',
        to: '/subscriptions/manage',
        labelKey: 'shell.tab.manage',
        category: 'ai',
        hidden: signedOut,
      },
      {
        id: 'subscriptions-access',
        to: '/subscriptions/access',
        labelKey: 'shell.tab.access',
        category: 'ai',
        hidden: signedOut,
      },
    ]);
    // one signed-in check for the entries of signed-in users
    expect(orchestratorNav[0]!.hidden).toBe(signedOut);
    const ids = navEntries().map((entry) => entry.id);
    expect(ids.indexOf('subscriptions')).toBe(ids.indexOf('orchestrator') + 1);
    expect(BAR_IDS).not.toContain('ai');
  });

  it('has a label in every locale', () => {
    const labels = Object.fromEntries(
      LOCALES.map((locale) => [locale, createI18n(locale).t('shell.category.ai')] as const),
    );
    expect(labels).toEqual({ de: 'KI-Abos', en: 'AI subscriptions' });
  });

  it('is one item of the main navigation, current on every page of it, the others stay exact', async () => {
    const { router } = shell('/subscriptions');
    const desktop = screen.getByTestId('shell.nav');
    const link = within(desktop).getByTestId('shell.nav.ai');
    expect(link).toHaveAttribute('href', '/subscriptions');
    expect(link).toHaveTextContent('AI subscriptions');
    expect(link).toHaveAttribute('aria-current', 'page');
    expect(within(desktop).getByTestId('shell.nav.home')).not.toHaveAttribute('aria-current');
    expect(within(desktop).getByTestId('shell.nav.orchestrator')).not.toHaveAttribute('aria-current');
    // the top level keeps its order: Home, Tasks, Orchestrator, AI subscriptions – no page of a category on its own
    expect(
      within(desktop)
        .getAllByRole('link')
        .map((item) => item.dataset.testid),
    ).toEqual(['shell.nav.home', 'shell.nav.work', 'shell.nav.orchestrator', 'shell.nav.ai']);
    for (const page of ['/subscriptions/usage', '/subscriptions/manage', '/subscriptions/access']) {
      await act(async () => router.navigate(page));
      expect(screen.getByTestId('shell.nav.ai')).toHaveAttribute('aria-current', 'page');
      expect(screen.getByTestId('shell.nav.home')).not.toHaveAttribute('aria-current');
    }
    // a path that only starts with the same letters is no page of it
    await act(async () => router.navigate('/subscriptionsx'));
    expect(screen.getByTestId('shell.nav.ai')).not.toHaveAttribute('aria-current');
    expect(screen.queryByTestId('shell.subnav')).toBeNull();
    await act(async () => router.navigate('/orchestrator'));
    expect(screen.getByTestId('shell.nav.ai')).not.toHaveAttribute('aria-current');
    expect(screen.getByTestId('shell.nav.orchestrator')).toHaveAttribute('aria-current', 'page');
    // an entry without `nested` stays current only on its own path: Home is not current on an org page below it
    await act(async () => router.navigate('/o/o1/tasks'));
    expect(screen.getByTestId('shell.nav.home')).not.toHaveAttribute('aria-current');
    expect(screen.getByTestId('shell.nav.work')).toHaveAttribute('aria-current', 'page');
    // a category with one visible page has no sub-navigation
    expect(screen.queryByTestId('shell.subnav')).toBeNull();
  });

  it('shows its pages as the sub-navigation and marks the current one', async () => {
    const { router } = shell('/subscriptions/usage');
    const sub = screen.getByTestId('shell.subnav');
    expect(sub).toHaveAttribute('data-category', 'ai');
    expect(sub).toHaveAccessibleName('AI subscriptions');
    expect(
      within(sub)
        .getAllByRole('link')
        .map((link) => [link.textContent, link.getAttribute('href')]),
    ).toEqual([
      // the tabs in the prototype's words; each page keeps its heading
      ['Overview', '/subscriptions'],
      ['Usage', '/subscriptions/usage'],
      ['Manage', '/subscriptions/manage'],
      ['Access', '/subscriptions/access'],
    ]);
    expect(within(sub).getByTestId('shell.subnav.subscriptions-usage')).toHaveAttribute('aria-current', 'page');
    expect(within(sub).getByTestId('shell.subnav.subscriptions')).not.toHaveAttribute('aria-current');
    fireEvent.click(within(sub).getByTestId('shell.subnav.subscriptions-access'));
    expect(router.state.location.pathname).toBe('/subscriptions/access');
    expect(screen.getByTestId('shell.subnav.subscriptions-access')).toHaveAttribute('aria-current', 'page');
  });

  it('keeps a page the current one on its sub-pages (ADR-796: a full list is a route below its landing page)', () => {
    const entry = (id: string) => nav.find((found) => found.id === id)!;
    expect(isCurrent(entry('subscriptions'), '/subscriptions')).toBe(true);
    expect(isCurrent(entry('subscriptions'), '/subscriptions/all')).toBe(true);
    expect(isCurrent(entry('subscriptions'), '/subscriptions/orgs')).toBe(true);
    // the other pages of the category lie below `/subscriptions` as well: they are not its sub-pages
    expect(isCurrent(entry('subscriptions'), '/subscriptions/usage')).toBe(false);
    expect(isCurrent(entry('subscriptions'), '/subscriptions/manage/all')).toBe(false);
    expect(isCurrent(entry('subscriptions-usage'), '/subscriptions/usage/all')).toBe(true);
    expect(isCurrent(entry('subscriptions-usage'), '/subscriptions/usage/0190f000-0000-7000-8000-000000000501')).toBe(
      true,
    );
    expect(isCurrent(entry('subscriptions-usage'), '/subscriptions/all')).toBe(false);
    expect(isCurrent(entry('subscriptions-manage'), '/subscriptions/manage/all')).toBe(true);
    expect(isCurrent(entry('subscriptions-access'), '/subscriptions/manage/all')).toBe(false);
  });

  it('leaves out a page that needs an organization while none is active', () => {
    const store = createStore();
    setSession(store, ME, { keyId: 'k', expiresAt: Date.now() + 3_600_000 });
    setPhase(store, 'unlocked');
    const list: NavEntry[] = [
      { id: 'a', order: 1, to: '/x', labelKey: 'a', category: 'org' },
      { id: 'b', order: 2, to: '/o/:org/b', labelKey: 'b', category: 'org' },
      { id: 'c', order: 3, to: '/y', labelKey: 'c', category: 'org' },
    ];
    const router = createMemoryRouter([{ path: '/x', element: <CategoryNav entries={list} /> }], {
      initialEntries: ['/x'],
    });
    render(
      <AppEnvProvider
        value={{ app: appStandIn({ store, userId: null }), credentials: {} as never, origin: 'https://hub.example' }}
      >
        <I18nProvider value={createI18n('en')}>
          <RouterProvider router={router} />
        </I18nProvider>
      </AppEnvProvider>,
    );
    expect(
      within(screen.getByTestId('shell.subnav'))
        .getAllByRole('link')
        .map((link) => link.getAttribute('href')),
    ).toEqual(['/x', '/y']);
  });

  it('leaves out a category whose pages all need an organization while none is active', () => {
    const store = createStore();
    setSession(store, ME, { keyId: 'k', expiresAt: Date.now() + 3_600_000 });
    setPhase(store, 'unlocked');
    const list: NavEntry[] = [
      { id: 'a', order: 1, to: '/x', labelKey: 'a' },
      { id: 'b', order: 2, to: '/o/:org/b', labelKey: 'b', category: 'org' },
      { id: 'c', order: 3, to: '/o/:org/c', labelKey: 'c', category: 'org' },
      { id: 'd', order: 4, to: '/o/:org/d', labelKey: 'd' },
      { id: 'e', order: 5, to: '/settings', labelKey: 'e', category: 'account' },
    ];
    const router = createMemoryRouter([{ path: '/x', element: <Nav entries={list} /> }], { initialEntries: ['/x'] });
    render(
      <AppEnvProvider
        value={{ app: appStandIn({ store, userId: null }), credentials: {} as never, origin: 'https://hub.example' }}
      >
        <I18nProvider value={createI18n('en')}>
          <RouterProvider router={router} />
        </I18nProvider>
      </AppEnvProvider>,
    );
    // the entry `a` only: the category's pages and `d` need an org, the category "Account" is not in the menu
    expect(
      within(screen.getByTestId('shell.nav'))
        .getAllByRole('link')
        .map((link) => link.dataset.testid),
    ).toEqual(['shell.nav.a']);
    expect(screen.getByTestId('shell.nav.a')).toHaveAttribute('aria-current', 'page');
  });

  it("shows the sum of its pages' badges on a category", () => {
    const store = createStore();
    setSession(store, ME, { keyId: 'k', expiresAt: Date.now() + 3_600_000 });
    setPhase(store, 'unlocked');
    setActiveOrg(store, 'o1');
    const list: NavEntry[] = [
      { id: 'b', order: 2, to: '/o/:org/b', labelKey: 'b', category: 'watch', badge: () => 2 },
      { id: 'c', order: 3, to: '/o/:org/c', labelKey: 'c', category: 'watch', badge: () => 3 },
    ];
    const router = createMemoryRouter([{ path: '/x', element: <Nav entries={list} /> }], { initialEntries: ['/x'] });
    render(
      <AppEnvProvider
        value={{ app: appStandIn({ store, userId: null }), credentials: {} as never, origin: 'https://hub.example' }}
      >
        <I18nProvider value={createI18n('en')}>
          <RouterProvider router={router} />
        </I18nProvider>
      </AppEnvProvider>,
    );
    expect(screen.getByTestId('shell.nav.watch')).toHaveAttribute('href', '/o/o1/b');
    expect(screen.getByTestId('shell.nav.watch.badge')).toHaveTextContent('5');
  });

  it('is under "More" on a phone, current on its pages, and opens the overview', async () => {
    const { router } = shell('/o/o1');
    const bar = screen.getByTestId('shell.bottom');
    expect(within(bar).queryByTestId('shell.bottom.ai')).toBeNull();
    fireEvent.click(within(bar).getByTestId('shell.bottom.more'));
    const sheet = screen.getByTestId('shell.more');
    const entry = within(sheet).getByTestId('shell.more.ai');
    expect(entry).toHaveAttribute('href', '/subscriptions');
    expect(entry).toHaveTextContent('AI subscriptions');
    expect(entry).not.toHaveAttribute('aria-current');
    // the category "Tasks" is the bar's Tasks, not an item of "More"
    expect(within(sheet).queryByTestId('shell.more.work')).toBeNull();
    fireEvent.click(entry);
    expect(router.state.location.pathname).toBe('/subscriptions');
    expect(screen.queryByTestId('shell.more')).toBeNull();
    fireEvent.click(screen.getByTestId('shell.bottom.more'));
    expect(screen.getByTestId('shell.more.ai')).toHaveAttribute('aria-current', 'page');
  });

  it('shows the German label "KI-Abos"', () => {
    shell('/subscriptions', { locale: 'de' });
    expect(screen.getByTestId('shell.nav.ai')).toHaveTextContent('KI-Abos');
    expect(screen.getByTestId('shell.subnav.subscriptions')).toHaveTextContent('Übersicht');
    fireEvent.click(screen.getByTestId('shell.bottom.more'));
    expect(screen.getByTestId('shell.more.ai')).toHaveTextContent('KI-Abos');
  });

  it('is hidden while signed out', () => {
    expect(signedOut(createStore().getState())).toBe(true);
    shell('/o/o1', { signedIn: false });
    // the navigation itself is there (Home, Tasks), only the entries of signed-in users are not
    const desktop = screen.getByTestId('shell.nav');
    expect(within(desktop).getByTestId('shell.nav.home')).toBeInTheDocument();
    expect(within(desktop).getByTestId('shell.nav.work')).toBeInTheDocument();
    expect(within(desktop).queryByTestId('shell.nav.orchestrator')).toBeNull();
    expect(within(desktop).queryByTestId('shell.nav.ai')).toBeNull();
    fireEvent.click(screen.getByTestId('shell.bottom.more'));
    const sheet = screen.getByTestId('shell.more');
    expect(within(sheet).getByTestId('shell.more.security')).toBeInTheDocument();
    expect(within(sheet).queryByTestId('shell.more.ai')).toBeNull();
  });
});
