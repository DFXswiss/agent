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
  (value.changed_at === null || typeof value.changed_at === 'string');

/** The refusal of a row while it stands (the badge), else null. */
export const standingRefusal = (value: DeviceVmRefusal | undefined): DeviceVmRefusal | null =>
  value !== undefined && value.changed_at === null ? value : null;
