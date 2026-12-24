// The colour tokens of the web client (06-web.md section 12.3a; ADR-906 section 10, work package WM-04): every colour
// of an app page that differs between the light and the dark theme is one semantic token with a light and a dark
// value. This file is the one list; `theme/tailwind.ts` turns it into the stylesheet's custom properties
// (`--theme-<name>`) and into the Tailwind theme, and `tests/build/theme-tokens.test.ts` checks it.
//
// - A **palette token** takes over classes the pages already use. The classes in `src/` keep their Tailwind names
//   (`tailwind.config.ts`), so a token names per kind of utility the palette steps it stands for (`uses`): the token
//   `text-muted` is what `text-gray-600` draws. Its light value is the value of that step on the base – it is read
//   from the base palette, never written here – so the light theme is the look the app had before the theme, colour
//   for colour. Only the dark value is new.
// - An **own token** has no class on the base (a chart on the canvas, a drawn mark): it names both values. A `raw`
//   one is written into the stylesheet as it stands, for code that reads a colour with `getComputedStyle`.
// - Every token is also a Tailwind colour of the namespace `theme` (`bg-theme-surface`, `text-theme-danger-text`,
//   `fill-theme-mark-closed`): new parts are drawn with these names.
//
// What is not a token is the same in both themes, on purpose: a solid fill under white text (`bg-blue-700`,
// `bg-red-700`, …) and the marks in the status colours (`SAME`), light text on a surface that stays dark
// (`text-white`, `text-gray-100` … `text-gray-400`), and everything of a part with a look of its own – the landing
// page (`dfx`), the page "Claude Code" (`ui/task-tabs/terminal/theme.ts`).

/** The DFX neutrals: the Tailwind `gray` scale of the base (06-web.md section 12.3a). */
export const BASE_GRAY = {
  50: '#f6f8fc',
  100: '#eef3fa',
  200: '#dde5f0',
  300: '#c5d0de',
  400: '#8d98aa',
  500: '#5f6b7a',
  600: '#566174',
  700: '#3b4658',
  800: '#1d2a3d',
  900: '#0b1426',
  950: '#051426',
} as const;

/** The `blue` scale of the base: `bg-blue-700` is the primary button (#1e6ef7, 4.55:1 with white), `text-blue-800`
 *  link text (#0b57cf, 6.4:1 on white and 6.1:1 on gray-50). */
export const BASE_BLUE = {
  50: '#e6f0ff',
  100: '#d4e5ff',
  200: '#b3d1ff',
  300: '#5fa8ff',
  400: '#3d8bfa',
  500: '#1e6ef7',
  600: '#1e6ef7',
  700: '#1e6ef7',
  800: '#0b57cf',
  900: '#0a4080',
  950: '#081e3a',
} as const;

/** The kinds of utility a palette token takes over: `bg-*`, `text-*`, `border-*` (with `divide-*`, which Tailwind
 *  reads from the border colours), `outline-*`, `stroke-*`, `fill-*` and `decoration-*`. */
export const KINDS = ['bg', 'text', 'border', 'outline', 'stroke', 'fill', 'decoration'] as const;
export type Kind = (typeof KINDS)[number];

export interface PaletteToken {
  readonly name: string;
  /** Per kind the palette steps the token stands for (`gray-600`, `white`); all of one token have one base value. */
  readonly uses: Partial<Readonly<Record<Kind, readonly string[]>>>;
  readonly dark: string;
}

export interface OwnToken {
  readonly name: string;
  readonly light: string;
  readonly dark: string;
  /** Written into the stylesheet as it stands (any CSS colour) instead of as an RGB triple. */
  readonly raw?: true;
}

const bg = (step: string, name: string, dark: string): PaletteToken => ({ name, uses: { bg: [step] }, dark });
const text = (step: string, name: string, dark: string): PaletteToken => ({ name, uses: { text: [step] }, dark });
const border = (step: string, name: string, dark: string): PaletteToken => ({ name, uses: { border: [step] }, dark });

