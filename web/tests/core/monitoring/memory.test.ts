// U-WEB-monitoring-memory: the memory health of a VM and a work VM (sample fields, `memory_alerts`, charts) and the
// memory timeline of an ended job (`GET /v1/monitoring/job`) (08-monitoring.md sections 1, 4.1 and 6).
import { describe, expect, it } from 'vitest';
import { jobChartData, jobPeak, jobTarget, parseJobTimeline } from '../../../src/core/monitoring/job';
import {
  applySamples,
  carryOver,
  frameSamples,
  isSample,
  memoryAlerts,
  memoryHealth,
  parseOverview,
} from '../../../src/core/monitoring/overview';
import { chartData, chartsOf, CHARTS, CPU_CHARTS, MEMORY_CHARTS } from '../../../src/core/monitoring/series';
import { HubError } from '../../../src/core/net/signedFetch';
import { DEV, GIB, iso, jobBody, overviewBody, S1, sample, T0, TASK, WG } from './fixtures';

const HEALTH = {
  mem_total_bytes: 8 * GIB,
  mem_available_bytes: 2 * GIB,
  mem_psi_some_avg10: 0.02,
  mem_psi_full_avg10: 0.005,
  mem_psi_some_total_usec: 1000,
  mem_psi_full_total_usec: 200,
  oom_kills_total: 1,
  mem_probe: 'ok' as const,
};

const workvm = (extra: Record<string, unknown> = {}) => ({
  workvm_id: 'wvm-00000001',
  device_id: DEV,
  session_id: S1,
  task_id: TASK,
  wg_id: WG,
  state: 'running',
  latest: sample(T0, HEALTH),
  stale: false,
  ...extra,
});

describe('memory health of a sample', () => {
  it('accepts the new fields, a sample without them (an older hub) and null values', () => {
    expect(isSample(sample(T0, HEALTH))).toBe(true);
    expect(isSample(sample(T0))).toBe(true);
    const nulls = Object.fromEntries(Object.keys(HEALTH).map((field) => [field, null]));
    expect(isSample({ ...sample(T0), ...nulls })).toBe(true);
    expect(isSample({ ...sample(T0), mem_probe: 'unavailable' })).toBe(true);
  });

  it('refuses malformed memory fields', () => {
    expect(isSample({ ...sample(T0), mem_available_bytes: -1 })).toBe(false);
    expect(isSample({ ...sample(T0), oom_kills_total: '1' })).toBe(false);
    expect(isSample({ ...sample(T0), mem_psi_some_avg10: Number.NaN })).toBe(false);
    expect(isSample({ ...sample(T0), mem_probe: 'broken' })).toBe(false);
    // a malformed sample in a frame is left out
    expect(
      frameSamples({ samples: [{ entity_kind: 'vm', entity_id: 'vm-1', sample: { ...sample(T0), mem_probe: 1 } }] }),
    ).toEqual([]);
  });

  it('derives what the row shows', () => {
    expect(memoryHealth(null)).toBeNull();
    expect(memoryHealth(sample(T0))).toBeNull();
    expect(memoryHealth(sample(T0, HEALTH))).toEqual({
      total: 8 * GIB,
      available: 2 * GIB,
      availableShare: 0.25,
      psiSome: 0.02,
      psiFull: 0.005,
      probe: 'ok',
    });
    // only the probe answer, or only one value: the rest is unknown
    expect(memoryHealth(sample(T0, { mem_probe: 'unavailable' }))).toEqual({
      total: null,
      available: null,
      availableShare: null,
      psiSome: null,
      psiFull: null,
      probe: 'unavailable',
    });
    expect(memoryHealth(sample(T0, { oom_kills_total: 0 }))).toMatchObject({ probe: null, availableShare: null });
    expect(memoryHealth(sample(T0, { mem_available_bytes: 5, mem_total_bytes: 0 }))!.availableShare).toBeNull();
    expect(memoryHealth(sample(T0, { mem_available_bytes: null, mem_total_bytes: 8 }))!.availableShare).toBeNull();
  });
});

describe('memory alerts', () => {
  it('keeps the known reasons in the order of the contract', () => {
    expect(memoryAlerts(['oom_kill', 'available_low', 'new_reason', 3, 'oom_kill'])).toEqual([
      'available_low',
      'oom_kill',
    ]);
    expect(memoryAlerts([])).toEqual([]);
    expect(memoryAlerts(undefined)).toEqual([]);
    expect(memoryAlerts('pressure')).toEqual([]);
  });

  it('reads the alerts of VMs and work VMs, and none from an older hub', () => {
    const body = overviewBody();
    const overview = parseOverview({
      ...body,
      vms: [{ ...body.vms[0], memory_alerts: ['pressure', 'available_low'] }, body.vms[1]],
      workvms: [workvm({ memory_alerts: ['oom_kill'] }), workvm({ workvm_id: 'wvm-00000002' })],
    });
    expect(overview.vms.map((vm) => vm.memory_alerts)).toEqual([['available_low', 'pressure'], []]);
    expect(overview.workvms.map((item) => item.memory_alerts)).toEqual([['oom_kill'], []]);
    expect(overview.workvms[0]!.latest).toMatchObject(HEALTH);
  });

  it('takes the alerts of a new read and keeps them across live samples', () => {
    const body = overviewBody();
    const first = parseOverview({ ...body, workvms: [workvm({ memory_alerts: ['pressure'] })] });
    const live = applySamples(
      first,
      frameSamples({
        samples: [{ entity_kind: 'workvm', entity_id: 'wvm-00000001', sample: sample(T0 + 15_000, HEALTH) }],
      }),
    ).overview;
    expect(live.workvms[0]!.memory_alerts).toEqual(['pressure']);
    const read = parseOverview({ ...body, workvms: [workvm({ memory_alerts: [] })] });
    expect(carryOver(live, read).workvms[0]).toMatchObject({ memory_alerts: [], latest: { ts: iso(T0 + 15_000) } });
  });
});

