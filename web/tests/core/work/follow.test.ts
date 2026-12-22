// U-WEB-work-follow (ADR-906 section 2; inventory V39): the follow of a moved task's sub-tasks as the hub answers it,
// and every answer that is not in its form refused as no answer of the hub.
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import type { TasksContext } from '../../../src/core/tasks/pull';
import { readFollow } from '../../../src/core/work/follow';

const TASK = '0190f000-0000-7000-8000-0000000000f1';

const context = (body: unknown, asked: string[] = []): TasksContext =>
  ({
    client: {
      request: async (method: string, target: string) => {
        asked.push(`${method} ${target}`);
        return body;
      },
    },
  }) as unknown as TasksContext;

const follow = (fields: Record<string, unknown> = {}) => ({
  state: 'running',
  topic_id: null,
  requested_at: '2026-12-22T12:00:00.000Z',
  finished_at: null,
  attempts: 0,
  reason: null,
  subtasks: 2,
  pending: 1,
  ...fields,
});

describe('readFollow', () => {
  it('answers the follow of a task, or null when its sub-tasks never followed it', async () => {
    const asked: string[] = [];
    expect(await readFollow(context({ task_id: TASK, follow: follow() }, asked), TASK)).toEqual({
      state: 'running',
      reason: null,
      subtasks: 2,
      pending: 1,
    });
    expect(asked).toEqual([`GET /v1/tasks/${TASK}/follow`]);
    expect(await readFollow(context({ task_id: TASK, follow: null }), TASK)).toBeNull();
    expect(
      await readFollow(
        context({ task_id: TASK, follow: follow({ state: 'failed', reason: 'keys_exhausted', pending: 2 }) }),
        TASK,
      ),
    ).toEqual({ state: 'failed', reason: 'keys_exhausted', subtasks: 2, pending: 2 });
  });

  it.each([
    ['no object', null],
    ['another task', { task_id: 'other', follow: null }],
    ['no follow', { task_id: TASK }],
    ['a follow that is no object', { task_id: TASK, follow: 'running' }],
    ['an unknown state', { task_id: TASK, follow: follow({ state: 'paused' }) }],
    ['an unknown reason', { task_id: TASK, follow: follow({ state: 'failed', reason: 'deadlock' }) }],
    ['a failed follow without its reason', { task_id: TASK, follow: follow({ state: 'failed' }) }],
    ['a reason of a running one', { task_id: TASK, follow: follow({ reason: 'keys_exhausted' }) }],
    ['a negative count', { task_id: TASK, follow: follow({ subtasks: -1 }) }],
    ['a count that is no integer', { task_id: TASK, follow: follow({ pending: 1.5 }) }],
  ])('refuses %s as no answer of the hub', async (_name, body) => {
    await expect(readFollow(context(body), TASK)).rejects.toEqual(new HubError('unavailable', 200));
  });
});
