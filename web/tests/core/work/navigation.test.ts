// U-WEB-work-navigation (ADR-906 sections 2 and 10; WM-18): the pure parts of the navigation of work management - what
// a search text of the header is, where a title search leads, the number search through the hub, the preset of "Create"
// from the page, the hub fields that follow a capture, and the parent query of a task not captured yet.
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import type { OwnType } from '../../../src/core/store/slices/work';
import { putTasks, type TaskRow } from '../../../src/core/store/slices/tasks';
import {
  captureFields,
  capturePreset,
  NO_PRESET,
  offeredKey,
  offeredLevel,
  presetFirst,
  TASK_TYPE,
} from '../../../src/core/work/capture';
import { parentQuery } from '../../../src/core/work/parents';
import {
  classifySearch,
  findByNumber,
  heldByNumber,
  numberQuery,
  optionsForm,
  overviewQueryPath,
  overviewSearchPath,
  queryMarked,
  SEARCH_MAX,
} from '../../../src/core/work/search';
import { taskRow, taskWorld } from '../tasks/world';
import { OWN_TYPE, TOPIC } from './fixtures';

const WG2 = '0190f000-0000-7000-8000-0000000000b2';
const TASK = '0190f000-0000-7000-8000-00000000a001';
const OWN: Readonly<Record<string, OwnType>> = {
  [OWN_TYPE]: { level: 'epic' } as OwnType,
  bad: { level: 'nonsense' } as unknown as OwnType,
};

