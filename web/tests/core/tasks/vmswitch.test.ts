// U-WEB-core-vm-switch (KOR-70, ADR-093 sections 3 and 5; HOT-24): the switch status of an outdated workgroup VM as
// `GET /v1/workgroups/{wg}` reports it with the hub's `status` and `without_state` (KONZEPT E-58: read, never
// computed here), the outdated VMs of the devices and the request by hand.
import { describe, expect, it } from 'vitest';
import { actionErrorCode } from '../../../src/core/org/batch';
import { HubError } from '../../../src/core/net/signedFetch';
import { loadWorkgroupDevices } from '../../../src/core/tasks/placement';
import { HOLD_REASONS, outdatedVms, requestVmSwitch, shortId, upgradeOf } from '../../../src/core/tasks/vmswitch';
import derived from '../../../../contracts/fixtures/api/workgroup-get.response/valid/derived.json';
import { taskWorld } from './world';

const SINCE = '2026-11-25T10:00:00.000Z';
const S1 = '01930000-0000-7000-8000-0000000000a1';
const S2 = '01930000-0000-7000-8000-0000000000b2';

const UPGRADE = {
  golden_version: 'g2',
  golden_built_at: SINCE,
  state: 'waiting',
  holds: [{ reason: 'session_active', session_id: S1, since: SINCE }],
  sessions: [S2],
  status: 'held',
  without_state: [],
};

async function refusal(promise: Promise<unknown>): Promise<string> {
  try {
    await promise;
  } catch (error) {
    return actionErrorCode(error);
  }
  throw new Error('not refused');
}

describe('upgradeOf', () => {
  it('reads a status and drops malformed holds and sessions', () => {
    expect(upgradeOf(UPGRADE)).toEqual({
      golden_version: 'g2',
      golden_built_at: SINCE,
      state: 'waiting',
      holds: [{ reason: 'session_active', session_id: S1, since: SINCE, checkpoint_at: null }],
      sessions: [S2],
      status: 'held',
      without_state: [],
      // the hub's numbers alone (KONZEPT E-101): an answer without them has none
      holds_total: null,
      sessions_total: null,
      without_state_total: null,
    });
    expect(
      upgradeOf({
        golden_version: 'g3',
        golden_built_at: 5,
        state: 'switching',
        holds: [{ reason: 'capacity', since: SINCE }, { reason: 'later_reason', since: SINCE }, { reason: 'x' }, null],
        sessions: [S1, 7],
        status: 'switching',
        without_state: [{ session_id: S1, checkpoint_at: SINCE }, { session_id: S2, checkpoint_at: 7 }, { x: 1 }, null],
        holds_total: 3,
        sessions_total: 'x',
        without_state_total: 2,
      }),
    ).toEqual({
      golden_version: 'g3',
      golden_built_at: null,
      state: 'switching',
      // a reason this client does not know still holds the VM
      holds: [
        { reason: 'capacity', session_id: null, since: SINCE, checkpoint_at: null },
        { reason: 'unknown', session_id: null, since: SINCE, checkpoint_at: null },
      ],
      sessions: [S1],
      status: 'switching',
      without_state: [
        { session_id: S1, checkpoint_at: SINCE },
        { session_id: S2, checkpoint_at: null },
      ],
      // as the hub sent them, also where a row was dropped
      holds_total: 3,
      sessions_total: null,
      without_state_total: 2,
    });
    // the numbers of an answer that names the first rows only
    expect(upgradeOf({ ...UPGRADE, holds_total: 12, sessions_total: 64, without_state_total: 11 })).toMatchObject({
      holds_total: 12,
      sessions_total: 64,
      without_state_total: 11,
    });
    // the hub's `moves` as sent; a missing or unknown status never reads as "moves by itself"
    expect(upgradeOf({ ...UPGRADE, status: 'moves' })?.status).toBe('moves');
    expect(upgradeOf({ golden_version: 'g', state: 'waiting', holds: 'x', sessions: 'y' })).toEqual({
      golden_version: 'g',
      golden_built_at: null,
      state: 'waiting',
      holds: [],
      sessions: [],
      status: 'held',
      without_state: [],
      holds_total: null,
      sessions_total: null,
      without_state_total: null,
    });
    expect(upgradeOf({ ...UPGRADE, status: 'later_status', without_state: 'x' })).toMatchObject({
      status: 'held',
      without_state: [],
    });
  });

  it('reads the shared fixture as the hub serves it (the agent tool prints the same)', () => {
    const vm = derived.devices[0]!.vms[0]!;
    const upgrade = upgradeOf(vm.upgrade);
    expect(upgrade?.status).toBe(vm.upgrade.status);
    expect(upgrade?.without_state).toEqual(vm.upgrade.without_state);
    expect([upgrade?.holds_total, upgrade?.sessions_total, upgrade?.without_state_total]).toEqual([3, 1, 2]);
  });

  it('is null when absent or malformed', () => {
    for (const value of [null, undefined, 'x', {}, { golden_version: 1, state: 'waiting' }, { golden_version: 'g' }]) {
      expect(upgradeOf(value)).toBeNull();
    }
    expect(upgradeOf({ golden_version: 'g', state: 'done' })).toBeNull();
  });

  it('knows every hold reason of the contract', () => {
    expect([...HOLD_REASONS]).toEqual([
      'session_active',
      'subagent',
      'checkpoint_due',
      'checkpoint_missing',
      'workspace_incomplete',
      'checkpoint_impossible',
      'capacity',
      'switch_failed',
      'set_aside',
    ]);
  });
});

