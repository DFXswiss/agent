// U-WEB-work-reader (ADR-906 sections 11 and 13, "the per-reader object"; WM-06): the shared read of `task_reader` -
// taken from the list and the task answers, kept per task, made stale by a frame of the task or of a child, shown as
// loading while stale or unread and read again through the client's one throttle.
import { afterEach, describe, expect, it, vi } from 'vitest';
import { applyFrame } from '../../../src/core/net/frames';
import { createStore } from '../../../src/core/store';
import { frames, isTaskChildren, isTaskReader, putReaders, staleReaders } from '../../../src/core/store/slices/readers';
import { loadTasks } from '../../../src/core/tasks/list';
import { loadTask } from '../../../src/core/tasks/send';
import {
  listReaders,
  putListReaders,
  putTaskReader,
  selectReader,
  selectReaderStale,
  taskReader,
} from '../../../src/core/work/reader';
import { REFRESH_MAX, refreshReaders } from '../../../src/core/work/refresh';
import { SUMMARY_MS } from '../../../src/core/attention/load';
import listFixture from '../../../../contracts/fixtures/api/workgroup-tasks.response/valid/readers.json';
import taskFixture from '../../../../contracts/fixtures/api/task-get.response/valid/reader.json';
import { taskRow, taskWorld } from '../tasks/world';

const CHILDREN = { total: 5, todo: 1, inProgress: 2, completed: 2 };
/** The time sums WM-16b adds to the per-reader object (`{original, remaining, spent}`). */
const TIME = { original: 3600, remaining: 1800, spent: 1800 };

afterEach(() => {
  vi.useRealTimers();
});

describe('the form of a task reader', () => {
  it('takes the fixtures of the contracts', () => {
    for (const reader of listFixture.readers as unknown[]) expect(isTaskReader(reader)).toBe(true);
    expect(isTaskReader(taskFixture.reader)).toBe(true);
  });

  it('takes a reader with the fields it reads in their form and keeps the fields of later packages', () => {
    expect(isTaskReader({ task_id: 't' })).toBe(true);
    expect(isTaskReader({ task_id: 't', watching: true, children: CHILDREN })).toBe(true);
    // a later package's field (WM-16b's time sums) and an unknown one: kept, never a reason to drop the reader
    expect(isTaskReader({ task_id: 't', unknown: 1 })).toBe(true);
    expect(isTaskReader({ task_id: 't', children: CHILDREN, time_children: TIME, time_total: TIME })).toBe(true);
    expect(isTaskReader({ task_id: 't', children: { ...CHILDREN, blocked: 0 } })).toBe(true);
    expect(isTaskReader({ task_id: 5 })).toBe(false);
    expect(isTaskReader({ task_id: 't', watching: 'yes' })).toBe(false);
    expect(isTaskReader({ task_id: 't', children: { ...CHILDREN, total: 6 } })).toBe(false);
    expect(isTaskReader(null)).toBe(false);
  });

  it('takes counts of children that add up, within the bound of 500', () => {
    expect(isTaskChildren(CHILDREN)).toBe(true);
    expect(isTaskChildren({ total: 0, todo: 0, inProgress: 0, completed: 0 })).toBe(true);
    expect(isTaskChildren({ total: 501, todo: 501, inProgress: 0, completed: 0 })).toBe(false);
    expect(isTaskChildren({ total: -1, todo: -1, inProgress: 0, completed: 0 })).toBe(false);
    // a later field beside the four counts is kept unread
    expect(isTaskChildren({ ...CHILDREN, done: 0 })).toBe(true);
    expect(isTaskChildren({ total: 1, todo: 1, inProgress: 0 })).toBe(false);
    expect(isTaskChildren({ total: 1.5, todo: 1.5, inProgress: 0, completed: 0 })).toBe(false);
    expect(isTaskChildren([])).toBe(false);
  });
});

describe('the readers of an answer', () => {
  it("takes the readers of the page's tasks, with the fields of later packages as they came, and leaves out any other", () => {
    const later = { task_id: 'b', later: { x: 1 }, time_total: TIME };
    const body = {
      readers: [{ task_id: 'a', children: CHILDREN }, { task_id: 'x' }, later, { task_id: 'c', watching: 'no' }],
    };
    // the reader of another task and a reader with a field this client reads out of its form are left out
    expect(listReaders(body, ['a', 'b', 'c'])).toEqual([{ task_id: 'a', children: CHILDREN }, later]);
    expect(listReaders(body, ['a', 'b', 'c'])[1]).toBe(later);
    expect(listReaders({ readers: 'no' }, ['a'])).toEqual([]);
    expect(listReaders({ tasks: [] }, ['a'])).toEqual([]);
    expect(listReaders(null, ['a'])).toEqual([]);
    expect(taskReader({ reader: { task_id: 'a' } }, 'a')).toEqual({ task_id: 'a' });
    expect(taskReader({ reader: { task_id: 'b' } }, 'a')).toBeNull();
    expect(taskReader({ reader: { task_id: 'a', x: 1 } }, 'a')).toEqual({ task_id: 'a', x: 1 });
    expect(taskReader({ reader: { task_id: 'a', children: { total: 1 } } }, 'a')).toBeNull();
    expect(taskReader({}, 'a')).toBeNull();
    expect(taskReader(7, 'a')).toBeNull();
  });

  it('stores them, and a frame of the task or of a child makes them stale until the next answer', () => {
    const store = createStore();
    expect(selectReader('a')(store.getState())).toEqual({ status: 'loading' });
    putListReaders(store, { readers: [{ task_id: 'a', children: CHILDREN }, { task_id: 'c' }] }, ['a', 'c']);
    putTaskReader(store, { reader: { task_id: 'b', watching: false } }, 'b');
    putTaskReader(store, {}, 'b');
    const ready = selectReader('a')(store.getState());
    expect(ready).toEqual({ status: 'ready', reader: { task_id: 'a', children: CHILDREN } });
    // the same object while the reader does not change
    expect(selectReader('a')(store.getState())).toBe(ready);
    // a frame of a child of `a`: its own reader and its parent's are stale
    expect(applyFrame(store, 'task', { task_id: 'c', parent_id: 'a' }, 0)).toBeGreaterThan(0);
    expect(selectReader('a')(store.getState())).toEqual({ status: 'loading' });
    expect(selectReader('c')(store.getState())).toEqual({ status: 'loading' });
    expect(selectReaderStale('a')(store.getState())).toBe(true);
    expect(selectReader('b')(store.getState()).status).toBe('ready');
    // a stale reader is stale once; a task without a stored reader is not marked
    const state = store.getState().readers;
    staleReaders(store, ['a', 'unknown']);
    expect(store.getState().readers).toBe(state);
    frames.task!(store, { task_id: 7 });
    frames.task!(store, null);
    expect(store.getState().readers).toBe(state);
    // a frame of a task without a parent makes its own reader stale only
    applyFrame(store, 'task', { task_id: 'b' }, 0);
    expect(selectReaderStale('b')(store.getState())).toBe(true);
    // the next answer is shown again
    putReaders(store, [{ task_id: 'a', children: { ...CHILDREN, completed: 3, todo: 0 } }]);
    expect(selectReaderStale('a')(store.getState())).toBe(false);
    expect(selectReader('a')(store.getState())).toMatchObject({
      status: 'ready',
      reader: { children: { completed: 3 } },
    });
    putReaders(store, []);
  });
});

