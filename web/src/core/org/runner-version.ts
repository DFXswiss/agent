// The runner version of a device as the hub judged it (KONZEPT E-89, ADR-1299): `runner_version` of the device rows of
// `GET /v1/orgs/{org}/devices` and `GET /v1/platform/fleet` (`contracts/common.json#/$defs/device_runner_version`). The
// hub compares the version the device's runner named with the minimum of its release and decides; below it, the device
// gets no new work. The client only reads the hub's judgement: it compares no numbers and derives nothing itself.
import { isRecord } from '../registry';

/** `runner_version` of a device row: below the minimum the hub gives the device no new work (KONZEPT E-89). */
export interface DeviceRunnerVersion {
  readonly state: 'ok' | 'below_minimum_version';
  /** The version the runner named on its last connection; null for a runner that named none or none of the form. */
  readonly running: number | null;
  /** The minimum runner version the hub release expects. */
  readonly expected: number;
}

const VERSION_MAX = 2 ** 31 - 1;
const isVersion = (value: unknown): value is number =>
  typeof value === 'number' && Number.isInteger(value) && value >= 1 && value <= VERSION_MAX;

/** A well-formed `runner_version` (the contract's form); the one check of the device lists and the platform overview. */
export const isDeviceRunnerVersion = (value: unknown): value is DeviceRunnerVersion =>
  isRecord(value) &&
  (value.state === 'ok' || value.state === 'below_minimum_version') &&
  (value.running === null || isVersion(value.running)) &&
  isVersion(value.expected);
