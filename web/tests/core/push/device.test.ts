// Push of this browser (`core/push/device.ts`): support and the iPhone hint, on/off state, switching on only after the
// permission, switching off (hub row deleted, unsubscribed, Off flag), the resync of every start (language, key change,
// renewal, Off in another tab) and the queue with its epoch; failures of the browser, the storage and the hub included.
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  browserPush,
  currentEndpoint,
  devicePushOn,
  disablePush,
  enablePush,
  isIosSafari,
  OFF_KEY,
  PushError,
  pushRenewalPending,
  pushSupport,
  pushTurnedOff,
  RENEW_KEY,
  resyncPush,
  subscriptionBody,
  WORKER_OPTIONS,
  WORKER_URL,
} from '../../../src/core/push/device';
import { type FakeHub, FakeSubscription, pushKey, world } from './fakes';

const IPHONE_SAFARI =
  'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1';
const IPHONE_CHROME = IPHONE_SAFARI.replace('Version/18.0', 'CriOS/140.0');

afterEach(() => {
  vi.unstubAllGlobals();
});

const posts = (hub: FakeHub): number => hub.calls.filter((call) => call === 'POST /v1/me/push-subscriptions').length;

describe('support', () => {
  it('detects stock Safari on an iPhone or iPad only, also an iPad that names itself a Mac', () => {
    const mac = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 Version/18.0 Safari/605.1.15';
    expect(isIosSafari(IPHONE_SAFARI)).toBe(true);
    expect(isIosSafari(IPHONE_SAFARI.replace('iPhone; CPU iPhone OS', 'iPad; CPU OS'))).toBe(true);
    expect(isIosSafari(IPHONE_CHROME)).toBe(false);
    expect(isIosSafari('Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15')).toBe(false);
    // Safari on iPadOS: a "Macintosh" with a touch screen
    expect(isIosSafari(mac, 5)).toBe(true);
    expect(isIosSafari(mac)).toBe(false);
    expect(isIosSafari(mac, 1)).toBe(false);
    expect(isIosSafari(mac.replace('Version/18.0', 'CriOS/140.0'), 5)).toBe(false);
  });

  it('names what the browser offers and when the iPhone hint applies', () => {
    expect(pushSupport(world().env)).toEqual({ support: 'ready', iosHint: false });
    expect(pushSupport(world({}, 'denied').env)).toEqual({ support: 'denied', iosHint: false });
    expect(pushSupport(world({ container: undefined }).env).support).toBe('unsupported');
    expect(pushSupport(world({ pushManager: false }).env).support).toBe('unsupported');
    expect(pushSupport(world({ notification: undefined, userAgent: IPHONE_SAFARI }).env)).toEqual({
      support: 'unsupported',
      iosHint: true,
    });
    expect(pushSupport(world({ userAgent: IPHONE_SAFARI, standalone: true }).env).iosHint).toBe(false);
    const ipad = world({ userAgent: 'Mozilla/5.0 (Macintosh) Version/18.0 Safari/605.1.15', touchPoints: 5 });
    expect(pushSupport(ipad.env).iosHint).toBe(true);
  });
});

