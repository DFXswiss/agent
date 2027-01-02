// U-WEB-monitoring-overview: shapes, live samples, freshness (stale past the hub's `stale_at`), the hub's network
// rates, shares, the VM of each session and the summary, and the tree device → VM → session (06-web.md section 9.1,
// 08-monitoring.md section 6).
import { describe, expect, it } from 'vitest';
import figures from '../../../../contracts/fixtures/api/monitoring-overview.response/valid/figures.json';
import {
  applySamples,
  buildTree,
  carryOver,
  entityKey,
  lists,
  costUsd,
  frameSamples,
  freshness,
  isSample,
  isUsage,
  netRates,
  parseOverview,
  withSessionVm,
} from '../../../src/core/monitoring/overview';
import { HubError } from '../../../src/core/net/signedFetch';
import { DEV, DEV2, iso, overviewBody, S1, S2, sample, SUMMARY, T0, TASK, usage, WG, WG2 } from './fixtures';

describe('overview shapes', () => {
  it('parses the hub overview and marks items without a sample stale', () => {
    const overview = parseOverview(overviewBody());
    expect(overview.devices).toHaveLength(1);
    expect(overview.devices[0]).toMatchObject({ device_id: DEV, capacity_reasons: [], stale: false });
    expect(overview.summary).toEqual(SUMMARY);
    expect(overview.sessions.map((item) => item.vm_id)).toEqual(['vm-00000001', 'vm-00000002']);
    expect(overview.vms.map((vm) => [vm.vm_id, vm.stale])).toEqual([
      ['vm-00000001', false],
      ['vm-00000002', true],
    ]);
    expect(overview.sessions[1]).toMatchObject({ session_id: S2, usage: null, stale: true });
  });

  it('keeps what the hub says a session does, and names nothing without it', () => {
    const good = overviewBody();
    const [first, second] = parseOverview({
      ...good,
      sessions: [{ ...good.sessions[0], meaning: 'works' }, good.sessions[1]],
    }).sessions;
    expect(first).toMatchObject({ meaning: 'works' });
    expect(second).not.toHaveProperty('meaning');
  });

  it('keeps the session cap of a current hub and ignores a malformed one', () => {
    const good = overviewBody();
    const cut = parseOverview({ ...good, sessions_total: 4812, truncated: true, devices_truncated: true });
    expect(cut.sessions_total).toBe(4812);
    expect(cut.truncated).toBe(true);
    expect(cut.devices_truncated).toBe(true);
    // the cap stays when live samples change the overview
    const applied = applySamples(
      cut,
      frameSamples({ samples: [{ entity_kind: 'device', entity_id: DEV, sample: sample(T0 + 60_000) }] }),
    );
    expect(applied.overview).toMatchObject({ sessions_total: 4812, truncated: true });
    for (const sessions_total of [-1, 1.5, '7', null]) {
      const odd = parseOverview({ ...good, sessions_total, truncated: 'yes', devices_truncated: 1 });
      expect('sessions_total' in odd).toBe(false);
      expect('truncated' in odd).toBe(false);
      expect('devices_truncated' in odd).toBe(false);
    }
  });

  it('leaves malformed items out and refuses a malformed body', () => {
    const good = overviewBody();
    const overview = parseOverview({
      devices: [
        ...good.devices,
        null,
        { ...good.devices[0], online: 'yes' },
        { ...good.devices[0], capacity: {} },
        { ...good.devices[0], capacity_low: 1 },
        { ...good.devices[0], memory_use: null },
        { ...good.devices[0], latest: { ts: 'x' } },
      ],
      vms: [
        ...good.vms,
        { ...good.vms[0], state: 5 },
        { ...good.vms[0], wg_id: 7 },
        { ...good.vms[0], wg_id: null },
        { ...good.vms[0], latest: 3 },
      ],
      sessions: [
        ...good.sessions,
        { ...good.sessions[0], wg_id: null },
        { ...good.sessions[0], state: null },
        { ...good.sessions[0], usage: { requests: -1 } },
        { ...good.sessions[0], latest: 'x' },
        { ...good.sessions[0], vm_id: 7 },
        { ...good.sessions[0], vm_id: null },
        // the hub's context share is part of every session (the old form without it is refused)
        { ...good.sessions[0], context_share: undefined },
        { ...good.sessions[0], context_share: '0.5' },
      ],
      summary: SUMMARY,
    });
    expect(overview.devices).toHaveLength(1);
    expect(overview.vms).toHaveLength(3);
    expect(overview.vms[2]!.wg_id).toBeNull();
    expect(overview.sessions).toHaveLength(3);
    expect(overview.sessions[2]!.vm_id).toBeNull();
    expect(() => parseOverview(null)).toThrow(HubError);
    expect(() => parseOverview({ devices: [], vms: {}, sessions: [], summary: SUMMARY })).toThrow(HubError);
    // the hub's summary is part of every answer: without it, or malformed, the answer is refused
    expect(() => parseOverview({ ...good, summary: undefined })).toThrow(HubError);
    for (const summary of [
      { ...SUMMARY, capacity_low: -1 },
      { ...SUMMARY, memory_alarms: '1' },
      { ...SUMMARY, unassigned: 1.5 },
    ]) {
      expect(() => parseOverview({ ...good, summary })).toThrow(HubError);
    }
  });

  it('checks samples and usage rows', () => {
    expect(isSample(sample(T0))).toBe(true);
    expect(isSample(sample(T0, { cpu_ratio: null }))).toBe(true);
    expect(isSample({ ...sample(T0), ts: 'never' })).toBe(false);
    expect(isSample({ ...sample(T0), ts: 5 })).toBe(false);
    expect(isSample({ ...sample(T0), reachable: 1 })).toBe(false);
    expect(isSample({ ...sample(T0), state: null })).toBe(false);
    expect(isSample({ ...sample(T0), mem_used_bytes: -1 })).toBe(false);
    expect(isSample({ ...sample(T0), cpu_ratio: Number.NaN })).toBe(false);
    expect(isSample({ ...sample(T0), cpu_ratio: '1' })).toBe(false);
    expect(isSample([])).toBe(false);
    // the hub's shares (0…1 or null) and its moment of staleness are part of every sample: the old form is refused
    expect(isSample(sample(T0, { mem_share: null, disk_share: 1, guest_mem_available_share: 0 }))).toBe(true);
    expect(isSample({ ...sample(T0), mem_share: 1.5 })).toBe(false);
    expect(isSample({ ...sample(T0), disk_share: -0.1 })).toBe(false);
    expect(isSample({ ...sample(T0), guest_mem_available_share: undefined })).toBe(false);
    expect(isSample({ ...sample(T0), stale_at: undefined })).toBe(false);
    expect(isSample({ ...sample(T0), stale_at: 'soon' })).toBe(false);
    expect(isUsage(usage())).toBe(true);
    expect(isUsage(usage({ last_provider: null }))).toBe(true);
    expect(isUsage({ ...usage(), last_provider: 3 })).toBe(false);
    expect(isUsage({ ...usage(), cost_basis: null })).toBe(false);
    expect(isUsage({ ...usage(), updated_at: null })).toBe(false);
    expect(isUsage({ ...usage(), output_tokens: 1.5 })).toBe(false);
    expect(isUsage(null)).toBe(false);
  });
});

