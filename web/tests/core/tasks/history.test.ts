// ADR-455 section 1 (task history): the changes of an entry of `GET /v1/tasks/{task}/history` - an audit row with the
// values before it, a sealed `task.meta` / `task.fields` event with the one before it (field by field, locked and
// unverified events) - and the read of a page: its checks, the events into the store, the linked tasks, the sign-out.
import { describe, expect, it } from 'vitest';
import type { AuditRow } from '../../../src/core/monitoring/audit';
import { HubError } from '../../../src/core/net/signedFetch';
import { type EventEntry, putEvents } from '../../../src/core/store/slices/events';
import { putTasks, type TaskRow } from '../../../src/core/store/slices/tasks';
import {
  historyEntry,
  type HistoryEntry,
  historyEvent,
  type HistoryPeople,
  loadHistoryPage,
} from '../../../src/core/tasks/history';
import { taskRow, taskWorld } from './world';

const TASK = '0190f000-0000-7000-8000-000000000001';
const OTHER = '0190f000-0000-7000-8000-000000000002';
const THIRD = '0190f000-0000-7000-8000-000000000003';
const FOURTH = '0190f000-0000-7000-8000-000000000004';
const USER = '0190f000-0000-7000-8000-0000000000aa';
const BOT = '0190f000-0000-7000-8000-0000000000ab';
const PERSON = '0190f000-0000-7000-8000-0000000000ac';
const TOPIC = '0190f000-0000-7000-8000-0000000000c1';
const POINTS = '3f524cdc-07a1-71d7-8c62-20bdb049fe8d';
const TEXT = '625e0f64-9de2-7780-80fc-3bcf4c118ef7';
const BUG = '2804bad6-fe94-7a55-8f18-b2b37e300919';
const DOCS = '8a1cee43-6cba-7c14-889a-1883c9d886fc';

const at = (second: number) => `2026-11-21T12:00:${String(second).padStart(2, '0')}.000Z`;

function audit(seq: number, action: string, detail: AuditRow['detail'] = {}, extra: Partial<AuditRow> = {}): AuditRow {
  return {
    seq,
    at: at(seq),
    actor_id: USER,
    actor_kind: 'user',
    action,
    result: 'ok',
    org_id: null,
    wg_id: null,
    task_id: TASK,
    session_id: null,
    device_id: null,
    target_kind: null,
    target_id: null,
    detail,
    event_id: null,
    ...extra,
  };
}

function event(
  seq: number,
  kind: string,
  body: unknown,
  options: { author?: string; status?: EventEntry['status']; task?: string } = {},
): EventEntry {
  const status = options.status ?? 'verified';
  const { author = USER, task = TASK } = options;
  return {
    org: 'o',
    scopeId: 'w',
    scopeSeq: seq,
    receivedAt: null,
    event: { header: { id: `e${seq}` } },
    status,
    code: status === 'verified' ? null : 'key_missing',
    header: status === 'unverifiable' ? null : { id: `e${seq}`, kind, task, author, ts: at(1) },
    body: status === 'verified' ? body : null,
  };
}

const people: HistoryPeople = { kindOf: (id) => (id === BOT ? 'agent' : 'user'), isAgent: (id) => id === BOT };
const NONE = { type: 'none' };
const UNRECORDED = { type: 'unrecorded' };
const LOCKED = { type: 'locked' };
const code = (value: string, statusId?: string) =>
  statusId === undefined ? { type: 'code', value } : { type: 'code', value, statusId };
const text = (value: string) => ({ type: 'text', text: value });
const value = (field: string, held: unknown) => ({ type: 'value', field, value: held });
const labels = (...ids: string[]) => ({ type: 'labels', ids });
const brief = (entry: HistoryEntry) => entry.changes.map((change) => [change.field, change.old, change.new]);

const ofRow = (row: AuditRow, old: Record<string, unknown> = {}) =>
  historyEntry(
    { id: `a${row.seq}`, at: Date.parse(row.at), source: 'audit', row, old, unreadable: false },
    () => undefined,
    people,
  );
const changes = (action: string, detail: AuditRow['detail'], old: Record<string, unknown> = {}) =>
  brief(ofRow(audit(1, action, detail), old));

