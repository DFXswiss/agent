// Push on a signed-in page: only when this browser has the push worker registered (someone switched push on here) is
// the push code loaded (`core/push/open.ts`, a lazy chunk, 06-web.md section 12.2): it checks the worker for an update,
// posts the subscription again in the interface language and opens the page of a clicked notification with the router.
// A browser without the worker loads nothing. `pushSignOut` switches push off for this browser before a sign-out, at
// most `SIGN_OUT_WAIT_MS` long, so a slow hub never holds the sign-out up: the subscription is deleted at the hub while
// the session still exists, so no notifications of the account reach a browser that signed out. Every path that
// deliberately ends the person's session in this browser goes through it – `signOutHere` (push off, then sign out), or
// `pushSignOut` itself before a hub step that ends the session (removing the passkey of this session, withdrawing a
// registration, rejecting a passkey). Renewing the session of the same person keeps push on.
import { useEffect } from 'react';
import type { PushClient, PushLang } from '../../core/push/api';

export const SIGN_OUT_WAIT_MS = 3_000;

/** The push worker's registration of this page, or undefined (also without service workers). */
export function pushRegistration(): Promise<ServiceWorkerRegistration | undefined> {
  return navigator.serviceWorker?.getRegistration('/').catch(() => undefined) ?? Promise.resolve(undefined);
}

export function usePushStart(client: PushClient | null, lang: PushLang, navigate: (path: string) => void): void {
  useEffect(() => {
    if (client === null) return;
    let live = true;
    let stop = (): void => undefined;
    void pushRegistration().then((found) => {
      if (found === undefined || !live) return;
      // a plain module parameter, so the integrity check can read the import (HOT-47); a chunk that cannot be loaded
      // leaves the page without push until the next start
      return import('../../core/push/open')
        .then((push) => {
          if (live) stop = push.startPage(client, found, lang, navigate);
        })
        .catch(() => undefined);
    });
    return () => {
      live = false;
      stop();
    };
  }, [client, lang, navigate]);
}

type Badge = { setAppBadge?(count: number): Promise<void>; clearAppBadge?(): Promise<void> };

/**
 * The app badge of an installed app follows the unread count the page knows (`GET /v1/me`, live frames, marking read),
 * not only the pushes the worker shows; 0 clears it. Nothing where the browser has no badge.
 */
export function appBadge(count: number): void {
  const nav = navigator as Navigator & Badge;
  void (count > 0 ? nav.setAppBadge?.(count) : nav.clearAppBadge?.())?.catch(() => undefined);
}

/** Switches push off for this browser before a sign-out and clears the app badge (module comment). */
export async function pushSignOut(client: PushClient, wait = SIGN_OUT_WAIT_MS): Promise<void> {
  appBadge(0);
  if ((await pushRegistration()) === undefined) return;
  let timer: ReturnType<typeof setTimeout> | undefined;
  await Promise.race([
    import('../../core/push/device').then((push) => push.disablePush(push.browserPush(client))).catch(() => undefined),
    new Promise<void>((resolve) => {
      timer = setTimeout(resolve, wait);
    }),
  ]);
  clearTimeout(timer);
}

/** Switches push off for this browser, then ends the session here (module comment). */
export async function signOutHere(app: { readonly client: PushClient; signOut(): Promise<void> }): Promise<void> {
  await pushSignOut(app.client);
  await app.signOut();
}
