// U-WEB-monitoring-overview (CPU-HEALTH, DEVICE-LOAD; 08-monitoring.md sections 1, 4.1 and 6): the CPU health, host
// share, running job and device load fields of a sample, the hub's `status` of a VM and a work VM, the `vm_id` of a
// session, the CPU health charts with their units, and the job's CPU use between neighbouring timeline points.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import {
  jobCores,
  jobCpuChartData,
  jobPeakCores,
  jobPeakPressure,
  jobPressureChartData,
  parseJobTimeline,
  type JobSample,
} from '../../../src/core/monitoring/job';
import {
  applySamples,
  carryOver,
  cpuHealth,
  frameSamples,
  isDeviceLoad,
  isSample,
  jobBusyOf,
  parseOverview,
  vmStatus,
} from '../../../src/core/monitoring/overview';
import { chartData, chartsOf, CPU_CHARTS, CPU_METRIC_UNITS, type Point } from '../../../src/core/monitoring/series';
import { formatLoad } from '../../../src/core/monitoring/units';
import { WEB_DIR } from '../../helpers';
import { GIB, jobBody, LOAD, overviewBody, sample, T0 } from './fixtures';

const FIXTURE = join(WEB_DIR, '../contracts/fixtures/api/monitoring-overview.response/valid/device-load.json');

describe('CPU health, host share, job and device load of a sample', () => {
  it('accepts the optional fields as numbers, texts or null and refuses malformed ones', () => {
    const full = sample(T0, {
      cpu_busy_ratio: 0.3,
      cpu_psi_some_avg10: 0.01,
      cpu_psi_some_total_usec: 4321,
      load1: 1.25,
      vcpus: 4,
      cpu_probe: 'ok',
      host_mem_bytes: 8 * GIB,
      host_cpu_ratio: 1.2,
      job_id: 'j-0a1b2c3d4e5f',
      job_kind: 'exec',
      job_started_at: '2026-11-22T11:58:00.000Z',
      device_load: LOAD,
    });
    expect(isSample(full)).toBe(true);
    const nulls = { cpu_busy_ratio: null, cpu_probe: null, job_id: null, job_kind: null, job_started_at: null };
    expect(isSample({ ...full, ...nulls, device_load: null })).toBe(true);
    expect(isSample({ ...full, cpu_busy_ratio: -0.1 })).toBe(false);
    expect(isSample({ ...full, vcpus: '4' })).toBe(false);
    expect(isSample({ ...full, cpu_probe: 'maybe' })).toBe(false);
    expect(isSample({ ...full, job_id: 7 })).toBe(false);
    expect(isSample({ ...full, job_kind: 'shell' })).toBe(false);
    expect(isSample({ ...full, job_started_at: 'soon' })).toBe(false);
    expect(isSample({ ...full, device_load: { ram: LOAD.ram } })).toBe(false);
  });

  it('checks every category of a device load', () => {
    expect(isDeviceLoad(LOAD)).toBe(true);
    expect(isDeviceLoad(null)).toBe(false);
    expect(isDeviceLoad({ ram: null, cpu: LOAD.cpu })).toBe(false);
    expect(isDeviceLoad({ ram: LOAD.ram, cpu: 1 })).toBe(false);
    expect(isDeviceLoad({ ...LOAD, ram: { ...LOAD.ram, cache_bytes: -1 } })).toBe(false);
    expect(isDeviceLoad({ ...LOAD, ram: { ...LOAD.ram, total_bytes: undefined } })).toBe(false);
    expect(isDeviceLoad({ ...LOAD, cpu: { ...LOAD.cpu, cores: Number.POSITIVE_INFINITY } })).toBe(false);
    expect(isDeviceLoad({ ...LOAD, cpu: { ...LOAD.cpu, free_cores: '4' } })).toBe(false);
  });

  it('reads the CPU health of a sample, none from an older hub', () => {
    expect(cpuHealth(null)).toBeNull();
    expect(cpuHealth(sample(T0))).toBeNull();
    expect(cpuHealth(sample(T0, { cpu_probe: 'unavailable' }))).toEqual({
      busy: null,
      psiSome: null,
      load1: null,
      vcpus: null,
      probe: 'unavailable',
    });
    expect(cpuHealth(sample(T0, { cpu_busy_ratio: 0.92, cpu_psi_some_avg10: 0.25, load1: 7.5, vcpus: 4 }))).toEqual({
      busy: 0.92,
      psiSome: 0.25,
      load1: 7.5,
      vcpus: 4,
      probe: null,
    });
    expect(cpuHealth(sample(T0, { load1: 1 }))).toMatchObject({ load1: 1, busy: null });
  });
});

