// The retirement mark of a device (ADR-1006, `contracts/common.json#/$defs/device_retirement`): who retired it, when and
// why. It is set once, by a platform operator or, for an org device, by an admin of the organization that owns it
// (ADR-5845), and nobody clears it. The answer of `POST /v1/platform/devices/{device}/retire`
// carries it, and so does every row of `GET /v1/orgs/{org}/devices` (`retired`, null for a device that is not retired),
// so the org's own device list - built from the verified log - can leave a retired device out (`devices.ts`).
import { isRecord } from '../registry';

export interface DeviceRetirement {
  /** When the hub stored the retirement (header time format). */
  readonly at: string;
  /** The user ID of the person who retired the device. */
  readonly by: string;
  /** That person's reason (one line, 1-200 characters). */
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
