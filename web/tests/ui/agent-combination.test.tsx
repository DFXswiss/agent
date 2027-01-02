// The agent of a task in the web client (ADR-1027) in jsdom against the core task world, with the hub mocked as the
// contract of pull request 1027 says: the field "Agent" of the composer only with `multi_agent` on (the hub's rows,
// the workgroup default preselected and marked, the model list of the chosen family, the four fields in
// `POST /v1/tasks`, the hub's refusal with what is missing, the retry, the chat after the send of another program);
// the subscription rows of the relayed families disabled while the owner decides; the pinned combination on the task
// page, without the tab "Claude Code" for another program and with the card of a session that waits or failed with
// `combination_unavailable` (its `combination_detail`, session rows checked against the contract); that failure in the
// chat by its title only (one place, E-61); the section "Default agent" of the
// workgroup settings for admins and other readers; the model change of the tab "Details" inside the pinned family;
// German.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { act, cleanup, fireEvent, renderHook, screen, waitFor, within } from '@testing-library/react';
import { Ajv2020 } from 'ajv/dist/2020.js';
import { describe, expect, it } from 'vitest';
import { SUBSCRIPTIONS } from '../../src/core/subscriptions/kinds';
import type { PlatformConfig } from '../../src/core/config/check';
import { createI18n } from '../../src/core/i18n';
import { applyFrame } from '../../src/core/net/frames';
import { errorOf, HubError } from '../../src/core/net/signedFetch';
import { setConfig } from '../../src/core/store/slices/config';
import { putSession, putTasks, type SessionRow, type TaskRow } from '../../src/core/store/slices/tasks';
import { chatItem } from '../../src/ui/chat-items/session.status';
import type { PreparedTask } from '../../src/core/tasks/send';
import { useCombinationText } from '../../src/ui/composer/AgentChoice';
import { Composer, sameAgent } from '../../src/ui/composer/Composer';
import { I18nProvider } from '../../src/ui/i18n';
import { TaskScreen } from '../../src/ui/screens/task/TaskScreen';
import { AgentDefaultSection } from '../../src/ui/screens/wg-settings/AgentDefaultSection';
import { TaskModel } from '../../src/ui/task-tabs/details/TaskModel';
import older from '../../../contracts/fixtures/api/config.response/valid/basic.json';
import { access, model as modelRow, MODELS } from '../core/tasks/models-fixtures';
import { sessionRow, taskRow, taskWorld, type TaskWorld, type WorldOptions } from '../core/tasks/world';
import { WEB_DIR } from '../helpers';
import { MAIN, mount, TASK } from './chat-world';

const EN = createI18n('en');
const CLAUDE = { agent_program: 'claude-code', provider_family: 'claude', access_kind: 'subscription' };
const DFX = { agent_program: 'claude-code', provider_family: 'openrouter', access_kind: 'platform' };
const CODEX = { agent_program: 'codex-app-server', provider_family: 'openai', access_kind: 'api_key' };
const AGY = { agent_program: 'antigravity-cli', provider_family: 'google', access_kind: 'api_key' };
/** The subscription rows of the relayed families: listed by the hub, held back while the owner decides. */
const CODEX_SUB = { agent_program: 'codex-app-server', provider_family: 'openai', access_kind: 'subscription' };
const AGY_SUB = { agent_program: 'antigravity-cli', provider_family: 'google', access_kind: 'subscription' };
const FEATURES: Readonly<Record<string, string | null>> = {
  'claude-code': null,
  'codex-app-server': 'agent.codex-app-server',
  'antigravity-cli': 'agent.antigravity-cli',
};
/** A row of `agent_combinations` as the contract publishes it (`agent_combination_row`), with the hub's `held`. */
const row = (triple: typeof CLAUDE, held: string | null = null) => ({
  ...triple,
  runtime_feature: FEATURES[triple.agent_program]!,
  relayed: triple.provider_family === 'openai' || triple.provider_family === 'google',
  held,
});
/** A default of a workgroup as the contract publishes it (`agent_default`). */
const stored = (triple: typeof CLAUDE, model: string | null = null) => ({
  ...triple,
  model_id: model,
  set_by: '0193002d-0000-7000-8000-000000000001',
  set_at: '2026-12-12T10:00:00.000Z',
});
/** The migrated default: the creator's current access, from which the hub chooses the program. */
const MIGRATED = {
  agent_program: 'auto',
  provider_family: null,
  access_kind: null,
  model_id: null,
  set_by: null,
  set_at: null,
};
/** What a hub says that chooses the program of a task without a combination among the first and the second one. */
const CHOOSES = { agent_program_choice: true };
const OWNER = 'owner_decision_open';
const ROWS = [row(CLAUDE), row(DFX), row(CODEX), row(AGY)];
/** A model of a relayed family as the hub lists it (`org-models.response.json`, ADR-1027): a model of the hub's table
 *  (`agent_hub.agents.programs.FAMILY_MODELS`), labelled with its ID, no output limit and no price, and the caller's own
 *  API key record of the family as its only access - here a usable one. */
const relayed = (family: string, model: string, window: number) => ({
  provider_family: family,
  model_id: model,
  label: model,
  retires: null,
  context_window: window,
  max_output: null,
  price_per_mtok: null,
  available: true,
  state: 'available',
  until: null,
  selectable: true,
  access: ['subscription', 'operator', 'api_key', 'platform'].map((kind) => ({
    kind,
    available: kind === 'api_key',
    reason: kind === 'api_key' ? null : 'not_offered',
    until: null,
  })),
});
/** The hub's model list while `multi_agent` is on (ADR-1027): the catalog's models with their family, then one model of
 *  each relayed family with its real ID. */
const FAMILY_MODELS = {
  ...MODELS,
  models: [
    ...MODELS.models.map((item) => ({ ...item, provider_family: 'claude' })),
    relayed('openai', 'gpt-5.2-codex', 400000),
    relayed('google', 'gemini-4-neon-medium', 524288),
  ],
};
/** The further model of DFX access the catalog gained on 2026-12-31. */
const FLASH_1214 = 'deepseek/deepseek-v4.1-flash-1214';
/** A model of DFX access only as the hub lists it while `multi_agent` is on: the family `openrouter`, no Claude access
 *  offers it, and DFX access does - judged by DFX access alone, whatever the caller's own accesses and settings. */
const deepseek = (id: string, label: string) => ({
  ...modelRow(id, label, [
    access('subscription', 'not_offered'),
    access('operator', 'not_offered'),
    access('api_key', 'not_offered'),
    access('platform', null),
  ]),
  provider_family: 'openrouter',
});
/** The hub's list with the DeepSeek models of DFX access between the Claude models and the relayed families'. */
const WITH_DEEPSEEK = {
  ...FAMILY_MODELS,
  models: [
    ...MODELS.models.map((item) => ({ ...item, provider_family: 'claude' })),
    deepseek('deepseek/deepseek-v4.1-flash-1017', 'DeepSeek V4.1 Flash'),
    deepseek(FLASH_1214, 'DeepSeek V4.1 Flash 1214'),
    relayed('openai', 'gpt-5.2-codex', 400000),
    relayed('google', 'gemini-4-neon-medium', 524288),
  ],
};
const contract = (path: string): object =>
  JSON.parse(readFileSync(join(WEB_DIR, '..', 'contracts', path), 'utf8')) as object;
