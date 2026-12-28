// The calm-page guard (ADR-796) of the volume gate: every view opened by its route is checked under the large data
// set, once it shows its data (`loaded`) and before anything is expanded, at the desktop size and at the phone size - in both
// volume projects, because `measure` (`budget.ts`) calls `calmCheck` for every id that starts with `route:`:
//
// - C2 height: `document.documentElement.scrollHeight` at most 1385 px (desktop) and 2532 px (phone), not checked for
//   the landing pages of `C2_ACCEPTED` at the sizes it accepts them (both, or the one it names);
// - C3 rows, for every landing page without exception (the owner's decision of 2026-12-18 on release #1560): no list
//   inside `main` with more than 10 rendered, visible direct items (`ul`, `ol`, `tbody`, `[role=list]`,
//   `[role=rowgroup]`, `[data-calm-list]`; the rows of the shared `WindowedList` count by `data-shown`), and no more
//   than 10 siblings that share one `data-testid` and stand in at least three rows (cards without list markup); the
//   same for a list in an open dialog, on every page;
// - no "more" control, on every page and in every open dialog: no button brings further entries of a list ("Load
//   more", "50 more entries – show"; `more-controls.ts`). The texts and the lists in dialogs still open
//   (`tests/scripts/ten-entries/`) are let through until their areas are converted;
// - nothing below a list that brings further rows by itself, on every page and in every open dialog: the rows would
//   push it away while the reader scrolls or tabs to it. Such a list is the last thing of its page, its dialog or its
//   own scroll box; elsewhere it has at most ten entries, or still the form `byHand` (an open place). What stands
//   beside the list or is fixed to the window is not below it;
// - no more than ten entries asked for: a landing page asks no endpoint of the hub for more than it may show
//   (`limit=` of every request it made under its path, `instrumentation` of `budget.ts`), whatever module or variable
//   the number comes from. What is still open stands in the same files (kind `asked`). The signed log of a
//   scope is no list: the client reads it whole to verify it (`WHOLE`);
// - C12 overflow: the document never scrolls sideways (`horizontalOverflow` of `helpers/layout-checks.ts`), and no box
//   inside `main` holds more than it shows sideways, except `pre`, `.xterm`, Markdown and `[data-scroll-ok]`; a line cut
//   with an ellipsis is a visible cut, not a hidden one, and does not count;
// - C7 no milliseconds, C8 no raw state word as the whole text of an element, C9 no UUID (full or shortened) in the
//   visible text of `main` (a collapsed disclosure and `title` attributes are not visible text), except the one full
//   UUID that is the whole text of a place of `C9_ACCEPTED`.
//
// A full-list sub-page (C4: the page a person opens on purpose with "show all n") is no landing page: it may be long
// and list more than 10 items. The guard knows it from the page itself, never from a list of routes: the building
// block `FullListPage` (`src/ui/calm/`) marks its root with `data-calm-page="full-list"`, and only that directory may
// write the marker (`tests/scripts/calm-allow.test.ts`). Such a page is checked for C7, C8, C9, C12, its dialogs and
// "more" controls only and
// recorded with `kind: 'full-list'`; every other route is a landing page.
//
// Like `layout-checks.ts`, each check returns readable problems instead of failing, so one run lists every problem of
// every route. The figures of each view go to `test-results/.volume/calm.jsonl`; the allow-list and the verdict over a
// run are in `calm-allow.ts`.
import { appendFileSync, mkdirSync } from 'node:fs';
import { dirname } from 'node:path';
import type { Page, TestInfo } from '@playwright/test';
import { WEB_DIR } from '../fixtures/env.ts';
import { horizontalOverflow, settled } from '../helpers/layout-checks.ts';
import {
  CALM_ALLOW,
  type CalmFigures,
  type CalmKind,
  type CalmRecord,
  type CalmSize,
  calmFailures,
  calmFile,
} from './calm-allow.ts';
import {
  AREAS,
  openAsked,
  openDialogLists,
  openPlaces,
  type OpenPlace,
  openTexts,
  plain,
  saysMore,
} from './more-controls.ts';

/** The viewport of each size and its largest document height (C2). */
export const CALM: Readonly<
  Record<CalmSize, { readonly width: number; readonly height: number; readonly max: number }>
