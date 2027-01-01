// When the reader comes near an end of a windowed list (`WindowedList.tsx`): each end is watched by an
// `IntersectionObserver`, so the list brings its next rows by itself and needs no control for them. The list watches
// anew after every change, because an observer reports a change only: an end that is still near then reports again.
// A browser without `IntersectionObserver` keeps the keyboard's way (the focus on the first or last row shown).
import type { NewestAt, Reading } from '../../core/lists/window';

export type EndName = 'older' | 'newer';

/** How far beyond the visible part an end counts as near: half of its height. */
export const NEAR_END_MARGIN = '50% 0px';

/** The element that scrolls `node`: the nearest scrollable ancestor, else the page. */
export function scrollParent(node: Element): Element | Window {
  for (let parent = node.parentElement; parent !== null; parent = parent.parentElement) {
    const { overflowY } = getComputedStyle(parent);
    if ((overflowY === 'auto' || overflowY === 'scroll') && parent.scrollHeight > parent.clientHeight) return parent;
  }
  return window;
}

/**
 * The element that marks an end: the row at the edge when the window scrolls in a box of its own inside the list (a
 * capped table: the end of the list stays in view below the box, however far the box is scrolled), else the list's own
 * element at that end. `first`: the end at the top.
 */
export function endMark(list: Element | null, end: Element, first: boolean): Element {
  const rows = list?.querySelectorAll('[data-key]') ?? [];
  const row = rows[first ? 0 : rows.length - 1];
  if (row === undefined) return end;
  const box = scrollParent(row);
  return box !== window && list!.contains(box as Element) ? row : end;
}

/** Whether `row` is in view or within one height of the visible part above or below it: such a row is never dropped,
 *  except when the focus and with it the view go on to new rows (`move` of `WindowedList.tsx`). */
export function nearView(row: Element): boolean {
  return isNear(row.getBoundingClientRect(), visiblePart(row));
}

interface Part {
  readonly top: number;
  readonly bottom: number;
}

/** The visible part of what scrolls `row`. */
function visiblePart(row: Element): Part {
  const box = scrollParent(row);
  return box === window ? { top: 0, bottom: window.innerHeight } : (box as Element).getBoundingClientRect();
}

function isNear({ top, bottom, height }: DOMRect, view: Part): boolean {
  const margin = view.bottom - view.top;
  return height > 0 && bottom > view.top - margin && top < view.bottom + margin;
}

/** The rows of `list` in the order of the document. What carries a key inside a row (the link of a task, `KeyText`) is none. */
function rowsIn(list: Element | null): HTMLElement[] {
  return [...(list?.querySelectorAll<HTMLElement>('[data-key]') ?? [])].filter((row) => {
    const outer = row.parentElement!.closest('[data-key]');
    return outer === null || !list!.contains(outer);
  });
}

/** A row that is shown whatever page is loaded (the header of a session): older lines come in below it. */
const stands = (row: HTMLElement): boolean => row.dataset.standing !== undefined;

/** The row that is held while rows above it get their real height (`ScrollKeeper.settle` of `WindowedList.tsx`). */
export interface Hold {
  readonly row: HTMLElement;
  /** How far it stands from its place right now, because a row above it was drawn since the last correction. */
  readonly moved: () => number;
  /** Where a row stood after the last correction. */
  readonly place: (row: Element) => number | undefined;
}

/** A row and its place on the screen. */
export interface Line {
  readonly row: HTMLElement;
  readonly key: string;
  /** Its top edge now, or its place where it is held. */
  readonly top: number;
}

/** The row that keeps its place on the screen when the rows change, and the ones in view below it that stay, too. */
export interface Anchor extends Line {
  readonly next: readonly Line[];
}

/** What the reader sees of a list, for the window after a change of the rows (`holdWindow`) and for the scroll offset that
 *  goes with it (`ScrollKeeper`): both take the same row, `anchor`. */
export class Eye {
  private list: Element | null = null;
  private held: Hold | null = null;

  /** The element that holds the rows now. */
  look(list: Element | null): void {
    this.list = list;
  }

  /** The row that is held from now on, or none. */
  hold(held: Hold | null): void {
    this.held = held;
  }

  get holds(): boolean {
    return this.held !== null;
  }

  rows(): HTMLElement[] {
    return rowsIn(this.list);
  }

  /** The visible part of the box in which `row` scrolls, a capped frame inside the list for one, moved with the held row. */
  view(row: Element): Part {
    const { top, bottom } = visiblePart(row);
    const moved = this.held?.moved() ?? 0;
    return { top: top + moved, bottom: bottom + moved };
  }

