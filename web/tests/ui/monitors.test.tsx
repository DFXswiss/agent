// The web views of monitors (ADR-940 P4): the monitor block of the task page (left out for a task without a monitor,
// the hub's values, pause and resume for writers, the failures), the chip of a monitor's task in the task list, and the
// page "Monitors" with the hub's figures and its first rows, and the full list with its search, order, filter by state
// and the line of a cut list. Every value shown is the hub's answer.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { useState } from 'react';
import { describe, expect, it } from 'vitest';
import { type Monitor, MONITOR_STATES, rowMonitorState } from '../../src/core/monitors/monitors';
import { HubError } from '../../src/core/net/signedFetch';
import { putEvents } from '../../src/core/store/slices/events';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import {
  MonitorRow,
  MonitorsAllScreen,
  MonitorsScreen,
  selectTasks,
} from '../../src/ui/screens/monitors/MonitorsScreen';
import { routes } from '../../src/ui/screens/monitors/routes';
import { TaskItem } from '../../src/ui/screens/tasks/TaskItem';
import { TaskMonitor } from '../../src/ui/task-tabs/details/TaskMonitor';
import { monitor } from '../core/monitors/fixture';
import { taskRow, taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount, TASK, verified } from './chat-world';

const OTHER = '0190f000-0000-7000-8000-000000000002';
const GONE = '0190f000-0000-7000-8000-000000000003';
const FAR = '0190f000-0000-7000-8000-000000000004';
const PATH = `GET /v1/tasks/${TASK}/monitor`;
const PUT = `PUT /v1/tasks/${TASK}/monitor`;

