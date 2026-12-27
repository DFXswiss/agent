// The field "To-dos" of the form "New task" (`ui/composer/OrderTodos.tsx`, `core/tasks/orderTodos.ts`, hub
// DFXswiss/agent#2402) in jsdom against the core task world: shown and sent only while the hub has `task_todos` on
// (off, nothing is shown and the request is the one of before); the texts go sealed as `todos`, with an agent's start
// and with "To-do only"; Enter in its field adds a to-do and never sends the task; the limit of 20 is said in words;
// a kept request is repeated only with the same list.
import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { PlatformConfig } from '../../src/core/config/check';
import { HubError } from '../../src/core/net/signedFetch';
import { setConfig } from '../../src/core/store/slices/config';
import { Composer } from '../../src/ui/composer/Composer';
import basic from '../../../contracts/fixtures/api/config.response/valid/basic.json';
import { MODELS } from '../core/tasks/models-fixtures';
import { taskRow, taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';
import { infoTexts } from './explained';

const ON = { ...basic, features: { task_todos: true } } as unknown as PlatformConfig;
const OFF = { ...basic, features: { task_todos: false } } as unknown as PlatformConfig;
/** With the task handling as well, for "To-do only". */
const HANDLING = { ...basic, features: { task_todos: true, task_handling: true } } as unknown as PlatformConfig;

/** The organization's task handling (`GET /v1/orgs/{org}/task-handling`), one session preselected. */
const SETTINGS = {
  orchestrator_model: 'claude-fable-5-2',
  executor_model: 'claude-opus-5-5',
  session_model: 'claude-opus-5-5',
  default_handling: 'session',
};

type Body = Record<string, unknown> & { events: unknown[]; todos?: { header: Record<string, unknown> }[] };

const created = (t: TaskWorld, body: unknown) => ({
  task: taskRow(t, { task_id: (body as Body).task_id }),
  session: { session_id: 's1', state: 'requested', device_id: 'd', estimate_ms: 3000 },
  events: [],
});
const captured = (t: TaskWorld, body: unknown) => ({
  task: taskRow(t, { task_id: (body as Body).task_id, main_session_id: null, handling: 'todo' }),
  session: null,
  events: [],
});
const posted = (t: TaskWorld) => t.client.of('POST /v1/tasks').map((call) => call.body as Body);

async function composer(config: PlatformConfig | null, locale?: 'en' | 'de') {
  const t = await taskWorld();
  if (config !== null) setConfig(t.store, config);
  t.client.on('GET /v1/modes', () => ({ modes: [] }));
  t.client.on(`GET /v1/orgs/${t.org}/models`, () => MODELS);
  t.client.on(`GET /v1/orgs/${t.org}/task-handling`, () => ({
    settings: SETTINGS,
    defaults: SETTINGS,
    stored: false,
    set_at: null,
  }));
  t.client.on(`GET /v1/workgroups/${t.wg}`, () => ({ devices: [{}] }));
  t.client.on('POST /v1/tasks', (body) => ((body as Body).events.length === 1 ? captured(t, body) : created(t, body)));
  mount(
    t,
    [
      { path: '/', element: <Composer org={t.org} wg={t.wg} /> },
      { path: '/o/:org/t/:task', element: <p data-testid="task.page" /> },
    ],
    '/',
    locale,
  );
  await screen.findByTestId('composer.model');
  return t;
}

const prompt = (text: string) => fireEvent.change(screen.getByTestId('composer.prompt'), { target: { value: text } });
const type = (text: string) => fireEvent.change(screen.getByTestId('composer.todos.text'), { target: { value: text } });
const add = (text: string) => {
  type(text);
  fireEvent.click(screen.getByTestId('composer.todos.add'));
};

describe('the to-dos of the form "New task"', () => {
  it('shows nothing and sends the request of before while the hub has task_todos off', async () => {
    for (const config of [OFF, null]) {
      const t = await composer(config);
      expect(screen.queryByTestId('composer.todos')).toBeNull();
      prompt('Build it');
      fireEvent.click(screen.getByTestId('composer.send'));
      await screen.findByTestId('task.page');
      expect(posted(t)).toHaveLength(1);
      expect(posted(t)[0]).not.toHaveProperty('todos');
      expect(Object.keys(posted(t)[0]!).sort()).toEqual(['events', 'task_id', 'wg_id']);
      cleanup();
    }
  });

  it('sends the listed to-dos sealed with the task while the switch is on, none without a list', async () => {
    const t = await composer(ON);
    const field = screen.getByTestId('composer.todos');
    expect(field).toHaveAccessibleName('To-dos');
    expect(infoTexts('composer.todos.info')).toEqual(["Optional: the task's first to-dos, at most 20."]);
    expect(screen.getByTestId('composer.todos.sealed')).toHaveTextContent('sealed in your browser before it is sent');
    // an empty text is not added
    type('   ');
    expect(screen.getByTestId('composer.todos.add')).toBeDisabled();
    fireEvent.keyDown(screen.getByTestId('composer.todos.text'), { key: 'Enter' });
    expect(screen.queryByTestId('composer.todos.item')).toBeNull();
    add('  Write the tests ');
    // Enter in the field, and no other key, adds the to-do and never sends the task
    type('Update the docs');
    fireEvent.keyDown(screen.getByTestId('composer.todos.text'), { key: 's' });
    expect(screen.getAllByTestId('composer.todos.item')).toHaveLength(1);
    fireEvent.keyDown(screen.getByTestId('composer.todos.text'), { key: 'Enter' });
    expect(posted(t)).toHaveLength(0);
    expect(screen.getAllByTestId('composer.todos.item').map((item) => item.textContent)).toEqual([
      'Write the testsRemove',
      'Update the docsRemove',
    ]);
    add('Drop me');
    fireEvent.click(within(screen.getAllByTestId('composer.todos.item')[2]!).getByTestId('composer.todos.remove'));
    expect(screen.getAllByTestId('composer.todos.item')).toHaveLength(2);
    prompt('Build it');
    fireEvent.click(screen.getByTestId('composer.send'));
    await screen.findByTestId('task.page');
    const [body] = posted(t);
    expect(body!.todos).toHaveLength(2);
    for (const todo of body!.todos!) {
      expect(todo.header).toMatchObject({ kind: 'task.todo', task: body!.task_id, author: t.me.id });
    }
    // the texts are sealed: no word of them is in the request
    expect(JSON.stringify(body)).not.toContain('Write the tests');
    cleanup();
    // without a list the request has no `todos`
    const plain = await composer(ON);
    prompt('Build it');
    fireEvent.click(screen.getByTestId('composer.send'));
    await screen.findByTestId('task.page');
    expect(posted(plain)[0]).not.toHaveProperty('todos');
  });

  it('stops at 20 to-dos with a clear message', async () => {
    await composer(ON);
    for (let index = 1; index <= 20; index += 1) add(`To-do ${index}`);
    expect(screen.getAllByTestId('composer.todos.item')).toHaveLength(20);
    expect(screen.queryByTestId('composer.todos.text')).toBeNull();
    expect(screen.getByTestId('composer.todos.limit')).toHaveTextContent(
      "A new task takes at most 20 to-dos. Add more on the task's page once it is created.",
    );
    expect(screen.getByTestId('composer.todos.limit')).toHaveAttribute('role', 'status');
    // one removed: the field is back
    fireEvent.click(screen.getAllByTestId('composer.todos.remove')[0]!);
    expect(screen.queryByTestId('composer.todos.limit')).toBeNull();
    expect(screen.getByTestId('composer.todos.text')).toBeVisible();
    cleanup();
    await composer(ON, 'de');
    for (let index = 1; index <= 20; index += 1) add(`To-do ${index}`);
    expect(screen.getByTestId('composer.todos.limit')).toHaveTextContent(
      'Ein neuer Task nimmt höchstens 20 To-dos mit. Weitere fügst du auf der Seite des Tasks hinzu, sobald er ' +
        'angelegt ist.',
    );
  });

  it('takes a to-do of at most 300 characters', async () => {
    await composer(ON);
    expect(screen.getByTestId('composer.todos.text')).toHaveAttribute('maxLength', '300');
    // a text over the limit (pasted past the field's own bound) is said and not added
    type('x'.repeat(301));
    expect(screen.getByTestId('composer.todos.add')).toBeDisabled();
    expect(screen.getByTestId('composer.todos.too-long')).toHaveTextContent('A to-do has at most 300 characters.');
    type('x'.repeat(300));
    expect(screen.queryByTestId('composer.todos.too-long')).toBeNull();
    expect(screen.getByTestId('composer.todos.add')).toBeEnabled();
  });

  it('captures "To-do only" with the listed to-dos', async () => {
    const t = await composer(HANDLING);
    fireEvent.click(await screen.findByTestId('composer.handling.todo'));
    add('Read the invoices');
    prompt('Review the invoices');
    fireEvent.click(screen.getByTestId('composer.send'));
    await screen.findByTestId('task.page');
    const [body] = posted(t);
    expect(body!.events).toHaveLength(1);
    expect(body).toMatchObject({ handling: 'todo' });
    expect(body!.todos).toHaveLength(1);
    expect(body!.todos![0]!.header).toMatchObject({ kind: 'task.todo', task: body!.task_id });
  });

  it('repeats a kept request only with the same list, and prepares it anew when the list changed', async () => {
    const t = await composer(ON);
    let fail = true;
    t.client.on('POST /v1/tasks', (body) => {
      if (fail) throw new HubError('unavailable', 503);
      return created(t, body);
    });
    add('Write the tests');
    prompt('Build it');
    fireEvent.click(screen.getByTestId('composer.send'));
    await screen.findByTestId('composer.error');
    fireEvent.click(screen.getByTestId('composer.send'));
    await waitFor(() => expect(posted(t)).toHaveLength(2));
    // the second send ended: the form is free again
    await waitFor(() => expect(screen.getByTestId('composer.todos.text')).toBeEnabled());
    add('Update the docs');
    fail = false;
    fireEvent.click(screen.getByTestId('composer.send'));
    await screen.findByTestId('task.page');
    const [first, second, third] = posted(t);
    expect(second).toEqual(first);
    expect(third!.task_id).not.toBe(first!.task_id);
    expect(third!.todos).toHaveLength(2);
  });
});
