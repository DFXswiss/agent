// U-WEB-ui-responsive: the phone layout and the error pages of 06-web.md section 12 – the bottom navigation with
// "Tasks" and "More", the sidebar workgroups, the on-screen keyboard (visual viewport), the skip link and the
// connection announcements, the page frame without a footer, the unsupported-browser page with what is missing, and
// the error pages of a screen (not available, session expired with a new sign-in, other load errors with "Try again").
import { act, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import { useRef } from 'react';
import { createMemoryRouter, MemoryRouter, RouterProvider } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import type { AppSession } from '../../src/core/account/session';
import { CeremonyCancelled } from '../../src/core/account/ceremony';
import { preparePrivateOrg } from '../../src/core/account/genesis';
import * as login from '../../src/core/account/login';
import { register } from '../../src/core/account/register';
import { createI18n } from '../../src/core/i18n';
import { createStore } from '../../src/core/store';
import { setLiveState } from '../../src/core/store/slices/connection';
import { I18nProvider } from '../../src/ui/i18n';
import { BottomNav } from '../../src/ui/responsive/BottomNav';
import { KEYBOARD_MIN, keyboardInset, useAboveKeyboard, useKeyboardInset } from '../../src/ui/responsive/keyboard';
import { LoadError } from '../../src/ui/screens/errors/pages';
import { Unsupported } from '../../src/ui/screens/errors/Unsupported';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { missingFeatures, type SupportScope } from '../../src/ui/shell/support';
import { ORIGIN } from '../core/account/hub';
import { type makeApp, renderApp } from './harness';
import { appStandIn } from './app-stand-in';

type Made = Awaited<ReturnType<typeof makeApp>>;

/** Registration, sign-in and a private org through the real flows; the app ends unlocked. */
async function onboard(made: Made): Promise<{ org: string; wg: string }> {
  const invite = made.hub.addInvite();
  const registration = await register(made.app.anon, made.auth, invite);
  const signedIn = await login.signIn({ anon: made.app.anon, credentials: made.auth, origin: ORIGIN });
  await made.app.begin(signedIn);
  await made.app.unlock(registration.identity);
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
    let ids = { org: '', wg: '' };
    await renderApp('/settings', {}, async (made) => {
      ids = await onboard(made);
    });
    await screen.findByTestId('settings.page');
    act(() => {
      viewport.height = 500;
      viewport.dispatchEvent(new Event('resize'));
    });
    expect(screen.getByTestId('shell.layout')).toHaveAttribute('data-keyboard', '300');
    expect(screen.getByTestId('shell.layout').style.paddingBottom).toBe('300px');
    expect(screen.queryByTestId('shell.bottom')).toBeNull();
    Reflect.deleteProperty(window, 'visualViewport');
    expect(ids.org).not.toBe('');
  });
});

