// U-WEB-ui-lists (ADR-086 section 1): the shared windowed list – only the window is rendered; it moves by a page when
// the reader or the focus comes to an end, never with a control, keeps the reading position and leaves the focus where
// it is; at the loaded end the next page is read, one request at a time, a failed one again only on "Try again";
// "Jump to the newest", memoized rows, ARIA set positions and the live region after moves and reads only.
import { act, fireEvent, render, screen } from '@testing-library/react';
import { memo } from 'react';
import { createPortal } from 'react-dom';
import { afterEach, describe, expect, it, onTestFinished, vi } from 'vitest';
// the chat timeline's labels of the list (area `chat-list`, added lazily by the timeline)
import '../../../src/core/i18n/lazy/chat-list';
import { createI18n } from '../../../src/core/i18n';
import { I18nProvider } from '../../../src/ui/i18n';
import { scrollParent } from '../../../src/ui/lists/ends';
import { EAGER_PAGES, PAUSE_MS, WindowedList, type WindowedListProps } from '../../../src/ui/lists/WindowedList';
import { reach, readBack, readOn, watched } from '../reach';
import { resized } from '../resize-observer';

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
  it('renders the newest rows, moves by a page at either end and jumps to the newest', () => {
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
    // no control and no number of the hidden rows: the end itself is watched
    expect(screen.getByTestId('list.older')).toBeEmptyDOMElement();
    expect(screen.getByTestId('list.older')).toHaveAttribute('data-list-end', 'older');
    expect(screen.queryByTestId('list.newest')).toBeNull();
    // an end the reader leaves moves nothing
    reach(screen.getByTestId('list.older'), false);
    expect(texts()).toHaveLength(4);
    readOn('list');
    expect(texts()).toEqual(['t19', 't18', 't17', 't16', 't15', 't14']);
    expect(document.activeElement).toBe(document.body);
    expect(screen.getByTestId('list.status')).toHaveTextContent('Showing entries 1–6 of 20');
    // past maxRows the newest rows drop: newer rows are hidden at the start
    readOn('list');
    expect(texts()).toEqual(['t17', 't16', 't15', 't14', 't13', 't12']);
    expect(list).toHaveAttribute('data-mode', 'anchored');
    expect(screen.getByTestId('list.newer')).toBeEmptyDOMElement();
    expect(rows()[0]).toHaveAttribute('aria-posinset', '3');
    // new items do not move an anchored window, and the live region stays as it was
    view.update({ items: newestFirst(22) });
    expect(texts()).toEqual(['t17', 't16', 't15', 't14', 't13', 't12']);
    expect(screen.getByTestId('list.status')).toHaveTextContent('Showing entries 3–8 of 20');
    // newer rows by a page
    readBack('list');
    expect(texts()).toEqual(['t19', 't18', 't17', 't16', 't15', 't14']);
    expect(document.activeElement).toBe(document.body);
    // jump to the newest: the start row is scrolled to and focused
    const scroll = vi.fn();
    Element.prototype.scrollIntoView = scroll;
    fireEvent.click(screen.getByTestId('list.newest'));
    expect(scroll).toHaveBeenCalledWith({ block: 'start' });
    expect(texts()).toEqual(['t21', 't20', 't19', 't18']);
    expect(document.activeElement).toBe(rows()[0]);
    expect(screen.getByTestId('list.status')).toHaveTextContent('Showing entries 1–4 of 22');
  });

  describe('with rows a person works in (kept)', () => {
    const keep = (...ids: string[]) => {
      const kept = new Set(ids);
      return (item: Item) => kept.has(item.id);
    };

    it('renders those beside its window and no others, however long the list is', () => {
      const items = newestFirst(5000);
      const kept = keep('k4999', 'k10');
      const view = mount({ items, kept });
      expect(texts()).toEqual(['t4999', 't4998', 't4997', 't4996', 't10']);
      expect(rows()[4]).toHaveAttribute('aria-posinset', '4990');
      readOn('list');
      readOn('list');
      const window = ['t4997', 't4996', 't4995', 't4994', 't4993', 't4992'];
      expect(texts()).toEqual(['t4999', ...window, 't10']);
      // on through the list and back: never more than the window's six and the two
      for (let step = 0; step < 20; step += 1) {
        readOn('list');
        expect(texts()).toHaveLength(8);
      }
      for (let step = 0; step < 20; step += 1) readBack('list');
      expect(texts()).toEqual(['t4999', ...window, 't10']);
      // a new order takes neither of them away
      view.update({ items: [...items].reverse(), kept });
      expect(texts()).toHaveLength(8);
      expect(texts()).toEqual(expect.arrayContaining(['t4999', 't10']));
      view.update({ items, kept });
      expect(texts()).toHaveLength(8);
      view.update({ items });
      expect(texts()).toHaveLength(6);
      expect(texts()).not.toContain('t10');
      expect(screen.getByTestId('list')).toHaveAttribute('data-mode', 'anchored');
    });

    it('leaves the window where it is when the kept row with the focus gets another place', () => {
      const items = newestFirst(5000);
      const kept = keep('k4998');
      const view = mount({ items, kept });
      act(() => rows()[1]!.focus());
      const moved = [...items.filter((item) => item.id !== 'k4998'), items[1]!];
      view.update({ items: moved, kept });
      expect(texts()).toEqual(['t4999', 't4997', 't4996', 't4995', 't4998']);
      expect(document.activeElement).toBe(rows()[4]);
      expect(screen.getByTestId('list')).toHaveAttribute('data-mode', 'follow');
    });
  });

  it('offers "Jump to the newest" at the newest end only, and returns to the default size', () => {
    mount({ items: newestFirst(20), as: 'ol', rowHeight: 'lg', rowClassName: 'extra', size: undefined as never });
    expect(screen.getByTestId('list').tagName).toBe('OL');
    expect(rows()[0]!.className).toContain('[contain-intrinsic-size:auto_8rem] extra');
    readOn('list');
    expect(screen.queryByTestId('list.newest')).toBeNull();
    readOn('list');
    const newest = screen.getByTestId('list.newest');
    expect(newest).toHaveTextContent('Jump to the newest');
    expect(newest.compareDocumentPosition(screen.getByTestId('list'))).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
    Element.prototype.scrollIntoView = vi.fn();
    fireEvent.click(newest);
    expect(texts()).toEqual(['t19', 't18', 't17', 't16']);
  });

  it('says the range in German with formatted counts', () => {
    mount({ items: newestFirst(1234) }, 'de');
    readOn('list');
    expect(screen.getByTestId('list.status')).toHaveTextContent('1.234');
  });

  it('shows the empty content or nothing', () => {
    const view = mount({ items: [], empty: <p data-testid="list.empty">none</p> });
    expect(screen.getByTestId('list.empty')).toBeInTheDocument();
    view.update({ items: [] });
    expect(view.container).toBeEmptyDOMElement();
  });

  it('reads on below the empty content while the server has more, and shows the page that arrives', () => {
    const loadMore = vi.fn();
    const empty = <p data-testid="list.empty">none loaded</p>;
    const view = mount({ items: [], empty, hasMore: true, onLoadMore: loadMore });
    const end = screen.getByTestId('list.older');
    expect(screen.getByTestId('list.empty').compareDocumentPosition(end)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
    readOn('list');
    expect(loadMore).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId('list.status')).toHaveTextContent('Loading…');
    view.update({ items: [], empty, hasMore: true, loading: true, onLoadMore: loadMore });
    expect(screen.getByTestId('list.older')).toHaveTextContent('Loading…');
    // near the end while the page is read: no second request
    readOn('list');
    expect(loadMore).toHaveBeenCalledTimes(1);
    view.update({ items: newestFirst(3), empty, hasMore: false, loading: false, onLoadMore: loadMore });
    expect(texts()).toEqual(['t2', 't1', 't0']);
    expect(document.activeElement).toBe(document.body);
    expect(screen.queryByTestId('list.empty')).toBeNull();
    expect(screen.queryByTestId('list.older')).toBeNull();
    // without the empty content the end alone; none without a loader or once the server has no more
    view.update({ items: [], hasMore: true, onLoadMore: loadMore });
    expect(view.container.children).toHaveLength(1);
    expect(screen.getByTestId('list.older')).toBeInTheDocument();
    view.update({ items: [], empty, hasMore: true });
    expect(screen.queryByTestId('list.older')).toBeNull();
    view.update({ items: [], empty, hasMore: false, onLoadMore: loadMore });
    expect(screen.queryByTestId('list.older')).toBeNull();
    expect(screen.getByTestId('list.empty')).toBeInTheDocument();
  });

  it('shows the first window of a page that arrives into the empty list', () => {
    for (const newest of ['start', 'end'] as const) {
      const loadMore = vi.fn();
      const view = mount({ items: [], newest, hasMore: true, onLoadMore: loadMore });
      readOn('list');
      // more rows than the window: the window stays the list's first one (it does not move on by a page)
      const items = newest === 'start' ? newestFirst(10) : make(0, 10);
      view.update({ items, newest, hasMore: true, onLoadMore: loadMore });
      expect(texts()).toEqual(newest === 'start' ? ['t9', 't8', 't7', 't6'] : ['t6', 't7', 't8', 't9']);
      expect(document.activeElement).toBe(document.body);
      expect(screen.getByTestId('list.status')).toHaveTextContent(
        newest === 'start' ? 'Showing entries 1–4 of 10 loaded' : 'Showing entries 7–10 of 10 loaded',
      );
      // the rest of the page is shown before the server is asked again
      readOn('list');
      expect(texts()).toHaveLength(6);
      expect(loadMore).toHaveBeenCalledTimes(1);
      view.unmount();
    }
  });

  it('asks a caller that names no loading state once, until its page is there', () => {
    const loadMore = vi.fn();
    const view = mount({ items: [], hasMore: true, onLoadMore: loadMore });
    readOn('list');
    readOn('list');
    expect(loadMore).toHaveBeenCalledTimes(1);
    view.update({ items: newestFirst(3), hasMore: false, onLoadMore: loadMore });
    expect(texts()).toEqual(['t2', 't1', 't0']);
    expect(screen.getByTestId('list.status')).toHaveTextContent('Showing entries 1–3 of 3');
    // rows that come in later are live inflow, no answer: no announcement
    view.update({ items: newestFirst(4), hasMore: false, onLoadMore: loadMore });
    expect(screen.getByTestId('list.status')).toHaveTextContent('Showing entries 1–3 of 3');
  });
});