export const PALETTE_TOKENS: readonly PaletteToken[] = [
  // the dark values of the surfaces, texts and lines are the prototype's near-black neutral greys (theme-dark.css of
  // the DFX Work design: bg #111214, surface #1a1b1e, surface-2 #232428, border #2c2d31, text #ececee / #a1a1a8 /
  // #8e8e96)
  // surfaces: the page, what lies on it (header, navigation, cards, sheets, menus), and their steps
  bg('white', 'surface', '#1a1b1e'),
  bg('gray-50', 'surface-page', '#111214'),
  bg('gray-100', 'surface-sunken', '#232428'),
  bg('gray-200', 'surface-strong', '#2c2d31'),
  bg('gray-400', 'surface-mark', '#7c7d85'),
  // toasts, tooltips and command blocks stay dark (06-web.md section 12.3a): a step lighter, so they stand out
  bg('gray-900', 'surface-inverse', '#2c2d31'),
  // text on a surface, from the strongest to the quietest
  text('gray-900', 'text', '#ececee'),
  text('gray-800', 'text-emphasis', '#dcdce0'),
  text('gray-700', 'text-body', '#c4c4ca'),
  text('gray-600', 'text-muted', '#a1a1a8'),
  text('gray-500', 'text-subtle', '#8e8e96'),
  // lines: `border` is also the colour of a border without a colour class (Tailwind's default)
  border('gray-100', 'border-subtle', '#232428'),
  { name: 'border', uses: { border: ['gray-200', 'DEFAULT'], stroke: ['gray-200'] }, dark: '#2c2d31' },
  border('gray-300', 'border-strong', '#3a3b40'),
  { name: 'border-control', uses: { border: ['gray-400'], decoration: ['gray-400'] }, dark: '#6a6b73' },
  border('gray-900', 'border-emphasis', '#ececee'),
  // the accent: links, the active entry, chosen and informing parts
  bg('blue-50', 'accent-surface', '#1b2841'),
  bg('blue-100', 'accent-surface-strong', '#163766'),
  bg('blue-200', 'accent-surface-heavy', '#1d4580'),
  text('blue-700', 'accent-text-soft', '#6aa5ff'),
  text('blue-800', 'accent-text', '#7db3ff'),
  text('blue-900', 'accent-text-strong', '#a9cdff'),
  border('blue-200', 'accent-border-subtle', '#1d4580'),
  border('blue-300', 'accent-border', '#2f66b8'),
  // `decoration`: the underline of a pressed choice (the situation chips of `screens/home/Overview.tsx`)
  {
    name: 'accent-border-strong',
    uses: { border: ['blue-700'], stroke: ['blue-600'], decoration: ['blue-700'] },
    dark: '#4d94ff',
  },
  // the focus ring (06-web.md section 12.3): always visible, 3:1 against the surface it stands on
  { name: 'focus', uses: { outline: ['blue-700'] }, dark: '#6aa5ff' },
  // danger: errors, refusals, destructive acts
  bg('red-50', 'danger-surface', '#2d1215'),
  bg('red-100', 'danger-surface-strong', '#45171c'),
  text('red-700', 'danger-text-soft', '#fca5a5'),
  text('red-800', 'danger-text', '#fca5a5'),
  text('red-900', 'danger-text-strong', '#fecaca'),
  border('red-200', 'danger-border-subtle', '#5c1f24'),
  border('red-300', 'danger-border', '#7f2a30'),
  border('red-700', 'danger-border-strong', '#f87171'),
  // warning: something waits for a person or runs out
  bg('amber-50', 'warning-surface', '#2b1d08'),
  bg('amber-100', 'warning-surface-strong', '#3d2a0c'),
  text('amber-800', 'warning-text', '#fcd34d'),
  text('amber-900', 'warning-text-strong', '#fde68a'),
  text('amber-950', 'warning-text-heavy', '#fef3c7'),
  border('amber-200', 'warning-border-faint', '#4d3610'),
  border('amber-300', 'warning-border-subtle', '#6b4a12'),
  border('amber-400', 'warning-border', '#92660f'),
  border('amber-500', 'warning-border-medium', '#d97706'),
  border('amber-600', 'warning-border-strong', '#f59e0b'),
  border('amber-700', 'warning-border-heavy', '#fbbf24'),
  // caution: a quieter warning
  bg('yellow-50', 'caution-surface', '#2a2408'),
  bg('yellow-100', 'caution-surface-strong', '#3a310b'),
  text('yellow-800', 'caution-text', '#fde047'),
  text('yellow-900', 'caution-text-strong', '#fef08a'),
  border('yellow-300', 'caution-border', '#6b5a10'),
  // success: done, passed, connected
  bg('green-50', 'success-surface', '#0d2417'),
  bg('green-100', 'success-surface-strong', '#12331f'),
  text('green-700', 'success-text-soft', '#86efac'),
  text('green-800', 'success-text', '#86efac'),
  text('green-900', 'success-text-strong', '#bbf7d0'),
  border('green-200', 'success-border-subtle', '#1c4a2d'),
  border('green-300', 'success-border', '#26633c'),
  border('green-700', 'success-border-strong', '#4ade80'),
  // the four further families of marks and badges (model families, kinds, roles)
  bg('purple-100', 'purple-surface', '#2e1a47'),
  text('purple-900', 'purple-text', '#e9d5ff'),
  border('purple-300', 'purple-border', '#5b3a8a'),
  border('purple-600', 'purple-border-strong', '#c084fc'),
  bg('indigo-50', 'indigo-surface', '#171b3d'),
  bg('indigo-100', 'indigo-surface-strong', '#1f2552'),
  text('indigo-900', 'indigo-text', '#c7d2fe'),
  border('indigo-600', 'indigo-border-strong', '#818cf8'),
  bg('pink-100', 'pink-surface', '#3d1529'),
  text('pink-900', 'pink-text', '#fbcfe8'),
  border('pink-300', 'pink-border', '#7a2c53'),
  bg('orange-100', 'orange-surface', '#3b1d0b'),
  text('orange-900', 'orange-text', '#fed7aa'),
  border('orange-300', 'orange-border', '#7a3f17'),
];

