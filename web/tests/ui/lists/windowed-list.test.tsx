// U-WEB-ui-lists (ADR-086 section 1): the shared windowed list – only the window is rendered, the hidden counts at
// both ends, moves by a page with focus on the first new row and a kept reading position, "Jump to the newest",
// server paging with "Load more", memoized rows, ARIA set positions and the live region after user actions only.
import { act, fireEvent, render, screen } from '@testing-library/react';
import { memo } from 'react';
import { createPortal } from 'react-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
// the chat timeline's labels of the list (area `chat-list`, added lazily by the timeline)
import '../../../src/core/i18n/lazy/chat-list';
import { createI18n } from '../../../src/core/i18n';
import { I18nProvider } from '../../../src/ui/i18n';
import { scrollParent, WindowedList, type WindowedListProps } from '../../../src/ui/lists/WindowedList';

interface Item {
  readonly id: string;
  readonly text: string;
}

const renders: string[] = [];

function Row({ item }: { readonly item: Item }) {
  renders.push(item.id);
  return <span data-testid="row.text">{item.text}</span>;
}

const key = (item: Item) => item.id;
const sameText = (a: Item, b: Item) => a.text === b.text;
const make = (from: number, count: number): Item[] =>
  Array.from({ length: count }, (_, index) => ({ id: `k${from + index}`, text: `t${from + index}` }));
/** `count` items newest first: the newest has the highest number. */
const newestFirst = (count: number, from = 0) => make(from, count).reverse();
const texts = () => screen.queryAllByTestId('row.text').map((node) => node.textContent);
const rows = () => screen.getByTestId('list').querySelectorAll('li');

type Props = Partial<WindowedListProps<Item>> & { readonly items: readonly Item[] };

function List(props: Props) {
  return (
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
  );
}

function mount(props: Props, locale: 'en' | 'de' = 'en') {
  const view = render(
    <I18nProvider value={createI18n(locale)}>
      <List {...props} />
    </I18nProvider>,
  );
  return {
    ...view,
    update: (next: Props) =>
      view.rerender(
        <I18nProvider value={createI18n(locale)}>
          <List {...next} />
        </I18nProvider>,
      ),
  };
}

afterEach(() => {
  renders.length = 0;
});

