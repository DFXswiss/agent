// U-WEB-core-session-moves (ADR-631 section 9): the newest move of a task off a device that was short of room, from the
// audit rows `task.moved`; rows of another action or with a detail outside the contract are left out.
import { describe, expect, it } from 'vitest';
import { loadTaskMove, MOVE_ACTION, movedHere, previousMain, taskMove } from '../../../src/core/sessions/moves';
import type { SessionEntry } from '../../../src/core/store/slices/tasks';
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

  it('finds the main session right before the current one', () => {
    const entry = (id: string, created: string, fields: Record<string, unknown> = {}) =>
      ({
        row: { session_id: id, task_id: TASK, created_at: created, ...fields },
        transitions: [],
        estimatedAt: null,
      }) as unknown as SessionEntry;
    const sessions = {
      a: entry('a', '2026-12-04T16:00:00.000Z'),
      c: entry('c', '2026-12-04T16:30:00.000Z'),
      b: entry('b', '2026-12-04T16:10:00.000Z'),
      child: entry('child', '2026-12-04T16:20:00.000Z', { parent_session_id: 'b', depth: 1 }),
      other: entry('other', '2026-12-04T16:25:00.000Z', { task_id: 'another task' }),
    };
    expect(previousMain(sessions, TASK, 'c')).toBe('b');
    expect(previousMain(sessions, TASK, 'b')).toBe('a');
    expect(previousMain(sessions, TASK, 'a')).toBeNull();
    expect(previousMain(sessions, TASK, 'unknown')).toBeNull();
    expect(previousMain(sessions, TASK, null)).toBeNull();
  });

  it('belongs to the current main session, the one before it on the target or the one it continues after a cut', () => {
    const move = taskMove(moveRow(1))!;
    expect(movedHere(move, SESSION, null, null, FROM)).toBe(true);
    expect(movedHere(move, 'next', SESSION, null, TO)).toBe(true);
    // a follow-up the scheduler placed elsewhere - back on the source device, or on a third one, or not yet placed
    expect(movedHere(move, 'next', SESSION, null, FROM)).toBe(false);
    expect(movedHere(move, 'next', SESSION, null, '0190f000-0000-7000-8000-0000000000d3')).toBe(false);
    expect(movedHere(move, 'next', SESSION, null, null)).toBe(false);
    expect(movedHere(move, 'next', null, SESSION, null)).toBe(true);
    expect(movedHere(move, 'later', 'next', null, TO)).toBe(false);
    expect(movedHere(move, null, SESSION, SESSION, TO)).toBe(false);
    expect(movedHere({ ...move, sessionId: null }, SESSION, null, null, TO)).toBe(false);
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

  it('reads on after a page without a move that names a next one, up to the end', async () => {
    const t = await credWorld();
    const path = `GET /v1/orgs/${t.org}/audit`;
    let last: Record<string, unknown> = { rows: [moveRow(1, { cut: true })], next_before: 'c3' };
    t.client.on(path, (_body, target) => {
      const before = new URL(target, 'https://hub.test').searchParams.get('before');
      if (before === null) return { rows: [], next_before: 'c1' };
      return before === 'c1' ? { rows: [moveRow(2, { reason: 'later' })], next_before: 'c2' } : last;
    });
    expect(await loadTaskMove(t.context, t.org, TASK)).toMatchObject({ cut: true });
    expect(t.client.of(path)).toHaveLength(3);
    last = { rows: [], next_before: null };
    expect(await loadTaskMove(t.context, t.org, TASK)).toBeNull();
    // a hub that names a page twice ends the read as a failure, never as "no move"
    last = { rows: [], next_before: 'c1' };
    await expect(loadTaskMove(t.context, t.org, TASK)).rejects.toThrow('unavailable');
  });
});
