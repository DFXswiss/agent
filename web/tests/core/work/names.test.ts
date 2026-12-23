// U-WEB-work-names (ADR-906 sections 1, 2 and 12; WM-06): the sealed names the shared parts show - the key prefix of a
// topic, the name of an own type and the names of a workflow's statuses, the newest verified event of each object in
// its contract - and who may open them (invariant 16), with the key, status and type a part shows for each reader.
import { describe, expect, it } from 'vitest';
import { createStore } from '../../../src/core/store';
import { keyedTitle, selectTaskLabel, taskWords } from '../../../src/core/work/label';
import {
  loadWorkNames,
  NAME_PAGES,
  orgSealed,
  selectWorkNames,
  topicsOfPrefix,
  type WorkNames,
} from '../../../src/core/work/names';
import {
  hasWorkFields,
  rowCategory,
  statusLabel,
  taskLabel,
  typeLabel,
  type WorkRow,
} from '../../../src/core/work/naming';
import { taskRow, taskWorld } from '../tasks/world';
import { names, OTHER_TOPIC, OWN_TYPE, putSealed, sealed, setSwitch, STATUS, TOPIC, WORKFLOW } from './fixtures';

const ORG = 'org-1';

function stored(): WorkNames {
  const store = createStore();
  putSealed(store, ORG, names(ORG));
  return selectWorkNames(ORG)(store.getState());
}

describe('the sealed names of an organization', () => {
  it('takes the newest verified event of each object', () => {
    const found = stored();
    expect(found.keys.get(TOPIC)).toEqual({ key: 'SEC', former: ['OPS'] });
    expect(found.types.get(OWN_TYPE)).toBe('Research spike');
    expect(found.statuses.get(STATUS)).toBe('In review');
    // the same object while the events do not change
    const store = createStore();
    putSealed(store, ORG, names(ORG));
    expect(selectWorkNames(ORG)(store.getState())).toBe(selectWorkNames(ORG)(store.getState()));
    expect(selectWorkNames('none')(store.getState()).keys.size).toBe(0);
  });

  it('takes no body out of its contract and no event that did not verify', () => {
    const store = createStore();
    putSealed(store, ORG, [
      sealed(ORG, 1, 'topic.key', TOPIC, { key: 'SEC', former_keys: [] }),
      // out of form: the earlier profile stays
      sealed(ORG, 2, 'topic.key', TOPIC, { key: 'sec', former_keys: [] }),
      sealed(ORG, 3, 'topic.key', TOPIC, { key: 'ABC', former_keys: 'OPS' }),
      sealed(ORG, 4, 'topic.key', TOPIC, { key: 'ABC', former_keys: ['ABC'] }),
      sealed(ORG, 5, 'topic.key', TOPIC, { key: 'ABC', former_keys: Array.from({ length: 11 }, (_, i) => `K${i}`) }),
      // former prefixes that repeat, and a field the contract does not name (`taskkeys.fits`)
      sealed(ORG, 16, 'topic.key', TOPIC, { key: 'ABC', former_keys: ['OPS', 'OPS'] }),
      sealed(ORG, 17, 'topic.key', TOPIC, { key: 'ABC', former_keys: [], extra: 1 }),
      sealed(ORG, 6, 'topic.key', TOPIC, null),
      sealed(ORG, 7, 'topic.key', TOPIC, { key: 'NEW', former_keys: [] }, 'locked'),
      sealed(ORG, 8, 'type.profile', OWN_TYPE, { name: '' }),
      sealed(ORG, 9, 'type.profile', OWN_TYPE, { name: 'two\nlines' }),
      sealed(ORG, 10, 'type.profile', OWN_TYPE, null),
      sealed(ORG, 11, 'workflow.profile', WORKFLOW, { name: 'Flow', statuses: { [STATUS]: 'x'.repeat(61) } }),
      sealed(ORG, 12, 'workflow.profile', WORKFLOW, { statuses: {} }),
      sealed(ORG, 13, 'workflow.profile', WORKFLOW, { name: 'Flow', statuses: [] }),
      sealed(ORG, 14, 'workflow.profile', WORKFLOW, {
        name: 'Flow',
        statuses: Object.fromEntries(Array.from({ length: 101 }, (_, i) => [`s${i}`, 'S'])),
      }),
      sealed(ORG, 15, 'task.meta', TOPIC, { title: 'not a name' }),
    ]);
    const found = selectWorkNames(ORG)(store.getState());
    expect(found.keys.get(TOPIC)).toEqual({ key: 'SEC', former: [] });
    expect(found.types.size).toBe(0);
    expect(found.statuses.size).toBe(0);
  });

  it('finds the topics of a prefix, the current holders before the former ones', () => {
    const store = createStore();
    putSealed(store, ORG, [
      sealed(ORG, 1, 'topic.key', TOPIC, { key: 'SEC', former_keys: ['OPS'] }),
      sealed(ORG, 2, 'topic.key', OTHER_TOPIC, { key: 'OPS', former_keys: [] }),
    ]);
    const found = selectWorkNames(ORG)(store.getState());
    expect(topicsOfPrefix(found, 'OPS')).toEqual({ current: [OTHER_TOPIC], former: [TOPIC] });
    expect(topicsOfPrefix(found, 'SEC')).toEqual({ current: [TOPIC], former: [] });
    expect(topicsOfPrefix(found, 'NONE')).toEqual({ current: [], former: [] });
  });

  it('pulls the three kinds of the organization once per sign-in', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
    await loadWorkNames(t.context, t.org);
    await loadWorkNames(t.context, t.org);
    const calls = t.client.of(`GET /v1/scopes/${t.org}/events`);
    expect(calls).toHaveLength(1);
    expect(decodeURIComponent(calls[0]!.target)).toContain('kinds=topic.key,type.profile,workflow.profile');
    expect(NAME_PAGES).toBe(5);
  });
});

