import { IDBFactory } from 'fake-indexeddb';
import { describe, expect, it, vi } from 'vitest';
import { preparePrivateOrg } from '../../../src/core/account/genesis';
import { passkeyBundle, signIn, slotOf, unlockWithRecoveryCode } from '../../../src/core/account/login';
import { Prefs, type PrefStorage } from '../../../src/core/account/prefs';
import { register } from '../../../src/core/account/register';
import { AppSession, exclusiveOf, meOrgs, RENEW_EVERY_MS, settingsLocale } from '../../../src/core/account/session';
import { Identity } from '../../../src/core/crypto/keys';
import { JobRunner } from '../../../src/core/jobs';
import type { LiveConnection, LiveWiring } from '../../../src/core/net/live';
import type { LiveShare } from '../../../src/core/net/shared';
import { Persist } from '../../../src/core/persist';
import { DeviceKeys } from '../../../src/core/persist/device-key';
import { createStore } from '../../../src/core/store';
import { setProfile, setSession } from '../../../src/core/store/slices/me';
import { setActiveOrg, setLiveOrg, setLocale, setPhase, setPrfMissing } from '../../../src/core/store/slices/session';
import { FakeAuthenticator, giveRecoveryCode } from './authenticator';
import { CONFIG, HubFailure, ORIGIN, RENEW_MS, SimHub, T0 } from './hub';

class MemoryStorage implements PrefStorage {
  readonly items = new Map<string, string>();
  getItem(key: string) {
    return this.items.get(key) ?? null;
  }
  setItem(key: string, value: string) {
    this.items.set(key, value);
  }
  removeItem(key: string) {
    this.items.delete(key);
  }
}

async function setup(
  options: {
    now?: () => number;
    live?: (wiring: LiveWiring) => Promise<LiveConnection>;
    share?: LiveShare;
  } = {},
) {
  const hub = new SimHub();
  const auth = new FakeAuthenticator();
  const store = createStore();
  const persist = await Persist.open(new IDBFactory());
  const storage = new MemoryStorage();
  const app = new AppSession({
    store,
    fetch: hub.fetch,
    config: CONFIG,
    rootKey: CONFIG.platform_root_key,
    persist,
    prefs: new Prefs(storage),
    now: options.now ?? (() => T0),
    ...(options.live && { live: options.live }),
    ...(options.share && { share: options.share }),
  });
  return { hub, auth, store, persist, storage, app };
}

/** Registration, sign-in and the private org through the real flows. */
async function onboarded(context: Awaited<ReturnType<typeof setup>>) {
  const { hub, auth, app } = context;
  const invite = hub.addInvite();
  const registration = await register(app.anon, auth, invite);
  const login = await signIn({ anon: app.anon, credentials: auth, origin: ORIGIN, now: () => T0 });
  await app.begin(login);
  await app.unlock(registration.identity);
  expect(await app.uploadPasskeySlot(login, registration.identity)).toBe(true);
  const prepared = await preparePrivateOrg({
    userId: registration.userId,
    identity: registration.identity,
    displayName: 'Ada',
    locale: 'en',
    platformInviteId: await hub.idOf(invite),
    now: () => T0,
  });
  await app.client.request('POST', '/v1/orgs', { body: prepared.body });
  await app.installOrg(prepared);
  return { registration, login, prepared };
}

describe('session slice', () => {
  it('changes only what differs', () => {
    const store = createStore();
    const listener = vi.fn();
    store.subscribe(listener);
    setPhase(store, 'starting');
    expect(listener).not.toHaveBeenCalled();
    setPhase(store, 'locked');
    setLocale(store, 'de');
    setActiveOrg(store, 'o');
    setPrfMissing(store, true);
    setLiveOrg(store, 'p');
    setLiveOrg(store, 'p');
    expect(store.getState().session).toEqual({
      phase: 'locked',
      locale: 'de',
      // the hub named no theme yet (`core/theme/theme.ts`)
      theme: null,
      activeOrg: 'o',
      // the org of the live channel (`AppSession.show`): its frames belong to it
      liveOrg: 'p',
      prfMissing: true,
    });
    expect(listener).toHaveBeenCalledTimes(5);
  });
});

describe('Prefs', () => {
  it('keeps the last org per user and drops the old recovery reminder', () => {
    const storage = new MemoryStorage();
    const prefs = new Prefs(storage);
    expect(prefs.lastOrg('u')).toBeNull();
    prefs.setLastOrg('u', 'o');
    expect(prefs.lastOrg('u')).toBe('o');
    // a flag stored before KOR-22 (the skipped code) is removed
    storage.setItem('agent-platform.recovery-unconfirmed.u', '1');
    prefs.forgetRecoveryReminder('u');
    expect(storage.items.has('agent-platform.recovery-unconfirmed.u')).toBe(false);
  });

  it('keeps "Stay signed in" on unless it was switched off', () => {
    const storage = new MemoryStorage();
    const prefs = new Prefs(storage);
    expect(prefs.staySignedIn()).toBe(true);
    prefs.setStaySignedIn(false);
    expect(storage.items.get('agent-platform.stay-signed-in')).toBe('off');
    expect(prefs.staySignedIn()).toBe(false);
    prefs.setStaySignedIn(true);
    expect(storage.items.size).toBe(0);
    expect(new Prefs(null).staySignedIn()).toBe(true);
  });

  it('behaves as empty without or with a refusing storage', () => {
    const none = new Prefs(null);
    none.setLastOrg('u', 'o');
    expect(none.lastOrg('u')).toBeNull();
    const refusing = new Prefs({
      getItem: () => {
        throw new Error('denied');
      },
      setItem: () => {
        throw new Error('denied');
      },
      removeItem: () => {
        throw new Error('denied');
      },
    });
    refusing.setLastOrg('u', 'o');
    refusing.forgetRecoveryReminder('u');
    expect(refusing.lastOrg('u')).toBeNull();
  });
});

describe('profile helpers', () => {
  it('reads orgs and locale defensively', () => {
    expect(meOrgs(null)).toEqual([]);
    expect(meOrgs({ orgs: 'x' })).toEqual([]);
    const org = { org_id: 'o', role: 'admin', private: true, default_wg: 'w' };
    expect(meOrgs({ orgs: [org, { org_id: 1 }, null] })).toEqual([org]);
    expect(settingsLocale({ settings: { locale: 'de' } })).toBe('de');
    expect(settingsLocale({ settings: { locale: 'fr' } })).toBeNull();
    expect(settingsLocale({ settings: null })).toBeNull();
    expect(settingsLocale(null)).toBeNull();
  });
});

