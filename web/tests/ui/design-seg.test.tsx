import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { Seg } from '../../src/ui/design/Seg';

afterEach(cleanup);

describe('Seg', () => {
  it('moves the knob and reports option changes', () => {
    const change = vi.fn();
    const options = [
      { key: 'situation', label: 'Situation', testId: 'design.seg.situation' },
      { key: 'person', label: 'Person', testId: 'design.seg.person' },
    ] as const;
    render(<Seg options={options} value="person" onChange={change} label="Group by" />);
    const knob = screen.getByTestId('design.seg').querySelector('.dw-knob') as HTMLElement;
    expect(knob.style.transform).toBe('translateX(100%)');
    expect(screen.getByTestId('design.seg.person').getAttribute('aria-pressed')).toBe('true');
    fireEvent.click(screen.getByTestId('design.seg.situation'));
    expect(change).toHaveBeenCalledWith('situation');
  });

  it('supports an empty option list and an unknown value', () => {
    const { rerender } = render(<Seg options={[]} value="missing" onChange={() => undefined} label="Empty" />);
    expect(screen.getByTestId('design.seg').querySelector('.dw-knob')).toBeNull();
    const options = [{ key: 'only', label: 'Only', testId: 'design.seg.only' }] as const;
    rerender(<Seg options={options} value={'missing' as 'only'} onChange={() => undefined} label="One" />);
    expect((screen.getByTestId('design.seg').querySelector('.dw-knob') as HTMLElement).style.transform).toBe(
      'translateX(0%)',
    );
  });
});
