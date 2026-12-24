// The push-only service worker (`public/sw.js`, delivered as `/sw.js`), run in a fake ServiceWorkerGlobalScope: it takes
// over at once, has no fetch handler and no cache but the short-lived record of a click, builds the notification text
// from the variant and language of the payload (a missing or malformed payload still shows a generic notification),
// sets the app badge, opens only pages of this origin on a click (router message first, then navigation or a new
// window) and reports a subscription change to the open windows.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import vm from 'node:vm';
import { describe, expect, it, vi } from 'vitest';
import { WEB_DIR } from '../../helpers';

const SOURCE = readFileSync(join(WEB_DIR, 'public', 'sw.js'), 'utf8');
const ORIGIN = 'https://agent.example';

type Listener = (event: Record<string, unknown>) => void;

interface FakeClient {
  url: string;
  focused?: boolean;
  focus: ReturnType<typeof vi.fn>;
  navigate?: ReturnType<typeof vi.fn>;
  postMessage: ReturnType<typeof vi.fn>;
}

function boot(options: { badge?: 'navigator' | 'registration' | 'none'; messageChannel?: boolean } = {}) {
  const listeners: Record<string, Listener> = {};
  const setAppBadge = vi.fn(async (_count: number) => undefined);
  const showNotification = vi.fn(async (_title: string, _options: Record<string, unknown>) => undefined);
  const subscribe = vi.fn(async () => ({}));
  const put = vi.fn(async (_url: string, _response: Response) => undefined);
  const cachesOpen = vi.fn(async (_name: string) => ({ put }));
  const clientList: FakeClient[] = [];
  const clients = {
    claim: vi.fn(async () => undefined),
    matchAll: vi.fn(async () => clientList),
    openWindow: vi.fn(async (_url: string) => null) as ReturnType<typeof vi.fn> | undefined,
  };
  const skipWaiting = vi.fn();
  const badge = options.badge ?? 'navigator';
  const self = {
    location: { origin: ORIGIN },
    addEventListener(type: string, listener: Listener) {
      listeners[type] = listener;
    },
    skipWaiting,
    clients,
    navigator: badge === 'navigator' ? { setAppBadge } : {},
    registration: {
      showNotification,
      pushManager: { subscribe },
      ...(badge === 'registration' ? { setAppBadge } : {}),
    },
  };
  const sandbox = {
    self,
    caches: { open: cachesOpen },
    URL,
    Response,
    MessageChannel: options.messageChannel === false ? undefined : MessageChannel,
    Promise,
    setTimeout,
    clearTimeout,
    Date,
    JSON,
    Object,
    Array,
    Number,
    Math,
  };
  vm.createContext(sandbox);
  vm.runInContext(SOURCE, sandbox);
  /** Dispatches an event and waits for what it handed to waitUntil. */
  const fire = async (type: string, event: Record<string, unknown> = {}) => {
    let pending: Promise<unknown> = Promise.resolve();
    listeners[type]!({
      ...event,
      waitUntil(promise: Promise<unknown>) {
        pending = promise;
      },
    });
    await pending;
  };
  return {
    listeners,
    fire,
    setAppBadge,
    showNotification,
    subscribe,
    put,
    cachesOpen,
    clientList,
    clients,
    skipWaiting,
  };
}

const pushEvent = (payload: unknown) => ({ data: { json: () => payload } });

describe('lifecycle', () => {
  it('takes over at once and has no fetch handler', async () => {
    const w = boot();
    expect(Object.keys(w.listeners).sort()).toEqual([
      'activate',
      'install',
      'notificationclick',
      'push',
      'pushsubscriptionchange',
    ]);
    w.listeners.install!({});
    expect(w.skipWaiting).toHaveBeenCalledOnce();
    await w.fire('activate');
    expect(w.clients.claim).toHaveBeenCalledOnce();
  });
});

