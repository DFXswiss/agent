// The agent combination of a task in the core (ADR-1027, `src/core/tasks/combination.ts`): the feature switch, the
// form of a triple and a combination, the hub's default and list of a workgroup, the default's change, the pinned
// combination of a task row, the models of a family, the request body of a task, and the detail of a failure
// `combination_unavailable` from a refused send, a session row and a status event.
import { readFileSync } from 'node:fs';
import { Ajv2020 } from 'ajv/dist/2020.js';
import { describe, expect, it } from 'vitest';
import type { PlatformConfig } from '../../../src/core/config/check';
import { errorOf, HubError } from '../../../src/core/net/signedFetch';
import { createStore } from '../../../src/core/store';
import { setConfig } from '../../../src/core/store/slices/config';
import { putTasks, type TaskRow } from '../../../src/core/store/slices/tasks';
import { SUBSCRIPTIONS } from '../../../src/core/subscriptions/kinds';
import {
  accessPage,
  askedAccess,
  automaticModels,
  combinationBody,
  combinationKey,
  combinationOf,
  CONNECT_KEY,
  familyModels,
  failureDetail,
  loadAgentSetup,
  missesAccess,
  multiAgentOn,
  fullProgram,
  programOf,
  terminalTab,
  parseAgentSetup,
  sameTriple,
  heldFor,
  offered,
  sendErrorDetail,
  sessionDetail,
  sessionUnavailable,
  setAgentDefault,
  taskCombination,
  tripleOf,
  unpinnedModels,
} from '../../../src/core/tasks/combination';
import { type OrgModels, parseOrgModels, setTaskModel } from '../../../src/core/tasks/models';
import { prepareTask } from '../../../src/core/tasks/send';
import older from '../../../../contracts/fixtures/api/config.response/valid/basic.json';
import FAMILIES from '../../../../contracts/fixtures/api/org-models.response/valid/families.json';
import { access, model as modelRow, MODELS, summary, UNTIL } from './models-fixtures';
import { taskRow, taskWorld } from './world';

/** The further model of DFX access the catalog gained on 2026-12-31. */
const FLASH_1214 = 'deepseek/deepseek-v4.1-flash-1214';

const CLAUDE = { agent_program: 'claude-code', provider_family: 'claude', access_kind: 'subscription' };
const DFX = { agent_program: 'claude-code', provider_family: 'openrouter', access_kind: 'platform' };
const CODEX = { agent_program: 'codex-app-server', provider_family: 'openai', access_kind: 'api_key' };
const AGY = { agent_program: 'antigravity-cli', provider_family: 'google', access_kind: 'subscription' };
const config = (features: unknown) => ({ ...older, features }) as PlatformConfig;
const contract = (path: string): object =>
  JSON.parse(readFileSync(new URL(`../../../../contracts/${path}`, import.meta.url), 'utf8')) as object;
function contractAjv() {
  const ajv = new Ajv2020({ strict: false });
  ajv.addSchema(contract('common.json'));
  return ajv;
}

describe('the feature switch multi_agent', () => {
  it('is on only where the hub says true', () => {
    const store = createStore();
    expect(multiAgentOn(store.getState())).toBe(false);
    setConfig(store, config({ multi_agent: true }));
    expect(multiAgentOn(store.getState())).toBe(true);
    setConfig(store, config({ multi_agent: false, work_management: true }));
    expect(multiAgentOn(store.getState())).toBe(false);
    setConfig(store, older as PlatformConfig);
    expect(multiAgentOn(store.getState())).toBe(false);
  });
});

