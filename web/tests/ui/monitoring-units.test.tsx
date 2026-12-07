// U-WEB-monitoring-units: the value formatters of the monitoring screen (`ui/screens/monitoring/units.ts`) with the
// active locale - the axis ticks of a chart (hours and minutes, with the date beyond a day) and the units of the CPU
// health charts (CPU-HEALTH: busy share, pressure in percent, load).
import { renderHook } from '@testing-library/react';
import type { ReactNode } from 'react';
import { describe, expect, it } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { I18nProvider } from '../../src/ui/i18n';
import { useUnits } from '../../src/ui/screens/monitoring/units';

const wrapper = ({ children }: { readonly children: ReactNode }) => (
  <I18nProvider value={createI18n('en')}>{children}</I18nProvider>
);

describe('monitoring units', () => {
  it('ticks an axis with hours and minutes, and with the date when the chart spans more than a day', () => {
    const { result } = renderHook(() => useUnits(), { wrapper });
    const at = Date.UTC(2026, 11, 7, 13, 45) / 1000;
    const short = result.current.tick(at, 3600);
    const long = result.current.tick(at, 7 * 86_400);
    expect(short).toMatch(/^\d{2}:45$/);
    expect(long).toMatch(/\d{2}\D\d{2}/);
    expect(long).not.toBe(short);
    // the same span again uses the kept format and gives the same text
    expect(result.current.tick(at, 3600)).toBe(short);
  });

  it('formats the units of the CPU health charts', () => {
    const { result } = renderHook(() => useUnits(), { wrapper });
    expect(result.current.of('ratio')(0.5)).toBe(result.current.percent(0.5));
    expect(result.current.of('psi')(25)).toBe(result.current.psi(25));
    expect(result.current.of('load')(1.25)).toBe('1.25');
  });
});
