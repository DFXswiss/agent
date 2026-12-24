// ADR-455 section 1 (task history): the join of the task's audit rows (create, hub fields with the previous value,
// reopen, close, links) and its signed `task.meta` / `task.fields` events (field by field, locked events), the store
// selection of those events and the bounded read of both sources.
import { describe, expect, it } from 'vitest';
import type { AuditRow } from '../../../src/core/monitoring/audit';
import { eventsTarget, NEWEST, PAGE_MAX } from '../../../src/core/net/pages';
import { type EventEntry, putEvents } from '../../../src/core/store/slices/events';
import { setPage } from '../../../src/core/store/slices/pages';
import {
  EVENT_PAGES,
  HISTORY_LIMIT,
  HISTORY_PAGES,
  historyEntries,
  type HistoryEntry,
  historyKey,
  HISTORY_KINDS,
  type HistoryPeople,
  historyTarget,
  LINKED_MAX,
  loadHistory,
  selectHistoryEvents,
  showHistory,
} from '../../../src/core/tasks/history';
import { HubError } from '../../../src/core/net/signedFetch';
import { knownTaskFields } from '../../../src/core/tasks/fields';
import { pagesKey } from '../../../src/core/tasks/paged-list';
import { putTasks, type TaskRow } from '../../../src/core/store/slices/tasks';
import { taskRow, taskWorld } from './world';

const TASK = '0190f000-0000-7000-8000-000000000001';
const OTHER = '0190f000-0000-7000-8000-000000000002';
const USER = '0190f000-0000-7000-8000-0000000000aa';
const BOT = '0190f000-0000-7000-8000-0000000000ab';
const PERSON = '0190f000-0000-7000-8000-0000000000ac';
const TOPIC = '0190f000-0000-7000-8000-0000000000c1';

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
  options: { author?: string; status?: EventEntry['status']; task?: string; second?: number } = {},
): EventEntry {
  const status = options.status ?? 'verified';
  return {
    org: 'o',
    scopeId: 'w',
    scopeSeq: seq,
    receivedAt: null,
    event: { header: { id: `e${seq}` } },
    status,
    code: status === 'verified' ? null : 'key_missing',
    header:
      status === 'unverifiable'
        ? null
        : {
            id: `e${seq}`,
            kind,
            task: options.task ?? TASK,
            author: options.author ?? USER,
            ts: at(options.second ?? seq),
          },
    body: status === 'verified' ? body : null,
  };
}

const people: HistoryPeople = {
  kindOf: (id) => (id === BOT ? 'agent' : 'user'),
  isAgent: (id) => id === BOT,
};

const brief = (entries: readonly HistoryEntry[]) => entries.map((item) => [item.field, item.old, item.new]);

const NONE = { type: 'none' };
const UNRECORDED = { type: 'unrecorded' };
const code = (value: string) => ({ type: 'code', value });

describe('the own statuses of work management in the audit rows', () => {
  const REVIEW = '0190f000-0000-7000-8000-0000000000f1';
  const SHIPPED = '0190f000-0000-7000-8000-0000000000f2';
  const ARCHIVED = '0190f000-0000-7000-8000-0000000000f3';

  it('carries the status ID with the category, and a move inside one category is a change, never a reopen', () => {
    const rows = [
      // a status ID before any status is known: nothing to compare with, no entry
      audit(1, 'task.fields', { status_id: ARCHIVED }),
      audit(2, 'task.create', { captured: true }),
      audit(3, 'task.fields', { status: 'inProgress', status_id: REVIEW }),
      audit(4, 'task.fields', { status: 'completed', status_id: SHIPPED }),
      // the hub records the status ID alone for a move between two own statuses of one category
      audit(5, 'task.fields', { status_id: ARCHIVED }),
      audit(6, 'task.fields', { status: 'todo', status_id: null }),
    ];
    expect(brief(historyEntries([...rows].reverse(), [], people)).filter(([field]) => field !== 'captured')).toEqual([
      ['status', NONE, code('todo')],
      ['status', code('todo'), { type: 'code', value: 'inProgress', statusId: REVIEW }],
      [
        'status',
        { type: 'code', value: 'inProgress', statusId: REVIEW },
        { type: 'code', value: 'completed', statusId: SHIPPED },
      ],
      // from one completed status to another: no reopen
      [
        'status',
        { type: 'code', value: 'completed', statusId: SHIPPED },
        { type: 'code', value: 'completed', statusId: ARCHIVED },
      ],
      ['status', { type: 'code', value: 'completed', statusId: ARCHIVED }, code('todo')],
      ['reopened', NONE, NONE],
    ]);
  });
});