> = {
  desktop: { width: 1470, height: 923, max: 1385 },
  phone: { width: 390, height: 844, max: 2532 },
};
/** The landing pages that may be taller than C2 allows, each with the decision that accepts it; every other criterion
 *  still applies to them. A key is the view id the volume spec measures: a registered route, or a registered route
 *  with the feature switch it is measured under (`route:/o/:org (start_net_free)`), so the exception reaches exactly
 *  the page its decision names. A decision as text holds at both sizes; one that accepts a single size names it
 *  (`{ reason, only: 'desktop' }`), and C2 still holds at the other. */
export type C2Acceptance = string | { readonly reason: string; readonly only: CalmSize };
export const C2_ACCEPTED: Readonly<Record<string, C2Acceptance>> = {
  'route:/subscriptions': 'ADR-796 section 8 point 6: the two charts stand one below the other in the full width',
  // the hubs of the volume suite have `pulls_one_page` on: every view of the pull requests on one page, each of
  // its lists with at most ten entries (C3 applies to it)
  'route:/o/:org/pulls':
    'ADR-1516 section 12: the one page holds every view of the pull requests, each list with its first ten entries',
  // the two former addresses that lead to that page
  'route:/o/:org/open-pulls':
    'ADR-1516 section 12: the one page holds every view of the pull requests, each list with its first ten entries',
  'route:/o/:org/w/:wg/pulls':
    'ADR-1516 section 12: the one page holds every view of the pull requests, each list with its first ten entries',
  // the start page of net free (`NetFreeScreen`, shown while `start_net_free` is on; `home.spec.ts` measures it under
  // this id; its other form, Home, below). The hubs of the volume suite have every feature on, so it shows the device capacity of ADR-1291 section
  // 1 (its charts open) below the cards of Home. The sub-page of the situations
  // (`route:/o/:org/situation`) is a full list (`FullListPage`, C4), which C2 and C3 do not judge.
  'route:/o/:org (start_net_free)':
    "ADR-1291 section 6: by the owner's order of 2026-12-15 the start page shows the charts of the subscriptions and of the devices open, one below the other",
  // the same page with `start_net_free` off (`HomeScreen`, without the devices): the card "Model availability" shows the
  // same two charts, and for a platform admin the GitHub quota below them
  'route:/o/:org':
    'ADR-1189 section 11: the start page shows the two charts of the subscriptions and the GitHub quota open, one below the other in the full width',
  // the two charts of the platform open at load (ADR-3035 point 4, the owner's order of 2026-12-26), since #3758 one
  // below the other: the second chart's card (162 px) on the 1 340 px of `tr-8fd0cb603556`; the phone keeps C2
  'route:/platform/fleet': {
    reason:
      'ADR-3757 point 9: the two charts of the platform stand one below the other in the full width, about 1 502 px on the desktop',
    only: 'desktop',
  },
  // the course per bucket and the models, since #3758 one below the other: 1 302 px before, 1 584 px after on the
  // desktop in the measuring rig of #3758; the phone keeps C2. Closing the course card by default is the one means that
  // would keep C2 (one row per list instead of three, `OVERVIEW_ROWS`, would save only about 170 px). It is not taken:
  // the course is the page's only chart, open as the chart card of the prototype's page "Costs" (the DFX Work design,
  // 06-web.md section 12.3a), and ADR-3757 point 9 puts the rule before C2
  'route:/o/:org/costs': {
    reason:
      'ADR-3757 point 9: the course of the costs stands in the full width with the models below it, about 1 584 px on the desktop',
    only: 'desktop',
  },
};

/** Whether C2 is accepted for the view `id` at `size` (`C2_ACCEPTED`). */
export function c2Accepted(id: string, size: CalmSize): boolean {
  if (!Object.hasOwn(C2_ACCEPTED, id)) return false;
  const acceptance = C2_ACCEPTED[id]!;
  return typeof acceptance === 'string' || acceptance.only === size;
}
/** Why the title of a subscription may be an ID (C9). */
const NAMELESS =
  'ADR-1892 section 6c: a subscription whose address does not open in this browser is named by its record ID';
/** The places that may show one full UUID (C9), each with the decision that accepts it; a key is the test id of the
 *  element that shows it. The exception reaches a place only while the UUID is its whole text: a shortened one, a second
 *  one or one within another text stays a finding, and so does a UUID anywhere else. */