describe('the header search', () => {
  it('tells a key, a number, a title and nothing apart', () => {
    expect(classifySearch('  ', true)).toEqual({ kind: 'empty' });
    expect(classifySearch(' pay-12 ', true)).toEqual({ kind: 'key', prefix: 'PAY', number: 12 });
    // a reader to whom a key is text (invariant 16) searches it as a title
    expect(classifySearch('PAY-12', false)).toEqual({ kind: 'title', text: 'PAY-12' });
    expect(classifySearch('#12', true)).toEqual({ kind: 'number', number: 12 });
    expect(classifySearch('12', false)).toEqual({ kind: 'number', number: 12 });
    expect(classifySearch('#0', true)).toEqual({ kind: 'title', text: '#0' });
    expect(classifySearch('Fix the login', true)).toEqual({ kind: 'title', text: 'Fix the login' });
    expect(classifySearch('x'.repeat(SEARCH_MAX + 5), true)).toEqual({ kind: 'title', text: 'x'.repeat(SEARCH_MAX) });
  });

  it('tells a query from a title: what the parser takes, or a refused text with an operator or a keyword (WM-11b)', () => {
    const query = classifySearch(' status = todo AND assignee = currentUser() ', true);
    expect(query).toMatchObject({ kind: 'query', text: 'status = todo AND assignee = currentUser()' });
    expect(query.kind === 'query' && 'where' in query.parsed).toBe(true);
    expect(classifySearch('ORDER BY created DESC', true)).toMatchObject({ kind: 'query' });
    // a key inside a query is the query's, never the key search
    expect(classifySearch('key = PAY-12', true)).toMatchObject({ kind: 'query', text: 'key = PAY-12' });
    // refused, but meant as a query: an operator, or a keyword written in capitals as a word of its own
    for (const text of ['status = ', 'status != "open', 'title ~', 'urgency IN (high', 'label IS', 'a b ORDER']) {
      const found = classifySearch(text, true);
      expect(found, text).toMatchObject({ kind: 'query', text: text.trim() });
      expect(found.kind === 'query' && 'code' in found.parsed, text).toBe(true);
    }
    // a character no query holds: the text is read word by word
    expect(classifySearch('status = todo ;', true)).toMatchObject({ kind: 'query', parsed: { code: 'character' } });
    expect(classifySearch('Pay ; OR not', true)).toMatchObject({ kind: 'query', parsed: { code: 'character' } });
    // the same words in lower case, a field name alone, or a character of no query without a mark: a title
    for (const text of ['login is broken and slow', 'status page', 'status', 'fix: login; again', 'Café "Ost']) {
      expect(classifySearch(text, true), text).toEqual({ kind: 'title', text });
    }
  });

  it('marks a query by an operator or a keyword in capitals; a lower-case query the parser takes is unmarked', () => {
    // the parser takes these, but they hold no operator and no keyword in capitals: they may as well be titles
    for (const text of ['urgency is empty', 'order by urgency', 'topic in (Payments)', 'this is empty']) {
      const found = classifySearch(text, true);
      expect(found, text).toMatchObject({ kind: 'query', text, marked: false });
      expect(found.kind === 'query' && 'where' in found.parsed, text).toBe(true);
    }
    // the same query with an operator, or with a keyword in capitals, is marked
    expect(classifySearch('urgency = high', true)).toMatchObject({ kind: 'query', marked: true });
    expect(classifySearch('urgency IS EMPTY', true)).toMatchObject({ kind: 'query', marked: true });
    // a refused text is a query only when it is marked
    expect(classifySearch('status = ', true)).toMatchObject({ kind: 'query', marked: true, parsed: { code: 'end' } });
  });

  it('leads a query to the query field of the task overview, in the fragment (WM-11b)', () => {
    expect(overviewQueryPath('org 1', ' status = "In progress" ')).toBe(
      '/o/org%201/tasks#query=status+%3D+%22In+progress%22',
    );
    expect(overviewQueryPath('o', 'z'.repeat(SEARCH_MAX + 1))).toBe(`/o/o/tasks#query=${'z'.repeat(SEARCH_MAX)}`);
    expect(queryMarked('a = b')).toBe(true);
    expect(queryMarked('a and b')).toBe(false);
  });

  it('leads a title to the title search of the task overview, in the fragment', () => {
    expect(overviewSearchPath('org 1', ' login & co ')).toBe('/o/org%201/tasks#q=login+%26+co');
    expect(overviewSearchPath('o', 'y'.repeat(SEARCH_MAX + 1))).toBe(`/o/o/tasks#q=${'y'.repeat(SEARCH_MAX)}`);
    expect(JSON.parse(numberQuery(7))).toEqual({ where: { field: 'number', op: '=', value: 7 } });
  });

  it('says no option in words of its own and counts the others in the plural form of the language', () => {
    for (const locale of ['en', 'de']) {
      expect(optionsForm(0, locale)).toBe('none');
      expect(optionsForm(1, locale)).toBe('one');
      expect(optionsForm(2, locale)).toBe('other');
      expect(optionsForm(1000, locale)).toBe('other');
    }
  });

  it('finds a number among the held rows of the organization only', async () => {
    const t = await taskWorld();
    expect(heldByNumber(t.store.getState(), t.org, 5)).toBeNull();
    putTasks(t.store, [
      taskRow(t, { task_id: TASK, number: 5 }) as TaskRow,
      taskRow(t, { task_id: '0190f000-0000-7000-8000-00000000a002', number: 6, org_id: 'other' }) as TaskRow,
    ]);
    expect(heldByNumber(t.store.getState(), t.org, 5)?.task_id).toBe(TASK);
    expect(heldByNumber(t.store.getState(), t.org, 6)).toBeNull();
  });

  it('finds a number in two requests at most: the count grouped by workgroup, then that workgroup', async () => {
    const t = await taskWorld();
    const row = taskRow(t, { task_id: TASK, number: 5, wg_id: WG2 });
    const counts = `GET /v1/orgs/${t.org}/tasks/counts`;
    const grouped = (values: unknown[]) => ({ total: 1, groups: { field: 'workgroup', values, complete: true } });
    t.client.on(counts, () => grouped([{ value: WG2, count: 1 }]));
    t.client.on(`GET /v1/workgroups/${WG2}/tasks`, () => ({ tasks: [row], next_before: null }));
    expect(await findByNumber(t.context, t.org, 5)).toBe(TASK);
    const counted = new URL(t.client.of(counts)[0]!.target, 'https://x').searchParams;
    expect(JSON.parse(counted.get('query')!)).toEqual(JSON.parse(numberQuery(5)));
    expect(counted.get('group')).toBe('workgroup');
    const asked = new URL(t.client.of(`GET /v1/workgroups/${WG2}/tasks`)[0]!.target, 'https://x').searchParams;
    expect(JSON.parse(asked.get('query')!)).toEqual(JSON.parse(numberQuery(5)));
    expect(asked.get('limit')).toBe('1');
    expect(t.client.calls).toHaveLength(2);
    // no workgroup holds one the reader reads: one request, none
    t.client.on(counts, () => grouped([{ value: null, count: 0 }, 'bad', { value: WG2, count: 0 }]));
    expect(await findByNumber(t.context, t.org, 5)).toBeNull();
    expect(t.client.calls).toHaveLength(3);
    // the workgroup's list answers no row meanwhile: none
    t.client.on(counts, () => grouped([{ value: WG2, count: 1 }]));
    t.client.on(`GET /v1/workgroups/${WG2}/tasks`, () => ({ tasks: [], next_before: null }));
    expect(await findByNumber(t.context, t.org, 5)).toBeNull();
    // an answer out of form and a failure fail the search - never "no such task"
    for (const body of [
      { total: 1 },
      { groups: { field: 'topic', values: [] } },
      { groups: { field: 'workgroup' } },
      null,
    ]) {
      t.client.on(counts, () => body);
      await expect(findByNumber(t.context, t.org, 5)).rejects.toMatchObject({ code: 'unavailable' });
    }
    t.client.on(counts, () => {
      throw new HubError('unavailable', 503);
    });
    await expect(findByNumber(t.context, t.org, 5)).rejects.toMatchObject({ code: 'unavailable' });
  });
});