describe('state', () => {
  it('is on with a subscription or an owed renewal, never after Off', async () => {
    const t = world();
    expect(await devicePushOn(t.env)).toBe(false);
    t.container.registered = true;
    expect(await devicePushOn(t.env)).toBe(false);
    t.storage.items.set(RENEW_KEY, '1');
    expect(pushRenewalPending(t.env)).toBe(true);
    expect(await devicePushOn(t.env)).toBe(true);
    t.storage.items.delete(RENEW_KEY);
    t.manager.existing(t.hub.key);
    expect(await devicePushOn(t.env)).toBe(true);
    t.storage.items.set(OFF_KEY, '1');
    expect(pushTurnedOff(t.env)).toBe(true);
    expect(await devicePushOn(t.env)).toBe(false);
  });

  it('is off when the browser fails or has no service workers, and a renewal needs the permission', async () => {
    const t = world({}, 'default');
    t.storage.items.set(RENEW_KEY, '1');
    expect(pushRenewalPending(t.env)).toBe(false);
    t.container.getRegistration.mockRejectedValueOnce(new Error('broken'));
    expect(await devicePushOn(t.env)).toBe(false);
    expect(await devicePushOn(world({ container: undefined }).env)).toBe(false);
    expect(pushRenewalPending(world({ notification: undefined }).env)).toBe(false);
  });

  it('reads no flag from a storage that fails or is missing', () => {
    const t = world();
    t.storage.items.set(OFF_KEY, '1');
    t.storage.failReads = true;
    expect(pushTurnedOff(t.env)).toBe(false);
    expect(pushTurnedOff(world({ storage: null }).env)).toBe(false);
  });

  it('names the current endpoint', async () => {
    const t = world();
    expect(await currentEndpoint(t.env)).toBeNull();
    t.container.registered = true;
    expect(await currentEndpoint(t.env)).toBeNull();
    t.manager.existing(t.hub.key, 'https://push.example/send/mine');
    expect(await currentEndpoint(t.env)).toBe('https://push.example/send/mine');
    t.manager.existing(t.hub.key, '');
    expect(await currentEndpoint(t.env)).toBeNull();
    t.manager.getSubscription.mockRejectedValueOnce(new Error('broken'));
    expect(await currentEndpoint(t.env)).toBeNull();
  });

  it('reads endpoint and keys of a subscription', () => {
    const t = world();
    expect(subscriptionBody(t.manager.existing(null) as unknown as PushSubscription)).toEqual({
      endpoint: 'https://push.example/send/old',
      keys: { p256dh: 'p256dh-key', auth: 'auth-key' },
    });
    for (const keys of [null, { auth: 'a' }, { p256dh: 'p' }]) {
      const subscription = new FakeSubscription(t.manager, 'https://push.example/x', null, keys);
      expect(subscriptionBody(subscription as unknown as PushSubscription)).toBeNull();
    }
    expect(subscriptionBody(new FakeSubscription(t.manager, '', null) as unknown as PushSubscription)).toBeNull();
  });
});

describe('enablePush', () => {
  it('asks for the permission, registers the worker, subscribes and posts in the language', async () => {
    const t = world({}, 'default');
    t.storage.items.set(OFF_KEY, '1');
    t.storage.items.set(RENEW_KEY, '1');
    await enablePush(t.env, 'de');
    expect(t.notification.requestPermission).toHaveBeenCalledOnce();
    expect(t.container.register).toHaveBeenCalledWith(WORKER_URL, WORKER_OPTIONS);
    expect(WORKER_OPTIONS).toEqual({ scope: '/', updateViaCache: 'none' });
    expect(t.manager.subscribe).toHaveBeenCalledWith({ userVisibleOnly: true, applicationServerKey: t.hub.key });
    expect(t.hub.rows).toMatchObject([{ endpoint: 'https://push.example/send/1', lang: 'de' }]);
    expect(t.storage.items.size).toBe(0);
  });

  it('keeps a subscription of the same key and replaces one of another key or without keys', async () => {
    const t = world();
    const same = t.manager.existing(t.hub.key);
    await enablePush(t.env, 'en');
    expect(t.manager.subscribe).not.toHaveBeenCalled();
    expect(same.unsubscribe).not.toHaveBeenCalled();
    expect(t.hub.rows).toMatchObject([{ endpoint: same.endpoint }]);

    const old = t.manager.existing(pushKey(1));
    old.unsubscribeFails = true;
    t.hub.failures.set('GET /v1/me/push-subscriptions', new HubError('unavailable', 503));
    await enablePush(t.env, 'en');
    expect(old.unsubscribe).toHaveBeenCalled();
    expect(t.manager.current?.endpoint).toBe('https://push.example/send/1');

    const keyless = new FakeSubscription(t.manager, 'https://push.example/send/keyless', t.hub.key, null);
    t.manager.current = keyless;
    await enablePush(t.env, 'en');
    expect(keyless.unsubscribe).toHaveBeenCalled();
    expect(t.manager.current?.endpoint).toBe('https://push.example/send/2');
  });

  it('refuses without the permission and touches nothing', async () => {
    const t = world({}, 'denied');
    t.storage.items.set(OFF_KEY, '1');
    await expect(enablePush(t.env, 'en')).rejects.toEqual(new PushError('push_denied'));
    expect(t.container.register).not.toHaveBeenCalled();
    expect(t.storage.items.get(OFF_KEY)).toBe('1');
  });

  it('drops a subscription without keys or one the hub refused', async () => {
    const t = world();
    t.manager.nextKeys = null;
    await expect(enablePush(t.env, 'en')).rejects.toMatchObject({ code: 'push_invalid' });
    expect(t.manager.current).toBeNull();
    t.manager.nextKeys = { p256dh: 'p', auth: 'a' };
    t.hub.failures.set('POST /v1/me/push-subscriptions', new HubError('request_invalid', 400));
    await expect(enablePush(t.env, 'en')).rejects.toMatchObject({ code: 'request_invalid' });
    expect(t.manager.current).toBeNull();
  });

  it('ignores a failed unsubscribe of a refused subscription', async () => {
    const t = world();
    t.manager.subscribe.mockImplementationOnce(async () => {
      const made = new FakeSubscription(t.manager, 'https://push.example/x', t.hub.key, null);
      made.unsubscribeFails = true;
      return made;
    });
    await expect(enablePush(t.env, 'en')).rejects.toMatchObject({ code: 'push_invalid' });
    t.manager.subscribe.mockImplementationOnce(async () => {
      const made = new FakeSubscription(t.manager, 'https://push.example/y', t.hub.key);
      made.unsubscribeFails = true;
      return made;
    });
    t.hub.failures.set('POST /v1/me/push-subscriptions', new HubError('unavailable', 503));
    await expect(enablePush(t.env, 'en')).rejects.toMatchObject({ code: 'unavailable' });
  });

  it('ends without effect when push was switched off meanwhile', async () => {
    const t = world({}, 'default');
    const queued = enablePush(t.env, 'en');
    const off = disablePush(t.env);
    await Promise.all([queued, off]);
    expect(t.notification.requestPermission).not.toHaveBeenCalled();

    let answer!: (value: NotificationPermission) => void;
    t.notification.requestPermission.mockImplementationOnce(
      () => new Promise<NotificationPermission>((resolve) => (answer = resolve)),
    );
    const asking = enablePush(t.env, 'en');
    await vi.waitFor(() => expect(t.notification.requestPermission).toHaveBeenCalled());
    const offAgain = disablePush(t.env);
    answer('granted');
    await Promise.all([asking, offAgain]);
    expect(t.container.register).not.toHaveBeenCalled();
    expect(t.storage.items.get(OFF_KEY)).toBe('1');
  });
});