describe('memory charts', () => {
  it('adds available and pressure (and the CPU health) to the charts of a VM and a work VM only', () => {
    expect(chartsOf('vm')).toEqual([...CHARTS, ...MEMORY_CHARTS, ...CPU_CHARTS]);
    expect(chartsOf('workvm')).toEqual([...CHARTS, ...MEMORY_CHARTS, ...CPU_CHARTS]);
    expect(chartsOf('device')).toBe(CHARTS);
    expect(chartsOf('session')).toBe(CHARTS);
    expect(MEMORY_CHARTS.map((spec) => [spec.id, spec.unit, spec.metrics])).toEqual([
      ['available', 'bytes', ['mem_available_bytes', 'mem_total_bytes']],
      ['pressure', 'ratio', ['mem_psi_some_avg10', 'mem_psi_full_avg10']],
    ]);
  });

  it('shows the pressure ratios as they are (no rates)', () => {
    const data = chartData(MEMORY_CHARTS[1]!, {
      mem_psi_some_avg10: [
        [T0, 0.1],
        [T0 + 15_000, 0.2],
      ],
    });
    expect(data.series).toEqual([
      { metric: 'mem_psi_some_avg10', values: [0.1, 0.2] },
      { metric: 'mem_psi_full_avg10', values: [null, null] },
    ]);
  });
});

describe('job memory timeline', () => {
  it('builds the request of a test run and a work VM job', () => {
    expect(jobTarget('tr-0123456789ab')).toBe('/v1/monitoring/job?id=tr-0123456789ab');
    expect(jobTarget('j-0123456789ab')).toBe('/v1/monitoring/job?id=j-0123456789ab');
    expect(jobTarget('a b&c')).toBe('/v1/monitoring/job?id=a+b%26c');
  });

  it('parses the timeline and leaves malformed points out', () => {
    const timeline = parseJobTimeline(
      jobBody({
        samples: [...jobBody().samples, [5], [-1, 1, 1, 1, 1, 1], [1, 'x', 1, 1, 1, 1], [1, 1, 1, 1, 1], 'x'],
      }),
    );
    expect(timeline).toMatchObject({ job_id: 'tr-0123456789ab', run_id: 'tr-0123456789ab', oom_killed: false });
    expect(timeline.samples).toEqual(jobBody().samples);
    // the IDs of a work VM job without a run, or absent
    const job = parseJobTimeline(jobBody({ job_id: 'j-0123456789ab', run_id: null, wg_id: undefined }));
    expect(job).toMatchObject({ run_id: null, wg_id: null });
    // a VM that could not tell whether the OOM killer ended the job
    expect(parseJobTimeline(jobBody({ oom_kills: null, oom_killed: null })).oom_killed).toBeNull();
  });

  it('refuses a malformed body', () => {
    for (const odd of [
      { job_id: 5 },
      { started_at: 'never' },
      { ended_at: null },
      { interval_ms: -1 },
      { step_ms: '10' },
      { peak_bytes: -5 },
      { oom_kills: Number.POSITIVE_INFINITY },
      { oom_killed: 'yes' },
      { samples: {} },
      { session_id: 7 },
    ]) {
      expect(() => parseJobTimeline(jobBody(odd))).toThrow(HubError);
    }
    expect(() => parseJobTimeline(null)).toThrow(HubError);
  });

  it('finds the peak: the hub value, else the largest measured point', () => {
    expect(jobPeak(parseJobTimeline(jobBody()))).toBe(3 * GIB);
    expect(jobPeak(parseJobTimeline(jobBody({ peak_bytes: null })))).toBe(3 * GIB);
    expect(jobPeak(parseJobTimeline(jobBody({ peak_bytes: null, samples: [[0, null, 1, 0, 0, null]] })))).toBeNull();
  });

  it('charts the job bytes with the available bytes, a gap for a missed point', () => {
    const data = jobChartData(
      parseJobTimeline(
        jobBody({
          samples: [
            [20_000, 3 * GIB, 4 * GIB, 0, 0, 2_000_000],
            [0, GIB, 6 * GIB, 0, 0, 0],
            [10_000, null, 5 * GIB, 0, 0, null],
          ],
        }),
      ),
    );
    expect(data.x).toEqual([T0 / 1000, T0 / 1000 + 10, T0 / 1000 + 20]);
    expect(data.series).toEqual([
      { metric: 'job_bytes', values: [GIB, null, 3 * GIB] },
      { metric: 'mem_available_bytes', values: [6 * GIB, 5 * GIB, 4 * GIB] },
    ]);
  });
});
