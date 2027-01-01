// The card table of the task lists and the preview of a task, given their rows (`TaskCardTable`, `TaskPreview`,
// `TaskPreviewDialog`): every head orders the rows, a row without a value last; the figure of a list ordered by a
// consumption figure; the sentence of an empty table; the pull requests the hub counts; a title that is not read or not
// verifiable; and the badge of an analysis task. The filter card above them sends nothing on Enter.
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import type { ReactNode } from 'react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import type { WorkState } from '../../src/core/tasks/workStates';
import { I18nProvider } from '../../src/ui/i18n';
import { TaskCardList, TaskCardTable } from '../../src/ui/screens/tasks/TaskCardTable';
import { TaskItem, type TaskItemData, TaskPreview, TaskPreviewDialog } from '../../src/ui/screens/tasks/TaskItem';
import { TasksFilterCard } from '../../src/ui/screens/tasks/TasksFilterCard';
import { record } from '../core/attention/rows';
import { taskRow, taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';

const AT = '2026-11-21T12:00:00.000Z';
const CONSUMPTION = {
  equivalent: 2_500_000,
  tokens: 6500,
  value: 1_000_000,
  core_time: null,
  memory_peak: null,
  runtime: 60_000,
};

function item(id: string, state: WorkState | null, changes: Partial<TaskItemData> = {}): TaskItemData {
  return {
    org: 'o',
    row: taskRow({ org: 'o', wg: 'w', me: { id: 'u' } as never }, { task_id: id }),
    title: { status: 'verified', text: id },
    owner: 'Ada',
    workgroup: 'Default',
    now: Date.parse(AT),
    attention: record(id, { work_state: state }),
    ...changes,
  };
}

const show = (node: ReactNode) =>
  render(
    <I18nProvider value={createI18n('en')}>
      <MemoryRouter>{node}</MemoryRouter>
    </I18nProvider>,
  );

describe('the card table of the tasks', () => {
  const order = () => screen.getAllByTestId('tasks.row').map((row) => row.dataset.task);
  const sortBy = (column: string) =>
    fireEvent.click(screen.getAllByTestId('tasks.card-table.sort').find((head) => head.dataset.column === column)!);

  it('orders the rows by workgroup and state, a row without a value last in both directions', async () => {
    const t = await taskWorld();
    const items = [
      item('a', null, { workgroup: 'Research' }),
      item('b', 'done', { workgroup: 'Billing' }),
      item('c', 'merge', { workgroup: 'Default' }),
      item('d', 'working', { workgroup: 'Accounts', attention: undefined }),
    ];
    mountTable(t, <TaskCardTable items={items} showWorkgroup />);
    sortBy('workgroup');
    expect(order()).toEqual(['d', 'b', 'c', 'a']);
    sortBy('workgroup');
    expect(order()).toEqual(['a', 'c', 'b', 'd']);
    // the design's order of the states, the two rows the hub names none for after them
    sortBy('status');
    expect(order()).toEqual(['c', 'b', 'a', 'd']);
    sortBy('status');
    expect(order()).toEqual(['b', 'c', 'a', 'd']);
  });

  it('orders all loaded tasks of a list page by a head, also those its window does not show', async () => {
    const t = await taskWorld();
    const groups = ['Edit', 'Billing', 'Default', 'Research', 'Accounts'];
    const paging = { hasMore: false, loading: false, failed: false, loadMore: vi.fn() };
    const items = groups.map((workgroup, at) => item(`t${at}`, 'working', { workgroup }));
    mountTable(
      t,
      <TaskCardList listId="tasks.overview" items={items} page={1} maxRows={2} paging={paging} showWorkgroup />,
    );
    expect(order()).toEqual(['t0', 't1']);
    sortBy('workgroup');
    expect(order()).toEqual(['t4', 't1']);
    sortBy('workgroup');
    expect(order()).toEqual(['t3', 't0']);
  });

  it('shows the figure a list is ordered by in the rows that have one', async () => {
    const t = await taskWorld();
    const counted = item('a', 'working', { figures: 'tokens' });
    mountTable(
      t,
      <TaskCardTable
        items={[{ ...counted, row: { ...counted.row, consumption: CONSUMPTION } }, item('b', 'working')]}
      />,
    );
    expect(screen.getByRole('columnheader', { name: 'Consumption' })).toBeInTheDocument();
    const cells = screen.getAllByTestId('tasks.card-table.cell').filter((cell) => cell.dataset.column === 'figure');
    expect(within(cells[0]!).getByTestId('tasks.row.figure')).toHaveTextContent('Tokens: 6,500');
    expect(cells[1]).toBeEmptyDOMElement();
  });

  it('says the sentence of an empty table in place of the rows', () => {
    show(<TaskCardTable items={[]} empty="Nothing waits for you." />);
    expect(screen.getByTestId('tasks.card-table.empty')).toHaveTextContent('Nothing waits for you.');
    expect(screen.queryByTestId('tasks.row')).toBeNull();
  });
});

/** `node` on a page of the task world: its keys and names read the store. */
function mountTable(t: TaskWorld, node: ReactNode) {
  mount(t, [{ path: '/', element: <>{node}</> }], '/');
}

describe('the preview of a task', () => {
  it("names the hub's numbers of the linked pull requests, none open while the hub names no open one", async () => {
    const t = await taskWorld();
    const linked = (numbers: { pr_links: number; pr_open?: number }) => {
      const data = item('a', 'merge');
      return <TaskPreview item={{ ...data, row: { ...data.row, ...numbers } }} />;
    };
    mountTable(t, linked({ pr_links: 3, pr_open: 2 }));
    expect(screen.getByTestId('tasks.preview.pulls')).toHaveTextContent(/^3 linked, 2 open$/);
    expect(screen.getByTestId('tasks.preview.pulls')).toHaveAttribute('data-links', '3');
    cleanup();
    mountTable(t, linked({ pr_links: 1 }));
    expect(screen.getByTestId('tasks.preview.pulls')).toHaveTextContent(/^1 linked, 0 open$/);
  });

  it('shows the figure of a list ordered by consumption under the name of the order', async () => {
    const t = await taskWorld();
    const data = item('a', 'working', { figures: 'tokens' });
    mountTable(t, <TaskPreview item={{ ...data, row: { ...data.row, consumption: CONSUMPTION } }} />);
    const figure = screen.getByTestId('tasks.row.figure');
    expect(figure).toHaveTextContent('Tokens: 6,500');
    expect(figure.closest('dd')!.previousElementSibling).toHaveTextContent('Most tokens');
  });

  it.each([
    [{ status: 'missing' }, 'Loading title …'],
    [{ status: 'unverifiable', code: 'signature_invalid' }, 'Unverifiable title (signature_invalid)'],
  ] as const)('names the dialog of a task whose title is %o in words', async (title, words) => {
    const t = await taskWorld();
    const onClose = vi.fn();
    mountTable(t, <TaskPreviewDialog item={item('a', 'waiting', { title })} onClose={onClose} />);
    expect(screen.getByRole('dialog', { name: words })).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('tasks.preview-dialog.cancel'));
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});

describe('the badge of an analysis task', () => {
  it('stands in the row of an analysis task only', async () => {
    const t = await taskWorld();
    const analysis = { scope: 'wg', since: '2026-11-14T12:00:00.000Z', until: AT };
    const data = item('a', 'working');
    mountTable(t, <TaskItem item={{ ...data, row: { ...data.row, analysis } }} />);
    expect(screen.getByTestId('tasks.row.analysis')).toHaveTextContent('Analysis');
    cleanup();
    mountTable(t, <TaskItem item={data} />);
    expect(screen.queryByTestId('tasks.row.analysis')).toBeNull();
  });
});

describe('the filter card of the tasks', () => {
  it('keeps the page on Enter: every field applies on change', () => {
    const nothing = () => undefined;
    const onSearch = vi.fn();
    show(
      <TasksFilterCard
        search="login"
        onSearch={onSearch}
        workgroup=""
        workgroups={[]}
        onWorkgroup={nothing}
        state={null}
        onState={nothing}
        mine={false}
        onMine={nothing}
        active
        onReset={nothing}
      />,
    );
    // false: the default of the event, the load of a new page, is prevented
    expect(fireEvent.submit(screen.getByTestId('tasks.filter-card'))).toBe(false);
    expect(screen.getByTestId('tasks.filter.search')).toHaveValue('login');
    fireEvent.change(screen.getByTestId('tasks.filter.search'), { target: { value: 'logout' } });
    expect(onSearch).toHaveBeenCalledWith('logout');
  });
});
