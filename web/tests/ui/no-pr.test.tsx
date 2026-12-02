// U-WEB-no-pr (task list, contracts/changes/DRAFT-PR.md): a task that changed a repository for ten minutes without a
// pull request carries the badge "No PR" ("kein PR") with the time of its first such change, while the hub names
// `pr_missing_since`; every other task carries none.
import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { setLog } from '../../src/core/store/slices/orgs';
import { TaskListScreen } from '../../src/ui/screens/tasks/TaskListScreen';
import { taskRow, taskWorld } from '../core/tasks/world';
import { mount, TASK } from './chat-world';

const OTHER = '0190f000-0000-7000-8000-000000000002';
const SINCE = '2026-12-02T09:00:00.000Z';

describe('the "No PR" badge', () => {
  it.each([
    ['en', 'No PR', 'Changes a repository without a pull request since'],
    ['de', 'kein PR', 'Ändert seit'],
  ] as const)('marks only the task without a pull request (%s)', async (locale, text, title) => {
    const t = await taskWorld();
    setLog(t.store, t.org, t.world.log!);
    t.clock.now = Date.parse('2026-12-02T09:30:00.000Z');
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({
      tasks: [taskRow(t, { pr_missing_since: SINCE }), taskRow(t, { task_id: OTHER })],
      next_before: null,
    }));
    mount(t, [{ path: '/o/:org/w/:wg', element: <TaskListScreen /> }], `/o/${t.org}/w/${t.wg}`, locale);
    await waitFor(() => expect(screen.getAllByTestId('tasks.row')).toHaveLength(2));
    expect(screen.getAllByTestId('tasks.row.no_pr')).toHaveLength(1);
    const marked = screen.getAllByTestId('tasks.row').find((item) => item.getAttribute('data-task') === TASK)!;
    const badge = within(marked).getByTestId('tasks.row.no_pr');
    expect(badge).toHaveTextContent(text);
    expect(badge.getAttribute('title')).toContain(title);
  });
});