describe('a page without a row to show', () => {
  const filtered = (loaded: number, more: Partial<Props> = {}): Props => ({
    items: [],
    loaded,
    hasMore: true,
    loading: false,
    ...more,
  });

  it(`is followed by the next one: ${EAGER_PAGES} at once, then one per pause, never a storm`, () => {
    vi.useFakeTimers();
    onTestFinished(() => void vi.useRealTimers());
    const onLoadMore = vi.fn();
    const view = mount(filtered(10, { onLoadMore }));
    let loaded = 10;
    const answer = () => {
      view.update(filtered(loaded, { onLoadMore, loading: true }));
      loaded += 10;
      view.update(filtered(loaded, { onLoadMore }));
    };
    for (let page = 1; page <= EAGER_PAGES; page += 1) {
      readOn('list');
      expect(onLoadMore).toHaveBeenCalledTimes(page);
      answer();
      expect(screen.getByTestId('list.status')).toBeEmptyDOMElement();
    }
    // the pause: nothing is asked, however near the end is
    readOn('list');
    expect(onLoadMore).toHaveBeenCalledTimes(EAGER_PAGES);
    act(() => void vi.advanceTimersByTime(PAUSE_MS));
    readOn('list');
    expect(onLoadMore).toHaveBeenCalledTimes(EAGER_PAGES + 1);
    answer();
    readOn('list');
    expect(onLoadMore).toHaveBeenCalledTimes(EAGER_PAGES + 1);
    // the list goes while it pauses: its timer ends with it
    view.unmount();
    expect(vi.getTimerCount()).toBe(0);
  });
});

describe('a failed read', () => {
  it('is said with "Try again", is not repeated by itself, and keeps the focus in the list', () => {
    for (const newest of ['start', 'end'] as const) {
      const onLoadMore = vi.fn();
      const items = newestFirst(3, 10);
      const props = { items, newest, hasMore: true, onLoadMore };
      const view = mount({ ...props, loading: false, failed: false });
      readOn('list');
      view.update({ ...props, loading: true, failed: false });
      view.update({ ...props, loading: false, failed: true });
      expect(screen.getByTestId('list.older')).toHaveTextContent('The next entries could not be loaded.');
      expect(screen.getByTestId('list.status')).toHaveTextContent('The next entries could not be loaded.');
      // near the end, and with the focus on the last row: no request
      reach(screen.getByTestId('list.older'));
      act(() => rows()[newest === 'start' ? 2 : 0]!.focus());
      expect(onLoadMore).toHaveBeenCalledTimes(1);
      const retry = screen.getByTestId('list.retry');
      expect(retry).toHaveTextContent('Try again');
      act(() => retry.focus());
      fireEvent.click(retry);
      expect(onLoadMore).toHaveBeenCalledTimes(2);
      expect(document.activeElement).toBe(rows()[newest === 'start' ? 2 : 0]);
      view.update({ ...props, loading: true, failed: false });
      expect(screen.queryByTestId('list.retry')).toBeNull();
      view.unmount();
    }
  });

  it('is never guessed: a read without an item that the caller does not report as failed asks again', () => {
    const onLoadMore = vi.fn();
    const props = { items: [], hasMore: true, onLoadMore };
    const view = mount({ ...props, loading: false });
    readOn('list');
    view.update({ ...props, loading: true });
    view.update({ ...props, loading: false });
    expect(screen.queryByTestId('list.retry')).toBeNull();
    expect(screen.getByTestId('list.status')).toBeEmptyDOMElement();
    readOn('list');
    expect(onLoadMore).toHaveBeenCalledTimes(2);
    view.update({ ...props, loading: true });
    view.update({ ...props, loading: false, failed: true });
    // without a row the focus goes to the list itself
    fireEvent.click(screen.getByTestId('list.retry'));
    expect(onLoadMore).toHaveBeenCalledTimes(3);
    expect(document.activeElement).toBe(view.container.firstElementChild);
    // a second press while the caller did not answer yet asks nothing more
    fireEvent.click(screen.getByTestId('list.retry'));
    expect(onLoadMore).toHaveBeenCalledTimes(3);
    view.update({ ...props, items: newestFirst(2), loading: false });
    expect(screen.queryByTestId('list.retry')).toBeNull();
  });

  it('is not said when the caller does not take the request up: the end asks again', () => {
    vi.useFakeTimers();
    onTestFinished(() => void vi.useRealTimers());
    // the caller reads its first page anew when the reader comes to the end, and ignores the request
    const onLoadMore = vi.fn();
    const props = { hasMore: true, loading: false, failed: false, onLoadMore };
    const view = mount({ ...props, items: newestFirst(3) });
    readOn('list');
    expect(onLoadMore).toHaveBeenCalledTimes(1);
    // the first page arrives with the same entries, built anew
    view.update({ ...props, items: newestFirst(3) });
    expect(screen.queryByTestId('list.retry')).toBeNull();
    readOn('list');
    expect(onLoadMore).toHaveBeenCalledTimes(1);
    act(() => void vi.advanceTimersByTime(PAUSE_MS));
    expect(screen.getByTestId('list.older')).toBeEmptyDOMElement();
    expect(screen.getByTestId('list.status')).toBeEmptyDOMElement();
    readOn('list');
    expect(onLoadMore).toHaveBeenCalledTimes(2);
    // taken up: the wait ends with the answer, however long it takes
    view.update({ ...props, items: newestFirst(3), loading: true });
    act(() => void vi.advanceTimersByTime(10 * PAUSE_MS));
    expect(onLoadMore).toHaveBeenCalledTimes(2);
    // the list goes while a request waits: its timer ends with it
    view.update({ ...props, items: newestFirst(5) });
    readOn('list');
    readOn('list');
    view.unmount();
    expect(vi.getTimerCount()).toBe(0);
  });

  it('is not said when the list is replaced while a page is read, also by as many entries', () => {
    for (const items of [newestFirst(3, 50), newestFirst(3, 11), newestFirst(3, 10), newestFirst(1, 10)]) {
      const onLoadMore = vi.fn();
      const props = { hasMore: true, failed: false, onLoadMore };
      const view = mount({ ...props, items: newestFirst(3, 10), loading: false });
      readOn('list');
      view.update({ ...props, items: newestFirst(3, 10), loading: true });
      view.update({ ...props, items, loading: false });
      expect(texts()).toEqual(items.map((item) => item.text));
      expect(screen.queryByTestId('list.retry')).toBeNull();
      expect(screen.getByTestId('list.status')).toBeEmptyDOMElement();
      // the end of the new list asks for its own next page
      readOn('list');
      expect(onLoadMore).toHaveBeenCalledTimes(2);
      view.unmount();
    }
  });
});

