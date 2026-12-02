// The default workgroup is named like its organization (`core/org/orgname.ts`): renaming the org takes the default
// workgroup along while it still has the old org name or "Default", leaves a name chosen on purpose, and an admin's
// opening renames a default workgroup still called "Default" once; a private org and its default workgroup are named
// "Privat <own name>" and follow a new own name.
import { describe, expect, it } from 'vitest';
import { ensureOwnNameOnce } from '../../../src/core/account/own-name';
import { openCheckedEvent } from '../../../src/core/log/events';
import { ORG } from '../../../src/core/log/state';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  ensureNames,
  ensureNamesOnce,
  followsOrg,
  LEGACY_WG_NAMES,
  planNames,
  renameOrg,
  selectOwnNames,
} from '../../../src/core/org/orgname';
import { EventReader } from '../../../src/core/store/reader';
import { type EventEntry, putEvents } from '../../../src/core/store/slices/events';
import { PROFILE_KINDS, selectDirectory } from '../../../src/core/tasks/directory';
import { pullOnce, pullOnceAtGeneration } from '../../../src/core/tasks/pull';
import type { Actor } from '../log/world';
import { type OrgWorld, orgWorld, resetSignIn } from './world';

/** ada (founder, admin), bob (member), cy (a second admin), in a team org or a private one; the hub answers profile
 * pulls with empty pages. */
async function setup(as: 'ada' | 'bob' | 'cy' = 'ada', isPrivate = false) {
  const w = await orgWorld({
    as,
    private: isPrivate,
    setup: async (world, a) => {
      await world.admitUser(a.ada, a.bob, 'member', {});
      await world.admitUser(a.ada, a.cy, 'admin', {});
    },
  });
  w.client.on(`GET /v1/scopes/${w.org}/events`, () => ({ events: [], next_after: null }));
  return { w, a: w.others as Record<'ada' | 'bob', Actor> };
}

let seq = 0;

/** The names of the org and its default workgroup as the reader put them into the store. */
function names(w: OrgWorld, org: string | null, wg: string | null): void {
  const entry = (kind: string, name: string, wg = ''): EventEntry => {
    seq += 1;
    return {
      org: w.org,
      scopeId: w.org,
      scopeSeq: seq,
      receivedAt: null,
      event: {},
      status: 'verified',
      code: null,
      header: { kind, author: w.me.id, lh: 0, wg, id: `n${seq}` },
      body: { name },
    };
  };
  putEvents(w.store, w.org, [
    ...(org === null ? [] : [entry('org.profile', org)]),
    ...(wg === null ? [] : [entry('wg.profile', wg, w.world.defaultWg)]),
  ]);
}

/** The opened events of every `POST /v1/events`, as bob reads them. */
async function sent(w: OrgWorld, bob: Actor) {
  const key = w.world.ring(bob.id)(ORG, w.org, w.world.state.epoch(ORG, w.org))!;
  const events = w.client
    .of('POST /v1/events')
    .flatMap((call) => (call.body as { events: { event: unknown }[] }).events.map((item) => item.event));
  return Promise.all(
    events.map(async (event) => {
      const { checked, plaintext } = await openCheckedEvent(event, w.world.log!, key);
      return {
        kind: checked.header.kind,
        wg: checked.header.wg,
        body: JSON.parse(new TextDecoder().decode(plaintext)),
      };
    }),
  );
}

describe('followsOrg', () => {
  it('follows the old org name and the earlier default names, nothing else', () => {
    expect([...LEGACY_WG_NAMES].sort()).toEqual(['Default', 'Standard']);
    expect(followsOrg('Example', 'Example')).toBe(true);
    expect(followsOrg('Default', 'Example')).toBe(true);
    expect(followsOrg('Standard', null)).toBe(true);
    expect(followsOrg('Operations', 'Example')).toBe(false);
    expect(followsOrg(null, null)).toBe(false);
  });
});