describe('disablePush', () => {
  it('deletes the hub row, unsubscribes and stores Off', async () => {
    const t = world();
    await enablePush(t.env, 'en');
    t.storage.items.set(RENEW_KEY, '1');
    const subscription = t.manager.current!;
    await disablePush(t.env);
    expect(t.hub.rows).toEqual([]);
    expect(subscription.unsubscribe).toHaveBeenCalled();
    expect(t.storage.items.get(OFF_KEY)).toBe('1');
    expect(t.storage.items.has(RENEW_KEY)).toBe(false);
  });

  it('stores Off without a worker or a subscription, and never registers one', async () => {
    const t = world();
    await disablePush(t.env);
    t.container.registered = true;
    await disablePush(t.env);
    expect(t.container.register).not.toHaveBeenCalled();
    expect(t.hub.calls).toEqual([]);
    expect(t.storage.items.get(OFF_KEY)).toBe('1');
    await disablePush(world({ container: undefined, storage: null }).env);
  });

  it('unsubscribes even when the hub refuses, and reports the refusal', async () => {
    const t = world();
    await enablePush(t.env, 'en');
    const subscription = t.manager.current!;
    subscription.unsubscribeFails = true;
    t.hub.failures.set('GET /v1/me/push-subscriptions', new HubError('unavailable', 503));
    await expect(disablePush(t.env)).rejects.toMatchObject({ code: 'unavailable' });
    expect(subscription.unsubscribe).toHaveBeenCalled();
  });

  it('keeps going when the storage fails', async () => {
    const t = world();
    t.storage.failWrites = true;
    await disablePush(t.env);
    expect(t.storage.items.size).toBe(0);
  });
});

