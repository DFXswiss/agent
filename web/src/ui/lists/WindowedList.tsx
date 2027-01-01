// The one building block for every list of the web client (ADR-086 section 1, 06-web.md section 12.4): renders only
// the window of `core/lists/window.ts` as an `<ol>`/`<ul>` of memoized rows.
//
// - Rows are `React.memo` with the list's own comparison (`same`), so new items render only the new rows; rows off
//   screen skip layout and paint (`content-visibility: auto` with an intrinsic size).
// - Further rows come by themselves: when the reader comes near an end (`ends.ts`) or the focus reaches the first or
//   last row shown, the window moves by a page there, and at the loaded end the next page is read from the hub, one
//   request at a time. There is no control for it. A page that brings no row to show (a filter leaves none of it) is
//   followed by the next one: the first `EAGER_PAGES` at once, then one per `PAUSE_MS`; so is a page whose rows all
//   come in before the last row. A read the caller reports as
//   `failed` says so with "Try again" and is never repeated by itself; the list never guesses a failure. A request the
//   caller does not take up (it reads its first page anew just then), and one whose list was replaced meanwhile, is
//   forgotten, and the end asks again.
// - A list that ascends below the head of its page (`headAbove`: the page opens at its head, the oldest row shown stands
//   right below it) brings older rows only when the reader comes back to that end from below, one page each time, and
//   they go in below the head: the page opens at its head and the head is never pushed out of reach.
// - The window holds at most `maxRows` rows. A move never drops a row in the visible part or within one height of it
//   (`nearView`): on a screen that tall for the rows the window grows by a page instead, so its two ends never take
//   turns. It grows only while the end it moves to, or the focus that came there, is as near: a page that arrives after
//   the reader went back never drops a row near them, it moves nothing then, and its rows come when the reader is near
//   that end again. Nor does it grow for the focus that waits at the older end: that one goes on to the first new row
//   and takes the view with it.
// - When the rows change (a page, live inflow, a row that moves or goes, a filter), the window is computed from the
//   topmost row in view, by its key, and that row keeps its place on the screen (`holdWindow`, `ScrollKeeper`). Only when
//   it is gone, or itself moved elsewhere among the rows, the nearest one that stayed takes over. A reader at the newest
//   end stays at that end instead. No other state holds the window.
// - The window shows the rows in the order of `items`, and so must its presentation (`renderWindow`): a row that stood
//   elsewhere would be dropped and brought back out of the reader's reach. Who lets a person order the list orders all
//   loaded items and names the order (`order`): a new one is shown from its first row on. The rows of a page come in
//   anywhere then, and `sent` tells them from live ones.
// - `kept` names the rows a person works in (an open form): one that the window leaves, or never held, stays in the
//   document at the window's edge with its own position, for as long as the caller says so. The window keeps its place
//   and its bound; the rows shown are the window and the kept ones.
// - Focus is never moved or lost by a move: a focused row (or a row whose dialog has the focus, such as an (i) sheet)
//   that the window leaves stays in the document at the window's edge, with its own position. Live inflow that would
//   drop it anchors the window (`keepRow`). When the focused row leaves the list itself (its item was deleted), focus
//   moves to the nearest row still shown (the next one, else the previous one), else to the first row, and the list
//   forgets the row (no anchor on a row that is gone); a caller that places the focus itself says so (`focusPlaced`).
// - The end behind which older rows wait is a stop of the Tab key ("Loading…"), so a keyboard user who is faster than
//   the hub does not walk out of the list: the focus brings the next rows, waits there and goes to the first of them
//   once they are there, or to the last row when it was the end of the list. The next Tab leaves the list. What it waits
//   for is a state of its own (`Waiting`): it ends with the answer to the page it asked for, the rows of that page or its
//   failure, never with a live row; after a pause, another read or a page without a row it asks again. While no page is
//   on its way, rows of the list that wait hidden behind the end come first. While the reader is away from that end it
//   asks for nothing and moves nothing.
// - "Jump to the newest" stands at the newest end while newer rows are hidden and stays in view.
// - The reading position is kept by correcting the scroll offset when rows are added or dropped above the first row in
//   view (no reliance on `overflow-anchor`, which Safari before 27 lacks). A reader at the start of a newest-first list
//   stays at its start instead, so live inflow never carries the reader away from the newest rows.
// - Rows carry `aria-setsize`/`aria-posinset` of the whole list; a polite live region says that a page is read and
//   which rows are shown after a move, never on live inflow.
import '../../core/i18n/lazy/lists';
import {
  Component,
  type ComponentType,
  memo,
  type ReactNode,
  type RefObject,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { formatNumber } from '../../core/i18n';
import type { ListId } from '../../core/lists/ids';
import {
  holdWindow,
  initialWindow,
  keepRow,
  keptPlace,
  type NewestAt,
  sameWindow,
  settleWindow,
  showNewer,
  showNewest,
  showOlder,
  showRow,
  type WindowConfig,
  windowConfig,
  type WindowState,
  windowRange,
} from '../../core/lists/window';
import { LiveRegion } from '../a11y/LiveRegion';
import { useI18n } from '../i18n';
import {
  type EndName,
  Eye,
  endMark,
  nearView,
  rowBelowInserted,
  rowHeldOn,
  scrollParent,
  settling,
  viewOf,
  watchEdges,
  watchEnds,
  watchReturn,
} from './ends';

export interface RowProps<T> {
  readonly item: T;
}

/** Extra attributes of a row's `<li>`: classes and `data-*` test hooks; `data-standing` marks a row that is shown whatever
 *  page is loaded, so older rows can come in below it (`rowBelowInserted`). */
export type RowAttributes = Readonly<{ className?: string } & Record<`data-${string}`, string | number | boolean>>;

/** The two ends of the list (they show that a page is read, or why not), "Jump to the newest" and the live region. */
export type ListPart = EndName | 'newest' | 'status';

export interface WindowRenderContext {
  /** The position of each given item in the whole list, counted from 1: a focused row the window left is among them. */
  readonly positions: readonly number[];
  readonly setsize: number;
}

/** Pages without a row to show that are followed by the next one at once, and the pause before each later one. */
export const EAGER_PAGES = 5;
export const PAUSE_MS = 1000;

/** Estimated row heights for `contain-intrinsic-size` (static classes: Tailwind compiles them from the source). */
const HEIGHT = {
  sm: '[contain-intrinsic-size:auto_3rem]',
  md: '[contain-intrinsic-size:auto_4rem]',
  lg: '[contain-intrinsic-size:auto_8rem]',
  task: '[contain-intrinsic-size:auto_21rem] md:[contain-intrinsic-size:auto_4rem]',
} as const;

const ROW =
  '[content-visibility:auto] focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700 scroll-mt-4';
const BUTTON = 'min-h-11 min-w-11 py-2 text-left text-sm text-blue-800 underline';
const END =
  'flex min-h-px flex-wrap items-center gap-x-4 text-sm text-gray-600 ' +
  'focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700';
const NEWEST =
  'sticky z-10 min-h-11 self-center rounded-lg border border-gray-300 bg-white px-4 text-sm font-medium text-gray-900 ' +
  'hover:bg-gray-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700';

/** What a list shows of its items: rows of its own, or a window in another presentation, which needs no row. */
type Content<T> =
  | {
      /** The row content (memoized here with `same`; a stable component, defined at module level). */
      readonly Row: ComponentType<RowProps<T>>;
      /** Renders the shared window in a presentation other than rows (for example a board). */
      readonly renderWindow?: (items: readonly T[], context: WindowRenderContext) => ReactNode;
    }
  | {
      readonly Row?: never;
      readonly renderWindow: (items: readonly T[], context: WindowRenderContext) => ReactNode;
    };

export type WindowedListProps<T> = Content<T> & {
  readonly listId: ListId;
  readonly items: readonly T[];
  readonly getKey: (item: T) => string;
  /** Whether two builds of an item render the same (default: the same object). */
  readonly same?: (a: T, b: T) => boolean;
  /** At which display end new items appear: `end` for chat and logs, `start` for newest-first lists. */
  readonly newest: NewestAt;
  /** Rows shown at first. */
  readonly size?: number;
  /** Rows added by a move. */
  readonly page: number;
  /** The most rows rendered (more only where the screen shows more at once; and a focused row the window left, and
   *  the `kept` ones). */
  readonly maxRows: number;
  /** Whether a row is rendered wherever the window stands (module comment; a stable function): only the few rows a
   *  person works in. */
  readonly kept?: (item: T) => boolean;
  /** Test id of the list; its parts are `<testId>.older` and so on unless `testIds` names them. */
  readonly testId: string;
  readonly testIds?: Partial<Record<ListPart, string>>;
  /** Catalog key of "Jump to the newest" (default `lists.newest`). */
  readonly newestLabel?: string;
  readonly as?: 'ol' | 'ul';
  readonly className?: string;
  readonly rowClassName?: string;
  readonly rowAttributes?: (item: T) => RowAttributes;
  readonly rowHeight?: keyof typeof HEIGHT;
  /** Server paging: more items exist beyond the oldest loaded one. */
  readonly hasMore?: boolean;
  /** A page is being read (always given with `onLoadMore`, so that the list knows when its request began and ended). */
  readonly loading?: boolean;
  /** Reads the next page; the list calls it by itself. */
  readonly onLoadMore?: () => void;
  /** Whether the last read failed (always given with `onLoadMore`): only the caller knows it, the list never guesses. */
  readonly failed?: boolean;
  /** The items read so far when the caller leaves some of them out (a filter of the page); default: `items`. */
  readonly loaded?: number;
  /** An ascending list (`newest` "end") below the head of a page that opens at that head (module comment). */
  readonly headAbove?: boolean;
  /** Size of the whole list when the server says it (else the loaded items, or unknown while `hasMore`). */
  readonly total?: number;
  /** The hub holds no number of the entries: the list says none, to a screen reader neither (KONZEPT E-101). */
  readonly uncounted?: boolean;
  /** Shown instead of the list when there are no items; the list reads on below it while `hasMore`. */
  readonly empty?: ReactNode;
  /** The window of `renderWindow` stands also without a row (a table whose head holds its filters, groups that are all
   *  collapsed), so nothing in it is built anew when the last row goes; `empty` is not shown then. */
  readonly frame?: boolean;
  /** The order a person chose for `items`; when it changes, the list stands at its start again (module comment). */
  readonly order?: string;
  /** The same items in the order the hub sends them, where the caller shows them in another one: the rows of a page are
   *  the ones behind the last row known there. Without it they are told from live ones by the order shown. */
  readonly sent?: readonly T[];
  /** The key of a row that leaves the list and whose focus the caller itself gives its next place (a move into a
   *  collapsed group, whose header takes it): the list moves the focus of this row to no other one. */
  readonly focusPlaced?: string;
};

interface Snapshot {
  readonly row: HTMLElement;
  readonly top: number;
  /** Rows come in between the rows in view, or in the place of one that goes: they may still get their real height there
   *  (`ScrollKeeper.settle`). */
  readonly between: boolean;
}

/** How long a line is held after its last correction (`ScrollKeeper.settle`): some frames of a slow device. */
const SETTLED_MS = 200;

/** Whether `box` is no longer scrolled to `at`; at the end of a box that became shorter it still is. */
const elsewhere = (box: Element, at: number): boolean =>
  Math.abs(box.scrollTop - Math.min(at, box.scrollHeight - box.clientHeight)) > 1;

interface KeeperProps {
  readonly list: RefObject<HTMLElement | null>;
  /** Keys of the rows shown after this update. */
  readonly shown: readonly string[];
  /** The newest row is the first one and the window follows it. */
  readonly follows: boolean;
  /** The list stands below the head of its page (`headAbove`). */
  readonly head: boolean;
  /** The oldest row is the first one: older rows come in at the top. */
  readonly ascends: boolean;
  readonly order: string | undefined;
  /** Called before the document changes. */
  readonly onBefore: () => void;
  readonly children: ReactNode;
}

/** Whether `next` begins with the rows of `previous` (rows only added or dropped at the end), or the reverse. */
function sameStart(previous: readonly string[], next: readonly string[]): boolean {
  const length = Math.min(previous.length, next.length);
  for (let index = 0; index < length; index += 1) if (previous[index] !== next[index]) return false;
  return true;
}

/**
 * Keeps the reading position when rows are added or dropped above: before the DOM changes it notes the screen
 * position of the first row that keeps its place among the others and is in view or below it (its bottom below the top
 * edge of the scroll box or window), else of the last one above that does; after the change it scrolls by the distance that row moved. The row in view counts,
 * not the first row of the list: rows may come in below a row above the view (older lines of a session load below its
 * header, pull request #1014), and browsers without scroll anchoring (Safari before 27) move nothing themselves. While
 * that header, another row above the loaded lines or a focused row the window left is still in view, rows that come in
 * below it would push the lines being read out of the view: then the first line below the rows that came in stays
 * (`lineBelow`).
 *
 * A reader at the start of a newest-first list (its newest row begins in or below the view) stays there: held at the
 * row in view, live inflow would carry the reader down to the oldest row shown, where the window moves on to older rows
 * and drops the newest ones. So does a reader at the head above an ascending list (`head`): older rows go in below the
 * head, unless the focus on the first row brought them, which then stays where it is.
 */
class ScrollKeeper extends Component<KeeperProps> {
  override getSnapshotBeforeUpdate(previous: KeeperProps): Snapshot | null {
    this.props.onBefore();
    if (previous.order !== this.props.order || sameStart(previous.shown, this.props.shown)) return null;
    const stays = new Set(keptPlace(previous.shown, this.props.shown));
    const now = new Set(this.props.shown);
    const list = this.props.list.current!;
    const parent = scrollParent(list);
    const visible =
      parent === window ? { top: 0, bottom: window.innerHeight } : (parent as Element).getBoundingClientRect();
    /** How far the lines stand from their place because a row above the one that is held was drawn since the last
     *  correction: the hold is carried on from the place itself. */
    const moved = this.held?.moved() ?? 0;
    const view = { top: visible.top + moved, bottom: visible.bottom + moved };
    const edge = view.top;
    let above: Snapshot | null = null;
    const rows = [...list.querySelectorAll<HTMLElement>('[data-key]')];
    // a window of its own may hold no row with a key
    const start = rows[0]?.getBoundingClientRect();
    if (start !== undefined && start.top >= edge && previous.follows && this.props.follows) return null;
    if (this.props.head && start !== undefined && start.top >= edge && !rows[0]!.contains(document.activeElement)) {
      return null;
    }
    const known = new Set(previous.shown);
    /** A row above the one that is held goes (older calls may have joined a run), or a hold is carried on: the rows
     *  before the line may not be drawn yet. */
    let goes = this.held !== null;
    for (const row of rows) {
      const box = row.getBoundingClientRect();
      if (!stays.has(row.dataset.key!)) {
        goes ||= this.props.ascends && known.has(row.dataset.key!) && !now.has(row.dataset.key!);
        continue;
      }
      if (box.bottom > edge) {
        const line = this.props.ascends ? this.lineBelow(rows, known, view) : undefined;
        if (line === undefined) return { row, top: box.top, between: goes };
        return { row: line, top: this.held?.place(line) ?? line.getBoundingClientRect().top - moved, between: true };
      }
      above = { row, top: box.top, between: this.held !== null };
    }
    return above;
  }

  /** The line in view below the older rows this update puts between two rows in view (`rowBelowInserted`), or the one that
   *  is held on (`rowHeldOn`): the lower one, above it a row may not be drawn yet. `marked` may hold more than the rows: a
   *  link inside a row can carry a `data-key` of its own (`KeyText`). */
  private lineBelow(
    marked: readonly HTMLElement[],
    known: ReadonlySet<string>,
    view: { readonly top: number; readonly bottom: number },
  ): HTMLElement | undefined {
    const rows = marked.filter((row) => known.has(row.dataset.key!));
    const now = new Map(this.props.shown.map((key, index) => [key, index]));
    const at = (key: string) => now.get(key);
    const seen = viewOf(rows, view.top, view.bottom);
    const held = this.held === null ? undefined : rowHeldOn(seen, this.held.row.dataset.key!, at);
    return rows[Math.max(rowBelowInserted(seen, at)?.index ?? -1, held?.index ?? -1)];
  }

  override componentDidUpdate(_props: KeeperProps, _state: unknown, snapshot: Snapshot | null): void {
    if (snapshot === null) return;
    const delta = snapshot.row.getBoundingClientRect().top - snapshot.top;
    const scroller = scrollParent(snapshot.row);
    if (delta !== 0) scroller.scrollBy(0, delta);
    if (snapshot.between) this.settle(snapshot, scroller);
  }

  override componentWillUnmount(): void {
    this.leave();
  }

  /** Ends the `settle` that runs. */
  private leave: () => void = () => undefined;
  /** The line that `settle` holds, how far it stands from its place right now, and the place of any line: where it stood
   *  after the last correction, before a row above it was drawn. */
  private held: {
    readonly row: HTMLElement;
    readonly moved: () => number;
    readonly place: (line: Element) => number | undefined;
  } | null = null;

  /** Keeps the line below the rows that came in while those get their real height: a new row has the estimated one
   *  (`HEIGHT`) until the browser draws it, which it does before it reports the size of the list, and that before it
   *  paints. Each correction may bring further rows near the view, so it ends `SETTLED_MS` after the last one, or as soon
   *  as something else scrolled or the person clicked there: the scroll event comes before the browser draws, so whoever
   *  holds a line then (`useFollowEnd`) does so from the new place. A further change of the rows carries it on
   *  (`getSnapshotBeforeUpdate`). */
  private settle({ row, top }: Snapshot, scroller: Element | Window): void {
    this.leave();
    const box = scroller instanceof Element ? scroller : document.documentElement;
    let at = box.scrollTop;
    let end: ReturnType<typeof setTimeout>;
    const onScroll = () => {
      if (elsewhere(box, at)) leave();
    };
    const over = () => !row.isConnected || elsewhere(box, at);
    const moved = () => row.getBoundingClientRect().top - top;
    const list = this.props.list.current!;
    const note = () => {
      const lines = list.querySelectorAll('[data-key]');
      return new Map<Element, number>([...lines].map((line) => [line, line.getBoundingClientRect().top])).set(row, top);
    };
    let places = note();
    const observer = new ResizeObserver(() => {
      if (over()) return leave();
      const delta = moved();
      if (Math.abs(delta) < 1) {
        places = note();
        return;
      }
      scroller.scrollBy(0, delta);
      places = note();
      at = box.scrollTop;
      clearTimeout(end);
      end = setTimeout(leave, SETTLED_MS);
    });
    const leave = () => {
      observer.disconnect();
      clearTimeout(end);
      scroller.removeEventListener('scroll', onScroll);
      scroller.removeEventListener('click', leave, { capture: true });
      settling.delete(scroller);
      this.held = null;
      this.leave = () => undefined;
    };
    end = setTimeout(leave, SETTLED_MS);
    scroller.addEventListener('scroll', onScroll, { passive: true });
    scroller.addEventListener('click', leave, { capture: true });
    settling.add(scroller);
    observer.observe(list);
    this.held = {
      row,
      moved: () => (over() ? 0 : moved()),
      place: (line) => (over() ? undefined : places.get(line)),
    };
    this.leave = leave;
  }

  override render(): ReactNode {
    return this.props.children;
  }
}

const rowElement = (list: HTMLElement, key: string): HTMLElement | undefined =>
  [...list.querySelectorAll<HTMLElement>('[data-key]')].find((row) => row.dataset.key === key);

/** Focuses a row, or its first control where the row itself takes no focus (a row of a card table). */
function focusRow(row: HTMLElement, options?: FocusOptions): void {
  row.focus(options);
  if (document.activeElement !== row) row.querySelector<HTMLElement>('a[href], button, [tabindex]')?.focus(options);
}

/** A page that was asked for: what the list held then, and whether the caller was seen reading it. */
interface Asked {
  readonly known: ReadonlySet<string>;
  readonly loaded: number;
  begun: boolean;
}

/** The focus that waits at the end where older rows come in. */
interface Waiting {
  /** The row it goes to, once that is known. */
  to: string | null;
  /** The reader is away from that end. */
  away: boolean;
}

/** The rows behind the last one that is `known`. */
function behind(rows: readonly string[], known: ReadonlySet<string>): readonly string[] {
  return rows.slice(rows.findLastIndex((key) => known.has(key)) + 1);
}

const sameKeys = (a: readonly string[], b: readonly string[]): boolean =>
  a === b || (a.length === b.length && a.every((key, index) => key === b[index]));

type Move = (keys: readonly string[], state: WindowState, config: WindowConfig) => WindowState;

export function WindowedList<T>(props: WindowedListProps<T>) {
  const { items, getKey, Row, same, newest, page, maxRows, testId, hasMore = false, loading = false } = props;
  const { t, locale } = useI18n();
  /** Rows beyond `maxRows` the window holds because the screen shows that many (module comment). */
  const [extra, setExtra] = useState(0);
  const config = useMemo(
    () => windowConfig({ size: props.size ?? page * 2, page, maxRows: maxRows + extra, newest }),
    [props.size, page, maxRows, extra, newest],
  );
  const keys = useMemo(() => items.map(getKey), [items, getKey]);
  /** The positions of the rows a person works in. */
  const keep = props.kept;
  const kept = useMemo(
    () => (keep === undefined ? [] : items.flatMap((item, index) => (keep(item) ? [index] : []))),
    [items, keep],
  );
  const MemoRow = useMemo(
    () => Row && memo(Row, same === undefined ? undefined : (a, b) => same(a.item, b.item)),
    [Row, same],
  );
  const [state, setState] = useState<WindowState>(() => initialWindow(config));
  const [message, setMessage] = useState('');
  const list = useRef<(HTMLOListElement & HTMLUListElement) | null>(null);
  /** What the reader sees of it, for the render after a change of the rows. */
  const [eye] = useState(() => new Eye());
  const attach = useCallback(
    (node: (HTMLOListElement & HTMLUListElement) | null) => {
      list.current = node;
      eye.look(node);
    },
    [eye],
  );
  const root = useRef<HTMLDivElement>(null);
  const olderRef = useRef<HTMLDivElement>(null);
  const newerRef = useRef<HTMLDivElement>(null);
  const jump = useRef(false);
  /** The page that was asked for, until its answer. */
  const pending = useRef<Asked | null>(null);
  /** The time a caller has to take the request up. */
  const untaken = useRef<ReturnType<typeof setTimeout> | null>(null);
  /** The reader is below the older end of a list with its head above (`watchReturn`). */
  const below = useRef(false);
  /** The pages in a row that brought no row to show. */
  const fruitless = useRef(0);
  /** The pause before the next page after `EAGER_PAGES` of them; its end (`round`) watches the ends anew. */
  const pause = useRef<ReturnType<typeof setTimeout> | null>(null);
  const [round, setRound] = useState(0);
  // the row that holds focus (from focus events of the list)
  const [focused, setFocused] = useState<string | null>(null);
  /** The rows shown by the last commit (the neighbours of a removed focused row). */
  const lastShown = useRef<readonly string[]>([]);
  /** The focus that waits at the older end. */
  const waits = useRef<Waiting | null>(null);
  /** The removed focused row focus was already moved away from (once per row). */
  const moved = useRef<string | null>(null);
  // a focused row whose item left the list holds nothing any more (the effect below moves focus on)
  const holding = focused !== null && keys.includes(focused) ? focused : null;
  // the anchor follows the rows actually shown (state derived during render, no effect); a follow window keeps the
  // focused row. A kept row needs no window around it, so it never moves one
  const held = holding === null ? -1 : keys.indexOf(holding);
  const anchoring = kept.includes(held) ? null : holding;
  // another order starts at its first row (state derived during render, no effect)
  const [order, setOrder] = useState(props.order);
  if (order !== props.order) {
    setOrder(props.order);
    setExtra(0);
  }
  // the rows changed: the window is computed from the row the reader sees (state derived during render). The document
  // still shows the rows before the change, and what it says is only which of them are near the reader: the position is
  // measured by `ScrollKeeper` right before the document changes. An effect would come too late, the rows being read
  // would be gone from the document for a moment
  const [seen, setSeen] = useState(keys);
  const changed = !sameKeys(seen, keys);
  if (changed) setSeen(keys);
  const stand =
    order !== props.order
      ? showNewest(config)
      : changed
        ? holdWindow(seen, keys, state, config, anchoring, () => eye.reading(newest))
        : state;
  const settled = keepRow(keys, stand, settleWindow(keys, stand, config), config, anchoring);
  if (!sameWindow(settled, state)) setState(settled);
  const range = windowRange(keys, settled, config);
  const n = keys.length;
  const loaded = props.loaded ?? n;
  const reads = hasMore && props.onLoadMore !== undefined;
  const failed = reads && !loading && props.failed === true;
  // a read that fails is announced once, when it fails (state derived during render, no effect)
  const [failedSeen, setFailedSeen] = useState(failed);
  if (failed !== failedSeen) {
    setFailedSeen(failed);
    if (failed) setMessage(t('lists.failed'));
  }
  const id = (part: ListPart) => props.testIds?.[part] ?? `${testId}.${part}`;
  const count = (value: number) => formatNumber(value, locale);
  // the rows in the document: the window, and beside it the kept rows and the focused one the window does not hold
  const beside = [...new Set(held < 0 ? kept : [...kept, held])].sort((a, b) => a - b);
  const shown = [
    ...beside.filter((index) => index < range.from),
    ...Array.from({ length: range.to - range.from }, (_, index) => range.from + index),
    ...beside.filter((index) => index >= range.to),
  ];
  const shownKeys = shown.map((index) => keys[index]!);
  const windowKeys = keys.slice(range.from, range.to);
  /** Rows in the order of the list from the newest one to the oldest. */
  const toOldest = (rows: readonly string[]): readonly string[] => (newest === 'end' ? [...rows].reverse() : rows);

  const announce = (next: WindowState, by: WindowConfig) => {
    const { from, to } = windowRange(keys, next, by);
    const counted = hasMore && props.total === undefined ? 'lists.range.loaded' : 'lists.range';
    setMessage(
      t(props.uncounted === true ? 'lists.range.uncounted' : counted, {
        from: count(from + 1),
        to: count(to),
        total: count(props.total ?? n),
      }),
    );
  };

  /** Moves the window by a page towards `end`; the focus stays where it is. Whether it moved: not when the reader left
   *  that end meanwhile and the move would drop rows in or near the visible part. `at`: the element whose focus asks for
   *  it, which may stand away from the end (a board). Its focus comes again when the browser window gets it back. */
  const move = (by: Move, end: EndName, at?: Element): boolean => {
    let used = config;
    let next = by(keys, settled, used);
    const stays = windowRange(keys, next, used);
    const dropped = new Set([
      ...keys.slice(range.from, Math.max(range.from, stays.from)),
      ...keys.slice(Math.min(range.to, stays.to), range.to),
    ]);
    // a kept row stays in the document all the same
    for (const index of kept) dropped.delete(keys[index]!);
    const rows = [...list.current!.querySelectorAll<HTMLElement>('[data-key]')];
    if (rows.some((row) => dropped.has(row.dataset.key!) && nearView(row))) {
      const mark = (end === 'older' ? olderRef : newerRef).current!;
      const asks = [endMark(list.current, mark, (end === 'older') === (newest === 'end')), at];
      if (!asks.some((element) => element !== undefined && nearView(element))) return false;
      // the focus that waits at the older end goes on to the first new row, and the view with it
      if (end === 'newer' || waits.current === null) {
        used = windowConfig({ ...config, maxRows: config.maxRows + page });
        next = by(keys, settled, used);
        setExtra(extra + page);
      }
    }
    // back at the newest end the window follows new items again; not while it left the focused row behind, which a
    // following window would go back to (`keepRow`)
    const { from, to } = windowRange(keys, next, used);
    if (held >= 0 && (held < from || held >= to)) next = { ...next, mode: 'anchored' };
    setState(next);
    announce(next, used);
    return true;
  };

  /** Moves the window to the loaded row `key`. */
  const goTo = (key: string) => {
    const next = showRow(keys, settled, config, key);
    setState(next);
    announce(next, config);
  };

  /** The page that was asked for is answered, or nobody reads it. */
  const forget = () => {
    pending.current = null;
    if (untaken.current !== null) clearTimeout(untaken.current);
    untaken.current = null;
  };

  /** Whoever asks from now on knows the rows there are. */
  const ask = (begun: boolean) => {
    forget();
    pending.current = { known: new Set(keys), loaded, begun };
  };

  const read = () => {
    ask(false);
    below.current = false;
    setMessage(t('lists.loading'));
    // a caller that names no loading state gives no sign that it took the request up
    if (props.loading !== undefined) {
      untaken.current = setTimeout(() => {
        forget();
        below.current = true;
        setMessage('');
        setRound((value) => value + 1);
      }, PAUSE_MS);
    }
    props.onLoadMore!();
  };

  /** One step towards an end the reader is near, or whose focus came to `at`; whether there was one to take. */
  const step = (end: EndName, at?: Element): boolean => {
    if (end === 'newer') return range.newer > 0 && move(showNewer, end, at);
    if (range.older > 0) return move(showOlder, end, at);
    if (!reads || loading || failed || pending.current !== null || pause.current !== null) return false;
    read();
    return true;
  };

  /** Brings what the focus waits for: the loaded rows behind the end, else the next page, also one that is being read. */
  const serve = (wait: Waiting, stop: Element) => {
    if (range.older > 0) {
      if (step('older', stop)) wait.to = toOldest(keys)[n - range.older]!;
    } else if (reads && loading && pending.current === null) ask(true);
    else step('older', stop);
  };

  const retry = () => {
    fruitless.current = 0;
    if (pending.current === null) read();
    // the button goes while the page is read: the focus stays in the list, at the row the page follows
    const rows = [...root.current!.querySelectorAll<HTMLElement>('[data-key]')];
    focusRow((newest === 'end' ? rows[0] : rows.at(-1)) ?? root.current!, { preventScroll: true });
  };

  const toNewest = () => {
    const base = windowConfig({ size: props.size ?? page * 2, page, maxRows, newest });
    jump.current = true;
    setExtra(0);
    setFocused(null);
    setState(showNewest(base));
    announce(showNewest(base), base);
  };

  // after a jump: the newest row is in view and has the focus
  useLayoutEffect(() => {
    if (!jump.current) return;
    jump.current = false;
    const rows = [...list.current!.querySelectorAll<HTMLElement>('[data-key]')];
    const row = newest === 'end' ? rows.at(-1) : rows[0];
    if (row === undefined) return;
    row.scrollIntoView({ block: newest });
    focusRow(row, { preventScroll: true });
  });

  // another order is read from its first row on: the frame of a capped table goes back to its top
  const ordered = useRef(props.order);
  useLayoutEffect(() => {
    if (ordered.current === props.order) return;
    ordered.current = props.order;
    const row = list.current?.querySelector('[data-key]') ?? null;
    const box = row === null ? window : scrollParent(row);
    if (box !== window && list.current!.contains(box as Element)) (box as Element).scrollTop = 0;
  });

  // the focused row left the list: focus goes to the nearest row still shown (module comment)
  useLayoutEffect(() => {
    const previous = lastShown.current;
    lastShown.current = shownKeys;
    if (focused === null || holding !== null || moved.current === focused) return;
    const key = focused;
    moved.current = key;
    if (props.focusPlaced === key) return; // the caller places it
    if (document.activeElement !== document.body) return; // focus went elsewhere meanwhile
    const index = previous.indexOf(key);
    for (let distance = 1; distance < previous.length; distance += 1) {
      for (const near of [previous[index + distance], previous[index - distance]]) {
        const row = near === undefined || list.current === null ? undefined : rowElement(list.current, near);
        if (row !== undefined) return focusRow(row, { preventScroll: true });
      }
    }
    const first = list.current?.querySelector<HTMLElement>('[data-key]') ?? null;
    if (first !== null) focusRow(first, { preventScroll: true });
  });

  /** The rows a page brought, in the order the hub sent them: those behind the last known one. Where a row that is there
   *  whatever page is loaded stands last (the header of a session), those between it and the newest known one. */
  const broughtBy = (known: ReadonlySet<string>): readonly string[] => {
    const there = new Set(keys);
    const rows = props.sent?.map(getKey).filter((key) => there.has(key)) ?? toOldest(keys);
    const last = behind(rows, known);
    if (last.length > 0) return last;
    return rows.slice(rows.findIndex((key) => known.has(key))).filter((key) => !known.has(key));
  };

  // the answer to a request: its rows are shown (they may lie anywhere in the list), or the caller says that it failed,
  // or it brought nothing to show. A list that was replaced meanwhile (a filter, a first page read anew) answers
  // nothing: its request is forgotten
  useLayoutEffect(() => {
    const asked = pending.current;
    if (asked === null) return;
    if (loading) {
      asked.begun = true;
      if (untaken.current !== null) clearTimeout(untaken.current);
      untaken.current = null;
      return;
    }
    const { known, loaded: before, begun } = asked;
    if (failed) {
      forget();
      waits.current = null;
      return;
    }
    const fresh = keys.filter((key) => !known.has(key));
    const replaced =
      loaded < before ||
      (fresh.length > 0 && loaded === before) ||
      (known.size > 0 && !keys.some((key) => known.has(key)));
    const page = new Set(fresh.length > 0 && !replaced ? broughtBy(known) : []);
    // nothing but live rows yet: the caller did not take the request up (`untaken` ends the wait)
    const quiet = !replaced && page.size === 0 && loaded - before <= fresh.length;
    if (quiet && !begun && hasMore && props.loading !== undefined) return;
    forget();
    /** The end asks for the next page, which waits a while after `EAGER_PAGES` of them. */
    const goOn = () => {
      fruitless.current += 1;
      // a page of another read may arrive during the pause
      if (fruitless.current < EAGER_PAGES || pause.current !== null) return;
      pause.current = setTimeout(() => {
        pause.current = null;
        setRound((value) => value + 1);
      }, PAUSE_MS);
    };
    if (fresh.length > 0 && !replaced) {
      const rows = toOldest(keys);
      if (behind(rows, known).length > 0) fruitless.current = 0;
      else goOn();
      const wait = waits.current;
      if (wait !== null) wait.to = rows.find((key) => page.has(key)) ?? null;
      // the focus goes there, and the window with it (below)
      if (wait !== null && wait.to !== null && !wait.away) return;
      // a page that arrives into the empty list is the list's first window; below rows the window moves on. The focus
      // that stands on the row at the end still asks for the page
      const edge = holding !== null && holding === keys[newest === 'start' ? range.to - 1 : range.from];
      const at = edge ? rowElement(list.current!, holding) : undefined;
      if (known.size === 0 || range.older === 0 || !move(showOlder, 'older', at)) announce(settled, config);
      return;
    }
    setMessage('');
    setRound((value) => value + 1);
    if (replaced) return;
    // no row to show: the end asks again without the reader's coming back to it
    below.current = true;
    goOn();
    // the values of this render; the effect runs when an answer arrives
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [keys, loaded, loading, hasMore, props.failed]);

  // the focus that waits goes to its row, and the window with it; without one it asks on. An end that is gone (the whole
  // list is read) hands it to the last row
  useLayoutEffect(() => {
    const wait = waits.current;
    if (wait === null) return;
    const stop = olderRef.current;
    if (wait.to !== null && !keys.includes(wait.to)) wait.to = null;
    if (stop !== null) {
      // the reader went away from the end: nothing takes them back there
      if (wait.away) return;
      if (wait.to === null) {
        if (failed && range.older === 0) waits.current = null;
        else if (pending.current === null) serve(wait, stop);
        return;
      }
    }
    const shows = wait.to !== null && windowKeys.includes(wait.to);
    if (wait.to !== null && !shows && !wait.away) return goTo(wait.to);
    waits.current = null;
    const key = shows ? wait.to! : toOldest(windowKeys).at(-1);
    const row = key === undefined ? undefined : rowElement(list.current!, key);
    if (row !== undefined) focusRow(row, { preventScroll: wait.away });
  });
  useEffect(
    () => () => {
      if (pause.current !== null) clearTimeout(pause.current);
      pause.current = null;
      if (untaken.current !== null) clearTimeout(untaken.current);
      untaken.current = null;
    },
    [],
  );

  // the ends are watched anew after every change of what an end could bring, and in a capped table also when another row
  // comes to stand at its edge (`ends.ts`)
  const current = useRef(step);
  useLayoutEffect(() => {
    current.current = step;
  });
  const head = props.headAbove === true && newest === 'end';
  const olderWaits = range.older > 0 || reads;
  const newerWaits = range.newer > 0;
  const changes = [range.from, range.to, n, loaded, loading, failed, olderWaits, newerWaits, round];
  useEffect(() => {
    const marks = new Map<EndName, Element>();
    const older = olderWaits ? endMark(list.current, olderRef.current!, newest === 'end') : null;
    if (older !== null && !head) marks.set('older', older);
    if (newerWaits) marks.set('newer', endMark(list.current, newerRef.current!, newest === 'start'));
    const leaveEnds = watchEnds(marks, (end) => current.current(end));
    // a row marks an end only as long as it stands there
    const byRow = [older, ...marks.values()].some((mark) => mark !== null && list.current?.contains(mark));
    const leaveEdges = byRow ? watchEdges(list.current!, () => setRound((value) => value + 1)) : () => undefined;
    const rows = [...(list.current?.querySelectorAll('[data-key]') ?? [])];
    const leaveHead =
      older !== null && head
        ? watchReturn(older, rows.at(-1) ?? null, below, () => current.current('older'))
        : () => undefined;
    return () => {
      leaveEnds();
      leaveEdges();
      leaveHead();
    };
    // `changes` names what the marks depend on
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [newest, head, ...changes]);
  // the keyboard's way: the focus that comes to the row at an end brings the rows behind it. Only its coming counts: a
  // row that keeps the focus while the reader scrolls away must not pull the window back
  useEffect(() => {
    if (holding === null) return;
    const [first, last] = [keys[range.from], keys[range.to - 1]];
    const row = rowElement(list.current!, holding);
    if (holding === (newest === 'start' ? last : first)) current.current('older', row);
    else if (holding === (newest === 'start' ? first : last)) current.current('newer', row);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [holding]);

  // no row to show and nothing further to read
  const stands = n > 0 || props.frame === true;
  if (!stands && !reads) return <>{props.empty ?? null}</>;

  const reading = loading && range.older === 0;
  /** The failed read is all that is left at the older end. */
  const ended = failed && range.older === 0;
  const retryNote = (
    <>
      <span className="px-4 text-red-800">{t('lists.failed')}</span>
      <button type="button" className={`${BUTTON} px-4`} onClick={retry} data-testid={`${testId}.retry`}>
        {t('lists.retry')}
      </button>
    </>
  );
  const olderEnd = olderWaits && (
    <div
      ref={olderRef}
      className={END}
      // a stop of the Tab key (module comment); after a failed read "Try again" is the stop, once no loaded row waits
      tabIndex={ended ? -1 : 0}
      role={ended ? undefined : 'group'}
      aria-label={ended ? undefined : t('lists.loading')}
      onFocus={(event) => {
        if (event.target !== event.currentTarget) return;
        waits.current ??= { to: null, away: false };
        if (waits.current.to === null) serve(waits.current, event.currentTarget);
      }}
      onBlur={(event) => {
        // the browser window that loses the focus leaves it at the element
        if (document.activeElement !== event.currentTarget) waits.current = null;
      }}
      data-list-end="older"
      data-testid={id('older')}
    >
      {ended && retryNote}
      {reading && <span className="inline-flex min-h-11 items-center px-4">{t('lists.loading')}</span>}
    </div>
  );
  const newerEnd = newerWaits && (
    <div ref={newerRef} className="min-h-px" data-list-end="newer" data-testid={id('newer')} />
  );
  const newestButton = newerWaits && (
    <button
      type="button"
      // above the bottom navigation of a phone, which lies over the page
      className={`${NEWEST} ${newest === 'end' ? 'bottom-20 md:bottom-2' : 'top-2'}`}
      onClick={toNewest}
      data-testid={id('newest')}
    >
      {t(props.newestLabel ?? 'lists.newest')}
    </button>
  );
  // -1: the number is not known (WAI-ARIA)
  const setsize = props.total ?? (hasMore || props.uncounted === true ? -1 : n);
  const List = props.as ?? 'ul';
  const shownItems = shown.map((index) => items[index]!);
  return (
    <div ref={root} tabIndex={-1} className="flex flex-col gap-4 focus:outline-none" data-list={props.listId}>
      {newest === 'end' ? (
        olderEnd
      ) : (
        <>
          {newerEnd}
          {newestButton}
        </>
      )}
      {!stands ? (
        (props.empty ?? null)
      ) : (
        <ScrollKeeper
          list={list}
          shown={shownKeys}
          follows={newest === 'start' && settled.mode === 'follow'}
          head={head}
          ascends={newest === 'end'}
          order={props.order}
          onBefore={() => {
            if (waits.current === null || olderRef.current === null) return;
            const { bottom, top } = olderRef.current.getBoundingClientRect();
            waits.current.away = bottom > top && !nearView(olderRef.current);
          }}
        >
          <List
            ref={attach}
            className={props.className}
            // a window of its own (a card table, the board) is no list of rows: the element holds it without list
            // semantics, so assistive technology meets the window's own structure (axe: a list holds list items only)
            role={props.renderWindow === undefined ? undefined : 'presentation'}
            data-testid={testId}
            data-total={n}
            data-shown={shownKeys.length}
            data-mode={settled.mode}
            onBlur={() => setFocused(null)}
            onFocusCapture={
              props.renderWindow === undefined
                ? undefined
                : (event) =>
                    setFocused((event.target as Element).closest<HTMLElement>('[data-key]')?.dataset.key ?? null)
            }
          >
            {props.renderWindow !== undefined ? (
              <li role="presentation" className="list-none">
                {props.renderWindow(shownItems, { positions: shown.map((index) => index + 1), setsize })}
              </li>
            ) : (
              shownItems.map((item, index) => {
                const key = shownKeys[index]!;
                const { className: extraClass = '', ...data } = props.rowAttributes?.(item) ?? {};
                // a list without a window of its own has a row (`Content`)
                const ItemRow = MemoRow!;
                return (
                  <li
                    key={key}
                    data-key={key}
                    tabIndex={-1}
                    // the row that holds the focus, also in a dialog the row opened (its (i) sheet, a portal into the
                    // document body: React passes its focus on to the row, the DOM does not)
                    onFocus={() => setFocused(key)}
                    aria-setsize={setsize}
                    aria-posinset={shown[index]! + 1}
                    className={`${ROW} ${HEIGHT[props.rowHeight ?? 'md']} ${props.rowClassName ?? ''} ${extraClass}`}
                    {...data}
                  >
                    <ItemRow item={item} />
                  </li>
                );
              })
            )}
          </List>
        </ScrollKeeper>
      )}
      {newest === 'end' ? (
        <>
          {newestButton}
          {newerEnd}
        </>
      ) : (
        olderEnd
      )}
      <LiveRegion text={message} testId={id('status')} />
    </div>
  );
}