describe('the preset of "Create"', () => {
  it('takes the workgroup, the topic or the task of the page', async () => {
    const t = await taskWorld();
    const state = () => t.store.getState();
    const preset = (path: string, search = '') => capturePreset(state(), t.org, path, search);
    expect(preset(`/o/${t.org}/w/${t.wg}/all`)).toEqual({ wg: t.wg, topic: null });
    expect(preset(`/o/${t.org}/w/not-an-id`)).toEqual(NO_PRESET);
    expect(preset(`/o/${t.org}/topics/${TOPIC}/board`)).toEqual({ wg: null, topic: TOPIC });
    expect(preset(`/o/${t.org}/topics/all`)).toEqual(NO_PRESET);
    expect(preset(`/o/${t.org}/tasks`, `?topic=${TOPIC}`)).toEqual({ wg: null, topic: TOPIC });
    expect(preset(`/o/${t.org}/tasks/all`, '?topic=nonsense')).toEqual(NO_PRESET);
    expect(preset(`/o/${t.org}/tasks`)).toEqual(NO_PRESET);
    // a task the store does not hold, and one of another organization, preset nothing
    expect(preset(`/o/${t.org}/t/${TASK}`)).toEqual(NO_PRESET);
    putTasks(t.store, [taskRow(t, { task_id: TASK, topic_id: TOPIC }) as TaskRow]);
    expect(preset(`/o/${t.org}/t/${TASK}`)).toEqual({ wg: t.wg, topic: TOPIC });
    putTasks(t.store, [taskRow(t, { task_id: TASK }) as TaskRow]);
    expect(preset(`/o/${t.org}/t/${TASK}/children`)).toEqual({ wg: t.wg, topic: null });
    putTasks(t.store, [taskRow(t, { task_id: TASK, org_id: 'other' }) as TaskRow]);
    expect(preset(`/o/${t.org}/t/${TASK}`)).toEqual(NO_PRESET);
    // another organization's page, another area, and an address that does not decode
    expect(preset(`/o/other/w/${t.wg}`)).toEqual(NO_PRESET);
    expect(preset('/settings')).toEqual(NO_PRESET);
    expect(preset(`/o/${t.org}/pulls`)).toEqual(NO_PRESET);
    expect(preset(`/o/${t.org}/w/%E0%A4%A`)).toEqual(NO_PRESET);
  });

  it('puts the preset workgroup first when it is writable', () => {
    expect(presetFirst(['a', 'b', 'c'], 'c')).toEqual(['c', 'a', 'b']);
    expect(presetFirst(['a', 'b'], 'x')).toEqual(['a', 'b']);
    expect(presetFirst(['a', 'b'], null)).toEqual(['a', 'b']);
  });
});

