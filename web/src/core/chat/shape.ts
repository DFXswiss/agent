// Strict checks of decrypted event bodies against `contracts/events/objects.json` (`body_workvm_*`, `body_test_run`):
// every required field present and valid, an optional field valid when present, no other field. Shared by the work
// VM (`workvm.ts`) and the test run (`testrun.ts`) parsers, with the ordering helpers of their selectors.
import { parseTime } from '../encoding/time';
import { isUuid7 } from '../encoding/ids';
import { isRecord } from '../registry';
import type { ScopeEvents } from '../store/slices/events';

export type Check = (value: unknown) => boolean;

export const pattern =
  (re: RegExp): Check =>
  (value) =>
    typeof value === 'string' && re.test(value);
export const oneOf =
  (...values: readonly unknown[]): Check =>
  (value) =>
    values.includes(value);
export const integer =
  (min: number, max: number): Check =>
  (value) =>
    Number.isSafeInteger(value) && (value as number) >= min && (value as number) <= max;
/** JSON Schema `maxLength` counts code points. */
export const text =
  (max: number): Check =>
  (value) =>
    typeof value === 'string' && [...value].length <= max;
export const nullable =
  (check: Check): Check =>
  (value) =>
    value === null || check(value);
export const time: Check = (value) => {
  try {
    parseTime(value);
    return true;
  } catch {
    return false;
  }
};
export const count = integer(0, Number.MAX_SAFE_INTEGER);
export const uuid: Check = isUuid7;
export const flag = oneOf(true, false);

/** Every field of `shape` present and valid, every present field of `optional` valid, no other field. */
export function matches(
  body: unknown,
  shape: Readonly<Record<string, Check>>,
  optional: Readonly<Record<string, Check>> = {},
): body is Record<string, unknown> {
  if (!isRecord(body)) return false;
  const required = Object.keys(shape);
  if (!required.every((key) => Object.hasOwn(body, key))) return false;
  return Object.keys(body).every((key) => {
    const check = Object.hasOwn(shape, key) ? shape[key] : Object.hasOwn(optional, key) ? optional[key] : undefined;
    return check !== undefined && check(body[key]);
  });
}

/** A log the hub stored before 2026-12-12: the complete output as an encrypted log object (ADR-080 section 3). */
export interface StoredLogRef {
  readonly object_id: string;
  /** The full output length. */
  readonly bytes: number;
  /** The bytes kept (the last part when `truncated`). */
  readonly stored_bytes: number;
  readonly truncated: boolean;
}

/** Where the complete output stays when the hub keeps no log: on the job's machine while it lives, or nowhere. */
export type LogKept = 'machine' | 'nowhere';

/** The log since the ADR-080 addendum of 2026-12-12: the hub stores no full log, only its size and where it stays. */
export interface UnkeptLogRef {
  /** The full output length. */
  readonly bytes: number;
  readonly kept: LogKept;
}

/** `log_ref` of `contracts/ops/objects.json`. */
export type LogRef = StoredLogRef | UnkeptLogRef;

const STORED_LOG_SHAPE: Readonly<Record<keyof StoredLogRef, Check>> = {
  object_id: uuid,
  bytes: count,
  stored_bytes: count,
  truncated: flag,
};

const UNKEPT_LOG_SHAPE: Readonly<Record<keyof UnkeptLogRef, Check>> = {
  bytes: count,
  kept: (value) => value === 'machine' || value === 'nowhere',
};

/** A `log_ref` value: null, a stored log object or the size and place of a log the hub does not keep. */
export const logRef: Check = (value) =>
  value === null || matches(value, STORED_LOG_SHAPE) || matches(value, UNKEPT_LOG_SHAPE);

/** The log is an object the hub stored (it can be opened), not only its size and place. */
export function isStoredLog(log: LogRef): log is StoredLogRef {
  return 'object_id' in log;
}

/** `workvm_need` of `contracts/ops/objects.json`: what the resource declarations of a job's scripts ask for (ADR-390). */
export interface WorkvmNeed {
  readonly cpus: number;
  readonly memory_mib: number;
  readonly disk_gib: number | null;
  /** Each declaration as `path:line`. */
  readonly sources: readonly string[];
}

export const WORKVM_SIZES = ['standard', 'large', 'xlarge'] as const;
export type WorkvmSize = (typeof WORKVM_SIZES)[number];
export const RESOURCE_REASONS = ['declared', 'not_declared', 'enlarged'] as const;
export type ResourceReason = (typeof RESOURCE_REASONS)[number];

/** `workvm_resources`: the size a job got and why (ADR-390). */
export interface WorkvmResources {
  readonly declared: WorkvmNeed | null;
  readonly size: WorkvmSize;
  readonly reason: ResourceReason;
  readonly message: string;
}

/** `path:line` without control characters, at most 4200 code points. */
const source: Check = (value) =>
  typeof value === 'string' &&
  /^.+:[0-9]+$/su.test(value) &&
  [...value].length <= 4200 &&
  [...value].every((char) => char.codePointAt(0)! >= 0x20);
const NEED_SHAPE: Readonly<Record<keyof WorkvmNeed, Check>> = {
  cpus: integer(1, 256),
  memory_mib: integer(1, 4194304),
  disk_gib: nullable(integer(1, 65536)),
  sources: (value) => Array.isArray(value) && value.length >= 1 && value.length <= 16 && value.every(source),
};
const RESOURCES_SHAPE: Readonly<Record<keyof WorkvmResources, Check>> = {
  declared: (value) => value === null || matches(value, NEED_SHAPE),
  size: oneOf(...WORKVM_SIZES),
  reason: oneOf(...RESOURCE_REASONS),
  message: (value) => typeof value === 'string' && /^[ -~]{1,1024}$/.test(value),
};

/** A `workvm_resources` value (the optional `resources` of a `workvm.run` or `test.run` body). */
export const resources: Check = (value) => matches(value, RESOURCES_SHAPE);

/** The whole command's size, SHA-256 and line count beside its program name in a `workvm.run` or `test.run` body
 * (`stored_command`, owner decision of 2026-12-12; absent in events written before). */
export interface CommandMeasures {
  readonly command_bytes?: number;
  readonly command_sha256?: string;
  readonly command_lines?: number;
}

/** The optional checks of `CommandMeasures`. */
export const COMMAND_MEASURES: Readonly<Record<keyof CommandMeasures, Check>> = {
  command_bytes: count,
  command_sha256: pattern(/^[0-9a-f]{64}$/),
  command_lines: count,
};

/** The scope's entries in scope order. */
export const sortedEntries = (scope: ScopeEvents | undefined) =>
  [...(scope?.entries.values() ?? [])].sort((a, b) => a.scopeSeq - b.scopeSeq);