describe('live samples', () => {
  const frame = (kind: string, id: string, ts: number, extra = {}) => ({
    entity_kind: kind,
    entity_id: id,
    sample: sample(ts, extra),
  });

  it('reads the samples of a metrics frame', () => {
    expect(frameSamples(null)).toEqual([]);
    expect(frameSamples({ samples: 'x' })).toEqual([]);
    const found = frameSamples({
      samples: [
        frame('device', DEV, T0),
        frame('pod', 'x', T0),
        { entity_kind: 'vm', entity_id: 3 },
        null,
        {
          entity_kind: 'vm',
          entity_id: 'vm-1',
          sample: {},
        },
      ],
    });
    expect(found).toHaveLength(1);
  });

  it('keeps the newest sample per entity with the rates the hub gave it', () => {
    const overview = parseOverview(overviewBody());
    const applied = applySamples(
      overview,
      frameSamples({
        samples: [
          frame('device', DEV, T0 + 15_000, { net_rx_bytes: 16_000, net_rx_rate: 1000, net_tx_rate: 0 }),
          frame('vm', 'vm-00000002', T0 + 15_000),
          frame('session', S1, T0 + 15_000, { cpu_ratio: 1.5 }),
        ],
      }),
    );
    expect(applied.unknown).toEqual([]);
    const device = applied.overview.devices[0]!;
    expect(device.latest!.net_rx_bytes).toBe(16_000);
    expect(netRates(device)).toEqual({ rx: 1000, tx: 0 });
    expect(applied.overview.vms[1]).toMatchObject({ stale: false });
    expect(applied.overview.sessions[0]!.latest!.cpu_ratio).toBe(1.5);
    // an older or repeated sample changes nothing (at-least-once delivery)
    const again = applySamples(applied.overview, frameSamples({ samples: [frame('device', DEV, T0 + 15_000)] }));
    expect(again.overview).toBe(applied.overview);
    const older = applySamples(applied.overview, frameSamples({ samples: [frame('device', DEV, T0)] }));
    expect(older.overview).toBe(applied.overview);
  });

  it('reports samples of entities the overview does not list', () => {
    const overview = parseOverview(overviewBody());
    const applied = applySamples(overview, frameSamples({ samples: [frame('vm', 'vm-0000000f', T0)] }));
    expect(applied).toEqual({ overview, unknown: ['vm vm-0000000f'] });
    expect(entityKey('session', S1)).toBe(`session ${S1}`);
    expect(lists(overview, `device ${DEV}`)).toBe(true);
    expect(lists(overview, 'vm vm-00000002')).toBe(true);
    expect(lists(overview, `session ${S2}`)).toBe(true);
    expect(lists(overview, 'vm vm-0000000f')).toBe(false);
  });
});

