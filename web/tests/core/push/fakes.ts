// A fake browser and hub for the push tests: the hub's push endpoints in memory (`GET /v1/push/key`, the
// subscriptions of `/v1/me/push-subscriptions` with upsert by endpoint and `not_found` for an unknown ID), a push manager
// that subscribes like a browser (the same subscription for the same key, a new endpoint otherwise), a service worker
// container and a storage whose writes can fail.
import { createHash, webcrypto } from 'node:crypto';
import { vi } from 'vitest';
import { b64uEncode } from '../../../src/core/encoding/b64u';
import { HubError } from '../../../src/core/net/signedFetch';
import type { PushClient } from '../../../src/core/push/api';
import type { FlagStorage, PushEnv } from '../../../src/core/push/device';

export const pushKey = (seed: number): Uint8Array<ArrayBuffer> => {
  const key = new Uint8Array(65);
  key[0] = 4;
  key.fill(seed, 1);
  return key;
};

export const sha256 = (text: string): string => createHash('sha256').update(text).digest('hex');

export interface Row {
  readonly subscription_id: string;
  readonly service: string;
  readonly created_at: string;
  readonly last_used_at: string | null;
  readonly endpoint: string;
  readonly lang: string;
  readonly keys: unknown;
}

export class FakeHub implements PushClient {
  key = pushKey(7);
  rows: Row[] = [];
  calls: string[] = [];
  /** Makes the next request of `call` (`METHOD path`) fail with the error. */
  readonly failures = new Map<string, Error>();
  /** Holds the requests of `call` until the returned function is called. */
  readonly holds = new Map<string, Promise<void>>();
  private seq = 0;

  /** A row for an endpoint the browser subscribed before (the hub lists it). */
  list(endpoint: string): void {
    this.seq += 1;
    this.rows.push({
      subscription_id: `0190f000-0000-7000-8000-0000000000${String(this.seq).padStart(2, '0')}`,
      service: 'google',
      created_at: '2026-11-30T10:00:00.000Z',
      last_used_at: null,
      endpoint,
      lang: 'en',
      keys: {},
    });
  }

  hold(call: string): () => void {
    let release!: () => void;
    this.holds.set(
      call,
      new Promise<void>((resolve) => {
        release = resolve;
      }),
    );
    return () => {
      this.holds.delete(call);
      release();
    };
  }

  async request(method: string, target: string, options: { readonly body?: unknown } = {}): Promise<unknown> {
    const [path, query = ''] = target.split('?');
    const call = `${method} ${path}`;
    this.calls.push(call);
    await this.holds.get(call);
    const failure = this.failures.get(call);
    if (failure !== undefined) {
      this.failures.delete(call);
      throw failure;
    }
    if (call === 'GET /v1/push/key') return { public_key: b64uEncode(this.key) };
    if (call === 'GET /v1/me/push-subscriptions') {
      const rows = this.rows.map(({ endpoint, lang: _lang, keys: _keys, ...row }) => ({
        ...row,
        endpoint_sha256: sha256(endpoint),
      }));
      const asked = new URLSearchParams(query);
      if (asked.size === 0) return { subscriptions: rows };
      // with a parameter the newest rows come first, or the oldest when asked (`store.short_for`)
      const listed = asked.get('sort') === 'oldest' ? rows : [...rows].reverse();
      return {
        subscriptions: listed.slice(0, Number(asked.get('limit'))),
        total: rows.length,
        own: rows.find((row) => row.endpoint_sha256 === asked.get('endpoint_sha256')) ?? null,
      };
    }
    if (call === 'POST /v1/me/push-subscriptions') {
      const body = options.body as { endpoint: string; keys: unknown; lang: string };
      const found = this.rows.find((row) => row.endpoint === body.endpoint);
      if (found !== undefined) {
        this.rows = this.rows.map((row) => (row === found ? { ...row, lang: body.lang, keys: body.keys } : row));
        return { subscription_id: found.subscription_id };
      }
      this.seq += 1;
      const id = `0190f000-0000-7000-8000-00000000000${this.seq}`;
      this.rows.push({
        subscription_id: id,
        service: 'google',
        created_at: `2026-12-0${this.seq}T10:00:00.000Z`,
        last_used_at: null,
        endpoint: body.endpoint,
        lang: body.lang,
        keys: body.keys,
      });
      return { subscription_id: id };
    }
    const deleted = /^DELETE \/v1\/me\/push-subscriptions\/(.+)$/.exec(call);
    if (deleted !== null) {
      const before = this.rows.length;
      this.rows = this.rows.filter((row) => row.subscription_id !== decodeURIComponent(deleted[1]!));
      if (this.rows.length === before) throw new HubError('not_found', 404);
      return {};
    }
    throw new HubError('not_found', 404);
  }
}

