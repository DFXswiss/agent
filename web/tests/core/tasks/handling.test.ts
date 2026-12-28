// How a task is handled (ADR-1012, `core/tasks/handling.ts`): the handling of a row, the overview's column and filter
// of it, the organization's setting (read, saved, refused at a field), the change of a task's handling with the hub's
// reasons of a refusal, the composer's "To-do only" and the capture form's task with its first prompt.
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { SendError } from '../../../src/core/tasks/send';
import {
  chosenHandling,
  fieldsOf,
  FIRST_CHOICE,
  HANDLING_COLUMN,
  handlingFilter,
  handlingRefusal,
  HANDLINGS,
  isHandling,
  loadOrgHandling,
  parseOrgHandling,
  prepareStarted,
  saveOrgHandling,
  setTaskHandling,
  TASK_HANDLING,
  taskHandling,
  taskHandlingOff,
  taskHandlingOn,
  todoMeta,
  viewColumns,
} from '../../../src/core/tasks/handling';
import { createStore } from '../../../src/core/store';
import type { TaskRow } from '../../../src/core/store/slices/tasks';
import { prepareTask } from '../../../src/core/tasks/send';
import { cellValue, DEFAULT_CONFIG, matchesColumns } from '../../../src/core/tasks/table';
import { routeFeature, TASK_HANDLING_ROUTE } from '../../../src/core/work/features';
import { STATE_COLUMN } from '../../../src/core/tasks/workStates';
import { taskRow, taskWorld } from './world';

const SETTINGS = {
  orchestrator_model: 'claude-fable-5-2',
  executor_model: 'claude-opus-5-5',
  session_model: 'claude-opus-5-5',
  default_handling: 'session',
};
const ANSWER = { settings: SETTINGS, defaults: SETTINGS, stored: false, set_at: null };
const PARSED = {
  orchestratorModel: 'claude-fable-5-2',
  executorModel: 'claude-opus-5-5',
  sessionModel: 'claude-opus-5-5',
  defaultHandling: 'session',
};

describe('the handling of a row', () => {
  it('names the three ways in the order of the dialogs, "One session" first chosen', () => {
    expect(HANDLINGS).toEqual(['todo', 'session', 'orchestrator']);
    expect(FIRST_CHOICE).toBe('session');
    expect(TASK_HANDLING).toBe('task_handling');
    expect(HANDLINGS.every(isHandling)).toBe(true);
    for (const value of [undefined, null, '', 'Session', 'auto', 1]) expect(isHandling(value)).toBe(false);
  });

  it("is the hub's value, null for an older hub or an unknown value", () => {
    const row = (handling?: string) => ({ task_id: 't', ...(handling !== undefined && { handling }) }) as TaskRow;
    expect(taskHandling(row('orchestrator'))).toBe('orchestrator');
    expect(taskHandling(row('todo'))).toBe('todo');
    expect(taskHandling(row())).toBeNull();
    expect(taskHandling(row('coordinator'))).toBeNull();
  });

  it('reads the feature switch from the configuration in the store', () => {
    const state = (features: unknown) => ({ config: { config: { features } } }) as never;
    expect([taskHandlingOn(state({ task_handling: true })), taskHandlingOff(state({ task_handling: true }))]).toEqual([
      true,
      false,
    ]);
    expect([taskHandlingOn(state({ task_handling: 'true' })), taskHandlingOff(state({}))]).toEqual([false, true]);
  });
});

