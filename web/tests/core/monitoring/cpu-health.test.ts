// U-WEB-monitoring-overview (CPU-HEALTH, JOB-TIMELINE; 08-monitoring.md sections 1, 4.1 and 6): the CPU health fields
// of a sample, the hub's `cpu_state` of a VM and a work VM, the CPU health charts with their units, and the job's CPU
// use and memory pressure between neighbouring timeline points.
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
  cpuState,
  frameSamples,
  isSample,
  parseOverview,
} from '../../../src/core/monitoring/overview';
import { chartData, chartsOf, cpuCharts, CPU_METRIC_UNITS, type Point } from '../../../src/core/monitoring/series';
import { formatLoad } from '../../../src/core/monitoring/units';
import { HubError } from '../../../src/core/net/signedFetch';
import { WEB_DIR } from '../../helpers';
import { GIB, jobBody, overviewBody, sample, T0 } from './fixtures';

const FIXTURE = join(WEB_DIR, '../contracts/fixtures/api/monitoring-overview.response/valid/cpu-state.json');

describe('CPU health of a sample', () => {
  it('accepts the optional fields as numbers or null and refuses malformed ones', () => {
    const full = sample(T0, {
      cpu_busy_ratio: 0.3,
      cpu_job_busy_ratio: 0.4,
      cpu_psi_some_avg10: 1.25,
      cpu_psi_some_total_usec: 4321,
      load1: 1.25,
      cpu_probe: 'ok',
    });
    expect(isSample(full)).toBe(true);
    expect(isSample({ ...full, cpu_busy_ratio: null, cpu_job_busy_ratio: null, cpu_probe: null })).toBe(true);
    expect(isSample({ ...full, cpu_busy_ratio: -0.1 })).toBe(false);
    expect(isSample({ ...full, cpu_job_busy_ratio: '0.4' })).toBe(false);
    expect(isSample({ ...full, cpu_probe: 'maybe' })).toBe(false);
  });

  it('reads the CPU health of a sample, none from an older hub', () => {
    expect(cpuHealth(null)).toBeNull();
    expect(cpuHealth(sample(T0))).toBeNull();
    expect(cpuHealth(sample(T0, { cpu_probe: 'unavailable' }))).toEqual({
      busy: null,
      jobBusy: null,
      psiSome: null,
      load1: null,
      probe: 'unavailable',
    });
    const measured = { cpu_busy_ratio: 0.92, cpu_job_busy_ratio: 1, cpu_psi_some_avg10: 25.31, load1: 7.5 };
    expect(cpuHealth(sample(T0, measured))).toEqual({
      busy: 0.92,
      jobBusy: 1,
      psiSome: 25.31,
      load1: 7.5,
      probe: null,
    });
    expect(cpuHealth(sample(T0, { load1: 1 }))).toMatchObject({ load1: 1, busy: null });
  });
});

describe('CPU state of a VM and a work VM', () => {
  it('reads the levels the contract knows and nothing else', () => {
    expect(cpuState(undefined)).toBeNull();
    expect(cpuState(null)).toBeNull();
    expect(cpuState('tight')).toBe('tight');
    expect(cpuState('full')).toBe('full');
    expect(cpuState('at_limit')).toBeNull();
  });

  it('parses the contract fixture of the CPU state', () => {
    const overview = parseOverview(JSON.parse(readFileSync(FIXTURE, 'utf8')));
    expect(overview.workvms[0]!.cpu_state).toBe('full');
    expect(overview.workvms[0]!.latest).toMatchObject({ cpu_job_busy_ratio: 0.9333, cpu_psi_some_avg10: 25.31 });
    expect(overview.vms.every((vm) => vm.cpu_state === null)).toBe(true);
  });

  it('takes the CPU state of a live sample with it, and keeps it over an older read', () => {
    const overview = parseOverview(JSON.parse(readFileSync(FIXTURE, 'utf8')));
    const work = overview.workvms[0]!;
    const vm = overview.vms[0]!;
    const later = Date.parse(work.latest!.ts) + 15_000;
    const frame = {
      samples: [
        {
          entity_kind: 'workvm',
          entity_id: work.workvm_id,
          sample: sample(later, { cpu_busy_ratio: 0.3, cpu_job_busy_ratio: 0.4, cpu_probe: 'ok' }),
          cpu_state: 'ok',
        },
        // an older hub: the sample without its state keeps the item's
        { entity_kind: 'vm', entity_id: vm.vm_id, sample: sample(Date.parse(vm.latest!.ts) + 15_000) },
        { entity_kind: 'device', entity_id: 'x', sample: { ts: 'broken' } },
      ],
    };
    const live = frameSamples(frame);
    expect(live).toHaveLength(2);
    expect(live[0]!.cpu_state).toBe('ok');
    const applied = applySamples(overview, live).overview;
    expect(applied.workvms[0]!.cpu_state).toBe('ok');
    expect(applied.workvms[0]!.latest!.cpu_job_busy_ratio).toBe(0.4);
    expect(applied.vms[0]!.cpu_state).toBe(vm.cpu_state);
    // a read that is older than the live sample keeps the live sample and the state that belongs to it
    const carried = carryOver(applied, overview);
    expect(carried.workvms[0]!.latest!.ts).toBe(applied.workvms[0]!.latest!.ts);
    expect(carried.workvms[0]!.cpu_state).toBe('ok');
    // a frame with the same sample again changes nothing
    expect(applySamples(applied, live).overview).toBe(applied);
  });

  it('gives an older hub no CPU state', () => {
    expect(parseOverview(overviewBody()).vms[0]!.cpu_state).toBeNull();
  });
});

