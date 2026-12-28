// Working modes in the web client (ADR-098 sections 2 and 3, KOR-75): the field "Working modes" of a new task (empty,
// needed modes in one step, `modes` only when chosen), the chips of a task with "Switch off", switching on with the
// needed modes, the refusals, the notice line, and the chips of the task lists and the situation view.
import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import BASIC from '../../../contracts/fixtures/api/config.response/valid/basic.json';
import SHARED from '../../../contracts/fixtures/api/modes-list.response/valid/needs-all.json';
import type { PlatformConfig } from '../../src/core/config/check';
import { HubError } from '../../src/core/net/signedFetch';
import { setConfig } from '../../src/core/store/slices/config';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import type { Store } from '../../src/core/store/store';
import { EMPTY_DIRECTORY, type Directory } from '../../src/core/tasks/directory';
import { Composer, defaultModes, fieldModes } from '../../src/ui/composer/Composer';
import { useStore } from '../../src/ui/hooks/useStore';
import { ModeChips } from '../../src/ui/modes/ModeChips';
import { TaskModes } from '../../src/ui/screens/task/TaskModes';
import { taskRow, taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount, TASK } from './chat-world';
import { explained } from './explained';

const ADA = '0190f000-0000-7000-8000-0000000000c1';
const ORIGIN = '0190f000-0000-7000-8000-0000000000c2';
const STRANGER = '0190f000-0000-7000-8000-0000000000c3';

const entry = (name: string, en: string, de: string, needs: string[] = []) => ({
  name,
  version: 1,
  title: { de, en },
  summary: { de: `Über ${de}`, en: `About ${en}` },
  brief: `Working mode: ${name}`,
  operations: [],
  drivers: [],
  settings: { type: 'object', properties: {}, additionalProperties: false },
  needs: { modes: needs, prerequisites: [] },
  accesses: [],
  passes_on: false,
  test: false,
  needs_all: needs,
});

const CATALOGUE = {
  modes: [
    entry('a38', 'A38', 'A38'),
    entry('merge_lane', 'Merge lane', 'Merge-Spur', ['a38']),
    entry('test', 'Test mode', 'Testmodus'),
  ],
};

const mode = (name: string, overrides: Record<string, unknown> = {}) => ({
  mode: name,
  version: 1,
  chosen_by: ADA,
  way: 'web',
  origin_task: null,
  changed_at: '2026-11-26T10:00:00.000Z',
  ...overrides,
});

const DIRECTORY: Directory = {
  ...EMPTY_DIRECTORY,
  members: new Map([[ADA, 'Ada']]),
  sources: new Map([[ADA, { source: 'own', by: null } as const]]),
};

/** The modes of the task as the store holds it (the task page follows the row). */
function Page({ store, writer }: { readonly store: Store; readonly writer: boolean }) {
  const current = useStore((state) => state.tasks.tasks[TASK]!, store);
  return <TaskModes row={current} writer={writer} directory={DIRECTORY} />;
}

