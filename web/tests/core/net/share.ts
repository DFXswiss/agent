// Test doubles of a browser profile's sharing (`core/net/shared.ts`): Web Locks with their queue (grants asynchronous
// and in request order, as in a browser: `ifAvailable` gets a lock only when it is free and nobody waits for it; `drop`
// frees a lock like a crashed page), a BroadcastChannel bus (delivery asynchronous, to every other open channel of the
// name, never to the sender) and the page's `freeze` and `resume` events.
import type { PageLifecycle, ShareChannel, ShareLocks } from '../../../src/core/net/shared';

const abortError = () => new DOMException('aborted', 'AbortError');

export class FakeLocks implements ShareLocks {
  readonly #held = new Map<string, object>();
  readonly #queues = new Map<string, (() => void)[]>();
  /** The page refuses Web Locks (every request fails before a grant). */
  refuse = false;

  holds(name: string): boolean {
    return this.#held.has(name);
  }

  waiting(name: string): number {
    return this.#queues.get(name)?.length ?? 0;
  }

  /** The holder's page crashed: the lock is free at once and goes to the next waiting request. */
  drop(name: string): void {
    this.#held.delete(name);
    this.#next(name);
  }

  request(
    name: string,
    options: { readonly ifAvailable?: boolean; readonly signal?: AbortSignal },
    callback: (lock: unknown) => Promise<void> | undefined,
  ): Promise<unknown> {
    if (this.refuse) return Promise.reject(new DOMException('denied', 'SecurityError'));
    return new Promise((resolve, reject) => {
      const grant = () => {
        const lock = {};
        this.#held.set(name, lock);
        void Promise.resolve()
          .then(() => callback(lock))
          .then((value) => {
            if (this.#held.get(name) === lock) {
              this.#held.delete(name);
              this.#next(name);
            }
            resolve(value);
          });
      };
      queueMicrotask(() => {
        if (options.signal?.aborted === true) return reject(abortError());
        // requests are granted in the order they were made: a free lock with waiting requests is theirs first
        if (!this.#held.has(name) && this.waiting(name) === 0) return grant();
        if (options.ifAvailable === true) return void Promise.resolve(callback(null)).then(resolve);
        const queue = this.#queues.get(name) ?? [];
        this.#queues.set(name, queue);
        const onAbort = () => {
          queue.splice(queue.indexOf(waiter), 1);
          reject(abortError());
        };
        const waiter = () => {
          options.signal?.removeEventListener('abort', onAbort);
          grant();
        };
        options.signal?.addEventListener('abort', onAbort, { once: true });
        queue.push(waiter);
      });
    });
  }

  #next(name: string): void {
    this.#queues.get(name)?.shift()?.();
  }
}

export class FakeChannel implements ShareChannel {
  onmessage: ((event: MessageEvent) => void) | null = null;
  closed = false;
  readonly #bus: FakeBus;
  readonly name: string;

  constructor(bus: FakeBus, name: string) {
    this.#bus = bus;
    this.name = name;
    bus.join(this);
  }

  postMessage(message: unknown): void {
    this.#bus.post(this, message);
  }

  close(): void {
    this.closed = true;
    this.#bus.leave(this);
  }
}

export class FakeBus {
  readonly #channels = new Set<FakeChannel>();
  /** Every message posted, in order, with the name of its channel. */
  readonly posted: [string, unknown][] = [];

  readonly channel = (name: string): FakeChannel => new FakeChannel(this, name);

  join(channel: FakeChannel): void {
    this.#channels.add(channel);
  }

  leave(channel: FakeChannel): void {
    this.#channels.delete(channel);
  }

  post(from: FakeChannel, message: unknown): void {
    this.posted.push([from.name, message]);
    const copy = structuredClone(message);
    for (const other of this.#channels) {
      if (other === from || other.name !== from.name) continue;
      queueMicrotask(() => {
        if (!other.closed) other.onmessage?.({ data: copy } as MessageEvent);
      });
    }
  }
}

export class FakeLifecycle implements PageLifecycle {
  readonly listeners = { freeze: new Set<() => void>(), resume: new Set<() => void>() };

  addEventListener(type: 'freeze' | 'resume', listener: () => void): void {
    this.listeners[type].add(listener);
  }

  removeEventListener(type: 'freeze' | 'resume', listener: () => void): void {
    this.listeners[type].delete(listener);
  }

  /** How many listeners are registered for both events. */
  get size(): number {
    return this.listeners.freeze.size + this.listeners.resume.size;
  }

  freeze(): void {
    for (const listener of [...this.listeners.freeze]) listener();
  }

  resume(): void {
    for (const listener of [...this.listeners.resume]) listener();
  }
}

/** Reads a response body in the background: its text so far, its end or its error. */
export function drain(response: Response): { text: string; done: boolean; error: unknown } {
  const state = { text: '', done: false, error: undefined as unknown };
  const reader = response.body!.getReader();
  const decoder = new TextDecoder();
  void (async () => {
    try {
      for (;;) {
        const { value, done } = await reader.read();
        if (done) {
          state.done = true;
          return;
        }
        state.text += decoder.decode(value, { stream: true });
      }
    } catch (error) {
      state.error = error;
    }
  })();
  return state;
}