export const C9_ACCEPTED: Readonly<Record<string, string>> = {
  'subscriptions.account.title': NAMELESS,
  'subcard.title': NAMELESS,
  'orgsubs.row.name': NAMELESS,
  'subusage.row.link': NAMELESS,
  'subusage.detail.title': NAMELESS,
  'value.subscription.name.text': NAMELESS,
};
/** The most rows a list of a landing page shows (C3). */
export const MAX_ROWS = 10;
/** The endpoints that are no lists of entries: a signed log is read whole to be verified. */
export const WHOLE: ReadonlySet<string> = new Set(['/v1/scopes/*/events']);
/** Boxes that may scroll sideways (C12): code, the terminal, Markdown and what a screen marks on purpose. */
const SCROLL_OK = 'pre, .xterm, [data-testid="markdown"], [data-scroll-ok]';
/** What is a list by its markup (C3): its direct items are its rows. */
const LISTS = 'ul, ol, tbody, [role="list"], [role="rowgroup"], [data-calm-list]';
/** The root of a full-list sub-page (`FullListPage` of `src/ui/calm/`, C4). */
export const FULL_LIST = '[data-calm-page="full-list"]';
/** State words of the hub that a page must translate (C8). */
const RAW_STATES = [
  'running',
  'pool',
  'active',
  'stopped',
  'stopping',
  'starting',
  'pending',
  'failed',
  'succeeded',
  'queued',
  'idle',
  'working',
  'closed',
  'error',
  'unknown',
  'parked',
  'ready',
];
/** A full UUID, and one in full or shortened, as the visible text shows them (C9). */
const FULL_UUID = '[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}';
const ANY_UUID = `${FULL_UUID}|\\b[0-9a-f]{8}-(?:…|\\.\\.\\.)`;
/** How many places one problem names at most. */
const SAMPLES = 5;
/** How long the whole check of one view may take on an answering page (a frozen page is `measure`'s finding). */
const CHECK_MS = 90_000;
/** How long a usable view may take to show its data (`loaded`), and how often the page is asked meanwhile. */
const LOAD_MS = 30_000;
const LOAD_STEP_MS = 400;

/** A visible text that shows a UUID. */
interface IdText {
  /** The UUID as shown, in full or shortened (the first one of the text). */
  readonly id: string;
  /** The whole text of the element that shows it. */
  readonly text: string;
  readonly where: string;
}

interface Raw {
  /** The page shows a full-list sub-page (`FULL_LIST`, visible). */
  readonly fullList: boolean;
  readonly height: number;
  readonly rows: number;
  readonly list: string | null;
  /** Lists over the bound: `<name> shows <n> rows`. */
  readonly long: string[];
  /** Lists over the bound in open dialogs, as `long`. */
  readonly dialogLong: string[];
  /** The visible texts of the buttons of the page and of open dialogs. */
  readonly buttons: readonly { readonly text: string; readonly where: string }[];
  /** Lists that bring further rows by themselves with something below them. */
  readonly pushes?: readonly string[];
  readonly boxes: string[];
  readonly milliseconds: string[];
  readonly states: string[];
  /** Every text with a UUID; `problemsOf` leaves out the accepted sentences. */
  readonly uuids: IdText[];
  /** The most entries the page asked each endpoint of the hub for, where that is more than ten (`budget.ts`). */
  readonly asked?: Readonly<Record<string, number>>;
}