const ajv = new Ajv2020({ strict: false });
ajv.addSchema(contract('common.json'));
ajv.addSchema(contract('api/objects.json'));
/** A session row as `api/objects.json#/$defs/session_row` allows it. */
const validSessionRow = ajv.getSchema('https://agent.dfx.swiss/contracts/api/objects.json#/$defs/session_row')!;
const validRow = ajv.getSchema('https://agent.dfx.swiss/contracts/api/objects.json#/$defs/agent_combination_row')!;
const validDefault = ajv.getSchema('https://agent.dfx.swiss/contracts/api/objects.json#/$defs/agent_default')!;
const validModels = ajv.compile(contract('api/org-models.response.json'));

describe('the doubles of the hub', () => {
  it('are a model list the contract allows', () => {
    expect(validModels(FAMILY_MODELS), JSON.stringify(validModels.errors)).toBe(true);
    expect(validModels(WITH_DEEPSEEK), JSON.stringify(validModels.errors)).toBe(true);
  });

  it('are rows and defaults the contract allows', () => {
    for (const item of [...ROWS, row(CODEX_SUB, OWNER), row(AGY_SUB, OWNER)])
      expect(validRow(item), JSON.stringify(validRow.errors)).toBe(true);
    for (const item of [stored(CLAUDE, 'claude-fable-5-2'), stored(CODEX_SUB), MIGRATED])
      expect(validDefault(item), JSON.stringify(validDefault.errors)).toBe(true);
  });
});
const options = (select: HTMLElement) => within(select).getAllByRole('option') as HTMLOptionElement[];
const texts = (select: HTMLElement) => options(select).map((item) => item.textContent);

function multiAgent(t: TaskWorld, on: boolean) {
  setConfig(t.store, { ...older, features: { multi_agent: on } } as PlatformConfig);
}

const created = (t: TaskWorld, body: unknown, combination: unknown = { ...CLAUDE, model_id: null }) => ({
  task: taskRow(t, { task_id: (body as { task_id: string }).task_id, combination }),
  session: { session_id: 's1', state: 'requested', device_id: 'd', estimate_ms: 3000 },
  events: [],
});

