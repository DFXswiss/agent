// U-WEB-core-org (device names): the hardware name a device's runner proposes (`name_hint`) – its check, and the
// admin's client writing it once as the label of every device without one, never over a label a person set.
import { describe, expect, it } from 'vitest';
import { newHeader, openEvent, sealEvent } from '../../../src/core/crypto/event';
import { uuid7 } from '../../../src/core/encoding/ids';
import { bodyJson } from '../../../src/core/encoding/json';
import { formatTime } from '../../../src/core/encoding/time';
import { ORG } from '../../../src/core/log/state';
import type { StoredEvent } from '../../../src/core/net/sse';
import { keyRing } from '../../../src/core/org/batch';
import {
  labelUnnamedDevices,
  labelUnnamedDevicesOnce,
  MAX_PAGES,
  PROFILE_PAGES,
  unnamed,
} from '../../../src/core/org/device-names';
import { type HubDevice, loadOrgDevices } from '../../../src/core/org/devices';
import { NAME_MAX, nameHint, withNameHint } from '../../../src/core/org/name-hint';
import { EventReader } from '../../../src/core/store/reader';
import { MAX_EVENTS } from '../../../src/core/store/slices/events';
import type { Actor } from '../log/world';
import { orgWorld, type OrgWorld } from './world';

const CAPACITY = {
  vm_memory_budget_mib: 8192,
  vm_memory_used_mib: 0,
  vm_slots_total: 8,
  vm_slots_free: 6,
  pool_ready: 1,
};

const hubRow = (id: string, extra: Record<string, unknown> = {}) => ({
  device_id: id,
  kind: 'org',
  state: 'active',
  online: true,
  last_seen_at: null,
  agent_version: '0.1.0',
  capacity: CAPACITY,
  capacity_low: false,
  assigned_wgs: [],
  ...extra,
});

/** ada (admin) or bob (member); org devices dev1 and dev2 on the default workgroup. */
async function setup(options: { as?: 'ada' | 'bob' } = {}) {
  const w = await orgWorld({
    ...options,
    setup: async (world, a) => {
      await world.admitUser(a.ada, a.bob, 'member', {});
      await world.admitDevice(a.ada, a.dev1, [world.defaultWg]);
      await world.admitDevice(a.ada, a.dev2, [world.defaultWg]);
    },
  });
  w.client.on(`GET /v1/scopes/${w.org}/events`, () => ({ events: [], next_before: null, head: 0 }));
  return { w, a: w.others as Record<string, Actor> };
}

/** The real reader behind `context.ingest`; `refreshed` is what its log refresh answers (false: the log job failed). */
function reading(w: OrgWorld, refreshed = true): void {
  const reader = new EventReader(w.store, { trigger: async () => refreshed });
  w.context.ingest.mockImplementation((org, scope, items) => reader.ingest(org, scope, items));
}

/** A sealed `device.profile` label of `device` by the admin (one a person set); `lh` beyond the log head on request. */
async function profile(w: OrgWorld, device: string, text: string, options: { lh?: number } = {}) {
  const epoch = w.world.state.epoch(ORG, w.org);
  const key = keyRing(w.store, w.org)(ORG, w.org, epoch)!;
  const header = newHeader({
    id: uuid7(w.hub.now),
    org: w.org,
    scope: ORG,
    scope_id: w.org,
    epoch,
    author: w.me.id,
    kind: 'device.profile',
    ts: formatTime(w.hub.now),
    lh: options.lh ?? w.world.log!.head.seq,
    ref: device,
  });
  return sealEvent(key, header, bodyJson({ label: text }), w.me.identity.sig.privateKey);
}

const stored = (seq: number, event: unknown): StoredEvent => ({ scope_seq: seq, received_at: null, event });

/** The hub's `device.profile` pages over `items` (ascending scope seqs): newest first below `before`, `limit` each. */
function serves(w: OrgWorld, items: readonly StoredEvent[]): void {
  w.client.on(`GET /v1/scopes/${w.org}/events`, (_body, target) => {
    const query = new URL(target, 'https://hub.example').searchParams;
    const below = items.filter((item) => item.scope_seq < Number(query.get('before')));
    const page = below.slice(-Number(query.get('limit')));
    return { events: page, next_before: below.length > page.length ? page[0]!.scope_seq : null, head: items.length };
  });
}

