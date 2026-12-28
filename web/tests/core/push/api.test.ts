// The hub's push subscriptions (`core/push/api.ts`): the VAPID key, upsert, the list with the endpoint hashes, delete
// (`not_found` counts as done), the row of an endpoint found by its SHA-256 – and every malformed answer refused.
import { describe, expect, it } from 'vitest';
import { b64uEncode } from '../../../src/core/encoding/b64u';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  deleteByEndpoint,
  deleteSubscription,
  endpointSha256,
  fetchPushKey,
  listDevices,
  listSubscriptions,
  postSubscription,
  type PushClient,
} from '../../../src/core/push/api';
import { FakeHub, pushKey, sha256 } from './fakes';

const answering = (body: unknown): PushClient => ({ request: async () => body });
const BODY = { endpoint: 'https://push.example/send/a', keys: { p256dh: 'p', auth: 'a' } };

const ROW = {
  subscription_id: 's1',
  service: 'apple',
  created_at: '2026-12-01T10:00:00.000Z',
  last_used_at: '2026-12-02T10:00:00.000Z',
  endpoint_sha256: sha256('x'),
};

async function refused(promise: Promise<unknown>): Promise<void> {
  await expect(promise).rejects.toMatchObject({ code: 'unavailable' });
}

describe('fetchPushKey', () => {
  it('returns the 65 bytes of the uncompressed P-256 point', async () => {
    const hub = new FakeHub();
    expect(await fetchPushKey(hub)).toEqual(pushKey(7));
    expect(hub.calls).toEqual(['GET /v1/push/key']);
  });

  it('refuses a malformed answer', async () => {
    await refused(fetchPushKey(answering(null)));
    await refused(fetchPushKey(answering({ public_key: 7 })));
    await refused(fetchPushKey(answering({ public_key: b64uEncode(new Uint8Array(64)) })));
    const compressed = pushKey(1);
    compressed[0] = 2;
    await refused(fetchPushKey(answering({ public_key: b64uEncode(compressed) })));
  });
});

describe('postSubscription', () => {
  it('posts endpoint, keys and language and returns the ID', async () => {
    const hub = new FakeHub();
    const id = await postSubscription(hub, BODY, 'de');
    expect(hub.rows).toMatchObject([{ subscription_id: id, endpoint: BODY.endpoint, keys: BODY.keys, lang: 'de' }]);
    expect(await postSubscription(hub, BODY, 'en')).toBe(id);
    expect(hub.rows).toMatchObject([{ lang: 'en' }]);
  });

  it('refuses an answer without an ID', async () => {
    await refused(postSubscription(answering({}), BODY, 'en'));
    await refused(postSubscription(answering([]), BODY, 'en'));
  });
});

describe('listSubscriptions', () => {
  it('lists every device, newest first', async () => {
    const older = { ...ROW, subscription_id: 's0', created_at: '2026-11-01T10:00:00.000Z', last_used_at: null };
    expect(await listSubscriptions(answering({ subscriptions: [older, ROW] }))).toEqual([
      {
        id: 's1',
        service: 'apple',
        createdAt: Date.parse(ROW.created_at),
        lastUsedAt: Date.parse(ROW.last_used_at),
        endpointSha256: ROW.endpoint_sha256,
      },
      {
        id: 's0',
        service: 'apple',
        createdAt: Date.parse(older.created_at),
        lastUsedAt: null,
        endpointSha256: ROW.endpoint_sha256,
      },
    ]);
  });

  it.each([
    ['no list', {}],
    ['not an object', 'x'],
    ['a row that is no object', { subscriptions: [7] }],
    ['no ID', { subscriptions: [{ ...ROW, subscription_id: 1 }] }],
    ['no service', { subscriptions: [{ ...ROW, service: null }] }],
    ['no hash', { subscriptions: [{ ...ROW, endpoint_sha256: 1 }] }],
    ['an upper-case hash', { subscriptions: [{ ...ROW, endpoint_sha256: ROW.endpoint_sha256.toUpperCase() }] }],
    ['a bad time', { subscriptions: [{ ...ROW, created_at: 'yesterday' }] }],
    ['a bad last use', { subscriptions: [{ ...ROW, last_used_at: 5 }] }],
  ])('refuses %s', async (_name, body) => {
    await refused(listSubscriptions(answering(body)));
  });
});

describe('listDevices', () => {
  it('reads the first ones in the order of the hub, with its total and the row it names as the own one', async () => {
    const targets: string[] = [];
    const older = { ...ROW, subscription_id: 's0', created_at: '2026-11-01T10:00:00.000Z' };
    const own = { ...ROW, subscription_id: 's9' };
    const client: PushClient = {
      request: async (_method, target) => {
        targets.push(target);
        return { subscriptions: [older, ROW], total: 12, own: target.includes('endpoint_sha256') ? own : null };
      },
    };
    const found = await listDevices(client, 10, sha256('x'));
    expect(found.items.map((item) => item.id)).toEqual(['s0', 's1']);
    // also when it is none of the shown ones
    expect(found).toMatchObject({ total: 12, own: 's9' });
    // a browser without a subscription asks for no row of its own
    expect((await listDevices(client, 10, null)).own).toBeNull();
    expect(targets).toEqual([
      `/v1/me/push-subscriptions?limit=10&endpoint_sha256=${sha256('x')}`,
      '/v1/me/push-subscriptions?limit=10',
    ]);
  });

  it('refuses an answer without a total or without the own row', async () => {
    await refused(listDevices(answering({ subscriptions: [ROW], own: null }), 10, null));
    await refused(listDevices(answering({ subscriptions: [ROW], total: 1 }), 10, null));
  });
});

describe('deleteSubscription', () => {
  it('deletes the row and takes an unknown ID as deleted', async () => {
    const hub = new FakeHub();
    const id = await postSubscription(hub, BODY, 'en');
    await deleteSubscription(hub, id);
    expect(hub.rows).toEqual([]);
    await deleteSubscription(hub, id);
    expect(hub.calls.at(-1)).toBe(`DELETE /v1/me/push-subscriptions/${id}`);
  });

  it('passes every other failure on', async () => {
    const hub = new FakeHub();
    hub.failures.set('DELETE /v1/me/push-subscriptions/a%2Fb', new HubError('forbidden', 403));
    await expect(deleteSubscription(hub, 'a/b')).rejects.toMatchObject({ code: 'forbidden' });
    const broken: PushClient = { request: () => Promise.reject(new Error('network')) };
    await expect(deleteSubscription(broken, 'x')).rejects.toThrow('network');
  });
});

describe('endpoints by hash', () => {
  it('hashes the endpoint text as the hub does', async () => {
    expect(await endpointSha256(crypto.subtle, BODY.endpoint)).toBe(sha256(BODY.endpoint));
  });

  it('deletes the row of an endpoint and nothing else', async () => {
    const hub = new FakeHub();
    await postSubscription(hub, BODY, 'en');
    await postSubscription(hub, { ...BODY, endpoint: 'https://push.example/send/b' }, 'en');
    await deleteByEndpoint(hub, crypto.subtle, BODY.endpoint);
    expect(hub.rows.map((row) => row.endpoint)).toEqual(['https://push.example/send/b']);
    await deleteByEndpoint(hub, crypto.subtle, BODY.endpoint);
    expect(hub.calls.filter((call) => call.startsWith('DELETE'))).toHaveLength(1);
  });
});