/** Reads the page as it is now (runs in the page: no reference to anything outside). */
function read(input: {
  scrollOk: string;
  lists: string;
  fullList: string;
  states: string[];
  uuid: string;
  maxRows: number;
  samples: number;
}): Raw {
  const main = document.querySelector<HTMLElement>('main') ?? document.body;
  const seen = new Map<Element, boolean>();
  const shown = (element: Element): boolean => {
    let known = seen.get(element);
    if (known === undefined) {
      const box = element.getBoundingClientRect();
      known =
        element.checkVisibility({ visibilityProperty: true, opacityProperty: true }) && box.width > 1 && box.height > 1;
      seen.set(element, known);
    }
    return known;
  };
  const nameOf = (element: Element): string => {
    const own = (element as HTMLElement).dataset.testid ?? (element as HTMLElement).dataset.list;
    if (own) return own;
    const near = element.parentElement?.closest<HTMLElement>('[data-testid]')?.dataset.testid;
    return `${element.tagName.toLowerCase()}${near ? ` in ${near}` : ''}`;
  };
  // C3: the direct items of every list that are rendered and visible (an item without a box of its own counts by its
  // first child); the shared windowed list also by the rows it says it shows
  let rows = 0;
  let list: string | null = null;
  const long: string[] = [];
  const lists = main.querySelectorAll<HTMLElement>(input.lists);
  const rowsOf = (element: HTMLElement): number => {
    const direct = [...element.children].filter(
      (item) => shown(item) || (item.firstElementChild !== null && shown(item.firstElementChild)),
    ).length;
    return Math.max(direct, Number(element.dataset.shown) || 0);
  };
  for (const element of lists) {
    if (!shown(element)) continue;
    const count = rowsOf(element);
    if (count > rows) [rows, list] = [count, nameOf(element)];
    if (count > input.maxRows) long.push(`${nameOf(element)} shows ${count} rows`);
  }
  // the lists of open dialogs (often outside `main`); the choices of a field and the items of a menu are no list
  const dialogs = [...document.querySelectorAll<HTMLElement>('[role="dialog"], [role="alertdialog"], dialog[open]')];
  const dialogLong: string[] = [];
  for (const dialog of dialogs.filter((element) => shown(element))) {
    for (const element of dialog.querySelectorAll<HTMLElement>(input.lists)) {
      if (!shown(element) || element.closest('[role="listbox"], [role="menu"]')) continue;
      const count = rowsOf(element);
      if (count > input.maxRows) dialogLong.push(`${nameOf(element)} shows ${count} rows`);
    }
  }
  const buttons = [main, ...dialogs]
    .flatMap((part) => [...part.querySelectorAll<HTMLElement>('button, [role="button"], summary')])
    .filter((element) => shown(element))
    .map((element) => ({ text: (element.textContent ?? '').trim().slice(0, 200), where: nameOf(element) }));
  // what stands below a list that brings further rows by itself: the first text or control after the list in its own
  // scroll box, its dialog or `main` that lies under it. An end above the rows is left out: there the rows shown keep
  // their place (a conversation, newer rows)
  const pushes: string[] = [];
  const belowOf = (root: HTMLElement): HTMLElement | undefined => {
    let scope: Element = root.closest('[role="dialog"], [role="alertdialog"], dialog') ?? main;
    for (let box = root.parentElement; box !== null && box !== scope; box = box.parentElement) {
      const scrolls = ['auto', 'scroll'].includes(getComputedStyle(box).overflowY);
      if (!scrolls || box.scrollHeight <= box.clientHeight) continue;
      scope = box;
      break;
    }
    const own = root.getBoundingClientRect();
    const inFlow = (element: Element): boolean => {
      for (let at: Element | null = element; at !== null && at !== scope; at = at.parentElement)
        if (['fixed', 'sticky'].includes(getComputedStyle(at).position)) return false;
      return true;
    };
    return [...scope.querySelectorAll<HTMLElement>('*')].find((element) => {
      if (root.contains(element) || !(root.compareDocumentPosition(element) & Node.DOCUMENT_POSITION_FOLLOWING))
        return false;
      const says = [...element.childNodes].some(
        (node) => node.nodeType === Node.TEXT_NODE && (node.nodeValue ?? '').trim() !== '',
      );
      if (!says && !element.matches('a[href], button, input, select, textarea, summary, img, canvas')) return false;
      if (!shown(element) || element.closest('[aria-hidden="true"]') !== null) return false;
      const box = element.getBoundingClientRect();
      return box.top >= own.bottom - 1 && box.left < own.right && box.right > own.left && inFlow(element);
    });
  };
  for (const end of document.querySelectorAll<HTMLElement>('[data-list-end]')) {
    const root = end.closest<HTMLElement>('[data-list]');
    if (root === null || !shown(root)) continue;
    const held = root.querySelector('[data-shown]');
    if (held !== null && !(held.compareDocumentPosition(end) & Node.DOCUMENT_POSITION_FOLLOWING)) continue;
    const below = belowOf(root);
    if (below !== undefined)
      pushes.push(`${nameOf(root)} above "${(below.textContent ?? '').trim().slice(0, 80)}" (${nameOf(below)})`);
  }
  // C3, lists without list markup: repeated siblings that share one `data-testid` (cards in a `div`; an item's own ID
  // or number in the test id does not make it another kind). They count as a
  // list when they stand in at least three rows, so the marks of a chart, a tab bar or a line of chips are none; not
  // inside a list counted above (its items are counted there), a drawing or what is hidden from assistive technology.
  const groups = new Map<Element, Map<string, HTMLElement[]>>();
  for (const item of main.querySelectorAll<HTMLElement>('[data-testid]')) {
    const parent = item.parentElement;
    if (parent === null || parent.matches(input.lists) || item.closest('svg, [role="img"], [aria-hidden="true"]'))
      continue;
    if (!shown(item)) continue;
    // an item's own ID or number inside its test id (`subcard.<record id>`, `row.3`) names the same kind of item
    const kind = item.dataset
      .testid!.replace(/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/g, '*')
      .replace(/([.:-])\d+$/, '$1*');
    const byId = groups.get(parent) ?? new Map<string, HTMLElement[]>();
    byId.set(kind, [...(byId.get(kind) ?? []), item]);
    groups.set(parent, byId);
  }
  for (const byId of groups.values()) {
    for (const [id, items] of byId) {
      const lines = new Set(items.map((item) => Math.round(item.getBoundingClientRect().top))).size;
      if (lines < 3) continue;
      if (items.length > rows) [rows, list] = [items.length, `${id} (siblings)`];
      if (items.length > input.maxRows) long.push(`${id} (siblings) shows ${items.length} rows`);
    }
  }
  // C12: boxes that hold more than they show sideways (the innermost ones)
  const wide: HTMLElement[] = [];
  for (const element of [main, ...main.querySelectorAll<HTMLElement>('*')]) {
    if (element.scrollWidth <= element.clientWidth + 1 || element.closest(input.scrollOk)) continue;
    const style = getComputedStyle(element);
    if (!['auto', 'scroll', 'hidden', 'clip'].includes(style.overflowX)) continue;
    if (style.overflowX !== 'auto' && style.overflowX !== 'scroll' && style.textOverflow === 'ellipsis') continue;
    if (shown(element)) wide.push(element);
  }
  const boxes = wide
    .filter((element) => !wide.some((other) => other !== element && element.contains(other)))
    .map((element) => `${nameOf(element)} (${element.scrollWidth} px in ${element.clientWidth} px)`);
  // C7-C9: the visible text of `main`, text node by text node
  const milliseconds: string[] = [];
  const states: string[] = [];
  const uuids: IdText[] = [];
  const time = /\b\d{1,2}:\d{2}:\d{2}[.,]\d{3}\b|\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[.,]\d{3}/;
  const uuid = new RegExp(input.uuid);
  const walker = document.createTreeWalker(main, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node !== null; node = walker.nextNode()) {
    const text = (node.nodeValue ?? '').trim();
    const parent = node.parentElement;
    if (text === '' || parent === null || parent.closest('script, style, noscript, template, textarea, option'))
      continue;
    if (!shown(parent)) continue;
    const where = nameOf(parent);
    const found = time.exec(text);
    if (found) milliseconds.push(`"${found[0]}" (${where})`);
    if (input.states.includes(text) && (parent.textContent ?? '').trim() === text) states.push(`"${text}" (${where})`);
    const id = uuid.exec(text);
    if (id) uuids.push({ id: id[0], text: (parent.textContent ?? '').trim(), where });
  }
  const some = (items: string[]): string[] =>
    items.length > input.samples ? [...items.slice(0, input.samples), `… ${items.length - input.samples} more`] : items;
  return {
    fullList: [...document.querySelectorAll(input.fullList)].some((element) => shown(element)),
    height: document.documentElement.scrollHeight,
    rows,
    list,
    long: some(long),
    dialogLong: some(dialogLong),
    buttons,
    pushes: some(pushes),
    boxes: some(boxes),
    milliseconds: some(milliseconds),
    states: some(states),
    uuids,
    asked:
      (window as unknown as { __asked?: Record<string, Record<string, number>> }).__asked?.[window.location.pathname] ??
      {},
  };
}