describe('the audit rows', () => {
  it('reads creation, hub fields with their previous values, reopen, close and links (newest first in)', () => {
    const rows = [
      audit(1, 'task.create', { urgency: 'high', assignee_id: PERSON, topic_id: null }),
      audit(2, 'task.fields', { status: 'completed', urgency: 'low', other: 'x' }),
      audit(3, 'task.fields', { status: 'completed' }),
      audit(4, 'task.fields', { status: 'todo', assignee_id: null, topic_id: TOPIC }),
      audit(5, 'task.close'),
      audit(6, 'task.link', { kind: 'blocks', other_task_id: OTHER, direction: 'in' }),
      audit(7, 'task.unlink', { kind: 'relates', other_task_id: OTHER, direction: 'out' }),
      audit(8, 'task.link', { kind: 'parent', other_task_id: OTHER, direction: 'out' }),
      audit(9, 'task.link', { kind: 'blocks', other_task_id: 5, direction: 'out' }),
      audit(10, 'task.link', { kind: 'blocks', other_task_id: OTHER, direction: 'both' }),
      audit(11, 'session.working'),
    ];
    const entries = historyEntries([...rows].reverse(), [], people);
    expect(brief(entries)).toEqual([
      ['created', NONE, NONE],
      ['status', NONE, code('inProgress')],
      ['urgency', NONE, code('high')],
      ['person', NONE, { type: 'person', id: PERSON }],
      ['status', code('inProgress'), code('completed')],
      ['urgency', code('high'), code('low')],
      // row 3 sets the status it had already: no change
      ['status', code('completed'), code('todo')],
      ['reopened', NONE, NONE],
      ['person', { type: 'person', id: PERSON }, NONE],
      ['topic', NONE, { type: 'topic', id: TOPIC }],
      ['closed', NONE, NONE],
      // a closed task is completed
      ['status', code('todo'), code('completed')],
      ['linked', NONE, { type: 'link', side: 'blocked-by', other: OTHER }],
      ['unlinked', { type: 'link', side: 'relates', other: OTHER }, NONE],
    ]);
    expect(entries[0]).toMatchObject({
      key: 'a1 created',
      at: Date.parse(at(1)),
      actor: USER,
      actorKind: 'user',
      byAgent: false,
      source: 'audit',
    });
  });

  it('marks captured and imported tasks; an older hub records no initial fields', () => {
    const captured = historyEntries(
      [audit(2, 'task.fields', { status: 'inProgress', topic_id: TOPIC }), audit(1, 'task.create', { captured: true })],
      [],
      people,
    );
    expect(brief(captured)).toEqual([
      ['captured', NONE, NONE],
      ['status', NONE, code('todo')],
      ['status', code('todo'), code('inProgress')],
      ['topic', UNRECORDED, { type: 'topic', id: TOPIC }],
    ]);
    const imported = historyEntries([audit(1, 'task.create', { imported: true, captured: false })], [], people);
    expect(brief(imported)).toEqual([
      ['imported', NONE, NONE],
      ['status', NONE, code('todo')],
    ]);
    // without a create row the previous values are not recorded
    expect(brief(historyEntries([audit(1, 'task.fields', { status: 'todo' })], [], people))).toEqual([
      ['status', UNRECORDED, code('todo')],
    ]);
  });

  it('names the rule of a change a rule made (WM-15b), and no rule of any other row', () => {
    const RULE = '0190f000-0000-7000-8000-0000000000d1';
    const RUN = '0190f000-0000-7000-8000-0000000000d2';
    const rows = [
      // a rule's change is the hub's row, which names the rule and its run (ADR-906 section 8)
      audit(
        1,
        'task.fields',
        { status: 'completed', rule_id: RULE, run_id: RUN },
        { actor_id: null, actor_kind: 'hub' },
      ),
      audit(2, 'task.fields', { urgency: 'high', rule_id: RULE }),
      audit(3, 'task.fields', { urgency: 'low', rule_id: 'not-an-id' }, { actor_id: null, actor_kind: 'hub' }),
      audit(4, 'task.close', {}, { actor_id: null, actor_kind: 'hub' }),
    ];
    const entries = historyEntries([...rows].reverse(), [], people);
    expect(entries.map((item) => [item.field, item.rule ?? null])).toEqual([
      ['status', RULE],
      ['urgency', null],
      ['urgency', null],
      ['closed', null],
    ]);
  });

  it('marks rows written by an agent', () => {
    const rows = [
      audit(1, 'task.close', {}, { agent_id: BOT }),
      audit(2, 'task.close', {}, { actor_kind: 'main_agent' }),
      audit(3, 'task.close', {}, { actor_kind: 'subagent', actor_id: null }),
      audit(4, 'task.close', {}, { actor_id: BOT, actor_kind: 'agent' }),
      audit(5, 'task.close', {}, { actor_id: null, actor_kind: 'hub' }),
      audit(6, 'task.close'),
    ];
    // the hub pages newest first; the oldest close (an agent's) also completes the status, from the same row
    const entries = historyEntries([...rows].reverse(), [], people);
    expect(entries.map((item) => [item.field, item.byAgent])).toEqual([
      ['closed', true],
      ['status', true],
      ['closed', true],
      ['closed', true],
      ['closed', true],
      ['closed', false],
      ['closed', false],
    ]);
  });

  it('completes the status on a close and reads a later other status as a reopen', () => {
    const closed = historyEntries(
      [
        audit(4, 'task.close'),
        audit(3, 'task.fields', { status: 'inProgress' }),
        audit(2, 'task.close'),
        audit(1, 'task.create', { captured: true }),
      ],
      [],
      people,
    );
    expect(brief(closed)).toEqual([
      ['captured', NONE, NONE],
      ['status', NONE, code('todo')],
      ['closed', NONE, NONE],
      ['status', code('todo'), code('completed')],
      ['status', code('completed'), code('inProgress')],
      ['reopened', NONE, NONE],
      ['closed', NONE, NONE],
      ['status', code('inProgress'), code('completed')],
    ]);
    // set to completed first (which closes the task): the close adds no second status change
    const done = historyEntries(
      [audit(3, 'task.close'), audit(2, 'task.fields', { status: 'completed' }), audit(1, 'task.create', {})],
      [],
      people,
    );
    expect(brief(done)).toEqual([
      ['created', NONE, NONE],
      ['status', NONE, code('inProgress')],
      ['status', code('inProgress'), code('completed')],
      ['closed', NONE, NONE],
    ]);
  });

  it("reads the hub's own order of a close – task.close, then task.fields {status: completed} – as one change", () => {
    // src/agent_hub/tasks/fields.py: closing records `task.close` and then the status it set
    const entries = historyEntries(
      [
        audit(4, 'task.fields', { status: 'completed', urgency: 'low' }),
        audit(3, 'task.close'),
        audit(2, 'task.fields', { status: 'todo' }),
        audit(1, 'task.create', { captured: true }),
      ],
      [],
      people,
    );
    expect(brief(entries)).toEqual([
      ['captured', NONE, NONE],
      ['status', NONE, code('todo')],
      ['closed', NONE, NONE],
      ['status', code('todo'), code('completed')],
      // the equal status after the close is no second change ("Completed → Completed"); the urgency is one
      ['urgency', UNRECORDED, code('low')],
    ]);
  });
});

