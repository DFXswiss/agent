// The simulated hub's `GET /v1/scopes/{scope}/events` (contracts/api/scope-events-get.response.json): the org events
// stored at creation, in the shape `pull.ts` reads, so a profile pull can name the signed-in person.
import { IDBFactory } from 'fake-indexeddb';
import { describe, expect, it } from 'vitest';
import { preparePrivateOrg } from '../../../src/core/account/genesis';
import { signIn } from '../../../src/core/account/login';
import { Prefs } from '../../../src/core/account/prefs';
import { register } from '../../../src/core/account/register';
import { AppSession } from '../../../src/core/account/session';
import { Persist } from '../../../src/core/persist';
import { isRecord } from '../../../src/core/registry';
import { createStore } from '../../../src/core/store';
import { NEWEST } from '../../../src/core/net/pages';
import { PROFILE_KINDS, selectDirectory } from '../../../src/core/tasks/directory';
import { pullEvents } from '../../../src/core/tasks/pull';
import { FakeAuthenticator } from './authenticator';
import { CONFIG, ORIGIN, SimHub, T0 } from './hub';

const TASK = '01900000-0000-7000-8000-000000000001';
const SESSION = '01900000-0000-7000-8000-000000000002';
const REF = '01900000-0000-7000-8000-000000000003';
const EMPTY = '01900000-0000-7000-8000-0000000000aa';
const PROFILES = ['org.profile', 'wg.profile', 'member.profile'] as const;
const RECEIVED_AT = '2026-11-21T12:00:00.000Z';

async function opened() {
  const hub = new SimHub();
  const auth = new FakeAuthenticator();
  const app = new AppSession({
    store: createStore(),
    fetch: hub.fetch,
    config: CONFIG,
    rootKey: CONFIG.platform_root_key,
    persist: await Persist.open(new IDBFactory()),
    prefs: new Prefs(null),
    now: () => T0,
    jobs: [],
  });
  const invite = hub.addInvite();
  const registration = await register(app.anon, auth, invite);
  const login = await signIn({ anon: app.anon, credentials: auth, origin: ORIGIN, now: () => T0 });
  await app.begin(login);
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
  const events = hub.orgs.get(prepared.org)!.events;
  events.push({ header: { kind: 'session.terminal', task: TASK, session: SESSION, ref: REF }, ct: 'aa', sig: 'bb' });
  return { hub, app, registration, prepared };
}

const kindOf = (event: unknown): string =>
  isRecord(event) && isRecord(event.header) && typeof event.header.kind === 'string' ? event.header.kind : '';

