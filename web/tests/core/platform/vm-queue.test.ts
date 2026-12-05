// U-WEB-core-vm-queue (VM-QUEUE): the hub's queue of a device is read strictly - anything of another shape is "not
// available", never an empty queue - and grouped per kind with the number waiting, the enqueue range and the longest
// wait, entries newest first.
import { describe, expect, it } from 'vitest';
import { parseQueue, QUEUE_REASONS, queueGroups } from '../../../src/core/platform/vm-queue';
import { queueFixture, QUEUE_NOW, TASK_A, TASK_B } from './vm-queue-fixtures';

describe('parseQueue', () => {
  it('reads the queue of the hub', () => {
    const parsed = parseQueue(queueFixture());
    expect(parsed?.counts).toEqual({ work: 2, session: 1, ci: 0 });
    expect(parsed?.entries.map((entry) => entry.task_id)).toEqual([TASK_A, TASK_B, null]);
  });

  it('reads an empty queue as empty', () => {
    expect(parseQueue(queueFixture({ counts: { work: 0, session: 0, ci: 0 }, entries: [] }))?.entries).toEqual([]);
  });

  it.each([
    ['absent', undefined],
    ['null', null],
    ['an array', []],
    ['no time', { ...queueFixture(), ts: 'yesterday' }],
    ['no stale flag', { ...queueFixture(), stale: 'no' }],
    ['no counts', { ...queueFixture(), counts: null }],
    ['no entries', { ...queueFixture(), entries: {} }],
    ['a count missing', queueFixture({ counts: { work: 1, session: 0 } })],
    ['a negative count', queueFixture({ counts: { work: -1, session: 0, ci: 0 } })],
  ])('refuses %s', (_name, value) => {
    expect(parseQueue(value)).toBeNull();
  });

  it.each([
    ['not an object', 'x'],
    ['an unknown kind', { kind: 'pool' }],
    ['a task that is no text', { task_id: 7 }],
    ['a fractional size', { memory_mib: 1.5 }],
    ['no time', { since: 'soon' }],
    ['zero vCPUs', { cpus: 0 }],
    ['a reason of its own', { reason: 'slot' }],
    ['no hold flag', { hold: 'yes' }],
  ])('refuses an entry with %s', (_name, change) => {
    const base = queueFixture();
    const [first, ...rest] = base.entries as Record<string, unknown>[];
    const entry = typeof change === 'string' ? change : { ...first, ...change };
    expect(parseQueue({ ...base, entries: [entry, ...rest] })).toBeNull();
  });

  it('knows the reasons of the admission and nothing else', () => {
    expect(QUEUE_REASONS).toEqual(['cpu', 'memory', 'disk', 'macos', 'turn']);
  });
});

describe('queueGroups', () => {
  it('groups per kind with count, range and longest wait, entries newest first', () => {
    const queue = parseQueue(queueFixture());
    expect(queue).not.toBeNull();
    const groups = queueGroups(queue!, QUEUE_NOW);
    expect(groups.map((group) => [group.kind, group.waiting])).toEqual([
      ['work', 2],
      ['session', 1],
    ]);
    const work = groups[0]!;
    const session = groups[1]!;
    expect(work.entries.map((entry) => entry.task_id)).toEqual([null, TASK_A]);
    expect(work.from).toBe(Date.parse('2026-12-02T11:50:00.000Z'));
    expect(work.to).toBe(Date.parse('2026-12-02T11:58:00.000Z'));
    expect(work.longestS).toBe(600);
    expect(session.entries.map((entry) => entry.task_id)).toEqual([TASK_B]);
  });

  it('keeps a kind whose entries were cut by the hub, without a range', () => {
    const queue = parseQueue(queueFixture({ counts: { work: 0, session: 0, ci: 3 }, entries: [] }));
    expect(queueGroups(queue!, QUEUE_NOW)).toEqual([
      { kind: 'ci', waiting: 3, entries: [], from: null, to: null, longestS: null },
    ]);
  });

  it('never counts a wait below zero', () => {
    const queue = parseQueue(queueFixture());
    expect(queueGroups(queue!, Date.parse('2026-12-02T11:00:00.000Z'))[0]!.longestS).toBe(0);
  });
});
