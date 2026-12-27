// U-WEB-ui (KOR-40): errors the guest reported (`session.error`) in the chat, the runtime of sessions and tasks and
// whether the hub reaches a session's device.
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { formatDuration } from '../../src/core/monitoring/units';
import { putEvents } from '../../src/core/store/slices/events';
import { putSession, type TaskRow } from '../../src/core/store/slices/tasks';
import { setActiveOrg } from '../../src/core/store/slices/session';
import { TaskScreen } from '../../src/ui/screens/task/TaskScreen';
import { GUEST_ERROR_CODES } from '../../src/ui/chat-items/session.error';
import { sessionRow, SMALL_FIGURES, taskRow, type TaskWorld, taskWorld } from '../core/tasks/world';
import { MAIN, mount, TASK, verified } from './chat-world';
import { closeSessionSheet, sessionSheet } from './session-sheet';

/** The chat reads newest first (the DFX Work design's conversation card): its rows in the order they happened. */
const oldestFirst = <T,>(nodes: readonly T[]): T[] => [...nodes].reverse();

afterEach(() => vi.useRealTimers());

const DEVICE = '0190f000-0000-7000-8000-0000000000d1';

async function page(
  options: { task?: Partial<TaskRow>; session?: Record<string, unknown>; devices?: unknown } = {},
): Promise<TaskWorld> {
  const t = await taskWorld();
  t.client.on(`GET /v1/tasks/${TASK}`, () => ({
    task: taskRow(t, options.task ?? {}) as TaskRow,
    sessions: [{ session: sessionRow(t, options.session ?? {}), transitions: [] }],
  }));
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
  if (options.devices !== undefined) t.client.on(`GET /v1/orgs/${t.org}/devices`, () => options.devices);
  mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${TASK}?tab=chat`);
  await screen.findByTestId('task.screen');
  return t;
}

function device(online: boolean): Record<string, unknown> {
  return {
    device_id: DEVICE,
    kind: 'platform',
    state: 'active',
    online,
    last_seen_at: null,
    agent_version: '1',
    capacity: { vm_memory_budget_mib: 8192, vm_memory_used_mib: 0, vm_slots_total: 4, vm_slots_free: 2, pool_ready: 1 },
    capacity_low: false,
    // the hub's figures of that capacity: nothing short
    ...SMALL_FIGURES,
    memory_use: { used_mib: 0, budget_mib: 8192, share: 0, short: false, low_below_mib: 819.2 },
    assigned_wgs: [],
  };
}

describe('session.error in the chat', () => {
  it('shows the text of a known code and an unknown or malformed one as such', async () => {
    const t = await page();
    act(() => setActiveOrg(t.store, t.org));
    act(() =>
      putEvents(t.store, t.wg, [
        verified(t, 'session.error', { code: 'turn_unconfirmed' }, { session: MAIN }),
        verified(t, 'session.error', { code: 'context_overflow' }, { session: MAIN }),
        verified(t, 'session.error', { code: 'brand_new' }, { session: MAIN }),
        verified(t, 'session.error', { code: 'Not A Code' }, { session: MAIN }),
        verified(t, 'session.error', null, { session: MAIN }),
      ]),
    );
    const rows = oldestFirst(screen.getAllByTestId('chat.guest-error'));
    expect(rows.map((row) => row.getAttribute('data-code'))).toEqual([
      'turn_unconfirmed',
      'context_overflow',
      'brand_new',
      'unknown',
      'unknown',
    ]);
    expect(rows[0]).toHaveTextContent('Session error: A model call without a confirmed prompt was refused.');
    expect(rows[1]).toHaveTextContent(
      'Session error: The model refused a request because the conversation no longer fits its context window.',
    );
    expect(rows[2]).toHaveTextContent('Unknown error (brand_new).');
    expect(GUEST_ERROR_CODES.size).toBe(16);
  });
});

describe('runtime and reachability', () => {
  it('counts the runtime of a running session and task from the hub start and names a reachable device', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true, now: Date.parse('2026-11-21T12:10:00.000Z') });
    // the hub names the start each clock counts from (contracts/changes/TASK-SESSION-FACTS.md)
    const t = await page({
      task: { created_at: '2026-11-21T12:00:00.000Z', runtime_ms: null, runtime_since: '2026-11-21T12:00:00.000Z' },
      session: {
        state: 'working',
        created_at: '2026-11-21T12:01:00.000Z',
        first_working_at: '2026-11-21T12:02:00.000Z',
        runtime_ms: null,
        runtime_since: '2026-11-21T12:02:00.000Z',
      },
      devices: { devices: [device(true)] },
    });
    // the runtime of the task is a figure of the card "Activity" of the tab "Details" (the DFX Work design)
    fireEvent.click(screen.getByTestId('task.tabs.details'));
    expect(await screen.findByTestId('task.runtime')).toHaveTextContent(/^10 min$/);
    fireEvent.click(screen.getByTestId('task.tabs.sessions'));
    const node = sessionSheet((await screen.findAllByTestId('sessions.node'))[0]!);
    expect(within(node).getByTestId('session.runtime')).toHaveTextContent('Runtime 8 min');
    await waitFor(() =>
      expect(within(node).getByTestId('session.device.reachable')).toHaveAttribute('data-reachable', 'true'),
    );
    expect(t.client.of(`GET /v1/orgs/${t.org}/devices`).length).toBeGreaterThan(0);
  });

  it('shows the whole runtime of an ended one, none without it and names an unreachable device', async () => {
    const t = await page({
      task: { closed_at: '2026-11-21T12:00:30.000Z', state: 'closed', runtime_ms: 30_000, runtime_since: null },
      session: { state: 'stopped', ended_at: '2026-11-21T12:05:00.000Z', runtime_ms: 300_000, runtime_since: null },
      devices: { devices: [device(false)] },
    });
    fireEvent.click(screen.getByTestId('task.tabs.details'));
    expect(await screen.findByTestId('task.runtime')).toHaveTextContent(/^30 s$/);
    fireEvent.click(screen.getByTestId('task.tabs.sessions'));
    const node = sessionSheet((await screen.findAllByTestId('sessions.node'))[0]!);
    expect(within(node).getByTestId('session.runtime')).toHaveTextContent('Runtime 5 min');
    await waitFor(() =>
      expect(within(node).getByTestId('session.device.reachable')).toHaveTextContent('(not reachable)'),
    );
    closeSessionSheet();
    act(() =>
      putSession(
        t.store,
        sessionRow(t, {
          session_id: 'old',
          parent_session_id: MAIN,
          depth: 1,
          state: 'failed',
          device_id: null,
        }) as never,
        [],
        0,
      ),
    );
    const child = sessionSheet(
      screen.getAllByTestId('sessions.node').find((item) => item.dataset.session === 'old')!,
    );
    expect(within(child).queryByTestId('session.runtime')).toBeNull(); // no runtime from the hub (an older hub)
    expect(within(child).queryByTestId('session.device.reachable')).toBeNull();
  });

  it('shows the facts of the shared fixture as the agent tool prints them', async () => {
    // contracts/fixtures/api/task-get.response/valid/facts.json: the hub computes it
    // (tests/platform/hub/tasks/test_facts.py) and the agent tool prints the same values
    // (tests/platform/tool/test_facts.py): task 3723 s, main session 3717 s, ended child 1800 s at 13:02:03, the
    // roles review and merge, the main session's controls
    vi.useFakeTimers({ toFake: ['Date'], now: Date.parse('2026-11-21T13:02:03.000Z') });
    const shared = JSON.parse(
      readFileSync(resolve(process.cwd(), '../contracts/fixtures/api/task-get.response/valid/facts.json'), 'utf8'),
    ) as { task: TaskRow; sessions: { session: Record<string, unknown> }[] };
    const t = await taskWorld();
    const place = { org_id: t.org, wg_id: t.wg };
    const task = { ...shared.task, ...place, task_id: TASK, main_session_id: MAIN };
    const [main, child] = shared.sessions.map((item) => item.session);
    const sessions = [
      { session: { ...main, ...place, task_id: TASK, session_id: MAIN }, transitions: [] },
      { session: { ...child, ...place, task_id: TASK, parent_session_id: MAIN }, transitions: [] },
    ];
    t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task, sessions, transitions: [], attention: null }));
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
    mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${TASK}?tab=chat`);
    await screen.findByTestId('task.screen');
    expect(screen.getByTestId('chat.control.stop')).toBeVisible();
    expect(screen.getByTestId('chat.control.menu')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('task.tabs.details'));
    expect(await screen.findByTestId('task.runtime')).toHaveTextContent(formatDuration(3723));
    fireEvent.click(screen.getByTestId('task.tabs.sessions'));
    // the newest first: the child, then the main session
    const nodes = await screen.findAllByTestId('sessions.node');
    const facts = nodes.map((node) => {
      const sheet = sessionSheet(node);
      const found = [
        within(sheet).getByTestId('session.runtime').textContent,
        within(sheet).getByTestId('session.role').dataset.role,
      ];
      closeSessionSheet();
      return found;
    });
    expect(facts).toEqual([
      [`Runtime ${formatDuration(1800)}`, 'merge'],
      [`Runtime ${formatDuration(3717)}`, 'review'],
    ]);
  });

  it('shows no reachability when the devices cannot be read and no runtime for a malformed time', async () => {
    await page({ task: { runtime_ms: null, runtime_since: 'garbage' }, devices: { devices: 'nope' } });
    fireEvent.click(screen.getByTestId('task.tabs.details'));
    await screen.findByTestId('task.details.summary');
    expect(screen.queryByTestId('task.runtime')).toBeNull();
    fireEvent.click(screen.getByTestId('task.tabs.sessions'));
    const node = (await screen.findAllByTestId('sessions.node'))[0]!;
    expect(within(node).queryByTestId('session.device.reachable')).toBeNull();
  });
});