  /**
   * The row the reader's place is kept by: the topmost one in view by its place on the screen, in whatever column, if it is
   * among `stays`; else the nearest one below it that is, else the nearest one above. A row that stands whatever page is
   * loaded never is: older lines come in between it and the lines being read. While nothing else is in view there is none,
   * and that row stays where it is by itself. A row that is held is held on (`rowHeldOn`). `now` gives the position of a row
   * after the change.
   */
  anchor(stays: ReadonlySet<string>, now: (key: string) => number | undefined): Anchor | undefined {
    const rows = this.rows();
    if (rows.length === 0) return undefined;
    const view = this.view(rows[0]!);
    const places = rows.map((row) => ({ row, key: row.dataset.key!, place: row.getBoundingClientRect() }));
    const seen = places.filter(({ place }) => place.bottom > view.top && place.top < view.bottom);
    if (seen.length > 0 && seen.every(({ row }) => stands(row))) return undefined;
    // a row that draws nothing has no place
    const lines = places
      .filter(({ row, key, place }) => !stands(row) && stays.has(key) && place.bottom !== place.top)
      .sort((a, b) => a.place.top - b.place.top);
    const held = this.held && rowHeldOn(viewOf(rows, view.top, view.bottom), this.held.row.dataset.key!, now)?.key;
    const found =
      lines.find(({ key }) => key === held) ?? lines.find(({ place }) => place.bottom > view.top) ?? lines.at(-1);
    if (found === undefined) return undefined;
    const line = ({ row, key, place }: typeof found): Line => ({ row, key, top: this.held?.place(row) ?? place.top });
    const next = lines.slice(lines.indexOf(found) + 1).filter((one) => seen.includes(one));
    return { ...line(found), next: next.map(line) };
  }

  reading(newest: NewestAt): Reading {
    const rows = this.rows();
    const anchor: Reading['anchor'] = (stays, now) => this.anchor(stays, (key) => now.get(key))?.key;
    if (rows.length === 0) return { near: [], atNewest: false, anchor };
    const view = this.view(rows[0]!);
    const places = rows.map((row) => ({ row, place: row.getBoundingClientRect() }));
    return {
      near: places.filter(({ row, place }) => !stands(row) && isNear(place, view)).map(({ row }) => row.dataset.key!),
      atNewest: places.every(({ place }) =>
        newest === 'start' ? place.top >= view.top : place.bottom <= view.bottom + 1,
      ),
      anchor,
    };
  }
}

/** A row that reaches into the visible part: its position among the rows, its distance from the top edge, and how many of
 *  the `loaded` rows of its `View` stand above it. */
export interface RowInView {
  readonly key: string;
  readonly index: number;
  readonly offset: number;
  readonly loadedAbove: number;
}

/** What the reader sees of a list: the rows in view, and the keys of the loaded rows, in view or not, both in their
 *  order. Below a loaded row no older row comes in, so two kinds of rows are none: one marked `data-standing`, which is
 *  shown whatever page is loaded, and one that stands beside the window with further rows of the list between it and the
 *  next one (the focused row the window left, `WindowedList.tsx`). */
export interface View {
  readonly rows: readonly RowInView[];
  readonly loaded: readonly string[];
}

/** Whether rows of the list that are not shown stand between two rows shown (their positions in the whole list). */
const apart = (row: HTMLElement, next: HTMLElement | undefined): boolean =>
  next !== undefined && Number(next.getAttribute('aria-posinset')) > Number(row.getAttribute('aria-posinset')) + 1;

/** The view of `rows` whose visible part goes from `edge` to `bottom`. */
export function viewOf(rows: readonly HTMLElement[], edge: number, bottom: number): View {
  const view: RowInView[] = [];
  const loaded: string[] = [];
  rows.forEach((row, index) => {
    const key = row.dataset.key!;
    const box = row.getBoundingClientRect();
    if (box.bottom > edge && box.top < bottom)
      view.push({ key, index, offset: box.top - edge, loadedAbove: loaded.length });
    // a row that draws nothing has no height
    if (row.dataset.standing === undefined && box.bottom > box.top && !apart(row, rows[index + 1])) loaded.push(key);
  });
  return { rows: view, loaded };
}

/**
 * The row in view whose place the reader keeps when older rows came in between two rows in view: the first one below
 * the last such place, undefined when none came in there. Older lines of a session come in below the rows that stand
 * above the loaded lines whatever page is loaded (the header of each main session, a stop or a failure of a session),
 * the older rows of the window below a focused row it left: held at one of those, the lines being read would be pushed
 * out of the view. A run of tool calls or file changes that older ones join is a new row in the place of the old one,
 * and counts as such a place. What comes in below a loaded row that stays is no older line (an answer above a waiting
 * prompt, the line of a finished turn) and moves no reader. `now` gives the position of a row after the change.
 */
export function rowBelowInserted(view: View, now: (key: string) => number | undefined): RowInView | undefined {
  const stays = view.loaded.findIndex((key) => now(key) !== undefined);
  let found: RowInView | undefined;
  let above: { readonly index: number; readonly at: number } | undefined;
  /** The rows that went since the one `above`. */
  let gone = 0;
  for (const row of view.rows) {
    if (stays >= 0 && row.loadedAbove > stays) break;
    const at = now(row.key);
    if (at === undefined) {
      gone += 1;
      continue;
    }
    if (above !== undefined && at - above.at > row.index - above.index - gone) found = row;
    above = { index: row.index, at };
    gone = 0;
  }
  return found;
}

