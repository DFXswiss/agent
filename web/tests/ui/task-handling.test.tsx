// How a task is handled in the web client (ADR-1012, 06-web.md section 8.6) in jsdom against the core task world: the
// three options of the form "New task" and of "Capture task" (preselected with the organization's choice; before it is
// read, or when it cannot be read, none is chosen and no `handling` is sent, a failed read is said with "Try again";
// "To-do only" captures, the others send `handling`), the line and its change on the tab "Details"
// with the hub's refusals, the overview's filter and column (never in a saved view), and the page "Task handling" for
// an admin and for a member – each only while the hub has the feature `task_handling` on.
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import type { PlatformConfig } from '../../src/core/config/check';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { setConfig } from '../../src/core/store/slices/config';
import { putEvents } from '../../src/core/store/slices/events';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { combinationKey } from '../../src/core/tasks/combination';
import { navEntries } from '../../src/ui/nav';
import { PROVIDER_FUTURE, ROUTER_FUTURE, screenRoutes } from '../../src/ui/router';
import { Composer } from '../../src/ui/composer/Composer';
import { useHandling } from '../../src/ui/composer/HandlingChoice';
import { I18nProvider } from '../../src/ui/i18n';
import { TaskHandlingScreen } from '../../src/ui/screens/task-handling/TaskHandlingScreen';
import { CaptureForm } from '../../src/ui/screens/tasks/CaptureForm';
import { OverviewScreen } from '../../src/ui/screens/tasks/OverviewScreen';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { DetailsTab } from '../../src/ui/task-tabs/details/DetailsTab';
import { featureCheck } from '../../src/core/work/features';
import basic from '../../../contracts/fixtures/api/config.response/valid/basic.json';
import { MODELS } from '../core/tasks/models-fixtures';
import { taskRow, taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount, TASK } from './chat-world';
import { entry, mount as mountKit } from './ticketing-kit';
import { appStandIn } from './app-stand-in';
import { explained } from './explained';

const ON = { ...basic, features: { task_handling: true } } as unknown as PlatformConfig;
/** Task handling with the agent combinations of ADR-1027. */
const MULTI = { ...basic, features: { task_handling: true, multi_agent: true } } as unknown as PlatformConfig;
const CLAUDE_SUB = { agent_program: 'claude-code', provider_family: 'claude', access_kind: 'subscription' };
const CODEX_KEY = { agent_program: 'codex-app-server', provider_family: 'openai', access_kind: 'api_key' };
/** The third agent program, which runs no orchestrator session. */
const AGY_SUB = { agent_program: 'antigravity-cli', provider_family: 'google', access_kind: 'subscription' };
/** A row of `agent_combinations` as the contract publishes it. */
const agentRow = (triple: typeof CLAUDE_SUB) => ({
  ...triple,
  runtime_feature: triple.agent_program === 'claude-code' ? null : `agent.${triple.agent_program}`,
  relayed: triple.provider_family === 'openai',
  held: null,
});
/** The workgroup answer with a default set by an admin (`agent_default`) and both rows. */
const agents =
  (triple: typeof CLAUDE_SUB, model: string | null = null, more: Record<string, unknown> = {}) =>
  () => ({
    ...more,
    devices: [{}],
    agent_default: {
      ...triple,
      model_id: model,
      set_by: '0193002d-0000-7000-8000-000000000001',
      set_at: '2026-12-12T10:00:00.000Z',
    },
    agent_combinations: [agentRow(CLAUDE_SUB), agentRow(CODEX_KEY), agentRow(AGY_SUB)],
  });
/** The hub's models with their families (ADR-1027): the first program's, then one of the second and of the third. */
const FAMILY_MODELS = {
  ...MODELS,
  models: [
    ...MODELS.models.map((item) => ({ ...item, provider_family: 'claude' })),
    { ...MODELS.models[0]!, provider_family: 'openai', model_id: 'gpt-5.2-codex', label: 'gpt-5.2-codex' },
    { ...MODELS.models[0]!, provider_family: 'google', model_id: 'gemini-4-neon', label: 'gemini-4-neon' },
  ],
};
const ROLE_LINE =
  "Without a chosen model: the organization's model for how the task is handled, else the model of your settings.";
const PROGRAM_LINE = 'Without a chosen model: the default model of the agent program.';
const OFF = { ...basic, features: { task_handling: false } } as unknown as PlatformConfig;
const SETTINGS = {
  orchestrator_model: 'claude-fable-5-2',
  executor_model: 'claude-opus-5-5',
  session_model: 'claude-opus-5-5',
  default_handling: 'session',
  default_modes: [] as string[],
};
const setting = (patch: Record<string, unknown> = {}, settings: Record<string, unknown> = {}) => ({
  settings: { ...SETTINGS, ...settings },
  defaults: SETTINGS,
  stored: false,
  set_at: null,
  ...patch,
});
const created = (t: TaskWorld, body: unknown) => ({
  task: taskRow(t, { task_id: (body as { task_id: string }).task_id }),
  session: { session_id: 's1', state: 'requested', device_id: 'd', estimate_ms: 3000 },
  events: [],
});
const captured = (t: TaskWorld, body: unknown) => ({
  task: taskRow(t, { task_id: (body as { task_id: string }).task_id, main_session_id: null, handling: 'todo' }),
  session: null,
  events: [],
});
const posted = (t: TaskWorld) => t.client.of('POST /v1/tasks').map((call) => call.body as Record<string, unknown>);