describe('resyncPush', () => {
  it('posts the subscription again in the current language', async () => {
    const t = world();
    await enablePush(t.env, 'en');
    t.storage.items.set(RENEW_KEY, '1');
    await resyncPush(t.env, 'de');
    expect(t.hub.rows).toMatchObject([{ lang: 'de' }]);
    expect(t.manager.subscribe).toHaveBeenCalledOnce();
    expect(t.storage.items.has(RENEW_KEY)).toBe(false);
  });

  it('posts a subscription the hub still lists, in the current language', async () => {
    const t = world();
    await enablePush(t.env, 'en');
    await resyncPush(t.env, 'de');
    expect(t.hub.calls.slice(-3)).toEqual([
      'GET /v1/me/push-subscriptions',
      'GET /v1/push/key',
      'POST /v1/me/push-subscriptions',
    ]);
    expect(t.hub.rows).toMatchObject([{ lang: 'de' }]);
    expect(t.manager.current).not.toBeNull();
  });

  it('follows a removal elsewhere: a subscription the hub no longer lists is dropped here, not posted again', async () => {
    const t = world();
    await enablePush(t.env, 'en');
    const mine = t.manager.current!;
    mine.unsubscribeFails = true;
    // removed in the settings of another device, or by the agent tool
    t.hub.rows = [];
    t.hub.calls = [];
    await resyncPush(t.env, 'de');
    expect(t.hub.calls).toEqual(['GET /v1/me/push-subscriptions']);
    expect(mine.unsubscribe).toHaveBeenCalled();
    expect(t.storage.items.get(OFF_KEY)).toBe('1');
    expect(t.hub.rows).toEqual([]);
    expect(await devicePushOn(t.env)).toBe(false);
  });

  it('does not check the list after a subscription change or while a renewal is owed', async () => {
    const t = world();
    t.container.registered = true;
    t.manager.existing(t.hub.key, 'https://push.example/send/changed');
    await resyncPush(t.env, 'en', true);
    expect(t.hub.calls).not.toContain('GET /v1/me/push-subscriptions');
    expect(t.hub.rows).toMatchObject([{ endpoint: 'https://push.example/send/changed' }]);
  });

  it('stops when push is switched off while the list is read, and reports a list that cannot be read', async () => {
    const t = world();
    await enablePush(t.env, 'en');
    const release = t.hub.hold('GET /v1/me/push-subscriptions');
    const resync = resyncPush(t.env, 'de');
    await vi.waitFor(() => expect(t.hub.calls.at(-1)).toBe('GET /v1/me/push-subscriptions'));
    t.storage.items.set(OFF_KEY, '1');
    release();
    await resync;
    // only the switch on read the key: the resync stopped before it
    expect(t.hub.calls.filter((call) => call === 'GET /v1/push/key')).toHaveLength(1);
    expect(t.manager.current).toBeNull();

    const u = world();
    await enablePush(u.env, 'en');
    u.hub.failures.set('GET /v1/me/push-subscriptions', new HubError('unavailable', 503));
    await expect(resyncPush(u.env, 'de')).rejects.toMatchObject({ code: 'unavailable' });
    expect(posts(u.hub)).toBe(1);
    expect(u.manager.current).not.toBeNull();
  });

  it('does nothing without service workers, push, a worker or a subscription', async () => {
    await resyncPush(world({ container: undefined }).env, 'en');
    await resyncPush(world({ pushManager: false }).env, 'en');
    const t = world();
    await resyncPush(t.env, 'en');
    t.container.registered = true;
    await resyncPush(t.env, 'en');
    expect(t.hub.calls).toEqual([]);
    expect(t.manager.subscribe).not.toHaveBeenCalled();
  });

  it('drops an owed renewal without the permission (granting it later is no opt-in)', async () => {
    const t = world({}, 'default');
    t.storage.items.set(RENEW_KEY, '1');
    await resyncPush(t.env, 'en');
    expect(t.storage.items.has(RENEW_KEY)).toBe(false);
    await resyncPush(world({ notification: undefined }).env, 'en');
  });

  it('ignores a subscription without keys', async () => {
    const t = world();
    t.container.registered = true;
    t.manager.current = new FakeSubscription(t.manager, 'https://push.example/x', t.hub.key, null);
    await resyncPush(t.env, 'en');
    expect(t.hub.calls).toEqual([]);
  });

  it('finishes an Off of another tab', async () => {
    const t = world();
    await enablePush(t.env, 'en');
    t.storage.items.set(OFF_KEY, '1');
    t.storage.items.set(RENEW_KEY, '1');
    const subscription = t.manager.current!;
    subscription.unsubscribeFails = true;
    t.hub.failures.set('GET /v1/me/push-subscriptions', new HubError('unavailable', 503));
    await resyncPush(t.env, 'en');
    expect(subscription.unsubscribe).toHaveBeenCalled();
    expect(t.storage.items.has(RENEW_KEY)).toBe(false);
    // without a subscription there is nothing left to finish
    await resyncPush(t.env, 'en');
    expect(t.manager.subscribe).toHaveBeenCalledOnce();
  });

  it('subscribes anew when the hub key changed and deletes the old row', async () => {
    const t = world();
    await enablePush(t.env, 'en');
    const old = t.manager.current!;
    old.unsubscribeFails = true;
    t.hub.key = pushKey(9);
    await resyncPush(t.env, 'de');
    expect(old.unsubscribe).toHaveBeenCalled();
    expect(t.manager.subscribe).toHaveBeenLastCalledWith({ userVisibleOnly: true, applicationServerKey: pushKey(9) });
    expect(t.hub.rows).toMatchObject([{ endpoint: 'https://push.example/send/2', lang: 'de' }]);
    expect(t.storage.items.has(RENEW_KEY)).toBe(false);
  });

  it('ignores a failed delete of the old row', async () => {
    const t = world();
    t.container.registered = true;
    const old = t.manager.existing(pushKey(1));
    t.hub.list(old.endpoint);
    const id = t.hub.rows[0]!.subscription_id;
    t.hub.failures.set(`DELETE /v1/me/push-subscriptions/${id}`, new HubError('unavailable', 503));
    await resyncPush(t.env, 'en');
    expect(t.manager.current?.endpoint).toBe('https://push.example/send/1');
    expect(t.hub.calls).toContain(`DELETE /v1/me/push-subscriptions/${id}`);
  });

  it('keeps the old subscription when the renewal cannot be remembered', async () => {
    const t = world();
    await enablePush(t.env, 'en');
    const old = t.manager.current!;
    t.hub.key = pushKey(9);
    t.storage.failWrites = true;
    await resyncPush(t.env, 'de');
    expect(old.unsubscribe).not.toHaveBeenCalled();
    expect(t.hub.rows).toMatchObject([{ endpoint: old.endpoint, lang: 'de' }]);
  });

  it('keeps a subscription whose key the browser does not tell', async () => {
    const t = world();
    t.container.registered = true;
    const unknown = t.manager.existing(null);
    t.hub.list(unknown.endpoint);
    await resyncPush(t.env, 'de');
    expect(unknown.unsubscribe).not.toHaveBeenCalled();
    expect(t.hub.rows).toMatchObject([{ endpoint: unknown.endpoint, lang: 'de' }]);
    const optionless = t.manager.existing(null, 'https://push.example/send/optionless');
    t.hub.list(optionless.endpoint);
    Object.defineProperty(optionless, 'options', { value: undefined });
    await resyncPush(t.env, 'de');
    expect(optionless.unsubscribe).not.toHaveBeenCalled();
    expect(t.hub.rows).toMatchObject([{ lang: 'de' }, { endpoint: optionless.endpoint, lang: 'de' }]);
  });

  it('subscribes anew for a key of another length', async () => {
    const t = world();
    t.container.registered = true;
    t.manager.current = new FakeSubscription(t.manager, 'https://push.example/short', new Uint8Array(3));
    t.hub.list('https://push.example/short');
    await resyncPush(t.env, 'en');
    expect(t.manager.subscribe).toHaveBeenCalledOnce();
  });

  it('finishes an owed renewal, and subscribes after a change the worker could not repair', async () => {
    const t = world();
    t.container.registered = true;
    t.storage.items.set(RENEW_KEY, '1');
    await resyncPush(t.env, 'en');
    expect(t.hub.rows).toHaveLength(1);
    expect(t.storage.items.has(RENEW_KEY)).toBe(false);

    const u = world();
    u.container.registered = true;
    await resyncPush(u.env, 'en', true);
    expect(u.hub.rows).toHaveLength(1);
  });

  it('owes the renewal while the key cannot be read', async () => {
    const t = world();
    t.container.registered = true;
    t.hub.failures.set('GET /v1/push/key', new HubError('unavailable', 503));
    await expect(resyncPush(t.env, 'en', true)).rejects.toMatchObject({ code: 'unavailable' });
    expect(t.storage.items.get(RENEW_KEY)).toBe('1');
  });

  it('refuses a new subscription without keys', async () => {
    const t = world();
    t.container.registered = true;
    t.manager.nextKeys = null;
    await expect(resyncPush(t.env, 'en', true)).rejects.toMatchObject({ code: 'push_invalid' });
  });

  it('stops when push is switched off while it waits for the hub', async () => {
    // during the key read
    const t = world();
    await enablePush(t.env, 'en');
    let release = t.hub.hold('GET /v1/push/key');
    let resync = resyncPush(t.env, 'de');
    await vi.waitFor(() => expect(t.hub.calls.at(-1)).toBe('GET /v1/push/key'));
    t.storage.items.set(OFF_KEY, '1');
    release();
    await resync;
    expect(t.hub.rows).toEqual([]);

    // during the post of an unchanged subscription
    const u = world();
    await enablePush(u.env, 'en');
    release = u.hub.hold('POST /v1/me/push-subscriptions');
    resync = resyncPush(u.env, 'de');
    // the second post: the first one was the switch on
    await vi.waitFor(() => expect(posts(u.hub)).toBe(2));
    u.storage.items.set(RENEW_KEY, '1');
    u.storage.items.set(OFF_KEY, '1');
    release();
    await resync;
    expect(u.storage.items.has(RENEW_KEY)).toBe(false);
    expect(u.manager.current).toBeNull();

    // during the post of a renewed subscription
    const v = world();
    v.container.registered = true;
    release = v.hub.hold('POST /v1/me/push-subscriptions');
    resync = resyncPush(v.env, 'en', true);
    await vi.waitFor(() => expect(v.hub.calls.at(-1)).toBe('POST /v1/me/push-subscriptions'));
    v.storage.items.set(OFF_KEY, '1');
    release();
    await resync;
    expect(v.manager.current).toBeNull();
    expect(v.storage.items.has(RENEW_KEY)).toBe(false);

    // during the post of an old subscription kept because the renewal could not be remembered
    const w = world();
    await enablePush(w.env, 'en');
    w.hub.key = pushKey(9);
    w.storage.failWrites = true;
    release = w.hub.hold('POST /v1/me/push-subscriptions');
    resync = resyncPush(w.env, 'de');
    await vi.waitFor(() => expect(posts(w.hub)).toBe(2));
    w.storage.items.set(OFF_KEY, '1');
    release();
    await resync;
    expect(w.manager.current).toBeNull();
  });

  it('ends without effect after an Off of this tab', async () => {
    const t = world();
    await enablePush(t.env, 'en');
    const resync = resyncPush(t.env, 'de');
    const off = disablePush(t.env);
    await Promise.all([resync, off]);
    expect(t.hub.rows).toEqual([]);

    const u = world();
    await enablePush(u.env, 'en');
    const release = u.hub.hold('GET /v1/push/key');
    const waiting = resyncPush(u.env, 'de');
    await vi.waitFor(() => expect(u.hub.calls.at(-1)).toBe('GET /v1/push/key'));
    const offAgain = disablePush(u.env);
    release();
    await Promise.all([waiting, offAgain]);
    expect(u.hub.rows).toEqual([]);
  });
});

