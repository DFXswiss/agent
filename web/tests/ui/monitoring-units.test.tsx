// U-WEB-ui-monitoring-units: the axis ticks of the monitoring charts (06-web.md section 9.1) in the active locale and
// the browser's time zone – hours and minutes on the 24-hour clock, the date beyond a day, the seconds on an axis shorter
// than five minutes – and their formats made once
// per locale, time zone and span; and the units of the CPU health charts (CPU-HEALTH: busy share, pressure in percent,
// load).
import { renderHook } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import type { Locale } from '../../src/core/i18n/locale';
import { I18nProvider } from '../../src/ui/i18n';
import { SHORT_AXIS, useUnits } from '../../src/ui/screens/monitoring/units';

const units = (locale: Locale) =>
  renderHook(() => useUnits(), {
    wrapper: ({ children }: { readonly children: ReactNode }) => (
      <I18nProvider value={createI18n(locale)}>{children}</I18nProvider>
    ),
  }).result.current;

/** 4 December 2026, 13:05 on the clock of the browser's time zone, in unix seconds. */
const AT = new Date(2026, 11, 4, 13, 5).getTime() / 1000;
const HOUR = 3600;
const DAY = 86_400;

afterEach(() => {
  vi.restoreAllMocks();
});

describe('axis ticks of the monitoring charts', () => {
  it('names hours and minutes on the 24-hour clock, and the day too beyond a span of a day', () => {
    const en = units('en');
    expect(en.tick(AT, HOUR)).toBe('13:05');
    expect(en.tick(AT, DAY)).toBe('13:05');
    expect(en.tick(AT, DAY + 1)).toBe('12/04, 13:05');
    const de = units('de');
    expect(de.tick(AT, HOUR)).toBe('13:05');
    expect(de.tick(AT, 7 * DAY)).toBe('04.12., 13:05');
  });

  it('names the seconds on an axis shorter than five minutes, so the ends of a short job differ', () => {
    const en = units('en');
    // a job of 50 s within one minute: both ends and every tick between them read apart
    expect([en.tick(AT + 5, 50), en.tick(AT + 55, 50)]).toEqual(['13:05:05', '13:05:55']);
    expect(en.tick(AT + 30, SHORT_AXIS - 1)).toBe('13:05:30');
    expect(units('de').tick(AT + 30, 120)).toBe('13:05:30');
    // from five minutes on, the axis of the wide chart stays as it was: hours and minutes
    expect(en.tick(AT + 30, SHORT_AXIS)).toBe('13:05');
    expect(en.tick(AT + 30, HOUR)).toBe('13:05');
  });

  it('makes each format once per locale, time zone and kind of span', async () => {
    // a fresh module, so no earlier test has filled its cache (without a provider the locale is English)
    vi.resetModules();
    const fresh = await import('../../src/ui/screens/monitoring/units');
    const made = vi.spyOn(Intl, 'DateTimeFormat');
    const en = renderHook(() => fresh.useUnits()).result.current;
    en.tick(AT, 30 * DAY);
    en.tick(AT + 60, 2 * DAY);
    en.tick(AT + 120, 3 * DAY);
    en.tick(AT, HOUR);
    const long = made.mock.calls.filter(([, options]) => options?.day === '2-digit' && options.hour === '2-digit');
    expect(long).toHaveLength(1);
    const before = made.mock.calls.length;
    en.tick(AT, 30 * DAY);
    en.tick(AT, HOUR);
    expect(made.mock.calls.length).toBe(before);
  });
});

describe('units of the CPU health charts', () => {
  it('formats the busy share, the pressure and the load', () => {
    const en = units('en');
    expect(en.of('ratio')(0.5)).toBe(en.percent(0.5));
    expect(en.of('psi')(25)).toBe(en.psi(25));
    expect(en.of('load')(1.25)).toBe('1.25');
  });
});
