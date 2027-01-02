// U-WEB-ui-tasks (screens): composer, countdown panel, task list, home and task page in jsdom against the core test
// world (verified org, keys, platform log, scriptable client). The Playwright specs run the same screens against the
// real hub; these tests cover the states that are slow or impossible to produce there.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import type { ReactNode } from 'react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { exactTime, relativeTime } from '../../src/core/calm/time';
import { createI18n, localTimeZone } from '../../src/core/i18n';
import { TASK_STATES } from '../../src/core/tasks/countdown';
import { EMPTY_DIRECTORY } from '../../src/core/tasks/directory';
import { applyFrame, frameHandlers } from '../../src/core/net/frames';
import { HubError } from '../../src/core/net/signedFetch';
import { setOnline } from '../../src/core/store/slices/connection';
import { putEvents } from '../../src/core/store/slices/events';
import { orgEntry, setLog } from '../../src/core/store/slices/orgs';
import { putLaunch, putSession, putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { CHIPS, Composer } from '../../src/ui/composer/Composer';
import { CountdownPanel } from '../../src/ui/countdown/CountdownPanel';
import { I18nProvider } from '../../src/ui/i18n';
import { HomeScreen } from '../../src/ui/screens/home/HomeScreen';
import { TaskScreen } from '../../src/ui/screens/task/TaskScreen';
import { TaskEntry } from '../../src/ui/screens/tasks/TaskItem';
import { TaskListAllScreen, TaskListScreen } from '../../src/ui/screens/tasks/TaskListScreen';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { TerminalStart } from '../../src/ui/task-tabs/terminal/TerminalStart';
import { ACCENT } from '../../src/ui/task-tabs/terminal/theme';
import { MOVE_ACTION } from '../../src/core/sessions/moves';
import { FROM, moveRow, TO } from '../core/sessions/move-rows';
import { sessionRow, taskRow, type TaskWorld, taskWorld } from '../core/tasks/world';
import { appStandIn } from './app-stand-in';
import { closeSessionSheet, sessionSheet } from './session-sheet';
import { readOn } from './reach';

/** The chat reads newest first (the DFX Work design's conversation card): its rows in the order they happened. */
const oldestFirst = <T,>(nodes: readonly T[]): T[] => [...nodes].reverse();

afterEach(() => vi.useRealTimers());

/**
 * The instant at which a test with a standing clock runs: noon of a fixed day in the local time zone, so that a step
 * 12.4 s before it is on the same day in every time zone at any wall-clock time (a clock time of today is shown
 * without its date; a run that crossed midnight saw the date).
 */
const NOON = new Date(2026, 11, 8, 12, 0, 0).getTime();

function mount(t: TaskWorld, routes: { path: string; element: ReactNode }[], path: string, locale: 'en' | 'de' = 'en') {
  const router = createMemoryRouter([...routes, { path: '*', element: <p data-testid="elsewhere">elsewhere</p> }], {
    initialEntries: [path],
  });
  const app = appStandIn({ store: t.store, tasks: t.context });
  render(
    <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n(locale)}>
        <RouterProvider router={router} />
      </I18nProvider>
    </AppEnvProvider>,
  );
  return router;
}

function created(t: TaskWorld, body: unknown) {
  const id = (body as { task_id: string }).task_id;
  return {
    task: taskRow(t, { task_id: id }),
    session: { session_id: 's1', state: 'requested', device_id: 'd', estimate_ms: 3000 },
    events: [],
  };
}

