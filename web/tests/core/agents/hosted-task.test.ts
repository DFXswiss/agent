// U-WEB-ui (ADR-320, ADR-763; owner's order of 2026-12-16): the shell tells the hosted orchestrator's task by the
// built-in profile the hub gives only to it, so an old link to it below the private org opens `/orchestrator`.
import { describe, expect, it } from 'vitest';
import { HOSTED_PATH, HOSTED_PROFILE, hostedTask, ownTaskTarget, shownOf } from '../../../src/core/agents/hosted-task';
import { setLoad } from '../../../src/core/store/slices/chat';
import { putTasks, type TaskRow } from '../../../src/core/store/slices/tasks';
import { taskRow, taskWorld } from '../tasks/world';

const TASK = '0190f000-0000-7000-8000-000000000001';

describe('ownTaskTarget', () => {
  const org = 'o 1';
  const own = `/o/o%201/t/${TASK}`;
  it("leads a link to the orchestrator's own task to the page's address, with its search and fragment", () => {
    expect(ownTaskTarget(`${own}?tab=operations&op=x#top`, org, TASK)).toBe('/orchestrator?tab=operations&op=x#top');
    expect(ownTaskTarget(own, org, TASK)).toBe('/orchestrator');
  });

  it('leaves every other link alone', () => {
    expect(ownTaskTarget(`${own}/pulls`, org, TASK)).toBeNull();
    expect(ownTaskTarget(`/o/o%201/t/other`, org, TASK)).toBeNull();
    expect(ownTaskTarget(`/o/o%201/s/session`, org, TASK)).toBeNull();
    expect(ownTaskTarget(`https://elsewhere.example${own}`, org, TASK)).toBeNull();
    expect(ownTaskTarget('http://[', org, TASK)).toBeNull();
  });
});

describe('shownOf', () => {
  it('names the org of the navigation state of a redirect, else null', () => {
    expect(shownOf({ shown: 'o1' })).toBe('o1');
    for (const state of [null, undefined, 'o1', {}, { shown: '' }, { shown: 7 }]) expect(shownOf(state)).toBeNull();
  });
});

describe('hostedTask', () => {
  it('is yes for the task of the profile `orchestrator`, no for any other task, unknown while it loads', async () => {
    const t = await taskWorld();
    expect(HOSTED_PATH).toBe('/orchestrator');
    // nothing known yet, then loading: unknown
    expect(hostedTask(t.store.getState(), TASK)).toBe('unknown');
    setLoad(t.store, TASK, 'loading');
    expect(hostedTask(t.store.getState(), TASK)).toBe('unknown');
    // a load that failed: the task page shows the failure in its org
    setLoad(t.store, TASK, 'error', 'not_found');
    expect(hostedTask(t.store.getState(), TASK)).toBe('no');
    // a row without a profile, with another profile, with a malformed one: no
    putTasks(t.store, [taskRow(t) as TaskRow]);
    expect(hostedTask(t.store.getState(), TASK)).toBe('no');
    for (const profile of [{ name: 'task_orchestrator', operations: [], reads: 'all' }, 'orchestrator', null]) {
      putTasks(t.store, [taskRow(t, { agent_profile: profile, state_at: new Date().toISOString() }) as TaskRow]);
      expect(hostedTask(t.store.getState(), TASK)).toBe('no');
    }
    // the hosted orchestrator's built-in profile
    putTasks(t.store, [
      taskRow(t, {
        agent_profile: { name: HOSTED_PROFILE, operations: [], reads: 'all' },
        state_at: '2026-12-16T12:00:00.000Z',
        last_activity_at: '2026-12-16T12:00:00.000Z',
      }) as TaskRow,
    ]);
    expect(hostedTask(t.store.getState(), TASK)).toBe('yes');
  });
});
