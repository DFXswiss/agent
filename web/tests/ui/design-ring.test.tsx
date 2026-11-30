import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { Ring, type DesignTone } from '../../src/ui/design/Ring';

afterEach(cleanup);

describe('Ring', () => {
  it('renders every tone, optional text and values clamped to the unit interval', () => {
    const tones: DesignTone[] = ['ok', 'warn', 'bad', 'idle', 'primary'];
    const view = render(<Ring tone="ok" value={-1} />);
    const ring = screen.getByTestId('design.ring');
    expect(ring.querySelector('.dw-arc')?.getAttribute('stroke-dasharray')).toBe('0 1');
    for (const tone of tones) {
      view.rerender(<Ring tone={tone} value={2} label="Ready" meta="now" />);
      expect(ring.dataset.tone).toBe(tone);
      expect(ring.querySelector('.dw-arc')?.getAttribute('stroke-dasharray')).toBe('1 1');
    }
    expect(ring.textContent).toBe('Readynow');
  });
});
