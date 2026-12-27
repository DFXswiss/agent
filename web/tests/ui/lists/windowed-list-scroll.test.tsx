// U-WEB-ui-lists-scroll (06-web.md section 12.4): the form `byScroll` of the shared windowed list - rows come when an end
// is near or the Tab key reaches it, one page at a time, within the bound of rows, without a control and without taking
// the focus; a failed read keeps the rows and is repeated on request only.
import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../../src/core/i18n';
import { I18nProvider } from '../../../src/ui/i18n';
import { WindowedList, type WindowedListProps } from '../../../src/ui/lists/WindowedList';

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
      byScroll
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
    const paging = { hasMore: true, onLoadMore, loading: false };
    const list = render(view({ items: make(4), ...paging }));
    end('older');
    expect(onLoadMore).toHaveBeenCalledTimes(1);
    list.rerender(view({ items: make(4), ...paging, loading: true }));
    expect(screen.getByTestId('list.older')).toHaveTextContent('Loading…');
    expect(end('older')).toBe(false);
    list.rerender(view({ items: make(8), ...paging }));
    expect(shown()).toEqual(span(0, 6));
    expect(onLoadMore).toHaveBeenCalledTimes(1);
  });

  it('says a failed read at its end, keeps the rows and reads again on request only', () => {
    const onLoadMore = vi.fn();
    const paging = { hasMore: true, onLoadMore, loading: false };
    const list = render(view({ items: make(9), ...paging, failed: true }));
    // rows that are loaded still come, also for the Tab key: the end is no failed one yet
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.getByTestId('list.older')).toHaveAttribute('tabindex', '0');
    expect(screen.getByRole('group', { name: 'Loading…' })).toBe(screen.getByTestId('list.older'));
    act(() => screen.getByTestId('list.older').focus());
    expect(shown()).toEqual(span(0, 6));
    expect(onLoadMore).not.toHaveBeenCalled();
    list.rerender(view({ items: make(4), ...paging, failed: true }));
    expect(screen.getByRole('alert')).toHaveTextContent('The next entries could not be loaded.');
    expect(shown()).toEqual(span(0, 4));
    expect(end('older')).toBe(false);
    act(() => screen.getByTestId('list.older').focus());
    expect(onLoadMore).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId('list.retry'));
    expect(onLoadMore).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId('list.older')).toHaveFocus();
  });

  it('leaves the focus where it is, sends one that waits at the end to the first new row', () => {
    render(view({ items: make(20) }));
    act(() => screen.getAllByTestId('row')[3]!.focus());
    end('older');
    expect(screen.getAllByTestId('row')[3]).toHaveFocus();
    // the Tab key reaches the end
    act(() => screen.getByTestId('list.older').focus());
    expect(shown()).toEqual(span(2, 8));
    expect(document.activeElement).toHaveAttribute('data-key', 'r6');
  });

  it('moves the focus to the nearest row shown when the window drops its row', () => {
    render(view({ items: make(20) }));
    act(() => screen.getAllByTestId('row')[0]!.focus());
    end('older');
    end('older');
    expect(shown()).toEqual(span(2, 8));
    expect(document.activeElement).toHaveAttribute('data-key', 'r2');
    act(() => screen.getAllByTestId('row')[5]!.focus());
    end('newer');
    expect(shown()).toEqual(span(0, 6));
    expect(document.activeElement).toHaveAttribute('data-key', 'r5');
  });

  it('sends the focus that waits at the end to the first row of the last page, also after a failed read', () => {
    vi.stubGlobal('IntersectionObserver', undefined);
    const paging = { hasMore: true, onLoadMore: vi.fn(), loading: false };
    const list = render(view({ items: make(4), ...paging, failed: true }));
    fireEvent.click(screen.getByTestId('list.retry'));
    list.rerender(view({ items: make(4), ...paging, loading: true }));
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
