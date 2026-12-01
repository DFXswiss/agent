import { act, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import { IDBFactory } from 'fake-indexeddb';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { signIn } from '../../src/core/account/login';
import { register } from '../../src/core/account/register';
import { preparePrivateOrg } from '../../src/core/account/genesis';
import { CryptoError } from '../../src/core/crypto/errors';
import { HubError } from '../../src/core/net/signedFetch';
import { createStore } from '../../src/core/store';
import { noteSession, setLiveState, setOnline } from '../../src/core/store/slices/connection';
import { blockOrg } from '../../src/core/store/slices/orgs';
import type { TasksContext } from '../../src/core/tasks/pull';
import { boot } from '../../src/ui/app/boot';
import { useAppEnv } from '../../src/ui/shell/context';
import { errorCode } from '../../src/ui/shell/errors';
import { loginTarget, needsUnlock, safeNext } from '../../src/ui/shell/guard';
import { navTarget } from '../../src/ui/shell/Nav';
import { browserSupported, type SupportScope } from '../../src/ui/shell/support';
import { FakeAuthenticator } from '../core/account/authenticator';
import { CONFIG, ORIGIN, SimHub } from '../core/account/hub';
import { type makeApp, renderApp } from './harness';
import { pushPage } from './push-page';

type Made = Awaited<ReturnType<typeof makeApp>>;

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function mockNamingModules() {
  const labelDevices = vi.fn(async (_context: TasksContext, _org: string) => undefined);
  const ensureNames = vi.fn(async (_context: TasksContext, _org: string) => undefined);
  const devices = { release: deferred<void>(), requested: deferred<void>(), finished: deferred<void>() };
  const orgNames = { release: deferred<void>(), requested: deferred<void>(), finished: deferred<void>() };
  vi.doMock('../../src/core/org/device-names', async (original) => {
    devices.requested.resolve(undefined);
    try {
      await devices.release.promise;
      const actual = await original<typeof import('../../src/core/org/device-names')>();
      return { ...actual, labelUnnamedDevicesOnce: labelDevices };
    } finally {
      devices.finished.resolve(undefined);
    }
  });
  vi.doMock('../../src/core/org/orgname', async (original) => {
    orgNames.requested.resolve(undefined);
    try {
      await orgNames.release.promise;
      const actual = await original<typeof import('../../src/core/org/orgname')>();
      return { ...actual, ensureNamesOnce: ensureNames };
    } finally {
      orgNames.finished.resolve(undefined);
    }
  });
  return { labelDevices, ensureNames, devices, orgNames };
}

afterEach(() => {
  vi.doUnmock('../../src/core/org/device-names');
  vi.doUnmock('../../src/core/org/orgname');
  vi.resetModules();
});

/** Registration, sign-in and a private org through the real flows; the app ends unlocked. */
async function onboard(made: Made, options: { org?: boolean } = {}) {
  const invite = made.hub.addInvite();
  const registration = await register(made.app.anon, made.auth, invite);
  const login = await signIn({ anon: made.app.anon, credentials: made.auth, origin: ORIGIN });
  await made.app.begin(login);
  await made.app.unlock(registration.identity);
  if (options.org === false) return { registration, org: null };
  const prepared = await preparePrivateOrg({
    userId: registration.userId,
    identity: registration.identity,
    displayName: 'Ada',
    locale: 'en',
    platformInviteId: await made.hub.idOf(invite),
  });
  await made.app.client.request('POST', '/v1/orgs', { body: prepared.body });
  await made.app.installOrg(prepared);
  return { registration, org: prepared.org };
}

describe('support', () => {
  const subtle = { generateKey: vi.fn(async () => ({}) as CryptoKey) } as unknown as SubtleCrypto;
  const full: SupportScope = { PublicKeyCredential: class {}, ReadableStream: class {}, crypto: { subtle } };

  it('needs WebAuthn, streams, X25519 and Ed25519', async () => {
    expect(await browserSupported(full)).toBe(true);
    expect(await browserSupported({ ...full, PublicKeyCredential: undefined })).toBe(false);
    expect(await browserSupported({ ...full, ReadableStream: undefined })).toBe(false);
    expect(await browserSupported({ ...full, crypto: {} })).toBe(false);
    const { crypto: _crypto, ...withoutCrypto } = full;
    expect(await browserSupported(withoutCrypto)).toBe(false);
    const refusing = (name: string) => ({
      generateKey: async (algorithm: { name: string }) => {
        if (algorithm.name === name) throw new Error('unsupported');
        return {} as CryptoKey;
      },
    });
    expect(await browserSupported({ ...full, crypto: { subtle: refusing('X25519') as never } })).toBe(false);
    expect(await browserSupported({ ...full, crypto: { subtle: refusing('Ed25519') as never } })).toBe(false);
    // jsdom has no WebAuthn
    expect(await browserSupported()).toBe(false);
  });
});

describe('helpers', () => {
  it('guards the account routes and keeps sign-in targets local', () => {
    expect(needsUnlock('/o/x')).toBe(true);
    expect(needsUnlock('/settings')).toBe(true);
    expect(needsUnlock('/settingsx')).toBe(false);
    expect(needsUnlock('/notifications')).toBe(true);
    expect(needsUnlock('/platform/invites')).toBe(true);
    expect(needsUnlock('/support')).toBe(true);
    expect(needsUnlock('/support/o/w')).toBe(true);
    expect(needsUnlock('/login')).toBe(false);
    expect(loginTarget('/o/x', '?a=1')).toBe('/login?next=%2Fo%2Fx%3Fa%3D1');
    expect(safeNext('/o/x')).toBe('/o/x');
    expect(safeNext('//evil.example')).toBeNull();
    expect(safeNext('/\\evil.example')).toBeNull();
    expect(safeNext('https://evil.example')).toBeNull();
    expect(safeNext(null)).toBeNull();
  });

  it('maps errors onto catalog codes', () => {
    expect(errorCode(new CryptoError('decrypt_failed'))).toBe('decrypt_failed');
    expect(errorCode(new HubError('forbidden', 403))).toBe('forbidden');
    expect(errorCode(new TypeError('x'))).toBe('unavailable');
  });

  it('fills the org into navigation targets', () => {
    const entry = { id: 'home', order: 1, group: 'work' as const, to: '/o/:org', labelKey: 'x' };
    expect(navTarget(entry, 'a b')).toBe('/o/a%20b');
    expect(navTarget(entry, null)).toBeNull();
    expect(navTarget({ ...entry, to: '/notifications' }, null)).toBe('/notifications');
  });

  it('needs the app environment', () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    expect(() => renderHook(() => useAppEnv())).toThrow('useAppEnv outside <App>');
  });
});