describe('renameOrg', () => {
  it('takes a default workgroup with the old org name along, in one request readable by every member', async () => {
    const { w, a } = await setup();
    names(w, 'Example', 'Example');
    expect(await renameOrg(w.context, w.org, '  Example Labs ')).toEqual({ defaultWgRenamed: true });
    expect(w.client.of('POST /v1/events')).toHaveLength(1);
    expect(await sent(w, a.bob)).toEqual([
      { kind: 'org.profile', wg: '', body: { name: 'Example Labs' } },
      { kind: 'wg.profile', wg: w.world.defaultWg, body: { name: 'Example Labs' } },
    ]);
    expect(w.ingested.at(-1)!.items.map((item) => item.scope_seq)).toEqual([100, 101]);
  });

  it.each([...LEGACY_WG_NAMES])('takes a default workgroup still called %s along', async (legacy) => {
    const { w, a } = await setup();
    names(w, 'Example', legacy);
    expect(await renameOrg(w.context, w.org, 'Example Labs')).toEqual({ defaultWgRenamed: true });
    expect((await sent(w, a.bob)).map((event) => [event.kind, event.body.name])).toEqual([
      ['org.profile', 'Example Labs'],
      ['wg.profile', 'Example Labs'],
    ]);
  });

  it('leaves a name chosen on purpose and writes nothing twice', async () => {
    const { w, a } = await setup();
    names(w, 'Example', 'Operations');
    expect(await renameOrg(w.context, w.org, 'Example Labs')).toEqual({ defaultWgRenamed: false });
    expect((await sent(w, a.bob)).map((event) => event.kind)).toEqual(['org.profile']);
    // the default workgroup has the new name already
    const next = await setup();
    names(next.w, 'Example', 'Example Labs');
    expect(await renameOrg(next.w.context, next.w.org, 'Example Labs')).toEqual({ defaultWgRenamed: false });
  });

  it('needs an admin, a valid name, the org key and a matching answer', async () => {
    const member = await setup('bob');
    await expect(renameOrg(member.w.context, member.w.org, 'Mine')).rejects.toMatchObject({ code: 'forbidden' });
    const { w } = await setup();
    names(w, 'Example', 'Example');
    await expect(renameOrg(w.context, w.org, ' ')).rejects.toMatchObject({ code: 'params_invalid' });
    await expect(renameOrg(w.context, w.org, 'x'.repeat(81))).rejects.toMatchObject({ code: 'params_invalid' });
    w.client.on('POST /v1/events', () => ({ results: [{ scope_id: w.org, scope_seq: 1 }] }));
    await expect(renameOrg(w.context, w.org, 'Example Labs')).rejects.toBeInstanceOf(HubError);
    w.client.on('POST /v1/events', () => null);
    await expect(renameOrg(w.context, w.org, 'Example Labs')).rejects.toBeInstanceOf(HubError);
    const keys = w.store.getState().orgs.byId[w.org]!.keys as Map<string, unknown>;
    keys.clear();
    await expect(renameOrg(w.context, w.org, 'Example Labs')).rejects.toMatchObject({ code: 'epoch_stale' });
    expect(w.ingested.flatMap((item) => item.items)).toHaveLength(0);
  });
});

describe('planNames', () => {
  const own = ['Ada', 'Ada Example'];
  const target = 'Privat Ada Example';

  it('names a default workgroup with an earlier default name like a team org', () => {
    expect(planNames(false, 'Example', 'Default', own)).toEqual({ org: null, wg: 'Example' });
    expect(planNames(false, 'Example', 'Operations', own)).toEqual({ org: null, wg: null });
    expect(planNames(false, 'Example', 'Example', own)).toEqual({ org: null, wg: null });
    expect(planNames(false, null, 'Default', own)).toEqual({ org: null, wg: null });
    expect(planNames(false, 'Example', null, own)).toEqual({ org: null, wg: null });
  });

  it('names a private org and its default workgroup "Privat <own name>" and follows a new own name', () => {
    expect(planNames(true, 'Private', 'Default', own)).toEqual({ org: target, wg: target });
    expect(planNames(true, 'Privat', 'Private', own)).toEqual({ org: target, wg: target });
    expect(planNames(true, 'Privat Ada', 'Privat Ada', own)).toEqual({ org: target, wg: target });
    expect(planNames(true, 'Private', target, own)).toEqual({ org: target, wg: null });
    expect(planNames(true, target, 'Standard', own)).toEqual({ org: null, wg: target });
    expect(planNames(true, target, target, own)).toEqual({ org: null, wg: null });
    expect(planNames(true, 'Private', 'Operations', own)).toEqual({ org: target, wg: null });
    expect(planNames(true, 'Private', null, own)).toEqual({ org: target, wg: null });
  });

  it('leaves a private org named on purpose, and needs an own name and an org name', () => {
    expect(planNames(true, 'Family', 'Default', own)).toEqual({ org: null, wg: 'Family' });
    expect(planNames(true, 'Family', 'Privat Ada', own)).toEqual({ org: null, wg: null });
    expect(planNames(true, 'Private', 'Default', [])).toEqual({ org: null, wg: 'Private' });
    expect(planNames(true, null, 'Default', own)).toEqual({ org: null, wg: null });
  });
});