describe("the overview's column and filter", () => {
  it('filters by one handling, by none for "any" or an unknown value', () => {
    expect(HANDLING_COLUMN).toBe('handling');
    expect(handlingFilter('orchestrator')).toEqual({ column: 'handling', kind: 'options', values: ['orchestrator'] });
    expect(handlingFilter('')).toEqual({ column: 'handling', kind: 'options', values: [] });
    expect(handlingFilter('x')).toEqual({ column: 'handling', kind: 'options', values: [] });
  });

  it('reads the chosen handling back from the filters', () => {
    expect(chosenHandling([])).toBe('');
    expect(chosenHandling([{ column: 'labels', kind: 'options', values: ['a'] }])).toBe('');
    expect(chosenHandling([handlingFilter('todo')])).toBe('todo');
    expect(chosenHandling([{ column: 'handling', kind: 'options', values: [] }])).toBe('');
    expect(chosenHandling([{ column: 'handling', kind: 'text', text: 'todo' }])).toBe('');
  });

  it("is the value of the table's column of a row", () => {
    const row = (handling?: string) => ({ task_id: 't', ...(handling !== undefined && { handling }) }) as TaskRow;
    const state = createStore().getState();
    expect(cellValue(state, row('orchestrator'), HANDLING_COLUMN)).toBe('orchestrator');
    expect(cellValue(state, row(), HANDLING_COLUMN)).toBeNull();
    expect(matchesColumns(state, row('todo'), [handlingFilter('todo')])).toBe(true);
    expect(matchesColumns(state, row('session'), [handlingFilter('todo')])).toBe(false);
    expect(matchesColumns(state, row(), [handlingFilter('todo')])).toBe(false);
  });

  it('gates its route like every route of a feature', () => {
    expect(TASK_HANDLING_ROUTE).toEqual({ feature: 'task_handling' });
    expect(routeFeature(TASK_HANDLING_ROUTE)).toBe(TASK_HANDLING);
  });

  it('leaves the column out of what a saved view keeps', () => {
    const config = {
      ...DEFAULT_CONFIG,
      columns: ['title', 'handling', 'status'],
      widths: { title: 200, handling: 120 },
      titles: { handling: 'How', status: 'State' },
    };
    expect(viewColumns(config)).toEqual({
      columns: ['title', 'status'],
      widths: { title: 200 },
      titles: { status: 'State' },
    });
    expect(viewColumns(DEFAULT_CONFIG)).toEqual({ columns: DEFAULT_CONFIG.columns, widths: {}, titles: {} });
  });

  it("keeps the column of the task state out of a saved view, as the page's own column (no view_column)", () => {
    const config = {
      ...DEFAULT_CONFIG,
      columns: ['title', STATE_COLUMN, 'status'],
      widths: { [STATE_COLUMN]: 180, title: 200 },
      titles: { [STATE_COLUMN]: 'Now' },
    };
    expect(viewColumns(config)).toEqual({ columns: ['title', 'status'], widths: { title: 200 }, titles: {} });
  });
});