describe('the form "New task"', () => {
  async function composer(
    options: {
      config?: PlatformConfig | null;
      handling?: () => unknown;
      locale?: 'en' | 'de';
      /** The workgroup answer (with `multi_agent` on: its agent default and rows). */
      workgroup?: () => unknown;
      models?: unknown;
    } = {},
  ) {
    const t = await taskWorld();
    if (options.config !== null) setConfig(t.store, options.config ?? ON);
    t.client.on('GET /v1/modes', () => ({ modes: [] }));
    t.client.on(`GET /v1/orgs/${t.org}/models`, () => options.models ?? MODELS);
    t.client.on(`GET /v1/orgs/${t.org}/task-handling`, options.handling ?? (() => setting()));
    t.client.on(`GET /v1/workgroups/${t.wg}`, options.workgroup ?? (() => ({ devices: [{}] })));
    t.client.on('POST /v1/tasks', (body) =>
      (body as { events: unknown[] }).events.length === 1 ? captured(t, body) : created(t, body),
    );
    const { router } = mount(
      t,
      [
        { path: '/', element: <Composer org={t.org} wg={t.wg} /> },
        { path: '/o/:org/t/:task', element: <p data-testid="task.page" /> },
      ],
      '/',
      options.locale,
    );
    return { t, router };
  }
  const choice = () => screen.getByTestId('composer.handling');
  const prompt = (text: string) => fireEvent.change(screen.getByTestId('composer.prompt'), { target: { value: text } });

  it('shows nothing of it and sends no handling while the hub has the feature off', async () => {
    for (const config of [OFF, null]) {
      const { t } = await composer({ config });
      await screen.findByTestId('composer.model');
      expect(screen.queryByTestId('composer.handling')).toBeNull();
      expect(t.client.of(`GET /v1/orgs/${t.org}/task-handling`)).toHaveLength(0);
      prompt('Build it');
      fireEvent.click(screen.getByTestId('composer.send'));
      await waitFor(() => expect(posted(t)).toHaveLength(1));
      expect(posted(t)[0]).not.toHaveProperty('handling');
      cleanup();
    }
  });

  it('names the default model by what applies without a chosen model, by the switches', async () => {
    const first = async () => within(await screen.findByTestId('composer.model')).getAllByRole('option')[0]!;
    // behind the (i) of the model
    const order = () => explained('composer.model.info');
    // task handling on: the organization's model of the handling comes before the settings
    await composer();
    expect(await first()).toHaveTextContent(/^Default$/);
    expect(order()).toBe(
      "Without a chosen model: the organization's model for how the task is handled, else the model of your settings.",
    );
    cleanup();
    // with the agent combinations on as well, the model of the workgroup's default agent comes first (ADR-1012 §7 (a))
    await composer({ config: { ...ON, features: { task_handling: true, multi_agent: true } } as PlatformConfig });
    expect(await first()).toHaveTextContent(/^Default$/);
    expect(order()).toBe(
      "Without a chosen model: the model of the workgroup's default agent, else the organization's model for how the " +
        'task is handled, else the model of your settings.',
    );
    cleanup();
    // task handling off: the settings, as before, and no (i)
    await composer({ config: OFF });
    expect(await first()).toHaveTextContent(/^Default \(settings\)$/);
    expect(screen.queryByTestId('composer.model.info')).toBeNull();
    cleanup();
    await composer({ locale: 'de' });
    expect(await first()).toHaveTextContent(/^Standard$/);
    expect(order()).toBe(
      'Ohne gewähltes Modell: das Modell der Organisation für die Bearbeitung des Tasks, sonst das Modell deiner ' +
        'Einstellungen.',
    );
  });

  it.each([
    ['first', CLAUDE_SUB],
    ['second', CODEX_KEY],
  ])('runs an orchestrator task on the %s agent program as its workgroup default says', async (_name, triple) => {
    const { t } = await composer({ config: MULTI, workgroup: agents(triple) });
    fireEvent.click(await screen.findByTestId('composer.handling.orchestrator'));
    expect(await screen.findByTestId('composer.agent')).toHaveValue(combinationKey(triple));
    prompt('Coordinate the release');
    fireEvent.click(screen.getByTestId('composer.send'));
    await waitFor(() => expect(posted(t)).toHaveLength(1));
    expect(posted(t)[0]).toMatchObject({ handling: 'orchestrator', ...triple });
  });

  it('runs no orchestrator task on the third program: not its agents, and no combination of it', async () => {
    // the workgroup's default agent is the third program (ADR-1027), which runs no orchestrator session
    const { t } = await composer({ config: MULTI, workgroup: agents(AGY_SUB) });
    const options = async () =>
      within(await screen.findByTestId('composer.agent'))
        .getAllByRole('option')
        .map((node) => node.textContent ?? '');
    expect((await options()).some((text) => text.includes('Antigravity'))).toBe(true);
    fireEvent.click(await screen.findByTestId('composer.handling.orchestrator'));
    // the rows of the first and the second program, and "your current access" for the default of the third
    expect((await options()).some((text) => text.includes('Antigravity'))).toBe(false);
    expect((await options()).some((text) => text.includes('Codex'))).toBe(true);
    // no combination is sent, and the hub chooses the program without the other default's model: the role model
    expect(explained('composer.model.info')).toContain(ROLE_LINE);
    prompt('Coordinate the release');
    fireEvent.click(screen.getByTestId('composer.send'));
    await waitFor(() => expect(posted(t)).toHaveLength(1));
    expect(posted(t)[0]).toMatchObject({ handling: 'orchestrator' });
    // no combination: the hub chooses the first or the second program instead of refusing the third at /agent_program
    expect(posted(t)[0]).not.toHaveProperty('agent_program');
  });

  it('offers an orchestrator task the models of both programs while its workgroup default is the third', async () => {
    const workgroup = agents(AGY_SUB, null, { agent_program_choice: true });
    const { t } = await composer({ config: MULTI, workgroup, models: FAMILY_MODELS });
    fireEvent.click(await screen.findByTestId('composer.handling.orchestrator'));
    const select = () => screen.getByTestId('composer.model');
    await waitFor(() => expect(within(select()).queryByRole('option', { name: 'gpt-5.2-codex' })).not.toBeNull());
    expect(within(select()).queryByRole('option', { name: 'Opus 5.5' })).not.toBeNull();
    expect(within(select()).queryByRole('option', { name: 'gemini-4-neon' })).toBeNull();
    // the model goes alone: it decides the program
    fireEvent.change(select(), { target: { value: 'gpt-5.2-codex' } });
    prompt('Coordinate the release');
    fireEvent.click(screen.getByTestId('composer.send'));
    await waitFor(() => expect(posted(t)).toHaveLength(1));
    expect(posted(t)[0]).toMatchObject({ handling: 'orchestrator', model_id: 'gpt-5.2-codex' });
    expect(posted(t)[0]).not.toHaveProperty('agent_program');
  });

  it("offers an orchestrator task the first program's models alone while the hub does not say it chooses", async () => {
    // an older hub whose stored default is the third program refuses a model of the second one
    const { t } = await composer({ config: MULTI, workgroup: agents(AGY_SUB), models: FAMILY_MODELS });
    fireEvent.click(await screen.findByTestId('composer.handling.orchestrator'));
    const select = () => screen.getByTestId('composer.model');
    await waitFor(() => expect(within(select()).queryByRole('option', { name: 'Opus 5.5' })).not.toBeNull());
    expect(within(select()).queryByRole('option', { name: 'gpt-5.2-codex' })).toBeNull();
    prompt('Coordinate the release');
    fireEvent.click(screen.getByTestId('composer.send'));
    await waitFor(() => expect(posted(t)).toHaveLength(1));
    expect(posted(t)[0]).not.toHaveProperty('model_id');
  });

  it('names the default line by what is sent', async () => {
    const line = () => explained('composer.model.info');
    // an explicit default of the first program with a model: the combination is sent, so the hub takes no default's
    // model - the role model applies, else the settings
    await composer({ config: MULTI, workgroup: agents(CLAUDE_SUB, 'claude-sonnet-5-5') });
    await screen.findByTestId('composer.agent');
    fireEvent.change(await screen.findByTestId('composer.model'), { target: { value: '' } });
    expect(line()).toContain(ROLE_LINE);
    // a further program: its own default model
    fireEvent.change(screen.getByTestId('composer.agent'), { target: { value: combinationKey(CODEX_KEY) } });
    await waitFor(() => expect(line()).toContain(PROGRAM_LINE));
  });

  it("offers the three options above the prompt, preselected with the organization's choice", async () => {
    let release: (value: unknown) => void = () => undefined;
    const { t } = await composer({ handling: () => new Promise((resolve) => (release = resolve)) });
    // before the setting is read: no option is chosen
    expect(choice()).not.toHaveAttribute('data-value');
    for (const option of ['todo', 'session', 'orchestrator']) {
      expect(screen.getByTestId(`composer.handling.${option}`)).not.toBeChecked();
    }
    expect(screen.queryByTestId('composer.handling.failed')).toBeNull();
    expect(screen.getByRole('group', { name: 'How is the task handled?' })).toBe(choice());
    expect(
      screen.getAllByTestId('composer.handling.option').map((node) => [node.dataset.option, node.textContent]),
    ).toEqual([
      ['todo', 'To-do only'],
      ['session', 'One session'],
      ['orchestrator', 'Orchestrator session'],
    ]);
    // what each does stands behind the (i) of the group
    expect(explained('composer.handling.info')).toContain(
      'Orchestrator session: a session coordinates subagents, reviews and merges, and writes no code itself.',
    );
    // the choice stands above the prompt field
    expect(
      choice().compareDocumentPosition(screen.getByTestId('composer.prompt')) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    await act(async () => release(setting({}, { default_handling: 'orchestrator' })));
    await waitFor(() => expect(choice()).toHaveAttribute('data-value', 'orchestrator'));
    expect(screen.getByTestId('composer.handling.orchestrator')).toBeChecked();
    prompt('Coordinate the release');
    fireEvent.click(screen.getByTestId('composer.send'));
    await waitFor(() => expect(posted(t)).toHaveLength(1));
    expect(posted(t)[0]).toMatchObject({ handling: 'orchestrator' });
    await screen.findByTestId('task.page');
  });

  it('sends the task without handling before the setting is read: the hub applies the preselection', async () => {
    const { t } = await composer({ handling: () => new Promise(() => undefined) });
    prompt('Build it');
    fireEvent.click(screen.getByTestId('composer.send'));
    await screen.findByTestId('task.page');
    const [body] = posted(t);
    // a task with its prompt (an agent's start), never a captured one
    expect(body!.events).toHaveLength(2);
    expect(body).not.toHaveProperty('handling');
  });

  it('says a setting that cannot be read, reads it again with "Try again", and sends no handling meanwhile', async () => {
    let answer: () => unknown = () => {
      throw new HubError('unavailable', 503);
    };
    const { t } = await composer({ handling: () => answer() });
    const failed = await screen.findByTestId('composer.handling.failed');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(within(failed).getByRole('alert').textContent).toMatch(
      /^The organization's preselection could not be loaded: .+\. Without a choice, the organization's setting applies; no working mode is preselected\.$/,
    );
    expect(choice()).not.toHaveAttribute('data-value');
    // the notice belongs to the group
    expect(choice()).toContainElement(failed);
    // "Try again" reads it again; while it is read, the notice is gone and nothing is chosen
    let release: (value: unknown) => void = () => undefined;
    answer = () => new Promise((resolve) => (release = resolve));
    fireEvent.click(screen.getByTestId('composer.handling.retry'));
    await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/task-handling`)).toHaveLength(2));
    expect(screen.queryByTestId('composer.handling.failed')).toBeNull();
    expect(choice()).not.toHaveAttribute('data-value');
    // it fails again: said again; a send goes without handling
    await act(async () => release(Promise.reject(new HubError('forbidden', 403))));
    expect(await screen.findByTestId('composer.handling.failed')).toHaveAttribute('data-code', 'forbidden');
    prompt('Build it');
    fireEvent.click(screen.getByTestId('composer.send'));
    await screen.findByTestId('task.page');
    expect(posted(t)[0]).not.toHaveProperty('handling');
    expect(posted(t)[0]!.events).toHaveLength(2);
  });

  it('reads the preselection with "Try again" and sends it', async () => {
    let fail = true;
    const { t } = await composer({
      handling: () => {
        if (fail) throw new HubError('unavailable', 503);
        return setting({}, { default_handling: 'orchestrator' });
      },
    });
    await screen.findByTestId('composer.handling.failed');
    fail = false;
    fireEvent.click(screen.getByTestId('composer.handling.retry'));
    await waitFor(() => expect(choice()).toHaveAttribute('data-value', 'orchestrator'));
    expect(screen.queryByTestId('composer.handling.failed')).toBeNull();
    prompt('Coordinate it');
    fireEvent.click(screen.getByTestId('composer.send'));
    await waitFor(() => expect(posted(t)).toHaveLength(1));
    expect(posted(t)[0]).toMatchObject({ handling: 'orchestrator' });
  });

  it('sends a choice of the person when the setting cannot be read: "To-do only" only once chosen', async () => {
    const { t } = await composer({
      handling: () => {
        throw new HubError('unavailable', 503);
      },
    });
    await screen.findByTestId('composer.handling.failed');
    fireEvent.click(screen.getByTestId('composer.handling.todo'));
    expect(choice()).toHaveAttribute('data-value', 'todo');
    prompt('Review the invoices');
    fireEvent.click(screen.getByTestId('composer.send'));
    await screen.findByTestId('task.page');
    expect(posted(t)[0]!.events).toHaveLength(1);
    expect(posted(t)[0]).toMatchObject({ handling: 'todo' });
  });

  it('lets a choice of the person win over the preselection', async () => {
    const { t } = await composer({ handling: () => setting({}, { default_handling: 'orchestrator' }) });
    await waitFor(() => expect(choice()).toHaveAttribute('data-value', 'orchestrator'));
    fireEvent.click(screen.getByTestId('composer.handling.session'));
    expect(choice()).toHaveAttribute('data-value', 'session');
    prompt('Build it');
    fireEvent.click(screen.getByTestId('composer.send'));
    await waitFor(() => expect(posted(t)).toHaveLength(1));
    expect(posted(t)[0]).toMatchObject({ handling: 'session' });
  });

  it('repeats a request sent without handling once the preselection is read, and prepares it anew on a choice', async () => {
    let release: (value: unknown) => void = () => undefined;
    const { t } = await composer({ handling: () => new Promise((resolve) => (release = resolve)) });
    let fail = true;
    t.client.on('POST /v1/tasks', (body) => {
      if (fail) throw new HubError('unavailable', 503);
      return created(t, body);
    });
    prompt('Build it');
    fireEvent.click(screen.getByTestId('composer.send'));
    await screen.findByTestId('composer.error');
    // the preselection arrives: the lost request is repeated as it was (the hub applied the preselection to it)
    await act(async () => release(setting()));
    await waitFor(() => expect(choice()).toHaveAttribute('data-value', 'session'));
    fireEvent.click(screen.getByTestId('composer.send'));
    await waitFor(() => expect(posted(t)).toHaveLength(2));
    await screen.findByTestId('composer.error');
    // a choice of the person: a new request with it
    fireEvent.click(screen.getByTestId('composer.handling.orchestrator'));
    fail = false;
    fireEvent.click(screen.getByTestId('composer.send'));
    await waitFor(() => expect(posted(t)).toHaveLength(3));
    const [first, second, third] = posted(t);
    expect(first).not.toHaveProperty('handling');
    expect(second).toEqual(first);
    expect(third).toMatchObject({ handling: 'orchestrator' });
    expect(third!.task_id).not.toBe(first!.task_id);
  });

  it('repeats a request sent without handling once the preselection todo is read', async () => {
    let release: (value: unknown) => void = () => undefined;
    const { t, router } = await composer({
      handling: () => new Promise((resolve) => (release = resolve)),
    });
    let fail = true;
    t.client.on('POST /v1/tasks', (body) => {
      if (fail) throw new HubError('unavailable', 503);
      return (body as { events: unknown[] }).events.length === 1 ? captured(t, body) : created(t, body);
    });
    prompt('Build it');
    fireEvent.click(screen.getByTestId('composer.send'));
    await screen.findByTestId('composer.error');
    // the preselection "To-do only" arrives after the answer was lost: the same request again, never a second task
    await act(async () => release(setting({}, { default_handling: 'todo' })));
    await waitFor(() => expect(choice()).toHaveAttribute('data-value', 'todo'));
    fail = false;
    fireEvent.click(screen.getByTestId('composer.send'));
    await screen.findByTestId('task.page');
    const [first, second] = posted(t);
    expect(posted(t)).toHaveLength(2);
    expect(second).toEqual(first);
    expect(second!.task_id).toBe(first!.task_id);
    expect(second!.events).toHaveLength(2);
    expect(second).not.toHaveProperty('handling');
    expect(second).not.toHaveProperty('placement');
    expect(router.state.location.search).toBe('?tab=terminal');
  });

  it('captures "To-do only" anew once the prompt of a request sent without handling changed or todo is chosen', async () => {
    for (const change of ['prompt', 'choice'] as const) {
      let release: (value: unknown) => void = () => undefined;
      const { t } = await composer({ handling: () => new Promise((resolve) => (release = resolve)) });
      let fail = true;
      t.client.on('POST /v1/tasks', (body) => {
        if (fail) throw new HubError('unavailable', 503);
        return captured(t, body);
      });
      prompt('Build it');
      fireEvent.click(screen.getByTestId('composer.send'));
      await screen.findByTestId('composer.error');
      await act(async () => release(setting({}, { default_handling: change === 'prompt' ? 'todo' : 'session' })));
      await waitFor(() => expect(choice()).toHaveAttribute('data-value'));
      if (change === 'prompt') prompt('Build it again');
      else fireEvent.click(screen.getByTestId('composer.handling.todo'));
      fail = false;
      fireEvent.click(screen.getByTestId('composer.send'));
      await screen.findByTestId('task.page');
      const [first, second] = posted(t);
      expect(second!.events, change).toHaveLength(1);
      expect(second, change).toMatchObject({ handling: 'todo' });
      expect(second!.task_id, change).not.toBe(first!.task_id);
      cleanup();
    }
  });

  it('prepares the task anew when the handling changed after a failed send', async () => {
    const { t } = await composer();
    await waitFor(() => expect(choice()).toHaveAttribute('data-value', 'session'));
    let fail = true;
    t.client.on('POST /v1/tasks', (body) => {
      if (fail) throw new HubError('unavailable', 503);
      return created(t, body);
    });
    prompt('Build it');
    fireEvent.click(screen.getByTestId('composer.send'));
    await screen.findByTestId('composer.error');
    fireEvent.click(screen.getByTestId('composer.send'));
    await waitFor(() => expect(posted(t)).toHaveLength(2));
    fireEvent.click(screen.getByTestId('composer.handling.orchestrator'));
    fail = false;
    fireEvent.click(screen.getByTestId('composer.send'));
    await waitFor(() => expect(posted(t)).toHaveLength(3));
    const [first, second, third] = posted(t);
    expect(second).toEqual(first);
    expect(first).toMatchObject({ handling: 'session' });
    expect(third).toMatchObject({ handling: 'orchestrator' });
    expect(third!.task_id).not.toBe(first!.task_id);
  });

  it('captures the task for "To-do only": no agent, no fields of a start, and its page opens', async () => {
    const { t, router } = await composer({ handling: () => setting({}, { default_handling: 'todo' }) });
    await waitFor(() => expect(choice()).toHaveAttribute('data-value', 'todo'));
    // the fields only an agent's start takes are not shown
    expect(screen.queryByTestId('composer.model')).toBeNull();
    expect(screen.queryByTestId('composer.identity')).toBeNull();
    expect(screen.queryByTestId('composer.attach')).toBeNull();
    prompt('Review the invoices\n\nAll of November.');
    fireEvent.click(screen.getByTestId('composer.send'));
    await screen.findByTestId('task.page');
    const [body] = posted(t);
    expect(body!.events).toHaveLength(1);
    // the captured task names its handling
    expect(body).toMatchObject({ handling: 'todo' });
    expect(router.state.location.pathname).toBe(`/o/${t.org}/t/${body!.task_id as string}`);
    // nothing started: no countdown of a start was shown
    expect(screen.queryByTestId('countdown')).toBeNull();
  });

  it('repeats the same capture after a failure that can pass and prepares it anew after one that cannot', async () => {
    const { t } = await composer();
    fireEvent.click(screen.getByTestId('composer.handling.todo'));
    let answer: 'unavailable' | 'forbidden' | 'ok' = 'unavailable';
    t.client.on('POST /v1/tasks', (body) => {
      if (answer !== 'ok') throw new HubError(answer, answer === 'forbidden' ? 403 : 503);
      return captured(t, body);
    });
    prompt('Review the invoices');
    fireEvent.click(screen.getByTestId('composer.send'));
    expect((await screen.findByTestId('composer.error')).dataset.code).toBe('unavailable');
    fireEvent.click(screen.getByTestId('composer.send'));
    await waitFor(() => expect(posted(t)).toHaveLength(2));
    answer = 'forbidden';
    fireEvent.click(screen.getByTestId('composer.send'));
    await waitFor(() => expect(screen.getByTestId('composer.error').dataset.code).toBe('forbidden'));
    answer = 'ok';
    fireEvent.click(screen.getByTestId('composer.send'));
    await screen.findByTestId('task.page');
    const [first, second, third, fourth] = posted(t);
    expect(second).toEqual(first);
    expect(third).toEqual(first);
    expect(fourth!.task_id).not.toBe(first!.task_id);
  });

  it('says a prompt too long for a captured task in the words of the error catalog', async () => {
    const { t } = await composer();
    fireEvent.click(screen.getByTestId('composer.handling.todo'));
    prompt(`Title\n${'x'.repeat(5000)}`);
    fireEvent.click(screen.getByTestId('composer.send'));
    expect((await screen.findByTestId('composer.error')).dataset.code).toBe('size_exceeded');
    expect(posted(t)).toHaveLength(0);
  });

  it('takes no files with "To-do only": the send waits until they are removed or a session is chosen', async () => {
    await composer();
    const file = new File([new Uint8Array([1, 2, 3])], 'notes.txt', { type: 'text/plain' });
    await act(async () => {
      fireEvent.drop(screen.getByTestId('composer'), { dataTransfer: { files: [file], types: ['Files'] } });
    });
    await waitFor(() => expect(screen.getAllByTestId('composer.attachments.item')).toHaveLength(1));
    prompt('Read the notes');
    expect(screen.getByTestId('composer.send')).toBeEnabled();
    expect(screen.queryByTestId('composer.handling.files')).toBeNull();
    fireEvent.click(screen.getByTestId('composer.handling.todo'));
    expect(screen.getByTestId('composer.send')).toBeDisabled();
    expect(screen.getByTestId('composer.handling.files')).toHaveTextContent(
      'Files go with a prompt: remove them or choose a session.',
    );
  });

  it('speaks German', async () => {
    await composer({ locale: 'de' });
    expect(screen.getByRole('group', { name: 'Wie wird der Task bearbeitet?' })).toBe(choice());
    const [todo, session, orchestrator] = screen.getAllByTestId('composer.handling.option');
    expect(todo).toHaveTextContent(/^Nur To-do$/);
    expect(explained('composer.handling.info')).toContain('Nur To-do: Nichts startet, bis jemand den Task startet.');
    expect(session).toHaveTextContent('Eine Session');
    expect(orchestrator).toHaveTextContent('Orchestrator-Session');
  });
});

describe('"Capture task"', () => {
  async function capture(
    options: { config?: PlatformConfig; default?: string; read?: () => unknown; locale?: 'en' | 'de' } = {},
  ) {
    const t = await taskWorld();
    setConfig(t.store, options.config ?? ON);
    t.client.on(
      `GET /v1/orgs/${t.org}/task-handling`,
      options.read ?? (() => setting({}, { default_handling: options.default ?? 'todo' })),
    );
    t.client.on(`GET /v1/workgroups/${t.wg}`, () => ({ devices: [{}] }));
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
    t.client.on('POST /v1/tasks', (body) =>
      (body as { events: unknown[] }).events.length === 1 ? captured(t, body) : created(t, body),
    );
    mountKit(t, <CaptureForm org={t.org} wgs={[t.wg]} name={() => 'Default'} />, options.locale);
    fireEvent.click(screen.getByTestId('tickets.capture.open'));
    return t;
  }
  const fill = () => {
    fireEvent.change(screen.getByTestId('tickets.capture.title'), { target: { value: 'Rotate keys' } });
    fireEvent.change(screen.getByTestId('tickets.capture.description'), { target: { value: 'All of them.' } });
  };

  it('captures a to-do as before while the hub has the feature off', async () => {
    const t = await capture({ config: OFF });
    expect(screen.queryByTestId('tickets.capture.handling')).toBeNull();
    fill();
    fireEvent.click(screen.getByTestId('tickets.capture.submit'));
    await screen.findByTestId('tickets.capture.done');
    expect(posted(t)[0]!.events).toHaveLength(1);
    expect(posted(t)[0]).not.toHaveProperty('handling');
  });

  const group = () => screen.getByTestId('tickets.capture.handling');

  it('captures a plain to-do before the setting is read: no prompt, no handling, no agent', async () => {
    const t = await capture({ read: () => new Promise(() => undefined) });
    expect(group()).not.toHaveAttribute('data-value');
    for (const option of ['todo', 'session', 'orchestrator']) {
      expect(screen.getByTestId(`tickets.capture.handling.${option}`)).not.toBeChecked();
    }
    fill();
    fireEvent.click(screen.getByTestId('tickets.capture.submit'));
    await screen.findByTestId('tickets.capture.done');
    const [body] = posted(t);
    // only the sealed `task.meta`: the hub stores the handling todo
    expect(body!.events).toHaveLength(1);
    expect(body).not.toHaveProperty('handling');
    // no start: no device step ran
    expect(t.client.of(`GET /v1/workgroups/${t.wg}`)).toHaveLength(0);
  });

  it('captures a plain to-do when the setting cannot be read and nothing is chosen', async () => {
    const t = await capture({
      read: () => {
        throw new HubError('unavailable', 503);
      },
    });
    const failed = await screen.findByTestId('tickets.capture.handling.failed');
    // the form says what it does without a choice: a plain to-do, not the organization's setting
    expect(within(failed).getByRole('alert').textContent).toMatch(
      /^The organization's preselection could not be loaded: .+\. Without a choice, a plain to-do is captured; no agent starts\.$/,
    );
    fill();
    fireEvent.click(screen.getByTestId('tickets.capture.submit'));
    await screen.findByTestId('tickets.capture.done');
    expect(posted(t)[0]!.events).toHaveLength(1);
    expect(posted(t)[0]).not.toHaveProperty('handling');
    expect(t.client.of(`GET /v1/workgroups/${t.wg}`)).toHaveLength(0);
  });

  it('says the failed read of the capture form in German', async () => {
    await capture({
      locale: 'de',
      read: () => {
        throw new HubError('unavailable', 503);
      },
    });
    const failed = await screen.findByTestId('tickets.capture.handling.failed');
    expect(within(failed).getByRole('alert').textContent).toMatch(
      /^Die Vorauswahl der Organisation konnte nicht geladen werden: .+\. Ohne Wahl wird ein einfaches To-do erfasst; kein Agent startet\.$/,
    );
  });

  it('starts the task when the person picks a session although the setting cannot be read', async () => {
    const t = await capture({
      read: () => {
        throw new HubError('unavailable', 503);
      },
    });
    await screen.findByTestId('tickets.capture.handling.failed');
    fireEvent.click(screen.getByTestId('tickets.capture.handling.session'));
    fill();
    fireEvent.click(screen.getByTestId('tickets.capture.submit'));
    await screen.findByTestId('tickets.capture.done');
    expect(posted(t)[0]!.events).toHaveLength(2);
    expect(posted(t)[0]).toMatchObject({ handling: 'session' });
  });

  it('says a setting that cannot be read with "Try again"; a choice of the person is sent', async () => {
    let fail = true;
    const t = await capture({
      read: () => {
        if (fail) throw new HubError('unavailable', 503);
        return setting({}, { default_handling: 'orchestrator' });
      },
    });
    const failed = await screen.findByTestId('tickets.capture.handling.failed');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(group()).not.toHaveAttribute('data-value');
    // read again: the preselection is shown
    fail = false;
    fireEvent.click(screen.getByTestId('tickets.capture.handling.retry'));
    await waitFor(() => expect(group()).toHaveAttribute('data-value', 'orchestrator'));
    expect(screen.queryByTestId('tickets.capture.handling.failed')).toBeNull();
    // the person's choice wins: "To-do only" captures
    fireEvent.click(screen.getByTestId('tickets.capture.handling.todo'));
    fill();
    fireEvent.click(screen.getByTestId('tickets.capture.submit'));
    await screen.findByTestId('tickets.capture.done');
    expect(posted(t)[0]!.events).toHaveLength(1);
    expect(posted(t)[0]).toMatchObject({ handling: 'todo' });
  });

  it('repeats a to-do captured without handling once the preselection is read', async () => {
    let release: (value: unknown) => void = () => undefined;
    const t = await capture({ read: () => new Promise((resolve) => (release = resolve)) });
    let fail = true;
    t.client.on('POST /v1/tasks', (body) => {
      if (fail) throw new HubError('unavailable', 503);
      return (body as { events: unknown[] }).events.length === 1 ? captured(t, body) : created(t, body);
    });
    fill();
    fireEvent.click(screen.getByTestId('tickets.capture.submit'));
    await screen.findByTestId('tickets.capture.error');
    await act(async () => release(setting({}, { default_handling: 'session' })));
    await waitFor(() => expect(group()).toHaveAttribute('data-value', 'session'));
    fireEvent.click(screen.getByTestId('tickets.capture.submit'));
    await waitFor(() => expect(posted(t)).toHaveLength(2));
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).toBeEnabled());
    // a choice of the person after a lost answer: asked first, then a new request with it on the person's word
    fireEvent.click(screen.getByTestId('tickets.capture.handling.orchestrator'));
    fail = false;
    fireEvent.click(screen.getByTestId('tickets.capture.submit'));
    expect(screen.getByTestId('tickets.capture.lost')).toHaveAttribute('data-kind', 'changed');
    expect(posted(t)).toHaveLength(2);
    fireEvent.click(screen.getByTestId('tickets.capture.lost.close'));
    await screen.findByTestId('tickets.capture.done');
    const [first, second, third] = posted(t);
    // the lost request was a plain to-do; it is repeated as it was, not started by the preselection read later
    expect(first!.events).toHaveLength(1);
    expect(first).not.toHaveProperty('handling');
    expect(second).toEqual(first);
    expect(third!.events).toHaveLength(2);
    expect(third).toMatchObject({ handling: 'orchestrator' });
    expect(third!.task_id).not.toBe(first!.task_id);
  });

  it('shows the handling of the kept request again with "Try again with the old input": none chosen', async () => {
    const t = await capture({ read: () => new Promise(() => undefined) });
    t.client.on('POST /v1/tasks', () => {
      throw new HubError('unavailable', 503);
    });
    fill();
    fireEvent.click(screen.getByTestId('tickets.capture.submit'));
    await screen.findByTestId('tickets.capture.error');
    // the person chooses a session after the lost answer: asked first; the old input takes the choice back
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).toBeEnabled());
    fireEvent.click(screen.getByTestId('tickets.capture.handling.orchestrator'));
    expect(screen.getByTestId('tickets.capture.handling.orchestrator')).toBeChecked();
    fireEvent.click(screen.getByTestId('tickets.capture.submit'));
    expect(screen.getByTestId('tickets.capture.lost')).toHaveAttribute('data-kind', 'changed');
    fireEvent.click(screen.getByTestId('tickets.capture.lost.retry'));
    await waitFor(() => expect(posted(t)).toHaveLength(2));
    for (const option of ['todo', 'session', 'orchestrator']) {
      expect(screen.getByTestId(`tickets.capture.handling.${option}`)).not.toBeChecked();
    }
    expect(posted(t)[1]).toEqual(posted(t)[0]);
    expect(posted(t)[0]).not.toHaveProperty('handling');
  });

  it('keeps nothing in doubt when the device step of a start fails before the request goes out', async () => {
    const t = await capture({ default: 'session' });
    await waitFor(() =>
      expect(screen.getByTestId('tickets.capture.handling')).toHaveAttribute('data-value', 'session'),
    );
    t.client.on(`GET /v1/workgroups/${t.wg}`, () => {
      throw new HubError('unavailable', 503);
    });
    fill();
    fireEvent.click(screen.getByTestId('tickets.capture.submit'));
    expect(await screen.findByTestId('tickets.capture.error')).toHaveAttribute('data-lost', 'false');
    expect(posted(t)).toHaveLength(0);
    // a changed input goes without a question: nothing was sent
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).toBeEnabled());
    fireEvent.click(screen.getByTestId('tickets.capture.handling.todo'));
    fireEvent.click(screen.getByTestId('tickets.capture.submit'));
    await screen.findByTestId('tickets.capture.done');
    expect(screen.queryByTestId('tickets.capture.lost')).toBeNull();
    expect(posted(t)).toHaveLength(1);
  });

  it('captures "To-do only" with the handling todo, preselected by the organization', async () => {
    const t = await capture();
    await waitFor(() => expect(screen.getByTestId('tickets.capture.handling')).toHaveAttribute('data-value', 'todo'));
    fill();
    fireEvent.click(screen.getByTestId('tickets.capture.submit'));
    await screen.findByTestId('tickets.capture.done');
    expect(posted(t)[0]!.events).toHaveLength(1);
    expect(posted(t)[0]).toMatchObject({ handling: 'todo' });
  });

  it('starts "Orchestrator session" at once with its first prompt and the ticket fields', async () => {
    const t = await capture();
    await waitFor(() => expect(screen.getByTestId('tickets.capture.handling')).toHaveAttribute('data-value', 'todo'));
    fireEvent.click(screen.getByTestId('tickets.capture.handling.orchestrator'));
    fill();
    fireEvent.change(screen.getByTestId('tickets.capture.urgency'), { target: { value: 'high' } });
    fireEvent.click(screen.getByTestId('tickets.capture.submit'));
    await screen.findByTestId('tickets.capture.done');
    const [body] = posted(t);
    expect(body!.events).toHaveLength(2);
    expect(body).toMatchObject({ handling: 'orchestrator', urgency: 'high' });
    // the device step of a start ran first
    expect(t.client.of(`GET /v1/workgroups/${t.wg}`)).toHaveLength(1);
  });

  it('sends the same started task again after a lost answer', async () => {
    const t = await capture({ default: 'session' });
    await waitFor(() =>
      expect(screen.getByTestId('tickets.capture.handling')).toHaveAttribute('data-value', 'session'),
    );
    let fail = true;
    t.client.on('POST /v1/tasks', (body) => {
      if (fail) throw new HubError('unavailable', 503);
      return (body as { events: unknown[] }).events.length === 1 ? captured(t, body) : created(t, body);
    });
    fill();
    fireEvent.click(screen.getByTestId('tickets.capture.submit'));
    await screen.findByTestId('tickets.capture.error');
    expect(screen.getByTestId('tickets.capture.handling.todo')).toBeEnabled();
    fireEvent.click(screen.getByTestId('tickets.capture.submit'));
    await waitFor(() => expect(posted(t)).toHaveLength(2));
    // another handling after a lost answer: asked first; the old input sends the same request with its handling shown
    await waitFor(() => expect(screen.getByTestId('tickets.capture.submit')).toBeEnabled());
    fireEvent.click(screen.getByTestId('tickets.capture.handling.todo'));
    fireEvent.click(screen.getByTestId('tickets.capture.submit'));
    expect(screen.getByTestId('tickets.capture.lost')).toHaveAttribute('data-kind', 'changed');
    fireEvent.click(screen.getByTestId('tickets.capture.lost.retry'));
    await waitFor(() => expect(posted(t)).toHaveLength(3));
    await waitFor(() => expect(screen.getByTestId('tickets.capture.handling.session')).toBeChecked());
    // then a new request on the person's word (a captured to-do now)
    fail = false;
    await waitFor(() =>
      expect(screen.getByTestId('tickets.capture.lost.retry')).not.toHaveAttribute('aria-disabled', 'true'),
    );
    fireEvent.click(screen.getByTestId('tickets.capture.handling.todo'));
    // the question of the earlier try is still shown: Enter in the form submits
    fireEvent.submit(screen.getByTestId('tickets.capture'));
    expect(screen.getByTestId('tickets.capture.lost')).toHaveAttribute('data-kind', 'changed');
    fireEvent.click(screen.getByTestId('tickets.capture.lost.close'));
    await screen.findByTestId('tickets.capture.done');
    const [first, second, again, third] = posted(t);
    expect(second).toEqual(first);
    expect(again).toEqual(first);
    expect(first).toMatchObject({ handling: 'session' });
    expect(third!.events).toHaveLength(1);
    expect(third).toMatchObject({ handling: 'todo' });
    expect(third!.task_id).not.toBe(first!.task_id);
  });
});

describe('useHandling', () => {
  it("takes only the answer of the current organization's current read", async () => {
    const t = await taskWorld();
    setConfig(t.store, ON);
    const OTHER = '0190f000-0000-7000-8000-0000000000f2';
    const pending: Record<string, (value: unknown) => void> = {};
    for (const org of [t.org, OTHER]) {
      t.client.on(`GET /v1/orgs/${org}/task-handling`, () => new Promise((resolve) => (pending[org] = resolve)));
    }
    const app = appStandIn({ store: t.store, tasks: t.context });
    const { result, rerender, unmount } = renderHook(({ org }: { org: string }) => useHandling(org), {
      initialProps: { org: t.org },
      wrapper: ({ children }) => (
        <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
          {children}
        </AppEnvProvider>
      ),
    });
    expect(result.current).toMatchObject({ on: true, value: null, picked: false, failed: null });
    // another organization before the first answer: the late answer of the first is not taken
    rerender({ org: OTHER });
    await waitFor(() => expect(pending[OTHER]).toBeDefined());
    await act(async () => pending[t.org]!(setting({}, { default_handling: 'todo' })));
    expect(result.current.value).toBeNull();
    await act(async () => pending[OTHER]!(setting({}, { default_handling: 'orchestrator' })));
    expect(result.current.value).toBe('orchestrator');
    // back to the first organization: its answer read for the other one does not count, it is read again
    rerender({ org: t.org });
    expect(result.current.value).toBeNull();
    await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/task-handling`)).toHaveLength(2));
    // an answer after the form is gone changes nothing
    unmount();
    await act(async () => pending[t.org]!(setting()));
  });
});

