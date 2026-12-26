// U-WEB-task-board (06-web.md section 5.1a): the hub's task state (`work_state`, the five states of the DFX Work
// design) selects the board column; a row the hub names no state for stands in none. The client derives no
// state.
import { fireEvent, render, screen } from '@testing-library/react';
import type { ReactNode } from 'react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

const cardRenders = vi.hoisted(() => [] as string[]);
// a board card renders its title with the task's key: counting those renders counts the cards drawn again
vi.mock('../../src/ui/work/TaskName', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../src/ui/work/TaskName')>();
  const ActualKey = actual.TaskKey;
  return {
    ...actual,
    TaskKey: (props: Parameters<typeof actual.TaskKey>[0]) => {
      const taskId = (props.row as { readonly task_id?: string }).task_id;
      if (taskId !== undefined) cardRenders.push(taskId);
      return <ActualKey {...props} />;
    },
  };
});
import { createI18n } from '../../src/core/i18n';
import type { WorkState } from '../../src/core/tasks/workStates';
import type { TaskRow } from '../../src/core/store/slices/tasks';
import { I18nProvider } from '../../src/ui/i18n';
import type { TaskItemData } from '../../src/ui/screens/tasks/TaskItem';
import { TaskBoard } from '../../src/ui/screens/tasks/TaskTable';
import { TaskCardTable } from '../../src/ui/screens/tasks/TaskCardTable';
import { record } from '../core/attention/rows';

const wrap = (node: ReactNode) => <I18nProvider value={createI18n('en')}>{node}</I18nProvider>;
const item = (id: string, state: WorkState | null): TaskItemData => ({
  org: 'o',
  row: { task_id: id, last_activity_at: '2026-11-21T12:00:00.000Z', state: 'working' } as TaskRow,
  title: { status: 'verified', text: id },
  owner: 'Ada',
  workgroup: 'Default',
  now: Date.parse('2026-11-21T12:00:00.000Z'),
  attention: record(id, { work_state: state, situation: state === 'working' ? 'working' : 'todo' }),
});

afterEach(() => {
  cardRenders.length = 0;
  vi.unstubAllGlobals();
});

