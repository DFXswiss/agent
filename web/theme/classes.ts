// Which colour classes a text names, and which of them are neither a token's nor decided to be the same in both
// themes (06-web.md section 12.3a; ADR-906 section 10, WM-04). `tests/build/theme-tokens.test.ts` runs `undecided`
// over every source of `src/`, so a new colour class is a decision: a token (`PALETTE_TOKENS`) or the same in both
// themes (`SAME`, with its reason).
//
// A **colour class** is: a colour utility of Tailwind (`COLOUR_UTILITIES`: every theme key of the installed Tailwind
// that holds the colour palette, with the prefixes of its utilities; the test fails when Tailwind has another one),
// then a step of a Tailwind scale (`SCALES`, every scale of `tailwindcss/colors`) or `white` or `black`, with any
// variant in front (`hover:`, `md:`, `placeholder:`, `group-hover:` …) and any opacity behind (`/40`, `/[0.4]`). An
// **arbitrary colour** is a colour utility with a value in brackets that names a colour (`bg-[#fff]`,
// `text-[rgb(0_0_0)]`). Not a colour class: the keywords `transparent`, `current` and `inherit`, which name no
// colour of their own; the landing page's own scale `dfx` (06-web.md section 2.4a), which takes no part in the theme;
// and the namespace `theme`, whose classes are the tokens themselves.
import { THEME_KEYS, usesOf } from './tailwind.ts';
import { PALETTE_TOKENS, SAME, type PaletteToken } from './tokens.ts';

/** The theme keys of Tailwind 3.4 that hold the colour palette, each with the prefixes of its utilities. */
export const COLOUR_UTILITIES: Readonly<Record<string, readonly string[]>> = {
  accentColor: ['accent'],
  backgroundColor: ['bg'],
  borderColor: [
    'border',
    'border-x',
    'border-y',
    'border-s',
    'border-e',
    'border-t',
    'border-r',
    'border-b',
    'border-l',
  ],
  boxShadowColor: ['shadow'],
  caretColor: ['caret'],
  divideColor: ['divide'],
  fill: ['fill'],
  gradientColorStops: ['from', 'via', 'to'],
  outlineColor: ['outline'],
  placeholderColor: ['placeholder'],
  ringColor: ['ring'],
  ringOffsetColor: ['ring-offset'],
  stroke: ['stroke'],
  textColor: ['text'],
  textDecorationColor: ['decoration'],
};

/** Every colour scale of Tailwind 3.4 (`tailwindcss/colors` without its renamed ones). */
export const SCALES = [
  'slate',
  'gray',
  'zinc',
  'neutral',
  'stone',
  'red',
  'orange',
  'amber',
  'yellow',
  'lime',
  'green',
  'emerald',
  'teal',
  'cyan',
  'sky',
  'blue',
  'indigo',
  'violet',
  'purple',
  'fuchsia',
  'pink',
  'rose',
] as const;

/** The colours without a scale. */
export const PLAIN = ['white', 'black'] as const;

export interface ColourClass {
  /** The class without its variants and its opacity (`border-l-amber-600`, `bg-white`). */
  readonly name: string;
  /** The theme key of its utility (`borderColor`). */
  readonly themeKey: string;
  /** Its step (`amber-600`, `white`). */
  readonly step: string;
}

const KEY_OF_PREFIX = new Map(
  Object.entries(COLOUR_UTILITIES).flatMap(([themeKey, prefixes]) => prefixes.map((prefix) => [prefix, themeKey])),
);
// the longest prefix first, so `ring-offset-…` is not read as `ring-…` and `border-l-…` not as `border-…`
const PREFIXES = [...KEY_OF_PREFIX.keys()].sort((left, right) => right.length - left.length).join('|');
const STEP = `(?:${SCALES.join('|')})-[0-9]{2,3}|${PLAIN.join('|')}`;
const OPACITY = String.raw`(?:\/(?:[0-9]{1,3}|\[[^\]\s]+\]))?`;
const CLASS = new RegExp(String.raw`(?<![\w-])(${PREFIXES})-(${STEP})${OPACITY}(?![\w-])`, 'g');
const ARBITRARY = new RegExp(String.raw`(?<![\w-])(?:${PREFIXES})-\[([^\]\s]+)\]`, 'g');
const NAMES_A_COLOUR = /#[0-9a-f]{3,8}(?![0-9a-z])|rgba?\(|hsla?\(|^color:/i;

/** Every colour class `text` names, in its order (a class named twice is there twice). */
export function colourClasses(text: string): ColourClass[] {
  return [...text.matchAll(CLASS)].map((match) => ({
    name: `${match[1]}-${match[2]}`,
    themeKey: KEY_OF_PREFIX.get(match[1]!)!,
    step: match[2]!,
  }));
}

/** Every colour utility of `text` with an arbitrary value that names a colour, as written (without variants). */
export function arbitraryColours(text: string): string[] {
  return [...text.matchAll(ARBITRARY)].filter((match) => NAMES_A_COLOUR.test(match[1]!)).map((match) => match[0]);
}

/** The theme keys a token's use of a kind draws: `border` also draws the lines between items (`divide-*`), which
 *  Tailwind reads from the border colours. */
const keysOf = (themeKey: string): readonly string[] =>
  themeKey === 'borderColor' ? ['borderColor', 'divideColor'] : [themeKey];

/** `<theme key> <step>` of everything the tokens of `palette` draw. */
export function tokenUses(palette: readonly PaletteToken[] = PALETTE_TOKENS): Set<string> {
  return new Set(
    palette.flatMap((token) =>
      usesOf(token).flatMap(([kind, step]) => keysOf(THEME_KEYS[kind]).map((themeKey) => `${themeKey} ${step}`)),
    ),
  );
}

/** Whether a token draws the class. */
export const isTokenClass = (found: ColourClass, uses: Set<string> = tokenUses()): boolean =>
  uses.has(`${found.themeKey} ${found.step}`);

/**
 * What `text` names that nobody decided: every colour class that is neither a token's nor on `same`, and every
 * arbitrary colour; each once, in the order of the text.
 */
export function undecided(
  text: string,
  uses: Set<string> = tokenUses(),
  same: Readonly<Record<string, string>> = SAME,
): string[] {
  const open = colourClasses(text)
    .filter((found) => !isTokenClass(found, uses) && !Object.hasOwn(same, found.name))
    .map((found) => found.name);
  return [...new Set([...open, ...arbitraryColours(text)])];
}
