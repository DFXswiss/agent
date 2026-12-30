// The settings section "Passkeys and recovery" in jsdom against the simulated hub (06-web.md sections 3.3 and 3.6):
// adding on this device, another passkey answering the confirmation, refusals, a passkey without PRF, removal with a
// failing reload, the dialog closed with Escape, the device key of this browser when IndexedDB refuses, and the
// recovery code: created or renewed with one "Done" (KOR-01, KOR-22).
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { IDBFactory } from 'fake-indexeddb';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { signIn } from '../../src/core/account/login';
import { b64uEncode } from '../../src/core/encoding/b64u';
import { register } from '../../src/core/account/register';
import { parseRecoveryCode, recoveryId } from '../../src/core/crypto/recovery';
import type { DeviceKeys } from '../../src/core/persist/device-key';
import { setIdentity } from '../../src/core/store/slices/me';
import { setLocale } from '../../src/core/store/slices/session';
import { section } from '../../src/ui/settings/sections/passkeys';
import { RecoveryCode } from '../../src/ui/settings/sections/passkeys/RecoveryCode';
import { ThisBrowser } from '../../src/ui/settings/sections/passkeys/ThisBrowser';
import { deviceKeys } from '../../src/ui/prf-missing/device';
import { FakeAuthenticator, giveRecoveryCode } from '../core/account/authenticator';
import { HubFailure, ORIGIN, SimHub } from '../core/account/hub';
import { admitWorld } from '../core/org/admit-world';
import { renderApp } from './harness';
import { mount } from './org-world';
import { pushPage } from './push-page';

const UNAVAILABLE = new HubFailure(503, 'unavailable');

/** A button of "Add passkey", the dialog of the card's tool "Add a passkey" opened first when it is closed. */
function addOn(place: 'this-device' | 'other-device'): HTMLElement {
  if (screen.queryByTestId('passkeys.add.dialog') === null) fireEvent.click(screen.getByTestId('passkeys.add.open'));
  return screen.getByTestId(`passkeys.add.${place}`);
}

/** "Remove" of a passkey's row: the row's menu opened first (the card table's row menu). */
function removeIn(item: Element): Element {
  fireEvent.click(item.querySelector('[data-testid="passkeys.row.more"]')!);
  return item.querySelector('[data-testid="passkeys.remove"]')!;
}

afterEach(() => vi.unstubAllGlobals());

async function settingsPage(options: { factory?: IDBFactory; withCode?: boolean } = {}) {
  if (options.factory) vi.stubGlobal('indexedDB', options.factory);
  const hub = new SimHub();
  const auth = new FakeAuthenticator();
  let userId = '';
  const harness = await renderApp('/settings', { hub, auth }, async (made) => {
    const registration = await register(made.app.anon, auth, hub.addInvite());
    userId = registration.userId;
    if (options.withCode) await giveRecoveryCode(hub, registration);
    await made.app.begin(await signIn({ anon: made.app.anon, credentials: auth, origin: ORIGIN }));
    await made.app.unlock(registration.identity);
  });
  await screen.findByTestId('passkeys.list');
  return { ...harness, userId };
}