describe('GET /v1/scopes/{scope}/events', () => {
  it('returns stored rows newest first and the profile pull names Ada', async () => {
    const { hub, app, registration, prepared } = await opened();
    try {
      const org = prepared.org;
      const all = await app.client.request('GET', `/v1/scopes/${org}/events?before=${NEWEST}&limit=1000`);
      expect(all).toMatchObject({ next_after: null, next_before: null, head: 4 });
      if (!isRecord(all) || !Array.isArray(all.events)) throw new Error('events page');
      expect(all.events.map((item) => (isRecord(item) ? item.scope_seq : 0))).toEqual([3, 2, 1]);
      expect(all.events.map((item) => (isRecord(item) ? kindOf(item.event) : ''))).toEqual([
        'member.profile',
        'wg.profile',
        'org.profile',
      ]);
      expect(all.events[0]).toMatchObject({ scope_seq: 3, received_at: RECEIVED_AT });

      const two = await app.client.request(
        'GET',
        `/v1/scopes/${org}/events?before=${NEWEST}&limit=2&kinds=${PROFILES.join(',')}`,
      );
      expect(two).toMatchObject({
        next_before: 2,
        next_after: null,
        head: 4,
        events: [{ scope_seq: 3 }, { scope_seq: 2 }],
      });
      const older = await app.client.request(
        'GET',
        `/v1/scopes/${org}/events?before=2&limit=10&kinds=${PROFILES.join(',')}`,
      );
      expect(older).toMatchObject({ next_before: null, events: [{ scope_seq: 1 }] });

      const watched = await app.client.request(
        'GET',
        `/v1/scopes/${org}/events?before=${NEWEST}&limit=10&kinds=session.terminal&task=${TASK}&session=${SESSION}&ref=${REF}`,
      );
      expect(watched).toMatchObject({ events: [{ scope_seq: 4 }], next_before: null, head: 4 });
      const wrong = await app.client.request(
        'GET',
        `/v1/scopes/${org}/events?before=${NEWEST}&limit=10&kinds=session.terminal&task=${SESSION}&session=${TASK}&ref=${TASK}`,
      );
      expect(wrong).toMatchObject({ events: [], next_before: null, head: 4 });

      const ascending = await app.client.request('GET', `/v1/scopes/${org}/events?after=0&limit=1`);
      expect(ascending).toMatchObject({ events: [{ scope_seq: 1 }], next_after: 1, head: 4 });
      expect(ascending).not.toHaveProperty('next_before');
      const tail = await app.client.request('GET', `/v1/scopes/${org}/events?after=3&kinds=session.terminal`);
      expect(tail).toMatchObject({ events: [{ scope_seq: 4 }], next_after: null, head: 4 });
      expect(tail).not.toHaveProperty('next_before');
      const maxBefore = await app.client.request('GET', `/v1/scopes/${org}/events?before=9999999999999999&limit=1`);
      expect(maxBefore).toMatchObject({ events: [{ scope_seq: 3 }], next_before: 3, head: 4 });
      const maxAfter = await app.client.request('GET', `/v1/scopes/${org}/events?after=9999999999999999`);
      expect(maxAfter).toMatchObject({ events: [], next_after: null, head: 4 });

      const count = await pullEvents(app.tasks, org, org, { kinds: PROFILE_KINDS });
      expect(count).toBe(3);
      const directory = selectDirectory(org)(app.store.getState());
      expect(directory.ownNames.get(registration.userId)).toBe('Ada');
      expect(directory.orgName).toBe('Privat Ada');
      expect(directory.workgroups.get(prepared.defaultWg)).toBe('Privat Ada');
    } finally {
      await app.signOut();
    }
  });

  it('returns an empty prepared default scope, rejects bad queries, and rejects an unknown scope', async () => {
    const { app, prepared } = await opened();
    try {
      const org = prepared.org;
      expect(
        await app.client.request('GET', `/v1/scopes/${prepared.defaultWg}/events?before=9&limit=1`),
      ).toEqual({
        events: [],
        next_after: null,
        head: 0,
        next_before: null,
      });
      expect(await app.client.request('GET', `/v1/scopes/${prepared.defaultWg}/events?after=0&limit=1`)).toEqual({
        events: [],
        next_after: null,
        head: 0,
      });
      const reject = (query: string) =>
        expect(app.client.request('GET', `/v1/scopes/${org}/events?${query}`)).rejects.toMatchObject({
          code: 'request_invalid',
          status: 400,
        });
      await reject('before=1&after=0');
      await reject('limit=0');
      await reject('limit=1001');
      await reject('before=01');
      await reject('before=10000000000000000');
      await reject('after=10000000000000000');
      await reject('kinds=Bad');
      await reject('kinds=unknown.kind');
      await reject(`kinds=${'a'.repeat(1025)}`);
      await reject('task=nope');
      await reject('session=nope');
      await reject('ref=nope');
      await expect(app.client.request('GET', `/v1/scopes/${EMPTY}/events?before=9&limit=1`)).rejects.toMatchObject({
        code: 'not_found',
        status: 404,
      });
      await expect(app.client.request('GET', '/v1/scopes/%E0%A4%A/events')).rejects.toMatchObject({
        code: 'not_found',
        status: 404,
      });
    } finally {
      await app.signOut();
    }
  });
});
