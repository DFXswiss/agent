// U-WEB-consumption (ADR-477, 06-web.md section 5.2c): the task tab "Consumption" - the summary with tokens, the
// comparison value beside the charges, runtime of sessions, work VMs and Macs, CPU and memory or "not measured", the
// time of the last measurement, the split per model and the breakdown per session and work VM; reloads, failures and
// the cut list - and the consumption figures of a task list row ordered by one of them.
import { act, cleanup, fireEvent, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { putEvents } from '../../src/core/store/slices/events';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { taskTabs } from '../../src/ui/registries/task-tabs';
import { TaskItem } from '../../src/ui/screens/tasks/TaskItem';
import { tab } from '../../src/ui/task-tabs/consumption';
import { ConsumptionTab } from '../../src/ui/task-tabs/consumption/ConsumptionTab';
import { consumptionBody } from '../core/consumption/world';
import { taskRow, taskWorld } from '../core/tasks/world';
import { mount, TASK, verified } from './chat-world';

afterEach(() => vi.useRealTimers());

const NO_EVENTS = () => ({ events: [], next_after: null, head: 0 });

async function consumptionTab(
  answer: () => unknown,
  locale: 'en' | 'de' = 'en',
  events: () => unknown = NO_EVENTS,
  state = 'working',
) {
  const t = await taskWorld();
  putTasks(t.store, [taskRow(t, { task_id: TASK, state }) as TaskRow]);
  t.client.on(`GET /v1/tasks/${TASK}/consumption`, () => answer());
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => events());
  mount(t, [{ path: '/', element: <ConsumptionTab orgId={t.org} taskId={TASK} /> }], '/', locale);
  return t;
}

describe('registration', () => {
  it('registers the tab "Consumption" before "Costs"', () => {
    expect(tab).toMatchObject({ id: 'consumption', order: 34, labelKey: 'consumption.tab' });
    const ids = taskTabs().map((entry) => entry.id);
    expect(ids.indexOf('consumption')).toBe(ids.indexOf('charges') - 1);
  });
});

