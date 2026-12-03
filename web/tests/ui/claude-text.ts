// The text a rendered item of the tab "Claude Code" shows, written the way the reference of its look is written
// (`claude-code-look.txt`): one line per terminal line, the columns of the markers and indents as spaces, and every run
// that has a colour, a background or bold in braces – `{success|●} {b|Read}(app.py)`. Colours are named after Claude
// Code's dark theme (`src/ui/task-tabs/terminal/theme.ts`). A row of `●`, `⎿` or `❯` (a marker of `N` columns, `w-[Nch]`)
// puts its content's further lines below the content; `pl-[Nch]` indents its lines; a right-aligned line starts with
// `[right] `. Screen-reader-only text and the input's text area are left out.
import {
  BAR_INACTIVE,
  CLAUDE,
  DIFF_ADDED_SIGN,
  DIFF_REMOVED_SIGN,
  RULE_COLOR,
  THEME,
} from '../../src/ui/task-tabs/terminal/theme';

const NAMES: ReadonlyMap<string, string> = new Map([
  ...Object.entries(CLAUDE).map(([name, hex]) => [hex, name] as [string, string]),
  [BAR_INACTIVE, 'bar'],
  [DIFF_ADDED_SIGN, 'addedSign'],
  [DIFF_REMOVED_SIGN, 'removedSign'],
  [RULE_COLOR, 'rule'],
  ['#000000', 'black'],
]);

interface Style {
  readonly color: string | null;
  readonly background: string | null;
  readonly bold: boolean;
}

interface Run {
  readonly text: string;
  readonly style: Style;
}

type Line = Run[];

const PLAIN: Style = { color: null, background: null, bold: false };
const BLOCK = new Set([
  'DIV',
  'P',
  'LI',
  'UL',
  'OL',
  'SECTION',
  'PRE',
  'H1',
  'H2',
  'H3',
  'H4',
  'H5',
  'H6',
  'BLOCKQUOTE',
]);
const SKIPPED = new Set(['TEXTAREA', 'LABEL', 'SCRIPT', 'STYLE']);

/** `#rrggbb` of a CSS colour as jsdom keeps it (`rgb(78, 186, 101)`), else the value. */
function hex(value: string): string {
  const match = /^rgb\((\d+), (\d+), (\d+)\)$/.exec(value);
  if (match === null) return value;
  return `#${[match[1], match[2], match[3]].map((part) => Number(part).toString(16).padStart(2, '0')).join('')}`;
}

const name = (value: string): string | null => (value === '' ? null : (NAMES.get(hex(value)) ?? hex(value)));

function styleOf(element: HTMLElement, outer: Style): Style {
  const color = name(element.style.color);
  const set = name(element.style.background || element.style.backgroundColor);
  // the page's own background is no background of a run
  const background = set === THEME.background ? null : set;
  return {
    color: color ?? outer.color,
    background: background ?? outer.background,
    bold: outer.bold || element.tagName === 'B' || element.tagName === 'STRONG',
  };
}

const columns = (element: Element, prefix: 'w' | 'pl'): number | null => {
  const match = new RegExp(`(?:^|\\s)${prefix}-\\[(\\d+)ch\\]`).exec(element.className);
  return match === null ? null : Number(match[1]);
};

const pad = (count: number): Run => ({ text: ' '.repeat(count), style: PLAIN });

/** The lines of `node`; inline content continues the last line of `lines`. */
function collect(node: Node, style: Style, lines: Line[]): void {
  if (node.nodeType === Node.TEXT_NODE) {
    const parts = (node.textContent ?? '').split('\n');
    parts.forEach((part, index) => {
      if (index > 0) lines.push([]);
      if (part !== '') lines[lines.length - 1]!.push({ text: part, style });
    });
    return;
  }
  if (!(node instanceof HTMLElement) || SKIPPED.has(node.tagName) || node.classList.contains('sr-only')) return;
  if (node.classList.contains('hidden')) return;
  const own = styleOf(node, style);
  if (!BLOCK.has(node.tagName)) {
    for (const child of node.childNodes) collect(child, own, lines);
    return;
  }
  const block = render(node, own);
  if (block.length === 0) return;
  // a block starts on a line of its own, and what follows it on the next one
  if (lines[lines.length - 1]!.length === 0) lines.pop();
  lines.push(...block, []);
}

/** The lines of a block element (module comment). */
function render(element: HTMLElement, style: Style): Line[] {
  const first = element.firstElementChild;
  const width = first === null ? null : columns(first, 'w');
  let out: Line[];
  if (element.classList.contains('flex') && width !== null && first instanceof HTMLElement) {
    // a marker of `width` columns and the content beside it, its further lines below the content
    const marker: Line[] = [[]];
    collect(first, styleOf(first, style), marker);
    const head = marker[0]!;
    const used = head.reduce((sum, run) => sum + [...run.text].length, 0);
    const content: Line[] = [[]];
    for (const child of [...element.childNodes].slice(1)) collect(child, style, content);
    const body = trim(content);
    out = (body.length === 0 ? [[]] : body).map((line, index) =>
      index === 0 ? [...head, ...(used < width ? [pad(width - used)] : []), ...line] : [pad(width), ...line],
    );
  } else {
    const lines: Line[] = [[]];
    for (const child of element.childNodes) collect(child, style, lines);
    out = trim(lines);
  }
  const indent = columns(element, 'pl');
  if (indent !== null) out = out.map((line) => [pad(indent), ...line]);
  if (element.classList.contains('text-right')) out = out.map((line) => [{ text: '[right] ', style: PLAIN }, ...line]);
  return out;
}

/** Without empty lines at the start and the end. */
function trim(lines: Line[]): Line[] {
  const kept = [...lines];
  while (kept.length > 0 && kept[0]!.length === 0) kept.shift();
  while (kept.length > 0 && kept[kept.length - 1]!.length === 0) kept.pop();
  return kept;
}

const label = (style: Style): string =>
  [style.color, style.background === null ? null : `bg=${style.background}`, style.bold ? 'b' : null]
    .filter((part) => part !== null)
    .join(',');

/** One line in the notation of the reference: runs of one style merged, marked in braces, no trailing spaces. */
function written(line: Line): string {
  const merged: { text: string; label: string }[] = [];
  for (const run of line) {
    // the colour of blanks does not show; their background does
    const blank = run.text.trim() === '' && run.style.background === null;
    const key = blank ? '' : label(run.style);
    const last = merged[merged.length - 1];
    if (last !== undefined && last.label === key) last.text += run.text;
    else merged.push({ text: run.text, label: key });
  }
  return merged
    .map((run) => (run.label === '' ? run.text : `{${run.label}|${run.text}}`))
    .join('')
    .replace(/\s+$/, '');
}

/** The text of `element` in the notation of the reference (module comment). */
export function claudeText(element: HTMLElement): string {
  return render(element, styleOf(element, PLAIN)).map(written).join('\n');
}

/** The sections of the reference file: `## name` and the lines below it up to the next section. */
export function sections(text: string): ReadonlyMap<string, string> {
  const out = new Map<string, string>();
  let current: string | null = null;
  let lines: string[] = [];
  const close = () => {
    if (current !== null) out.set(current, lines.join('\n').replace(/\n+$/, ''));
  };
  for (const line of text.split('\n')) {
    if (line.startsWith('## ')) {
      close();
      current = line.slice(3).trim();
      lines = [];
    } else if (current !== null && !line.startsWith('#')) lines.push(line);
  }
  close();
  return out;
}