/** Own display names of `user` as the reader put them into the store (and events that are none). */
function ownNames(w: OrgWorld, user: string, ...display: string[]): void {
  const entry = (name: unknown, ref = user, status: EventEntry['status'] = 'verified'): EventEntry => {
    seq += 1;
    return {
      org: w.org,
      scopeId: w.org,
      scopeSeq: seq,
      receivedAt: null,
      event: {},
      status,
      code: null,
      header: { kind: 'member.profile', author: user, ref, lh: 0, wg: '', id: `o${seq}` },
      body: { display_name: name },
    };
  };
  seq += 1;
  const pending: EventEntry = { ...entry(null), scopeSeq: seq, status: 'pending', header: null, body: null };
  putEvents(w.store, w.org, [
    pending,
    { ...entry(null), body: null },
    entry('Not verified', user, 'unverifiable'),
    entry('Someone else', 'someone-else'),
    entry(5),
    ...display.map((name) => entry(name)),
  ]);
}

/** One verified own display name in another org, from which `ensureOwnName` may copy it. */
function otherOwnName(w: OrgWorld, name: string): void {
  seq += 1;
  putEvents(w.store, 'other', [
    {
      org: 'other',
      scopeId: 'other',
      scopeSeq: seq,
      receivedAt: null,
      event: {},
      status: 'verified',
      code: null,
      header: { kind: 'member.profile', author: w.me.id, ref: w.me.id, id: `other-${seq}` },
      body: { display_name: name },
    },
  ]);
}

/** Makes the world's task context read its own successfully written events like the application does. */
function ingestWrites(w: OrgWorld): void {
  const reader = new EventReader(w.store, { trigger: async () => true });
  w.context.ingest.mockImplementation((org, scope, items) => reader.ingest(org, scope, items));
}

