// The retirement mark of a device (ADR-1006, `contracts/common.json#/$defs/device_retirement`): who retired it, when and
// why. A platform operator sets it once and nobody clears it. The answer of `POST /v1/platform/devices/{device}/retire`
// carries it, and so does every row of `GET /v1/orgs/{org}/devices` (`retired`, null for a device that is not retired),
// so the org's own device list - built from the verified log - can leave a retired device out (`devices.ts`).
import { isRecord } from '../registry';

export interface DeviceRetirement {
  /** When the hub stored the retirement (header time format). */
  readonly at: string;
  /** The user ID of the platform operator who retired the device. */
  readonly by: string;
  /** The operator's reason (one line, 1-200 characters). */
  readonly reason: string;
}

/** A well-formed retirement mark: three texts, `at` a time the browser can read. */
export function isDeviceRetirement(value: unknown): value is DeviceRetirement {
  return (
    isRecord(value) &&
    typeof value.at === 'string' &&
    Number.isFinite(Date.parse(value.at)) &&
    typeof value.by === 'string' &&
    typeof value.reason === 'string'
  );
}
