// U-WEB-ui-lists-scroll (06-web.md section 12.4): what a list page relies on (the lists of a GitHub owner first) - rows
// come when an end is near or the Tab key reaches it, one page at a time, within the bound of rows and without a
// control; a failed read keeps the rows and is repeated on request only. Where the focus goes is held by
// `windowed-list.test.tsx`.
import { act, fireEvent, render, screen } from '@testing-library/react';
import { useCallback, useState } from 'react';
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest';
import { createI18n } from '../../../src/core/i18n';
import { I18nProvider } from '../../../src/ui/i18n';
import { EAGER_PAGES, PAUSE_MS, WindowedList, type WindowedListProps } from '../../../src/ui/lists/WindowedList';

interface Item {
  readonly id: string;
}
const Row = ({ item }: { readonly item: Item }) => (
  <button type="button" data-testid="row">
    {item.id}
  </button>
);
const key = (item: Item) => item.id;
const make = (count: number): Item[] => Array.from({ length: count }, (_, at) => ({ id: `r${at}` }));
const shown = () => screen.queryAllByTestId('row').map((row) => row.textContent);
const span = (from: number, to: number) => Array.from({ length: to - from }, (_, at) => `r${from + at}`);

type Props = Partial<WindowedListProps<Item>> & { readonly items: readonly Item[] };
const view = (props: Props) => (
  <I18nProvider value={createI18n('en')}>
    <WindowedList<Item>
      listId="notifications"
      getKey={key}
      Row={Row}
      newest="start"
      size={4}
      page={2}
      maxRows={6}
      testId="list"
      {...props}
    />
  </I18nProvider>
);

let watching: { readonly targets: Set<Element>; readonly report: IntersectionObserverCallback }[] = [];
/** Whether an end is watched; with `near` the reader comes near it. */
function end(name: 'older' | 'newer', near = true): boolean {
  const mark = screen.queryByTestId(`list.${name}`);
  const found = watching.find(({ targets }) => mark !== null && targets.has(mark));
  if (found === undefined) return false;
  act(() =>
    found.report([{ target: mark!, isIntersecting: near } as unknown as IntersectionObserverEntry], null as never),
  );
  return true;
}

beforeEach(() => {
  vi.stubGlobal(
    'IntersectionObserver',
    class {
      readonly entry;
      constructor(report: IntersectionObserverCallback) {
        this.entry = { targets: new Set<Element>(), report };
        watching.push(this.entry);
      }
      observe(target: Element) {
        this.entry.targets.add(target);
      }
      disconnect() {
        watching = watching.filter((other) => other !== this.entry);
      }
    },
  );
});
afterEach(() => {
  watching = [];
  vi.unstubAllGlobals();
});

/**
 * Lays the page out until the test ends: rows 100 px high below each other in a view of 100 px, each end of the list 1 px
 * high beside them. `scrolled` is how far the reader went down, `end` where the older end stands when not below the rows.
 */
function laidOut(): { scrolled: number; end?: number } {
  const place: { scrolled: number; end?: number } = { scrolled: 0 };
  const height = window.innerHeight;
  window.innerHeight = 100;
  vi.stubGlobal('scrollBy', vi.fn());
  const { scrollBy } = Element.prototype;
  Element.prototype.scrollBy = vi.fn();
  const spy = vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
    const rows = [...document.querySelectorAll('[data-key]')];
    const older = place.end ?? rows.length * 100;
    const mark = this.dataset.listEnd;
    // what is neither a row nor an end is the frame the rows scroll in: it fills the view
    if (mark === undefined && !rows.includes(this)) return { top: 0, bottom: 100, height: 100 } as DOMRect;
    const top = (mark === undefined ? rows.indexOf(this) * 100 : mark === 'older' ? older : 0) - place.scrolled;
    const size = mark === undefined ? 100 : 1;
    return { top, bottom: top + size, height: size } as DOMRect;
  });
  onTestFinished(() => {
    spy.mockRestore();
    Element.prototype.scrollBy = scrollBy;
    window.innerHeight = height;
  });
  return place;
}