describe('the working modes of a new task', () => {
  async function composer(catalogue: unknown) {
    const t = await taskWorld();
    if (catalogue !== null) t.client.on('GET /v1/modes', () => catalogue);
    t.client.on(`GET /v1/workgroups/${t.wg}`, () => ({ devices: [{}] }));
    t.client.on('POST /v1/tasks', (body) => ({
      task: taskRow(t, { task_id: (body as { task_id: string }).task_id }),
      session: { session_id: 's1', state: 'requested', device_id: 'd', estimate_ms: 3000 },
      events: [],
    }));
    mount(t, [{ path: '/', element: <Composer org={t.org} wg={t.wg} /> }], '/', 'de');
    return t;
  }

  it('starts empty, offers the needed modes in one step and sends the chosen ones', async () => {
    const t = await composer(CATALOGUE);
    const field = await screen.findByTestId('composer.modes');
    expect(field).toHaveTextContent('Arbeitsweisen');
    const checks = screen.getAllByTestId('composer.mode.check');
    expect(checks.map((check) => (check as HTMLInputElement).checked)).toEqual([false, false, false]);
    expect(screen.getAllByTestId('composer.mode').map((node) => node.dataset.mode)).toEqual([
      'a38',
      'merge_lane',
      'test',
    ]);
    expect(screen.getByRole('group', { name: 'Arbeitsweisen' })).toBe(field);
    // what each mode does stands behind the one (i) of the field, not on the page
    expect(screen.getAllByTestId('composer.mode')[1]).not.toHaveTextContent('Über Merge-Spur');
    expect(explained('composer.modes.info')).toContain('Merge-Spur: Über Merge-Spur');
    // the needs of a mode are named, nothing is added without the click
    expect(screen.getByTestId('composer.mode.needs')).toHaveTextContent('Braucht: A38');
    fireEvent.click(checks[1]!);
    expect(checks[0]).not.toBeChecked();
    fireEvent.click(screen.getByTestId('composer.mode.with-needs'));
    expect(checks[0]).toBeChecked();
    expect(checks[1]).toBeChecked();
    expect(screen.queryByTestId('composer.mode.needs')).toBeNull();
    fireEvent.click(checks[0]!);
    expect(checks[0]).not.toBeChecked();
    fireEvent.click(checks[0]!);
    fireEvent.change(screen.getByTestId('composer.prompt'), { target: { value: 'Baue das Feature' } });
    fireEvent.click(screen.getByTestId('composer.send'));
    await waitFor(() => expect(t.client.of('POST /v1/tasks')).toHaveLength(1));
    expect(t.client.of('POST /v1/tasks')[0]!.body).toMatchObject({ modes: ['merge_lane', 'a38'] });
  });

  it('prepares the task again when the choice changed after a failed send', async () => {
    const t = await composer(CATALOGUE);
    let posts = 0;
    t.client.on('POST /v1/tasks', (body) => {
      posts += 1;
      if (posts === 1) throw new HubError('unavailable', 503);
      return {
        task: taskRow(t, { task_id: (body as { task_id: string }).task_id }),
        session: { session_id: 's1', state: 'requested', device_id: 'd', estimate_ms: 3000 },
        events: [],
      };
    });
    const checks = await screen.findAllByTestId('composer.mode.check');
    fireEvent.change(screen.getByTestId('composer.prompt'), { target: { value: 'Baue' } });
    fireEvent.click(screen.getByTestId('composer.send'));
    await screen.findByTestId('composer.error');
    fireEvent.click(checks[2]!);
    fireEvent.click(screen.getByTestId('composer.send'));
    await waitFor(() => expect(t.client.of('POST /v1/tasks')).toHaveLength(2));
    const [first, second] = t.client.of('POST /v1/tasks').map((call) => call.body as Record<string, unknown>);
    expect(first).not.toHaveProperty('modes');
    expect(second!.modes).toEqual(['test']);
    expect(second!.task_id).not.toBe(first!.task_id);
  });

  it('names every mode the hub lists in needs_all, as the agent tool prints it', async () => {
    // E-58: the shared fixture the hub test produces and `agent-platform modes list` prints
    // (tests/platform/hub/modes/test_routes.py, tests/platform/tool/test_modes.py)
    await composer(SHARED);
    const rows = await screen.findAllByTestId('composer.mode');
    expect(rows.map((node) => node.dataset.mode)).toEqual(['a38', 'merge_lane', 'train']);
    expect(within(rows[0]!).queryByTestId('composer.mode.needs')).toBeNull();
    expect(within(rows[1]!).getByTestId('composer.mode.needs')).toHaveTextContent('Braucht: A38');
    expect(within(rows[2]!).getByTestId('composer.mode.needs')).toHaveTextContent('Braucht: A38, Merge-Spur');
    fireEvent.click(within(rows[2]!).getByTestId('composer.mode.with-needs'));
    const checks = screen.getAllByTestId('composer.mode.check');
    expect(checks.map((check) => (check as HTMLInputElement).checked)).toEqual([true, true, true]);
  });

  it('shows no field and sends no modes where the hub offers none', async () => {
    const t = await composer(null);
    await waitFor(() => expect(t.client.of('GET /v1/modes')).toHaveLength(1));
    expect(screen.queryByTestId('composer.modes')).toBeNull();
    fireEvent.change(screen.getByTestId('composer.prompt'), { target: { value: 'Hallo' } });
    fireEvent.click(screen.getByTestId('composer.send'));
    await waitFor(() => expect(t.client.of('POST /v1/tasks')).toHaveLength(1));
    expect(t.client.of('POST /v1/tasks')[0]!.body).not.toHaveProperty('modes');
  });
});

