// The to-dos of origin `order` of a new task (`core/tasks/orderTodos.ts`, hub DFXswiss/agent#2402): the limits of the
// list, each text sealed in the browser as the `task.todo` of the new task under a new UUIDv7 `ref`, the request
// without the list exactly as before, and the sealed texts read into the store with the positions of the answer.
import { describe, expect, it } from 'vitest';
import { b64uDecode } from '../../../src/core/encoding/b64u';
import { fromUtf8 } from '../../../src/core/encoding/bytes';
import { isUuid7 } from '../../../src/core/encoding/ids';
import { openEvent } from '../../../src/core/crypto/event';
import { epochKey, WG } from '../../../src/core/log/state';
import { TODO_MAX } from '../../../src/core/records/sealed';
import { MAX_ORDER_TODOS, orderTodosProblem, sameTodos, withOrderTodos } from '../../../src/core/tasks/orderTodos';
import { todoMeta } from '../../../src/core/tasks/handling';
import { prepareTask, sendTask } from '../../../src/core/tasks/send';
import { prepareCapture, sendCapture } from '../../../src/core/tasks/tickets';
import { taskRow, type TaskWorld, taskWorld } from './world';

type Sealed = { header: Record<string, unknown> };

async function rejects(promise: Promise<unknown>): Promise<string> {
  try {
    await promise;
  } catch (error) {
    return (error as { code?: string }).code ?? 'other';
  }
  return 'resolved';
}

/**
 * Records each reading of own events into the store with the store's generation at its start and its positions, and
 * signs out (the store is reset) during the first one, as a sign-out while the reader enters the events does.
 */
function signOutWhileReading(t: TaskWorld): { generation: number; seqs: number[] }[] {
  const reads: { generation: number; seqs: number[] }[] = [];
  t.context.ingest.mockImplementation(async (_org: string, _scope: string, items: readonly { scope_seq: number }[]) => {
    reads.push({ generation: t.store.generation, seqs: items.map((item) => item.scope_seq) });
    if (reads.length === 1) t.store.reset();
  });
  return reads;
}