/** Whether the place `where` is one of `C9_ACCEPTED` and shows a full UUID and nothing else. */
const accepted = ({ text, where }: IdText): boolean =>
  Object.hasOwn(C9_ACCEPTED, where) && new RegExp(`^${FULL_UUID}$`).test(text);

/** The findings of C9: every text with a UUID but the accepted places, at most `SAMPLES` by name. */
function uuidProblems(texts: readonly IdText[]): string[] {
  const found = texts.filter((item) => !accepted(item)).map(({ id, where }) => `"${id}" (${where})`);
  const more = found.length - SAMPLES;
  return [...found.slice(0, SAMPLES), ...(more > 0 ? [`… ${more} more`] : [])].map((item) => `C9 UUID ${item}`);
}

/** The texts of the "more" controls and the lists in dialogs that may still be shown (see the head of this file). */
const OPEN_TEXTS = openTexts(WEB_DIR);
const OPEN_PLACES = AREAS.flatMap((area) => openPlaces(WEB_DIR, area));
const OPEN_LISTS = openDialogLists(OPEN_PLACES);

/** The findings about lists in dialogs, "more" controls and what stands below a list that reads on by itself, of every
 *  page whatever it is. */
export function moreProblems(
  raw: Pick<Raw, 'dialogLong' | 'buttons' | 'pushes'>,
  open: ReadonlySet<string> = OPEN_TEXTS,
  lists: ReadonlySet<string> = OPEN_LISTS,
): string[] {
  const more = raw.buttons.filter(({ text }) => saysMore(text) && !open.has(plain(text)));
  const long = raw.dialogLong.filter((item) => !lists.has(item.replace(/ shows \d+ rows$/, '')));
  return [
    ...long.map((item) => `C3 list in a dialog ${item} > ${MAX_ROWS}`),
    ...[...new Set(more.map(({ text, where }) => `"more" control "${text}" (${where})`))].slice(0, SAMPLES),
    ...(raw.pushes ?? []).map((item) => `a list brings rows by itself with something below it: ${item}`),
  ];
}