describe('a newest-first list', () => {
  it('renders the newest rows, shows older and newer rows by a page and jumps to the newest', () => {
    const items = newestFirst(20);
    const view = mount({ items });
    expect(texts()).toEqual(['t19', 't18', 't17', 't16']);
    const list = screen.getByTestId('list');
    expect(list.tagName).toBe('UL');
    expect(list).toHaveAttribute('data-total', '20');
    expect(list).toHaveAttribute('data-shown', '4');
    expect(list).toHaveAttribute('data-mode', 'follow');
    expect(list.parentElement).toHaveAttribute('data-list', 'notifications');
    expect(rows()[0]).toHaveAttribute('aria-setsize', '20');
    expect(rows()[1]).toHaveAttribute('aria-posinset', '2');
    expect(rows()[0]!.className).toContain('[contain-intrinsic-size:auto_4rem]');
    expect(screen.queryByTestId('list.newer')).toBeNull();
    expect(screen.getByTestId('list.status')).toHaveTextContent('');
    // the hidden older rows at the end
    expect(screen.getByTestId('list.older')).toHaveTextContent('16 more entries – show');
    fireEvent.click(screen.getByTestId('list.older'));
    expect(texts()).toEqual(['t19', 't18', 't17', 't16', 't15', 't14']);
    expect(document.activeElement).toBe(rows()[4]);
    expect(screen.getByTestId('list.status')).toHaveTextContent('Showing entries 1–6 of 20');
    // past maxRows the newest rows drop: newer rows are hidden at the start
    fireEvent.click(screen.getByTestId('list.older'));
    expect(texts()).toEqual(['t17', 't16', 't15', 't14', 't13', 't12']);
    expect(document.activeElement).toBe(rows()[4]);
    expect(list).toHaveAttribute('data-mode', 'anchored');
    expect(screen.getByTestId('list.newer')).toHaveTextContent('2 newer entries – show');
    expect(rows()[0]).toHaveAttribute('aria-posinset', '3');
    // new items do not move an anchored window, and the live region stays as it was
    view.update({ items: newestFirst(22) });
    expect(texts()).toEqual(['t17', 't16', 't15', 't14', 't13', 't12']);
    expect(screen.getByTestId('list.newer')).toHaveTextContent('4 newer entries – show');
    expect(screen.getByTestId('list.status')).toHaveTextContent('Showing entries 3–8 of 20');
    // newer rows by a page: focus on the first new row
    fireEvent.click(screen.getByTestId('list.newer'));
    expect(texts()).toEqual(['t19', 't18', 't17', 't16', 't15', 't14']);
    expect(document.activeElement).toBe(rows()[0]);
    // jump to the newest: the start row is scrolled to and focused
    const scroll = vi.fn();
    Element.prototype.scrollIntoView = scroll;
    fireEvent.click(screen.getByTestId('list.newest'));
    expect(scroll).toHaveBeenCalledWith({ block: 'start' });
    expect(texts()).toEqual(['t21', 't20', 't19', 't18']);
    expect(document.activeElement).toBe(rows()[0]);
    expect(screen.getByTestId('list.status')).toHaveTextContent('Showing entries 1–4 of 22');
  });

  it('offers "Jump to the newest" at the oldest end while no newer rows are hidden', () => {
    mount({ items: newestFirst(10), as: 'ol', rowHeight: 'lg', rowClassName: 'extra' });
    expect(screen.getByTestId('list').tagName).toBe('OL');
    expect(rows()[0]!.className).toContain('[contain-intrinsic-size:auto_8rem] extra');
    fireEvent.click(screen.getByTestId('list.older'));
    const newest = screen.getByTestId('list.newest');
    expect(newest.parentElement).toBe(screen.getByTestId('list.older').parentElement);
  });

  it('shows the German texts with formatted counts', () => {
    mount({ items: newestFirst(1234) }, 'de');
    expect(screen.getByTestId('list.older')).toHaveTextContent('1.230 weitere Einträge – anzeigen');
  });

  it('shows the empty content or nothing', () => {
    const view = mount({ items: [], empty: <p data-testid="list.empty">none</p> });
    expect(screen.getByTestId('list.empty')).toBeInTheDocument();
    view.update({ items: [] });
    expect(view.container).toBeEmptyDOMElement();
  });

  it('keeps "Load more" below the empty content while the server has more, and shows the page it loads', () => {
    const loadMore = vi.fn();
    const empty = <p data-testid="list.empty">none loaded</p>;
    const view = mount({ items: [], empty, hasMore: true, onLoadMore: loadMore });
    const button = screen.getByTestId('list.load-more');
    expect(button).toHaveTextContent('Load more');
    expect(screen.getByTestId('list.empty').compareDocumentPosition(button)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
    fireEvent.click(button);
    expect(loadMore).toHaveBeenCalledTimes(1);
    view.update({ items: [], empty, hasMore: true, loading: true, onLoadMore: loadMore });
    expect(screen.getByTestId('list.load-more')).toBeDisabled();
    expect(screen.getByTestId('list.load-more')).toHaveAttribute('aria-busy', 'true');
    expect(screen.getByTestId('list.load-more')).toHaveTextContent('Loading…');
    // the page arrived: its rows are shown through the list's own handling, the first one focused
    view.update({ items: newestFirst(3), empty, hasMore: false, loading: false, onLoadMore: loadMore });
    expect(texts()).toEqual(['t2', 't1', 't0']);
    expect(document.activeElement).toBe(rows()[0]);
    expect(screen.queryByTestId('list.empty')).toBeNull();
    expect(screen.queryByTestId('list.load-more')).toBeNull();
    // without the empty content the control alone; none without a loader or once the server has no more
    view.update({ items: [], hasMore: true, onLoadMore: loadMore });
    expect(view.container.children).toHaveLength(1);
    expect(screen.getByTestId('list.load-more')).toBeInTheDocument();
    view.update({ items: [], empty, hasMore: true });
    expect(screen.queryByTestId('list.load-more')).toBeNull();
    view.update({ items: [], empty, hasMore: false, onLoadMore: loadMore });
    expect(screen.queryByTestId('list.load-more')).toBeNull();
    expect(screen.getByTestId('list.empty')).toBeInTheDocument();
  });

  it('shows the first window of a page that arrives into the empty list and focuses its first row', () => {
    for (const newest of ['start', 'end'] as const) {
      const loadMore = vi.fn();
      const view = mount({ items: [], newest, hasMore: true, onLoadMore: loadMore });
      fireEvent.click(screen.getByTestId('list.load-more'));
      // more rows than the window: the window stays the list's first one (it does not move on by a page)
      const items = newest === 'start' ? newestFirst(10) : make(0, 10);
      view.update({ items, newest, hasMore: true, onLoadMore: loadMore });
      expect(texts()).toEqual(newest === 'start' ? ['t9', 't8', 't7', 't6'] : ['t6', 't7', 't8', 't9']);
      expect(screen.getByTestId('list')).toHaveAttribute('data-shown', '4');
      expect(document.activeElement).toBe(rows()[0]);
      expect(screen.getByTestId('list.status')).toHaveTextContent(
        newest === 'start' ? 'Showing entries 1–4 of 10 loaded' : 'Showing entries 7–10 of 10 loaded',
      );
      // the rest of the page is behind the list's own control; "Load more" comes back at the loaded end
      expect(screen.getByTestId('list.older')).toBeInTheDocument();
      expect(screen.queryByTestId('list.load-more')).toBeNull();
      view.unmount();
    }
  });

  it('keeps "Load more" usable when the page it loaded holds no row, and takes no focus for rows that come later', () => {
    const loadMore = vi.fn();
    const empty = <p data-testid="list.empty">none loaded</p>;
    const view = mount({ items: [], empty, hasMore: true, onLoadMore: loadMore });
    fireEvent.click(screen.getByTestId('list.load-more'));
    view.update({ items: [], empty, hasMore: true, loading: true, onLoadMore: loadMore });
    // a click while the page loads does nothing
    fireEvent.click(screen.getByTestId('list.load-more'));
    expect(loadMore).toHaveBeenCalledTimes(1);
    // the page held no row and the server has more: the control is usable again
    view.update({ items: [], empty, hasMore: true, loading: false, onLoadMore: loadMore });
    expect(screen.getByTestId('list.empty')).toBeInTheDocument();
    expect(screen.getByTestId('list.load-more')).toBeEnabled();
    fireEvent.click(screen.getByTestId('list.load-more'));
    expect(loadMore).toHaveBeenCalledTimes(2);
    // the last page held no row either: the empty content alone
    view.update({ items: [], empty, hasMore: false, loading: false, onLoadMore: loadMore });
    expect(screen.getByTestId('list.empty')).toBeInTheDocument();
    expect(screen.queryByTestId('list.load-more')).toBeNull();
    // rows that come in later are live inflow, not the answer to "Load more": no focus, no announcement
    view.update({ items: newestFirst(2), empty, hasMore: false, loading: false, onLoadMore: loadMore });
    expect(texts()).toEqual(['t1', 't0']);
    expect(document.activeElement).toBe(document.body);
    expect(screen.getByTestId('list.status')).toBeEmptyDOMElement();
  });

  it('shows the arrived page after a second click of a caller that names no loading state', () => {
    const loadMore = vi.fn();
    const view = mount({ items: [], hasMore: true, onLoadMore: loadMore });
    fireEvent.click(screen.getByTestId('list.load-more'));
    fireEvent.click(screen.getByTestId('list.load-more'));
    expect(loadMore).toHaveBeenCalledTimes(2);
    view.update({ items: newestFirst(3), hasMore: false, onLoadMore: loadMore });
    expect(texts()).toEqual(['t2', 't1', 't0']);
    expect(document.activeElement).toBe(rows()[0]);
    expect(screen.getByTestId('list.status')).toHaveTextContent('Showing entries 1–3 of 3');
  });
});

describe('an ascending list', () => {
  it('renders the newest rows at the end with custom labels, test ids and row attributes', () => {
    mount({
      items: make(0, 10),
      newest: 'end',
      rowHeight: 'sm',
      labels: { older: 'chat-list.earlier', newest: 'chat-list.latest' },
      testIds: { older: 'chat.earlier', newest: 'chat.latest' },
      rowAttributes: (item) => ({ className: 'own', 'data-testid': 'chat.item', 'data-seq': item.id }),
    });
    expect(texts()).toEqual(['t6', 't7', 't8', 't9']);
    expect(rows()[0]).toHaveAttribute('data-testid', 'chat.item');
    expect(rows()[0]).toHaveAttribute('data-seq', 'k6');
    expect(rows()[0]!.className).toContain('[contain-intrinsic-size:auto_3rem]');
    expect(rows()[0]!.className).toContain('own');
    expect(screen.getByTestId('chat.earlier')).toHaveTextContent('Show earlier items (6 more)');
    expect(screen.getByTestId('chat.latest')).toHaveTextContent('Jump to the latest item');
    fireEvent.click(screen.getByTestId('chat.earlier'));
    expect(texts()).toEqual(['t4', 't5', 't6', 't7', 't8', 't9']);
    expect(document.activeElement).toBe(rows()[0]);
    fireEvent.click(screen.getByTestId('chat.earlier'));
    expect(texts()).toEqual(['t2', 't3', 't4', 't5', 't6', 't7']);
    // newer rows hidden at the end
    expect(screen.getByTestId('list.newer')).toHaveTextContent('2 newer entries – show');
    fireEvent.click(screen.getByTestId('list.newer'));
    expect(texts()).toEqual(['t4', 't5', 't6', 't7', 't8', 't9']);
    expect(document.activeElement).toBe(rows()[4]);
    const scroll = vi.fn();
    Element.prototype.scrollIntoView = scroll;
    fireEvent.click(screen.getByTestId('chat.earlier'));
    fireEvent.click(screen.getByTestId('chat.latest'));
    expect(scroll).toHaveBeenCalledWith({ block: 'end' });
    expect(document.activeElement).toBe(rows()[3]);
  });
});

describe('memoized rows', () => {
  it('renders only new rows; the list comparison decides for rebuilt items', () => {
    const view = mount({ items: newestFirst(3), same: sameText });
    expect(renders).toEqual(['k2', 'k1', 'k0']);
    renders.length = 0;
    // rebuilt objects with the same text: nothing renders again
    view.update({ items: [{ id: 'k3', text: 't3' }, ...newestFirst(3).map((item) => ({ ...item }))], same: sameText });
    expect(renders).toEqual(['k3']);
    renders.length = 0;
    view.update({ items: [{ id: 'k3', text: 'changed' }, ...newestFirst(3)], same: sameText });
    expect(renders).toEqual(['k3']);
    renders.length = 0;
    // without a comparison: by object identity
    const same = newestFirst(2);
    view.update({ items: same });
    renders.length = 0;
    view.update({ items: [...same] });
    expect(renders).toEqual([]);
  });

  it('keeps a stable row component', () => {
    const Stable = memo(Row);
    mount({ items: newestFirst(2), Row: Stable });
    expect(texts()).toEqual(['t1', 't0']);
  });
});

describe('server paging', () => {
  it('focuses the first newly shown row in display order when a custom window reorders or hides rows', () => {
    mount({
      items: newestFirst(10),
      renderWindow: (shown) =>
        shown
          .filter((_, index) => index % 2 === 1)
          .reverse()
          .map((item) => (
            <span key={item.id} data-key={item.id} tabIndex={-1}>
              {item.text}
            </span>
          )),
    });
    // a custom window is no list of rows: the list element carries no list semantics
    expect(screen.getByTestId('list')).toHaveAttribute('role', 'presentation');
    const displayed = () => [...screen.getByTestId('list').querySelectorAll<HTMLElement>('[data-key]')];
    const before = new Set(displayed().map((row) => row.dataset.key!));
    fireEvent.click(screen.getByTestId('list.older'));
    const expected = displayed().find((row) => !before.has(row.dataset.key!));
    expect(expected).toBeDefined();
    expect(document.activeElement).toBe(expected);
  });

  it('loads more at the loaded end and shows the new page', () => {
    const loadMore = vi.fn();
    const items = newestFirst(3, 10);
    const view = mount({ items, hasMore: true, onLoadMore: loadMore });
    expect(rows()[0]).toHaveAttribute('aria-setsize', '-1');
    const button = screen.getByTestId('list.load-more');
    expect(button).toHaveTextContent('Load more');
    fireEvent.click(button);
    expect(loadMore).toHaveBeenCalledTimes(1);
    view.update({ items, hasMore: true, loading: true, onLoadMore: loadMore });
    expect(screen.getByTestId('list.load-more')).toBeDisabled();
    expect(screen.getByTestId('list.load-more')).toHaveAttribute('aria-busy', 'true');
    expect(screen.getByTestId('list.load-more')).toHaveTextContent('Loading…');
    // the page arrived: the window shows it and focuses its first row
    const more = [...items, ...newestFirst(3, 7)];
    view.update({ items: more, hasMore: true, loading: false, onLoadMore: loadMore });
    expect(texts()).toEqual(['t12', 't11', 't10', 't9', 't8', 't7']);
    // t9 came in with the window's own size, t8 is the first row the move showed
    expect(document.activeElement).toBe(rows()[4]);
    expect(screen.getByTestId('list.status')).toHaveTextContent('Showing entries 1–6 of 6 loaded');
    // an empty page: nothing moves
    fireEvent.click(screen.getByTestId('list.load-more'));
    view.update({ items: more, hasMore: false, loading: false, onLoadMore: loadMore });
    expect(texts()).toEqual(['t12', 't11', 't10', 't9', 't8', 't7']);
    expect(screen.queryByTestId('list.load-more')).toBeNull();
  });

  it('focuses the first arrived row when the page fits into the window', () => {
    for (const newest of ['start', 'end'] as const) {
      const loadMore = vi.fn();
      const items = newest === 'start' ? newestFirst(2, 10) : make(10, 2);
      const view = mount({ items, newest, hasMore: true, onLoadMore: loadMore });
      fireEvent.click(screen.getByTestId('list.load-more'));
      const more = newest === 'start' ? [...items, { id: 'k9', text: 't9' }] : [{ id: 'k9', text: 't9' }, ...items];
      view.update({ items: more, newest, hasMore: false, onLoadMore: loadMore });
      expect(texts()).toHaveLength(3);
      expect(document.activeElement).toHaveTextContent('t9');
      view.unmount();
    }
  });

  it('takes the focus target from the rows the window shows when a page inserts rows elsewhere (KOR-35)', () => {
    const loadMore = vi.fn();
    const items = newestFirst(10, 10);
    const view = mount({ items, hasMore: true, onLoadMore: loadMore });
    for (let step = 0; step < 3; step += 1) fireEvent.click(screen.getByTestId('list.older'));
    expect(texts()).toEqual(['t15', 't14', 't13', 't12', 't11', 't10']);
    const button = screen.getByTestId('list.load-more');
    button.focus();
    fireEvent.click(button);
    // the "page" arrived at the newest end (an order that differs from the server's): the window at the oldest end
    // stays, no row of it is new, so focus stays where it was – nothing outside the window is focused
    view.update({ items: [{ id: 'k20', text: 't20' }, ...items], hasMore: true, loading: false, onLoadMore: loadMore });
    expect(texts()).toEqual(['t15', 't14', 't13', 't12', 't11', 't10']);
    expect(document.activeElement).toBe(screen.getByTestId('list.load-more'));
    // a page whose rows land inside and below the window: the first row it shows is focused
    fireEvent.click(screen.getByTestId('list.load-more'));
    const mixed = [
      { id: 'k20', text: 't20' },
      ...items.slice(0, 7),
      { id: 'k12b', text: 't12b' },
      ...items.slice(7),
      { id: 'k9', text: 't9' },
    ];
    view.update({ items: mixed, hasMore: false, loading: false, onLoadMore: loadMore });
    expect(texts()).toContain('t12b');
    expect(texts()).toContain(document.activeElement!.textContent);
  });

  it('survives a page larger than the window when the oldest shown row changed its key (KOR-35)', () => {
    const loadMore = vi.fn();
    const items = make(10, 8);
    const view = mount({ items, newest: 'end', hasMore: true, onLoadMore: loadMore });
    fireEvent.click(screen.getByTestId('list.older'));
    fireEvent.click(screen.getByTestId('list.older'));
    expect(texts()).toEqual(['t10', 't11', 't12', 't13', 't14', 't15']);
    fireEvent.click(screen.getByTestId('list.load-more'));
    // the page holds more rows than the window, and the oldest shown row is rebuilt under another key (a run of file
    // changes grows at its first file): the window falls back to the oldest end and focuses a row it shows
    const more = [...make(0, 8), { id: 'k10x', text: 't10x' }, ...items.slice(1)];
    view.update({ items: more, newest: 'end', hasMore: true, loading: false, onLoadMore: loadMore });
    expect(texts()).toEqual(['t0', 't1', 't2', 't3', 't4', 't5']);
    expect(document.activeElement).toBe(rows()[0]);
  });

  it('keeps focus where it was when live rows in the same render drop the row a move would focus (KOR-35)', () => {
    const items = make(10, 8);
    const view = mount({ items, newest: 'end' });
    const older = screen.getByTestId('list.older');
    older.focus();
    // "older" shows k12 and k13 and follows the newest end; four new rows arrive before the move is rendered
    act(() => {
      fireEvent.click(older);
      view.update({ items: [...items, ...make(18, 4)], newest: 'end' });
    });
    expect(texts()).toEqual(['t16', 't17', 't18', 't19', 't20', 't21']);
    expect(document.activeElement).toBe(older);
  });

  it('uses the total the server reports', () => {
    // the default size is two pages
    render(
      <WindowedList<Item>
        listId="audit"
        items={newestFirst(10)}
        getKey={key}
        Row={Row}
        newest="start"
        page={2}
        maxRows={6}
        testId="list"
        hasMore
        total={500}
        rowAttributes={() => ({ 'data-x': 1 })}
      />,
    );
    expect(texts()).toEqual(['t9', 't8', 't7', 't6']);
    expect(rows()[0]).toHaveAttribute('aria-setsize', '500');
    expect(rows()[0]).toHaveAttribute('data-x', '1');
    // no loader: no "Load more"
    expect(screen.queryByTestId('list.load-more')).toBeNull();
    fireEvent.click(screen.getByTestId('list.older'));
    expect(screen.getByTestId('list.status')).toHaveTextContent('Showing entries 1–6 of 500');
  });

  it('skips a jump when a custom window renders no keyed row at either newest edge', () => {
    for (const newest of ['start', 'end'] as const) {
      const scroll = vi.fn();
      Element.prototype.scrollIntoView = scroll;
      const view = mount({
        items: make(0, 10),
        newest,
        renderWindow: () => <div data-testid={`custom.${newest}`}>Custom window</div>,
      });
      fireEvent.click(screen.getByTestId('list.older'));
      const jump = screen.getByTestId('list.newest');
      jump.focus();
      expect(() => fireEvent.click(jump)).not.toThrow();
      expect(scroll).not.toHaveBeenCalled();
      expect(document.activeElement).toBe(jump);
      view.unmount();
    }
  });
});

describe('reading position', () => {
  it('scrolls by the distance the first staying row moved when rows are added above', () => {
    const original = HTMLElement.prototype.getBoundingClientRect;
    HTMLElement.prototype.getBoundingClientRect = function (this: HTMLElement) {
      const top = this.parentElement === null ? 0 : [...this.parentElement.children].indexOf(this) * 10;
      return { top } as DOMRect;
    };
    const scrollBy = vi.fn();
    window.scrollBy = scrollBy;
    try {
      mount({ items: make(0, 10), newest: 'end' });
      fireEvent.click(screen.getByTestId('list.older'));
      // t6 moved from position 0 to position 2
      expect(scrollBy).toHaveBeenCalledWith(0, 20);
      fireEvent.click(screen.getByTestId('list.older'));
      // t4 moved from 0 to 2 while t8 and t9 dropped below
      expect(scrollBy).toHaveBeenLastCalledWith(0, 20);
      scrollBy.mockClear();
      fireEvent.click(screen.getByTestId('list.newer'));
      // rows dropped above: t4 moved up from 2 to 0
      expect(scrollBy).toHaveBeenCalledWith(0, -20);
      scrollBy.mockClear();
      // a jump far away: no row stays, nothing to correct
      fireEvent.click(screen.getByTestId('list.older'));
      fireEvent.click(screen.getByTestId('list.older'));
      scrollBy.mockClear();
      Element.prototype.scrollIntoView = vi.fn();
      fireEvent.click(screen.getByTestId('list.newest'));
      expect(scrollBy).not.toHaveBeenCalled();
    } finally {
      HTMLElement.prototype.getBoundingClientRect = original;
    }
  });

  it('keeps the first staying row in view where it is, also when rows come in below a row above the view', () => {
    // a scroll box at the top of the window, its rows 10 px high and scrolled by 25 px: the third row is the first in
    // view (pull request #1014: older lines of a session load below its header, which stays at the top)
    const original = HTMLElement.prototype.getBoundingClientRect;
    let measured = 0;
    HTMLElement.prototype.getBoundingClientRect = function (this: HTMLElement) {
      measured += 1;
      if (this.dataset.testid === 'box') return { top: 0, bottom: 100 } as DOMRect;
      const top = [...this.parentElement!.children].indexOf(this) * 10 - 25;
      return { top, bottom: top + 10 } as DOMRect;
    };
    const tree = (items: readonly Item[]) => (
      <I18nProvider value={createI18n('en')}>
        <div data-testid="box" style={{ overflowY: 'auto' }}>
          <List items={items} newest="end" size={8} maxRows={8} />
        </div>
      </I18nProvider>
    );
    try {
      const view = render(tree(make(0, 5)));
      const box = screen.getByTestId('box');
      Object.defineProperty(box, 'scrollHeight', { value: 500 });
      Object.defineProperty(box, 'clientHeight', { value: 100 });
      const scrollBy = vi.fn();
      box.scrollBy = scrollBy;
      // two rows after the first one: the first row in view (t2) moved from -5 to 15
      const inserted = [make(0, 1)[0]!, ...make(10, 2), ...make(1, 4)];
      view.rerender(tree(inserted));
      expect(texts()).toEqual(['t0', 't10', 't11', 't1', 't2', 't3', 't4']);
      expect(scrollBy).toHaveBeenCalledExactlyOnceWith(0, 20);
      // a row added at the end moves nothing above: nothing is measured or corrected
      scrollBy.mockClear();
      measured = 0;
      view.rerender(tree([...inserted, ...make(20, 1)]));
      expect(texts()).toHaveLength(8);
      expect(measured).toBe(0);
      expect(scrollBy).not.toHaveBeenCalled();
    } finally {
      HTMLElement.prototype.getBoundingClientRect = original;
    }
  });

  it('scrolls the nearest scrollable ancestor', () => {
    const outer = document.createElement('div');
    const flat = document.createElement('div');
    const box = document.createElement('div');
    const inner = document.createElement('div');
    const node = document.createElement('ul');
    outer.append(box);
    box.append(flat);
    flat.append(inner);
    inner.append(node);
    document.body.append(outer);
    // overflow without anything to scroll, and plain blocks, are skipped
    inner.style.overflowY = 'auto';
    box.style.overflowY = 'scroll';
    Object.defineProperty(box, 'scrollHeight', { value: 500 });
    Object.defineProperty(box, 'clientHeight', { value: 100 });
    expect(scrollParent(node)).toBe(box);
    box.style.overflowY = 'auto';
    expect(scrollParent(node)).toBe(box);
    box.style.overflowY = 'visible';
    expect(scrollParent(node)).toBe(window);
    outer.remove();
  });
});

describe('focus under live inflow', () => {
  it('anchors the window instead of dropping the focused row', () => {
    const view = mount({ items: newestFirst(6) });
    expect(texts()).toEqual(['t5', 't4', 't3', 't2']);
    // grow to maxRows while following: no row drops yet
    view.update({ items: newestFirst(8) });
    expect(texts()).toEqual(['t7', 't6', 't5', 't4', 't3', 't2']);
    // focus inside the oldest shown row (a nested element)
    const inner = document.createElement('button');
    rows()[5]!.append(inner);
    inner.focus();
    view.update({ items: newestFirst(10) });
    expect(screen.getByTestId('list')).toHaveAttribute('data-mode', 'anchored');
    expect(texts()).toEqual(['t7', 't6', 't5', 't4', 't3', 't2']);
    expect(screen.getByTestId('list.newer')).toHaveTextContent('2 newer entries – show');
    expect(document.activeElement).toBe(inner);
  });

  it('keeps the row whose dialog has focus: a portal outside the list (an (i) sheet, DEVICE-CPU)', () => {
    /** A row that renders a focusable control into the document body (like `responsive/Explain.tsx`'s sheet). */
    function Opener({ item }: { readonly item: Item }) {
      return (
        <>
          <span data-testid="row.text">{item.text}</span>
          {item.id === 'k2' && createPortal(<button data-testid="sheet">close</button>, document.body)}
        </>
      );
    }
    const view = mount({ items: newestFirst(6), Row: Opener });
    view.update({ items: newestFirst(8), Row: Opener });
    expect(texts()).toEqual(['t7', 't6', 't5', 't4', 't3', 't2']);
    const sheet = screen.getByTestId('sheet');
    expect(screen.getByTestId('list').contains(sheet)).toBe(false);
    sheet.focus();
    view.update({ items: newestFirst(10), Row: Opener });
    // the row of the dialog stays (anchored), so the dialog stays open
    expect(screen.getByTestId('list')).toHaveAttribute('data-mode', 'anchored');
    expect(texts()).toEqual(['t7', 't6', 't5', 't4', 't3', 't2']);
    expect(document.activeElement).toBe(screen.getByTestId('sheet'));
  });

  it('follows as before when focus is outside the list', () => {
    const view = mount({ items: newestFirst(8) });
    view.update({ items: newestFirst(10) });
    expect(screen.getByTestId('list')).toHaveAttribute('data-mode', 'follow');
    expect(texts()).toEqual(['t9', 't8', 't7', 't6', 't5', 't4']);
  });
});

describe('focus when the focused row leaves the list (review KOR-35)', () => {
  const focusedKey = () => (document.activeElement as HTMLElement).dataset.key;

  it('moves focus to the next shown row, else the previous one', () => {
    const view = mount({ items: newestFirst(6) });
    expect(texts()).toEqual(['t5', 't4', 't3', 't2']);
    rows()[1]!.focus();
    view.update({ items: newestFirst(6).filter((item) => item.id !== 'k4') });
    expect(focusedKey()).toBe('k3');
    // the last shown row: no next one was shown, so the previous one
    rows()[3]!.focus();
    const last = rows()[3]!.dataset.key;
    view.update({ items: newestFirst(6).filter((item) => item.id !== 'k4' && item.id !== last) });
    expect(focusedKey()).toBe(rows()[2]!.dataset.key);
  });

  it('moves focus to a control when no shown row stays, and to nothing when the list is empty', () => {
    const view = mount({ items: newestFirst(6) });
    rows()[0]!.focus();
    // every shown row is replaced: the first control of the list gets focus
    view.update({ items: make(100, 10).reverse() });
    expect(document.activeElement).toBe(screen.getByTestId('list.older'));
    rows()[0]!.focus();
    view.update({ items: [] });
    expect(document.activeElement).toBe(document.body);
    // nothing to move again on the next render
    view.update({ items: [] });
    expect(document.activeElement).toBe(document.body);
  });

  it('leaves focus alone when it already went elsewhere', () => {
    const view = mount({ items: newestFirst(6) });
    rows()[1]!.focus();
    const outside = document.createElement('button');
    document.body.append(outside);
    const spy = vi.spyOn(document, 'activeElement', 'get').mockReturnValue(outside);
    view.update({ items: newestFirst(6).filter((item) => item.id !== 'k4') });
    spy.mockRestore();
    expect(document.activeElement).toBe(document.body); // not moved to the next row
    outside.remove();
  });
});

describe('act around state derived in render', () => {
  it('settles the anchor when the list shrinks', () => {
    const view = mount({ items: newestFirst(10) });
    act(() => view.update({ items: newestFirst(2) }));
    expect(texts()).toEqual(['t1', 't0']);
  });
});
