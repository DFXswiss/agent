// U-WEB-work-reader (ADR-906 section 12, invariant 15; WM-09): the reader's time zone in the shared read of the
// per-reader object - named in `tz` by the list read and the task read while the hub has work management on, never
// with the switch off or an older hub, the browser's zone in the hub's form or UTC, and read again without `tz` when
// the hub does not list the zone.
import { describe, expect, it } from 'vitest';
import type { PlatformConfig } from '../../../src/core/config/check';
import { HubError } from '../../../src/core/net/signedFetch';
import { setConfig } from '../../../src/core/store/slices/config';
import { listTarget, loadTasks } from '../../../src/core/tasks/list';
import { loadTask } from '../../../src/core/tasks/send';
import { selectReader } from '../../../src/core/work/reader';
import { browserZone, readerZone, readWithZone, reportedZone, ZONE, zoneRefused } from '../../../src/core/work/zone';
import older from '../../../../contracts/fixtures/api/config.response/valid/basic.json';
import { taskRow, taskWorld } from '../tasks/world';

const withFeatures = (features: unknown): PlatformConfig => ({ ...older, features }) as PlatformConfig;
const refused = new HubError('request_invalid', 400, { pointers: ['/tz'] });

describe("the browser's zone as the hub takes it", () => {
  it('names the zone the browser reports in the form of the hub, else UTC', () => {
    expect(browserZone(() => 'Europe/Zurich')).toBe('Europe/Zurich');
    expect(browserZone(() => 'America/Argentina/Buenos_Aires')).toBe('America/Argentina/Buenos_Aires');
    expect(browserZone(() => 'Etc/GMT+2')).toBe('Etc/GMT+2');
    expect(browserZone(() => 'UTC')).toBe('UTC');
    for (const other of ['CET', 'US/Pacific', 'localtime', 'Europe/', '../x', '', 5, undefined, null]) {
      expect(browserZone(() => other)).toBe('UTC');
    }
    expect(
      browserZone(() => {
        throw new RangeError('no zone');
      }),
    ).toBe('UTC');
    expect(typeof reportedZone()).toBe('string');
    expect(ZONE.test(browserZone())).toBe(true);
  });

  it('is named only while the hub has work management on', async () => {
    const t = await taskWorld();
    expect(readerZone(t.store.getState(), () => 'Europe/Zurich')).toBeNull();
    setConfig(t.store, withFeatures({ work_management: false }));
    expect(readerZone(t.store.getState(), () => 'Europe/Zurich')).toBeNull();
    setConfig(t.store, withFeatures({ work_management: true }));
    expect(readerZone(t.store.getState(), () => 'Europe/Zurich')).toBe('Europe/Zurich');
  });

  it('tells a refusal of the zone from every other answer', () => {
    expect(zoneRefused(refused)).toBe(true);
    expect(zoneRefused(new HubError('request_invalid', 400, { pointers: ['/tz', '/query'] }))).toBe(false);
    expect(zoneRefused(new HubError('request_invalid', 400, { pointers: ['/query'] }))).toBe(false);
    expect(zoneRefused(new HubError('request_invalid', 400, { pointers: '/tz' }))).toBe(false);
    expect(zoneRefused(new HubError('request_invalid', 400, null))).toBe(false);
    expect(zoneRefused(new HubError('not_found', 404, { pointers: ['/tz'] }))).toBe(false);
    expect(zoneRefused(new Error('/tz'))).toBe(false);
  });
});

describe('the reads that bring readers', () => {
  it('stay as they were with the switch off and from an older hub', async () => {
    const t = await taskWorld();
    const row = taskRow(t, { task_id: 'a' });
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: [row], next_before: null }));
    t.client.on('GET /v1/tasks/a', () => ({ task: row, sessions: [] }));
    await loadTasks(t.context, t.wg, null);
    await loadTask(t.context, 'a');
    setConfig(t.store, withFeatures({ work_management: false }));
    await loadTasks(t.context, t.wg, null, false, true);
    await loadTask(t.context, 'a');
    const targets = t.client.calls.map((call) => call.target);
    expect(targets.filter((target) => target.includes('tz='))).toEqual([]);
    expect(targets).toContain(listTarget(t.wg, null, null));
    expect(targets).toContain('/v1/tasks/a');
  });

  it("name the browser's zone while the hub has work management on", async () => {
    const t = await taskWorld();
    setConfig(t.store, withFeatures({ work_management: true }));
    const row = taskRow(t, { task_id: 'a' });
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({
      tasks: [row],
      next_before: null,
      readers: [{ task_id: 'a', overdue: true }],
    }));
    t.client.on('GET /v1/tasks/a', () => ({ task: row, sessions: [], reader: { task_id: 'a', overdue: false } }));
    const zone = browserZone();
    await loadTasks(t.context, t.wg, null);
    expect(t.client.calls.at(-1)!.target).toBe(listTarget(t.wg, null, null, zone));
    expect(new URLSearchParams(t.client.calls.at(-1)!.target.split('?')[1]).get('tz')).toBe(zone);
    expect(selectReader('a')(t.store.getState())).toEqual({ status: 'ready', reader: { task_id: 'a', overdue: true } });
    await loadTask(t.context, 'a');
    expect(t.client.calls.at(-1)!.target).toBe(`/v1/tasks/a?${new URLSearchParams({ tz: zone }).toString()}`);
    expect(selectReader('a')(t.store.getState())).toEqual({
      status: 'ready',
      reader: { task_id: 'a', overdue: false },
    });
  });

  it('read again without the zone when the hub does not list it, and fail as before otherwise', async () => {
    const t = await taskWorld();
    setConfig(t.store, withFeatures({ work_management: true }));
    const targets: string[] = [];
    t.client.on('GET /v1/tasks/a', (_body, target) => {
      targets.push(target);
      if (target.includes('tz=')) throw refused;
      return { answered: true };
    });
    const read = (path: string) => (tz: string | null) =>
      t.client.request('GET', tz === null ? path : `${path}?tz=${tz}`);
    expect(await readWithZone(t.store.getState(), read('/v1/tasks/a'))).toEqual({ answered: true });
    expect(targets).toEqual([`/v1/tasks/a?tz=${browserZone()}`, '/v1/tasks/a']);
    t.client.on('GET /v1/tasks/b', () => {
      throw new HubError('not_found', 404);
    });
    await expect(readWithZone(t.store.getState(), read('/v1/tasks/b'))).rejects.toThrow('not_found');
    // with the switch off a refusal of the zone is no reason to read again: nothing named a zone
    setConfig(t.store, withFeatures({ work_management: false }));
    t.client.on('GET /v1/tasks/c', () => {
      throw refused;
    });
    await expect(readWithZone(t.store.getState(), read('/v1/tasks/c'))).rejects.toBe(refused);
    expect(t.client.calls.filter((call) => call.target === '/v1/tasks/c')).toHaveLength(1);
  });
});
