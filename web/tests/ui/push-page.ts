// A page with push switched on, for the tests of the paths that end the session in this browser: the push worker is
// registered with a subscription, the page has the Push API, and the simulated hub lists the subscription's row and
// deletes it. `deletedAt` and `lastAt` name positions in the hub's request log, so a test can check that push was
// switched off while the session still existed.
import type { SimHub } from '../core/account/hub';
import { sha256, world } from '../core/push/fakes';

export const PUSH_ROW = 'push-row-1';
const LIST = 'GET /v1/me/push-subscriptions';
const DELETE = `DELETE /v1/me/push-subscriptions/${PUSH_ROW}`;

export function pushPage(hub: SimHub) {
  const t = world();
  t.container.registered = true;
  const subscription = t.manager.existing(t.hub.key, 'https://push.example/send/here');
  Object.defineProperty(navigator, 'serviceWorker', { configurable: true, value: t.container });
  Object.assign(window, { PushManager: class {}, Notification: t.notification });
  let deleted = false;
  hub.override.set(LIST, () => ({
    subscriptions: deleted
      ? []
      : [
          {
            subscription_id: PUSH_ROW,
            service: 'google',
            created_at: '2026-12-01T10:00:00.000Z',
            last_used_at: null,
            endpoint_sha256: sha256(subscription.endpoint),
          },
        ],
  }));
  hub.override.set(DELETE, () => {
    deleted = true;
    return {};
  });
  const index = (call: string) => hub.log.findIndex((entry) => `${entry.method} ${entry.target}` === call);
  const last = (prefix: string) =>
    hub.log.findLastIndex((entry) => `${entry.method} ${entry.target}`.startsWith(prefix));
  return {
    subscription,
    /** Whether push was switched off here: unsubscribed, the Off flag stored and the hub row deleted. */
    switchedOff: () =>
      subscription.unsubscribe.mock.calls.length > 0 &&
      window.localStorage.getItem('agent-push-off') === '1' &&
      deleted,
    /** The position of the hub row's deletion in the request log (-1: not deleted). */
    deletedAt: () => index(DELETE),
    /** The position of the last request starting with `prefix` (`METHOD target`) in the request log (-1: none). */
    lastAt: (prefix: string) => last(prefix),
    restore() {
      Reflect.deleteProperty(navigator, 'serviceWorker');
      Reflect.deleteProperty(window, 'PushManager');
      Reflect.deleteProperty(window, 'Notification');
      window.localStorage.removeItem('agent-push-off');
    },
  };
}
