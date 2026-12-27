import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { preparePrivateOrg } from '../../src/core/account/genesis';
import { signIn } from '../../src/core/account/login';
import { register, type Registration } from '../../src/core/account/register';
import { FakeAuthenticator, giveRecoveryCode } from '../core/account/authenticator';
import { HubFailure, ORIGIN, SimHub } from '../core/account/hub';
import { type makeApp, renderApp } from './harness';
import { pushPage } from './push-page';

type Made = Awaited<ReturnType<typeof makeApp>>;

/** A registered user with a private org, signed out again (the hub knows the user; the browser does not). */
async function registeredUser(hub: SimHub, auth: FakeAuthenticator, made: Made, options: { slot: boolean }) {
  const invite = hub.addInvite();
  const registered = await register(made.app.anon, auth, invite);
  // an account with a recovery code (the prf_missing guidance unlocks with it)
  const registration = { ...registered, recoveryCode: await giveRecoveryCode(hub, registered) };
  const login = await signIn({ anon: made.app.anon, credentials: auth, origin: ORIGIN });
  await made.app.begin(login);
  await made.app.unlock(registration.identity);
  if (options.slot) await made.app.uploadPasskeySlot(login, registration.identity);
  const prepared = await preparePrivateOrg({
    userId: registration.userId,
    identity: registration.identity,
    displayName: 'Ada',
    locale: 'en',
    platformInviteId: await hub.idOf(invite),
  });
  await made.app.client.request('POST', '/v1/orgs', { body: prepared.body });
  await made.app.installOrg(prepared);
  await made.app.signOut();
  return { registration, org: prepared.org };
}

async function loginPage(options: { slot?: boolean; prf?: boolean; path?: string } = {}) {
  const hub = new SimHub();
  const auth = new FakeAuthenticator();
  let user: { registration: Registration & { recoveryCode: string }; org: string } | null = null;
  const harness = await renderApp(options.path ?? '/login', { hub, auth }, async (made) => {
    user = await registeredUser(hub, auth, made, { slot: options.slot ?? true });
    auth.prf = options.prf ?? true;
  });
  await screen.findByTestId('login.submit');
  return { ...harness, user: user! };
}

/**
 * Waits until the settings page has finished the loads it starts (recovery code, GitHub, credentials, subscriptions):
 * a load that ends after the test file would set state once its DOM is gone (`window is not defined`).
 */
async function settingsLoaded() {
  await waitFor(
    () => {
      expect(screen.getByTestId('passkeys.recovery')).not.toHaveAttribute('data-status', 'loading');
      for (const id of ['github.loading', 'credentials.loading', 'submanage.loading']) {
        expect(screen.queryByTestId(id)).toBeNull();
      }
    },
    { timeout: 5000 },
  );
}

