// U-WEB-tasks (ADR-641): the model of a task – the list `GET /v1/orgs/{org}/models` checked like the other reads of the
// hub (the fixture itself against contracts/api/org-models.response.json), malformed rows left out and a malformed
// answer `unavailable`; what a picker says of each model and whether it may be chosen; the labels of the hub; and
// `PUT /v1/tasks/{task}/model` with the task row following.
import { readFileSync } from 'node:fs';
import { Ajv2020 } from 'ajv/dist/2020.js';
import { describe, expect, it } from 'vitest';
import {
  loadOrgModels,
  modelLabel,
  modelState,
  offeredModel,
  type OrgModels,
  parseOrgModels,
  selectable,
  setTaskModel,
  withheldModel,
} from '../../../src/core/tasks/models';
import { putTasks, type TaskRow } from '../../../src/core/store/slices/tasks';
import { access, LATER, model, MODELS, summary, UNTIL } from './models-fixtures';
import { taskRow, taskWorld } from './world';

const contract = (path: string): object =>
  JSON.parse(readFileSync(new URL(`../../../../contracts/${path}`, import.meta.url), 'utf8')) as object;

const codeOf = (run: () => unknown) => {
  try {
    run();
  } catch (error) {
    return (error as { code: string }).code;
  }
  return 'none';
};

const OPUS = MODELS.models[0]!;

describe('the fixture', () => {
  it('is an answer the contract allows', () => {
    const ajv = new Ajv2020({ strict: false });
    ajv.addSchema(contract('common.json'));
    const valid = ajv.compile(contract('api/org-models.response.json'));
    expect(valid(MODELS), JSON.stringify(valid.errors)).toBe(true);
  });
});

