// Push on a page with the worker (`core/push/open.ts`): the worker's update check and the resync on start, the
// subscription change, a clicked notification opened with the router (only paths of this origin, acknowledged on the
// port), the remembered path of a page that was asleep (newest, at most a minute old, removed once opened) and the end
// of listening.
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  CHANGE_MESSAGE,
  forgetPendingOpen,
  OPEN_ACK,
  OPEN_CACHE,
  OPEN_MESSAGE,
  pushPath,
  startPage,
  startPush,
  takePendingOpen,
} from '../../../src/core/push/open';
import { world } from './fakes';

const ORIGIN = 'https://agent.example';
const NOW = 1_800_000_000_000;

afterEach(() => {
  vi.unstubAllGlobals();
});

/** A cache storage in memory: records by URL, each a JSON text (or a body that is no JSON). */
class FakeCaches {
  readonly records = new Map<string, string | undefined>();
  failOpen = false;
  readonly opened: string[] = [];

  put(id: string, record: unknown) {
    this.records.set(`${ORIGIN}/push-open/${id}`, typeof record === 'string' ? record : JSON.stringify(record));
  }

  async open(name: string) {
    if (this.failOpen) throw new Error('no caches');
    this.opened.push(name);
    return {
      keys: async () => [...this.records.keys()].map((url) => ({ url })),
      match: async ({ url }: { url: string }) => {
        const text = this.records.get(url);
        return text === undefined ? undefined : { json: async () => JSON.parse(text) as unknown };
      },
      delete: async (request: { url: string } | string) =>
        this.records.delete(typeof request === 'string' ? request : request.url),
    };
  }
}

const storageOf = (caches: FakeCaches) => caches as unknown as CacheStorage;

describe('pushPath', () => {
  it('keeps paths of this origin only', () => {
    expect(pushPath('/o/a/t/b?x=1#c', ORIGIN)).toBe('/o/a/t/b?x=1#c');
    for (const url of [7, '', 'o/a', '//evil.example/x', '/\\evil', 'https://evil.example/', '/\t/evil.example/x']) {
      expect(pushPath(url, ORIGIN)).toBeNull();
    }
  });
});

describe('remembered paths', () => {
  it('takes the newest usable record and deletes the unusable ones', async () => {
    const caches = new FakeCaches();
    caches.put('old', { url: '/notifications', at: NOW - 20_000, id: 'old' });
    caches.put('new', { url: '/o/a/t/b', at: NOW - 10_000, id: 'new' });
    caches.put('older', { url: '/o/a', at: NOW - 30_000 });
    caches.put('stale', { url: '/o/a', at: NOW - 61_000, id: 'stale' });
    caches.put('future', { url: '/o/a', at: NOW + 1, id: 'future' });
    caches.put('foreign', { url: 'https://evil.example/', at: NOW, id: 'foreign' });
    caches.put('no-time', { url: '/o/a', at: 'now' });
    caches.put('infinite', { url: '/o/a', at: Infinity });
    caches.put('number', 5);
    caches.put('null', null);
    caches.put('broken', '{');
    caches.records.set(`${ORIGIN}/push-open/missing`, undefined);
    expect(await takePendingOpen(storageOf(caches), ORIGIN, NOW)).toEqual({ url: '/o/a/t/b', id: 'new' });
    expect(caches.opened).toEqual([OPEN_CACHE]);
    expect([...caches.records.keys()].map((url) => url.split('/').at(-1))).toEqual(['old', 'new', 'older']);
  });

  it('finds nothing without caches, records or a usable cache', async () => {
    expect(await takePendingOpen(undefined, ORIGIN, NOW)).toBeNull();
    const caches = new FakeCaches();
    expect(await takePendingOpen(storageOf(caches), ORIGIN, NOW)).toBeNull();
    caches.failOpen = true;
    expect(await takePendingOpen(storageOf(caches), ORIGIN, NOW)).toBeNull();
  });

  it('a record without an id is opened with an empty one', async () => {
    const caches = new FakeCaches();
    caches.put('x', { url: '/o/a', at: NOW });
    expect(await takePendingOpen(storageOf(caches), ORIGIN, NOW)).toEqual({ url: '/o/a', id: '' });
  });

  it('forgets one click', async () => {
    const caches = new FakeCaches();
    caches.put('a%2Fb', { url: '/o/a', at: NOW });
    caches.put('c', { url: '/o/a', at: NOW });
    await forgetPendingOpen(storageOf(caches), ORIGIN, 'a/b');
    expect([...caches.records.keys()]).toEqual([`${ORIGIN}/push-open/c`]);
    await forgetPendingOpen(storageOf(caches), ORIGIN, '');
    await forgetPendingOpen(undefined, ORIGIN, 'c');
    caches.failOpen = true;
    await forgetPendingOpen(storageOf(caches), ORIGIN, 'c');
    expect(caches.records.size).toBe(1);
  });
});

