// U-WEB-core-org (device names): the hardware name a device's runner proposes (`name_hint`) – its check, and the
// admin's client writing it once as the label of every device without one, never over a label a person set.
import { describe, expect, it } from 'vitest';
import { newHeader, openEvent, sealEvent } from '../../../src/core/crypto/event';
import { ORG } from '../../../src/core/log/state';
import { keyRing } from '../../../src/core/org/batch';
import {
  labelUnnamedDevices,
  labelUnnamedDevicesOnce,
  MAX_PAGES,
  PROFILE_PAGES,
  profiled,
  unnamed,
} from '../../../src/core/org/device-names';
import { type HubDevice, loadOrgDevices } from '../../../src/core/org/devices';
import {
  hostName,
  isHostHint,
  NAME_MAX,
  nameHint,
  proposedLabel,
  withHostName,
  withNameHint,
} from '../../../src/core/org/name-hint';
import { bodyJson } from '../../../src/core/encoding/json';
import { uuid7 } from '../../../src/core/encoding/ids';
import { formatTime } from '../../../src/core/encoding/time';
import { EventReader } from '../../../src/core/store/reader';
import { MAX_EVENTS, putEvents } from '../../../src/core/store/slices/events';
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
  capacity_reasons: [],
  memory_use: { used_mib: 0, budget_mib: 8192, share: 0, short: false, low_below_mib: 819.2 },
  load: null,
  session_limit: null,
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

/** A verified `device.profile` label (one a person set) the live channel brought into the store. */
function label(w: OrgWorld, device: string, text: string, scopeSeq = 50) {
  const header = { kind: 'device.profile', ref: device, author: w.me.id, wg: '', id: 'label' };
  putEvents(w.store, w.org, [
    {
      org: w.org,
      scopeId: w.org,
      scopeSeq,
      receivedAt: null,
      event: { header },
      status: 'verified',
      code: null,
      header,
      body: { label: text },
    },
  ]);
}

/** The context reads pulled events with the real event reader; `refreshes` false: the org log cannot be refreshed. */
function realReader(w: OrgWorld, refreshes = true): EventReader {
  const reader = new EventReader(w.store, { trigger: async () => refreshes });
  w.context.ingest.mockImplementation((org, scope, items) => reader.ingest(org, scope, items));
  return reader;
}

/** A sealed `device.profile` of ada for `device` (`lh` beyond the verified head when given). */
async function sealedLabel(w: OrgWorld, ada: Actor, device: string, text: string, lh?: number) {
  const epoch = w.world.state.epoch(ORG, w.org);
  const header = newHeader({
    id: uuid7(Date.now()),
    org: w.org,
    scope: ORG,
    scope_id: w.org,
    epoch,
    author: ada.id,
    kind: 'device.profile',
    ts: formatTime(Date.now()),
    lh: lh ?? w.world.log!.head.seq,
    ref: device,
  });
  const key = keyRing(w.store, w.org)(ORG, w.org, epoch)!;
  return sealEvent(key, header, bodyJson({ label: text }), ada.identity.sig.privateKey);
}

