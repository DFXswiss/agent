// U-WEB-monitoring-runner-hours (ADR-1291, 08-monitoring.md section 6.3a): the answer of
// `GET /v1/monitoring/runner-hours` read as the hub sent it - malformed answers refused -, the parts of the bars per
// split (at most four, the hub's rest beyond), the chart data and the totals of the hours; the switch of the start page.
import { describe, expect, it, vi } from 'vitest';
import type { PlatformConfig } from '../../../src/core/config/check';
import {
  hourTotals,
  KINDS,
  loadRunnerHours,
  parseRunnerHours,
  REST,
  runnerHoursChart,
  runnerHoursParts,
  runnerHoursTarget,
} from '../../../src/core/monitoring/runner-hours';
import {
  START_DEVICE_CAPACITY,
  startDeviceCapacityOn,
  startDevicesOn,
} from '../../../src/core/monitoring/start-switch';
import { createStore } from '../../../src/core/store';
import { setConfig } from '../../../src/core/store/slices/config';
import { DEVICE_CAPACITY_CHARTS } from '../../../src/core/work/features';
import { CONFIG } from '../account/hub';
import { ORG, USER_A, USER_B } from './capacity-fixtures';
import { H1, H2, MANY_PEOPLE, NOBODY, NOT_BEGUN, PARTLY, PENDING, RUNNER_HOURS } from './runner-hours-fixtures';

describe('the answer of the used device capacity per hour', () => {
  it('reads every hour, person and kind as the hub sent them', () => {
    const found = parseRunnerHours(RUNNER_HOURS);
    expect(found.hours).toEqual([
      { start: Date.parse(H1), coreSeconds: 5400 },
      { start: Date.parse(H2), coreSeconds: 3600 },
    ]);
    expect(found.total).toBe(9000);
    expect(found.completeFrom).toBe(Date.parse(H1));
    expect(found.people.map((line) => line.key)).toEqual([USER_A, USER_B]);
    expect(found.kinds.map((line) => [line.key, line.total, line.values])).toEqual([
      ['session', 1800, [900, 900]],
      ['workvm', 4500, [2700, 1800]],
      ['ci', 1800, [900, 900]],
      ['test_run', 900, [900, 0]],
    ]);
    expect(found.peopleRest).toBeNull();
    expect(found.peopleCount).toBe(2);
    expect(found.until).toBe(Date.parse('2026-12-14T10:05:00.000Z'));
    // ADR-1836: the two kinds of test VM apart from the ordinary work VMs
    expect(KINDS).toEqual(['session', 'workvm', 'ci', 'test_run']);
  });

  it('keeps an hour without a figure as null, never 0', () => {
    expect(parseRunnerHours(PARTLY).hours[0]!.coreSeconds).toBeNull();
    const pending = parseRunnerHours(PENDING);
    expect([pending.total, pending.completeFrom]).toEqual([null, null]);
    expect(pending.kinds.every((line) => line.total === null)).toBe(true);
    // an older answer without the rest reads as none
    const { people_rest: _rest, ...older } = RUNNER_HOURS;
    expect(parseRunnerHours(older).peopleRest).toBeNull();
  });

  it.each([
    ['no object', null],
    ['no hours', { ...RUNNER_HOURS, hours: null }],
    ['no people', { ...RUNNER_HOURS, people: null }],
    ['no kinds', { ...RUNNER_HOURS, kinds: null }],
    ['a total below 0', { ...RUNNER_HOURS, total: -1 }],
    ['no count of the people', { ...RUNNER_HOURS, people_count: null }],
    ['an hour without a time', { ...RUNNER_HOURS, hours: [{ start: 'x', core_seconds: 1 }, RUNNER_HOURS.hours[1]] }],
    ['an hour that is no object', { ...RUNNER_HOURS, hours: ['x', RUNNER_HOURS.hours[1]] }],
    [
      'an hour whose time is no text',
      { ...RUNNER_HOURS, hours: [{ start: 1, core_seconds: 1 }, RUNNER_HOURS.hours[1]] },
    ],
    ['an hour with a text', { ...RUNNER_HOURS, hours: [{ start: H1, core_seconds: '1' }, RUNNER_HOURS.hours[1]] }],
    ['a person without total', { ...RUNNER_HOURS, people: [{ ...RUNNER_HOURS.people[0], total: null }] }],
    ['a person without ID', { ...RUNNER_HOURS, people: [{ ...RUNNER_HOURS.people[0], user_id: '' }] }],
    ['a person of another length', { ...RUNNER_HOURS, people: [{ ...RUNNER_HOURS.people[0], core_seconds: [1] }] }],
    ['a person with a bad value', { ...RUNNER_HOURS, people: [{ ...RUNNER_HOURS.people[0], core_seconds: [1, -1] }] }],
    ['a line that is no object', { ...RUNNER_HOURS, people: ['x'] }],
    ['an unknown kind', { ...RUNNER_HOURS, kinds: [...RUNNER_HOURS.kinds.slice(0, 2), { kind: 'device' }] }],
    ['a missing kind', { ...RUNNER_HOURS, kinds: RUNNER_HOURS.kinds.slice(0, 2) }],
    ['kinds in another order', { ...RUNNER_HOURS, kinds: [...RUNNER_HOURS.kinds].reverse() }],
    ['a bad bound', { ...RUNNER_HOURS, complete_from: 'x' }],
    ['a bad end', { ...RUNNER_HOURS, until: 'x' }],
    ['a rest that is no object', { ...RUNNER_HOURS, people_rest: 'x' }],
    ['a rest of one', { ...MANY_PEOPLE, people_rest: { ...MANY_PEOPLE.people_rest, count: 1 } }],
    ['a rest without total', { ...MANY_PEOPLE, people_rest: { ...MANY_PEOPLE.people_rest, total: null } }],
  ])('refuses %s', (_name, body) => {
    expect(() => parseRunnerHours(body)).toThrowError(expect.objectContaining({ code: 'unavailable' }));
  });

  it('reads the route of the organization and range', async () => {
    expect(runnerHoursTarget(ORG, '7d')).toBe(`/v1/monitoring/runner-hours?org=${ORG}&range=7d`);
    const request = vi.fn(async () => RUNNER_HOURS);
    const found = await loadRunnerHours({ client: { request } } as never, ORG, '24h');
    expect(request).toHaveBeenCalledWith('GET', `/v1/monitoring/runner-hours?org=${ORG}&range=24h`);
    expect(found.total).toBe(9000);
  });
});