describe("the organization's setting", () => {
  it('reads the setting, the defaults, whether a row exists and when it was set', () => {
    expect(parseOrgHandling(ANSWER)).toEqual({ settings: PARSED, defaults: PARSED, stored: false, setAt: null });
    const stored = parseOrgHandling({
      ...ANSWER,
      settings: { ...SETTINGS, default_handling: 'todo' },
      stored: true,
      set_at: '2026-12-12T10:00:00.000Z',
    });
    expect(stored.settings.defaultHandling).toBe('todo');
    expect(stored.stored).toBe(true);
    expect(stored.setAt).toBe(Date.parse('2026-12-12T10:00:00.000Z'));
  });

  it('refuses an answer that is not of the contract as unavailable', () => {
    const bad = [
      null,
      [],
      { ...ANSWER, stored: 'no' },
      { ...ANSWER, settings: null },
      { ...ANSWER, defaults: { ...SETTINGS, orchestrator_model: '' } },
      { ...ANSWER, settings: { ...SETTINGS, executor_model: 5 } },
      { ...ANSWER, settings: { ...SETTINGS, session_model: undefined } },
      { ...ANSWER, settings: { ...SETTINGS, default_handling: 'auto' } },
      { ...ANSWER, set_at: 'yesterday' },
      { ...ANSWER, set_at: 17 },
      { ...ANSWER, set_at: undefined },
    ];
    for (const body of bad) expect(() => parseOrgHandling(body), JSON.stringify(body)).toThrow(HubError);
  });

  it('reads and saves the preselected working modes, absent for a hub older than the field', async () => {
    const withModes = (modes: unknown) => ({ ...ANSWER, settings: { ...SETTINGS, default_modes: modes } });
    expect(parseOrgHandling(withModes(['coordinator'])).settings.defaultModes).toEqual(['coordinator']);
    expect(parseOrgHandling(withModes([])).settings.defaultModes).toEqual([]);
    expect(parseOrgHandling(ANSWER).settings).not.toHaveProperty('defaultModes');
    for (const bad of ['coordinator', null, [''], [1]])
      expect(() => parseOrgHandling(withModes(bad)), JSON.stringify(bad)).toThrow(HubError);
    const t = await taskWorld();
    const path = `PUT /v1/orgs/${t.org}/task-handling`;
    t.client.on(path, (body) => ({ ...ANSWER, settings: body }));
    const saved = await saveOrgHandling(t.context, t.org, { ...PARSED, defaultModes: ['coordinator'] } as never);
    expect(t.client.of(path)[0]!.body).toEqual({ ...SETTINGS, default_modes: ['coordinator'] });
    expect(saved.settings.defaultModes).toEqual(['coordinator']);
    expect(fieldsOf(new HubError('params_invalid', 400, { pointers: ['/default_modes'] }))).toEqual(['defaultModes']);
  });

  it('reads and saves the values at the hub', async () => {
    const t = await taskWorld();
    const path = `/v1/orgs/${t.org}/task-handling`;
    t.client.on(`GET ${path}`, () => ANSWER);
    t.client.on(`PUT ${path}`, (body) => ({ ...ANSWER, settings: body, stored: true, set_at: '2026-12-12T11:00:00Z' }));
    expect((await loadOrgHandling(t.context, t.org)).settings).toEqual(PARSED);
    const next = { ...PARSED, orchestratorModel: 'claude-opus-5-5', defaultHandling: 'orchestrator' as const };
    const saved = await saveOrgHandling(t.context, t.org, next);
    expect(t.client.of(`PUT ${path}`)[0]!.body).toEqual({
      orchestrator_model: 'claude-opus-5-5',
      executor_model: 'claude-opus-5-5',
      session_model: 'claude-opus-5-5',
      default_handling: 'orchestrator',
    });
    expect(saved).toMatchObject({ settings: next, stored: true });
  });

  it('names the fields a refusal points at, in the order of the form', () => {
    const refused = (detail: unknown) => new HubError('params_invalid', 400, detail);
    expect(fieldsOf(refused({ pointers: ['/session_model', '/orchestrator_model', '/other'] }))).toEqual([
      'orchestratorModel',
      'sessionModel',
    ]);
    expect(fieldsOf(refused({ pointers: ['/default_handling', '/executor_model'] }))).toEqual([
      'executorModel',
      'defaultHandling',
    ]);
    expect(fieldsOf(refused(null))).toEqual([]);
    expect(fieldsOf(refused({ pointers: '/session_model' }))).toEqual([]);
    expect(fieldsOf(new Error('params_invalid'))).toEqual([]);
  });
});

describe("the change of a task's handling", () => {
  it("puts the hub's row into the store", async () => {
    const t = await taskWorld();
    const row = taskRow(t, { handling: 'session' }) as TaskRow;
    t.client.on(`PUT /v1/tasks/${row.task_id}/handling`, (body) => ({
      task: { ...row, handling: (body as { handling: string }).handling },
    }));
    const answer = await setTaskHandling(t.context, row.task_id, 'orchestrator');
    expect(t.client.of(`PUT /v1/tasks/${row.task_id}/handling`)[0]!.body).toEqual({ handling: 'orchestrator' });
    expect(answer.handling).toBe('orchestrator');
    expect(t.store.getState().tasks.tasks[row.task_id]!.handling).toBe('orchestrator');
  });

  it('refuses an answer without the row of the task, and writes nothing after a sign-out', async () => {
    const t = await taskWorld();
    const row = taskRow(t) as TaskRow;
    const route = `PUT /v1/tasks/${row.task_id}/handling`;
    t.client.on(route, () => ({ task: null }));
    await expect(setTaskHandling(t.context, row.task_id, 'todo')).rejects.toThrow(HubError);
    t.client.on(route, () => ({ task: { ...row, task_id: '0190f000-0000-7000-8000-0000000000ff' } }));
    await expect(setTaskHandling(t.context, row.task_id, 'todo')).rejects.toThrow(HubError);
    t.client.on(route, () => null);
    await expect(setTaskHandling(t.context, row.task_id, 'todo')).rejects.toThrow(HubError);
    t.client.on(route, () => {
      t.store.reset();
      return { task: { ...row, handling: 'todo' } };
    });
    expect((await setTaskHandling(t.context, row.task_id, 'todo')).handling).toBe('todo');
    expect(t.store.getState().tasks.tasks[row.task_id]).toBeUndefined();
  });

  it("names the hub's reason of a refusal", () => {
    for (const reason of ['running', 'closed', 'orchestrator', 'analysis', 'started'])
      expect(handlingRefusal(new HubError('conflict', 409, { reason }))).toBe(reason);
    expect(handlingRefusal(new HubError('conflict', 409, { reason: 'other' }))).toBeNull();
    // `profile` counts only with `409 combination_unavailable` (ADR-1012 section 7)
    expect(handlingRefusal(new HubError('combination_unavailable', 409, { reason: 'profile' }))).toBe('profile');
    expect(handlingRefusal(new HubError('conflict', 409, { reason: 'profile' }))).toBeNull();
    expect(handlingRefusal(new HubError('unavailable', 503))).toBeNull();
    expect(handlingRefusal(new Error('conflict'))).toBeNull();
  });
});