describe('status of a VM and a work VM, the VM of a session', () => {
  it('reads the levels the contract knows and nothing else', () => {
    expect(vmStatus(undefined)).toBeNull();
    expect(vmStatus('ok')).toBeNull();
    expect(vmStatus({ memory: 'tight', cpu: 'at_limit' })).toEqual({ memory: 'tight', cpu: 'at_limit' });
    expect(vmStatus({ memory: null, cpu: 'hot' })).toEqual({ memory: null, cpu: null });
  });

  it('parses the contract fixture of the device load', () => {
    const overview = parseOverview(JSON.parse(readFileSync(FIXTURE, 'utf8')));
    expect(overview.devices[0]!.latest!.device_load!.cpu.cores).toBe(10);
    expect(overview.vms[0]!.status).toEqual({ memory: 'ok', cpu: 'ok' });
    expect(overview.workvms[0]!.status).toEqual({ memory: 'tight', cpu: 'at_limit', job_busy_ratio: 1 });
    expect(overview.workvms[0]!.latest).toMatchObject({ job_kind: 'exec', job_id: 'j-0a1b2c3d4e5f', vcpus: 4 });
  });

  it('reads the busy share of a work VM job limit, a malformed one as none', () => {
    expect(vmStatus({ memory: 'ok', cpu: 'tight', job_busy_ratio: 0.8 })).toEqual({
      memory: 'ok',
      cpu: 'tight',
      job_busy_ratio: 0.8,
    });
    expect(vmStatus({ memory: 'ok', cpu: null, job_busy_ratio: null })!.job_busy_ratio).toBeNull();
    expect(vmStatus({ memory: 'ok', cpu: 'ok', job_busy_ratio: 1.5 })!.job_busy_ratio).toBeNull();
    expect(vmStatus({ memory: 'ok', cpu: 'ok', job_busy_ratio: '0.5' })!.job_busy_ratio).toBeNull();
    const overview = parseOverview(JSON.parse(readFileSync(FIXTURE, 'utf8')));
    expect(jobBusyOf(overview.workvms[0]!)).toBe(1); // 92 % of 4 vCPUs is above the 3 its jobs may use
    expect(jobBusyOf(overview.vms[0]!)).toBeNull();
    expect(jobBusyOf(overview.devices[0]!)).toBeNull();
  });

  it('takes the status and alerts of a live sample with it, and keeps them over an older read', () => {
    const overview = parseOverview(JSON.parse(readFileSync(FIXTURE, 'utf8')));
    const work = overview.workvms[0]!;
    const vm = overview.vms[0]!;
    const later = Date.parse(work.latest!.ts) + 15_000;
    const frame = {
      samples: [
        {
          entity_kind: 'workvm',
          entity_id: work.workvm_id,
          sample: sample(later, { cpu_busy_ratio: 0.3, vcpus: 4, cpu_probe: 'ok' }),
          status: { memory: 'ok', cpu: 'ok', job_busy_ratio: 0.4 },
          memory_alerts: [],
        },
        // an older hub: the sample without its status keeps the item's
        { entity_kind: 'vm', entity_id: vm.vm_id, sample: sample(Date.parse(vm.latest!.ts) + 15_000) },
        { entity_kind: 'device', entity_id: 'x', sample: { ts: 'broken' } },
      ],
    };
    const live = frameSamples(frame);
    expect(live).toHaveLength(2);
    expect(live[0]!.status).toEqual({ memory: 'ok', cpu: 'ok', job_busy_ratio: 0.4 });
    const applied = applySamples(overview, live).overview;
    expect(applied.workvms[0]!.status).toEqual({ memory: 'ok', cpu: 'ok', job_busy_ratio: 0.4 });
    expect(applied.workvms[0]!.memory_alerts).toEqual([]);
    expect(applied.workvms[0]!.latest!.cpu_busy_ratio).toBe(0.3);
    expect(applied.vms[0]!.status).toEqual(vm.status);
    // a read that is older than the live sample keeps the live sample and the status that belongs to it
    const carried = carryOver(applied, overview);
    expect(carried.workvms[0]!.latest!.ts).toBe(applied.workvms[0]!.latest!.ts);
    expect(carried.workvms[0]!.status).toEqual({ memory: 'ok', cpu: 'ok', job_busy_ratio: 0.4 });
    // a frame with the same sample again changes nothing
    expect(applySamples(applied, live).overview).toBe(applied);
  });

  it('gives an older hub no status and keeps the vm_id of a session when named', () => {
    const body = overviewBody();
    const overview = parseOverview({
      ...body,
      sessions: [
        { ...body.sessions[0], vm_id: 'vm-00000001' },
        { ...body.sessions[1], vm_id: null },
      ],
    });
    expect(overview.vms[0]!.status).toBeNull();
    expect(overview.sessions[0]!.vm_id).toBe('vm-00000001');
    expect('vm_id' in overview.sessions[1]!).toBe(false);
  });
});