describe('the tab Consumption', () => {
  it('shows the summary, the models and the breakdown', async () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(Date.parse('2026-11-21T12:00:00.000Z'));
    const t = await consumptionTab(() => consumptionBody(TASK));
    expect(await screen.findByTestId('consumption.tokens')).toHaveTextContent(
      '6,500 (1,000 input, 200 output, 5,000 cache read, 300 cache write; 50 thinking) in 4 requests',
    );
    expect(screen.getByTestId('consumption.value')).toHaveTextContent(
      '$2.50 (list price, subscription equivalent) – a comparison value, not charged',
    );
    expect(screen.getByTestId('consumption.charged')).toHaveTextContent('$0.45');
    await waitFor(() =>
      expect(screen.getByTestId('consumption.runtime')).toHaveTextContent('Sessions 1 h 20 min · work VMs 0 s'),
    );
    expect(t.client.of(`GET /v1/scopes/${t.wg}/events`).length).toBeGreaterThan(0);
    expect(screen.getByTestId('consumption.cpu')).toHaveTextContent('1 min 30 s core time · mean 1.20 cores');
    expect(screen.getByTestId('consumption.memory')).toHaveTextContent('mean 2.0 KiB · peak 4.0 KiB · 0.25 GiB-hours');
    expect(screen.getByTestId('consumption.measured-at')).not.toHaveTextContent('no measurement yet');
    expect(screen.getAllByTestId('consumption.model').map((node) => node.textContent)).toEqual([
      '6,500 tokens in 4 requests · comparison value $2.00',
      '6,500 tokens in 4 requests · comparison value $0.50',
    ]);
    expect(screen.getByText('Model not reported')).toBeVisible();
    const sessions = screen.getAllByTestId('consumption.session');
    expect(sessions.map((node) => node.dataset.role)).toEqual(['subagent', 'main']);
    expect(sessions[0]).toHaveTextContent('Subagent (level 1) 0190f000 · no model · Ended');
    expect(sessions[0]).toHaveTextContent('CPU not measured · memory not measured');
    expect(sessions[1]).toHaveTextContent('Main session 0190f000 · claude-opus-5-5 · Working · 1 h');
    expect(sessions[1]).toHaveTextContent('charged $0.45 · CPU 1 min 30 s (peak 2.00 cores) · memory peak 4.0 KiB');
    expect(screen.getByTestId('consumption.workvm')).toHaveTextContent(
      'Work VM wvm-0a1b2c3d of session 0190f000 · measured 1 min · CPU 1 min 30 s (peak 2.00 cores)',
    );
    expect(screen.queryByTestId('consumption.truncated')).toBeNull();
    // the work VMs and Macs of the task from their sealed events
    const vm = {
      workvm_id: 'wvm-0a1b2c3d',
      state: 'deleted',
      scope: 'session',
      size: 'standard',
      cpus: 2,
      memory_mib: 4096,
      disk_gib: 20,
      implicit: false,
      reason: 'idle',
      started_at: '2026-11-21T11:00:00.000Z',
      ended_at: '2026-11-21T11:01:30.000Z',
      runtime_ms: 90_000,
    };
    act(() => putEvents(t.store, t.wg, [verified(t, 'workvm.state', vm, { seq: 1 })]));
    await waitFor(() =>
      expect(screen.getByTestId('consumption.runtime')).toHaveTextContent('work VMs 1 min 30 s · dedicated Macs 0 s'),
    );
    // an assigned Mac runs: its runtime grows from its assignment
    const mac = {
      mac_id: 'mac-0a1b2c3d',
      state: 'assigned',
      scope: 'task',
      purpose: 'Build',
      box: 'mini-01',
      model: null,
      chip: null,
      position: null,
      reason: null,
      until: null,
      started_at: '2026-11-21T11:58:00.000Z',
      ended_at: null,
      runtime_ms: 0,
    };
    act(() => putEvents(t.store, t.wg, [verified(t, 'mac.state', mac, { seq: 2 })]));
    await waitFor(() => expect(screen.getByTestId('consumption.runtime')).toHaveTextContent('dedicated Macs 2 min'));
  });

  it('says "loading" until the machine events are read and when they cannot be read, never 0', async () => {
    let release: () => void = () => undefined;
    await consumptionTab(
      () => consumptionBody(TASK),
      'en',
      () =>
        new Promise((_, reject) => {
          release = () => reject(new HubError('unavailable', 503));
        }),
    );
    expect(await screen.findByTestId('consumption.runtime')).toHaveTextContent(
      'Sessions 1 h 20 min · work VMs and dedicated Macs: loading …',
    );
    await act(async () => release());
    expect(screen.getByTestId('consumption.runtime')).toHaveTextContent(
      'work VMs and dedicated Macs: could not be read',
    );
    // an answer of the pull after the tab closed changes nothing
    cleanup();
    let late: () => void = () => undefined;
    await consumptionTab(
      () => consumptionBody(TASK),
      'en',
      () =>
        new Promise((resolve) => {
          late = () => resolve(NO_EVENTS());
        }),
    );
    await screen.findByTestId('consumption.summary');
    cleanup();
    await act(async () => late());
    expect(screen.queryByTestId('consumption.summary')).toBeNull();
  });

  it('reads the figures again every minute while the task works, not when it rests', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const t = await consumptionTab(() => consumptionBody(TASK));
    const reads = () => t.client.of(`GET /v1/tasks/${TASK}/consumption`).length;
    await screen.findByTestId('consumption.summary');
    expect(reads()).toBe(1);
    await act(async () => vi.advanceTimersByTime(60_000));
    await waitFor(() => expect(reads()).toBe(2));
    cleanup();
    const idle = await consumptionTab(() => consumptionBody(TASK), 'en', NO_EVENTS, 'idle');
    await screen.findByTestId('consumption.summary');
    await act(async () => vi.advanceTimersByTime(180_000));
    expect(idle.client.of(`GET /v1/tasks/${TASK}/consumption`)).toHaveLength(1);
  });

  it('drops an answer that arrives after the tab closed', async () => {
    let release: () => void = () => undefined;
    await consumptionTab(
      () =>
        new Promise((resolve) => {
          release = () => resolve(consumptionBody(TASK));
        }),
    );
    expect(screen.getByTestId('consumption.tab')).toHaveAttribute('data-state', 'loading');
    cleanup();
    await act(async () => release());
    expect(screen.queryByTestId('consumption.tab')).toBeNull();
  });

  it('says what was never measured, cuts the list, fails and reloads', async () => {
    let answer: () => unknown = () =>
      consumptionBody(TASK, {
        truncated: true,
        measured_at: null,
        total: {
          ...(consumptionBody(TASK).total as object),
          cpu: null,
          memory: null,
          value_bases: [],
        },
        models: [],
      });
    await consumptionTab(() => answer(), 'de');
    expect(await screen.findByTestId('consumption.cpu')).toHaveTextContent('nicht gemessen');
    expect(screen.getByTestId('consumption.memory')).toHaveTextContent('nicht gemessen');
    expect(screen.getByTestId('consumption.measured-at')).toHaveTextContent('noch keine Messung');
    expect(screen.getByTestId('consumption.value')).toHaveTextContent('–');
    expect(screen.queryByTestId('consumption.models')).toBeNull();
    expect(screen.getByTestId('consumption.truncated')).toBeVisible();
    // a failed re-read keeps the figures shown
    answer = () => {
      throw new HubError('unavailable', 503);
    };
    fireEvent.click(screen.getByTestId('consumption.reload'));
    await act(async () => undefined);
    expect(screen.getByTestId('consumption.tab')).toHaveAttribute('data-state', 'ready');
    expect(screen.queryByTestId('consumption.load-failed')).toBeNull();
  });

  it('says when it cannot be read and shows nothing else', async () => {
    let answer: () => unknown = () => {
      throw new HubError('unavailable', 503);
    };
    await consumptionTab(() => answer());
    expect(await screen.findByTestId('consumption.load-failed')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.queryByTestId('consumption.summary')).toBeNull();
    answer = () => consumptionBody(TASK, { sessions: [], workvms: [] });
    fireEvent.click(screen.getByTestId('consumption.reload'));
    expect(await screen.findByTestId('consumption.summary')).toBeVisible();
    expect(screen.queryByTestId('consumption.breakdown')).toBeNull();
  });
});

describe('a task list row ordered by consumption', () => {
  it('shows the five figures, and nothing without them', async () => {
    const t = await taskWorld();
    const row = taskRow(t, { task_id: TASK }) as TaskRow;
    const item = (consumption?: unknown) => ({
      org: t.org,
      row: { ...row, consumption },
      title: { status: 'missing' as const },
      owner: null,
      workgroup: null,
      now: Date.parse('2026-11-21T12:00:00.000Z'),
    });
    const figures = { tokens: 6500, value: 2_500_000, core_time: 90_000, memory_peak: 4096, runtime: 4_800_000 };
    mount(t, [{ path: '/', element: <TaskItem item={item(figures)} /> }], '/');
    await waitFor(() =>
      expect(screen.getByTestId('tasks.row.consumption')).toHaveTextContent(
        '6,500 tokens · comparison value $2.50 · CPU 1 min 30 s core time · memory peak 4.0 KiB · runtime 1 h 20 min',
      ),
    );
    cleanup();
    mount(t, [{ path: '/', element: <TaskItem item={item()} /> }], '/');
    expect(screen.queryByTestId('tasks.row.consumption')).toBeNull();
  });
});