describe("the coordinator as the chosen default of a new task (ADR-1417, the organization's default_modes)", () => {
  const WITH_COORDINATOR = { modes: [entry('coordinator', 'Coordinator', 'Koordinator'), ...CATALOGUE.modes] };
  const ON = ['coordinator'];
  const SETTINGS = {
    orchestrator_model: 'claude-fable-5-2',
    executor_model: 'claude-opus-5-6',
    session_model: 'claude-opus-5-6',
    default_handling: 'session',
  };

  /** The hub with task handling `on` and the organization's preselected modes: a list, `undefined` (a hub older than
   *  the field) or `null` (the read fails). */
  function setting(t: TaskWorld, modes: readonly string[] | undefined | null, on = true) {
    setConfig(t.store, { ...BASIC, features: { task_handling: on } } as unknown as PlatformConfig);
    t.client.on(`GET /v1/orgs/${t.org}/task-handling`, () => {
      if (modes === null) throw new HubError('unavailable', 503);
      const settings = { ...SETTINGS, ...(modes !== undefined && { default_modes: modes }) };
      return { settings, defaults: { ...SETTINGS, default_modes: [] }, stored: true, set_at: '2026-12-27T10:00:00Z' };
    });
  }

  async function composer(modes: readonly string[] | undefined | null, catalogue: unknown, on = true) {
    const t = await taskWorld();
    setting(t, modes, on);
    t.client.on('GET /v1/modes', () => catalogue);
    t.client.on(`GET /v1/workgroups/${t.wg}`, () => ({ devices: [{}] }));
    t.client.on('POST /v1/tasks', (body) => ({
      task: taskRow(t, { task_id: (body as { task_id: string }).task_id }),
      session: { session_id: 's1', state: 'requested', device_id: 'd', estimate_ms: 3000 },
      events: [],
    }));
    mount(t, [{ path: '/', element: <Composer org={t.org} wg={t.wg} /> }], '/', 'de');
    return t;
  }

  const ticked = () =>
    screen
      .getAllByTestId('composer.mode')
      .filter((row) => (within(row).getByTestId('composer.mode.check') as HTMLInputElement).checked);

  async function send(t: TaskWorld) {
    fireEvent.change(screen.getByTestId('composer.prompt'), { target: { value: 'Baue das Feature' } });
    fireEvent.click(screen.getByTestId('composer.send'));
    await waitFor(() => expect(t.client.of('POST /v1/tasks')).toHaveLength(1));
    return t.client.of('POST /v1/tasks')[0]!.body as Record<string, unknown>;
  }

  /** The paths of the composer (`Composer.fieldModes`): what is ticked at each send is what that send sends. */
  async function world(failures: readonly ('unavailable' | 'forbidden')[], catalogueLate = false) {
    const t = await taskWorld();
    setting(t, ON);
    let release: (value: unknown) => void = () => undefined;
    const read = new Promise((resolve) => {
      release = resolve;
    });
    if (!catalogueLate) release(undefined);
    t.client.on('GET /v1/modes', async () => {
      await read;
      return WITH_COORDINATOR;
    });
    t.client.on(`GET /v1/workgroups/${t.wg}`, () => ({ devices: [{}] }));
    let posts = 0;
    t.client.on('POST /v1/tasks', (body) => {
      const failure = failures[posts];
      posts += 1;
      if (failure !== undefined) throw new HubError(failure, failure === 'forbidden' ? 403 : 503);
      return {
        task: taskRow(t, { task_id: (body as { task_id: string }).task_id }),
        session: { session_id: 's1', state: 'requested', device_id: 'd', estimate_ms: 3000 },
        events: [],
      };
    });
    mount(t, [{ path: '/', element: <Composer org={t.org} wg={t.wg} /> }], '/', 'de');
    fireEvent.change(await screen.findByTestId('composer.prompt'), { target: { value: 'Baue das Feature' } });
    const shown = () =>
      screen.queryByTestId('composer.modes') === null ? [] : ticked().map((row) => row.dataset.mode);
    const sends: { shown: (string | undefined)[]; body: Record<string, unknown> }[] = [];
    /** Send once, keeping what the field showed then and what the request carried. */
    const sendOnce = async () => {
      const before = shown();
      const count = t.client.of('POST /v1/tasks').length;
      fireEvent.click(screen.getByTestId('composer.send'));
      await waitFor(() => expect(t.client.of('POST /v1/tasks')).toHaveLength(count + 1));
      sends.push({ shown: before, body: t.client.of('POST /v1/tasks')[count]!.body as Record<string, unknown> });
      if (count < failures.length) await screen.findByTestId('composer.error');
    };
    return { t, release: () => release(undefined), shown, sends, sendOnce };
  }

  /** Every send sent exactly the ticked modes (none ticked: no `modes`). */
  const tickedIsSent = (sends: { shown: (string | undefined)[]; body: Record<string, unknown> }[]) => {
    for (const { shown, body } of sends) expect(body.modes ?? []).toEqual(shown);
  };

  it('path 1, first send: coordinator ticked, which the person sees, is sent as the chosen mode', async () => {
    const t = await composer(ON, WITH_COORDINATOR);
    await screen.findByTestId('composer.modes');
    expect(explained('composer.modes.info')).toContain('Was angehakt ist, geht mit der Aufgabe');
    await waitFor(() => expect(ticked().map((row) => row.dataset.mode)).toEqual(['coordinator']));
    expect((await send(t)).modes).toEqual(['coordinator']);
  });

  it('path 2, first send before the catalogue was read: no field, no mode', async () => {
    const w = await world([], true);
    await waitFor(() => expect(screen.getByTestId('composer.handling')).toHaveAttribute('data-value', 'session'));
    await w.sendOnce();
    expect(w.sends[0]!.shown).toEqual([]);
    expect(w.sends[0]!.body).not.toHaveProperty('modes');
  });

  it('path 3, retry after a lost answer: the same request with the ticked coordinator', async () => {
    const w = await world(['unavailable']);
    await waitFor(() => expect(w.shown()).toEqual(['coordinator']));
    await w.sendOnce();
    expect(w.shown()).toEqual(['coordinator']);
    await w.sendOnce();
    tickedIsSent(w.sends);
    expect(w.sends.map((s) => s.body.task_id)).toEqual([w.sends[0]!.body.task_id, w.sends[0]!.body.task_id]);
    expect(w.sends[1]!.body.modes).toEqual(['coordinator']);
  });

  it('path 4, retry after a lost answer sent before the catalogue was read: the field shows the kept request', async () => {
    const w = await world(['unavailable'], true);
    await w.sendOnce();
    // the catalogue arrives: the untouched field shows the kept request's modes (none), not the default
    w.release();
    await screen.findByTestId('composer.modes');
    await waitFor(() => expect(screen.getAllByTestId('composer.mode')).toHaveLength(4));
    expect(w.shown()).toEqual([]);
    await w.sendOnce();
    tickedIsSent(w.sends);
    expect(w.sends[1]!.body.task_id).toBe(w.sends[0]!.body.task_id); // never a second task
  });

  it('path 5, retry after a change of the person: a new request with what is ticked', async () => {
    const w = await world(['unavailable']);
    await waitFor(() => expect(w.shown()).toEqual(['coordinator']));
    await w.sendOnce();
    fireEvent.click(within(ticked()[0]!).getByTestId('composer.mode.check'));
    expect(w.shown()).toEqual([]);
    await w.sendOnce();
    tickedIsSent(w.sends);
    expect(w.sends[1]!.body.task_id).not.toBe(w.sends[0]!.body.task_id);
    expect(w.sends[1]!.body).not.toHaveProperty('modes');
  });

  it('path 6, after a failure that cannot pass: the request is dropped and the field shows the default again', async () => {
    const w = await world(['forbidden'], true);
    await w.sendOnce();
    w.release();
    await screen.findByTestId('composer.modes');
    await waitFor(() => expect(w.shown()).toEqual(['coordinator']));
    await w.sendOnce();
    tickedIsSent(w.sends);
    expect(w.sends[1]!.body.task_id).not.toBe(w.sends[0]!.body.task_id);
    expect(w.sends[1]!.body.modes).toEqual(['coordinator']);
  });

  it('shows the pick, else the kept request, else the default', () => {
    expect(fieldModes(['a38'], ['coordinator'], ['coordinator'])).toEqual(['a38']);
    expect(fieldModes(undefined, [], ['coordinator'])).toEqual([]);
    expect(fieldModes(undefined, undefined, ['coordinator'])).toEqual(['coordinator']);
  });

  it('path 7, mode unticked: sends no mode, and keeps the person own pick', async () => {
    const t = await composer(ON, WITH_COORDINATOR);
    await screen.findByTestId('composer.modes');
    await waitFor(() => expect(ticked()).toHaveLength(1));
    fireEvent.click(within(ticked()[0]!).getByTestId('composer.mode.check'));
    expect(ticked()).toHaveLength(0);
    expect(await send(t)).not.toHaveProperty('modes');
  });

  it('path 8, the setting names none or the hub offers no coordinator: ticks nothing and sends no mode', async () => {
    for (const [modes, catalogue] of [
      [ON, CATALOGUE],
      [[], WITH_COORDINATOR],
      [undefined, WITH_COORDINATOR],
    ] as const) {
      const t = await composer(modes, catalogue);
      await screen.findByTestId('composer.modes');
      // the setting is read: its handling is preselected
      await waitFor(() => expect(screen.getByTestId('composer.handling')).toHaveAttribute('data-value', 'session'));
      expect(ticked()).toHaveLength(0);
      expect(await send(t)).not.toHaveProperty('modes');
      cleanup();
    }
  });

  it('path 9, the setting cannot be read: the task is created without a mode and the form says so', async () => {
    const t = await composer(null, WITH_COORDINATOR);
    await screen.findByTestId('composer.modes');
    expect(await screen.findByTestId('composer.handling.failed')).toHaveTextContent(
      'keine Arbeitsweise ist vorausgewählt.',
    );
    expect(ticked()).toHaveLength(0);
    expect(await send(t)).not.toHaveProperty('modes');
  });

  it('asks no setting and ticks nothing while the hub has task handling off', async () => {
    const t = await composer(ON, WITH_COORDINATOR, false);
    await screen.findByTestId('composer.modes');
    expect(ticked()).toHaveLength(0);
    expect(t.client.of(`GET /v1/orgs/${t.org}/task-handling`)).toHaveLength(0);
    expect(await send(t)).not.toHaveProperty('modes');
  });

  it('is the default only for coordinator and only while the setting names it', () => {
    expect(defaultModes(['coordinator'], [{ name: 'a38' }, { name: 'coordinator' }])).toEqual(['coordinator']);
    expect(defaultModes(['coordinator'], [{ name: 'a38' }])).toEqual([]);
    expect(defaultModes([], [{ name: 'coordinator' }])).toEqual([]);
    expect(defaultModes(['a38'], [{ name: 'a38' }, { name: 'coordinator' }])).toEqual([]);
  });
});

