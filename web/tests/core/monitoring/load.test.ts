// U-WEB-device-load (DEVICE-LOAD, 08-monitoring.md section 6): the categories of a device's RAM and cores with their
// shares, the RAM and CPU of a VM - "unavailable" (null) without a fresh sample or while its probe failed, never 0 -,
// what runs in a work VM, the tasks of a workgroup VM's sessions and the VMs of each device.
import { describe, expect, it } from 'vitest';
import {
  isFresh,
  loadParts,
  loadTotal,
  runningJob,
  tasksByVm,
  vmCpu,
  vmRam,
  vmsByDevice,
} from '../../../src/core/monitoring/load';
import {
  type MetricSample,
  type MonitoredVm,
  type MonitoredWorkvm,
  parseOverview,
} from '../../../src/core/monitoring/overview';
import { DEV, DEV2, GIB, LOAD, overviewBody, S1, S2, sample, T0, TASK, WG } from './fixtures';

const IN_VM: Partial<MetricSample> = {
  mem_limit_bytes: 8 * GIB,
  mem_total_bytes: 8 * GIB,
  mem_available_bytes: 2 * GIB,
  oom_kills_total: 1,
  mem_probe: 'ok',
  cpu_busy_ratio: 0.92,
  cpu_psi_some_avg10: 0.25,
  load1: 7.5,
  vcpus: 4,
  cpu_probe: 'ok',
  host_mem_bytes: 8.5 * GIB,
  host_cpu_ratio: 3.6,
};

function workvm(extra: Partial<MetricSample> = {}, more: Partial<MonitoredWorkvm> = {}): MonitoredWorkvm {
  return {
    workvm_id: 'wvm-00000001',
    device_id: DEV,
    session_id: S1,
    task_id: TASK,
    wg_id: WG,
    state: 'running',
    memory_alerts: [],
    status: { memory: 'tight', cpu: 'at_limit' },
    latest: sample(T0, { ...IN_VM, ...extra }),
    previous: null,
    stale: false,
    ...more,
  };
}

describe('the categories of a device', () => {
  it('splits the RAM and the cores in their fixed order with their shares', () => {
    expect(loadTotal(LOAD, 'ram')).toBe(64 * GIB);
    expect(loadTotal(LOAD, 'cpu')).toBe(10);
    const ram = loadParts(LOAD, 'ram');
    expect(ram.map((part) => part.part)).toEqual([
      'wired',
      'workvm',
      'sessionvm',
      'lima',
      'runner',
      'system',
      'unassigned',
      'cache',
      'free',
    ]);
    expect(ram[1]).toEqual({ part: 'workvm', amount: 24 * GIB, share: 0.375 });
    const cpu = loadParts(LOAD, 'cpu');
    expect(cpu.map((part) => part.part)).toEqual([
      'workvm',
      'sessionvm',
      'lima',
      'runner',
      'system',
      'unassigned',
      'free',
    ]);
    expect(cpu[6]).toEqual({ part: 'free', amount: 4.5, share: 0.45 });
  });

  it('has no share without a total', () => {
    const empty = { ram: { ...LOAD.ram, total_bytes: 0 }, cpu: { ...LOAD.cpu, cores: 0 } };
    expect(loadParts(empty, 'ram')[0]!.share).toBeNull();
    expect(loadParts(empty, 'cpu')[0]!.share).toBeNull();
  });
});

describe('a VM on the device', () => {
  it('shows what it holds, what it was given and what it measured inside', () => {
    expect(isFresh(workvm(), T0 + 1000)).toBe(true);
    expect(vmRam(workvm(), T0)).toEqual({
      host: 8.5 * GIB,
      assigned: 8 * GIB,
      status: 'tight',
      available: 2 * GIB,
      availableShare: 0.25,
      oomKills: 1,
    });
    expect(vmCpu(workvm(), T0)).toEqual({
      host: 3.6,
      vcpus: 4,
      status: 'at_limit',
      busy: 0.92,
      jobBusy: null, // the fixture's hub names no share of the job limit
      wait: 0.25,
      load1: 7.5,
    });
    const judged = workvm({}, { status: { memory: 'tight', cpu: 'at_limit', job_busy_ratio: 1 } });
    expect(vmCpu(judged, T0).jobBusy).toBe(1);
  });

  it('has no value without a fresh sample, never 0', () => {
    const none = { host: null, assigned: null, status: null, available: null, availableShare: null, oomKills: null };
    expect(vmRam(workvm({}, { latest: null }), T0)).toEqual(none);
    expect(vmRam(workvm(), T0 + 61_000)).toEqual(none);
    expect(vmRam(workvm({}, { stale: true }), T0)).toEqual(none);
    expect(vmCpu(workvm(), T0 + 61_000)).toEqual({
      host: null,
      vcpus: null,
      status: null,
      busy: null,
      jobBusy: null,
      wait: null,
      load1: null,
    });
    expect(isFresh(workvm(), T0 + 61_000)).toBe(false);
  });

  it('keeps only the host values while a probe did not answer', () => {
    // the hub gives no memory level for such a sample ...
    const unmeasured = { memory: null, cpu: 'ok' } as const;
    const ram = vmRam(workvm({ mem_probe: 'unavailable' }, { status: unmeasured }), T0);
    expect(ram).toEqual({ ...ram, host: 8.5 * GIB, assigned: 8 * GIB, available: null, status: null, oomKills: null });
    // ... unless an OOM kill within the window keeps it at the limit: that level stays (`read.vm_status`)
    const killed = vmRam(workvm({ mem_probe: 'unavailable' }, { status: { ...unmeasured, memory: 'at_limit' } }), T0);
    expect(killed).toEqual({ ...ram, status: 'at_limit' });
    const cpu = vmCpu(workvm({ cpu_probe: 'unavailable' }), T0);
    expect(cpu).toEqual({ host: 3.6, vcpus: null, status: null, busy: null, jobBusy: null, wait: null, load1: null });
  });

  it('reads an older hub and an older runner as unknown', () => {
    const older = workvm({}, { status: null, latest: sample(T0) });
    expect(vmRam(older, T0)).toEqual({
      host: null,
      assigned: 8 * GIB,
      status: null,
      available: null,
      availableShare: null,
      oomKills: null,
    });
    expect(vmCpu(older, T0)).toEqual({
      host: null,
      vcpus: null,
      status: null,
      busy: null,
      jobBusy: null,
      wait: null,
      load1: null,
    });
    expect(vmRam(workvm({ mem_total_bytes: 0 }), T0).availableShare).toBeNull();
  });
});