describe('composer', () => {
  it('fills from the chips, shows the GitHub hint and sends with Ctrl+Enter to the task page', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/workgroups/${t.wg}`, () => ({ devices: [{}] }));
    t.client.on('POST /v1/tasks', (body) => created(t, body));
    const router = mount(t, [{ path: '/', element: <Composer org={t.org} wg={t.wg} suggestions /> }], '/');
    expect(CHIPS).toEqual(['research', 'github', 'explain', 'plan']);
    const prompt = screen.getByTestId('composer.prompt');
    fireEvent.click(screen.getByTestId('composer.chip.github'));
    expect(prompt).toHaveValue('Open a pull request that ');
    expect(within(screen.getByTestId('composer.github-hint')).getByTestId('github.connect')).toBeVisible();
    fireEvent.change(prompt, { target: { value: 'What is 2+2?' } });
    fireEvent.keyDown(prompt, { key: 'Enter' });
    fireEvent.keyDown(prompt, { key: 'a', ctrlKey: true });
    expect(t.client.of('POST /v1/tasks')).toHaveLength(0);
    fireEvent.keyDown(prompt, { key: 'Enter', metaKey: true });
    await waitFor(() => expect(router.state.location.pathname).toMatch(new RegExp(`^/o/${t.org}/t/`)));
    expect(t.client.of('POST /v1/tasks')).toHaveLength(1);
  });

  it('keeps the prepared request after a failure and sends it again unchanged; waits without a device', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/workgroups/${t.wg}`, () => ({ devices: [] }));
    t.client.on(`GET /v1/workgroups/${t.wg}/device-candidates`, () => ({ candidates: [] }));
    const router = mount(t, [{ path: '/', element: <Composer org={t.org} wg={t.wg} /> }], '/');
    expect(screen.queryByTestId('composer.chips')).toBeNull();
    fireEvent.change(screen.getByTestId('composer.prompt'), { target: { value: 'Hello' } });
    let posts = 0;
    t.client.on('POST /v1/tasks', (body) => {
      posts += 1;
      if (posts === 1) throw new HubError('unavailable', 503);
      return created(t, body);
    });
    fireEvent.click(screen.getByTestId('composer.send'));
    await waitFor(() => expect(screen.getByTestId('composer.error')).toHaveAttribute('data-code', 'unavailable'));
    expect(screen.queryByTestId('home.device')).toBeNull();
    fireEvent.click(screen.getByTestId('composer.send'));
    await waitFor(() => expect(router.state.location.pathname).toMatch(/\/t\//));
    const [first, second] = t.client.of('POST /v1/tasks');
    expect(JSON.stringify(first!.body)).toBe(JSON.stringify(second!.body));
    expect(first!.body).not.toHaveProperty('placement');
  });

  it('offers no device choice and sends no placement, also with devices and an old default (E-78, E-79)', async () => {
    const t = await taskWorld();
    const d1 = '0190f000-0000-7000-8000-0000000000d1';
    // an old default the hub no longer applies, and devices it could have offered
    t.client.on(`GET /v1/workgroups/${t.wg}`, () => ({
      devices: [{ device_id: d1, kind: 'platform', online: true, vms: [{ vm_id: 'vm-1a2b3c4d', sessions: 1 }] }],
      placement: { device_id: d1, vm_id: null },
      effective_placement: null,
      default_stale: true,
    }));
    t.client.on('POST /v1/tasks', (body) => created(t, body));
    const router = mount(t, [{ path: '/', element: <Composer org={t.org} wg={t.wg} /> }], '/');
    fireEvent.change(screen.getByTestId('composer.prompt'), { target: { value: 'Hello' } });
    fireEvent.click(screen.getByTestId('composer.send'));
    await waitFor(() => expect(router.state.location.pathname).toMatch(/\/t\//));
    expect(screen.queryByTestId('home.device')).toBeNull();
    expect(screen.queryByTestId('home.vm')).toBeNull();
    expect(t.client.of('POST /v1/tasks')[0]!.body).not.toHaveProperty('placement');
    expect(t.client.calls.filter((call) => call.method === 'PUT')).toHaveLength(0);
  });

  it('prepares a new request when the prompt changed, shows the countdown while sending, says Offline offline', async () => {
    const t = await taskWorld();
    let release: () => void = () => undefined;
    t.client.on(`GET /v1/workgroups/${t.wg}`, () => ({ devices: [] }));
    t.client.on(
      `GET /v1/workgroups/${t.wg}/device-candidates`,
      () => new Promise((resolve) => (release = () => resolve({ candidates: [] }))),
    );
    mount(t, [{ path: '/', element: <Composer org={t.org} wg={t.wg} /> }], '/');
    fireEvent.change(screen.getByTestId('composer.prompt'), { target: { value: 'One' } });
    fireEvent.click(screen.getByTestId('composer.send'));
    expect(await screen.findByTestId('countdown.step.assigning')).toHaveAttribute('data-status', 'current');
    expect(screen.getByTestId('countdown.step.requested')).toHaveAttribute('data-status', 'pending');
    expect(screen.getByTestId('composer.send')).toBeDisabled();
    act(() => release());
    await screen.findByTestId('composer.error');
    t.client.on(`GET /v1/workgroups/${t.wg}`, () => new Promise(() => undefined));
    fireEvent.change(screen.getByTestId('composer.prompt'), { target: { value: 'Two' } });
    fireEvent.click(screen.getByTestId('composer.send'));
    expect(await screen.findByTestId('countdown.step.requested')).toHaveAttribute('data-status', 'current');
    expect(screen.queryByTestId('countdown.step.assigning')).toBeNull();
    const prepared = t.client.calls.length;
    expect(prepared).toBeGreaterThan(0);
    act(() => setOnline(t.store, false));
    expect(screen.getByTestId('composer.send')).toHaveTextContent('Offline');
  });

  it('prepares a new request after a refusal a retry cannot fix', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/workgroups/${t.wg}`, () => ({ devices: [{}] }));
    let posts = 0;
    t.client.on('POST /v1/tasks', (body) => {
      posts += 1;
      if (posts === 1) throw new HubError('epoch_stale', 400);
      return created(t, body);
    });
    const router = mount(t, [{ path: '/', element: <Composer org={t.org} wg={t.wg} /> }], '/');
    fireEvent.change(screen.getByTestId('composer.prompt'), { target: { value: 'Hello' } });
    fireEvent.click(screen.getByTestId('composer.send'));
    await screen.findByTestId('composer.error');
    fireEvent.click(screen.getByTestId('composer.send'));
    await waitFor(() => expect(router.state.location.pathname).toMatch(/\/t\//));
    const [first, second] = t.client.of('POST /v1/tasks');
    expect((first!.body as { task_id: string }).task_id).not.toBe((second!.body as { task_id: string }).task_id);
  });

  it('does not send a blank prompt', async () => {
    const t = await taskWorld();
    mount(t, [{ path: '/', element: <Composer org={t.org} wg={t.wg} /> }], '/');
    fireEvent.submit(screen.getByTestId('composer'));
    fireEvent.keyDown(screen.getByTestId('composer.prompt'), { key: 'Enter', ctrlKey: true });
    expect(t.client.of('POST /v1/tasks')).toHaveLength(0);
  });
});

describe('countdown panel', () => {
  const T = (t: TaskWorld) => ({ org: t.org, wg: t.wg, me: t.me });

  async function panel(
    setup: (t: TaskWorld, task: TaskRow) => void,
    taskOverrides: Record<string, unknown> = {},
    onRetry?: () => Promise<void>,
    locale: 'en' | 'de' = 'en',
  ) {
    const t = await taskWorld();
    const task = taskRow(T(t), { created_at: new Date().toISOString(), ...taskOverrides }) as TaskRow;
    setup(t, task);
    mount(t, [{ path: '/', element: <CountdownPanel task={task} {...(onRetry && { onRetry })} /> }], '/', locale);
    return t;
  }

  it('counts down with digits and ring, the assignment step and the steps reached', async () => {
    // the clock stands still: the expected digits must not depend on how long the setup takes on a loaded device
    vi.useFakeTimers({ shouldAdvanceTime: false, toFake: ['Date'], now: NOON });
    await panel(
      (t, task) => {
        putLaunch(t.store, task.task_id, { sessionId: 's9', localAt: Date.now(), estimateMs: 8000, assignedMs: 1234 });
      },
      { main_session_id: null },
    );
    expect(screen.getByTestId('countdown.panel')).toHaveAttribute('data-phase', 'counting');
    expect(screen.getByTestId('countdown.digits')).toHaveTextContent(/^[78]$/);
    expect(screen.getByTestId('countdown.ring')).toBeInTheDocument();
    expect(screen.getByTestId('countdown.step.assigning')).toHaveTextContent('+1.2 s');
    expect(screen.getByTestId('countdown.step.requested')).toHaveAttribute('data-status', 'current');
    expect(screen.getByTestId('countdown.announce')).toHaveTextContent('About 10 seconds left: Task accepted');
    expect(document.querySelector('.animate-spin')).toBeNull();
  });

  it('shows "Delayed" with the current step and the elapsed time, in German with a decimal comma', async () => {
    // the clock stands still: the expected digits must not depend on how long the setup takes on a loaded device
    vi.useFakeTimers({ shouldAdvanceTime: false, toFake: ['Date'], now: NOON });
    await panel(
      (t, task) => {
        putSession(
          t.store,
          sessionRow(T(t), {
            task_id: task.task_id,
            created_at: task.created_at,
            estimate_ms: 0,
            state: 'vm_ready',
          }) as never,
          [{ seq: 1, state: 'vm_ready', reason: null, at: task.created_at, received_at: task.created_at }],
          0,
        );
      },
      { created_at: new Date(Date.now() - 12_400).toISOString() },
      undefined,
      'de',
    );
    expect(screen.getByTestId('countdown.delayed')).toHaveTextContent('Verzögert');
    expect(screen.getByTestId('countdown.elapsed')).toHaveTextContent(/^Sandbox bereit – 12,\d s$/);
    // a log time: `HH:MM:SS`, never milliseconds (06-web.md section 12.4)
    expect(screen.getByTestId('countdown.step.vm-ready').querySelector('time')).toHaveTextContent(/^\d\d:\d\d:\d\d$/);
    expect(screen.getByTestId('countdown.announce')).toHaveTextContent('Verzögert, 10 Sekunden: Sandbox bereit');
  });

  it('names the reason of a waiting task, a generic text without one', async () => {
    await panel(
      (t, task) =>
        putSession(
          t.store,
          sessionRow(T(t), {
            task_id: task.task_id,
            created_at: task.created_at,
            estimate_ms: null,
            device_id: null,
          }) as never,
          [],
          0,
        ),
      { state: 'scheduling', state_reason: 'capacity_exhausted' },
    );
    expect(screen.getByTestId('countdown.reason')).toHaveAttribute('data-reason', 'capacity_exhausted');
    expect(screen.getByTestId('countdown.elapsed')).toHaveTextContent(/^Waiting for \d\.\d s$/);
    expect(screen.getByTestId('countdown.announce')).toHaveTextContent('Waiting for 0 seconds');
    document.body.innerHTML = '';
    await panel(() => undefined, { main_session_id: null });
    expect(screen.getByTestId('countdown.reason')).toHaveAttribute('data-reason', 'unknown');
    expect(screen.getByTestId('countdown.reason')).toHaveTextContent('Waiting for an execution device.');
  });

  it('names every waiting reason and the step the user can take (ADR-075)', async () => {
    const waiting = (reason: string, extra: Record<string, unknown> = {}) => ({
      state: 'scheduling',
      state_reason: reason,
      main_session_id: null,
      ...extra,
    });
    const texts: [string, string][] = [
      ['capacity_exhausted', 'All execution devices are full'],
      ['wg_vm_limit', 'as many VMs as allowed'],
      ['device_offline', 'The execution device is offline'],
      ['keys_pending', 'still receiving the keys'],
      ['platform_access_required', 'DFX has been notified'],
    ];
    for (const [reason, text] of texts) {
      document.body.innerHTML = '';
      await panel(() => undefined, waiting(reason));
      expect(screen.getByTestId('countdown.reason')).toHaveTextContent(text);
      expect(screen.queryByRole('button')).toBeNull();
    }
    // no device: admins assign one (a refusal is shown), everyone else learns who can
    document.body.innerHTML = '';
    const t = await panel(
      (world) => {
        world.client.on(`GET /v1/workgroups/${world.wg}/device-candidates`, () => ({ candidates: [] }));
      },
      waiting('no_device', { waiting_action: 'assign' }),
    );
    expect(screen.getByTestId('countdown.reason')).toHaveTextContent('No execution device is assigned');
    fireEvent.click(screen.getByTestId('countdown.assign-device'));
    await waitFor(() =>
      expect(screen.getByTestId('countdown.action-error')).toHaveAttribute('data-code', 'no_device_available'),
    );
    expect(t.client.of(`GET /v1/workgroups/${t.wg}/device-candidates`)).toHaveLength(1);
    document.body.innerHTML = '';
    await panel(
      (world) => world.store.update('me', (me) => ({ ...me, userId: 'reader' })),
      waiting('no_device', { waiting_action: 'assign' }),
    );
    expect(screen.getByTestId('countdown.ask-admin')).toHaveTextContent('An admin of the organization can assign one.');
    document.body.innerHTML = '';
    await panel(
      (world) => world.store.update('me', (me) => ({ ...me, userId: null })),
      waiting('no_device', { waiting_action: 'assign' }),
    );
    expect(screen.queryByTestId('countdown.ask-admin')).toBeNull();
  });

  it('names the chosen device that is full or offline and chooses automatically (ADR-075)', async () => {
    const device = '0190f000-0000-7000-8000-0000000000d1';
    const placement = { device_id: device, vm_id: null };
    let calls = 0;
    const t = await panel(
      (world, task) =>
        world.client.on(`PUT /v1/tasks/${task.task_id}/placement`, () => {
          calls += 1;
          if (calls === 1) throw new HubError('unavailable', 503);
          return { task: { ...task, placement: null } };
        }),
      {
        state: 'scheduling',
        state_reason: 'placement_offline',
        main_session_id: null,
        placement,
        waiting_action: 'automatic',
      },
    );
    expect(screen.getByTestId('countdown.reason')).toHaveTextContent(
      'The chosen device Device without a name is offline',
    );
    fireEvent.click(screen.getByTestId('countdown.choose-automatic'));
    await waitFor(() =>
      expect(screen.getByTestId('countdown.action-error')).toHaveAttribute('data-code', 'unavailable'),
    );
    fireEvent.click(screen.getByTestId('countdown.choose-automatic'));
    await waitFor(() => expect(screen.queryByTestId('countdown.action-error')).toBeNull());
    expect(t.client.of(`PUT /v1/tasks/0190f000-0000-7000-8000-000000000001/placement`)[1]!.body).toEqual({
      device_id: null,
      vm_id: null,
    });
    document.body.innerHTML = '';
    await panel(() => undefined, {
      state: 'scheduling',
      state_reason: 'placement_full',
      main_session_id: null,
      waiting_action: 'automatic',
    });
    expect(screen.getByTestId('countdown.reason')).toHaveTextContent('The chosen device device is full');
    document.body.innerHTML = '';
    await panel((world) => world.store.update('me', (me) => ({ ...me, userId: 'reader' })), {
      state: 'scheduling',
      state_reason: 'placement_full',
      main_session_id: null,
      placement,
      waiting_action: 'automatic',
    });
    expect(screen.queryByTestId('countdown.choose-automatic')).toBeNull();
  });

  it('collapses into "Ready in" once working is reached', async () => {
    await panel((t, task) => {
      const at = new Date(Date.parse(task.created_at) + 4200).toISOString();
      putSession(
        t.store,
        sessionRow(T(t), {
          task_id: task.task_id,
          created_at: task.created_at,
          state: 'working',
          first_working_at: at,
        }) as never,
        [],
        0,
      );
    });
    expect(screen.getByTestId('countdown.panel')).toHaveAttribute('data-phase', 'ready');
    expect(screen.getByTestId('countdown.summary')).toHaveTextContent('Ready in 4.2 s');
    expect(screen.getByTestId('countdown.announce')).toHaveTextContent('Ready in 4.2 s');
  });

  it('shows the catalog error of a failed start; Retry reports its own failure', async () => {
    let attempts = 0;
    const retry = vi.fn(async () => {
      attempts += 1;
      if (attempts === 1) throw new HubError('rate_limited', 429);
      if (attempts === 2) throw new Error('plain');
    });
    await panel(
      (t, task) =>
        putSession(
          t.store,
          sessionRow(T(t), {
            task_id: task.task_id,
            created_at: task.created_at,
            state: 'failed',
            state_reason: 'oom',
          }) as never,
          [],
          0,
        ),
      {},
      retry,
    );
    expect(screen.getByTestId('countdown.failed')).toHaveAttribute('data-reason', 'oom');
    expect(screen.getByTestId('countdown.announce')).toHaveTextContent('The session could not start.');
    fireEvent.click(screen.getByTestId('countdown.retry'));
    expect(await screen.findByTestId('countdown.retry-error')).toHaveTextContent(
      createI18n('en').error('rate_limited').title,
    );
    fireEvent.click(screen.getByTestId('countdown.retry'));
    await waitFor(() =>
      expect(screen.getByTestId('countdown.retry-error')).toHaveTextContent(
        createI18n('en').error('unavailable').title,
      ),
    );
    fireEvent.click(screen.getByTestId('countdown.retry'));
    await waitFor(() => expect(screen.queryByTestId('countdown.retry-error')).toBeNull());
    expect(retry).toHaveBeenCalledTimes(3);
  });

  it('offers no Retry without a handler and falls back to a generic error without a reason', async () => {
    await panel((t, task) =>
      putSession(
        t.store,
        sessionRow(T(t), { task_id: task.task_id, created_at: task.created_at, state: 'failed' }) as never,
        [],
        0,
      ),
    );
    expect(screen.getByTestId('countdown.failed')).toHaveAttribute('data-reason', '');
    expect(screen.getByTestId('countdown.failed')).toHaveTextContent(createI18n('en').error('unavailable').title);
    expect(screen.queryByTestId('countdown.retry')).toBeNull();
  });

  it('follows the clock while counting', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: false, toFake: ['setInterval', 'clearInterval', 'Date'], now: NOON });
    await panel(
      (t, task) =>
        putLaunch(t.store, task.task_id, { sessionId: 'x', localAt: Date.now(), estimateMs: 5000, assignedMs: null }),
      {
        main_session_id: null,
      },
    );
    expect(screen.getByTestId('countdown.digits')).toHaveTextContent('5');
    act(() => void vi.advanceTimersByTime(2600));
    expect(screen.getByTestId('countdown.digits')).toHaveTextContent('2.4');
  });
});

describe('start as terminal lines (task tab "Claude Code", KONZEPT E-43)', () => {
  const T = (t: TaskWorld) => ({ org: t.org, wg: t.wg, me: t.me });

  async function start(
    setup: (t: TaskWorld, task: TaskRow) => void,
    taskOverrides: Record<string, unknown> = {},
    onRetry?: () => Promise<void>,
  ) {
    const t = await taskWorld();
    const task = taskRow(T(t), { created_at: new Date().toISOString(), ...taskOverrides }) as TaskRow;
    setup(t, task);
    mount(t, [{ path: '/', element: <TerminalStart task={task} {...(onRetry && { onRetry })} /> }], '/');
    return t;
  }

  it("counts down in Claude Code's accent with the steps as lines below", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: false, toFake: ['Date'], now: NOON });
    await start(
      (t, task) =>
        putLaunch(t.store, task.task_id, { sessionId: 's9', localAt: Date.now(), estimateMs: 8000, assignedMs: null }),
      { main_session_id: null },
    );
    expect(screen.getByTestId('terminal.start')).toHaveAttribute('data-phase', 'counting');
    expect(screen.getByTestId('terminal.start.head')).toHaveTextContent(/^✻Starting Claude Code in a VM… [78]\.0 s$/);
    expect(screen.getByTestId('terminal.start.head')).toHaveStyle({ color: ACCENT });
    const steps = screen.getByTestId('terminal.start.steps').children;
    expect(steps[0]).toHaveTextContent(/^⎿ → Task accepted$/);
    expect(steps[1]).toHaveTextContent(/^· Assigning a VM$/);
    expect(screen.getByTestId('terminal.start.step.requested')).toHaveAttribute('data-status', 'current');
    expect(screen.queryByTestId('terminal.start.retry')).toBeNull();
  });

  it('names the current step after the estimate, with the elapsed time of each step reached', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: false, toFake: ['Date'], now: NOON });
    await start(
      (t, task) =>
        putSession(
          t.store,
          sessionRow(T(t), {
            task_id: task.task_id,
            created_at: task.created_at,
            estimate_ms: 0,
            state: 'vm_ready',
          }) as never,
          [{ seq: 1, state: 'vm_ready', reason: null, at: task.created_at, received_at: task.created_at }],
          0,
        ),
      { created_at: new Date(Date.now() - 12_400).toISOString() },
    );
    expect(screen.getByTestId('terminal.start')).toHaveAttribute('data-phase', 'delayed');
    expect(screen.getByTestId('terminal.start.head')).toHaveTextContent(
      'Starting Claude Code in a VM – Sandbox ready (12.4 s)',
    );
    expect(screen.getByTestId('terminal.start.step.vm-ready')).toHaveTextContent(/VM ready \+0\.0 s$/);
    expect(screen.getByTestId('terminal.start.step.vm-ready')).toHaveAttribute('data-status', 'done');
  });

  it('names the waiting reason with the step the user can take, a generic text without one', async () => {
    await start(
      (world) => world.client.on(`GET /v1/workgroups/${world.wg}/device-candidates`, () => ({ candidates: [] })),
      { state: 'scheduling', state_reason: 'no_device', main_session_id: null, waiting_action: 'assign' },
    );
    expect(screen.getByTestId('terminal.start')).toHaveAttribute('data-phase', 'waiting');
    expect(screen.getByTestId('countdown.reason')).toHaveTextContent('No execution device is assigned');
    expect(screen.getByTestId('countdown.assign-device')).toBeInTheDocument();
    document.body.innerHTML = '';
    await start(() => undefined, { main_session_id: null });
    expect(screen.getByTestId('countdown.reason')).toHaveAttribute('data-reason', 'unknown');
  });

  it('shows a failed start with its reason and Retry, which reports its own failure', async () => {
    let attempts = 0;
    const retry = vi.fn(async () => {
      attempts += 1;
      if (attempts === 1) throw new HubError('rate_limited', 429);
    });
    await start(
      (t, task) =>
        putSession(
          t.store,
          sessionRow(T(t), {
            task_id: task.task_id,
            created_at: task.created_at,
            state: 'failed',
            state_reason: 'oom',
          }) as never,
          [],
          0,
        ),
      {},
      retry,
    );
    const error = createI18n('en').error('oom');
    expect(screen.getByTestId('terminal.start')).toHaveAttribute('data-phase', 'failed');
    expect(screen.getByTestId('terminal.start.head')).toHaveTextContent(`✕ ${error.title}`);
    expect(screen.getByTestId('terminal.start.body')).toHaveTextContent(error.body);
    fireEvent.click(screen.getByTestId('terminal.start.retry'));
    expect(await screen.findByTestId('terminal.start.retry-error')).toHaveTextContent(
      createI18n('en').error('rate_limited').title,
    );
    fireEvent.click(screen.getByTestId('terminal.start.retry'));
    await waitFor(() => expect(screen.queryByTestId('terminal.start.retry-error')).toBeNull());
    expect(retry).toHaveBeenCalledTimes(2);
    // without a reason the generic error; without a handler (a reader) no Retry
    document.body.innerHTML = '';
    await start(() => undefined, { state: 'failed', state_reason: null, main_session_id: null });
    expect(screen.getByTestId('terminal.start.head')).toHaveTextContent(createI18n('en').error('unavailable').title);
    expect(screen.queryByTestId('terminal.start.retry')).toBeNull();
  });
});

describe('task list and home', () => {
  const rows = (t: TaskWorld, n: number, extra: Record<string, unknown> = {}) =>
    Array.from({ length: n }, (_, i) =>
      taskRow(t, { task_id: `0190f000-0000-7000-8000-0000000001${String(i).padStart(2, '0')}`, ...extra }),
    );

  it('shows rows with titles, owner and relative activity, pages with "Load more", reloads after an error', async () => {
    const t = await taskWorld();
    const base = `GET /v1/workgroups/${t.wg}/tasks`;
    let fail = true;
    t.client.on(base, (_b, target) => {
      if (fail) throw new HubError('unavailable', 503);
      return target.includes('before=')
        ? {
            tasks: rows(t, 1, {
              task_id: 'z',
              state: 'mystery',
              owner_id: 'stranger',
              created_at: '2026-11-20T12:00:00.000Z',
            }),
            next_before: null,
          }
        : { tasks: rows(t, 2, { state: 'working', owner_id: t.me.id }), next_before: 'c' };
    });
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
    putEvents(t.store, t.org, [
      {
        org: t.org,
        scopeId: t.org,
        scopeSeq: 1,
        receivedAt: null,
        event: {},
        status: 'verified',
        code: null,
        header: { kind: 'member.profile', ref: t.me.id, author: t.me.id, id: 'm1' },
        body: { display_name: 'Ada' },
      },
      {
        org: t.org,
        scopeId: t.org,
        scopeSeq: 2,
        receivedAt: null,
        event: {},
        status: 'verified',
        code: null,
        header: { kind: 'wg.profile', wg: t.wg, author: t.me.id, id: 'w1' },
        body: { name: 'Default' },
      },
    ]);
    putEvents(t.store, t.wg, [
      {
        org: t.org,
        scopeId: t.wg,
        scopeSeq: 1,
        receivedAt: null,
        event: { header: { id: 'bad' } },
        status: 'unverifiable',
        code: 'signature_invalid',
        header: null,
        body: null,
      },
      {
        // the signed author of the second task's task.meta is the owner, whatever the hub's owner_id says
        org: t.org,
        scopeId: t.wg,
        scopeSeq: 2,
        receivedAt: null,
        event: {},
        status: 'verified',
        code: null,
        header: {
          kind: 'task.meta',
          id: 'meta-2',
          task: '0190f000-0000-7000-8000-000000000101',
          author: t.me.id,
          ts: '2026-11-21T12:00:00.000Z',
        },
        body: { title: 'Second' },
      },
    ]);
    const base_ = `/o/${t.org}/w/${t.wg}`;
    const router = mount(
      t,
      [
        { path: '/o/:org/w/:wg', element: <TaskListScreen /> },
        { path: '/o/:org/w/:wg/all', element: <TaskListAllScreen /> },
      ],
      base_,
    );
    expect(await screen.findByTestId('tasks.error')).toHaveTextContent(createI18n('en').error('unavailable').title);
    fail = false;
    fireEvent.click(screen.getByText('Try again'));
    await waitFor(() => expect(screen.getAllByTestId('tasks.row')).toHaveLength(2));
    expect(screen.getByTestId('tasks.title')).toHaveTextContent(/^Tasks of Default$/);
    // the rows are the card table of the design (title, state, last activity), as on the Tasks page: no owner column
    expect(screen.getByTestId('tasks.list')).toHaveAttribute('data-layout', 'card');
    expect(screen.queryByTestId('tasks.row.owner')).toBeNull();
    // a row opens its task in the preview, as on the Tasks page (here its dialog: below 1100 px); "Open task" there
    fireEvent.click(screen.getAllByTestId('tasks.row.select')[0]!);
    const dialog = screen.getByTestId('tasks.preview-dialog');
    expect(within(dialog).getByTestId('tasks.preview.open').getAttribute('href')).toContain('?tab=details');
    fireEvent.click(within(dialog).getByTestId('tasks.preview-dialog.cancel'));
    expect(screen.getAllByTestId('tasks.row.title')[1]).toHaveAttribute('data-status', 'missing');
    // the last activity is a relative time without milliseconds; its button shows the exact time (C7) and stands
    // beside the row's link, never inside it
    const activity = screen.getAllByTestId('tasks.row.activity')[0]!;
    expect(activity.querySelector('time')).toHaveAttribute('datetime', '2026-11-21T12:00:00.000Z');
    expect(within(activity).getByTestId('tasks.row.activity.toggle')).toHaveTextContent(
      relativeTime(Date.parse('2026-11-21T12:00:00.000Z'), {
        locale: 'en',
        timeZone: localTimeZone(),
        now: Date.now(),
      }),
    );
    expect(activity.closest('a')).toBeNull();
    expect(screen.getAllByTestId('tasks.row')[0]!.querySelector('a button')).toBeNull();
    // the landing page shows the first rows only, without paging and without filters: those are the sub-page's
    expect(within(screen.getByTestId('tasks.list')).getAllByTestId('tasks.row')).toHaveLength(2);
    expect(screen.queryByTestId('tasks.list.older')).toBeNull();
    expect(screen.queryByTestId('calm.filter')).toBeNull();
    await act(() => router.navigate(`${base_}/all`));
    expect(screen.getByTestId('tasks.all.title')).toHaveTextContent(/^All tasks of Default$/);
    expect(screen.getByTestId('tasks.all.back')).toHaveAttribute('href', base_);
    expect(screen.getByTestId('tasks.all.back')).toHaveTextContent('Tasks of Default');
    await waitFor(() => expect(screen.getAllByTestId('tasks.row')).toHaveLength(2));
    readOn('tasks.list');
    await waitFor(() => expect(screen.getAllByTestId('tasks.row')).toHaveLength(3));
    const last = screen.getAllByTestId('tasks.row')[2]!;
    // a row without the hub's task state shows none: the client never guesses a state
    expect(last.querySelector('[data-testid="tasks.row.state"]')).toHaveTextContent(/^$/);
    expect(last.querySelector('[data-testid="tasks.row.state"]')).toHaveAttribute('data-work-state', '');
    expect(screen.queryByTestId('tasks.list.older')).toBeNull();
    act(() =>
      putTasks(t.store, [
        taskRow(t, { task_id: 'u', title_event_id: 'bad', created_at: '2026-11-22T00:00:00.000Z' }) as TaskRow,
      ]),
    );
    expect(screen.getAllByTestId('tasks.row.title')[0]).toHaveTextContent('Unverifiable title (signature_invalid)');
    // the state filter of the bar: the hub filters, the chosen value is a chip
    const stateFilter = () =>
      screen.getAllByTestId('calm.filter.select').find((node) => node.dataset.key === 'state') as HTMLSelectElement;
    expect([...stateFilter().options].map((option) => option.value)).toEqual(['', ...TASK_STATES]);
    fireEvent.change(stateFilter(), { target: { value: 'failed' } });
    await waitFor(() => expect(t.client.calls.some((call) => call.target.includes('state=failed'))).toBe(true));
    expect(stateFilter()).toHaveValue('failed');
    expect(screen.getByTestId('calm.filter.chip')).toHaveAttribute('data-key', 'state');
    expect(screen.getByTestId('calm.filter.chip')).toHaveTextContent('State: Failed');
    // "All" again: the filter is cleared
    fireEvent.change(stateFilter(), { target: { value: '' } });
    expect(stateFilter()).toHaveValue('');
    expect(screen.queryByTestId('calm.filter.chip')).toBeNull();
    expect(screen.queryByTestId('calm.filter.reset')).toBeNull();
  });

  it('formats relative activity labels', () => {
    const now = Date.UTC(2026, 11, 8, 12, 0, 0);
    const ago = (ms: number) => relativeTime(now - ms, { locale: 'en', timeZone: 'UTC', now });
    expect(ago(3 * 86_400_000)).toBe('3 days ago');
    expect(ago(2 * 3_600_000)).toBe('2 h ago');
    expect(ago(5 * 60_000)).toBe('5 min ago');
    // never seconds: within a minute, and for a time just ahead of the clock, the label reads "now"
    expect(ago(12_000)).toBe('now');
    expect(ago(-5)).toBe('now');
  });

  it('summarizes the workgroup with the counters of the hub, links its pages and opens "New task" on request', async () => {
    const t = await taskWorld();
    const base = `/o/${t.org}/w/${t.wg}`;
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: rows(t, 12), next_before: null }));
    t.client.on(`GET /v1/workgroups/${t.wg}`, () => ({ devices: [{}] }));
    for (const scope of [t.org, t.wg])
      t.client.on(`GET /v1/scopes/${scope}/events`, () => ({ events: [], next_after: null, head: 0 }));
    let answer: (() => void) | null = null;
    t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, async () => {
      await new Promise<void>((resolve) => (answer = resolve));
      return {
        total: 1234,
        by_status: { todo: 3, inProgress: 2, completed: 1229 },
        by_urgency: { low: 0, normal: 1234, high: 0, urgent: 0 },
        by_situation: {
          answer: 0,
          person: 0,
          merge: 0,
          decision: 0,
          stuck: 0,
          paused: 0,
          pull: 0,
          result: 0,
          todo: 3,
          working: 2,
        },
      };
    });
    const router = mount(t, [{ path: '/o/:org/w/:wg', element: <TaskListScreen /> }], base);
    const figure = (id: string) => screen.getByTestId(`tasks.summary.figure.${id}`);
    const figures = () =>
      within(screen.getByTestId('tasks.summary.figures'))
        .getAllByTestId(/^tasks\.summary\.figure\./)
        .map((node) => node.textContent);
    // until the hub answered, a figure is a dash: never a number of the browser's own
    expect(figures()).toEqual(['All tasks–', 'To do–', 'Begun–', 'Completed–']);
    // … and the way to the full list is the plain link, without a number, while the counters are not read
    expect(screen.queryByTestId('tasks.summary.show-all')).toBeNull();
    const plain = screen.getByTestId('tasks.summary.remainder');
    expect(plain).toHaveTextContent(/^Show all tasks$/);
    expect(plain).toHaveAttribute('href', `${base}/all`);
    expect(screen.queryByTestId('tasks.summary.error')).toBeNull();
    await waitFor(() => expect(answer).not.toBeNull());
    // the counters are this workgroup's
    expect(t.client.of(`GET /v1/orgs/${t.org}/tasks/counts`)[0]!.target).toContain(`wg=${t.wg}`);
    await act(async () => answer!());
    await waitFor(() => expect(figure('total')).toHaveTextContent(/^All tasks1,234$/));
    expect(figures()).toEqual(['All tasks1,234', 'To do3', 'Begun2', 'Completed1,229']);
    // the first ten rows, and the way to all of them with the number of the hub
    await waitFor(() => expect(screen.getAllByTestId('tasks.row')).toHaveLength(10));
    const all = screen.getByTestId('tasks.summary.show-all');
    expect(all).toHaveTextContent(/^Show all 1,234$/);
    expect(all).toHaveAttribute('href', `${base}/all`);
    expect(all).toHaveAttribute('data-total', '1234');
    // one way to the full list: the plain link gave way to the one with the number
    expect(screen.queryByTestId('tasks.summary.remainder')).toBeNull();
    expect(screen.queryByTestId('tasks.summary.error')).toBeNull();
    expect(screen.queryByTestId('tasks.list.older')).toBeNull();
    // the pages of the workgroup
    expect(screen.getByTestId('tasks.pulls')).toHaveAttribute('href', `${base}/pulls`);
    expect(screen.getByTestId('tasks.pulls')).toHaveTextContent(/^Pull requests$/);
    expect(screen.getByTestId('tasks.whiteboard')).toHaveAttribute('href', `${base}/whiteboard`);
    expect(screen.getByTestId('tasks.whiteboard')).toHaveTextContent(/^Whiteboard$/);
    expect(screen.getByTestId('tasks.settings')).toHaveAttribute('href', `${base}/settings`);
    expect(screen.getByTestId('tasks.settings')).toHaveTextContent(/^Settings$/);
    expect(screen.getByRole('navigation', { name: 'Pages of the workgroup' })).toContainElement(
      screen.getByTestId('tasks.settings'),
    );
    // "New task": one control that opens the composer and "Capture task", named in the address
    const fresh = screen.getByTestId('tasks.new');
    expect(fresh).toHaveAttribute('data-open', 'false');
    expect(within(fresh).getByTestId('tasks.new.toggle')).toHaveTextContent(/^New task$/);
    expect(screen.queryByTestId('composer.prompt')).toBeNull();
    fireEvent.click(within(fresh).getByTestId('tasks.new.toggle'));
    expect(router.state.location.search).toBe('?new=1');
    const panel = within(screen.getByTestId('tasks.new.panel'));
    expect(panel.getByTestId('composer.prompt')).toBeInTheDocument();
    expect(panel.getByTestId('tickets.capture.open')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('tasks.new.toggle'));
    expect(router.state.location.search).toBe('');
    expect(screen.queryByTestId('composer.prompt')).toBeNull();
    // the analysis under its own labelled control, after "New task" and before the rows
    const analysis = screen.getByTestId('tasks.analysis');
    expect(within(analysis).getByTestId('tasks.analysis.toggle')).toHaveTextContent(/^Process analysis$/);
    expect(fresh.compareDocumentPosition(analysis) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(
      analysis.compareDocumentPosition(screen.getByTestId('tasks.list')) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  });

  it('needs no way to the full list for ten tasks or fewer, and keeps one and says so when the counters fail', async () => {
    const t = await taskWorld();
    const base = `/o/${t.org}/w/${t.wg}`;
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: rows(t, 12), next_before: null }));
    for (const scope of [t.org, t.wg])
      t.client.on(`GET /v1/scopes/${scope}/events`, () => ({ events: [], next_after: null, head: 0 }));
    const none = {
      answer: 0,
      person: 0,
      merge: 0,
      decision: 0,
      stuck: 0,
      paused: 0,
      pull: 0,
      result: 0,
      todo: 0,
      working: 0,
    };
    let total: number | null = 10;
    t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, () => {
      if (total === null) throw new HubError('unavailable', 503);
      return {
        total,
        by_status: { todo: total, inProgress: 0, completed: 0 },
        by_urgency: { low: 0, normal: total, high: 0, urgent: 0 },
        by_situation: none,
      };
    });
    mount(t, [{ path: '/o/:org/w/:wg', element: <TaskListScreen /> }], base);
    const total_ = () => screen.getByTestId('tasks.summary.figure.total');
    const reread = () =>
      act(() => t.store.update('connection', (connection) => ({ ...connection, round: connection.round + 1 })));
    // the hub counts ten tasks: the landing page shows them all, so no "Show all {n}" – but the plain way to the full
    // list stays, which holds the search and the filters
    await waitFor(() => expect(total_()).toHaveTextContent(/^All tasks10$/));
    expect(screen.queryByTestId('tasks.summary.show-all')).toBeNull();
    expect(screen.getByTestId('tasks.summary.remainder')).toHaveAttribute('href', `${base}/all`);
    expect(screen.queryByTestId('tasks.summary.error')).toBeNull();
    // one more: the link with the number of the hub
    total = 11;
    reread();
    await waitFor(() => expect(screen.getByTestId('tasks.summary.show-all')).toHaveTextContent(/^Show all 11$/));
    expect(screen.queryByTestId('tasks.summary.remainder')).toBeNull();
    // the read of the counters fails: the page says so, the figures are dashes again (never the numbers of an earlier
    // read) and the way to the full list stays, without a number
    total = null;
    reread();
    const failed = await screen.findByTestId('tasks.summary.error');
    expect(failed).toHaveAttribute('role', 'alert');
    expect(failed).toHaveTextContent(/^The counts could not be loaded\.$/);
    expect(total_()).toHaveTextContent(/^All tasks–$/);
    expect(screen.queryByTestId('tasks.summary.show-all')).toBeNull();
    expect(screen.getByTestId('tasks.summary.remainder')).toHaveTextContent(/^Show all tasks$/);
    expect(screen.getByTestId('tasks.summary.remainder')).toHaveAttribute('href', `${base}/all`);
    // the counters are read again: the failure is gone
    total = 11;
    reread();
    await waitFor(() => expect(screen.queryByTestId('tasks.summary.error')).toBeNull());
    expect(screen.getByTestId('tasks.summary.show-all')).toHaveTextContent(/^Show all 11$/);
  });

  // KEPT-COUNTS: while the hub counts the tasks again it answers `counting`; the page says so with the one note of the
  // counters (`CountingNote`), shows no earlier figure as current and no failure, and its figures after the retry
  it('says that the tasks are being counted while the hub counts them, then shows its figures', async () => {
    const t = await taskWorld();
    const base = `/o/${t.org}/w/${t.wg}`;
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: rows(t, 12), next_before: null }));
    for (const scope of [t.org, t.wg])
      t.client.on(`GET /v1/scopes/${scope}/events`, () => ({ events: [], next_after: null, head: 0 }));
    const none = {
      answer: 0,
      person: 0,
      merge: 0,
      decision: 0,
      stuck: 0,
      paused: 0,
      pull: 0,
      result: 0,
      todo: 0,
      working: 0,
    };
    let total: number | null = 11;
    t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, () =>
      total === null
        ? { counting: { reason: 'building' } }
        : {
            total,
            by_status: { todo: total, inProgress: 0, completed: 0 },
            by_urgency: { low: 0, normal: total, high: 0, urgent: 0 },
            by_situation: none,
          },
    );
    mount(t, [{ path: '/o/:org/w/:wg', element: <TaskListScreen /> }], base);
    const total_ = () => screen.getByTestId('tasks.summary.figure.total');
    await waitFor(() => expect(total_()).toHaveTextContent(/^All tasks11$/));
    expect(screen.queryByTestId('tasks.summary.counting')).toBeNull();
    // the hub counts again: the note, dashes instead of the earlier figures, the plain way to the list, no failure
    total = null;
    act(() => t.store.update('connection', (connection) => ({ ...connection, round: connection.round + 1 })));
    const note = await screen.findByTestId('tasks.summary.counting');
    expect(note).toHaveAttribute('role', 'status');
    expect(note).toHaveTextContent(/^The tasks are being counted\. The figures appear shortly\.$/);
    expect(total_()).toHaveTextContent(/^All tasks–$/);
    expect(screen.queryByTestId('tasks.summary.show-all')).toBeNull();
    expect(screen.getByTestId('tasks.summary.remainder')).toHaveAttribute('href', `${base}/all`);
    expect(screen.queryByTestId('tasks.summary.error')).toBeNull();
    // asked again after the retry: the figures, and the note is gone
    total = 12;
    await waitFor(() => expect(total_()).toHaveTextContent(/^All tasks12$/), { timeout: 8_000 });
    expect(screen.queryByTestId('tasks.summary.counting')).toBeNull();
    expect(screen.getByTestId('tasks.summary.show-all')).toHaveTextContent(/^Show all 12$/);
  }, 15_000);

  it('searches the titles on the sub-page of all tasks and clears the search with "Reset"', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: rows(t, 2), next_before: null }));
    for (const scope of [t.org, t.wg])
      t.client.on(`GET /v1/scopes/${scope}/events`, () => ({ events: [], next_after: null, head: 0 }));
    putEvents(
      t.store,
      t.wg,
      ['First draft', 'Second opinion'].map((title, index) => ({
        org: t.org,
        scopeId: t.wg,
        scopeSeq: index + 1,
        receivedAt: null,
        event: {},
        status: 'verified' as const,
        code: null,
        header: {
          kind: 'task.meta',
          id: `meta-${index}`,
          task: `0190f000-0000-7000-8000-00000000010${index}`,
          author: t.me.id,
          ts: '2026-11-21T12:00:00.000Z',
        },
        body: { title },
      })),
    );
    const router = mount(
      t,
      [{ path: '/o/:org/w/:wg/all', element: <TaskListAllScreen /> }],
      `/o/${t.org}/w/${t.wg}/all`,
    );
    const titles = () => screen.getAllByTestId('tasks.row.title').map((node) => node.textContent);
    await waitFor(() => expect(titles()).toEqual(['Second opinion', 'First draft']));
    expect(screen.getByTestId('tasks.all')).toHaveAttribute('data-calm-page', 'full-list');
    const search = screen.getByTestId('calm.filter.search');
    expect(search).toHaveAccessibleName('Search title');
    expect(search).toHaveAttribute('placeholder', 'Words from the title');
    expect(screen.queryByTestId('calm.filter.reset')).toBeNull();
    fireEvent.change(search, { target: { value: 'opinion' } });
    expect(search).toHaveValue('opinion');
    await waitFor(() => expect(titles()).toEqual(['Second opinion']));
    fireEvent.change(search, { target: { value: 'nothing like it' } });
    expect(await screen.findByTestId('tasks.empty')).toHaveTextContent('No task matches the filters.');
    // the page has one filter bar and one "Reset"
    expect(screen.getAllByTestId('calm.filter')).toHaveLength(1);
    expect(screen.getAllByRole('button', { name: 'Reset' })).toHaveLength(1);
    fireEvent.click(screen.getByTestId('calm.filter.reset'));
    expect(search).toHaveValue('');
    await waitFor(() => expect(titles()).toEqual(['Second opinion', 'First draft']));
    expect(screen.queryByTestId('calm.filter.reset')).toBeNull();
    // three controls are visible (C5): the search, the state and "More filters", which holds every other filter
    const targets = () => t.client.of(`GET /v1/workgroups/${t.wg}/tasks`).map((call) => call.target);
    const selects = () => screen.getAllByTestId('calm.filter.select');
    const status = () => selects().find((node) => node.dataset.key === 'status') as HTMLSelectElement;
    const more = () => screen.getByTestId('calm.filter.more');
    const chips = () => screen.queryAllByTestId('calm.filter.chip').map((node) => [node.dataset.key, node.textContent]);
    expect(selects().map((node) => node.dataset.key)).toEqual(['state']);
    expect(more()).toHaveTextContent(/^More filters$/);
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(screen.queryByTestId('tickets.filter.urgency')).toBeNull();
    fireEvent.click(more());
    // the opened filters stand in the address (C6)
    expect(router.state.location.search).toBe('?filters=1');
    const sheet = screen.getByRole('dialog', { name: 'More filters' });
    // the ticket status is a filter of the bar: the hub filters by it, and it is a chip
    expect(within(sheet).getByTestId('calm.filter.select')).toBe(status());
    expect(screen.queryByTestId('tickets.filter.status')).toBeNull();
    fireEvent.change(status(), { target: { value: 'inProgress' } });
    await waitFor(() => expect(targets().some((target) => target.includes('status=inProgress'))).toBe(true));
    expect(status()).toHaveValue('inProgress');
    expect(chips()).toEqual([['status', 'Ticket status: Begun']]);
    expect(more()).toHaveTextContent(/^More filters \(1 active\)$/);
    // the other ticket filters keep their own controls in the same sheet; each one set is counted and is a chip
    expect(sheet).toContainElement(screen.getByTestId('tickets.filters'));
    fireEvent.change(screen.getByTestId('tickets.filter.urgency'), { target: { value: 'high' } });
    await waitFor(() =>
      expect(targets().some((target) => target.includes('status=inProgress&urgency=high'))).toBe(true),
    );
    expect(more()).toHaveTextContent(/^More filters \(2 active\)$/);
    expect(chips()).toEqual([
      ['status', 'Ticket status: Begun'],
      ['urgency', 'Urgency: High'],
    ]);
    // the order of the list (C4): the orders of the task list of the organization, the latest activity first
    const sort = () => screen.getByTestId('tasks.all.sort');
    expect(within(sort()).getAllByRole('option')).toHaveLength(9);
    expect(sort()).toHaveValue('activity');
    fireEvent.change(sort(), { target: { value: 'created' } });
    await waitFor(() =>
      expect(targets().some((target) => target.includes('status=inProgress&urgency=high&order=created'))).toBe(true),
    );
    // the state of the list stands in its address (C4): filters and order in the query, the search in the fragment
    fireEvent.change(search, { target: { value: 'opinion' } });
    fireEvent.change(screen.getByTestId('tickets.filter.github-org'), { target: { value: 'acme' } });
    expect(router.state.location.search).toBe('?filters=1&status=inProgress&urgency=high&sort=created');
    expect(router.state.location.hash).toBe('#q=opinion');
    // a sealed free text is a chip as well, and is counted
    expect(chips().at(-1)).toEqual(['githubOrg', 'GitHub organisation: acme']);
    expect(more()).toHaveTextContent(/^More filters \(3 active\)$/);
    // a reload restores them: the same address shows the same view (a sealed free text is not part of it)
    const address = `${router.state.location.pathname}${router.state.location.search}${router.state.location.hash}`;
    cleanup();
    const again = mount(t, [{ path: '/o/:org/w/:wg/all', element: <TaskListAllScreen /> }], address);
    await waitFor(() => expect(screen.getByTestId('calm.filter.search')).toHaveValue('opinion'));
    // the link opens "More filters"
    expect(screen.getByRole('dialog', { name: 'More filters' })).toBeInTheDocument();
    expect(status()).toHaveValue('inProgress');
    expect(sort()).toHaveValue('created');
    expect(screen.getByTestId('tickets.filter.urgency')).toHaveValue('high');
    expect(screen.getByTestId('tickets.filter.github-org')).toHaveValue('');
    expect(chips()).toEqual([
      ['status', 'Ticket status: Begun'],
      ['urgency', 'Urgency: High'],
    ]);
    expect(targets().at(-1)).toContain('status=inProgress&urgency=high&order=created');
    // the first order is the default and leaves the address without the parameter
    fireEvent.change(sort(), { target: { value: 'activity' } });
    expect(again.state.location.search).toBe('?filters=1&status=inProgress&urgency=high');
    // a removed chip removes its parameter
    fireEvent.click(screen.getAllByTestId('calm.filter.chip')[1]!);
    expect(again.state.location.search).toBe('?filters=1&status=inProgress');
    fireEvent.click(screen.getByTestId('calm.filter.chip'));
    expect(again.state.location.search).toBe('?filters=1');
    expect(again.state.location.hash).toBe('#q=opinion');
    // the one "Reset" clears every filter: the search, the ones of the address and the sealed free text
    fireEvent.change(screen.getByTestId('tickets.filter.urgency'), { target: { value: 'high' } });
    fireEvent.change(screen.getByTestId('tickets.filter.github-repo'), { target: { value: 'web' } });
    expect(screen.getAllByRole('button', { name: 'Reset' })).toHaveLength(1);
    fireEvent.click(screen.getByTestId('calm.filter.reset'));
    expect(screen.getByTestId('tickets.filter.urgency')).toHaveValue('');
    expect(screen.getByTestId('tickets.filter.github-repo')).toHaveValue('');
    expect(screen.getByTestId('calm.filter.search')).toHaveValue('');
    expect(chips()).toEqual([]);
    expect(screen.queryByTestId('calm.filter.reset')).toBeNull();
    expect(more()).toHaveTextContent(/^More filters$/);
    expect(again.state.location.search).toBe('?filters=1');
    expect(again.state.location.hash).toBe('');
    // "Done" closes the filters and takes them out of the address
    fireEvent.click(screen.getByTestId('calm.filter.done'));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(again.state.location.search).toBe('');
    // a value that is no choice is no filter of the list; the bar shows the ones of its own keys to remove them
    cleanup();
    mount(
      t,
      [{ path: '/o/:org/w/:wg/all', element: <TaskListAllScreen /> }],
      `/o/${t.org}/w/${t.wg}/all?state=sleeping&status=later&urgency=now&overview=none&sort=random&filters=0`,
    );
    await waitFor(() => expect(titles()).toEqual(['Second opinion', 'First draft']));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(sort()).toHaveValue('activity');
    expect(chips().map(([key]) => key)).toEqual(['state', 'status']);
  });

  it('waits on the sub-page of all tasks for the verified log and hides an unreadable workgroup', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: [], next_before: null }));
    const log = t.world.log!;
    t.store.update('orgs', (orgs) => ({
      ...orgs,
      byId: { ...orgs.byId, [t.org]: { ...orgs.byId[t.org]!, log: null } },
    }));
    mount(t, [{ path: '/o/:org/w/:wg/all', element: <TaskListAllScreen /> }], `/o/${t.org}/w/${t.wg}/all`);
    expect(screen.getByTestId('tasks.loading')).toBeInTheDocument();
    expect(screen.queryByTestId('tasks.all')).toBeNull();
    act(() => setLog(t.store, t.org, log));
    expect(screen.getByTestId('tasks.all.title')).toHaveTextContent(/^All tasks of Workgroup$/);
    expect(await screen.findByTestId('tasks.empty')).toHaveTextContent('No tasks yet.');
    act(() => t.store.update('me', (me) => ({ ...me, userId: 'someone-else' })));
    expect(screen.getByTestId('tasks.not-found')).toBeInTheDocument();
    expect(screen.queryByTestId('tasks.all')).toBeNull();
  });

  it('shows a task outside a list as one line with its detail closed until it is asked for', async () => {
    const t = await taskWorld();
    const row = taskRow(t, { task_id: 'e', number: 7, last_activity_at: '2026-12-08T10:00:00.000Z' }) as TaskRow;
    putEvents(t.store, t.wg, [
      {
        org: t.org,
        scopeId: t.wg,
        scopeSeq: 1,
        receivedAt: null,
        event: {},
        status: 'verified',
        code: null,
        header: { kind: 'task.meta', id: 'meta-e', task: 'e', author: t.me.id, ts: '2026-11-21T12:00:00.000Z' },
        body: { title: 'Entry' },
      },
    ]);
    for (const scope of [t.org, t.wg])
      t.client.on(`GET /v1/scopes/${scope}/events`, () => ({ events: [], next_after: null, head: 0 }));
    const zone = { locale: 'en' as const, timeZone: localTimeZone() };
    const Entries = () => (
      <ul>
        {/* the defaults: the test IDs of a task row, the control "Details" */}
        <TaskEntry
          org={t.org}
          row={row}
          directory={EMPTY_DIRECTORY}
          now={NOON}
          workgroup="Research"
          summary={<span data-testid="entry.summary">Now</span>}
        >
          <p data-testid="entry.child">More</p>
        </TaskEntry>
        {/* the caller's test IDs and words */}
        <TaskEntry
          org={t.org}
          row={row}
          directory={EMPTY_DIRECTORY}
          now={NOON}
          workgroup="Research"
          testId="custom.item"
          agentIds={{ root: 'custom.agent', name: 'custom.agent.name', handle: 'custom.agent.handle' }}
          detail="Next step"
          summary={null}
        >
          {null}
        </TaskEntry>
      </ul>
    );
    mount(t, [{ path: '/x', element: <Entries /> }], '/x');
    const entry = screen.getByTestId('tasks.row');
    expect(entry.tagName).toBe('LI');
    expect(entry).toHaveAttribute('data-task', 'e');
    // the title once, as the link to the task, with what the caller says about it beside it
    const open = within(entry).getByTestId('tasks.row.open');
    expect(open).toHaveAttribute('href', `/o/${t.org}/t/e`);
    expect(within(open).getByTestId('tasks.row.title')).toHaveTextContent(/^Entry$/);
    expect(within(entry).getByTestId('entry.summary')).toBeInTheDocument();
    // the detail is closed and not built
    const detail = within(entry).getByTestId('tasks.row.detail');
    expect(detail).toHaveAttribute('data-open', 'false');
    expect(within(detail).getByTestId('tasks.row.detail.toggle')).toHaveTextContent(/^Details$/);
    for (const hidden of ['tasks.row.agent', 'tasks.row.wg', 'tasks.row.owner', 'tasks.row.activity', 'entry.child'])
      expect(within(entry).queryByTestId(hidden)).toBeNull();
    fireEvent.click(within(detail).getByTestId('tasks.row.detail.toggle'));
    expect(detail).toHaveAttribute('data-open', 'true');
    const panel = within(within(detail).getByTestId('tasks.row.detail.panel'));
    // the other columns of a task row: the handle of the agent (its automatic name is the title again and left out),
    // the workgroup, the owner and the last activity; never the title a second time, no ticket status, no status mark
    expect(panel.getByTestId('tasks.row.agent')).toHaveTextContent(/^#7$/);
    expect(panel.getByTestId('tasks.row.agent.name')).toHaveAttribute('data-status', 'automatic');
    expect(panel.getByTestId('tasks.row.wg')).toHaveTextContent(/^Research$/);
    expect(panel.getByTestId('tasks.row.wg')).toHaveAttribute('data-wg', t.wg);
    expect(panel.getByTestId('tasks.row.owner')).toHaveTextContent(/^Member$/);
    expect(within(entry).getAllByTestId('tasks.row.title')).toHaveLength(1);
    expect(panel.queryByTestId('tasks.row.status')).toBeNull();
    expect(panel.queryByTestId('tasks.row.state')).toBeNull();
    expect(panel.getByTestId('entry.child')).toHaveTextContent('More');
    // outside a link the relative time is a control that shows the exact local time on request
    const at = Date.parse('2026-12-08T10:00:00.000Z');
    const activity = panel.getByTestId('tasks.row.activity');
    expect(within(activity).getByTestId('tasks.row.activity.toggle')).toHaveTextContent(
      relativeTime(at, { ...zone, now: NOON }),
    );
    expect(within(activity).getByTestId('tasks.row.activity.exact')).toBeEmptyDOMElement();
    fireEvent.click(within(activity).getByTestId('tasks.row.activity.toggle'));
    expect(within(activity).getByTestId('tasks.row.activity.exact')).toHaveTextContent(exactTime(at, zone));
    // the caller's test IDs: the link is `<testId>.open`, the detail `<testId>.detail`, with the caller's words
    const custom = screen.getByTestId('custom.item');
    expect(within(custom).getByTestId('custom.item.open')).toHaveAttribute('href', `/o/${t.org}/t/e`);
    expect(within(custom).getByTestId('custom.item.detail.toggle')).toHaveTextContent(/^Next step$/);
    fireEvent.click(within(custom).getByTestId('custom.item.detail.toggle'));
    expect(within(custom).getByTestId('custom.agent.handle')).toHaveTextContent(/^#7$/);
    expect(within(custom).queryByTestId('tasks.row.agent')).toBeNull();
  });

  it('loads no more tasks for the landing page of a workgroup than it shows', async () => {
    const t = await taskWorld();
    let fail = true;
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { tasks: [], next_before: null };
    });
    const limits = () =>
      t.client
        .of(`GET /v1/workgroups/${t.wg}/tasks`)
        .map((call) => new URL(call.target, 'https://hub').searchParams.get('limit'));
    mount(t, [{ path: '/o/:org/w/:wg', element: <TaskListScreen /> }], `/o/${t.org}/w/${t.wg}`);
    const failed = await screen.findByTestId('tasks.error');
    const first = limits().length;
    // "Reload" after the failure
    fail = false;
    fireEvent.click(within(failed).getByRole('button'));
    await waitFor(() => expect(screen.queryByTestId('tasks.error')).toBeNull());
    const reloaded = limits().length;
    expect(reloaded).toBeGreaterThan(first);
    // a reconnect of the live channel
    act(() => {
      applyFrame(t.store, 'hello', { heads: {}, hub_time: '2026-11-22T12:00:00Z' }, 0, frameHandlers());
    });
    await waitFor(() => expect(limits().length).toBeGreaterThan(reloaded));
    expect(new Set(limits())).toEqual(new Set(['10']));
  });

  it('waits for the verified log and hides unknown or unreadable workgroups', async () => {
    const t = await taskWorld();
    t.store.update('orgs', (orgs) => ({
      ...orgs,
      byId: { ...orgs.byId, [t.org]: { ...orgs.byId[t.org]!, log: null } },
    }));
    mount(t, [{ path: '/o/:org/w/:wg', element: <TaskListScreen /> }], `/o/${t.org}/w/${t.wg}`);
    expect(screen.getByTestId('tasks.loading')).toBeInTheDocument();
    act(() => setLog(t.store, t.org, t.world.log!));
    expect(screen.getByTestId('tasks.screen')).toBeInTheDocument();
    act(() => t.store.update('me', (me) => ({ ...me, userId: null })));
    expect(screen.getByTestId('tasks.not-found')).toBeInTheDocument();
  });

  it('home: loading, unnamed org, the workgroup choice and the read-only case', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: [], next_before: null }));
    const log = orgEntry(t.store.getState().orgs, t.org).log!;
    t.store.update('orgs', (orgs) => ({
      ...orgs,
      byId: { ...orgs.byId, [t.org]: { ...orgs.byId[t.org]!, log: null } },
    }));
    // "New task" (the composer and its context line) is opened by the address
    mount(t, [{ path: '/o/:org', element: <HomeScreen /> }], `/o/${t.org}?new=1`);
    expect(screen.getByTestId('home.loading')).toBeInTheDocument();
    await t.world.batch(t.ada, [{ type: 'wg_create', wg: '0190f000-0000-7000-8000-00000000000a', epoch: 1 }]);
    act(() => setLog(t.store, t.org, t.world.log!));
    expect(screen.getByTestId('home.org')).toHaveTextContent('Organization');
    const select = screen.getByTestId('home.wg');
    expect([...select.querySelectorAll('option')].map((o) => o.textContent)).toEqual([
      'Default workgroup',
      'Workgroup',
    ]);
    fireEvent.change(select, { target: { value: '0190f000-0000-7000-8000-00000000000a' } });
    expect(select).toHaveValue('0190f000-0000-7000-8000-00000000000a');
    act(() => setLog(t.store, t.org, log));
    expect(select).toHaveValue(t.wg);
    act(() => t.store.update('me', (me) => ({ ...me, userId: 'someone-else' })));
    expect(screen.getByTestId('home.read-only')).toBeInTheDocument();
    expect(screen.queryByTestId('composer')).toBeNull();
    expect(screen.queryByTestId('home.wg')).toBeNull();
  });
});

describe('task page', () => {
  it('loads the task, shows title, prompt and countdown, and retries a failed start', async () => {
    const t = await taskWorld();
    const row = taskRow(t, { state: 'failed', state_reason: 'oom' });
    const session = sessionRow(t, { state: 'failed', state_reason: 'oom' });
    t.client.on(`GET /v1/tasks/${row.task_id}`, () => ({
      task: row,
      sessions: [{ session, usage: null, transitions: [] }],
      transitions: [],
    }));
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
    t.client.on(`POST /v1/tasks/${row.task_id}/prompts`, () => ({ scope_seq: 3, session_id: 's2' }));
    mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${row.task_id}?tab=chat`);
    expect(screen.getByTestId('task.loading')).toHaveTextContent('Loading the task…');
    expect(await screen.findByTestId('task.title')).toHaveTextContent('Loading title …');
    expect(screen.queryByTestId('chat.prompt')).toBeNull();
    act(() =>
      putEvents(t.store, t.wg, [
        {
          org: t.org,
          scopeId: t.wg,
          scopeSeq: 1,
          receivedAt: null,
          event: {},
          status: 'verified',
          code: null,
          header: { kind: 'task.meta', task: row.task_id, id: 'm' },
          body: { title: 'Hello' },
        },
        {
          org: t.org,
          scopeId: t.wg,
          scopeSeq: 2,
          receivedAt: null,
          event: {},
          status: 'verified',
          code: null,
          header: { kind: 'prompt', task: row.task_id, id: 'p' },
          body: { text: 'Hello there', attachments: [] },
        },
        {
          org: t.org,
          scopeId: t.wg,
          scopeSeq: 3,
          receivedAt: null,
          event: {},
          status: 'verified',
          code: null,
          header: { kind: 'prompt', task: row.task_id, id: 'p2' },
          body: { text: 3 },
        },
      ]),
    );
    expect(screen.getByTestId('task.title')).toHaveTextContent('Hello');
    expect(oldestFirst(screen.getAllByTestId('chat.prompt.text'))[0]).toHaveTextContent('Hello there');
    fireEvent.click(screen.getByTestId('countdown.retry'));
    await waitFor(() => expect(t.client.of(`POST /v1/tasks/${row.task_id}/prompts`)).toHaveLength(1));
  });

  it('names device and VM of the main session in the card "Agent" and the sessions tab (ADR-075)', async () => {
    const t = await taskWorld();
    const row = taskRow(t, { state: 'working' });
    putTasks(t.store, [{ ...row, main_session_id: '0190f000-0000-7000-8000-0000000000a1' } as TaskRow]);
    putSession(t.store, sessionRow(t, { state: 'working', vm_id: 'vm-1a2b3c4d' }) as never, [], 0);
    mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${row.task_id}?tab=sessions`);
    sessionSheet(await screen.findByTestId('sessions.node'));
    expect(screen.getByTestId('session.device')).toHaveTextContent('On Device without a name · vm-1a2b3c4d');
    closeSessionSheet();
    // the card "Agent" of the tab "Details" names the same (the DFX Work design keeps it out of the head)
    fireEvent.click(screen.getByTestId('task.tabs.details'));
    const placement = await screen.findByTestId('task.placement');
    expect(placement).toHaveAttribute('data-device', '0190f000-0000-7000-8000-0000000000d1');
    expect(placement).toHaveAttribute('data-vm', 'vm-1a2b3c4d');
    expect(placement).toHaveTextContent('On Device without a name · vm-1a2b3c4d');
    act(() => putSession(t.store, sessionRow(t, { state: 'working', vm_id: null }) as never, [], 0));
    // a session never loses its VM either (`staleSession`, ADR-048): a row without one is older than the stored one
    expect(screen.getByTestId('task.placement')).toHaveAttribute('data-vm', 'vm-1a2b3c4d');
    const placed = '0190f000-0000-7000-8000-0000000000a3';
    act(() => {
      putSession(t.store, sessionRow(t, { session_id: placed, state: 'requested' }) as never, [], 0);
      putTasks(t.store, [{ ...row, main_session_id: placed } as TaskRow]);
    });
    // a new main session has its device before its VM
    expect(screen.getByTestId('task.placement')).toHaveAttribute('data-vm', '');
    // a session never loses its device (`staleSession`, ADR-2431): only a new main session waits without one
    const next = '0190f000-0000-7000-8000-0000000000a2';
    act(() => {
      putSession(t.store, sessionRow(t, { session_id: next, state: 'requested', device_id: null }) as never, [], 0);
      putTasks(t.store, [{ ...row, main_session_id: next } as TaskRow]);
    });
    expect(screen.queryByTestId('task.placement')).toBeNull();
  });

  it('offers Retry only to users who may write in the workgroup', async () => {
    const t = await taskWorld();
    const row = taskRow(t, { state: 'failed', state_reason: 'oom' });
    putTasks(t.store, [row as TaskRow]);
    putSession(t.store, sessionRow(t, { state: 'failed', state_reason: 'oom' }) as never, [], 0);
    t.store.update('me', (me) => ({ ...me, userId: 'reader' }));
    mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${row.task_id}?tab=chat`);
    expect(screen.getByTestId('countdown.failed')).toBeInTheDocument();
    expect(screen.queryByTestId('countdown.retry')).toBeNull();
  });

  it('shows the catalog error of a task that cannot be loaded', async () => {
    const t = await taskWorld();
    mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/x`);
    expect(await screen.findByTestId('task.error')).toHaveTextContent('Not available');
  });

  it('tells how the main session took over the context after a resume (KOR-33)', async () => {
    const t = await taskWorld();
    const row = taskRow(t);
    putTasks(t.store, [row as TaskRow]);
    const path = `/o/${t.org}/t/${row.task_id}?tab=chat`;
    const route = [{ path: '/o/:org/t/:task', element: <TaskScreen /> }];
    // an older hub sends neither field: nothing is shown
    putSession(t.store, sessionRow(t, { state: 'working' }) as never, [], 0);
    mount(t, route, path);
    expect(screen.queryByTestId('task.context.fallback')).toBeNull();
    expect(screen.queryByTestId('task.context.restored')).toBeNull();
    act(() => putSession(t.store, sessionRow(t, { state: 'working', context_restore: 'restored' }) as never, [], 0));
    expect(screen.getByTestId('task.context.restored')).toHaveTextContent(
      'Continued with the full context of the original session',
    );
    expect(screen.getByTestId('task.context.restored')).toHaveAttribute('data-workspace', 'full');
    // the conversation is complete, the workspace only partly or not at all (review 1 decision 5)
    for (const [reason, text] of [
      ['workspace_partial', 'Continued with the full conversation; the workspace was only partly restored.'],
      ['workspace_omitted', 'Continued with the full conversation; the workspace was too large and was not restored.'],
      [
        'workspace_from_git',
        'Continued with the full conversation; git held all of the work – the session checks out its branches again, if it had any.',
      ],
      [
        'workspace_unsaved',
        'Continued with the full conversation; the code comes back from git, but changes that were not committed and pushed are lost.',
      ],
    ] as const) {
      act(() =>
        putSession(
          t.store,
          sessionRow(t, { state: 'working', context_restore: 'restored', context_reason: reason }) as never,
          [],
          0,
        ),
      );
      expect(screen.getByTestId('task.context.restored')).toHaveTextContent(text);
      expect(screen.getByTestId('task.context.restored')).toHaveAttribute(
        'data-workspace',
        reason.replace('workspace_', ''),
      );
    }
    // the session's VM was switched to the new version while it was paused, with all its files (ADR-093)
    act(() =>
      putSession(
        t.store,
        sessionRow(t, { state: 'working', context_restore: 'restored', context_reason: 'golden_switch' }) as never,
        [],
        0,
      ),
    );
    expect(screen.getByTestId('task.context.restored')).toHaveTextContent(
      'Continued on the new version of the workgroup VM – files carried over.',
    );
    expect(screen.getByTestId('task.context.restored')).toHaveAttribute('data-workspace', 'golden_switch');
    expect(screen.getByTestId('task.context.restored')).toHaveClass('text-gray-600');
    act(() =>
      putSession(
        t.store,
        sessionRow(t, { state: 'working', context_restore: 'fallback', context_reason: 'context_missing' }) as never,
        [],
        0,
      ),
    );
    const notice = screen.getByTestId('task.context.fallback');
    expect(notice).toHaveAttribute('role', 'status');
    expect(notice).toHaveAttribute('data-reason', 'context_missing');
    expect(notice).toHaveTextContent(
      'This task was continued by a new AI because no saved context existed for the earlier session.',
    );
    expect(screen.queryByTestId('task.context.restored')).toBeNull();
    act(() =>
      putSession(
        t.store,
        sessionRow(t, { state: 'working', context_restore: 'fallback', context_reason: 'later_code' }) as never,
        [],
        0,
      ),
    );
    expect(screen.getByTestId('task.context.fallback')).toHaveAttribute('data-reason', 'unknown');
  });

  it('tells that the main session is interrupted by a device failure, then continued elsewhere (KOR-58)', async () => {
    const t = await taskWorld();
    const placement = { device_id: '0190f000-0000-7000-8000-0000000000d1', vm_id: null };
    const row = taskRow(t, {
      state: 'scheduling',
      state_reason: 'device_failed',
      placement,
    }) as TaskRow;
    putTasks(t.store, [row]);
    const put = `PUT /v1/tasks/${row.task_id}/placement`;
    // an older hub sends neither field: nothing is shown
    putSession(t.store, sessionRow(t, { state: 'working' }) as never, [], 0);
    mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${row.task_id}?tab=chat`);
    expect(screen.queryByTestId('task.device-failure.interrupted')).toBeNull();
    expect(screen.queryByTestId('task.device-failure.failover')).toBeNull();
    const since = '2026-11-21T12:05:00.000Z';
    act(() => putSession(t.store, sessionRow(t, { state: 'working', interrupted_at: since }) as never, [], 0));
    const notice = screen.getByTestId('task.device-failure.interrupted');
    expect(notice).toHaveAttribute('role', 'status');
    expect(notice).toHaveTextContent('Interrupted – the device has been unreachable since');
    expect(notice).toHaveTextContent('continues once the device is back or another suitable device');
    // no task is tied to a chosen device (rule E-78): the box offers no action and nothing is sent
    expect(within(notice).queryByTestId('countdown.choose-automatic')).toBeNull();
    expect(t.client.of(put)).toHaveLength(0);
    // the hub moved the task: the successor continues the lost session
    act(() =>
      putSession(
        t.store,
        sessionRow(t, {
          session_id: '0190f000-0000-7000-8000-0000000000a2',
          state: 'working',
          failover_of: '0190f000-0000-7000-8000-0000000000a1',
        }) as never,
        [],
        0,
      ),
    );
    act(() =>
      putTasks(t.store, [
        {
          ...row,
          state: 'working',
          state_reason: null,
          placement: null,
          main_session_id: '0190f000-0000-7000-8000-0000000000a2',
          last_activity_at: '2026-11-21T12:10:00.000Z',
        },
      ]),
    );
    expect(screen.queryByTestId('task.device-failure.interrupted')).toBeNull();
    expect(screen.getByTestId('task.device-failure.failover')).toHaveTextContent(
      'Continued after a device failure or a runner below the minimum version (from the last saved checkpoint)',
    );
    expect(screen.queryByTestId('task.move')).toBeNull();
  });

  it('notes a move off a device that had no room, and a cut turn repeated there (ADR-631 section 9)', async () => {
    const t = await taskWorld();
    const released = '0190f000-0000-7000-8000-0000000000a1';
    const next = '0190f000-0000-7000-8000-0000000000a2';
    const later = '0190f000-0000-7000-8000-0000000000a3';
    const older = '0190f000-0000-7000-8000-0000000000a0';
    const row = taskRow(t, { state: 'idle', main_session_id: released }) as TaskRow;
    putTasks(t.store, [row]);
    const audit = `GET /v1/orgs/${t.org}/audit`;
    // a move of a session that is neither the current main session nor the one before it is not shown
    let rows: unknown[] = [moveRow(1, {}, MOVE_ACTION, older)];
    t.client.on(audit, () => ({ rows, next_before: null }));
    putSession(t.store, sessionRow(t, { session_id: released, state: 'idle', device_id: FROM }) as never, [], 0);
    mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${row.task_id}?tab=chat`);
    await waitFor(() => expect(t.client.of(audit).some((call) => call.target.includes('task.moved'))).toBe(true));
    expect(screen.queryByTestId('task.move')).toBeNull();
    // right after the end of the released session, without a next session (the row names the released session and
    // the stored target)
    rows = [moveRow(2, {}, MOVE_ACTION, released)];
    const ended = { session_id: released, state: 'stopped', state_reason: 'device_short', device_id: FROM };
    act(() => putSession(t.store, sessionRow(t, ended) as never, [], 0));
    const note = await screen.findByTestId('task.move');
    expect(note).toHaveTextContent(/^Moved to Device without a name because Device without a name had no room$/);
    expect(note).toHaveAttribute('data-from', FROM);
    expect(note).toHaveAttribute('data-to', TO);
    expect(note).toHaveAttribute('data-reason', 'device_short');
    expect(note).toHaveAttribute('data-cut', 'false');
    // the next main session on the target keeps the note (the session before it is the released one)
    const placed = {
      session_id: next,
      state: 'prompt_delivering',
      device_id: TO,
      created_at: '2026-11-21T12:10:00.000Z',
    };
    act(() => putSession(t.store, sessionRow(t, placed) as never, [], 0));
    act(() => putTasks(t.store, [{ ...row, state: 'working', main_session_id: next }]));
    await waitFor(() => expect(screen.getByTestId('task.move')).toHaveAttribute('data-to', TO));
    // a cut turn repeated on the target: the move, not a device failure
    rows = [moveRow(3, { cut: true }, MOVE_ACTION, released)];
    const repeating = { ...placed, state: 'working', failover_of: released, cut: true };
    act(() => putSession(t.store, sessionRow(t, repeating) as never, [], 0));
    await waitFor(() => expect(screen.getByTestId('task.move')).toHaveAttribute('data-cut', 'true'));
    expect(screen.getByTestId('task.move')).toHaveTextContent('the turn that waited for a work VM is repeated there');
    expect(screen.queryByTestId('task.device-failure.failover')).toBeNull();
    // a reconnect reloads the note without a state change (live reload)
    const moved = () => t.client.of(audit).filter((call) => call.target.includes('task.moved')).length;
    const before = moved();
    rows = [moveRow(4, { from_device: TO, to_device: FROM }, MOVE_ACTION, released)];
    act(() => {
      applyFrame(t.store, 'hello', { heads: {}, hub_time: '2026-12-04T17:00:00Z' }, 0, frameHandlers());
    });
    await waitFor(() => expect(screen.getByTestId('task.move')).toHaveAttribute('data-from', TO));
    expect(moved()).toBeGreaterThan(before);
    expect(screen.getByTestId('task.move')).toHaveAttribute('data-to', FROM);
    expect(screen.getByTestId('task.move')).toHaveAttribute('data-cut', 'false');
    // a later main session (a follow-up after the next one ended): the move is no longer shown
    const after = { session_id: later, state: 'working', device_id: FROM, created_at: '2026-11-21T13:00:00.000Z' };
    act(() => putSession(t.store, sessionRow(t, after) as never, [], 0));
    act(() => putTasks(t.store, [{ ...row, state: 'working', main_session_id: later }]));
    await waitFor(() => expect(screen.queryByTestId('task.move')).toBeNull());
  });

  it('drops the move note when the follow-up after an end without a next session went back to the source', async () => {
    const t = await taskWorld();
    const released = '0190f000-0000-7000-8000-0000000000a1';
    const followUp = '0190f000-0000-7000-8000-0000000000a2';
    const row = taskRow(t, { state: 'idle', main_session_id: released }) as TaskRow;
    putTasks(t.store, [row]);
    // the end created no next session: the row names the released session and the stored target
    t.client.on(`GET /v1/orgs/${t.org}/audit`, () => ({
      rows: [moveRow(1, {}, MOVE_ACTION, released)],
      next_before: null,
    }));
    const ended = { session_id: released, state: 'stopped', state_reason: 'device_short', device_id: FROM };
    putSession(t.store, sessionRow(t, ended) as never, [], 0);
    mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${row.task_id}?tab=chat`);
    expect(await screen.findByTestId('task.move')).toHaveAttribute('data-to', TO);
    // the next follow-up: the scheduler placed it back on the source device, so it did not move
    const back = { session_id: followUp, state: 'working', device_id: FROM, created_at: '2026-11-21T13:00:00.000Z' };
    act(() => putSession(t.store, sessionRow(t, back) as never, [], 0));
    act(() => putTasks(t.store, [{ ...row, state: 'working', main_session_id: followUp }]));
    await waitFor(() => expect(screen.queryByTestId('task.move')).toBeNull());
    // the same follow-up on the target shows it again
    act(() => putSession(t.store, sessionRow(t, { ...back, state: 'idle', device_id: TO }) as never, [], 0));
    await waitFor(() => expect(screen.getByTestId('task.move')).toHaveAttribute('data-from', FROM));
  });

  it('notes a repeated cut turn without device names when the audit cannot be read (ADR-631)', async () => {
    const t = await taskWorld();
    const row = taskRow(t, { state: 'working' }) as TaskRow;
    putTasks(t.store, [row]);
    const audit = `GET /v1/orgs/${t.org}/audit`;
    t.client.on(audit, () => {
      throw new HubError('unavailable', 503);
    });
    const lost = '0190f000-0000-7000-8000-0000000000b1';
    putSession(t.store, sessionRow(t, { state: 'working', failover_of: lost, cut: true }) as never, [], 0);
    mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${row.task_id}?tab=chat`, 'de');
    const note = screen.getByTestId('task.move');
    expect(note).toHaveAttribute('data-of', lost);
    expect(note).toHaveAttribute('data-cut', 'true');
    expect(note).toHaveTextContent('Auf ein Gerät mit Platz verschoben, weil das vorige Gerät keinen Platz hatte');
    expect(screen.queryByTestId('task.device-failure.failover')).toBeNull();
    // an older hub sends no cut: a device failure as before, no move
    act(() => putSession(t.store, sessionRow(t, { state: 'working', failover_of: lost }) as never, [], 0));
    expect(screen.queryByTestId('task.move')).toBeNull();
    expect(screen.getByTestId('task.device-failure.failover')).toHaveTextContent(
      'Nach einem Geräteausfall oder einem Runner unter der Mindestversion fortgesetzt',
    );
  });

  it('notes a start ended on a device without the chosen model, not a device failure (ADR-641)', async () => {
    const t = await taskWorld();
    const row = taskRow(t, { state: 'starting' }) as TaskRow;
    putTasks(t.store, [row]);
    const ended = '0190f000-0000-7000-8000-0000000000c1';
    putSession(
      t.store,
      sessionRow(t, { state: 'requested', failover_of: ended, model_outdated: true }) as never,
      [],
      0,
    );
    mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${row.task_id}?tab=chat`, 'en');
    const note = screen.getByTestId('task.model-outdated');
    expect(note).toHaveAttribute('data-from', ended);
    expect(note).toHaveTextContent('Continued on a device that runs the chosen model');
    expect(screen.queryByTestId('task.device-failure.failover')).toBeNull();
    expect(screen.queryByTestId('task.move')).toBeNull();
    // only the value true counts: anything else, also from older hubs, is a device failure as before
    act(() =>
      putSession(
        t.store,
        sessionRow(t, { state: 'requested', failover_of: ended, model_outdated: 'yes' }) as never,
        [],
        0,
      ),
    );
    expect(screen.queryByTestId('task.model-outdated')).toBeNull();
    expect(screen.getByTestId('task.device-failure.failover')).toHaveTextContent('Continued after a device failure');
  });

  it('notes a session continued on an updated device after a release instead of a device failure', async () => {
    const t = await taskWorld();
    const row = taskRow(t, { state: 'starting' }) as TaskRow;
    putTasks(t.store, [row]);
    const ended = '0190f000-0000-7000-8000-0000000000c2';
    putSession(
      t.store,
      sessionRow(t, { state: 'requested', failover_of: ended, runner_not_updated: true }) as never,
      [],
      0,
    );
    mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${row.task_id}?tab=chat`, 'en');
    const note = screen.getByTestId('task.runner-not-updated');
    expect(note).toHaveAttribute('data-from', ended);
    expect(note).toHaveTextContent('Continued after a release on an updated device');
    expect(screen.queryByTestId('task.device-failure.failover')).toBeNull();
  });

  it('notes a cut turn repeated on the same device without a move (ADR-631 section 6 step 4)', async () => {
    const t = await taskWorld();
    const cutOne = '0190f000-0000-7000-8000-0000000000b1';
    const repeat = '0190f000-0000-7000-8000-0000000000b2';
    const row = taskRow(t, { state: 'working', main_session_id: repeat }) as TaskRow;
    putTasks(t.store, [row]);
    // the hub writes no task.moved for the source device
    t.client.on(`GET /v1/orgs/${t.org}/audit`, () => ({ rows: [], next_before: null }));
    const ended = { session_id: cutOne, state: 'stopped', state_reason: 'device_short', device_id: FROM };
    putSession(t.store, sessionRow(t, ended) as never, [], 0);
    const again = {
      session_id: repeat,
      state: 'working',
      device_id: FROM,
      failover_of: cutOne,
      cut: true,
      created_at: '2026-11-21T12:10:00.000Z',
    };
    putSession(t.store, sessionRow(t, again) as never, [], 0);
    mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${row.task_id}?tab=chat`);
    const note = screen.getByTestId('task.cut-here');
    expect(note).toHaveAttribute('data-of', cutOne);
    expect(note).toHaveTextContent(
      'The turn that waited for a work VM was ended to move the task to a device with room – it is repeated on this device',
    );
    expect(screen.queryByTestId('task.move')).toBeNull();
    expect(screen.queryByTestId('task.device-failure.failover')).toBeNull();
    // on another device the repeat is a move again
    act(() => putSession(t.store, sessionRow(t, { ...again, device_id: TO }) as never, [], 0));
    expect(screen.queryByTestId('task.cut-here')).toBeNull();
    expect(screen.getByTestId('task.move')).toHaveTextContent('Moved to a device with room');
  });

  it('shows the move in German', async () => {
    const t = await taskWorld();
    const row = taskRow(t, { state: 'working' }) as TaskRow;
    putTasks(t.store, [row]);
    const main = row.main_session_id!;
    t.client.on(`GET /v1/orgs/${t.org}/audit`, () => ({
      rows: [moveRow(1, { cut: true }, MOVE_ACTION, main)],
      next_before: null,
    }));
    putSession(t.store, sessionRow(t, { state: 'working' }) as never, [], 0);
    mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${row.task_id}?tab=chat`, 'de');
    expect(await screen.findByTestId('task.move')).toHaveTextContent(
      'Auf Gerät ohne Namen verschoben, weil Gerät ohne Namen keinen Platz hatte – der Arbeitsschritt',
    );
  });

  it('tells that the platform started the session again by itself (HOT-51)', async () => {
    const t = await taskWorld();
    const row = taskRow(t, { state: 'scheduling', state_reason: 'recovering' }) as TaskRow;
    putTasks(t.store, [row]);
    const failed = '0190f000-0000-7000-8000-0000000000b1';
    const recovered = { recovery_of: failed, recovery_cause: 'agent_start_failed', recovery_attempt: 2 };
    // the attempt repeats an interrupted instruction (failover_of): the recovery note is the one shown
    putSession(t.store, sessionRow(t, { state: 'requested', failover_of: failed, ...recovered }) as never, [], 0);
    mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${row.task_id}?tab=chat`);
    const note = screen.getByTestId('task.recovery');
    expect(note).toHaveAttribute('data-from', failed);
    expect(note).toHaveTextContent('The platform started this session again by itself after the previous one failed');
    expect(note).toHaveTextContent('automatic attempt 2');
    expect(screen.queryByTestId('task.device-failure.failover')).toBeNull();
  });

  it('tells when a waiting automatic attempt continues by itself (ADR-371)', async () => {
    const t = await taskWorld();
    const row = taskRow(t, { state: 'scheduling', state_reason: 'recovering' }) as TaskRow;
    putTasks(t.store, [row]);
    const recovered = {
      recovery_of: '0190f000-0000-7000-8000-0000000000b1',
      recovery_cause: 'stalled',
      recovery_attempt: 1,
      recovery_not_before: new Date(Date.now() + 10 * 60_000).toISOString(),
    };
    putSession(t.store, sessionRow(t, { state: 'requested', ...recovered }) as never, [], 0);
    mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${row.task_id}?tab=chat`);
    const note = screen.getByTestId('task.recovery');
    expect(note).toHaveTextContent('The previous session failed (Session stalled); the platform continues the task by');
    expect(note).toHaveTextContent('itself at');
    expect(note).toHaveTextContent('automatic attempt 1');
    expect(note).not.toHaveTextContent('The platform started this session again');
  });

  it('never shows a time that has passed: a waiting attempt continues as soon as a device has room (ADR-371)', async () => {
    const t = await taskWorld();
    const row = taskRow(t, { state: 'scheduling', state_reason: 'recovering' }) as TaskRow;
    putTasks(t.store, [row]);
    const recovered = {
      recovery_of: '0190f000-0000-7000-8000-0000000000b1',
      recovery_cause: 'stalled',
      recovery_attempt: 2,
      recovery_not_before: new Date(Date.now() - 60_000).toISOString(),
    };
    putSession(t.store, sessionRow(t, { state: 'requested', ...recovered }) as never, [], 0);
    mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${row.task_id}?tab=chat`);
    const note = screen.getByTestId('task.recovery');
    expect(note).toHaveTextContent('continues the task by itself as soon as a device has room – automatic attempt 2');
    expect(note).not.toHaveTextContent('itself at');
  });

  it('shows the automatic attempt in German', async () => {
    const t = await taskWorld();
    const row = taskRow(t, { state: 'scheduling', state_reason: 'recovering' }) as TaskRow;
    putTasks(t.store, [row]);
    const recovered = {
      recovery_of: '0190f000-0000-7000-8000-0000000000b1',
      recovery_cause: 'stalled',
      recovery_attempt: 1,
    };
    putSession(t.store, sessionRow(t, { state: 'requested', ...recovered }) as never, [], 0);
    mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${row.task_id}?tab=chat`, 'de');
    expect(screen.getByTestId('task.recovery')).toHaveTextContent(
      'Die Plattform hat diese Session selbst neu gestartet, nachdem die vorige gescheitert war (Session hing fest)',
    );
  });

  it('shows the device failure in German', async () => {
    const t = await taskWorld();
    const row = taskRow(t, { state: 'scheduling', state_reason: 'device_failed' }) as TaskRow;
    putTasks(t.store, [row]);
    putSession(
      t.store,
      sessionRow(t, { state: 'working', interrupted_at: '2026-11-21T12:05:00.000Z' }) as never,
      [],
      0,
    );
    mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${row.task_id}?tab=chat`, 'de');
    expect(screen.getByTestId('task.device-failure.interrupted')).toHaveTextContent(
      'Unterbrochen – das Gerät ist seit',
    );
    // not pinned: the task moves by itself, nothing to choose
    expect(screen.queryByTestId('countdown.choose-automatic')).toBeNull();
  });

  it('shows the resume notice in German and nothing for a task without a main session', async () => {
    const t = await taskWorld();
    const row = taskRow(t);
    putTasks(t.store, [row as TaskRow]);
    putSession(
      t.store,
      sessionRow(t, { state: 'working', context_restore: 'fallback', context_reason: 'restore_failed' }) as never,
      [],
      0,
    );
    mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${row.task_id}?tab=chat`, 'de');
    expect(screen.getByTestId('task.context.fallback')).toHaveTextContent(
      'Diese Aufgabe wurde mit einer neuen KI fortgesetzt, weil der gespeicherte Stand nicht wiederhergestellt werden konnte oder ein Start daraus scheiterte; sie arbeitet ohne ihn weiter, mit dem Branch der Aufgabe und ihrem Verlauf.',
    );
    for (const [reason, text] of [
      [
        'workspace_partial',
        'Fortgesetzt mit dem vollständigen Gesprächsverlauf; der Arbeitsstand wurde nur teilweise wiederhergestellt.',
      ],
      [
        'workspace_omitted',
        'Fortgesetzt mit dem vollständigen Gesprächsverlauf; der Arbeitsstand war zu gross und wurde nicht wiederhergestellt.',
      ],
      [
        'workspace_from_git',
        'Fortgesetzt mit dem vollständigen Gesprächsverlauf; Git hielt die ganze Arbeit – die Session checkt ihre Branches wieder aus, falls sie welche hatte.',
      ],
      [
        'workspace_unsaved',
        'Fortgesetzt mit dem vollständigen Gesprächsverlauf; der Code kommt aus Git zurück, aber nicht committete und gepushte Änderungen sind verloren.',
      ],
    ] as const) {
      act(() =>
        putSession(
          t.store,
          sessionRow(t, { state: 'working', context_restore: 'restored', context_reason: reason }) as never,
          [],
          0,
        ),
      );
      expect(screen.getByTestId('task.context.restored')).toHaveTextContent(text);
    }
    act(() => putTasks(t.store, [{ ...(row as TaskRow), main_session_id: null }]));
    expect(screen.queryByTestId('task.context.fallback')).toBeNull();
    expect(screen.queryByTestId('task.context.restored')).toBeNull();
  });

  it('shows a prompt that is not text as an empty bubble', async () => {
    const t = await taskWorld();
    const row = taskRow(t);
    putTasks(t.store, [row as TaskRow]);
    putEvents(t.store, t.wg, [
      {
        org: t.org,
        scopeId: t.wg,
        scopeSeq: 1,
        receivedAt: null,
        event: {},
        status: 'verified',
        code: null,
        header: { kind: 'prompt', task: row.task_id, id: 'p' },
        body: { text: 3 },
      },
    ]);
    mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${row.task_id}?tab=chat`);
    expect(screen.getByTestId('task.screen')).toBeInTheDocument();
    expect(screen.getByTestId('chat.prompt.text')).toHaveTextContent('');
  });
});
