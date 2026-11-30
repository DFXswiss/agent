import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { Meter } from '../../src/ui/design/Meter';
import type { DesignTone } from '../../src/ui/design/Ring';

afterEach(cleanup);

describe('Meter', () => {
  it('clamps both bounds and exposes the selected tone', () => {
    const view = render(<Meter value={-0.2} label="Capacity" tone="warn" />);
    const meter = screen.getByRole('meter', { name: 'Capacity' });
    expect(meter.getAttribute('aria-valuenow')).toBe('0');
    expect((meter.querySelector('.dw-value') as HTMLElement).style.width).toBe('0%');
    expect(meter.dataset.tone).toBe('warn');
    const tones: DesignTone[] = ['ok', 'warn', 'bad', 'idle', 'primary'];
    for (const tone of tones) {
      view.rerender(<Meter value={1.2} label="Capacity" tone={tone} />);
      expect(meter.getAttribute('aria-valuenow')).toBe('100');
      expect((meter.querySelector('.dw-value') as HTMLElement).style.width).toBe('100%');
      expect(meter.dataset.tone).toBe(tone);
    }
  });
});