export class FakeSubscription {
  readonly options: { readonly applicationServerKey: ArrayBuffer | null };
  unsubscribeFails = false;
  constructor(
    private readonly manager: FakeManager,
    readonly endpoint: string,
    key: Uint8Array<ArrayBuffer> | null,
    /** null: the browser gives no keys. */
    readonly keys: Record<string, string> | null = { p256dh: 'p256dh-key', auth: 'auth-key' },
  ) {
    this.options = { applicationServerKey: key === null ? null : key.slice().buffer };
  }
  toJSON() {
    return { endpoint: this.endpoint, keys: this.keys ?? undefined };
  }
  readonly unsubscribe = vi.fn(async () => {
    if (this.manager.current === this) this.manager.current = null;
    if (this.unsubscribeFails) throw new Error('unsubscribe failed');
    return true;
  });
}

export class FakeManager {
  current: FakeSubscription | null = null;
  seq = 0;
  /** Keys of the next subscription the browser makes (null: none, as a broken browser might omit them). */
  nextKeys: Record<string, string> | null = { p256dh: 'p256dh-key', auth: 'auth-key' };
  readonly subscribe = vi.fn(async (options: { applicationServerKey: Uint8Array<ArrayBuffer> }) => {
    this.seq += 1;
    this.current = new FakeSubscription(
      this,
      `https://push.example/send/${this.seq}`,
      options.applicationServerKey,
      this.nextKeys,
    );
    return this.current;
  });
  readonly getSubscription = vi.fn(async () => this.current);

  /** A subscription that exists already (made with `key`). */
  existing(key: Uint8Array<ArrayBuffer> | null, endpoint = 'https://push.example/send/old'): FakeSubscription {
    this.current = new FakeSubscription(this, endpoint, key);
    return this.current;
  }
}

export class FakeContainer extends EventTarget {
  readonly manager = new FakeManager();
  readonly registration = { pushManager: this.manager, update: vi.fn(async () => undefined) };
  registered = false;
  readonly register = vi.fn(async () => {
    this.registered = true;
    return this.registration;
  });
  readonly getRegistration = vi.fn(async () => (this.registered ? this.registration : undefined));
  get ready() {
    return Promise.resolve(this.registration);
  }
}

export class FakeStorage implements FlagStorage {
  readonly items = new Map<string, string>();
  failWrites = false;
  failReads = false;
  getItem(key: string) {
    if (this.failReads) throw new Error('storage');
    return this.items.get(key) ?? null;
  }
  setItem(key: string, value: string) {
    if (this.failWrites) throw new Error('storage');
    this.items.set(key, value);
  }
  removeItem(key: string) {
    if (this.failWrites) throw new Error('storage');
    this.items.delete(key);
  }
}

export interface World {
  readonly hub: FakeHub;
  readonly container: FakeContainer;
  readonly manager: FakeManager;
  readonly storage: FakeStorage;
  readonly notification: { permission: NotificationPermission; requestPermission: ReturnType<typeof vi.fn> };
  readonly env: PushEnv;
}

export function world(overrides: Partial<PushEnv> = {}, permission: NotificationPermission = 'granted'): World {
  const hub = new FakeHub();
  const container = new FakeContainer();
  const storage = new FakeStorage();
  const notification = {
    permission,
    requestPermission: vi.fn(async (): Promise<NotificationPermission> => {
      if (notification.permission === 'default') notification.permission = 'granted';
      return notification.permission;
    }),
  };
  const env: PushEnv = {
    client: hub,
    container: container as unknown as ServiceWorkerContainer,
    pushManager: true,
    notification,
    storage,
    subtle: webcrypto.subtle as SubtleCrypto,
    userAgent: 'Mozilla/5.0 (X11; Linux x86_64) Chrome/140.0 Safari/537.36',
    touchPoints: 0,
    standalone: false,
    ...overrides,
  };
  return { hub, container, manager: container.manager, storage, notification, env };
}
