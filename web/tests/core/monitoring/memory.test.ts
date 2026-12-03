// U-WEB-core-monitoring-memory: the memory inside a VM of a sample (08-monitoring.md section 1.1) - the shape check, the
// available share, the PSI text and the entities whose memory raised an alarm.
import { describe, expect, it } from 'vitest';
import { alarmed, availableShare, formatPsi, vmMemory } from '../../../src/core/monitoring/memory';
import type { MetricSample } from '../../../src/core/monitoring/overview';
import { sample } from '../platform/fleet-fixtures';

const GIB = 2 ** 30;

function inside(extra: Record<string, unknown> = {}): MetricSample {
  return {
    ...sample('2026-12-01T21:22:00.000Z'),
    guest_mem_total_bytes: 8 * GIB,
    guest_mem_available_bytes: GIB,
    mem_reserve_bytes: 820 * 2 ** 20,
    swap_total_bytes: 0,
    mem_psi_some_avg10: 0.42,
    mem_psi_some_avg60: 0.13,
    mem_psi_full_avg10: 0,
    mem_psi_full_avg60: 0,
    oom_kills: 0,
    mem_state: 'tight',
    mem_alarms: ['pressure'],
    ...extra,
  } as MetricSample;
}

describe('memory inside a VM', () => {
  it('reads the values and the light of a sample', () => {
    expect(vmMemory(inside())).toEqual({
      totalBytes: 8 * GIB,
      availableBytes: GIB,
      reserveBytes: 820 * 2 ** 20,
      swapTotalBytes: 0,
      someAvg10: 0.42,
      someAvg60: 0.13,
      fullAvg10: 0,
      fullAvg60: 0,
      oomKills: 0,
      state: 'tight',
      alarms: ['pressure'],
    });
    // the optional parts may be absent or null (a kernel without PSI, an older guest)
    const bare = { ...inside() } as Record<string, unknown>;
    for (const key of ['swap_total_bytes', 'mem_psi_some_avg10', 'oom_kills']) delete bare[key];
    expect(vmMemory({ ...(bare as unknown as MetricSample), mem_psi_full_avg60: null } as MetricSample)).toMatchObject({
      swapTotalBytes: null,
      someAvg10: null,
      fullAvg60: null,
      oomKills: null,
    });
  });

  it('has none without the light or with a malformed value', () => {
    expect(vmMemory(null)).toBeNull();
    expect(vmMemory(sample('2026-12-01T21:22:00.000Z'))).toBeNull();
    for (const bad of [
      { mem_state: 'red' },
      { guest_mem_total_bytes: -1 },
      { guest_mem_available_bytes: 1.5 },
      { mem_reserve_bytes: 'x' },
      { mem_alarms: 'pressure' },
      { mem_alarms: ['fire'] },
      { mem_alarms: ['oom', 'oom'] },
      { swap_total_bytes: -1 },
      { mem_psi_some_avg60: 101 },
      { mem_psi_full_avg10: '0.1' },
      { mem_psi_full_avg10: Number.NaN },
    ]) {
      expect(vmMemory(inside(bad))).toBeNull();
    }
  });

  it('gives the available share, the PSI text and the alarmed entities', () => {
    expect(availableShare(vmMemory(inside())!)).toBe(0.125);
    // values that do not fit together get no percentage
    expect(availableShare(vmMemory(inside({ guest_mem_available_bytes: 9 * GIB }))!)).toBeNull();
    expect(availableShare(vmMemory(inside({ guest_mem_available_bytes: 8 * GIB }))!)).toBe(1);
    expect(availableShare(vmMemory(inside({ guest_mem_total_bytes: 0 }))!)).toBeNull();
    expect(formatPsi(0.13, 'en')).toBe('0.13 %');
    expect(formatPsi(0.125, 'de')).toBe('0,13 %');
    const items = [
      { id: 'a', latest: inside(), stale: false },
      { id: 'b', latest: inside({ mem_state: 'ok', mem_alarms: [] }), stale: false },
      { id: 'c', latest: null, stale: true },
      { id: 'd', latest: inside(), stale: true }, // an old alarm of an offline device or a gone work VM
    ];
    expect(alarmed(items).map((item) => item.id)).toEqual(['a']);
  });
});