describe('the handling on the tab "Details"', () => {
  async function details(
    options: { task?: Partial<TaskRow>; config?: PlatformConfig; reader?: boolean; locale?: 'en' | 'de' } = {},
  ) {
    const t = await taskWorld();
    setConfig(t.store, options.config ?? ON);
    putTasks(t.store, [taskRow(t, { state: 'idle', handling: 'session', ...options.task }) as TaskRow]);
    t.client.on(`GET /v1/orgs/${t.org}/models`, () => MODELS);
    t.client.on(`GET /v1/tasks/${TASK}/charges`, () => ({ sessions: [], total_micro_usd: 0, next_before: null }));
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
    t.client.on(`PUT /v1/tasks/${TASK}/handling`, (body) => ({
      task: { ...t.store.getState().tasks.tasks[TASK]!, ...(body as object) },
    }));
    if (options.reader) t.store.update('me', (me) => ({ ...me, userId: 'reader' }));
    mount(t, [{ path: '/', element: <DetailsTab orgId={t.org} taskId={TASK} /> }], '/', options.locale);
    await screen.findByTestId('task.model');
    return t;
  }
  const current = () => screen.getByTestId('task.handling.current');

  it('shows nothing of it while the hub has the feature off', async () => {
    await details({ config: OFF });
    expect(screen.queryByTestId('task.handling')).toBeNull();
  });

  const choice = () => screen.getByTestId('task.handling.choice');
  const option = (value: string) => choice().querySelector<HTMLOptionElement>(`option[value="${value}"]`)!;
  const choose = (value: string) => fireEvent.change(choice(), { target: { value } });

  it('says the refusal of an orchestrator session for a task on the third program, and offers no such change', async () => {
    // the hub refuses it (ADR-1012 section 7): `409 combination_unavailable` with `profile`
    const t = await details();
    t.client.on(`PUT /v1/tasks/${TASK}/handling`, () => {
      throw new HubError('combination_unavailable', 409, { reason: 'profile' });
    });
    choose('orchestrator');
    const failed = await screen.findByTestId('task.handling.failed');
    expect(failed).toHaveAttribute('data-code', 'profile');
    expect(failed).toHaveTextContent('The agent program of this task cannot run an orchestrator session.');
    cleanup();
    // the first and the second program run it: the option can be chosen
    for (const triple of [CLAUDE_SUB, CODEX_KEY]) {
      await details({ config: MULTI, task: { combination: { ...triple, model_id: null } } as Partial<TaskRow> });
      expect(option('orchestrator')).not.toBeDisabled();
      expect(screen.queryByTestId('task.handling.choice.orchestrator.unavailable')).toBeNull();
      cleanup();
    }
    // a task pinned to the third: the option is shown but cannot be chosen, with the same sentence
    await details({ config: MULTI, task: { combination: { ...AGY_SUB, model_id: null } } as Partial<TaskRow> });
    expect(option('orchestrator')).toBeDisabled();
    expect(option('session')).not.toBeDisabled();
    expect(screen.getByTestId('task.handling.choice.orchestrator.unavailable')).toHaveTextContent(
      'The agent program of this task cannot run an orchestrator session.',
    );
    cleanup();
    // in German as well
    await details({
      locale: 'de',
      config: MULTI,
      task: { combination: { ...AGY_SUB, model_id: null } } as Partial<TaskRow>,
    });
    expect(screen.getByTestId('task.handling.choice.orchestrator.unavailable')).toHaveTextContent(
      'Das Agentenprogramm dieses Tasks kann keine Orchestrator-Session ausführen.',
    );
  });

  it('names the default model of a task without one by what it runs on, in the picker only', async () => {
    // the owner's select "Model": its default entry, and what the default runs on behind the (i) beside it
    const select = () => screen.findByTestId('task.model.select');
    const entry = async () => (await select()).querySelector('option[value=""]')!;
    const picked = async () => {
      await select();
      return explained('task.model.info');
    };
    const ROLE =
      "Without a chosen model: the organization's model for how the task is handled, else the model of your settings.";
    // a to-do takes the organization's model of its handling with its first agent
    await details({ task: { handling: 'todo', main_session_id: null, model_id: null } });
    expect(await entry()).toHaveTextContent(/^Default$/);
    expect(await select()).toHaveValue('');
    expect(await picked()).toContain(ROLE);
    cleanup();
    // what decides is that the task never had an agent, not its handling: a to-do changed to an orchestrator or to one
    // session before its first start still takes the role model with its first agent (handling `on_first_start`)
    for (const handling of ['orchestrator', 'session'] as const) {
      await details({ task: { handling, main_session_id: null, model_id: null } });
      expect(await picked()).toContain(ROLE);
      cleanup();
    }
    // a task whose agent has started keeps the model of the settings: a role model is stored only with a new task
    await details({
      task: { handling: 'session', main_session_id: '0190f000-0000-7000-8000-0000000000a1', model_id: null },
    });
    expect(await entry()).toHaveTextContent(/^Default$/);
    expect(await picked()).toContain(
      "Without a chosen model: the model of your settings; the organization's model for how a task is handled " +
        'applies only to a new task and to the first agent of a to-do.',
    );
    cleanup();
    // a task pinned to a further program runs that program's default model
    await details({
      config: MULTI,
      task: { handling: 'session', model_id: null, combination: { ...CODEX_KEY, model_id: null } } as Partial<TaskRow>,
    });
    expect(await picked()).toContain(PROGRAM_LINE);
    cleanup();
    // task handling off: the settings, as before (a reader reads it as the value)
    await details({ config: OFF, task: { model_id: null }, reader: true });
    expect(screen.getByTestId('task.model.chosen')).toHaveTextContent(/^Default \(settings\)$/);
  });

  it('shows the hub\'s handling, "Not named" for an older hub\'s row', async () => {
    await details({ task: { handling: 'orchestrator' }, reader: true });
    expect(screen.getByTestId('task.handling')).toHaveAccessibleName('Handling');
    expect(current()).toHaveTextContent('Orchestrator session');
    expect(current()).toHaveAttribute('data-handling', 'orchestrator');
    cleanup();
    // a row of an older hub names no handling
    await details({ task: { handling: undefined } as unknown as Partial<TaskRow>, reader: true });
    expect(current()).toHaveTextContent('Not named');
    cleanup();
    // a writer's select: the hub's handling chosen
    await details({ task: { handling: 'orchestrator' } });
    expect(choice()).toHaveValue('orchestrator');
    expect(choice()).toHaveAttribute('data-value', 'orchestrator');
  });

  it('lets a writer choose it in the select, saved at once, with no sentence about it', async () => {
    const t = await details({ task: { handling: 'todo' } });
    expect(choice()).toHaveValue('todo');
    expect(screen.queryByTestId('task.handling.next')).toBeNull();
    // when a change applies stays reachable: behind the (i) beside the select
    expect(screen.queryByTestId('task.handling.info.sheet')).toBeNull();
    fireEvent.click(screen.getByTestId('task.handling.info'));
    expect(screen.getByTestId('task.handling.info.text')).toHaveTextContent(
      "A change applies to the task's next session; a running session keeps its handling.",
    );
    fireEvent.click(screen.getByTestId('task.handling.info.close'));
    expect(screen.queryByTestId('task.handling.info.sheet')).toBeNull();
    expect(screen.queryByTestId('task.handling.change')).toBeNull();
    choose('orchestrator');
    await waitFor(() => expect(choice()).toHaveValue('orchestrator'));
    expect(t.client.of(`PUT /v1/tasks/${TASK}/handling`).map((call) => call.body)).toEqual([
      { handling: 'orchestrator' },
    ]);
  });

  it("says the hub's refusals in words, any other in the words of the error catalog", async () => {
    const t = await details();
    const refuse = (error: HubError) =>
      t.client.on(`PUT /v1/tasks/${TASK}/handling`, () => {
        throw error;
      });
    const cases: [HubError, string, string][] = [
      [
        new HubError('conflict', 409, { reason: 'running' }),
        'running',
        "Only while no session runs: the task's session is still running.",
      ],
      [new HubError('conflict', 409, { reason: 'closed' }), 'closed', 'A closed task keeps its handling.'],
      [
        new HubError('forbidden', 403, { reason: 'orchestrator' }),
        'orchestrator',
        'The task of your orchestrator is always handled by one session.',
      ],
      [
        new HubError('forbidden', 403, { reason: 'analysis' }),
        'analysis',
        'An analysis is always handled by one session.',
      ],
      [
        new HubError('conflict', 409, { reason: 'started' }),
        'started',
        'A task whose agent has started cannot become a to-do again: choose one session or an orchestrator session.',
      ],
    ];
    for (const [error, code, text] of cases) {
      refuse(error);
      choose('todo');
      await waitFor(() => expect(screen.getByTestId('task.handling.failed')).toHaveAttribute('data-code', code));
      expect(screen.getByTestId('task.handling.failed')).toHaveTextContent(text);
    }
    let release: () => void = () => undefined;
    t.client.on(
      `PUT /v1/tasks/${TASK}/handling`,
      () => new Promise((_, reject) => (release = () => reject(new HubError('unavailable', 503)))),
    );
    choose('orchestrator');
    // busy: nothing can be chosen twice, and the earlier refusal is gone
    await waitFor(() => expect(choice()).toBeDisabled());
    expect(screen.queryByTestId('task.handling.failed')).toBeNull();
    await act(async () => release());
    const alert = await screen.findByTestId('task.handling.failed');
    expect(alert).toHaveAttribute('data-code', 'unavailable');
    expect(alert.textContent).toMatch(/^The handling could not be changed: /);
    expect(choice()).toBeEnabled();
  });

  it('offers no select to a reader or on a closed task, and speaks German', async () => {
    await details({ reader: true });
    expect(screen.getByTestId('task.handling')).toBeInTheDocument();
    expect(screen.queryByTestId('task.handling.choice')).toBeNull();
    cleanup();
    await details({ task: { state: 'closed', closed_at: '2026-11-21T13:00:00.000Z' } });
    expect(screen.queryByTestId('task.handling.choice')).toBeNull();
    cleanup();
    await details({ locale: 'de', task: { handling: 'todo' }, reader: true });
    expect(screen.getByTestId('task.handling')).toHaveAccessibleName('Bearbeitung');
    expect(current()).toHaveTextContent('Nur To-do');
  });
});