/** The hub answers `events` (scope_seq ascending) newest first in pages of `PAGE_MAX`, as `before`/`limit` ask. */
function servePages(w: OrgWorld, events: readonly unknown[]) {
  w.client.on(`GET /v1/scopes/${w.org}/events`, (_body, target) => {
    const query = new URL(target, 'https://hub.example').searchParams;
    const before = Number(query.get('before'));
    const below = events
      .map((event, i) => ({ scope_seq: i + 1, received_at: null, event }))
      .filter((item) => item.scope_seq < before);
    const page = below.slice(-Number(query.get('limit')));
    const more = page.length < below.length;
    return { events: page, next_before: more ? page[0]!.scope_seq : null, head: events.length };
  });
}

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
    label(w, a.dev2!.id, 'Build machine');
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
    const pulls = w.client.of(`GET /v1/scopes/${w.org}/events`).map((call) => call.target);
    expect(pulls.some((target) => target.includes('kinds=device.profile'))).toBe(true);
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
    // both pages before the decision, and both again directly before the write (`stillUnnamed`)
    expect(pulls).toHaveLength(4);
    expect(pulls.every((target) => target.includes('kinds=device.profile') && target.includes('limit=1000'))).toBe(
      true,
    );
  });

  it('writes nothing when the profiles have more than PROFILE_PAGES pages', async () => {
    const { w, a } = await setup();
    // always an older page (each one further back: a page that leads no further back is refused as `unavailable`)
    w.client.on(`GET /v1/scopes/${w.org}/events`, (_body, target) => ({
      events: [],
      next_before: Math.min(Number(/before=(\d+)/.exec(target)![1]) - 1, 1000),
      head: 9,
    }));
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({ devices: [hubRow(a.dev1!.id, { name_hint: 'Mac mini' })] }));
    expect(await labelUnnamedDevices(w.context, w.org)).toEqual([]);
    expect(w.client.of(`GET /v1/scopes/${w.org}/events`)).toHaveLength(PROFILE_PAGES);
    expect(w.client.of(`GET /v1/orgs/${w.org}/devices`)).toHaveLength(0);
    expect(w.hub.events).toEqual([]);
  });

  it('counts a label the reader finds unverifiable as a label (real reader)', async () => {
    const { w, a } = await setup();
    realReader(w);
    const good = await sealedLabel(w, a.ada!, a.dev2!.id, 'Build machine');
    const broken = (await sealedLabel(w, a.ada!, a.dev1!.id, 'Studio')) as { sig: string };
    servePages(w, [good, { ...broken, sig: `${broken.sig.slice(0, -4)}AAAA` }]);
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({
      devices: [hubRow(a.dev1!.id, { name_hint: 'Mac mini' }), hubRow(a.dev2!.id, { name_hint: 'Mac Pro' })],
    }));
    expect(await labelUnnamedDevices(w.context, w.org)).toEqual([]);
    expect(w.hub.events).toEqual([]);
    const statuses = [...w.store.getState().events[w.org]!.entries.values()].map((e) => [e.status, e.header]);
    expect(statuses).toEqual([
      ['verified', expect.objectContaining({ ref: a.dev2!.id })],
      ['unverifiable', null],
    ]);
  });

  it('counts a label that stays pending as a label (real reader, the log cannot be refreshed)', async () => {
    const { w, a } = await setup();
    realReader(w, false);
    servePages(w, [await sealedLabel(w, a.ada!, a.dev1!.id, 'Studio', w.world.log!.head.seq + 5)]);
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({ devices: [hubRow(a.dev1!.id, { name_hint: 'Mac mini' })] }));
    expect(await labelUnnamedDevices(w.context, w.org)).toEqual([]);
    expect(w.hub.events).toEqual([]);
    expect([...w.store.getState().events[w.org]!.entries.values()].map((e) => e.status)).toEqual(['pending']);
  });

  it('counts a label the store evicted after reading it (more than MAX_EVENTS profiles)', async () => {
    const { w, a } = await setup();
    realReader(w, false);
    const lh = w.world.log!.head.seq + 5;
    const raw = (ref: string, i: number) => ({
      header: { kind: 'device.profile', ref, org: w.org, scope: ORG, scope_id: w.org, lh, id: `e${i}` },
      ct: '',
      sig: '',
    });
    // the oldest event labels dev1; the newer ones fill the store beyond its bound
    const events = [raw(a.dev1!.id, 0), ...Array.from({ length: MAX_EVENTS }, (_, i) => raw(`other-${i}`, i + 1))];
    servePages(w, events);
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({ devices: [hubRow(a.dev1!.id, { name_hint: 'Mac mini' })] }));
    expect(await labelUnnamedDevices(w.context, w.org)).toEqual([]);
    expect(w.hub.events).toEqual([]);
    expect(w.store.getState().events[w.org]!.entries.has(1)).toBe(false); // evicted
  });

  it('writes nothing when a profile event names no device', async () => {
    const { w, a } = await setup();
    servePages(w, [{ header: { kind: 'device.profile' } }]);
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({ devices: [hubRow(a.dev1!.id, { name_hint: 'Mac mini' })] }));
    expect(await labelUnnamedDevices(w.context, w.org)).toEqual([]);
    servePages(w, [{ header: { kind: 'task.meta', ref: a.dev2!.id } }, {}]);
    expect(await labelUnnamedDevices(w.context, w.org)).toEqual([]);
    servePages(w, [{ header: { kind: 'device.profile', ref: '' } }]);
    expect(await labelUnnamedDevices(w.context, w.org)).toEqual([]);
    expect(w.hub.events).toEqual([]);
  });

  it('reads nothing in and labels nothing when a page of profiles arrives after a sign-out', async () => {
    const { w, a } = await setup();
    w.client.on(`GET /v1/scopes/${w.org}/events`, () => {
      // a sign-out while the profiles are read
      w.store.reset();
      return { events: [], next_before: null, head: 0 };
    });
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({ devices: [hubRow(a.dev1!.id, { name_hint: 'Mac mini' })] }));
    await expect(labelUnnamedDevices(w.context, w.org)).rejects.toMatchObject({ code: 'unauthorized' });
    expect(w.ingested).toEqual([]);
    expect(w.client.of(`GET /v1/orgs/${w.org}/devices`)).toHaveLength(0);
    expect(w.hub.events).toEqual([]);
  });

  it('labels nothing from the next person’s store when the hub list arrives after a sign-out', async () => {
    const { w, a } = await setup();
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => {
      // a sign-out while the hub lists the devices
      w.store.reset();
      return { devices: [hubRow(a.dev1!.id, { name_hint: 'Mac mini' })] };
    });
    await expect(labelUnnamedDevices(w.context, w.org)).rejects.toMatchObject({ code: 'unauthorized' });
    expect(w.client.of(`GET /v1/orgs/${w.org}/devices`)).toHaveLength(1);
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

  it('labels nothing when a fresh profile event names no device, so no label can be ruled out', async () => {
    const { w, a } = await setup();
    let reads = 0;
    w.client.on(`GET /v1/scopes/${w.org}/events`, () => {
      reads += 1;
      const nameless = { scope_seq: 61, received_at: null, event: { header: { kind: 'device.profile', ref: '' } } };
      return { events: reads === 1 ? [] : [nameless], next_before: null, head: 61 };
    });
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({ devices: [hubRow(a.dev1!.id, { name_hint: 'Mac mini' })] }));
    expect(await labelUnnamedDevices(w.context, w.org)).toEqual([]);
    expect(reads).toBe(2);
    expect(w.hub.events).toEqual([]);
  });

  it('labels nothing when a sign-out comes while the fresh profiles are entered', async () => {
    const { w, a } = await setup();
    let entered = 0;
    w.context.ingest.mockImplementation(async () => {
      entered += 1;
      if (entered === 2) w.store.reset();
    });
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({ devices: [hubRow(a.dev1!.id, { name_hint: 'Mac mini' })] }));
    await expect(labelUnnamedDevices(w.context, w.org)).rejects.toMatchObject({ code: 'unauthorized' });
    expect(entered).toBe(2);
    expect(w.hub.events).toEqual([]);
  });

  it('names nothing for an org whose log is not known', async () => {
    const { w, a } = await setup();
    const rows = [hubRow(a.dev1!.id, { name_hint: 'Mac' }) as unknown as HubDevice];
    expect(unnamed(w.store.getState(), 'unknown-org', rows, new Set())).toEqual([]);
    expect(unnamed(w.store.getState(), w.org, rows, new Set())).toEqual([{ device: a.dev1!.id, name: 'Mac' }]);
    expect(unnamed(w.store.getState(), w.org, rows, new Set([a.dev1!.id]))).toEqual([]);
    // a device that proposes no name gets none
    const silent = [hubRow(a.dev1!.id, { name_hint: undefined, host_name: undefined }) as unknown as HubDevice];
    expect(unnamed(w.store.getState(), w.org, silent, new Set())).toEqual([]);
    // the store's entries count by their unchecked header, whatever their status; other kinds do not
    putEvents(w.store, w.org, [
      {
        org: w.org,
        scopeId: w.org,
        scopeSeq: 7,
        receivedAt: null,
        event: { header: { kind: 'task.meta', ref: a.dev1!.id } },
        status: 'pending',
        code: null,
        header: null,
        body: null,
      },
    ]);
    expect(unnamed(w.store.getState(), w.org, rows, new Set())).toHaveLength(1);
    putEvents(w.store, w.org, [
      {
        org: w.org,
        scopeId: w.org,
        scopeSeq: 8,
        receivedAt: null,
        event: { header: { kind: 'device.profile', ref: a.dev1!.id } },
        status: 'pending',
        code: null,
        header: null,
        body: null,
      },
    ]);
    expect(unnamed(w.store.getState(), w.org, rows, new Set())).toEqual([]);
    expect(profiled(w.store.getState(), 'no-events')).toEqual(new Set());
    // an entry without an event object names nothing
    putEvents(w.store, 'bare', [
      {
        org: w.org,
        scopeId: 'bare',
        scopeSeq: 1,
        receivedAt: null,
        event: null,
        status: 'unverifiable',
        code: 'header_invalid',
        header: null,
        body: null,
      },
    ]);
    expect(profiled(w.store.getState(), 'bare')).toEqual(new Set());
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

describe('the host name (ADR-3033)', () => {
  it('is one label without white space, dot or control character, never localhost', () => {
    expect(hostName(' runner-07 ')).toBe('runner-07');
    expect(hostName('büro-07')).toBe('büro-07');
    expect(hostName('x'.repeat(NAME_MAX))).toBe('x'.repeat(NAME_MAX));
    for (const bad of [undefined, 7, '', 'runner-07.example.org', 'runner 07', 'a\u00a0b', 'a\u0085b', 'LocalHost']) {
      expect(hostName(bad)).toBeNull();
    }
    expect(withHostName('runner-07')).toEqual({ host_name: 'runner-07' });
    expect(withHostName('runner-07.example.org')).toEqual({});
  });

  it('makes the label from the host name and the hardware name', () => {
    expect(proposedLabel('runner-07', 'Mac mini M4')).toBe('runner-07 · Mac mini M4');
    expect(proposedLabel('runner-07', undefined)).toBe('runner-07');
    expect(proposedLabel(undefined, 'Mac mini M4')).toBe('Mac mini M4');
    expect(proposedLabel(undefined, undefined)).toBeNull();
    const long = 'x'.repeat(NAME_MAX - 3);
    expect(proposedLabel('runner-07', long)).toBe(long);
  });

  it('is proposed alone when the hardware name is the host name (a computer without a model)', () => {
    for (const hint of ['runner-07', ' Runner-07 ', 'runner-07.example.org', 'RUNNER-07.Example.Org']) {
      expect(isHostHint('runner-07', hint)).toBe(true);
      expect(proposedLabel('runner-07', hint)).toBe('runner-07');
    }
    for (const hint of ['Mac mini M4', 'runner-070', 'runner-07 box', 'example.runner-07']) {
      expect(isHostHint('runner-07', hint)).toBe(false);
    }
    expect(isHostHint(undefined, 'runner-07')).toBe(false);
    expect(isHostHint('runner-07', undefined)).toBe(false);
  });

  it('is kept in the hub list and a malformed one is dropped, never the row', async () => {
    const { w } = await setup();
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({
      devices: [hubRow('d1', { host_name: 'runner-07' }), hubRow('d2', { host_name: 'a.b' }), hubRow('d3')],
    }));
    const { rows } = await loadOrgDevices(w.context, w.org);
    expect(rows.map((row) => row.host_name)).toEqual(['runner-07', undefined, undefined]);
    expect(rows[1]).not.toHaveProperty('host_name');
  });
});

describe('labelling devices by their host names (ADR-3033)', () => {
  const platform = (id: string, extra: Record<string, unknown> = {}) =>
    hubRow(id, { kind: 'platform', host_name: 'runner-07', name_hint: 'Mac mini M4', ...extra });

  it('labels a device without a label "<host name> · <hardware>", or by one of them', async () => {
    const { w, a } = await setup();
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({
      devices: [platform(a.dev1!.id), platform(a.dev2!.id, { host_name: 'runner-08', name_hint: undefined })],
    }));
    expect(await labelUnnamedDevices(w.context, w.org)).toEqual([a.dev1!.id, a.dev2!.id]);
    expect(await labelsWritten(w, a.ada!)).toEqual([
      [a.dev1!.id, 'runner-07 · Mac mini M4'],
      [a.dev2!.id, 'runner-08'],
    ]);
  });

  it('labels a device by its hardware name alone while no host name is known', async () => {
    const { w, a } = await setup();
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({
      devices: [platform(a.dev1!.id, { host_name: undefined })],
    }));
    expect(await labelUnnamedDevices(w.context, w.org)).toEqual([a.dev1!.id]);
    expect(await labelsWritten(w, a.ada!)).toEqual([[a.dev1!.id, 'Mac mini M4']]);
  });

  it('never writes over a label that is only the hardware name, and over no other label', async () => {
    const { w, a } = await setup();
    label(w, a.dev1!.id, 'Mac mini M4', 50);
    label(w, a.dev2!.id, 'Build machine', 51);
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({
      devices: [platform(a.dev1!.id), platform(a.dev2!.id)],
    }));
    expect(await labelUnnamedDevicesOnce(w.context, w.org)).toEqual([]);
    expect(w.hub.events).toEqual([]);
  });

  it('never writes over a hardware-only label, also when a person renames the device in between', async () => {
    const { w, a } = await setup();
    realReader(w);
    const pages = [await sealedLabel(w, a.ada!, a.dev1!.id, 'Mac mini M4')];
    const rename = await sealedLabel(w, a.ada!, a.dev1!.id, 'Build machine');
    servePages(w, pages);
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => {
      // a person renames the device while the list is read
      pages.push(rename);
      return { devices: [platform(a.dev1!.id)] };
    });
    expect(await labelUnnamedDevices(w.context, w.org)).toEqual([]);
    expect(w.hub.events).toEqual([]);
    // the profiles are read once: no device without a label, so no read before a write
    expect(w.client.of(`GET /v1/scopes/${w.org}/events`)).toHaveLength(1);
  });

  it('never writes the first label of a device a person labels between the read and the write', async () => {
    const { w, a } = await setup();
    let reads = 0;
    w.client.on(`GET /v1/scopes/${w.org}/events`, () => {
      reads += 1;
      if (reads === 1) return { events: [], next_before: null, head: 50 };
      // a person labels both devices after the first read
      const ids = [a.dev1!.id, a.dev2!.id];
      return {
        events: ids.map((ref, i) => ({
          scope_seq: 61 + i,
          received_at: null,
          event: { header: { kind: 'device.profile', ref } },
        })),
        next_before: null,
        head: 62,
      };
    });
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({
      devices: [platform(a.dev1!.id), platform(a.dev2!.id, { host_name: 'runner-08' })],
    }));
    expect(await labelUnnamedDevices(w.context, w.org)).toEqual([]);
    expect(w.hub.events).toEqual([]);
    // the first read, then one fresh read directly before each of the two writes it had decided
    expect(reads).toBe(3);
  });

  it('keeps a hardware-only label while no host name is known', async () => {
    const { w, a } = await setup();
    label(w, a.dev1!.id, 'Mac mini M4');
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({
      devices: [platform(a.dev1!.id, { host_name: undefined }), platform(a.dev2!.id, { name_hint: undefined })],
    }));
    label(w, a.dev2!.id, 'runner-07', 51);
    expect(await labelUnnamedDevices(w.context, w.org)).toEqual([]);
    expect(w.hub.events).toEqual([]);
  });

  it('labels a device without a model by its host name once, and never relabels its host name label', async () => {
    const { w, a } = await setup();
    // dev1 without a label; dev2 labelled by its host name, the hardware name equal but for case
    label(w, a.dev2!.id, 'Runner-08');
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({
      devices: [
        platform(a.dev1!.id, { name_hint: 'runner-07.example.org' }),
        platform(a.dev2!.id, { host_name: 'runner-08', name_hint: 'Runner-08' }),
      ],
    }));
    expect(await labelUnnamedDevices(w.context, w.org)).toEqual([a.dev1!.id]);
    expect(await labelsWritten(w, a.ada!)).toEqual([[a.dev1!.id, 'runner-07']]);
  });

  it('never relabels a label that is the host name the device proposed as its hardware name', async () => {
    const { w, a } = await setup();
    label(w, a.dev1!.id, 'runner-07');
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({
      devices: [platform(a.dev1!.id, { name_hint: 'runner-07' })],
    }));
    expect(await labelUnnamedDevices(w.context, w.org)).toEqual([]);
    expect(w.hub.events).toEqual([]);
  });

  it('keeps a hardware-only label when the two names exceed the label limit', async () => {
    const { w, a } = await setup();
    const long = 'x'.repeat(NAME_MAX - 3);
    label(w, a.dev1!.id, long);
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({ devices: [platform(a.dev1!.id, { name_hint: long })] }));
    expect(await labelUnnamedDevices(w.context, w.org)).toEqual([]);
  });

  it('never writes over a hardware-only label, whatever its order among the labels (real reader)', async () => {
    const { w, a } = await setup();
    realReader(w);
    servePages(w, [
      // dev1: a person's label after the hardware name; dev2: the hardware name after a person's label
      await sealedLabel(w, a.ada!, a.dev1!.id, 'Mac mini M4'),
      await sealedLabel(w, a.ada!, a.dev1!.id, 'Build machine'),
      await sealedLabel(w, a.ada!, a.dev2!.id, 'Build machine'),
      await sealedLabel(w, a.ada!, a.dev2!.id, 'Mac mini M4'),
    ]);
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({
      devices: [platform(a.dev1!.id), platform(a.dev2!.id)],
    }));
    expect(await labelUnnamedDevices(w.context, w.org)).toEqual([]);
    expect(w.hub.events).toEqual([]);
  });

  it('never replaces a hardware-only label it cannot verify (real reader)', async () => {
    const { w, a } = await setup();
    realReader(w, false);
    const broken = (await sealedLabel(w, a.ada!, a.dev1!.id, 'Mac mini M4')) as { sig: string };
    servePages(w, [
      { ...broken, sig: `${broken.sig.slice(0, -4)}AAAA` },
      await sealedLabel(w, a.ada!, a.dev2!.id, 'Mac mini M4', w.world.log!.head.seq + 5),
    ]);
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({
      devices: [platform(a.dev1!.id), platform(a.dev2!.id)],
    }));
    expect(await labelUnnamedDevices(w.context, w.org)).toEqual([]);
    expect(w.hub.events).toEqual([]);
    // the reader settles the two in either order; each keeps its status
    const statuses = [...w.store.getState().events[w.org]!.entries.values()].map((e) => e.status);
    expect(statuses.sort()).toEqual(['pending', 'unverifiable']);
  });
});