/** A capped table: its rows scroll in a frame of their own, and its button turns their order around, of which the list
 *  hears nothing. */
function Capped({ items }: { readonly items: readonly Item[] }) {
  const [turned, setTurned] = useState(false);
  const frame = useCallback((node: HTMLElement | null) => {
    if (node === null) return;
    Object.defineProperty(node, 'scrollHeight', { value: 500 });
    Object.defineProperty(node, 'clientHeight', { value: 100 });
  }, []);
  return (
    <div ref={frame} style={{ overflowY: 'auto' }} data-testid="frame">
      <button type="button" data-testid="turn" onClick={() => setTurned(!turned)}>
        turn
      </button>
      {(turned ? [...items].reverse() : items).map((item) => (
        <p key={item.id} data-key={item.id}>
          <Row item={item} />
        </p>
      ))}
    </div>
  );
}
const capped = (items: readonly Item[], props: Partial<Props> = {}) =>
  view({ items, renderWindow: (rows) => <Capped items={rows} />, ...props });

/** The reader comes near the first or last row in the frame; whether that very row is watched. */
function edge(at: 0 | -1): boolean {
  const row = [...document.querySelectorAll('[data-key]')].at(at)!;
  const found = watching.find(({ targets }) => targets.has(row));
  if (found === undefined) return false;
  act(() =>
    found.report([{ target: row, isIntersecting: true } as unknown as IntersectionObserverEntry], null as never),
  );
  return true;
}

