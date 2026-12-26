// U-WEB-ui-lists (06-web.md section 12.4): the shared windowed list with `scrolls` – the window moves and the server's
// next page is read when an end comes near while scrolling, without a control for more; focus and the number of rows.
import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../../src/core/i18n';
import { I18nProvider } from '../../../src/ui/i18n';
import { WindowedList, type WindowedListProps } from '../../../src/ui/lists/WindowedList';
import { scrollEnds } from './scroll-ends';

type Props = Partial<WindowedListProps<string>> & { readonly items: readonly string[] };

const Row = ({ item }: { readonly item: string }) => <span>{item}</span>;
const same = (item: string) => item;
const list = (props: Props) => (
  <I18nProvider value={createI18n('en')}>
    <WindowedList<string>
      listId="notifications"
      getKey={same}
      Row={Row}
      newest="start"
      size={4}
      page={2}
      maxRows={6}
      testId="list"
      scrolls
      {...props}
    />
  </I18nProvider>
);
/** `count` items, newest first. */
const make = (count: number) => Array.from({ length: count }, (_, index) => `t${100 - index}`);
const shown = () => [...screen.getByTestId('list').querySelectorAll('li')].map((row) => row.textContent);
const buttons = () => screen.queryAllByRole('button').map((button) => button.textContent);

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('a list page that scrolls', () => {
  it('shows the next rows at either end, bounded, with no control but the way back', () => {
    const ends = scrollEnds();
    const items = make(9);
    render(list({ items }));
    expect(shown()).toEqual(items.slice(0, 4));
    expect(buttons()).toEqual([]);
    ends.near('list.end', false);
    expect(shown()).toHaveLength(4);
    ends.near('list.end');
    expect(shown()).toEqual(items.slice(0, 6));
    expect(document.activeElement).toBe(document.body);
    expect(screen.getByTestId('list.status')).toHaveTextContent('Showing entries 1–6 of 9');
    ends.near('list.end');
    expect(shown()).toEqual(items.slice(2, 8));
    expect(buttons()).toEqual(['Jump to the newest']);
    ends.near('list.end');
    expect(shown()).toEqual(items.slice(3, 9));
    expect(ends.near('list.end')).toBe(false);
    ends.near('list.start');
    expect(shown()).toEqual(items.slice(1, 7));
    ends.near('list.start');
    expect(shown()).toEqual(items.slice(0, 6));
    expect(ends.near('list.start')).toBe(false);
  });

  it('keeps the focus on its row, and moves it to the nearest row shown when that row is dropped', () => {
    const ends = scrollEnds();
    const items = make(12);
    render(list({ items }));
    const row = (item: string) => screen.getByText(item).closest('li')!;
    fireEvent.focus(row(items[3]!));
    row(items[3]!).focus();
    ends.near('list.end');
    ends.near('list.end');
    expect(document.activeElement).toBe(row(items[3]!));
    ends.near('list.end');
    expect(shown()).toEqual(items.slice(4, 10));
    expect(document.activeElement).toBe(row(items[4]!));
    row(items[9]!).focus();
    ends.near('list.start');
    expect(shown()).toEqual(items.slice(2, 8));
    expect(document.activeElement).toBe(row(items[7]!));
  });

  it("reads the server's next page at the loaded end, one at a time, and says so", () => {
    const ends = scrollEnds();
    const onLoadMore = vi.fn();
    const items = make(6);
    const props = { items: items.slice(0, 3), hasMore: true, onLoadMore };
    const view = render(list(props));
    expect(onLoadMore).not.toHaveBeenCalled();
    ends.near('list.end');
    expect(onLoadMore).toHaveBeenCalledTimes(1);
    view.rerender(list({ ...props, loading: true }));
    expect(screen.getByTestId('list.loading')).toHaveTextContent('Loading…');
    expect(ends.near('list.end')).toBe(false);
    view.rerender(list({ ...props, items, hasMore: false }));
    expect(shown()).toEqual(items.slice(0, 4));
    ends.near('list.end');
    expect(shown()).toEqual(items);
    expect(screen.queryByTestId('list.end')).toBeNull();
    expect(document.activeElement).toBe(document.body);
  });

  it('keeps the rows of a list whose next page failed and reads it again on request', () => {
    const ends = scrollEnds();
    const onLoadMore = vi.fn();
    const props = { items: make(3), hasMore: true, onLoadMore };
    const view = render(list({ ...props, failed: true }));
    expect(shown()).toHaveLength(3);
    expect(screen.getByTestId('list.failed')).toHaveTextContent('Further entries could not be read');
    expect(ends.near('list.end')).toBe(false);
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    expect(onLoadMore).toHaveBeenCalledTimes(1);
    view.rerender(list({ ...props, loading: true }));
    expect(screen.queryByTestId('list.failed')).toBeNull();
  });

  it('reads every page by itself where the caller needs every row, and stops at a failure', () => {
    scrollEnds();
    const onLoadMore = vi.fn();
    const props = { items: [], hasMore: true, readAll: true, onLoadMore, empty: <p>none yet</p> };
    const view = render(list(props));
    expect(onLoadMore).toHaveBeenCalledTimes(1);
    view.rerender(list({ ...props, loading: true }));
    expect(onLoadMore).toHaveBeenCalledTimes(1);
    expect(screen.getByText('none yet')).toBeVisible();
    expect(screen.getByTestId('list.loading')).toBeVisible();
    view.rerender(list(props));
    expect(onLoadMore).toHaveBeenCalledTimes(2);
    view.rerender(list({ ...props, failed: true }));
    view.rerender(list({ ...props, hasMore: false }));
    expect(onLoadMore).toHaveBeenCalledTimes(2);
  });

  it('shows its first rows where the browser observes nothing', () => {
    render(list({ items: make(9) }));
    expect(shown()).toHaveLength(4);
  });
});