describe('the monitor block of the task page', () => {
  async function block(options: { writer?: boolean; locale?: 'en' | 'de'; answer?: () => unknown } = {}) {
    const t = await taskWorld();
    if (options.answer !== undefined) t.client.on(PATH, options.answer);
    const row = taskRow(t) as TaskRow;
    putTasks(t.store, [row]);
    const element = <TaskMonitor row={row} writer={options.writer ?? true} />;
    mount(
      t,
      [
        { path: '/o/:org/t/:task', element },
        { path: '/monitors', element: <p data-testid="at-monitors">monitors</p> },
      ],
      `/o/${t.org}/t/${TASK}`,
      options.locale ?? 'en',
    );
    return t;
  }

  it('is left out for a task that never had the mode monitor (404 not_found)', async () => {
    const t = await block();
    expect(screen.getByTestId('task.monitor.loading')).toHaveTextContent('Loading the monitor');
    await waitFor(() => expect(screen.queryByTestId('task.monitor')).toBeNull());
    expect(t.client.of(PATH)).toHaveLength(1);
  });

  it("shows the hub's values and pauses and resumes the monitor for a writer", async () => {
    const t = await block({ answer: () => ({ monitor: monitor() }) });
    const section = await screen.findByTestId('task.monitor.values');
    expect(screen.getByTestId('task.monitor')).toHaveAttribute('data-status', 'ready');
    expect(screen.getByTestId('task.monitor.state')).toHaveTextContent('Running');
    expect(screen.getByTestId('task.monitor.state')).toHaveAttribute('data-tone', 'good');
    expect(screen.queryByTestId('task.monitor.state.reason')).toBeNull();
    expect(within(section).getByTestId('task.monitor.interval')).toHaveTextContent('every 3 min');
    expect(within(section).getByTestId('task.monitor.check')).toHaveTextContent('version 2');
    expect(within(section).getByTestId('task.monitor.last-run.state')).toHaveTextContent('ok');
    expect(within(section).getByTestId('task.monitor.last-run.time')).toHaveAttribute('data-variant', 'relative');
    expect(within(section).getByTestId('task.monitor.last-hit.time')).toHaveTextContent('never');
    expect(within(section).getByTestId('task.monitor.open-hits')).toHaveTextContent('1');
    expect(within(section).getByTestId('task.monitor.wakes')).toHaveTextContent('1 of at most 6');
    expect(within(section).getByTestId('task.monitor.cost')).toHaveTextContent('$1.25 of at most $10.00');
    // pause: the hub's answer replaces what the block shows
    t.client.on(PUT, (body) => ({
      monitor: (body as { paused: boolean }).paused ? monitor({ state: 'paused', reason: 'person' }) : monitor(),
    }));
    fireEvent.click(screen.getByTestId('task.monitor.actions.primary'));
    await waitFor(() => expect(screen.getByTestId('task.monitor.state')).toHaveTextContent('Paused'));
    expect(screen.getByTestId('task.monitor.state.reason')).toHaveTextContent('paused by a person');
    expect(screen.getByTestId('task.monitor.actions.primary')).toHaveTextContent('Resume');
    fireEvent.click(screen.getByTestId('task.monitor.actions.primary'));
    await waitFor(() => expect(screen.getByTestId('task.monitor.state')).toHaveTextContent('Running'));
    expect(t.client.of(PUT).map((call) => call.body)).toEqual([{ paused: true }, { paused: false }]);
    fireEvent.click(screen.getByTestId('task.monitor.all'));
    expect(await screen.findByTestId('at-monitors')).toBeInTheDocument();
  });

  it('names a refusal of the change: the missing right or the reason', async () => {
    const t = await block({
      answer: () => ({ monitor: monitor({ state: 'degraded', reason: 'error' }) }),
      locale: 'de',
    });
    await screen.findByTestId('task.monitor.values');
    expect(screen.getByTestId('task.monitor.state')).toHaveTextContent('Gestört');
    expect(screen.getByTestId('task.monitor.state.reason')).toHaveTextContent('die Prüfung ist fehlgeschlagen');
    expect(screen.getByTestId('task.monitor.actions.primary')).toHaveTextContent('Pausieren');
    t.client.on(PUT, () => Promise.reject(new HubError('forbidden', 403)));
    fireEvent.click(screen.getByTestId('task.monitor.actions.primary'));
    expect(await screen.findByTestId('task.monitor.change-error')).toHaveTextContent('nicht das Recht');
    t.client.on(PUT, () => Promise.reject(new HubError('conflict', 409)));
    fireEvent.click(screen.getByTestId('task.monitor.actions.primary'));
    await waitFor(() =>
      expect(screen.getByTestId('task.monitor.change-error')).toHaveAttribute('data-code', 'conflict'),
    );
    expect(screen.getByTestId('task.monitor.change-error')).toHaveTextContent('Das hat nicht geklappt');
  });

  it('offers no action to a reader or for a monitor whose mode is off, and shows what the hub has not yet', async () => {
    await block({
      writer: false,
      answer: () => ({ monitor: monitor({ check_version: null, last_run: null, last_started_at: null }) }),
    });
    await screen.findByTestId('task.monitor.values');
    expect(screen.queryByTestId('task.monitor.actions')).toBeNull();
    expect(screen.getByTestId('task.monitor.check')).toHaveTextContent('not published yet');
    expect(screen.getByTestId('task.monitor.last-run.time')).toHaveTextContent('never');
    expect(screen.queryByTestId('task.monitor.last-run.state')).toBeNull();
  });

  it('offers no action for a monitor whose mode is off', async () => {
    await block({ answer: () => ({ monitor: monitor({ state: 'off' }) }) });
    await screen.findByTestId('task.monitor.values');
    expect(screen.getByTestId('task.monitor.state')).toHaveTextContent('Off');
    expect(screen.queryByTestId('task.monitor.actions')).toBeNull();
  });

  it('shows a failed read with "Try again", and reads again', async () => {
    let fail = true;
    const t = await block({
      answer: () => (fail ? Promise.reject(new HubError('unavailable', 503)) : { monitor: monitor() }),
    });
    expect(await screen.findByTestId('task.monitor.error')).toHaveAttribute('data-code', 'unavailable');
    fail = false;
    fireEvent.click(screen.getByTestId('task.monitor.reload'));
    await screen.findByTestId('task.monitor.values');
    expect(t.client.of(PATH)).toHaveLength(2);
  });

  it("reads the monitor again when the task row names another monitor_state, and shows the hub's new state", async () => {
    const t = await taskWorld();
    let answer = monitor();
    t.client.on(PATH, () => ({ monitor: answer }));
    const running = taskRow(t, { monitor_state: 'running' }) as TaskRow;
    // the task frame of a cap pause: the same state_at, another monitor_state
    const capped = { ...running, monitor_state: 'paused' } as TaskRow;
    function Frames() {
      const [row, setRow] = useState(running);
      return (
        <>
          <button type="button" data-testid="frame" onClick={() => setRow(capped)} />
          <TaskMonitor row={row} writer />
        </>
      );
    }
    mount(t, [{ path: '/', element: <Frames /> }], '/');
    await waitFor(() => expect(screen.getByTestId('task.monitor.state')).toHaveTextContent('Running'));
    expect(screen.getByTestId('task.monitor.actions.primary')).toHaveTextContent('Pause');
    answer = monitor({ state: 'paused', reason: 'wake_cap' });
    fireEvent.click(screen.getByTestId('frame'));
    await waitFor(() => expect(screen.getByTestId('task.monitor.state')).toHaveTextContent('Paused'));
    expect(screen.getByTestId('task.monitor.state.reason')).toHaveTextContent('too many wake-ups within one hour');
    expect(screen.getByTestId('task.monitor.actions.primary')).toHaveTextContent('Resume');
    expect(t.client.of(PATH)).toHaveLength(2);
  });

  it("reads the next task's monitor when the page shows another task, and drops an answer that came too late", async () => {
    const t = await taskWorld();
    let release: (value: unknown) => void = () => undefined;
    t.client.on(PATH, () => ({ monitor: monitor() }));
    t.client.on(
      `GET /v1/tasks/${OTHER}/monitor`,
      () =>
        new Promise((resolve) => {
          release = resolve;
        }),
    );
    const rows = [taskRow(t) as TaskRow, taskRow(t, { task_id: OTHER }) as TaskRow];
    function Switch() {
      const [index, setIndex] = useState(0);
      return (
        <>
          <button type="button" data-testid="next" onClick={() => setIndex(index + 1)} />
          {index < 2 && <TaskMonitor row={rows[index]!} writer />}
        </>
      );
    }
    mount(t, [{ path: '/', element: <Switch /> }], '/');
    await screen.findByTestId('task.monitor.values');
    fireEvent.click(screen.getByTestId('next'));
    expect(screen.getByTestId('task.monitor')).toHaveAttribute('data-status', 'loading');
    fireEvent.click(screen.getByTestId('next'));
    await act(async () => release({ monitor: monitor({ task_id: OTHER }) }));
    expect(screen.queryByTestId('task.monitor')).toBeNull();
  });
});