describe('a capped table that brings rows while its frame is scrolled', () => {
  it('goes on at the row at its edge once a focused row the window had left is gone', async () => {
    render(capped(make(9)));
    act(() => screen.getAllByTestId('row')[0]!.focus());
    edge(-1);
    edge(-1);
    // the focused row stays at the edge of the window that left it
    expect(shown()).toEqual(['r0', ...span(2, 8)]);
    await act(async () => screen.getAllByTestId('row')[0]!.blur());
    expect(shown()).toEqual(span(2, 8));
    expect(edge(0)).toBe(true);
    expect(shown()).toEqual(span(0, 6));
  });

  it('goes on at the row at its edge after the table ordered its rows anew', async () => {
    render(capped(make(9)));
    await act(async () => fireEvent.click(screen.getByTestId('turn')));
    expect(shown()).toEqual(span(0, 4).reverse());
    expect(edge(-1)).toBe(true);
    expect(shown()).toEqual(span(0, 6).reverse());
  });

  it('keeps its bound after a late word of the row at its edge, and goes on when the reader returns to it', () => {
    const place = laidOut();
    render(capped(make(10)));
    place.scrolled = 300;
    edge(-1);
    place.scrolled = 0;
    edge(-1);
    expect(shown()).toEqual(span(0, 6));
    place.scrolled = 500;
    edge(-1);
    expect(shown()).toEqual(span(2, 8));
  });

  it('shows another order from its first row on, within its bound', () => {
    const place = laidOut();
    const list = render(capped(make(14), { order: 'asc' }));
    place.scrolled = 300;
    edge(-1);
    place.scrolled = 500;
    edge(-1);
    expect(shown()).toEqual(span(2, 8));
    const frame = screen.getByTestId('frame');
    frame.scrollTop = 500;
    list.rerender(capped(make(14), { order: 'asc' }));
    expect(frame.scrollTop).toBe(500);
    list.rerender(capped(make(14).reverse(), { order: 'desc' }));
    expect(shown()).toEqual(span(10, 14).reverse());
    expect(frame.scrollTop).toBe(0);
    // all of them are reached, never more than the bound at once
    const seen = new Set(shown());
    for (let move = 0; move < 5; move += 1) {
      place.scrolled = shown().length * 100 - 100;
      edge(-1);
      expect(shown().length).toBeLessThanOrEqual(6);
      for (const row of shown()) seen.add(row);
    }
    expect(seen.size).toBe(14);
    expect(shown()).toEqual(span(0, 6).reverse());
  });

  it('is small again in another order after it grew on a tall screen', () => {
    const place = laidOut();
    const list = render(view({ items: make(14), order: 'asc' }));
    window.innerHeight = 1000;
    end('older');
    end('older');
    expect(shown()).toEqual(span(0, 8));
    window.innerHeight = 100;
    list.rerender(view({ items: make(14).reverse(), order: 'desc' }));
    place.scrolled = 300;
    end('older');
    place.scrolled = 500;
    end('older');
    expect(shown()).toEqual(span(6, 12).reverse());
  });

  it('holds no row of the order before in another one', () => {
    const place = laidOut();
    const list = render(view({ items: make(4), order: 'asc' }));
    place.scrolled = 200;
    list.rerender(view({ items: make(4).reverse(), order: 'desc' }));
    expect(window.scrollBy).not.toHaveBeenCalled();
  });

  it('goes to the lines of a page that stand between the newest known line and a header', () => {
    const paging = { hasMore: true, onLoadMore: vi.fn(), loading: false, failed: false, newest: 'end' } as const;
    const head = { id: 'head' };
    const rowAttributes = ({ id }: Item) => (id === 'head' ? { 'data-standing': true } : {});
    const list = render(view({ items: [head, ...make(8).slice(6)], ...paging, rowAttributes }));
    act(() => screen.getByTestId('list.older').focus());
    expect(paging.onLoadMore).toHaveBeenCalledTimes(1);
    list.rerender(view({ items: [head, ...make(8).slice(6)], ...paging, rowAttributes, loading: true }));
    list.rerender(view({ items: [head, ...make(9).slice(4)], ...paging, rowAttributes }));
    expect(document.activeElement).toHaveAttribute('data-key', 'r5');
  });

  it('takes another order before it has a row', () => {
    const list = render(view({ items: [], order: 'asc', hasMore: true, onLoadMore: vi.fn(), loading: true }));
    list.rerender(view({ items: [], order: 'desc', hasMore: true, onLoadMore: vi.fn(), loading: true }));
    list.rerender(view({ items: make(6), order: 'desc' }));
    expect(shown()).toEqual(span(0, 4));
  });

  it('grows at the newer end of a tall screen also while the focus waits at the older one', () => {
    const place = laidOut();
    const paging = { hasMore: true, onLoadMore: vi.fn(), loading: false, failed: false };
    render(view({ items: make(8), ...paging }));
    place.scrolled = 300;
    end('older');
    place.scrolled = 500;
    end('older');
    expect(shown()).toEqual(span(2, 8));
    act(() => screen.getByTestId('list.older').focus());
    expect(paging.onLoadMore).toHaveBeenCalledTimes(1);
    place.scrolled = 0;
    window.innerHeight = 1000;
    end('newer');
    expect(shown()).toEqual(span(0, 8));
  });

  it('reads on at the end of an order whose next pages stand above it, after the first ones with a pause', () => {
    vi.useFakeTimers();
    onTestFinished(() => void vi.useRealTimers());
    const place = laidOut();
    const paging = { hasMore: true, onLoadMore: vi.fn(), loading: false, failed: false, order: 'desc' };
    const turned = (count: number, props: Partial<Props> = {}) =>
      capped(make(count).reverse(), { ...paging, ...props });
    const list = render(turned(4));
    place.scrolled = 300;
    let count = 4;
    const answer = () => {
      list.rerender(turned(count, { loading: true }));
      list.rerender(turned((count += 2)));
      place.scrolled = shown().length * 100 - 100;
    };
    for (let page = 1; page <= EAGER_PAGES; page += 1) {
      edge(-1);
      expect(paging.onLoadMore).toHaveBeenCalledTimes(page);
      answer();
    }
    // the last row stays where it is, and the rows that came in above it wait there
    expect(shown()).toEqual(span(0, 6).reverse());
    edge(-1);
    expect(paging.onLoadMore).toHaveBeenCalledTimes(EAGER_PAGES);
    act(() => vi.advanceTimersByTime(PAUSE_MS));
    edge(-1);
    expect(paging.onLoadMore).toHaveBeenCalledTimes(EAGER_PAGES + 1);
  });

  it('keeps the last row of an order in its place when a page comes in above it at exactly a hundred rows', () => {
    const place = laidOut();
    const paging = { hasMore: true, onLoadMore: vi.fn(), loading: false, failed: false, order: 'desc' };
    const turned = (count: number, loading = false) =>
      capped(make(count).reverse(), { ...paging, size: 100, page: 50, maxRows: 100, loading });
    const list = render(turned(100));
    place.scrolled = 9900;
    edge(-1);
    expect(paging.onLoadMore).toHaveBeenCalledTimes(1);
    list.rerender(turned(100, true));
    list.rerender(turned(150));
    expect(shown()).toEqual(span(0, 100).reverse());
    // nor did it stand elsewhere in between
    expect(Element.prototype.scrollBy).not.toHaveBeenCalled();
  });

  // the numbers of the rows loaded and of all rows once the page is there, in the order of the list; the page's first one
  it.each([
    { order: 'oldest first', before: [4, 5, 6, 7], after: [0, 1, 2, 3, 4, 5, 6, 7], first: 'r0' },
    { order: 'newest first', before: [7, 6, 5, 4], after: [7, 6, 5, 4, 3, 2, 1, 0], first: 'r3' },
    { order: 'by title', before: [1, 2, 7, 8], after: [1, 2, 3, 4, 5, 6, 7, 8], first: 'r3' },
    { order: 'by state', before: [1, 3, 5, 7], after: [0, 1, 2, 3, 4, 5, 6, 7], first: 'r0' },
    { order: 'by workgroup', before: [1, 2, 4, 5], after: [0, 1, 2, 3, 4, 5, 6, 7], first: 'r0' },
  ])('sends the focus that waits at the end to the first new row, $order', ({ order, before, after, first }) => {
    const rows = (numbers: readonly number[]) => numbers.map((number) => ({ id: `r${number}` }));
    // a window the page fills, and one with room for it
    const sizes = [
      { size: 4, maxRows: 6 },
      { size: 10, maxRows: 10 },
    ];
    for (const { hasMore, ...size } of [true, false].flatMap((more) =>
      sizes.map((one) => ({ ...one, hasMore: more })),
    )) {
      const place = laidOut();
      const paging = { hasMore: true, onLoadMore: vi.fn(), loading: false, failed: false, order, ...size };
      const live = { id: 'live' };
      // as the hub sends them: a live row first, the rows of the page last
      const sent = [live, ...rows(before), ...rows(after.filter((number) => !before.includes(number)))].map(key);
      const list = render(capped(rows(before), { ...paging, sent: rows(before).map(key) }));
      // the frame is scrolled to its top, and the end below it is in view
      place.end = 50;
      act(() => screen.getByTestId('list.older').focus());
      expect(paging.onLoadMore).toHaveBeenCalledTimes(1);
      // a row that comes in while the page is read is no answer
      list.rerender(
        capped([live, ...rows(before)], { ...paging, sent: [live, ...rows(before)].map(key), loading: true }),
      );
      expect(screen.getByTestId('list.older')).toHaveFocus();
      list.rerender(capped([live, ...rows(after)], { ...paging, sent, hasMore }));
      expect(document.activeElement).toHaveTextContent(first);
      expect(shown().length).toBeLessThanOrEqual(size.maxRows);
      list.unmount();
    }
  });

  it('counts the row at the edge of the frame also where the focused end stands far below it', () => {
    const place = laidOut();
    place.scrolled = 200;
    place.end = 5000;
    render(capped(make(8), { maxRows: 4 }));
    act(() => screen.getByTestId('list.older').focus());
    expect(shown()).toEqual(span(2, 6));
  });

  it('brings each page for the focus that waits below the frame scrolled to its top, and never grows', () => {
    const place = laidOut();
    const paging = { hasMore: true, onLoadMore: vi.fn(), loading: false, failed: false };
    const list = render(capped(make(6), paging));
    place.scrolled = 300;
    edge(-1);
    expect(shown()).toEqual(span(0, 6));
    place.scrolled = 0;
    place.end = 50;
    for (const count of [6, 8, 10]) {
      act(() => screen.getByTestId('list.older').focus());
      expect(paging.onLoadMore).toHaveBeenCalledTimes(count / 2 - 2);
      list.rerender(capped(make(count), { ...paging, loading: true }));
      list.rerender(capped(make(count + 2), paging));
      expect(shown()).toEqual(span(count - 4, count + 2));
      expect(document.activeElement).toHaveTextContent(`r${count}`);
    }
  });
});