describe('the field "Agent" of a new task', () => {
  async function composer(
    options: {
      on?: boolean;
      workgroup?: () => unknown;
      locale?: 'en' | 'de';
      answer?: (t: TaskWorld, body: unknown) => unknown;
      models?: unknown;
    } = {},
  ) {
    const t = await taskWorld();
    multiAgent(t, options.on ?? true);
    t.client.on('GET /v1/modes', () => ({ modes: [] }));
    t.client.on(`GET /v1/orgs/${t.org}/models`, () => options.models ?? FAMILY_MODELS);
    t.client.on(
      `GET /v1/workgroups/${t.wg}`,
      options.workgroup ??
        (() => ({
          devices: [{}],
          agent_default: stored(CLAUDE, 'claude-fable-5-2'),
          agent_combinations: ROWS,
        })),
    );
    t.client.on('POST /v1/tasks', (body) => (options.answer ?? created)(t, body));
    const { router } = mount(
      t,
      [{ path: '/', element: <Composer org={t.org} wg={t.wg} /> }],
      '/',
      options.locale ?? 'en',
    );
    return { t, router };
  }

  const send = async (t: TaskWorld, count = 1) => {
    fireEvent.change(screen.getByTestId('composer.prompt'), { target: { value: 'Build the feature' } });
    fireEvent.click(screen.getByTestId('composer.send'));
    await waitFor(() => expect(t.client.of('POST /v1/tasks')).toHaveLength(count));
    return t.client.of('POST /v1/tasks')[count - 1]!.body as Record<string, unknown>;
  };

  it('is not there while the hub has multi_agent off, and the request names no agent', async () => {
    const { t } = await composer({ on: false });
    await screen.findByTestId('composer.model');
    expect(screen.queryByTestId('composer.agent')).toBeNull();
    expect(screen.queryByTestId('composer.agent.loading')).toBeNull();
    // the model list stays the whole list of the first program, as before - a relayed family's model is never offered
    expect(options(screen.getByTestId('composer.model'))).toHaveLength(
      1 + MODELS.models.length + MODELS.withheld.length,
    );
    const body = await send(t);
    for (const field of ['agent_program', 'provider_family', 'access_kind', 'model_id'])
      expect(body).not.toHaveProperty(field);
  });

  it("offers the hub's combinations with the workgroup default preselected, and sends it with its model", async () => {
    const { t, router } = await composer();
    const select = await screen.findByTestId('composer.agent');
    expect(screen.getByLabelText('Agent')).toBe(select);
    expect(texts(select)).toEqual([
      'Claude Code – Claude, Subscription (workgroup default)',
      'Claude Code – DeepSeek (OpenRouter), DFX access',
      'Codex – OpenAI, API key',
      'Antigravity CLI (Gemini 4 Neon) – Google, API key',
    ]);
    expect(screen.queryByTestId('composer.agent.held')).toBeNull();
    expect(screen.getAllByTestId('composer.agent.option').map((item) => item.dataset.default)).toEqual([
      'true',
      'false',
      'false',
      'false',
    ]);
    expect(select).toHaveValue('claude-code/claude/subscription');
    expect(screen.getByTestId('composer.agent.hint')).toHaveTextContent('The agent of a task cannot be changed later');
    // the model of the default, only the models of its family
    const model = screen.getByTestId('composer.model');
    await waitFor(() => expect(model).toHaveValue('claude-fable-5-2'));
    expect(texts(model)).not.toContain('gpt-5.2-codex');
    expect(texts(model)).not.toContain('gemini-4-neon-medium');
    const body = await send(t);
    expect(body).toMatchObject({ ...CLAUDE, model_id: 'claude-fable-5-2' });
    // a task of Claude Code opens on its terminal
    await waitFor(() => expect(router.state.location.search).toBe('?tab=terminal'));
  });

  it("keeps the workgroup default's model while the hub has stored no model list, and sends it", async () => {
    // the hub stores the list before it is asked for (ADR-5092): without one yet it names no model and no time
    const none = { default: MODELS.default, models: [], withheld: [], computed_at: null };
    const { t } = await composer({ models: none });
    await screen.findByTestId('composer.agent');
    const model = await screen.findByTestId('composer.model');
    // the model of the default agent stays the shown value, by the name of its ID: never the default entry
    await waitFor(() => expect(model).toHaveValue('claude-fable-5-2'));
    expect(texts(model)).toEqual(['Default (settings)', 'Fable 5.2']);
    expect(screen.getByTestId('composer.model.preparing')).toBeInTheDocument();
    expect(screen.queryByTestId('composer.model.lost')).toBeNull();
    // it goes with the task as it is: the hub decides from the data itself
    expect(await send(t)).toMatchObject({ ...CLAUDE, model_id: 'claude-fable-5-2' });
    cleanup();
    // the default entry is the person's own choice then, and no model is sent
    const plain = await composer({ models: none });
    await screen.findByTestId('composer.agent');
    const again = await screen.findByTestId('composer.model');
    await waitFor(() => expect(again).toHaveValue('claude-fable-5-2'));
    fireEvent.change(again, { target: { value: '' } });
    expect(again).toHaveValue('');
    expect(await send(plain.t)).not.toHaveProperty('model_id');
  });

  it('keeps a model the person picked when the shown list turns to none stored, and calls it not lost', async () => {
    const shown: { models?: unknown } = {};
    const { t } = await composer(shown);
    await screen.findByTestId('composer.agent');
    const model = await screen.findByTestId('composer.model');
    await waitFor(() => expect(model).toHaveValue('claude-fable-5-2'));
    const other = options(model).filter((item) => item.value !== '' && item.value !== 'claude-fable-5-2');
    const picked = (other.find((item) => !item.disabled) ?? other[0]!).value;
    fireEvent.change(model, { target: { value: picked } });
    expect(model).toHaveValue(picked);
    // the row of the person became too old to be answered: the hub names no model and no time (ADR-5092)
    shown.models = { default: MODELS.default, models: [], withheld: [], computed_at: null };
    act(() => void applyFrame(t.store, 'org_models', { org_id: t.org, computed_at: '2027-01-01T12:00:00.000Z' }, 0));
    await screen.findByTestId('composer.model.preparing');
    // the picked model stays the value, and the form says that the list is being prepared, not that the model is lost
    expect(screen.getByTestId('composer.model')).toHaveValue(picked);
    expect(screen.queryByTestId('composer.model.lost')).toBeNull();
    expect(await send(t)).toMatchObject({ ...CLAUDE, model_id: picked });
  });

  it('names a picked model the list does not hold any more by its ID', async () => {
    const shown: { models?: unknown } = {};
    const { t } = await composer(shown);
    await screen.findByTestId('composer.agent');
    const model = await screen.findByTestId('composer.model');
    await waitFor(() => expect(model).toHaveValue('claude-fable-5-2'));
    const other = options(model).filter((item) => item.value !== '' && item.value !== 'claude-fable-5-2');
    const picked = other.find((item) => !item.disabled)!.value;
    fireEvent.change(model, { target: { value: picked } });
    shown.models = { ...FAMILY_MODELS, models: FAMILY_MODELS.models.filter((item) => item.model_id !== picked) };
    act(() => void applyFrame(t.store, 'org_models', { org_id: t.org, computed_at: '2027-01-01T12:00:00.000Z' }, 0));
    expect(await screen.findByTestId('composer.model.lost')).toHaveTextContent(`“${picked}”`);
  });

  it('sends another combination with a model of its family only, and opens its terminal tab', async () => {
    const { t, router } = await composer({
      answer: (world, body) => created(world, body, { ...CODEX, model_id: 'gpt-5.2-codex' }),
    });
    fireEvent.change(await screen.findByTestId('composer.agent'), {
      target: { value: 'codex-app-server/openai/api_key' },
    });
    const model = screen.getByTestId('composer.model');
    // a new agent starts on its family's default, and offers only its family's models
    expect(model).toHaveValue('');
    expect(texts(model)).toEqual(['Default (settings)', 'gpt-5.2-codex']);
    fireEvent.change(model, { target: { value: 'gpt-5.2-codex' } });
    const body = await send(t);
    expect(body).toMatchObject({ ...CODEX, model_id: 'gpt-5.2-codex' });
    await waitFor(() => expect(router.state.location.search).toBe('?tab=terminal'));
  });

  it('opens the chat of a task of the third program, which has no terminal tab', async () => {
    const { t, router } = await composer({
      answer: (world, body) => created(world, body, { ...AGY, model_id: null }),
    });
    fireEvent.change(await screen.findByTestId('composer.agent'), {
      target: { value: 'antigravity-cli/google/api_key' },
    });
    expect(await send(t)).toMatchObject(AGY);
    await waitFor(() => expect(router.state.location.search).toBe('?tab=chat'));
  });

  it('says the same one sentence of an earlier compaction for every agent, and sends the choice for each', async () => {
    const { t } = await composer();
    const select = await screen.findByTestId('composer.agent');
    for (const value of [
      'claude-code/claude/subscription',
      'codex-app-server/openai/api_key',
      'antigravity-cli/google/api_key',
    ]) {
      fireEvent.change(select, { target: { value } });
      expect(screen.getByTestId('composer.compaction.program')).toHaveTextContent(
        /^An agent program without a setting for it ignores the choice. The page of the task says what applies.$/,
      );
    }
    // the choice is the user's all the same, for the subagents may run another program
    fireEvent.click(screen.getByTestId('composer.compaction.check'));
    expect(await send(t)).toMatchObject({ ...AGY, early_compaction: false });
  });

  it('sends the family default when the agent changes back and forth, and the default model on the default again', async () => {
    const { t } = await composer();
    const select = await screen.findByTestId('composer.agent');
    await waitFor(() => expect(screen.getByTestId('composer.model')).toHaveValue('claude-fable-5-2'));
    fireEvent.change(select, { target: { value: 'antigravity-cli/google/api_key' } });
    expect(texts(screen.getByTestId('composer.model'))).toEqual(['Default (settings)', 'gemini-4-neon-medium']);
    fireEvent.change(select, { target: { value: 'claude-code/claude/subscription' } });
    expect(screen.getByTestId('composer.model')).toHaveValue('claude-fable-5-2');
    // a value the hub does not list changes nothing
    fireEvent.change(select, { target: { value: 'unknown/x/y' } });
    expect(await send(t)).toMatchObject({ ...CLAUDE, model_id: 'claude-fable-5-2' });
  });

  it('starts on the first row when the hub lists no default, and says when it lists none or cannot be read', async () => {
    const { t } = await composer({
      workgroup: () => ({ devices: [{}], agent_default: null, agent_combinations: [row(CODEX), row(AGY)] }),
    });
    const select = await screen.findByTestId('composer.agent');
    expect(select).toHaveValue('codex-app-server/openai/api_key');
    expect(screen.queryAllByTestId('composer.agent.option').filter((item) => item.dataset.default === 'true')).toEqual(
      [],
    );
    expect(await send(t)).toMatchObject(CODEX);
    cleanup();
    const empty = await composer({ workgroup: () => ({ devices: [{}] }) });
    expect(await screen.findByTestId('composer.agent.none')).toHaveTextContent(
      'The hub offers no agent for this workgroup; the task takes the workgroup default.',
    );
    expect(await send(empty.t)).not.toHaveProperty('agent_program');
    cleanup();
    // the device field and the agent field both read the workgroup: every first read waits and then fails; the send's
    // own read later finds a device
    const waiting: (() => void)[] = [];
    let released = false;
    const release = () => {
      released = true;
      waiting.forEach((reject) => reject());
    };
    const failing = await composer({
      workgroup: () =>
        released
          ? { devices: [{}] }
          : new Promise((_, reject) => waiting.push(() => reject(new HubError('unavailable', 503)))),
    });
    expect(await screen.findByTestId('composer.agent.loading')).toHaveTextContent(
      'The agents of this workgroup are being read…',
    );
    await act(async () => release());
    expect(await screen.findByTestId('composer.agent.load-failed')).toHaveTextContent(
      `The agents of this workgroup could not be read: ${EN.error('unavailable').title}. The task takes the workgroup default.`,
    );
    // without the agent setup the task runs the first program: no model of a relayed family is offered
    const unread = texts(screen.getByTestId('composer.model'));
    expect(unread).toContain('Opus 5.5');
    expect(unread).not.toContain('gpt-5.2-codex');
    expect(unread).not.toContain('gemini-4-neon-medium');
    expect(await send(failing.t)).not.toHaveProperty('agent_program');
  });

  it("shows the hub's refusal of another program, with what is missing (03-api.md section 4.6.8)", async () => {
    const { t } = await composer({
      answer: () => {
        // the error body {error, detail: {reason}} of the contract, as the client parses it
        throw errorOf(409, { error: 'combination_unavailable', detail: { reason: 'feature_off' } });
      },
    });
    fireEvent.change(await screen.findByTestId('composer.agent'), {
      target: { value: 'codex-app-server/openai/api_key' },
    });
    await send(t);
    const alert = await screen.findByTestId('composer.error');
    expect(alert).toHaveAttribute('data-code', 'combination_unavailable');
    expect(within(alert).getByTestId('composer.error.detail')).toHaveAttribute('data-detail', 'feature_off');
    expect(within(alert).getByTestId('composer.error.detail')).toHaveTextContent(
      'Further agent programs are switched off on this platform',
    );
  });

  it('lists the rows the hub holds back disabled with its reason, and never starts on one', async () => {
    const { t } = await composer({
      // a default stored before the decision is no start of the field either
      workgroup: () => ({
        devices: [{}],
        agent_default: stored(CODEX_SUB),
        agent_combinations: [row(CODEX_SUB, OWNER), row(CODEX), row(AGY_SUB, OWNER)],
      }),
    });
    const select = await screen.findByTestId('composer.agent');
    expect(select).toHaveValue('codex-app-server/openai/api_key');
    expect(options(select).map((item) => [item.textContent, item.disabled, item.dataset.held])).toEqual([
      ['Codex – OpenAI, Subscription (workgroup default) – awaiting owner decision', true, OWNER],
      ['Codex – OpenAI, API key', false, ''],
      ['Antigravity CLI (Gemini 4 Neon) – Google, Subscription – awaiting owner decision', true, OWNER],
    ]);
    // one note per reason the hub names
    const notes = screen.getAllByTestId('composer.agent.held');
    expect(notes.map((note) => note.dataset.held)).toEqual([OWNER]);
    expect(notes[0]).toHaveTextContent('cannot be chosen until the owner decides');
    // a disabled row cannot be chosen
    fireEvent.change(select, { target: { value: 'antigravity-cli/google/subscription' } });
    expect(await send(t)).toMatchObject(CODEX);
    cleanup();
    // a reason the catalog does not know: general words; a row the hub no longer holds back can be chosen
    await composer({
      workgroup: () => ({
        devices: [{}],
        agent_default: null,
        agent_combinations: [row(AGY_SUB, 'paused'), row(CODEX_SUB)],
      }),
    });
    const next = await screen.findByTestId('composer.agent');
    expect(next).toHaveValue('codex-app-server/openai/subscription');
    expect(texts(next)[0]).toBe('Antigravity CLI (Gemini 4 Neon) – Google, Subscription – not offered now');
    expect(screen.getByTestId('composer.agent.held')).toHaveTextContent('cannot be chosen at the moment');
    cleanup();
    // only rows the hub holds back: nothing to start on
    await composer({
      workgroup: () => ({
        devices: [{}],
        agent_default: null,
        agent_combinations: [row(CODEX_SUB, OWNER), row(AGY_SUB, OWNER)],
      }),
    });
    expect(await screen.findByTestId('composer.agent.none')).toBeInTheDocument();
  });

  it("starts on the creator's current access for the migrated default and then names no combination", async () => {
    let posts = 0;
    const { t } = await composer({
      workgroup: () => ({ ...CHOOSES, devices: [{}], agent_default: MIGRATED, agent_combinations: ROWS }),
      answer: (world, body) => {
        posts += 1;
        if (posts === 1) throw new HubError('unavailable', 503);
        return created(world, body);
      },
    });
    const select = await screen.findByTestId('composer.agent');
    expect(select).toHaveValue('');
    expect(texts(select)[0]).toBe('Your current access, agent chosen automatically (workgroup default)');
    // the models of both programs, the person's default model - never one of the third program, which the hub never
    // chooses by itself
    expect(screen.getByTestId('composer.model')).toHaveValue('');
    expect(texts(screen.getByTestId('composer.model'))).toContain('Opus 5.5');
    expect(texts(screen.getByTestId('composer.model')).join()).toContain('gpt-5.2-codex');
    expect(texts(screen.getByTestId('composer.model')).join()).not.toContain('gemini-4-neon-medium');
    const first = await send(t);
    for (const field of ['agent_program', 'provider_family', 'access_kind', 'model_id'])
      expect(first).not.toHaveProperty(field);
    // another agent and back: again none
    fireEvent.change(select, { target: { value: 'codex-app-server/openai/api_key' } });
    expect(select).toHaveValue('codex-app-server/openai/api_key');
    fireEvent.change(select, { target: { value: '' } });
    fireEvent.click(screen.getByTestId('composer.send'));
    await waitFor(() => expect(t.client.of('POST /v1/tasks')).toHaveLength(2));
    expect(t.client.of('POST /v1/tasks')[1]!.body).not.toHaveProperty('agent_program');
  });

  it.each(['gpt-5.2-codex', 'claude-fable-5-2'])(
    'sends the model %s with the current access and no combination: it decides the program',
    async (model) => {
      const { t } = await composer({
        workgroup: () => ({ ...CHOOSES, devices: [{}], agent_default: MIGRATED, agent_combinations: ROWS }),
      });
      await screen.findByTestId('composer.agent');
      fireEvent.change(screen.getByTestId('composer.model'), { target: { value: model } });
      const body = await send(t);
      expect(body.model_id).toBe(model);
      expect(body).not.toHaveProperty('agent_program');
    },
  );

  it.each(['claude-code', 'auto'])(
    "offers the first program's models alone under the migrated default %s of a hub that does not say it chooses",
    async (program) => {
      await composer({
        workgroup: () => ({
          devices: [{}],
          agent_default: { ...MIGRATED, agent_program: program },
          agent_combinations: ROWS,
        }),
      });
      await screen.findByTestId('composer.agent');
      expect(texts(screen.getByTestId('composer.model')).join()).not.toContain('gpt-5.2-codex');
    },
  );

  it('shows the refusal owner_decision_open of the hub with its text', async () => {
    const { t } = await composer({
      answer: () => {
        throw errorOf(409, { error: 'combination_unavailable', detail: { reason: OWNER } });
      },
    });
    await screen.findByTestId('composer.agent');
    await send(t);
    expect(await screen.findByTestId('composer.error.detail')).toHaveTextContent(
      'This combination awaits an owner decision and cannot be chosen yet',
    );
  });

  it('shows no detail line for another refusal', async () => {
    const { t } = await composer({
      answer: () => {
        throw new HubError('request_invalid', 400, { pointer: '/agent_program' });
      },
    });
    await screen.findByTestId('composer.agent');
    await send(t);
    const alert = await screen.findByTestId('composer.error');
    expect(within(alert).queryByTestId('composer.error.detail')).toBeNull();
  });

  it('repeats the same request after a failed send and prepares it anew when the agent changed', async () => {
    let posts = 0;
    const { t } = await composer({
      answer: (world, body) => {
        posts += 1;
        if (posts <= 2) throw new HubError('unavailable', 503);
        return created(world, body);
      },
    });
    const select = await screen.findByTestId('composer.agent');
    await send(t);
    await screen.findByTestId('composer.error');
    fireEvent.click(screen.getByTestId('composer.send'));
    await waitFor(() => expect(posts).toBe(2));
    fireEvent.change(select, { target: { value: 'claude-code/openrouter/platform' } });
    fireEvent.click(screen.getByTestId('composer.send'));
    await waitFor(() => expect(posts).toBe(3));
    const [first, second, third] = t.client.of('POST /v1/tasks').map((call) => call.body as Record<string, unknown>);
    expect(second).toEqual(first);
    expect(first).toMatchObject(CLAUDE);
    expect(third).toMatchObject(DFX);
    expect(third!.task_id).not.toBe(first!.task_id);
  });

  it('compares the agent of a prepared request with the field', () => {
    const prepared = (body: Record<string, unknown>) => ({ body }) as unknown as PreparedTask;
    expect(sameAgent(prepared({}), null)).toBe(true);
    expect(sameAgent(prepared(CODEX), null)).toBe(false);
    expect(sameAgent(prepared({}), CODEX)).toBe(false);
    expect(sameAgent(prepared(CODEX), CODEX)).toBe(true);
    expect(sameAgent(prepared(CODEX), AGY)).toBe(false);
  });

  it('offers the DeepSeek models by name for the agent of DFX access, and sends the chosen one with it', async () => {
    const { t } = await composer({ models: WITH_DEEPSEEK });
    const select = await screen.findByTestId('composer.agent');
    // the agent of a Claude access offers no model of DFX access: the hub would refuse it
    await waitFor(() => expect(screen.getByTestId('composer.model')).toHaveValue('claude-fable-5-2'));
    expect(texts(screen.getByTestId('composer.model')).join('|')).not.toContain('DeepSeek');
    fireEvent.change(select, { target: { value: 'claude-code/openrouter/platform' } });
    const model = screen.getByTestId('composer.model');
    expect(model).toHaveValue('');
    const offered = texts(model).join('|');
    expect(offered).toContain('DeepSeek V4.1 Flash 1214');
    expect(offered).toContain('DeepSeek V4.1 Flash');
    // no Claude model and no withheld one of the Claude provider under DFX access
    expect(offered).not.toContain('Opus 5.5');
    expect(offered).not.toContain('Mythos 1');
    fireEvent.change(model, { target: { value: FLASH_1214 } });
    expect(await send(t)).toMatchObject({ ...DFX, model_id: FLASH_1214 });
  });

  it('sends a DeepSeek model without a combination on "your current access": the hub pins the task to DFX access', async () => {
    // a list short enough for the plain select: a longer one is searched (`PickerSelect`)
    const { t } = await composer({
      models: { ...WITH_DEEPSEEK, models: WITH_DEEPSEEK.models.slice(3), withheld: [] },
      workgroup: () => ({ ...CHOOSES, devices: [{}], agent_default: MIGRATED, agent_combinations: ROWS }),
      answer: (world, body) => created(world, body, { ...DFX, model_id: FLASH_1214 }),
    });
    expect(await screen.findByTestId('composer.agent')).toHaveValue('');
    const model = screen.getByTestId('composer.model');
    expect(texts(model).join('|')).toContain('DeepSeek V4.1 Flash 1214');
    fireEvent.change(model, { target: { value: FLASH_1214 } });
    const body = await send(t);
    expect(body.model_id).toBe(FLASH_1214);
    for (const field of ['agent_program', 'provider_family', 'access_kind']) expect(body).not.toHaveProperty(field);
  });

  describe('a model chosen while the other answer of the hub is still on its way', () => {
    // a list short enough for the plain select (a longer one is searched, `PickerSelect`): the model of the
    // workgroup's default and the two models of DFX access
    const SHORT = {
      ...WITH_DEEPSEEK,
      models: WITH_DEEPSEEK.models.filter(
        (item) => item.model_id === 'claude-fable-5-2' || item.provider_family === 'openrouter',
      ),
      withheld: [],
    };
    const WORKGROUP = { devices: [{}], agent_default: stored(CLAUDE, 'claude-fable-5-2'), agent_combinations: ROWS };
    /** An answer the test gives when it chooses to. */
    function later<T>(value: T): { readonly answer: Promise<T>; readonly arrive: () => Promise<void> } {
      let release: (found: T) => void = () => undefined;
      const answer = new Promise<T>((resolve) => {
        release = resolve;
      });
      return {
        answer,
        arrive: async () => {
          await act(async () => {
            release(value);
            await answer;
          });
        },
      };
    }

    it('says so and holds the start when the agent setup arrives after the choice and its agent does not run the model', async () => {
      const setup = later(WORKGROUP);
      const { t } = await composer({ models: SHORT, workgroup: () => setup.answer });
      // the model list is there, the agent setup is not: the first program's models are offered
      const model = await screen.findByTestId('composer.model');
      expect(screen.getByTestId('composer.agent.loading')).toBeInTheDocument();
      fireEvent.change(model, { target: { value: FLASH_1214 } });
      expect(model).toHaveValue(FLASH_1214);
      fireEvent.change(screen.getByTestId('composer.prompt'), { target: { value: 'Build the feature' } });
      expect(screen.getByTestId('composer.send')).toBeEnabled();
      // the workgroup's default is an agent of a subscription, which does not run the chosen model
      await setup.arrive();
      expect(await screen.findByTestId('composer.agent')).toHaveValue('claude-code/claude/subscription');
      expect(screen.getByTestId('composer.model.lost')).toHaveTextContent(
        'The model “DeepSeek V4.1 Flash 1214” you chose cannot be used here',
      );
      expect(screen.getByTestId('composer.model.lost')).toHaveAttribute('role', 'alert');
      // nothing starts on another model than the chosen one
      expect(screen.getByTestId('composer.send')).toBeDisabled();
      fireEvent.click(screen.getByTestId('composer.send'));
      fireEvent.submit(screen.getByTestId('composer'));
      expect(t.client.of('POST /v1/tasks')).toHaveLength(0);
      // the person chooses again: the agent that runs the model, and the model
      fireEvent.change(screen.getByTestId('composer.agent'), { target: { value: 'claude-code/openrouter/platform' } });
      expect(screen.queryByTestId('composer.model.lost')).toBeNull();
      fireEvent.change(screen.getByTestId('composer.model'), { target: { value: FLASH_1214 } });
      expect(await send(t)).toMatchObject({ ...DFX, model_id: FLASH_1214 });
    });

    it('starts on the default only after the person said so', async () => {
      const setup = later(WORKGROUP);
      const { t } = await composer({ models: SHORT, workgroup: () => setup.answer });
      fireEvent.change(await screen.findByTestId('composer.model'), { target: { value: FLASH_1214 } });
      await setup.arrive();
      await screen.findByTestId('composer.model.lost');
      fireEvent.click(screen.getByTestId('composer.model.lost.default'));
      expect(screen.queryByTestId('composer.model.lost')).toBeNull();
      // the default of the workgroup's agent, as for an untouched field
      expect(screen.getByTestId('composer.model')).toHaveValue('claude-fable-5-2');
      expect(await send(t)).toMatchObject({ ...CLAUDE, model_id: 'claude-fable-5-2' });
    });

    it('keeps and sends the chosen model when the agent that arrives runs it', async () => {
      const setup = later({ ...WORKGROUP, agent_default: stored(DFX) });
      const { t } = await composer({ models: SHORT, workgroup: () => setup.answer });
      fireEvent.change(await screen.findByTestId('composer.model'), { target: { value: FLASH_1214 } });
      await setup.arrive();
      expect(await screen.findByTestId('composer.agent')).toHaveValue('claude-code/openrouter/platform');
      expect(screen.queryByTestId('composer.model.lost')).toBeNull();
      expect(screen.getByTestId('composer.model')).toHaveValue(FLASH_1214);
      expect(await send(t)).toMatchObject({ ...DFX, model_id: FLASH_1214 });
    });

    it('offers only what the agent runs when the agent setup arrives first, and sends the chosen model', async () => {
      const list = later(SHORT);
      const { t } = await composer({
        models: list.answer,
        workgroup: () => ({ ...WORKGROUP, agent_default: stored(DFX) }),
      });
      // the agent is there, the model list is not: no model can be chosen yet
      expect(await screen.findByTestId('composer.agent')).toHaveValue('claude-code/openrouter/platform');
      expect(screen.queryByTestId('composer.model')).toBeNull();
      await list.arrive();
      const model = await screen.findByTestId('composer.model');
      expect(texts(model)).toEqual(['Default (settings)', 'DeepSeek V4.1 Flash', 'DeepSeek V4.1 Flash 1214']);
      fireEvent.change(model, { target: { value: FLASH_1214 } });
      expect(screen.queryByTestId('composer.model.lost')).toBeNull();
      expect(await send(t)).toMatchObject({ ...DFX, model_id: FLASH_1214 });
    });
  });

  it('speaks German', async () => {
    await composer({ locale: 'de' });
    const select = await screen.findByTestId('composer.agent');
    expect(texts(select)).toEqual([
      'Claude Code – Claude, Abo (Standard der Arbeitsgruppe)',
      'Claude Code – DeepSeek (OpenRouter), DFX-Zugang',
      'Codex – OpenAI, API-Key',
      'Antigravity CLI (Gemini 4 Neon) – Google, API-Key',
    ]);
  });
});