// the form of a page that shows something below the list: rows come on request only
describe('a list by hand', () => {
  const button = (part: string) => screen.getByTestId(`list.${part}`);

  it('has a control at each end, watches nothing, and gives the focus to the first row a control brings', () => {
    const items = newestFirst(20);
    mount({ items, byHand: true });
    const older = button('older');
    expect(older.tagName).toBe('BUTTON');
    expect(older).toHaveTextContent('16 more entries – show');
    expect(document.querySelector('[data-list-end]')).toBeNull();
    expect(watched(older)).toBe(false);
    // the focus on the last row brings nothing: the next Tab leaves the list
    act(() => rows()[3]!.focus());
    expect(texts()).toHaveLength(4);
    fireEvent.click(older);
    expect(texts()).toEqual(['t19', 't18', 't17', 't16', 't15', 't14']);
    expect(document.activeElement).toBe(rows()[4]);
    expect(screen.getByTestId('list.status')).toHaveTextContent('Showing entries 1–6 of 20');
    // "Jump to the newest" stands at the oldest end while no newer row is hidden, then at the newest
    expect(button('older').nextElementSibling).toBe(button('newest'));
    readOn('list');
    expect(document.activeElement).toHaveTextContent('t13');
    expect(button('newer')).toHaveTextContent('2 newer entries – show');
    expect(button('newer').nextElementSibling).toBe(button('newest'));
    readBack('list');
    expect(document.activeElement).toHaveTextContent('t19');
    readOn('list');
    Element.prototype.scrollIntoView = vi.fn();
    fireEvent.click(button('newest'));
    expect(texts()).toEqual(['t19', 't18', 't17', 't16']);
    expect(document.activeElement).toBe(rows()[0]);
  });

  it('reads a page on request only, once, and shows it', () => {
    const onLoadMore = vi.fn();
    const props = { byHand: true, hasMore: true, onLoadMore };
    const view = mount({ ...props, items: newestFirst(4, 20), loading: false });
    expect(onLoadMore).not.toHaveBeenCalled();
    expect(button('older')).toHaveTextContent('Load more');
    fireEvent.click(button('older'));
    fireEvent.click(button('older'));
    expect(onLoadMore).toHaveBeenCalledTimes(1);
    view.update({ ...props, items: newestFirst(4, 20), loading: true });
    expect(button('older')).toBeDisabled();
    expect(button('older')).toHaveAttribute('aria-busy', 'true');
    expect(button('older')).toHaveTextContent('Loading…');
    view.update({ ...props, items: newestFirst(8, 16), loading: false });
    expect(texts()).toEqual(['t23', 't22', 't21', 't20', 't19', 't18']);
    expect(document.activeElement).toHaveTextContent('t19');
    expect(onLoadMore).toHaveBeenCalledTimes(1);
  });

  it('gives the focus to the new row of a page that fits the window, and to the first one of an empty list', () => {
    const props = { byHand: true, onLoadMore: vi.fn(), size: 6 };
    const view = mount({ ...props, items: newestFirst(2, 10), hasMore: true, loading: false });
    readOn('list');
    view.update({ ...props, items: newestFirst(2, 10), hasMore: true, loading: true });
    view.update({ ...props, items: newestFirst(4, 8), hasMore: false, loading: false });
    expect(document.activeElement).toHaveTextContent('t9');
    expect(screen.queryByTestId('list.older')).toBeNull();
    view.unmount();
    const empty = mount({ ...props, items: [], hasMore: true, loading: false, empty: <p>None</p> });
    readOn('list');
    empty.update({ ...props, items: [], hasMore: true, loading: true });
    empty.update({ ...props, items: newestFirst(2), hasMore: false, loading: false });
    expect(document.activeElement).toBe(rows()[0]);
  });

  it('moves no focus when the list empties with the control that was to bring rows', () => {
    const view = mount({ items: newestFirst(20), byHand: true });
    act(() => {
      button('older').click();
      view.update({ items: [], byHand: true, empty: <p>None</p> });
    });
    expect(screen.getByText('None')).toBeVisible();
    expect(document.activeElement).toBe(document.body);
  });

  it('asks no second time for a page without a row, and says a failed read with "Try again"', () => {
    vi.useFakeTimers();
    onTestFinished(() => void vi.useRealTimers());
    const onLoadMore = vi.fn();
    const props = { byHand: true, items: newestFirst(3), hasMore: true, onLoadMore };
    const view = mount({ ...props, loaded: 3, loading: false });
    readOn('list');
    view.update({ ...props, loaded: 3, loading: true });
    view.update({ ...props, loaded: 9, loading: false });
    act(() => void vi.advanceTimersByTime(PAUSE_MS * 3));
    expect(onLoadMore).toHaveBeenCalledTimes(1);
    readOn('list');
    view.update({ ...props, loaded: 9, loading: true, failed: false });
    view.update({ ...props, loaded: 9, loading: false, failed: true });
    expect(screen.queryByTestId('list.older')).toBeNull();
    expect(screen.getByTestId('list.status')).toHaveTextContent('The next entries could not be loaded.');
    readOn('list');
    expect(onLoadMore).toHaveBeenCalledTimes(3);
  });
});

