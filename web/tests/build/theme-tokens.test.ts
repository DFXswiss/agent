// U-WEB-theme-tokens (06-web.md sections 12.3 and 12.3a; ADR-906 section 10, work package WM-04): the token list of
// the theme. The light set is the look of the base, colour for colour; both sets keep the contrast of WCAG AA; every
// colour class of the neutral, accent and status scales that a page uses is a token or is the same in both themes on
// purpose; and Tailwind draws the classes with the tokens' custom properties.
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import postcss from 'postcss';
import tailwind from 'tailwindcss';
import colors from 'tailwindcss/colors';
import { describe, expect, it } from 'vitest';
import { THEME_COLOR as APPLIED_THEME_COLOR } from '../../src/core/theme/theme';
import { LIGHT } from '../../src/ui/charts/colors';
import config from '../../tailwind.config';
import {
  BASE_SCOPE,
  baseColor,
  drawn,
  lightOf,
  property,
  sets,
  THEME_KEYS,
  themeBase,
  themeColors,
  triple,
  usesOf,
} from '../../theme/tailwind';
import {
  BASE_BLUE,
  BASE_GRAY,
  KINDS,
  OWN_TOKENS,
  PALETTE_TOKENS,
  SAME,
  THEME_COLOR,
  type Kind,
  type PaletteToken,
} from '../../theme/tokens';

const HEX = /^#[0-9a-f]{6}$/;
const FOUND = sets();