describe('passkeys section', () => {
  it('is registered first in the settings', () => {
    expect(section).toMatchObject({ id: 'passkeys', order: 10, titleKey: 'passkeys.title' });
  });

  it('adds a passkey on this device; another passkey answering and refusals are reported', async () => {
    const { hub, auth, userId } = await settingsPage();
    hub.override.set('POST /v1/passkeys/register/begin', new HubFailure(503, 'unavailable'));
    fireEvent.click(addOn('this-device'));
    expect(await screen.findByTestId('passkeys.add.notice')).toHaveTextContent('Service unavailable');
    hub.override.delete('POST /v1/passkeys/register/begin');
    fireEvent.click(addOn('this-device'));
    await waitFor(() => expect(screen.getByTestId('passkeys.add')).toHaveAttribute('data-step', 'confirm'));
    expect(auth.lastCreate!.authenticatorSelection!.authenticatorAttachment).toBeUndefined();
    // the first passkey answers instead of the new one
    auth.use = auth.credentials[0]!;
    fireEvent.click(screen.getByTestId('passkeys.add.confirm'));
    expect(await screen.findByTestId('passkeys.add.notice')).toHaveTextContent('Another passkey answered');
    auth.use = null;
    hub.override.set('POST /v1/passkeys/login/finish', new HubFailure(503, 'unavailable'));
    fireEvent.click(screen.getByTestId('passkeys.add.confirm'));
    await waitFor(() => expect(screen.getByTestId('passkeys.add.notice')).toHaveTextContent('Service unavailable'));
    hub.override.delete('POST /v1/passkeys/login/finish');
    // a passkey without PRF is not accepted: removed again, the PRF message, the session of this browser stays
    auth.prf = false;
    fireEvent.click(screen.getByTestId('passkeys.add.confirm'));
    const message = await screen.findByTestId('prf-required');
    expect(message).toHaveAttribute('data-context', 'add');
    expect(message).toHaveTextContent('The passkey was not added.');
    expect(screen.getByTestId('passkeys.add')).toHaveAttribute('data-step', 'prf_required');
    expect(hub.users.get(userId)!.credentials.size).toBe(1);
    expect(await screen.findAllByTestId('passkeys.item')).toHaveLength(1);
    expect([...hub.users.get(userId)!.bundles.keys()].filter((slot) => slot.startsWith('passkey:'))).toHaveLength(0);
    // another try with a passkey that has PRF; ending the previous session may fail
    fireEvent.click(screen.getByTestId('prf-required.retry'));
    auth.prf = true;
    hub.override.set('POST /v1/session/end', new HubFailure(503, 'unavailable'));
    fireEvent.click(addOn('this-device'));
    fireEvent.click(await screen.findByTestId('passkeys.add.confirm'));
    expect(await screen.findByTestId('passkeys.add.notice')).toHaveTextContent('The passkey was added');
    await waitFor(() => expect(screen.getAllByTestId('passkeys.item')).toHaveLength(2));
  });

  it('says why a passkey was not added: the gesture cancelled, or the authenticator already holds one', async () => {
    const { auth, userId, hub } = await settingsPage();
    auth.refuse = 'NotAllowedError';
    fireEvent.click(addOn('this-device'));
    expect(await screen.findByTestId('passkeys.add.notice')).toHaveTextContent('The passkey ceremony was cancelled');
    // `excludeCredentials` names the passkeys of the account: the browser refuses an authenticator holding one
    auth.refuse = 'InvalidStateError';
    fireEvent.click(addOn('this-device'));
    await waitFor(() =>
      expect(screen.getByTestId('passkeys.add.notice')).toHaveTextContent(
        'This authenticator already holds a passkey of your account',
      ),
    );
    expect(hub.users.get(userId)!.credentials.size).toBe(1);
  });

  it('closes the dialog of "Add a passkey" without adding one', async () => {
    const { hub, userId } = await settingsPage();
    fireEvent.click(screen.getByTestId('passkeys.add.open'));
    expect(screen.getByTestId('passkeys.add.dialog')).toBeVisible();
    fireEvent.click(screen.getByTestId('passkeys.add.close'));
    expect(screen.queryByTestId('passkeys.add.dialog')).toBeNull();
    expect(hub.users.get(userId)!.credentials.size).toBe(1);
    // the tool opens it again
    fireEvent.click(screen.getByTestId('passkeys.add.open'));
    expect(screen.getByTestId('passkeys.add.this-device')).toBeVisible();
  });

  it('asks for a roaming authenticator for a passkey on another device', async () => {
    const { auth } = await settingsPage();
    fireEvent.click(addOn('other-device'));
    await waitFor(() => expect(screen.getByTestId('passkeys.add')).toHaveAttribute('data-step', 'confirm'));
    // the platform then offers its QR code and security keys, not the passkeys of this device
    expect(auth.lastCreate!.authenticatorSelection!.authenticatorAttachment).toBe('cross-platform');
  });

  it('keeps a passkey when its removal is cancelled', async () => {
    const { hub, userId } = await settingsPage();
    fireEvent.click(addOn('this-device'));
    fireEvent.click(await screen.findByTestId('passkeys.add.confirm'));
    await waitFor(() => expect(screen.getAllByTestId('passkeys.item')).toHaveLength(2));
    fireEvent.click(removeIn(screen.getAllByTestId('passkeys.item')[0]!));
    fireEvent.click(await screen.findByTestId('passkeys.remove.cancel'));
    expect(screen.queryByTestId('passkeys.remove.confirm')).toBeNull();
    expect(screen.getAllByTestId('passkeys.item')).toHaveLength(2);
    expect(hub.users.get(userId)!.credentials.size).toBe(2);
  });

  it('keeps the passkeys when a later read fails, says why and reads them again', async () => {
    const { app, hub } = await settingsPage();
    hub.override.set('GET /v1/me/passkeys', UNAVAILABLE);
    await act(async () => void (await app.loadMe()));
    expect(await screen.findByTestId('passkeys.failed')).toHaveTextContent('Service unavailable');
    expect(screen.getAllByTestId('passkeys.item')).toHaveLength(1);
    hub.override.delete('GET /v1/me/passkeys');
    fireEvent.click(screen.getByTestId('passkeys.failed.retry'));
    await waitFor(() => expect(screen.queryByTestId('passkeys.failed')).toBeNull());
    expect(screen.getAllByTestId('passkeys.item')).toHaveLength(1);
  });

  it('names when a passkey was last used for a sign-in', async () => {
    const { app, hub, userId } = await settingsPage();
    const [credential] = [...hub.users.get(userId)!.credentials.keys()];
    const row = {
      credential_id: credential,
      created_at: '2026-11-01T09:30:00.000Z',
      last_used_at: '2026-12-01T09:30:00.000Z',
      prf_seen: true,
    };
    hub.override.set('GET /v1/me/passkeys', () => ({ passkeys: [row], next_before: null, total: 1 }));
    // the list is read again with the profile
    await act(async () => void (await app.loadMe()));
    await waitFor(() =>
      expect(screen.getByTestId('passkeys.item').querySelector('[data-column="used"] [title]')).not.toHaveAttribute(
        'title',
        'Not used for a sign-in yet',
      ),
    );
    const item = screen.getByTestId('passkeys.item');
    // the column "Last used" holds the time, its full sentence is the cell's tooltip
    expect(item.querySelector('[data-column="used"] [title]')).toHaveAttribute(
      'title',
      expect.stringMatching(/^Last used /),
    );
  });

  it('shows ten of more passkeys and leads to the list page, which shows every one of them', async () => {
    const { hub, router } = await settingsPage();
    const rows = Array.from({ length: 12 }, (_, at) => ({
      credential_id: `credential-${at}`,
      // two of them in one minute each
      created_at: new Date(Date.parse('2026-12-01T09:30:00.000Z') - at * 30_000).toISOString(),
      last_used_at: null,
      prf_seen: true,
    }));
    // a row the client cannot read is left out
    let unreadable: string | null = null;
    const served = () =>
      rows.map((row) => (row.credential_id === unreadable ? { ...row, created_at: 'no time' } : row));
    const targetOf = () => hub.log.findLast((call) => call.target.startsWith('/v1/me/passkeys'))!.target;
    hub.override.set('GET /v1/me/passkeys', () => {
      const target = targetOf();
      if (target.includes('sort=oldest')) return { passkeys: served().reverse(), next_before: null, total: 12 };
      return target === '/v1/me/passkeys?limit=10'
        ? { passkeys: served().slice(0, 10), next_before: 'next', total: 12 }
        : { passkeys: served(), next_before: null, total: 12 };
    });
    await act(async () => router.navigate('/settings/passkeys'));
    await waitFor(() => expect(screen.getAllByTestId('passkeys.item')).toHaveLength(12));
    const names = () =>
      screen
        .getAllByTestId('passkeys.item')
        .map((item) => [
          item.getAttribute('data-credential'),
          within(item).getByTestId('passkeys.item.name.text').textContent,
        ]);
    const named = names();
    // each is named by the stored time of its creation, to the second and with the UTC offset
    expect(named[0]![1]).toMatch(/^Passkey, created .*\d{2}:30:00 GMT(\+0)?$/);
    expect(named[1]![1]).toMatch(/^Passkey, created .*\d{2}:29:30 GMT(\+0)?$/);
    expect(new Set(named.map(([, name]) => name)).size).toBe(12);
    // on a phone, where the row names no column, each of the two times names itself
    const row = within(screen.getAllByTestId('passkeys.item')[0]!);
    for (const label of ['Last used', 'Created']) expect(row.getByText(label)).toHaveClass('md:hidden');
    // the hub turns the list round, and a row left out moves no name, in either order
    unreadable = 'credential-3';
    const left = named.filter(([credential]) => credential !== unreadable);
    fireEvent.change(screen.getByTestId('passkeys.all.sort'), { target: { value: 'oldest' } });
    await waitFor(() => expect(names()).toEqual([...left].reverse()));
    expect(targetOf()).toBe('/v1/me/passkeys?sort=oldest&limit=100');
    fireEvent.change(screen.getByTestId('passkeys.all.sort'), { target: { value: 'newest' } });
    await waitFor(() => expect(names()).toEqual(left));
    // the menu and the dialog of the removal name the passkey of the row, here one behind the row left out
    const item = screen.getAllByTestId('passkeys.item')[4]!;
    const [credential, name] = left[4]!;
    expect(item).toHaveAttribute('data-credential', credential);
    expect(within(item).getByTestId('passkeys.row.more')).toHaveAccessibleName(expect.stringContaining(name!));
    fireEvent.click(removeIn(item));
    expect(await screen.findByTestId('passkeys.remove.name')).toHaveTextContent(name!);
    fireEvent.click(screen.getByTestId('passkeys.remove.cancel'));
    unreadable = null;
    fireEvent.click(screen.getByTestId('passkeys.all.back'));
    const link = await screen.findByTestId('passkeys.first.show-all');
    expect(link).toHaveAttribute('href', '/settings/passkeys');
    expect(link).toHaveAttribute('data-total', '12');
    // the short list names them the same way
    expect(names()).toEqual(named.slice(0, 10));
  });

  it('names the total of the hub, also above the bound of the searched lists', async () => {
    const { hub, router } = await settingsPage();
    const passkeys = Array.from({ length: 10 }, (_, at) => ({
      credential_id: `credential-${at}`,
      created_at: new Date(Date.parse('2026-12-01T09:30:00.000Z') - at * 60_000).toISOString(),
      last_used_at: null,
      prf_seen: true,
    }));
    hub.override.set('GET /v1/me/passkeys', () => ({ passkeys, next_before: 'next', total: 10_001 }));
    await act(async () => router.navigate('/settings/passkeys'));
    expect(await screen.findByTestId('passkeys.all.count')).toHaveTextContent(/^10,001 entries$/);
    fireEvent.click(screen.getByTestId('passkeys.all.back'));
    const link = await screen.findByTestId('passkeys.first.show-all');
    expect(link).toHaveTextContent(/^Show all 10,001$/);
    expect(link).toHaveAttribute('data-total', '10001');
  });

  it.each<['en' | 'de', string, string]>([
    ['en', 'Passkey, created 10/25/2026 02:30:00', 'ID: '],
    ['de', 'Passkey, erstellt 25.10.2026 02:30:00', 'Kennung: '],
  ])('tells passkeys of one local time and of one second apart, also in the removal (%s)', async (language, at, id) => {
    const original = Intl.DateTimeFormat.prototype.resolvedOptions;
    const zone = vi.spyOn(Intl.DateTimeFormat.prototype, 'resolvedOptions').mockImplementation(function (
      this: Intl.DateTimeFormat,
    ) {
      return { ...original.call(this), timeZone: 'Europe/Zurich' };
    });
    const writeText = vi.fn(async () => undefined);
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
    try {
      const { app, hub, router } = await settingsPage();
      act(() => setLocale(app.store, language));
      // the clock is set back between the first two, and the last two are of one second
      const passkeys = [
        ['credential-a', '2026-10-25T00:30:00.000Z', 'GMT+2'],
        ['credential-b', '2026-10-25T01:30:00.100Z', 'GMT+1'],
        ['credential-c', '2026-10-25T01:30:00.900Z', 'GMT+1'],
      ] as const;
      hub.override.set('GET /v1/me/passkeys', () => ({
        passkeys: passkeys.map(([credential_id, created_at]) => ({
          credential_id,
          created_at,
          last_used_at: null,
          prf_seen: true,
        })),
        next_before: null,
        total: 3,
      }));
      await act(async () => router.navigate('/settings/passkeys'));
      await waitFor(() => expect(screen.getAllByTestId('passkeys.item')).toHaveLength(3));
      for (const [index, [credential, , offset]] of passkeys.entries()) {
        const item = screen.getAllByTestId('passkeys.item')[index]!;
        const name = `${at} ${offset}`;
        const control = expect.stringContaining(`${name} · ${id}${credential}`);
        expect(within(item).getByTestId('passkeys.item.name.text').textContent).toBe(name);
        expect(within(item).getByTestId('passkeys.row.more')).toHaveAccessibleName(control);
        // the ID is not on the page, only behind the copy control
        expect(item).not.toHaveTextContent(credential);
        const copy = within(item).getByTestId('calm.copy-id');
        expect(copy).toHaveAccessibleName(control);
        fireEvent.click(copy);
        await waitFor(() => expect(writeText).toHaveBeenLastCalledWith(credential));
        // the dialog says the same of the chosen passkey
        fireEvent.click(removeIn(item));
        const dialog = await screen.findByTestId('passkeys.remove-dialog');
        expect(within(dialog).getByTestId('passkeys.remove.name.text').textContent).toBe(name);
        expect(dialog).not.toHaveTextContent(credential);
        const copyChosen = within(dialog).getByTestId('calm.copy-id');
        expect(copyChosen).toHaveAccessibleName(control);
        writeText.mockClear();
        fireEvent.click(copyChosen);
        await waitFor(() => expect(writeText).toHaveBeenLastCalledWith(credential));
        fireEvent.click(screen.getByTestId('passkeys.remove.cancel'));
      }
      // the confirmed removal sends the credential of the chosen row, here one of the two of one second
      hub.override.set('DELETE /v1/passkeys/credential-c', () => null);
      fireEvent.click(removeIn(screen.getAllByTestId('passkeys.item')[2]!));
      fireEvent.click(await screen.findByTestId('passkeys.remove.confirm'));
      await screen.findByTestId('passkeys.notice');
      expect(hub.log.filter((call) => call.method === 'DELETE').map((call) => call.target)).toEqual([
        '/v1/passkeys/credential-c',
      ]);
    } finally {
      zone.mockRestore();
      Reflect.deleteProperty(navigator, 'clipboard');
    }
  });

  it('says on the list page that the passkeys do not load, and reads them again', async () => {
    const { hub, router } = await settingsPage();
    hub.override.set('GET /v1/me/passkeys', UNAVAILABLE);
    await act(async () => router.navigate('/settings/passkeys'));
    expect(await screen.findByTestId('passkeys.failed')).toHaveTextContent('Service unavailable');
    expect(screen.getByTestId('passkeys.all.intro')).toContainElement(screen.getByTestId('passkeys.failed'));
    // nothing is read: neither a row nor a word that it is still loading
    expect(screen.queryByTestId('passkeys.item')).toBeNull();
    expect(screen.queryByTestId('passkeys.loading')).toBeNull();
    hub.override.delete('GET /v1/me/passkeys');
    fireEvent.click(screen.getByTestId('passkeys.failed.retry'));
    expect(await screen.findAllByTestId('passkeys.item')).toHaveLength(1);
    expect(screen.queryByTestId('passkeys.failed')).toBeNull();
  });

  it('says so when a refused passkey cannot be removed from the account', async () => {
    const { hub, auth, userId } = await settingsPage();
    auth.prf = false;
    fireEvent.click(addOn('this-device'));
    await waitFor(() => expect(screen.getByTestId('passkeys.add')).toHaveAttribute('data-step', 'confirm'));
    const id = b64uEncode(auth.credentials.at(-1)!.id);
    hub.override.set(`DELETE /v1/passkeys/${id}`, new HubFailure(503, 'unavailable'));
    fireEvent.click(screen.getByTestId('passkeys.add.confirm'));
    expect(await screen.findByTestId('prf-required.not-removed')).toHaveTextContent('could not be removed');
    expect(hub.users.get(userId)!.credentials.has(id)).toBe(true);
  });

  it('removing the passkey of this session switches push off first, then signs out', async () => {
    const { hub, router } = await settingsPage();
    const push = pushPage(hub);
    try {
      fireEvent.click(addOn('this-device'));
      fireEvent.click(await screen.findByTestId('passkeys.add.confirm'));
      await waitFor(() => expect(screen.getAllByTestId('passkeys.item')).toHaveLength(2));
      const current = screen
        .getAllByTestId('passkeys.item')
        .find((item) => item.textContent!.includes('this sign-in'))!;
      fireEvent.click(removeIn(current));
      fireEvent.click(await screen.findByTestId('passkeys.remove.confirm'));
      await waitFor(() => expect(router.state.location.pathname).toBe('/login'));
      expect(push.switchedOff()).toBe(true);
      expect(push.deletedAt()).toBeGreaterThan(-1);
      expect(push.deletedAt()).toBeLessThan(
        push.lastAt(`DELETE /v1/passkeys/${current.getAttribute('data-credential')}`),
      );
    } finally {
      push.restore();
    }
  });

  it('closes the removal dialog with Escape and reports a refused removal even when the reload fails', async () => {
    const { hub, auth, app } = await settingsPage();
    fireEvent.click(addOn('this-device'));
    fireEvent.click(await screen.findByTestId('passkeys.add.confirm'));
    await waitFor(() => expect(screen.getAllByTestId('passkeys.item')).toHaveLength(2));
    const other = screen.getAllByTestId('passkeys.item').find((item) => !item.textContent!.includes('this sign-in'))!;
    fireEvent.click(removeIn(other));
    fireEvent.keyDown(await screen.findByTestId('passkeys.remove-dialog'), { key: 'Escape' });
    expect(screen.queryByTestId('passkeys.remove-dialog')).toBeNull();
    const id = other.getAttribute('data-credential')!;
    hub.override.set(`DELETE /v1/passkeys/${id}`, new HubFailure(503, 'unavailable'));
    hub.override.set('GET /v1/me', new HubFailure(503, 'unavailable'));
    fireEvent.click(removeIn(other));
    fireEvent.click(await screen.findByTestId('passkeys.remove.confirm'));
    expect(await screen.findByTestId('passkeys.notice')).toHaveTextContent('Service unavailable');
    // a removal whose reload fails keeps the screen
    hub.override.delete(`DELETE /v1/passkeys/${id}`);
    fireEvent.click(removeIn(other));
    fireEvent.click(await screen.findByTestId('passkeys.remove.confirm'));
    await waitFor(() => expect(screen.getByTestId('passkeys.notice')).toHaveTextContent('The passkey was removed.'));
    expect(app.store.getState().session.phase).toBe('unlocked');
    expect(auth.credentials).toHaveLength(2);
  });

  it('shows the browser state when IndexedDB is missing or refuses', async () => {
    await settingsPage();
    expect(await screen.findByTestId('passkeys.browser.failed')).toBeInTheDocument();
  });

  it('reports a device key that cannot be stored or forgotten', async () => {
    const factory = new IDBFactory();
    const { userId } = await settingsPage({ factory });
    fireEvent.click(await screen.findByTestId('passkeys.browser.remember'));
    expect(await screen.findByTestId('passkeys.browser.remembered')).toBeInTheDocument();
    // the database goes away under the open screen
    (await deviceKeys(factory)).close();
    fireEvent.click(screen.getByTestId('passkeys.browser.forget'));
    expect(await screen.findByTestId('passkeys.browser.failed')).toBeInTheDocument();
    expect(userId).toBeTruthy();
  });

  it('"Stay signed in on this browser" also turns a choice "off" kept from before on again', async () => {
    const factory = new IDBFactory();
    const { app } = await settingsPage({ factory });
    app.prefs.setStaySignedIn(false);
    fireEvent.click(await screen.findByTestId('passkeys.browser.remember'));
    expect(await screen.findByTestId('passkeys.browser.remembered')).toBeInTheDocument();
    expect(app.prefs.staySignedIn()).toBe(true);
  });

  it('reports a device key that cannot be stored', async () => {
    const factory = new IDBFactory();
    await settingsPage({ factory });
    await screen.findByTestId('passkeys.browser.none');
    (await deviceKeys(factory)).close();
    fireEvent.click(screen.getByTestId('passkeys.browser.remember'));
    expect(await screen.findByTestId('passkeys.browser.failed')).toBeInTheDocument();
  });
});