describe('the reads that bring the readers', () => {
  it('stores the readers of a list page and of a task answer, and none from a hub that sends none', async () => {
    const t = await taskWorld();
    const row = taskRow(t, { task_id: 'a' });
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({
      tasks: [row],
      next_before: null,
      readers: [{ task_id: 'a', children: CHILDREN }],
    }));
    await loadTasks(t.context, t.wg, null);
    expect(selectReader('a')(t.store.getState())).toMatchObject({ status: 'ready' });
    t.client.on('GET /v1/tasks/b', () => ({
      task: taskRow(t, { task_id: 'b' }),
      sessions: [],
      reader: { task_id: 'b' },
    }));
    await loadTask(t.context, 'b');
    expect(selectReader('b')(t.store.getState())).toEqual({ status: 'ready', reader: { task_id: 'b' } });
    t.client.on('GET /v1/tasks/c', () => ({ task: taskRow(t, { task_id: 'c' }), sessions: [] }));
    await loadTask(t.context, 'c');
    expect(selectReader('c')(t.store.getState())).toEqual({ status: 'loading' });
  });
});

describe('the re-read of stale readers', () => {
  it('reads the stale and the unread readers once per window, at most REFRESH_MAX per round', async () => {
    vi.useFakeTimers();
    const t = await taskWorld();
    t.clock.now = 10_000_000;
    const answered: string[] = [];
    for (let index = 0; index < REFRESH_MAX + 2; index += 1) {
      const id = `t${index}`;
      t.client.on(`GET /v1/tasks/${id}`, () => {
        answered.push(id);
        return { task: taskRow(t, { task_id: id }), sessions: [], reader: { task_id: id } };
      });
    }
    putReaders(t.store, [{ task_id: 't0' }, { task_id: 't1' }]);
    staleReaders(t.store, ['t0']);
    const ids = Array.from({ length: REFRESH_MAX + 2 }, (_, index) => `t${index}`);
    refreshReaders(t.context, ids);
    // a second call in the window adds its tasks to the round that waits and reads nothing of its own
    refreshReaders(t.context, ['t0']);
    await vi.runAllTimersAsync();
    // t1 has an answered reader that is not stale: never read; the rest in rounds of REFRESH_MAX
    expect(answered).not.toContain('t1');
    expect(answered.slice(0, REFRESH_MAX)).toContain('t0');
    t.clock.now += SUMMARY_MS;
    await vi.runAllTimersAsync();
    expect(new Set(answered)).toEqual(new Set(ids.filter((id) => id !== 't1')));
    for (const id of ids) expect(selectReader(id)(t.store.getState()).status).toBe('ready');
  });

  it('reads a reader with fields of later packages once, not again in each window', async () => {
    vi.useFakeTimers();
    const t = await taskWorld();
    t.clock.now = 10_000_000;
    const later = { task_id: 'w', children: CHILDREN, time_children: TIME, time_total: TIME, unknown: 'x' };
    t.client.on('GET /v1/tasks/w', () => ({ task: taskRow(t, { task_id: 'w' }), sessions: [], reader: later }));
    refreshReaders(t.context, ['w']);
    await vi.runAllTimersAsync();
    // stored as it came: the part shows it, and later fields stay for the package that reads them
    expect(selectReader('w')(t.store.getState())).toEqual({ status: 'ready', reader: later });
    // the part asks again in the next two windows (each render): nothing is read again
    for (const _ of [1, 2]) {
      t.clock.now += SUMMARY_MS;
      refreshReaders(t.context, ['w']);
      await vi.runAllTimersAsync();
    }
    expect(t.client.of('GET /v1/tasks/w')).toHaveLength(1);
  });

  it('leaves a reader whose read failed as loading', async () => {
    vi.useFakeTimers();
    const t = await taskWorld();
    refreshReaders(t.context, ['gone']);
    await vi.runAllTimersAsync();
    expect(t.client.of('GET /v1/tasks/gone')).toHaveLength(1);
    expect(selectReader('gone')(t.store.getState())).toEqual({ status: 'loading' });
  });
});