describe('boot', () => {
  const base = {
    fetch: async () => Response.json(CONFIG),
    rootKey: CONFIG.platform_root_key,
    origin: ORIGIN,
    languages: ['en'],
    credentials: new FakeAuthenticator(),
    storage: null,
  };

  it('shows the unsupported-browser page without the platform features or without IndexedDB', async () => {
    const container = document.createElement('div');
    await boot({ ...base, container, indexedDB: new IDBFactory(), missing: async () => ['webauthn', 'x25519'] });
    await waitFor(() => expect(container.textContent).toContain('This browser is not supported'));
    const broken = {
      open: () => {
        throw new Error('blocked');
      },
    } as unknown as IDBFactory;
    const second = document.createElement('div');
    await boot({ ...base, container: second, indexedDB: broken, missing: async () => [] });
    await waitFor(() => expect(second.textContent).toContain('This browser is not supported'));
  });

  it('checks the browser itself by default', async () => {
    const container = document.createElement('div');
    await boot({ ...base, container, indexedDB: new IDBFactory() });
    await waitFor(() => expect(container.textContent).toContain('This browser is not supported'));
  });

  it('restores into the given store', async () => {
    const store = createStore();
    const container = document.createElement('div');
    window.history.replaceState(null, '', '/login');
    await boot({ ...base, container, indexedDB: new IDBFactory(), missing: async () => [], store });
    expect(store.getState().session.phase).toBe('anonymous');
    expect(store.getState().config.config).toEqual(CONFIG);
    await waitFor(() => expect(container.textContent).toContain('Sign in with passkey'));
  });
});