describe('push', () => {
  const VARIANTS: [string, string, string, string, string][] = [
    ['done', 'Aufgabe fertig', 'Eine Aufgabe ist fertig.', 'Task done', 'A task is done.'],
    ['failed', 'Aufgabe gescheitert', 'Eine Aufgabe ist gescheitert.', 'Task failed', 'A task failed.'],
    [
      'answer',
      'Antwort nötig',
      'Eine Aufgabe wartet auf deine Antwort.',
      'Answer needed',
      'A task is waiting for your answer.',
    ],
    [
      'decision',
      'Entscheidung nötig',
      'Eine Aufgabe wartet auf eine Entscheidung von dir.',
      'Decision needed',
      'A task is waiting for your decision.',
    ],
    // an open deploy request waits for the person's approval (ADR-849 section 7)
    [
      'deploy',
      'Freigabe nötig',
      'Ein Produktions-Deploy wartet auf deine Freigabe.',
      'Approval needed',
      'A production deploy is waiting for your approval.',
    ],
    [
      'assigned',
      'Neue Aufgabe für dich',
      'Dir wurde eine Aufgabe zugewiesen.',
      'New task for you',
      'A task was assigned to you.',
    ],
    ['blocked', 'Aufgabe blockiert', 'Eine Aufgabe kommt nicht weiter.', 'Task blocked', 'A task cannot go on.'],
    ['reply', 'Neue Antwort', 'Zu einer Aufgabe gibt es eine Antwort.', 'New reply', 'There is a reply on a task.'],
    // a direct message from another member (ADR-1050); the push names neither the sender nor the text
    ['message', 'Neue Nachricht', 'Ein Mitglied hat dir geschrieben.', 'New message', 'A member wrote to you.'],
  ];

  it.each(VARIANTS)('shows %s in German and English', async (variant, deTitle, deBody, enTitle, enBody) => {
    const w = boot();
    const payload = {
      v: 1,
      kind: 'task.idle',
      variant,
      url: '/o/a/t/b',
      // `<kind>:<task_id>`: a newer notification of the same task replaces the older one
      tag: 'task.idle:b',
      notification_id: 'n1',
      unread: 3,
    };
    await w.fire('push', pushEvent({ ...payload, lang: 'de' }));
    await w.fire('push', pushEvent({ ...payload, lang: 'en' }));
    expect(w.showNotification.mock.calls).toEqual([
      [
        deTitle,
        {
          body: deBody,
          icon: '/icons/icon-192.png',
          badge: '/icons/icon-192.png',
          lang: 'de',
          data: { url: '/o/a/t/b' },
          tag: 'task.idle:b',
          renotify: true,
        },
      ],
      [enTitle, expect.objectContaining({ body: enBody, lang: 'en' })],
    ]);
    expect(w.setAppBadge.mock.calls).toEqual([[3], [3]]);
  });

  it.each([
    ['an unknown variant', pushEvent({ v: 1, variant: 'party', lang: 'de' }), 'Neue Meldung', 'de'],
    ['another version', pushEvent({ v: 2, variant: 'done', lang: 'en' }), 'New notification', 'en'],
    ['an inherited name', pushEvent({ v: 1, variant: 'toString' }), 'New notification', 'en'],
    ['a variant that is no text', pushEvent({ v: 1, variant: 7 }), 'New notification', 'en'],
    ['an array', pushEvent([1]), 'New notification', 'en'],
    ['null', pushEvent(null), 'New notification', 'en'],
    ['a malformed payload', { data: { json: () => JSON.parse('{') } }, 'New notification', 'en'],
    ['no payload', { data: null }, 'New notification', 'en'],
  ])('still shows a generic notification for %s', async (_name, event, body, lang) => {
    const w = boot();
    await w.fire('push', event);
    expect(w.showNotification).toHaveBeenCalledWith('agent.dfx.swiss', {
      body,
      icon: '/icons/icon-192.png',
      badge: '/icons/icon-192.png',
      lang,
      data: { url: '/app' },
    });
    expect(w.setAppBadge).not.toHaveBeenCalled();
  });

  it('sets the badge where the browser has one, never below zero, and ignores its failure', async () => {
    const w = boot({ badge: 'registration' });
    await w.fire('push', pushEvent({ v: 1, variant: 'done', unread: -2.5, tag: '' }));
    expect(w.setAppBadge).toHaveBeenCalledWith(0);
    expect(w.showNotification.mock.calls[0]![1]).not.toHaveProperty('tag');
    w.setAppBadge.mockRejectedValueOnce(new Error('no badge'));
    await w.fire('push', pushEvent({ v: 1, variant: 'done', unread: 4.7 }));
    expect(w.setAppBadge).toHaveBeenLastCalledWith(4);
    await w.fire('push', pushEvent({ v: 1, variant: 'done', unread: Infinity }));
    expect(w.setAppBadge).toHaveBeenCalledTimes(2);
    const none = boot({ badge: 'none' });
    await none.fire('push', pushEvent({ v: 1, variant: 'done', unread: 1 }));
    expect(none.showNotification).toHaveBeenCalledOnce();
  });
});

