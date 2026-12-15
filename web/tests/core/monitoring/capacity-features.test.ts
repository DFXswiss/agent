// U-WEB-monitoring-capacity (08-monitoring.md section 6.3, ADR-906 section 11): the device capacity charts are on only
// where the hub's configuration says `true` for `device_capacity_charts`; their route names the feature in its
// `handle`.
import { describe, expect, it } from 'vitest';
import type { PlatformConfig } from '../../../src/core/config/check';
import { createStore } from '../../../src/core/store';
import { setConfig } from '../../../src/core/store/slices/config';
import {
  DEVICE_CAPACITY_CHARTS,
  DEVICE_CAPACITY_ROUTE,
  deviceCapacityChartsOff,
  deviceCapacityChartsOn,
  routeFeature,
} from '../../../src/core/work/features';
import { CONFIG } from '../account/hub';

const withSwitch = (value: unknown): PlatformConfig =>
  ({ ...CONFIG, features: { [DEVICE_CAPACITY_CHARTS]: value } }) as never;

describe('the switch of the device capacity charts', () => {
  it('is on only with the hub own true', () => {
    const store = createStore();
    expect([deviceCapacityChartsOn(store.getState()), deviceCapacityChartsOff(store.getState())]).toEqual([
      false,
      true,
    ]);
    setConfig(store, withSwitch(true));
    expect([deviceCapacityChartsOn(store.getState()), deviceCapacityChartsOff(store.getState())]).toEqual([
      true,
      false,
    ]);
    setConfig(store, withSwitch('true'));
    expect(deviceCapacityChartsOn(store.getState())).toBe(false);
    setConfig(store, CONFIG);
    expect(deviceCapacityChartsOff(store.getState())).toBe(true);
  });

  it('names its feature in the handle of its route', () => {
    expect(DEVICE_CAPACITY_CHARTS).toBe('device_capacity_charts');
    expect(routeFeature(DEVICE_CAPACITY_ROUTE)).toBe('device_capacity_charts');
  });
});
