import { act, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import { IDBFactory } from 'fake-indexeddb';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it, vi } from 'vitest';
import { signIn } from '../../src/core/account/login';
import { register } from '../../src/core/account/register';
import { preparePrivateOrg } from '../../src/core/account/genesis';
import { CryptoError } from '../../src/core/crypto/errors';
import { HubError } from '../../src/core/net/signedFetch';
import { OrgActionError } from '../../src/core/org/batch';
import { RequestError } from '../../src/core/requests/client';
import { createStore } from '../../src/core/store';
import { noteSession, setLiveState, setOnline } from '../../src/core/store/slices/connection';
import { attempt } from '../../src/core/store/slices/followups';
import { blockOrg } from '../../src/core/store/slices/orgs';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { taskRow } from '../core/tasks/world';
import { boot } from '../../src/ui/app/boot';
import { CATEGORIES } from '../../src/ui/categories';
import { useAppEnv } from '../../src/ui/shell/context';
import { errorCode } from '../../src/ui/shell/errors';
import { afterSignIn, loginTarget, needsUnlock, safeNext } from '../../src/ui/shell/guard';
import { MENU_ICON_IDS, ShellIcon } from '../../src/ui/shell/icons';
import { navTarget } from '../../src/ui/shell/Nav';
import { browserSupported, type SupportScope } from '../../src/ui/shell/support';
import { FakeAuthenticator } from '../core/account/authenticator';
import { WEB_DIR } from '../helpers';
import { CONFIG, ORIGIN, SimHub } from '../core/account/hub';
import { type makeApp, renderApp } from './harness';
import { pushPage } from './push-page';