describe('what runs in a work VM', () => {
  it('names the kind, the job and since when', () => {
    const at = '2026-11-22T11:58:00.000Z';
    expect(runningJob(workvm({ job_kind: 'exec', job_id: 'j-0a1b2c3d4e5f', job_started_at: at }), T0)).toEqual({
      id: 'j-0a1b2c3d4e5f',
      kind: 'exec',
      since: at,
    });
    expect(runningJob(workvm({ job_kind: 'test' }), T0)).toEqual({ id: null, kind: 'test', since: null });
  });

  it('says that nothing runs only from a fresh sample that names no job', () => {
    expect(runningJob(workvm({ job_kind: null }), T0)).toBeNull();
  });

  it('does not know without a fresh sample or from an older runner', () => {
    expect(runningJob(workvm(), T0)).toBeUndefined(); // an older runner: no job_kind at all
    expect(runningJob(workvm({ job_kind: 'ci' }), T0 + 61_000)).toBeUndefined();
    expect(runningJob(workvm({ job_kind: null }), T0 + 61_000)).toBeUndefined();
    expect(runningJob(workvm({}, { latest: null }), T0)).toBeUndefined();
    // no job the runner knows (a browser or login VM, a VM taken up after a restart)
    expect(runningJob(workvm({ job_kind: 'unknown' }), T0)).toBeUndefined();
    // the hub's null for a runner older than DEVICE-LOAD: no mem_probe beside it, so not "nothing runs"
    expect(runningJob(workvm({ job_kind: null, mem_probe: null }), T0)).toBeUndefined();
    expect(runningJob(workvm({ job_kind: null, mem_probe: 'unavailable' }), T0)).toBeNull();
  });
});

describe('the VMs of a device and the tasks of a workgroup VM', () => {
  it('groups the work VMs and workgroup VMs per device in the overview order', () => {
    const body = overviewBody({
      workvms: [
        {
          workvm_id: 'wvm-00000001',
          device_id: DEV,
          session_id: S1,
          task_id: TASK,
          wg_id: WG,
          state: 'running',
          latest: null,
        },
      ],
    });
    const overview = parseOverview({
      ...body,
      vms: [...body.vms, { ...body.vms[0], vm_id: 'vm-0000000d', device_id: DEV2 }],
    });
    const of = vmsByDevice(overview);
    expect(of(DEV).workvm.map((item) => item.workvm_id)).toEqual(['wvm-00000001']);
    expect(of(DEV).sessionvm.map((item: MonitoredVm) => item.vm_id)).toEqual(['vm-00000001', 'vm-00000002']);
    expect(of(DEV2).workvm).toEqual([]);
    expect(of(DEV2).sessionvm.map((item) => item.vm_id)).toEqual(['vm-0000000d']);
    expect(of('elsewhere')).toEqual({ workvm: [], sessionvm: [] });
  });

  it('lists each task of the sessions in a VM once', () => {
    const body = overviewBody();
    const overview = parseOverview({
      ...body,
      sessions: [
        { ...body.sessions[0], vm_id: 'vm-00000001' },
        { ...body.sessions[1], vm_id: 'vm-00000001' },
        { ...body.sessions[0], session_id: S2.replace('e002', 'e003'), task_id: 'other-task', vm_id: 'vm-00000001' },
        { ...body.sessions[0], session_id: S2.replace('e002', 'e004') },
      ],
    });
    const tasks = tasksByVm(overview.sessions);
    expect(tasks.get('vm-00000001')).toEqual([
      { wg_id: WG, task_id: TASK },
      { wg_id: WG, task_id: 'other-task' },
    ]);
    expect([...tasks.keys()]).toEqual(['vm-00000001']);
  });
});
