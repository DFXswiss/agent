// The preview on the landing page of a workgroup (`TaskListScreen`, `TaskTable` with a limit): from 1100 px it stands
// beside the first rows with the first task until another row is chosen; a window made narrower takes it away, and
// choosing a row then opens it as a dialog.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { setLog } from '../../src/core/store/slices/orgs';
import { TaskListScreen } from '../../src/ui/screens/tasks/TaskListScreen';
import { LARGE_QUERY } from '../../src/ui/screens/tasks/TaskTable';
import { taskRow, taskWorld } from '../core/tasks/world';
import { mount, TASK } from './chat-world';

const OTHER = '0190f000-0000-7000-8000-000000000002';

afterEach(() => vi.unstubAllGlobals());

/** A window at least 1100 px wide; the returned function makes it narrower or wider again. */
function wideWindow() {
  let large = true;
  const listeners = new Set<() => void>();
  vi.stubGlobal('matchMedia', (query: string) => ({
    get matches() {
      return query === LARGE_QUERY && large;
    },
    addEventListener: (_type: string, listener: () => void) => listeners.add(listener),
    removeEventListener: (_type: string, listener: () => void) => listeners.delete(listener),
  }));
  return (next: boolean) =>
    act(() => {
      large = next;
      for (const listener of [...listeners]) listener();
    });
}

describe('the preview on the landing page of a workgroup', () => {
  it('stands beside the rows with the chosen task from 1100 px, and opens as a dialog in a narrower window', async () => {
    const resize = wideWindow();
    const t = await taskWorld();
    setLog(t.store, t.org, t.world.log!);
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({
      tasks: [
        taskRow(t, { task_id: OTHER, last_activity_at: '2026-11-21T13:00:00.000Z' }),
        taskRow(t, { task_id: TASK }),
      ],
      next_before: null,
    }));
    mount(t, [{ path: '/o/:org/w/:wg', element: <TaskListScreen /> }], `/o/${t.org}/w/${t.wg}`);
    await waitFor(() => expect(screen.getAllByTestId('tasks.row')).toHaveLength(2));
    const layout = screen.getByTestId('tasks.list-layout');
    expect(layout).toHaveClass('grid');
    // nothing chosen yet: the first row
    expect(within(layout).getByTestId('tasks.preview')).toHaveAttribute('data-task', OTHER);
    const row = (task: string) => screen.getAllByTestId('tasks.row').find((item) => item.dataset.task === task)!;
    expect(row(OTHER)).toHaveAttribute('data-selected', 'true');
    fireEvent.click(within(row(TASK)).getByTestId('tasks.row.select'));
    expect(within(layout).getByTestId('tasks.preview')).toHaveAttribute('data-task', TASK);
    expect(row(TASK)).toHaveAttribute('data-selected', 'true');
    expect(row(OTHER)).not.toHaveAttribute('data-selected');
    expect(screen.queryByTestId('tasks.preview-dialog')).toBeNull();
    resize(false);
    expect(screen.queryByTestId('tasks.preview')).toBeNull();
    expect(layout).not.toHaveClass('grid');
    fireEvent.click(within(row(OTHER)).getByTestId('tasks.row.select'));
    const dialog = screen.getByTestId('tasks.preview-dialog');
    expect(within(dialog).getByTestId('tasks.preview')).toHaveAttribute('data-task', OTHER);
  });
});