describe('the words of an agent', () => {
  it('are its short name, else the name of its program, else what the hub sent', () => {
    const { result } = renderHook(useCombinationText, {
      wrapper: ({ children }) => <I18nProvider value={EN}>{children}</I18nProvider>,
    });
    expect(result.current.agent('codex-app-server')).toBe('Codex');
    expect(result.current.agent('future-cli')).toBe('future-cli');
  });
});

describe('the agent on the task page', () => {
  async function page(
    options: {
      combination?: unknown;
      on?: boolean;
      session?: Partial<SessionRow>;
      /** The task's main session (null: none yet). */
      main?: null;
      tab?: string;
      locale?: 'en' | 'de';
    } = {},
  ) {
    const t = await taskWorld();
    multiAgent(t, options.on ?? true);
    const row = taskRow(t, {
      state: 'idle',
      combination: options.combination,
      ...(options.main === null && { main_session_id: null }),
    }) as TaskRow;
    putTasks(t.store, [row]);
    if (options.session !== undefined)
      putSession(t.store, sessionRow(t, options.session) as SessionRow, [], Date.now());
    t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task: row, sessions: [] }));
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
    const { router } = mount(
      t,
      [{ path: '/o/:org/t/:task', element: <TaskScreen /> }],
      // the agent is the card "Agent" of the tab "Details" (the DFX Work design)
      `/o/${t.org}/t/${TASK}?tab=${options.tab ?? 'details'}`,
      options.locale ?? 'en',
    );
    await screen.findByTestId('task.screen');
    return { t, router };
  }

  it('names program, family and access kind, and the terminal tab by the program', async () => {
    await page({ combination: { ...CODEX, model_id: 'gpt-5.2-codex' } });
    const line = screen.getByTestId('task.combination');
    // the model has its one place on the tab "Details" (E-61): not repeated in this line
    expect(line).toHaveTextContent(/^Agent: Codex – OpenAI, API key$/);
    expect(line).toHaveAttribute('data-program', 'codex-app-server');
    expect(line).toHaveAttribute('data-family', 'openai');
    expect(line).toHaveAttribute('data-kind', 'api_key');
    expect(screen.getByTestId('task.tabs.terminal')).toHaveTextContent(/^Codex$/);
    expect(screen.getByTestId('task.tabs')).not.toHaveTextContent('Claude Code');
    expect(screen.queryByTestId('task.combination.unavailable')).toBeNull();
  });

  it('shows a value the catalog does not know as the hub sent it, also before the task has a main session', async () => {
    await page({
      combination: { agent_program: 'future-cli', provider_family: 'future', access_kind: 'other', model_id: null },
      main: null,
    });
    expect(screen.getByTestId('task.combination')).toHaveTextContent('Agent: future-cli – future, other');
    expect(screen.queryByTestId('task.combination.unavailable')).toBeNull();
  });

  it('opens the shared chat where the address asks for the terminal of the third program', async () => {
    await page({ combination: { ...AGY, model_id: null }, tab: 'terminal' });
    expect(screen.getByTestId('task.screen')).not.toHaveAttribute('data-layout', 'terminal');
    // the bar marks the chat it shows, not the first tab
    expect(screen.getByTestId('task.tabs.chat')).toHaveAttribute('aria-current', 'page');
    expect(screen.getByTestId('task.tabs.details')).not.toHaveAttribute('aria-current');
    expect(screen.queryByTestId('task.tabs.terminal')).toBeNull();
  });

  it.each([
    [CLAUDE, 'Claude Code'],
    [CODEX, 'Codex'],
  ])('opens the terminal tab of the first and the second program under its name (%#)', async (triple, name) => {
    await page({ combination: { ...triple, model_id: null }, tab: 'terminal' });
    expect(screen.getByTestId('task.screen')).toHaveAttribute('data-layout', 'terminal');
    expect(screen.getByTestId('task.tabs.terminal')).toHaveTextContent(name);
    expect(screen.getByTestId('task.terminal')).toHaveAccessibleName(name);
  });

  it.each(SUBSCRIPTIONS)(
    'shows the agent of a task on a $kind also while the switch is off',
    async ({ program, family }) => {
      const combination = {
        agent_program: program,
        provider_family: family,
        access_kind: 'subscription',
        model_id: null,
      };
      await page({ combination, on: false });
      expect(screen.getByTestId('task.combination')).toHaveAttribute('data-program', program);
      expect(screen.getByTestId('task.combination')).toHaveAttribute('data-family', family);
    },
  );

  it('shows nothing of the agent where an older hub names none', async () => {
    await page({});
    expect(screen.queryByTestId('task.combination')).toBeNull();
  });

  it.each([
    ['device_runtime', 'No execution device of this workgroup can run this agent program yet.'],
    ['credential', 'The task owner has no stored access of the pinned kind for this provider.'],
    ['relay', 'This provider runs only through the central model relay'],
    ['feature_off', 'Further agent programs are switched off on this platform'],
    // ADR-1027 section 13: what the further programs do not run yet
    ['subagents', 'This agent program cannot start subagents yet.'],
    // the first and the second program both run with a profile (`FULL_PROGRAMS` of the hub)
    [
      'profile',
      'This agent program cannot run with a rights profile yet. Remove the profile or pin the task to Claude Code or Codex.',
    ],
    ['restore', 'This agent program cannot yet continue a session from its saved state'],
    [null, 'The combination of agent, provider and access this task is pinned to cannot run now.'],
  ])('says what is missing when the main session failed combination_unavailable (%s)', async (detail, text) => {
    const row = sessionRow((await taskWorld()) as never, {
      session_id: MAIN,
      state: 'failed',
      state_reason: 'combination_unavailable',
      ...(detail !== null && { combination_detail: detail }),
    });
    // the double is a session row the contract allows
    expect(validSessionRow(row), JSON.stringify(validSessionRow.errors)).toBe(true);
    await page({ combination: { ...CODEX, model_id: null }, session: row as Partial<SessionRow> });
    const card = screen.getByTestId('task.combination.unavailable');
    expect(card).toHaveAttribute('data-state', 'failed');
    expect(card).toHaveAttribute('role', 'alert');
    expect(card).toHaveTextContent("This task's agent cannot run");
    expect(within(card).getByTestId('task.combination.unavailable.detail')).toHaveTextContent(text);
    expect(within(card).getByTestId('task.combination.unavailable.detail')).toHaveAttribute(
      'data-detail',
      detail ?? 'none',
    );
  });

  it('shows the card also while the switch is off, and none for another failure', async () => {
    await page({
      combination: { ...DFX, model_id: null },
      on: false,
      session: {
        session_id: MAIN,
        state: 'failed',
        state_reason: 'combination_unavailable',
        combination_detail: 'feature_off',
      },
    });
    expect(screen.getByTestId('task.combination.unavailable')).toBeInTheDocument();
    cleanup();
    await page({
      combination: { ...CODEX, model_id: null },
      session: { session_id: MAIN, state: 'failed', state_reason: 'vm_start_failed' },
    });
    expect(screen.queryByTestId('task.combination.unavailable')).toBeNull();
  });

  it('says so while the main session waits for a device that runs the program', async () => {
    const row = sessionRow((await taskWorld()) as never, {
      session_id: MAIN,
      state: 'requested',
      state_reason: 'combination_unavailable',
      combination_detail: 'device_runtime',
    });
    expect(validSessionRow(row), JSON.stringify(validSessionRow.errors)).toBe(true);
    await page({ combination: { ...AGY, model_id: null }, session: row as Partial<SessionRow> });
    const card = screen.getByTestId('task.combination.unavailable');
    expect(card).toHaveAttribute('data-state', 'waiting');
    expect(card).toHaveAttribute('role', 'status');
    expect(card).toHaveTextContent("This task's agent waits");
    expect(within(card).getByTestId('task.combination.unavailable.detail')).toHaveAttribute(
      'data-detail',
      'device_runtime',
    );
  });

  it('speaks German', async () => {
    await page({
      combination: { ...AGY_SUB, model_id: null },
      locale: 'de',
      session: {
        session_id: MAIN,
        state: 'failed',
        state_reason: 'combination_unavailable',
        combination_detail: 'credential',
      },
    });
    expect(screen.getByTestId('task.combination')).toHaveTextContent(
      'Agent: Antigravity CLI (Gemini 4 Neon) – Google, Abo',
    );
    expect(screen.getByTestId('task.combination.unavailable')).toHaveTextContent(
      'Der Agent dieses Tasks kann nicht laufen',
    );
  });
});