function client(url: string, extra: Partial<FakeClient> = {}): FakeClient {
  return { url, focus: vi.fn(async () => undefined), postMessage: vi.fn(), ...extra };
}

/** A client whose page answers the worker's message on the port. */
function answering(url: string, extra: Partial<FakeClient> = {}): FakeClient {
  const found = client(url, extra);
  found.postMessage.mockImplementation((_message: unknown, ports?: MessagePort[]) => {
    ports?.[0]?.postMessage('agent-push-open-ack');
  });
  return found;
}

const click = (data: unknown) => ({ notification: { close: vi.fn(), data } });

describe('notificationclick', () => {
  it('remembers the path, focuses the focused window and opens the path with its router', async () => {
    const w = boot();
    const other = client(`${ORIGIN}/a`);
    const focused = answering(`${ORIGIN}/b`, { focused: true, navigate: vi.fn() });
    w.clientList.push(other, focused);
    const event = click({ url: '/o/a/t/b?x=1#y' });
    await w.fire('notificationclick', event);
    expect(event.notification.close).toHaveBeenCalled();
    expect(w.cachesOpen).toHaveBeenCalledWith('agent-push-open');
    const [url, response] = w.put.mock.calls[0]!;
    expect(url).toMatch(new RegExp(`^${ORIGIN}/push-open/\\d+-0$`));
    const record = (await response.json()) as { url: string; id: string };
    expect(record.url).toBe('/o/a/t/b?x=1#y');
    expect(focused.focus).toHaveBeenCalled();
    expect(focused.postMessage).toHaveBeenCalledWith(
      { type: 'agent-push-open', url: '/o/a/t/b?x=1#y', id: record.id },
      [expect.anything()],
    );
    expect(focused.navigate).not.toHaveBeenCalled();
    expect(other.focus).not.toHaveBeenCalled();
    expect(w.clients.openWindow).not.toHaveBeenCalled();
  });

  it.each([
    ['another origin', 'https://evil.example/x'],
    ['a protocol-relative URL', '//evil.example/x'],
    ['a backslash', '/\\evil.example'],
    ['an empty URL', ''],
    ['no URL', 7],
    ['a URL that cannot be parsed', 'http://['],
  ])('opens the way into the app for %s', async (_name, url) => {
    const w = boot();
    await w.fire('notificationclick', click({ url }));
    expect(w.clients.openWindow).toHaveBeenCalledWith(`${ORIGIN}/app`);
  });

  it('opens the way into the app without data', async () => {
    const w = boot();
    await w.fire('notificationclick', click(undefined));
    await w.fire('notificationclick', click('text'));
    expect(w.clients.openWindow!.mock.calls).toEqual([[`${ORIGIN}/app`], [`${ORIGIN}/app`]]);
  });

  it('navigates a window that does not answer, and opens a new one when it cannot navigate', async () => {
    vi.useFakeTimers();
    try {
      const w = boot();
      const navigated = { focus: vi.fn() };
      const silent = client(`${ORIGIN}/a`, { navigate: vi.fn(async () => navigated) });
      w.clientList.push(silent);
      const done = w.fire('notificationclick', click({ url: '/o/a' }));
      await vi.advanceTimersByTimeAsync(600);
      await done;
      expect(silent.navigate).toHaveBeenCalledWith(`${ORIGIN}/o/a`);
      expect(navigated.focus).toHaveBeenCalled();

      silent.navigate = vi.fn(async () => null);
      const again = w.fire('notificationclick', click({ url: '/o/b' }));
      await vi.advanceTimersByTimeAsync(600);
      await again;

      silent.navigate = vi.fn(async () => {
        throw new Error('refused');
      });
      const refused = w.fire('notificationclick', click({ url: '/o/c' }));
      await vi.advanceTimersByTimeAsync(600);
      await refused;

      // the window shows the page already: no navigation, a new window instead
      const same = boot();
      same.clientList.push(client(`${ORIGIN}/o/a`, { navigate: vi.fn() }));
      const shown = same.fire('notificationclick', click({ url: '/o/a' }));
      await vi.advanceTimersByTimeAsync(600);
      await shown;
      expect(same.clients.openWindow).toHaveBeenCalledWith(`${ORIGIN}/o/a`);

      // Safari: no navigate, no openWindow
      const bare = boot();
      bare.clients.openWindow = undefined;
      const safari = client(`${ORIGIN}/x`, { focus: vi.fn(() => undefined) });
      bare.clientList.push(safari);
      const tapped = bare.fire('notificationclick', click({ url: '/o/a' }));
      await vi.advanceTimersByTimeAsync(600);
      await tapped;
      expect(safari.postMessage).toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  it('delivers when the focus fails, and without a message channel', async () => {
    const w = boot({ messageChannel: false });
    const window = client(`${ORIGIN}/a`, { focus: vi.fn(async () => Promise.reject(new Error('no focus'))) });
    w.clientList.push(window);
    await w.fire('notificationclick', click({ url: '/o/a' }));
    expect(window.postMessage).toHaveBeenCalledWith({ type: 'agent-push-open', url: '/o/a', id: expect.any(String) });
    expect(w.clients.openWindow).toHaveBeenCalledWith(`${ORIGIN}/o/a`);
  });

  it('skips windows of other origins, malformed ones and those without focus', async () => {
    const w = boot();
    w.clientList.push(client('https://evil.example/'), client('not a url'), {
      url: `${ORIGIN}/a`,
      postMessage: vi.fn(),
    } as unknown as FakeClient);
    await w.fire('notificationclick', click({ url: '/o/a' }));
    expect(w.clients.openWindow).toHaveBeenCalledWith(`${ORIGIN}/o/a`);
    const none = boot();
    none.clients.openWindow = undefined;
    await none.fire('notificationclick', click({ url: '/o/a' }));
  });

  it('opens even when the record cannot be stored, and gives every click its own record', async () => {
    const w = boot();
    w.put.mockRejectedValueOnce(new Error('quota'));
    await w.fire('notificationclick', click({ url: '/o/a' }));
    await w.fire('notificationclick', click({ url: '/o/b' }));
    expect(w.clients.openWindow).toHaveBeenCalledTimes(2);
    expect(w.put.mock.calls[1]![0]).toMatch(/-1$/);
  });
});

describe('pushsubscriptionchange', () => {
  it('subscribes again with the old key and tells every window', async () => {
    const w = boot();
    const a = client(`${ORIGIN}/a`);
    const b = client(`${ORIGIN}/b`);
    w.clientList.push(a, b);
    const key = new Uint8Array([4, 1]).buffer;
    await w.fire('pushsubscriptionchange', { oldSubscription: { options: { applicationServerKey: key } } });
    expect(w.subscribe).toHaveBeenCalledWith({ userVisibleOnly: true, applicationServerKey: key });
    for (const window of [a, b]) {
      expect(window.postMessage).toHaveBeenCalledWith({ type: 'agent-push-subscription-change' });
    }
  });

  it('only tells the windows when the browser subscribed already or no key is known', async () => {
    for (const event of [
      { newSubscription: {}, oldSubscription: { options: { applicationServerKey: new ArrayBuffer(1) } } },
      { oldSubscription: null },
      { oldSubscription: { options: null } },
      { oldSubscription: { options: { applicationServerKey: null } } },
    ]) {
      const w = boot();
      w.clientList.push(client(`${ORIGIN}/a`));
      await w.fire('pushsubscriptionchange', event);
      expect(w.subscribe).not.toHaveBeenCalled();
      expect(w.clientList[0]!.postMessage).toHaveBeenCalled();
    }
  });

  it('ignores a failed subscription and a failed lookup of the windows', async () => {
    const w = boot();
    w.subscribe.mockRejectedValueOnce(new Error('denied'));
    w.clients.matchAll.mockRejectedValueOnce(new Error('gone'));
    await w.fire('pushsubscriptionchange', {
      oldSubscription: { options: { applicationServerKey: new ArrayBuffer(1) } },
    });
    expect(w.subscribe).toHaveBeenCalled();
  });
});

describe('source', () => {
  it('has no fetch handler and no cache but the click record', () => {
    expect(SOURCE).not.toMatch(/addEventListener\(\s*'fetch'/);
    expect(SOURCE.match(/caches\s*\.\s*open\(/g)).toHaveLength(1);
    expect(SOURCE).toContain("const OPEN_CACHE = 'agent-push-open'");
  });
});
