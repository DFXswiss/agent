// The newest VM start a device refused (ADR-5880 section 2): `vm_refusal` of the device rows of
// `GET /v1/orgs/{org}/devices` (`contracts/common.json#/$defs/device_vm_refusal`). The device measured what it had free
// and the hub stored it; while `changed_at` is null the hub orders no such VM there. The client compares no numbers.
import { isRecord } from '../registry';
import { count } from './capacity';

const RESOURCES = ['memory', 'turn', 'disk'] as const;

/** `vm_refusal` of a device row: what was short, what the VM needed and what the device had free, in MiB. */
export interface DeviceVmRefusal {
  readonly resource: (typeof RESOURCES)[number];
  readonly need_mib: number;
  readonly free_mib: number;
  readonly refused_at: string;
  readonly changed_at: string | null;
}

/** A well-formed `vm_refusal` (the contract's form); anything else is malformed and dropped, never shown. */
export const isDeviceVmRefusal = (value: unknown): value is DeviceVmRefusal =>
  isRecord(value) &&
  (RESOURCES as readonly unknown[]).includes(value.resource) &&
  count(value.need_mib) &&
  count(value.free_mib) &&
  typeof value.refused_at === 'string' &&
  !Number.isNaN(Date.parse(value.refused_at)) &&
  (value.changed_at === null || typeof value.changed_at === 'string');

/** The newer of what a list said of a device and what the live channel brought, while it stands (the badge), else null:
 *  a later refusal replaces an earlier one, and of the same refusal the one that ended is the newer. */
export function standingRefusal(
  listed: DeviceVmRefusal | undefined,
  pushed: DeviceVmRefusal | undefined,
): DeviceVmRefusal | null {
  const known = [listed, pushed].filter((value) => value !== undefined);
  const newest = Math.max(...known.map((value) => Date.parse(value.refused_at)));
  const current = known.filter((value) => Date.parse(value.refused_at) === newest);
  return current.every((value) => value.changed_at === null) ? (current[0] ?? null) : null;
}