/**
 * The row in view that is held on when the rows change again while the row `key` is held (`settling`): that one, or the
 * next one that stays when it goes. When rows came in between it and a loaded row above it, those are no older ones (an
 * answer above a waiting prompt), and the row above them is held, as it is at any other time.
 */
export function rowHeldOn(view: View, key: string, now: (key: string) => number | undefined): RowInView | undefined {
  const from = view.rows.findIndex((row) => row.key === key);
  const loaded = new Set(view.loaded);
  let below = false;
  let above: { readonly row: RowInView; readonly at: number } | undefined;
  for (const [index, row] of view.rows.entries()) {
    const at = now(row.key);
    if (at === undefined) continue;
    if (below && at - above!.at > row.index - above!.row.index) return above!.row;
    if (from >= 0 && index >= from) return row;
    below ||= loaded.has(row.key);
    above = { row, at };
  }
  return undefined;
}

/** The scroll boxes in which a list holds a line right now while rows that came in get their real height
 *  (`ScrollKeeper.settle` of `WindowedList.tsx`): nothing else corrects their position meanwhile. */
export const settling = new WeakSet<Element | Window>();

/** Watches the marks of the ends until the returned function is called. `onNear` says whether it did something: after
 *  that nothing more is reported, the list watches anew once the change is on screen. */
export function watchEnds(marks: ReadonlyMap<EndName, Element>, onNear: (end: EndName) => boolean): () => void {
  if (typeof IntersectionObserver === 'undefined') return () => undefined;
  let done = false;
  const observers = [...marks].map(([name, mark]) => {
    const box = scrollParent(mark);
    const observer = new IntersectionObserver(
      (entries) => {
        if (!done && entries.some((entry) => entry.isIntersecting)) done = onNear(name);
      },
      { root: box === window ? null : (box as Element), rootMargin: NEAR_END_MARGIN },
    );
    observer.observe(mark);
    return observer;
  });
  return () => {
    for (const observer of observers) observer.disconnect();
  };
}

/** Calls `onBack` when `stop`, the element at which the focus waits, comes near the view: also when the reader scrolls the
 *  page and the list hears nothing of it. */
export function watchStop(stop: Element, onBack: () => void): () => void {
  if (typeof IntersectionObserver === 'undefined') return () => undefined;
  const box = scrollParent(stop);
  const observer = new IntersectionObserver(
    (entries) => {
      if (entries.at(-1)!.isIntersecting && nearView(stop)) onBack();
    },
    { root: box === window ? null : (box as Element), rootMargin: NEAR_END_MARGIN },
  );
  observer.observe(stop);
  return () => observer.disconnect();
}

/**
 * Calls `onChange` once, when another row stands at the top or the bottom of `list` than now: the row there was removed
 * (a focused row the window had left goes with the focus) or the rows were ordered anew, also by the table that shows
 * them, of which the list itself hears nothing. A row that marks an end (`endMark`) marks it no longer then.
 */
export function watchEdges(list: Element, onChange: () => void): () => void {
  const edges = () => {
    const rows = list.querySelectorAll('[data-key]');
    return [rows[0], rows[rows.length - 1]] as const;
  };
  const [top, bottom] = edges();
  const observer = new MutationObserver(() => {
    const now = edges();
    if (now[0] === top && now[1] === bottom) return;
    observer.disconnect();
    onChange();
  });
  observer.observe(list, { childList: true, subtree: true });
  return () => observer.disconnect();
}

/** The view and everything below it: an element outside of it is above the view. */
export const BELOW_MARGIN = '-1px 0px 10000000px 0px';

/** Whether the whole height of `row` is in view: nothing of the list stands below the view. */
function endInView(row: Element): boolean {
  const { bottom, height } = row.getBoundingClientRect();
  if (!(height > 0)) return false;
  const box = scrollParent(row);
  return bottom <= (box === window ? window.innerHeight : (box as Element).getBoundingClientRect().bottom);
}

/**
 * Watches the end at the top of a list that stands below the head of its page. That end is in view when the page opens,
 * so being near it says nothing: `onReturn` is called when the reader comes back to it from below. `below` remembers
 * that the reader went past it, also while the list watches anew. A list whose `last` row is in view with it cannot be
 * scrolled past its end and reads on at once. `onReturn` says whether it did something, as in `watchEnds`.
 */
export function watchReturn(
  mark: Element,
  last: Element | null,
  below: { current: boolean },
  onReturn: () => boolean,
): () => void {
  if (typeof IntersectionObserver === 'undefined') return () => undefined;
  const box = scrollParent(mark);
  let done = false;
  const observer = new IntersectionObserver(
    (entries) => {
      if (done) return;
      if (!entries.at(-1)!.isIntersecting) {
        below.current = true;
        return;
      }
      if (!below.current && !(last === null || endInView(last))) return;
      done = onReturn();
      if (done) below.current = false;
    },
    { root: box === window ? null : (box as Element), rootMargin: BELOW_MARGIN },
  );
  observer.observe(mark);
  return () => observer.disconnect();
}