/** The entry of an event with the one before it, read from the store. */
function ofEvent(entry: EventEntry | undefined, previous: EventEntry | null = null): HistoryEntry {
  const stored = new Map([entry, previous].flatMap((held) => (held ? [[held.scopeSeq, held] as const] : [])));
  return historyEntry(
    {
      id: 'e9',
      at: 9,
      source: 'event',
      event: entry?.scopeSeq ?? 9,
      previous: previous?.scopeSeq ?? null,
      read: new Map(),
    },
    (seq) => stored.get(seq),
    people,
  );
}

describe('an audit row', () => {
  it('reads a creation with its initial values, and one of an older hub without them', () => {
    expect(changes('task.create', { urgency: 'high', assignee_id: PERSON, topic_id: null })).toEqual([
      ['created', NONE, NONE],
      ['status', NONE, code('inProgress')],
      ['urgency', NONE, code('high')],
      ['person', NONE, { type: 'person', id: PERSON }],
    ]);
    expect(changes('task.create', { captured: true })).toEqual([
      ['captured', NONE, NONE],
      ['status', NONE, code('todo')],
    ]);
    expect(changes('task.create', { imported: true })[0]).toEqual(['imported', NONE, NONE]);
  });

  it('names each field with the value before it, "not recorded" where the hub has none', () => {
    const old = { urgency: 'high', topic_id: null };
    expect(changes('task.fields', { urgency: 'low', assignee_id: PERSON, topic_id: TOPIC, other: 'x' }, old)).toEqual([
      ['urgency', code('high'), code('low')],
      ['person', UNRECORDED, { type: 'person', id: PERSON }],
      ['topic', NONE, { type: 'topic', id: TOPIC }],
    ]);
  });

  it('reads a status that leaves completed as a reopen, and a value equal to the one before as no change', () => {
    expect(changes('task.fields', { status: 'todo' }, { status: 'completed' })).toEqual([
      ['status', code('completed'), code('todo')],
      ['reopened', NONE, NONE],
    ]);
    // the hub records the status right after `task.close`, which made it completed already
    expect(changes('task.fields', { status: 'completed' }, { status: 'completed' })).toEqual([
      ['unchanged', NONE, NONE],
    ]);
  });

  it('carries the own status, and a move inside one category is a change, never a reopen', () => {
    const [A, B] = ['0190f000-0000-7000-8000-0000000000f1', '0190f000-0000-7000-8000-0000000000f2'];
    const todo = { status: 'todo', status_id: null };
    expect(changes('task.fields', { status: 'inProgress', status_id: A }, todo)).toEqual([
      ['status', code('todo'), code('inProgress', A)],
    ]);
    // the hub records the status ID alone for a move between two own statuses of one category
    expect(changes('task.fields', { status_id: B }, { status: 'completed', status_id: A })).toEqual([
      ['status', code('completed', A), code('completed', B)],
    ]);
    expect(changes('task.fields', todo, { status: 'completed', status_id: B })).toEqual([
      ['status', code('completed', B), code('todo')],
      ['reopened', NONE, NONE],
    ]);
    // an ID that names no status: nothing to show
    expect(changes('task.fields', { status_id: null }, { status: 'todo' })).toEqual([['unchanged', NONE, NONE]]);
    // a move to another topic names the status the task kept, which the hub leaves out of `old`
    const kept = { topic_id: null, status_id: A, status_kept: true };
    expect(changes('task.fields', kept, { topic_id: TOPIC })).toEqual([['topic', { type: 'topic', id: TOPIC }, NONE]]);
  });

  it('completes the status on a close unless it was completed already', () => {
    expect(changes('task.close', {}, { status: 'todo' })).toEqual([
      ['closed', NONE, NONE],
      ['status', code('todo'), code('completed')],
    ]);
    expect(changes('task.close', {}, { status: 'completed' })).toEqual([['closed', NONE, NONE]]);
    expect(changes('task.close', {})).toEqual([
      ['closed', NONE, NONE],
      ['status', UNRECORDED, code('completed')],
    ]);
  });

  it('reads links added and removed, and an entry of an unknown one as no change', () => {
    expect(changes('task.link', { kind: 'blocks', other_task_id: OTHER, direction: 'in' })).toEqual([
      ['linked', NONE, { type: 'link', side: 'blocked-by', other: OTHER }],
    ]);
    expect(changes('task.unlink', { kind: 'relates', other_task_id: OTHER, direction: 'out' })).toEqual([
      ['unlinked', { type: 'link', side: 'relates', other: OTHER }, NONE],
    ]);
    for (const detail of [
      { kind: 'parent', other_task_id: OTHER, direction: 'out' },
      { kind: 'blocks', other_task_id: 5, direction: 'out' },
      { kind: 'blocks', other_task_id: OTHER, direction: 'both' },
    ])
      expect(changes('task.link', detail)).toEqual([['unchanged', NONE, NONE]]);
    expect(changes('session.working', {})).toEqual([['unchanged', NONE, NONE]]);
  });

  it('names who made it: an agent, the person it followed, a rule', () => {
    const fields = (extra: Partial<AuditRow>, detail = {}) => ofRow(audit(1, 'task.fields', detail, extra));
    expect(fields({})).toMatchObject({ key: 'a1', actor: USER, actorKind: 'user', byAgent: false, onBehalfOf: null });
    expect(fields({ agent_id: BOT }).byAgent).toBe(true);
    expect(fields({ actor_id: BOT, actor_kind: 'agent' }).byAgent).toBe(true);
    expect(fields({ actor_kind: 'main_agent', on_behalf_of: PERSON })).toMatchObject({
      byAgent: true,
      onBehalfOf: PERSON,
    });
    expect(fields({ actor_kind: 'subagent' }).onBehalfOf).toBeNull();
    // never for a user's row
    expect(fields({ on_behalf_of: PERSON }).onBehalfOf).toBeNull();
    const rule = '0190f000-0000-7000-8000-0000000e0001';
    const run = '0190f000-0000-7000-8000-0000000b0001';
    const byRule = fields({ actor_id: null, actor_kind: 'hub' }, { status: 'todo', rule_id: rule, run_id: run });
    expect(byRule.rule).toBe(rule);
    expect(fields({}, { status: 'todo' })).not.toHaveProperty('rule');
  });
});