/** The reader status and code of the org scope's entry at `seq` (undefined when the store does not hold it). */
const statusAt = (w: OrgWorld, seq: number) => {
  const entry = w.store.getState().events[w.org]?.entries.get(seq);
  return entry === undefined ? undefined : [entry.status, entry.code];
};

const labelsWritten = async (w: OrgWorld, ada: Actor) => {
  const key = keyRing(w.store, w.org)(ORG, w.org, w.world.state.epoch(ORG, w.org))!;
  const written = [];
  for (const event of w.hub.events as { header: Record<string, unknown> }[]) {
    if (event.header.kind !== 'device.profile') continue;
    const plain = await openEvent(key, event, ada.identity.sigPublic());
    written.push([event.header.ref, JSON.parse(new TextDecoder().decode(plain)).label]);
  }
  return written;
};

describe('the proposal', () => {
  it('is a trimmed single line of 1 to 100 code points', () => {
    expect(nameHint(' Mac Studio M5 Ultra ')).toBe('Mac Studio M5 Ultra');
    expect(nameHint('Büro-Rechner')).toBe('Büro-Rechner');
    expect(nameHint('x'.repeat(NAME_MAX))).toBe('x'.repeat(NAME_MAX));
    for (const bad of [undefined, null, 5, '', '  ', 'x'.repeat(NAME_MAX + 1), 'a\nb', 'a\u0085b', 'a\u007fb']) {
      expect(nameHint(bad)).toBeNull();
    }
    expect(withNameHint('Mac mini M4')).toEqual({ name_hint: 'Mac mini M4' });
    expect(withNameHint('')).toEqual({});
  });

  it('is kept in the hub list and a malformed one is dropped, never the row', async () => {
    const { w } = await setup();
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({
      devices: [hubRow('d1', { name_hint: 'Mac Studio M5 Ultra' }), hubRow('d2', { name_hint: 7 }), hubRow('d3')],
    }));
    const { rows } = await loadOrgDevices(w.context, w.org);
    expect(rows.map((row) => row.name_hint)).toEqual(['Mac Studio M5 Ultra', undefined, undefined]);
    expect(rows[1]).not.toHaveProperty('name_hint');
  });
});

