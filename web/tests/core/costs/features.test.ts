// U-WEB-costs (ADR-1010 section 6, ADR-906 section 11): the cost monitoring is on only where the hub's configuration
// says `true` for `cost_monitoring`; its routes name the feature in their `handle`, and its navigation entry hides
// itself while the feature is off.
import { describe, expect, it } from 'vitest';
import type { PlatformConfig } from '../../../src/core/config/check';
import { createStore } from '../../../src/core/store';
import { setConfig } from '../../../src/core/store/slices/config';
import {
  COST_MONITORING,
  COST_ROUTE,
  costMonitoringOff,
  costMonitoringOn,
  routeFeature,
} from '../../../src/core/work/features';
import { CONFIG } from '../account/hub';

const withSwitch = (value: unknown): PlatformConfig => ({ ...CONFIG, features: { [COST_MONITORING]: value } }) as never;

describe('the switch of the cost monitoring', () => {
  it('is on only with the hub own true', () => {
    const store = createStore();
    expect([costMonitoringOn(store.getState()), costMonitoringOff(store.getState())]).toEqual([false, true]);
    setConfig(store, withSwitch(true));
    expect([costMonitoringOn(store.getState()), costMonitoringOff(store.getState())]).toEqual([true, false]);
    setConfig(store, withSwitch('true'));
    expect(costMonitoringOn(store.getState())).toBe(false);
    setConfig(store, CONFIG);
    expect(costMonitoringOff(store.getState())).toBe(true);
  });

  it('names its feature in the handle of its routes', () => {
    expect(COST_MONITORING).toBe('cost_monitoring');
    expect(routeFeature(COST_ROUTE)).toBe('cost_monitoring');
  });
});