describe('who may open the names (invariant 16)', () => {
  it('is a member whose verified log gives the organization scope', async () => {
    const t = await taskWorld();
    expect(orgSealed(t.org)(t.store.getState())).toBe(true);
    // another organization, a person who is not signed in, a log not verified yet
    expect(orgSealed('another')(t.store.getState())).toBe(false);
    t.store.update('me', (me) => ({ ...me, userId: null }));
    expect(orgSealed(t.org)(t.store.getState())).toBe(false);
    expect(orgSealed(t.org)(createStore().getState())).toBe(false);
  });
});

describe('what a part shows of a task', () => {
  const base = { task_id: 't', org_id: ORG, wg_id: 'w', number: 42 } as unknown as WorkRow;

  it('names a task by its key, else by its handle, and by its handle for a reader without the names', () => {
    const found = stored();
    const keyed = { ...base, key: { topic_id: TOPIC, number: 12 } } as WorkRow;
    expect(taskLabel(keyed, found)).toEqual({ kind: 'key', text: 'SEC-12', prefix: 'SEC', number: 12 });
    expect(taskLabel(keyed, null)).toEqual({ kind: 'handle', text: '#42' });
    // a topic without keys, a prefix not read, a number out of form
    expect(taskLabel({ ...base, key: null } as WorkRow, found)).toEqual({ kind: 'handle', text: '#42' });
    expect(taskLabel({ ...base, key: { topic_id: OTHER_TOPIC, number: 3 } } as WorkRow, found).kind).toBe('handle');
    expect(taskLabel({ ...base, key: { topic_id: TOPIC, number: 0 } } as WorkRow, found).kind).toBe('handle');
    expect(taskLabel({ ...base, number: undefined } as unknown as WorkRow, found)).toEqual({ kind: 'none' });
  });

  it('shows a status by its own name, else by its category', () => {
    const found = stored();
    expect(statusLabel({ ...base, status: 'inProgress', status_id: STATUS } as WorkRow, found)).toEqual({
      category: 'inProgress',
      name: 'In review',
    });
    expect(statusLabel({ ...base, status: 'inProgress', status_id: STATUS } as WorkRow, null)).toEqual({
      category: 'inProgress',
      name: null,
    });
    expect(statusLabel({ ...base, status: 'todo', status_id: null } as WorkRow, found).name).toBeNull();
    expect(statusLabel({ ...base, status: 'todo', status_id: 'unknown' } as WorkRow, found).name).toBeNull();
    // an older hub: the state decides (closed is completed, every other state begun)
    expect(rowCategory({ ...base, state: 'closed' } as WorkRow)).toBe('completed');
    expect(rowCategory({ ...base, state: 'working' } as WorkRow)).toBe('inProgress');
    expect(rowCategory({ ...base, status: 'odd', state: 'working' } as WorkRow)).toBe('inProgress');
  });

  it('shows a built-in type by its own icon and an own type by its icon, name and colour', () => {
    const found = stored();
    expect(typeLabel({ ...base, issue_type: 'bug' } as WorkRow, null, found)).toEqual({
      icon: 'bug',
      builtIn: 'bug',
      name: null,
      color: null,
      level: 'standard',
    });
    // a row that names no type is a Task
    expect(typeLabel(base, null, found)).toMatchObject({ icon: 'task', builtIn: 'task' });
    const own = { level: 'epic', icon: 'research', color: 'purple' };
    const custom = { ...base, issue_type: 'custom', type_id: OWN_TYPE } as WorkRow;
    expect(typeLabel(custom, own, found)).toEqual({
      icon: 'research',
      builtIn: 'epic',
      name: 'Research spike',
      color: 'purple',
      level: 'epic',
    });
    // a reader without the names: the built-in label of the level, with the type's own icon
    expect(typeLabel(custom, own, null)).toMatchObject({ icon: 'research', builtIn: 'epic', name: null });
    // an own type whose name is not read: the built-in label of its level
    expect(typeLabel({ ...custom, type_id: 'unread' } as WorkRow, own, found)).toMatchObject({ name: null });
    // the own type not read yet: a standard task
    expect(typeLabel(custom, null, found)).toMatchObject({ icon: 'task', builtIn: 'task', level: 'standard' });
    expect(
      typeLabel({ ...custom, type_id: null } as WorkRow, { ...own, level: 'odd', icon: 'odd' }, found),
    ).toMatchObject({ icon: 'task', name: null, level: 'standard' });
  });

  it('knows a row with the work fields', () => {
    expect(hasWorkFields(base)).toBe(false);
    expect(hasWorkFields({ ...base, issue_type: 'task' } as WorkRow)).toBe(true);
    expect(hasWorkFields({ ...base, key: null } as WorkRow)).toBe(true);
  });
});

