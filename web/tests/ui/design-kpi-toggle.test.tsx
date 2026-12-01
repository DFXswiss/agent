import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { KpiButton, KpiToggle } from '../../src/ui/design/KpiToggle';

afterEach(cleanup);

describe('KPI controls', () => {
  it('keeps the home tile button semantics and content together', () => {
    const click = vi.fn();
    render(
      <KpiButton variant="tile" active onClick={click} dataCount={3} testId="home.tile">
        <b>3</b>
        <span>Running</span>
        <span>An agent works on them</span>
      </KpiButton>,
    );
    const tile = screen.getByTestId('home.tile');
    expect(tile).toHaveAttribute('type', 'button');
    expect(tile).toHaveAttribute('aria-pressed', 'true');
    expect(tile).toHaveAttribute('data-count', '3');
    expect(tile.className).toBe('dw-card dw-kpi dw-on');
    expect(tile).toHaveTextContent('3RunningAn agent works on them');
    fireEvent.click(tile);
    expect(click).toHaveBeenCalledOnce();
  });

  it('selects and clears actual compact task counters', () => {
    const change = vi.fn();
    const items = [
      { key: 'todo', label: 'To do', count: '–', testId: 'counter.todo', dataCount: '' },
      { key: 'done', label: 'Done', count: '2', testId: 'counter.done', dataCount: '2' },
    ] as const;
    const view = render(
      <KpiToggle items={items} active="todo" onChange={change} label="Status" testId="counter.group" />,
    );
    expect(screen.getByRole('group', { name: 'Status' })).toBe(screen.getByTestId('counter.group'));
    expect(screen.getByTestId('counter.group').className).toBe('flex flex-wrap gap-2');
    expect(screen.getByTestId('counter.todo')).toHaveAttribute('data-count', '');
    expect(screen.getByTestId('counter.todo')).toHaveTextContent('To do–');
    expect(screen.getByTestId('counter.done')).toHaveTextContent('Done2');
    fireEvent.click(screen.getByTestId('counter.todo'));
    expect(change).toHaveBeenLastCalledWith(null);
    fireEvent.click(screen.getByTestId('counter.done'));
    expect(change).toHaveBeenLastCalledWith('done');
    view.rerender(<KpiToggle items={items} active={null} onChange={change} label="Status" testId="counter.group" />);
    fireEvent.click(screen.getByTestId('counter.todo'));
    expect(change).toHaveBeenLastCalledWith('todo');
  });
});
