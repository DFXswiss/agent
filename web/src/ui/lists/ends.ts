// When the reader comes near an end of a windowed list (`WindowedList.tsx`): each end is watched by an
// `IntersectionObserver`, so the list brings its next rows by itself and needs no control for them. The list watches
// anew after every change, because an observer reports a change only: an end that is still near then reports again.
// A browser without `IntersectionObserver` keeps the keyboard's way (the focus on the first or last row shown).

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

/** Whether `row` is in view or within one height of the visible part above or below it: such a row is never dropped. */
export function nearView(row: Element): boolean {
  const { top, bottom, height } = row.getBoundingClientRect();
  if (!(height > 0)) return false;
  const box = scrollParent(row);
  const view = box === window ? { top: 0, bottom: window.innerHeight } : (box as Element).getBoundingClientRect();
  const margin = view.bottom - view.top;
  return bottom > view.top - margin && top < view.bottom + margin;
}

/** A row that reaches into the visible part: its position among the rows, its distance from the top edge, and whether a
 *  loaded row stands above it, in view or not. */
export interface RowInView {
  readonly key: string;
  readonly index: number;
  readonly offset: number;
  readonly belowLoaded: boolean;
}

/** The rows of `rows` that reach into the visible part (`edge` to `bottom`), in their order. A row marked `data-standing`
 *  is no loaded one: it is shown whatever page is loaded. */
export function rowsInView(rows: readonly HTMLElement[], edge: number, bottom: number): RowInView[] {
  const view: RowInView[] = [];
  let belowLoaded = false;
  rows.forEach((row, index) => {
    const box = row.getBoundingClientRect();
    if (box.bottom > edge && box.top < bottom)
      view.push({ key: row.dataset.key!, index, offset: box.top - edge, belowLoaded });
    // a row that draws nothing has no height
    if (row.dataset.standing === undefined && box.bottom > box.top) belowLoaded = true;
  });
  return view;
}

/**
 * The row of `view` whose place the reader keeps when older rows came in between two rows in view: the first one below
 * the last such place, undefined when none came in there. Older lines of a session come in below the rows that stand
 * above the loaded lines whatever page is loaded (the header of each main session, a stop or a failure of a session):
 * held at one of those, the lines being read would be pushed out of the view. What comes in below a loaded row is no
 * older line (an answer above a waiting prompt, the line of a finished turn) and moves no reader. `now` gives the
 * position of a row after the change.
 */
export function rowBelowInserted(
  view: readonly RowInView[],
  now: (key: string) => number | undefined,
): RowInView | undefined {
  let found: RowInView | undefined;
  let above: { readonly index: number; readonly at: number } | undefined;
  for (const row of view) {
    if (row.belowLoaded) break;
    const at = now(row.key);
    if (at === undefined) continue;
    if (above !== undefined && at - above.at > row.index - above.index) found = row;
    above = { index: row.index, at };
  }
  return found;
}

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