/** The findings about what the view `id` asked the hub for: every endpoint it asked for more entries than a landing
 *  page shows, but the places still open. */
export function askedProblems(raw: Pick<Raw, 'asked'>, id: string, open: readonly OpenPlace[] = OPEN_PLACES): string[] {
  const allowed = openAsked(open, id);
  return Object.entries(raw.asked ?? {})
    .filter(([endpoint, limit]) => !WHOLE.has(endpoint) && limit > (allowed.get(endpoint) ?? MAX_ROWS))
    .map(([endpoint, limit]) => `C3 asks ${endpoint} for ${limit} entries > ${MAX_ROWS}`);
}

/** The readable problems of what a page showed at `size` (`sideways`: the document's `horizontalOverflow`): C2, C3,
 *  C12, C7, C8 and C9 of a landing page (C2 not for the view `id` at a size `C2_ACCEPTED` accepts); a full-list sub-page (C4) may be
 *  long and list every item, so only C12, C7, C8 and C9 of it. Lists in dialogs and "more" controls of both. */
export function problemsOf(size: CalmSize, raw: Raw, sideways: readonly string[] | null, id = ''): string[] {
  const { width, height, max } = CALM[size];
  return [
    ...(!raw.fullList && !c2Accepted(id, size) && raw.height > max
      ? [`C2 height ${raw.height} px > ${max} at ${width} × ${height}`]
      : []),
    ...(raw.fullList ? [] : raw.long.map((item) => `C3 list ${item} > ${MAX_ROWS}`)),
    ...(raw.fullList ? [] : askedProblems(raw, id)),
    ...moreProblems(raw),
    ...(sideways === null ? [] : [`C12 the document scrolls sideways at ${width} px: ${sideways.join(', ')}`]),
    ...raw.boxes.map((item) => `C12 box scrolls sideways: ${item}`),
    ...raw.milliseconds.map((item) => `C7 milliseconds ${item}`),
    ...raw.states.map((item) => `C8 raw state ${item}`),
    ...uuidProblems(raw.uuids),
  ];
}

/**
 * Waits until the view shows its data: a view is usable as soon as its primary control is (`measure`), often before
 * its lists are read, and a page measured then is short and empty. Loaded means that no request is under way (the
 * counter of `instrumentation` in `budget.ts`; a page without it counts none) and that the number of elements and the
 * document height stayed the same over three looks in a row. Gives up after `LOAD_MS` (a page that never rests is
 * measured as it is then).
 */
async function loaded(page: Page): Promise<void> {
  const deadline = Date.now() + LOAD_MS;
  let last = '';
  let same = 0;
  while (Date.now() < deadline) {
    const now = await page.evaluate(() => {
      const pending = (window as unknown as { __pending?: number }).__pending ?? 0;
      return `${pending} ${document.getElementsByTagName('*').length} ${document.documentElement.scrollHeight}`;
    });
    same = now === last && now.startsWith('0 ') ? same + 1 : 0;
    if (same >= 2) return;
    last = now;
    await page.waitForTimeout(LOAD_STEP_MS);
  }
}