/** A timer whose ticks the test runs by hand. */
function manualTimer() {
  const ticks = new Map<number, () => void>();
  let next = 0;
  return {
    ticks,
    timer: {
      start: (tick: () => void) => {
        next += 1;
        ticks.set(next, tick);
        return next;
      },
      stop: (handle: unknown) => void ticks.delete(handle as number),
    },
  };
}

describe('AppSession: stay signed in (rule E-40)', () => {
  /** An onboarded browser whose app has this browser's device keys; `again` is a reload of it (same IndexedDB). */
  async function staying(options: { stay?: boolean; now?: () => number } = {}) {
    const context = await setup(options.now === undefined ? {} : { now: options.now });
    const devices = new IDBFactory();
    const keys = await DeviceKeys.open(devices);
    const manual = manualTimer();
    const prefs = new Prefs(context.storage);
    if (options.stay === false) prefs.setStaySignedIn(false);
    const make = (extra: Partial<ConstructorParameters<typeof AppSession>[0]> = {}) =>
      new AppSession({
        store: createStore(),
        fetch: context.hub.fetch,
        config: CONFIG,
        rootKey: CONFIG.platform_root_key,
        persist: context.persist,
        prefs,
        now: options.now ?? (() => T0),
        timer: manual.timer,
        device: async () => keys,
        ...extra,
      });
    const app = make();
    const ctx = { ...context, app, store: app.store };
    const flows = await onboarded(ctx);
    await app.renewIfDue();
    return { ...ctx, ...flows, keys, manual, prefs, again: make };
  }

  it('keeps the identity after an unlock and restores straight to unlocked', async () => {
    const { app, keys, again, registration, prepared, hub } = await staying();
    expect(app.staysSignedIn).toBe(true);
    expect(await keys.info(registration.userId)).not.toBeNull();
    const reloaded = again();
    await reloaded.restore();
    const state = reloaded.store.getState();
    expect(state.session.phase).toBe('unlocked');
    expect(state.me.identity!.public()).toEqual(registration.identity.public());
    expect(state.orgs.byId[prepared.org]!.keys.size).toBe(2);
    expect(reloaded.staysSignedIn).toBe(true);
    // no passkey ceremony was needed
    expect(hub.log.filter((entry) => entry.target === '/v1/passkeys/login/begin')).toHaveLength(1);
  });

  it('with "Stay signed in" off forgets the entry and restores locked as before', async () => {
    const { app, keys, again, registration, hub } = await staying({ stay: false });
    expect(app.staysSignedIn).toBe(false);
    expect(await keys.info(registration.userId)).toBeNull();
    expect(hub.renewals).toEqual([]);
    const reloaded = again();
    await reloaded.restore();
    expect(reloaded.store.getState().session.phase).toBe('locked');
  });

  it('stays locked without device keys, without an entry or when the hub cannot be reached', async () => {
    const { again, keys, registration, hub } = await staying();
    const none = again({ device: () => Promise.reject(new Error('no IndexedDB')) });
    await none.restore();
    expect(none.store.getState().session.phase).toBe('locked');
    hub.override.set('GET /v1/me', new HubFailure(503, 'unavailable'));
    const offline = again();
    await offline.restore();
    expect(offline.store.getState().session.phase).toBe('locked');
    // the entry stays: the next start unlocks again
    expect(await keys.info(registration.userId)).not.toBeNull();
    hub.override.delete('GET /v1/me');
    await keys.forget(registration.userId);
    const forgotten = again();
    await forgotten.restore();
    expect(forgotten.store.getState().session.phase).toBe('locked');
    expect(forgotten.staysSignedIn).toBe(false);
  });

  it('deletes an entry that does not open or holds another identity', async () => {
    const { again, keys, registration } = await staying();
    vi.spyOn(keys, 'unlock').mockRejectedValueOnce(new Error('decrypt_failed'));
    const tampered = again();
    await tampered.restore();
    expect(tampered.store.getState().session.phase).toBe('locked');
    expect(await keys.info(registration.userId)).toBeNull();
    await keys.remember(registration.userId, await Identity.generate());
    const other = again();
    await other.restore();
    expect(other.store.getState().session.phase).toBe('locked');
    expect(await keys.info(registration.userId)).toBeNull();
  });

  it('keeps nothing when the device key cannot be stored', async () => {
    const context = await setup();
    const app = new AppSession({
      store: context.store,
      fetch: context.hub.fetch,
      config: CONFIG,
      rootKey: CONFIG.platform_root_key,
      persist: context.persist,
      prefs: new Prefs(null),
      now: () => T0,
      device: async () => ({
        remember: () => Promise.reject(new Error('quota')),
        unlock: async () => null,
        forget: async () => undefined,
      }),
    });
    await onboarded({ ...context, app });
    expect(app.staysSignedIn).toBe(false);
    // "Stay signed in" off with an IndexedDB that refuses to delete: the unlock and the sign-out still go through
    const refusing = await setup();
    const forget = vi.fn(() => Promise.reject(new Error('blocked')));
    const prefs = new Prefs(refusing.storage);
    prefs.setStaySignedIn(false);
    const off = new AppSession({
      store: refusing.store,
      fetch: refusing.hub.fetch,
      config: CONFIG,
      rootKey: CONFIG.platform_root_key,
      persist: refusing.persist,
      prefs,
      now: () => T0,
      device: async () => ({ remember: async () => ({ userId: '', createdAt: 0 }), unlock: async () => null, forget }),
    });
    await onboarded({ ...refusing, app: off });
    await off.signOut();
    expect(forget).toHaveBeenCalledTimes(2);
    expect(off.store.getState().session.phase).toBe('anonymous');
  });

  it('renews the session right after the sign-in and then at most once an hour', async () => {
    let now = T0;
    const { app, hub, persist, login, manual, store } = await staying({ now: () => now });
    expect(hub.renewals).toEqual([login.keyId]);
    const stored = (await persist.loadSession())!;
    expect(stored.expiresAt).toBe(T0 + RENEW_MS);
    expect(stored.renewedAt).toBe(T0);
    expect(store.getState().me.session!.expiresAt).toBe(T0 + RENEW_MS);
    // the minute check: not due yet
    now = T0 + RENEW_EVERY_MS - 1;
    hub.now = now;
    for (const tick of manual.ticks.values()) tick();
    await app.renewIfDue();
    expect(hub.renewals).toHaveLength(1);
    now = T0 + RENEW_EVERY_MS;
    hub.now = now;
    await app.renewIfDue();
    expect(hub.renewals).toHaveLength(2);
    expect((await persist.loadSession())!.expiresAt).toBe(now + RENEW_MS);
    expect(store.getState().connection.session).toBe('ok');
  });

  it('renews a session about to end at once and runs one renewal per tab at a time', async () => {
    const now = T0;
    const { app, hub, persist } = await staying({ now: () => now });
    const stored = (await persist.loadSession())!;
    await persist.saveSession({ ...stored, expiresAt: T0 + 60_000 });
    const first = app.renewIfDue();
    const second = app.renewIfDue();
    expect(second).toBe(first);
    await first;
    expect(hub.renewals).toHaveLength(2);
    expect((await persist.loadSession())!.expiresAt).toBe(now + RENEW_MS);
  });

  it('takes over a session another tab renewed or signed in, and ignores another user', async () => {
    const { app, hub, persist, store, auth } = await staying();
    const stored = (await persist.loadSession())!;
    // another tab renewed: this tab takes the later end without asking the hub
    await persist.saveSession({ ...stored, expiresAt: stored.expiresAt + 5_000 });
    await app.renewIfDue();
    expect(store.getState().me.session!.expiresAt).toBe(stored.expiresAt + 5_000);
    expect(hub.renewals).toHaveLength(1);
    // another tab signed in again (new key): this tab signs with it from now on
    const login = await signIn({ anon: app.anon, credentials: auth, origin: ORIGIN, now: () => T0 });
    await persist.saveSession({
      ...stored,
      keyId: login.keyId,
      privateKey: login.privateKey,
      publicKey: login.publicKey,
    });
    await app.renewIfDue();
    expect(store.getState().me.session!.keyId).toBe(login.keyId);
    await app.loadMe();
    // another user's session in IndexedDB: nothing to take over
    await persist.saveSession({ ...stored, userId: 'someone-else' });
    await app.renewIfDue();
    expect(store.getState().me.session!.keyId).toBe(login.keyId);
  });

  it('leaves the session as it is when the renewal fails', async () => {
    let now = T0;
    const { app, hub, store } = await staying({ now: () => now });
    now = T0 + RENEW_EVERY_MS;
    hub.now = now;
    hub.override.set('POST /v1/session/renew', () => ({ key_id: 'session.other', expires_at: 'x' }));
    await app.renewIfDue();
    expect(hub.log.at(-1)!.target).toBe('/v1/session/renew');
    expect(store.getState().me.session!.expiresAt).toBe(T0 + RENEW_MS);
    hub.override.set('POST /v1/session/renew', new HubFailure(401, 'session_expired'));
    await app.renewIfDue();
    expect(store.getState().connection.session).toBe('expired');
  });

  it('stores nothing again when the tab signed out while the hub renewed', async () => {
    let now = T0;
    const { app, hub, persist, login } = await staying({ now: () => now });
    now = T0 + RENEW_EVERY_MS;
    hub.now = now;
    let release = () => undefined as void;
    hub.override.set('POST /v1/session/renew', async () => {
      await new Promise<void>((resolve) => (release = resolve));
      return { key_id: login.keyId, expires_at: '2026-12-21T12:00:00.000Z' };
    });
    const pending = app.renewIfDue();
    await vi.waitFor(() => expect(hub.log.at(-1)!.target).toBe('/v1/session/renew'));
    await app.signOut();
    release();
    await pending;
    expect(await persist.loadSession()).toBeNull();
  });

  it('neither stores nor takes the renewed session when the tab signed out while it was written', async () => {
    let now = T0;
    const { app, hub, persist, store } = await staying({ now: () => now });
    now = T0 + RENEW_EVERY_MS;
    hub.now = now;
    const save = persist.saveSession.bind(persist);
    vi.spyOn(persist, 'saveSession').mockImplementationOnce(async (session) => {
      // the sign-out clears the entry first, then the renewal's write lands
      await app.signOut();
      await save(session);
    });
    await app.renewIfDue();
    expect(hub.renewals).toHaveLength(2);
    expect(await persist.loadSession()).toBeNull();
    expect(store.getState().me.session).toBeNull();
    expect(store.getState().me.userId).toBeNull();
    expect(store.getState().session.phase).toBe('anonymous');
  });

  /** A renewal whose entry is written right after a sign-out; `then` runs after that write. */
  async function signedOutWhileWritten(then: (persist: Persist) => Promise<void>) {
    let now = T0;
    const context = await staying({ now: () => now });
    now = T0 + RENEW_EVERY_MS;
    context.hub.now = now;
    const save = context.persist.saveSession.bind(context.persist);
    vi.spyOn(context.persist, 'saveSession').mockImplementationOnce(async (session) => {
      await context.app.signOut();
      await save(session);
      await then(context.persist);
    });
    await context.app.renewIfDue();
    expect(context.hub.renewals).toHaveLength(2);
    expect(context.store.getState().me.session).toBeNull();
    expect(context.store.getState().session.phase).toBe('anonymous');
    return context;
  }

  it('keeps the entry of a new sign-in stored while the renewal was written', async () => {
    const { persist } = await signedOutWhileWritten(async (persist) => {
      const stored = (await persist.loadSession())!;
      // another tab signs in again before this one looks at the entry
      await persist.saveSession({ ...stored, keyId: 'session.next' });
    });
    expect((await persist.loadSession())!.keyId).toBe('session.next');
  });

  it('takes nothing when the entry written after a sign-out cannot be read again', async () => {
    let failed = false;
    const { persist, login } = await signedOutWhileWritten(async (persist) => {
      vi.spyOn(persist, 'loadSession').mockImplementationOnce(async () => {
        failed = true;
        throw new Error('blocked');
      });
    });
    expect(failed).toBe(true);
    // the entry it could not read stays; its key ended at the hub with the sign-out
    expect((await persist.loadSession())!.keyId).toBe(login.keyId);
  });

  it('takes nothing when the entry written after a sign-out cannot be deleted', async () => {
    let failed = false;
    const { persist, login } = await signedOutWhileWritten(async (persist) => {
      vi.spyOn(persist, 'clearSession').mockImplementationOnce(async () => {
        failed = true;
        throw new Error('blocked');
      });
    });
    expect(failed).toBe(true);
    expect((await persist.loadSession())!.keyId).toBe(login.keyId);
  });

  it('stays locked and keeps nothing when a sign-out comes during the unlock at start-up', async () => {
    const { again, hub } = await staying();
    const reloaded = again();
    const loadMe = reloaded.loadMe.bind(reloaded);
    vi.spyOn(reloaded, 'loadMe').mockImplementationOnce(async () => {
      const me = await loadMe();
      // a sign-out while the profile of the unlock is read
      reloaded.store.reset();
      return me;
    });
    await reloaded.restore();
    expect(reloaded.store.getState().me.identity).toBeNull();
    expect(reloaded.store.getState().session.phase).not.toBe('unlocked');
    expect(reloaded.staysSignedIn).toBe(false);
    expect(hub.renewals).toHaveLength(1);
  });

  it('keeps no device-key entry when a sign-out comes during a passkey unlock', async () => {
    const { again, registration } = await staying();
    const remember = vi.fn(async () => ({ userId: registration.userId, createdAt: T0 }));
    // no entry on this browser: the start-up stays locked, the person unlocks with the passkey
    const reloaded = again({
      device: async () => ({ remember, unlock: async () => null, forget: async () => undefined }),
    });
    await reloaded.restore();
    expect(reloaded.store.getState().session.phase).toBe('locked');
    const loadMe = reloaded.loadMe.bind(reloaded);
    vi.spyOn(reloaded, 'loadMe').mockImplementationOnce(async () => {
      const me = await loadMe();
      // a sign-out while the profile of the unlock is read
      await reloaded.signOut();
      return me;
    });
    await expect(reloaded.unlock(registration.identity)).resolves.toBeUndefined();
    expect(remember).not.toHaveBeenCalled();
    expect(reloaded.staysSignedIn).toBe(false);
    expect(reloaded.store.getState().session.phase).toBe('anonymous');
  });

  it('starts and stops renewing when the settings change the entry, and not without a session', async () => {
    const { app, manual, hub } = await staying();
    app.noteRemembered(false);
    expect(app.staysSignedIn).toBe(false);
    expect(manual.ticks.size).toBe(1); // the interval trigger of the jobs only
    await app.renewIfDue();
    expect(hub.renewals).toHaveLength(1);
    app.noteRemembered(true);
    app.noteRemembered(true);
    expect(manual.ticks.size).toBe(2);
    await app.signOut();
    expect(manual.ticks.size).toBe(0);
    await app.renewIfDue();
    expect(hub.renewals).toHaveLength(1);
  });

  it('runs a renewal under the lock of the page, or directly without one', async () => {
    const request = vi.fn(async (_name: string, run: () => Promise<unknown>) => run());
    const exclusive = exclusiveOf({ request });
    await expect(exclusive(async () => 7)).resolves.toBe(7);
    expect(request).toHaveBeenCalledWith('agent-platform.session-renew', expect.any(Function));
    await expect(exclusiveOf(undefined)(async () => 8)).resolves.toBe(8);
    const { again, hub } = await staying();
    const locked = again({ exclusive });
    await locked.restore();
    expect(request).toHaveBeenCalledTimes(2);
    expect(hub.renewals).toHaveLength(1);
  });
});

