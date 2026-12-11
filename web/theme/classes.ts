// Which colour classes a text names, and which of them are neither a token's nor decided to be the same in both
// themes (06-web.md section 12.3a; ADR-906 section 10, WM-04). `tests/build/theme-tokens.test.ts` runs `undecided`
// over every source of `src/`, so a new colour class is a decision: a token (`PALETTE_TOKENS`) or the same in both
// themes (`SAME`, with its reason).
//
// A **colour class** is: a colour utility of Tailwind (`COLOUR_UTILITIES`: every theme key of the installed Tailwind
// that holds the colour palette, with the prefixes of its utilities; the test fails when Tailwind has another one),
// then a step of a Tailwind scale (`SCALES`, every scale of `tailwindcss/colors`) or `white` or `black`, with any
// variant in front (`hover:`, `md:`, `placeholder:`, `group-hover:` …) and any opacity behind (`/40`, `/[0.4]`).
//
// An **arbitrary colour** is a colour utility with a value in brackets, unless the value is clearly no colour
// (`arbitraryColours`; the rule fails closed). No colour is: a value with a type hint of Tailwind that excludes a
// colour (`NON_COLOUR_HINTS`: `text-[length:var(--x)]`, `bg-[size:…]`; an `image:` only as an address or a variable,
// `bg-[image:var(--x)]`; not `color:`, `any:`, `shadow:` or an unknown hint); and a value all of whose parts –
// split at `_` and `,` outside brackets – are a number or a length (`14px`, `1.5`, `10%`, `1/2`, `-2px`), a length
// function (`calc(`, `min(`, `max(`, `clamp(`), `url(…)`, or a keyword of `NON_COLOUR_KEYWORDS` for that utility
// (`inset` and `none` of a shadow; the positions and sizes of a background). Everything else is a colour: a hex
// value, a colour function (`rgb(`, `hsl(`, `oklch(`, `color-mix(` …), a colour name (`red`), `theme(…)`, a gradient
// (it holds colours), and `var(…)` without a type hint – a variable that is no colour gets its hint
// (`text-[length:var(--x)]`). So `text-[14px]`, `border-[3px]`, `ring-[3px]`, `stroke-[1.5]`, `from-[10%]`,
// `bg-[url(x.svg)]` and `shadow-[0_1px_2px]` are none, and `bg-[red]`, `text-[var(--x)]` and `shadow-[0_0_0_1px_red]`
// are.
//
// Not read at all: the keywords `transparent`, `current` and `inherit`, which name no colour of their own; the
// landing page's own scale `dfx` (06-web.md section 2.4a), which takes no part in the theme; the namespace `theme`,
// whose classes are the tokens themselves; and colours that are no class (an SVG attribute, a style, a canvas call).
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
// a step ends where no letter, digit or hyphen follows: an opacity (`/40`, `/[0.4]`) may follow and is not part of it
const CLASS = new RegExp(String.raw`(?<![\w-])(${PREFIXES})-(${STEP})(?![\w-])`, 'g');
const ARBITRARY = new RegExp(String.raw`(?<![\w-])(${PREFIXES})-\[([^\]\s]+)\]`, 'g');

/** The type hints of Tailwind 3.4 that say a bracket value is no colour: every hint of its type map but `color`,
 *  `any` and `lookup`, which say nothing about it, and `shadow`, whose value may hold a colour. A value hinted as an
 *  `image` is none only when it is an address or a variable (`IMAGE_WITHOUT_COLOUR`): a gradient holds colours. */
export const NON_COLOUR_HINTS: readonly string[] = [
  'url',
  'image',
  'length',
  'percentage',
  'position',
  'generic-name',
  'family-name',
  'number',
  'line-width',
  'absolute-size',
  'relative-size',
  'size',
];

const IMAGE_WITHOUT_COLOUR = /^image:(?:url|image-set|var)\(/;

/** The keywords a utility takes in brackets that are no colour, per theme key: the parts of a shadow that are no
 *  length, and the positions, sizes and repeats of a background. */
export const NON_COLOUR_KEYWORDS: Readonly<Record<string, readonly string[]>> = {
  boxShadowColor: ['inset', 'none'],
  backgroundColor: ['center', 'top', 'bottom', 'left', 'right', 'cover', 'contain', 'auto', 'none'],
};

const HINT = /^([a-z-]+):/;
const NUMBER = /^[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)(?:\/[0-9]+)?[a-z%]*$/;
const NO_COLOUR_FUNCTION = /^(?:calc|min|max|clamp|url)\(.*\)$/;

/** The parts of a bracket value: split at `_` and `,` outside brackets. */
export function parts(value: string): string[] {
  const found: string[] = [];
  let depth = 0;
  let part = '';
  for (const char of value) {
    if (char === '(') depth += 1;
    if (char === ')') depth -= 1;
    if ((char === '_' || char === ',') && depth === 0) {
      found.push(part);
      part = '';
    } else part += char;
  }
  return [...found, part].filter((text) => text !== '');
}

/** Whether the bracket value of a utility of `themeKey` is clearly no colour (module comment). */
export function noColour(themeKey: string, value: string): boolean {
  const hint = HINT.exec(value)?.[1];
  if (hint === 'image') return IMAGE_WITHOUT_COLOUR.test(value);
  if (hint !== undefined) return NON_COLOUR_HINTS.includes(hint);
  const keywords = NON_COLOUR_KEYWORDS[themeKey] ?? [];
  const found = parts(value);
  return (
    found.length > 0 &&
    found.every((part) => NUMBER.test(part) || NO_COLOUR_FUNCTION.test(part) || keywords.includes(part))
  );
}

/** Every colour class `text` names, in its order (a class named twice is there twice). */
export function colourClasses(text: string): ColourClass[] {
  return [...text.matchAll(CLASS)].map((match) => ({
    name: `${match[1]}-${match[2]}`,
    themeKey: KEY_OF_PREFIX.get(match[1]!)!,
    step: match[2]!,
  }));
}

/** Every colour utility of `text` with a bracket value that is not clearly no colour (`noColour`), as written
 *  (without variants). */
export function arbitraryColours(text: string): string[] {
  return [...text.matchAll(ARBITRARY)]
    .filter((match) => !noColour(KEY_OF_PREFIX.get(match[1]!)!, match[2]!))
    .map((match) => match[0]);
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
 * arbitrary colour that is not on `same`; each once, the classes first.
 */
export function undecided(
  text: string,
  uses: Set<string> = tokenUses(),
  same: Readonly<Record<string, string>> = SAME,
): string[] {
  const open = colourClasses(text)
    .filter((found) => !isTokenClass(found, uses) && !Object.hasOwn(same, found.name))
    .map((found) => found.name);
  const arbitrary = arbitraryColours(text).filter((found) => !Object.hasOwn(same, found));
  return [...new Set([...open, ...arbitrary])];
}
