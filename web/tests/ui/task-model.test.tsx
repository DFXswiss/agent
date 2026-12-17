// The model of a task in the web client (ADR-641 section 7, 06-web.md sections 4.1 and 5.2b) in jsdom against the core
// task world: the field "Model" of the form "New task" from the hub's list (`GET /v1/orgs/{org}/models`) – "Default
// (settings)" first, every model with its label, retirement day and reason, the used-up ones selectable with the line
// that the task waits, the others and the withheld ones not – and `model_id` in `POST /v1/tasks`; the tab "Details" with
// the task's model, the model its main session runs on and "Change" (choose, clear, cancel, a refusal, a list that
// cannot be read); readers and closed tasks without "Change"; German.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { useParams } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import { createI18n, formatClock, localTimeZone } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { putSession, putTasks, type SessionRow, type TaskRow } from '../../src/core/store/slices/tasks';
import { Composer } from '../../src/ui/composer/Composer';
import { useOrgModels } from '../../src/ui/composer/ModelChoice';
import { I18nProvider } from '../../src/ui/i18n';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { DetailsTab } from '../../src/ui/task-tabs/details/DetailsTab';
import { access, model, MODELS, summary, UNTIL } from '../core/tasks/models-fixtures';
import { sessionRow, taskRow, taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount, TASK } from './chat-world';
import { appStandIn } from './app-stand-in';

const EN = createI18n('en');
const clock = (iso: string, locale: 'en' | 'de' = 'en') =>
  formatClock(Date.parse(iso), { locale, timeZone: localTimeZone(), now: Date.now() });
const options = (select: HTMLElement) => within(select).getAllByRole('option') as HTMLOptionElement[];
const created = (t: TaskWorld, body: unknown) => ({
  task: taskRow(t, { task_id: (body as { task_id: string }).task_id }),
  session: { session_id: 's1', state: 'requested', device_id: 'd', estimate_ms: 3000 },
  events: [],
});
/** One working mode (ADR-098), so a retry compares a chosen mode as well. */
const MODES = {
  modes: [
    {
      name: 'test',
      version: 1,
      title: { de: 'Testmodus', en: 'Test mode' },
      summary: { de: 'Über Testmodus', en: 'About Test mode' },
      brief: 'Working mode: test',
      operations: [],
      drivers: [],
      settings: { type: 'object', properties: {}, additionalProperties: false },
      needs: { modes: [], prerequisites: [] },
      accesses: [],
      passes_on: false,
      test: false,
      needs_all: [],
    },
  ],
};