describe('bottom navigation', () => {
  it('lists a visible Platform category in More and marks it current on a platform page', async () => {
    const app = { store: createStore() };
    app.store.update('session', (session) => ({ ...session, phase: 'unlocked', activeOrg: 'o1' }));
    render(
      <I18nProvider value={createI18n('en')}>
        <AppEnvProvider value={{ app: appStandIn(app), credentials: {} as never, origin: ORIGIN }}>
          <MemoryRouter initialEntries={['/platform/fleet']}>
            <BottomNav
              entries={[
                {
                  id: 'platform-fleet',
                  order: 85,
                  to: '/platform/fleet',
                  labelKey: 'platform-fleetnav.link',
                  category: 'platform',
                },
              ]}
            />
          </MemoryRouter>
        </AppEnvProvider>
      </I18nProvider>,
    );
    expect(screen.getByTestId('shell.bottom.more')).toHaveAttribute('aria-current', 'page');
    fireEvent.click(screen.getByTestId('shell.bottom.more'));
    const platform = await screen.findByTestId('shell.more.platform');
    expect(platform).toHaveAttribute('href', '/platform/fleet');
    expect(platform).toHaveAttribute('aria-current', 'page');
  });

  it('shows Home, Tasks, Notifications, Monitoring and More with the other entries', async () => {
    let ids = { org: '', wg: '' };
    const harness = await renderApp('/settings', {}, async (made) => {
      ids = await onboard(made);
    });
    await screen.findByTestId('settings.page');
    await act(async () => harness.router.navigate(`/o/${ids.org}/members`));
    const bar = await screen.findByTestId('shell.bottom');
    expect(within(bar).getByTestId('shell.bottom.tasks')).toHaveAttribute('href', `/o/${ids.org}/tasks`);
    expect(within(bar).getByTestId('shell.bottom.home')).toHaveAttribute('href', `/o/${ids.org}`);
    for (const id of ['home', 'orchestrator', 'tasks', 'notifications', 'more']) {
      // the design's bottom bar: 20 px icons
      expect(within(bar).getByTestId(`shell.icon.${id}`)).toHaveClass('h-5', 'w-5');
    }
    expect(within(bar).getByTestId('shell.bottom.more')).toHaveAttribute('aria-current', 'page');
    fireEvent.click(within(bar).getByTestId('shell.bottom.more'));
    const sheet = await screen.findByTestId('shell.more');
    expect(sheet).toHaveAttribute('role', 'dialog');
    expect(within(sheet).getByRole('heading', { name: 'More' })).toBeInTheDocument();
    // the top level of the navigation tree (ADR-642): the category "Organization" leads to its first page, members
    expect(within(sheet).getByTestId('shell.more.org')).toHaveAttribute('aria-current', 'page');
    expect(within(sheet).getByTestId('shell.more.org')).toHaveAttribute('href', `/o/${ids.org}/members`);
    expect(within(sheet).queryByTestId('shell.more.members')).toBeNull();
    expect(within(sheet).queryByTestId('shell.more.home')).toBeNull();
    expect(within(sheet).queryByTestId('shell.more.work')).toBeNull();
    expect(within(sheet).getByTestId('shell.more.security')).toHaveAttribute('href', '/security');
    // its label is the area `securitynav` of the first load; the texts of the page itself are added lazily
    expect(within(sheet).getByTestId('shell.more.security')).toHaveTextContent('Security');
    // the settings are the account entry of the header on every width, not an item of "More" (ADR-765)
    expect(within(sheet).queryByTestId('shell.more.settings')).toBeNull();
    expect(within(sheet).queryByTestId('shell.more.account')).toBeNull();
    // the design's More list: rows of 44 px with a line
    expect(within(sheet).getByTestId('shell.more.org')).toHaveClass('h-11', 'border-b', 'border-gray-200');
    expect(within(sheet).getByTestId('shell.more.close')).toHaveClass('min-h-11');
    fireEvent.click(within(sheet).getByTestId('shell.more.security'));
    expect(harness.router.state.location.pathname).toBe('/security');
    expect(screen.queryByTestId('shell.more')).toBeNull();
    await act(async () => harness.router.navigate(`/o/${ids.org}/members`));
    fireEvent.click(screen.getByTestId('shell.bottom.more'));
    fireEvent.click(await screen.findByTestId('shell.more.close'));
    expect(screen.queryByTestId('shell.more')).toBeNull();
    // a category is the current item on each of its pages, not only on its first one (ADR-642 section 2)
    expect(screen.getByTestId('shell.bottom.tasks')).not.toHaveAttribute('aria-current');
    await act(async () => harness.router.navigate(`/o/${ids.org}/devices`));
    fireEvent.click(screen.getByTestId('shell.bottom.more'));
    expect(await screen.findByTestId('shell.more.org')).toHaveAttribute('aria-current', 'page');
    expect(screen.getByTestId('shell.more.watch')).not.toHaveAttribute('aria-current');
    // the account entry loads with the first signed-in screen, after the bar
    expect(await screen.findByTestId('shell.settings')).not.toHaveAttribute('aria-current');
    fireEvent.click(screen.getByTestId('shell.more.close'));
    // the account entry of the header is current on each page of the account
    await act(async () => harness.router.navigate('/settings/connections'));
    expect(screen.getByTestId('shell.settings')).toHaveAttribute('aria-current', 'page');
    expect(screen.getByTestId('shell.bottom.more')).not.toHaveAttribute('aria-current');
    fireEvent.click(screen.getByTestId('shell.bottom.more'));
    expect((await screen.findByTestId('shell.more')).querySelector('[data-testid="shell.more.settings"]')).toBeNull();
    expect(screen.getByTestId('shell.more.security')).not.toHaveAttribute('aria-current');
    fireEvent.click(screen.getByTestId('shell.more.close'));
    await act(async () => harness.router.navigate(`/o/${ids.org}/pulls`));
    expect(screen.getByTestId('shell.bottom.tasks')).toHaveAttribute('aria-current', 'page');
    expect(screen.getByTestId('shell.bottom.more')).not.toHaveAttribute('aria-current');
    expect(screen.getByTestId('shell.bottom.tasks')).toHaveAttribute('href', `/o/${ids.org}/tasks`);
    expect(screen.getByTestId('shell.bottom.tasks')).toHaveClass(
      'aria-[current=page]:font-semibold',
      'aria-[current=page]:text-blue-800',
    );
    // the sidebar lists the readable workgroups of the active org and marks the one in view
    await act(async () => harness.router.navigate(`/o/${ids.org}/w/${ids.wg}`));
    const workgroup = await screen.findByTestId('shell.sidebar.workgroup');
    expect(workgroup).toHaveAttribute('aria-current', 'page');
    expect(workgroup).toHaveTextContent(/Default|Unnamed workgroup/);
  });

  it('is not shown without an active org', () => {
    const app = { store: createStore() };
    const { container } = render(
      <AppEnvProvider value={{ app: appStandIn(app), credentials: {} as never, origin: ORIGIN }}>
        <MemoryRouter>
          <BottomNav entries={[]} />
        </MemoryRouter>
      </AppEnvProvider>,
    );
    expect(container.innerHTML).toBe('');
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

  it('moves the keyboard focus to the screen with "Skip to content", without changing the address', async () => {
    await renderApp('/settings', {}, async (made) => {
      await onboard(made);
    });
    await screen.findByTestId('settings.page');
    const before = window.location.href;
    // the link's own navigation (`#content`) is prevented: the fragment may hold an invitation code
    expect(fireEvent.click(screen.getByTestId('shell.skip'))).toBe(false);
    expect(document.activeElement).toBe(document.getElementById('content'));
    expect(window.location.href).toBe(before);
  });
});

describe('page frame', () => {
  /** The frame of the current page: there, no footer bar and no footer link to the security page. */
  function expectNoFooter() {
    expect(screen.getByTestId('shell.layout')).toBeInTheDocument();
    expect(screen.queryByTestId('shell.footer')).toBeNull();
    expect(screen.queryByTestId('shell.footer.security')).toBeNull();
    expect(document.querySelector('footer')).toBeNull();
  }

  it('has no footer on the pages of an anonymous visitor', async () => {
    const harness = await renderApp('/login');
    await screen.findByTestId('login.page');
    expectNoFooter();
    await act(async () => harness.router.navigate('/security'));
    await screen.findByTestId('security.screen');
    expectNoFooter();
  });

  it('has no footer on the pages of a signed-in user', async () => {
    let ids = { org: '', wg: '' };
    const harness = await renderApp('/settings', {}, async (made) => {
      ids = await onboard(made);
    });
    await screen.findByTestId('settings.page');
    expectNoFooter();
    for (const path of [`/o/${ids.org}/members`, `/o/${ids.org}/w/${ids.wg}`, '/notifications', '/security']) {
      await act(async () => harness.router.navigate(path));
      expectNoFooter();
    }
    // the security page stays one entry of "More", outside a footer
    fireEvent.click(screen.getByTestId('shell.bottom.more'));
    expect(await screen.findByTestId('shell.more.security')).toHaveAttribute('href', '/security');
    expect(screen.getByTestId('shell.more.security').closest('footer')).toBeNull();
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

  it('runs both key probes at once and names each failing one', async () => {
    const pending: ((key: CryptoKey) => void)[] = [];
    const names: string[] = [];
    const held = {
      generateKey: vi.fn((algorithm: { name: string }) => {
        names.push(algorithm.name);
        if (algorithm.name === 'Ed25519') return Promise.reject(new Error('not supported'));
        return new Promise<CryptoKey>((resolve) => pending.push(resolve));
      }),
    } as unknown as SubtleCrypto;
    const asked = missingFeatures({ ...full, crypto: { subtle: held } });
    // the second probe starts before the first one answers (each waits for the browser's crypto)
    await Promise.resolve();
    expect(names).toEqual(['X25519', 'Ed25519']);
    pending.forEach((resolve) => resolve({} as CryptoKey));
    expect(await asked).toEqual(['ed25519']);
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
    const app = {
      anon: vi.fn(async () => undefined),
      userId: extra.userId ?? 'u1',
      begin: vi.fn(async () => undefined),
      signOut: vi.fn<AppSession['signOut']>(),
    };
    const router = createMemoryRouter(
      [
        { path: '/x', element: <LoadError code={code} testId="screen.error" retry={retry} /> },
        { path: '*', element: <p data-testid="elsewhere" /> },
      ],
      { initialEntries: ['/x'] },
    );
    render(
      <AppEnvProvider value={{ app: appStandIn(app), credentials: {} as never, origin: ORIGIN }}>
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
