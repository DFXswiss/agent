// U-WEB-task-board (06-web.md section 5.1a): hub-owned attention values select the board column and every hub
// situation has its fixed, accessible status mark. Missing attention is loading, never a client-derived state.
import { fireEvent, render, screen } from '@testing-library/react';
import type { ReactNode } from 'react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import type { TaskRow } from '../../src/core/store/slices/tasks';
import { I18nProvider } from '../../src/ui/i18n';
import { StatusMark } from '../../src/ui/screens/tasks/StatusMark';
import type { TaskItemData } from '../../src/ui/screens/tasks/TaskItem';
import { boardColumn, TaskBoard } from '../../src/ui/screens/tasks/TaskTable';
import { record } from '../core/attention/rows';

const row = { state: 'working' } as TaskRow;
const wrap = (node: ReactNode) => <I18nProvider value={createI18n('en')}>{node}</I18nProvider>;
const item = (id: string, overview: 'waiting' | 'working' | 'no_agent' | null): TaskItemData => ({
  org: 'o',
  row: { task_id: id, last_activity_at: '2026-11-21T12:00:00.000Z', state: 'working' } as TaskRow,
  title: { status: 'verified', text: id },
  owner: 'Ada',
  workgroup: 'Default',
  now: Date.parse('2026-11-21T12:00:00.000Z'),
  attention: record(id, { overview, situation: overview === 'working' ? 'working' : 'todo' }),
});

afterEach(() => vi.unstubAllGlobals());

describe('task board presentation', () => {
  it('maps only the hub overview value and keeps a missing record out of the board', () => {
    expect(boardColumn(record('waiting', { overview: 'waiting' }))).toBe('waiting');
    expect(boardColumn(record('working', { overview: 'working' }))).toBe('working');
    expect(boardColumn(record('no-agent', { overview: 'no_agent' }))).toBe('no_agent');
    expect(boardColumn(record('closed', { overview: null, situation: null }))).toBe('closed');
    expect(boardColumn(undefined)).toBeNull();
  });

  it('starts on the first non-empty phone column and keeps a column the person chose', () => {
    vi.stubGlobal(
      'matchMedia',
      vi.fn(() => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() })),
    );
    const working = item('working-task', 'working');
    const view = render(
      wrap(
        <MemoryRouter>
          <TaskBoard items={[]} from={0} setsize={0} />
        </MemoryRouter>,
      ),
    );
    expect(screen.getByTestId('tasks.board.column.waiting')).toBeInTheDocument();
    view.rerender(
      wrap(
        <MemoryRouter>
          <TaskBoard items={[working]} from={0} setsize={1} />
        </MemoryRouter>,
      ),
    );
    expect(screen.getByTestId('tasks.board.column.working')).toBeInTheDocument();
    expect(screen.queryByTestId('tasks.board.column.waiting')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'No agent (0)' }));
    expect(screen.getByTestId('tasks.board.column.no_agent')).toBeInTheDocument();
    view.rerender(
      wrap(
        <MemoryRouter>
          <TaskBoard items={[item('waiting-task', 'waiting'), working]} from={0} setsize={2} />
        </MemoryRouter>,
      ),
    );
    expect(screen.getByTestId('tasks.board.column.no_agent')).toBeInTheDocument();
    expect(screen.queryByTestId('tasks.board.column.waiting')).toBeNull();
  });

  it("gives the board card's window focus target a visible focus outline", () => {
    vi.stubGlobal(
      'matchMedia',
      vi.fn(() => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() })),
    );
    render(
      wrap(
        <MemoryRouter>
          <TaskBoard items={[item('working-task', 'working')]} from={0} setsize={1} />
        </MemoryRouter>,
      ),
    );
    const target = screen.getAllByTestId('tasks.board.card')[0]!.closest('[data-key]');
    expect(target).toHaveAttribute('tabindex', '-1');
    expect(target).toHaveClass('focus-visible:outline', 'focus-visible:outline-2', 'focus-visible:outline-blue-700');
  });

  it('shows every situation and the closed and loading states without hiding the accessible word', () => {
    const situations = [
      'answer',
      'person',
      'merge',
      'decision',
      'working',
      'paused',
      'todo',
      'result',
      'stuck',
    ] as const;
    const view = render(wrap(<StatusMark row={row} attention={undefined} testId="mark" />));
    expect(screen.getByTestId('mark')).toHaveTextContent('Loading…');
    expect(screen.getByTestId('mark').querySelector('svg')).toBeNull();
    for (const situation of situations) {
      view.rerender(wrap(<StatusMark row={row} attention={record(situation, { situation })} testId="mark" />));
      expect(screen.getByTestId('mark')).toHaveAttribute('data-situation', situation);
      expect(screen.getByTestId('mark').querySelector('svg')).toHaveAttribute('aria-hidden', 'true');
      expect(screen.getByTestId('mark')).toHaveTextContent(createI18n('en').t(`attention.overview.${situation}`));
      const color =
        situation === 'working'
          ? '#1e6ef7'
          : situation === 'paused' || situation === 'todo'
            ? '#8d98aa'
            : situation === 'result'
              ? '#16a34a'
              : situation === 'stuck'
                ? '#dc2626'
                : '#eab308';
      expect(screen.getByTestId('mark').innerHTML).toContain(color);
      const circles = [...screen.getByTestId('mark').querySelectorAll('circle')];
      const dash = circles.find((circle) => circle.hasAttribute('stroke-dasharray'))?.getAttribute('stroke-dasharray');
      expect(dash).toBe(
        situation === 'paused' || situation === 'todo'
          ? '2 2'
          : situation === 'working'
            ? '9.42 37.7'
            : situation === 'result' || situation === 'stuck'
              ? undefined
              : '18.85 37.7',
      );
      if (situation === 'stuck') expect(circles[0]).toHaveAttribute('fill', '#dc2626');
    }
    view.rerender(
      wrap(<StatusMark row={row} attention={record('closed', { overview: null, situation: null })} testId="mark" />),
    );
    expect(screen.getByTestId('mark')).toHaveAttribute('data-situation', 'closed');
    expect(screen.getByTestId('mark')).toHaveAttribute('data-state', 'working');
    expect(screen.getByTestId('mark')).toHaveTextContent('Closed');
    expect(screen.getByTestId('mark').innerHTML).toContain('#0b1426');
    expect(screen.getByTestId('mark').querySelector('circle')).toHaveAttribute('fill', '#0b1426');
  });

  it.each(['stuck', 'result'] as const)('renders the %s situation with a decorative SVG mark', (situation) => {
    render(wrap(<StatusMark row={row} attention={record(situation, { situation })} testId="mark" />));
    const mark = screen.getByTestId('mark').querySelector('svg');
    expect(mark).toBeInTheDocument();
    expect(mark).toHaveAttribute('aria-hidden', 'true');
  });
});
