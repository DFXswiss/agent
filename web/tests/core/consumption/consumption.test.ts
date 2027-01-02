// U-WEB-consumption (core, ADR-477): the answer of `GET /v1/tasks/{task}/consumption` checked field by field (a
// malformed answer is `unavailable`), the row figures of a task list ordered by consumption, their order and the merge
// of live rows that never carry them, and the runtime of the task's Macs from their sealed events.
import { describe, expect, it } from 'vitest';
import {
  cpu,
  loadConsumptionSessions,
  loadConsumptionWorkvms,
  loadTaskConsumption,
  memory,
  taskConsumption,
} from '../../../src/core/consumption/consumption';
import { rowFigures } from '../../../src/core/consumption/figures';
import { macRuntime, selectMachineStates } from '../../../src/core/consumption/runtime';
import type { MacState } from '../../../src/core/mac/state';
import { HubError } from '../../../src/core/net/signedFetch';
import { putEvents } from '../../../src/core/store/slices/events';
import { listPage, putTasks, type TaskRow, taskList } from '../../../src/core/store/slices/tasks';
import { comesAfter, figureOf, filterKey, orderOf } from '../../../src/core/tasks/filters';
import { taskRow, taskWorld } from '../tasks/world';
import { TASK, verified } from '../../ui/chat-world';
import { CHILD, consumptionBody, CPU, MAIN, MAIN_EQUIVALENT, MEMORY, SHOWN, TOTAL_EQUIVALENT } from './world';

