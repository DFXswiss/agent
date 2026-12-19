// U-WEB-no-pr (task list, contracts/changes/DRAFT-PR.md): a task the hub names `no_pr_at` for is marked "No PR"
// ("kein PR") once the list's clock reaches it - in the DFX Work design in the fact "Pull request" of the task's
// preview, which a row opens (beside the table from 1100 px, as its dialog below): a control that shows what it means
// and that time on a press (C7: by keyboard and by touch, no tooltip); before that time and for every other task there
// is none.
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { setLog } from '../../src/core/store/slices/orgs';
import { TaskListScreen } from '../../src/ui/screens/tasks/TaskListScreen';
import { taskRow, taskWorld } from '../core/tasks/world';
import { mount, TASK } from './chat-world';

const OTHER = '0190f000-0000-7000-8000-000000000002';
const LATER = '0190f000-0000-7000-8000-000000000003';
const DUE = '2026-12-02T09:10:00.000Z';

/** Opens the preview of the row of `task` (a dialog below 1100 px) and returns it. */
function preview(task: string): HTMLElement {
  const row = screen.getAllByTestId('tasks.row').find((item) => item.getAttribute('data-task') === task)!;
  fireEvent.click(within(row).getByTestId('tasks.row.select'));
  return screen.getByTestId('tasks.preview-dialog');
}

describe('the "No PR" mark', () => {
  afterEach(() => vi.useRealTimers());

  it.each([
    ['en', 'No PR', 'Changes a repository without a pull request (marked since'],
    ['de', 'kein PR', 'Ändert ein Repository ohne Pull Request (markiert seit'],
  ] as const)('marks only the task whose time has come (%s)', async (locale, text, explanation) => {
    const t = await taskWorld();
    setLog(t.store, t.org, t.world.log!);
    // the list's clock is the browser time (`useNow`): only `Date` is faked, the timers of the list stay real
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(Date.parse('2026-12-02T09:30:00.000Z'));
    t.clock.now = Date.now();
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({
      tasks: [
        taskRow(t, { no_pr_at: DUE }),
        taskRow(t, { task_id: OTHER }),
        taskRow(t, { task_id: LATER, no_pr_at: '2026-12-02T09:45:00.000Z' }),
      ],
      next_before: null,
    }));
    mount(t, [{ path: '/o/:org/w/:wg', element: <TaskListScreen /> }], `/o/${t.org}/w/${t.wg}`, locale);
    await waitFor(() => expect(screen.getAllByTestId('tasks.row')).toHaveLength(3));
    // the rows are the card table of the design (title, state, last activity): the mark stands in the preview
    expect(screen.queryByTestId('tasks.row.no_pr')).toBeNull();
    // neither the task without a mark nor the one whose time has not come yet is marked
    for (const task of [OTHER, LATER]) {
      const dialog = preview(task);
      expect(within(dialog).queryByTestId('tasks.row.no_pr')).toBeNull();
      expect(within(dialog).getByTestId('tasks.preview.pulls')).not.toHaveTextContent(text);
      fireEvent.click(within(dialog).getByTestId('tasks.preview-dialog.cancel'));
    }
    const dialog = preview(TASK);
    const pulls = within(dialog).getByTestId('tasks.preview.pulls');
    const mark = within(pulls).getByTestId('tasks.row.no_pr');
    expect(mark).toHaveTextContent(text);
    // a control that shows what it means and since when on a press, no tooltip
    expect(mark.closest('a')).toBeNull();
    expect(mark).not.toHaveAttribute('title');
    expect(pulls).not.toHaveAttribute('title');
    const toggle = within(mark).getByTestId('tasks.row.no_pr.toggle');
    expect(toggle.tagName).toBe('BUTTON');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(within(mark).getByTestId('tasks.row.no_pr.panel')).toBeEmptyDOMElement();
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(within(mark).getByTestId('tasks.row.no_pr.panel').textContent).toContain(explanation);
    expect(within(mark).getByTestId('tasks.row.no_pr.panel').textContent).toMatch(/\d{2}:\d{2}\)$/);
  });
});