describe('the form of a combination', () => {
  it('takes a triple of three texts and nothing else', () => {
    expect(tripleOf({ ...CODEX, extra: 1 })).toEqual(CODEX);
    for (const value of [
      null,
      'x',
      [],
      { ...CODEX, agent_program: '' },
      { ...CODEX, provider_family: 1 },
      { ...CODEX, access_kind: null },
    ])
      expect(tripleOf(value)).toBeNull();
  });

  it('takes a model as text, null or absent', () => {
    expect(combinationOf({ ...CODEX, model_id: 'gpt-x' })).toEqual({ ...CODEX, model_id: 'gpt-x' });
    expect(combinationOf({ ...CODEX, model_id: null })).toEqual({ ...CODEX, model_id: null });
    expect(combinationOf(CODEX)).toEqual({ ...CODEX, model_id: null });
    expect(combinationOf({ ...CODEX, model_id: '' })).toBeNull();
    expect(combinationOf({ ...CODEX, model_id: 5 })).toBeNull();
    expect(combinationOf({ agent_program: 'x' })).toBeNull();
  });

  it('keys and compares triples', () => {
    expect(combinationKey(CODEX)).toBe('codex-app-server/openai/api_key');
    expect(sameTriple(CODEX, { ...CODEX, model_id: 'm' } as never)).toBe(true);
    expect(sameTriple(CODEX, { ...CODEX, access_kind: 'subscription' })).toBe(false);
    expect(sameTriple(CODEX, { ...CODEX, provider_family: 'google' })).toBe(false);
    expect(sameTriple(CODEX, { ...CODEX, agent_program: 'claude-code' })).toBe(false);
    expect(sameTriple(null, CODEX)).toBe(false);
    expect(sameTriple(CODEX, null)).toBe(false);
  });

  it('builds the body of the four fields and nothing more', () => {
    expect(combinationBody({ ...CODEX, model_id: null, extra: 1 } as never)).toEqual({ ...CODEX, model_id: null });
  });
});

