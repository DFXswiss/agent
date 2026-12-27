// U-WEB-ui-tasks (device and VM choice, ADR-075 sections 6 and 7): the devices of a workgroup with their VMs and the
// default placement, the two `PUT …/placement` routes, the composer's preselection and the placement helpers.
import { describe, expect, it } from 'vitest';
import { actionErrorCode } from '../../../src/core/org/batch';
import type { SessionRow, TaskRow } from '../../../src/core/store/slices/tasks';
import {
  loadWorkgroupDevices,
  placementBody,
  placementOf,
  sessionVm,
  setTaskPlacement,
  setWorkgroupPlacement,
  taskPlacement,
} from '../../../src/core/tasks/placement';
import derived from '../../../../contracts/fixtures/api/workgroup-get.response/valid/derived.json';
import { sessionRow, taskRow, taskWorld } from './world';

const CAPACITY = {
  vm_memory_budget_mib: 8192,
  vm_memory_used_mib: 0,
  vm_slots_total: 8,
  vm_slots_free: 6,
  pool_ready: 1,
  sessions_per_vm: 16,
};

async function refusal(promise: Promise<unknown>): Promise<string> {
  try {
    await promise;
  } catch (error) {
    return actionErrorCode(error);
  }
  throw new Error('not refused');
}