describe('task board presentation', () => {
  it('starts on the first non-empty phone column and keeps a column the person chose', () => {
    vi.stubGlobal(
      'matchMedia',
      vi.fn(() => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() })),
    );
    const working = item('working-task', 'working');
    const view = render(
      wrap(
        <MemoryRouter>
          <TaskBoard items={[]} positions={[]} setsize={0} />
        </MemoryRouter>,
      ),
    );
    // without a row the first of the five states
    expect(screen.getByTestId('tasks.board.column.merge')).toBeInTheDocument();
    view.rerender(
      wrap(
        <MemoryRouter>
          <TaskBoard items={[working]} positions={[1]} setsize={1} />
        </MemoryRouter>,
      ),
    );
    expect(screen.getByTestId('tasks.board.column.working')).toBeInTheDocument();
    expect(screen.queryByTestId('tasks.board.column.merge')).toBeNull();
    // no number of the loaded window per column: without the hub's figure the column names none (rule E-58)
    expect(screen.queryByTestId('tasks.board.count.working')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'No agent' }));
    expect(screen.getByTestId('tasks.board.column.noagent')).toBeInTheDocument();
    view.rerender(
      wrap(
        <MemoryRouter>
          <TaskBoard items={[item('waiting-task', 'waiting'), working]} positions={[1, 2]} setsize={2} />
        </MemoryRouter>,
      ),
    );
    expect(screen.getByTestId('tasks.board.column.noagent')).toBeInTheDocument();
    expect(screen.queryByTestId('tasks.board.column.waiting')).toBeNull();
    // a row the hub names no state for stands in no column
    view.rerender(
      wrap(
        <MemoryRouter>
          <TaskBoard items={[item('unknown', null)]} positions={[1]} setsize={1} />
        </MemoryRouter>,
      ),
    );
    expect(screen.queryByTestId('tasks.board.card')).toBeNull();
  });

  it("names the hub's tasks per state in each column, not the rows of the loaded window", () => {
    vi.stubGlobal(
      'matchMedia',
      vi.fn(() => ({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() })),
    );
    // one loaded row of "Running", but the hub counts 1 234 running tasks and 7 waiting ones for the list
    const counts = { merge: 0, waiting: 7, working: 1234, noagent: 2, done: 40 } as const;
    render(
      wrap(
        <MemoryRouter>
          <TaskBoard items={[item('working-task', 'working')]} positions={[1]} setsize={1} counts={counts} />
        </MemoryRouter>,
      ),
    );
    expect(screen.getByTestId('tasks.board.count.working')).toHaveTextContent(/^1,234$/);
    expect(screen.getByTestId('tasks.board.count.waiting')).toHaveTextContent(/^7$/);
    expect(screen.getByTestId('tasks.board.count.merge')).toHaveTextContent(/^0$/);
    expect(screen.getByTestId('tasks.board.count.done')).toHaveTextContent(/^40$/);
  });

  it("gives the board card's window focus target a visible focus outline", () => {
    vi.stubGlobal(
      'matchMedia',
      vi.fn(() => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() })),
    );
    render(
      wrap(
        <MemoryRouter>
          <TaskBoard items={[item('working-task', 'working')]} positions={[1]} setsize={1} />
        </MemoryRouter>,
      ),
    );
    const target = screen.getAllByTestId('tasks.board.card')[0]!.closest('[data-key]');
    expect(target).toHaveAttribute('tabindex', '-1');
    expect(target).toHaveClass('focus-visible:outline', 'focus-visible:outline-2', 'focus-visible:outline-blue-700');
  });

  it('heads the time column "Since" with the time the task waits since (Home\'s "Waiting for you")', () => {
    const waiting = {
      ...item('w', 'waiting'),
      attention: { ...record('w', { work_state: 'waiting', situation: 'answer' }), since: '2026-11-20T08:00:00.000Z' },
    };
    const view = render(
      wrap(
        <MemoryRouter>
          <TaskCardTable items={[waiting]} card={false} since />
        </MemoryRouter>,
      ),
    );
    const headers = () => screen.getAllByRole('columnheader').map((header) => header.textContent);
    expect(headers()).toEqual(expect.arrayContaining(['Since']));
    expect(headers()).not.toContain('Last activity');
    expect(screen.getByTestId('tasks.row.activity').querySelector('time')).toHaveAttribute(
      'datetime',
      '2026-11-20T08:00:00.000Z',
    );
    view.rerender(
      wrap(
        <MemoryRouter>
          <TaskCardTable items={[waiting]} card={false} owner />
        </MemoryRouter>,
      ),
    );
    expect(headers()).toEqual(expect.arrayContaining(['Last activity']));
    // the person of Home's lists under the prototype's word
    expect(headers()).toEqual(expect.arrayContaining(['Person']));
    expect(headers()).not.toContain('Owner');
    expect(screen.getByTestId('tasks.row.activity').querySelector('time')).toHaveAttribute(
      'datetime',
      '2026-11-21T12:00:00.000Z',
    );
  });

  it('opens the task in the preview dialog when the board offers the choice', () => {
    const onSelect = vi.fn();
    render(
      wrap(
        <MemoryRouter>
          <TaskBoard items={[item('a', 'waiting')]} positions={[1]} setsize={1} onSelect={onSelect} />
        </MemoryRouter>,
      ),
    );
    const card = screen.getByTestId('tasks.board.card');
    expect(card.tagName).toBe('BUTTON');
    expect(card).toHaveAttribute('aria-haspopup', 'dialog');
    fireEvent.click(card);
    expect(onSelect).toHaveBeenCalledWith('a');
  });

  it('re-renders only the board card whose item changed', () => {
    vi.stubGlobal(
      'matchMedia',
      vi.fn(() => ({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() })),
    );
    const a = item('a', 'waiting');
    const b = item('b', 'working');
    const i18n = createI18n('en');
    const view = render(
      <I18nProvider value={i18n}>
        <MemoryRouter>
          <TaskBoard items={[a, b]} positions={[1, 2]} setsize={2} />
        </MemoryRouter>
      </I18nProvider>,
    );
    cardRenders.length = 0;
    view.rerender(
      <I18nProvider value={i18n}>
        <MemoryRouter>
          <TaskBoard
            items={[{ ...a }, { ...b, attention: record('b', { work_state: 'working', situation: 'stuck' }) }]}
            positions={[1, 2]}
            setsize={2}
          />
        </MemoryRouter>
      </I18nProvider>,
    );
    expect(cardRenders).toEqual(['b']);
  });
});
