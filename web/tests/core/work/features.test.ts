import { describe, expect, it } from 'vitest';
import type { PlatformConfig } from '../../../src/core/config/check';
import { createStore } from '../../../src/core/store';
import { setConfig } from '../../../src/core/store/slices/config';
import {
  DIRECT_MESSAGES,
  DIRECT_ROUTE,
  directMessagesOff,
  directMessagesOn,
  featureCheck,
  featureOn,
  MILESTONE_ROUTE,
  MILESTONES,
  milestonesOff,
  milestonesOn,
  routeFeature,
  WORK_MANAGEMENT,
  WORK_ROUTE,
  workManagementOff,
  workManagementOn,
} from '../../../src/core/work/features';
import older from '../../../../contracts/fixtures/api/config.response/valid/basic.json';
import off from '../../../../contracts/fixtures/api/config.response/valid/features-off.json';
import on from '../../../../contracts/fixtures/api/config.response/valid/features-on.json';

const withFeatures = (features: unknown): PlatformConfig => ({ ...older, features }) as PlatformConfig;

describe('the feature switches of the hub (ADR-906 section 11)', () => {
  it('is on only where the hub says true', () => {
    expect(featureOn(on, WORK_MANAGEMENT)).toBe(true);
    expect(featureOn(off, WORK_MANAGEMENT)).toBe(false);
  });

  it('is off for an older hub, without a configuration and for an unknown feature', () => {
    expect(featureOn(older, WORK_MANAGEMENT)).toBe(false);
    expect(featureOn(null, WORK_MANAGEMENT)).toBe(false);
    expect(featureOn(on, 'another_feature')).toBe(false);
  });

  it('takes nothing but the boolean true of the feature itself', () => {
    for (const features of [null, true, 'work_management', [true], { work_management: 'true' }, { work_management: 1 }])
      expect(featureOn(withFeatures(features), WORK_MANAGEMENT)).toBe(false);
    // a name every object has is no feature of the hub
    expect(featureOn(withFeatures({}), 'constructor')).toBe(false);
    expect(featureOn(withFeatures({ work_management: true, other: false }), WORK_MANAGEMENT)).toBe(true);
  });

  it('gives the check of one configuration', () => {
    expect(featureCheck(on)(WORK_MANAGEMENT)).toBe(true);
    expect(featureCheck(on)('another_feature')).toBe(false);
    expect(featureCheck(off)(WORK_MANAGEMENT)).toBe(false);
    expect(featureCheck(null)(WORK_MANAGEMENT)).toBe(false);
  });

  it('reads work management from the configuration in the store', () => {
    const store = createStore();
    // before the configuration is known nothing of work management shows
    expect([workManagementOn(store.getState()), workManagementOff(store.getState())]).toEqual([false, true]);
    setConfig(store, on);
    expect([workManagementOn(store.getState()), workManagementOff(store.getState())]).toEqual([true, false]);
    setConfig(store, off);
    expect([workManagementOn(store.getState()), workManagementOff(store.getState())]).toEqual([false, true]);
    setConfig(store, older);
    expect([workManagementOn(store.getState()), workManagementOff(store.getState())]).toEqual([false, true]);
  });

  it('reads direct messages from the configuration in the store (ADR-1050 section 6)', () => {
    const store = createStore();
    const state = () => [directMessagesOn(store.getState()), directMessagesOff(store.getState())];
    expect(state()).toEqual([false, true]);
    setConfig(store, withFeatures({ direct_messages: true }));
    expect(state()).toEqual([true, false]);
    setConfig(store, withFeatures({ direct_messages: false, work_management: true }));
    expect(state()).toEqual([false, true]);
    setConfig(store, older);
    expect(state()).toEqual([false, true]);
    expect(DIRECT_ROUTE).toEqual({ feature: DIRECT_MESSAGES });
    expect(routeFeature(DIRECT_ROUTE)).toBe('direct_messages');
  });

  it('reads milestones from the configuration in the store, a switch of their own (ADR-1049 section 10)', () => {
    const store = createStore();
    expect([milestonesOn(store.getState()), milestonesOff(store.getState())]).toEqual([false, true]);
    setConfig(store, withFeatures({ milestones: true }));
    expect([milestonesOn(store.getState()), milestonesOff(store.getState())]).toEqual([true, false]);
    // work management on says nothing about milestones
    setConfig(store, withFeatures({ work_management: true, milestones: false }));
    expect([milestonesOn(store.getState()), milestonesOff(store.getState())]).toEqual([false, true]);
    expect(MILESTONE_ROUTE).toEqual({ feature: MILESTONES });
    expect(routeFeature(MILESTONE_ROUTE)).toBe('milestones');
  });

  it('reads the feature of a route from its handle', () => {
    expect(WORK_ROUTE).toEqual({ feature: 'work_management' });
    expect(routeFeature(WORK_ROUTE)).toBe(WORK_MANAGEMENT);
    expect(routeFeature({ feature: 'x', more: 1 })).toBe('x');
    for (const handle of [undefined, null, 'work_management', ['work_management'], {}, { feature: 1 }])
      expect(routeFeature(handle)).toBeNull();
  });
});
