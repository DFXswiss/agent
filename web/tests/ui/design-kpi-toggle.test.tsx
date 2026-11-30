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
});