describe('an ascending list below the head of its page', () => {
  const props = { newest: 'end', headAbove: true, size: 100, page: 50, maxRows: 150 } as const;
  /** Rows 40 px high from `top` on; the view is as high as the window of jsdom (768 px). */
  const layOut = (height = 40) => {
    const view = { top: 60 };
    const original = HTMLElement.prototype.getBoundingClientRect;
    onTestFinished(() => void (HTMLElement.prototype.getBoundingClientRect = original));
    HTMLElement.prototype.getBoundingClientRect = function (this: HTMLElement) {
      const top = view.top + [...(this.parentElement?.children ?? [])].indexOf(this) * height;
      return { top, bottom: top + height, height } as DOMRect;
    };
    const scrollBy = vi.fn();
    window.scrollBy = scrollBy;
    return { view, scrollBy };
  };

  it('opens at the head with more than 100 entries, and brings one page each time the reader comes back', () => {
    const { view, scrollBy } = layOut();
    mount({ ...props, items: make(0, 260) });
    const older = () => screen.getByTestId('list.older');
    expect(texts()).toHaveLength(100);
    expect(texts()[0]).toBe('t160');
    // the older end is in view with the head: that alone brings nothing, however often it is said
    reach(older());
    reach(older());
    expect(texts()[0]).toBe('t160');
    // the reader scrolls down and comes back: one page, below the head, which stays where it is
    view.top = -2000;
    reach(older(), false);
    expect(texts()[0]).toBe('t160');
    view.top = 60;
    reach(older());
    expect(texts()).toHaveLength(150);
    expect(texts()[0]).toBe('t110');
    expect(scrollBy).not.toHaveBeenCalled();
    reach(older());
    expect(texts()[0]).toBe('t110');
    reach(older(), false);
    reach(older());
    expect(texts()[0]).toBe('t60');
    expect(scrollBy).not.toHaveBeenCalled();
  });

  it('keeps the first row where it is when its focus brings the older ones', () => {
    const { scrollBy } = layOut();
    mount({ ...props, items: make(0, 260) });
    const row = rows()[0]!;
    act(() => row.focus());
    expect(texts()[0]).toBe('t110');
    expect(document.activeElement).toBe(row);
    expect(scrollBy).toHaveBeenCalledExactlyOnceWith(0, 50 * 40);
  });

  it('reads on at once while the whole list is in view: nothing can be scrolled past', () => {
    layOut();
    const onLoadMore = vi.fn();
    const read = { ...props, hasMore: true, failed: false, onLoadMore };
    const view = mount({ ...read, items: make(100, 5), loading: false });
    reach(screen.getByTestId('list.older'));
    expect(onLoadMore).toHaveBeenCalledTimes(1);
    view.update({ ...read, items: make(100, 5), loading: true });
    // longer than the view now: the next page waits for the reader
    view.update({ ...read, items: make(60, 45), loading: false });
    reach(screen.getByTestId('list.older'));
    expect(onLoadMore).toHaveBeenCalledTimes(1);
    reach(screen.getByTestId('list.older'), false);
    reach(screen.getByTestId('list.older'));
    expect(onLoadMore).toHaveBeenCalledTimes(2);
    // a page without a row to show is followed by the next one without another coming back
    view.update({ ...read, items: make(60, 45), loaded: 45, loading: true });
    view.update({ ...read, items: make(60, 45), loaded: 60, loading: false });
    reach(screen.getByTestId('list.older'));
    expect(onLoadMore).toHaveBeenCalledTimes(3);
  });

  it('reads on in an empty list, and keeps the way of the keyboard without an IntersectionObserver', () => {
    const onLoadMore = vi.fn();
    const view = mount({ ...props, items: [], hasMore: true, loading: false, failed: false, onLoadMore });
    reach(screen.getByTestId('list.older'));
    expect(onLoadMore).toHaveBeenCalledTimes(1);
    view.unmount();
    vi.stubGlobal('IntersectionObserver', undefined);
    onTestFinished(() => void vi.unstubAllGlobals());
    mount({ ...props, items: make(0, 260) });
    expect(watched(screen.getByTestId('list.older'))).toBe(false);
    act(() => rows()[0]!.focus());
    expect(texts()[0]).toBe('t110');
  });

  it('watches the frame it scrolls in', () => {
    layOut();
    const tree = (items: readonly Item[]) => (
      <I18nProvider value={createI18n('en')}>
        <div data-testid="box" style={{ overflowY: 'auto' }}>
          <List {...props} items={items} />
        </div>
      </I18nProvider>
    );
    const view = render(tree(make(0, 150)));
    const box = screen.getByTestId('box');
    Object.defineProperty(box, 'scrollHeight', { value: 5000 });
    Object.defineProperty(box, 'clientHeight', { value: 480 });
    view.rerender(tree(make(0, 151)));
    reach(screen.getByTestId('list.older'));
    expect(texts()).toHaveLength(101);
    reach(screen.getByTestId('list.older'), false);
    reach(screen.getByTestId('list.older'));
    expect(texts()[0]).toBe('t0');
  });
});

