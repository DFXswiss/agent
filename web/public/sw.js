/* Push-only service worker of agent.dfx.swiss, delivered by the hub as `/sw.js` (no-cache) and registered with
   scope `/` and `updateViaCache: 'none'`. It has no fetch handler and no asset or offline cache, so it never serves
   or keeps code: every page and chunk comes from the hub and passes its integrity check as before.

   - install / activate: a new version takes over at once.
   - push: the hub sends no text, only the kind of event (`variant`), the page to open and the language. The
     notification text comes from the table below (`message`: a direct message, ADR-1050; it names neither the sender
     nor the text). A payload that is missing or cannot be read still shows a generic
     notification (the subscription promises a visible notification for every push). `unread` sets the app badge
     where the browser supports it. The `tag` (`<kind>:<task_id>`) makes a newer notification of the same task
     replace the older one, and `renotify` alerts again for it.
   - notificationclick: opens only pages of this origin. The page is stored for a minute in the cache
     `agent-push-open` (the only cache of this worker), so a page that was asleep can still open it, then an open
     window is focused and asked to open the page with its router; without an answer it is navigated, and without a
     window a new one opens.
   - pushsubscriptionchange: subscribes again with the same key when the browser allows it and tells every open
     window, which then posts the subscription to the hub (this worker holds no session). */

const OPEN_CACHE = 'agent-push-open';
const OPEN_MESSAGE = 'agent-push-open';
const CHANGE_MESSAGE = 'agent-push-subscription-change';
const HOME = '/app';
const ICON = '/icons/icon-192.png';

const TEXTS = {
  de: {
    done: ['Aufgabe fertig', 'Eine Aufgabe ist fertig.'],
    failed: ['Aufgabe gescheitert', 'Eine Aufgabe ist gescheitert.'],
    answer: ['Antwort nötig', 'Eine Aufgabe wartet auf deine Antwort.'],
    decision: ['Entscheidung nötig', 'Eine Aufgabe wartet auf eine Entscheidung von dir.'],
    assigned: ['Neue Aufgabe für dich', 'Dir wurde eine Aufgabe zugewiesen.'],
    blocked: ['Aufgabe blockiert', 'Eine Aufgabe kommt nicht weiter.'],
    reply: ['Neue Antwort', 'Zu einer Aufgabe gibt es eine Antwort.'],
    laptop: ['Dein Laptop wird gebraucht', 'Eine Session möchte deinen Laptop.'],
    message: ['Neue Nachricht', 'Ein Mitglied hat dir geschrieben.'],
    no_access: ['Kein Abo nutzbar', 'Kein Abo deiner Organisation ist gerade nutzbar.'],
    deploy: ['Freigabe nötig', 'Ein Produktions-Deploy wartet auf deine Freigabe.'],
    generic: ['agent.dfx.swiss', 'Neue Meldung'],
  },
  en: {
    done: ['Task done', 'A task is done.'],
    failed: ['Task failed', 'A task failed.'],
    answer: ['Answer needed', 'A task is waiting for your answer.'],
    decision: ['Decision needed', 'A task is waiting for your decision.'],
    assigned: ['New task for you', 'A task was assigned to you.'],
    blocked: ['Task blocked', 'A task cannot go on.'],
    reply: ['New reply', 'There is a reply on a task.'],
    laptop: ['Your laptop is wanted', 'A session wants your laptop.'],
    message: ['New message', 'A member wrote to you.'],
    no_access: ['No subscription usable', 'No subscription of your organization is usable right now.'],
    deploy: ['Approval needed', 'A production deploy is waiting for your approval.'],
    generic: ['agent.dfx.swiss', 'New notification'],
  },
};

self.addEventListener('install', () => {
  self.skipWaiting();
});

self.addEventListener('activate', (event) => {
  event.waitUntil(self.clients.claim());
});

/** The payload as an object; anything else is an empty one. */
function readPayload(data) {
  try {
    const parsed = data ? data.json() : null;
    return parsed !== null && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed : {};
  } catch {
    return {};
  }
}

/** Title and body for the payload's language and variant; unknown values give the generic text. */
function notificationText(payload) {
  const texts = payload.lang === 'de' ? TEXTS.de : TEXTS.en;
  const variant = typeof payload.variant === 'string' && Object.hasOwn(texts, payload.variant) ? payload.variant : '';
  return payload.v === 1 && variant !== '' ? texts[variant] : texts.generic;
}

/** The app badge function of this browser, or null. */
function badgeSetter() {
  if (typeof self.navigator.setAppBadge === 'function') return self.navigator.setAppBadge.bind(self.navigator);
  if (typeof self.registration.setAppBadge === 'function') return self.registration.setAppBadge.bind(self.registration);
  return null;
}

