// U-WEB-core-org (device names): the hardware name a device's runner proposes (`name_hint`) – its check, and the
// admin's client writing it once as the label of every device without one, never over a label a person set.
import { describe, expect, it } from 'vitest';
import { openEvent } from '../../../src/core/crypto/event';
import { ORG } from '../../../src/core/log/state';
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
import { putEvents } from '../../../src/core/store/slices/events';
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

/** A `device.profile` label (one a person set), verified unless said otherwise. */
function label(w: OrgWorld, device: string, text: string, status: 'verified' | 'unverifiable' = 'verified') {
  putEvents(w.store, w.org, [
    {
      org: w.org,
      scopeId: w.org,
      scopeSeq: status === 'verified' ? 50 : 51,
      receivedAt: null,
      event: {},
      status,
      code: status === 'verified' ? null : 'signature_invalid',
      header: { kind: 'device.profile', ref: device, author: w.me.id, wg: '', id: 'label' },
      body: { label: text },
    },
  ]);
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

  it('counts a label the reader could not verify as a label', async () => {
    const { w, a } = await setup();
    label(w, a.dev1!.id, 'Studio', 'unverifiable');
    w.client.on(`GET /v1/orgs/${w.org}/devices`, () => ({ devices: [hubRow(a.dev1!.id, { name_hint: 'Mac mini' })] }));
    expect(await labelUnnamedDevices(w.context, w.org)).toEqual([]);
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
    expect(unnamed(w.store.getState(), 'unknown-org', rows)).toEqual([]);
    expect(unnamed(w.store.getState(), w.org, rows)).toEqual([{ device: a.dev1!.id, name: 'Mac' }]);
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