describe('carry over', () => {
  it('keeps newer live samples across a read and takes the summary of the read', () => {
    const old = applySamples(
      parseOverview(overviewBody()),
      frameSamples({
        samples: [
          { entity_kind: 'device', entity_id: DEV, sample: sample(T0 + 15_000) },
          { entity_kind: 'vm', entity_id: 'vm-00000001', sample: sample(T0 + 15_000) },
          { entity_kind: 'session', entity_id: S1, sample: sample(T0 + 15_000) },
        ],
      }),
    ).overview;
    const body = overviewBody();
    const read = parseOverview({
      ...body,
      // the device: the same sample as the live one; the VM: an older one; S1: a newer one; S2: none either way
      devices: [{ ...body.devices[0], latest: sample(T0 + 15_000) }],
      vms: [body.vms[0], { ...body.vms[1], latest: null }],
      sessions: [{ ...body.sessions[0], latest: sample(T0 + 30_000) }, body.sessions[1]],
      summary: { ...SUMMARY, unassigned: 2 },
    });
    const carried = carryOver(old, read);
    expect(carried.devices[0]!.latest!.ts).toBe(iso(T0 + 15_000));
    expect(carried.vms[0]!.latest!.ts).toBe(iso(T0 + 15_000));
    expect(carried.vms[1]!.latest).toBeNull();
    expect(carried.sessions[0]!.latest!.ts).toBe(iso(T0 + 30_000));
    expect(carried.sessions[1]!.latest).toBeNull();
    expect(carried.summary).toEqual({ ...SUMMARY, unassigned: 2 });
    expect(carryOver(null, read)).toBe(read);
    // an entity the old overview did not have, and one whose newest sample aged out at the hub: the read is shown as
    // it is, the hub no longer reports a sample (owner rule 2026-12-10)
    const fresh = parseOverview({ ...body, vms: [], devices: [{ ...body.devices[0], latest: null }] });
    expect(carryOver(old, fresh).devices[0]!.latest).toBeNull();
    expect(carryOver(parseOverview({ ...body, sessions: [] }), read).sessions[0]!.latest!.ts).toBe(iso(T0 + 30_000));
  });

  it('follows the VM a live session row names', () => {
    const overview = parseOverview(overviewBody());
    const moved = withSessionVm(overview, S1, 'vm-00000002');
    expect(moved.sessions[0]!.vm_id).toBe('vm-00000002');
    expect(withSessionVm(moved, S1, 'vm-00000002')).toBe(moved);
    expect(withSessionVm(overview, 'unknown', null)).toBe(overview);
    expect(withSessionVm(overview, S2, null).sessions[1]!.vm_id).toBeNull();
  });
});

describe('derived values', () => {
  it("counts the age on the client clock and greys values once it is past the hub's stale_at", () => {
    const item = { latest: sample(T0), stale: false }; // the hub's stale_at: T0 + 60 s
    expect(freshness(item, T0 + 60_000)).toEqual({ stale: false, ageMs: 60_000 });
    expect(freshness(item, T0 + 60_001)).toEqual({ stale: true, ageMs: 60_001 });
    // the moment is the hub's: a sample it marks stale earlier is greyed earlier
    expect(freshness({ latest: sample(T0, { stale_at: iso(T0 + 1000) }), stale: false }, T0 + 1001)).toEqual({
      stale: true,
      ageMs: 1001,
    });
    expect(freshness(item, T0 - 5000)).toEqual({ stale: false, ageMs: 0 });
    expect(freshness({ ...item, stale: true }, T0)).toEqual({ stale: true, ageMs: 0 });
    expect(freshness({ latest: null, stale: false }, T0)).toEqual({ stale: true, ageMs: null });
  });

  it('shows the network rates the hub gave the newest sample, only both together', () => {
    const latest = sample(T0, { net_rx_rate: 1000, net_tx_rate: 100 });
    expect(netRates({ latest, stale: false })).toEqual({ rx: 1000, tx: 100 });
    expect(netRates({ latest: null, stale: false })).toBeNull();
    expect(netRates({ latest: { ...latest, net_tx_rate: null }, stale: false })).toBeNull();
    expect(netRates({ latest: { ...latest, net_rx_rate: null }, stale: false })).toBeNull();
    expect(isSample({ ...latest, net_rx_rate: -1 })).toBe(false);
    expect(isSample({ ...latest, net_tx_rate: undefined })).toBe(false);
  });

  it("shows the hub's cost in USD (a unit, presentation only)", () => {
    expect(costUsd(usage())).toBeCloseTo(0.012345);
  });
});

