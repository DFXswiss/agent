// The live side of the signed-in browser (06-web.md sections 5.4b and 5.5): the channel of the active org watches no
// terminal (KONZEPT E-46), the mounted views read their newest page after `resync`, the frame `org` reads the profile
// again, and the Browser tab's context reads pulled events with the event reader without storing them.
import { IDBFactory } from 'fake-indexeddb';
import { describe, expect, it, vi } from 'vitest';
import { preparePrivateOrg } from '../../../src/core/account/genesis';
import { signIn } from '../../../src/core/account/login';
import { Prefs, type PrefStorage } from '../../../src/core/account/prefs';
import { register } from '../../../src/core/account/register';
import { AppSession } from '../../../src/core/account/session';
import type { LiveConnection, LiveWiring } from '../../../src/core/net/live';
import { namingKey } from '../../../src/core/org/unique-name';
import { Persist } from '../../../src/core/persist';
import { createStore } from '../../../src/core/store';
import { show } from '../../../src/core/store/focus';
import { FakeAuthenticator } from './authenticator';
import { CONFIG, HubFailure, ORIGIN, SimHub, T0 } from './hub';

class MemoryStorage implements PrefStorage {
  readonly items = new Map<string, string>();
  getItem(key: string) {
    return this.items.get(key) ?? null;
  }
  setItem(key: string, value: string) {
    this.items.set(key, value);
  }
  removeItem(key: string) {
    this.items.delete(key);
  }
}

async function setup() {
  const hub = new SimHub();
  const auth = new FakeAuthenticator();
  const store = createStore();
  const persist = await Persist.open(new IDBFactory());
  const wirings: LiveWiring[] = [];
  const live = vi.fn(async (wiring: LiveWiring): Promise<LiveConnection> => {
    wirings.push(wiring);
    return { channel: {} as never, stop: () => undefined };
  });
  const app = new AppSession({
    store,
    fetch: hub.fetch,
    config: CONFIG,
    rootKey: CONFIG.platform_root_key,
    persist,
    prefs: new Prefs(new MemoryStorage()),
    now: () => T0,
    live,
  });
  const invite = hub.addInvite();
  const registration = await register(app.anon, auth, invite);
  await app.begin(await signIn({ anon: app.anon, credentials: auth, origin: ORIGIN, now: () => T0 }));
  await app.unlock(registration.identity);
  const prepared = await preparePrivateOrg({
    userId: registration.userId,
    identity: registration.identity,
    displayName: 'Ada',
    locale: 'en',
    platformInviteId: await hub.idOf(invite),
    now: () => T0,
  });
  await app.client.request('POST', '/v1/orgs', { body: prepared.body });
  await app.installOrg(prepared);
  return { hub, app, store, wirings, org: prepared.org };
}

describe('live wiring of the app session', () => {
  it('watches no terminal and keeps no terminal context (KONZEPT E-46)', async () => {
    const { app, wirings, org } = await setup();
    app.activate(org);
    await vi.waitFor(() => expect(wirings).toHaveLength(1));
    expect(Object.keys(wirings[0]!)).not.toContain('terminals');
    expect('terminal' in app).toBe(false);
    expect('watchTerminal' in app).toBe(false);
  });

  it('makes the mounted views read their newest page after resync', async () => {
    const { app, store, wirings, org } = await setup();
    app.activate(org);
    await vi.waitFor(() => expect(wirings).toHaveLength(1));
    const refresh = vi.fn();
    const release = show(store, { scope: org, task: 't1', refresh });
    wirings[0]!.onFrame!('task', {});
    expect(refresh).not.toHaveBeenCalled();
    wirings[0]!.onFrame!('resync', { reason: 'buffer_overflow' });
    expect(refresh).toHaveBeenCalledTimes(1);
    release();
  });

  it('reads the profile again when the row of the org changed (its unique name, ADR-2813)', async () => {
    const { app, hub, store, wirings, org } = await setup();
    app.activate(org);
    await vi.waitFor(() => expect(wirings).toHaveLength(1));
    hub.orgNames.set(org, { unique_name: 'dfx', former_names: [] });
    wirings[0]!.onFrame!('org', { org_id: org });
    await vi.waitFor(() => expect(namingKey(store.getState().me.profile)).toBe(`${org}=dfx`));
    // a profile that cannot be read leaves the names as they are
    hub.override.set('GET /v1/me', new HubFailure(503, 'unavailable'));
    const asked = () => hub.log.filter((entry) => entry.target === '/v1/me').length;
    const before = asked();
    wirings[0]!.onFrame!('org', { org_id: org });
    await vi.waitFor(() => expect(asked()).toBe(before + 1));
    expect(namingKey(store.getState().me.profile)).toBe(`${org}=dfx`);
  });

  it.each([
    ['keeps the newer name when the answers of two frames arrive in reversed order', true, 'new'],
    ['takes the earlier answer when the later read fails', false, 'old'],
  ])('%s', async (_, answered, shown) => {
    const { app, hub, store, wirings, org } = await setup();
    app.activate(org);
    await vi.waitFor(() => expect(wirings).toHaveLength(1));
    const user = hub.users.get(app.userId!)!;
    const answers: { name: (name: string) => void; fail: () => void }[] = [];
    hub.override.set('GET /v1/me', () => {
      return new Promise((resolve, reject) => {
        answers.push({
          name: (name) => {
            hub.orgNames.set(org, { unique_name: name, former_names: [] });
            resolve(hub.me(user));
          },
          fail: () => reject(new HubFailure(503, 'unavailable')),
        });
      });
    });
    const reads = vi.spyOn(app, 'loadMe');
    const read = (index: number) => reads.mock.results[index]!.value as Promise<unknown>;
    wirings[0]!.onFrame!('org', { org_id: org });
    await vi.waitFor(() => expect(answers).toHaveLength(1));
    wirings[0]!.onFrame!('org', { org_id: org });
    await vi.waitFor(() => expect(answers).toHaveLength(2));
    if (answered) {
      answers[1]!.name('new');
      await read(1);
      expect(namingKey(store.getState().me.profile)).toBe(`${org}=new`);
    } else {
      answers[1]!.fail();
      await expect(read(1)).rejects.toMatchObject({ code: 'unavailable' });
    }
    answers[0]!.name('old');
    await read(0);
    expect(namingKey(store.getState().me.profile)).toBe(`${org}=${shown}`);
  });

  it('reads pulled events with the reader and stores nothing', async () => {
    const { app, hub, store, org } = await setup();
    const event = hub.orgs.get(org)!.events[0];
    const before = store.getState().events;
    const context = app.browser;
    expect(context.store).toBe(store);
    expect(context.client).toBe(app.client);
    const entries = await context.read(org, org, [{ scope_seq: 1, received_at: null, event }]);
    expect(entries).toHaveLength(1);
    expect(entries[0]).toMatchObject({ org, scopeId: org, scopeSeq: 1, status: 'verified' });
    expect(store.getState().events).toBe(before);
    await app.signOut();
  });
});
