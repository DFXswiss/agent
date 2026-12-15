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

interface Size {
  readonly cpus: number;
  readonly memory_mib: number | 'device_budget';
  readonly disk_gib: number;
}

interface PackageClass {
  readonly sizes: readonly Size[];
  readonly sold: boolean;
}

interface Catalogue {
  readonly classes: Readonly<Record<string, PackageClass>>;
  readonly error_code: string;
  readonly message: string;
}

const catalogue = JSON.parse(readFileSync(join(WEB_DIR, '../contracts/vm/packages.json'), 'utf8')) as Catalogue;
// the sizes and figures the web shows and checks are the table of the class sold to every organization (`sold` true)
const sold = Object.values(catalogue.classes).filter((found) => found.sold);
if (sold.length !== 1) throw new Error('the catalogue names not exactly one class sold');
const table = sold[0]!.sizes;
const SIZES = table.map((size) => size.cpus);
const LOW = Math.min(...SIZES);
const HIGH = Math.max(...SIZES);
const MIB = (table[0]!.memory_mib as number) / table[0]!.cpus;
const GIB = MIB / 1024;
const DISK = table[0]!.disk_gib / table[0]!.cpus;
const SENTENCE = catalogue.message;
const NOT_OFFERED = Array.from({ length: HIGH - LOW + 1 }, (_, index) => LOW + index).filter(
  (cpus) => !SIZES.includes(cpus),
);

describe('VM packages', () => {
  it('is the catalogue', () => {
    expect([MIN_CPUS, MAX_CPUS, MIB_PER_CPU, DISK_GIB_PER_CPU]).toEqual([LOW, HIGH, MIB, DISK]);
    expect(VM_SIZE_INVALID).toBe(catalogue.error_code);
    expect(VM_SIZE_SENTENCE).toBe(SENTENCE);
    expect(VM_CPUS).toEqual(SIZES);
    // every row of the table: its disk, and its RAM unless it gets all the VM memory of the device
    for (const size of table) {
      expect(diskGib(size.cpus)).toBe(size.disk_gib);
      if (size.memory_mib !== 'device_budget') expect(memoryMib(size.cpus)).toBe(size.memory_mib);
    }
  });

  it("takes 12 cores and refuses 3 (the owner's list of sizes)", () => {
    expect(SIZES).toContain(12);
    expect(NOT_OFFERED).toContain(3);
    expect(checkVmSize(12).ok).toBe(true);
    expect(checkVmSize(3)).toMatchObject({ ok: false, reason: 'cores not offered: 3' });
  });

  it.each(NOT_OFFERED)('refuses %i cores, no size on offer', (cpus) => {
    expect(checkVmSize(cpus)).toMatchObject({ ok: false, reason: `cores not offered: ${cpus}` });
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
    const reason = `disk ${disk} does not follow from the cores`;
    expect(found).toEqual({ ok: false, code: catalogue.error_code, reason, message: `${SENTENCE} ${reason}` });
  });

  it.each([
    [undefined, 'cores missing'],
    [null, 'cores missing'],
    ['', 'cores missing'],
    [LOW - 1, `cores not offered: ${LOW - 1}`],
    [HIGH + 1, `cores not offered: ${HIGH + 1}`],
    [String(HIGH + 1), `cores not offered: ${HIGH + 1}`],
    [-1, 'cores not offered: -1'],
    [LOW + 0.5, `cores not offered: ${LOW + 0.5}`],
    [true, 'cores not offered: true'],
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

  it('names a refused value without JSON as text and cuts a long one to 40 characters', () => {
    // JSON.stringify has no text for a symbol: the reason names it as String() does
    expect(checkVmSize(Symbol('cores'))).toMatchObject({ ok: false, reason: 'cores not offered: Symbol(cores)' });
    const long = 'x'.repeat(41);
    expect(checkVmSize(long)).toMatchObject({ ok: false, reason: `cores not offered: ${'x'.repeat(37)}...` });
    expect(checkVmSize('x'.repeat(40))).toMatchObject({ reason: `cores not offered: ${'x'.repeat(40)}` });
  });

  it.each([
    [LOW, GIB * LOW + 1],
    [HIGH, `${GIB * HIGH - 1}GiB`],
    [HIGH, LOW],
  ])('refuses %i cores with %j GiB RAM', (cpus, memory) => {
    const found = checkVmSize(cpus, memory);
    expect(!found.ok && found.reason).toBe(`RAM ${memory} does not follow from the cores`);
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
