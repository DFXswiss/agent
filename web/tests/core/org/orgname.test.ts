// The default workgroup is named like its organization (`core/org/orgname.ts`): renaming the org takes the default
// workgroup along while it still has the old org name or "Default", leaves a name chosen on purpose, and an admin's
// opening renames a default workgroup still called "Default" once.
import { describe, expect, it } from 'vitest';
import { openCheckedEvent } from '../../../src/core/log/events';
import { ORG } from '../../../src/core/log/state';
import { HubError } from '../../../src/core/net/signedFetch';
import {
  ensureDefaultWorkgroupName,
  ensureDefaultWorkgroupNameOnce,
  followsOrg,
  LEGACY_WG_NAMES,
  renameOrg,
} from '../../../src/core/org/orgname';
import { type EventEntry, putEvents } from '../../../src/core/store/slices/events';
import type { Actor } from '../log/world';
import { type OrgWorld, orgWorld } from './world';

/** ada (admin), bob (member); the hub answers profile pulls with empty pages. */
async function setup(as: 'ada' | 'bob' = 'ada') {
  const w = await orgWorld({
    as,
    setup: async (world, a) => {
      await world.admitUser(a.ada, a.bob, 'member', {});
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

describe('ensureDefaultWorkgroupName', () => {
  it("names a default workgroup still called Default like the org, once per admin's sign-in", async () => {
    const { w, a } = await setup();
    names(w, 'Example', 'Default');
    expect(await ensureDefaultWorkgroupNameOnce(w.context, w.org)).toBe('renamed');
    expect(await ensureDefaultWorkgroupNameOnce(w.context, w.org)).toBeNull();
    expect(await sent(w, a.bob)).toEqual([{ kind: 'wg.profile', wg: w.world.defaultWg, body: { name: 'Example' } }]);
  });

  it('keeps other names and the name of an unnamed org, and leaves members alone', async () => {
    const unnamed = await setup();
    names(unnamed.w, 'Example', null);
    expect(await ensureDefaultWorkgroupName(unnamed.w.context, unnamed.w.org)).toBe('kept');
    expect(await renameOrg(unnamed.w.context, unnamed.w.org, 'Example Labs')).toEqual({ defaultWgRenamed: false });
    const { w } = await setup();
    names(w, null, 'Default');
    expect(await ensureDefaultWorkgroupName(w.context, w.org)).toBe('kept');
    names(w, 'Example', 'Operations');
    expect(await ensureDefaultWorkgroupName(w.context, w.org)).toBe('kept');
    names(w, 'Default', 'Default');
    expect(await ensureDefaultWorkgroupName(w.context, w.org)).toBe('kept');
    expect(w.client.of('POST /v1/events')).toHaveLength(0);
    const member = await setup('bob');
    names(member.w, 'Example', 'Default');
    expect(await ensureDefaultWorkgroupName(member.w.context, member.w.org)).toBe('not-admin');
    expect(member.w.client.of('POST /v1/events')).toHaveLength(0);
  });

  it('writes nothing when the pull fails and tries again at the next opening', async () => {
    const { w } = await setup();
    names(w, 'Example', 'Default');
    w.client.on(`GET /v1/scopes/${w.org}/events`, () => {
      throw new HubError('unavailable', 503);
    });
    expect(await ensureDefaultWorkgroupNameOnce(w.context, w.org)).toBeNull();
    expect(w.client.of('POST /v1/events')).toHaveLength(0);
    w.client.on(`GET /v1/scopes/${w.org}/events`, () => ({ events: [], next_after: null }));
    expect(await ensureDefaultWorkgroupNameOnce(w.context, w.org)).toBe('renamed');
    expect(await ensureDefaultWorkgroupNameOnce(w.context, 'unverified')).toBeNull();
  });
});