describe('the working modes of a task', () => {
  async function page(
    modes: unknown[] | undefined,
    options: { writer?: boolean; locale?: 'en' | 'de'; catalogue?: unknown } = {},
  ) {
    const t = await taskWorld();
    t.client.on('GET /v1/modes', () => options.catalogue ?? CATALOGUE);
    const row = taskRow(t, modes === undefined ? {} : { modes }) as TaskRow;
    putTasks(t.store, [row, taskRow(t, { task_id: ORIGIN, number: 7 }) as TaskRow]);
    const element = <Page store={t.store} writer={options.writer ?? true} />;
    mount(t, [{ path: '/o/:org/t/:task', element }], `/o/${t.org}/t/${TASK}`, options.locale ?? 'en');
    return { t, row };
  }

  it('shows the chips with who chose them and how, and the newest choice as a notice line', async () => {
    await page(
      [
        mode('a38'),
        mode('test', { way: 'inherited', origin_task: ORIGIN, changed_at: '2026-11-26T11:00:00.000Z' }),
        mode('merge_lane', { way: 'sentence', chosen_by: STRANGER }),
        mode('gone', { way: 'inherited', origin_task: STRANGER }),
        // an inherited mode whose origin task the hub no longer names
        mode('lost', { way: 'inherited', origin_task: null }),
        mode('other', { way: 'tool' }),
      ],
      { writer: false, locale: 'de' },
    );
    await waitFor(() => expect(screen.getAllByTestId('task.modes.title')[0]).toHaveTextContent('A38'));
    const titles = screen.getAllByTestId('task.modes.title');
    expect(titles.map((node) => [node.textContent, node.getAttribute('title')])).toEqual([
      ['A38', 'Eingeschaltet von Ada – im Web'],
      ['Testmodus', 'Eingeschaltet von Ada – weitergegeben von Task #7'],
      ['Merge-Spur', 'Eingeschaltet von jemandem – aus der Anweisung'],
      ['gone', 'Eingeschaltet von Ada – weitergegeben von einer anderen Task'],
      ['lost', 'Eingeschaltet von Ada – weitergegeben von einer anderen Task'],
      ['other', 'Eingeschaltet von Ada – mit dem Agentenwerkzeug'],
    ]);
    expect(screen.getByTestId('task.modes.notice')).toHaveTextContent(
      'Testmodus eingeschaltet von Ada – weitergegeben von Task #7',
    );
    // readers only look
    expect(screen.queryByTestId('task.modes.off')).toBeNull();
    expect(screen.queryByTestId('task.modes.select')).toBeNull();
  });

  it('shows nothing to a reader of a task without modes', async () => {
    const { t } = await page(undefined, { writer: false });
    expect(screen.queryByTestId('task.modes')).toBeNull();
    expect(t.client.of('GET /v1/modes')).toHaveLength(0);
  });

  it('switches a mode off, and says when the right is missing', async () => {
    const { t } = await page([mode('a38'), mode('test')]);
    let refuse = true;
    t.client.on(`DELETE /v1/tasks/${TASK}/modes/a38`, () => {
      if (refuse) throw new HubError('forbidden', 403);
      return {};
    });
    const offs = await screen.findAllByTestId('task.modes.off');
    expect(offs[0]).toHaveAccessibleName('Switch off A38');
    fireEvent.click(offs[0]!);
    expect(await screen.findByTestId('task.modes.error')).toHaveTextContent(
      'You do not have the right to change the working modes of this task.',
    );
    refuse = false;
    fireEvent.click(screen.getAllByTestId('task.modes.off')[0]!);
    await waitFor(() =>
      expect(screen.getAllByTestId('task.modes.chip').map((node) => node.dataset.mode)).toEqual(['test']),
    );
    expect(screen.queryByTestId('task.modes.error')).toBeNull();
  });

  it.each([
    ['en', 'About “Switch on a working mode”', ['A38: About A38', 'Merge lane: About Merge lane']],
    ['de', 'Erklärung zu „Arbeitsweise einschalten“', ['A38: Über A38', 'Merge-Spur: Über Merge-Spur']],
  ] as const)('says behind the one (i) of the choice what each offered mode does (%s)', async (locale, name, said) => {
    await page([mode('test')], { locale });
    const select = await screen.findByTestId('task.modes.select');
    expect(screen.getByTestId('task.modes.info')).toHaveAccessibleName(name);
    // a tooltip of an option reaches neither touch nor keyboard
    for (const option of within(select).getAllByRole('option')) expect(option).not.toHaveAttribute('title');
    fireEvent.click(screen.getByTestId('task.modes.info'));
    const text = screen.getByTestId('task.modes.info.text');
    expect([...text.querySelectorAll('p')].map((each) => each.textContent)).toEqual(said);
    fireEvent.click(screen.getByTestId('task.modes.info.close'));
    // a mode that is chosen changes nothing of it
    fireEvent.change(select, { target: { value: 'a38' } });
    expect(explained('task.modes.info')).toBe(said.join(''));
  });

  it('switches on a mode together with the modes it needs', async () => {
    const { t } = await page([mode('test')]);
    const order: string[] = [];
    for (const name of ['a38', 'merge_lane']) {
      t.client.on(`PUT /v1/tasks/${TASK}/modes/${name}`, () => {
        order.push(name);
        return { mode: mode(name, { changed_at: '2026-11-26T12:00:00.000Z' }) };
      });
    }
    const select = await screen.findByTestId('task.modes.select');
    expect(
      within(select)
        .getAllByRole('option')
        .map((option) => option.textContent),
    ).toEqual(['Choose a working mode', 'A38', 'Merge lane']);
    expect(screen.queryByTestId('task.modes.on')).toBeNull();
    fireEvent.change(select, { target: { value: 'merge_lane' } });
    expect(screen.queryByTestId('task.modes.on')).toBeNull();
    const both = screen.getByTestId('task.modes.on-both');
    expect(both).toHaveTextContent('Switch on together with A38');
    fireEvent.click(both);
    await waitFor(() => expect(order).toEqual(['a38', 'merge_lane']));
    await waitFor(() =>
      expect(screen.getAllByTestId('task.modes.chip').map((node) => node.dataset.mode)).toEqual([
        'test',
        'a38',
        'merge_lane',
      ]),
    );
    expect(screen.queryByTestId('task.modes.select')).toBeNull();
  });

  it('switches the needed modes on in the hub order of needs_all, each after the modes it needs', async () => {
    // X needs [A, B] and B needs A: needs_all of X is [A, B] in dependency order, so the web sends A, B, X
    const x = { ...entry('x', 'X', 'X', ['a38', 'merge_lane']), needs_all: ['a38', 'merge_lane'] };
    const { t } = await page([], { catalogue: { modes: [...CATALOGUE.modes, x] } });
    const direct: Record<string, string[]> = { a38: [], merge_lane: ['a38'], x: ['a38', 'merge_lane'] };
    const order: string[] = [];
    for (const name of Object.keys(direct)) {
      t.client.on(`PUT /v1/tasks/${TASK}/modes/${name}`, () => {
        // as the hub: a mode whose direct needs are off is refused
        const off = direct[name]!.filter((need) => !order.includes(need));
        if (off.length > 0) throw new HubError('mode_needs', 409, { modes: off });
        order.push(name);
        return { mode: mode(name, { changed_at: '2026-11-26T12:00:00.000Z' }) };
      });
    }
    fireEvent.change(await screen.findByTestId('task.modes.select'), { target: { value: 'x' } });
    const both = screen.getByTestId('task.modes.on-both');
    expect(both).toHaveTextContent('Switch on together with A38, Merge lane');
    fireEvent.click(both);
    await waitFor(() => expect(order).toEqual(['a38', 'merge_lane', 'x']));
    for (const name of Object.keys(direct)) expect(t.client.of(`PUT /v1/tasks/${TASK}/modes/${name}`)).toHaveLength(1);
    expect(screen.queryByTestId('task.modes.error')).toBeNull();
  });

  it('names the modes a 409 mode_needs asks for and switches them on in one step', async () => {
    const { t } = await page([]);
    let refuse = true;
    t.client.on(`PUT /v1/tasks/${TASK}/modes/test`, () => {
      if (refuse) throw new HubError('mode_needs', 409, { modes: ['a38'] });
      return { mode: mode('test') };
    });
    t.client.on(`PUT /v1/tasks/${TASK}/modes/a38`, () => ({ mode: mode('a38') }));
    fireEvent.change(await screen.findByTestId('task.modes.select'), { target: { value: 'test' } });
    fireEvent.click(screen.getByTestId('task.modes.on'));
    const failed = await screen.findByTestId('task.modes.error');
    expect(failed).toHaveAttribute('data-code', 'mode_needs');
    expect(failed).toHaveTextContent('This working mode needs A38 first.');
    refuse = false;
    fireEvent.click(screen.getByTestId('task.modes.error.both'));
    await waitFor(() => expect(screen.getAllByTestId('task.modes.chip')).toHaveLength(2));
    expect(t.client.of(`PUT /v1/tasks/${TASK}/modes/a38`)).toHaveLength(1);
  });

  it('reports any other failure with its reason', async () => {
    const { t } = await page([]);
    t.client.on(`PUT /v1/tasks/${TASK}/modes/a38`, () => {
      throw new HubError('unavailable', 503);
    });
    const select = await screen.findByTestId('task.modes.select');
    fireEvent.change(select, { target: { value: 'a38' } });
    fireEvent.click(screen.getByTestId('task.modes.on'));
    const failed = await screen.findByTestId('task.modes.error');
    expect(failed).toHaveTextContent('That did not work:');
    expect(screen.queryByTestId('task.modes.error.both')).toBeNull();
    fireEvent.change(select, { target: { value: '' } });
    expect(screen.queryByTestId('task.modes.error')).toBeNull();
    // a running review of a release takes no mode, and says so
    t.client.on(`PUT /v1/tasks/${TASK}/modes/a38`, () => {
      throw new HubError('conflict', 409, { reason: 'release_review_running' });
    });
    fireEvent.change(select, { target: { value: 'a38' } });
    fireEvent.click(screen.getByTestId('task.modes.on'));
    expect(await screen.findByTestId('task.modes.error')).toHaveTextContent(
      /^This task is a review of a release that is still running\./,
    );
  });
});

