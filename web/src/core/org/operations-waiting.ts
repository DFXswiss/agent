// The operations of a device that wait for their start, as the hub counted them (task 01a2cba7): `operations_waiting` of
// the device rows of `GET /v1/orgs/{org}/devices` and `GET /v1/platform/fleet` and of the live frame `device_waiting`
// (`contracts/common.json#/$defs/device_operations_waiting`). The client only reads the hub's figures.
import { isRecord } from '../registry';
import { count } from './capacity';

/** `operations_waiting` of a device row: accepted more than `limit_seconds` ago, their start not reported. */
export interface DeviceOperationsWaiting {
  readonly count: number;
  readonly oldest_seconds: number | null;
  readonly limit_seconds: number;
  /** The hub time the figures were stored at; absent while none ever waited. */
  readonly at?: string;
}

/** A well-formed `operations_waiting` (the contract's form, the age of the oldest exactly while one waits); anything
 *  else is malformed and dropped, never shown. */
export const isDeviceOperationsWaiting = (value: unknown): value is DeviceOperationsWaiting =>
  isRecord(value) &&
  count(value.count) &&
  (value.count === 0 ? value.oldest_seconds === null : count(value.oldest_seconds)) &&
  count(value.limit_seconds) &&
  value.limit_seconds >= 1 &&
  (value.at === undefined || (typeof value.at === 'string' && !Number.isNaN(Date.parse(value.at))));

/** The newer of what a list said of a device and what the live channel brought: a list may be older than the frame, and
 *  a frame older than a list read after it. */
export function newerWaiting(
  listed: DeviceOperationsWaiting | null | undefined,
  pushed: DeviceOperationsWaiting | undefined,
): DeviceOperationsWaiting | null {
  if (pushed?.at === undefined) return listed ?? null;
  if (listed?.at === undefined) return pushed;
  return Date.parse(listed.at) > Date.parse(pushed.at) ? listed : pushed;
}
