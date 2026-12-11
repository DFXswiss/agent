// U-WEB-monitors (ADR-940 P4): the monitor of a task as the hub answers it (`contracts/common.json#/$defs/monitor`),
// read for one task (null for `404 not_found`), paused and resumed, and the list of the user's monitors; answers off the
// contract are refused or left out, never repaired.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { loadMonitors, loadTaskMonitor, monitorOf, setMonitorPaused } from '../../../src/core/monitors/monitors';
import { HubError } from '../../../src/core/net/signedFetch';
import { createStore } from '../../../src/core/store';
import { FakeClient } from '../tasks/world';
import { monitor, MONITOR_TASK as TASK } from './fixture';

const FIXTURES = join(import.meta.dirname, '../../../../contracts/fixtures/api');
const fixture = (path: string): Record<string, unknown> =>
  JSON.parse(readFileSync(join(FIXTURES, path), 'utf8')) as Record<string, unknown>;

function context(client: FakeClient) {
  return { store: createStore(), client, now: () => 0 };
}

describe('monitorOf', () => {
  it("takes the contract's fixtures and the fields of the contract, nothing else", () => {
    const shared = fixture('task-monitor.response/valid/running.json').monitor;
    expect(monitorOf(shared)).toEqual(shared);
    expect(monitorOf({ ...monitor(), extra: 1 })).toEqual(monitor());
    expect(monitorOf(monitor({ state: 'paused', reason: 'person', last_run: null, open_hits: [] }))).not.toBeNull();
    expect(monitorOf(monitor({ check_version: null, last_error_code: 'timeout' }))).not.toBeNull();
  });

  it('refuses a value off the contract', () => {
    const run = monitor().last_run!;
    const hit = monitor().open_hits[0]!;
    for (const value of [
      null,
      'monitor',
      monitor({ task_id: '' }),
      monitor({ state: 'other' }),
      monitor({ reason: 'bored' }),
      monitor({ state_at: 'yesterday' }),
      monitor({ interval_s: -1 }),
      monitor({ wakes_per_hour: 1.5 }),
      monitor({ check_version: '2' }),
      monitor({ last_ok_at: 'soon' }),
      monitor({ last_error_code: '' }),
      monitor({ last_run: 'ok' }),
      monitor({ last_run: { ...run, state: 'lost' } }),
      monitor({ last_run: { ...run, hits: -1 } }),
      monitor({ last_run: { ...run, ended_at: 'x' } }),
      monitor({ open_hits: null }),
      monitor({ open_hits: [{ ...hit, severity: 'fatal' }] }),
      monitor({ open_hits: [{ ...hit, acked: 'no' }] }),
      monitor({ open_hits: ['hit'] }),
      monitor({ cost_today_micro_usd: undefined }),
    ]) {
      expect(monitorOf(value)).toBeNull();
    }
  });
});

describe('the requests', () => {
  it("reads a task's monitor, null for a task that never had the mode, and refuses another answer", async () => {
    const client = new FakeClient();
    expect(await loadTaskMonitor(context(client), TASK)).toBeNull(); // the hub's 404 not_found
    client.on(`GET /v1/tasks/${TASK}/monitor`, () => fixture('task-monitor.response/valid/running.json'));
    expect(await loadTaskMonitor(context(client), TASK)).toEqual(
      fixture('task-monitor.response/valid/running.json').monitor,
    );
    client.on(`GET /v1/tasks/${TASK}/monitor`, () => ({ monitor: { state: 'other' } }));
    await expect(loadTaskMonitor(context(client), TASK)).rejects.toMatchObject({ code: 'unavailable' });
    client.on(`GET /v1/tasks/${TASK}/monitor`, () => null);
    await expect(loadTaskMonitor(context(client), TASK)).rejects.toMatchObject({ code: 'unavailable' });
    // another 404 (a route the hub does not know) and every other refusal are failures
    client.on(`GET /v1/tasks/${TASK}/monitor`, () => Promise.reject(new HubError('route_unknown', 404)));
    await expect(loadTaskMonitor(context(client), TASK)).rejects.toMatchObject({ code: 'route_unknown' });
    client.on(`GET /v1/tasks/${TASK}/monitor`, () => Promise.reject(new HubError('not_found', 410)));
    await expect(loadTaskMonitor(context(client), TASK)).rejects.toMatchObject({ status: 410 });
    client.on(`GET /v1/tasks/${TASK}/monitor`, () => Promise.reject(new Error('offline')));
    await expect(loadTaskMonitor(context(client), TASK)).rejects.toThrow('offline');
  });

  it("pauses and resumes with the hub's answer after the change", async () => {
    const client = new FakeClient();
    const paused = monitor({ state: 'paused', reason: 'person' });
    client.on(`PUT /v1/tasks/${TASK}/monitor`, (body) =>
      (body as { paused: boolean }).paused ? { monitor: paused } : { monitor: monitor() },
    );
    expect(await setMonitorPaused(context(client), TASK, true)).toEqual(paused);
    expect(await setMonitorPaused(context(client), TASK, false)).toEqual(monitor());
    expect(client.of(`PUT /v1/tasks/${TASK}/monitor`).map((call) => call.body)).toEqual([
      { paused: true },
      { paused: false },
    ]);
    client.on(`PUT /v1/tasks/${TASK}/monitor`, () => ({}));
    await expect(setMonitorPaused(context(client), TASK, true)).rejects.toMatchObject({ code: 'unavailable' });
  });

  it("lists the user's monitors in the hub's order with the hub's figures and leaves out items off the contract", async () => {
    const client = new FakeClient();
    const one = fixture('monitors-list.response/valid/one.json');
    client.on('GET /v1/monitors', () => one);
    expect(await loadMonitors(context(client))).toEqual({
      monitors: one.monitors,
      total: 1,
      byState: { running: 1, degraded: 0, stale: 0, paused: 0, off: 0 },
      truncated: false,
    });
    client.on('GET /v1/monitors', () => fixture('monitors-list.response/valid/none.json'));
    expect((await loadMonitors(context(client))).monitors).toEqual([]);
    const other = monitor({ task_id: '0190f000-0000-7000-8000-00000000000d' });
    const by_state = { running: 150, degraded: 1, stale: 2, paused: 3, off: 4 };
    client.on('GET /v1/monitors', () => ({
      monitors: [monitor(), { state: 'x' }, other],
      total: 160,
      by_state: { ...by_state, extra: 9 },
      truncated: true,
    }));
    // the figures are the hub's: never counted from the items
    expect(await loadMonitors(context(client))).toEqual({
      monitors: [monitor(), other],
      total: 160,
      byState: by_state,
      truncated: true,
    });
    const figures = {
      total: 0,
      by_state: fixture('monitors-list.response/valid/none.json').by_state,
      truncated: false,
    };
    for (const answer of [
      null,
      { ...figures, monitors: 'all' },
      { monitors: [] },
      { ...figures, monitors: [], total: -1 },
      { ...figures, monitors: [], truncated: 'no' },
      { ...figures, monitors: [], by_state: null },
      { ...figures, monitors: [], by_state: { ...by_state, stale: undefined } },
    ]) {
      client.on('GET /v1/monitors', () => answer);
      await expect(loadMonitors(context(client))).rejects.toMatchObject({ code: 'unavailable' });
    }
  });
});