self.addEventListener('push', (event) => {
  const payload = readPayload(event.data);
  const [title, body] = notificationText(payload);
  const options = {
    body,
    icon: ICON,
    badge: ICON,
    lang: payload.lang === 'de' ? 'de' : 'en',
    data: { url: typeof payload.url === 'string' && payload.url !== '' ? payload.url : HOME },
  };
  if (typeof payload.tag === 'string' && payload.tag !== '') {
    options.tag = payload.tag;
    options.renotify = true;
  }
  const tasks = [self.registration.showNotification(title, options)];
  const setBadge = badgeSetter();
  if (setBadge !== null && typeof payload.unread === 'number' && Number.isFinite(payload.unread)) {
    tasks.push(Promise.resolve(setBadge(Math.max(0, Math.floor(payload.unread)))).catch(() => undefined));
  }
  event.waitUntil(Promise.all(tasks));
});

/** Same-origin href and in-app path of a notification's `data.url`; anything else opens the way into the app (`/app`). */
function openTarget(raw) {
  const home = { href: new URL(HOME, self.location.origin).href, path: HOME };
  if (typeof raw !== 'string' || raw === '' || raw.includes('\\') || raw.startsWith('//')) return home;
  try {
    const target = new URL(raw, self.location.origin);
    if (target.origin !== self.location.origin) return home;
    return { href: target.href, path: `${target.pathname}${target.search}${target.hash}` };
  } catch {
    return home;
  }
}

/** One id per click, so a later click is not erased by an earlier one. */
let openSeq = 0;

/** Remembers the path for a minute, so a page that was asleep can still open it after the message was missed. */
function rememberOpen(path) {
  const id = `${Date.now()}-${openSeq}`;
  openSeq += 1;
  return caches
    .open(OPEN_CACHE)
    .then((cache) =>
      cache.put(
        new URL(`/push-open/${encodeURIComponent(id)}`, self.location.origin).href,
        new Response(JSON.stringify({ url: path, at: Date.now(), id }), {
          headers: { 'Content-Type': 'application/json' },
        }),
      ),
    )
    .catch(() => undefined)
    .then(() => id);
}

/** One same-origin window, preferably the focused one. */
function chosenClient(clientList) {
  let fallback = null;
  for (const client of clientList) {
    try {
      if (new URL(client.url).origin === self.location.origin && 'focus' in client) {
        if (client.focused === true) return client;
        if (fallback === null) fallback = client;
      }
    } catch {
      // a client with a malformed URL is skipped
    }
  }
  return fallback;
}

/** Asks `client` to open `path` with its router; resolves true when the page answered within half a second. */
function askClient(client, path, id) {
  if (typeof MessageChannel !== 'function') {
    client.postMessage({ type: OPEN_MESSAGE, url: path, id });
    return Promise.resolve(false);
  }
  const channel = new MessageChannel();
  client.postMessage({ type: OPEN_MESSAGE, url: path, id }, [channel.port2]);
  return new Promise((resolve) => {
    const timer = setTimeout(() => resolve(false), 500);
    channel.port1.onmessage = () => {
      clearTimeout(timer);
      resolve(true);
    };
  });
}

function openIn(client, href, path, id) {
  let current = null;
  try {
    current = new URL(client.url).href;
  } catch {
    current = null;
  }
  // Safari has no WindowClient.navigate: focus first, so a page that was asleep can receive the path
  const focused = client.focus();
  const deliver = () =>
    askClient(client, path, id).then((answered) => {
      if (answered) return undefined;
      if (current !== null && current !== href && typeof client.navigate === 'function') {
        return client
          .navigate(href)
          .then((navigated) => (navigated && 'focus' in navigated ? navigated.focus() : undefined))
          .catch(() => undefined);
      }
      return self.clients.openWindow ? self.clients.openWindow(href) : undefined;
    });
  return focused && typeof focused.then === 'function' ? focused.then(deliver, deliver) : deliver();
}

self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  const data = event.notification.data;
  const { href, path } = openTarget(data && typeof data === 'object' ? data.url : undefined);
  event.waitUntil(
    rememberOpen(path).then((id) =>
      self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then((clientList) => {
        const client = chosenClient(clientList);
        if (client !== null) return openIn(client, href, path, id);
        return self.clients.openWindow ? self.clients.openWindow(href) : undefined;
      }),
    ),
  );
});

/** The key the lost subscription was made with, when the browser still exposes it. */
function previousKey(event) {
  const old = event.oldSubscription;
  return old && old.options && old.options.applicationServerKey ? old.options.applicationServerKey : null;
}

// The hub accepts a subscription only with a signed-in session, which this worker does not hold: it subscribes again
// with the same key, then asks the open windows to post it (a window subscribes with the current key itself when this
// worker could not). With no window open, the next start of the app posts it.
self.addEventListener('pushsubscriptionchange', (event) => {
  const key = previousKey(event);
  const resubscribed =
    event.newSubscription || key === null
      ? Promise.resolve()
      : self.registration.pushManager
          .subscribe({ userVisibleOnly: true, applicationServerKey: key })
          .catch(() => undefined);
  event.waitUntil(
    resubscribed
      .then(() => self.clients.matchAll({ type: 'window', includeUncontrolled: true }))
      .then((clientList) => {
        for (const client of clientList) client.postMessage({ type: CHANGE_MESSAGE });
      })
      .catch(() => undefined),
  );
});
