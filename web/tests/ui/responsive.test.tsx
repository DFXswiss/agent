// U-WEB-ui-responsive: the phone layout and the error pages of 06-web.md section 12 – the bottom navigation with
// "Tasks" and "More", the sidebar workgroups, the on-screen keyboard (visual viewport), the skip link and the
// connection announcements, the unsupported-browser page with what is missing, and the error pages of a screen
// (not available, session expired with a new sign-in, other load errors with "Try again").
import { act, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import { useRef } from 'react';
import { createMemoryRouter, MemoryRouter, RouterProvider, useNavigate } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import { CeremonyCancelled } from '../../src/core/account/ceremony';
import { preparePrivateOrg } from '../../src/core/account/genesis';
import * as login from '../../src/core/account/login';
import { register } from '../../src/core/account/register';
import { meOrgs } from '../../src/core/account/session';
import { createI18n } from '../../src/core/i18n';
import { createStore } from '../../src/core/store';
import { setLiveState } from '../../src/core/store/slices/connection';
import { setProfile } from '../../src/core/store/slices/me';
import { setActiveOrg } from '../../src/core/store/slices/session';
import { I18nProvider } from '../../src/ui/i18n';
import { BottomNav } from '../../src/ui/responsive/BottomNav';
import { KEYBOARD_MIN, keyboardInset, useAboveKeyboard, useKeyboardInset } from '../../src/ui/responsive/keyboard';
import { LoadError } from '../../src/ui/screens/errors/pages';
import { Unsupported } from '../../src/ui/screens/errors/Unsupported';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { Sidebar } from '../../src/ui/shell/Sidebar';
import { missingFeatures, type SupportScope } from '../../src/ui/shell/support';
import { ORIGIN } from '../core/account/hub';
import { type makeApp, renderApp } from './harness';

type Made = Awaited<ReturnType<typeof makeApp>>;

/** Registration and sign-in through the real flows; the app ends unlocked. */
async function unlock(made: Made) {
  const invite = made.hub.addInvite();
  const registration = await register(made.app.anon, made.auth, invite);
  const signedIn = await login.signIn({ anon: made.app.anon, credentials: made.auth, origin: ORIGIN });
  await made.app.begin(signedIn);
  await made.app.unlock(registration.identity);
  return { invite, registration };
}

/** Registration, sign-in and a private org through the real flows; the app ends unlocked. */
async function onboard(made: Made): Promise<{ org: string; wg: string }> {
  const { invite, registration } = await unlock(made);
  const prepared = await preparePrivateOrg({
    userId: registration.userId,
    identity: registration.identity,
    displayName: 'Ada',
    locale: 'en',
    platformInviteId: await made.hub.idOf(invite),
  });
  await made.app.client.request('POST', '/v1/orgs', { body: prepared.body });
  await made.app.installOrg(prepared);
  return { org: prepared.org, wg: prepared.defaultWg };
}

class FakeViewport extends EventTarget {
  height = 800;
  offsetTop = 0;
}

class ControlledMediaQuery extends EventTarget {
  matches: boolean;
  readonly media: string;
  onchange: ((this: MediaQueryList, event: MediaQueryListEvent) => unknown) | null = null;

  constructor(media: string, matches: boolean) {
    super();
    this.media = media;
    this.matches = matches;
  }

  addListener(listener: (event: MediaQueryListEvent) => void) {
    this.addEventListener('change', listener as EventListener);
  }

  removeListener(listener: (event: MediaQueryListEvent) => void) {
    this.removeEventListener('change', listener as EventListener);
  }

  setMatches(matches: boolean) {
    this.matches = matches;
    this.dispatchEvent(new Event('change'));
  }
}

describe('on-screen keyboard', () => {
  it('measures the covered part of the layout viewport', () => {
    const viewport = new FakeViewport();
    expect(keyboardInset({ innerHeight: 800 })).toBe(0);
    expect(keyboardInset({ innerHeight: 800, visualViewport: null })).toBe(0);
    expect(keyboardInset({ innerHeight: 800, visualViewport: viewport })).toBe(0);
    viewport.height = 800 - KEYBOARD_MIN + 1;
    expect(keyboardInset({ innerHeight: 800, visualViewport: viewport })).toBe(0);
    viewport.height = 500;
    viewport.offsetTop = 20;
    expect(keyboardInset({ innerHeight: 800, visualViewport: viewport })).toBe(280);
  });

  it('follows the visual viewport and keeps a focused composer in view', () => {
    const viewport = new FakeViewport();
    const scope = { innerHeight: 800, visualViewport: viewport };
    const scrolled = vi.fn();
    const { result } = renderHook(() => {
      const box = useRef<HTMLFormElement>(null);
      useAboveKeyboard(box, scope);
      return { inset: useKeyboardInset(scope), box };
    });
    expect(result.current.inset).toBe(0);
    // focus outside the box: nothing scrolls
    const form = document.createElement('form');
    const input = document.createElement('textarea');
    form.append(input);
    form.scrollIntoView = scrolled;
    document.body.append(form);
    (result.current.box as { current: HTMLFormElement | null }).current = form;
    act(() => {
      viewport.height = 400;
      viewport.dispatchEvent(new Event('resize'));
    });
    expect(result.current.inset).toBe(400);
    expect(scrolled).not.toHaveBeenCalled();
    input.focus();
    act(() => {
      viewport.offsetTop = 10;
      viewport.dispatchEvent(new Event('scroll'));
    });
    expect(result.current.inset).toBe(390);
    expect(scrolled).toHaveBeenCalledWith({ block: 'nearest' });
    form.remove();
  });

  it('scrolls the focused composer back when the page above it changes', () => {
    const previous = globalThis.ResizeObserver;
    const viewport = new FakeViewport();
    const scope = { innerHeight: 800, visualViewport: viewport };
    const scrolled = vi.fn();
    let notify: () => void = () => undefined;
    let observed: Element | null = null;
    let observations = 0;
    const disconnects = vi.fn();
    class Observer {
      constructor(next: () => void) {
        notify = next;
      }
      observe(target: Element) {
        observed = target;
        observations += 1;
      }
      unobserve() {}
      disconnect() {
        disconnects();
      }
    }
    const form = document.createElement('form');
    const input = document.createElement('textarea');
    const outside = document.createElement('button');
    form.append(input);
    form.scrollIntoView = scrolled;
    document.body.append(form, outside);
    try {
      // setup.ts installs a ResizeObserver, so the undefined guard is not what the other tests run.
      globalThis.ResizeObserver = undefined as unknown as typeof ResizeObserver;
      const unobserved = renderHook(() => {
        const box = useRef<HTMLFormElement>(null);
        useAboveKeyboard(box, scope);
        return box;
      });
      (unobserved.result.current as { current: HTMLFormElement | null }).current = form;
      input.focus();
      act(() => {
        viewport.height = 400;
        viewport.dispatchEvent(new Event('resize'));
      });
      expect(scrolled).toHaveBeenCalledWith({ block: 'nearest' });
      expect(observations).toBe(0);
      unobserved.unmount();
      scrolled.mockClear();
      viewport.height = 800;

      globalThis.ResizeObserver = Observer as unknown as typeof ResizeObserver;
      const { result } = renderHook(() => {
        const box = useRef<HTMLFormElement>(null);
        useAboveKeyboard(box, scope);
        return box;
      });
      (result.current as { current: HTMLFormElement | null }).current = form;
      input.focus();
      act(() => {
        viewport.height = 400;
        viewport.dispatchEvent(new Event('resize'));
      });
      expect(observed).toBe(document.body);
      expect(observations).toBe(1);
      expect(scrolled).toHaveBeenCalledTimes(1);
      expect(scrolled).toHaveBeenCalledWith({ block: 'nearest' });
      act(() => notify());
      expect(scrolled).toHaveBeenCalledTimes(2);
      expect(scrolled).toHaveBeenCalledWith({ block: 'nearest' });
      outside.focus();
      act(() => notify());
      expect(scrolled).toHaveBeenCalledTimes(2);
      (result.current as { current: HTMLFormElement | null }).current = null;
      input.focus();
      act(() => notify());
      expect(scrolled).toHaveBeenCalledTimes(2);
      expect(disconnects).not.toHaveBeenCalled();
      act(() => {
        viewport.height = 800;
        viewport.dispatchEvent(new Event('resize'));
      });
      expect(disconnects).toHaveBeenCalledOnce();
      expect(observations).toBe(1);
    } finally {
      form.remove();
      outside.remove();
      globalThis.ResizeObserver = previous;
    }
  });

  it('does nothing without a composer box', () => {
    const viewport = new FakeViewport();
    viewport.height = 300;
    const scope = { innerHeight: 800, visualViewport: viewport };
    const { result } = renderHook(() => {
      const box = useRef<HTMLFormElement>(null);
      useAboveKeyboard(box, scope);
      return useKeyboardInset(scope);
    });
    expect(result.current).toBe(500);
  });

  it('pads the shell and hides the bottom navigation while the keyboard is open', async () => {
    const viewport = new FakeViewport();
    Object.defineProperty(window, 'visualViewport', { value: viewport, configurable: true });
    Object.defineProperty(window, 'innerHeight', { value: 800, configurable: true });
    const originalMatchMedia = window.matchMedia;
    const phone = new ControlledMediaQuery('', false);
    window.matchMedia = vi.fn(() => phone as MediaQueryList);
    try {
      let ids = { org: '', wg: '' };
      await renderApp('/settings', {}, async (made) => {
        ids = await onboard(made);
      });
      await screen.findByTestId('settings.page');
      expect(await screen.findByTestId('shell.bottom')).toBeVisible();
      act(() => {
        viewport.height = 500;
        viewport.dispatchEvent(new Event('resize'));
      });
      expect(screen.getByTestId('shell.layout')).toHaveAttribute('data-keyboard', '300');
      expect(screen.getByTestId('shell.layout').style.paddingBottom).toBe('300px');
      expect(screen.queryByTestId('shell.bottom')).toBeNull();
      expect(ids.org).not.toBe('');
    } finally {
      Reflect.deleteProperty(window, 'visualViewport');
      if (originalMatchMedia === undefined) delete (window as { matchMedia?: unknown }).matchMedia;
      else window.matchMedia = originalMatchMedia;
    }
  });
});

describe('bottom navigation', () => {
  it('keeps one Settings link in the phone header when no organization is active', async () => {
    const originalMatchMedia = window.matchMedia;
    window.matchMedia = vi.fn(
      (query: string) =>
        ({
          matches: false,
          media: query,
          onchange: null,
          addListener: vi.fn(),
          removeListener: vi.fn(),
          addEventListener: vi.fn(),
          removeEventListener: vi.fn(),
          dispatchEvent: vi.fn(() => true),
        }) as MediaQueryList,
    );
    try {
      const harness = await renderApp('/notifications', {}, async (made) => {
        await unlock(made);
      });
      expect(harness.app.store.getState().session.phase).toBe('unlocked');
      expect(meOrgs(harness.app.store.getState().me.profile)).toEqual([]);
      expect(harness.router.state.location.pathname).toBe('/notifications');
      const settings = await screen.findByTestId('shell.settings');
      expect(screen.getAllByTestId('shell.settings')).toHaveLength(1);
      expect(settings).toBeVisible();
      expect(settings).toHaveAttribute('href', '/settings');
      expect(settings).toHaveClass('min-h-11', 'min-w-11');
      expect(screen.getByTestId('shell.header')).not.toHaveAttribute('data-bottom-nav');
      expect(within(screen.getByTestId('shell.header')).getByTestId('bell.link')).toBeVisible();
      fireEvent.click(settings);
      await waitFor(() => expect(harness.router.state.location.pathname).toBe('/settings'));
      harness.view.unmount();
    } finally {
      if (originalMatchMedia === undefined) delete (window as { matchMedia?: unknown }).matchMedia;
      else window.matchMedia = originalMatchMedia;
    }
  });

  it('keeps desktop navigation reachable without an organization and omits an idle connection row', async () => {
    const originalMatchMedia = window.matchMedia;
    window.matchMedia = vi.fn(
      (query: string) =>
        ({
          matches: true,
          media: query,
          onchange: null,
          addListener: vi.fn(),
          removeListener: vi.fn(),
          addEventListener: vi.fn(),
          removeEventListener: vi.fn(),
          dispatchEvent: vi.fn(() => true),
        }) as MediaQueryList,
    );
    try {
      const harness = await renderApp('/notifications', {}, async (made) => {
        await unlock(made);
      });
      expect(harness.app.store.getState().session.phase).toBe('unlocked');
      expect(meOrgs(harness.app.store.getState().me.profile)).toEqual([]);
      expect(harness.app.store.getState().session.activeOrg).toBeNull();
      const sidebar = await screen.findByTestId('shell.sidebar');
      expect(screen.getByTestId('shell.desktop-band')).toBeInTheDocument();
      expect(within(sidebar).queryByTestId('shell.settings')).toBeNull();
      expect(within(screen.getByTestId('shell.desktop-band')).getByTestId('shell.settings')).toBeVisible();
      expect(within(sidebar).getByTestId('org-switcher.current')).toBeVisible();
      expect(within(sidebar).queryByTestId(/^shell\.sidebar\.connection\./)).toBeNull();
      harness.view.unmount();
    } finally {
      if (originalMatchMedia === undefined) delete (window as { matchMedia?: unknown }).matchMedia;
      else window.matchMedia = originalMatchMedia;
    }
  });

  it('shows Home, Orchestrator, Tasks, Notifications and More with Monitoring and the other entries', async () => {
    const originalMatchMedia = window.matchMedia;
    const medium = new ControlledMediaQuery('(min-width: 768px)', false);
    const desktop = new ControlledMediaQuery('(min-width: 861px)', false);
    const other = new ControlledMediaQuery('', false);
    window.matchMedia = vi.fn(
      (query: string) =>
        (query === medium.media ? medium : query === desktop.media ? desktop : other) as MediaQueryList,
    );
    try {
      let ids = { org: '', wg: '' };
      const harness = await renderApp('/settings', {}, async (made) => {
        ids = await onboard(made);
      });
      await screen.findByTestId('settings.page');
      await act(async () => harness.router.navigate(`/o/${ids.org}/members`));
      const bar = await screen.findByTestId('shell.bottom');
      const header = screen.getByTestId('shell.header');
      expect(header).toHaveAttribute('data-bottom-nav', 'true');
      expect(within(header).getByTestId('bell.link')).toHaveClass('dw-bell');
      expect(within(bar).getByTestId('shell.bottom.tasks')).toHaveAttribute('href', `/o/${ids.org}/tasks`);
      expect(within(bar).getByTestId('shell.bottom.home')).toHaveAttribute('href', `/o/${ids.org}`);
      expect(within(bar).getByTestId('shell.bottom.orchestrator')).toHaveAttribute('href', '/orchestrator');
      fireEvent.click(within(bar).getByTestId('shell.bottom.more'));
      const sheet = screen.getByTestId('shell.more');
      expect(sheet).toHaveAttribute('role', 'dialog');
      expect(within(sheet).getByTestId('shell.more.members')).toHaveAttribute('aria-current', 'page');
      expect(within(sheet).getByTestId('shell.more.monitoring')).toHaveAttribute('href', `/o/${ids.org}/monitoring`);
      expect(within(sheet).queryByTestId('shell.more.home')).toBeNull();
      expect(within(sheet).queryByTestId('shell.more.tasks')).toBeNull();
      expect(within(sheet).queryByTestId('shell.more.orchestrator')).toBeNull();
      expect(within(sheet).getByTestId('shell.more.header.org-switcher')).toBeInTheDocument();
      expect(within(sheet).queryByTestId('shell.more.header.joined')).toBeNull();
      expect(within(sheet).getByTestId('shell.more.security')).toHaveAttribute('href', '/security');
      fireEvent.click(within(sheet).getByTestId('shell.more.settings'));
      expect(harness.router.state.location.pathname).toBe('/settings');
      expect(screen.queryByTestId('shell.more')).toBeNull();
      const more = screen.getByTestId('shell.bottom.more');
      more.focus();
      fireEvent.click(more);
      fireEvent.click(screen.getByTestId('shell.more.close'));
      expect(screen.queryByTestId('shell.more')).toBeNull();
      expect(more).toHaveFocus();
      // the sidebar lists the readable workgroups of the active org and marks the one in view
      await act(async () => harness.router.navigate(`/o/${ids.org}/w/${ids.wg}`));
      act(() => {
        medium.setMatches(true);
        desktop.setMatches(true);
      });
      expect(screen.queryByTestId('shell.bottom')).toBeNull();
      const sidebar = await screen.findByTestId('shell.sidebar');
      expect(within(sidebar).queryByRole('heading', { name: 'Work' })).toBeNull();
      expect(within(sidebar).queryByRole('heading', { name: 'Organisation' })).toBeNull();
      expect(within(sidebar).getByRole('heading', { name: 'Workgroups' })).toBeInTheDocument();
      const navIds = within(within(sidebar).getByTestId('shell.nav'))
        .getAllByRole('link')
        .map((link) => link.getAttribute('data-testid'));
      expect(navIds.slice(0, 4)).toEqual([
        'shell.nav.home',
        'shell.nav.tasks',
        'shell.nav.orchestrator',
        'shell.nav.subscriptions',
      ]);
      expect(navIds).not.toContain('shell.settings');
      expect(within(sidebar).getByTestId('shell.nav.home').querySelector('svg')).not.toBeNull();
      expect(within(sidebar).getByTestId('shell.nav.tasks').querySelector('svg')).not.toBeNull();
      expect(within(sidebar).queryByTestId('shell.settings')).toBeNull();
      expect(within(screen.getByTestId('shell.desktop-band')).getByTestId('shell.settings')).toHaveAttribute(
        'href',
        '/settings',
      );
      await waitFor(() => expect(within(sidebar).getByTestId('shell.sidebar.person')).toHaveTextContent('Ada'));
      const currentOrg = within(sidebar).getByTestId('org-switcher.current');
      await waitFor(() => expect(currentOrg).toHaveTextContent('Privat Ada'));
      expect(currentOrg).not.toHaveTextContent('Organisation');
      expect(currentOrg.closest('summary')).toHaveAccessibleName('Organisation Privat Ada');
      const workgroup = await screen.findByTestId('shell.sidebar.workgroup');
      expect(workgroup).toHaveAttribute('aria-current', 'page');
      expect(workgroup).toHaveTextContent('Privat Ada');
      harness.view.unmount();
    } finally {
      if (originalMatchMedia === undefined) delete (window as { matchMedia?: unknown }).matchMedia;
      else window.matchMedia = originalMatchMedia;
    }
  });

  it('is not shown without an active org', () => {
    const app = { store: createStore() };
    const { container } = render(
      <AppEnvProvider value={{ app: app as never, credentials: {} as never, origin: ORIGIN }}>
        <MemoryRouter>
          <BottomNav entries={[]} />
        </MemoryRouter>
      </AppEnvProvider>,
    );
    expect(container.innerHTML).toBe('');
  });

  it('shows the notification count with its accessible name at 1 and 100, but nothing at 0', () => {
    const store = createStore();
    act(() => {
      setActiveOrg(store, 'org');
      setProfile(store, { unread_notifications: 0 });
    });
    render(
      <AppEnvProvider value={{ app: { store } as never, credentials: {} as never, origin: ORIGIN }}>
        <I18nProvider value={createI18n('en')}>
          <MemoryRouter>
            <BottomNav entries={[]} />
          </MemoryRouter>
        </I18nProvider>
      </AppEnvProvider>,
    );
    const notifications = screen.getByTestId('shell.bottom.notifications');
    expect(within(notifications).queryByTestId('shell.bottom.notifications.badge')).toBeNull();
    expect(notifications).toHaveAccessibleName('Notifications');
    act(() => setProfile(store, { unread_notifications: 1 }));
    expect(within(notifications).getByTestId('shell.bottom.notifications.badge')).toHaveTextContent('1');
    expect(notifications).toHaveAccessibleName('Notifications 1 unread');
    act(() => setProfile(store, { unread_notifications: 100 }));
    expect(within(notifications).getByTestId('shell.bottom.notifications.badge')).toHaveTextContent('99+');
    expect(notifications).toHaveAccessibleName('Notifications 99+ unread');
    act(() => setProfile(store, { unread_notifications: 0 }));
    expect(within(notifications).queryByTestId('shell.bottom.notifications.badge')).toBeNull();
    expect(notifications).toHaveAccessibleName('Notifications');
  });

  it('closes More after a child control navigates and does not reopen it on history navigation', async () => {
    const store = createStore();
    act(() => setActiveOrg(store, 'org'));
    const ChildNavigation = () => {
      const navigate = useNavigate();
      return (
        <button type="button" onClick={() => navigate('/settings')} data-testid="more.child.navigate">
          Child navigation
        </button>
      );
    };
    const router = createMemoryRouter(
      [
        {
          path: '*',
          element: (
            <BottomNav
              entries={[]}
              header={[
                { id: 'child', order: 1, slot: 'footer', Component: ChildNavigation },
                { id: 'joined', order: 2, slot: 'footer', Component: () => <span>Joined</span> },
              ]}
            />
          ),
        },
      ],
      { initialEntries: ['/o/org'] },
    );
    render(
      <AppEnvProvider value={{ app: { store } as never, credentials: {} as never, origin: ORIGIN }}>
        <I18nProvider value={createI18n('en')}>
          <RouterProvider router={router} />
        </I18nProvider>
      </AppEnvProvider>,
    );
    fireEvent.click(screen.getByTestId('shell.bottom.more'));
    expect(screen.queryByTestId('shell.more.header.joined')).toBeNull();
    fireEvent.click(screen.getByTestId('more.child.navigate'));
    await waitFor(() => expect(router.state.location.pathname).toBe('/settings'));
    expect(screen.queryByTestId('shell.more')).toBeNull();
    await act(async () => router.navigate(-1));
    expect(router.state.location.pathname).toBe('/o/org');
    expect(screen.queryByTestId('shell.more')).toBeNull();
  });

  it('shows ? until the active org log is verified', () => {
    const store = createStore();
    const app = { store };
    render(
      <AppEnvProvider value={{ app: app as never, credentials: {} as never, origin: ORIGIN }}>
        <I18nProvider value={createI18n('en')}>
          <MemoryRouter>
            <Sidebar entries={[]} items={[]} />
          </MemoryRouter>
        </I18nProvider>
      </AppEnvProvider>,
    );
    expect(screen.getByTestId('shell.sidebar.person')).toHaveTextContent('?');
    act(() => setActiveOrg(store, '0190f000-0000-7000-8000-0000000000aa'));
    expect(screen.getByTestId('shell.sidebar.person')).toHaveTextContent('?');
  });
});

describe('connection announcements', () => {
  it('announces each state once, not every second of the countdown', async () => {
    const harness = await renderApp('/settings', {}, async (made) => {
      await onboard(made);
    });
    await screen.findByTestId('settings.page');
    act(() => setLiveState(harness.app.store, { status: 'live', retryAt: null, attempt: 0, error: null }));
    const region = screen.getByTestId('shell.connection.announce');
    expect(region).toHaveAttribute('aria-live', 'polite');
    expect(region).toHaveTextContent('Connection is live');
    act(() =>
      setLiveState(harness.app.store, { status: 'reconnecting', retryAt: Date.now() + 5000, attempt: 1, error: null }),
    );
    expect(screen.getByTestId('shell.connection.announce')).toHaveTextContent('Connection lost, reconnecting');
    expect(screen.getByTestId('shell.skip')).toHaveAttribute('href', '#content');
    expect(document.getElementById('content')).not.toBeNull();
  });
});

describe('unsupported browser', () => {
  const subtle = { generateKey: vi.fn(async () => ({}) as CryptoKey) } as unknown as SubtleCrypto;
  const full: SupportScope = { PublicKeyCredential: class {}, ReadableStream: class {}, crypto: { subtle } };

  it('names what is missing', async () => {
    expect(await missingFeatures(full)).toEqual([]);
    expect(await missingFeatures({ ...full, PublicKeyCredential: undefined, ReadableStream: undefined })).toEqual([
      'webauthn',
      'streams',
    ]);
    expect(await missingFeatures({ ...full, crypto: {} })).toEqual(['x25519', 'ed25519']);
  });

  it('lists the missing features and the supported browsers', () => {
    const { rerender } = render(
      <I18nProvider value={createI18n('de')}>
        <Unsupported missing={['webauthn', 'indexeddb']} />
      </I18nProvider>,
    );
    expect(screen.getByTestId('unsupported.missing')).toHaveTextContent(
      'In diesem Browser fehlt: Passkeys (WebAuthn), IndexedDB-Speicher',
    );
    expect(within(screen.getByTestId('unsupported.browsers')).getAllByRole('listitem')).toHaveLength(4);
    rerender(
      <I18nProvider value={createI18n('en')}>
        <Unsupported missing={[]} />
      </I18nProvider>,
    );
    expect(screen.queryByTestId('unsupported.missing')).toBeNull();
    expect(screen.getByTestId('unsupported.title')).toHaveTextContent('This browser is not supported');
  });
});

describe('error pages of a screen', () => {
  function show(code: string, extra: { userId?: string } = {}) {
    const retry = vi.fn();
    const app = { anon: {}, userId: extra.userId ?? 'u1', begin: vi.fn(async () => undefined), signOut: vi.fn() };
    const router = createMemoryRouter(
      [
        { path: '/x', element: <LoadError code={code} testId="screen.error" retry={retry} /> },
        { path: '*', element: <p data-testid="elsewhere" /> },
      ],
      { initialEntries: ['/x'] },
    );
    render(
      <AppEnvProvider value={{ app: app as never, credentials: {} as never, origin: ORIGIN }}>
        <I18nProvider value={createI18n('en')}>
          <RouterProvider router={router} />
        </I18nProvider>
      </AppEnvProvider>,
    );
    return { retry, app, router };
  }

  it('shows "not available" alike for not found and forbidden', () => {
    for (const code of ['not_found', 'forbidden']) {
      const { router } = show(code);
      expect(screen.getByTestId('screen.error')).toHaveTextContent('This page does not exist or you cannot see it.');
      expect(screen.queryByTestId('not-available.code')).toBeNull();
      fireEvent.click(screen.getByTestId('not-available.home'));
      expect(router.state.location.pathname).toBe('/app');
      document.body.innerHTML = '';
    }
  });

  it('shows other errors with their code and "Try again"', () => {
    const { retry } = show('unavailable');
    expect(screen.getByTestId('load-error.title')).toHaveTextContent('Service unavailable');
    expect(screen.getByTestId('load-error.code')).toHaveTextContent('Error code: unavailable');
    fireEvent.click(screen.getByTestId('load-error.retry'));
    expect(retry).toHaveBeenCalledOnce();
  });

  it('signs in again after the session expired and loads the screen again', async () => {
    const signIn = vi.spyOn(login, 'signIn');
    signIn.mockRejectedValueOnce(new CeremonyCancelled());
    const { retry, app } = show('session_expired');
    expect(screen.getByTestId('session-expired.title')).toHaveTextContent('Session expired');
    fireEvent.click(screen.getByTestId('session-expired.renew'));
    expect(await screen.findByTestId('session-expired.message')).toHaveTextContent('cancelled');
    signIn.mockResolvedValueOnce({ userId: 'u1' } as never);
    fireEvent.click(screen.getByTestId('session-expired.renew'));
    await waitFor(() => expect(retry).toHaveBeenCalledOnce());
    expect(app.begin).toHaveBeenCalledOnce();
  });
});
