// The size of a VM (owner rule of 2026-12-14, `core/vmsize.ts`): packages of 1 CPU core and 2 GiB RAM, N = 1 to 12;
// the 12 sizes pass, everything else is `vm_size_invalid` with the fixed sentence and one reason.
import { describe, expect, it } from 'vitest';
import { checkVmSize, cpusOfRecord, diskGib, memoryMib, VM_CPUS, VM_SIZE_SENTENCE } from '../../src/core/vmsize';

const SENTENCE =
  'A VM size is the number of CPU cores, 1 to 12; RAM is twice the cores in GiB: 1/2, 2/4, 3/6, 4/8, 5/10, 6/12, ' +
  '7/14, 8/16, 9/18, 10/20, 11/22 or 12/24 (cores/GiB).';

describe('VM packages', () => {
  it('has the fixed sentence and the 12 sizes', () => {
    expect(VM_SIZE_SENTENCE).toBe(SENTENCE);
    expect(VM_CPUS).toEqual([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12]);
  });

  it.each(VM_CPUS)('accepts %i cores with twice as many GiB', (cpus) => {
    const found = { ok: true, cpus, memory_mib: 2048 * cpus };
    expect(checkVmSize(cpus)).toEqual(found);
    expect(checkVmSize(String(cpus))).toEqual(found);
    expect(checkVmSize(cpus, 2 * cpus)).toEqual(found);
    expect(checkVmSize(cpus, `${2 * cpus}GiB`)).toEqual(found);
    expect(memoryMib(cpus)).toBe(2048 * cpus);
    expect(diskGib(cpus)).toBe(cpus <= 4 ? 50 : cpus <= 8 ? 100 : 200);
  });

  it.each([
    [undefined, 'cores missing'],
    [null, 'cores missing'],
    ['', 'cores missing'],
    [0, 'cores out of range: 0'],
    [13, 'cores out of range: 13'],
    ['13', 'cores out of range: 13'],
    [-1, 'cores out of range: -1'],
    [4.5, 'cores out of range: 4.5'],
    [true, 'cores out of range: true'],
    ['standard', 'size names are gone: standard'],
    ['large', 'size names are gone: large'],
    ['xlarge', 'size names are gone: xlarge'],
    ['session', 'size names are gone: session'],
  ])('refuses %j: %s', (value, reason) => {
    expect(checkVmSize(value)).toEqual({
      ok: false,
      code: 'vm_size_invalid',
      reason,
      message: `${SENTENCE} ${reason}`,
    });
  });

  it.each([
    [4, 4],
    [4, '16GiB'],
    [1, 1],
    [12, 25],
  ])('refuses %i cores with %j GiB', (cpus, memory) => {
    const found = checkVmSize(cpus, memory);
    expect(found.ok).toBe(false);
    expect(!found.ok && found.reason).toBe(`RAM ${memory} is not twice the cores`);
  });

  it('reads the cores of a record, of an old size name as history', () => {
    expect(cpusOfRecord({ cpus: 7 })).toBe(7);
    expect([
      cpusOfRecord({ size: 'standard' }),
      cpusOfRecord({ size: 'large' }),
      cpusOfRecord({ size: 'xlarge' }),
    ]).toEqual([4, 8, 12]);
    expect(cpusOfRecord({ size: 'huge' })).toBeNull();
  });
});