describe('a new task', () => {
  it('captures the prompt of "To-do only" as title and description', () => {
    expect(todoMeta('Fix the login')).toEqual({
      title: 'Fix the login',
      description: '',
      githubOrg: '',
      githubRepo: '',
    });
    expect(todoMeta('  Fix the login\n\nIt fails on Safari.')).toEqual({
      title: 'Fix the login',
      description: '  Fix the login\n\nIt fails on Safari.',
      githubOrg: '',
      githubRepo: '',
    });
    expect(todoMeta(`Title\n${'x'.repeat(4090)}`).description).toHaveLength(4096);
    try {
      todoMeta(`Title\n${'x'.repeat(4091)}`);
      expect.unreachable();
    } catch (error) {
      expect(error).toBeInstanceOf(SendError);
      expect((error as SendError).code).toBe('size_exceeded');
    }
  });

  it("sends the composer's handling with the task, and none when the person chose none", async () => {
    const t = await taskWorld();
    const chosen = await prepareTask(t.context, { org: t.org, wg: t.wg, prompt: 'Build', handling: 'orchestrator' });
    expect(chosen.body.handling).toBe('orchestrator');
    const plain = await prepareTask(t.context, { org: t.org, wg: t.wg, prompt: 'Build' });
    expect(plain.body).not.toHaveProperty('handling');
  });

  it('seals the captured fields with the first prompt and the handling', async () => {
    const t = await taskWorld();
    const meta = { title: 'Fix the login', description: 'It fails.', githubOrg: '', githubRepo: '' };
    const prepared = await prepareStarted(t.context, {
      org: t.org,
      wg: t.wg,
      meta,
      handling: 'orchestrator',
      urgency: 'high',
      assigneeId: t.me.id,
      topicId: '0190f000-0000-7000-8000-0000000000e1',
    });
    expect(prepared).toMatchObject({
      org: t.org,
      wg: t.wg,
      prompt: 'Fix the login\n\nIt fails.',
      title: 'Fix the login',
      attachments: [],
    });
    expect(prepared).not.toHaveProperty('placement');
    expect(prepared.body).toMatchObject({
      task_id: prepared.taskId,
      wg_id: t.wg,
      handling: 'orchestrator',
      urgency: 'high',
      assignee_id: t.me.id,
      topic_id: '0190f000-0000-7000-8000-0000000000e1',
    });
    expect(prepared.body.events).toHaveLength(2);
    const plain = await prepareStarted(t.context, { org: t.org, wg: t.wg, meta, handling: 'session' });
    expect(plain.body.handling).toBe('session');
    expect(Object.keys(plain.body).sort()).toEqual(['events', 'handling', 'task_id', 'wg_id']);
    const none = await prepareStarted(t.context, {
      org: t.org,
      wg: t.wg,
      meta,
      handling: 'session',
      assigneeId: null,
      topicId: null,
    });
    expect(none.body).not.toHaveProperty('assignee_id');
    expect(none.body).not.toHaveProperty('topic_id');
  });

  it('refuses a task the user may not write and fields that do not fit', async () => {
    const t = await taskWorld();
    const meta = { title: '', description: '', githubOrg: '', githubRepo: '' };
    await expect(
      prepareStarted(t.context, { org: t.org, wg: 'another-wg', meta: { ...meta, title: 'x' }, handling: 'session' }),
    ).rejects.toMatchObject({ code: 'forbidden' });
    await expect(prepareStarted(t.context, { org: t.org, wg: t.wg, meta, handling: 'session' })).rejects.toMatchObject({
      code: 'request_invalid',
    });
  });
});
