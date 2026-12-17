// U-WEB-task-board (06-web.md section 5.1a): hub-owned attention values select the board column and every hub
// situation has its fixed, accessible status mark. Missing attention is loading, never a client-derived state.
import { fireEvent, render, screen } from '@testing-library/react';
import type { ReactNode } from 'react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

const cardRenders = vi.hoisted(() => [] as string[]);
vi.mock('../../src/ui/screens/tasks/StatusMark', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../src/ui/screens/tasks/StatusMark')>();
  const ActualStatusMark = actual.StatusMark;
  return {
    ...actual,
    StatusMark: (props: Parameters<typeof actual.StatusMark>[0]) => {
      const taskId = (props.row as { readonly task_id?: string }).task_id;
      if (taskId !== undefined) cardRenders.push(taskId);
      return <ActualStatusMark {...props} />;
    },
  };
});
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

afterEach(() => {
  cardRenders.length = 0;
  vi.unstubAllGlobals();
});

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
          <TaskBoard items={[a, b]} from={0} setsize={2} />
        </MemoryRouter>
      </I18nProvider>,
    );
    cardRenders.length = 0;
    view.rerender(
      <I18nProvider value={i18n}>
        <MemoryRouter>
          <TaskBoard
            items={[{ ...a }, { ...b, attention: record('b', { overview: 'working', situation: 'stuck' }) }]}
            from={0}
            setsize={2}
          />
        </MemoryRouter>
      </I18nProvider>,
    );
    expect(cardRenders).toEqual(['b']);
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
    // the five states of the design (ring and word) follow the hub's situation and overview: the merge situation, then
    // the overview the hub names
    const overviewOf = (situation: (typeof situations)[number]) =>
      situation === 'working' || situation === 'paused'
        ? 'working'
        : situation === 'todo' || situation === 'stuck'
          ? 'no_agent'
          : 'waiting';
    const expected = { merge: 'Waiting for merge', waiting: 'Waiting', working: 'Running', no_agent: 'No agent' };
    const view = render(wrap(<StatusMark row={row} attention={undefined} testId="mark" />));
    expect(screen.getByTestId('mark')).toHaveTextContent('Loading…');
    expect(screen.getByTestId('mark').querySelector('svg')).toBeNull();
    for (const situation of situations) {
      const overview = overviewOf(situation);
      view.rerender(
        wrap(<StatusMark row={row} attention={record(situation, { situation, overview })} testId="mark" />),
      );
      const status = situation === 'merge' ? 'merge' : overview;
      expect(screen.getByTestId('mark')).toHaveAttribute('data-situation', situation);
      expect(screen.getByTestId('mark')).toHaveAttribute('data-status', status);
      expect(screen.getByTestId('mark').querySelector('svg')).toHaveAttribute('aria-hidden', 'true');
      // the ring of the state: the merge mark, else the ring of its kind (waiting, working, idle)
      const ring = { merge: 'merge', waiting: 'wait', working: 'work', no_agent: 'idle' }[status];
      expect(screen.getByTestId('mark').querySelector('svg')).toHaveAttribute('data-ring', ring);
      expect(screen.getByTestId('mark')).toHaveTextContent(expected[status]);
      const color = status === 'waiting' ? '#eab308' : status === 'no_agent' ? '#8d98aa' : '#1e6ef7';
      expect(screen.getByTestId('mark').innerHTML).toContain(color);
      const circles = [...screen.getByTestId('mark').querySelectorAll('circle')];
      const dash = circles.find((circle) => circle.hasAttribute('stroke-dasharray'))?.getAttribute('stroke-dasharray');
      expect(dash).toBe(
        status === 'no_agent'
          ? '2.4 2.3'
          : status === 'working'
            ? '9.42 37.70'
            : status === 'waiting'
              ? '18.85 37.70'
              : undefined,
      );
    }
    view.rerender(
      wrap(<StatusMark row={row} attention={record('closed', { overview: null, situation: null })} testId="mark" />),
    );
    expect(screen.getByTestId('mark')).toHaveAttribute('data-situation', 'closed');
    expect(screen.getByTestId('mark')).toHaveAttribute('data-state', 'working');
    expect(screen.getByTestId('mark')).toHaveTextContent('Finished');
    // the disc and its check are tokens of the theme (`theme/tokens.ts`): dark on light, light on dark
    expect(screen.getByTestId('mark').querySelector('circle')).toHaveClass('fill-theme-mark-closed');
    expect(screen.getByTestId('mark').querySelector('path')).toHaveClass('stroke-theme-mark-closed-check');
  });

  it('names the state with a word and draws no chip, frame or dot', () => {
    render(
      wrap(<StatusMark row={row} attention={record('m', { situation: 'merge', overview: 'waiting' })} testId="mark" />),
    );
    const mark = screen.getByTestId('mark');
    expect(mark.className).not.toMatch(/\b(border|rounded-full|bg-)/);
    expect(mark.querySelector('svg')).toHaveAttribute('aria-hidden', 'true');
  });
});