describe('layout', () => {
  it('drops both deferred naming jobs after leaving the organization scope', async () => {
    vi.resetModules();
    const modules = mockNamingModules();
    let org = '';
    const harness = await renderApp('/settings', {}, async (made) => {
      org = (await onboard(made)).org!;
    });
    await screen.findByTestId('settings.page');
    await act(async () => harness.router.navigate(`/o/${org}`));
    await Promise.all([modules.devices.requested.promise, modules.orgNames.requested.promise]);
    await act(async () => harness.router.navigate('/settings'));
    await screen.findByTestId('settings.page');
    await act(async () => {
      modules.devices.release.resolve(undefined);
      modules.orgNames.release.resolve(undefined);
      await Promise.all([modules.devices.finished.promise, modules.orgNames.finished.promise]);
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(modules.labelDevices).not.toHaveBeenCalled();
    expect(modules.ensureNames).not.toHaveBeenCalled();
  });

  it.each(['device', 'organization'] as const)(
    'keeps the independent naming job when the %s naming module rejects',
    async (failed) => {
      vi.resetModules();
      const modules = mockNamingModules();
      let org = '';
      const harness = await renderApp('/settings', {}, async (made) => {
        org = (await onboard(made)).org!;
      });
      await screen.findByTestId('settings.page');
      await act(async () => harness.router.navigate(`/o/${org}`));
      await Promise.all([modules.devices.requested.promise, modules.orgNames.requested.promise]);
      const rejected = failed === 'device' ? modules.devices : modules.orgNames;
      const successful = failed === 'device' ? modules.orgNames : modules.devices;
      const successfulJob = failed === 'device' ? modules.ensureNames : modules.labelDevices;
      const rejectedJob = failed === 'device' ? modules.labelDevices : modules.ensureNames;
      await act(async () => {
        rejected.release.reject(new Error(`${failed} naming module unavailable`));
        successful.release.resolve(undefined);
        await Promise.all([rejected.finished.promise, successful.finished.promise]);
        await Promise.resolve();
        await Promise.resolve();
      });
      await waitFor(() => expect(successfulJob).toHaveBeenCalledTimes(1));
      expect(rejectedJob).not.toHaveBeenCalled();
      const [context, calledOrg] = successfulJob.mock.calls[0]!;
      expect(context.store).toBe(harness.app.store);
      expect(calledOrg).toBe(org);
    },
  );

  it('sends anonymous visitors of account routes to the sign-in and shows the sign-in link', async () => {
    const harness = await renderApp('/settings');
    await screen.findByTestId('login.page');
    expect(harness.router.state.location.search).toBe('?next=%2Fsettings');
    expect(screen.getByTestId('shell.signin')).toBeInTheDocument();
    const brand = screen.getByTestId('shell.brand');
    expect(within(brand).getByRole('img', { name: 'DFX' })).toBeInTheDocument();
    expect(brand).toHaveTextContent('Agent');
    expect(screen.queryByTestId('shell.connection.live')).toBeNull();
  });

  it('activates the org of the route and shows the blocking state of a blocked org', async () => {
    let org = '';
    const harness = await renderApp('/settings', {}, async (made) => {
      org = (await onboard(made)).org!;
    });
    await screen.findByTestId('settings.page');
    await act(async () => harness.router.navigate(`/o/${org}/x`));
    await waitFor(() => expect(harness.live).toHaveBeenCalledOnce());
    expect(harness.app.store.getState().session.activeOrg).toBe(org);
    act(() =>
      blockOrg(harness.app.store, org, { code: 'log_fork', stored: { seq: 1, hash: 'h' }, served: null, lh: 7 }),
    );
    expect(screen.getByTestId('shell.blocked.evidence')).toHaveTextContent(
      'stored head 1:h, served head none, event head 7',
    );
    expect(screen.getByTestId('shell.blocked.code')).toHaveTextContent('log_fork');
    act(() =>
      blockOrg(harness.app.store, 'x', { code: 'log_rollback', stored: null, served: { seq: 2, hash: 'g' }, lh: null }),
    );
  });

  it('makes the landing org the active one on a page outside an org opened directly (KOR-68)', async () => {
    let org = '';
    const harness = await renderApp('/settings', {}, async (made) => {
      org = (await onboard(made)).org!;
    });
    await screen.findByTestId('settings.page');
    await waitFor(() => expect(harness.app.store.getState().session.activeOrg).toBe(org));
    await waitFor(() => expect(harness.live).toHaveBeenCalledOnce());
  });

  it('loads the device and organization naming jobs only after an active membership is opened', async () => {
    const deviceNames = await import('../../src/core/org/device-names');
    const orgNames = await import('../../src/core/org/orgname');
    const labelDevices = vi.spyOn(deviceNames, 'labelUnnamedDevicesOnce');
    const ensureNames = vi.spyOn(orgNames, 'ensureNamesOnce');
    let org = '';
    const harness = await renderApp('/settings', {}, async (made) => {
      org = (await onboard(made)).org!;
    });
    await screen.findByTestId('settings.page');
    expect(labelDevices).not.toHaveBeenCalled();
    expect(ensureNames).not.toHaveBeenCalled();
    await act(async () => harness.router.navigate(`/o/${org}`));
    await waitFor(() => {
      expect(labelDevices).toHaveBeenCalledTimes(1);
      expect(ensureNames).toHaveBeenCalledTimes(1);
    });
    const [deviceContext, deviceOrg] = labelDevices.mock.calls[0]!;
    const [namesContext, namesOrg] = ensureNames.mock.calls[0]!;
    expect(deviceContext.store).toBe(harness.app.store);
    expect(namesContext.store).toBe(harness.app.store);
    expect(deviceOrg).toBe(org);
    expect(namesOrg).toBe(org);
  });

  it('asks to reload instead of showing evidence for an org written by a newer version (ADR-060)', async () => {
    let org = '';
    const harness = await renderApp('/settings', {}, async (made) => {
      org = (await onboard(made)).org!;
    });
    await screen.findByTestId('settings.page');
    await act(async () => harness.router.navigate(`/o/${org}/x`));
    act(() =>
      blockOrg(harness.app.store, org, { code: 'log_type', stored: { seq: 1, hash: 'h' }, served: null, lh: null }),
    );
    expect(screen.getByTestId('shell.blocked.outdated')).toHaveTextContent('Reload the page to continue.');
    expect(screen.getByTestId('shell.blocked.title')).toHaveTextContent('A newer version is available');
    expect(screen.getByTestId('shell.blocked.code')).toHaveTextContent('log_type');
    expect(screen.queryByTestId('shell.blocked.evidence')).toBeNull();
  });

  it('follows the browser connectivity and shows the channel state', async () => {
    const harness = await renderApp('/settings', {}, async (made) => {
      await onboard(made);
    });
    await screen.findByTestId('settings.page');
    const store = harness.app.store;
    act(() => setLiveState(store, { status: 'live', retryAt: null, attempt: 0, error: null }));
    expect(screen.getByTestId('shell.connection.live')).toHaveTextContent('Live');
    expect(screen.getByTestId('shell.sidebar.connection.live')).toHaveTextContent('Live');
    act(() => setLiveState(store, { status: 'connecting', retryAt: null, attempt: 0, error: null }));
    expect(screen.getByTestId('shell.connection.connecting')).toBeInTheDocument();
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'Date'] });
    act(() => setLiveState(store, { status: 'reconnecting', retryAt: Date.now() + 3000, attempt: 1, error: null }));
    expect(screen.getByTestId('shell.connection.reconnecting')).toHaveTextContent('(3 s)');
    act(() => vi.advanceTimersByTime(1000));
    expect(screen.getByTestId('shell.connection.reconnecting')).toHaveTextContent('(2 s)');
    vi.useRealTimers();
    act(() => setLiveState(store, { status: 'idle', retryAt: null, attempt: 0, error: null }));
    expect(screen.queryByTestId('shell.connection.connecting')).toBeNull();
    Object.defineProperty(navigator, 'onLine', { value: false, configurable: true });
    act(() => {
      window.dispatchEvent(new Event('offline'));
    });
    expect(screen.getByTestId('shell.connection.offline')).toBeInTheDocument();
    Object.defineProperty(navigator, 'onLine', { value: true, configurable: true });
    act(() => {
      window.dispatchEvent(new Event('online'));
    });
    expect(screen.queryByTestId('shell.connection.offline')).toBeNull();
    act(() => setOnline(store, true));
    harness.view.unmount();
  });

  it('renders discovered header items and navigation while unlocked', async () => {
    const { Header } = await import('../../src/ui/shell/Header');
    const { Nav } = await import('../../src/ui/shell/Nav');
    const { AppEnvProvider } = await import('../../src/ui/shell/context');
    const { MemoryRouter } = await import('react-router-dom');
    const harness = await renderApp('/login');
    const env = { app: harness.app, credentials: harness.auth, origin: ORIGIN };
    const items = [
      { id: 'bell', order: 1, slot: 'brand' as const, Component: () => <span data-testid="bell">bell</span> },
      { id: 'credit', order: 2, slot: 'footer' as const, Component: () => <span data-testid="credit">credit</span> },
      { id: 'joined', order: 3, slot: 'footer' as const, Component: () => <span data-testid="joined">joined</span> },
      {
        id: 'credentials',
        order: 4,
        slot: 'footer' as const,
        Component: () => <span data-testid="credentials">credentials</span>,
      },
    ];
    const entries = [
      { id: 'home', order: 1, group: 'work' as const, to: '/o/:org', labelKey: 'shell.brand' },
      { id: 'notes', order: 2, group: 'org' as const, to: '/notifications', labelKey: 'shell.settings' },
    ];
    const page = render(
      <AppEnvProvider value={env}>
        <MemoryRouter>
          <Header items={items} />
          <Header items={items} footer={false} />
          <Nav entries={entries} />
          <Nav entries={[entries[0]!]} />
        </MemoryRouter>
      </AppEnvProvider>,
    );
    expect(page.queryByTestId('bell')).toBeNull();
    expect(page.getAllByTestId('shell.nav')).toHaveLength(1);
    expect(page.queryByTestId('shell.nav.home')).toBeNull();
    act(() => {
      harness.app.store.update('session', (session) => ({ ...session, phase: 'unlocked' }));
    });
    expect(page.getAllByTestId('bell')).toHaveLength(2);
    expect(page.getAllByTestId('credit')).toHaveLength(2);
    expect(page.getAllByTestId('joined')).toHaveLength(2);
    expect(page.getAllByTestId('credentials')).toHaveLength(2);
    act(() => {
      harness.app.store.update('session', (session) => ({ ...session, activeOrg: 'o1' }));
    });
    expect(page.getAllByTestId('credit')).toHaveLength(1);
    expect(page.getAllByTestId('joined')).toHaveLength(2);
    expect(page.getAllByTestId('credentials')).toHaveLength(2);
    expect(page.getAllByTestId('shell.nav.home')[0]).toHaveAttribute('href', '/o/o1');
  });

  it('enters the app at the last org, at the settings without org, and at the sign-in when locked', async () => {
    let org = '';
    const harness = await renderApp('/app', {}, async (made) => {
      org = (await onboard(made)).org!;
    });
    await waitFor(() => expect(harness.router.state.location.pathname).toBe(`/o/${org}`));
    // the brand of the app's header leads back into the app while unlocked
    expect(screen.getByTestId('shell.brand')).toHaveAttribute('href', '/app');
    harness.view.unmount();
    const lonely = await renderApp('/app', {}, async (made) => {
      await onboard(made, { org: false });
    });
    await waitFor(() => expect(lonely.router.state.location.pathname).toBe('/settings'));
    expect(await screen.findByTestId('settings.no-org')).toBeInTheDocument();
    lonely.view.unmount();
    const locked = await renderApp('/app');
    await waitFor(() => expect(locked.router.state.location.pathname).toBe('/login'));
    // anonymous, the brand leads to the public landing page
    expect(screen.getByTestId('shell.brand')).toHaveAttribute('href', '/');
  });
});