describe('an ascending list', () => {
  it('renders the newest rows at the end with a custom label, test ids and row attributes', () => {
    mount({
      items: make(0, 10),
      newest: 'end',
      rowHeight: 'sm',
      newestLabel: 'chat-list.latest',
      testIds: { newer: 'chat.newer', newest: 'chat.latest' },
      rowAttributes: (item) => ({ className: 'own', 'data-testid': 'chat.item', 'data-seq': item.id }),
    });
    expect(texts()).toEqual(['t6', 't7', 't8', 't9']);
    expect(rows()[0]).toHaveAttribute('data-testid', 'chat.item');
    expect(rows()[0]).toHaveAttribute('data-seq', 'k6');
    expect(rows()[0]!.className).toContain('[contain-intrinsic-size:auto_3rem]');
    expect(rows()[0]!.className).toContain('own');
    // the oldest end stands above the rows
    expect(screen.getByTestId('list.older').compareDocumentPosition(screen.getByTestId('list'))).toBe(
      Node.DOCUMENT_POSITION_FOLLOWING,
    );
    readOn('list');
    expect(texts()).toEqual(['t4', 't5', 't6', 't7', 't8', 't9']);
    readOn('list');
    expect(texts()).toEqual(['t2', 't3', 't4', 't5', 't6', 't7']);
    // newer rows hidden at the end
    expect(screen.getByTestId('chat.latest')).toHaveTextContent('Jump to the latest item');
    reach(screen.getByTestId('chat.newer'));
    expect(texts()).toEqual(['t4', 't5', 't6', 't7', 't8', 't9']);
    const scroll = vi.fn();
    Element.prototype.scrollIntoView = scroll;
    readOn('list');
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
  it('gives a custom window its items with their positions, and follows the focus inside it', () => {
    mount({
      items: newestFirst(10),
      renderWindow: (shown, { positions, setsize }) => (
        <>
          <button data-testid="head">head</button>
          {shown.map((item, index) => (
            <span key={item.id} data-key={item.id} data-at={`${positions[index]}/${setsize}`} tabIndex={-1}>
              {item.text}
            </span>
          ))}
        </>
      ),
    });
    // a custom window is no list of rows: the list element carries no list semantics
    expect(screen.getByTestId('list')).toHaveAttribute('role', 'presentation');
    const cards = () => [...screen.getByTestId('list').querySelectorAll<HTMLElement>('[data-key]')];
    const at = () => cards().map((card) => card.dataset.at);
    expect(at()).toEqual(['1/10', '2/10', '3/10', '4/10']);
    // a part of the window that belongs to no item brings nothing
    act(() => screen.getByTestId('head').focus());
    expect(at()).toHaveLength(4);
    act(() => cards()[3]!.focus());
    expect(at()).toHaveLength(6);
    expect(document.activeElement).toBe(cards()[3]);
  });

  it('reads a page at the loaded end and shows it', () => {
    const loadMore = vi.fn();
    const items = newestFirst(3, 10);
    const view = mount({ items, hasMore: true, onLoadMore: loadMore });
    expect(rows()[0]).toHaveAttribute('aria-setsize', '-1');
    readOn('list');
    expect(loadMore).toHaveBeenCalledTimes(1);
    view.update({ items, hasMore: true, loading: true, onLoadMore: loadMore });
    expect(screen.getByTestId('list.older')).toHaveTextContent('Loading…');
    const more = [...items, ...newestFirst(3, 7)];
    view.update({ items: more, hasMore: true, loading: false, onLoadMore: loadMore });
    expect(texts()).toEqual(['t12', 't11', 't10', 't9', 't8', 't7']);
    expect(document.activeElement).toBe(document.body);
    expect(screen.getByTestId('list.status')).toHaveTextContent('Showing entries 1–6 of 6 loaded');
    // the last page is empty: nothing moves and nothing failed
    readOn('list');
    view.update({ items: more, hasMore: false, loading: false, onLoadMore: loadMore });
    expect(texts()).toEqual(['t12', 't11', 't10', 't9', 't8', 't7']);
    expect(screen.queryByTestId('list.older')).toBeNull();
    expect(screen.getByTestId('list.status')).toBeEmptyDOMElement();
  });

  it('names a page being read only at the loaded end', () => {
    mount({ items: newestFirst(10), hasMore: true, loading: true, onLoadMore: vi.fn() });
    expect(screen.getByTestId('list.older')).toBeEmptyDOMElement();
    for (let step = 0; step < 3; step += 1) readOn('list');
    expect(screen.getByTestId('list.older')).toHaveTextContent('Loading…');
  });

  it('keeps the window where a page inserts rows elsewhere (KOR-35)', () => {
    const loadMore = vi.fn();
    const items = newestFirst(10, 10);
    const view = mount({ items, hasMore: true, onLoadMore: loadMore });
    for (let step = 0; step < 3; step += 1) readOn('list');
    expect(texts()).toEqual(['t15', 't14', 't13', 't12', 't11', 't10']);
    readOn('list');
    expect(loadMore).toHaveBeenCalledTimes(1);
    // the page arrived at the newest end (an order that differs from the server's): the window stays
    view.update({ items: [{ id: 'k20', text: 't20' }, ...items], hasMore: true, onLoadMore: loadMore });
    expect(texts()).toEqual(['t15', 't14', 't13', 't12', 't11', 't10']);
    // a page whose rows land inside and below the window
    readOn('list');
    const mixed = [
      { id: 'k20', text: 't20' },
      ...items.slice(0, 7),
      { id: 'k12b', text: 't12b' },
      ...items.slice(7),
      { id: 'k9', text: 't9' },
    ];
    view.update({ items: mixed, hasMore: false, onLoadMore: loadMore });
    expect(texts()).toContain('t12b');
    expect(texts()).toContain('t9');
  });

  it('survives a page larger than the window when the oldest shown row changed its key (KOR-35)', () => {
    const loadMore = vi.fn();
    const items = make(10, 8);
    const view = mount({ items, newest: 'end', hasMore: true, onLoadMore: loadMore });
    readOn('list');
    readOn('list');
    expect(texts()).toEqual(['t10', 't11', 't12', 't13', 't14', 't15']);
    readOn('list');
    // the page holds more rows than the window, and the oldest shown row is rebuilt under another key (a run of file
    // changes grows at its first file): the window falls back to the oldest end
    const more = [...make(0, 8), { id: 'k10x', text: 't10x' }, ...items.slice(1)];
    view.update({ items: more, newest: 'end', hasMore: true, onLoadMore: loadMore });
    expect(texts()).toEqual(['t0', 't1', 't2', 't3', 't4', 't5']);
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
    readOn('list');
    expect(screen.getByTestId('list.status')).toHaveTextContent('Showing entries 1–6 of 500');
  });

  it('tells a screen reader no number of a list the hub does not count', () => {
    const items = newestFirst(10);
    const view = mount({ items, uncounted: true });
    expect(rows()[0]).toHaveAttribute('aria-setsize', '-1');
    readOn('list');
    expect(screen.getByTestId('list.status').textContent).toBe('Showing entries 1–6');
    view.update({ items, uncounted: true, hasMore: true, onLoadMore: vi.fn() });
    readOn('list');
    expect(rows()[0]).toHaveAttribute('aria-setsize', '-1');
    expect(screen.getByTestId('list.status').textContent).toBe('Showing entries 3–8');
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
      for (let step = 0; step < 2; step += 1) readOn('list');
      const jump = screen.getByTestId('list.newest');
      jump.focus();
      expect(() => fireEvent.click(jump)).not.toThrow();
      expect(scroll).not.toHaveBeenCalled();
      expect(document.activeElement).toBe(document.body);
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
      readOn('list');
      // t6 moved from position 0 to position 2
      expect(scrollBy).toHaveBeenCalledWith(0, 20);
      readOn('list');
      // t4 moved from 0 to 2 while t8 and t9 dropped below
      expect(scrollBy).toHaveBeenLastCalledWith(0, 20);
      scrollBy.mockClear();
      readBack('list');
      // rows dropped above: t4 moved up from 2 to 0
      expect(scrollBy).toHaveBeenCalledWith(0, -20);
      scrollBy.mockClear();
      // a jump far away: no row stays, nothing to correct
      readOn('list');
      readOn('list');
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

  it('keeps the line below a first row that is partly in view when rows come in between the two', () => {
    // rows 10 px high, scrolled by 5 px: the lower half of the first row is in view
    const original = HTMLElement.prototype.getBoundingClientRect;
    HTMLElement.prototype.getBoundingClientRect = function (this: HTMLElement) {
      const top = [...this.parentElement!.children].indexOf(this) * 10 - 5;
      return { top, bottom: top + 10 } as DOMRect;
    };
    const scrollBy = vi.fn();
    window.scrollBy = scrollBy;
    const height = window.innerHeight;
    const between = [make(0, 1)[0]!, ...make(10, 2), ...make(1, 3)];
    /** The rows that stand above the loaded ones. */
    const standing = (...names: readonly string[]) => ({
      rowAttributes: (item: Item) => (names.includes(item.text) ? { 'data-standing': true } : {}),
    });
    try {
      const view = mount({ items: make(0, 4), newest: 'end', size: 8, maxRows: 8, ...standing('t0') });
      view.update({ items: between, newest: 'end', size: 8, maxRows: 8, ...standing('t0') });
      expect(texts()).toEqual(['t0', 't10', 't11', 't1', 't2', 't3']);
      // t1 moved from 5 to 25
      expect(scrollBy).toHaveBeenCalledExactlyOnceWith(0, 20);
      view.unmount();
      scrollBy.mockClear();
      // a row above both parts nothing: the first row stays in its place
      const above = mount({ items: make(1, 3), newest: 'end', size: 8, maxRows: 8 });
      above.update({ items: make(0, 4), newest: 'end', size: 8, maxRows: 8 });
      expect(scrollBy).toHaveBeenCalledExactlyOnceWith(0, 10);
      above.unmount();
      scrollBy.mockClear();
      // rows come in below the first and below the third row, which stand above the loaded lines: t3 below them stays
      const above3 = standing('t0', 't1', 't2');
      const several = mount({ items: make(0, 5), newest: 'end', size: 9, maxRows: 9, ...above3 });
      const inserted = [make(0, 1)[0]!, ...make(10, 1), ...make(1, 2), ...make(11, 2), ...make(3, 2)];
      several.update({ items: inserted, newest: 'end', size: 9, maxRows: 9, ...above3 });
      expect(texts()).toEqual(['t0', 't10', 't1', 't2', 't11', 't12', 't3', 't4']);
      expect(scrollBy).toHaveBeenCalledExactlyOnceWith(0, 30);
      several.unmount();
      scrollBy.mockClear();
      // rows that come in below a loaded row are no older ones: the first row in view stays, and with it the lines read
      const newer = mount({ items: make(0, 4), newest: 'end', size: 8, maxRows: 8 });
      newer.update({ items: between, newest: 'end', size: 8, maxRows: 8 });
      expect(texts()).toEqual(['t0', 't10', 't11', 't1', 't2', 't3']);
      expect(scrollBy).not.toHaveBeenCalled();
      newer.unmount();
      // no line begins in view below the first row: nothing the reader sees is pushed away
      window.innerHeight = 5;
      const alone = mount({ items: make(0, 4), newest: 'end', size: 8, maxRows: 8, ...standing('t0') });
      alone.update({ items: between, newest: 'end', size: 8, maxRows: 8, ...standing('t0') });
      expect(texts()).toHaveLength(6);
      expect(scrollBy).not.toHaveBeenCalled();
    } finally {
      window.innerHeight = height;
      HTMLElement.prototype.getBoundingClientRect = original;
    }
  });

  it('keeps the line below a new row in the place of the old one, and below a focused row the window left', () => {
    // rows 10 px high (t90: 30 px), scrolled by 5 px: the lower half of the first row is in view
    const original = HTMLElement.prototype.getBoundingClientRect;
    const heightOf = (row: Element) => (row.textContent === 't90' ? 30 : 10);
    HTMLElement.prototype.getBoundingClientRect = function (this: HTMLElement) {
      const rows = [...this.parentElement!.children];
      const top = rows.slice(0, rows.indexOf(this)).reduce((sum, row) => sum + heightOf(row), -5);
      return { top, bottom: top + heightOf(this) } as DOMRect;
    };
    const scrollBy = vi.fn();
    window.scrollBy = scrollBy;
    const props = {
      newest: 'end',
      rowAttributes: (item: Item) => (item.text === 't0' ? { 'data-standing': true } : {}),
    } as const;
    try {
      // a run that older entries joined has a new key: t2 below it moved from 15 to 35
      const [head, , ...rest] = make(0, 4);
      const view = mount({ items: make(0, 4), ...props });
      view.update({ items: [head!, ...make(90, 1), ...rest], ...props });
      expect(texts()).toEqual(['t0', 't90', 't2', 't3']);
      expect(scrollBy).toHaveBeenCalledExactlyOnceWith(0, 20);
      view.unmount();
      // the window moves on to newer rows and leaves the focused row, which stays above it
      mount({ items: make(0, 20), ...props });
      for (let step = 0; step < 3; step += 1) readOn('list');
      expect(texts()).toEqual(['t10', 't11', 't12', 't13', 't14', 't15']);
      act(() => screen.getByText('t12').closest('li')!.focus());
      for (let step = 0; step < 2; step += 1) readBack('list');
      expect(texts()).toEqual(['t12', 't14', 't15', 't16', 't17', 't18', 't19']);
      scrollBy.mockClear();
      // a click ends the hold of the last step, whose correction moved nothing here (`scrollBy` only notes it)
      fireEvent.click(document.body);
      // the rows between the two come in again: t14 moved from 5 to 15
      readOn('list');
      expect(texts()).toEqual(['t12', 't13', 't14', 't15', 't16', 't17']);
      expect(scrollBy).toHaveBeenCalledExactlyOnceWith(0, 10);
    } finally {
      HTMLElement.prototype.getBoundingClientRect = original;
    }
  });

  it('keeps the line below a new row until that has its real height, unless something else scrolls', () => {
    // t90 has its estimated height until the browser draws it; every other row is 10 px high
    const original = HTMLElement.prototype.getBoundingClientRect;
    let scroll = 5;
    let late = 64;
    const heightOf = (row: Element) => (row.textContent === 't90' ? late : 10);
    HTMLElement.prototype.getBoundingClientRect = function (this: HTMLElement) {
      const rows = [...this.parentElement!.children];
      const top = rows.slice(0, rows.indexOf(this)).reduce((sum, row) => sum + heightOf(row), -scroll);
      return { top, bottom: top + heightOf(this) } as DOMRect;
    };
    window.scrollBy = ((_left: number, by: number) => {
      scroll += by;
    }) as typeof window.scrollBy;
    vi.useFakeTimers();
    const props = {
      newest: 'end',
      rowAttributes: (item: Item) => (item.text === 't0' ? { 'data-standing': true } : {}),
    } as const;
    const [head, , ...rest] = make(0, 4);
    const joined = (from = 5) => {
      scroll = from;
      late = 64;
      const view = mount({ items: make(0, 4), ...props });
      view.update({ items: [head!, ...make(90, 1), ...rest], ...props });
      expect(scroll).toBe(from + 54);
      return view;
    };
    const draw = (height: number) => {
      late = height;
      act(() => resized());
    };
    try {
      const view = joined();
      draw(10);
      expect(scroll).toBe(5);
      // nothing to correct: it goes on watching
      draw(10);
      draw(20);
      expect(scroll).toBe(15);
      // some time after the last correction it is over: what the person opens then goes down
      act(() => vi.advanceTimersByTime(200));
      draw(100);
      expect(scroll).toBe(15);
      view.unmount();
      // the new row and the one it replaces are above the view
      const past = joined(25);
      draw(10);
      expect(scroll).toBe(25);
      past.unmount();
      // further rows come in above the line before the new row is drawn: it is held on
      // (first with all rows in view, where they come in right above the new row)
      const all = joined(-60);
      all.update({ items: [head!, ...make(80, 2), ...make(90, 1), ...rest], ...props });
      expect(scroll).toBe(14);
      draw(10);
      expect(scroll).toBe(-40);
      all.unmount();
      // an answer comes in below the new row, above the line that is held: the new row stays, as below any loaded row
      const newer = joined();
      newer.update({ items: [head!, ...make(90, 1), ...make(80, 1), ...rest], ...props });
      expect(scroll).toBe(59);
      newer.unmount();
      // the new row is drawn right before further ones come in, and no size was reported yet
      const between = joined(25);
      late = 10;
      between.update({ items: [head!, ...make(80, 2), ...make(90, 1), ...rest], ...props });
      expect(scroll).toBe(45);
      between.unmount();
      const twice = joined(25);
      twice.update({ items: [head!, ...make(80, 2), ...make(90, 1), ...rest], ...props });
      expect(scroll).toBe(99);
      draw(10);
      expect(scroll).toBe(45);
      // the line that is held goes: the next one is held
      twice.update({ items: [head!, ...make(80, 2), ...make(90, 1), ...rest.slice(1)], ...props });
      expect(scroll).toBe(35);
      draw(20);
      expect(scroll).toBe(45);
      twice.unmount();
      // the person scrolls meanwhile; seen at the scroll event, else at the next size
      for (const event of [true, false]) {
        const other = joined();
        document.documentElement.scrollTop = 40;
        if (event) fireEvent.scroll(window);
        else draw(10);
        document.documentElement.scrollTop = 0;
        draw(20);
        expect(scroll).toBe(59);
        other.unmount();
      }
      // a scroll event of its own correction ends nothing; a click does
      const clicked = joined();
      fireEvent.scroll(window);
      draw(10);
      expect(scroll).toBe(5);
      fireEvent.click(screen.getByText('t2'));
      draw(20);
      expect(scroll).toBe(5);
      clicked.unmount();
      // the list goes
      joined().unmount();
      draw(10);
      expect(scroll).toBe(59);
    } finally {
      vi.useRealTimers();
      document.documentElement.scrollTop = 0;
      HTMLElement.prototype.getBoundingClientRect = original;
    }
  });

  it('leaves a reader at the start of a newest-first list there, whatever comes in, and holds the row of one below', () => {
    // rows 10 px high; the list begins at the top of the window, then 15 px above it
    const original = HTMLElement.prototype.getBoundingClientRect;
    let start = 0;
    HTMLElement.prototype.getBoundingClientRect = function (this: HTMLElement) {
      const top = [...this.parentElement!.children].indexOf(this) * 10 + start;
      return { top, bottom: top + 10 } as DOMRect;
    };
    const scrollBy = vi.fn();
    window.scrollBy = scrollBy;
    try {
      const view = mount({ items: newestFirst(4) });
      // a burst larger than the window: the reader sees the newest rows and is not carried to the oldest ones
      view.update({ items: newestFirst(6) });
      view.update({ items: newestFirst(9) });
      expect(texts()).toEqual(['t8', 't7', 't6', 't5', 't4', 't3']);
      expect(scrollBy).not.toHaveBeenCalled();
      // scrolled down: the second row is the first in view (t7, from -5 to 5)
      start = -15;
      view.update({ items: newestFirst(10) });
      expect(scrollBy).toHaveBeenCalledExactlyOnceWith(0, 10);
    } finally {
      HTMLElement.prototype.getBoundingClientRect = original;
    }
  });

  it('never drops a row in or near the visible part: the window grows, and is small again after a jump', () => {
    const original = HTMLElement.prototype.getBoundingClientRect;
    let top = 0;
    HTMLElement.prototype.getBoundingClientRect = () => ({ top, bottom: top + 40, height: 40 }) as DOMRect;
    Element.prototype.scrollIntoView = vi.fn();
    try {
      mount({ items: newestFirst(30) });
      for (let step = 0; step < 3; step += 1) readOn('list');
      expect(texts()).toHaveLength(10);
      expect(screen.queryByTestId('list.newer')).toBeNull();
      // the reader went on: rows far away drop again
      top = -10_000;
      readOn('list');
      expect(texts()).toHaveLength(10);
      expect(texts()[0]).toBe('t27');
      fireEvent.click(screen.getByTestId('list.newest'));
      act(() => (document.activeElement as HTMLElement).blur());
      for (let step = 0; step < 3; step += 1) readOn('list');
      expect(texts()).toHaveLength(6);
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

describe('the keyboard', () => {
  it('brings the next rows when the focus comes to the last row shown, and leaves the focus there', () => {
    const loadMore = vi.fn();
    mount({ items: newestFirst(8), hasMore: true, onLoadMore: loadMore });
    const last = () => rows()[rows().length - 1]!;
    let row = last();
    act(() => row.focus());
    expect(texts()).toHaveLength(6);
    expect(document.activeElement).toBe(row);
    row = last();
    act(() => row.focus());
    expect(texts()).toEqual(['t5', 't4', 't3', 't2', 't1', 't0']);
    expect(document.activeElement).toBe(row);
    expect(loadMore).not.toHaveBeenCalled();
    act(() => last().focus());
    expect(loadMore).toHaveBeenCalledTimes(1);
    // the focus elsewhere and back while the page is read: no second request
    act(() => rows()[4]!.focus());
    act(() => last().focus());
    expect(loadMore).toHaveBeenCalledTimes(1);
    // the first row shown: back to the newer ones
    row = rows()[0]!;
    act(() => row.focus());
    expect(texts()[0]).toBe('t7');
    expect(document.activeElement).toBe(row);
    // the very first row: nothing newer
    act(() => rows()[0]!.focus());
    expect(texts()[0]).toBe('t7');
  });

  it('works at both ends of an ascending list', () => {
    mount({ items: make(0, 8), newest: 'end' });
    act(() => rows()[0]!.focus());
    expect(texts()[0]).toBe('t2');
    act(() => rows()[0]!.focus());
    expect(texts()[0]).toBe('t0');
    act(() => rows()[5]!.focus());
    expect(texts().at(-1)).toBe('t7');
  });

  it('keeps a focused row the window leaves in the document, on either side, and drops it with the focus', () => {
    mount({ items: newestFirst(20) });
    const row = rows()[1]!;
    act(() => row.focus());
    readOn('list');
    readOn('list');
    expect(texts()).toEqual(['t18', 't17', 't16', 't15', 't14', 't13', 't12']);
    expect(rows()[0]).toBe(row);
    expect(row).toHaveAttribute('aria-posinset', '2');
    expect(rows()[1]).toHaveAttribute('aria-posinset', '3');
    expect(document.activeElement).toBe(row);
    act(() => row.blur());
    expect(texts()[0]).toBe('t17');
    // the other side: back at the newest end while the focus stays below the window
    readOn('list');
    const low = rows()[4]!;
    act(() => low.focus());
    for (let step = 0; step < 2; step += 1) readBack('list');
    expect(texts()).toEqual(['t19', 't18', 't17', 't16', 't15', 't14', 't11']);
    expect(rows()[6]).toBe(low);
    expect(document.activeElement).toBe(low);
    expect(screen.getByTestId('list')).toHaveAttribute('data-mode', 'anchored');
  });

  it('waits with the focus at the end that is being read, and goes on to the nearest new row', () => {
    for (const newest of ['start', 'end'] as const) {
      const ordered = (from: number, count: number) =>
        newest === 'start' ? newestFirst(count, from) : make(from, count);
      const props = { newest, hasMore: true, onLoadMore: vi.fn() };
      const view = mount({ ...props, items: ordered(10, 3), loading: false });
      const end = screen.getByTestId('list.older');
      expect(end).toHaveAttribute('tabindex', '0');
      expect(end).toHaveAccessibleName('Loading…');
      act(() => end.focus());
      expect(props.onLoadMore).toHaveBeenCalledTimes(1);
      view.update({ ...props, items: ordered(10, 3), loading: true });
      // a page without a row to show, and a row that comes in at the newest end: the focus waits
      view.update({ ...props, items: ordered(10, 4), loading: true });
      expect(document.activeElement).toBe(end);
      // the browser window loses the focus and gets it back: the element keeps it
      fireEvent.blur(end);
      fireEvent.focus(end);
      view.update({ ...props, items: ordered(7, 7), loading: false });
      expect(document.activeElement).toHaveAttribute('data-key', 'k9');
      view.unmount();
    }
  });

  it('goes from the end to the next loaded row at once', () => {
    mount({ items: newestFirst(8) });
    act(() => screen.getByTestId('list.older').focus());
    expect(texts()).toEqual(['t7', 't6', 't5', 't4', 't3', 't2']);
    expect(document.activeElement).toHaveAttribute('data-key', 'k3');
  });

  it('goes to the last row when the page was the end of the list, and nowhere once it left the end', () => {
    const props = { items: newestFirst(3), onLoadMore: vi.fn() };
    const view = mount({ ...props, hasMore: true, loading: true });
    act(() => screen.getByTestId('list.older').focus());
    view.update({ ...props, hasMore: false, loading: false });
    expect(screen.queryByTestId('list.older')).toBeNull();
    expect(document.activeElement).toBe(rows()[2]);
    // the reader went on before the answer
    view.update({ ...props, hasMore: true, loading: true });
    act(() => screen.getByTestId('list.older').focus());
    act(() => (document.activeElement as HTMLElement).blur());
    view.update({ ...props, hasMore: false, loading: false });
    expect(document.activeElement).toBe(document.body);
    // a list without a row has none to go to
    view.update({ items: [], onLoadMore: props.onLoadMore, hasMore: true, loading: true });
    act(() => screen.getByTestId('list.older').focus());
    view.update({ items: [], onLoadMore: props.onLoadMore, hasMore: false, loading: false });
    expect(document.activeElement).toBe(document.body);
  });

  it('goes to the first control of a row that takes no focus itself (a card table)', () => {
    for (const linked of [true, false]) {
      const renderWindow = (shown: readonly Item[]) =>
        shown.map((item) => (
          <span key={item.id} data-key={item.id}>
            {linked ? <a href={`#${item.id}`}>{item.text}</a> : item.text}
          </span>
        ));
      const props = { items: newestFirst(2, 10), hasMore: true, onLoadMore: vi.fn(), renderWindow };
      const view = mount({ ...props, loading: false });
      readOn('list');
      view.update({ ...props, loading: true });
      const end = screen.getByTestId('list.older');
      act(() => end.focus());
      view.update({ ...props, items: newestFirst(4, 8), loading: false });
      // a row without a control leaves the focus where it is
      if (linked) expect(document.activeElement).toHaveAttribute('href', '#k9');
      else expect(document.activeElement).toBe(end);
      view.unmount();
    }
  });

  it('keeps the focus of "Try again" at the end', () => {
    const props = { items: newestFirst(3), hasMore: true, onLoadMore: vi.fn() };
    const view = mount({ ...props, loading: false, failed: true });
    const retry = screen.getByTestId('list.retry');
    expect(screen.getByTestId('list.older')).toHaveAttribute('tabindex', '-1');
    act(() => retry.focus());
    expect(props.onLoadMore).not.toHaveBeenCalled();
    // rows that come in do not take it away
    view.update({ ...props, items: newestFirst(4), loading: false, failed: true });
    expect(document.activeElement).toBe(screen.getByTestId('list.retry'));
  });

  it('works without an IntersectionObserver', () => {
    vi.stubGlobal('IntersectionObserver', undefined);
    onTestFinished(() => void vi.unstubAllGlobals());
    mount({ items: newestFirst(8) });
    expect(watched(screen.getByTestId('list.older'))).toBe(false);
    act(() => rows()[3]!.focus());
    expect(texts()).toHaveLength(6);
  });
});

describe('focus under live inflow', () => {
  it('anchors the window instead of dropping the focused row', () => {
    const view = mount({ items: newestFirst(6) });
    expect(texts()).toEqual(['t5', 't4', 't3', 't2']);
    // grow to maxRows while following: no row drops yet
    view.update({ items: newestFirst(8) });
    expect(texts()).toEqual(['t7', 't6', 't5', 't4', 't3', 't2']);
    // focus inside a row new items would push out (a nested element)
    const inner = document.createElement('button');
    rows()[4]!.append(inner);
    act(() => inner.focus());
    view.update({ items: newestFirst(10) });
    expect(screen.getByTestId('list')).toHaveAttribute('data-mode', 'anchored');
    expect(texts()).toEqual(['t7', 't6', 't5', 't4', 't3', 't2']);
    expect(screen.getByTestId('list.newer')).toBeInTheDocument();
    expect(document.activeElement).toBe(inner);
  });

  it('keeps the row whose dialog has focus: a portal outside the list (an (i) sheet, DEVICE-CPU)', () => {
    /** A row that renders a focusable control into the document body (like `responsive/Explain.tsx`'s sheet). */
    function Opener({ item }: { readonly item: Item }) {
      return (
        <>
          <span data-testid="row.text">{item.text}</span>
          {item.id === 'k3' && createPortal(<button data-testid="sheet">close</button>, document.body)}
        </>
      );
    }
    const view = mount({ items: newestFirst(6), Row: Opener });
    view.update({ items: newestFirst(8), Row: Opener });
    expect(texts()).toEqual(['t7', 't6', 't5', 't4', 't3', 't2']);
    const sheet = screen.getByTestId('sheet');
    expect(screen.getByTestId('list').contains(sheet)).toBe(false);
    act(() => sheet.focus());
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
    const view = mount({ items: newestFirst(4) });
    act(() => rows()[1]!.focus());
    view.update({ items: newestFirst(4).filter((item) => item.id !== 'k2') });
    expect(focusedKey()).toBe('k1');
    // the last row: no next one was shown, so the previous one
    act(() => rows()[2]!.focus());
    view.update({ items: newestFirst(4).filter((item) => item.id !== 'k2' && item.id !== 'k0') });
    expect(focusedKey()).toBe('k1');
  });

  it('moves focus to the first control of the nearest row in a card table, whose rows take no focus', () => {
    const renderWindow = (shown: readonly Item[]) =>
      shown.map((item) => (
        <span key={item.id} data-key={item.id}>
          <a href={`#${item.id}`}>{item.text}</a>
        </span>
      ));
    const link = (id: string) => screen.getByTestId('list').querySelector<HTMLElement>(`a[href="#${id}"]`)!;
    const view = mount({ items: newestFirst(4), renderWindow });
    act(() => link('k2').focus());
    view.update({ items: newestFirst(4).filter((item) => item.id !== 'k2'), renderWindow });
    expect(document.activeElement).toBe(link('k1'));
    // every shown row is replaced: the first row of the list
    view.update({ items: newestFirst(4, 100), renderWindow });
    expect(document.activeElement).toBe(link('k103'));
  });

  it('moves focus to the first row when no shown row stays, and to nothing when the list is empty', () => {
    const view = mount({ items: newestFirst(6) });
    act(() => rows()[0]!.focus());
    // every shown row is replaced: the first row of the list gets focus
    view.update({ items: make(100, 10).reverse() });
    expect(document.activeElement).toBe(rows()[0]);
    act(() => rows()[0]!.focus());
    view.update({ items: [] });
    expect(document.activeElement).toBe(document.body);
    // nothing to move again on the next render
    view.update({ items: [] });
    expect(document.activeElement).toBe(document.body);
  });

  it('leaves focus alone when it already went elsewhere', () => {
    const view = mount({ items: newestFirst(6) });
    act(() => rows()[1]!.focus());
    const outside = document.createElement('button');
    document.body.append(outside);
    const spy = vi.spyOn(document, 'activeElement', 'get').mockReturnValue(outside);
    view.update({ items: newestFirst(6).filter((item) => item.id !== 'k4') });
    spy.mockRestore();
    expect(document.activeElement).toBe(document.body); // not moved to the next row
    outside.remove();
  });
});

describe('a window that stands without a row (`frame`)', () => {
  const renderWindow = (shown: readonly Item[]) => <input data-testid="head" data-rows={shown.length} />;

  it('keeps what the window draws when the last row goes, with its focus and its state', () => {
    const view = mount({ items: newestFirst(2), renderWindow, frame: true, empty: <p data-testid="none" /> });
    const head = screen.getByTestId<HTMLInputElement>('head');
    fireEvent.change(head, { target: { value: 'typed' } });
    act(() => head.focus());
    view.update({ items: [], renderWindow, frame: true, empty: <p data-testid="none" /> });
    expect(screen.getByTestId('head')).toBe(head);
    expect(head).toHaveValue('typed');
    expect(head).toHaveFocus();
    expect(head).toHaveAttribute('data-rows', '0');
    expect(screen.queryByTestId('none')).toBeNull();
  });

  it('gives way to the empty text without it', () => {
    mount({ items: [], renderWindow, empty: <p data-testid="none" /> });
    expect(screen.getByTestId('none')).toBeInTheDocument();
    expect(screen.queryByTestId('head')).toBeNull();
  });
});

describe('act around state derived in render', () => {
  it('settles the anchor when the list shrinks', () => {
    const view = mount({ items: newestFirst(10) });
    act(() => view.update({ items: newestFirst(2) }));
    expect(texts()).toEqual(['t1', 't0']);
  });
});