/** What a page shows now, for the checks of this file. */
const rawOf = (page: Page): Promise<Raw> =>
  page.evaluate(read, {
    scrollOk: SCROLL_OK,
    lists: LISTS,
    fullList: FULL_LIST,
    states: RAW_STATES,
    uuid: ANY_UUID,
    maxRows: MAX_ROWS,
    samples: SAMPLES,
  });

/** The findings of a view that is not opened by its route (a tab, a list, a dialog a test opened): only its lists in
 *  dialogs and its "more" controls, at the size it is shown at. */
export async function viewCheck(page: Page): Promise<string[]> {
  return moreProblems(await rawOf(page));
}

/** The figures of the page at one size (the viewport stays at that size) and whether it is a full-list sub-page. */
async function figuresAt(
  page: Page,
  size: CalmSize,
  id: string,
): Promise<CalmFigures & { readonly fullList: boolean; readonly asked: Readonly<Record<string, number>> }> {
  await page.setViewportSize({ width: CALM[size].width, height: CALM[size].height });
  await settled(page);
  const raw = await rawOf(page);
  const sideways = await horizontalOverflow(page);
  return {
    fullList: raw.fullList,
    asked: raw.asked ?? {},
    height: raw.height,
    rows: raw.rows,
    list: raw.list,
    overflow: [...(sideways ?? []), ...raw.boxes],
    findings: problemsOf(size, raw, sideways, id),
  };
}

/** The figures of a view that could not be read, with the reason as its finding. */
const unread = (reason: string): CalmFigures => ({ height: 0, rows: 0, list: null, overflow: [], findings: [reason] });

/**
 * Checks the view `id` as the page shows it now at both sizes (the project's own viewport is restored after), appends
 * its record to the run's `calm.jsonl` and returns what fails its test: every finding of a route that is not
 * allow-listed (`calm-allow.ts`), nothing for an allow-listed one. A page that does not answer within `CHECK_MS` is
 * recorded with that as its finding.
 */
export async function calmCheck(page: Page, info: Pick<TestInfo, 'project'>, id: string): Promise<string[]> {
  const own = page.viewportSize();
  const sizes: Partial<Record<CalmSize, CalmFigures>> = {};
  // the page says what it is at each size (the marker is in both, or in neither); a view that could not be read
  // counts as a landing page
  let kind: CalmKind = 'landing';
  let asked: Readonly<Record<string, number>> = {};
  const at = async (size: CalmSize) => {
    const { fullList, asked: limits, ...figures } = await figuresAt(page, size, id);
    if (fullList) kind = 'full-list';
    // counted since the view was opened, so the later size holds what the earlier one asked for
    asked = limits;
    sizes[size] = figures;
  };
  const both = async () => {
    await loaded(page);
    await at('desktop');
    await at('phone');
    if (own) {
      await page.setViewportSize(own);
      await settled(page);
    }
  };
  let timer: NodeJS.Timeout | undefined;
  const failed = await Promise.race([
    both().then(
      () => null,
      (error: unknown) => `calm check failed: ${String(error).split('\n')[0]}`,
    ),
    new Promise<string>((resolve) => {
      timer = setTimeout(() => resolve(`calm check did not finish within ${CHECK_MS / 1000} s`), CHECK_MS);
    }),
  ]);
  clearTimeout(timer);
  // a check that ended early leaves the viewport of the size it was at: put the project's own back (best effort)
  if (failed !== null && own) void page.setViewportSize(own).catch(() => undefined);
  const record: CalmRecord = {
    project: info.project.name,
    id,
    kind,
    desktop: sizes.desktop ?? unread(failed ?? 'not checked'),
    phone: sizes.phone ?? unread(failed ?? 'not checked'),
    asked,
    allowed: CALM_ALLOW[id]?.wp ?? null,
  };
  const file = calmFile(WEB_DIR);
  mkdirSync(dirname(file), { recursive: true });
  appendFileSync(file, `${JSON.stringify(record)}\n`);
  const figures = (size: CalmSize) => `${size} ${record[size].height} px, ${record[size].rows} rows`;
  const found = record.desktop.findings.length + record.phone.findings.length;
  console.log(
    `ADR-796 ${record.project} ${id} (${record.kind}): ${figures('desktop')}; ${figures('phone')}; ${found} findings` +
      (record.allowed === null ? '' : ` (allowed: ${record.allowed})`),
  );
  return calmFailures(record);
}