describe('the task overview', () => {
  const A = '0190f000-0000-7000-8000-00000000000a';
  const B = '0190f000-0000-7000-8000-00000000000b';
  async function overview(config: PlatformConfig = ON) {
    const t = await taskWorld();
    setConfig(t.store, config);
    t.store.update('me', (me) => ({
      ...me,
      profile: { orgs: [{ org_id: t.org, role: 'admin', private: true, default_wg: t.wg }] },
    }));
    const rowA = taskRow(t, { task_id: A, number: 1, status: 'todo', handling: 'orchestrator' }) as TaskRow;
    const rowB = taskRow(t, {
      task_id: B,
      number: 2,
      status: 'todo',
      handling: 'todo',
      main_session_id: null,
    }) as TaskRow;
    putEvents(t.store, t.org, [
      entry(t, t.org, 1, { kind: 'wg.profile', wg: t.wg }, { name: 'Default' }),
      entry(t, t.org, 2, { kind: 'member.profile', ref: t.me.id }, { display_name: 'Ada' }),
    ]);
    putEvents(t.store, t.wg, [
      entry(t, t.wg, 3, { kind: 'task.meta', task: A }, { title: 'Coordinate release' }),
      entry(t, t.wg, 4, { kind: 'task.meta', task: B }, { title: 'Review invoices' }),
    ]);
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: [rowA, rowB], next_before: null }));
    t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, () => ({
      by_status: { todo: 2, inProgress: 0, completed: 0 },
      by_urgency: { low: 0, normal: 2, high: 0, urgent: 0 },
      by_overview: { working: 0, waiting: 0, no_agent: 2 },
      total: 2,
    }));
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null }));
    t.client.on(`GET /v1/orgs/${t.org}/task-handling`, () => setting());
    t.client.on('POST /v1/events', () => ({ results: [{ id: 'x', scope_id: t.org, scope_seq: 900 }] }));
    const router = createMemoryRouter([{ path: '/o/:org/tasks', element: <OverviewScreen /> }], {
      // "More filters" of the filter bar opened by the address (`?filters=1`), where the handling filter stands
      initialEntries: [`/o/${t.org}/tasks?filters=1`],
      future: ROUTER_FUTURE,
    });
    const app = appStandIn({ store: t.store, tasks: t.context });
    render(
      <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
        <I18nProvider value={createI18n('en')}>
          <RouterProvider router={router} future={PROVIDER_FUTURE} />
        </I18nProvider>
      </AppEnvProvider>,
    );
    await waitFor(() => expect(screen.getAllByTestId('tasks.row.title')).toHaveLength(2));
    return t;
  }
  const titles = () => screen.getAllByTestId('tasks.row.title').map((node) => node.textContent);

  it('filters the list by the handling and names the filter above it', async () => {
    await overview();
    const select = screen.getByTestId('tasks.filter.handling');
    expect(select).toHaveAccessibleName('Handling');
    expect(
      within(select)
        .getAllByRole('option')
        .map((node) => node.textContent),
    ).toEqual(['All', 'To-do only', 'One session', 'Orchestrator session']);
    fireEvent.change(select, { target: { value: 'todo' } });
    await waitFor(() => expect(titles()).toEqual(['Review invoices']));
    // a chip of the filter bar names it
    const chip = screen.getAllByTestId('tasks.filter.active').find((node) => node.dataset.key === 'handling')!;
    expect(chip).toHaveTextContent('Handling: 1 chosen');
    fireEvent.change(select, { target: { value: '' } });
    await waitFor(() => expect(titles()).toHaveLength(2));
    fireEvent.change(select, { target: { value: 'orchestrator' } });
    await waitFor(() => expect(titles()).toEqual(['Coordinate release']));
    fireEvent.click(screen.getByTestId('tasks.filter.reset'));
    await waitFor(() => expect(titles()).toHaveLength(2));
    expect(screen.getByTestId('tasks.filter.handling')).toHaveValue('');
  });

  it('shows the column "Handling" in the table, filtered in its header, and keeps it out of a saved view', async () => {
    const t = await overview();
    fireEvent.click(screen.getByTestId('tasks.mode.table'));
    fireEvent.click(await screen.findByTestId('table.columns'));
    fireEvent.change(screen.getByTestId('table.columns.picker.search'), { target: { value: 'Handling' } });
    const item = screen.getAllByTestId('table.columns.item').find((node) => node.dataset.column === 'handling')!;
    expect(item).toHaveTextContent('Handling');
    fireEvent.click(within(item).getByTestId('table.columns.toggle'));
    fireEvent.click(within(item).getByTestId('table.columns.wider'));
    const cell = (task: string) =>
      within(
        screen
          .getAllByTestId('table.row')
          .find((row) => row.dataset.task === task)!
          .querySelector('[data-column="handling"]') as HTMLElement,
      ).getByTestId('table.value');
    await waitFor(() => expect(cell(A)).toHaveTextContent('Orchestrator session'));
    expect(cell(B)).toHaveTextContent('To-do only');
    // no edit in the cell: the task page changes it
    expect(
      within(
        screen.getAllByTestId('table.row')[0]!.querySelector('[data-column="handling"]') as HTMLElement,
      ).queryByTestId('table.edit.open'),
    ).toBeNull();
    // the filter stands in the column's header, not above
    expect(screen.queryByTestId('tasks.filter.handling')).toBeNull();
    const header = screen.getByTestId('table.filter.handling');
    expect(header).toHaveAccessibleName('Filter Handling');
    // the three values to choose, as above the list
    expect(
      within(header)
        .getAllByRole('option')
        .map((node) => node.getAttribute('value')),
    ).toEqual(['', 'todo', 'session', 'orchestrator']);
    fireEvent.change(header, { target: { value: 'todo' } });
    await waitFor(() => expect(screen.getAllByTestId('table.row')).toHaveLength(1));
    // sorted by its words
    fireEvent.change(header, { target: { value: '' } });
    const sort = screen.getAllByTestId('table.header').find((node) => node.dataset.column === 'handling')!;
    fireEvent.click(within(sort).getByTestId('table.sort'));
    await waitFor(() => expect(screen.getAllByTestId('table.row').map((row) => row.dataset.task)).toEqual([A, B]));
    // a saved view keeps no column "Handling"
    fireEvent.click(screen.getByTestId('views.save-as'));
    fireEvent.change(screen.getByTestId('views.name'), { target: { value: 'Mine' } });
    fireEvent.click(screen.getByTestId('views.submit'));
    await waitFor(() => expect(t.client.of('POST /v1/events')).toHaveLength(1));
    expect(screen.queryByTestId('views.error')).toBeNull();
  });

  it('offers neither filter nor column while the hub has the feature off', async () => {
    await overview(OFF);
    expect(screen.queryByTestId('tasks.filter.handling')).toBeNull();
    fireEvent.click(screen.getByTestId('tasks.mode.table'));
    fireEvent.click(await screen.findByTestId('table.columns'));
    fireEvent.change(screen.getByTestId('table.columns.picker.search'), { target: { value: 'Handling' } });
    expect(screen.getByTestId('table.columns.picker.none')).toBeInTheDocument();
  });
});