describe('the outdated VMs of a workgroup', () => {
  it('lists the VMs with a status in device and VM order and words their status', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/workgroups/${t.wg}`, () => ({
      devices: [
        {
          device_id: 'd1',
          vms: [
            { vm_id: 'vm-bbbbbbbb', state: 'stopped', sessions: 0, upgrade: UPGRADE, golden_version: 'g1' },
            { vm_id: 'vm-aaaaaaaa', state: 'running', sessions: 1, upgrade: null },
            { vm_id: 'vm-cccccccc', state: 'running', sessions: 1, upgrade: { state: 'waiting' } },
          ],
        },
        { device_id: 'd2', vms: [{ vm_id: 'vm-dddddddd', state: 'stopped', sessions: 0, upgrade: UPGRADE }] },
      ],
    }));
    const found = await loadWorkgroupDevices(t.context, t.wg);
    // a VM without a (valid) status carries no `upgrade` at all
    expect(found.devices[0]!.vms[0]).toEqual({ vm_id: 'vm-aaaaaaaa', state: 'running', sessions: 1 });
    expect(Object.hasOwn(found.devices[0]!.vms[0]!, 'upgrade')).toBe(false);
    const vms = outdatedVms(found.devices);
    expect(vms.map((vm) => [vm.device_id, vm.vm_id])).toEqual([
      ['d1', 'vm-bbbbbbbb'],
      ['d2', 'vm-dddddddd'],
    ]);
    expect(vms[0]!.upgrade.sessions).toEqual([S2]);
    expect(found.outdatedTotal).toBeNull();
    expect(outdatedVms([])).toEqual([]);
    expect(shortId(S1)).toBe('000000a1');
  });

  it('asks for the first ones alone and takes the number of all from the hub', async () => {
    const t = await taskWorld();
    const route = `GET /v1/workgroups/${t.wg}`;
    const vm = { vm_id: 'vm-aaaaaaaa', state: 'stopped', sessions: 0, upgrade: UPGRADE };
    t.client.on(route, () => ({ outdated_total: 14, devices: [{ device_id: 'd1', vms: [vm] }], members: [] }));
    const found = await loadWorkgroupDevices(t.context, t.wg, 10);
    expect(t.client.of(route)[0]!.target).toBe(`/v1/workgroups/${t.wg}?outdated=10`);
    expect([found.outdatedTotal, outdatedVms(found.devices).length]).toEqual([14, 1]);
    // an older hub says nothing of more; between a change and its count the hub names no number, but still says it
    expect(found.outdatedMore).toBe(false);
    t.client.on(route, () => ({ outdated_more: true, devices: [{ device_id: 'd1', vms: [vm] }], members: [] }));
    const uncounted = await loadWorkgroupDevices(t.context, t.wg, 10);
    expect([uncounted.outdatedTotal, uncounted.outdatedMore]).toEqual([null, true]);
  });
});

describe('the switch by hand', () => {
  it('posts the request and reads the preview; refusals and malformed answers fail', async () => {
    const t = await taskWorld();
    const route = `POST /v1/workgroups/${t.wg}/vms/vm-aaaaaaaa/switch`;
    let sent: unknown = null;
    t.client.on(route, (body) => {
      sent = body;
      return { vm_id: 'vm-aaaaaaaa', requested: true, requested_at: SINCE, upgrade: UPGRADE };
    });
    const answer = await requestVmSwitch(t.context, t.wg, 'vm-aaaaaaaa');
    expect(sent).toEqual({});
    expect(answer.requested).toBe(true);
    expect(answer.requested_at).toBe(SINCE);
    expect(answer.upgrade?.golden_version).toBe('g2');
    // a current VM: nothing requested
    t.client.on(route, () => ({ requested: false, requested_at: null, upgrade: null }));
    expect(await requestVmSwitch(t.context, t.wg, 'vm-aaaaaaaa')).toEqual({
      requested: false,
      requested_at: null,
      upgrade: null,
    });
    t.client.on(route, () => ({ requested: 'yes' }));
    expect(await refusal(requestVmSwitch(t.context, t.wg, 'vm-aaaaaaaa'))).toBe('unavailable');
    t.client.on(route, () => null);
    expect(await refusal(requestVmSwitch(t.context, t.wg, 'vm-aaaaaaaa'))).toBe('unavailable');
    t.client.on(route, () => {
      throw new HubError('forbidden', 403);
    });
    expect(await refusal(requestVmSwitch(t.context, t.wg, 'vm-aaaaaaaa'))).toBe('forbidden');
  });
});