describe('the devices of a workgroup', () => {
  it('reads devices, VMs (sorted) and the default; drops malformed rows', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/workgroups/${t.wg}`, () => ({
      devices: [
        {
          device_id: 'd1',
          kind: 'platform',
          online: true,
          capacity: CAPACITY,
          session_limit: 16,
          assigned_via: 'org',
          vms: [
            { vm_id: 'vm-bbbbbbbb', state: 'running', sessions: 2 },
            { vm_id: 'vm-aaaaaaaa', state: 'stopped', sessions: 0 },
            { vm_id: 'vm-cccccccc', state: 'running', sessions: -1 },
            { vm_id: 'vm-aaaaaaaa', state: 'running', sessions: 1 },
            null,
          ],
        },
        { device_id: 'd2', session_limit: 0 },
        { device_id: 3 },
        null,
      ],
      placement: { device_id: 'd1', vm_id: 'vm-gone0000' },
      effective_placement: { device_id: 'd1', vm_id: null },
      default_stale: true,
    }));
    const found = await loadWorkgroupDevices(t.context, t.wg);
    // the hub's `default_stale`, never derived from the stored default (KONZEPT E-58)
    expect(found.stale).toBe(true);
    // the hub's `effective_placement` as served (KONZEPT E-58)
    expect(found.effective).toEqual({ device_id: 'd1', vm_id: null });
    expect(found.devices).toEqual([
      {
        device_id: 'd1',
        kind: 'platform',
        online: true,
        capacity: CAPACITY,
        // the hub's session limit per VM (`session_limit`), never read from the capacity by the client
        session_limit: 16,
        assigned_via: 'org',
        vms: [
          { vm_id: 'vm-aaaaaaaa', state: 'stopped', sessions: 0 },
          { vm_id: 'vm-aaaaaaaa', state: 'running', sessions: 1 },
          { vm_id: 'vm-bbbbbbbb', state: 'running', sessions: 2 },
        ],
      },
      {
        device_id: 'd2',
        kind: 'org',
        online: false,
        capacity: null,
        session_limit: null,
        assigned_via: 'workgroup',
        vms: [],
      },
    ]);
    expect(found.vmPerTask).toBe(false); // an older hub names no test workgroup
    t.client.on(`GET /v1/workgroups/${t.wg}`, () => ({ devices: [], vm_per_task: true }));
    expect((await loadWorkgroupDevices(t.context, t.wg)).vmPerTask).toBe(true);
    // ADR-1085 D5: the size of the workgroup's session VM as the hub sends it (null from an older hub)
    t.client.on(`GET /v1/workgroups/${t.wg}`, () => ({ devices: [], session_vm_cpus: 8 }));
    expect((await loadWorkgroupDevices(t.context, t.wg)).sessionVmCpus).toBe(8);
    t.client.on(`GET /v1/workgroups/${t.wg}`, () => ({ devices: [], session_vm_cpus: 'x' }));
    expect((await loadWorkgroupDevices(t.context, t.wg)).sessionVmCpus).toBeNull();
    t.client.on(`GET /v1/workgroups/${t.wg}`, () => ({ devices: [] }));
    // without `default_stale`: nothing stored that is not applied
    expect((await loadWorkgroupDevices(t.context, t.wg)).stale).toBe(false);
    // the shared fixture (the hub tests produce it, the agent tool prints it): a stored default, never applied
    t.client.on(`GET /v1/workgroups/${t.wg}`, () => derived);
    expect((await loadWorkgroupDevices(t.context, t.wg)).stale).toBe(derived.default_stale);
    expect((await loadWorkgroupDevices(t.context, t.wg)).effective).toBe(derived.effective_placement);
    t.client.on(`GET /v1/workgroups/${t.wg}`, () => ({ devices: 'x' }));
    expect(await refusal(loadWorkgroupDevices(t.context, t.wg))).toBe('unavailable');
    t.client.on(`GET /v1/workgroups/${t.wg}`, () => null);
    expect(await refusal(loadWorkgroupDevices(t.context, t.wg))).toBe('unavailable');
  });

  it('reads and writes placements', () => {
    expect(placementOf({ device_id: 'd1' })).toEqual({ device_id: 'd1', vm_id: null });
    expect(placementOf({ device_id: 1 })).toBeNull();
    expect(placementBody(null)).toEqual({ device_id: null, vm_id: null });
    expect(placementBody({ device_id: 'd1', vm_id: 'vm-a' })).toEqual({ device_id: 'd1', vm_id: 'vm-a' });
  });
});

describe('the placement routes', () => {
  it('sends no workgroup device, only clears one, and refuses malformed answers', async () => {
    const t = await taskWorld();
    const route = `PUT /v1/workgroups/${t.wg}/placement`;
    t.client.on(route, () => ({ placement: null }));
    expect(await setWorkgroupPlacement(t.context, t.wg)).toBeNull();
    expect(t.client.of(route)[0]!.body).toEqual({ device_id: null, vm_id: null });
    // ADR-112: the test workgroup's "a VM of its own per task" goes along only when given
    expect(await setWorkgroupPlacement(t.context, t.wg, true)).toBeNull();
    expect(t.client.of(route)[1]!.body).toEqual({ device_id: null, vm_id: null, vm_per_task: true });
    // ADR-1085 D5: the size of the session VM goes along only when given, and only a size on offer
    expect(await setWorkgroupPlacement(t.context, t.wg, false, 12)).toBeNull();
    expect(t.client.of(route)[2]!.body).toEqual({
      device_id: null,
      vm_id: null,
      vm_per_task: false,
      session_vm_cpus: 12,
    });
    for (const cpus of [0, 3, 13])
      expect(await refusal(setWorkgroupPlacement(t.context, t.wg, false, cpus))).toBe('vm_size_invalid');
    expect(t.client.of(route)).toHaveLength(3);
    t.client.on(route, () => ({ placement: { device_id: 'd1', vm_id: 'vm-a' } }));
    expect(await setWorkgroupPlacement(t.context, t.wg)).toEqual({ device_id: 'd1', vm_id: 'vm-a' });
    t.client.on(route, () => ({}));
    expect(await refusal(setWorkgroupPlacement(t.context, t.wg))).toBe('unavailable');
    t.client.on(route, () => null);
    expect(await refusal(setWorkgroupPlacement(t.context, t.wg))).toBe('unavailable');
  });

  it('changes the choice of a task and stores the answered row', async () => {
    const t = await taskWorld();
    const row = taskRow(t, { state: 'scheduling', state_reason: 'placement_offline' });
    const route = `PUT /v1/tasks/${row.task_id}/placement`;
    t.client.on(route, () => ({ task: { ...row, placement: null } }));
    const changed = await setTaskPlacement(t.context, row.task_id, null);
    expect(changed.placement).toBeNull();
    expect(t.store.getState().tasks.tasks[row.task_id]!.placement).toBeNull();
    expect(t.client.of(route)[0]!.body).toEqual({ device_id: null, vm_id: null });
    t.client.on(route, () => ({ task: {} }));
    expect(await refusal(setTaskPlacement(t.context, row.task_id, null))).toBe('unavailable');
    t.client.on(route, () => null);
    expect(await refusal(setTaskPlacement(t.context, row.task_id, null))).toBe('unavailable');
  });

  it('stores no row when the hub answers after a sign-out', async () => {
    const t = await taskWorld();
    const row = taskRow(t, { state: 'scheduling', state_reason: 'placement_offline' });
    t.client.on(`PUT /v1/tasks/${row.task_id}/placement`, () => {
      // a sign-out while the choice is sent
      t.store.reset();
      return { task: { ...row, placement: null } };
    });
    expect((await setTaskPlacement(t.context, row.task_id, null)).placement).toBeNull();
    expect(t.store.getState().tasks.tasks[row.task_id]).toBeUndefined();
  });

  it('reads the chosen device of a task and the VM of a session', async () => {
    const t = await taskWorld();
    const row = taskRow(t) as TaskRow;
    expect(taskPlacement(row)).toBeNull();
    expect(taskPlacement({ ...row, placement: { device_id: 'd1', vm_id: 'vm-a' } })).toEqual({
      device_id: 'd1',
      vm_id: 'vm-a',
    });
    const session = sessionRow(t) as SessionRow;
    expect(sessionVm(session)).toBeNull();
    expect(sessionVm({ ...session, vm_id: 'vm-1a2b3c4d' })).toBe('vm-1a2b3c4d');
  });
});