describe('the failure combination_unavailable in the chat', () => {
  async function status(body: unknown, locale: 'en' | 'de' = 'en') {
    const t = await taskWorld();
    const item = { kind: 'session.status', at: Date.parse('2026-11-21T12:00:05.000Z'), body, source: 'event' };
    mount(t, [{ path: '/', element: <chatItem.Component item={item as never} /> }], '/', locale);
    return screen.findByTestId('chat.status');
  }

  it('names the failure by its title only: what is missing has its one place on the task page (E-61)', async () => {
    const line = await status({ state: 'failed', reason: 'combination_unavailable' });
    expect(line).toHaveTextContent(`Session failed: ${EN.error('combination_unavailable').title}`);
    expect(line).not.toHaveTextContent('central model relay');
    expect(line).not.toHaveTextContent('No execution device of this workgroup');
  });
});

describe('the section "Default agent" of the workgroup settings', () => {
  async function section(
    options: {
      on?: boolean;
      admin?: boolean;
      world?: WorldOptions;
      workgroup?: () => unknown;
      put?: (body: unknown) => unknown;
      models?: () => unknown;
      locale?: 'en' | 'de';
    } = {},
  ) {
    const t = await taskWorld(options.world);
    multiAgent(t, options.on ?? true);
    t.client.on(`GET /v1/orgs/${t.org}/models`, options.models ?? (() => FAMILY_MODELS));
    t.client.on(
      `GET /v1/workgroups/${t.wg}`,
      options.workgroup ??
        (() => ({ devices: [], agent_default: stored(CLAUDE, 'claude-opus-5-5'), agent_combinations: ROWS })),
    );
    t.client.on(
      `PUT /v1/workgroups/${t.wg}/agent-default`,
      options.put ??
        ((body) => ({
          agent_default: { ...(body as typeof CLAUDE), set_by: null, set_at: null },
          agent_combinations: ROWS,
        })),
    );
    mount(
      t,
      [{ path: '/', element: <AgentDefaultSection org={t.org} wg={t.wg} admin={options.admin ?? true} /> }],
      '/',
      options.locale ?? 'en',
    );
    return t;
  }
  const PUT = (t: TaskWorld) => `PUT /v1/workgroups/${t.wg}/agent-default`;

  it('is not there while the switch is off, and reads nothing', async () => {
    const t = await section({ on: false });
    await act(async () => undefined);
    expect(screen.queryByTestId('wg-settings.agent-default')).toBeNull();
    expect(t.client.calls).toEqual([]);
  });

  it('lets an admin choose a combination and a model of its family, and shows what the hub stored', async () => {
    const t = await section();
    const view = await screen.findByTestId('wg-settings.agent-default.view');
    await waitFor(() => expect(view).toHaveTextContent('Claude Code – Claude, Subscription · Model: Opus 5.5'));
    const agent = screen.getByTestId('wg-settings.agent-default.agent');
    expect(screen.getByLabelText('Agent')).toBe(agent);
    expect(agent).toHaveValue('claude-code/claude/subscription');
    const model = screen.getByTestId('wg-settings.agent-default.model');
    await waitFor(() => expect(model).toHaveValue('claude-opus-5-5'));
    fireEvent.change(agent, { target: { value: 'codex-app-server/openai/api_key' } });
    expect(model).toHaveValue('');
    expect(texts(model)).toEqual(['Default model of the provider', 'gpt-5.2-codex']);
    fireEvent.change(model, { target: { value: 'gpt-5.2-codex' } });
    fireEvent.click(screen.getByTestId('wg-settings.agent-default.save'));
    expect(await screen.findByTestId('wg-settings.agent-default.saved')).toHaveTextContent(
      'Saved. New tasks of this workgroup start with this agent.',
    );
    expect(t.client.of(PUT(t)).map((call) => call.body)).toEqual([{ ...CODEX, model_id: 'gpt-5.2-codex' }]);
    expect(view).toHaveTextContent('Codex – OpenAI, API key · Model: gpt-5.2-codex');
    // the family's default goes as null
    fireEvent.change(model, { target: { value: '' } });
    expect(screen.queryByTestId('wg-settings.agent-default.saved')).toBeNull();
    fireEvent.click(screen.getByTestId('wg-settings.agent-default.save'));
    await screen.findByTestId('wg-settings.agent-default.saved');
    expect(t.client.of(PUT(t))[1]!.body).toEqual({ ...CODEX, model_id: null });
    expect(view).toHaveTextContent('Codex – OpenAI, API key · Model: default of the provider');
  });

  it('shows the answer of the hub, not the request', async () => {
    await section({ put: () => ({ agent_default: stored(AGY, 'gemini-4-neon-medium'), agent_combinations: ROWS }) });
    await screen.findByTestId('wg-settings.agent-default.agent');
    fireEvent.click(screen.getByTestId('wg-settings.agent-default.save'));
    await screen.findByTestId('wg-settings.agent-default.saved');
    expect(screen.getByTestId('wg-settings.agent-default.view')).toHaveTextContent(
      'Antigravity CLI (Gemini 4 Neon) – Google, API key · Model: gemini-4-neon-medium',
    );
  });

  it('lists the rows the hub holds back disabled, and shows a stored one as the hub holds it', async () => {
    await section({
      workgroup: () => ({
        devices: [],
        agent_default: stored(AGY_SUB),
        agent_combinations: [row(CLAUDE), row(AGY_SUB, OWNER), row(AGY)],
      }),
    });
    const agent = await screen.findByTestId('wg-settings.agent-default.agent');
    // the stored default is shown as the hub holds it; the editor starts on a row that may be chosen
    expect(screen.getByTestId('wg-settings.agent-default.view')).toHaveTextContent(
      'Antigravity CLI (Gemini 4 Neon) – Google, Subscription',
    );
    expect(agent).toHaveValue('claude-code/claude/subscription');
    expect(options(agent).map((item) => item.disabled)).toEqual([false, true, false]);
    expect(screen.getByTestId('wg-settings.agent-default.agent.held')).toHaveAttribute('data-held', OWNER);
  });

  it("names the migrated default as the creator's access, and offers no such option in the editor", async () => {
    await section({ workgroup: () => ({ devices: [], agent_default: MIGRATED, agent_combinations: ROWS }) });
    const agent = await screen.findByTestId('wg-settings.agent-default.agent');
    expect(screen.getByTestId('wg-settings.agent-default.view')).toHaveTextContent(
      "Chosen automatically for each task from its creator's accesses",
    );
    expect(agent).toHaveValue('claude-code/claude/subscription');
    expect(texts(agent)).not.toContain('Your current access, agent chosen automatically (workgroup default)');
  });

  it('keeps a stored model the list does not offer as the current value', async () => {
    await section({
      workgroup: () => ({ devices: [], agent_default: stored(CODEX, 'gpt-old'), agent_combinations: ROWS }),
    });
    const model = await screen.findByTestId('wg-settings.agent-default.model');
    expect(model).toHaveValue('gpt-old');
    expect(texts(model)).toEqual(['Default model of the provider', 'gpt-old', 'gpt-5.2-codex']);
    expect(screen.getByTestId('wg-settings.agent-default.view')).toHaveTextContent('Model: gpt-old');
  });

  it('keeps the stored model while the hub has stored no model list, and saves it unchanged', async () => {
    // the hub stores the list before it is asked for (ADR-5092): without one yet it names no model and no time
    const t = await section({
      models: () => ({ default: MODELS.default, models: [], withheld: [], computed_at: null }),
    });
    const model = await screen.findByTestId('wg-settings.agent-default.model');
    await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/models`)).toHaveLength(1));
    await act(async () => undefined);
    expect(model).toHaveValue('claude-opus-5-5');
    expect(texts(model)).toEqual(['Default model of the provider', 'claude-opus-5-5']);
    expect(screen.getByTestId('wg-settings.agent-default.view')).toHaveTextContent('Model: claude-opus-5-5');
    fireEvent.click(screen.getByTestId('wg-settings.agent-default.save'));
    await screen.findByTestId('wg-settings.agent-default.saved');
    expect(t.client.of(PUT(t)).map((call) => call.body)).toEqual([{ ...CLAUDE, model_id: 'claude-opus-5-5' }]);
  });

  it('says a refusal of the hub in the words of the error catalog', async () => {
    let release: () => void = () => undefined;
    await section({ put: () => new Promise((_, reject) => (release = () => reject(new HubError('forbidden', 403)))) });
    await screen.findByTestId('wg-settings.agent-default.agent');
    fireEvent.click(screen.getByTestId('wg-settings.agent-default.save'));
    await waitFor(() => expect(screen.getByTestId('wg-settings.agent-default.save')).toBeDisabled());
    expect(screen.getByTestId('wg-settings.agent-default.save')).toHaveTextContent('Saving…');
    expect(screen.getByTestId('wg-settings.agent-default.agent')).toBeDisabled();
    expect(screen.getByTestId('wg-settings.agent-default.model')).toBeDisabled();
    await act(async () => release());
    const alert = await screen.findByTestId('wg-settings.agent-default.failed');
    expect(alert).toHaveAttribute('data-code', 'forbidden');
    expect(alert).toHaveTextContent(`Saving failed: ${EN.error('forbidden').title}`);
    // a new choice clears it
    fireEvent.change(screen.getByTestId('wg-settings.agent-default.agent'), {
      target: { value: 'claude-code/openrouter/platform' },
    });
    expect(screen.queryByTestId('wg-settings.agent-default.failed')).toBeNull();
  });

  it('shows every other reader the default read-only', async () => {
    const t = await section({ admin: false, world: { member: true } });
    expect(await screen.findByTestId('wg-settings.agent-default.read-only')).toHaveTextContent(
      'Only admins can change the default agent.',
    );
    await waitFor(() =>
      expect(screen.getByTestId('wg-settings.agent-default.view')).toHaveTextContent(
        'Claude Code – Claude, Subscription',
      ),
    );
    expect(screen.queryByTestId('wg-settings.agent-default.agent')).toBeNull();
    expect(screen.queryByTestId('wg-settings.agent-default.save')).toBeNull();
    expect(t.client.of(PUT(t))).toHaveLength(0);
  });

  it('says while it loads, when it cannot be read, when no default is set and when no row is offered', async () => {
    let release: () => void = () => undefined;
    await section({
      workgroup: () => new Promise((_, reject) => (release = () => reject(new HubError('unavailable', 503)))),
    });
    expect(await screen.findByTestId('wg-settings.agent-default.loading')).toHaveTextContent(
      'The default agent is being read…',
    );
    await act(async () => release());
    expect(await screen.findByTestId('wg-settings.agent-default.load-failed')).toHaveTextContent(
      `The default agent could not be read: ${EN.error('unavailable').title}`,
    );
    cleanup();
    await section({ workgroup: () => ({ devices: [], agent_combinations: ROWS }) });
    expect(await screen.findByTestId('wg-settings.agent-default.view')).toHaveTextContent('No default agent is set.');
    expect(screen.getByTestId('wg-settings.agent-default.agent')).toHaveValue('claude-code/claude/subscription');
    cleanup();
    await section({ workgroup: () => ({ devices: [] }) });
    expect(await screen.findByTestId('wg-settings.agent-default.none')).toBeInTheDocument();
  });

  it('offers only the default model while the model list cannot be read, and speaks German', async () => {
    await section({ locale: 'de', models: () => Promise.reject(new HubError('unavailable', 503)) });
    const model = await screen.findByTestId('wg-settings.agent-default.model');
    expect(screen.getByRole('heading', { name: 'Standard-Agent' })).toBeInTheDocument();
    // the stored model stays the current value, by its ID
    expect(texts(model)).toEqual(['Standardmodell des Anbieters', 'claude-opus-5-5']);
    expect(screen.getByTestId('wg-settings.agent-default.save')).toHaveTextContent('Speichern');
  });
});

describe('the model change of a task inside its pinned family', () => {
  async function details(on: boolean, combination: unknown) {
    const t = await taskWorld();
    multiAgent(t, on);
    const row = taskRow(t, { state: 'idle', combination }) as TaskRow;
    putTasks(t.store, [row]);
    t.client.on(`GET /v1/orgs/${t.org}/models`, () => FAMILY_MODELS);
    mount(t, [{ path: '/', element: <TaskModel row={row} writer /> }], '/');
    // the owner's select "Model"
    return screen.findByTestId('task.model.select');
  }

  it('offers only the models of the pinned family while the switch is on', async () => {
    expect(texts(await details(true, { ...CODEX, model_id: null }))).toEqual(['Default (settings)', 'gpt-5.2-codex']);
    cleanup();
    expect(texts(await details(true, { ...AGY, model_id: null }))).toEqual([
      'Default (settings)',
      'gemini-4-neon-medium',
    ]);
  });

  it("offers the first program's whole list, never a relayed family's model, to a task without a known family", async () => {
    // switch off (the pin is not read) or a task without a pinned combination: it runs the first program
    const first = 1 + MODELS.models.length + MODELS.withheld.length;
    for (const [on, combination] of [
      [false, { ...CODEX, model_id: null }],
      [true, undefined],
    ] as const) {
      const select = await details(on, combination);
      expect(options(select)).toHaveLength(first);
      expect(texts(select)).toContain('Opus 5.5');
      expect(texts(select)).not.toContain('gpt-5.2-codex');
      expect(texts(select)).not.toContain('gemini-4-neon-medium');
      cleanup();
    }
  });
});
