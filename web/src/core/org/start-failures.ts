// The start failures of a device as the hub judged them (rule E-78 point 6, task 01a29cae): `start_failures` of the
// device rows of `GET /v1/orgs/{org}/devices` and `GET /v1/platform/fleet`
// (`contracts/common.json#/$defs/device_start_failures`). The hub counts the starts that failed on the device in its
// window - also a start without a model access because of the device - and decides whether they take the device out of
// the placement of new sessions (`failing`). The client only reads the hub's judgement: it compares no numbers itself.
import { isRecord } from '../registry';
import { count } from './capacity';

/** `start_failures` of a device row: `failing` when the hub takes the device out of the placement for them. */
export interface DeviceStartFailures {
  readonly count: number;
  readonly failing: boolean;
  readonly threshold: number;
  readonly window_seconds: number;
}

const INT_MAX = 2 ** 31 - 1;
const isPositive = (value: unknown): value is number =>
  typeof value === 'number' && Number.isInteger(value) && value >= 1 && value <= INT_MAX;

/** A well-formed `start_failures` (the contract's form); anything else is malformed and dropped, never shown. */
export const isDeviceStartFailures = (value: unknown): value is DeviceStartFailures =>
  isRecord(value) &&
  count(value.count) &&
  typeof value.failing === 'boolean' &&
  isPositive(value.threshold) &&
  isPositive(value.window_seconds);

/** The start failures of a row when the hub takes the device out of the placement for them (the badge), else null. */
export const startFailing = (value: DeviceStartFailures | null | undefined): DeviceStartFailures | null =>
  value !== null && value !== undefined && value.failing ? value : null;