describe('the answer', () => {
  it('reads every figure of a well-formed answer', () => {
    const found = taskConsumption(consumptionBody(TASK), TASK)!;
    expect(found.total).toMatchObject({ tokens: 6500, sessions: 2, chargedMicroUsd: 445_200, runtimeMs: 4_800_000 });
    expect(found.total.cpu).toEqual({ coreSeconds: 90, meanCores: 1.2, peakCores: 2, measuredSeconds: 75 });
    expect(found.total.memory).toEqual({ meanBytes: 2048, peakBytes: 4096, gibHours: 0.25, measuredSeconds: 75 });
    expect(found.models.map((row) => row.modelId)).toEqual(['claude-opus-5-5', null]);
    expect(found.sessions.map((row) => [row.sessionId, row.role, row.cpu])).toEqual([
      [CHILD, 'subagent', null],
      [MAIN, 'main', found.total.cpu],
    ]);
    expect(found.workvms[0]).toMatchObject({ workvmId: 'wvm-0a1b2c3d', sessionId: MAIN, measuredMs: 60_000 });
    // what the hub says a session does, where it says it
    const body = consumptionBody(TASK) as unknown as { sessions: object[] };
    const meant = {
      ...body,
      sessions: body.sessions.map((row, index) => (index === 0 ? { ...row, meaning: 'works' } : row)),
    };
    expect(taskConsumption(meant, TASK)!.sessions.map((row) => row.meaning)).toEqual(['works', undefined]);
    expect([found.measuredAt, found.truncated]).toEqual(['2026-11-21T11:59:45.000Z', false]);
    // the USD equivalent (ADR-477 section 7): the total and each session's part
    expect(found.total.equivalent).toMatchObject({ totalMicroUsd: 2_618_083, tokensMicroUsd: 2_500_000 });
    expect(found.total.equivalent.resources[2]).toEqual({
      resource: 'disk',
      unit: 'gib_month',
      quantity: 0.0137,
      amountMicroUsd: 0,
      unpricedQuantity: 0.0137,
    });
    expect(found.sessions.map((row) => row.equivalent.totalMicroUsd)).toEqual([500_000, 2_118_083]);
    // the network egress in GiB, priced like the reservations
    expect(found.total.equivalent.resources[3]).toEqual({
      resource: 'egress',
      unit: 'gib',
      quantity: 0.5,
      amountMicroUsd: 60_000,
      unpricedQuantity: 0,
    });
    expect(taskConsumption(consumptionBody(TASK, { truncated: true, measured_at: null }), TASK)).toMatchObject({
      truncated: true,
      measuredAt: null,
    });
    // the figures of the usage strip and the hub's table of sizes
    expect([found.total.cacheTokens, found.total.contextShare]).toEqual([5300, 0.25]);
    expect(found.sizes.large).toEqual({ cpus: 8, memoryMib: 16384 });
    const unknown = { ...(consumptionBody(TASK).total as object), context_share: null, equivalent: MAIN_EQUIVALENT };
    expect(taskConsumption(consumptionBody(TASK, { total: unknown }), TASK)!.total.contextShare).toBeNull();
  });

  it('reads the shared fixture as the hub answers it', () => {
    const found = taskConsumption(SHOWN, SHOWN.task_id)!;
    expect(found.total).toMatchObject({
      inputTokens: 13_000,
      outputTokens: 1000,
      cacheTokens: 400,
      contextShare: 0.25,
      valueMicroUsd: 2_001_300,
      valueBases: ['provider', 'subscription_equivalent'],
    });
    // the reserved capacity is the equivalent's vCPU-hours and GiB-hours, shown there once
    expect(found.total.equivalent.resources.map((item) => [item.resource, item.quantity])).toEqual([
      ['vcpu', 2],
      ['memory', 4],
    ]);
  });

  it('refuses every malformed part', () => {
    const body = consumptionBody(TASK);
    const total = body.total as Record<string, unknown>;
    const [session] = body.sessions as Record<string, unknown>[];
    const [vm] = body.workvms as Record<string, unknown>[];
    const [model] = body.models as Record<string, unknown>[];
    const [resource] = TOTAL_EQUIVALENT.resources;
    const broken: unknown[] = [
      null,
      { ...body, task_id: 'other' },
      { ...body, total: null },
      { ...body, total: { ...total, tokens: -1 } },
      { ...body, total: { ...total, cpu: { ...CPU, mean_cores: 'x' } } },
      { ...body, total: { ...total, memory: 7 } },
      { ...body, total: { ...total, value_bases: [1] } },
      { ...body, total: { ...total, runtime_ms: 1.5 } },
      { ...body, total: { ...total, cache_tokens: -1 } },
      { ...body, total: { ...total, context_share: 'x' } },
      { ...body, total: { ...total, context_share: -0.5 } },
      { ...body, sizes: null },
      { ...body, sizes: { standard: 4 } },
      { ...body, sizes: { standard: { cpus: 4, memory_mib: 'x' } } },
      { ...body, sizes: { standard: { cpus: -1, memory_mib: 8192 } } },
      { ...body, measured_at: 5 },
      { ...body, models: null },
      { ...body, models: [{ ...model, model_id: 3 }] },
      { ...body, models: [{ ...model, value_micro_usd: -1 }] },
      { ...body, models: ['x'] },
      { ...body, sessions: [{ ...session, role: 'child' }] },
      { ...body, sessions: [{ ...session, depth: null }] },
      { ...body, sessions: [{ ...session, session_id: 1 }] },
      { ...body, sessions: [{ ...session, state: null }] },
      { ...body, sessions: [{ ...session, model_id: 1 }] },
      { ...body, sessions: [{ ...session, cost_basis: 1 }] },
      { ...body, sessions: [{ ...session, input_tokens: 'x' }] },
      { ...body, sessions: [{ ...session, memory: { ...MEMORY, peak_bytes: -1 } }] },
      { ...body, workvms: [{ ...vm, measured_ms: -1 }] },
      { ...body, workvms: [{ ...vm, workvm_id: null }] },
      { ...body, workvms: [{ ...vm, session_id: null }] },
      { ...body, workvms: [{ ...vm, cpu: 'x' }] },
      { ...body, sessions: [{ ...session, created_at: 'soon' }] },
      { ...body, workvms: [{ ...vm, last_at: null }] },
      { ...body, total: { ...total, equivalent: null } },
      { ...body, total: { ...total, equivalent: { ...TOTAL_EQUIVALENT, total_micro_usd: -1 } } },
      { ...body, total: { ...total, equivalent: { ...TOTAL_EQUIVALENT, resources: 'x' } } },
      { ...body, total: { ...total, equivalent: { ...TOTAL_EQUIVALENT, unpriced: [1] } } },
      { ...body, total: { ...total, equivalent: { ...TOTAL_EQUIVALENT, resources: ['x'] } } },
      {
        ...body,
        total: { ...total, equivalent: { ...TOTAL_EQUIVALENT, resources: [{ ...resource, resource: 'gpu' }] } },
      },
      { ...body, total: { ...total, equivalent: { ...TOTAL_EQUIVALENT, resources: [{ ...resource, unit: 1 }] } } },
      { ...body, total: { ...total, equivalent: { ...TOTAL_EQUIVALENT, resources: [{ ...resource, quantity: -1 }] } } },
      {
        ...body,
        total: { ...total, equivalent: { ...TOTAL_EQUIVALENT, resources: [{ ...resource, unpriced_quantity: 'x' }] } },
      },
      { ...body, sessions: [{ ...session, equivalent: { ...MAIN_EQUIVALENT, held_ms: 1.5 } }] },
    ];
    for (const value of broken) expect(taskConsumption(value, TASK)).toBeNull();
    expect(cpu({ ...CPU, measured_seconds: -1 })).toBeUndefined();
    expect(memory({ ...MEMORY, gib_hours: Number.NaN })).toBeUndefined();
    expect([cpu(null), memory(null)]).toEqual([null, null]);
  });

  it('loads it and calls a malformed answer unavailable', async () => {
    const t = await taskWorld();
    let answer: unknown = consumptionBody(TASK);
    t.client.on(`GET /v1/tasks/${TASK}/consumption`, () => answer);
    expect((await loadTaskConsumption(t.context, TASK)).total.tokens).toBe(6500);
    answer = { task_id: TASK };
    await expect(loadTaskConsumption(t.context, TASK)).rejects.toEqual(new HubError('unavailable', 200));
  });

  it('asks for the newest rows only and reads the rows of each breakdown page by page', async () => {
    const t = await taskWorld();
    const body = consumptionBody(TASK);
    const path = `GET /v1/tasks/${TASK}/consumption`;
    t.client.on(path, () => body);
    await loadTaskConsumption(t.context, TASK, 10);
    expect(t.client.of(path)[0]!.target).toBe(`/v1/tasks/${TASK}/consumption?limit=10`);
    t.client.on(`${path}/sessions`, () => ({ sessions: body.sessions, next_before: 'c1', total: 3 }));
    const sessions = await loadConsumptionSessions(t.context, TASK, null);
    expect(sessions.rows.map((row) => row.sessionId)).toEqual([CHILD, MAIN]);
    expect(sessions.nextBefore).toBe('c1');
    let workvms: unknown = body.workvms;
    t.client.on(`${path}/workvms`, () => ({ workvms, next_before: null, total: 1 }));
    const page = await loadConsumptionWorkvms(t.context, TASK, 'c1');
    expect(page.rows.map((row) => row.workvmId)).toEqual(['wvm-0a1b2c3d']);
    expect(t.client.of(`${path}/workvms`)[0]!.target).toBe(`/v1/tasks/${TASK}/consumption/workvms?before=c1&limit=100`);
    workvms = [{ workvm_id: 1 }];
    await expect(loadConsumptionWorkvms(t.context, TASK, null)).rejects.toEqual(new HubError('unavailable', 200));
  });
});