describe('a task named in a text', () => {
  it('puts the key before the title while work management is on, for a reader of the names', async () => {
    const t = await taskWorld();
    putSealed(t.store, t.org, names(t.org));
    const row = taskRow(t, { task_id: 'a', number: 7, key: { topic_id: TOPIC, number: 12 } });
    t.store.update('tasks', (state) => ({ ...state, tasks: { ...state.tasks, a: row } }));
    // off: the title alone
    setSwitch(t.store, false);
    expect(selectTaskLabel(row)(t.store.getState())).toBeNull();
    expect(keyedTitle(t.store.getState(), 'a', 'Fix it')).toBe('Fix it');
    setSwitch(t.store, true);
    expect(keyedTitle(t.store.getState(), 'a', 'Fix it')).toBe('SEC-12 Fix it');
    expect(keyedTitle(t.store.getState(), 'unknown', 'Fix it')).toBe('Fix it');
    expect(taskWords(t.store.getState(), row, 'Untitled')).toBe('SEC-12 Untitled');
    const title = sealed(t.wg, 1, 'task.meta', 'unused', { title: 'Fix the login' });
    putSealed(t.store, t.wg, [{ ...title, header: { ...title.header!, task: 'a', author: t.me.id } }]);
    expect(taskWords(t.store.getState(), row, 'Untitled')).toBe('SEC-12 Fix the login');
    // a reader without the organization's names: the handle
    t.store.update('me', (me) => ({ ...me, userId: null }));
    expect(keyedTitle(t.store.getState(), 'a', 'Fix it')).toBe('#7 Fix it');
    // a row with neither key nor number
    const bare = taskRow(t, { task_id: 'b' });
    t.store.update('tasks', (state) => ({ ...state, tasks: { ...state.tasks, b: bare } }));
    expect(keyedTitle(t.store.getState(), 'b', 'Plain')).toBe('Plain');
  });
});