describe('the hub figures of the overview (shared fixture)', () => {
  it('takes the summary, the low reasons, the rates and the VM of each session as the hub serves them', () => {
    // contracts/fixtures/api/monitoring-overview.response/valid/figures.json: the hub tests produce it, the agent tool
    // prints it
    const overview = parseOverview(figures);
    expect(overview.summary).toEqual({ capacity_low: 0, memory_alarms: 1, unassigned: 2 });
    const [low, ok] = overview.devices;
    // a CPU at 100 % is the device's load score, not a capacity warning: the warning shows room (ADR-819)
    expect([low!.capacity_low, low!.capacity_reasons, low!.load!.score_pct, low!.memory_use.short]).toEqual([
      false,
      [],
      100,
      false,
    ]);
    expect(low!.load).toEqual({ ...low!.load, cpu_pct: 100, memory_pct: 47, fresh: true });
    expect([ok!.capacity_low, ok!.capacity_reasons]).toEqual([false, []]);
    expect(netRates(low!)).toEqual({ rx: 1000, tx: 2000 });
    expect(netRates(ok!)).toBeNull();
    // the shares and the moment of staleness are the hub's, as is the share of the context window
    expect([low!.latest!.mem_share, low!.latest!.disk_share, low!.latest!.stale_at]).toEqual([
      0.25,
      0.25,
      '2026-12-04T12:01:00.000Z',
    ]);
    expect(overview.vms[0]!.latest!.guest_mem_available_share).toBe(0.125);
    expect(overview.sessions.map((item) => item.context_share)).toEqual([0.0703125, null]);
    const tree = buildTree(overview);
    expect(tree.devices.map((node) => [node.device.device_id, node.vms.map((item) => item.vm.vm_id)])).toEqual([
      ['01930014-0000-7000-8000-000000000071', ['vm-0a000071']],
      ['01930014-0000-7000-8000-000000000072', []],
    ]);
    expect(tree.devices[0]!.vms[0]!.sessions.map((item) => item.session_id)).toEqual([
      '01930005-0000-7000-8000-000000000071',
    ]);
    // unassigned (the hub's 2): the VM of an unlisted device and the suspended session without a VM
    expect(tree.vms.map((node) => node.vm.vm_id)).toEqual(['vm-0a000079']);
    expect(tree.sessions.map((item) => [item.session_id, item.vm_id])).toEqual([
      ['01930005-0000-7000-8000-000000000072', null],
    ]);
  });
});

describe('tree', () => {
  it('places sessions under the VM their row names', () => {
    const overview = parseOverview(overviewBody());
    const tree = buildTree(overview);
    expect(tree.devices).toHaveLength(1);
    expect(tree.devices[0]!.vms.map((node) => [node.vm.vm_id, node.sessions.map((s) => s.session_id)])).toEqual([
      ['vm-00000001', [S1]],
      ['vm-00000002', [S2]],
    ]);
    expect(tree.vms).toEqual([]);
    expect(tree.sessions).toEqual([]);
  });

  it('lists sessions without a listed VM and VMs without a listed device separately', () => {
    const body = overviewBody();
    const overview = parseOverview({
      ...body,
      vms: [
        ...body.vms,
        { vm_id: 'vm-00000003', device_id: DEV2, wg_id: WG, state: 'running', latest: null },
        { vm_id: 'vm-00000004', device_id: DEV2, wg_id: null, state: 'pool', latest: null },
      ],
      sessions: [
        { ...body.sessions[0], vm_id: null },
        { ...body.sessions[1], vm_id: 'vm-0000000f' },
        {
          session_id: 'third',
          task_id: TASK,
          wg_id: 'other-wg',
          state: 'working',
          vm_id: null,
          latest: null,
          usage: null,
          context_share: null,
        },
      ],
    });
    // S1: its row names no VM; S2: its row names a VM the overview does not list (the only VM of WG2 is no guess)
    const tree = buildTree(overview);
    expect(tree.sessions.map((s) => s.session_id)).toEqual([S1, S2, 'third']);
    expect(tree.vms.map((node) => node.vm.vm_id)).toEqual(['vm-00000003', 'vm-00000004']);
    expect(tree.devices[0]!.vms.every((node) => node.sessions.length === 0)).toBe(true);
    expect(WG2).not.toBe(WG);
  });
});