/** A surface and the text on it as two own tokens `<name>-surface` and `<name>-text`: light surface, light text, dark
 *  surface, dark text. */
function workPairs(pairs: readonly (readonly [string, string, string, string, string])[]): OwnToken[] {
  return pairs.flatMap(([name, lightSurface, lightText, darkSurface, darkText]) => [
    { name: `${name}-surface`, light: lightSurface, dark: darkSurface },
    { name: `${name}-text`, light: lightText, dark: darkText },
  ]);
}

export const OWN_TOKENS: readonly OwnToken[] = [
  // the mark of a closed task (`ui/screens/tasks/StatusMark.tsx`): a filled disc with a check
  { name: 'mark-closed', light: '#0b1426', dark: '#c4c4ca' },
  { name: 'mark-closed-check', light: '#ffffff', dark: '#111214' },
  // the marks of the two kinds of a member's permanent access (`ui/screens/members/AccessParts.tsx`, ADR-1811): a
  // sign-in passkey (a disc) and an agent pairing (a square), the first two chart series, so the split bar reads like a
  // chart; each at least 3:1 on the surface of its theme
  { name: 'access-passkey', light: '#1d4ed8', dark: '#7aa7ff' },
  { name: 'access-agent', light: '#b45309', dark: '#f0a04b' },
  // the fill of the design's ghost button (the organization switch of the header, `shell/header/org-switcher.tsx`):
  // the surface in the light theme, one step lighter than the surface in the dark one (the prototype's `surface-2`
  // under `.btn-ghost` in theme-dark.css), so it stands out from the header as in the prototype
  { name: 'ghost-surface', light: '#ffffff', dark: '#232428' },
  // the letters of the start loader (`ui/app/BootLoader.tsx`)
  { name: 'loader', light: '#072440', dark: '#dcdce0' },
  // the charts (`ui/charts/colors.ts`): canvas and SVG colours, read from the stylesheet when a chart is drawn
  { name: 'chart-series-1', light: '#1d4ed8', dark: '#7aa7ff', raw: true },
  { name: 'chart-series-2', light: '#b45309', dark: '#f0a04b', raw: true },
  { name: 'chart-series-3', light: '#047857', dark: '#34d399', raw: true },
  { name: 'chart-series-4', light: '#7c3aed', dark: '#b794f6', raw: true },
  // two further series for a chart that names its own palette (the six computed cost types of the cost monitoring,
  // `ui/screens/costs/palette.ts`); the charts that cycle the first four keep them
  { name: 'chart-series-5', light: '#0e7490', dark: '#22d3ee', raw: true },
  { name: 'chart-series-6', light: '#be185d', dark: '#f472b6', raw: true },
  { name: 'chart-preview-fill', light: '#eff6ff', dark: '#10294f', raw: true },
  { name: 'chart-preview-text', light: '#1e40af', dark: '#a9cdff', raw: true },
  { name: 'chart-now', light: '#111827', dark: '#ececee', raw: true },
  // uPlot's own defaults in the light theme, so its axes are drawn as before
  { name: 'chart-axis', light: '#000', dark: '#c4c4ca', raw: true },
  { name: 'chart-grid', light: 'rgba(0,0,0,0.07)', dark: 'rgba(255,255,255,0.12)', raw: true },
  // the shared parts of work management (ADR-906 section 10; WM-06, `ui/work/`). Every text pair has at least 4.5:1
  // and every icon colour at least 3:1 on the surface, in both themes (`tests/ui/work/tokens.test.ts`).
  // the lozenge of a status in the colour of its category: to do, in progress, completed
  ...workPairs([
    ['work-todo', '#dde5f0', '#1d2a3d', '#3a3b40', '#ececee'],
    ['work-progress', '#d4e5ff', '#0a4080', '#0a4080', '#d4e5ff'],
    ['work-done', '#dcfce7', '#166534', '#14532d', '#dcfce7'],
  ]),
  // the type icons of the five built-in types, the platform's own pairing of shape and colour
  { name: 'work-type-epic', light: '#4f46e5', dark: '#a5b4fc' },
  { name: 'work-type-story', light: '#0b57cf', dark: '#7db3ff' },
  { name: 'work-type-task', light: '#566174', dark: '#a1a1a8' },
  { name: 'work-type-bug', light: '#dc2626', dark: '#f87171' },
  { name: 'work-type-subtask', light: '#5f6b7a', dark: '#8e8e96' },
  // the priority signal: the lit bars, the fourth level, the unlit bars
  { name: 'work-priority', light: '#566174', dark: '#a1a1a8' },
  { name: 'work-priority-urgent', light: '#dc2626', dark: '#f87171' },
  { name: 'work-priority-off', light: '#c5d0de', dark: '#3a3b40' },
  // the eight colour names of labels (ADR-455 section 3) for avatars, epic badges and own types: a surface and the text
  // on it; the text is also the stroke of an own type's icon
  ...workPairs([
    ['work-gray', '#e5e9f0', '#374151', '#2c2d31', '#dcdce0'],
    ['work-red', '#fee2e2', '#991b1b', '#5c1f24', '#fecaca'],
    ['work-orange', '#ffedd5', '#9a3412', '#5a2a0e', '#fed7aa'],
    ['work-yellow', '#fef9c3', '#854d0e', '#4a3d0b', '#fef08a'],
    ['work-green', '#dcfce7', '#166534', '#14532d', '#bbf7d0'],
    ['work-blue', '#dbeafe', '#1e40af', '#1d3a6e', '#bfdbfe'],
    ['work-purple', '#f3e8ff', '#6b21a8', '#3b1d5e', '#e9d5ff'],
    ['work-pink', '#fce7f3', '#9d174d', '#5a1a3a', '#fbcfe8'],
  ]),
];