function started(options: { caches?: FakeCaches; container?: boolean } = {}) {
  const t = world(options.container === false ? { container: undefined } : {});
  t.container.registered = true;
  const navigate = vi.fn();
  const win = new EventTarget();
  const doc = Object.assign(new EventTarget(), { visibilityState: 'visible' as DocumentVisibilityState });
  const caches = options.caches ?? new FakeCaches();
  const stop = startPush({
    env: t.env,
    registration: t.container.registration,
    lang: 'de',
    navigate,
    origin: ORIGIN,
    win,
    doc,
    caches: storageOf(caches),
    now: () => NOW,
  });
  return { ...t, navigate, win, doc, caches, stop };
}

const message = (data: unknown, ports: { postMessage: (value: unknown) => void }[] = []) =>
  Object.assign(new Event('message'), { data, ports });

describe('startPush', () => {
  it('checks the worker for an update and posts the subscription again in the language', async () => {
    const t = started();
    t.hub.list(t.manager.existing(t.hub.key).endpoint);
    expect(t.container.registration.update).toHaveBeenCalledOnce();
    await vi.waitFor(() => expect(t.hub.rows).toMatchObject([{ lang: 'de' }]));
    t.stop();
  });

  it('ignores a failed update check and a failed resync', async () => {
    const t = world();
    t.container.registered = true;
    t.manager.existing(t.hub.key);
    t.container.registration.update.mockRejectedValueOnce(new Error('offline'));
    t.hub.failures.set('GET /v1/me/push-subscriptions', new HubError('unavailable', 503));
    const stop = startPush({
      env: t.env,
      registration: t.container.registration,
      lang: 'en',
      navigate: vi.fn(),
      origin: ORIGIN,
      win: new EventTarget(),
      doc: Object.assign(new EventTarget(), { visibilityState: 'hidden' as DocumentVisibilityState }),
      caches: undefined,
      now: () => NOW,
    });
    await vi.waitFor(() => expect(t.hub.calls).toEqual(['GET /v1/me/push-subscriptions']));
    stop();
  });

  it('listens to nothing without service workers', () => {
    const t = started({ container: false });
    expect(t.container.registration.update).toHaveBeenCalledOnce();
    expect(() => t.stop()).not.toThrow();
  });

  it('opens a clicked notification with the router and answers the worker', async () => {
    const t = started();
    const port = { postMessage: vi.fn() };
    // the pull of the start found nothing; the click's record arrives with the message
    await vi.waitFor(() => expect(t.caches.opened).toEqual([OPEN_CACHE]));
    await new Promise((resolve) => setTimeout(resolve, 0));
    t.caches.put('7', { url: '/o/a/t/b', at: NOW });
    t.container.dispatchEvent(message({ type: OPEN_MESSAGE, url: '/o/a/t/b', id: '7' }, [port]));
    expect(t.navigate).toHaveBeenCalledWith('/o/a/t/b');
    expect(port.postMessage).toHaveBeenCalledWith(OPEN_ACK);
    await vi.waitFor(() => expect(t.caches.records.size).toBe(0));
    t.container.dispatchEvent(message({ type: OPEN_MESSAGE, url: '/notifications', id: 7 }));
    expect(t.navigate).toHaveBeenLastCalledWith('/notifications');
    t.stop();
  });

  it('ignores other messages and paths of other origins', () => {
    const t = started();
    const port = { postMessage: vi.fn() };
    for (const data of [null, 'text', { type: 'other', url: '/o/a' }, { type: OPEN_MESSAGE, url: '//evil.example/' }]) {
      t.container.dispatchEvent(message(data, [port]));
    }
    expect(t.navigate).not.toHaveBeenCalled();
    expect(port.postMessage).not.toHaveBeenCalled();
    t.stop();
  });

  it('posts the subscription again after the worker reported a change', async () => {
    const t = started();
    await vi.waitFor(() => expect(t.manager.getSubscription).toHaveBeenCalled());
    t.container.dispatchEvent(message({ type: CHANGE_MESSAGE }));
    await vi.waitFor(() => expect(t.hub.rows).toHaveLength(1));
    t.hub.failures.set('GET /v1/push/key', new HubError('unavailable', 503));
    t.manager.current = null;
    t.container.dispatchEvent(message({ type: CHANGE_MESSAGE }));
    await vi.waitFor(() => expect(t.hub.calls.filter((call) => call === 'GET /v1/push/key')).toHaveLength(2));
    t.stop();
  });

  it('opens the path the worker remembered on start, when visible again and back from the page cache', async () => {
    const caches = new FakeCaches();
    caches.put('1', { url: '/o/a/t/1', at: NOW, id: '1' });
    const t = started({ caches });
    await vi.waitFor(() => expect(t.navigate).toHaveBeenCalledWith('/o/a/t/1'));
    await vi.waitFor(() => expect(caches.records.size).toBe(0));

    caches.put('2', { url: '/o/a/t/2', at: NOW, id: '2' });
    t.doc.visibilityState = 'hidden';
    t.doc.dispatchEvent(new Event('visibilitychange'));
    t.win.dispatchEvent(Object.assign(new Event('pageshow'), { persisted: false }));
    t.doc.visibilityState = 'visible';
    t.doc.dispatchEvent(new Event('visibilitychange'));
    await vi.waitFor(() => expect(t.navigate).toHaveBeenLastCalledWith('/o/a/t/2'));

    caches.put('3', { url: '/o/a/t/3', at: NOW, id: '3' });
    t.win.dispatchEvent(Object.assign(new Event('pageshow'), { persisted: true }));
    await vi.waitFor(() => expect(t.navigate).toHaveBeenLastCalledWith('/o/a/t/3'));
    expect(t.navigate).toHaveBeenCalledTimes(3);
    t.stop();
  });

  it('opens nothing once stopped', async () => {
    const caches = new FakeCaches();
    caches.put('1', { url: '/o/a/t/1', at: NOW, id: '1' });
    const t = started({ caches });
    t.stop();
    await vi.waitFor(() => expect(caches.opened).toEqual([OPEN_CACHE]));
    await new Promise((resolve) => setTimeout(resolve, 0));
    t.container.dispatchEvent(message({ type: OPEN_MESSAGE, url: '/o/a' }));
    t.doc.dispatchEvent(new Event('visibilitychange'));
    t.win.dispatchEvent(Object.assign(new Event('pageshow'), { persisted: true }));
    expect(t.navigate).not.toHaveBeenCalled();
    expect(caches.records.size).toBe(1);
  });
});

describe('startPage', () => {
  it('starts push on the page itself', () => {
    const container = Object.assign(new EventTarget(), { getRegistration: vi.fn(async () => undefined) });
    vi.stubGlobal('navigator', { serviceWorker: container, userAgent: 'agent' });
    const win = Object.assign(new EventTarget(), {
      location: { origin: ORIGIN },
      localStorage: null,
      PushManager: class {},
      Notification: { permission: 'default' },
    });
    vi.stubGlobal('window', win);
    vi.stubGlobal('document', Object.assign(new EventTarget(), { visibilityState: 'hidden' }));
    vi.stubGlobal('caches', undefined);
    const registration = { update: vi.fn(async () => undefined) } as unknown as ServiceWorkerRegistration;
    const navigate = vi.fn();
    const stop = startPage({ request: vi.fn() }, registration, 'en', navigate);
    expect(registration.update).toHaveBeenCalledOnce();
    container.dispatchEvent(message({ type: OPEN_MESSAGE, url: '/o/a' }));
    expect(navigate).toHaveBeenCalledWith('/o/a');
    stop();
  });
});
