// Push notifications of this browser (the consent is per device; the subscriptions live on the hub, `api.ts`):
//
// - `pushSupport`: what the browser offers – `unsupported` (no service worker or Push API), `denied` (notifications
//   blocked), else `ready` – and whether it is an iPhone outside the installed app (Safari offers push only there).
// - `devicePushOn`: whether this browser has a subscription (or owes a renewal) and was not switched off.
// - `enablePush`: only on the user's click – asks for the permission, registers `/sw.js` (scope `/`,
//   `updateViaCache: 'none'`), subscribes with the hub's key and posts the subscription.
// - `disablePush`: deletes the hub's row of this browser's endpoint, unsubscribes and stores the Off flag that every
//   later resync respects (also in other tabs).
// - `resyncPush`: on every app start with a registered worker – posts the subscription again (the language follows the
//   interface) unless the hub no longer lists it (removed on purpose elsewhere: this browser then switches off without
//   posting), subscribes anew when the hub's key changed (the push service refuses sends for a subscription bound to
//   the old key) and finishes a renewal a failure left behind. It never asks for a permission and never registers the
//   worker: without a subscription it changes nothing, so granting a permission later is no opt-in.
//
// The operations of a page run one after another (a queue); switching off bumps an epoch, so an operation queued
// before it ends without effect.
import {
  deleteByEndpoint,
  endpointSha256,
  fetchPushKey,
  listSubscriptions,
  postSubscription,
  type PushClient,
  type PushLang,
  type SubscriptionBody,
} from './api';

/** The parts of `localStorage` the flags need. */
export interface FlagStorage {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
}

export interface NotificationAccess {
  readonly permission: NotificationPermission;
  requestPermission(): Promise<NotificationPermission>;
}

/** The browser as the push code sees it (`browserPush` gives the page's own). */
export interface PushEnv {
  readonly client: PushClient;
  /** `navigator.serviceWorker`, absent without service workers. */
  readonly container: ServiceWorkerContainer | undefined;
  /** Whether `PushManager` exists. */
  readonly pushManager: boolean;
  /** `Notification`, absent without notifications. */
  readonly notification: NotificationAccess | undefined;
  readonly storage: FlagStorage | null;
  readonly subtle: Pick<SubtleCrypto, 'digest'>;
  readonly userAgent: string;
  /** `navigator.maxTouchPoints` (0 without a touch screen). */
  readonly touchPoints: number;
  /** Whether the page runs as an installed app (`display-mode: standalone` or iOS `navigator.standalone`). */
  readonly standalone: boolean;
}

/** The refusals of switching push on that are not the hub's. */
export class PushError extends Error {
  readonly code: 'push_denied' | 'push_invalid';

  constructor(code: 'push_denied' | 'push_invalid') {
    super(code);
    this.name = 'PushError';
    this.code = code;
  }
}

export const WORKER_URL = '/sw.js';
export const WORKER_OPTIONS: RegistrationOptions = { scope: '/', updateViaCache: 'none' };
/** Set while a resubscription is owed (a key change or a subscription change the browser reported). */
export const RENEW_KEY = 'agent-push-renew';
/** Set by switching off (and by signing out), removed by switching on: no later resync undoes Off. */
export const OFF_KEY = 'agent-push-off';

function readFlag(env: PushEnv, key: string): boolean {
  try {
    return env.storage?.getItem(key) === '1';
  } catch {
    return false;
  }
}

/** Stores or removes a flag; whether the storage took the change. */
function writeFlag(env: PushEnv, key: string, on: boolean): boolean {
  if (env.storage === null) return false;
  try {
    if (on) env.storage.setItem(key, '1');
    else env.storage.removeItem(key);
    return true;
  } catch {
    return false;
  }
}

const granted = (env: PushEnv): boolean => env.notification?.permission === 'granted';

/** Whether this browser was switched off (shared by every tab). */
export const pushTurnedOff = (env: PushEnv): boolean => readFlag(env, OFF_KEY);

/** Whether a renewal is owed and can still finish (only while the permission is granted). */
export const pushRenewalPending = (env: PushEnv): boolean => granted(env) && readFlag(env, RENEW_KEY);

/**
 * Stock Safari on an iPhone, iPod or iPad (not Chrome, Firefox or Edge for iOS). Safari on iPadOS names itself a Mac;
 * a "Macintosh" with a touch screen (`navigator.maxTouchPoints` above 1) is an iPad.
 */
export function isIosSafari(userAgent: string, touchPoints = 0): boolean {
  const ios = /iPhone|iPod|iPad/i.test(userAgent) || (/Macintosh/i.test(userAgent) && touchPoints > 1);
  return ios && /Safari/i.test(userAgent) && !/CriOS|FxiOS|EdgiOS/i.test(userAgent);
}

