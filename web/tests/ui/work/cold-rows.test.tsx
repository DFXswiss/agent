// U-WEB-work-cold-rows (ADR-906 section 2, "Keys everywhere"; WM-06): a notification in the center and a toast name
// their task by its key when the person signed in on that page - the store holds no row of the task (no list was
// loaded, or the task is not on a loaded page). The place has the row read once (`useWorkTasksOf`, `pullTaskRows`);
// a task the reader cannot read stays as the hub answers it: no key, no error, no second read. The audit, the
// monitoring and the sessions of "Who used how much" have the same case in their own tests.
import { act, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { putEvents } from '../../../src/core/store/slices/events';
import { type NotificationRow, receive } from '../../../src/core/store/slices/notifications';
import { NotificationsScreen } from '../../../src/ui/screens/notifications/NotificationsScreen';
import { Bell } from '../../../src/ui/shell/header/bell';
import { type NamedTask, useWorkTasksOf } from '../../../src/ui/work/hooks';
import { notification } from '../../core/notifications/rows';
import { taskRow } from '../../core/tasks/world';
import { names, putSealed, setSwitch, TOPIC } from '../../core/work/fixtures';
import { mountWork, workWorld, type WorkWorld } from './world';

const TASK = '0190f000-0000-7000-8000-00000000b101';
const HIDDEN = '0190f000-0000-7000-8000-00000000b102';

/** The hub of a cold sign-in: the names, the task's row and its title are answered, nothing is in the store before. */
async function coldWorld(): Promise<WorkWorld> {
  const t = await workWorld();
  t.client.on(`GET /v1/scopes/${t.org}/events`, (_body, target) => {
    if (decodeURIComponent(target).includes('topic.key')) putSealed(t.store, t.org, names(t.org));
    return { events: [], next_before: null, head: 0 };
  });
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null, head: 0 }));
  t.client.on(`GET /v1/tasks/${TASK}`, () => ({
    task: taskRow(t, { task_id: TASK, number: 9, key: { topic_id: TOPIC, number: 12 } }),
    sessions: [],
  }));
  t.client.on(`GET /v1/tasks/${HIDDEN}`, () => {
    throw new HubError('forbidden', 403);
  });
  // the titles stand for what the page's pull of the names reads (`pullNames`)
  putEvents(
    t.store,
    t.wg,
    [TASK, HIDDEN].map((task, index) => ({
      org: t.org,
      scopeId: t.wg,
      scopeSeq: index + 1,
      receivedAt: null,
      event: {},
      status: 'verified' as const,
      code: null,
      header: { kind: 'task.meta', id: `title-${index}`, task, author: t.me.id },
      body: { title: index === 0 ? 'Text with keys' : 'Secret plan' },
    })),
  );
  return t;
}

const idle = (t: WorkWorld, id: string, task: string): NotificationRow =>
  notification(id, {
    org_id: t.org,
    kind: 'task.idle',
    wg_id: t.wg,
    task_id: task,
    detail: {},
    target: { kind: 'task', org: t.org, task },
  });

const rowReads = (t: WorkWorld, task: string) => t.client.of(`GET /v1/tasks/${task}`).length;

describe('a notification names its task by its key when the store holds no row of it', () => {
  it('in the center: the row is read once, and a task the reader cannot read keeps its words', async () => {
    const t = await coldWorld();
    expect(t.store.getState().tasks.tasks[TASK]).toBeUndefined();
    t.client.on('GET /v1/notifications', () => ({
      notifications: [idle(t, 'n2', TASK), idle(t, 'n1', HIDDEN)],
      next_before: null,
    }));
    mountWork(t, <NotificationsScreen />, { at: '/notifications' });
    await waitFor(() =>
      expect(screen.getAllByTestId('notifications.text')[0]).toHaveTextContent(
        'Task “SEC-12 Text with keys” is waiting for you',
      ),
    );
    // the task the reader cannot read: as the hub answered it before - no key, no handle, no error
    expect(screen.getAllByTestId('notifications.text')[1]).toHaveTextContent('Task “Secret plan” is waiting for you');
    expect(screen.queryByRole('alert')).toBeNull();
    await act(async () => undefined);
    expect(rowReads(t, TASK)).toBe(1);
    expect(rowReads(t, HIDDEN)).toBe(1);
  });

  it('in a toast: a live notification of a task no list has loaded', async () => {
    const t = await coldWorld();
    mountWork(t, <Bell />);
    act(() => receive(t.store, { ...idle(t, 'n3', TASK), unread: 1 }));
    await waitFor(() =>
      expect(screen.getByTestId('bell.toast.open')).toHaveTextContent(
        'Task “SEC-12 Text with keys” is waiting for you',
      ),
    );
    expect(rowReads(t, TASK)).toBe(1);
    // a second toast of the same task reads nothing again
    act(() => receive(t.store, { ...idle(t, 'n4', TASK), unread: 2 }));
    await act(async () => undefined);
    expect(rowReads(t, TASK)).toBe(1);
  });

  it('reads no row while the switch is off: the title as before', async () => {
    const t = await coldWorld();
    setSwitch(t.store, false);
    mountWork(t, <Bell />);
    act(() => receive(t.store, { ...idle(t, 'n5', TASK), unread: 1 }));
    await waitFor(() =>
      expect(screen.getByTestId('bell.toast.open')).toHaveTextContent('Task “Text with keys” is waiting for you'),
    );
    await act(async () => undefined);
    expect(rowReads(t, TASK)).toBe(0);
  });

  it('reads no row outside the app (a part rendered on its own)', async () => {
    const t = await coldWorld();
    render(<Rows tasks={[{ org: t.org, task: TASK }]} />);
    await act(async () => undefined);
    expect(rowReads(t, TASK)).toBe(0);
  });
});

function Rows({ tasks }: { readonly tasks: readonly NamedTask[] }) {
  useWorkTasksOf(tasks);
  return null;
}
