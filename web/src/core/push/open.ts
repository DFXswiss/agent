// Push on a page whose browser has the push worker registered (loaded on demand by `ui/push/start.ts`, so it is not
// part of the first load):
//
// - the worker is checked for a new version (`registration.update()`; `/sw.js` is delivered `no-cache` and
//   registered with `updateViaCache: 'none'`) and the subscription is posted again (`resyncPush`), so the hub has it
//   with the interface language;
// - `agent-push-subscription-change` from the worker posts the subscription again (subscribing anew if the worker
//   could not);
// - `agent-push-open` from the worker (a click on a notification) opens the path with the app's router and answers on
//   the message port, so the worker does not load the page again. The path the worker remembered in the cache
//   `agent-push-open` is opened on start, when the page becomes visible again and when it returns from the
//   back-forward cache – a page that was asleep missed the message. Only paths of this origin are opened, and a record
//   older than a minute is dropped.
import type { PushClient, PushLang } from './api';
import { browserPush, type PushEnv, resyncPush } from './device';

export const OPEN_CACHE = 'agent-push-open';
export const OPEN_MESSAGE = 'agent-push-open';
export const OPEN_ACK = 'agent-push-open-ack';
export const CHANGE_MESSAGE = 'agent-push-subscription-change';
export const OPEN_MAX_AGE_MS = 60_000;

/**
 * The in-app path of `url` (path, query and hash), or null when it is not a path of `origin`. The origin is compared
 * after parsing: the parser drops tabs and line breaks, so `/<tab>/host` would name another origin.
 */
export function pushPath(url: unknown, origin: string): string | null {
  if (typeof url !== 'string' || !url.startsWith('/') || url.startsWith('//') || url.includes('\\')) return null;
  const parsed = new URL(url, origin);
  return parsed.origin === origin ? `${parsed.pathname}${parsed.search}${parsed.hash}` : null;
}

const recordUrl = (origin: string, id: string): string => new URL(`/push-open/${encodeURIComponent(id)}`, origin).href;

interface Pending {
  readonly url: string;
  readonly id: string;
  readonly at: number;
}

/** The newest usable path the worker remembered; unusable records are deleted, the usable one stays until opened. */
export async function takePendingOpen(
  storage: CacheStorage | undefined,
  origin: string,
  now: number,
): Promise<{ readonly url: string; readonly id: string } | null> {
  if (storage === undefined) return null;
  try {
    const cache = await storage.open(OPEN_CACHE);
    let best: Pending | null = null;
    for (const request of await cache.keys()) {
      const record: unknown = await cache
        .match(request)
        .then((response) => response?.json())
        .catch(() => null);
      const fields = record !== null && typeof record === 'object' ? (record as Record<string, unknown>) : {};
      const at = typeof fields.at === 'number' && Number.isFinite(fields.at) ? fields.at : null;
      const path = pushPath(fields.url, origin);
      if (at === null || path === null || now - at > OPEN_MAX_AGE_MS || at > now) {
        await cache.delete(request);
        continue;
      }
      if (best === null || at > best.at) best = { url: path, id: typeof fields.id === 'string' ? fields.id : '', at };
    }
    return best === null ? null : { url: best.url, id: best.id };
  } catch {
    return null;
  }
}

/** Drops the record of one click; a newer click lives under another key and stays. */
export async function forgetPendingOpen(storage: CacheStorage | undefined, origin: string, id: string): Promise<void> {
  if (storage === undefined || id === '') return;
  try {
    const cache = await storage.open(OPEN_CACHE);
    await cache.delete(recordUrl(origin, id));
  } catch {
    // nothing to forget
  }
}

type Listeners = Pick<EventTarget, 'addEventListener' | 'removeEventListener'>;

export interface StartInput {
  readonly env: PushEnv;
  /** The push worker's registration (only its update check is used). */
  readonly registration: { update(): Promise<unknown> };
  readonly lang: PushLang;
  /** The app router's navigation. */
  readonly navigate: (path: string) => void;
  readonly origin: string;
  readonly win: Listeners;
  readonly doc: Listeners & { readonly visibilityState: DocumentVisibilityState };
  readonly caches: CacheStorage | undefined;
  readonly now: () => number;
}

/** Starts push on the page (module comment); returns the function that stops listening. */
export function startPush(input: StartInput): () => void {
  const { env, origin, caches, navigate } = input;
  const container = env.container;
  let live = true;
  input.registration.update().catch(() => undefined);
  resyncPush(env, input.lang).catch(() => undefined);
  if (container === undefined) return () => undefined;
  const open = (path: string, id: string) => {
    if (!live) return;
    navigate(path);
    void forgetPendingOpen(caches, origin, id);
  };
  const onMessage = (event: Event) => {
    const { data, ports } = event as MessageEvent<unknown>;
    const fields = data !== null && typeof data === 'object' ? (data as Record<string, unknown>) : {};
    if (fields.type === CHANGE_MESSAGE) {
      resyncPush(env, input.lang, true).catch(() => undefined);
      return;
    }
    const path = pushPath(fields.url, origin);
    if (fields.type !== OPEN_MESSAGE || path === null) return;
    open(path, typeof fields.id === 'string' ? fields.id : '');
    ports[0]?.postMessage(OPEN_ACK);
  };
  const pull = () =>
    void takePendingOpen(caches, origin, input.now()).then((pending) => {
      if (pending !== null) open(pending.url, pending.id);
    });
  const onVisible = () => {
    if (input.doc.visibilityState === 'visible') pull();
  };
  const onPageShow = (event: Event) => {
    if ((event as PageTransitionEvent).persisted) pull();
  };
  container.addEventListener('message', onMessage);
  input.doc.addEventListener('visibilitychange', onVisible);
  input.win.addEventListener('pageshow', onPageShow);
  pull();
  return () => {
    live = false;
    container.removeEventListener('message', onMessage);
    input.doc.removeEventListener('visibilitychange', onVisible);
    input.win.removeEventListener('pageshow', onPageShow);
  };
}

/** `startPush` on the page itself. */
export function startPage(
  client: PushClient,
  registration: ServiceWorkerRegistration,
  lang: PushLang,
  navigate: (path: string) => void,
): () => void {
  return startPush({
    env: browserPush(client),
    registration,
    lang,
    navigate,
    origin: window.location.origin,
    win: window,
    doc: document,
    caches: globalThis.caches,
    now: Date.now,
  });
}