describe('AppSession', () => {
  it('starts anonymous without a stored session and clears an expired one', async () => {
    const context = await setup();
    await context.app.restore();
    expect(context.store.getState().session.phase).toBe('anonymous');
    const login = await (async () => {
      const invite = context.hub.addInvite();
      await register(context.app.anon, context.auth, invite);
      return signIn({ anon: context.app.anon, credentials: context.auth, origin: ORIGIN });
    })();
    await context.app.begin(login);
    expect(await context.persist.loadSession()).not.toBeNull();
    const later = new AppSession({
      store: createStore(),
      fetch: context.hub.fetch,
      config: CONFIG,
      rootKey: CONFIG.platform_root_key,
      persist: context.persist,
      prefs: new Prefs(null),
      now: () => T0 + 43080_000,
    });
    vi.spyOn(context.persist, 'clearSession').mockRejectedValueOnce(new Error('blocked'));
    await later.restore();
    expect(later.store.getState().session.phase).toBe('anonymous');
    await later.restore();
    expect(await context.persist.loadSession()).toBeNull();
  });

  it('treats an unreadable persistence as no session', async () => {
    const context = await setup();
    const app = new AppSession({
      store: createStore(),
      fetch: context.hub.fetch,
      config: CONFIG,
      rootKey: CONFIG.platform_root_key,
      persist: { ...context.persist, loadSession: () => Promise.reject(new Error('blocked')) } as never,
      prefs: new Prefs(null),
    });
    await app.restore();
    expect(app.store.getState().session.phase).toBe('anonymous');
  });

  it('installs no org into a store that was signed out while the pin was saved', async () => {
    const context = await setup();
    const { app, store, persist, storage } = context;
    const { registration, prepared } = await onboarded(context);
    const lastOrg = `agent-platform.last-org.${registration.userId}`;
    storage.removeItem(lastOrg);
    const save = persist.savePinned.bind(persist);
    const spy = vi.spyOn(persist, 'savePinned').mockImplementation(async (...args) => {
      const other = await save(...args);
      store.reset();
      return other;
    });
    await expect(app.installOrg(prepared)).rejects.toThrow('decrypt_failed');
    expect(spy).toHaveBeenCalledTimes(1);
    expect(store.getState().orgs.byId).toEqual({});
    expect(storage.getItem(lastOrg)).toBeNull();
  });

  it('registers, unlocks, creates the private org and restores a locked session after a reload', async () => {
    const context = await setup();
    const { app, store, hub, persist } = context;
    const { registration, prepared } = await onboarded(context);
    const state = store.getState();
    expect(state.session.phase).toBe('unlocked');
    expect(state.me.identity).toBe(registration.identity);
    expect(state.orgs.byId[prepared.org]!.log!.head.seq).toBe(0);
    expect(state.orgs.byId[prepared.org]!.keys.size).toBe(2);
    expect(await persist.loadPinned(prepared.org)).toEqual({
      founder: registration.identity.public().sig,
      head: prepared.log.head,
    });
    expect(app.landingOrg()).toBe(prepared.org);
    expect(context.storage.items.get(`agent-platform.last-org.${registration.userId}`)).toBe(prepared.org);
    // a reload: the stored session key works, the identity is gone
    const reloaded = new AppSession({
      store: createStore(),
      fetch: hub.fetch,
      config: CONFIG,
      rootKey: CONFIG.platform_root_key,
      persist,
      prefs: new Prefs(context.storage),
      now: () => T0,
    });
    await reloaded.restore();
    expect(reloaded.store.getState().session.phase).toBe('locked');
    expect(reloaded.userId).toBe(registration.userId);
    const me = await reloaded.loadMe();
    expect(meOrgs(me).map((org) => org.org_id)).toEqual([prepared.org]);
    // unlock again with the passkey (PRF) runs the log and wrap jobs of every org
    const login = await signIn({ anon: reloaded.anon, credentials: context.auth, origin: ORIGIN, now: () => T0 });
    await reloaded.begin(login);
    expect(login.bundleCt).not.toBeNull();
    const identity = (await import('../../../src/core/account/login')).unlockWithPrf(login);
    await reloaded.unlock((await identity)!);
    const org = reloaded.store.getState().orgs.byId[prepared.org]!;
    expect(org.blocked).toBeNull();
    expect(org.log!.head).toEqual(prepared.log.head);
    expect(org.keys.size).toBe(2);
    expect(reloaded.store.getState().session.phase).toBe('unlocked');
  });

  it('refuses an identity the hub did not register and a profile of someone else', async () => {
    const context = await setup();
    const { app, hub, auth } = context;
    await register(app.anon, auth, hub.addInvite());
    const login = await signIn({ anon: app.anon, credentials: auth, origin: ORIGIN });
    await app.begin(login);
    await expect(app.unlock(await Identity.generate())).rejects.toMatchObject({ code: 'decrypt_failed' });
    expect(context.store.getState().session.phase).toBe('locked');
    hub.override.set('GET /v1/me', () => ({ user_id: 'other' }));
    await expect(app.loadMe()).rejects.toMatchObject({ code: 'header_invalid' });
  });

  it('settles a key bundle an agent staged: only one the passkey opens to the own identity counts (ADR-5003)', async () => {
    const context = await setup();
    const { app, hub, auth } = context;
    const { registration, login } = await onboarded(context);
    const user = hub.users.get(registration.userId)!;
    const slot = slotOf(login);
    const stored = user.bundles.get(slot)!;
    const writes = () => hub.log.filter((entry) => entry.target === `/v1/me/bundles/${slot}`).length;
    const again = () => signIn({ anon: app.anon, credentials: auth, origin: ORIGIN, now: () => T0 });
    const settled = async (staged: string, kept: string) => {
      user.staged = new Map([[slot, staged]]);
      const before = writes();
      const next = await again();
      expect(next.stagedCt).toBe(staged);
      await app.begin(next);
      await vi.waitFor(() => expect(writes()).toBe(before + 1));
      await vi.waitFor(() => expect(user.staged!.size).toBe(0));
      expect(user.bundles.get(slot)).toBe(kept);
    };
    // a broken one, and one that opens to another identity, which would lock the person out: the bundle in force stays
    await settled('AAAA', stored);
    await settled((await passkeyBundle(login, await Identity.generate()))!, stored);
    // one that opens to the person's own identity counts
    const good = (await passkeyBundle(login, registration.identity))!;
    expect(good).not.toBe(stored);
    await settled(good, good);
    // without a bundle in force a broken one gives way to a fresh one
    user.bundles.delete(slot);
    user.staged = new Map([[slot, 'AAAA']]);
    await app.begin(await again());
    await vi.waitFor(() => expect(user.bundles.get(slot)).toBeDefined());
    expect(user.bundles.get(slot)).not.toBe('AAAA');
    // without PRF output nothing proves it: it stays staged, and nothing is written
    user.staged = new Map([[slot, good]]);
    auth.prf = false;
    const before = writes();
    const blind = await again();
    await app.begin(blind);
    await app.unlock(registration.identity);
    expect(writes()).toBe(before);
    expect(user.staged.size).toBe(1);
    // a refusal leaves the sign-in as it is; the unlock of a locked browser settles too
    auth.prf = true;
    hub.override.set(`PUT /v1/me/bundles/${slot}`, () => {
      throw new HubFailure(503, 'unavailable');
    });
    await app.begin(await again());
    await vi.waitFor(() => expect(writes()).toBeGreaterThan(before));
    expect(context.store.getState().session.phase).toBe('unlocked');
    hub.override.delete(`PUT /v1/me/bundles/${slot}`);
    await app.signOut();
    await app.begin(await again());
    expect(user.staged.size).toBe(1);
    await app.unlock(registration.identity);
    await vi.waitFor(() => expect(user.staged!.size).toBe(0));
    expect(user.bundles.get(slot)).toBe(good);
  });

  it('unlocks with the recovery bundle and records the prf_missing event', async () => {
    const context = await setup();
    const { app, hub, auth } = context;
    auth.prf = false;
    const registration = await register(app.anon, auth, hub.addInvite());
    const login = await signIn({ anon: app.anon, credentials: auth, origin: ORIGIN });
    await app.begin(login);
    app.notePrf(login, false);
    expect(context.store.getState().session.prfMissing).toBe(true);
    expect(await app.uploadPasskeySlot(login, registration.identity)).toBe(false);
    const code = await giveRecoveryCode(hub, registration);
    const bundle = await app.recoveryBundle();
    const identity = await unlockWithRecoveryCode(registration.userId, code, bundle);
    await app.unlock(identity);
    expect(context.store.getState().session.phase).toBe('unlocked');
    app.notePrf({ ...login, prf: null }, true);
    expect(context.store.getState().session.prfMissing).toBe(false);
    hub.override.set('GET /v1/me/bundles/recovery', () => ({}));
    await expect(app.recoveryBundle()).rejects.toMatchObject({ code: 'header_invalid' });
  });

  it('keeps the last org per user and drops an old recovery reminder at sign-in', async () => {
    const context = await setup();
    const { app, hub, auth } = context;
    app.rememberOrg('o0');
    expect(context.storage.items.size).toBe(0);
    const registration = await register(app.anon, auth, hub.addInvite());
    const reminder = `agent-platform.recovery-unconfirmed.${registration.userId}`;
    context.storage.setItem(reminder, '1');
    await app.begin(await signIn({ anon: app.anon, credentials: auth, origin: ORIGIN }));
    expect(context.storage.items.has(reminder)).toBe(false);
    app.rememberOrg('o');
    await app.signOut();
    app.rememberOrg('o2');
    expect(context.storage.items.get(`agent-platform.last-org.${registration.userId}`)).toBe('o');
    expect(app.landingOrg()).toBeNull();
  });

  it('signs a different user in after clearing the previous one', async () => {
    const context = await setup();
    const { app, hub, auth, store } = context;
    const first = await onboarded(context);
    const second = await register(app.anon, auth, hub.addInvite());
    const login = await signIn({ anon: app.anon, credentials: auth, origin: ORIGIN });
    await app.begin(login);
    expect(store.getState().me.userId).toBe(second.userId);
    expect(store.getState().me.identity).toBeNull();
    expect(store.getState().orgs.byId[first.prepared.org]).toBeUndefined();
    expect(store.getState().session.phase).toBe('locked');
    // a renewal of the same user keeps the identity and the phase
    await app.unlock(second.identity);
    await app.begin(await signIn({ anon: app.anon, credentials: auth, origin: ORIGIN }));
    expect(store.getState().me.identity).toBe(second.identity);
    expect(store.getState().session.phase).toBe('unlocked');
  });

  it('lands in the last org used, else the first one that is not private, else the first', async () => {
    const { app, store } = await setup();
    const own = { org_id: 'p', role: 'admin', private: true, default_wg: 'w' };
    const team = { org_id: 't', role: 'member', private: false, default_wg: 'w' };
    setProfile(store, { orgs: [own, team] });
    expect(app.landingOrg()).toBe('t');
    setProfile(store, { orgs: [own] });
    expect(app.landingOrg()).toBe('p');
  });

  it('installs an org only with an unlocked identity', async () => {
    const context = await setup();
    const prepared = { org: 'o' } as never;
    await expect(context.app.installOrg(prepared)).rejects.toMatchObject({ code: 'decrypt_failed' });
  });

  it('runs the live channel of the active org only while unlocked, stopping the old one before the next starts', async () => {
    const stops: string[] = [];
    const order: string[] = [];
    const live = vi.fn(async (wiring: LiveWiring) => {
      order.push(`start ${wiring.org}`);
      return {
        channel: {} as never,
        stop: () => {
          stops.push(wiring.org);
          order.push(`stop ${wiring.org}`);
        },
      };
    });
    const context = await setup({ live });
    const { app, store } = context;
    app.activate('early');
    expect(live).not.toHaveBeenCalled();
    expect(store.getState().session.activeOrg).toBe('early');
    const { prepared, registration } = await onboarded(context);
    app.activate(prepared.org);
    app.activate(prepared.org);
    await vi.waitFor(() => expect(live).toHaveBeenCalledTimes(1));
    expect(live.mock.calls[0]![0]).toMatchObject({ org: prepared.org, share: null, user: registration.userId });
    app.activate('other');
    // a quick switch back and forth: each channel stops before the next one starts
    app.activate('third');
    await vi.waitFor(() => expect(stops).toEqual([prepared.org, 'other']));
    expect(order).toEqual([
      `start ${prepared.org}`,
      `stop ${prepared.org}`,
      'start other',
      'stop other',
      'start third',
    ]);
    expect(app.landingOrg()).toBe(prepared.org);
    await app.signOut();
    await vi.waitFor(() => expect(stops).toEqual([prepared.org, 'other', 'third']));
  });

  it('shows an org without making it the active one, and runs the active one again when the showing ends', async () => {
    const order: string[] = [];
    const live = vi.fn(async (wiring: LiveWiring) => {
      order.push(`start ${wiring.org}`);
      return { channel: {} as never, stop: () => void order.push(`stop ${wiring.org}`) };
    });
    const context = await setup({ live });
    const { app, store } = context;
    // locked: nothing runs, nothing is shown in the active org's place
    const early = app.show('early');
    expect(app.shownOrg).toBe('early');
    expect(live).not.toHaveBeenCalled();
    early();
    early(); // a second end changes nothing
    expect(app.shownOrg).toBeNull();
    const { prepared } = await onboarded(context);
    app.activate(prepared.org);
    await vi.waitFor(() => expect(order).toEqual([`start ${prepared.org}`]));
    // the hosted orchestrator's org: its channel runs, the active and the remembered org stay
    const ended = app.show('private');
    expect(app.shownOrg).toBe('private');
    await vi.waitFor(() => expect(order).toEqual([`start ${prepared.org}`, `stop ${prepared.org}`, 'start private']));
    expect(store.getState().session.activeOrg).toBe(prepared.org);
    expect(app.landingOrg()).toBe(prepared.org);
    // the channel's frames belong to the shown org
    expect(store.getState().session.liveOrg).toBe('private');
    // leaving the page: the active org's channel runs again
    ended();
    expect(app.shownOrg).toBeNull();
    await vi.waitFor(() => expect(order.slice(3)).toEqual(['stop private', `start ${prepared.org}`]));
    // leaving it for a page of the shown org (an explicit click): that org becomes active, no stream in between
    order.length = 0;
    const again = app.show('private');
    await vi.waitFor(() => expect(order).toEqual([`stop ${prepared.org}`, 'start private']));
    again();
    app.activate('private');
    await Promise.resolve();
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(order).toEqual([`stop ${prepared.org}`, 'start private']);
    expect(store.getState().session.activeOrg).toBe('private');
    // an end after another showing began leaves that showing alone
    const first = app.show('x');
    app.show('y');
    first();
    expect(app.shownOrg).toBe('y');
    // a showing that begins right after one ended keeps its channel: the active org does not start in between
    const y = app.show('y');
    y();
    app.show('z');
    await new Promise((resolve) => setTimeout(resolve, 0));
    await vi.waitFor(() => expect(order.at(-1)).toBe('start z'));
    expect(order.filter((line) => line === 'start private')).toHaveLength(1);
    expect(store.getState().session.liveOrg).toBe('z');
    await app.signOut();
    expect(store.getState().session.liveOrg).toBeNull();
  });

  it('ends only its own showing: two showings of the same org keep its channel until the last one ends', async () => {
    const order: string[] = [];
    const live = vi.fn(async (wiring: LiveWiring) => {
      order.push(`start ${wiring.org}`);
      return { channel: {} as never, stop: () => void order.push(`stop ${wiring.org}`) };
    });
    const context = await setup({ live });
    const { app } = context;
    const { prepared } = await onboarded(context);
    app.activate(prepared.org);
    await vi.waitFor(() => expect(order).toEqual([`start ${prepared.org}`]));
    // the shell and the orchestrator page show the private org at once
    const shell = app.show('private');
    const page = app.show('private');
    await vi.waitFor(() => expect(order.at(-1)).toBe('start private'));
    // the shell's showing ends (a navigation inside the page): the page's showing keeps the channel
    shell();
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(app.shownOrg).toBe('private');
    expect(order).toEqual([`start ${prepared.org}`, `stop ${prepared.org}`, 'start private']);
    // a showing of another org that ends returns to the one still shown
    const other = app.show('other');
    await vi.waitFor(() => expect(order.at(-1)).toBe('start other'));
    other();
    await vi.waitFor(() => expect(order.at(-1)).toBe('start private'));
    expect(app.shownOrg).toBe('private');
    // the last showing ends: the active org's channel runs again
    page();
    await vi.waitFor(() => expect(order.at(-1)).toBe(`start ${prepared.org}`));
    expect(app.shownOrg).toBeNull();
    // an org activated while a showing runs (the landing org on the way to the orchestrator page) becomes the active
    // one, but the shown org keeps its channel until its showing ends
    order.length = 0;
    const redirect = app.show('private');
    await vi.waitFor(() => expect(order.at(-1)).toBe('start private'));
    app.activate('landing');
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(app.store.getState().session.activeOrg).toBe('landing');
    expect(app.shownOrg).toBe('private');
    expect(order).toEqual([`stop ${prepared.org}`, 'start private']);
    redirect();
    await vi.waitFor(() => expect(order.at(-1)).toBe('start landing'));
    await app.signOut();
  });

  it("hands the browser profile's sharing to the live channel", async () => {
    const share = { locks: {} as never, channel: () => ({}) as never, lifecycle: null };
    const live = vi.fn(async (_wiring: LiveWiring) => ({ channel: {} as never, stop: () => undefined }));
    const context = await setup({ live, share });
    const { app } = context;
    const { prepared } = await onboarded(context);
    app.activate(prepared.org);
    await vi.waitFor(() => expect(live).toHaveBeenCalledOnce());
    expect(live.mock.calls[0]![0].share).toBe(share);
    await app.signOut();
  });

  it('survives a live channel that does not start', async () => {
    const live = vi.fn(async () => {
      throw new Error('no stream');
    });
    const context = await setup({ live });
    const { prepared } = await onboarded(context);
    context.app.activate(prepared.org);
    await context.app.signOut();
    expect(live).toHaveBeenCalledOnce();
  });

  it('starts the real live channel by default', async () => {
    const context = await setup();
    const { prepared } = await onboarded(context);
    context.app.activate(prepared.org);
    await vi.waitFor(() => expect(context.hub.log.some((entry) => entry.target.startsWith('/v1/stream'))).toBe(true));
    await context.app.signOut();
  });

  it('saves the locale and keeps the model settings', async () => {
    const context = await setup();
    const { app, hub, store } = context;
    const { registration } = await onboarded(context);
    hub.users.get(registration.userId)!.settings = { model_access: 'platform', model_id: 'm', locale: 'en' };
    await app.loadMe();
    await app.saveLocale('de');
    expect(hub.users.get(registration.userId)!.settings).toEqual({
      model_access: 'platform',
      model_id: 'm',
      locale: 'de',
    });
    expect(store.getState().session.locale).toBe('de');
    expect((store.getState().me.profile!.settings as { locale: string }).locale).toBe('de');
    // a profile without settings sends the defaults; an odd answer keeps what was sent
    hub.override.set('PUT /v1/me/settings', () => 'ok');
    store.update('me', (me) => ({ ...me, profile: { settings: { model_access: 1, model_id: 2 } } }));
    await app.saveLocale('en');
    expect(store.getState().me.profile!.settings).toEqual({ model_access: 'auto', model_id: null, locale: 'en' });
    store.update('me', (me) => ({ ...me, profile: null }));
    await app.saveLocale('de');
    expect(store.getState().me.profile!.settings).toEqual({ model_access: 'auto', model_id: null, locale: 'de' });
  });

  it('reads the theme with the profile and saves a new one, which the hub must answer', async () => {
    const context = await setup();
    const { app, hub, store } = context;
    const { registration } = await onboarded(context);
    const user = hub.users.get(registration.userId)!;
    // a hub that names no theme (work management switched off, or an older hub)
    expect(store.getState().session.theme).toBeNull();
    user.settings = { model_access: 'platform', model_id: 'm', locale: 'en', theme: 'dark' };
    await app.loadMe();
    expect(store.getState().session.theme).toBe('dark');
    await app.saveTheme('light', 'de');
    expect(user.settings).toEqual({ model_access: 'platform', model_id: 'm', locale: 'de', theme: 'light' });
    expect(store.getState().session).toMatchObject({ theme: 'light', locale: 'de' });
    expect(store.getState().me.profile!.settings).toEqual(user.settings);
    // a save of the language names no theme, and the hub keeps the stored one
    await app.saveLocale('en');
    await app.loadMe();
    expect(store.getState().session).toMatchObject({ theme: 'light', locale: 'en' });
    // an answer that does not carry the theme sent is no answer: nothing changes
    const before = store.getState();
    hub.override.set('PUT /v1/me/settings', () => ({ model_access: 'platform', model_id: 'm', locale: 'en' }));
    await expect(app.saveTheme('dark', 'en')).rejects.toMatchObject({ code: 'unavailable' });
    hub.override.set('PUT /v1/me/settings', () => 'ok');
    await expect(app.saveTheme('dark', 'en')).rejects.toMatchObject({ code: 'unavailable' });
    expect(store.getState().session).toBe(before.session);
    expect(store.getState().me).toBe(before.me);
    hub.override.delete('PUT /v1/me/settings');
    // a profile without settings sends the defaults of the model settings
    store.update('me', (me) => ({ ...me, profile: { settings: { model_access: 1, model_id: 2 } } }));
    await app.saveTheme('system', 'en');
    expect(user.settings).toEqual({ model_access: 'auto', model_id: null, locale: 'en', theme: 'system' });
    store.update('me', (me) => ({ ...me, profile: null }));
    await app.saveTheme('dark', 'de');
    expect(user.settings).toEqual({ model_access: 'auto', model_id: null, locale: 'de', theme: 'dark' });
    expect(store.getState().session.theme).toBe('dark');
  });

  it.each(['locale', 'theme'])('keeps a unique name read while the %s is being saved (ADR-2813)', async (setting) => {
    const context = await setup();
    const { app, hub, store } = context;
    const { prepared } = await onboarded(context);
    const saved = { model_access: 'auto', model_id: null, locale: 'de', theme: 'dark' };
    hub.override.set('PUT /v1/me/settings', async () => {
      hub.orgNames.set(prepared.org, { unique_name: 'dfx', former_names: [] });
      await app.loadMe();
      return saved;
    });
    await (setting === 'locale' ? app.saveLocale('de') : app.saveTheme('dark', 'de'));
    const { profile } = store.getState().me;
    expect(profile!.orgs).toMatchObject([{ org_id: prepared.org, unique_name: 'dfx' }]);
    expect(profile!.settings).toEqual(saved);
  });

  it.each(['locale', 'theme'])('keeps the %s saved while an older profile arrives (ADR-2813)', async (setting) => {
    const context = await setup();
    const { app, hub, store } = context;
    const { registration, prepared } = await onboarded(context);
    const user = hub.users.get(registration.userId)!;
    user.settings = { model_access: 'auto', model_id: null, locale: 'en', theme: 'light' };
    await app.loadMe();
    const profile = store.getState().me.profile!;
    const older = { ...profile, orgs: [{ ...(profile.orgs as object[])[0], unique_name: 'dfx', former_names: [] }] };
    // the read the `org` frame starts answers only after the save, with the settings of before it
    hub.override.set('GET /v1/me', async () => {
      await (setting === 'locale' ? app.saveLocale('de') : app.saveTheme('dark', 'en'));
      return older;
    });
    await app.loadMe();
    const shown = setting === 'locale' ? { locale: 'de', theme: 'light' } : { locale: 'en', theme: 'dark' };
    expect(store.getState().session).toMatchObject(shown);
    expect(store.getState().me.profile!.settings).toMatchObject({ locale: shown.locale });
    expect(store.getState().me.profile!.orgs).toMatchObject([{ org_id: prepared.org, unique_name: 'dfx' }]);
    // the next read shows the hub's settings again, also when two reads overlap
    hub.override.delete('GET /v1/me');
    user.settings = { model_access: 'auto', model_id: null, locale: 'en', theme: 'system' };
    await Promise.all([app.loadMe(), app.loadMe()]);
    expect(store.getState().session).toMatchObject({ locale: 'en', theme: 'system' });
  });

  it('writes nothing of a GET /v1/me answer that arrives after a sign-out', async () => {
    const context = await setup();
    const { app, hub, store } = context;
    const { registration } = await onboarded(context);
    const body = { user_id: registration.userId, settings: { locale: 'de', theme: 'dark' } };
    let signedOut = null as ReturnType<typeof store.getState> | null;
    hub.override.set('GET /v1/me', () => {
      store.reset();
      // the same person signs in again before the answer arrives
      setSession(store, registration.userId, { keyId: 'session.next', expiresAt: T0 + RENEW_MS });
      signedOut = store.getState();
      return body;
    });
    await expect(app.loadMe()).resolves.toEqual(body);
    expect(store.getState().me).toBe(signedOut!.me);
    expect(store.getState().session).toBe(signedOut!.session);
    expect(store.getState().me.profile).toBeNull();
  });

  it('puts neither the identity nor the phase unlocked back after a sign-out during the unlock', async () => {
    const context = await setup();
    const { app, hub, auth, store } = context;
    const registration = await register(app.anon, auth, hub.addInvite());
    await app.begin(await signIn({ anon: app.anon, credentials: auth, origin: ORIGIN }));
    const loadMe = app.loadMe.bind(app);
    vi.spyOn(app, 'loadMe').mockImplementationOnce(async () => {
      const me = await loadMe();
      await app.signOut();
      return me;
    });
    await expect(app.unlock(registration.identity)).resolves.toBeUndefined();
    expect(store.getState().me.identity).toBeNull();
    expect(store.getState().session.phase).toBe('anonymous');
    expect(store.getState().orgs.byId).toEqual({});
    expect(app.staysSignedIn).toBe(false);
  });

  it('does not put the phase unlocked back after a sign-out while the login jobs run', async () => {
    const context = await setup();
    const { registration, prepared } = await onboarded(context);
    const reloaded = new AppSession({
      store: createStore(),
      fetch: context.hub.fetch,
      config: CONFIG,
      rootKey: CONFIG.platform_root_key,
      persist: context.persist,
      prefs: new Prefs(null),
      now: () => T0,
    });
    await reloaded.restore();
    expect(reloaded.store.getState().session.phase).toBe('locked');
    const trigger = vi.spyOn(JobRunner.prototype, 'trigger').mockImplementationOnce(async () => {
      // a sign-out while the log and wrap jobs of the org run
      reloaded.store.reset();
      return true;
    });
    try {
      await expect(reloaded.unlock(registration.identity)).resolves.toBeUndefined();
      expect(trigger).toHaveBeenCalledWith('login', prepared.org);
    } finally {
      trigger.mockRestore();
    }
    expect(reloaded.store.getState().me.identity).toBeNull();
    expect(reloaded.store.getState().session.phase).not.toBe('unlocked');
    expect(reloaded.staysSignedIn).toBe(false);
  });

  it('writes no saved locale or theme into the store after a sign-out', async () => {
    const context = await setup();
    const { app, hub, store } = context;
    await onboarded(context);
    let signedOut = null as ReturnType<typeof store.getState> | null;
    hub.override.set('PUT /v1/me/settings', (body) => {
      store.reset();
      signedOut = store.getState();
      return body;
    });
    await expect(app.saveLocale('de')).resolves.toBeUndefined();
    expect(store.getState()).toBe(signedOut);
    await expect(app.saveTheme('dark', 'de')).resolves.toBeUndefined();
    expect(store.getState()).toBe(signedOut);
    expect(store.getState().session).toMatchObject({ locale: signedOut!.session.locale, theme: null });
  });

  it('signs out at the hub, clears IndexedDB and memory, also when the hub is gone', async () => {
    const context = await setup();
    const { app, hub, store, persist } = context;
    const { login } = await onboarded(context);
    await app.signOut();
    expect(hub.sessions.get(login.keyId)!.ended).toBe(true);
    expect(await persist.loadSession()).toBeNull();
    expect(store.getState().me.identity).toBeNull();
    expect(store.getState().session.phase).toBe('anonymous');
    // anonymous: no hub call
    const calls = hub.log.length;
    await app.signOut();
    expect(hub.log.length).toBe(calls);
    // a failing hub and a failing persistence do not stop the sign-out
    const other = await setup();
    await onboarded(other);
    other.hub.override.set('POST /v1/session/end', () => {
      throw new Error('down');
    });
    vi.spyOn(other.persist, 'clearSession').mockRejectedValue(new Error('blocked'));
    await expect(other.app.signOut()).resolves.toBeUndefined();
    expect(other.store.getState().session.phase).toBe('anonymous');
  });

  it('forgets this browser device-key entry at sign-out, also when the device keys fail', async () => {
    const context = await setup();
    const { app } = context;
    await onboarded(context);
    const store = await DeviceKeys.open(new IDBFactory());
    const userId = app.userId!;
    await store.remember(userId, context.store.getState().me.identity!);
    const withDevice = new AppSession({
      store: createStore(),
      fetch: context.hub.fetch,
      config: CONFIG,
      rootKey: CONFIG.platform_root_key,
      persist: context.persist,
      prefs: new Prefs(null),
      now: () => T0,
      device: async () => store,
    });
    await withDevice.restore();
    expect(withDevice.store.getState().session.phase).toBe('unlocked');
    await withDevice.signOut();
    expect(await store.info(userId)).toBeNull();
    // a device store that refuses does not stop the sign-out
    const broken = await setup();
    await onboarded(broken);
    const failing = new AppSession({
      store: broken.store,
      fetch: broken.hub.fetch,
      config: CONFIG,
      rootKey: CONFIG.platform_root_key,
      persist: broken.persist,
      prefs: new Prefs(null),
      device: () => Promise.reject(new Error('no IndexedDB')),
    });
    await expect(failing.signOut()).resolves.toBeUndefined();
  });

  it('reports session notices of the signed client', async () => {
    let now = T0;
    const context = await setup({ now: () => now });
    await onboarded(context);
    now = T0 + 43080_000 - 60_000;
    context.hub.now = now;
    await context.app.loadMe();
    expect(context.store.getState().connection.session).toBe('expiring');
    expect(context.app.config).toBe(CONFIG);
    expect(context.app.rootKey).toBe(CONFIG.platform_root_key);
  });
});