describe('the recovery code in the settings (KOR-01, KOR-22)', () => {
  it('says quietly that none exists, creates one with one "Done" and a passkey gesture', async () => {
    const { hub, auth, userId } = await settingsPage();
    const user = hub.users.get(userId)!;
    const before = user.recoveryId;
    await waitFor(() => expect(screen.getByTestId('passkeys.recovery')).toHaveAttribute('data-status', 'none'));
    expect(screen.getByTestId('passkeys.recovery.none')).toHaveTextContent('You have no recovery code yet.');
    expect(screen.queryByTestId('shell.recovery-banner')).toBeNull();
    fireEvent.click(screen.getByTestId('passkeys.recovery.create'));
    const shown = (await screen.findByTestId('recovery-code.code')).textContent!.trim();
    expect(shown).toMatch(/^[A-Z2-7]{5}(-[A-Z2-7]{5}){3}-[A-Z2-7]{6}$/);
    // nothing to retype, one button
    // the page "Account and security" has no text field (the personal rules are on "Preferences", ADR-642), never one
    // of the code
    expect(screen.queryAllByRole('textbox')).toEqual([]);
    expect(screen.getByTestId('recovery-code.continue')).toHaveTextContent('Done');
    expect(screen.getByTestId('recovery-code.explain')).not.toHaveTextContent('current code');
    // a cancelled gesture keeps the code and changes nothing
    auth.refuse = 'NotAllowedError';
    fireEvent.click(screen.getByTestId('recovery-code.continue'));
    expect(await screen.findByTestId('passkeys.recovery.notice')).toHaveTextContent('cancelled');
    expect(user.recoveryId).toBe(before);
    expect(screen.getByTestId('recovery-code.code')).toHaveTextContent(shown);
    // a refusal of the hub is reported
    hub.override.set('PUT /v1/me/bundles/recovery', new HubFailure(503, 'unavailable'));
    fireEvent.click(screen.getByTestId('recovery-code.continue'));
    await waitFor(() =>
      expect(screen.getByTestId('passkeys.recovery.notice')).toHaveTextContent('Service unavailable'),
    );
    hub.override.delete('PUT /v1/me/bundles/recovery');
    fireEvent.click(screen.getByTestId('recovery-code.continue'));
    expect(await screen.findByTestId('passkeys.recovery.done')).toHaveTextContent('Your recovery code is saved.');
    expect(screen.getByTestId('passkeys.recovery')).toHaveAttribute('data-step', 'idle');
    expect(screen.getByTestId('passkeys.recovery')).toHaveAttribute('data-status', 'set');
    expect(screen.queryByTestId('passkeys.recovery.none')).toBeNull();
    expect(screen.getByTestId('passkeys.recovery.create')).toHaveTextContent('Create a new recovery code');
    // the shown code is the one the hub now knows
    expect(user.recoveryId).toBe(await recoveryId(parseRecoveryCode(shown)));
  });

  it('renews an existing code; the old one stays valid until the new one is saved', async () => {
    const { hub, userId } = await settingsPage({ withCode: true });
    await waitFor(() => expect(screen.getByTestId('passkeys.recovery')).toHaveAttribute('data-status', 'set'));
    expect(screen.queryByTestId('passkeys.recovery.none')).toBeNull();
    fireEvent.click(screen.getByTestId('passkeys.recovery.create'));
    await screen.findByTestId('recovery-code.code');
    expect(screen.getByTestId('recovery-code.explain')).toHaveTextContent('Until then your current code stays valid.');
    fireEvent.click(screen.getByTestId('recovery-code.continue'));
    expect(await screen.findByTestId('passkeys.recovery.done')).toHaveTextContent('The old one no longer works.');
    expect(hub.users.get(userId)!.recoveryId).toBeTruthy();
  });

  it('shows no hint when the slot cannot be read, and can be cancelled before anything is sent', async () => {
    const hub = new SimHub();
    hub.override.set('GET /v1/me/bundles/recovery', new HubFailure(503, 'unavailable'));
    const auth = new FakeAuthenticator();
    await renderApp('/settings', { hub, auth }, async (made) => {
      const registration = await register(made.app.anon, auth, hub.addInvite());
      await made.app.begin(await signIn({ anon: made.app.anon, credentials: auth, origin: ORIGIN }));
      await made.app.unlock(registration.identity);
    });
    await waitFor(() => expect(screen.getByTestId('passkeys.recovery')).toHaveAttribute('data-status', 'unknown'));
    expect(screen.queryByTestId('passkeys.recovery.none')).toBeNull();
    // a code not known to exist is never called "current"
    expect(screen.getByTestId('passkeys.recovery.create')).toHaveTextContent('Create recovery code');
    fireEvent.click(screen.getByTestId('passkeys.recovery.create'));
    await screen.findByTestId('recovery-code.code');
    expect(screen.getByTestId('recovery-code.explain')).not.toHaveTextContent('current code');
    fireEvent.click(screen.getByTestId('passkeys.recovery.cancel'));
    expect(screen.getByTestId('passkeys.recovery')).toHaveAttribute('data-step', 'idle');
    expect(hub.log.some((entry) => entry.target === '/v1/me/recovery/begin')).toBe(false);
  });

  it('sets nothing when the slot is answered or refused after the page was left', async () => {
    // the order of a test that ends before the hub answers: the section is gone, then the answer comes (#565 left it
    // setting its state then, which failed once the test environment was torn down)
    for (const late of [async () => ({ bundle_ct: 'A'.repeat(43) }), async () => Promise.reject(UNAVAILABLE)]) {
      const hub = new SimHub();
      const auth = new FakeAuthenticator();
      let answer: () => void = () => undefined;
      let asked = 0;
      hub.override.set('GET /v1/me/bundles/recovery', async () => {
        asked += 1;
        await new Promise<void>((resolve) => (answer = resolve));
        return late();
      });
      const { view } = await renderApp('/settings', { hub, auth }, async (made) => {
        const registration = await register(made.app.anon, auth, hub.addInvite());
        await made.app.begin(await signIn({ anon: made.app.anon, credentials: auth, origin: ORIGIN }));
        await made.app.unlock(registration.identity);
      });
      await waitFor(() => expect(asked).toBe(1));
      expect(screen.getByTestId('passkeys.recovery')).toHaveAttribute('data-status', 'loading');
      view.unmount();
      await act(async () => answer());
      expect(screen.queryByTestId('passkeys.recovery')).toBeNull();
    }
  });
});

