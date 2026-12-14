// U-WEB-ui-costs (ADR-1010, 06-web.md sections 9.3 and 12.3a): the stacked course tells every cost type apart - the
// six computed types and the two real ones each get a chart series token of the theme of their own (no status token)
// whose colours differ from the others'
// in the light and in the dark theme, and whose light fallback is the token's light value; a chart draws its series
// with the tokens it names, read from the stylesheet (an RGB triple as `rgb(…)`, a raw token as it stands).
import { renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { COMPUTED_TYPES, REAL_TYPES } from '../../../src/core/costs/costs';
import { tokenColor, useChartColors } from '../../../src/ui/charts/colors';
import { COMPUTED_PALETTE, REAL_PALETTE } from '../../../src/ui/screens/costs/palette';
import { sets, triple } from '../../../theme/tailwind';

const THEMES = sets();
/** A colour of a set as an RGB triple (a raw token is a hex colour). */
const normal = (value: string): string => (value.startsWith('#') ? triple(value) : value);
const valueOf = (theme: 'light' | 'dark', name: string): string | undefined => {
  const value = THEMES[theme][`--theme-${name}`];
  return value === undefined ? undefined : normal(value);
};

afterEach(() => {
  document.documentElement.removeAttribute('style');
});

describe('the colours of the cost types', () => {
  it('give each of the six computed types a token of the theme of its own', () => {
    expect(COMPUTED_PALETTE).toHaveLength(COMPUTED_TYPES.length);
    expect(new Set(COMPUTED_PALETTE.map((token) => token.name)).size).toBe(6);
    expect(REAL_PALETTE).toHaveLength(REAL_TYPES.length);
  });

  it('are chart series tokens, never a token of a status family (06-web.md section 12.3a)', () => {
    expect(COMPUTED_PALETTE.map((token) => token.name)).toEqual([1, 2, 3, 4, 5, 6].map((n) => `chart-series-${n}`));
  });

  it.each(['light', 'dark'] as const)('are six distinct colours in the %s theme', (theme) => {
    const computed = COMPUTED_PALETTE.map((token) => valueOf(theme, token.name));
    expect(computed.every((value) => value !== undefined)).toBe(true);
    expect(new Set(computed).size).toBe(6);
    const real = REAL_PALETTE.map((token) => valueOf(theme, token.name));
    expect(new Set(real).size).toBe(2);
  });

  it("fall back to each token's light value", () => {
    for (const token of COMPUTED_PALETTE) expect(triple(token.light)).toBe(valueOf('light', token.name));
  });
});

describe('the series colours a chart names', () => {
  it('reads a palette token as rgb(), a raw one as it stands, and the light value where the stylesheet names none', () => {
    const style = (values: Record<string, string>) => ({ getPropertyValue: (name: string) => values[name] ?? '' });
    const red = { name: 'danger-border-strong', light: '#b91c1c' };
    expect(tokenColor(style({ '--theme-danger-border-strong': ' 248 113 113 ' }), red)).toBe('rgb(248 113 113)');
    expect(tokenColor(style({ '--theme-danger-border-strong': '#f87171' }), red)).toBe('#f87171');
    expect(tokenColor(style({}), red)).toBe('#b91c1c');
  });

  it('draws the series with the tokens of the chart, the others with the chart tokens', () => {
    document.documentElement.style.setProperty('--theme-chart-series-6', '#f472b6');
    const named = renderHook(() => useChartColors(COMPUTED_PALETTE)).result.current;
    expect(named.series).toEqual(['#1d4ed8', '#b45309', '#047857', '#7c3aed', '#0e7490', '#f472b6']);
    expect(renderHook(() => useChartColors()).result.current.series).toHaveLength(4);
  });
});