describe('the field "Model" of a new task', () => {
  async function composer(models: () => unknown = () => MODELS, locale: 'en' | 'de' = 'en') {
    const t = await taskWorld();
    t.client.on('GET /v1/modes', () => MODES);
    t.client.on(`GET /v1/orgs/${t.org}/models`, models);
    t.client.on(`GET /v1/workgroups/${t.wg}`, () => ({ devices: [{}] }));
    t.client.on('POST /v1/tasks', (body) => created(t, body));
    mount(t, [{ path: '/', element: <Composer org={t.org} wg={t.wg} /> }], '/', locale);
    return t;
  }

  it('lists the models of the hub with their reasons and the withheld ones', async () => {
    await composer();
    const select = await screen.findByTestId('composer.model');
    expect(screen.getByLabelText('Model')).toBe(select);
    expect(select).toHaveValue('');
    const all = options(select);
    expect(all.map((item) => [item.value, item.textContent, item.disabled])).toEqual([
      ['', 'Default (settings)', false],
      ['claude-opus-5-5', 'Opus 5.5', false],
      // used up on every access that serves it: still selectable, the earliest release
      ['claude-fable-5-2', `Fable 5.2 – quota used up until ${clock(UNTIL)}`, false],
      ['claude-sonnet-4-6', 'Sonnet 4.6 – retires 2027-02-15 – quota used up', false],
      ['claude-haiku-4-5', 'Haiku 4.5 – no access', true],
      ['claude-opus-4-5', 'Opus 4.5 – not offered', true],
      ['claude-mythos-1', 'Mythos 1 – only for organizations the provider verified', true],
      ['claude-opus-4-1', 'Opus 4.1 – retired', true],
    ]);
    expect(screen.getAllByTestId('composer.model.option').map((item) => item.dataset.state)).toEqual([
      'available',
      'quota_used_up',
      'quota_used_up',
      'no_access',
      'not_offered',
    ]);
    expect(screen.getByTestId('composer.model.withheld')).toHaveAttribute('label', 'Not offered by the provider');
    expect(screen.getAllByTestId('composer.model.withheld.option').map((item) => item.dataset.state)).toEqual([
      'verified_organizations_only',
      'retired',
    ]);
    // no line while the default or an offered model is chosen
    expect(screen.queryByTestId('composer.model.wait')).toBeNull();
    fireEvent.change(select, { target: { value: 'claude-opus-5-5' } });
    expect(screen.queryByTestId('composer.model.wait')).toBeNull();
    // a used-up model: the task waits for the release
    fireEvent.change(select, { target: { value: 'claude-fable-5-2' } });
    expect(screen.getByTestId('composer.model.wait')).toHaveTextContent(
      `The quota for this model is used up until ${clock(UNTIL)}: the task waits until then.`,
    );
    fireEvent.change(select, { target: { value: 'claude-sonnet-4-6' } });
    expect(screen.getByTestId('composer.model.wait')).toHaveTextContent(
      'The quota for this model is used up: the task waits until it is free again.',
    );
  });

  it('sends the chosen model as model_id, and none for the default', async () => {
    const t = await composer();
    const select = await screen.findByTestId('composer.model');
    fireEvent.change(select, { target: { value: 'claude-opus-5-5' } });
    fireEvent.change(screen.getByTestId('composer.prompt'), { target: { value: 'Build the feature' } });
    fireEvent.click(screen.getByTestId('composer.send'));
    await waitFor(() => expect(t.client.of('POST /v1/tasks')).toHaveLength(1));
    expect(t.client.of('POST /v1/tasks')[0]!.body).toMatchObject({ model_id: 'claude-opus-5-5' });
    cleanup();
    const plain = await composer();
    await screen.findByTestId('composer.model');
    fireEvent.change(screen.getByTestId('composer.prompt'), { target: { value: 'Build the feature' } });
    fireEvent.click(screen.getByTestId('composer.send'));
    await waitFor(() => expect(plain.client.of('POST /v1/tasks')).toHaveLength(1));
    expect(plain.client.of('POST /v1/tasks')[0]!.body).not.toHaveProperty('model_id');
  });

  it('lists a model only an access outside the access setting offers, as not selectable', async () => {
    // only an access the person's access setting does not use would offer it: listed, not selectable (the hub's state)
    const barred = model(
      'claude-sonnet-5-5',
      'Sonnet 5.5',
      [access('subscription', 'not_preferred'), access('operator', 'no_access'), access('api_key', 'no_access')],
      summary('not_preferred'),
    );
    await composer(() => ({ ...MODELS, models: [barred] }));
    const sonnet = options(await screen.findByTestId('composer.model'))[1]!;
    expect([sonnet.textContent, sonnet.disabled, sonnet.dataset.state]).toEqual([
      'Sonnet 5.5 – not with your setting “Model access”',
      true,
      'not_preferred',
    ]);
    cleanup();
    // only a DFX access the person's fallback settings bar would offer it (the hub's state)
    const dfx = model(
      'deepseek/deepseek-v4-pro',
      'DeepSeek V4 Pro',
      [access('api_key', 'not_offered'), access('platform', 'dfx_setting')],
      summary('dfx_setting'),
    );
    await composer(() => ({ ...MODELS, models: [dfx] }));
    const deepseek = options(await screen.findByTestId('composer.model'))[1]!;
    expect([deepseek.textContent, deepseek.disabled, deepseek.dataset.state]).toEqual([
      'DeepSeek V4 Pro – not with your settings for DFX access',
      true,
      'dfx_setting',
    ]);
  });

  it('repeats the same request after a failed send and prepares it anew when the model changed', async () => {
    const t = await composer();
    let posts = 0;
    t.client.on('POST /v1/tasks', (body) => {
      posts += 1;
      if (posts <= 2) throw new HubError('unavailable', 503);
      return created(t, body);
    });
    const select = await screen.findByTestId('composer.model');
    fireEvent.change(select, { target: { value: 'claude-opus-5-5' } });
    fireEvent.click(await screen.findByTestId('composer.mode.check'));
    fireEvent.change(screen.getByTestId('composer.prompt'), { target: { value: 'Build' } });
    fireEvent.click(screen.getByTestId('composer.send'));
    await screen.findByTestId('composer.error');
    // unchanged: the same IDs again
    fireEvent.click(screen.getByTestId('composer.send'));
    await waitFor(() => expect(posts).toBe(2));
    // another model: a new request
    fireEvent.change(select, { target: { value: '' } });
    fireEvent.click(screen.getByTestId('composer.send'));
    await waitFor(() => expect(posts).toBe(3));
    const [first, second, third] = t.client.of('POST /v1/tasks').map((call) => call.body as Record<string, unknown>);
    expect(second).toEqual(first);
    expect(first).toMatchObject({ model_id: 'claude-opus-5-5', modes: ['test'] });
    expect(third).not.toHaveProperty('model_id');
    expect(third!.modes).toEqual(['test']);
    expect(third!.task_id).not.toBe(first!.task_id);
  });

  it('is not shown while there is no list (a hub of an older release) and the task takes the default', async () => {
    const t = await composer(() => {
      throw new HubError('not_found', 404);
    });
    await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/models`)).toHaveLength(1));
    await act(async () => undefined);
    expect(screen.queryByTestId('composer.model')).toBeNull();
    fireEvent.change(screen.getByTestId('composer.prompt'), { target: { value: 'Build' } });
    fireEvent.click(screen.getByTestId('composer.send'));
    await waitFor(() => expect(t.client.of('POST /v1/tasks')).toHaveLength(1));
    expect(t.client.of('POST /v1/tasks')[0]!.body).not.toHaveProperty('model_id');
  });

  it('drops the chosen model when the next organization lists it without an access', async () => {
    const t = await taskWorld();
    const OTHER = '0190f000-0000-7000-8000-0000000000f2';
    const [opus, ...rest] = MODELS.models;
    // the other organization lists Opus 5.5, but no access of the person serves it there
    const blocked = {
      ...opus!,
      available: false,
      state: 'no_access',
      until: null,
      selectable: false,
      access: opus!.access.map((item) => ({ ...item, available: false, reason: 'no_access' })),
    };
    t.client.on('GET /v1/modes', () => MODES);
    t.client.on(`GET /v1/orgs/${t.org}/models`, () => MODELS);
    t.client.on(`GET /v1/orgs/${OTHER}/models`, () => ({ ...MODELS, models: [blocked, ...rest] }));
    t.client.on(`GET /v1/workgroups/${t.wg}`, () => ({ devices: [{}] }));
    const Page = () => <Composer org={useParams().org!} wg={t.wg} />;
    const { router } = mount(t, [{ path: '/o/:org', element: <Page /> }], `/o/${t.org}`);
    fireEvent.change(await screen.findByTestId('composer.model'), { target: { value: 'claude-opus-5-5' } });
    expect(screen.getByTestId('composer.model')).toHaveValue('claude-opus-5-5');
    await act(() => router.navigate(`/o/${OTHER}`));
    await waitFor(() =>
      expect(screen.getByTestId('composer.model').querySelector('option[value="claude-opus-5-5"]')).toBeDisabled(),
    );
    // not kept: the default is chosen, and the picker shows it
    expect(screen.getByTestId('composer.model')).toHaveValue('');
    // a model the next organization offers stays chosen
    fireEvent.change(screen.getByTestId('composer.model'), { target: { value: 'claude-fable-5-2' } });
    await act(() => router.navigate(`/o/${t.org}`));
    await waitFor(() => expect(screen.getByTestId('composer.model')).toHaveValue('claude-fable-5-2'));
  });

  it('shows no group of withheld models when the provider withholds none, and speaks German', async () => {
    await composer(() => ({ ...MODELS, withheld: [] }), 'de');
    const select = await screen.findByTestId('composer.model');
    expect(screen.getByLabelText('Modell')).toBe(select);
    expect(screen.queryByTestId('composer.model.withheld')).toBeNull();
    expect(options(select).map((item) => item.textContent)).toEqual([
      'Standard (Einstellungen)',
      'Opus 5.5',
      `Fable 5.2 – Kontingent erschöpft bis ${clock(UNTIL, 'de')}`,
      'Sonnet 4.6 – wird am 2027-02-15 eingestellt – Kontingent erschöpft',
      'Haiku 4.5 – kein Zugang',
      'Opus 4.5 – nicht angeboten',
    ]);
    fireEvent.change(select, { target: { value: 'claude-fable-5-2' } });
    expect(screen.getByTestId('composer.model.wait')).toHaveTextContent(
      `Das Kontingent für dieses Modell ist bis ${clock(UNTIL, 'de')} erschöpft: Der Task wartet bis dann.`,
    );
  });
});

describe('the list of an organization', () => {
  function Probe({ org }: { readonly org: string }) {
    const read = useOrgModels(org);
    return <p data-testid="probe">{read.status}</p>;
  }

  it('belongs to its organization and is never written after the view is gone', async () => {
    const t = await taskWorld();
    const pending: { resolve: (value: unknown) => void; reject: (error: unknown) => void }[] = [];
    t.client.on(
      `GET /v1/orgs/${t.org}/models`,
      () => new Promise((resolve, reject) => pending.push({ resolve, reject })),
    );
    t.client.on('GET /v1/orgs/other/models', () => MODELS);
    const app = appStandIn({ store: t.store, tasks: t.context });
    const view = (org: string) => (
      <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
        <I18nProvider value={EN}>
          <Probe org={org} />
        </I18nProvider>
      </AppEnvProvider>
    );
    const { rerender, unmount } = render(view(t.org));
    expect(screen.getByTestId('probe')).toHaveTextContent('loading');
    // another organization: its own answer, not the first one's
    rerender(view('other'));
    await waitFor(() => expect(screen.getByTestId('probe')).toHaveTextContent('ready'));
    rerender(view(t.org));
    expect(screen.getByTestId('probe')).toHaveTextContent('loading');
    unmount();
    // answers after the view is gone change nothing
    await act(async () => {
      pending[0]!.resolve(MODELS);
      pending[1]!.reject(new HubError('unavailable', 503));
    });
    expect(pending).toHaveLength(2);
  });
});

describe('the model on the tab Details', () => {
  async function details(
    options: {
      task?: Partial<TaskRow>;
      session?: Partial<SessionRow> | null;
      models?: () => unknown;
      reader?: boolean;
      locale?: 'en' | 'de';
    } = {},
  ) {
    const t = await taskWorld();
    const row = taskRow(t, { state: 'idle', ...options.task }) as TaskRow;
    putTasks(t.store, [row]);
    if (options.session !== null)
      putSession(t.store, sessionRow(t, { state: 'idle', ...options.session }) as SessionRow, [], Date.now());
    t.client.on(`GET /v1/orgs/${t.org}/models`, options.models ?? (() => MODELS));
    t.client.on(`PUT /v1/tasks/${TASK}/model`, () => ({}));
    t.client.on(`GET /v1/tasks/${TASK}/charges`, () => ({ sessions: [], total_micro_usd: 0, next_before: null }));
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [], next_cursor: null }));
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
    if (options.reader) t.store.update('me', (me) => ({ ...me, userId: 'reader' }));
    mount(t, [{ path: '/', element: <DetailsTab orgId={t.org} taskId={TASK} /> }], '/', options.locale);
    await screen.findByTestId('task.model');
    return t;
  }

  const chosen = () => screen.getByTestId('task.model.chosen');

  it("shows the task's model with the hub's label, and the session's model only in the head of the conversation", async () => {
    await details({ task: { model_id: 'claude-opus-5-5' }, session: { model_id: 'claude-fable-5-2' } });
    const section = screen.getByTestId('task.model');
    expect(section).toHaveAccessibleName('Model');
    await waitFor(() => expect(chosen()).toHaveTextContent('Opus 5.5'));
    expect(chosen()).toHaveAttribute('data-model', 'claude-opus-5-5');
    expect(screen.queryByTestId('task.model.chosen.reason')).toBeNull();
    // the model the main session runs on has its one place in the head of the conversation (rule E-61, ADR-642)
    expect(screen.queryByTestId('task.model.running')).toBeNull();
    expect(
      within(section)
        .getAllByRole('term')
        .map((node) => node.textContent),
    ).toEqual(['Model of the task']);
    // shown once on the page
    expect(screen.getAllByTestId('task.model')).toHaveLength(1);
  });

  it('says why a chosen model is not offered now, and names models the list does not know', async () => {
    await details({ task: { model_id: 'claude-fable-5-2' }, session: { model_id: 'claude-opus-4-8' } });
    await waitFor(() =>
      expect(screen.getByTestId('task.model.chosen.reason')).toHaveTextContent(`quota used up until ${clock(UNTIL)}`),
    );
    cleanup();
    await details({
      task: { model_id: 'gpt-x' },
      session: null,
      models: () => Promise.reject(new HubError('unavailable', 503)),
    });
    // Claude Code's name of an ID the list does not name
    expect(chosen()).toHaveTextContent('gpt-x');
  });

  it('says "Default (settings)" for a task without a model of its own', async () => {
    await details({ task: { main_session_id: null } });
    expect(chosen()).toHaveTextContent('Default (settings)');
    expect(chosen()).toHaveAttribute('data-model', '');
  });

  it("lets a writer change and clear the model for the task's next session", async () => {
    const t = await details({ task: { model_id: 'claude-fable-5-2' } });
    fireEvent.click(screen.getByTestId('task.model.change'));
    const select = await screen.findByTestId('task.model.select');
    expect(select).toHaveValue('claude-fable-5-2');
    expect(screen.getByTestId('task.model.select.wait')).toBeInTheDocument();
    expect(screen.getByTestId('task.model.next-turn')).toHaveTextContent(
      "A change applies to the task's next session; a session keeps the model it was started on until it ends.",
    );
    fireEvent.change(select, { target: { value: 'claude-opus-5-5' } });
    fireEvent.click(screen.getByTestId('task.model.save'));
    await waitFor(() => expect(screen.queryByTestId('task.model.select')).toBeNull());
    expect(chosen()).toHaveTextContent('Opus 5.5');
    expect(t.store.getState().tasks.tasks[TASK]!.model_id).toBe('claude-opus-5-5');
    // back to the default: null
    fireEvent.click(screen.getByTestId('task.model.change'));
    fireEvent.change(await screen.findByTestId('task.model.select'), { target: { value: '' } });
    fireEvent.click(screen.getByTestId('task.model.save'));
    await waitFor(() => expect(chosen()).toHaveTextContent('Default (settings)'));
    expect(t.client.of(`PUT /v1/tasks/${TASK}/model`).map((call) => call.body)).toEqual([
      { model_id: 'claude-opus-5-5' },
      { model_id: null },
    ]);
    // "Cancel" sends nothing
    fireEvent.click(screen.getByTestId('task.model.change'));
    expect(screen.getByTestId('task.model.select')).toHaveValue('');
    fireEvent.click(screen.getByTestId('task.model.cancel'));
    expect(screen.queryByTestId('task.model.select')).toBeNull();
    expect(t.client.of(`PUT /v1/tasks/${TASK}/model`)).toHaveLength(2);
  });

  it('says a refused change in the words of the error catalog and keeps the form', async () => {
    const t = await details();
    let release: () => void = () => undefined;
    t.client.on(
      `PUT /v1/tasks/${TASK}/model`,
      () => new Promise((_, reject) => (release = () => reject(new HubError('params_invalid', 400)))),
    );
    fireEvent.click(screen.getByTestId('task.model.change'));
    fireEvent.change(await screen.findByTestId('task.model.select'), { target: { value: 'claude-opus-5-5' } });
    fireEvent.click(screen.getByTestId('task.model.save'));
    // busy: nothing can be clicked twice
    await waitFor(() => expect(screen.getByTestId('task.model.save')).toBeDisabled());
    expect(screen.getByTestId('task.model.cancel')).toBeDisabled();
    expect(screen.getByTestId('task.model.select')).toBeDisabled();
    await act(async () => release());
    const alert = await screen.findByTestId('task.model.failed');
    expect(alert).toHaveAttribute('data-code', 'params_invalid');
    expect(alert).toHaveTextContent(EN.t('model.task.failed', { reason: EN.error('params_invalid').title }));
    expect(screen.getByTestId('task.model.select')).toBeEnabled();
    // a new attempt clears the alert; opening the form again too
    fireEvent.click(screen.getByTestId('task.model.cancel'));
    fireEvent.click(screen.getByTestId('task.model.change'));
    expect(screen.queryByTestId('task.model.failed')).toBeNull();
  });

  it('says while the list loads and when it cannot be read, with "Reload"', async () => {
    let fail = true;
    let release: () => void = () => undefined;
    const t = await details({
      models: () =>
        fail
          ? Promise.reject(new HubError('unavailable', 503))
          : new Promise((resolve) => (release = () => resolve(MODELS))),
    });
    await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/models`)).toHaveLength(1));
    fireEvent.click(screen.getByTestId('task.model.change'));
    const alert = await screen.findByTestId('task.model.load-failed');
    expect(alert).toHaveAttribute('data-code', 'unavailable');
    expect(alert).toHaveTextContent(EN.t('model.task.load-failed', { reason: EN.error('unavailable').title }));
    fail = false;
    fireEvent.click(screen.getByTestId('task.model.reload'));
    expect(await screen.findByTestId('task.model.loading')).toHaveTextContent('Loading the models…');
    await act(async () => release());
    expect(await screen.findByTestId('task.model.select')).toBeInTheDocument();
  });

  it("shows a writer who is not the task's owner the model read-only, without the owner's reasons", async () => {
    const t = await details({
      task: { owner_id: '0190f000-0000-7000-8000-0000000000c9', model_id: 'claude-fable-5-2' },
      session: { model_id: 'claude-opus-5-5' },
    });
    // a writer of the workgroup, still: the list is read and names the models
    expect(screen.getByTestId('task.details')).toHaveAttribute('data-writer', 'true');
    await waitFor(() => expect(chosen()).toHaveTextContent('Fable 5.2'));
    // the list describes the viewer's accesses, not the owner's: no reason, no picker
    expect(screen.queryByTestId('task.model.chosen.reason')).toBeNull();
    expect(screen.queryByTestId('task.model.change')).toBeNull();
    expect(screen.queryByTestId('task.model.select')).toBeNull();
    expect(t.client.of(`PUT /v1/tasks/${TASK}/model`)).toHaveLength(0);
    // the same task for its owner: the reason and "Change"
    cleanup();
    await details({ task: { model_id: 'claude-fable-5-2' } });
    expect(await screen.findByTestId('task.model.chosen.reason')).toBeInTheDocument();
    expect(screen.getByTestId('task.model.change')).toBeInTheDocument();
  });

  it('offers no change to a reader or on a closed task, and speaks German', async () => {
    await details({ reader: true });
    expect(screen.queryByTestId('task.model.change')).toBeNull();
    cleanup();
    await details({ task: { state: 'closed', closed_at: '2026-11-21T13:00:00.000Z' } });
    expect(screen.queryByTestId('task.model.change')).toBeNull();
    cleanup();
    await details({ locale: 'de', task: { model_id: 'claude-sonnet-4-6' }, session: { model_id: null } });
    expect(screen.getByTestId('task.model')).toHaveAccessibleName('Modell');
    await waitFor(() => expect(chosen()).toHaveTextContent('Sonnet 4.6 – Kontingent erschöpft'));
    fireEvent.click(screen.getByTestId('task.model.change'));
    expect(await screen.findByTestId('task.model.next-turn')).toHaveTextContent(
      'Eine Änderung gilt für die nächste Session der Aufgabe',
    );
    expect(screen.getByTestId('task.model.save')).toHaveTextContent('Speichern');
    expect(screen.getByTestId('task.model.cancel')).toHaveTextContent('Abbrechen');
  });
});