describe('the settings page after it and its window are gone', () => {
  it('sets no state when the hub answers or fails after the test environment was torn down', async () => {
    // The order of a test file that ends before the hub answers, as on a loaded CI runner: the page is unmounted, the
    // environment is torn down (no window), then the answers come. A state update then reads `window.event` in React
    // and fails with "window is not defined" outside of every test (#763: RecoveryCode.tsx, SecurityActivity.tsx).
    const subtle = globalThis.crypto.subtle;
    const tick = globalThis.setTimeout;
    for (const fails of [false, true]) {
      const hub = new SimHub();
      const auth = new FakeAuthenticator();
      let open: () => void = () => undefined;
      const gate = new Promise<void>((resolve) => (open = resolve));
      const held: string[] = [];
      // requests and key operations still running: the page has had its answers when both are 0
      let running = 0;
      const counted = async <T,>(work: () => Promise<T>): Promise<T> => {
        running += 1;
        try {
          return await work();
        } finally {
          running -= 1;
        }
      };
      const { view } = await renderApp('/settings', { hub, auth }, async (made) => {
        const registration = await register(made.app.anon, auth, hub.addInvite());
        await giveRecoveryCode(hub, registration);
        await made.app.begin(await signIn({ anon: made.app.anon, credentials: auth, origin: ORIGIN }));
        await made.app.unlock(registration.identity);
        hub.override.set('GET /v1/me/audit', () => ({ rows: [], next_before: null }));
        // from here every answer of the hub waits for the gate (each request settles the hub's invitations first),
        // and fails like a lost connection in the second round
        const settle = hub.settle.bind(hub);
        hub.settle = async () => {
          held.push(`${hub.log.at(-1)!.method} ${hub.log.at(-1)!.target}`);
          await gate;
          if (fails) throw new TypeError('Failed to fetch');
          return settle();
        };
        const request = made.app.client.request.bind(made.app.client);
        vi.spyOn(made.app.client, 'request').mockImplementation((...args) => counted(() => request(...args)));
      });
      for (const name of ['importKey', 'deriveBits', 'digest', 'sign', 'verify', 'decrypt'] as const) {
        const real = (subtle[name] as (...args: unknown[]) => Promise<unknown>).bind(subtle);
        vi.spyOn(subtle, name).mockImplementation(((...args: unknown[]) => counted(() => real(...args))) as never);
      }
      // the loads of the recovery-code section and of the security activity are waiting for their answers
      await waitFor(() =>
        expect(held).toEqual(expect.arrayContaining(['GET /v1/me/bundles/recovery', 'GET /v1/me/audit?limit=10'])),
      );
      expect(screen.getByTestId('passkeys.recovery')).toHaveAttribute('data-status', 'loading');
      view.unmount();
      const thrown: unknown[] = [];
      const record = (reason: unknown) => thrown.push(reason);
      process.on('unhandledRejection', record);
      vi.stubGlobal('window', undefined);
      try {
        open();
        // every answer was read and checked (requests, then key operations such as the recovery slot's check), then
        // one more turn for what the page would do with it
        await vi.waitFor(async () => {
          await new Promise((resolve) => tick(resolve, 0));
          expect(running).toBe(0);
        });
        await new Promise((resolve) => tick(resolve, 0));
      } finally {
        vi.unstubAllGlobals();
        process.off('unhandledRejection', record);
        vi.restoreAllMocks();
      }
      expect(thrown).toEqual([]);
    }
  });
});

