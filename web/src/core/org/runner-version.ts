// The runner version of a device as the hub judged it (KONZEPT E-89, ADR-1299): `runner_version` of the device rows of
// `GET /v1/orgs/{org}/devices` and `GET /v1/platform/fleet` (`contracts/common.json#/$defs/device_runner_version`). The
// hub compares the version the device's runner named with the minimum of its release and decides; below it, the device
// gets no new work. The client only reads the hub's judgement: it compares no numbers and derives nothing itself.
import { isRecord } from '../registry';

/** `runner_version` of a device row: below the minimum the hub gives the device no new work (KONZEPT E-89). A device
 *  that meets the minimum always named a version; an unknown one (null) is always below it (ADR-1299 section 2). */
export type DeviceRunnerVersion = MeetsMinimum | BelowMinimum;

/** A runner that meets the minimum: the version it named and the minimum the hub release expects. */
export interface MeetsMinimum {
  readonly state: 'ok';
  readonly running: number;
  readonly expected: number;
}

/** A runner below the minimum: the version it named, null for none or none of the form, and the minimum. */
export interface BelowMinimum {
  readonly state: 'below_minimum_version';
  readonly running: number | null;
  readonly expected: number;
}

const VERSION_MAX = 2 ** 31 - 1;
const isVersion = (value: unknown): value is number =>
  typeof value === 'number' && Number.isInteger(value) && value >= 1 && value <= VERSION_MAX;

/** A well-formed `runner_version` (the contract's form, and `ok` only with a version the runner named); the one check
 *  of the device lists and the platform overview. Anything else is malformed and dropped, never shown as current. */
export const isDeviceRunnerVersion = (value: unknown): value is DeviceRunnerVersion =>
  isRecord(value) &&
  isVersion(value.expected) &&
  ((value.state === 'ok' && isVersion(value.running)) ||
    (value.state === 'below_minimum_version' && (value.running === null || isVersion(value.running))));