export type Support = 'unsupported' | 'denied' | 'ready';

/** What the browser offers for push (module comment) and whether the iPhone hint applies. */
export function pushSupport(env: PushEnv): { readonly support: Support; readonly iosHint: boolean } {
  const iosHint = isIosSafari(env.userAgent, env.touchPoints) && !env.standalone;
  if (env.container === undefined || !env.pushManager || env.notification === undefined) {
    return { support: 'unsupported', iosHint };
  }
  return { support: env.notification.permission === 'denied' ? 'denied' : 'ready', iosHint };
}

async function registration(env: PushEnv): Promise<ServiceWorkerRegistration | undefined> {
  return env.container === undefined ? undefined : env.container.getRegistration('/');
}

/** Whether push is on for this browser (module comment); false whenever the lookup fails. */
export async function devicePushOn(env: PushEnv): Promise<boolean> {
  if (pushTurnedOff(env)) return false;
  try {
    const found = await registration(env);
    const subscription = found === undefined ? null : await found.pushManager.getSubscription();
    return subscription !== null || pushRenewalPending(env);
  } catch {
    return false;
  }
}

/** The endpoint of this browser's subscription, or null. */
export async function currentEndpoint(env: PushEnv): Promise<string | null> {
  try {
    const found = await registration(env);
    const subscription = found === undefined ? null : await found.pushManager.getSubscription();
    return subscription?.endpoint || null;
  } catch {
    return null;
  }
}

let queue: Promise<void> = Promise.resolve();
let epoch = 0;

function enqueue(op: () => Promise<void>): Promise<void> {
  const run = queue.then(op, op);
  queue = run.then(
    () => undefined,
    () => undefined,
  );
  return run;
}

/** Endpoint and keys of a subscription, or null when one is missing. */
export function subscriptionBody(subscription: PushSubscription): SubscriptionBody | null {
  const json = subscription.toJSON();
  const endpoint = json.endpoint;
  const p256dh = json.keys?.p256dh;
  const auth = json.keys?.auth;
  if (!endpoint || !p256dh || !auth) return null;
  return { endpoint, keys: { p256dh, auth } };
}

/** Whether a subscription was made with another key; false when the browser does not tell (no renewal every start). */
function keyDiffers(subscription: PushSubscription, key: Uint8Array): boolean {
  const raw = subscription.options?.applicationServerKey;
  if (raw === null || raw === undefined) return false;
  const stored = new Uint8Array(raw);
  return stored.length !== key.length || stored.some((byte, index) => byte !== key[index]);
}

/** Deletes the hub's row of a subscription (a failure is left to the hub's cleanup) and unsubscribes. */
async function dropSubscription(env: PushEnv, subscription: PushSubscription): Promise<void> {
  await deleteByEndpoint(env.client, env.subtle, subscription.endpoint).catch(() => undefined);
  await subscription.unsubscribe().catch(() => undefined);
}

async function subscribeAndPost(
  env: PushEnv,
  found: ServiceWorkerRegistration,
  key: Uint8Array<ArrayBuffer>,
  lang: PushLang,
): Promise<{ readonly subscription: PushSubscription; readonly body: SubscriptionBody }> {
  const subscription = await found.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key });
  const body = subscriptionBody(subscription);
  if (body === null) {
    await subscription.unsubscribe().catch(() => undefined);
    throw new PushError('push_invalid');
  }
  try {
    await postSubscription(env.client, body, lang);
  } catch (error) {
    await subscription.unsubscribe().catch(() => undefined);
    throw error;
  }
  return { subscription, body };
}

/** Switches push on for this browser (module comment); `push_denied` when the permission is not granted. */
export async function enablePush(env: PushEnv, lang: PushLang): Promise<void> {
  const started = epoch;
  await enqueue(async () => {
    if (started !== epoch) return;
    const container = env.container!;
    const permission = await env.notification!.requestPermission();
    if (permission !== 'granted') throw new PushError('push_denied');
    if (started !== epoch) return;
    writeFlag(env, OFF_KEY, false);
    await container.register(WORKER_URL, WORKER_OPTIONS);
    const found = await container.ready;
    const key = await fetchPushKey(env.client);
    const existing = await found.pushManager.getSubscription();
    const body = existing === null ? null : subscriptionBody(existing);
    if (existing !== null && body !== null && !keyDiffers(existing, key)) {
      await postSubscription(env.client, body, lang);
    } else {
      if (existing !== null) await dropSubscription(env, existing);
      await subscribeAndPost(env, found, key, lang);
    }
    writeFlag(env, RENEW_KEY, false);
  });
}