/** The relative luminance of an RGB triple (WCAG 2.2). */
function luminance(value: string): number {
  const [r, g, b] = value.split(' ').map((part) => {
    const channel = Number(part) / 255;
    return channel <= 0.03928 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4;
  }) as [number, number, number];
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contrast(front: string, back: string): number {
  const [light, dark] = [luminance(front), luminance(back)].sort((left, right) => right - left) as [number, number];
  return (light + 0.05) / (dark + 0.05);
}

/** The value of a token in a set, as an RGB triple (a raw hex token is converted). */
function valueOf(set: 'light' | 'dark', name: string): string {
  const value = FOUND[set][property(name)];
  if (value === undefined) throw new Error(`no token ${name}`);
  return value.startsWith('#') ? triple(value) : value;
}

const WHITE = '255 255 255';

/** Text on the surface it stands on: at least 4.5:1 in both themes. */
const TEXT_PAIRS: readonly (readonly [string, readonly string[]])[] = [
  ['text', ['surface', 'surface-page', 'surface-sunken', 'surface-strong']],
  ['text-emphasis', ['surface', 'surface-page', 'surface-sunken', 'surface-strong']],
  ['text-body', ['surface', 'surface-page', 'surface-sunken', 'surface-strong']],
  ['text-muted', ['surface', 'surface-page', 'surface-sunken', 'surface-strong']],
  ['text-subtle', ['surface', 'surface-page', 'surface-sunken']],
  ['accent-text-soft', ['surface']],
  ['accent-text', ['surface', 'surface-page', 'surface-sunken', 'accent-surface']],
  ['accent-text-strong', ['surface', 'accent-surface', 'accent-surface-strong']],
  ['danger-text-soft', ['surface', 'surface-page', 'danger-surface']],
  ['danger-text', ['surface', 'surface-page', 'danger-surface', 'danger-surface-strong']],
  ['danger-text-strong', ['surface', 'danger-surface', 'danger-surface-strong']],
  ['warning-text', ['surface', 'warning-surface', 'warning-surface-strong']],
  ['warning-text-strong', ['surface', 'warning-surface', 'warning-surface-strong']],
  ['warning-text-heavy', ['warning-surface', 'warning-surface-strong']],
  ['caution-text', ['surface', 'caution-surface', 'caution-surface-strong']],
  ['caution-text-strong', ['caution-surface', 'caution-surface-strong']],
  ['success-text-soft', ['surface', 'success-surface']],
  ['success-text', ['surface', 'success-surface', 'success-surface-strong']],
  ['success-text-strong', ['surface', 'success-surface', 'success-surface-strong']],
  ['purple-text', ['purple-surface']],
  ['indigo-text', ['indigo-surface', 'indigo-surface-strong']],
  ['pink-text', ['pink-surface']],
  ['orange-text', ['orange-surface']],
  ['chart-preview-text', ['chart-preview-fill']],
  ['chart-now', ['surface', 'chart-preview-fill']],
];

/** A mark, a ring or a line that carries meaning on its surface: at least 3:1 in both themes. */
const MARK_PAIRS: readonly (readonly [string, readonly string[]])[] = [
  ['focus', ['surface', 'surface-page', 'surface-sunken']],
  ['accent-border-strong', ['surface', 'surface-page']],
  ['border-emphasis', ['surface', 'surface-page']],
  ['mark-closed', ['surface', 'surface-page']],
  ['mark-closed-check', ['mark-closed']],
  ['loader', ['surface-page']],
  ['chart-series-1', ['surface', 'surface-page']],
  ['chart-series-2', ['surface', 'surface-page']],
  ['chart-series-3', ['surface', 'surface-page']],
  ['chart-series-4', ['surface', 'surface-page']],
];

function sources(directory: string): string[] {
  return readdirSync(directory, { withFileTypes: true }).flatMap((entry) => {
    const path = join(directory, entry.name);
    if (entry.isDirectory()) return sources(path);
    return /\.tsx?$/.test(entry.name) ? [path] : [];
  });
}

const SCALES = 'gray|blue|red|amber|yellow|green|purple|indigo|pink|orange';
const UTILITY: Readonly<Record<string, Kind>> = {
  bg: 'bg',
  text: 'text',
  border: 'border',
  divide: 'border',
  outline: 'outline',
  stroke: 'stroke',
  fill: 'fill',
  decoration: 'decoration',
};
const CLASS = new RegExp(
  `(?<![\\w-])(bg|text|border|divide|outline|stroke|fill|decoration)(?:-[trblxy])?-((?:${SCALES})-[0-9]{2,3}|white)(?![\\w-])`,
  'g',
);

/** `kind step` of every colour class of the scales in the sources of the app. */
function usedClasses(): Map<string, string> {
  const used = new Map<string, string>();
  for (const path of sources('src')) {
    for (const match of readFileSync(path, 'utf8').matchAll(CLASS)) {
      // white is a surface only as a background; white text and white lines stand on what stays dark
      if (match[2] === 'white' && match[1] !== 'bg') continue;
      used.set(`${UTILITY[match[1]!]} ${match[2]}`, `${match[1]}-${match[2]}`);
    }
  }
  return used;
}

describe('the token list', () => {
  it('names every token once, with a dark value of six hex digits', () => {
    const names = [...PALETTE_TOKENS, ...OWN_TOKENS].map((token) => token.name);
    expect(new Set(names).size).toBe(names.length);
    for (const name of names) expect(name).toMatch(/^[a-z][a-z0-9-]*$/);
    for (const token of PALETTE_TOKENS) expect(token.dark, token.name).toMatch(HEX);
    for (const token of OWN_TOKENS.filter((own) => own.raw !== true)) {
      expect(
        [token.light, token.dark].every((value) => HEX.test(value)),
        token.name,
      ).toBe(true);
    }
  });

  it('gives a palette step of a kind to one token only', () => {
    const taken = PALETTE_TOKENS.flatMap((token) => usesOf(token).map(([kind, step]) => `${kind} ${step}`));
    expect(new Set(taken).size).toBe(taken.length);
    expect(PALETTE_TOKENS.every((token) => usesOf(token).length > 0)).toBe(true);
    expect(Object.keys(THEME_KEYS)).toEqual([...KINDS]);
  });

  it('keeps the look of the base in the light theme, colour for colour', () => {
    // the base palette: the DFX neutrals and blues, Tailwind's own scales for the status colours, white
    expect(baseColor('gray-600')).toBe(BASE_GRAY[600]);
    expect(baseColor('blue-800')).toBe(BASE_BLUE[800]);
    expect(baseColor('red-800')).toBe(colors.red[800]);
    expect(baseColor('amber-950')).toBe(colors.amber[950]);
    expect(baseColor('white')).toBe('#ffffff');
    expect(baseColor('DEFAULT')).toBe(BASE_GRAY[200]);
    for (const token of PALETTE_TOKENS) {
      for (const [, step] of usesOf(token)) {
        expect(FOUND.light[property(token.name)], `${token.name} ${step}`).toBe(triple(baseColor(step)));
      }
    }
    expect(FOUND.light[property('surface')]).toBe(WHITE);
    expect(FOUND.light[property('surface-page')]).toBe('246 248 252');
    expect(FOUND.light[property('text')]).toBe('11 20 38');
    expect(FOUND.light[property('focus')]).toBe(triple('#1e6ef7'));
  });

  it('writes an own token as a triple and a raw one as it stands', () => {
    expect(FOUND.light[property('mark-closed')]).toBe('11 20 38');
    expect(FOUND.dark[property('mark-closed')]).toBe('201 211 225');
    expect(FOUND.light[property('chart-grid')]).toBe('rgba(0,0,0,0.07)');
    expect(FOUND.dark[property('chart-grid')]).toBe('rgba(255,255,255,0.12)');
    expect(Object.keys(FOUND.light)).toEqual(Object.keys(FOUND.dark));
    expect(Object.keys(FOUND.light)).toHaveLength(PALETTE_TOKENS.length + OWN_TOKENS.length);
  });

  it('refuses a step outside the base palette, a token of two base colours and a colour that is no hex', () => {
    expect(() => baseColor('teal-999')).toThrow('teal-999 is no step of the base palette');
    expect(() => baseColor('nothing-100')).toThrow('no step of the base palette');
    const mixed: PaletteToken = { name: 'mixed', uses: { bg: ['gray-100'], border: ['gray-200'] }, dark: '#000000' };
    expect(() => lightOf(mixed)).toThrow('mixed needs steps of exactly one base colour');
    expect(() => lightOf({ name: 'none', uses: {}, dark: '#000000' })).toThrow('exactly one base colour');
    expect(() => triple('rgb(0,0,0)')).toThrow('is no hex colour');
    expect(triple('#fff')).toBe(WHITE);
    expect(triple('#0B1426')).toBe('11 20 38');
  });

  it('names the surface of each theme as the browser theme colour, the same the client applies', () => {
    expect(triple(THEME_COLOR.light)).toBe(valueOf('light', 'surface'));
    expect(triple(THEME_COLOR.dark)).toBe(valueOf('dark', 'surface'));
    expect(APPLIED_THEME_COLOR).toEqual(THEME_COLOR);
  });

  it('holds the light chart colours a chart falls back to', () => {
    const light = (name: string) => FOUND.light[property(`chart-${name}`)];
    expect(LIGHT.series).toEqual([1, 2, 3, 4].map((position) => light(`series-${position}`)));
    expect([LIGHT.previewFill, LIGHT.previewText, LIGHT.now, LIGHT.axis, LIGHT.grid]).toEqual([
      light('preview-fill'),
      light('preview-text'),
      light('now'),
      light('axis'),
      light('grid'),
    ]);
  });
});

describe('contrast (WCAG AA) in both themes', () => {
  it.each(['light', 'dark'] as const)('text has at least 4.5:1 on its surfaces in the %s theme', (set) => {
    for (const [front, backs] of TEXT_PAIRS) {
      for (const back of backs) {
        expect(contrast(valueOf(set, front), valueOf(set, back)), `${front} on ${back}`).toBeGreaterThanOrEqual(4.5);
      }
    }
  });

  it.each(['light', 'dark'] as const)('marks, rings and lines have at least 3:1 in the %s theme', (set) => {
    for (const [front, backs] of MARK_PAIRS) {
      for (const back of backs) {
        expect(contrast(valueOf(set, front), valueOf(set, back)), `${front} on ${back}`).toBeGreaterThanOrEqual(3);
      }
    }
  });

  it.each(['light', 'dark'] as const)('what stays the same keeps its contrast in the %s theme', (set) => {
    // white text on the solid fills and on the surface that stays dark; the light greys on that surface
    const inverse = valueOf(set, 'surface-inverse');
    expect(contrast(WHITE, inverse)).toBeGreaterThanOrEqual(4.5);
    for (const grey of [100, 200, 300] as const) {
      expect(contrast(triple(BASE_GRAY[grey]), inverse), `gray-${grey}`).toBeGreaterThanOrEqual(4.5);
    }
    for (const solid of [BASE_BLUE[700], colors.red[600], colors.red[700], colors.red[800]]) {
      expect(contrast(WHITE, triple(solid)), solid).toBeGreaterThanOrEqual(4.5);
    }
    // the dark surfaces stay dark, and the page of the dark theme is darker than what lies on it
    expect(luminance(inverse)).toBeLessThan(0.1);
  });

  it('orders the surfaces of the dark theme from the page upwards', () => {
    const order = ['surface-page', 'surface', 'surface-sunken', 'surface-strong'].map((name) =>
      luminance(valueOf('dark', name)),
    );
    expect([...order].sort((left, right) => left - right)).toEqual(order);
    expect(luminance(valueOf('dark', 'text'))).toBeGreaterThan(0.8);
  });
});

describe('the classes of the app', () => {
  it('draws every colour class of the scales with a token, or names it as the same in both themes', () => {
    const tokens = new Set(PALETTE_TOKENS.flatMap((token) => usesOf(token).map(([kind, step]) => `${kind} ${step}`)));
    const same = new Set(SAME);
    const open = [...usedClasses()]
      .filter(([use, name]) => !tokens.has(use) && !same.has(name))
      .map(([, name]) => name);
    expect(open).toEqual([]);
    // the list of what stays the same names only classes the app uses, and nothing a token draws
    const used = new Set(usedClasses().values());
    expect(SAME.filter((name) => !used.has(name))).toEqual([]);
    const drawnByToken = [...usedClasses()].filter(([use]) => tokens.has(use)).map(([, name]) => name);
    expect(SAME.filter((name) => drawnByToken.includes(name))).toEqual([]);
  });
});

describe('the Tailwind theme', () => {
  const extend = themeColors();

  it('maps each kind of class to its token and names every token in the namespace `theme`', () => {
    expect(extend.backgroundColor!.white).toBe(drawn('surface'));
    expect((extend.backgroundColor!.gray as Record<string, string>)['50']).toBe(drawn('surface-page'));
    expect((extend.textColor!.gray as Record<string, string>)['600']).toBe(drawn('text-muted'));
    expect(extend.borderColor!.DEFAULT).toBe(drawn('border'));
    expect((extend.borderColor!.gray as Record<string, string>)['200']).toBe(drawn('border'));
    expect((extend.outlineColor!.blue as Record<string, string>)['700']).toBe(drawn('focus'));
    expect((extend.stroke!.gray as Record<string, string>)['200']).toBe(drawn('border'));
    expect((extend.textDecorationColor!.gray as Record<string, string>)['400']).toBe(drawn('border-control'));
    // light text on a surface that stays dark is no token
    expect((extend.textColor!.gray as Record<string, string>)['100']).toBeUndefined();
    expect(extend.textColor!.white).toBeUndefined();
    const named = extend.colors!.theme as Record<string, string>;
    expect(Object.keys(named)).toEqual([...PALETTE_TOKENS, ...OWN_TOKENS].map((token) => token.name));
    expect(named.surface).toBe('rgb(var(--theme-surface) / <alpha-value>)');
    expect(named['mark-closed']).toBe(drawn('mark-closed'));
    expect(named['chart-grid']).toBe('var(--theme-chart-grid)');
  });

  it('puts the light set on the root and on what keeps the look of the base, the dark set on the dark root', () => {
    const base = themeBase();
    expect(Object.keys(base)).toEqual([
      ':root, .theme-base, .landing-page, .claude-protocol',
      '.theme-base, .landing-page, .claude-protocol',
      ":root[data-theme='dark']",
    ]);
    expect(BASE_SCOPE).toEqual(['.theme-base', '.landing-page', '.claude-protocol']);
    expect(base[':root, .theme-base, .landing-page, .claude-protocol']).toEqual(FOUND.light);
    expect(base['.theme-base, .landing-page, .claude-protocol']).toEqual({ 'color-scheme': 'light' });
    expect(base[":root[data-theme='dark']"]).toEqual({ ...FOUND.dark, 'color-scheme': 'dark' });
  });

  it('builds the classes of the pages with the custom properties', async () => {
    const classes = [
      'bg-white',
      'bg-white/90',
      'bg-gray-50',
      'hover:bg-gray-100',
      'text-gray-600',
      'text-gray-100',
      'text-white',
      'border',
      'border-gray-300',
      'border-l-amber-600',
      'divide-gray-100',
      'outline-blue-700',
      'stroke-gray-200',
      'decoration-gray-400',
      'bg-blue-700',
      'text-red-800',
      'bg-theme-surface',
      'fill-theme-mark-closed',
      'stroke-theme-loader',
      'bg-dfx-navy',
    ];
    const built = await postcss([
      tailwind({ ...config, content: [{ raw: classes.join(' '), extension: 'html' }] }),
    ]).process('@tailwind base; @tailwind utilities;', { from: undefined });
    const css = built.css.replace(/\s+/g, ' ');
    const rule = (selector: string) => css.slice(css.indexOf(`${selector} {`)).split('}')[0]!;
    expect(rule('.bg-white')).toContain('background-color: rgb(var(--theme-surface) / var(--tw-bg-opacity');
    expect(rule('.bg-white\\/90')).toContain('background-color: rgb(var(--theme-surface) / 0.9)');
    expect(rule('.bg-gray-50')).toContain('rgb(var(--theme-surface-page) /');
    expect(rule('.hover\\:bg-gray-100:hover')).toContain('rgb(var(--theme-surface-sunken) /');
    expect(rule('.text-gray-600')).toContain('color: rgb(var(--theme-text-muted) /');
    expect(rule('.border-gray-300')).toContain('border-color: rgb(var(--theme-border-strong) /');
    expect(rule('.border-l-amber-600')).toContain('border-left-color: rgb(var(--theme-warning-border-strong) /');
    expect(rule('.divide-gray-100 > :not([hidden]) ~ :not([hidden])')).toContain('rgb(var(--theme-border-subtle) /');
    expect(rule('.outline-blue-700')).toContain('outline-color: rgb(var(--theme-focus) / 1)');
    expect(rule('.stroke-gray-200')).toContain('stroke: rgb(var(--theme-border) / 1)');
    expect(rule('.decoration-gray-400')).toContain('text-decoration-color: rgb(var(--theme-border-control) / 1)');
    expect(rule('.text-red-800')).toContain('color: rgb(var(--theme-danger-text) /');
    expect(rule('.bg-theme-surface')).toContain('rgb(var(--theme-surface) /');
    expect(rule('.fill-theme-mark-closed')).toContain('fill: rgb(var(--theme-mark-closed) / 1)');
    expect(rule('.stroke-theme-loader')).toContain('stroke: rgb(var(--theme-loader) / 1)');
    // the same in both themes: a solid fill, light text, the landing page's own scale
    expect(rule('.bg-blue-700')).toContain('rgb(30 110 247 /');
    expect(rule('.text-gray-100')).toContain('rgb(238 243 250 /');
    expect(rule('.text-white')).toContain('rgb(255 255 255 /');
    expect(rule('.bg-dfx-navy')).toContain('rgb(10 48 85 /');
    // a border without a colour class is the token `border`
    expect(css).toContain('border-color: rgb(var(--theme-border) / 1)');
    // the two sets
    expect(rule(':root, .theme-base, .landing-page, .claude-protocol')).toContain('--theme-surface: 255 255 255');
    expect(rule(":root[data-theme='dark']")).toContain('--theme-surface: 17 27 46');
    expect(rule(":root[data-theme='dark']")).toContain('color-scheme: dark');
  });
});
