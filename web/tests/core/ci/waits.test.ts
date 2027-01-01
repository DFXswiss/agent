// The checks of a task that wait for a device (`core/ci/waits.ts`, contracts/changes/CI-WAITS.md): the read, answers of
// an older hub and out of form, the entries of one reason, the devices by reason, and the frame `ci_waits`.
import { describe, expect, it } from 'vitest';
import waitingAnswer from '../../../../contracts/fixtures/api/task-ci-runs.response/valid/waiting.json';
import unknownReason from '../../../../contracts/fixtures/api/task-ci-runs.response/invalid/unknown-reason.json';
import { byReason, type CiWait, readCiWaits, waitGroups } from '../../../src/core/ci/waits';
import { applyFrame } from '../../../src/core/net/frames';
import { HubError } from '../../../src/core/net/signedFetch';
import { createStore } from '../../../src/core/store';
import { taskWorld } from '../tasks/world';

const TASK = '0190f000-0000-7000-8000-000000000001';
const ROUTE = `GET /v1/tasks/${TASK}/ci-runs`;
const [lint, unit] = waitingAnswer.waiting as unknown as readonly [CiWait, CiWait];
const NEXT = waitingAnswer.waiting_next_before;

describe('readCiWaits', () => {
  it('reads the list with the smallest page of the runs', async () => {
    const t = await taskWorld();
    t.client.on(ROUTE, () => waitingAnswer);
    const page = { rows: [lint, unit], nextBefore: NEXT, truncated: false };
    expect(await readCiWaits(t.context, TASK, null, null)).toEqual(page);
    expect(await readCiWaits(t.context, TASK, lint.run, NEXT)).toEqual(page);
    const smallest = `/v1/tasks/${TASK}/ci-runs?limit=1&events=1`;
    expect(t.client.of(ROUTE).map((call) => call.target)).toEqual([
      smallest,
      `${smallest}&waiting_run=${lint.run}&waiting_before=${NEXT}`,
    ]);
  });

  it('knows no waiting check of a hub before it, which refuses the run', async () => {
    const t = await taskWorld();
    const none = { rows: [], nextBefore: null, truncated: false };
    t.client.on(ROUTE, () => ({ runs: [], next_before: null, total: 0 }));
    expect(await readCiWaits(t.context, TASK, null, null)).toEqual(none);
    t.client.on(ROUTE, () => {
      throw new HubError('request_invalid', 400);
    });
    expect(await readCiWaits(t.context, TASK, lint.run, null)).toEqual(none);
    // a refused cursor, or a refusal without either, is a failure
    await expect(readCiWaits(t.context, TASK, lint.run, NEXT)).rejects.toMatchObject({ code: 'request_invalid' });
    await expect(readCiWaits(t.context, TASK, null, null)).rejects.toMatchObject({ code: 'request_invalid' });
    t.client.on(ROUTE, () => {
      throw new HubError('unavailable', 503);
    });
    await expect(readCiWaits(t.context, TASK, lint.run, null)).rejects.toMatchObject({ code: 'unavailable' });
  });

  it('refuses an answer out of form', async () => {
    const t = await taskWorld();
    for (const bad of [
      null,
      unknownReason,
      { waiting: 'none' },
      { waiting: [{ ...lint, devices: 'none' }] },
      { waiting: [{ ...lint, more: 1 }] },
      { waiting: [], waiting_next_before: 'next' },
    ]) {
      t.client.on(ROUTE, () => bad);
      await expect(readCiWaits(t.context, TASK, null, null)).rejects.toMatchObject({ code: 'unavailable' });
    }
  });
});

describe('the entries', () => {
  it('put the checks of one run with the same reason together, in the order of the queue', () => {
    const other = { ...lint, run: '01930045-0000-7000-8000-000000000045' };
    const groups = waitGroups([lint, unit, { ...lint, check: 'types' }, other]);
    expect(groups.map(({ first, checks }) => [first.run, checks.map(({ check }) => check)])).toEqual([
      [lint.run, ['lint', 'types']],
      [lint.run, ['unit']],
      [other.run, ['lint']],
    ]);
    expect(new Set(groups.map(({ id }) => id)).size).toBe(3);
  });

  it('keep a check apart that waits since another time', () => {
    const later = { ...lint, check: 'types', asked_at: '2026-12-31T11:59:00.000Z' };
    expect(waitGroups([lint, later]).map(({ first }) => first.asked_at)).toEqual([lint.asked_at, later.asked_at]);
  });

  it('name the devices by reason, in the order the hub checks the points', () => {
    const [memory, paused] = lint.devices;
    expect(byReason([memory!, paused!, { ...memory!, device_id: 'third' }])).toEqual([
      ['paused', [paused!.device_id]],
      ['memory', [memory!.device_id, 'third']],
    ]);
    expect(byReason([])).toEqual([]);
  });
});

describe('the frame ci_waits', () => {
  it('is counted per task, and one out of form is ignored', () => {
    const store = createStore();
    expect(store.getState().ciWaits).toEqual({ changes: {} });
    applyFrame(store, 'ci_waits', { org_id: 'o', wg_id: 'w', task_id: 'a' }, 0);
    applyFrame(store, 'ci_waits', { org_id: 'o', wg_id: 'w', task_id: 'a' }, 0);
    applyFrame(store, 'ci_waits', { org_id: 'o', wg_id: 'w', task_id: 'b' }, 0);
    applyFrame(store, 'ci_waits', { org_id: 'o', wg_id: 'w' }, 0);
    applyFrame(store, 'ci_waits', null, 0);
    expect(store.getState().ciWaits).toEqual({ changes: { a: 2, b: 1 } });
  });
});