describe('the page "Task handling"', () => {
  /** The coordinator as the hub's catalogue lists it (the fields the web uses). */
  const COORDINATOR_ENTRY = {
    name: 'coordinator',
    version: 1,
    title: { de: 'Koordinator', en: 'Coordinator' },
    summary: { de: 'Der Hub führt.', en: 'The hub leads.' },
    needs_all: [],
  };
  async function page(
    options: { member?: boolean; read?: () => unknown; models?: () => unknown; locale?: 'en' | 'de' } = {},
  ) {
    const t = await taskWorld({ member: options.member ?? false });
    setConfig(t.store, ON);
    t.client.on(`GET /v1/orgs/${t.org}/task-handling`, options.read ?? (() => setting()));
    t.client.on(`GET /v1/orgs/${t.org}/models`, options.models ?? (() => MODELS));
    t.client.on('GET /v1/modes', () => ({ modes: [COORDINATOR_ENTRY] }));
    t.client.on(`PUT /v1/orgs/${t.org}/task-handling`, (body) =>
      setting({ stored: true, set_at: '2026-12-12T10:00:00.000Z' }, body as Record<string, unknown>),
    );
    mount(
      t,
      [{ path: '/o/:org/settings/task-handling', element: <TaskHandlingScreen /> }],
      `/o/${t.org}/settings/task-handling`,
      options.locale,
    );
    return t;
  }
  const select = (field: string) => screen.getByTestId(`task-handling.${field}.select`);

  it('is a page of the category "Organization" only while the hub has the feature on', () => {
    const entry = navEntries().find((item) => item.id === 'task-handling')!;
    expect(entry).toMatchObject({
      to: '/o/:org/settings/task-handling',
      category: 'org',
      labelKey: 'taskhandling.nav',
    });
    expect(entry.hidden!({ config: { config: ON } } as never)).toBe(false);
    expect(entry.hidden!({ config: { config: OFF } } as never)).toBe(true);
    const paths = (config: PlatformConfig) => screenRoutes(undefined, featureCheck(config)).map((route) => route.path);
    expect(paths(ON)).toContain('/o/:org/settings/task-handling');
    expect(paths(OFF)).not.toContain('/o/:org/settings/task-handling');
    expect(createI18n('en').t('taskhandling.nav')).toBe('Task handling');
    expect(createI18n('de').t('taskhandling.nav')).toBe('Task-Bearbeitung');
  });

  it('shows the values with where each applies and its default, for an admin to save', async () => {
    const t = await page();
    expect(await screen.findByTestId('task-handling.form')).toHaveAttribute('data-admin', 'true');
    expect(screen.getByTestId('task-handling.title')).toHaveTextContent('Task handling');
    expect(screen.getByTestId('task-handling.stored')).toHaveTextContent('The organization uses the defaults.');
    await waitFor(() => expect(select('orchestratorModel')).toHaveDisplayValue('Fable 5.2'));
    expect(screen.getByLabelText('Orchestrator model')).toBe(select('orchestratorModel'));
    expect(explained('task-handling.orchestratorModel.info')).toBe(
      "Applies when nobody chose a model for the task and the workgroup's default agent names none, and only where " +
        "the task's agent runs this model.",
    );
    expect(screen.getByTestId('task-handling.orchestratorModel.default')).toHaveTextContent('Default: Fable 5.2');
    // every subagent of an orchestrator task at any depth, not only a child of the orchestrator session (ADR-1012 §4)
    expect(explained('task-handling.executorModel.info')).toBe(
      'For the subagents of a task handled by an orchestrator session, at any depth, when their request names no ' +
        'model. A subagent below one that named its own model follows that one. A model a person chose for the task ' +
        "comes first. Applies only where the task's agent runs this model.",
    );
    expect(screen.getByTestId('task-handling.executorModel.default')).toHaveTextContent('Default: Opus 5.5');
    expect(explained('task-handling.sessionModel.info')).toBe(
      "Applies when nobody chose a model for the task and the workgroup's default agent names none, and only where " +
        "the task's agent runs this model.",
    );
    // the preselection of both forms and the hub's handling of a task with a prompt that names none (`for_new_task`)
    expect(explained('task-handling.defaultHandling.info')).toBe(
      'Preselected in “New task” and “Capture task”. A new task with a prompt that names no handling, also from the ' +
        'agent tool, takes it as well; with “To-do only” such a task runs as one session.',
    );
    expect(screen.getByTestId('task-handling.defaultHandling.default')).toHaveTextContent('Default: One session');
    expect(screen.getByTestId('task-handling.defaultHandling.choice')).toHaveAttribute('data-value', 'session');
    // the preselection is a select of the three handlings, named by its label
    expect(screen.getByRole('combobox', { name: 'Preselected handling' })).toBe(
      screen.getByTestId('task-handling.defaultHandling.choice'),
    );
    // the models of the hub, in its order
    expect(
      within(select('executorModel'))
        .getAllByRole('option')
        .map((node) => node.getAttribute('value')),
    ).toEqual(MODELS.models.map((item) => item.model_id));
    fireEvent.change(select('orchestratorModel'), { target: { value: 'claude-opus-5-5' } });
    fireEvent.change(screen.getByTestId('task-handling.defaultHandling.choice'), { target: { value: 'orchestrator' } });
    fireEvent.click(screen.getByTestId('task-handling.save'));
    await screen.findByTestId('task-handling.saved');
    expect(t.client.of(`PUT /v1/orgs/${t.org}/task-handling`)[0]!.body).toEqual({
      orchestrator_model: 'claude-opus-5-5',
      executor_model: 'claude-opus-5-5',
      session_model: 'claude-opus-5-5',
      default_handling: 'orchestrator',
      default_modes: [],
    });
    // the page shows the setting as the hub stored it
    expect(screen.getByTestId('task-handling.stored')).toHaveTextContent('Set by the organization:');
    expect(screen.getByTestId('task-handling.set-at')).toBeInTheDocument();
    expect(select('orchestratorModel')).toHaveValue('claude-opus-5-5');
    // a new change takes the saved line away
    fireEvent.change(select('sessionModel'), { target: { value: 'claude-fable-5-2' } });
    expect(screen.queryByTestId('task-handling.saved')).toBeNull();
  });

  it('fills the defaults with "Back to the defaults" and shows a stored model the list does not name', async () => {
    const t = await page({
      read: () =>
        setting(
          { stored: true, set_at: '2026-12-10T08:00:00.000Z' },
          { session_model: 'gpt-x', default_handling: 'todo' },
        ),
    });
    await screen.findByTestId('task-handling.form');
    await waitFor(() => expect(select('sessionModel')).toHaveDisplayValue('gpt-x (not in the list)'));
    // the default is the hub's default, not the value in effect
    expect(screen.getByTestId('task-handling.sessionModel.default')).toHaveTextContent('Default: Opus 5.5');
    expect(screen.getByTestId('task-handling.defaultHandling.default')).toHaveTextContent('Default: One session');
    expect(screen.getByTestId('task-handling.defaultHandling.choice')).toHaveAttribute('data-value', 'todo');
    fireEvent.click(screen.getByTestId('task-handling.reset'));
    expect(select('sessionModel')).toHaveValue('claude-opus-5-5');
    expect(screen.getByTestId('task-handling.defaultHandling.choice')).toHaveAttribute('data-value', 'session');
    // nothing is saved until "Save"
    expect(t.client.of(`PUT /v1/orgs/${t.org}/task-handling`)).toHaveLength(0);
  });

  it('sets the preselected working modes: none by default, the coordinator by the title of the catalogue', async () => {
    const t = await page();
    await screen.findByTestId('task-handling.form');
    expect(screen.getByLabelText('Preselected working modes')).toBe(select('defaultModes'));
    expect(select('defaultModes')).toHaveValue('');
    expect(screen.getByTestId('task-handling.defaultModes.default')).toHaveTextContent('Default: None');
    await waitFor(() =>
      expect(
        within(select('defaultModes'))
          .getAllByRole('option')
          .map((node) => node.textContent),
      ).toEqual(['None', 'Coordinator']),
    );
    expect(explained('task-handling.defaultModes.info')).toBe(
      "Ticked in “New task”, where everyone may untick them, and named by the agent tool's “task create” unless " +
        '“--no-coordinator” is given. Existing tasks keep their modes.',
    );
    const saves = () => t.client.of(`PUT /v1/orgs/${t.org}/task-handling`).map((call) => call.body);
    fireEvent.change(select('defaultModes'), { target: { value: 'coordinator' } });
    fireEvent.click(screen.getByTestId('task-handling.save'));
    await screen.findByTestId('task-handling.saved');
    expect(saves()[0]).toMatchObject({ default_modes: ['coordinator'] });
    expect(select('defaultModes')).toHaveValue('coordinator');
    // none again by hand, and by "Back to the defaults"
    fireEvent.change(select('defaultModes'), { target: { value: '' } });
    expect(select('defaultModes')).toHaveValue('');
    fireEvent.change(select('defaultModes'), { target: { value: 'coordinator' } });
    fireEvent.click(screen.getByTestId('task-handling.reset'));
    expect(select('defaultModes')).toHaveValue('');
    fireEvent.click(screen.getByTestId('task-handling.save'));
    await waitFor(() => expect(saves()).toHaveLength(2));
    expect(saves()[1]).toMatchObject({ default_modes: [] });
    // a refusal at the field is said there
    await screen.findByTestId('task-handling.saved');
    t.client.on(`PUT /v1/orgs/${t.org}/task-handling`, () => {
      throw new HubError('params_invalid', 400, { pointers: ['/default_modes'] });
    });
    fireEvent.click(screen.getByTestId('task-handling.save'));
    expect(await screen.findByTestId('task-handling.defaultModes.invalid')).toBeInTheDocument();
    expect(select('defaultModes')).toHaveAttribute('aria-invalid', 'true');
  });

  it('shows no working modes of a hub older than the field, and saves without it', async () => {
    const old = Object.fromEntries(Object.entries(SETTINGS).filter(([name]) => name !== 'default_modes'));
    const t = await page({ read: () => ({ settings: old, defaults: old, stored: false, set_at: null }) });
    await screen.findByTestId('task-handling.form');
    expect(screen.queryByTestId('task-handling.defaultModes')).toBeNull();
    fireEvent.click(screen.getByTestId('task-handling.save'));
    await screen.findByTestId('task-handling.saved');
    expect(t.client.of(`PUT /v1/orgs/${t.org}/task-handling`)[0]!.body).toEqual(old);
    cleanup();
    // defaults without the field name none
    await page({ read: () => ({ ...setting(), defaults: old }) });
    expect(await screen.findByTestId('task-handling.defaultModes.default')).toHaveTextContent('Default: None');
  });

  it('names the fields the hub refuses and the reason', async () => {
    const t = await page();
    await screen.findByTestId('task-handling.form');
    t.client.on(`PUT /v1/orgs/${t.org}/task-handling`, () => {
      throw new HubError('params_invalid', 400, { pointers: ['/executor_model', '/default_handling'] });
    });
    fireEvent.click(screen.getByTestId('task-handling.save'));
    const alert = await screen.findByTestId('task-handling.failed');
    expect(alert).toHaveAttribute('data-code', 'params_invalid');
    expect(alert.textContent).toMatch(/^Saving failed: /);
    expect(screen.getByTestId('task-handling.executorModel.invalid')).toHaveTextContent(
      'Not allowed for this organization.',
    );
    expect(select('executorModel')).toHaveAttribute('aria-invalid', 'true');
    expect(screen.getByTestId('task-handling.defaultHandling.invalid')).toBeInTheDocument();
    expect(screen.queryByTestId('task-handling.orchestratorModel.invalid')).toBeNull();
    expect(select('orchestratorModel')).not.toHaveAttribute('aria-invalid');
  });

  it('is read-only for a member', async () => {
    const t = await page({ member: true });
    expect(await screen.findByTestId('task-handling.form')).toHaveAttribute('data-admin', 'false');
    expect(screen.getByTestId('task-handling.readonly')).toHaveTextContent(
      'Only an admin of the organization changes this setting.',
    );
    expect(screen.queryByTestId('task-handling.save')).toBeNull();
    expect(screen.queryByTestId('task-handling.reset')).toBeNull();
    expect(select('orchestratorModel')).toBeDisabled();
    expect(screen.getByTestId('task-handling.defaultHandling.choice')).toBeDisabled();
    expect(select('defaultModes')).toBeDisabled();
    expect(t.client.of(`PUT /v1/orgs/${t.org}/task-handling`)).toHaveLength(0);
  });

  it('keeps the stored models while the hub has stored no model list, and saves them unchanged', async () => {
    // the hub stores the list before it is asked for (ADR-5092): without one yet it names no model and no time
    const t = await page({ models: () => ({ default: MODELS.default, models: [], withheld: [], computed_at: null }) });
    await screen.findByTestId('task-handling.form');
    await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/models`)).toHaveLength(1));
    await act(async () => undefined);
    expect(screen.queryByTestId('task-handling.models-failed')).toBeNull();
    // each stored model stays the shown value, by its ID
    expect(select('orchestratorModel')).toHaveValue('claude-fable-5-2');
    expect(select('orchestratorModel')).toHaveDisplayValue('claude-fable-5-2 (not in the list)');
    expect(select('executorModel')).toHaveValue('claude-opus-5-5');
    expect(select('sessionModel')).toHaveValue('claude-opus-5-5');
    fireEvent.click(screen.getByTestId('task-handling.save'));
    await screen.findByTestId('task-handling.saved');
    expect(t.client.of(`PUT /v1/orgs/${t.org}/task-handling`)[0]!.body).toEqual({
      orchestrator_model: 'claude-fable-5-2',
      executor_model: 'claude-opus-5-5',
      session_model: 'claude-opus-5-5',
      default_handling: 'session',
      default_modes: [],
    });
  });

  it('says while it loads and when it cannot be read, with "Reload"; a list of models that fails is said', async () => {
    let fail = true;
    let release: (value: unknown) => void = () => undefined;
    await page({
      read: () =>
        fail ? Promise.reject(new HubError('forbidden', 403)) : new Promise((resolve) => (release = resolve)),
      models: () => Promise.reject(new HubError('unavailable', 503)),
    });
    const alert = await screen.findByTestId('task-handling.load-failed');
    expect(alert).toHaveAttribute('data-code', 'forbidden');
    fail = false;
    fireEvent.click(screen.getByTestId('task-handling.reload'));
    expect(await screen.findByTestId('task-handling.loading')).toHaveTextContent('Loading the setting…');
    await act(async () => release(setting()));
    await screen.findByTestId('task-handling.form');
    expect(await screen.findByTestId('task-handling.models-failed')).toHaveTextContent(
      /^The list of models could not be loaded: /,
    );
    // without the list each stored model is shown by its ID
    expect(select('orchestratorModel')).toHaveDisplayValue('claude-fable-5-2 (not in the list)');
    expect(screen.getByTestId('task-handling.orchestratorModel.default')).toHaveTextContent(
      'Default: claude-fable-5-2',
    );
  });

  it('speaks German', async () => {
    await page({ locale: 'de' });
    await screen.findByTestId('task-handling.form');
    expect(screen.getByTestId('task-handling.title')).toHaveTextContent('Task-Bearbeitung');
    expect(screen.getByLabelText('Orchestrator-Modell')).toBe(select('orchestratorModel'));
    expect(screen.getByTestId('task-handling.save')).toHaveTextContent('Speichern');
    expect(screen.getByTestId('task-handling.reset')).toHaveTextContent('Zurück zu den Standardwerten');
    expect(explained('task-handling.defaultHandling.info')).toBe(
      'Vorausgewählt in „Neuer Task“ und „Task erfassen“. Auch ein neuer Task mit Prompt, der keine Bearbeitung nennt, ' +
        'nimmt sie, auch aus dem Agent-Tool; bei „Nur To-do“ läuft ein solcher Task als eine Session.',
    );
    expect(screen.getByLabelText('Vorausgewählte Arbeitsweisen')).toBe(select('defaultModes'));
    await waitFor(() => expect(select('defaultModes')).toHaveTextContent('KeineKoordinator'));
    expect(explained('task-handling.executorModel.info')).toBe(
      'Für die Subagents eines Tasks mit Orchestrator-Session, in jeder Tiefe, wenn ihre Anfrage kein Modell nennt. ' +
        'Ein Subagent unter einem, der sein eigenes Modell nannte, folgt diesem. Ein Modell, das eine Person für den ' +
        'Task gewählt hat, geht vor. Gilt nur, wo der Agent des Tasks dieses Modell ausführt.',
    );
  });
});