describe('labelling devices without a label', () => {
  it('writes the proposal of every unlabelled device once and never replaces a label', async () => {
    const { w, a } = await setup();
    reading(w);
    serves(w, [stored(1, await profile(w, a.dev2!.id, 'Build machine'))]);
    w.client.on(`GET /v1/orgs/${w.org}/devices`, (_body, target) =>
      target.includes('before=')
        ? { devices: [hubRow(a.dev2!.id, { name_hint: 'Mac mini M4' }), hubRow('not-in-the-log', { name_hint: 'x' })] }
        : {
            devices: [hubRow(a.dev1!.id, { name_hint: ' Mac Studio M5 Ultra ' }), hubRow(a.bob!.id)],
            next_before: 'c',
          },
    );
    expect(await labelUnnamedDevices(w.context, w.org)).toEqual([a.dev1!.id]);
    expect(await labelsWritten(w, a.ada!)).toEqual([[a.dev1!.id, 'Mac Studio M5 Ultra']]);
    expect(statusAt(w, 1)).toEqual(['verified', null]);
    const pulls = w.client.of(`GET /v1/scopes/${w.org}/events`).map((call) => call.target);
    expect(pulls.some((target) => target.includes('kinds=device.profile'))).toBe(true);
  });

  it('counts a label with a broken signature and a pending one as labels (the real reader)', async () => {
    const { w, a } = await setup();
    reading(w, false);
    const good = await profile(w, a.dev1!.id, 'Studio');
    const forged = { ...good, sig: (await profile(w, a.dev1!.id, 'Other')).sig };
    const ahead = await profile(w, a.dev2!.id, 'Build machine', { lh: w.world.log!.head.seq + 5 });
    serves(w, [stored(1, forged), stored(2, ahead)]);
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({
      devices: [hubRow(a.dev1!.id, { name_hint: 'Mac mini' }), hubRow(a.dev2!.id, { name_hint: 'Mac Studio' })],
    }));
    expect(await labelUnnamedDevices(w.context, w.org)).toEqual([]);
    expect(w.hub.events).toEqual([]);
    // what the reader made of them: the signature refused, the log refresh failed (pending, no checked header)
    expect(statusAt(w, 1)).toEqual(['unverifiable', 'signature_invalid']);
    expect(statusAt(w, 2)).toEqual(['pending', null]);
  });

  it('knows a label the store has evicted: the labelled devices come from the pages read', async () => {
    const { w, a } = await setup();
    reading(w, false);
    const lh = w.world.log!.head.seq + 5;
    // dev1's (verified) label is the oldest of more profile events than the store keeps (the others stay pending)
    const items = [stored(1, await profile(w, a.dev1!.id, 'Studio'))];
    for (let seq = 2; seq <= MAX_EVENTS + 1; seq += 1) {
      items.push(
        stored(seq, {
          header: { org: w.org, scope_id: w.org, lh, id: `e${seq}`, kind: 'device.profile', ref: `d${seq}` },
        }),
      );
    }
    serves(w, items);
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({
      devices: [hubRow(a.dev1!.id, { name_hint: 'Mac mini' }), hubRow(a.dev2!.id, { name_hint: 'Mac Studio' })],
    }));
    expect(await labelUnnamedDevices(w.context, w.org)).toEqual([a.dev2!.id]);
    expect(await labelsWritten(w, a.ada!)).toEqual([[a.dev2!.id, 'Mac Studio']]);
    expect(w.client.of(`GET /v1/scopes/${w.org}/events`)).toHaveLength(Math.ceil(items.length / 1000));
    expect(statusAt(w, 1)).toBeUndefined();
  });

  it('writes nothing when a profile event names no device', async () => {
    for (const odd of [
      { kind: 'device.profile' },
      { kind: 'device.profile', ref: 7 },
      { kind: 'device.profile', ref: '' },
      {},
    ]) {
      const { w, a } = await setup();
      reading(w, false);
      const lh = w.world.log!.head.seq + 5;
      serves(w, [stored(1, { header: { org: w.org, scope_id: w.org, lh, id: 'odd', ...odd } })]);
      w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({ devices: [hubRow(a.dev1!.id, { name_hint: 'Mac' })] }));
      expect(await labelUnnamedDevices(w.context, w.org)).toEqual([]);
      expect(w.hub.events).toEqual([]);
    }
  });

  it('leaves events of another kind out, on the pages and in the store', async () => {
    const { w, a } = await setup();
    reading(w, false);
    const lh = w.world.log!.head.seq + 5;
    serves(w, [
      stored(1, { header: { org: w.org, scope_id: w.org, lh, id: 't', kind: 'task.title', ref: a.dev1!.id } }),
    ]);
    await w.context.ingest(w.org, w.org, [stored(9, {})]);
    expect(statusAt(w, 9)).toEqual(['unverifiable', 'header_invalid']);
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({ devices: [hubRow(a.dev1!.id, { name_hint: 'Mac' })] }));
    expect(await labelUnnamedDevices(w.context, w.org)).toEqual([a.dev1!.id]);
  });

  it('counts the profile events the store holds, and writes nothing when one of them names no device', async () => {
    const { w, a } = await setup();
    reading(w, false);
    const rows = [hubRow(a.dev1!.id, { name_hint: 'Mac' }) as HubDevice];
    const lh = w.world.log!.head.seq + 5;
    await w.context.ingest(w.org, w.org, [stored(1, await profile(w, a.dev1!.id, 'Studio', { lh }))]);
    expect(unnamed(w.store.getState(), w.org, rows, new Set())).toEqual([]);
    const other = await setup();
    reading(other.w, false);
    const odd = { header: { org: other.w.org, scope_id: other.w.org, lh, id: 'odd', kind: 'device.profile' } };
    await other.w.context.ingest(other.w.org, other.w.org, [stored(1, odd)]);
    const otherRows = [hubRow(other.a.dev1!.id, { name_hint: 'Mac' }) as HubDevice];
    expect(unnamed(other.w.store.getState(), other.w.org, otherRows, new Set())).toEqual([]);
  });

  it('reads every page of the device profiles before it writes', async () => {
    const { w, a } = await setup();
    w.client.on(`GET /v1/scopes/${w.org}/events`, (_body, target) =>
      target.includes('before=7&')
        ? { events: [], next_before: null, head: 9 }
        : { events: [], next_before: 7, head: 9 },
    );
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({ devices: [hubRow(a.dev1!.id, { name_hint: 'Mac mini' })] }));
    expect(await labelUnnamedDevices(w.context, w.org)).toEqual([a.dev1!.id]);
    const pulls = w.client.of(`GET /v1/scopes/${w.org}/events`).map((call) => call.target);
    expect(pulls).toHaveLength(2);
    expect(pulls.every((target) => target.includes('kinds=device.profile') && target.includes('limit=1000'))).toBe(
      true,
    );
  });

  it('writes nothing when the profiles have more than PROFILE_PAGES pages', async () => {
    const { w, a } = await setup();
    w.client.on(`GET /v1/scopes/${w.org}/events`, () => ({ events: [], next_before: 7, head: 9 }));
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({ devices: [hubRow(a.dev1!.id, { name_hint: 'Mac mini' })] }));
    expect(await labelUnnamedDevices(w.context, w.org)).toEqual([]);
    expect(w.client.of(`GET /v1/scopes/${w.org}/events`)).toHaveLength(PROFILE_PAGES);
    expect(w.client.of(`GET /v1/orgs/${w.org}/devices`)).toHaveLength(0);
    expect(w.hub.events).toEqual([]);
  });

  it('reads at most MAX_PAGES pages of the hub list', async () => {
    const { w } = await setup();
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({ devices: [], next_before: 'again' }));
    expect(await labelUnnamedDevices(w.context, w.org)).toEqual([]);
    expect(w.client.of(`GET /v1/orgs/${w.org}/devices`)).toHaveLength(MAX_PAGES);
  });

  it('writes nothing as a member', async () => {
    const { w, a } = await setup({ as: 'bob' });
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({ devices: [hubRow(a.dev1!.id, { name_hint: 'Mac' })] }));
    expect(await labelUnnamedDevices(w.context, w.org)).toEqual([]);
    expect(w.client.of(`GET /v1/orgs/${w.org}/devices`)).toHaveLength(0);
  });

  it('names nothing for an org whose log is not known', async () => {
    const { w, a } = await setup();
    const rows = [hubRow(a.dev1!.id, { name_hint: 'Mac' }) as HubDevice];
    expect(unnamed(w.store.getState(), 'unknown-org', rows, new Set())).toEqual([]);
    expect(unnamed(w.store.getState(), w.org, rows, new Set())).toEqual([{ device: a.dev1!.id, name: 'Mac' }]);
    expect(unnamed(w.store.getState(), w.org, rows, new Set([a.dev1!.id]))).toEqual([]);
  });

  it('runs once per org and sign-in, and again after a failure', async () => {
    const { w, a } = await setup();
    let answer: unknown = null;
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => answer);
    expect(await labelUnnamedDevicesOnce(w.context, w.org)).toBeNull();
    answer = { devices: [hubRow(a.dev1!.id, { name_hint: 'Mac Studio M5 Ultra' })] };
    expect(await labelUnnamedDevicesOnce(w.context, w.org)).toEqual([a.dev1!.id]);
    expect(await labelUnnamedDevicesOnce(w.context, w.org)).toBeNull();
    expect(w.client.of(`GET /v1/orgs/${w.org}/devices`)).toHaveLength(2);
  });
});