describe('the agents of a workgroup', () => {
  it('reads the default and the allowed rows with their held in the hub order, dropping malformed rows and repeats', () => {
    const setup = parseAgentSetup({
      devices: [],
      agent_default: { ...CLAUDE, model_id: 'claude-opus-5-5' },
      agent_combinations: [
        { ...CLAUDE, held: null },
        DFX,
        { agent_program: 'x' },
        { ...CODEX, held: 5 },
        { ...CODEX, held: '' },
        CODEX,
        { ...CODEX },
        { ...AGY, held: 'owner_decision_open' },
        null,
      ],
    });
    expect(setup).toEqual({
      default: { ...CLAUDE, model_id: 'claude-opus-5-5' },
      currentAccess: false,
      automatic: false,
      combinations: [
        { ...CLAUDE, held: null },
        { ...DFX, held: null },
        { ...CODEX, held: null },
        { ...AGY, held: 'owner_decision_open' },
      ],
    });
    expect(setup.combinations.map(offered)).toEqual([true, true, true, false]);
  });

  it('reads the contract fixture of the hub (agent_default and agent_combinations with held)', () => {
    const fixture = contract('fixtures/api/workgroup-agent-default-put.response/valid/basic.json');
    const setup = parseAgentSetup(fixture);
    expect(setup.default).toEqual({ ...CODEX, model_id: null });
    expect(setup.automatic).toBe(true); // `agent_program_choice`, whatever default is stored
    // the owner decision of 2026-12-14: the second program's subscription is no longer held, the third's still is
    expect(setup.combinations.map((row) => row.held)).toEqual([null, null, 'owner_decision_open']);
    expect(heldFor(setup, 'google', 'subscription')).toBe('owner_decision_open');
    expect(heldFor(setup, 'claude', 'subscription')).toBeNull();
    expect(heldFor(setup, 'openai', 'subscription')).toBeNull();
    // one row of a family and kind that can be chosen: not held
    expect(
      heldFor({ ...setup, combinations: [...setup.combinations, { ...AGY, held: null }] }, 'google', 'subscription'),
    ).toBeNull();
  });

  it.each([
    ['auto', true],
    ['auto', false], // a hub that does not say that it chooses the program, whatever its default is called
    ['claude-code', false], // a hub of an older release: its migrated default runs the first program
  ])("reads the migrated default %s as the creator's current access (chooses: %s)", (program, automatic) => {
    const migrated = {
      agent_program: program,
      provider_family: null,
      access_kind: null,
      model_id: null,
      set_by: null,
      set_at: null,
    };
    const valid = contractAjv()
      .addSchema(contract('api/objects.json'))
      .getSchema('https://agent.dfx.swiss/contracts/api/objects.json#/$defs/agent_default')!;
    expect(valid(migrated), JSON.stringify(valid.errors)).toBe(true);
    const said = automatic ? { agent_program_choice: true } : {};
    expect(parseAgentSetup({ agent_default: migrated, ...said })).toEqual({
      default: null,
      currentAccess: true,
      automatic,
      combinations: [],
    });
    // only both parts null are the migrated default
    expect(parseAgentSetup({ agent_default: { ...migrated, access_kind: 'api_key' } }).currentAccess).toBe(false);
    expect(parseAgentSetup({ agent_default: { ...migrated, provider_family: 'claude' } }).currentAccess).toBe(false);
    expect(parseAgentSetup({ agent_default: { ...migrated, agent_program: null } }).currentAccess).toBe(false);
  });

  it('reads an older hub without either part as no default and no row', () => {
    expect(parseAgentSetup({ devices: [] })).toEqual({
      default: null,
      currentAccess: false,
      automatic: false,
      combinations: [],
    });
    expect(parseAgentSetup({ agent_default: 'x', agent_combinations: 'y' })).toEqual({
      default: null,
      currentAccess: false,
      automatic: false,
      combinations: [],
    });
    expect(() => parseAgentSetup(null)).toThrow(HubError);
  });

  it('asks GET /v1/workgroups/{wg} each time (no cache)', async () => {
    const t = await taskWorld();
    let round = 0;
    t.client.on(`GET /v1/workgroups/${t.wg}`, () => {
      round += 1;
      return {
        agent_default: { ...(round === 1 ? CLAUDE : CODEX), model_id: null },
        agent_combinations: [CLAUDE, CODEX],
      };
    });
    expect((await loadAgentSetup(t.context, t.wg)).default).toEqual({ ...CLAUDE, model_id: null });
    expect((await loadAgentSetup(t.context, t.wg)).default).toEqual({ ...CODEX, model_id: null });
    expect(t.client.of(`GET /v1/workgroups/${t.wg}`)).toHaveLength(2);
  });

  it('saves the default with PUT …/agent-default and returns what the hub stored', async () => {
    const t = await taskWorld();
    const path = `PUT /v1/workgroups/${t.wg}/agent-default`;
    t.client.on(path, (body) => ({ agent_default: { ...(body as object), model_id: 'stored-model' } }));
    expect(await setAgentDefault(t.context, t.wg, { ...CODEX, model_id: null })).toEqual({
      ...CODEX,
      model_id: 'stored-model',
    });
    expect(t.client.of(path)[0]!.body).toEqual({ ...CODEX, model_id: null });
    // the hub may answer the object itself
    t.client.on(path, (body) => body);
    expect(await setAgentDefault(t.context, t.wg, { ...AGY, model_id: 'gemini' })).toEqual({
      ...AGY,
      model_id: 'gemini',
    });
    // an answer outside the contract
    t.client.on(path, () => ({ ok: true }));
    await expect(setAgentDefault(t.context, t.wg, { ...AGY, model_id: null })).rejects.toThrow(HubError);
    // a refusal stays the hub's
    t.client.on(path, () => {
      throw new HubError('forbidden', 403);
    });
    await expect(setAgentDefault(t.context, t.wg, { ...AGY, model_id: null })).rejects.toMatchObject({
      code: 'forbidden',
    });
  });
});

