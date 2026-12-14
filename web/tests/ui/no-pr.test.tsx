// U-WEB-no-pr (task list, contracts/changes/DRAFT-PR.md): a task the hub names `no_pr_at` for carries the badge
// "No PR" ("kein PR") once the list's clock reaches it – a control below the row's link that shows what it means and
// that time on a press (C7: by keyboard and by touch, no tooltip); before that time and for every other task there is
// none.
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { setLog } from '../../src/core/store/slices/orgs';
import { TaskListScreen } from '../../src/ui/screens/tasks/TaskListScreen';
import { taskRow, taskWorld } from '../core/tasks/world';
import { mount, TASK } from './chat-world';

const OTHER = '0190f000-0000-7000-8000-000000000002';
const LATER = '0190f000-0000-7000-8000-000000000003';
const DUE = '2026-12-02T09:10:00.000Z';

describe('the "No PR" badge', () => {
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
    expect(screen.getAllByTestId('tasks.row.no_pr')).toHaveLength(1);
    const marked = screen.getAllByTestId('tasks.row').find((item) => item.getAttribute('data-task') === TASK)!;
    const badge = within(marked).getByTestId('tasks.row.no_pr');
    expect(badge).toHaveTextContent(text);
    // a control below the row's link, never inside it and no tooltip: a press shows what it means and since when
    expect(badge.closest('a')).toBeNull();
    expect(within(marked).getByRole('link').querySelector('button')).toBeNull();
    expect(badge).not.toHaveAttribute('title');
    const toggle = within(marked).getByTestId('tasks.row.no_pr.toggle');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(within(marked).getByTestId('tasks.row.no_pr.panel')).toBeEmptyDOMElement();
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(within(marked).getByTestId('tasks.row.no_pr.panel').textContent).toContain(explanation);
    expect(within(marked).getByTestId('tasks.row.no_pr.panel').textContent).toMatch(/\d{2}:\d{2}\)$/);
  });
});