describe('the sealed events', () => {
  it('compares consecutive task.meta and task.fields bodies field by field', () => {
    const events = [
      event(1, 'task.meta', { title: 'First', description: '' }),
      event(2, 'task.meta', { title: 'First', description: 'Text', github_org: 7 }),
      event(3, 'task.meta', 'broken'),
      event(4, 'task.meta', { title: 'Second', description: '' }, { author: BOT }),
      event(5, 'task.fields', {
        values: {
          ['3f524cdc-07a1-71d7-8c62-20bdb049fe8d']: 1,
          ['e4ab4e3b-1493-7d5a-8997-b4e51cdefbaa']: ['2352da72-80f1-7dec-8c3a-cf1ba84eb945'],
        },
        labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919'],
      }),
      event(6, 'task.fields', {
        values: { ['3f524cdc-07a1-71d7-8c62-20bdb049fe8d']: 1, ['625e0f64-9de2-7780-80fc-3bcf4c118ef7']: 'x' },
        labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919'],
      }),
      event(7, 'task.fields', {
        values: { ['3f524cdc-07a1-71d7-8c62-20bdb049fe8d']: 2, ['625e0f64-9de2-7780-80fc-3bcf4c118ef7']: 'x' },
        labels: [],
      }),
      event(8, 'task.fields', null, { status: 'locked' }),
    ];
    const entries = historyEntries([], events, people);
    expect(brief(entries)).toEqual([
      ['title', NONE, { type: 'text', text: 'First' }],
      ['description', NONE, { type: 'text', text: 'Text' }],
      ['title', { type: 'text', text: 'First' }, { type: 'text', text: 'Second' }],
      ['description', { type: 'text', text: 'Text' }, NONE],
      [
        'field:3f524cdc-07a1-71d7-8c62-20bdb049fe8d',
        NONE,
        { type: 'value', field: '3f524cdc-07a1-71d7-8c62-20bdb049fe8d', value: 1 },
      ],
      [
        'field:e4ab4e3b-1493-7d5a-8997-b4e51cdefbaa',
        NONE,
        {
          type: 'value',
          field: 'e4ab4e3b-1493-7d5a-8997-b4e51cdefbaa',
          value: ['2352da72-80f1-7dec-8c3a-cf1ba84eb945'],
        },
      ],
      ['labels', { type: 'labels', ids: [] }, { type: 'labels', ids: ['2804bad6-fe94-7a55-8f18-b2b37e300919'] }],
      [
        'field:e4ab4e3b-1493-7d5a-8997-b4e51cdefbaa',
        {
          type: 'value',
          field: 'e4ab4e3b-1493-7d5a-8997-b4e51cdefbaa',
          value: ['2352da72-80f1-7dec-8c3a-cf1ba84eb945'],
        },
        NONE,
      ],
      [
        'field:625e0f64-9de2-7780-80fc-3bcf4c118ef7',
        NONE,
        { type: 'value', field: '625e0f64-9de2-7780-80fc-3bcf4c118ef7', value: 'x' },
      ],
      [
        'field:3f524cdc-07a1-71d7-8c62-20bdb049fe8d',
        { type: 'value', field: '3f524cdc-07a1-71d7-8c62-20bdb049fe8d', value: 1 },
        { type: 'value', field: '3f524cdc-07a1-71d7-8c62-20bdb049fe8d', value: 2 },
      ],
      ['labels', { type: 'labels', ids: ['2804bad6-fe94-7a55-8f18-b2b37e300919'] }, { type: 'labels', ids: [] }],
      ['sealed', NONE, { type: 'locked' }],
    ]);
    expect(entries[2]).toMatchObject({
      key: 'e4 title',
      actor: BOT,
      actorKind: 'agent',
      byAgent: true,
      source: 'event',
    });
    expect(entries[0]).toMatchObject({ actorKind: 'user', byAgent: false });
  });

  it('names locked, not the value before the lock, as the old value after a locked event of the same kind', () => {
    const LOCKED = { type: 'locked' };
    const events = [
      event(1, 'task.meta', { title: 'First', description: 'Kept' }),
      event(2, 'task.fields', {
        values: { ['3f524cdc-07a1-71d7-8c62-20bdb049fe8d']: 1, ['e4ab4e3b-1493-7d5a-8997-b4e51cdefbaa']: 'x' },
        labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919'],
      }),
      event(3, 'task.meta', null, { status: 'locked' }),
      event(4, 'task.fields', null, { status: 'locked' }),
      // after the lock: every value the event holds, even an equal one, comes from "locked"; a value it does not hold
      // names no change ("locked → none" says nothing, as the tool); a task.meta without a field leaves it as it was
      event(5, 'task.meta', { title: 'First' }),
      event(6, 'task.fields', {
        values: { ['3f524cdc-07a1-71d7-8c62-20bdb049fe8d']: 1 },
        labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919'],
      }),
      // the lock is over: the next events compare as usual
      event(7, 'task.meta', { title: 'First' }),
      event(8, 'task.fields', {
        values: { ['3f524cdc-07a1-71d7-8c62-20bdb049fe8d']: 1 },
        labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919'],
      }),
    ];
    expect(brief(historyEntries([], events, people))).toEqual([
      ['title', NONE, { type: 'text', text: 'First' }],
      ['description', NONE, { type: 'text', text: 'Kept' }],
      [
        'field:3f524cdc-07a1-71d7-8c62-20bdb049fe8d',
        NONE,
        { type: 'value', field: '3f524cdc-07a1-71d7-8c62-20bdb049fe8d', value: 1 },
      ],
      [
        'field:e4ab4e3b-1493-7d5a-8997-b4e51cdefbaa',
        NONE,
        { type: 'value', field: 'e4ab4e3b-1493-7d5a-8997-b4e51cdefbaa', value: 'x' },
      ],
      ['labels', { type: 'labels', ids: [] }, { type: 'labels', ids: ['2804bad6-fe94-7a55-8f18-b2b37e300919'] }],
      ['sealed', NONE, LOCKED],
      ['sealed', NONE, LOCKED],
      ['title', LOCKED, { type: 'text', text: 'First' }],
      [
        'field:3f524cdc-07a1-71d7-8c62-20bdb049fe8d',
        LOCKED,
        { type: 'value', field: '3f524cdc-07a1-71d7-8c62-20bdb049fe8d', value: 1 },
      ],
      ['labels', LOCKED, { type: 'labels', ids: ['2804bad6-fe94-7a55-8f18-b2b37e300919'] }],
    ]);
    // after a lock a task without labels names no label change; the labels compare as a set, not in order
    expect(
      brief(
        historyEntries(
          [],
          [
            event(1, 'task.fields', {
              values: {},
              labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919', '8a1cee43-6cba-7c14-889a-1883c9d886fc'],
            }),
            event(2, 'task.fields', null, { status: 'locked' }),
            event(3, 'task.fields', { values: {}, labels: [] }),
            event(4, 'task.fields', {
              values: {},
              labels: ['8a1cee43-6cba-7c14-889a-1883c9d886fc', '2804bad6-fe94-7a55-8f18-b2b37e300919'],
            }),
            event(5, 'task.fields', {
              values: {},
              labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919', '8a1cee43-6cba-7c14-889a-1883c9d886fc'],
            }),
          ],
          people,
        ),
      ),
    ).toEqual([
      [
        'labels',
        { type: 'labels', ids: [] },
        { type: 'labels', ids: ['2804bad6-fe94-7a55-8f18-b2b37e300919', '8a1cee43-6cba-7c14-889a-1883c9d886fc'] },
      ],
      ['sealed', NONE, LOCKED],
      [
        'labels',
        { type: 'labels', ids: [] },
        { type: 'labels', ids: ['8a1cee43-6cba-7c14-889a-1883c9d886fc', '2804bad6-fe94-7a55-8f18-b2b37e300919'] },
      ],
    ]);
  });

  it('marks only the kinds read partially: a complete kind shows its first event as a change', () => {
    const events = [
      event(10, 'task.meta', { title: 'Known' }),
      event(11, 'task.fields', { values: {}, labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919'] }),
    ];
    expect(brief(historyEntries([], events, people, ['task.fields']))).toEqual([
      ['title', NONE, { type: 'text', text: 'Known' }],
      ['earliest', NONE, NONE],
    ]);
    expect(brief(historyEntries([], events, people, ['task.meta']))).toEqual([
      ['earliest', NONE, NONE],
      ['labels', { type: 'labels', ids: [] }, { type: 'labels', ids: ['2804bad6-fe94-7a55-8f18-b2b37e300919'] }],
    ]);
  });

  it('skips an empty meta field after a locked event, as the custom fields do', () => {
    const events = [
      event(10, 'task.meta', { title: 'Old', description: 'Text' }),
      event(11, 'task.meta', null, { status: 'locked' }),
      event(12, 'task.meta', { title: 'New', description: '' }),
      // the empty text is still the field's text: a change back to the text before the lock is one
      event(13, 'task.meta', { title: 'New', description: 'Text' }),
    ];
    expect(brief(historyEntries([], events, people))).toEqual([
      ['title', NONE, { type: 'text', text: 'Old' }],
      ['description', NONE, { type: 'text', text: 'Text' }],
      ['sealed', NONE, { type: 'locked' }],
      ['title', { type: 'locked' }, { type: 'text', text: 'New' }],
      ['description', NONE, { type: 'text', text: 'Text' }],
    ]);
  });

  it('opens the history with the creation even when a task.meta event carries an earlier time', () => {
    // the client seals the first task.meta before the hub records the creation (and its clock may be behind)
    const entries = historyEntries(
      [audit(5, 'task.create', {})],
      [event(9, 'task.meta', { title: 'Title' }, { second: 1 })],
      people,
    );
    expect(entries.map((item) => item.key)).toEqual(['a5 created', 'a5 status', 'e9 title']);
  });

  it("names the person an agent's row follows, and never for a user's row", () => {
    const entries = historyEntries(
      [
        audit(2, 'task.fields', { status: 'done' }, { actor_kind: 'user', on_behalf_of: PERSON }),
        audit(1, 'task.fields', { status: 'todo' }, { actor_kind: 'main_agent', actor_id: BOT, on_behalf_of: PERSON }),
      ],
      [],
      people,
    );
    expect(entries.map((item) => [item.key, item.onBehalfOf])).toEqual([
      ['a1 status', PERSON],
      ['a2 status', null],
    ]);
  });

  it('joins both sources by time', () => {
    const entries = historyEntries(
      [audit(5, 'task.close'), audit(1, 'task.create', {})],
      [event(9, 'task.meta', { title: 'Title' }, { second: 3 })],
      people,
    );
    expect(entries.map((item) => item.key)).toEqual(['a1 created', 'a1 status', 'e9 title', 'a5 closed', 'a5 status']);
  });

  it("keeps the events in the hub's order, whatever time their writers' clocks gave them", () => {
    // event 8 was written after event 7, by a browser whose clock is behind: it still comes after it
    const entries = historyEntries(
      [audit(5, 'task.close'), audit(1, 'task.create', {})],
      [
        event(7, 'task.meta', { title: 'One' }, { second: 6 }),
        event(8, 'task.meta', { title: 'Two' }, { second: 2 }),
        event(9, 'task.meta', { title: 'Three' }, { second: 9 }),
      ],
      people,
    );
    expect(entries.map((item) => item.key)).toEqual([
      'a1 created',
      'a1 status',
      'a5 closed',
      'a5 status',
      'e7 title',
      'e8 title',
      'e9 title',
    ]);
  });

  it('takes the oldest event of a partial reading as the first known state, not as a change from empty', () => {
    const events = [
      event(10, 'task.meta', { title: 'Known', description: 'Text', github_org: 7 }),
      event(11, 'task.fields', {
        values: { ['3f524cdc-07a1-71d7-8c62-20bdb049fe8d']: 1 },
        labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919'],
      }),
      event(12, 'task.meta', { title: 'Renamed', description: 'Text' }),
      event(13, 'task.fields', {
        values: { ['3f524cdc-07a1-71d7-8c62-20bdb049fe8d']: 2 },
        labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919'],
      }),
      event(14, 'task.meta', null, { status: 'locked' }),
    ];
    expect(brief(historyEntries([], events, people, true))).toEqual([
      ['earliest', NONE, NONE],
      ['earliest', NONE, NONE],
      ['title', { type: 'text', text: 'Known' }, { type: 'text', text: 'Renamed' }],
      [
        'field:3f524cdc-07a1-71d7-8c62-20bdb049fe8d',
        { type: 'value', field: '3f524cdc-07a1-71d7-8c62-20bdb049fe8d', value: 1 },
        { type: 'value', field: '3f524cdc-07a1-71d7-8c62-20bdb049fe8d', value: 2 },
      ],
      ['sealed', NONE, { type: 'locked' }],
    ]);
    // a malformed oldest task.meta holds no field: the next one starts from nothing
    expect(
      brief(
        historyEntries(
          [],
          [event(30, 'task.meta', 'broken'), event(31, 'task.meta', { title: 'Named' })],
          people,
          true,
        ),
      ),
    ).toEqual([
      ['earliest', NONE, NONE],
      ['title', NONE, { type: 'text', text: 'Named' }],
    ]);
    // a locked oldest event: what follows starts from "locked"
    expect(
      brief(
        historyEntries(
          [],
          [
            event(20, 'task.fields', null, { status: 'locked' }),
            event(21, 'task.fields', { values: {}, labels: ['2804bad6-fe94-7a55-8f18-b2b37e300919'] }),
          ],
          people,
          true,
        ),
      ),
    ).toEqual([
      ['sealed', NONE, { type: 'locked' }],
      ['labels', { type: 'locked' }, { type: 'labels', ids: ['2804bad6-fe94-7a55-8f18-b2b37e300919'] }],
    ]);
  });

  it('selects the verified or locked task.meta and task.fields of a task in scope_seq order', async () => {
    const t = await taskWorld();
    expect(selectHistoryEvents(t.wg, TASK)(t.store.getState())).toEqual([]);
    putEvents(t.store, t.wg, [
      event(4, 'task.fields', { values: {}, labels: [] }),
      event(1, 'task.meta', { title: 'A' }),
      event(2, 'task.meta', null, { status: 'locked' }),
      event(3, 'task.meta', null, { status: 'unverifiable' }),
      event(5, 'prompt', { text: 'x' }),
      event(6, 'task.meta', { title: 'B' }, { task: OTHER }),
    ]);
    const select = (task: string) => selectHistoryEvents(t.wg, task)(t.store.getState()).map((item) => item.scopeSeq);
    expect(select(TASK)).toEqual([1, 2, 4]);
    expect(select(OTHER)).toEqual([6]);
    expect(select('unknown')).toEqual([]);
  });
});

describe('loadHistory', () => {
  it('builds the audit target of a page', () => {
    // only the task's own actions (`task.*`)
    expect(historyTarget('o/1', TASK, null)).toBe(
      `/v1/orgs/o%2F1/audit?task=${TASK}&action=task&limit=${HISTORY_LIMIT}`,
    );
    expect(historyTarget('o', TASK, 'c 1')).toBe(
      `/v1/orgs/o/audit?task=${TASK}&action=task&limit=${HISTORY_LIMIT}&before=c+1`,
    );
  });

  it('reads both sources to their start and the events into the store', async () => {
    const t = await taskWorld();
    const stored = { scope_seq: 3, received_at: null, event: { header: { id: 'x' } } };
    t.client
      .on(`GET /v1/orgs/${t.org}/audit`, (_body, target) =>
        target.includes('before=')
          ? { rows: [audit(1, 'task.create')], next_before: null, actors: { [BOT]: { task_id: TASK } } }
          : { rows: [audit(2, 'task.close'), 'broken'], next_before: 'c1', actors: { nope: 1 } },
      )
      .on(`GET /v1/scopes/${t.wg}/events`, (_body, target) =>
        target.includes('kinds=task.meta') && target.includes(`before=${NEWEST}`)
          ? { events: [stored], next_before: 3, head: 9 }
          : { events: [], next_before: null, head: 9 },
      );
    showHistory(t.store, t.wg, TASK);
    const source = await loadHistory(t.context, t.org, t.wg, TASK);
    expect(source.rows.map((row) => row.seq)).toEqual([2, 1]);
    expect(source).toMatchObject({ auditComplete: true, events: 1, eventsComplete: true });
    const events = t.client.of(`GET /v1/scopes/${t.wg}/events`).map((call) => call.target);
    // each kind on its own (an older hub without `task.fields` still gives the title's history)
    const meta = { kinds: ['task.meta'], task: TASK };
    expect(events).toEqual([
      eventsTarget(t.wg, meta, { before: NEWEST }, PAGE_MAX),
      eventsTarget(t.wg, meta, { before: 3 }, PAGE_MAX),
      eventsTarget(t.wg, { kinds: ['task.fields'], task: TASK }, { before: NEWEST }, PAGE_MAX),
    ]);
    expect(t.ingested).toEqual([
      { org: t.org, scope: t.wg, items: [stored] },
      { org: t.org, scope: t.wg, items: [] },
      { org: t.org, scope: t.wg, items: [] },
    ]);
    // each kind is a paged list read to its start: a shown tab keeps its events in the bounded store
    for (const kind of HISTORY_KINDS) {
      expect(t.store.getState().pages[historyKey(t.wg, TASK, kind)]).toMatchObject({
        status: 'ready',
        before: null,
        list: { scope: t.wg, query: { kinds: [kind], task: TASK } },
      });
    }
  });

  it('reads no events into the store and refuses when the hub answers after a sign-out', async () => {
    const stored = { scope_seq: 3, received_at: null, event: { header: { id: 'x' } } };
    for (const during of ['audit', 'events']) {
      const t = await taskWorld();
      let pages: unknown = null;
      // a sign-out while the audit rows or the events are read
      const signOut = () => {
        t.store.reset();
        pages = t.store.getState().pages;
      };
      t.client
        .on(`GET /v1/orgs/${t.org}/audit`, () => {
          if (during === 'audit') signOut();
          return { rows: [audit(1, 'task.create')], next_before: null };
        })
        .on(`GET /v1/scopes/${t.wg}/events`, () => {
          if (during === 'events') signOut();
          return { events: [stored], next_before: null, head: 9 };
        });
      showHistory(t.store, t.wg, TASK);
      await expect(loadHistory(t.context, t.org, t.wg, TASK)).rejects.toMatchObject({ code: 'unauthorized' });
      expect(t.store.getState().pages).toBe(pages);
      expect(t.ingested).toEqual([]);
      // a sign-out during the audit read: no event is read at all
      if (during === 'audit') expect(t.client.of(`GET /v1/scopes/${t.wg}/events`)).toHaveLength(0);
    }
  });

  it('refuses and reads no linked task when a sign-out comes while a page of events enters the store', async () => {
    const t = await taskWorld();
    const stored = { scope_seq: 3, received_at: null, event: { header: { id: 'x' } } };
    t.client
      .on(`GET /v1/orgs/${t.org}/audit`, () => ({
        rows: [audit(1, 'task.link', { kind: 'blocks', other_task_id: OTHER, direction: 'in' })],
        next_before: null,
      }))
      .on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [stored], next_before: null, head: 9 }))
      .on(`GET /v1/tasks/${OTHER}`, () => ({ task: null, sessions: [] }));
    t.context.ingest
      .mockImplementationOnce(async () => undefined)
      .mockImplementationOnce(async () => {
        // a sign-out while the second kind's page enters the store
        t.store.reset();
      });
    await expect(loadHistory(t.context, t.org, t.wg, TASK)).rejects.toMatchObject({ code: 'unauthorized' });
    expect(t.context.ingest).toHaveBeenCalledTimes(2);
    expect(t.client.of(`GET /v1/tasks/${OTHER}`)).toHaveLength(0);
  });

  it('keeps a kind as a paged list while it reads and takes the boundary the store raised meanwhile', async () => {
    const t = await taskWorld();
    const metaKey = historyKey(t.wg, TASK, 'task.meta');
    const fieldsKey = historyKey(t.wg, TASK, 'task.fields');
    const during: unknown[] = [];
    t.client
      .on(`GET /v1/orgs/${t.org}/audit`, () => ({ rows: [], next_before: null }))
      .on(`GET /v1/scopes/${t.wg}/events`, (_body, target) => {
        if (target.includes('kinds=task.meta')) {
          // the list is there while the page is read (the store keeps its events), from the start
          during.push(t.store.getState().pages[metaKey]?.before);
          // the store dropped an event of the read at 6: it raised the boundary above it
          setPage(t.store, metaKey, { before: 7 });
          return { events: [], next_before: null, head: 9 };
        }
        // the tab was closed while the field values were read: their list is gone
        t.store.update('pages', (pages) => {
          const rest = { ...pages };
          delete rest[fieldsKey];
          return rest;
        });
        return { events: [], next_before: null, head: 9 };
      });
    showHistory(t.store, t.wg, TASK);
    setPage(t.store, metaKey, { before: 4 });
    const source = await loadHistory(t.context, t.org, t.wg, TASK);
    // a new read starts its list from the start again
    expect(during).toEqual([null]);
    // the title's read reached the start, but an event of it was dropped: the history is not complete
    expect(t.store.getState().pages[metaKey]!.before).toBe(7);
    expect(source).toMatchObject({ eventsComplete: false, partialKinds: ['task.meta'] });
    // the closed tab's list is not written again
    expect(t.store.getState().pages[fieldsKey]).toBeUndefined();

    // a read that stopped at its page limit keeps the higher of its stop and the raised boundary
    const u = await taskWorld();
    let seq = 1000;
    u.client
      .on(`GET /v1/orgs/${u.org}/audit`, () => ({ rows: [], next_before: null }))
      .on(`GET /v1/scopes/${u.wg}/events`, (_body, target) => {
        if (target.includes('kinds=task.meta')) setPage(u.store, historyKey(u.wg, TASK, 'task.meta'), { before: 995 });
        seq -= 10;
        return { events: [], next_before: seq, head: 1000 };
      });
    showHistory(u.store, u.wg, TASK);
    await loadHistory(u.context, u.org, u.wg, TASK);
    expect(u.store.getState().pages[historyKey(u.wg, TASK, 'task.meta')]!.before).toBe(995);
  });

  it("keeps its lists apart from the task's field list: a shown tab never makes the field values known", async () => {
    const t = await taskWorld();
    const row = { org_id: t.org, wg_id: t.wg, task_id: TASK };
    expect(knownTaskFields(t.store.getState(), row)).toBeNull();
    const close = showHistory(t.store, t.wg, TASK);
    // the history's own list of `task.fields` says nothing about the task's field set (unknown, never "no value")
    expect(knownTaskFields(t.store.getState(), row)).toBeNull();
    // the task's own field list (`taskFieldsList` of fields.ts) read to the start without a set: known empty, and
    // closing the tab keeps that
    const fieldList = { org: t.org, scope: t.wg, query: { kinds: ['task.fields'], task: TASK } };
    setPage(t.store, pagesKey(fieldList), { status: 'ready', before: null });
    expect(knownTaskFields(t.store.getState(), row)).toEqual({ values: {}, labels: [] });
    close();
    expect(knownTaskFields(t.store.getState(), row)).toEqual({ values: {}, labels: [] });
  });

  it('creates the lists only for the shown tab: a reading without one, or after it closed, leaves none', async () => {
    const t = await taskWorld();
    const keys = HISTORY_KINDS.map((kind) => historyKey(t.wg, TASK, kind));
    const shown = () => keys.filter((key) => t.store.getState().pages[key] !== undefined);
    let close = () => {};
    t.client
      .on(`GET /v1/orgs/${t.org}/audit`, () => ({ rows: [], next_before: null }))
      .on(`GET /v1/scopes/${t.wg}/events`, (_body, target) => {
        // the tab closes while the title is read, before the field values start
        if (target.includes('kinds=task.meta')) close();
        return { events: [], next_before: null, head: 9 };
      });
    close = showHistory(t.store, t.wg, TASK);
    expect(shown()).toEqual(keys);
    await loadHistory(t.context, t.org, t.wg, TASK);
    expect(shown()).toEqual([]);
    // a reading queued before the tab closed and started after it
    await loadHistory(t.context, t.org, t.wg, TASK);
    expect(shown()).toEqual([]);
    // the registrations ended with the tab: closing twice changes nothing
    close();
    expect(shown()).toEqual([]);
  });

  it('records where the read of a kind stopped when its pages ran out', async () => {
    const t = await taskWorld();
    let seq = 1000;
    t.client
      .on(`GET /v1/orgs/${t.org}/audit`, () => ({ rows: [], next_before: null }))
      .on(`GET /v1/scopes/${t.wg}/events`, () => {
        seq -= 10;
        return { events: [], next_before: seq, head: 1000 };
      });
    showHistory(t.store, t.wg, TASK);
    expect(await loadHistory(t.context, t.org, t.wg, TASK)).toMatchObject({ eventsComplete: false });
    // the title's read stopped after EVENT_PAGES pages: its boundary is the next page's
    expect(t.store.getState().pages[historyKey(t.wg, TASK, 'task.meta')]!.before).toBe(1000 - 10 * EVENT_PAGES);
    expect(t.store.getState().pages[historyKey(t.wg, TASK, 'task.fields')]!.before).toBe(1000 - 20 * EVENT_PAGES);
  });

  it('counts the events that failed verification, and the next readable one of that kind starts from locked', async () => {
    const t = await taskWorld();
    const stored = (seq: number) => ({ scope_seq: seq, received_at: null, event: { header: { id: `e${seq}` } } });
    // the event reader left event 2 unverifiable, event 1 verified
    putEvents(t.store, t.wg, [
      { ...event(1, 'task.meta', { title: 'First' }), scopeId: t.wg },
      { ...event(2, 'task.meta', null, { status: 'unverifiable' }), scopeId: t.wg },
    ]);
    t.client
      .on(`GET /v1/orgs/${t.org}/audit`, () => ({ rows: [], next_before: null }))
      .on(`GET /v1/scopes/${t.wg}/events`, (_body, target) =>
        target.includes('kinds=task.meta')
          ? { events: [stored(2), stored(1), stored(7)], next_before: null, head: 9 }
          : { events: [], next_before: null, head: 9 },
      );
    const source = await loadHistory(t.context, t.org, t.wg, TASK);
    expect(source).toMatchObject({ events: 3, unverified: 1, unverifiedEvents: [{ scopeSeq: 2, kind: 'task.meta' }] });
    const events = [event(1, 'task.meta', { title: 'First' }), event(3, 'task.meta', { title: 'First' })];
    expect(brief(historyEntries([], events, people, false, source.unverifiedEvents))).toEqual([
      ['title', NONE, { type: 'text', text: 'First' }],
      ['title', { type: 'locked' }, { type: 'text', text: 'First' }],
    ]);
    // the failed events are taken in `scope_seq` order, whatever order they come in: event 2 still locks event 3
    const unordered = [
      { scopeSeq: 4, kind: 'task.meta' },
      { scopeSeq: 2, kind: 'task.meta' },
    ];
    expect(brief(historyEntries([], events, people, false, unordered))).toEqual([
      ['title', NONE, { type: 'text', text: 'First' }],
      ['title', { type: 'locked' }, { type: 'text', text: 'First' }],
    ]);
    // without it the equal title is no change; an unverified event of the other kind locks nothing here
    expect(brief(historyEntries([], events, people))).toHaveLength(1);
    expect(brief(historyEntries([], events, people, false, [{ scopeSeq: 2, kind: 'task.fields' }]))).toHaveLength(1);
    // in a partial reading the first known state stays the first known state
    expect(brief(historyEntries([], events, people, true, [{ scopeSeq: 0, kind: 'task.meta' }]))).toEqual([
      ['earliest', NONE, NONE],
    ]);
  });

  it('reads the title history of a hub that does not know task.fields, and passes other failures on', async () => {
    const t = await taskWorld();
    const stored = { scope_seq: 3, received_at: null, event: { header: { id: 'x' } } };
    let failure = new HubError('request_invalid', 400);
    t.client
      .on(`GET /v1/orgs/${t.org}/audit`, () => ({ rows: [], next_before: null }))
      .on(`GET /v1/scopes/${t.wg}/events`, (_body, target) => {
        if (target.includes('kinds=task.fields')) throw failure;
        return { events: [stored], next_before: null, head: 9 };
      });
    expect(await loadHistory(t.context, t.org, t.wg, TASK)).toMatchObject({ events: 1, eventsComplete: true });
    failure = new HubError('unavailable', 503);
    await expect(loadHistory(t.context, t.org, t.wg, TASK)).rejects.toMatchObject({ code: 'unavailable' });
  });

  it('stops after the bounded number of pages and says which source was cut', async () => {
    const t = await taskWorld();
    t.client
      .on(`GET /v1/orgs/${t.org}/audit`, () => ({ rows: [], next_before: 'more' }))
      .on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null }));
    expect(await loadHistory(t.context, t.org, t.wg, TASK)).toMatchObject({
      auditComplete: false,
      eventsComplete: true,
      partialKinds: [],
    });
    expect(t.client.of(`GET /v1/orgs/${t.org}/audit`)).toHaveLength(HISTORY_PAGES);
    const u = await taskWorld();
    const stored = (seq: number) => ({ scope_seq: seq, received_at: null, event: { header: { id: `e${seq}` } } });
    let page = 0;
    u.client
      .on(`GET /v1/orgs/${u.org}/audit`, () => ({ rows: [] }))
      .on(`GET /v1/scopes/${u.wg}/events`, () => {
        page += 1;
        return { events: [stored(1000 - page)], next_before: 1000 - page };
      });
    // at most EVENT_PAGES pages of each kind
    expect(await loadHistory(u.context, u.org, u.wg, TASK)).toMatchObject({
      auditComplete: true,
      events: 2 * EVENT_PAGES,
      eventsComplete: false,
      partialKinds: ['task.meta', 'task.fields'],
    });
    expect(u.client.of(`GET /v1/scopes/${u.wg}/events`)).toHaveLength(2 * EVENT_PAGES);
  });

  it('looks up the other tasks of link rows once: those the hub refuses are unreadable', async () => {
    const t = await taskWorld();
    const [known, readable, hidden, refused, broken] = ['a', 'b', 'c', 'd', 'e'].map(
      (end) => `0190f000-0000-7000-8000-00000000010${end}`,
    ) as [string, string, string, string, string];
    putTasks(t.store, [taskRow(t, { task_id: known }) as TaskRow]);
    const link = (seq: number, other: string | number, action = 'task.link') =>
      audit(seq, action, { link_id: `l${seq}`, kind: 'relates', other_task_id: other, direction: 'out' });
    t.client
      .on(`GET /v1/orgs/${t.org}/audit`, () => ({
        rows: [
          link(1, known),
          link(2, readable),
          link(3, hidden),
          link(4, hidden, 'task.unlink'),
          link(5, refused),
          link(6, broken),
          link(7, 5),
          audit(8, 'task.close'),
        ],
        next_before: null,
      }))
      .on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null }))
      .on(`GET /v1/tasks/${readable}`, () => ({ task: taskRow(t, { task_id: readable }), sessions: [] }))
      .on(`GET /v1/tasks/${hidden}`, () => {
        throw new HubError('not_found', 404);
      })
      .on(`GET /v1/tasks/${refused}`, () => {
        throw new HubError('forbidden', 403);
      })
      .on(`GET /v1/tasks/${broken}`, () => {
        throw new HubError('unavailable', 503);
      });
    const source = await loadHistory(t.context, t.org, t.wg, TASK);
    expect(source.unreadable).toEqual([hidden, refused]);
    expect(t.client.of(`GET /v1/tasks/${known}`)).toHaveLength(0);
    expect(t.client.of(`GET /v1/tasks/${hidden}`)).toHaveLength(1);
    expect(t.store.getState().tasks.tasks[readable]).toBeDefined();
  });

  it('looks up at most LINKED_MAX other tasks', async () => {
    const t = await taskWorld();
    const others = Array.from(
      { length: LINKED_MAX + 2 },
      (_, index) => `0190f000-0000-7000-8000-${String(100000000000 + index)}`,
    );
    t.client
      .on(`GET /v1/orgs/${t.org}/audit`, () => ({
        rows: others.map((other, index) =>
          audit(index + 1, 'task.link', {
            link_id: `l${index}`,
            kind: 'blocks',
            other_task_id: other,
            direction: 'in',
          }),
        ),
        next_before: null,
      }))
      .on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null }));
    for (const other of others) {
      t.client.on(`GET /v1/tasks/${other}`, () => {
        throw new HubError('not_found', 404);
      });
    }
    expect((await loadHistory(t.context, t.org, t.wg, TASK)).unreadable).toHaveLength(LINKED_MAX);
  });
});