type Made = Awaited<ReturnType<typeof makeApp>>;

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
    expect(needsUnlock('/community')).toBe(true);
    expect(needsUnlock('/community/mutes')).toBe(true);
    expect(needsUnlock('/communityx')).toBe(false);
    expect(needsUnlock('/login')).toBe(false);
    expect(needsUnlock('/monitors')).toBe(true);
    expect(needsUnlock('/monitors/all')).toBe(true);
    expect(needsUnlock('/monitorsx')).toBe(false);
    // the approval page of a deploy request and its sub-page, in every spelling the router opens
    expect(needsUnlock(`/deploy/t/${'a'.repeat(64)}`)).toBe(true);
    expect(needsUnlock(`/deploy/t/${'a'.repeat(64)}/keys`)).toBe(true);
    expect(needsUnlock(`/Deploy/t/${'a'.repeat(64)}`)).toBe(true);
    expect(needsUnlock(`/DEPLOY/t/${'a'.repeat(64)}/keys`)).toBe(true);
    expect(needsUnlock('/deployx')).toBe(false);
    expect(loginTarget('/o/x', '?a=1')).toBe('/login?next=%2Fo%2Fx%3Fa%3D1');
    expect(safeNext('/o/x')).toBe('/o/x');
    expect(safeNext('//evil.example')).toBeNull();
    expect(safeNext('/\\evil.example')).toBeNull();
    expect(safeNext('https://evil.example')).toBeNull();
    expect(safeNext(null)).toBeNull();
  });

  it('guards every route of the route table whose right is not anon (06-web.md section 2.4)', () => {
    // every `- Route:` entry with its `Right:` line; the paths are the entry's code spans that start with `/`, each
    // parameter (`:org`) as a value and the shortened forms (`…/all`) left out
    const spec = readFileSync(join(WEB_DIR, '..', 'docs', 'platform', 'spec', '06-web.md'), 'utf8');
    const guarded: string[] = [];
    for (const entry of spec.split('\n- Route: ').slice(1)) {
      const right = /\n {2}- Right: ([^\n]*)/.exec(entry)?.[1] ?? '';
      if (right.startsWith('anon') || right.startsWith('–')) continue;
      const head = entry.split('\n')[0]!;
      for (const [, path] of head.matchAll(/`(\/[^`]*)`/g)) guarded.push(path!.replace(/:([a-z]+)/g, '$1'));
    }
    // the table names the account, organization and platform pages, among them the monitors (ADR-940 P4)
    expect(guarded).toEqual(expect.arrayContaining(['/o/org', '/settings', '/monitors', '/monitors/all']));
    expect(guarded.filter((path) => !needsUnlock(path))).toEqual([]);
  });

  it('carries the fragment of a page through the sign-in in the fragment of the login address, never in next', () => {
    // the search text of a full list holds sealed names: the query (`next`) reaches the hub, a fragment never does
    expect(loginTarget('/subscriptions/all', '?sort=least-free', '#q=B%C3%BCro')).toBe(
      '/login?next=%2Fsubscriptions%2Fall%3Fsort%3Dleast-free#q=B%C3%BCro',
    );
    expect(loginTarget('/o/x', '', '')).toBe('/login?next=%2Fo%2Fx');
    // back after the sign-in: the page asked for with its fragment
    expect(afterSignIn('/subscriptions/all?sort=least-free', '#q=B%C3%BCro', '/app')).toBe(
      '/subscriptions/all?sort=least-free#q=B%C3%BCro',
    );
    expect(afterSignIn('/settings', '', '/app')).toBe('/settings');
    // a next that names its own fragment keeps it
    expect(afterSignIn('/subscriptions/access#settings-credentials', '#q=x', '/app')).toBe(
      '/subscriptions/access#settings-credentials',
    );
    // without a usable next the start page, which the fragment does not belong to
    expect(afterSignIn(null, '#q=x', '/app')).toBe('/app');
    expect(afterSignIn('//evil.example', '#q=x', '/app')).toBe('/app');
  });

  it('maps errors onto catalog codes', () => {
    expect(errorCode(new CryptoError('decrypt_failed'))).toBe('decrypt_failed');
    expect(errorCode(new HubError('forbidden', 403))).toBe('forbidden');
    expect(errorCode(new TypeError('x'))).toBe('unavailable');
    // the client's own refusals carry their code: a blocked org is never "the platform is not reachable"
    expect(errorCode(new OrgActionError('log_fork'))).toBe('log_fork');
    expect(errorCode(new RequestError('epoch_stale'))).toBe('epoch_stale');
    // an empty or non-text code, or a thrown non-error, is no catalog code
    expect(errorCode(Object.assign(new Error('x'), { code: '' }))).toBe('unavailable');
    expect(errorCode(Object.assign(new Error('x'), { code: 22 }))).toBe('unavailable');
    expect(errorCode({ code: 'forbidden' })).toBe('unavailable');
  });

  it('fills the org into navigation targets', () => {
    const entry = { id: 'home', order: 1, to: '/o/:org', labelKey: 'x' };
    expect(navTarget(entry, 'a b')).toBe('/o/a%20b');
    expect(navTarget(entry, null)).toBeNull();
    expect(navTarget({ ...entry, to: '/notifications' }, null)).toBe('/notifications');
  });

  it('needs the app environment', () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    expect(() => renderHook(() => useAppEnv())).toThrow('useAppEnv outside <App>');
  });
});

describe('shell icons', () => {
  it('renders every known menu and utility icon, and no icon for an extension id', () => {
    const menuIconIds: readonly string[] = MENU_ICON_IDS;
    expect(CATEGORIES.filter((category) => category.menu && !menuIconIds.includes(category.id))).toEqual([]);
    for (const id of [...MENU_ICON_IDS, 'tasks', 'notifications', 'more', 'settings', 'account']) {
      const { unmount } = render(<ShellIcon id={id} />);
      expect(screen.getByTestId(`shell.icon.${id}`)).toBeInTheDocument();
      expect(screen.getByTestId(`shell.icon.${id}`).querySelectorAll('path')).toHaveLength(1);
      unmount();
    }
    const { container } = render(<ShellIcon id="extension" />);
    expect(container.innerHTML).toBe('');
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
    // The page's own early warning (the default) runs on timers of the window that nothing stops. A test that starts
    // it leaves them behind, and a tick after the environment of this file is gone reads a window without `location`:
    // an unhandled error that fails the whole run. Only the test of that default starts it, on timers it ends.
    longTasks: () => undefined,
  };

  it('starts the long-task early warning of the page by default', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    try {
      const { longTasks: _none, ...page } = base;
      const container = document.createElement('div');
      await boot({ ...page, container, indexedDB: new IDBFactory(), missing: async () => ['webauthn'] });
      // the monitor is a lazy chunk; jsdom has no `longtask` entries, so it counts with its 1 s tick, next to the
      // check for a due report
      await vi.waitFor(() => expect(vi.getTimerCount()).toBe(2));
      expect(container.textContent).toContain('This browser is not supported');
    } finally {
      // the monitor of a page never stops: its timers end here, with the fake clock that holds them
      vi.useRealTimers();
    }
  });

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
    // with the page's sharing of the live stream (it starts with the sign-in, not before)
    const share = { locks: { request: vi.fn() }, channel: vi.fn(), lifecycle: null };
    await boot({ ...base, container, indexedDB: new IDBFactory(), missing: async () => [], store, share });
    expect(share.locks.request).not.toHaveBeenCalled();
    expect(store.getState().session.phase).toBe('anonymous');
    expect(store.getState().config.config).toEqual(CONFIG);
    await waitFor(() => expect(container.textContent).toContain('Sign in with passkey'));
  });
});

describe('layout', () => {
  it('sends anonymous visitors of account routes to the sign-in, without the header sign-in link there', async () => {
    const harness = await renderApp('/settings');
    await screen.findByTestId('login.page');
    expect(harness.router.state.location.search).toBe('?next=%2Fsettings');
    // signed out there is no sidebar: one column with the header, its notices and the screen; the brand heads the header
    expect(screen.getByTestId('shell.layout')).toHaveClass(
      'grid-cols-[minmax(0,1fr)]',
      'grid-rows-[4rem_auto_minmax(0,1fr)]',
    );
    expect(screen.getByTestId('shell.layout')).not.toHaveClass('md:grid-cols-[4.5rem_minmax(0,1fr)]');
    expect(screen.queryByTestId('shell.sidebar')).toBeNull();
    // the sign-in page signs in with its own button: the header leaves its sign-in link out there
    expect(screen.queryByTestId('shell.signin')).toBeNull();
    const brand = screen.getByTestId('shell.brand');
    expect(brand.closest('header')).toBe(screen.getByTestId('shell.header'));
    expect(within(brand).getByRole('img', { name: 'DFX' })).toBeInTheDocument();
    expect(brand).toHaveTextContent('Agent');
    expect(screen.queryByTestId('shell.connection.live')).toBeNull();
  });

  it('keeps the header sign-in link on the other signed-out pages', async () => {
    const harness = await renderApp('/recover');
    await screen.findByTestId('recover.page');
    expect(screen.getByTestId('shell.signin')).toHaveAttribute('href', '/login');
    await act(async () => {
      await harness.router.navigate('/login');
    });
    await screen.findByTestId('login.page');
    expect(screen.queryByTestId('shell.signin')).toBeNull();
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

  it('names a follow-up write that failed on every page, tries it again and closes it', async () => {
    const harness = await renderApp('/settings', {}, async (made) => {
      await onboard(made);
    });
    await screen.findByTestId('settings.page');
    const { store } = harness.app;
    expect(screen.queryByTestId('shell.followups')).toBeNull();
    let refused = true;
    const write = vi.fn(async () => {
      if (refused) throw new HubError('forbidden', 403);
    });
    const step = (id: string) => ({ id, kind: 'ask', about: 'org/app#7' }) as const;
    await act(async () => void (await attempt(store, step('one'), write, errorCode)));
    const line = await screen.findByTestId('shell.followup');
    expect(line).toHaveAttribute('role', 'alert');
    expect(line).toHaveAttribute('data-code', 'forbidden');
    expect(line).toHaveTextContent('your request was not recorded at org/app#7. Reason: No access');
    // on the next page too, and still there after another refusal
    await act(async () => harness.router.navigate('/support'));
    fireEvent.click(screen.getByTestId('shell.followup.again'));
    await waitFor(() => expect(write).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.getByTestId('shell.followup.again')).toBeEnabled());
    refused = false;
    fireEvent.click(screen.getByTestId('shell.followup.again'));
    await waitFor(() => expect(screen.queryByTestId('shell.followups')).toBeNull());
    refused = true;
    await act(async () => void (await attempt(store, step('two'), write, errorCode)));
    fireEvent.click(await screen.findByTestId('shell.followup.close'));
    await waitFor(() => expect(screen.queryByTestId('shell.followups')).toBeNull());
    expect(write).toHaveBeenCalledTimes(4);
  });

  it('lists the first ten failed follow-up writes with the number of all, and the next once one is closed', async () => {
    const harness = await renderApp('/settings', {}, async (made) => {
      await onboard(made);
    });
    await screen.findByTestId('settings.page');
    const write = async () => {
      throw new HubError('forbidden', 403);
    };
    await act(async () => {
      for (let n = 1; n <= 11; n += 1)
        await attempt(harness.app.store, { id: `${n}`, kind: 'ask', about: `org/app#${n}` }, write, errorCode);
    });
    await waitFor(() => expect(screen.getAllByTestId('shell.followup')).toHaveLength(10));
    expect(screen.getByTestId('shell.followups')).not.toHaveTextContent('org/app#11');
    expect(screen.getByTestId('shell.followups.count')).toHaveTextContent(
      '11 steps failed; the first 10 are listed here.',
    );
    fireEvent.click(screen.getAllByTestId('shell.followup.close')[0]!);
    await waitFor(() => expect(screen.getByTestId('shell.followups')).toHaveTextContent('org/app#11'));
    expect(screen.getAllByTestId('shell.followup')).toHaveLength(10);
    expect(screen.queryByTestId('shell.followups.count')).toBeNull();
  });

  it('opens an old link to the hosted orchestrator below the private org at its own address, keeping the active org', async () => {
    let org = '';
    const harness = await renderApp('/settings', {}, async (made) => {
      org = (await onboard(made)).org!;
    });
    await screen.findByTestId('settings.page');
    await waitFor(() => expect(harness.live).toHaveBeenCalledOnce());
    // the user works in another org (DFX); the orchestrator's task lies in the private one
    const other = '0190f000-0000-7000-8000-0000000000dd';
    // its channel runs (the shell activated it)
    act(() => harness.app.activate(other));
    await waitFor(() => expect(harness.live).toHaveBeenCalledTimes(2));
    const task = '0190f000-0000-7000-8000-0000000000e1';
    const me = { id: harness.app.userId! } as never;
    act(() =>
      putTasks(harness.app.store, [
        taskRow(
          { org, wg: org, me },
          { task_id: task, agent_profile: { name: 'orchestrator', operations: [], reads: 'all' } },
        ) as TaskRow,
      ]),
    );
    // every showing and its end, whoever shows (the shell or the page)
    const original = harness.app.show.bind(harness.app);
    const showings: { org: string; ended: boolean }[] = [];
    vi.spyOn(harness.app, 'show').mockImplementation((shownOrg: string) => {
      const entry = { org: shownOrg, ended: false };
      showings.push(entry);
      const end = original(shownOrg);
      return () => {
        entry.ended = true;
        end();
      };
    });
    await act(async () => harness.router.navigate(`/o/${org}/t/${task}?tab=chat#end`));
    await waitFor(() => expect(harness.router.state.location.pathname).toBe('/orchestrator'));
    expect(harness.router.state.location.search).toBe('?tab=chat');
    expect(harness.router.state.location.hash).toBe('#end');
    // the redirect names the org the shell showed for it, and the orchestrator page takes that showing over
    expect(harness.router.state.location.state).toEqual({ shown: org });
    expect(harness.app.store.getState().session.activeOrg).toBe(other);
    await new Promise((resolve) => setTimeout(resolve, 0));
    // one stream of the private org on the way to the page, and no stream of the selected org in between
    const streams = harness.live.mock.calls.map(([wiring]) => (wiring as { org: string }).org);
    expect(streams).toEqual([org, other, org]);
    expect(harness.app.shownOrg).toBe(org);
    // the shell's own showing did not end on the way: the hand-over never waits for the page's lazily loaded code
    expect(showings[0]).toEqual({ org, ended: false });
    // a navigation inside the page without the navigation state (a tab) ends the shell's showing, not the page's: the
    // private org's channel keeps running and no stream of the selected org starts
    await act(async () => harness.router.navigate('/orchestrator?tab=terminal', { replace: true }));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(showings[0]!.ended).toBe(true);
    expect(harness.app.shownOrg).toBe(org);
    expect(harness.live.mock.calls.map(([wiring]) => (wiring as { org: string }).org)).toEqual([org, other, org]);
    // leaving the page ends every showing, and the selected org's channel runs again
    await act(async () => harness.router.navigate('/settings'));
    await waitFor(() => expect(harness.app.shownOrg).toBeNull());
    expect(showings.every((entry) => entry.ended)).toBe(true);
    await waitFor(() => expect(harness.live.mock.calls.at(-1)![0]).toMatchObject({ org: other }));
  });

  it('keeps the private org shown when an old link opens in a tab where no org is active yet', async () => {
    let org = '';
    const harness = await renderApp('/settings', {}, async (made) => {
      org = (await onboard(made)).org!;
    });
    await screen.findByTestId('settings.page');
    await waitFor(() => expect(harness.live).toHaveBeenCalledOnce());
    // the landing org of this browser is another one (DFX); its channel ran last, but no org is active in this tab yet
    const other = '0190f000-0000-7000-8000-0000000000dd';
    act(() => harness.app.activate(other));
    await waitFor(() => expect(harness.live).toHaveBeenCalledTimes(2));
    act(() => harness.app.store.update('session', (session) => ({ ...session, activeOrg: null })));
    vi.spyOn(harness.app, 'landingOrg').mockReturnValue(other);
    const task = '0190f000-0000-7000-8000-0000000000e4';
    const me = { id: harness.app.userId! } as never;
    act(() =>
      putTasks(harness.app.store, [
        taskRow(
          { org, wg: org, me },
          { task_id: task, agent_profile: { name: 'orchestrator', operations: [], reads: 'all' } },
        ) as TaskRow,
      ]),
    );
    await act(async () => harness.router.navigate(`/o/${org}/t/${task}`));
    await waitFor(() => expect(harness.router.state.location.pathname).toBe('/orchestrator'));
    await new Promise((resolve) => setTimeout(resolve, 0));
    // the landing org became the active one on the way, but the private org's channel was never left
    expect(harness.app.store.getState().session.activeOrg).toBe(other);
    expect(harness.app.shownOrg).toBe(org);
    const streams = harness.live.mock.calls.map(([wiring]) => (wiring as { org: string }).org);
    expect(streams).toEqual([org, other, org]);
  });

  it('makes the private org active for its other tasks and for a task that cannot be read', async () => {
    let org = '';
    const harness = await renderApp('/settings', {}, async (made) => {
      org = (await onboard(made)).org!;
    });
    await screen.findByTestId('settings.page');
    await waitFor(() => expect(harness.live).toHaveBeenCalledOnce());
    const other = '0190f000-0000-7000-8000-0000000000dd';
    const me = { id: harness.app.userId! } as never;
    // a task of the private org without the orchestrator's profile, and one the hub does not know (its load fails)
    const own = '0190f000-0000-7000-8000-0000000000e2';
    const unknown = '0190f000-0000-7000-8000-0000000000e3';
    act(() => putTasks(harness.app.store, [taskRow({ org, wg: org, me }, { task_id: own }) as TaskRow]));
    // while a row is still loading, the private org's channel runs without making it active (no stream in between)
    const shown = vi.spyOn(harness.app, 'show');
    for (const task of [own, unknown]) {
      await act(async () => harness.router.navigate('/settings'));
      act(() => harness.app.store.update('session', (session) => ({ ...session, activeOrg: other })));
      await act(async () => harness.router.navigate(`/o/${org}/t/${task}`));
      await waitFor(() => expect(harness.app.store.getState().session.activeOrg).toBe(org));
      expect(harness.router.state.location.pathname).toBe(`/o/${org}/t/${task}`);
    }
    expect(harness.app.store.getState().chat.loads[unknown]?.status).toBe('error');
    // only the task whose row was not known yet was shown while it loaded; the one in the store was not
    expect(shown.mock.calls).toEqual([[org]]);
    expect(harness.app.shownOrg).toBeNull();
  });

  it('names a missing event head of a blocked org as none, like a missing log head', async () => {
    let org = '';
    const harness = await renderApp('/settings', {}, async (made) => {
      org = (await onboard(made)).org!;
    });
    await screen.findByTestId('settings.page');
    await act(async () => harness.router.navigate(`/o/${org}/x`));
    // the log itself was refused: no event named a head
    act(() =>
      blockOrg(harness.app.store, org, { code: 'log_rollback', stored: null, served: { seq: 2, hash: 'g' }, lh: null }),
    );
    expect(screen.getByTestId('shell.blocked.evidence')).toHaveTextContent(
      'stored head none, served head 2:g, event head none',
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
    // the state stands in the account menu (the design's shell)
    fireEvent.click(screen.getByTestId('shell.settings'));
    expect(screen.getByTestId('shell.connection.live')).toHaveTextContent('Live');
    act(() => setLiveState(store, { status: 'connecting', retryAt: null, attempt: 0, error: null }));
    expect(screen.getByTestId('shell.connection.connecting')).toBeInTheDocument();
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'Date'] });
    act(() => setLiveState(store, { status: 'reconnecting', retryAt: Date.now() + 3000, attempt: 1, error: null }));
    expect(screen.getByTestId('shell.connection.reconnecting')).toHaveTextContent('(3 s)');
    act(() => vi.advanceTimersByTime(1000));
    expect(screen.getByTestId('shell.connection.reconnecting')).toHaveTextContent('(2 s)');
    // the hub refused the stream: the banner says why and counts down to the next attempt
    act(() =>
      setLiveState(store, {
        status: 'reconnecting',
        retryAt: Date.now() + 15_000,
        attempt: 1,
        error: 'stream_limited',
      }),
    );
    expect(screen.queryByTestId('shell.connection.reconnecting')).toBeNull();
    expect(screen.getByTestId('shell.connection.limited')).toHaveTextContent(
      'Too many open windows or devices – the live connection waits for a free place (15 s left)',
    );
    expect(screen.getByTestId('shell.connection.announce')).toHaveTextContent(
      'Too many open windows or devices, the live connection waits for a free place',
    );
    act(() => vi.advanceTimersByTime(1000));
    expect(screen.getByTestId('shell.connection.limited')).toHaveTextContent('(14 s left)');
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
      { id: 'first', order: 1, Component: () => <span data-testid="header.first">first</span> },
      { id: 'second', order: 2, Component: () => <span data-testid="header.second">second</span> },
    ];
    const entries = [
      { id: 'home', order: 1, to: '/o/:org', labelKey: 'shell.brand' },
      { id: 'notes', order: 2, to: '/notifications', labelKey: 'shell.settings' },
    ];
    const page = render(
      <AppEnvProvider value={env}>
        <MemoryRouter initialEntries={['/o/o1']}>
          <Header items={items} />
          <Nav entries={entries} />
          <Nav entries={[entries[0]!]} />
        </MemoryRouter>
      </AppEnvProvider>,
    );
    const own = within(page.container);
    expect(own.queryByTestId('header.first')).toBeNull();
    expect(own.queryByTestId('header.second')).toBeNull();
    expect(own.getByTestId('shell.nav')).toBeInTheDocument();
    expect(own.queryByTestId('shell.nav.home')).toBeNull();
    act(() => {
      harness.app.store.update('session', (session) => ({ ...session, phase: 'unlocked', activeOrg: 'o1' }));
    });
    const actions = own.getByTestId('shell.header.items');
    expect(Array.from(actions.children).map((child) => child.getAttribute('data-testid'))).toEqual([
      'header.first',
      'header.second',
      'shell.account',
    ]);
    // the design's topbar: 64 px beside the sidebar from md, the surface with a line below and a 16 px inset; the
    // brand heads the sidebar while signed in, never the header
    expect(own.getByTestId('shell.header')).toHaveClass(
      'row-start-1',
      'flex',
      'h-16',
      'col-start-1',
      'md:col-start-2',
      'border-b',
      'bg-white',
      'px-4',
    );
    expect(within(own.getByTestId('shell.header')).queryByTestId('shell.brand')).toBeNull();
    const brands = own.getAllByTestId('shell.brand');
    expect(brands[0]!.parentElement).toBe(own.getAllByTestId('shell.sidebar')[0]);
    expect(own.getAllByTestId('shell.brand.text')[0]).toHaveClass('font-bold', 'tracking-tight', 'hidden', 'lg:inline');
    expect(own.getByTestId('shell.header.actions')).toHaveClass('flex', 'h-16', 'flex-1', 'gap-2');
    expect(own.getByTestId('shell.header.start')).toHaveClass('mr-auto');
    expect(actions).toHaveClass('h-16', 'gap-2', 'justify-end');
    expect(actions).not.toHaveClass('flex-wrap');
    expect(own.getByTestId('shell.header.notices')).toHaveClass('row-start-2', 'md:col-start-2');
    expect(own.getByTestId('shell.settings')).toHaveAccessibleName('Account and settings');
    expect(own.getByTestId('shell.settings')).toHaveClass('h-11', 'w-11', 'text-gray-600');
    expect(within(own.getByTestId('shell.settings')).getByTestId('shell.icon.account')).toHaveClass('h-5', 'w-5');
    expect(own.getAllByTestId('shell.nav.home')[0]).toHaveAttribute('href', '/o/o1');
    expect(own.getAllByTestId('shell.nav.home')[0]).toHaveAttribute('aria-current', 'page');
    expect(own.getAllByTestId('shell.nav.home')[0]).toHaveClass(
      'rounded',
      'aria-[current=page]:bg-blue-50',
      'aria-[current=page]:text-blue-800',
    );
    expect(own.getAllByTestId('shell.nav.home')[0]).not.toHaveClass('rounded-lg');
    expect(own.getAllByTestId('shell.icon.home')).toHaveLength(2);
    expect(own.queryByTestId('shell.icon.notes')).toBeNull();
  });

  it('keeps one account entry in the header and no navigation links (ADR-765)', async () => {
    const { Header, isAccountPage } = await import('../../src/ui/shell/Header');
    const { AppEnvProvider } = await import('../../src/ui/shell/context');
    const { MemoryRouter } = await import('react-router-dom');
    expect(isAccountPage('/settings')).toBe(true);
    expect(isAccountPage('/settings/preferences')).toBe(true);
    expect(isAccountPage('/settingsx')).toBe(false);
    expect(isAccountPage('/platform/fleet')).toBe(false);
    const harness = await renderApp('/login');
    const env = { app: harness.app, credentials: harness.auth, origin: ORIGIN };
    act(() => {
      harness.app.store.update('session', (session) => ({ ...session, phase: 'unlocked', activeOrg: 'o1' }));
    });
    const at = (path: string) => {
      const view = render(
        <AppEnvProvider value={env}>
          <MemoryRouter initialEntries={[path]}>
            <Header items={[]} />
          </MemoryRouter>
        </AppEnvProvider>,
      );
      return { view, ...within(view.container) };
    };
    const elsewhere = at('/o/o1');
    const account = elsewhere.getByTestId('shell.settings');
    // an icon with its name for screen readers and as a tooltip, opening the account menu of the category "Account"
    expect(account.tagName).toBe('BUTTON');
    expect(account).toHaveAttribute('aria-haspopup', 'menu');
    expect(account).toHaveAttribute('aria-expanded', 'false');
    expect(account).toHaveAccessibleName('Account and settings');
    expect(account).toHaveAttribute('title', 'Account and settings');
    expect(account).not.toHaveAttribute('aria-current');
    expect(account.querySelector('svg')).toHaveAttribute('aria-hidden', 'true');
    // the header holds no navigation link: the platform pages are in the main navigation
    const header = elsewhere.getByTestId('shell.header');
    expect([...header.querySelectorAll('a')].map((link) => link.getAttribute('href'))).toEqual([]);
    elsewhere.view.unmount();
    const settings = at('/settings/connections');
    expect(settings.getByTestId('shell.settings')).toHaveAttribute('aria-current', 'page');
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