describe('the pinned combination of a task', () => {
  const row = (combination: unknown) => ({ combination }) as unknown as TaskRow;

  it('reads it from the task row, null without one', () => {
    expect(taskCombination(row({ ...CODEX, model_id: 'm' }))).toEqual({ ...CODEX, model_id: 'm' });
    expect(taskCombination(row(undefined))).toBeNull();
    expect(taskCombination(row({ agent_program: 'x' }))).toBeNull();
  });

  it.each([
    [CLAUDE, true],
    [DFX, true],
    [CODEX, true],
    [AGY, false],
    [{ ...AGY, agent_program: 'future-cli' }, false],
  ])('runs every session type and has the terminal tab for the first and the second program (%#)', (triple, full) => {
    const pinned = row({ ...triple, model_id: null });
    expect(programOf(pinned)).toBe(triple.agent_program);
    expect(fullProgram(triple.agent_program)).toBe(full);
    expect(terminalTab(pinned)).toBe(full);
  });

  it('reads the program the hub names for every task, also for one without a combination', () => {
    const named = (program: unknown) => ({ agent_program: program }) as unknown as TaskRow;
    for (const { program } of SUBSCRIPTIONS) {
      expect(programOf(named(program))).toBe(program);
      expect(terminalTab(named(program))).toBe(true);
    }
    expect(programOf(named(AGY.agent_program))).toBe(AGY.agent_program);
    expect(terminalTab(named(AGY.agent_program))).toBe(false);
    // the answer of the contract: a task without a combination that names its program
    const answer = contract('fixtures/api/task-get.response/valid/agent-program.json') as { task: TaskRow };
    expect(taskCombination(answer.task)).toBeNull();
    expect(programOf(answer.task)).toBe(answer.task.agent_program);
  });

  it('assumes no program for a row of an older hub that names none', () => {
    for (const unnamed of [row(undefined), { agent_program: '' }, { agent_program: 7 }, { agent_program: null }]) {
      expect(programOf(unnamed as unknown as TaskRow)).toBeNull();
      // no registered program is singled out: the tab every one of them has stays
      expect(terminalTab(unnamed as unknown as TaskRow)).toBe(true);
    }
    // an older hub still names the program of a pinned task in its combination
    expect(programOf(row({ ...AGY, model_id: null }))).toBe(AGY.agent_program);
    expect(terminalTab(row({ ...AGY, model_id: null }))).toBe(false);
  });

  it('gives the shared task row of the tests the program as the hub names it', () => {
    const t = { org: 'o', wg: 'w', me: { id: 'u' } } as unknown as Parameters<typeof taskRow>[0];
    expect(programOf(taskRow(t) as unknown as TaskRow)).toBe(SUBSCRIPTIONS[0].program);
    const pinned = taskRow(t, { combination: { ...CODEX, model_id: null } });
    expect(programOf(pinned as unknown as TaskRow)).toBe(CODEX.agent_program);
  });

  it('asks for the access of the pin, without one for what the settings prefer', () => {
    for (const settings of [null, undefined, {}, { model_access: 'platform' }]) {
      expect(askedAccess(row(CODEX), settings)).toBe('api_key');
      expect(askedAccess(row(CLAUDE), settings)).toBe('subscription');
      expect(askedAccess(row(DFX), settings)).toBe('platform');
    }
    for (const access of ['api_key', 'platform', 'subscription'])
      expect(askedAccess(row(undefined), { model_access: access })).toBe(access);
    for (const settings of [null, undefined, {}, { model_access: 'auto' }])
      expect(askedAccess(row(undefined), settings)).toBe('subscription');
    expect(new Set(Object.values(CONNECT_KEY)).size).toBe(4);
  });

  it('asks for the subscriptions of the organization that serves the task, whatever its pin and the settings', () => {
    const detail = { state_reason: 'combination_unavailable', combination_detail: 'credential' };
    for (const pin of [undefined, CLAUDE, CODEX, DFX]) {
      const served = { ...row(pin), serving_org_id: 'org' };
      expect(askedAccess(served, { model_access: 'api_key' })).toBe('organization');
      expect(missesAccess(served, detail as never)).toBe(true);
      expect(missesAccess(served, { ...detail, combination_detail: 'relay' } as never)).toBe(false);
    }
    expect(accessPage('organization')).toBe('/subscriptions');
    for (const own of ['subscription', 'api_key', 'platform'] as const)
      expect(accessPage(own)).toBe('/subscriptions/access');
  });

  it('lets a model change follow into the combination, and leaves a row without one as it is', async () => {
    const t = await taskWorld();
    const task = taskRow(t, { combination: { ...CODEX, model_id: null } }) as TaskRow;
    putTasks(t.store, [task, taskRow(t, { task_id: 'plain' }) as TaskRow]);
    t.client.on(`PUT /v1/tasks/${task.task_id}/model`, () => ({}));
    t.client.on('PUT /v1/tasks/plain/model', () => ({}));
    await setTaskModel(t.context, task.task_id, 'gpt-x');
    expect(t.store.getState().tasks.tasks[task.task_id]).toMatchObject({
      model_id: 'gpt-x',
      combination: { ...CODEX, model_id: 'gpt-x' },
    });
    await setTaskModel(t.context, 'plain', 'claude-opus-5-5');
    expect(t.store.getState().tasks.tasks.plain).not.toHaveProperty('combination');
  });
});

