import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { KpiToggle } from '../../src/ui/design/KpiToggle';

afterEach(cleanup);

describe('KpiToggle', () => {
  it('selects another item and clears the selected item', () => {
    const change = vi.fn();
    const items = [
      { key: 'waiting', label: 'Waiting', count: 2, testId: 'design.kpi.waiting' },
      { key: 'working', label: 'Working', count: '3', testId: 'design.kpi.working' },
    ] as const;
    const view = render(<KpiToggle items={items} active="waiting" onChange={change} label="Situation" />);
    expect(screen.getByRole('group', { name: 'Situation' }).className).toBe('dw-kpis');
    expect(screen.getByTestId('design.kpi.waiting').getAttribute('aria-pressed')).toBe('true');
    expect(screen.getByTestId('design.kpi.working').getAttribute('aria-pressed')).toBe('false');
    fireEvent.click(screen.getByTestId('design.kpi.waiting'));
    expect(change).toHaveBeenLastCalledWith(null);
    fireEvent.click(screen.getByTestId('design.kpi.working'));
    expect(change).toHaveBeenLastCalledWith('working');
    view.rerender(<KpiToggle items={items} active={null} onChange={change} label="Situation" />);
    fireEvent.click(screen.getByTestId('design.kpi.waiting'));
    expect(change).toHaveBeenLastCalledWith('waiting');
  });

  it('keeps the compact counter presentation and empty-count sentinel', () => {
    const change = vi.fn();
    render(
      <KpiToggle
        items={[
          { key: 'todo', label: 'To do', count: '–', testId: 'counter.todo', dataCount: '' },
          { key: 'done', label: 'Done', count: '2', testId: 'counter.done', dataCount: '2' },
        ]}
        active={null}
        onChange={change}
        label="Status"
        testId="counter.group"
        variant="counter"
      />,
    );
    expect(screen.getByTestId('counter.group').className).toBe('flex flex-wrap gap-2');
    expect(screen.getByTestId('counter.todo')).toHaveAttribute('data-count', '');
    expect(screen.getByTestId('counter.todo')).toHaveTextContent('To do–');
    expect(screen.getByTestId('counter.done')).toHaveTextContent('Done2');
    fireEvent.click(screen.getByTestId('counter.todo'));
    expect(change).toHaveBeenCalledWith('todo');
  });
});
