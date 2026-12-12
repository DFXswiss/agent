// The token list (`tokens.ts`) as Tailwind takes it (06-web.md section 12.3a; ADR-906 section 10, WM-04):
// - `themeColors`: per kind of utility the palette steps that are tokens, each drawn with its custom property, and
//   the namespace `theme` with every token under its own name;
// - `themeBase`: the two sets of custom properties. The light set is on the root and on every part that keeps the
//   look of the base (`BASE_SCOPE`); the dark set is on the root while it carries `data-theme="dark"`, which only
//   the client sets (`ui/theme/useTheme.ts`) and only while the hub has work management switched on.
// A value is an RGB triple (`11 20 38`), so the opacity forms of Tailwind keep working (`bg-white/90`); a `raw` token
// is written as it stands.
import colors from 'tailwindcss/colors';
import {
  BASE_BLUE,
  BASE_GRAY,
  KINDS,
  OWN_TOKENS,
  PALETTE_TOKENS,
  type Kind,
  type OwnToken,
  type PaletteToken,
} from './tokens.ts';

/** The custom property of a token. */
export const property = (name: string): string => `--theme-${name}`;

/** What a class of a token draws: the token's property with Tailwind's opacity. */
export const drawn = (name: string): string => `rgb(var(${property(name)}) / <alpha-value>)`;

/** The parts that keep the look of the base in both themes: the public landing page (06-web.md section 2.4a), the
 *  page "Claude Code" of a task with its text protocol (KONZEPT E-43), and whatever names `theme-base` itself. */
export const BASE_SCOPE = ['.theme-base', '.landing-page', '.claude-protocol'] as const;

type Scale = Readonly<Record<string, unknown>>;

/** Tailwind's own scales, read one by one (reading all of them at once touches its renamed ones, which warn). */
const SCALES = colors as unknown as Readonly<Record<string, Scale | undefined>>;

/** The value of a palette step on the base (`gray-600`, `white`, `DEFAULT`: the border without a colour class). */
export function baseColor(step: string): string {
  if (step === 'white') return '#ffffff';
  if (step === 'DEFAULT') return BASE_GRAY[200];
  const [scale, shade] = step.split('-') as [string, string];
  const own: Scale | undefined = scale === 'gray' ? BASE_GRAY : scale === 'blue' ? BASE_BLUE : SCALES[scale];
  const found = own?.[shade];
  if (typeof found !== 'string') throw new Error(`theme: ${step} is no step of the base palette`);
  return found;
}

/** Every step a palette token stands for, with its kind. */
export const usesOf = (token: PaletteToken): readonly (readonly [Kind, string])[] =>
  KINDS.flatMap((kind) => (token.uses[kind] ?? []).map((step) => [kind, step] as const));

/** The light value of a palette token: the base value of its steps, which must all be one colour. */
export function lightOf(token: PaletteToken): string {
  const values = new Set(usesOf(token).map(([, step]) => baseColor(step)));
  if (values.size !== 1) throw new Error(`theme: ${token.name} needs steps of exactly one base colour`);
  return [...values][0]!;
}

/** `#0b1426` (or `#fff`) as the RGB triple `11 20 38`. */
export function triple(hex: string): string {
  const digits = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(hex)?.[1];
  if (digits === undefined) throw new Error(`theme: ${hex} is no hex colour`);
  const full = digits.length === 3 ? [...digits].map((digit) => digit + digit).join('') : digits;
  return [0, 2, 4].map((at) => Number.parseInt(full.slice(at, at + 2), 16)).join(' ');
}

export interface Sets {
  readonly light: Readonly<Record<string, string>>;
  readonly dark: Readonly<Record<string, string>>;
}

const written = (token: OwnToken, value: string): string => (token.raw === true ? value : triple(value));

/** The two sets of custom properties, in the order of the token list. */
export function sets(palette: readonly PaletteToken[] = PALETTE_TOKENS, own: readonly OwnToken[] = OWN_TOKENS): Sets {
  const light: Record<string, string> = {};
  const dark: Record<string, string> = {};
  for (const token of palette) {
    light[property(token.name)] = triple(lightOf(token));
    dark[property(token.name)] = triple(token.dark);
  }
  for (const token of own) {
    light[property(token.name)] = written(token, token.light);
    dark[property(token.name)] = written(token, token.dark);
  }
  return { light, dark };
}

type Colors = Record<string, string | Record<string, string>>;

/** The Tailwind theme key of each kind. */
export const THEME_KEYS: Readonly<Record<Kind, string>> = {
  bg: 'backgroundColor',
  text: 'textColor',
  border: 'borderColor',
  outline: 'outlineColor',
  stroke: 'stroke',
  fill: 'fill',
  decoration: 'textDecorationColor',
};

/** `theme.extend` of the Tailwind configuration: the token classes per theme key, and the namespace `theme`. */
export function themeColors(
  palette: readonly PaletteToken[] = PALETTE_TOKENS,
  own: readonly OwnToken[] = OWN_TOKENS,
): Record<string, Colors> {
  const extend: Record<string, Colors> = { colors: { theme: {} } };
  const named = extend.colors!.theme as Record<string, string>;
  for (const token of palette) {
    named[token.name] = drawn(token.name);
    for (const [kind, step] of usesOf(token)) {
      const target = (extend[THEME_KEYS[kind]] ??= {});
      const [scale, shade] = step.split('-');
      if (shade === undefined) target[step] = drawn(token.name);
      else ((target[scale!] ??= {}) as Record<string, string>)[shade] = drawn(token.name);
    }
  }
  for (const token of own) {
    named[token.name] = token.raw === true ? `var(${property(token.name)})` : drawn(token.name);
  }
  return extend;
}

/** The base styles of the theme: the light set, the dark set, and the browser's own parts (form controls, scroll
 *  bars) in the scheme of each. */
export function themeBase(found: Sets = sets()): Record<string, Record<string, string>> {
  return {
    [[':root', ...BASE_SCOPE].join(', ')]: { ...found.light },
    [BASE_SCOPE.join(', ')]: { 'color-scheme': 'light' },
    ":root[data-theme='dark']": { ...found.dark, 'color-scheme': 'dark' },
  };
}