describe('a sealed event', () => {
  it('compares task.meta with the one before it; a field the one before did not name was not recorded', () => {
    const first = event(1, 'task.meta', { title: 'First', description: '' });
    expect(brief(ofEvent(first))).toEqual([['title', NONE, text('First')]]);
    const second = event(2, 'task.meta', { title: 'Second', description: 'Text', github_org: 7 }, { author: BOT });
    const entry = ofEvent(second, first);
    expect(brief(entry)).toEqual([
      ['title', text('First'), text('Second')],
      ['description', NONE, text('Text')],
    ]);
    expect(entry).toMatchObject({ key: 'e9', actor: BOT, actorKind: 'agent', byAgent: true, source: 'event' });
    // a device's title names the title alone
    expect(brief(ofEvent(event(3, 'task.meta', { title: 'Second' }), second))).toEqual([['unchanged', NONE, NONE]]);
    expect(brief(ofEvent(second, event(1, 'task.meta', { title: 'Second' })))).toEqual([
      ['description', UNRECORDED, text('Text')],
    ]);
    expect(brief(ofEvent(event(4, 'task.meta', { description: '' }), second))).toEqual([
      ['description', text('Text'), NONE],
    ]);
    // a body that is no object names nothing
    expect(brief(ofEvent(event(5, 'task.meta', 'broken'), second))).toEqual([['unchanged', NONE, NONE]]);
    expect(brief(ofEvent(second, event(1, 'task.meta', 'broken')))[0]).toEqual(['title', UNRECORDED, text('Second')]);
  });

  it('compares the custom values and the labels as a set', () => {
    const first = event(1, 'task.fields', { values: { [POINTS]: 1 }, labels: [BUG, DOCS] });
    expect(brief(ofEvent(first))).toEqual([
      [`field:${POINTS}`, NONE, value(POINTS, 1)],
      ['labels', labels(), labels(BUG, DOCS)],
    ]);
    const second = event(2, 'task.fields', { values: { [TEXT]: 'x' }, labels: [DOCS, BUG] });
    expect(brief(ofEvent(second, first))).toEqual([
      [`field:${POINTS}`, value(POINTS, 1), NONE],
      [`field:${TEXT}`, NONE, value(TEXT, 'x')],
    ]);
    expect(brief(ofEvent(event(3, 'task.fields', { values: { [TEXT]: 'x' }, labels: [] }), second))).toEqual([
      ['labels', labels(DOCS, BUG), labels()],
    ]);
  });

  it('shows one it cannot open as sealed, and names locked before the next one, never an empty value', () => {
    const locked = event(1, 'task.meta', null, { status: 'locked' });
    expect(ofEvent(locked)).toMatchObject({ actor: USER, changes: [{ field: 'sealed', old: NONE, new: LOCKED }] });
    expect(brief(ofEvent(event(2, 'task.meta', { title: 'New', description: '' }), locked))).toEqual([
      ['title', LOCKED, text('New')],
    ]);
    const fields = event(1, 'task.fields', null, { status: 'locked' });
    expect(brief(ofEvent(event(2, 'task.fields', { values: { [POINTS]: 1 }, labels: [BUG] }), fields))).toEqual([
      [`field:${POINTS}`, LOCKED, value(POINTS, 1)],
      ['labels', LOCKED, labels(BUG)],
    ]);
    // a task without values and labels: nothing to name
    expect(brief(ofEvent(event(2, 'task.fields', { values: {}, labels: [] }), fields))).toEqual([
      ['unchanged', NONE, NONE],
    ]);
    // a body that does not fit the contract whole is not known either
    const broken = event(3, 'task.fields', { values: { [POINTS]: { odd: true } }, labels: [] });
    expect(brief(ofEvent(broken))).toEqual([['sealed', NONE, LOCKED]]);
    expect(brief(ofEvent(event(4, 'task.fields', { values: { [POINTS]: 1 }, labels: [] }), broken))).toEqual([
      [`field:${POINTS}`, LOCKED, value(POINTS, 1)],
    ]);
  });

  it('says of one that failed verification only that, and names locked before the next one', () => {
    const failed = event(1, 'task.meta', null, { status: 'unverifiable' });
    const unverified = { actor: null, actorKind: null, byAgent: false, changes: [{ field: 'unverified' }] };
    expect(ofEvent(failed)).toMatchObject(unverified);
    expect(ofEvent(undefined)).toMatchObject(unverified);
    expect(brief(ofEvent(event(2, 'task.meta', { title: 'A' }), failed))).toEqual([['title', LOCKED, text('A')]]);
  });

  it('takes the event the page was read with when the store dropped it since', () => {
    const [first, second] = [event(1, 'task.meta', { title: 'A' }), event(2, 'task.meta', { title: 'B' })];
    const read = new Map([first, second].map((held) => [held.scopeSeq, held]));
    const record = { id: 'e2', at: 2, source: 'event', event: 2, previous: 1, read } as const;
    expect(brief(historyEntry(record, () => undefined, people))).toEqual([['title', text('A'), text('B')]]);
    // a key that arrived since opens what the page read as locked
    const locked = new Map([[2, event(2, 'task.meta', null, { status: 'locked' })]]);
    const opened = historyEntry({ ...record, previous: null, read: locked }, () => second, people);
    expect(brief(opened)).toEqual([['title', NONE, text('B')]]);
  });
});