describe('CPU health charts', () => {
  it('belong to a VM and a work VM with their units', () => {
    expect(chartsOf('vm').slice(-3)).toEqual(CPU_CHARTS);
    expect(chartsOf('workvm').map((chart) => chart.id)).toContain('stall');
    expect(chartsOf('device').map((chart) => chart.id)).not.toContain('busy');
    expect(CPU_CHARTS.flatMap((chart) => chart.metrics).sort()).toEqual(Object.keys(CPU_METRIC_UNITS).sort());
    expect(CPU_METRIC_UNITS).toEqual({
      cpu_busy_ratio: 'ratio',
      cpu_psi_some_avg10: 'ratio',
      cpu_psi_some_total_usec: 'counter',
      load1: 'load',
      vcpus: 'count',
    });
  });

  it('shows the stall counter as the share of each second spent waiting (a reset or a gap is no value)', () => {
    const stall = CPU_CHARTS.find((chart) => chart.id === 'stall')!;
    const points: Point[] = [
      [T0, 1_000_000],
      [T0 + 15_000, 4_000_000],
      [T0 + 30_000, null],
      [T0 + 45_000, 100],
    ];
    const data = chartData(stall, { cpu_psi_some_total_usec: points });
    expect(data.series[0]!.values).toEqual([null, 0.2, null, null]);
    const load = CPU_CHARTS.find((chart) => chart.id === 'load')!;
    expect(chartData(load, { load1: [[T0, 1.5]], vcpus: [[T0, 4]] }).series.map((item) => item.values)).toEqual([
      [1.5],
      [4],
    ]);
  });

  it('formats the load with two decimals', () => {
    expect(formatLoad(1.25, 'en')).toBe('1.25');
    expect(formatLoad(7.5, 'de')).toBe('7,50');
  });
});

describe('CPU use of a job between neighbouring points', () => {
  it('accepts six values per point; a five-value point is malformed', () => {
    const timeline = parseJobTimeline(
      jobBody({
        samples: [
          [0, GIB, 6 * GIB, 0, 0, 0],
          [5000, GIB, 6 * GIB, 0, 0],
          [10_000, 2 * GIB, 5 * GIB, 0, 0, 'x'],
        ],
      }),
    );
    expect(timeline.samples).toEqual([[0, GIB, 6 * GIB, 0, 0, 0]]);
  });

  it('gives the cores between each point and the one before it, a gap for a missed point, never 0 or a guess', () => {
    const samples: JobSample[] = [
      [0, GIB, null, null, null, 0],
      [5000, GIB, null, null, null, 10_000_000],
      [10_000, null, null, null, null, null],
      [15_000, GIB, null, null, null, 25_000_000],
      [20_000, GIB, null, null, null, 30_000_000],
      [20_000, GIB, null, null, null, 31_000_000],
      [25_000, GIB, null, null, null, 1_000],
    ];
    expect(jobCores(samples)).toEqual([null, 2, null, null, 1, null, null]);
  });

  it('charts the cores in time order and names the peak', () => {
    const timeline = parseJobTimeline(
      jobBody({
        samples: [
          [10_000, GIB, null, null, null, 15_000_000],
          [0, GIB, null, null, null, 0],
          [5000, GIB, null, null, null, 5_000_000],
        ],
      }),
    );
    const data = jobCpuChartData(timeline);
    expect(data.x).toEqual([T0 / 1000, (T0 + 5000) / 1000, (T0 + 10_000) / 1000]);
    expect(data.series).toEqual([{ metric: 'job_cores', values: [null, 1, 2] }]);
    expect(jobPeakCores(timeline)).toBe(2);
    expect(jobPeakCores(parseJobTimeline(jobBody({ samples: [[0, GIB, null, null, null, null]] })))).toBeNull();
  });

  it('charts the memory pressure in time order, a missed point as a gap, and names its highest value', () => {
    const timeline = parseJobTimeline(
      jobBody({
        samples: [
          [10_000, GIB, null, 0.2, 0.05, null],
          [0, GIB, null, 0, 0, null],
          [5000, null, null, null, null, null],
        ],
      }),
    );
    const data = jobPressureChartData(timeline);
    expect(data.x).toEqual([T0 / 1000, (T0 + 5000) / 1000, (T0 + 10_000) / 1000]);
    expect(data.series).toEqual([
      { metric: 'mem_psi_some_avg10', values: [0, null, 0.2] },
      { metric: 'mem_psi_full_avg10', values: [0, null, 0.05] },
    ]);
    expect(jobPeakPressure(timeline)).toBe(0.2);
    expect(jobPeakPressure(parseJobTimeline(jobBody({ samples: [[0, GIB, null, null, null, null]] })))).toBeNull();
  });
});