describe('renewal notice', () => {
  it('renews the session key in place, reports cancellation and errors', async () => {
    const auth = new FakeAuthenticator();
    const harness = await renderApp('/settings', { auth }, async (made) => {
      await onboard(made);
    });
    await screen.findByTestId('settings.page');
    const store = harness.app.store;
    act(() => noteSession(store, 'expiring'));
    expect(screen.getByTestId('shell.renew.text')).toHaveTextContent('ends in a few minutes');
    auth.refuse = 'NotAllowedError';
    fireEvent.click(screen.getByTestId('shell.renew.submit'));
    expect(await screen.findByTestId('shell.renew.message')).toHaveTextContent('Sign-in was cancelled');
    harness.hub.override.set('POST /v1/passkeys/login/begin', () => 'x');
    fireEvent.click(screen.getByTestId('shell.renew.submit'));
    await waitFor(() => expect(screen.getByTestId('shell.renew.message')).toHaveTextContent('Invalid header'));
    harness.hub.override.delete('POST /v1/passkeys/login/begin');
    const before = store.getState().me.session!.keyId;
    fireEvent.click(screen.getByTestId('shell.renew.submit'));
    await waitFor(() => expect(screen.queryByTestId('shell.renew')).toBeNull());
    expect(store.getState().me.session!.keyId).not.toBe(before);
    expect(store.getState().session.phase).toBe('unlocked');
  });

  it('signs out when the passkey belongs to another account', async () => {
    const auth = new FakeAuthenticator();
    const hub = new SimHub();
    const harness = await renderApp('/settings', { auth, hub }, async (made) => {
      await onboard(made);
    });
    await screen.findByTestId('settings.page');
    await register(harness.app.anon, auth, hub.addInvite());
    act(() => noteSession(harness.app.store, 'expired'));
    expect(screen.getByTestId('shell.renew.text')).toHaveTextContent('Your session has ended.');
    fireEvent.click(screen.getByTestId('shell.renew.submit'));
    await waitFor(() => expect(harness.router.state.location.pathname).toBe('/login'));
    expect(harness.app.store.getState().session.phase).toBe('anonymous');
  });

  it('keeps push on for a renewal of the same person and switches it off before signing out another account', async () => {
    const auth = new FakeAuthenticator();
    const hub = new SimHub();
    const harness = await renderApp('/settings', { auth, hub }, async (made) => {
      await onboard(made);
    });
    await screen.findByTestId('settings.page');
    const push = pushPage(hub);
    try {
      act(() => noteSession(harness.app.store, 'expiring'));
      fireEvent.click(screen.getByTestId('shell.renew.submit'));
      await waitFor(() => expect(screen.queryByTestId('shell.renew')).toBeNull());
      expect(push.subscription.unsubscribe).not.toHaveBeenCalled();
      expect(push.deletedAt()).toBe(-1);
      expect(window.localStorage.getItem('agent-push-off')).toBeNull();

      await register(harness.app.anon, auth, hub.addInvite());
      act(() => noteSession(harness.app.store, 'expired'));
      fireEvent.click(screen.getByTestId('shell.renew.submit'));
      await waitFor(() => expect(harness.router.state.location.pathname).toBe('/login'));
      expect(push.switchedOff()).toBe(true);
      expect(push.deletedAt()).toBeLessThan(push.lastAt('POST /v1/session/end'));
    } finally {
      push.restore();
    }
  });
});