describe('historyEvent', () => {
  it('gives the events of the history of this task alone', async () => {
    const t = await taskWorld();
    putEvents(t.store, t.wg, [
      event(1, 'task.meta', { title: 'A' }),
      event(2, 'task.meta', { title: 'B' }, { task: OTHER }),
      event(3, 'prompt', {}),
      event(4, 'task.fields', null, { status: 'locked' }),
      event(5, 'task.meta', null, { status: 'unverifiable' }),
    ]);
    const scope = t.store.getState().events[t.wg];
    expect([1, 2, 3, 4, 5, 6].filter((seq) => historyEvent(scope, TASK, seq) !== undefined)).toEqual([1, 4]);
    expect(historyEvent(undefined, TASK, 1)).toBeUndefined();
  });
});

describe('loadHistoryPage', () => {
  const PATH = `GET /v1/tasks/${TASK}/history`;
  const stored = (scope_seq: number) => ({ scope_seq, received_at: null, event: { header: { id: `e${scope_seq}` } } });
  const rowEntry = (row: AuditRow, old = {}) => ({ id: `a${row.seq}`, at: row.at, source: 'audit', row, old });
  const eventEntry = (seq: number, previous: number | null) => ({
    id: `e${seq}`,
    at: at(seq),
    source: 'event',
    event: stored(seq),
    previous: previous === null ? null : stored(previous),
  });
  const read = (t: Awaited<ReturnType<typeof taskWorld>>, before: string | null = null) =>
    loadHistoryPage(t.context, t.org, t.wg, TASK, before, 10);

  it('reads one page with its total and enters its events once, in the order of the hub', async () => {
    const t = await taskWorld();
    const row = audit(3, 'task.fields', { urgency: 'low' });
    const entries = [eventEntry(12, 11), rowEntry(row, { urgency: 'high' }), eventEntry(11, null)];
    t.client.on(PATH, () => ({ entries, next_before: 'c1', total: 41 }));
    putEvents(t.store, t.wg, [event(11, 'task.meta', { title: 'A' }), event(12, 'task.meta', { title: 'B' })]);
    const page = await read(t, 'c0');
    expect(t.client.of(PATH)[0]!.target).toBe(`/v1/tasks/${TASK}/history?before=c0&limit=10`);
    expect(page).toMatchObject({ nextBefore: 'c1', truncated: false, total: 41 });
    expect(t.ingested).toEqual([{ org: t.org, scope: t.wg, items: [stored(11), stored(12)] }]);
    expect(page.rows.map((record) => brief(historyEntry(record, () => undefined, people)))).toEqual([
      [['title', text('A'), text('B')]],
      [['urgency', code('high'), code('low')]],
      [['title', NONE, text('A')]],
    ]);
  });

  it('refuses an answer out of the contract', async () => {
    const t = await taskWorld();
    const row = audit(1, 'task.close');
    const good = { entries: [rowEntry(row)], next_before: null, total: 1 };
    const bad = [
      { ...good, total: undefined },
      { ...good, total: -1 },
      ...[
        5,
        { ...rowEntry(row), id: 1 },
        { ...rowEntry(row), at: 5 },
        { ...rowEntry(row), at: 'soon' },
        { ...rowEntry(row), row: {} },
        { ...rowEntry(row), old: null },
        { ...rowEntry(row), source: 'other' },
        { ...eventEntry(2, null), event: {} },
        { ...eventEntry(2, null), previous: {} },
      ].map((entry) => ({ ...good, entries: [entry] })),
    ];
    for (const answer of bad) {
      t.client.on(PATH, () => answer);
      await expect(read(t)).rejects.toMatchObject({ code: 'unavailable' });
    }
    t.client.on(PATH, () => good);
    expect((await read(t)).rows).toHaveLength(1);
    expect(t.ingested).toEqual([]);
  });

  it('looks up the other tasks of its link rows once: those the hub refuses are unreadable', async () => {
    const t = await taskWorld();
    putTasks(t.store, [taskRow(t, { task_id: OTHER }) as TaskRow]);
    const link = (seq: number, other: unknown, action = 'task.link') =>
      rowEntry(audit(seq, action, { kind: 'blocks', other_task_id: other as string, direction: 'out' }));
    const entries = [link(6, THIRD), link(5, THIRD, 'task.unlink'), link(4, FOURTH), link(3, OTHER), link(2, 5)];
    t.client.on(PATH, () => ({ entries, next_before: null, total: 5 }));
    t.client.on(`GET /v1/tasks/${FOURTH}`, () => {
      throw new HubError('unavailable', 503);
    });
    const page = await read(t);
    // the hub has no route of the third task in this test: `not_found`
    expect(page.rows.map((record) => record.source === 'audit' && record.unreadable)).toEqual([
      true,
      true,
      false,
      false,
      false,
    ]);
    expect(t.client.of(`GET /v1/tasks/${THIRD}`)).toHaveLength(1);
    expect(t.client.of(`GET /v1/tasks/${OTHER}`)).toHaveLength(0);
  });

  it('enters nothing and refuses when the hub answers after a sign-out', async () => {
    const t = await taskWorld();
    t.client.on(PATH, () => {
      t.store.reset();
      return { entries: [eventEntry(11, null)], next_before: null, total: 1 };
    });
    await expect(read(t)).rejects.toMatchObject({ code: 'unauthorized' });
    expect(t.ingested).toEqual([]);
  });

  it('refuses when a sign-out comes while its events enter the store or a linked task is read', async () => {
    const t = await taskWorld();
    t.client.on(PATH, () => ({ entries: [eventEntry(11, null)], next_before: null, total: 1 }));
    t.context.ingest.mockImplementationOnce(async () => t.store.reset());
    await expect(read(t)).rejects.toMatchObject({ code: 'unauthorized' });
    const row = audit(1, 'task.link', { kind: 'blocks', other_task_id: THIRD, direction: 'out' });
    t.client.on(PATH, () => ({ entries: [rowEntry(row)], next_before: null, total: 1 }));
    t.client.on(`GET /v1/tasks/${THIRD}`, () => {
      t.store.reset();
      throw new HubError('unavailable', 503);
    });
    await expect(read(t)).rejects.toMatchObject({ code: 'unauthorized' });
  });
});