describe('the models of a family', () => {
  const named = (): OrgModels => {
    const list = parseOrgModels(MODELS);
    return {
      ...list,
      models: list.models.map((item, index) => ({ ...item, family: index === 0 ? 'openai' : 'claude' })),
    };
  };

  it('reads the family the hub names for a model', () => {
    const [first, ...rest] = MODELS.models;
    const list = parseOrgModels({ ...MODELS, models: [{ ...first!, provider_family: 'google' }, ...rest] });
    expect(list.models[0]!.family).toBe('google');
    expect(list.models[1]).not.toHaveProperty('family');
  });

  it('offers only the models of the family the hub names', () => {
    const list = named();
    expect(familyModels(list, 'openai').models.map((item) => item.modelId)).toEqual(['claude-opus-5-5']);
    expect(familyModels(list, 'openai').withheld).toEqual([]);
    expect(familyModels(list, 'claude').models).toHaveLength(list.models.length - 1);
    expect(familyModels(list, 'google').models).toEqual([]);
  });

  it('reads the families of the contract: the catalog for the first program, the table for a relayed family', () => {
    const list = parseOrgModels(FAMILIES);
    expect(list.models.map((item) => [item.modelId, item.family])).toEqual([
      ['claude-fable-5-2', 'claude'],
      ['gpt-5.2-codex', 'openai'],
      ['gemini-4-neon-medium', 'google'],
    ]);
    // the two families of the first program share the catalog, with its withheld models
    for (const family of ['claude', 'openrouter']) {
      expect(familyModels(list, family).models.map((item) => item.modelId)).toEqual(['claude-fable-5-2']);
      expect(familyModels(list, family).withheld).toEqual(list.withheld);
    }
    expect(familyModels(list, 'openai').models.map((item) => item.modelId)).toEqual(['gpt-5.2-codex']);
    const google = familyModels(list, 'google');
    expect(google.models.map((item) => [item.modelId, item.selectable])).toEqual([['gemini-4-neon-medium', true]]);
    expect(google.withheld).toEqual([]);
    // a relayed model without its own access is not selectable: the hub says why
    expect(list.models[1]!.state).toBe('no_access');
  });

  it('offers the models of both programs where the hub chooses the program, never those of the third one', () => {
    const list = parseOrgModels(FAMILIES);
    expect(automaticModels(list).models.map((item) => item.modelId)).toEqual(['claude-fable-5-2', 'gpt-5.2-codex']);
    expect(automaticModels(list).withheld).toEqual(list.withheld);
    const older = parseOrgModels(MODELS);
    expect(automaticModels(older)).toEqual(older);
  });

  it('offers a list of an older hub unchanged for the families of that time, and nothing for a new family', () => {
    const list = parseOrgModels(MODELS);
    expect(familyModels(list, 'claude')).toBe(list);
    expect(familyModels(list, 'openrouter')).toBe(list);
    expect(familyModels(list, 'openai')).toEqual({ ...list, models: [], withheld: [] });
  });

  it('leaves a model without a family out of a list that names families, also for the first program', () => {
    const [first, unnamed, ...rest] = MODELS.models;
    const mixed = parseOrgModels({
      ...MODELS,
      models: [
        { ...first!, provider_family: 'openai' },
        unnamed!,
        ...rest.map((item) => ({ ...item, provider_family: 'claude' })),
      ],
    });
    expect(mixed.models[1]).not.toHaveProperty('family');
    const ids = (family: string) => familyModels(mixed, family).models.map((item) => item.modelId);
    expect(ids('claude')).toEqual(rest.map((item) => item.model_id));
    expect(ids('openrouter')).toEqual(ids('claude'));
    expect(ids('openai')).toEqual([first!.model_id]);
  });

  it('offers a known access kind only the models it runs: DFX access the DeepSeek models, a Claude access the Claude ones', () => {
    // a model of DFX access only, as the hub lists it: no Claude access offers it, DFX access does or would
    const dfx = (id: string, label: string, platform: null | 'no_access') => ({
      ...modelRow(
        id,
        label,
        [
          access('subscription', 'not_offered'),
          access('operator', 'not_offered'),
          access('api_key', 'not_offered'),
          access('platform', platform),
        ],
        summary(platform === null ? 'available' : 'no_access'),
      ),
      provider_family: 'openrouter',
    });
    const list = parseOrgModels({
      ...MODELS,
      models: [
        ...MODELS.models.map((item) => ({ ...item, provider_family: 'claude' })),
        dfx('deepseek/deepseek-v4.1-flash-1017', 'DeepSeek V4.1 Flash', null),
        dfx(FLASH_1214, 'DeepSeek V4.1 Flash 1214', null),
        dfx('deepseek/deepseek-v4-pro', 'DeepSeek V4 Pro', 'no_access'),
      ],
    });
    const ids = (found: OrgModels) => found.models.map((item) => item.modelId);
    const claude = MODELS.models.map((item) => item.model_id);
    const deepseek = ['deepseek/deepseek-v4.1-flash-1017', FLASH_1214, 'deepseek/deepseek-v4-pro'];
    // the agent "Claude Code - DeepSeek (OpenRouter), DFX access", a workgroup default of it and a task pinned to it
    const platform = familyModels(list, 'openrouter', 'platform');
    expect(ids(platform)).toEqual(deepseek);
    expect(platform.withheld).toEqual([]);
    expect(platform.models.map((item) => [item.label, item.selectable])).toEqual([
      ['DeepSeek V4.1 Flash', true],
      ['DeepSeek V4.1 Flash 1214', true],
      ['DeepSeek V4 Pro', false],
    ]);
    // a Claude access never offers a model the hub would answer `combination_fixed` for
    for (const kind of ['subscription', 'api_key']) {
      expect(ids(familyModels(list, 'claude', kind))).toEqual(claude);
      expect(familyModels(list, 'claude', kind).withheld).toEqual(list.withheld);
    }
    // without a known access kind (a task without a pin, no agent chosen) both families, as before
    expect(ids(familyModels(list, 'claude'))).toEqual([...claude, ...deepseek]);
    // "your current access": the hub chooses the combination, and a DeepSeek model pins the task to DFX access
    expect(ids(automaticModels(list))).toEqual([...claude, ...deepseek]);
    // a Claude model the catalog also allows on DFX access belongs to the list of DFX access too
    const [first, ...rest] = list.models;
    const shared = { ...first!, access: first!.access.map((entry) => ({ ...entry, reason: null, available: true })) };
    expect(ids(familyModels({ ...list, models: [shared, ...rest] }, 'openrouter', 'platform'))).toEqual([
      first!.modelId,
      ...deepseek,
    ]);
  });

  it('shows a task without a pin the result the hub names for it', () => {
    // the hub's result of a model of DFX access only is the one of a new task, which the model pins to DFX access;
    // `unpinned` is its result for a task without a pin, which walks its owner's settings
    const dfx = (id: string, unpinned?: object) => ({
      ...modelRow(id, id, [access('api_key', 'not_offered'), access('platform', null)]),
      provider_family: 'openrouter',
      ...(unpinned !== undefined && { unpinned }),
    });
    const list = parseOrgModels({
      ...MODELS,
      models: [
        ...MODELS.models.map((item) => ({ ...item, provider_family: 'claude' })),
        { ...modelRow('gpt-6.2-sol', 'Sol', [access('subscription', null)]), provider_family: 'openai' },
        dfx('served', summary('available')),
        dfx('barred', summary('dfx_setting')),
        dfx('waiting', summary('quota_used_up', UNTIL)),
        dfx('unnamed'),
      ],
    });
    const found = unpinnedModels(list);
    expect(found.withheld).toEqual(list.withheld);
    const claude = MODELS.models.length;
    // the Claude models stay as the hub judged them, and no model of another program is offered
    expect(found.models.slice(0, claude)).toEqual(list.models.slice(0, claude));
    const shown = found.models.slice(claude);
    expect(shown.map((item) => [item.modelId, item.state, item.selectable, item.available, item.until])).toEqual([
      ['served', 'available', true, true, null],
      ['barred', 'dfx_setting', false, false, null],
      ['waiting', 'quota_used_up', true, false, Date.parse(UNTIL)],
      // a model the hub names no such result for keeps its own
      ['unnamed', 'available', true, true, null],
    ]);
    // a malformed result leaves the model out, as every malformed row
    for (const unpinned of [
      null,
      { ...summary('available'), state: 'unknown' },
      { state: 'available', until: null },
      { state: 'available', selectable: true },
      { ...summary('available'), until: 'soon' },
    ]) {
      const parsed = parseOrgModels({ ...MODELS, models: [dfx('broken', unpinned as object)] });
      expect(parsed.models).toEqual([]);
    }
  });
});