describe('parseOrgModels', () => {
  it('reads the default, the models in the order of the hub and the withheld models', () => {
    const found = parseOrgModels(MODELS);
    expect(found.default).toEqual({ access: 'subscription', modelId: null });
    expect(found.models.map((item) => item.modelId)).toEqual([
      'claude-opus-5-5',
      'claude-fable-5-2',
      'claude-sonnet-4-6',
      'claude-haiku-4-5',
      'claude-opus-4-5',
    ]);
    expect(found.models[1]).toEqual({
      modelId: 'claude-fable-5-2',
      label: 'Fable 5.2',
      retires: null,
      available: false,
      state: 'quota_used_up',
      until: Date.parse(UNTIL),
      selectable: true,
      access: [
        { kind: 'subscription', available: false, reason: 'quota_used_up', until: Date.parse(LATER) },
        { kind: 'operator', available: false, reason: 'quota_used_up', until: Date.parse(UNTIL) },
        { kind: 'api_key', available: false, reason: 'no_access', until: null },
        { kind: 'platform', available: false, reason: 'not_offered', until: null },
      ],
    });
    expect(found.models[2]!.retires).toBe('2027-02-15');
    expect(found.withheld).toEqual([
      { modelId: 'claude-mythos-1', label: 'Mythos 1', reason: 'verified_organizations_only' },
      { modelId: 'claude-opus-4-1', label: 'Opus 4.1', reason: 'retired' },
    ]);
    // a named default model, and `auto` of the settings (the contract names only concrete accesses)
    expect(
      parseOrgModels({ ...MODELS, default: { model_access: 'auto', model_id: 'claude-opus-5-5' } }).default,
    ).toEqual({ access: 'auto', modelId: 'claude-opus-5-5' });
  });

  it('leaves malformed rows out', () => {
    const extra = (models: unknown[], withheld: unknown[]) =>
      parseOrgModels({ ...MODELS, models: [OPUS, ...models], withheld });
    const broken = [
      'x',
      { ...OPUS, model_id: '' },
      { ...OPUS, label: 3 },
      { ...OPUS, retires: 20270101 },
      { ...OPUS, retires: '1 Jan 2027' },
      { ...OPUS, available: 'yes' },
      { ...OPUS, state: 'tired' },
      { ...OPUS, until: 'soon' },
      { ...OPUS, selectable: 'yes' },
      { ...OPUS, access: null },
      { ...OPUS, access: ['x'] },
      { ...OPUS, access: [{ ...access('subscription', null), kind: 'browser' }] },
      { ...OPUS, access: [{ ...access('subscription', null), available: 1 }] },
      { ...OPUS, access: [access('subscription', 'tired' as never)] },
      { ...OPUS, access: [{ ...access('subscription', 'quota_used_up'), until: 5 }] },
      { ...OPUS, access: [access('subscription', 'quota_used_up', 'soon')] },
    ];
    expect(extra(broken, ['x', { model_id: 'm', label: 'M', reason: 'hidden' }]).models).toHaveLength(1);
    expect(extra([], [{ model_id: '', label: 'M', reason: 'retired' }]).withheld).toEqual([]);
    // absent `retires`, `reason` and `until` read as none
    const { retires: _r, ...plain } = OPUS;
    const found = offeredModel({ ...plain, access: [{ kind: 'platform', available: true }] });
    expect(found).toMatchObject({ retires: null, access: [{ kind: 'platform', reason: null, until: null }] });
    expect(offeredModel(null)).toBeNull();
    expect(withheldModel(null)).toBeNull();
  });

  it('reads when the hub computed the list', () => {
    // a hub of an older release names no time, one that stores the list names it, null while it has stored none
    expect('computedAt' in parseOrgModels(MODELS)).toBe(false);
    expect(parseOrgModels({ ...MODELS, computed_at: UNTIL }).computedAt).toBe(Date.parse(UNTIL));
    const none = parseOrgModels({ default: MODELS.default, models: [], withheld: [], computed_at: null });
    expect(none).toEqual({
      default: { access: 'subscription', modelId: null },
      models: [],
      withheld: [],
      computedAt: null,
    });
  });

  it('refuses a malformed answer', () => {
    for (const broken of [
      null,
      { ...MODELS, default: null },
      { ...MODELS, models: null },
      { ...MODELS, withheld: 'x' },
      { ...MODELS, default: { model_access: '', model_id: null } },
      { ...MODELS, default: { model_access: 'subscription', model_id: 7 } },
      { ...MODELS, computed_at: 'soon' },
      { ...MODELS, computed_at: 7 },
    ]) {
      expect(codeOf(() => parseOrgModels(broken))).toBe('unavailable');
    }
  });

  it('loads the answer of the hub', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/orgs/${t.org}/models`, () => MODELS);
    expect((await loadOrgModels(t.context, t.org)).models).toHaveLength(5);
    // a hub of an older release has no such route
    await expect(loadOrgModels(t.context, 'other')).rejects.toMatchObject({ code: 'not_found' });
  });
});

describe('what a picker says of a model', () => {
  const list: OrgModels = parseOrgModels(MODELS);
  const [opus, fable, sonnet, haiku, old] = list.models;

  it('names the state and whether it may be chosen', () => {
    expect(modelState(opus!)).toEqual({ kind: 'available' });
    // used up on every access that serves it: selectable, the task waits for the earliest release
    expect(modelState(fable!)).toEqual({ kind: 'quota_used_up', until: Date.parse(UNTIL) });
    expect(modelState(sonnet!)).toEqual({ kind: 'quota_used_up', until: null });
    // an access would offer it, the person has none; no access offers it at all
    expect(modelState(haiku!)).toEqual({ kind: 'no_access' });
    expect(modelState(old!)).toEqual({ kind: 'not_offered' });
    // the hub's result, never one of the client's own (KONZEPT E-58): the accesses are not read for it
    const hub = offeredModel({ ...MODELS.models[0]!, ...summary('not_offered') })!;
    expect([modelState(hub), selectable(hub)]).toEqual([{ kind: 'not_offered' }, false]);
    // an access the person's access setting does not use (the hub's reason and state)
    const barred = offeredModel(
      model(
        'm',
        'M',
        [access('subscription', 'not_preferred'), access('platform', 'no_access')],
        summary('not_preferred'),
      ),
    )!;
    expect([barred.access[0]!.reason, modelState(barred), selectable(barred)]).toEqual([
      'not_preferred',
      { kind: 'not_preferred' },
      false,
    ]);
    expect([opus, fable, sonnet, haiku, old].map((item) => selectable(item!))).toEqual([
      true,
      true,
      true,
      false,
      false,
    ]);
  });

  it('takes the labels of the hub', () => {
    expect(modelLabel(list, 'claude-fable-5-2')).toBe('Fable 5.2');
    expect(modelLabel(list, 'claude-opus-4-1')).toBe('Opus 4.1');
    expect(modelLabel(list, 'claude-unknown-1-0')).toBeNull();
    expect(modelLabel(null, 'claude-fable-5-2')).toBeNull();
    // a row of `model` is what the list reads
    expect(offeredModel(model('m', 'M', [access('platform', null)]))?.available).toBe(true);
  });
});

describe('setTaskModel', () => {
  it("chooses and clears the task's model and updates a known row", async () => {
    const t = await taskWorld();
    const row = taskRow(t) as TaskRow;
    const task = row.task_id;
    t.client.on(`PUT /v1/tasks/${task}/model`, () => ({}));
    await setTaskModel(t.context, task, 'claude-opus-5-5');
    expect(t.store.getState().tasks.tasks[task]).toBeUndefined();
    putTasks(t.store, [row]);
    await setTaskModel(t.context, task, 'claude-opus-5-5');
    expect(t.store.getState().tasks.tasks[task]?.model_id).toBe('claude-opus-5-5');
    await setTaskModel(t.context, task, null);
    expect(t.store.getState().tasks.tasks[task]?.model_id).toBeNull();
    expect(t.client.of(`PUT /v1/tasks/${task}/model`).map((call) => call.body)).toEqual([
      { model_id: 'claude-opus-5-5' },
      { model_id: 'claude-opus-5-5' },
      { model_id: null },
    ]);
    // a sign-out while the change runs writes nothing into the next user's store
    t.client.on(`PUT /v1/tasks/${task}/model`, () => {
      t.store.reset();
      return {};
    });
    putTasks(t.store, [row]);
    await setTaskModel(t.context, task, 'claude-opus-5-5');
    expect(t.store.getState().tasks.tasks[task]).toBeUndefined();
  });

  it('refuses a malformed answer and passes refusals of the hub on', async () => {
    const t = await taskWorld();
    const task = (taskRow(t) as TaskRow).task_id;
    t.client.on(`PUT /v1/tasks/${task}/model`, () => null);
    await expect(setTaskModel(t.context, task, 'claude-opus-5-5')).rejects.toMatchObject({ code: 'unavailable' });
    await expect(setTaskModel(t.context, 'other', null)).rejects.toMatchObject({ code: 'not_found' });
  });
});