describe('CPU health charts', () => {
  it('belong to a VM and a work VM with their units', () => {
    expect(chartsOf('vm').slice(-2)).toEqual(cpuCharts('vm'));
    expect(chartsOf('workvm').slice(-3)).toEqual(cpuCharts('workvm'));
    expect(chartsOf('device').map((chart) => chart.id)).not.toContain('wait');
    // a workgroup VM's busy time is its `cpu` chart already; a work VM's `cpu` chart is the host's cost of the VM
    expect(cpuCharts('vm').map((chart) => chart.id)).toEqual(['wait', 'load']);
    expect(cpuCharts('workvm').map((chart) => chart.id)).toEqual(['busy', 'wait', 'load']);
    expect(cpuCharts('workvm')[0]!.metrics).toEqual(['cpu_busy_ratio', 'cpu_job_busy_ratio']);
    // the CPU pressure is charted once (`wait`); the stall counter stays a series without a chart of its own
    expect(
      cpuCharts('workvm')
        .flatMap((chart) => chart.metrics)
        .sort(),
    ).toEqual(Object.keys(CPU_METRIC_UNITS).filter((metric) => metric !== 'cpu_psi_some_total_usec'));
    expect(CPU_METRIC_UNITS).toEqual({
      cpu_busy_ratio: 'ratio',
      cpu_job_busy_ratio: 'ratio',
      cpu_psi_some_avg10: 'psi',
      cpu_psi_some_total_usec: 'counter',
      load1: 'load',
    });
    expect(cpuCharts('vm').find((chart) => chart.id === 'wait')!.unit).toBe('psi');
  });

  it('shows the pressure and the load as they were stored', () => {
    const wait = cpuCharts('vm').find((chart) => chart.id === 'wait')!;
    const points: Point[] = [
      [T0, 25],
      [T0 + 15_000, null],
    ];
    expect(chartData(wait, { cpu_psi_some_avg10: points }).series[0]!.values).toEqual([25, null]);
    const load = cpuCharts('vm').find((chart) => chart.id === 'load')!;
    expect(chartData(load, { load1: [[T0, 1.5]] }).series.map((item) => item.values)).toEqual([[1.5]]);
  });

  it('formats the load with two decimals', () => {
    expect(formatLoad(1.25, 'en')).toBe('1.25');
    expect(formatLoad(7.5, 'de')).toBe('7,50');
  });
});

describe('a malformed job timeline', () => {
  it.each([
    ['no object', null],
    ['no job ID', jobBody({ job_id: 7 })],
    ['a start that is no time', jobBody({ started_at: 'soon' })],
    ['a negative step', jobBody({ step_ms: -1 })],
    ['an OOM count that is no number', jobBody({ oom_kills: '1' })],
    ['an OOM flag that is no boolean', jobBody({ oom_killed: 'yes' })],
    ['points that are no list', jobBody({ samples: {} })],
    ['a session ID that is no text', jobBody({ session_id: 3 })],
  ])('is unavailable: %s', (_case, body) => {
    expect(() => parseJobTimeline(body)).toThrow(HubError);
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

  it('charts the memory pressure (percent) in time order, a missed point as a gap, and names its highest value', () => {
    const timeline = parseJobTimeline(
      jobBody({
        samples: [
          [10_000, GIB, null, 20, 5, null],
          [0, GIB, null, 0, 0, null],
          [5000, null, null, null, null, null],
        ],
      }),
    );
    const data = jobPressureChartData(timeline);
    expect(data.x).toEqual([T0 / 1000, (T0 + 5000) / 1000, (T0 + 10_000) / 1000]);
    expect(data.series).toEqual([
      { metric: 'psi_some_avg10', values: [0, null, 20] },
      { metric: 'psi_full_avg10', values: [0, null, 5] },
    ]);
    expect(jobPeakPressure(timeline)).toBe(20);
    expect(jobPeakPressure(parseJobTimeline(jobBody({ samples: [[0, GIB, null, null, null, null]] })))).toBeNull();
  });
});