describe('the sections of the passkeys page after they are gone', () => {
  it('this browser: an entry read or refused after the section was left sets nothing', async () => {
    const { w } = await admitWorld({ as: 'ada' });
    const entry = { info: async () => null, forget: async () => undefined } as unknown as DeviceKeys;
    for (const late of [async () => entry, async () => Promise.reject(new Error('blocked'))]) {
      let answer: () => void = () => undefined;
      let asked = 0;
      const keys = async () => {
        asked += 1;
        await new Promise<void>((resolve) => (answer = resolve));
        return late();
      };
      const { router } = mount(w, [{ path: '/s', element: <ThisBrowser keys={keys} /> }], '/s');
      await waitFor(() => expect(asked).toBe(1));
      expect(screen.getByTestId('passkeys.browser')).toHaveAttribute('data-state', 'loading');
      await act(async () => router.navigate('/elsewhere'));
      expect(screen.getByTestId('elsewhere')).toBeInTheDocument();
      await act(async () => answer());
      expect(screen.queryByTestId('passkeys.browser')).toBeNull();
      cleanup();
    }
  });
});

describe('the recovery code without an unlocked identity', () => {
  it('reads no slot and offers no code while the identity is locked', async () => {
    const { w } = await admitWorld({ as: 'ada' });
    act(() => setIdentity(w.store, null));
    const recoveryBundle = vi.fn(async () => 'bundle');
    mount(w, [{ path: '/s', element: <RecoveryCode /> }], '/s', { recoveryBundle });
    await act(async () => new Promise((resolve) => setTimeout(resolve, 20)));
    expect(screen.getByTestId('passkeys.recovery')).toHaveAttribute('data-status', 'loading');
    expect(screen.getByTestId('passkeys.recovery.create')).toBeDisabled();
    expect(recoveryBundle).not.toHaveBeenCalled();
  });
});
