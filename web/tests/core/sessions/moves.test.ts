// U-WEB-core-session-moves (ADR-631 section 9): the newest move of a task off a device that was short of room, from the
// audit rows `task.moved`; rows of another action or with a detail outside the contract are left out.
import { describe, expect, it } from 'vitest';
import { loadTaskMove, MOVE_ACTION, taskMove } from '../../../src/core/sessions/moves';
import { SESSION, TASK } from '../credentials/switch-rows';
import { credWorld } from '../credentials/world';
import { FROM, moveRow, TO } from './move-rows';

describe('task moves', () => {
  it('reads the move of a row', () => {
    expect(taskMove(moveRow(1))).toEqual({
      sessionId: SESSION,
      fromDevice: FROM,
      toDevice: TO,
      reason: 'device_short',
      cut: false,
    });
    expect(taskMove(moveRow(1, { cut: true }))).toMatchObject({ cut: true });
    expect(taskMove({ ...moveRow(1), session_id: null })).toMatchObject({ sessionId: null });
    for (const broken of [
      moveRow(1, {}, 'session.failed'),
      moveRow(1, { from_device: null }),
      moveRow(1, { from_device: 'device-a' }),
      moveRow(1, { to_device: 7 }),
      moveRow(1, { to_device: '' }),
      moveRow(1, { reason: 'device_failed' }),
      moveRow(1, { reason: null }),
      moveRow(1, { cut: 'yes' }),
      moveRow(1, { cut: null }),
    ]) {
      expect(taskMove(broken)).toBeNull();
    }
  });

  it('loads the newest move of the task from the audit, or none', async () => {
    const t = await credWorld();
    let rows: unknown[] = [];
    t.client.on(`GET /v1/orgs/${t.org}/audit`, () => ({ rows, next_before: null }));
    expect(await loadTaskMove(t.context, t.org, TASK)).toBeNull();
    const target = new URL(t.client.of(`GET /v1/orgs/${t.org}/audit`)[0]!.target, 'https://hub.test');
    expect(target.searchParams.get('action')).toBe(MOVE_ACTION);
    expect(target.searchParams.get('task')).toBe(TASK);
    rows = [moveRow(3, { reason: 'later' }), moveRow(2, { cut: true }), moveRow(1)];
    expect(await loadTaskMove(t.context, t.org, TASK)).toMatchObject({ cut: true });
  });
});