describe('the figures of a task list', () => {
  const figures = { tokens: 9, value: 8, core_time: 7, memory_peak: 6, runtime: 5, equivalent: 10 };

  it('reads the six figures of a row or none', () => {
    expect(rowFigures(figures)).toEqual(figures);
    // a CPU or memory never measured is null (never 0); no other figure may be
    const unmeasured = { ...figures, core_time: null, memory_peak: null };
    expect(rowFigures(unmeasured)).toEqual(unmeasured);
    expect(figureOf({ consumption: unmeasured } as unknown as TaskRow, 'core_time')).toBe(-1);
    for (const value of [
      null,
      'x',
      { ...figures, runtime: -1 },
      { ...figures, tokens: 1.5 },
      { tokens: 1 },
      { ...figures, tokens: null },
    ])
      expect(rowFigures(value)).toBeNull();
  });

  it('orders by a figure, the largest first, a row without figures last', async () => {
    const t = await taskWorld();
    const row = (id: string, consumption?: unknown) => ({ ...taskRow(t, { task_id: id }), consumption }) as TaskRow;
    const [a, b, c] = [row('a', { ...figures, tokens: 1 }), row('b', figures), row('c')];
    expect([figureOf(a, 'tokens'), figureOf(c, 'tokens'), figureOf(row('d', { tokens: 'x' }), 'tokens')]).toEqual([
      1, -1, -1,
    ]);
    expect([comesAfter('tokens', a, b), comesAfter('tokens', b, a), comesAfter('tokens', c, a)]).toEqual([
      true,
      false,
      true,
    ]);
    expect(comesAfter('tokens', row('x', figures), row('y', figures))).toBe(true);
    expect(orderOf(filterKey({ order: 'core_time' }))).toBe('core_time');
    expect(orderOf(filterKey({ order: 'cheapest' }))).toBe('activity');
    // a live frame never carries the figures: the row keeps those of the list and its place
    const key = filterKey({ order: 'tokens' });
    listPage(t.store, { wg: t.wg, state: key, rows: [b, a], nextBefore: null, first: true });
    const { consumption: _gone, ...frame } = { ...a, last_activity_at: '2026-11-21T13:00:00.000Z' };
    putTasks(t.store, [frame as TaskRow]);
    expect(t.store.getState().tasks.tasks.a!.consumption).toEqual(a.consumption);
    expect(taskList(t.store.getState().tasks, t.wg, key).ids).toEqual(['b', 'a']);
    // a stale row without figures changes nothing
    const { consumption: _figures, ...bare } = b;
    putTasks(t.store, [{ ...bare, last_activity_at: '2000-01-01T00:00:00.000Z' }]);
    expect(t.store.getState().tasks.tasks.b).toBe(b);
    // a frame overtook the page: the stored row is newer, but the page's figures are the hub's order and count
    putTasks(t.store, [{ ...c, last_activity_at: '2026-11-21T14:00:00.000Z' }]);
    const late = { ...c, consumption: { ...figures, tokens: 50 } } as TaskRow;
    listPage(t.store, { wg: t.wg, state: key, rows: [late, b, a], nextBefore: null, first: true });
    const stored = t.store.getState().tasks.tasks.c!;
    expect([stored.consumption, stored.last_activity_at]).toEqual([late.consumption, '2026-11-21T14:00:00.000Z']);
    expect(taskList(t.store.getState().tasks, t.wg, key).ids).toEqual(['c', 'b', 'a']);
  });
});