describe('the list of an order', () => {
  it('takes 1 to 20 texts of 1 to 300 characters', () => {
    expect(MAX_ORDER_TODOS).toBe(20);
    expect(orderTodosProblem([])).toBeNull();
    expect(orderTodosProblem(Array.from({ length: 20 }, (_, index) => `To-do ${index}`))).toBeNull();
    expect(orderTodosProblem(Array.from({ length: 21 }, (_, index) => `To-do ${index}`))).toBe('too_many');
    expect(orderTodosProblem(['Fine', '  '])).toBe('empty');
    expect(orderTodosProblem(['x'.repeat(TODO_MAX)])).toBeNull();
    expect(orderTodosProblem(['x'.repeat(TODO_MAX + 1)])).toBe('too_long');
    expect(sameTodos(['a', 'b'], ['a', 'b'])).toBe(true);
    expect(sameTodos(['a', 'b'], ['b', 'a'])).toBe(false);
    expect(sameTodos([], ['a'])).toBe(false);
  });

  it('leaves the request as it is without a list', async () => {
    const t = await taskWorld();
    const prepared = await prepareTask(t.context, { org: t.org, wg: t.wg, prompt: 'Build it' });
    const same = await withOrderTodos(t.context, prepared, []);
    expect(same).toBe(prepared);
    expect(same.body).not.toHaveProperty('todos');
  });

  it("seals each text as the task's task.todo under a new UUIDv7 ref, in the order of the list", async () => {
    const t = await taskWorld();
    const prepared = await prepareTask(t.context, { org: t.org, wg: t.wg, prompt: 'Build it' });
    const ordered = await withOrderTodos(t.context, prepared, ['  Write the tests  ', 'Update the docs']);
    // the task and its events are the ones prepared: the list only adds `todos`
    expect(ordered.taskId).toBe(prepared.taskId);
    expect(ordered.body.events).toBe(prepared.body.events);
    const todos = ordered.body.todos as Sealed[];
    expect(todos).toHaveLength(2);
    const key = t.world.held.get(t.me.id)!.get(epochKey(WG, t.wg, 1))!;
    const sig = b64uDecode(t.me.identity.public().sig);
    const refs = todos.map((todo) => todo.header.ref);
    for (const todo of todos) {
      expect(todo.header).toMatchObject({
        kind: 'task.todo',
        task: prepared.taskId,
        wg: t.wg,
        scope_id: t.wg,
        author: t.me.id,
        session: '',
      });
      expect(isUuid7(todo.header.ref)).toBe(true);
      expect(isUuid7(todo.header.id)).toBe(true);
    }
    expect(new Set(refs).size).toBe(2);
    // the texts are sealed: only the key of the workgroup opens them, without their surrounding whitespace
    const texts = await Promise.all(todos.map(async (todo) => JSON.parse(fromUtf8(await openEvent(key, todo, sig)))));
    expect(texts).toEqual([{ text: 'Write the tests' }, { text: 'Update the docs' }]);
    expect(JSON.stringify(ordered.body)).not.toContain('Write the tests');
  });

  it('refuses a list out of its limits before it seals anything', async () => {
    const t = await taskWorld();
    const prepared = await prepareTask(t.context, { org: t.org, wg: t.wg, prompt: 'Build it' });
    const many = Array.from({ length: MAX_ORDER_TODOS + 1 }, (_, index) => `To-do ${index}`);
    expect(await rejects(withOrderTodos(t.context, prepared, many))).toBe('request_invalid');
    expect(await rejects(withOrderTodos(t.context, prepared, ['Fine', ' ']))).toBe('request_invalid');
    expect(await rejects(withOrderTodos(t.context, prepared, ['x'.repeat(TODO_MAX + 1)]))).toBe('request_invalid');
  });

  it('sends the list with an agent start and reads the texts with the positions of the answer', async () => {
    const t = await taskWorld();
    const prepared = await withOrderTodos(
      t.context,
      await prepareTask(t.context, { org: t.org, wg: t.wg, prompt: 'Build it' }),
      ['Write the tests'],
    );
    t.client.on(`GET /v1/workgroups/${t.wg}`, () => ({ devices: [{}] }));
    t.client.on('POST /v1/tasks', () => ({
      task: taskRow(t, { task_id: prepared.taskId }),
      session: { session_id: 's1', state: 'requested', device_id: 'd', estimate_ms: 2500 },
      events: [
        { id: 'a', scope_id: t.wg, scope_seq: 4, replayed: false },
        { id: 'b', scope_id: t.wg, scope_seq: 5, replayed: false },
      ],
      todos: [{ id: 'c', scope_id: t.wg, scope_seq: 6, replayed: false }],
    }));
    await sendTask(t.context, prepared);
    expect(t.client.of('POST /v1/tasks')[0]!.body).toEqual(prepared.body);
    expect(t.ingested.flatMap((call) => call.items)).toEqual([
      { scope_seq: 4, received_at: null, event: prepared.body.events[0] },
      { scope_seq: 5, received_at: null, event: prepared.body.events[1] },
      { scope_seq: 6, received_at: null, event: prepared.body.todos![0] },
    ]);
  });

  it('adds no to-do text of the session to the store a sign-out reset during the reading of an agent start', async () => {
    const t = await taskWorld();
    const prepared = await withOrderTodos(
      t.context,
      await prepareTask(t.context, { org: t.org, wg: t.wg, prompt: 'Build it' }),
      ['Write the tests'],
    );
    t.client.on(`GET /v1/workgroups/${t.wg}`, () => ({ devices: [{}] }));
    t.client.on('POST /v1/tasks', () => ({
      task: taskRow(t, { task_id: prepared.taskId }),
      session: { session_id: 's1', state: 'requested', device_id: 'd', estimate_ms: 2500 },
      events: [
        { id: 'a', scope_id: t.wg, scope_seq: 4, replayed: false },
        { id: 'b', scope_id: t.wg, scope_seq: 5, replayed: false },
      ],
      todos: [{ id: 'c', scope_id: t.wg, scope_seq: 6, replayed: false }],
    }));
    const before = t.store.generation;
    const reads = signOutWhileReading(t);
    await sendTask(t.context, prepared);
    // one reading, under the session that sent the task: nothing reaches the store of the next sign-in
    expect(reads).toEqual([{ generation: before, seqs: [4, 5, 6] }]);
    expect(t.store.generation).toBe(before + 1);
  });

  it('adds no to-do text of the session to the store a sign-out reset during the reading of a capture', async () => {
    const t = await taskWorld();
    const prepared = await withOrderTodos(
      t.context,
      await prepareCapture(t.context, { org: t.org, wg: t.wg, meta: todoMeta('Review it'), handling: 'todo' }),
      ['Read the invoices'],
    );
    t.client.on('POST /v1/tasks', () => ({
      task: taskRow(t, { task_id: prepared.taskId, main_session_id: null }),
      session: null,
      events: [{ id: 'a', scope_id: t.wg, scope_seq: 7, replayed: false }],
      todos: [{ id: 'b', scope_id: t.wg, scope_seq: 8, replayed: false }],
    }));
    const before = t.store.generation;
    const reads = signOutWhileReading(t);
    await sendCapture(t.context, prepared);
    expect(reads).toEqual([{ generation: before, seqs: [7, 8] }]);
    expect(t.store.generation).toBe(before + 1);
  });

  it('sends the list with a captured task and reads the texts with the positions of the answer', async () => {
    const t = await taskWorld();
    const prepared = await withOrderTodos(
      t.context,
      await prepareCapture(t.context, { org: t.org, wg: t.wg, meta: todoMeta('Review it'), handling: 'todo' }),
      ['Read the invoices', 'Mark the open ones'],
    );
    t.client.on('POST /v1/tasks', () => ({
      task: taskRow(t, { task_id: prepared.taskId, main_session_id: null }),
      session: null,
      events: [{ id: 'a', scope_id: t.wg, scope_seq: 7, replayed: false }],
      todos: [
        { id: 'b', scope_id: t.wg, scope_seq: 8, replayed: false },
        { id: 'c', scope_id: t.wg, scope_seq: 9, replayed: false },
      ],
    }));
    await sendCapture(t.context, prepared);
    expect(t.client.of('POST /v1/tasks')[0]!.body).toMatchObject({ handling: 'todo', todos: prepared.body.todos });
    expect(t.ingested.flatMap((call) => call.items.map((item) => item.scope_seq))).toEqual([7, 8, 9]);
  });
});
