// U-WEB-work-tokens (ADR-906 section 10, "Accessibility": contrast holds in both themes; WM-06): every text pair of the
// work parts has at least 4.5:1 (WCAG AA) and every icon colour at least 3:1 (WCAG 1.4.11) on the surfaces the parts
// stand on, in the light and in the dark set of `theme/tokens.ts`.
import { describe, expect, it } from 'vitest';
import { OWN_TOKENS, THEME_COLOR } from '../../../theme/tokens';

const PAGE = { light: '#f6f8fc', dark: '#0b1426' } as const;
const THEMES = ['light', 'dark'] as const;

function luminance(hex: string): number {
  const channels = [1, 3, 5].map((at) => parseInt(hex.slice(at, at + 2), 16) / 255);
  const [r, g, b] = channels.map((c) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
  return 0.2126 * r! + 0.7152 * g! + 0.0722 * b!;
}

function contrast(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi! + 0.05) / (lo! + 0.05);
}

const token = (name: string) => {
  const found = OWN_TOKENS.find((item) => item.name === name);
  if (found === undefined) throw new Error(`no token ${name}`);
  return found;
};

const PAIRS = [
  'work-todo',
  'work-progress',
  'work-done',
  ...['gray', 'red', 'orange', 'yellow', 'green', 'blue', 'purple', 'pink'].map((c) => `work-${c}`),
];
const ICONS = [
  'work-type-epic',
  'work-type-story',
  'work-type-task',
  'work-type-bug',
  'work-type-subtask',
  'work-priority',
  'work-priority-urgent',
  ...['gray', 'red', 'orange', 'yellow', 'green', 'blue', 'purple', 'pink'].map((c) => `work-${c}-text`),
];

describe('the tokens of the work parts', () => {
  it('measures contrast as WCAG does', () => {
    expect(contrast('#000000', '#ffffff')).toBeCloseTo(21, 5);
    expect(contrast('#ffffff', '#ffffff')).toBe(1);
  });

  it.each(THEMES)('give every text pair at least 4.5:1 in the %s theme', (theme) => {
    for (const pair of PAIRS) {
      const surface = token(`${pair}-surface`)[theme];
      const text = token(`${pair}-text`)[theme];
      expect(contrast(surface, text), pair).toBeGreaterThanOrEqual(4.5);
    }
  });

  it.each(THEMES)('give every icon colour at least 3:1 on the surface and the page in the %s theme', (theme) => {
    for (const name of ICONS) {
      const color = token(name)[theme];
      expect(contrast(color, THEME_COLOR[theme]), `${name} on the surface`).toBeGreaterThanOrEqual(3);
      expect(contrast(color, PAGE[theme]), `${name} on the page`).toBeGreaterThanOrEqual(3);
    }
  });
});
