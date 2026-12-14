// The size of a VM (owner rules of 2026-12-14, `core/vmsize.ts`) against the package catalogue
// `contracts/vm/packages.json`, the single source: its bounds, memory and disk per core, error code and sentence are
// the web's; every size of the catalogue passes, everything else is `vm_size_invalid` with the sentence and one reason.
// No size is typed here: they all come from the catalogue.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import {
  checkVmSize,
  cpusOfRecord,
  DISK_GIB_PER_CPU,
  diskGib,
  MAX_CPUS,
  MIB_PER_CPU,
  MIN_CPUS,
  memoryMib,
  VM_CPUS,
  VM_SIZE_INVALID,
  VM_SIZE_SENTENCE,
} from '../../src/core/vmsize';
import { WEB_DIR } from '../helpers';

interface Catalogue {
  readonly cores_min: number;
  readonly cores_max: number;
  readonly memory_mib_per_core: number;
  readonly disk_gib_per_core: number;
  readonly error_code: string;
  readonly message: string;
}

const catalogue = JSON.parse(readFileSync(join(WEB_DIR, '../contracts/vm/packages.json'), 'utf8')) as Catalogue;
const LOW = catalogue.cores_min;
const HIGH = catalogue.cores_max;
const MIB = catalogue.memory_mib_per_core;
const GIB = MIB / 1024;
const DISK = catalogue.disk_gib_per_core;
const SENTENCE = catalogue.message;
const SIZES = Array.from({ length: HIGH - LOW + 1 }, (_, index) => LOW + index);

describe('VM packages', () => {
  it('is the catalogue', () => {
    expect([MIN_CPUS, MAX_CPUS, MIB_PER_CPU, DISK_GIB_PER_CPU]).toEqual([LOW, HIGH, MIB, DISK]);
    expect(VM_SIZE_INVALID).toBe(catalogue.error_code);
    expect(VM_SIZE_SENTENCE).toBe(SENTENCE);
    expect(VM_CPUS).toEqual(SIZES);
  });

  it.each(SIZES)('accepts %i cores with the RAM and disk of the catalogue', (cpus) => {
    const found = { ok: true, cpus, memory_mib: MIB * cpus, disk_gib: DISK * cpus };
    expect(checkVmSize(cpus)).toEqual(found);
    expect(checkVmSize(String(cpus))).toEqual(found);
    expect(checkVmSize(cpus, GIB * cpus)).toEqual(found);
    expect(checkVmSize(cpus, `${GIB * cpus}GiB`)).toEqual(found);
    expect(checkVmSize(cpus, undefined, DISK * cpus)).toEqual(found);
    expect(checkVmSize(cpus, GIB * cpus, `${DISK * cpus}GiB`)).toEqual(found);
    expect(memoryMib(cpus)).toBe(MIB * cpus);
    expect(diskGib(cpus)).toBe(DISK * cpus);
  });

  it.each([
    [LOW, DISK * LOW + 1],
    [HIGH, `${DISK * HIGH - 1}GiB`],
    [HIGH, DISK * LOW],
  ])('refuses %i cores with %j GiB disk', (cpus, disk) => {
    const found = checkVmSize(cpus, undefined, disk);
    const reason = `disk ${disk} is not ${DISK} GiB per core`;
    expect(found).toEqual({ ok: false, code: catalogue.error_code, reason, message: `${SENTENCE} ${reason}` });
  });

  it.each([
    [undefined, 'cores missing'],
    [null, 'cores missing'],
    ['', 'cores missing'],
    [LOW - 1, `cores out of range: ${LOW - 1}`],
    [HIGH + 1, `cores out of range: ${HIGH + 1}`],
    [String(HIGH + 1), `cores out of range: ${HIGH + 1}`],
    [-1, 'cores out of range: -1'],
    [LOW + 0.5, `cores out of range: ${LOW + 0.5}`],
    [true, 'cores out of range: true'],
    ['standard', 'size names are gone: standard'],
    ['large', 'size names are gone: large'],
    ['xlarge', 'size names are gone: xlarge'],
    ['session', 'size names are gone: session'],
  ])('refuses %j: %s', (value, reason) => {
    expect(checkVmSize(value)).toEqual({
      ok: false,
      code: catalogue.error_code,
      reason,
      message: `${SENTENCE} ${reason}`,
    });
  });

  it.each([
    [LOW, GIB * LOW + 1],
    [HIGH, `${GIB * HIGH - 1}GiB`],
    [HIGH, LOW],
  ])('refuses %i cores with %j GiB RAM', (cpus, memory) => {
    const found = checkVmSize(cpus, memory);
    expect(!found.ok && found.reason).toBe(`RAM ${memory} is not twice the cores`);
  });

  it('reads the cores of a record, of an old size name as history', () => {
    expect(cpusOfRecord({ cpus: HIGH })).toBe(HIGH);
    // ADR-1085 D4: the old names in cores, history only
    expect([
      cpusOfRecord({ size: 'standard' }),
      cpusOfRecord({ size: 'large' }),
      cpusOfRecord({ size: 'xlarge' }),
    ]).toEqual([4, 8, HIGH]);
    expect(cpusOfRecord({ size: 'huge' })).toBeNull();
  });
});