describe('LoginScreen', () => {
  it('unlocks with PRF and goes to the local next target', async () => {
    const { router, user } = await loginPage({ path: `/login?next=${encodeURIComponent('/settings')}` });
    fireEvent.click(screen.getByTestId('login.submit'));
    await waitFor(() => expect(router.state.location.pathname).toBe('/settings'));
    expect(user.org).toBeTruthy();
    await settingsLoaded();
  });

  it('ignores a foreign next target and starts at the last org', async () => {
    const { router, user } = await loginPage({ path: '/login?next=//evil.example' });
    fireEvent.click(screen.getByTestId('login.submit'));
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${user.org}`));
  });

  it('gives the page it returns to the fragment the login address carried for it', async () => {
    // a search text of a full list (ADR-796): in the fragment of the login address, never in `next`
    const { router } = await loginPage({ path: `/login?next=${encodeURIComponent('/settings?tab=x')}#q=abc` });
    fireEvent.click(screen.getByTestId('login.submit'));
    await waitFor(() => expect(router.state.location.pathname).toBe('/settings'));
    expect(router.state.location.search).toBe('?tab=x');
    expect(router.state.location.hash).toBe('#q=abc');
  });

  it('drops the fragment when the next target is not used', async () => {
    const { router, user } = await loginPage({ path: '/login?next=//evil.example#q=abc' });
    fireEvent.click(screen.getByTestId('login.submit'));
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${user.org}`));
    expect(router.state.location.hash).toBe('');
  });

  it('reports a cancelled gesture and a refused sign-in', async () => {
    const { auth, hub } = await loginPage();
    auth.refuse = 'NotAllowedError';
    fireEvent.click(screen.getByTestId('login.submit'));
    expect(await screen.findByTestId('login.error')).toHaveTextContent('Sign-in was cancelled');
    hub.override.set('POST /v1/passkeys/login/finish', new HubFailure(400, 'credential_invalid'));
    fireEvent.click(screen.getByTestId('login.submit'));
    await waitFor(() => expect(screen.getByTestId('login.error')).not.toHaveTextContent('cancelled'));
  });

  it('reports an unlock that fails after the sign-in', async () => {
    const { hub } = await loginPage();
    hub.override.set('GET /v1/me', new HubFailure(503, 'unavailable'));
    fireEvent.click(screen.getByTestId('login.submit'));
    expect(await screen.findByTestId('login.error')).toHaveTextContent('Service unavailable');
  });

  it('unlocks with the recovery code without PRF and records prf_missing', async () => {
    const { router, user, app } = await loginPage({ prf: false });
    fireEvent.click(screen.getByTestId('login.submit'));
    expect(await screen.findByTestId('prf-missing.explain')).toBeInTheDocument();
    expect(app.store.getState().session.prfMissing).toBe(true);
    fireEvent.change(screen.getByTestId('prf-missing.recovery.input'), { target: { value: 'AAAAA' } });
    fireEvent.click(screen.getByTestId('prf-missing.recovery.submit'));
    expect(await screen.findByTestId('prf-missing.error')).toBeInTheDocument();
    fireEvent.change(screen.getByTestId('prf-missing.recovery.input'), {
      target: { value: user.registration.recoveryCode },
    });
    fireEvent.click(screen.getByTestId('prf-missing.recovery.submit'));
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${user.org}`));
  });

  it('offers the recovery code when the passkey slot does not open', async () => {
    const { hub, user } = await loginPage();
    const bundles = hub.users.get(user.registration.userId)!.bundles;
    for (const slot of bundles.keys()) if (slot.startsWith('passkey:')) bundles.set(slot, bundles.get('recovery')!);
    fireEvent.click(screen.getByTestId('login.submit'));
    expect(await screen.findByTestId('prf-missing.explain')).toBeInTheDocument();
  });

  it('offers the recovery code when the unlocked identity is not the registered one', async () => {
    const { hub, user } = await loginPage();
    const real = hub.me.bind(hub);
    hub.override.set('GET /v1/me', () => ({
      ...real(hub.users.get(user.registration.userId)!),
      identity: { kem_pub: 'A'.repeat(43), sig_pub: 'A'.repeat(43) },
    }));
    fireEvent.click(screen.getByTestId('login.submit'));
    expect(await screen.findByTestId('prf-missing.explain')).toBeInTheDocument();
  });

  it('uploads the missing passkey slot after a recovery-code unlock with PRF', async () => {
    const { router, user, hub } = await loginPage({ slot: false });
    fireEvent.click(screen.getByTestId('login.submit'));
    fireEvent.change(await screen.findByTestId('prf-missing.recovery.input'), {
      target: { value: user.registration.recoveryCode },
    });
    fireEvent.click(screen.getByTestId('prf-missing.recovery.submit'));
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${user.org}`));
    expect(
      [...hub.users.get(user.registration.userId)!.bundles.keys()].some((slot) => slot.startsWith('passkey:')),
    ).toBe(true);
  });

  it('leaving the recovery prompt signs out with push switched off first', async () => {
    const { hub, app } = await loginPage({ slot: false });
    const push = pushPage(hub);
    // the sign-out request reaches the hub some time after push is off (it is signed first); a slow request must not
    // let the test read the sign-out of the set-up (registeredUser) as the one of the prompt
    const request = app.client.request.bind(app.client);
    vi.spyOn(app.client, 'request').mockImplementation(async (method, target, options) => {
      if (`${method} ${target}` === 'POST /v1/session/end') await new Promise((resolve) => setTimeout(resolve, 100));
      return request(method, target, options);
    });
    try {
      fireEvent.click(screen.getByTestId('login.submit'));
      await screen.findByTestId('prf-missing.recovery.input');
      const before = push.lastAt('POST /v1/session/end');
      fireEvent.click(screen.getByTestId('prf-missing.cancel'));
      await waitFor(() => expect(push.lastAt('POST /v1/session/end')).toBeGreaterThan(before));
      expect(push.switchedOff()).toBe(true);
      expect(push.deletedAt()).toBeGreaterThan(before);
      expect(push.deletedAt()).toBeLessThan(push.lastAt('POST /v1/session/end'));
      expect(await screen.findByTestId('login.submit')).toBeEnabled();
    } finally {
      push.restore();
    }
  });

  it('continues when the slot upload fails, and the recovery prompt can be left', async () => {
    const { router, user, hub } = await loginPage({ slot: false });
    fireEvent.click(screen.getByTestId('login.submit'));
    await screen.findByTestId('prf-missing.recovery.input');
    fireEvent.click(screen.getByTestId('prf-missing.cancel'));
    fireEvent.click(await screen.findByTestId('login.submit'));
    fireEvent.change(await screen.findByTestId('prf-missing.recovery.input'), {
      target: { value: user.registration.recoveryCode },
    });
    // the hub refuses every passkey-slot upload
    const bundles = hub.users.get(user.registration.userId)!.bundles;
    const set = bundles.set.bind(bundles);
    bundles.set = (slot: string, value: string) => {
      if (slot.startsWith('passkey:')) throw new HubFailure(503, 'unavailable');
      return set(slot, value);
    };
    fireEvent.click(screen.getByTestId('prf-missing.recovery.submit'));
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${user.org}`));
    expect([...bundles.keys()]).toEqual(['recovery']);
  });

  it('shows the heading and the button only, no sentence that repeats the button: no header link, no switch, no recovery', async () => {
    await loginPage();
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Sign in');
    expect(screen.queryByText('Sign in with your passkey.')).toBeNull();
    expect(screen.getByTestId('login.submit')).toHaveTextContent('Sign in with passkey');
    expect(screen.getByTestId('shell.brand')).toHaveTextContent('Agent');
    // neither in the DOM nor in the accessibility tree
    expect(screen.queryByTestId('shell.signin')).toBeNull();
    expect(screen.queryByRole('checkbox')).toBeNull();
    expect(screen.queryByText(/stays signed in/)).toBeNull();
    expect(screen.queryByTestId('login.recover')).toBeNull();
    expect(screen.queryByRole('link', { name: /recover/i })).toBeNull();
    expect(screen.queryByRole('link', { name: 'Sign in' })).toBeNull();
  });

  it('signs in staying signed in by default (rule E-40), without a choice on the page', async () => {
    const { app, router, user } = await loginPage();
    expect(app.prefs.staySignedIn()).toBe(true);
    fireEvent.click(screen.getByTestId('login.submit'));
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${user.org}`));
    expect(app.prefs.staySignedIn()).toBe(true);
  });

  it('offers account recovery only after a failed sign-in, and hides it on the next attempt', async () => {
    const { auth, router } = await loginPage();
    // pending: the passkey dialog is open, nothing but the waiting button
    let release: (() => void) | null = null;
    const original = auth.get.bind(auth);
    vi.spyOn(auth, 'get').mockImplementationOnce(async (options) => {
      await new Promise<void>((resolve) => {
        release = resolve;
      });
      return original(options);
    });
    auth.refuse = 'NotAllowedError';
    fireEvent.click(screen.getByTestId('login.submit'));
    // the dialog is open once the ceremony reached the authenticator (after the hub's begin)
    await waitFor(() => expect(release).not.toBeNull());
    expect(screen.getByTestId('login.submit')).toBeDisabled();
    expect(screen.getByTestId('login.submit')).toHaveTextContent('Waiting for your passkey');
    expect(screen.queryByTestId('login.recover')).toBeNull();
    expect(screen.queryByTestId('shell.signin')).toBeNull();
    (release as unknown as () => void)();
    // failed: the error with the link "Recover your account", without the old lead-in
    expect(await screen.findByTestId('login.error')).toHaveTextContent('Sign-in was cancelled');
    const link = screen.getByRole('link', { name: 'Recover your account' });
    expect(link).toHaveAttribute('href', '/recover');
    expect(link).toHaveTextContent(/^Recover your account$/);
    expect(screen.queryByTestId('shell.signin')).toBeNull();
    // retry: hidden while it runs; a success leaves the page
    fireEvent.click(screen.getByTestId('login.submit'));
    expect(screen.queryByTestId('login.recover')).toBeNull();
    expect(screen.queryByTestId('login.error')).toBeNull();
    await waitFor(() => expect(router.state.location.pathname).not.toBe('/login'));
    expect(screen.queryByTestId('login.recover')).toBeNull();
  });

  it('offers recovery after a refused sign-in too, and the link leads to /recover by keyboard', async () => {
    const { hub, router } = await loginPage();
    hub.override.set('POST /v1/passkeys/login/finish', new HubFailure(400, 'credential_invalid'));
    fireEvent.click(screen.getByTestId('login.submit'));
    await screen.findByTestId('login.error');
    const link = screen.getByTestId('login.recover');
    link.focus();
    expect(link).toHaveFocus();
    fireEvent.click(link);
    await waitFor(() => expect(router.state.location.pathname).toBe('/recover'));
    expect(await screen.findByTestId('recover.page')).toBeInTheDocument();
    // the header's sign-in link belongs to the other signed-out pages
    expect(screen.getByTestId('shell.signin')).toHaveAttribute('href', '/login');
  });

  it('shows no recovery on a fresh page after a failed attempt', async () => {
    const { auth, router } = await loginPage();
    auth.refuse = 'NotAllowedError';
    fireEvent.click(screen.getByTestId('login.submit'));
    await screen.findByTestId('login.recover');
    await act(async () => {
      await router.navigate('/recover');
    });
    await act(async () => {
      await router.navigate('/login');
    });
    await screen.findByTestId('login.submit');
    expect(screen.queryByTestId('login.recover')).toBeNull();
    expect(screen.queryByTestId('login.error')).toBeNull();
  });

  it('speaks German: "Konto wiederherstellen" without "Passkeys verloren?"', async () => {
    const hub = new SimHub();
    const auth = new FakeAuthenticator();
    await renderApp('/login', { hub, auth, languages: ['de'] }, async (made) => {
      await registeredUser(hub, auth, made, { slot: true });
    });
    await screen.findByTestId('login.submit');
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Anmelden');
    expect(screen.queryByText('Angemeldet bleiben')).toBeNull();
    expect(screen.queryByText(/Dieser Browser bleibt angemeldet/)).toBeNull();
    expect(screen.queryByText(/Passkeys verloren/)).toBeNull();
    expect(screen.queryByRole('link', { name: 'Anmelden' })).toBeNull();
    auth.refuse = 'NotAllowedError';
    fireEvent.click(screen.getByTestId('login.submit'));
    expect(await screen.findByTestId('login.error')).toHaveTextContent('Die Anmeldung wurde abgebrochen');
    expect(screen.getByTestId('login.recover')).toHaveTextContent(/^Konto wiederherstellen$/);
    expect(screen.queryByText(/Passkeys verloren/)).toBeNull();
  });

  it('brings a task link through the sign-in back to the task, which says plainly when it cannot be read', async () => {
    // the link the agent tool gives for a task (`agent_platform.weblinks`): `/o/<org>/t/<task>` on the hub's origin
    const { router, user } = await loginPage();
    const link = `/o/${user.org}/t/0190f000-0000-7000-8000-00000000000a`;
    await act(async () => {
      await router.navigate(link);
    });
    await waitFor(() => expect(router.state.location.pathname).toBe('/login'));
    expect(router.state.location.search).toBe(`?next=${encodeURIComponent(link)}`);
    fireEvent.click(await screen.findByTestId('login.submit'));
    await waitFor(() => expect(router.state.location.pathname).toBe(link));
    // a task the user cannot read: its own page says so (not found and forbidden alike, 06-web.md section 12.6), never
    // a blank page or the start page
    expect(await screen.findByTestId('task.error', {}, { timeout: 5000 })).toHaveTextContent('Not available');
    expect(router.state.location.pathname).toBe(link);
  });

  it('sends an unlocked user on', async () => {
    const harness = await renderApp('/login?next=/settings', {}, async (made) => {
      const hub = made.hub;
      const invite = hub.addInvite();
      const registration = await register(made.app.anon, made.auth, invite);
      await made.app.begin(await signIn({ anon: made.app.anon, credentials: made.auth, origin: ORIGIN }));
      await made.app.unlock(registration.identity);
    });
    await waitFor(() => expect(harness.router.state.location.pathname).toBe('/settings'));
    await settingsLoaded();
  });
});