describe('the bars of a split', () => {
  it('draws every line while there are at most four, and the hub rest beyond', () => {
    const few = parseRunnerHours(RUNNER_HOURS);
    expect(runnerHoursParts(few, 'person').map((part) => [part.key, part.count])).toEqual([
      [USER_A, null],
      [USER_B, null],
    ]);
    expect(runnerHoursParts(few, 'kind').map((part) => part.key)).toEqual(['session', 'workvm', 'ci', 'test_run']);
    const many = parseRunnerHours(MANY_PEOPLE);
    const parts = runnerHoursParts(many, 'person');
    expect(parts.map((part) => [part.key, part.count])).toEqual([
      [USER_A, null],
      [USER_B, null],
      ['0193002d-0000-7000-8000-0000000000c3', null],
      [REST, 2],
    ]);
    expect(parts[3]!.values).toEqual([0.25, 0.25]);
    // the rest belongs to the people only: the four kinds of ADR-1836, no rest
    expect(runnerHoursParts(many, 'kind')).toHaveLength(4);
  });

  it('lays the parts out per hour, with no series when nothing is known or used', () => {
    const chart = runnerHoursChart(parseRunnerHours(RUNNER_HOURS), 'kind');
    expect(chart.x).toEqual([Date.parse(H1) / 1000, Date.parse(H2) / 1000]);
    expect(chart.series.map((series) => series.metric)).toEqual([
      'kind:session',
      'kind:workvm',
      'kind:ci',
      'kind:test_run',
    ]);
    // ADR-1836: the ordinary work VMs without the test VM of `test.run`
    expect(chart.series[1]!.values).toEqual([2700, 1800]);
    expect(runnerHoursChart(parseRunnerHours(PENDING), 'person').series).toEqual([]);
    expect(runnerHoursChart(parseRunnerHours(NOBODY), 'person').series).toEqual([]);
    expect(runnerHoursChart(parseRunnerHours(PARTLY), 'person').series[0]!.values).toEqual([null, 3600]);
  });

  it('names the hub total of every hour, null for an hour without a figure', () => {
    expect(hourTotals(parseRunnerHours(RUNNER_HOURS))).toEqual([5400, 3600]);
    expect(hourTotals(parseRunnerHours(PARTLY))).toEqual([null, 3600]);
    // the hours after the hub clock at the end of a 90-day window
    expect(hourTotals(parseRunnerHours(NOT_BEGUN))).toEqual([5400, null]);
  });
});

describe('the switch of the device capacity on the start page', () => {
  const config = (features: Record<string, unknown>): PlatformConfig => ({ ...CONFIG, features }) as never;

  it('is on only with the hub own true, and the start page needs the device capacity charts as well', () => {
    const store = createStore();
    expect([startDeviceCapacityOn(store.getState()), startDevicesOn(store.getState())]).toEqual([false, false]);
    setConfig(store, config({ [START_DEVICE_CAPACITY]: true }));
    expect([startDeviceCapacityOn(store.getState()), startDevicesOn(store.getState())]).toEqual([true, false]);
    setConfig(store, config({ [START_DEVICE_CAPACITY]: true, [DEVICE_CAPACITY_CHARTS]: true }));
    expect([startDeviceCapacityOn(store.getState()), startDevicesOn(store.getState())]).toEqual([true, true]);
    setConfig(store, config({ [START_DEVICE_CAPACITY]: 'true', [DEVICE_CAPACITY_CHARTS]: true }));
    expect([startDeviceCapacityOn(store.getState()), startDevicesOn(store.getState())]).toEqual([false, false]);
    expect(START_DEVICE_CAPACITY).toBe('start_device_capacity');
  });
});
