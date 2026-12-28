// The features by which a runner device differs from the other ones, as the hub judged them (rule E-78: runner devices are
// interchangeable; contracts/changes/FEATURE-DIFFERENCE.md): `feature_difference` of the device rows of
// `GET /v1/platform/fleet` (`contracts/common.json#/$defs/device_feature_difference`). The client compares no devices
// itself.
import { isRecord } from '../registry';

/** `feature_difference` of a device row: what only this device or a minority announces, and what it lacks. */
export interface DeviceFeatureDifference {
  readonly extra: readonly string[];
  readonly missing: readonly string[];
}

const isNames = (value: unknown): value is readonly string[] =>
  Array.isArray(value) && value.every((item) => typeof item === 'string' && item !== '');

/** A well-formed `feature_difference` that names a difference; anything else is malformed and dropped, never shown. */
export const isDeviceFeatureDifference = (value: unknown): value is DeviceFeatureDifference =>
  isRecord(value) && isNames(value.extra) && isNames(value.missing) && value.extra.length + value.missing.length > 0;