describe('a list that brings rows while scrolling', () => {
  it('moves its window at both ends, bounded and without a control', () => {
    render(view({ items: make(9) }));
    expect(shown()).toEqual(span(0, 4));
    expect(screen.getAllByRole('button')).toHaveLength(4);
    end('older', false);
    expect(shown()).toEqual(span(0, 4));
    end('older');
    end('older');
    expect(shown()).toEqual(span(2, 8));
    expect(screen.getByTestId('list.status')).toHaveTextContent('Showing entries 3–8 of 9');
    end('older');
    expect(shown()).toEqual(span(3, 9));
    // the whole list is read: only the way back is left
    expect(end('older')).toBe(false);
    end('newer');
    end('newer');
    expect(shown()).toEqual(span(0, 6));
    expect(end('newer')).toBe(false);
  });

  it('reads the next page once at the loaded end and shows it when it arrives', () => {
    const onLoadMore = vi.fn();
    const paging = { hasMore: true, onLoadMore, loading: false, failed: false };
    const list = render(view({ items: make(4), ...paging }));
    end('older');
    expect(onLoadMore).toHaveBeenCalledTimes(1);
    list.rerender(view({ items: make(4), ...paging, loading: true }));
    expect(screen.getByTestId('list.older')).toHaveTextContent('Loading…');
    end('older');
    expect(onLoadMore).toHaveBeenCalledTimes(1);
    list.rerender(view({ items: make(8), ...paging }));
    expect(shown()).toEqual(span(0, 6));
    expect(onLoadMore).toHaveBeenCalledTimes(1);
  });

  it('keeps its bound when a page arrives after the reader went back, and goes on when they return', () => {
    const place = laidOut();
    const onLoadMore = vi.fn();
    const paging = { hasMore: true, onLoadMore, loading: false, failed: false };
    const list = render(view({ items: make(6), ...paging }));
    place.scrolled = 300;
    end('older');
    expect(shown()).toEqual(span(0, 6));
    for (let loaded = 6; loaded < 14; loaded += 2) {
      const window = span(loaded - 6, loaded);
      // down at the loaded end: the next page is read, and the reader goes back up while it is on its way
      place.scrolled = 500;
      end('older');
      expect(onLoadMore).toHaveBeenCalledTimes(loaded / 2 - 2);
      list.rerender(view({ items: make(loaded), ...paging, loading: true }));
      place.scrolled = 0;
      list.rerender(view({ items: make(loaded + 2), ...paging }));
      expect(shown()).toEqual(window);
      // a late word of the observer moves nothing either, and the end is watched on
      end('older');
      expect(shown()).toEqual(window);
      // back at the end the rows of that page come
      place.scrolled = 500;
      end('older');
      expect(shown()).toEqual(span(loaded - 4, loaded + 2));
    }
  });

  it('moves nothing by a late word of the newer end, and goes on there when the reader returns', () => {
    const place = laidOut();
    render(view({ items: make(10) }));
    place.scrolled = 500;
    for (let move = 0; move < 3; move += 1) end('older');
    expect(shown()).toEqual(span(4, 10));
    end('newer');
    expect(shown()).toEqual(span(4, 10));
    place.scrolled = 0;
    end('newer');
    expect(shown()).toEqual(span(2, 8));
  });

  it('keeps its bound when the browser window gives a row out of view its focus back', () => {
    const place = laidOut();
    render(view({ items: make(10) }));
    place.scrolled = 300;
    end('older');
    const last = () => screen.getAllByTestId('row').at(-1)!;
    for (let round = 0; round < 3; round += 1) {
      place.scrolled = 0;
      act(() => last().focus());
      expect(shown()).toEqual(span(0, 6));
      act(() => last().blur());
    }
    // in view its focus brings the next rows
    place.scrolled = 500;
    act(() => last().focus());
    expect(shown()).toEqual(span(2, 8));
  });

  it('brings rows for the focus on its last row also where the end stands far below it, as on a board', () => {
    const place = laidOut();
    place.end = 5000;
    // the view shows all the rows: none of them may go
    window.innerHeight = 1000;
    render(view({ items: make(10) }));
    for (const count of [6, 8]) {
      act(() => screen.getAllByTestId('row').at(-1)!.focus());
      expect(shown()).toEqual(span(0, count));
    }
  });

  it('brings the page that the focus on its last row asked for where the end stands far below that row', () => {
    const place = laidOut();
    place.end = 5000;
    window.innerHeight = 1000;
    const paging = { hasMore: true, onLoadMore: vi.fn(), loading: false, failed: false };
    const list = render(view({ items: make(6), ...paging }));
    act(() => screen.getAllByTestId('row').at(-1)!.focus());
    act(() => screen.getAllByTestId('row').at(-1)!.focus());
    expect(paging.onLoadMore).toHaveBeenCalledTimes(1);
    list.rerender(view({ items: make(6), ...paging, loading: true }));
    list.rerender(view({ items: make(8), ...paging }));
    expect(shown()).toEqual(span(0, 8));
  });

  it('brings the page that the focus on the first row of an ascending list asked for', () => {
    const place = laidOut();
    place.end = -5000;
    window.innerHeight = 1000;
    const paging = { hasMore: true, onLoadMore: vi.fn(), loading: false, failed: false };
    const ascending = (from: number, loading: boolean) =>
      view({ items: make(8).slice(from), newest: 'end', size: 6, ...paging, loading });
    const list = render(ascending(2, false));
    act(() => screen.getAllByTestId('row')[0]!.focus());
    expect(paging.onLoadMore).toHaveBeenCalledTimes(1);
    list.rerender(ascending(2, true));
    list.rerender(ascending(0, false));
    expect(shown()).toEqual(span(0, 8));
  });

  it('leaves a page hidden for the focus on a row above the last one', () => {
    const place = laidOut();
    const paging = { hasMore: true, onLoadMore: vi.fn(), loading: false, failed: false };
    const list = render(view({ items: make(6), ...paging }));
    place.scrolled = 300;
    end('older');
    end('older');
    place.scrolled = 0;
    act(() => screen.getAllByTestId('row')[1]!.focus());
    list.rerender(view({ items: make(6), ...paging, loading: true }));
    list.rerender(view({ items: make(8), ...paging }));
    expect(shown()).toEqual(span(0, 6));
  });

  it('moves on for a late page when no row near the reader goes', () => {
    const place = laidOut();
    const paging = { hasMore: true, onLoadMore: vi.fn(), loading: false, failed: false };
    const list = render(view({ items: make(6), ...paging }));
    place.scrolled = 300;
    end('older');
    place.scrolled = 500;
    end('older');
    list.rerender(view({ items: make(6), ...paging, loading: true }));
    place.scrolled = 300;
    list.rerender(view({ items: make(8), ...paging }));
    expect(shown()).toEqual(span(2, 8));
  });

  it('reads on without a pause while each page brings a row behind the last one, as a filter leaves it', () => {
    const paging = { hasMore: true, onLoadMore: vi.fn(), loading: false, failed: false, size: 100, maxRows: 100 };
    const list = render(view({ items: make(1), ...paging }));
    for (let page = 1; page <= EAGER_PAGES * 2; page += 1) {
      end('older');
      expect(paging.onLoadMore).toHaveBeenCalledTimes(page);
      list.rerender(view({ items: make(page), ...paging, loading: true }));
      list.rerender(view({ items: make(page + 1), ...paging }));
    }
    expect(shown()).toEqual(span(0, EAGER_PAGES * 2 + 1));
  });

  it('says a failed read at its end, keeps the rows and reads again on request only', () => {
    const onLoadMore = vi.fn();
    const paging = { hasMore: true, onLoadMore, loading: false, failed: true };
    const list = render(view({ items: make(9), ...paging }));
    // rows that are loaded still come, also for the Tab key: the end is no failed one yet
    expect(screen.queryByTestId('list.retry')).toBeNull();
    expect(screen.getByTestId('list.older')).toHaveAttribute('tabindex', '0');
    expect(screen.getByRole('group', { name: 'Loading…' })).toBe(screen.getByTestId('list.older'));
    act(() => screen.getByTestId('list.older').focus());
    expect(shown()).toEqual(span(0, 6));
    expect(onLoadMore).not.toHaveBeenCalled();
    list.rerender(view({ items: make(4), ...paging }));
    expect(screen.getByTestId('list.older')).toHaveTextContent('The next entries could not be loaded.');
    expect(shown()).toEqual(span(0, 4));
    end('older');
    act(() => screen.getByTestId('list.older').focus());
    expect(onLoadMore).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId('list.retry'));
    expect(onLoadMore).toHaveBeenCalledTimes(1);
  });

  it('sends the focus that waits at the end to the first row of the last page, also after a failed read', () => {
    vi.stubGlobal('IntersectionObserver', undefined);
    const paging = { hasMore: true, onLoadMore: vi.fn(), loading: false };
    const list = render(view({ items: make(4), ...paging, failed: true }));
    fireEvent.click(screen.getByTestId('list.retry'));
    list.rerender(view({ items: make(4), ...paging, loading: true }));
    // the focus stays at the row the page follows; the next Tab reaches the end and waits there
    expect(document.activeElement).toHaveAttribute('data-key', 'r3');
    act(() => screen.getByTestId('list.older').focus());
    expect(screen.getByTestId('list.older')).toHaveFocus();
    // the last page: nothing more can be read, and the end goes once the focus went on
    list.rerender(view({ items: make(6), ...paging, hasMore: false }));
    expect(shown()).toEqual(span(0, 6));
    expect(document.activeElement).toHaveAttribute('data-key', 'r4');
    expect(screen.queryByTestId('list.older')).toBeNull();
  });

  it('sends the focus to the last row when the last page brings none', () => {
    vi.stubGlobal('IntersectionObserver', undefined);
    const paging = { hasMore: true, onLoadMore: vi.fn(), loading: false };
    const list = render(view({ items: make(4), ...paging }));
    act(() => screen.getByTestId('list.older').focus());
    list.rerender(view({ items: make(4), ...paging, loading: true }));
    list.rerender(view({ items: make(4), ...paging, hasMore: false }));
    expect(document.activeElement).toHaveAttribute('data-key', 'r3');
    expect(screen.queryByTestId('list.older')).toBeNull();
  });

  it('reads on below the empty state, and works by keyboard without an observer', () => {
    vi.stubGlobal('IntersectionObserver', undefined);
    const onLoadMore = vi.fn();
    render(view({ items: [], empty: <p>none yet</p>, hasMore: true, onLoadMore }));
    expect(screen.getByText('none yet')).toBeInTheDocument();
    act(() => screen.getByTestId('list.older').focus());
    expect(onLoadMore).toHaveBeenCalledTimes(1);
  });
});