describe('ensureNames', () => {
  it("names a default workgroup still called Default like the org, once per admin's sign-in", async () => {
    const { w, a } = await setup();
    names(w, 'Example', 'Default');
    const first = ensureNamesOnce(w.context, w.org);
    expect(ensureNamesOnce(w.context, w.org)).toBe(first);
    expect(await first).toBe('renamed');
    expect(await ensureNamesOnce(w.context, w.org)).toBeNull();
    expect(await ensureNamesOnce(w.context, w.org, 'default-workgroup')).toBeNull();
    expect(await sent(w, a.bob)).toEqual([{ kind: 'wg.profile', wg: w.world.defaultWg, body: { name: 'Example' } }]);
  });

  it('names a private org still called Private "Privat <own name>", and follows a new own name', async () => {
    const { w, a } = await setup('ada', true);
    expect(selectOwnNames(w.org, w.me.id)(w.store.getState())).toEqual([]);
    names(w, 'Private', 'Default');
    ownNames(w, w.me.id, 'Ada');
    expect(selectOwnNames(w.org, w.me.id)(w.store.getState())).toEqual(['Ada']);
    expect(await ensureNames(w.context, w.org)).toBe('renamed');
    expect(await sent(w, a.bob)).toEqual([
      { kind: 'org.profile', wg: '', body: { name: 'Privat Ada' } },
      { kind: 'wg.profile', wg: w.world.defaultWg, body: { name: 'Privat Ada' } },
    ]);
    // what the store holds after it, and a new own name
    names(w, 'Privat Ada', 'Privat Ada');
    expect(await ensureNames(w.context, w.org)).toBe('kept');
    ownNames(w, w.me.id, 'Ada Example');
    expect(await ensureNames(w.context, w.org)).toBe('renamed');
    expect((await sent(w, a.bob)).slice(2).map((event) => event.body.name)).toEqual([
      'Privat Ada Example',
      'Privat Ada Example',
    ]);
  });

  it("leaves the name of a private org to its founder: another admin's opening keeps it", async () => {
    const { w, a } = await setup('cy', true);
    names(w, 'Private', 'Operations');
    ownNames(w, w.me.id, 'Cy');
    expect(await ensureNames(w.context, w.org)).toBe('kept');
    expect(w.client.of('POST /v1/events')).toHaveLength(0);
    // only the workgroup rule applies for another admin
    names(w, 'Private', 'Default');
    expect(await ensureNames(w.context, w.org)).toBe('renamed');
    expect(await sent(w, a.bob)).toEqual([{ kind: 'wg.profile', wg: w.world.defaultWg, body: { name: 'Private' } }]);
  });

  it('renames only the org when its default workgroup was renamed by hand', async () => {
    const { w, a } = await setup('ada', true);
    names(w, 'Private', 'Privat Ada');
    ownNames(w, w.me.id, 'Ada');
    expect(await ensureNames(w.context, w.org)).toBe('renamed');
    expect(await sent(w, a.bob)).toEqual([{ kind: 'org.profile', wg: '', body: { name: 'Privat Ada' } }]);
  });

  it('uses no possibly stale founder name in the independent default-workgroup fallback', async () => {
    const { w, a } = await setup('ada', true);
    names(w, 'Private', 'Default');
    ownNames(w, w.me.id, 'Old Ada');
    expect(await ensureNames(w.context, w.org, 'default-workgroup')).toBe('renamed');
    expect(await sent(w, a.bob)).toEqual([{ kind: 'wg.profile', wg: w.world.defaultWg, body: { name: 'Private' } }]);
  });

  it('keeps other names and the name of an unnamed org, and leaves members alone', async () => {
    const unnamed = await setup();
    names(unnamed.w, 'Example', null);
    expect(await ensureNames(unnamed.w.context, unnamed.w.org)).toBe('kept');
    expect(await renameOrg(unnamed.w.context, unnamed.w.org, 'Example Labs')).toEqual({ defaultWgRenamed: false });
    const { w } = await setup();
    names(w, null, 'Default');
    expect(await ensureNames(w.context, w.org)).toBe('kept');
    names(w, 'Example', 'Operations');
    expect(await ensureNames(w.context, w.org)).toBe('kept');
    names(w, 'Default', 'Default');
    expect(await ensureNames(w.context, w.org)).toBe('kept');
    expect(w.client.of('POST /v1/events')).toHaveLength(0);
    const member = await setup('bob', true);
    names(member.w, 'Private', 'Default');
    ownNames(member.w, member.w.me.id, 'Bob');
    expect(await ensureNames(member.w.context, member.w.org)).toBe('not-admin');
    expect(await ensureNames(member.w.context, member.w.org, 'default-workgroup')).toBe('not-admin');
    expect(member.w.client.of('POST /v1/events')).toHaveLength(0);
  });

  it('writes nothing when the pull fails and tries again at the next opening', async () => {
    const { w } = await setup();
    names(w, 'Example', 'Default');
    w.client.on(`GET /v1/scopes/${w.org}/events`, () => {
      throw new HubError('unavailable', 503);
    });
    expect(await ensureNamesOnce(w.context, w.org)).toBeNull();
    expect(w.client.of('POST /v1/events')).toHaveLength(0);
    w.client.on(`GET /v1/scopes/${w.org}/events`, () => ({ events: [], next_after: null }));
    expect(await ensureNamesOnce(w.context, w.org, 'default-workgroup')).toBe('renamed');
    expect(await ensureNamesOnce(w.context, w.org, 'default-workgroup')).toBeNull();
    expect(await ensureNamesOnce(w.context, w.org)).toBe('renamed');
    expect(await ensureNamesOnce(w.context, 'unverified')).toBeNull();
  });

  it.each(['all', 'default-workgroup'] as const)(
    'runs the %s attempt again for the same user and store in a new generation',
    async (mode) => {
      const { w } = await setup('ada', true);
      names(w, 'Private', 'Default');
      if (mode === 'all') ownNames(w, w.me.id, 'Ada');
      expect(await ensureNamesOnce(w.context, w.org, mode)).toBe('renamed');
      expect(await ensureNamesOnce(w.context, w.org, mode)).toBeNull();

      resetSignIn(w);
      names(w, 'Private', 'Default');
      if (mode === 'all') ownNames(w, w.me.id, 'Ada');
      expect(await ensureNamesOnce(w.context, w.org, mode)).toBe('renamed');
      expect(await ensureNamesOnce(w.context, w.org, mode)).toBeNull();
      expect(w.client.of('POST /v1/events')).toHaveLength(2);
    },
  );

  it('abandons an old naming plan after its profile pull completes in a new sign-in', async () => {
    const { w, a } = await setup();
    names(w, 'Example', 'Default');
    let release!: (answer: unknown) => void;
    let opened!: () => void;
    const started = new Promise<void>((resolve) => {
      opened = resolve;
    });
    w.client.on(
      `GET /v1/scopes/${w.org}/events`,
      () =>
        new Promise((resolve) => {
          release = resolve;
          opened();
        }),
    );

    const old = ensureNamesOnce(w.context, w.org);
    await started;
    const ingestsBeforeReset = w.context.ingest.mock.calls.length;
    resetSignIn(w, a.bob);
    release({ events: [], next_after: null });

    expect(await old).toBeNull();
    expect(w.client.of('POST /v1/events')).toHaveLength(0);
    expect(w.context.ingest).toHaveBeenCalledTimes(ingestsBeforeReset);
  });

  it('refuses a shared ordinary profile pull after a new sign-in', async () => {
    const { w, a } = await setup();
    let release!: (answer: unknown) => void;
    let opened!: () => void;
    const started = new Promise<void>((resolve) => {
      opened = resolve;
    });
    let reads = 0;
    w.client.on(`GET /v1/scopes/${w.org}/events`, () => {
      reads += 1;
      if (reads > 1) return { events: [], next_before: null, head: 1 };
      return new Promise((resolve) => {
        release = resolve;
        opened();
      });
    });

    const generation = w.store.generation;
    const query = { kinds: PROFILE_KINDS, pages: 2 };
    const ordinary = pullOnce(w.context, w.org, w.org, query);
    await started;
    const named = pullOnceAtGeneration(w.context, generation, w.org, w.org, query);
    const ordinaryRefusal = expect(ordinary).rejects.toMatchObject({ code: 'unauthorized', status: 401 });
    const namedRefusal = expect(named).rejects.toMatchObject({ code: 'unauthorized', status: 401 });
    const ingestsBeforeReset = w.context.ingest.mock.calls.length;

    resetSignIn(w, a.bob);
    release({ events: [{ scope_seq: 1, event: {} }], next_before: 1, head: 1 });

    await Promise.all([ordinaryRefusal, namedRefusal]);
    expect(w.context.ingest).toHaveBeenCalledTimes(ingestsBeforeReset);
    expect(w.client.of(`GET /v1/scopes/${w.org}/events`)).toHaveLength(1);
    expect(w.store.getState().me.userId).toBe(a.bob.id);
    await expect(pullOnce(w.context, w.org, w.org, query)).resolves.toBe(0);
    expect(w.client.of(`GET /v1/scopes/${w.org}/events`)).toHaveLength(2);
  });

  it('keeps own-name failure retryable while independently naming the default workgroup', async () => {
    const { w } = await setup('ada', true);
    names(w, 'Private', 'Default');
    otherOwnName(w, 'Ada');
    ingestWrites(w);
    let request = 0;
    let scopeSeq = 10_000;
    w.client.on('POST /v1/events', (raw) => {
      request += 1;
      if (request === 1) throw new HubError('unavailable', 503);
      const body = raw as { events: readonly { event: unknown }[] };
      return {
        results: body.events.map(() => ({ scope_id: w.org, scope_seq: scopeSeq++, replayed: false })),
      };
    });

    expect(await ensureOwnNameOnce(w.context, w.org, [w.org, 'other'])).toBe('failed');
    expect(await ensureNamesOnce(w.context, w.org, 'default-workgroup')).toBe('renamed');
    let directory = selectDirectory(w.org)(w.store.getState());
    expect([directory.orgName, directory.workgroups.get(w.world.defaultWg)]).toEqual(['Private', 'Private']);

    expect(await ensureOwnNameOnce(w.context, w.org, [w.org, 'other'])).toBe('written');
    expect(await ensureNamesOnce(w.context, w.org)).toBe('renamed');
    directory = selectDirectory(w.org)(w.store.getState());
    expect([directory.orgName, directory.workgroups.get(w.world.defaultWg)]).toEqual(['Privat Ada', 'Privat Ada']);

    expect(await ensureOwnNameOnce(w.context, w.org, [w.org, 'other'])).toBeNull();
    expect(await ensureNamesOnce(w.context, w.org, 'default-workgroup')).toBeNull();
    expect(await ensureNamesOnce(w.context, w.org)).toBeNull();
    expect(w.client.of('POST /v1/events')).toHaveLength(4);
  });

  it.each(['fallback-first', 'full-first'] as const)(
    'serializes a %s naming attempt with the other mode and keeps the repaired names',
    async (order) => {
      const { w } = await setup('ada', true);
      names(w, 'Private', 'Default');
      ingestWrites(w);
      if (order === 'full-first') ownNames(w, w.me.id, 'Ada');
      let release!: () => void;
      const held = new Promise<void>((resolve) => {
        release = resolve;
      });
      let requested!: () => void;
      const firstRequested = new Promise<void>((resolve) => {
        requested = resolve;
      });
      let firstRequest = true;
      let scopeSeq = 20_000;
      w.client.on('POST /v1/events', async (raw) => {
        if (firstRequest) {
          firstRequest = false;
          requested();
          await held;
        }
        const body = raw as { events: readonly { event: unknown }[] };
        return {
          results: body.events.map(() => ({ scope_id: w.org, scope_seq: scopeSeq++, replayed: false })),
        };
      });

      const first = ensureNamesOnce(w.context, w.org, order === 'fallback-first' ? 'default-workgroup' : 'all');
      await firstRequested;
      if (order === 'fallback-first') ownNames(w, w.me.id, 'Ada');
      const second = ensureNamesOnce(w.context, w.org, order === 'fallback-first' ? 'all' : 'default-workgroup');
      await new Promise((resolve) => setTimeout(resolve, 0));
      expect(w.client.of('POST /v1/events')).toHaveLength(1);
      release();
      await expect(Promise.all([first, second])).resolves.toEqual(
        order === 'fallback-first' ? ['renamed', 'renamed'] : ['renamed', null],
      );

      const directory = selectDirectory(w.org)(w.store.getState());
      expect([directory.orgName, directory.workgroups.get(w.world.defaultWg)]).toEqual(['Privat Ada', 'Privat Ada']);
      expect(w.client.of('POST /v1/events')).toHaveLength(order === 'fallback-first' ? 2 : 1);
    },
  );

  it('keeps a queued fallback in its old generation and accepts a normal new attempt', async () => {
    const { w } = await setup('ada', true);
    names(w, 'Private', 'Default');
    ownNames(w, w.me.id, 'Ada');
    let release!: () => void;
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    let requested!: () => void;
    const firstRequested = new Promise<void>((resolve) => {
      requested = resolve;
    });
    let first = true;
    let scopeSeq = 30_000;
    w.client.on('POST /v1/events', async (raw) => {
      if (first) {
        first = false;
        requested();
        await held;
      }
      const body = raw as { events: readonly { event: unknown }[] };
      return { results: body.events.map(() => ({ scope_id: w.org, scope_seq: scopeSeq++ })) };
    });

    const full = ensureNamesOnce(w.context, w.org, 'all');
    await firstRequested;
    const fallback = ensureNamesOnce(w.context, w.org, 'default-workgroup');
    const ingestsBeforeReset = w.context.ingest.mock.calls.length;
    resetSignIn(w);
    names(w, 'Example', 'Default');
    release();

    await expect(Promise.all([full, fallback])).resolves.toEqual([null, null]);
    expect(w.context.ingest).toHaveBeenCalledTimes(ingestsBeforeReset);
    expect(w.client.of('POST /v1/events')).toHaveLength(1);
    expect(await ensureNamesOnce(w.context, w.org, 'default-workgroup')).toBe('renamed');
    expect(await ensureNamesOnce(w.context, w.org, 'default-workgroup')).toBeNull();
    expect(w.client.of('POST /v1/events')).toHaveLength(2);
  });
});