describe('type and parent of a capture', () => {
  it('knows the level of an offered type', () => {
    expect(offeredLevel(TASK_TYPE, OWN)).toBe('standard');
    expect(offeredLevel({ issue_type: 'epic', type_id: null }, OWN)).toBe('epic');
    expect(offeredLevel({ issue_type: 'subtask', type_id: null }, OWN)).toBe('subtask');
    expect(offeredLevel({ issue_type: 'custom', type_id: OWN_TYPE }, OWN)).toBe('epic');
    // an own type not read, one without a valid level, one without an ID, and a code out of the list: standard
    expect(offeredLevel({ issue_type: 'custom', type_id: 'unread' }, OWN)).toBe('standard');
    expect(offeredLevel({ issue_type: 'custom', type_id: 'bad' }, OWN)).toBe('standard');
    expect(offeredLevel({ issue_type: 'custom', type_id: null }, OWN)).toBe('standard');
    expect(offeredLevel({ issue_type: 'weird', type_id: null }, OWN)).toBe('standard');
    expect(offeredKey({ issue_type: 'custom', type_id: OWN_TYPE })).toBe(`custom ${OWN_TYPE}`);
    expect(offeredKey(TASK_TYPE)).toBe('task ');
  });

  it('writes nothing more for a Task without a parent, else exactly the type and the parent', () => {
    expect(captureFields(TASK_TYPE, null)).toEqual({});
    expect(captureFields(TASK_TYPE, TASK)).toEqual({ parent_id: TASK });
    expect(captureFields({ issue_type: 'bug', type_id: null }, null)).toEqual({ issue_type: 'bug' });
    expect(captureFields({ issue_type: 'custom', type_id: OWN_TYPE }, TASK)).toEqual({
      issue_type: 'custom',
      type_id: OWN_TYPE,
      parent_id: TASK,
    });
    // WM-22: the start and the due date the form names, in the same write
    expect(captureFields(TASK_TYPE, null, { start: '2027-01-04', due: null })).toEqual({ start_date: '2027-01-04' });
    expect(
      captureFields({ issue_type: 'epic', type_id: null }, null, { start: '2027-01-04', due: '2027-01-31' }),
    ).toEqual({ issue_type: 'epic', start_date: '2027-01-04', due_date: '2027-01-31' });
    expect(captureFields(TASK_TYPE, null, { start: null, due: null })).toEqual({});
    // WM-21: the sprint and the story points the form names, each alone and zero points as well
    const none = { start: null, due: null };
    expect(captureFields(TASK_TYPE, null, none, { sprint: TOPIC, points: null })).toEqual({ sprint_id: TOPIC });
    expect(captureFields(TASK_TYPE, null, none, { sprint: null, points: 0 })).toEqual({ points: 0 });
  });

  it('asks for the tasks one level above without a task to leave out', () => {
    expect(JSON.parse(parentQuery(null, 'epic', {}))).toEqual({
      where: { field: 'type', op: 'in', values: ['epic'] },
    });
    expect(JSON.parse(parentQuery(null, 'epic', {}, 4))).toEqual({
      where: {
        and: [
          { field: 'type', op: 'in', values: ['epic'] },
          { field: 'number', op: '=', value: 4 },
        ],
      },
    });
    expect(JSON.parse(parentQuery(TASK, 'standard', {})).where.and[0]).toEqual({
      field: 'task',
      op: '!=',
      value: TASK,
    });
  });
});