/** The hub's answer of `GET /v1/monitors`: the listed monitors and the hub's figures (by default those of the list). */
function listed(monitors: readonly Monitor[], figures: Record<string, unknown> = {}) {
  const by_state = Object.fromEntries(
    MONITOR_STATES.map((state) => [state, monitors.filter((item) => item.state === state).length]),
  );
  return { monitors, total: monitors.length, by_state, truncated: false, ...figures };
}

describe('the chip of a monitor in the task list', () => {
  async function row(fields: Record<string, unknown>, locale: 'en' | 'de' = 'en') {
    const t = await taskWorld();
    const element = (
      <TaskItem
        item={{
          org: t.org,
          row: taskRow(t, fields) as TaskRow,
          title: { status: 'verified', text: 'Watch payouts' },
          owner: 'Ada',
          workgroup: null,
          now: Date.parse('2026-11-21T12:00:00.000Z'),
          attention: undefined,
        }}
      />
    );
    mount(t, [{ path: '/', element }], '/', locale);
    await waitFor(() => expect(screen.getByTestId('tasks.row.title')).toBeVisible());
  }

  it("shows the state word of the hub's monitor_state with its tone", async () => {
    await row({ monitor_state: 'stale' });
    const chip = screen.getByTestId('tasks.row.monitor.state');
    expect(chip).toHaveTextContent('Monitor: Silent');
    expect(chip).toHaveAttribute('data-tone', 'warn');
    expect(chip).toHaveAttribute('data-state', 'stale');
  });

  it('speaks the language of the page', async () => {
    await row({ monitor_state: 'degraded' }, 'de');
    expect(screen.getByTestId('tasks.row.monitor.state')).toHaveTextContent('Monitor: Gestört');
  });

  it('is left out for a task without a monitor, from an older hub and for a value off the contract', async () => {
    await row({});
    expect(screen.queryByTestId('tasks.row.monitor')).toBeNull();
    expect(rowMonitorState({ monitor_state: 'lost' })).toBeNull();
    expect(rowMonitorState({ monitor_state: 'off' })).toBe('off');
  });
});

