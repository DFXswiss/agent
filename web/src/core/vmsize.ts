// The size of a VM: packages of 1 CPU core, 2 GiB RAM and 15 GiB disk (owner rules of 2026-12-14; twin of
// `src/agent_platform/vmsize.py`). A VM is N packages, N = 1 to 12: N CPU cores, 2*N GiB RAM (`memory_mib` 2048*N) and
// N*`DISK_GIB_PER_CPU` GiB disk; RAM and disk come free with the cores, the price is per package and hour. The only
// size input is the number of cores (a workgroup's `session_vm_cpus`); a RAM or disk given as well must be exactly
// what the cores give. There is no rounding, no fallback and no default for a request: anything else is
// `vm_size_invalid`, whose message is the fixed `VM_SIZE_SENTENCE` and one short reason. The web checks an input before
// it sends it and shows that message. The size names `standard`, `large` and `xlarge` are gone from every input;
// records written before keep them as history and every reader still shows them (`OLD_SIZES`).

// The values below are those of the package catalogue `contracts/vm/packages.json` (the single source), kept equal to
// it by `tests/core/vmsize.test.ts` (the vector pattern of `contracts/tasks/agent-name.json`); the sizes and the
// sentence are derived from them, never typed by hand.
export const VM_SIZE_INVALID = 'vm_size_invalid';
export const MIN_CPUS = 1;
export const MAX_CPUS = 12;
/** The sizes on offer, in cores. */
export const VM_CPUS = Array.from({ length: MAX_CPUS - MIN_CPUS + 1 }, (_, index) => index + MIN_CPUS);
export const MIB_PER_CPU = 2048;
export const GIB_PER_CPU = MIB_PER_CPU / 1024;
/** The disk of one package in GiB (owner decision of 2026-12-14). */
export const DISK_GIB_PER_CPU = 15;
/** The cores a workgroup that existed before the packages got, and the value the creation form shows first. */
export const SESSION_VM_CPUS_DEFAULT = 4;
const PAIRS = VM_CPUS.map((cpus) => `${cpus}/${GIB_PER_CPU * cpus}`);
/** The fixed sentence of `vm_size_invalid` (`message` of the catalogue). */
export const VM_SIZE_SENTENCE =
  `A VM size is the number of CPU cores, ${MIN_CPUS} to ${MAX_CPUS}; RAM is twice the cores in GiB: ` +
  `${PAIRS.slice(0, -1).join(', ')} or ${PAIRS[PAIRS.length - 1]} (cores/GiB).`;
/** The size names of records written before the packages, with their cores (history only). */
export const OLD_SIZES = { standard: 4, large: 8, xlarge: 12 } as const;
export type OldSize = keyof typeof OLD_SIZES;
export const OLD_SIZE_NAMES = Object.keys(OLD_SIZES) as readonly OldSize[];
const MAX_VALUE_CHARS = 40;

export const memoryMib = (cpus: number): number => MIB_PER_CPU * cpus;
export const diskGib = (cpus: number): number => DISK_GIB_PER_CPU * cpus;
export const isVmCpus = (value: unknown): value is number =>
  Number.isSafeInteger(value) && (value as number) >= MIN_CPUS && (value as number) <= MAX_CPUS;

/** A refused value as the reason names it: a string as it is, anything else as JSON; at most 40 characters. */
function shown(value: unknown): string {
  const text = typeof value === 'string' ? value : (JSON.stringify(value) ?? String(value));
  return text.length <= MAX_VALUE_CHARS ? text : `${text.slice(0, MAX_VALUE_CHARS - 3)}...`;
}

/** A GiB input (a number, `16` or `16GiB`) as a number, anything else as it is. */
function gibOf(value: unknown): unknown {
  const raw = typeof value === 'string' ? value.trim().replace(/gib$/i, '').trim() : value;
  return typeof raw === 'string' && /^[0-9]+$/.test(raw) ? Number(raw) : raw;
}

export type VmSize =
  | { readonly ok: true; readonly cpus: number; readonly memory_mib: number; readonly disk_gib: number }
  | { readonly ok: false; readonly code: typeof VM_SIZE_INVALID; readonly reason: string; readonly message: string };

const refused = (reason: string): VmSize => ({
  ok: false,
  code: VM_SIZE_INVALID,
  reason,
  message: `${VM_SIZE_SENTENCE} ${reason}`,
});

/** The size of an input of cores (a number or the text of a form field) and, when given, of RAM and disk in GiB: the
 *  12 sizes pass, anything else is `vm_size_invalid` (`cores missing`, `size names are gone: <name>`,
 *  `cores out of range: <v>`, `RAM <v> is not twice the cores`, `disk <v> is not 15 GiB per core`). */
export function checkVmSize(cores: unknown, memoryGib?: unknown, disk?: unknown): VmSize {
  if (cores === undefined || cores === null || (typeof cores === 'string' && cores.trim() === ''))
    return refused('cores missing');
  if (typeof cores === 'string' && [...OLD_SIZE_NAMES, 'session'].includes(cores.trim().toLowerCase()))
    return refused(`size names are gone: ${shown(cores.trim())}`);
  const cpus = typeof cores === 'string' && /^\s*-?[0-9]+\s*$/.test(cores) ? Number(cores.trim()) : cores;
  if (!isVmCpus(cpus)) return refused(`cores out of range: ${shown(cores)}`);
  if (memoryGib !== undefined && memoryGib !== null && gibOf(memoryGib) !== GIB_PER_CPU * cpus)
    return refused(`RAM ${shown(memoryGib)} is not twice the cores`);
  if (disk !== undefined && disk !== null && gibOf(disk) !== diskGib(cpus))
    return refused(`disk ${shown(disk)} is not ${DISK_GIB_PER_CPU} GiB per core`);
  return { ok: true, cpus, memory_mib: memoryMib(cpus), disk_gib: diskGib(cpus) };
}

/** The cores of a stored record: its `cpus`, else the cores of its old size name, else null. */
export function cpusOfRecord(record: { readonly cpus?: unknown; readonly size?: unknown }): number | null {
  if (Number.isSafeInteger(record.cpus) && (record.cpus as number) > 0) return record.cpus as number;
  return typeof record.size === 'string' && Object.hasOwn(OLD_SIZES, record.size)
    ? OLD_SIZES[record.size as OldSize]
    : null;
}