describe('the request of a new task', () => {
  it('names program, family and access kind when an agent is chosen, none otherwise', async () => {
    const t = await taskWorld();
    const chosen = await prepareTask(t.context, {
      org: t.org,
      wg: t.wg,
      prompt: 'Build',
      agent: CODEX,
      modelId: 'gpt-x',
    });
    expect(chosen.body).toMatchObject({ ...CODEX, model_id: 'gpt-x' });
    const plain = await prepareTask(t.context, { org: t.org, wg: t.wg, prompt: 'Build' });
    for (const field of ['agent_program', 'provider_family', 'access_kind', 'model_id'])
      expect(plain.body).not.toHaveProperty(field);
  });
});

describe('the detail of combination_unavailable', () => {
  it('knows the eight details and nothing else', () => {
    const details = [
      'device_runtime',
      'credential',
      'relay',
      'feature_off',
      'subagents',
      'profile',
      'restore',
      'owner_decision_open',
    ];
    for (const detail of details) expect(failureDetail(detail)).toBe(detail);
    for (const value of ['other', null, undefined, 1, {}]) expect(failureDetail(value)).toBeNull();
  });

  it('reads it from a refused send as the contract names it: the error body detail.reason', () => {
    // the refusal of 03-api.md section 4.6.8, an error body the contract allows, parsed as the client parses every one
    const body = { error: 'combination_unavailable', detail: { reason: 'feature_off' } };
    const valid = contractAjv().compile(contract('api/error.response.json'));
    expect(valid(body), JSON.stringify(valid.errors)).toBe(true);
    expect(sendErrorDetail(errorOf(409, body))).toBe('feature_off');
    // the refusal of a combination the hub holds back (ADR-1027 section 12)
    const held = { error: 'combination_unavailable', detail: { reason: 'owner_decision_open' } };
    expect(valid(held), JSON.stringify(valid.errors)).toBe(true);
    expect(sendErrorDetail(errorOf(409, held))).toBe('owner_decision_open');
    // another key, a bare text or another code name nothing
    expect(sendErrorDetail(new HubError('combination_unavailable', 409, { detail: 'relay' }))).toBeNull();
    expect(sendErrorDetail(new HubError('combination_unavailable', 409, 'device_runtime'))).toBeNull();
    expect(sendErrorDetail(new HubError('combination_unavailable', 409, null))).toBeNull();
    expect(sendErrorDetail(new HubError('forbidden', 403, { reason: 'feature_off' }))).toBeNull();
    expect(sendErrorDetail(new Error('x'))).toBeNull();
  });

  it('reads it from a session row that waits or failed for that reason (combination_detail)', () => {
    expect(sessionDetail({ state_reason: 'combination_unavailable', combination_detail: 'credential' })).toBe(
      'credential',
    );
    expect(sessionDetail({ state_reason: 'combination_unavailable' })).toBeNull();
    expect(sessionDetail({ state_reason: 'vm_start_failed', combination_detail: 'credential' })).toBeNull();
    expect(sessionUnavailable({ state_reason: 'combination_unavailable' })).toBe(true);
    expect(sessionUnavailable({ state_reason: null })).toBe(false);
  });
});