describe('the working modes in the lists', () => {
  async function chips(rows: TaskRow[], catalogue: boolean) {
    const t: TaskWorld = await taskWorld();
    if (catalogue) t.client.on('GET /v1/modes', () => CATALOGUE);
    mount(
      t,
      [
        {
          path: '/',
          element: (
            <>
              {rows.map((row) => (
                <ModeChips key={row.task_id} row={row} testId="tasks.row.modes" />
              ))}
            </>
          ),
        },
      ],
      '/',
      'de',
    );
    return t;
  }

  it('shows the titles of a task with modes and nothing for one without', async () => {
    const t = await taskWorld();
    const plain = taskRow(t) as TaskRow;
    const moded = taskRow(t, { task_id: ORIGIN, modes: [mode('merge_lane'), mode('a38')] }) as TaskRow;
    await chips([plain, moded], true);
    await waitFor(() =>
      expect(screen.getAllByTestId('tasks.row.modes.mode').map((node) => node.textContent)).toEqual([
        'Merge-Spur',
        'A38',
      ]),
    );
    expect(screen.getAllByTestId('tasks.row.modes')).toHaveLength(1);
    expect(screen.getByRole('list', { name: 'Arbeitsweisen' })).toBeVisible();
  });

  it('shows the names while the catalogue cannot be read and does not ask again', async () => {
    const t = await taskWorld();
    const rows = [
      taskRow(t, { modes: [mode('a38')] }) as TaskRow,
      taskRow(t, { task_id: ORIGIN, modes: [mode('test')] }) as TaskRow,
    ];
    const world = await chips(rows, false);
    await waitFor(() => expect(world.store.getState().modes.status).toBe('error'));
    expect(screen.getAllByTestId('tasks.row.modes.mode').map((node) => node.textContent)).toEqual(['a38', 'test']);
    expect(world.client.of('GET /v1/modes')).toHaveLength(1);
  });
});