const STORED_JOB = {
  workvm_id: 'wvm-0a1b2c3d',
  job_id: 'j-000000000001',
  kind: 'exec',
  command: 'npm',
  state: 'exited',
  exit_code: 0,
  started_at: '2026-11-21T11:00:00.000Z',
  ended_at: '2026-11-21T11:00:05.000Z',
  duration_ms: 5000,
  output_bytes: 0,
};

describe('the runtime of the Macs', () => {
  const now = Date.parse('2026-11-21T12:00:00.000Z');
  const mac = (id: string, overrides: Partial<MacState> = {}): MacState => ({
    mac_id: id,
    state: 'assigned',
    scope: 'task',
    purpose: 'Build',
    box: 'mini-01',
    model: null,
    chip: null,
    position: null,
    reason: null,
    until: null,
    started_at: '2026-11-21T11:58:00.000Z',
    ended_at: null,
    runtime_ms: 0,
    ...overrides,
  });

  it('sums the Macs: a release stays, a wait costs nothing', () => {
    const released = mac('mac-0000000a', { state: 'released', runtime_ms: 30_000 });
    expect(macRuntime([released, mac('mac-0000000a'), mac('mac-0000000b')], now)).toEqual({
      ms: 150_000,
      vms: 2,
      running: true,
    });
    expect(macRuntime([mac('mac-0000000c', { state: 'waiting' })], now)).toEqual({ ms: 0, vms: 1, running: false });
  });

  it('reads the verified states, test runs and stored jobs of the task from its scope', async () => {
    const t = await taskWorld();
    const elsewhere = verified(t, 'mac.state', mac('mac-0000000b'), { seq: 5 });
    putEvents(t.store, t.wg, [
      verified(t, 'test.run', { run_id: 'x' }, { seq: 2 }),
      verified(t, 'mac.state', mac('mac-0000000a'), { seq: 3 }),
      verified(t, 'mac.state', { mac_id: 'x' }, { seq: 4 }),
      { ...elsewhere, header: { ...elsewhere.header!, task: 'other' } },
      verified(t, 'task.meta', { title: 'x' }, { seq: 6 }),
      verified(t, 'workvm.run', { job_id: 'x' }, { seq: 7 }),
      verified(t, 'workvm.run', STORED_JOB, { seq: 8 }),
      { ...verified(t, 'workvm.run', null, { seq: 9 }), status: 'locked' },
      { ...verified(t, 'workvm.run', null, { seq: 10 }), status: 'unverifiable', header: null },
      { ...verified(t, 'workvm.run', null, { seq: 11 }), status: 'pending', header: null },
      { ...verified(t, 'test.run', null, { seq: 12 }), status: 'locked' },
    ]);
    const select = selectMachineStates(t.wg, TASK);
    const states = select(t.store.getState());
    expect(select(t.store.getState())).toBe(states);
    expect(macRuntime(states.macs, now)).toEqual({ ms: 120_000, vms: 1, running: true });
    expect(states.testRuns).toEqual([]);
    expect(states.jobs.map((job) => job.body.job_id)).toEqual(['j-000000000001']);
    // the malformed, the locked and the unverifiable job; one still being read is not counted yet
    expect(states.jobsUnread).toBe(3);
  });
});