/** Switches push off for this browser (module comment); never registers the worker. */
export async function disablePush(env: PushEnv): Promise<void> {
  epoch += 1;
  // written at once as well: signing out waits only briefly for the queue
  writeFlag(env, RENEW_KEY, false);
  writeFlag(env, OFF_KEY, true);
  await enqueue(async () => {
    writeFlag(env, RENEW_KEY, false);
    const found = await registration(env);
    const subscription = found === undefined ? null : await found.pushManager.getSubscription();
    if (subscription === null) return;
    try {
      await deleteByEndpoint(env.client, env.subtle, subscription.endpoint);
    } finally {
      await subscription.unsubscribe().catch(() => undefined);
    }
  });
}

/**
 * Posts this browser's subscription again (module comment). `changed`: the worker reported a subscription change, so
 * a missing subscription means the worker could not subscribe again, not an Off – subscribe with the current key.
 */
export async function resyncPush(env: PushEnv, lang: PushLang, changed = false): Promise<void> {
  const started = epoch;
  await enqueue(async () => {
    if (started !== epoch || env.container === undefined || !env.pushManager) return;
    if (!granted(env)) {
      // without the permission the renewal cannot finish; granting it later is no opt-in
      writeFlag(env, RENEW_KEY, false);
      return;
    }
    const found = await registration(env);
    if (found === undefined) return;
    // Off in another tab, or an Off whose sign-out was cut short, shows only in the shared flag: finish it here
    const stopped = async (current: PushSubscription | null): Promise<boolean> => {
      if (started !== epoch) return true;
      if (!pushTurnedOff(env)) return false;
      writeFlag(env, RENEW_KEY, false);
      if (current !== null) await dropSubscription(env, current);
      return true;
    };
    const subscription = await found.pushManager.getSubscription();
    if (await stopped(subscription)) return;
    if (subscription === null && !changed && !pushRenewalPending(env)) return;
    const body = subscription === null ? null : subscriptionBody(subscription);
    if (subscription !== null && body === null) return;
    // A row the hub no longer lists was removed on purpose (in the settings of another device, or by the agent tool):
    // this browser follows – unsubscribed and switched off like Off, without a DELETE – and posts nothing that would
    // bring the row back. Not after a subscription change or while a renewal is owed: then the hub cannot know the
    // endpoint yet.
    if (subscription !== null && !changed && !pushRenewalPending(env)) {
      const own = await endpointSha256(env.subtle, subscription.endpoint);
      const listed = (await listSubscriptions(env.client)).some((device) => device.endpointSha256 === own);
      if (await stopped(subscription)) return;
      if (!listed) {
        writeFlag(env, OFF_KEY, true);
        await subscription.unsubscribe().catch(() => undefined);
        return;
      }
    }
    // owed before the key is read, so a failed read is tried again on the next start
    if (subscription === null) writeFlag(env, RENEW_KEY, true);
    const key = await fetchPushKey(env.client);
    if (await stopped(subscription)) return;
    if (subscription !== null && !keyDiffers(subscription, key)) {
      await postSubscription(env.client, body!, lang);
      if (!(await stopped(subscription))) writeFlag(env, RENEW_KEY, false);
      return;
    }
    // A browser subscribes with a new key only after the old subscription is gone. The flag lets the next start finish
    // a renewal that failed in between; without it, keep the old subscription rather than risk losing push.
    if (subscription !== null && !writeFlag(env, RENEW_KEY, true)) {
      await postSubscription(env.client, body!, lang);
      await stopped(subscription);
      return;
    }
    if (subscription !== null) await subscription.unsubscribe().catch(() => undefined);
    const next = await subscribeAndPost(env, found, key, lang);
    if (await stopped(next.subscription)) return;
    writeFlag(env, RENEW_KEY, false);
    if (body !== null && next.body.endpoint !== body.endpoint) {
      await deleteByEndpoint(env.client, env.subtle, body.endpoint).catch(() => undefined);
    }
  });
}

/** Storage that is null when the page may not use it. */
function pageStorage(): FlagStorage | null {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

/** The page's own browser for `client`. */
export function browserPush(client: PushClient): PushEnv {
  const nav = navigator as Navigator & { readonly standalone?: boolean };
  return {
    client,
    container: 'serviceWorker' in nav ? nav.serviceWorker : undefined,
    pushManager: 'PushManager' in window,
    notification: 'Notification' in window ? window.Notification : undefined,
    storage: pageStorage(),
    subtle: crypto.subtle,
    userAgent: nav.userAgent,
    touchPoints: nav.maxTouchPoints || 0,
    standalone: window.matchMedia?.('(display-mode: standalone)').matches === true || nav.standalone === true,
  };
}