describe('the page "Monitors"', () => {
  const many = (count: number) =>
    Array.from({ length: count }, (_, index) =>
      monitor({ task_id: `0190f000-0000-7000-8000-${String(index + 100).padStart(12, '0')}` }),
    );

  async function page(path: string, answer: () => unknown, setup: (t: TaskWorld) => void = () => undefined) {
    const t = await taskWorld();
    t.client.on('GET /v1/monitors', answer);
    setup(t);
    const router = mount(
      t,
      [
        { path: '/monitors', element: <MonitorsScreen /> },
        { path: '/monitors/all', element: <MonitorsAllScreen /> },
        { path: '/o/:org/t/:task', element: <p data-testid="at-task">task</p> },
      ],
      path,
    ).router;
    return { t, router };
  }

  it("opens with the hub's six figures, shows the first ten rows and leads to the full list", async () => {
    const by_state = { running: 200, degraded: 3, stale: 1, paused: 0, off: 46 };
    const { router } = await page('/monitors', () => listed(many(12), { total: 250, by_state, truncated: true }));
    expect(screen.getByTestId('monitors.loading')).toBeInTheDocument();
    const rows = await screen.findAllByTestId('monitors.row.item');
    expect(rows).toHaveLength(10);
    expect(rows[0]).toHaveAttribute('data-state', 'running');
    expect(within(rows[0]!).getByTestId('monitors.task')).toHaveTextContent('Open the task');
    expect(within(rows[0]!).getByTestId('monitors.interval')).toHaveTextContent('Interval 3 min');
    expect(within(rows[0]!).getByTestId('monitors.open-hits')).toHaveTextContent('Open hits: 1');
    // the figures are the hub's, not counts of the listed rows
    const figures = within(screen.getByTestId('monitors.overview.figures'));
    expect(figures.getByTestId('monitors.overview.figure.total')).toHaveTextContent('All250');
    expect(figures.getByTestId('monitors.overview.figure.running')).toHaveTextContent('Running200');
    expect(figures.getByTestId('monitors.overview.figure.degraded')).toHaveTextContent('Degraded3');
    expect(figures.getByTestId('monitors.overview.figure.stale')).toHaveTextContent('Silent1');
    expect(figures.getByTestId('monitors.overview.figure.paused')).toHaveTextContent('Paused0');
    expect(figures.getByTestId('monitors.overview.figure.off')).toHaveTextContent('Off46');
    expect(screen.getByTestId('monitors.overview.figure.degraded').querySelector('[data-tone]')).toHaveAttribute(
      'data-tone',
      'bad',
    );
    // a state without a monitor stands without a tone
    expect(screen.getByTestId('monitors.overview.figure.paused').querySelector('[data-tone]')).toHaveAttribute(
      'data-tone',
      'neutral',
    );
    expect(screen.getByTestId('monitors.overview.show-all')).toHaveTextContent('Show all 250');
    fireEvent.click(screen.getByTestId('monitors.overview.show-all'));
    await waitFor(() => expect(router.state.location.pathname).toBe('/monitors/all'));
    expect(await screen.findByTestId('monitors.truncated')).toHaveTextContent(
      'Showing the 12 most recently changed of 250 monitors.',
    );
  });

  it('refuses an answer without the figures of the hub', async () => {
    await page('/monitors', () => ({ monitors: many(1) }));
    expect(await screen.findByTestId('monitors.error')).toHaveAttribute('data-code', 'unavailable');
  });

  it('searches the full list by title, number and state word, and orders it by state', async () => {
    let world: TaskWorld | null = null;
    await page(
      '/monitors/all',
      () => {
        const { org, wg } = world!;
        const at = { org_id: org, wg_id: wg };
        return listed([
          monitor(at),
          monitor({ ...at, task_id: OTHER, state: 'paused', reason: 'person' }),
          monitor({ ...at, task_id: GONE, state: 'degraded', reason: 'timeout' }),
        ]);
      },
      (setup) => {
        world = setup;
        putTasks(setup.store, [
          taskRow(setup, { number: 12 }) as TaskRow,
          taskRow(setup, { task_id: OTHER, number: 13 }) as TaskRow,
        ]);
        putEvents(setup.store, setup.wg, [verified(setup, 'task.meta', { title: 'Watch payouts' })]);
      },
    );
    await waitFor(() => expect(screen.getByTestId('monitors.all.count')).toHaveAttribute('data-count', '3'));
    expect(screen.queryByTestId('monitors.truncated')).toBeNull();
    expect(screen.getByRole('searchbox', { name: 'Search monitors' })).toBeInTheDocument();
    const order = () => screen.getAllByTestId('monitors.state').map((node) => node.getAttribute('data-state'));
    expect(order()).toEqual(['running', 'paused', 'degraded']);
    fireEvent.change(screen.getByTestId('monitors.all.sort'), { target: { value: 'state' } });
    await waitFor(() => expect(order()).toEqual(['running', 'degraded', 'paused']));
    const search = screen.getByRole('searchbox', { name: 'Search monitors' });
    fireEvent.change(search, { target: { value: 'payouts' } });
    await waitFor(() => expect(order()).toHaveLength(1));
    expect(screen.queryByTestId('monitors.all.count')).toBeNull();
    fireEvent.change(search, { target: { value: '#13' } });
    await waitFor(() => expect(order()).toEqual(['paused']));
    fireEvent.change(search, { target: { value: 'degraded' } });
    await waitFor(() => expect(order()).toEqual(['degraded']));
  });

  it('names every task by its title and number where the store holds them, and links it', async () => {
    let world: TaskWorld | null = null;
    const { t, router } = await page(
      '/monitors',
      () => {
        const { org, wg } = world!;
        const at = { org_id: org, wg_id: wg };
        return listed([
          monitor(at),
          monitor({ ...at, task_id: OTHER, state: 'stale' }),
          monitor({ ...at, task_id: GONE }),
          monitor({ ...at, task_id: FAR }),
        ]);
      },
      (setup) => {
        world = setup;
        putTasks(setup.store, [
          taskRow(setup, { number: 12 }) as TaskRow,
          taskRow(setup, { task_id: OTHER, number: 13 }) as TaskRow,
          taskRow(setup, { task_id: GONE, number: undefined }) as TaskRow,
        ]);
        putEvents(setup.store, setup.wg, [verified(setup, 'task.meta', { title: 'Watch payouts' })]);
      },
    );
    const names = await screen.findAllByTestId('monitors.task');
    expect(names.map((node) => node.textContent)).toEqual([
      'Watch payoutsTask #12',
      'Task #13',
      'Open the task',
      'Open the task',
    ]);
    expect(names[3]).toHaveAttribute('href', `/o/${t.org}/t/${FAR}`);
    // a new store state with the same names keeps the rows as they are; a changed title shows at once
    act(() => putTasks(t.store, [taskRow(t, { number: 12, state: 'working' }) as TaskRow]));
    expect(screen.getAllByTestId('monitors.task')[0]).toHaveTextContent('Watch payouts');
    fireEvent.click(names[1]!);
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${t.org}/t/${OTHER}`));
  });

  it('says so when no task the user reads has a monitor', async () => {
    await page('/monitors', () => listed([]));
    expect(await screen.findByTestId('monitors.empty')).toBeInTheDocument();
    expect(screen.queryByTestId('monitors.overview')).toBeNull();
  });

  it('shows a failed read with "Try again", and reads again', async () => {
    let fail = true;
    const { t } = await page('/monitors', () =>
      fail ? Promise.reject(new HubError('unavailable', 503)) : listed(many(1)),
    );
    expect(await screen.findByTestId('monitors.error')).toHaveAttribute('data-code', 'unavailable');
    fail = false;
    fireEvent.click(screen.getByTestId('monitors.reload'));
    expect(await screen.findAllByTestId('monitors.row.item')).toHaveLength(1);
    expect(screen.queryByTestId('monitors.overview.show-all')).toBeNull();
    expect(t.client.of('GET /v1/monitors')).toHaveLength(2);
  });

  it('lists every monitor on the full list and filters it by state', async () => {
    await page('/monitors/all?state=paused', () =>
      listed([...many(3), monitor({ task_id: OTHER, state: 'paused', reason: 'wake_cap' })]),
    );
    expect(await screen.findByTestId('monitors.state.reason')).toHaveTextContent('too many wake-ups within one hour');
    expect(screen.getAllByTestId('monitors.state')).toHaveLength(1);
    expect(screen.queryByTestId('monitors.all.count')).toBeNull();
    fireEvent.click(screen.getByTestId('calm.filter.reset'));
    await waitFor(() => expect(screen.getByTestId('monitors.all.count')).toHaveAttribute('data-count', '4'));
  });

  it('shows the loading, the failure and the empty state in place of the full list', async () => {
    let answer: () => unknown = () => Promise.reject(new HubError('unavailable', 503));
    await page('/monitors/all', () => answer());
    expect(screen.getByTestId('monitors.loading')).toBeInTheDocument();
    await screen.findByTestId('monitors.error');
    answer = () => listed([]);
    fireEvent.click(screen.getByTestId('monitors.reload'));
    expect(await screen.findByTestId('monitors.empty')).toBeInTheDocument();
  });

  it('drops an answer that came after the page was left', async () => {
    let release: (value: unknown) => void = () => undefined;
    const t = await taskWorld();
    t.client.on(
      'GET /v1/monitors',
      () =>
        new Promise((resolve) => {
          release = resolve;
        }),
    );
    const { router } = mount(t, [{ path: '/', element: <MonitorsScreen /> }], '/');
    await waitFor(() => expect(t.client.of('GET /v1/monitors')).toHaveLength(1));
    await act(async () => {
      await router.navigate('/elsewhere');
    });
    await act(async () => release(listed(many(1))));
    expect(screen.getByTestId('elsewhere')).toBeInTheDocument();
    expect(screen.queryByTestId('monitors.screen')).toBeNull();
  });

  it('registers both addresses and keeps one selector stable while nothing changed', async () => {
    expect(routes.map((route) => route.path)).toEqual(['/monitors', '/monitors/all']);
    const t = await taskWorld();
    const select = selectTasks([monitor()]);
    const first = select(t.store.getState());
    expect(select(t.store.getState())).toBe(first);
    expect(MonitorRow).toBeTypeOf('function');
  });
});