const SOLID = 'a solid fill under white text or a mark in a status colour';
const ON_DARK = 'light text on a surface that stays dark (toasts, tooltips, the dark task page, the landing page)';

/**
 * The colour classes that are the same in both themes on purpose (module comment), each with its reason; a class is
 * named without its variants and its opacity. `tests/build/theme-tokens.test.ts` runs `undecided` of
 * `theme/classes.ts` over every source of `src/` and fails for a colour class – any colour utility of Tailwind with
 * a step of any Tailwind scale or `white` or `black`, whatever its variant or opacity – that is neither a token's nor
 * listed here, and for a colour utility with a value in brackets that is not clearly no colour and is not listed
 * here as written (the rule of `arbitraryColours` in `theme/classes.ts`: a length, a number, an address, a
 * non-colour type hint and a listed keyword are none; everything else, also a variable without a type hint, is a
 * colour). So a new colour is a decision: a token, or the same in both themes. The test also fails for an entry no
 * source uses and for an entry a token draws.
 */
export const SAME: Readonly<Record<string, string>> = {
  'bg-blue-700': SOLID,
  'bg-blue-800': SOLID,
  'bg-red-600': SOLID,
  'bg-red-700': SOLID,
  'bg-red-800': SOLID,
  'bg-green-600': SOLID,
  'bg-amber-500': SOLID,
  'bg-yellow-500': SOLID,
  'text-gray-50': ON_DARK,
  'text-gray-100': ON_DARK,
  'text-gray-200': ON_DARK,
  'text-gray-300': ON_DARK,
  'text-gray-400': ON_DARK,
  'text-white': 'text on a solid fill and on a surface that stays dark',
  'border-white': 'a light line on the landing page and on the dark task page, which keep their own look',
  'bg-black': 'the dimming backdrop behind a sheet (`ui/responsive/Sheet.tsx`), dark in both themes',
};

/** The surface of each theme as the browser's `theme-color` (`surface` of the list above, as hex). */
export const THEME_COLOR = { light: '#ffffff', dark: '#1a1b1e' } as const;
