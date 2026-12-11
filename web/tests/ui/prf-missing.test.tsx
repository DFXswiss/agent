// `prf_missing` in jsdom (06-web.md section 3.3): the device key unlocks the sign-in and gives a PRF-capable passkey its
// missing slot (also when the upload is refused), a device entry that does not open is forgotten and the guidance is
// shown (accounts that exist already: a new account needs PRF, KOR-22).
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { IDBFactory } from 'fake-indexeddb';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { preparePrivateOrg } from '../../src/core/account/genesis';
import { signIn } from '../../src/core/account/login';
import { register, type Registration } from '../../src/core/account/register';
import { b64uEncode } from '../../src/core/encoding/b64u';
import { committed } from '../../src/core/persist';
import { DeviceKeys, openDeviceDatabase } from '../../src/core/persist/device-key';
import { deviceKeys } from '../../src/ui/prf-missing/device';
import { FakeAuthenticator, giveRecoveryCode } from '../core/account/authenticator';
import { HubFailure, ORIGIN, SimHub } from '../core/account/hub';
import { type makeApp, renderApp } from './harness';

type Made = Awaited<ReturnType<typeof makeApp>>;

afterEach(() => vi.unstubAllGlobals());

/** A user with a private org, signed out again; this browser remembered (device key) if `factory` is given. */
async function registeredUser(made: Made, factory: IDBFactory | null) {
  const invite = made.hub.addInvite();
  const registration = await register(made.app.anon, made.auth, invite);
  await made.app.begin(await signIn({ anon: made.app.anon, credentials: made.auth, origin: ORIGIN }));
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
  await made.app.signOut();
  if (factory !== null) await (await DeviceKeys.open(factory)).remember(registration.userId, registration.identity);
  return { registration, org: prepared.org };
}

async function loginPage(factory: IDBFactory | null) {
  if (factory !== null) vi.stubGlobal('indexedDB', factory);
  const hub = new SimHub();
  const auth = new FakeAuthenticator();
  let user: { registration: Registration; org: string } | null = null;
  const harness = await renderApp('/login', { hub, auth }, async (made) => {
    user = await registeredUser(made, factory);
  });
  await screen.findByTestId('login.submit');
  return { ...harness, user: user! };
}

describe('device key on sign-in', () => {
  it('unlocks without the recovery code and uploads the missing passkey slot', async () => {
    const { router, user, hub } = await loginPage(new IDBFactory());
    fireEvent.click(screen.getByTestId('login.submit'));
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${user.org}`));
    expect(screen.queryByTestId('prf-missing.page')).toBeNull();
    const bundles = hub.users.get(user.registration.userId)!.bundles;
    expect([...bundles.keys()].some((slot) => slot.startsWith('passkey:'))).toBe(true);
  });

  it('keeps the unlock when the slot upload is refused', async () => {
    const { router, user, hub, auth } = await loginPage(new IDBFactory());
    hub.override.set(`PUT /v1/me/bundles/passkey:${b64uEncode(auth.credentials[0]!.id)}`, new HubFailure(503, 'x'));
    fireEvent.click(screen.getByTestId('login.submit'));
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${user.org}`));
    expect([...hub.users.get(user.registration.userId)!.bundles.keys()]).toEqual(['recovery']);
  });

  it('forgets a device entry that does not open and shows the guidance', async () => {
    const factory = new IDBFactory();
    const { user } = await loginPage(factory);
    const db = await openDeviceDatabase(factory);
    const transaction = db.transaction('keys', 'readwrite');
    const store = transaction.objectStore('keys');
    const entry = await new Promise<Record<string, unknown>>((resolve) => {
      const request = store.get(user.registration.userId);
      request.onsuccess = () => resolve(request.result as Record<string, unknown>);
    });
    store.put({ ...entry, bundle: b64uEncode(new Uint8Array(48)) }, user.registration.userId);
    await committed(transaction);
    db.close();
    fireEvent.click(screen.getByTestId('login.submit'));
    expect(await screen.findByTestId('prf-missing.explain')).toBeInTheDocument();
    await waitFor(async () => expect(await (await DeviceKeys.open(factory)).info(user.registration.userId)).toBeNull());
  });
});

describe('recovery code on sign-in', () => {
  it('unlocks a passkey without PRF with the recovery code and remembers this browser when asked', async () => {
    const factory = new IDBFactory();
    vi.stubGlobal('indexedDB', factory);
    const hub = new SimHub();
    const auth = new FakeAuthenticator();
    let user: { registration: Registration; org: string } | null = null;
    let code = '';
    const { router } = await renderApp('/login', { hub, auth }, async (made) => {
      user = await registeredUser(made, null);
      code = await giveRecoveryCode(hub, user.registration);
    });
    const { registration, org } = user!;
    // the passkey answers without PRF and this browser holds no device key: only the recovery code unlocks
    auth.prf = false;
    fireEvent.click(await screen.findByTestId('login.submit'));
    fireEvent.change(await screen.findByTestId('prf-missing.recovery.input'), { target: { value: code } });
    fireEvent.click(screen.getByTestId('prf-missing.remember'));
    fireEvent.click(screen.getByTestId('prf-missing.recovery.submit'));
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${org}`));
    // the next sign-in here needs no code: the device key holds the identity
    expect(await (await DeviceKeys.open(factory)).info(registration.userId)).not.toBeNull();
  });

  it('names a passkey with PRF output but without slot as not confirmed; the unlock confirms it', async () => {
    const hub = new SimHub();
    const auth = new FakeAuthenticator();
    let user: { registration: Registration; org: string } | null = null;
    let code = '';
    const { router } = await renderApp('/login', { hub, auth }, async (made) => {
      user = await registeredUser(made, null);
      code = await giveRecoveryCode(hub, user.registration);
    });
    const { registration, org } = user!;
    const slot = `passkey:${b64uEncode(auth.credentials[0]!.id)}`;
    expect(hub.users.get(registration.userId)!.bundles.has(slot)).toBe(false);
    fireEvent.click(await screen.findByTestId('login.submit'));
    expect(await screen.findByTestId('prf-missing.unconfirmed')).toHaveTextContent(
      'It can open your data, but it was not confirmed after it was added.',
    );
    fireEvent.change(screen.getByTestId('prf-missing.recovery.input'), { target: { value: code } });
    fireEvent.click(screen.getByTestId('prf-missing.recovery.submit'));
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${org}`));
    expect(hub.users.get(registration.userId)!.bundles.has(slot)).toBe(true);
  });

  it('does not call a passkey without PRF output unconfirmed', async () => {
    const hub = new SimHub();
    const auth = new FakeAuthenticator();
    await renderApp('/login', { hub, auth }, async (made) => {
      await registeredUser(made, null);
    });
    auth.prf = false;
    fireEvent.click(await screen.findByTestId('login.submit'));
    expect(await screen.findByTestId('prf-missing.explain')).toBeInTheDocument();
    expect(screen.queryByTestId('prf-missing.unconfirmed')).toBeNull();
  });
});

describe('device key that cannot be read', () => {
  it('shows the guidance when the device-key database is gone', async () => {
    const factory = new IDBFactory();
    await loginPage(factory);
    // the page's device keys are open; the database goes away under them
    (await deviceKeys(factory)).close();
    fireEvent.click(screen.getByTestId('login.submit'));
    expect(await screen.findByTestId('prf-missing.explain')).toBeInTheDocument();
  });
});