describe('browserPush', () => {
  const page = (extra: Record<string, unknown> = {}) => ({
    localStorage: 'storage',
    matchMedia: () => ({ matches: false }),
    ...extra,
  });

  it('reads the page', () => {
    const client = { request: vi.fn() };
    vi.stubGlobal('navigator', { serviceWorker: 'container', userAgent: 'agent', maxTouchPoints: 5 });
    vi.stubGlobal('window', page({ PushManager: class {}, Notification: 'notification' }));
    expect(browserPush(client)).toMatchObject({
      client,
      container: 'container',
      pushManager: true,
      notification: 'notification',
      storage: 'storage',
      userAgent: 'agent',
      touchPoints: 5,
      standalone: false,
    });
    expect(browserPush(client).subtle).toBe(crypto.subtle);
  });

  it('notes what the page lacks and the installed app', () => {
    vi.stubGlobal('navigator', { userAgent: 'agent', standalone: true });
    const blocked = {};
    Object.defineProperty(blocked, 'localStorage', {
      get() {
        throw new Error('blocked');
      },
    });
    vi.stubGlobal('window', blocked);
    expect(browserPush({ request: vi.fn() })).toMatchObject({
      container: undefined,
      pushManager: false,
      notification: undefined,
      storage: null,
      touchPoints: 0,
      standalone: true,
    });
    vi.stubGlobal('navigator', { userAgent: 'agent' });
    vi.stubGlobal('window', page({ matchMedia: () => ({ matches: true }) }));
    expect(browserPush({ request: vi.fn() }).standalone).toBe(true);
  });
});
