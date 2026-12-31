// The operations of a device that wait for their start, as the hub counted them (task 01a2cba7): `operations_waiting` of
// the device rows of `GET /v1/orgs/{org}/devices` and `GET /v1/platform/fleet`
// (`contracts/common.json#/$defs/device_operations_waiting`). The client only reads the hub's figures.
import { isRecord } from '../registry';
import { count } from './capacity';

/** `operations_waiting` of a device row: accepted more than `limit_seconds` ago, their start not reported. */
export interface DeviceOperationsWaiting {
  readonly count: number;
  readonly oldest_seconds: number | null;
  readonly limit_seconds: number;
}

/** A well-formed `operations_waiting` (the contract's form); anything else is malformed and dropped, never shown. */
export const isDeviceOperationsWaiting = (value: unknown): value is DeviceOperationsWaiting =>
  isRecord(value) &&
  count(value.count) &&
  (value.oldest_seconds === null || count(value.oldest_seconds)) &&
  count(value.limit_seconds) &&
  value.limit_seconds >= 1;
