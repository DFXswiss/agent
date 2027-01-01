// The one rule of the windowed list (06-web.md section 12.4): when the rows change, the window is computed from the
// topmost row in view, and that row keeps its place on the screen; the focus that waits at the end goes to the rows of
// the page it asked for, and to no other. A table of cases - the order of the list, where the new rows land, what the
// reader does - over a frame that is laid out here: rows of 40 px in a view of 120 px, whose ends the browser reports.
//
// Cells that cannot occur, and what their place in the table holds instead:
// - In the hub's order a page stands behind the last row known: only live rows land before or in the view.
// - A page that failed brought no rows: what lands then is live.
// - During the pause no page is on its way, as the list asks for none: what lands then is live.
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest';
import { createI18n } from '../../../src/core/i18n';
import { I18nProvider } from '../../../src/ui/i18n';
import { EAGER_PAGES, PAUSE_MS, WindowedList } from '../../../src/ui/lists/WindowedList';

const MOST = 20;
const PAGE = 10;
const ROW = 40;
const VIEW = 120;
const LOADED = 30;

const rows = () => [...document.querySelectorAll<HTMLElement>('[data-key]')];
const frame = () => document.querySelector<HTMLElement>('[data-frame]')!;
const deepest = () => Math.max(0, rows().length * ROW - VIEW);
const scrollTo = (top: number) => {
  frame().scrollTop = Math.min(deepest(), Math.max(0, top));
};
const box = (top: number, height: number) => ({ top, bottom: top + height, height }) as DOMRect;
const placeOf = (key: string) => rows().findIndex((row) => row.dataset.key === key) * ROW - frame().scrollTop;
const within = (margin: number) =>
  rows()
    .map((row) => row.dataset.key!)
    .filter((key) => placeOf(key) + ROW > -margin && placeOf(key) < VIEW + margin);
const inView = () => within(0);

interface Watching {
  readonly report: IntersectionObserverCallback;
  target?: Element;
  near?: boolean;
}
let watching: Watching[] = [];

/** Reports the ends as the browser does, until the list changes no more. */
async function settle(): Promise<void> {
  for (let round = 0; round < 50; round += 1) {
    const due = watching.filter((one) => {
      const { top, bottom } = one.target!.getBoundingClientRect();
      const near = bottom > -VIEW / 2 && top < VIEW * 1.5;
      if (one.near === near) return false;
      one.near = near;
      return true;
    });
    if (due.length === 0) return;
    await act(async () => {
      for (const { report, near } of due)
        report([{ isIntersecting: near } as IntersectionObserverEntry], null as never);
    });
  }
  throw new Error('the list moves on without the reader');
}

beforeEach(() => {
  watching = [];
  vi.stubGlobal(
    'IntersectionObserver',
    class {
      readonly one: Watching;
      constructor(report: IntersectionObserverCallback) {
        this.one = { report };
      }
      observe(target: Element) {
        this.one.target = target;
        watching.push(this.one);
      }
      disconnect() {
        watching = watching.filter((other) => other !== this.one);
      }
    },
  );
  vi.spyOn(Element.prototype, 'scrollHeight', 'get').mockImplementation(() => rows().length * ROW);
  vi.spyOn(Element.prototype, 'clientHeight', 'get').mockReturnValue(VIEW);
  vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (this: Element) {
    const at = rows().indexOf(this as HTMLElement);
    if (at >= 0) return box(at * ROW - frame().scrollTop, ROW);
    // the end stands in view below the frame
    return (this as HTMLElement).dataset.listEnd === undefined ? box(0, VIEW) : box(VIEW, 1);
  });
  Element.prototype.scrollBy = ((_left: number, top: number) => scrollTo(frame().scrollTop + top)) as never;
  return () => Reflect.deleteProperty(Element.prototype, 'scrollBy');
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

interface Item {
  readonly id: string;
  readonly rank: number;
}
const key = (item: Item) => item.id;
const ORDERS = ['hub', 'ascending', 'descending', 'grouped'] as const;
type Order = (typeof ORDERS)[number];

/** The items in the order shown. */
const sorted = (order: Order, items: readonly Item[]): readonly Item[] => {
  if (order === 'hub') return items;
  const group = ({ rank }: Item) => (order === 'grouped' ? rank % 3 : 0);
  const sign = order === 'descending' ? -1 : 1;
  return [...items].sort((a, b) => group(a) - group(b) || sign * (a.rank - b.rank));
};

const button = (item: Item) => (
  <p key={item.id} data-key={item.id}>
    <button type="button">{item.id}</button>
  </p>
);

/** The list of an order, and the hub's answers to it. */
function world(order: Order, loaded = LOADED) {
  const loadMore = vi.fn();
  // ranks far apart in an order of their own, so that others fit between any two
  let items: readonly Item[] = Array.from({ length: loaded }, (_, at) => ({
    id: `r${at}`,
    rank: ((at * 7) % loaded) * 100,
  }));
  const state = { hasMore: true, loading: false, failed: false };
  const element = () => (
    <I18nProvider value={createI18n('en')}>
      <WindowedList<Item>
        listId="tasks.overview"
        items={sorted(order, items)}
        {...(order !== 'hub' && { sent: items.map(key) })}
        {...(['ascending', 'descending'].includes(order) && { order })}
        getKey={key}
        newest="start"
        size={MOST}
        page={PAGE}
        maxRows={MOST}
        testId="list"
        onLoadMore={loadMore}
        {...state}
        renderWindow={(shown) => (
          <div data-frame="" style={{ overflowY: 'auto' }}>
            {shown.map(button)}
          </div>
        )}
      />
    </I18nProvider>
  );
  const list = render(element());
  const show = (next: Partial<typeof state> = {}) => {
    Object.assign(state, next);
    list.rerender(element());
    expect(rows().length).toBeLessThanOrEqual(MOST + 1);
  };
  return {
    loadMore,
    show,
    keys: () => sorted(order, items).map(key),
    /** `count` new rows beside the row `near`, in front of the others for the hub when they are live, else behind. */
    bring(name: string, near: string, count: number, live: boolean): readonly string[] {
      const beside = items.findIndex((item) => item.id === near);
      const fresh = Array.from({ length: count }, (_, at) => ({
        id: `${name}${at}`,
        rank: items[beside]!.rank + 3 * (at + 1),
      }));
      const into = order === 'hub' && live ? beside + 1 : live ? 0 : items.length;
      items = [...items.slice(0, into), ...fresh, ...items.slice(into)];
      const ids = new Set(fresh.map(key));
      return sorted(order, items)
        .map(key)
        .filter((id) => ids.has(id));
    },
    change(next: (items: readonly Item[]) => readonly Item[]) {
      items = next(items);
    },
    stop: () => screen.getByTestId('list.older'),
  };
}

/** Scrolls down until the last loaded row is in view. */
async function toEnd(keys: readonly string[]): Promise<void> {
  for (let step = 0; step < 50 && !inView().includes(keys.at(-1)!); step += 1) {
    scrollTo(deepest());
    await settle();
  }
  expect(inView().at(-1)).toBe(keys.at(-1));
}

/** Runs the change: the topmost row in view keeps its place, also after the window moved on, and no row near goes. */
async function holds(change: () => void, row = inView()[0]!, gone: readonly string[] = []): Promise<void> {
  const place = placeOf(row);
  const near = within(VIEW).filter((one) => !gone.includes(one));
  change();
  expect(rows().map((one) => one.dataset.key)).toEqual(expect.arrayContaining(near));
  expect(placeOf(row)).toBe(place);
  await settle();
  expect(placeOf(row)).toBe(place);
}

const LANDS = ['before', 'in', 'after'] as const;
const READERS = ['rests', 'scrolled up', 'scrolled down', 'focus waits', 'page fails', 'pause'] as const;
const CELLS = ORDERS.flatMap((order) => LANDS.flatMap((lands) => READERS.map((reader) => ({ order, lands, reader }))));

describe('the rows that come in while a page is read', () => {
  it.each(CELLS)('$order, $lands the view, $reader', async ({ order, lands, reader }) => {
    if (reader === 'pause') vi.useFakeTimers();
    const list = world(order);
    await settle();
    await toEnd(list.keys());
    expect(list.loadMore).toHaveBeenCalledTimes(1);
    list.show({ loading: true });
    if (reader === 'pause') {
      // pages without a row to show, until the list waits before it asks again
      for (let page = 1; page < EAGER_PAGES; page += 1) {
        list.show({ loading: false });
        await settle();
        expect(list.loadMore).toHaveBeenCalledTimes(page + 1);
        list.show({ loading: true });
      }
      list.show({ loading: false });
      await settle();
    }
    if (reader === 'scrolled up') scrollTo(frame().scrollTop - 6 * ROW);
    if (reader === 'scrolled down') {
      scrollTo(frame().scrollTop - 2 * ROW);
      await settle();
      scrollTo(frame().scrollTop + ROW);
    }
    await settle();
    const asks = ['focus waits', 'page fails', 'pause'].includes(reader);
    if (asks) act(() => list.stop().focus());
    expect(list.loadMore).toHaveBeenCalledTimes(reader === 'pause' ? EAGER_PAGES : 1);

    const all = list.keys();
    const top = all.indexOf(inView()[0]!);
    /** The row beside which they land; in the descending order they come in above it. */
    const near = { before: all[top - 4]!, in: all[top + 1]!, after: all.at(-1)! }[lands];
    const live = reader === 'page fails' || reader === 'pause' || (order === 'hub' && lands !== 'after');
    await holds(() => {
      const fresh = list.bring('new', near, 3, live);
      const at = list.keys().indexOf(fresh[0]!);
      const view = list.keys().indexOf(all[top]!);
      if (lands === 'before') expect(at).toBeLessThan(view);
      else expect(at).toBeGreaterThan(view);
      if (live && reader === 'focus waits') return list.show();
      // a page that moves the focus moves the view with it: what it leaves in place is seen without the focus
      if (reader !== 'focus waits') list.show({ loading: false, failed: reader === 'page fails' });
    });
    if (!asks) return;
    const focused = () => document.activeElement!.closest<HTMLElement>('[data-key]')?.dataset.key;
    if (reader === 'focus waits' && !live) {
      const first = list.keys().find((id) => id.startsWith('new'));
      list.show({ loading: false });
      expect(focused()).toBe(first);
      return;
    }
    // during the pause no page is on its way: a row of the list that waits hidden behind the end comes first
    if (reader === 'pause' && lands === 'after' && order !== 'descending') {
      expect(focused()).toBe(list.keys().find((id) => id.startsWith('new')));
      expect(list.loadMore).toHaveBeenCalledTimes(EAGER_PAGES);
      return;
    }
    // a live row is no answer
    expect(list.stop()).toHaveFocus();
    if (reader === 'page fails') {
      list.show();
      expect(list.stop()).toHaveFocus();
      expect(list.loadMore).toHaveBeenCalledTimes(1);
      return;
    }
    if (reader === 'pause') {
      expect(list.loadMore).toHaveBeenCalledTimes(EAGER_PAGES);
      await act(async () => vi.advanceTimersByTime(PAUSE_MS));
      expect(list.loadMore).toHaveBeenCalledTimes(EAGER_PAGES + 1);
      list.show({ loading: true });
    }
    // its own page comes, beside the row in view, and the live ones are still there
    list.bring('page', order === 'hub' ? all.at(-1)! : near, 3, false);
    const first = list.keys().find((id) => id.startsWith('page'));
    list.show({ loading: false });
    expect(focused()).toBe(first);
  });
});

describe('the row the window is computed from', () => {
  it.each(ORDERS)('is not one that itself moved to the top, %s', async (order) => {
    const list = world(order);
    await settle();
    await toEnd(list.keys());
    list.show({ loading: true });
    scrollTo(frame().scrollTop - 4 * ROW);
    const [top, second] = inView();
    /** Lifts a row to the first place, as new activity does. */
    const lift = (id: string) =>
      list.change((items) => {
        const first = items.find((item) => item.id === list.keys()[0])!;
        const lifted = { id, rank: first.rank + (order === 'descending' ? 3 : -3) };
        return [lifted, ...items.filter((item) => item.id !== id)];
      });
    await holds(
      () => {
        lift(top!);
        list.show();
      },
      second,
      [top!],
    );
    // nor does the last row, from which an anchored window counts, take the window with it
    const last = list.keys().at(-1)!;
    await holds(
      () => {
        lift(last);
        list.show();
      },
      inView()[0],
      [last],
    );
    expect(rows().length).toBeGreaterThanOrEqual(MOST);
  });

  it('is the next one when it goes, and the one before when none is left below', async () => {
    const list = world('ascending');
    await settle();
    await toEnd(list.keys());
    list.show({ loading: true });
    scrollTo(frame().scrollTop - 4 * ROW);
    const [top, second] = inView();
    await holds(
      () => {
        list.change((items) => items.filter((item) => item.id !== top));
        list.show();
      },
      second,
      [top!],
    );
    const all = list.keys();
    const from = all.indexOf(inView()[0]!);
    list.change((items) => items.filter((item) => all.indexOf(item.id) < from));
    list.show();
    await settle();
    expect(inView().at(-1)).toBe(all[from - 1]);
  });

  it.each(ORDERS)('is not one that moved within a window that holds every row, %s', async (order) => {
    const list = world(order, 15);
    list.show({ hasMore: false });
    scrollTo(6 * ROW + 10);
    const [top, second] = inView();
    await holds(
      () => {
        list.change((items) => {
          const first = items.find((item) => item.id === list.keys()[0])!;
          const moved = { id: top!, rank: first.rank + (order === 'descending' ? 3 : -3) };
          return [moved, ...items.filter((item) => item.id !== top)];
        });
        list.show();
      },
      second,
      [top!],
    );
    expect(rows()[0]!.dataset.key).toBe(top);
  });

  it('is the nearest one above when every row from the view on is another one', async () => {
    const list = world('hub');
    await settle();
    await toEnd(list.keys());
    list.show({ loading: true });
    scrollTo(frame().scrollTop - 4 * ROW);
    const all = list.keys();
    const from = all.indexOf(inView()[0]!);
    const gone = [all[from - 3]!, ...all.slice(from)];
    await holds(
      () => {
        list.change((items) => [
          ...items.filter((item) => !gone.includes(item.id)),
          ...Array.from({ length: 10 }, (_, at) => ({ id: `other${at}`, rank: 0 })),
        ]);
        list.show();
      },
      all[from - 1],
      gone,
    );
  });

  it('is none for a reader at the newest end, who stays there', async () => {
    const list = world('hub');
    await settle();
    for (const name of ['a', 'b']) {
      list.change((items) => [...Array.from({ length: 25 }, (_, at) => ({ id: `${name}${at}`, rank: 0 })), ...items]);
      list.show();
      await settle();
      expect(inView()[0]).toBe(`${name}0`);
    }
  });

  it.each([MOST - 1, MOST, MOST + 1])('stays when a page lands in the middle of %i rows', async (loaded) => {
    const list = world('ascending', loaded);
    await settle();
    await toEnd(list.keys());
    list.show({ loading: true });
    for (const up of [0, 5]) {
      scrollTo(frame().scrollTop - up * ROW);
      await settle();
      await holds(() => {
        list.bring(`p${up}`, list.keys()[8]!, PAGE, false);
        list.show({ loading: up === 0 });
      });
    }
  });
});

describe('a chat, whose older lines come in below the header that stands at its top', () => {
  it.each([50, 90, 100, 200])('keeps the line being read for a page of %i lines', async (count) => {
    const loadMore = vi.fn();
    const lines = (name: string, length: number) =>
      Array.from({ length }, (_, at): Item => ({ id: `${name}${at}`, rank: 0 }));
    const chat = (items: readonly Item[], loading: boolean) => (
      <I18nProvider value={createI18n('en')}>
        <WindowedList<Item>
          listId="tasks.overview"
          items={items}
          getKey={key}
          newest="end"
          size={100}
          page={50}
          maxRows={150}
          testId="list"
          hasMore
          loading={loading}
          failed={false}
          onLoadMore={loadMore}
          renderWindow={(shown) => (
            <div data-frame="" style={{ overflowY: 'auto' }}>
              {shown.map((item) => (
                <p key={item.id} data-key={item.id} {...(item.id.startsWith('head') && { 'data-standing': true })}>
                  {item.id}
                </p>
              ))}
            </div>
          )}
        />
      </I18nProvider>
    );
    const head = lines('head', 1);
    const read = lines('line', 90);
    const list = render(chat([...head, ...read], false));
    await settle();
    expect(loadMore).toHaveBeenCalledTimes(1);
    expect(inView()).toEqual(['head0', 'line0', 'line1']);
    list.rerender(chat([...head, ...read], true));
    await holds(() => list.rerender(chat([...head, ...lines('older', count), ...read], false)), 'line0', ['head0']);
    expect(rows().length).toBeLessThanOrEqual(150);
    // the reader rests: nothing further is read
    expect(loadMore).toHaveBeenCalledTimes(1);
  });
});

describe('a board of several columns', () => {
  // the cards of each column below each other, the columns beside each other and the first one longer than the second
  const COLUMNS = 2;
  /** The cards that stand in the other column now. */
  let turned: readonly string[] = [];
  const columnOf = (id: string) => Number(id.split('-')[1]) ^ Number(turned.includes(id));
  /** Where a card stands: before the document changes still in its old column. */
  const placed = (row: HTMLElement) => {
    const column = row.parentElement!;
    const aside = [...column.parentElement!.children].indexOf(column) * 15;
    return [...column.children].indexOf(row) * ROW - frame().scrollTop + aside;
  };
  const board = (items: readonly Item[]) => (
    <I18nProvider value={createI18n('en')}>
      <WindowedList<Item>
        listId="tasks.overview"
        items={items}
        getKey={key}
        newest="start"
        size={MOST}
        page={PAGE}
        maxRows={MOST}
        testId="list"
        renderWindow={(shown) => (
          <div data-frame="" style={{ overflowY: 'auto' }}>
            {Array.from({ length: COLUMNS }, (_, column) => (
              <div key={column}>{shown.filter(({ id }) => columnOf(id) === column).map(button)}</div>
            ))}
          </div>
        )}
      />
    </I18nProvider>
  );
  const cards = Array.from({ length: 40 }, (_, at): Item => ({ id: `c${at}-${at % COLUMNS}`, rank: 0 }));
  const row = (id: string) => rows().find((one) => one.dataset.key === id)!;

  /** The board scrolled down, and its cards in view from the topmost one on. */
  const scrolled = () => {
    turned = [];
    const measure = vi.mocked(Element.prototype.getBoundingClientRect).getMockImplementation()!;
    vi.mocked(Element.prototype.getBoundingClientRect).mockImplementation(function (this: Element) {
      const at = this as HTMLElement;
      if (at.dataset.key === undefined) return measure.call(this);
      // an element that left the document has no place
      return at.isConnected ? box(placed(at), ROW) : box(0, 0);
    });
    const list = render(board(cards));
    // the second column stands 15 px lower: its card at the top edge begins higher on the screen than the first one's
    frame().scrollTop = 4 * ROW + 10;
    const inSight = rows().filter((one) => placed(one) + ROW > 0 && placed(one) < VIEW);
    return { list, inSight: inSight.sort((a, b) => placed(a) - placed(b)) };
  };

  it('holds the next card in view when the topmost one changes its column, and none when none stays', () => {
    const live = [0, 1].map((column): Item => ({ id: `n-${column}`, rank: 0 }));
    const change = [...cards.slice(0, 2), ...live, ...cards.slice(2)];
    const { list, inSight } = scrolled();
    const [top, next] = inSight.map((one) => one.dataset.key!);
    const place = placed(row(next!));
    turned = [top!];
    list.rerender(board(change));
    expect(row(next!)).toBe(inSight[1]);
    expect(placed(row(next!))).toBe(place);
    list.unmount();
    const other = scrolled();
    const scroll = frame().scrollTop;
    turned = other.inSight.map((one) => one.dataset.key!);
    other.list.rerender(board(change));
    expect(frame().scrollTop).toBe(scroll);
  });

  // two cards above the view, and the topmost one in view
  it.each(['c0-0', 'c1-1', 'c7-1'])('holds the cards in view when %s alone changes its column', (card) => {
    const { list, inSight } = scrolled();
    const stays = inSight.find((one) => one.dataset.key !== card)!;
    const place = placed(stays);
    turned = [card];
    // the same cards in the same order
    list.rerender(board(cards));
    expect(row(stays.dataset.key!)).toBe(stays);
    expect(placed(stays)).toBe(place);
  });

  it.each([0, 1])('holds the topmost card in view when cards come in above it in column %i', (column) => {
    const { list, inSight } = scrolled();
    const top = inSight[0]!.dataset.key!;
    expect(top).toBe('c7-1');
    const place = placed(row(top));
    const live = Array.from({ length: 2 }, (_, at): Item => ({ id: `n${at}-${column}`, rank: 0 }));
    list.rerender(board([...cards.slice(0, 2), ...live, ...cards.slice(2)]));
    expect(placed(row(top))).toBe(place);
    for (const one of inSight) expect(row(one.dataset.key!)).toBeDefined();
  });
});

describe('the focus that waits at the end', () => {
  /** The reader scrolls the page away from the end below the list, until the returned function is called. */
  const goAway = () => {
    let away = true;
    const place = vi.mocked(Element.prototype.getBoundingClientRect).getMockImplementation()!;
    vi.mocked(Element.prototype.getBoundingClientRect).mockImplementation(function (this: Element) {
      return away && (this as HTMLElement).dataset.listEnd !== undefined ? box(9000, 1) : place.call(this);
    });
    return () => {
      away = false;
    };
  };
  /** A list at whose end the focus waits for the page it asked for. */
  const waiting = async (order: Order = 'hub') => {
    const list = world(order);
    await settle();
    await toEnd(list.keys());
    act(() => list.stop().focus());
    expect(list.loadMore).toHaveBeenCalledTimes(1);
    return list;
  };

  it('moves no reader who went away from the end, and goes on when they are back', async () => {
    const list = await waiting();
    list.show({ loading: true });
    const back = goAway();
    await holds(() => {
      list.bring('page', list.keys().at(-1)!, 3, false);
      list.show({ loading: false });
    });
    // the browser window gives the end its focus back
    act(() => void fireEvent.focusIn(list.stop()));
    expect(list.stop()).toHaveFocus();
    expect(list.loadMore).toHaveBeenCalledTimes(1);
    // the reader scrolls the page back; the list hears nothing of it but from the stop itself
    back();
    await settle();
    expect(document.activeElement).toHaveTextContent('page0');
  });

  it('asks again when the row it was to go to is gone', async () => {
    const list = await waiting();
    list.show({ loading: true });
    const back = goAway();
    list.bring('page', list.keys().at(-1)!, 3, false);
    list.show({ loading: false });
    list.change((items) => items.filter((item) => !item.id.startsWith('page')));
    list.show();
    back();
    await settle();
    expect(list.stop()).toHaveFocus();
    expect(list.loadMore).toHaveBeenCalledTimes(2);
  });

  it('goes to a page that lies entirely before the rows known, in an order of the browser', async () => {
    const list = await waiting('ascending');
    list.show({ loading: true });
    const known = list.keys();
    list.change((items) => [...items, ...Array.from({ length: 3 }, (_, at) => ({ id: `page${at}`, rank: -300 + at }))]);
    list.show({ loading: false });
    expect(list.keys()).toEqual(['page0', 'page1', 'page2', ...known]);
    expect(document.activeElement).toHaveTextContent('page0');
  });

  it('takes a live row in a lower group, or between two known rows, for no answer', async () => {
    for (const order of ['grouped', 'hub'] as const) {
      const list = await waiting(order);
      list.show({ loading: true });
      const known = list.keys();
      if (order === 'grouped') list.change((items) => [{ id: 'live', rank: 203 }, ...items]);
      else list.bring('live', known[5]!, 1, true);
      list.show({ loading: false });
      expect(list.keys().findIndex((id) => id.startsWith('live'))).toBeGreaterThan(5);
      expect(list.stop()).toHaveFocus();
      // the page that was asked for brought no row: the next one is asked for, and that one answers
      expect(list.loadMore).toHaveBeenCalledTimes(2);
      list.show({ loading: true });
      list.bring('page', known.at(-1)!, 3, false);
      list.show({ loading: false });
      expect(document.activeElement).toHaveTextContent('page0');
      cleanup();
    }
  });

  it('takes no known task that comes into a further group for the answer, and goes to the task of the page', () => {
    interface Entry {
      readonly group: string;
      readonly task: string;
    }
    const entries = (...names: readonly string[]) =>
      names.map((name): Entry => ({ group: name.split('|')[0]!, task: name.split('|')[1]! }));
    const loadMore = vi.fn();
    const list = (shown: readonly Entry[], sent: readonly string[], loading = false) => (
      <I18nProvider value={createI18n('en')}>
        <WindowedList<Entry>
          listId="tasks.overview"
          items={shown}
          sent={sent}
          idOf={({ task }) => task}
          loaded={sent.length}
          getKey={({ group, task }) => `${group}|${task}`}
          newest="start"
          page={PAGE}
          maxRows={MOST}
          testId="list"
          hasMore
          loading={loading}
          failed={false}
          onLoadMore={loadMore}
          renderWindow={(window) => (
            <div data-frame="">{window.map(({ group, task }) => button({ id: `${group}|${task}`, rank: 0 }))}</div>
          )}
        />
      </I18nProvider>
    );
    // the group of Z is collapsed: the list knows the task and shows no row of it
    const view = render(list(entries('A|X', 'C|Y'), ['Y', 'X', 'Z']));
    const stop = () => screen.getByTestId('list.older');
    act(() => stop().focus());
    expect(loadMore).toHaveBeenCalledTimes(1);
    view.rerender(list(entries('A|X', 'C|Y'), ['Y', 'X', 'Z'], true));
    // X comes into group B, and Z out of its collapsed one; the page brings nothing to show
    view.rerender(list(entries('A|X', 'B|X', 'B|Z', 'C|Y'), ['Y', 'X', 'Z']));
    expect(stop()).toHaveFocus();
    expect(loadMore).toHaveBeenCalledTimes(2);
    view.rerender(list(entries('A|X', 'B|X', 'B|Z', 'C|Y'), ['Y', 'X', 'Z'], true));
    // X comes into one more group while the page brings P
    view.rerender(list(entries('A|X', 'B|X', 'B|Z', 'B2|X', 'C|Y', 'D|P'), ['Y', 'X', 'Z', 'P']));
    expect(document.activeElement).toHaveTextContent('D|P');
    cleanup();
    // the group of Z opens in the same update as the page brings P: a task of a collapsed group is a known one, too
    const opens = render(list(entries('A|X', 'C|Y'), ['Y', 'X', 'Z']));
    act(() => stop().focus());
    opens.rerender(list(entries('A|X', 'C|Y'), ['Y', 'X', 'Z'], true));
    opens.rerender(list(entries('A|X', 'B|Z', 'C|Y', 'D|P'), ['Y', 'X', 'Z', 'P']));
    expect(document.activeElement).toHaveTextContent('D|P');
  });

  it('scrolls no reader who is away when the end goes', async () => {
    const list = await waiting();
    list.show({ loading: true });
    goAway();
    const focus = vi.spyOn(HTMLElement.prototype, 'focus');
    list.show({ loading: false, hasMore: false });
    expect(document.activeElement).toHaveTextContent(list.keys().at(-1)!);
    for (const [options] of focus.mock.calls) expect(options).toEqual({ preventScroll: true });
    expect(focus).toHaveBeenCalled();
  });

  it('takes a live row for no answer, neither before the caller reads nor when the read brought nothing else', async () => {
    const list = await waiting('ascending');
    list.bring('live', list.keys()[3]!, 1, true);
    list.show();
    expect(list.loadMore).toHaveBeenCalledTimes(1);
    list.show({ loading: true });
    list.bring('more', list.keys()[3]!, 1, true);
    list.show({ loading: false });
    expect(list.stop()).toHaveFocus();
    expect(list.loadMore).toHaveBeenCalledTimes(2);
  });

  it('goes to the page of a read it did not ask for', async () => {
    const list = world('ascending');
    await settle();
    list.show({ loading: true });
    await toEnd(list.keys());
    act(() => list.stop().focus());
    list.bring('page', list.keys()[20]!, 3, false);
    list.show({ loading: false });
    expect(document.activeElement).toHaveTextContent('page0');
    expect(list.loadMore).not.toHaveBeenCalled();
  });

  it('takes the page of another read, and asks for the next one when that brought no row', async () => {
    const list = world('ascending');
    await settle();
    list.show({ loading: true });
    await toEnd(list.keys());
    act(() => list.stop().focus());
    expect(list.loadMore).not.toHaveBeenCalled();
    list.show({ loading: false });
    expect(list.loadMore).toHaveBeenCalledTimes(1);
    list.show({ loading: true });
    list.bring('page', list.keys()[20]!, 3, false);
    list.show({ loading: false });
    expect(document.activeElement).toHaveTextContent('page0');
  });

  it('goes to the last row when the last page brought none', async () => {
    const list = world('hub');
    await settle();
    await toEnd(list.keys());
    list.show({ loading: true });
    act(() => list.stop().focus());
    list.show({ loading: false, hasMore: false });
    expect(document.activeElement).toHaveTextContent(list.keys().at(-1)!);
  });
});

describe('any sequence of changes', () => {
  /** A generator of its own, so that a failure is the same one again. */
  const random = (seed: number) => () => {
    seed = (seed * 1103515245 + 12345) % 2147483648;
    return seed / 2147483648;
  };
  it.each(ORDERS.flatMap((order) => [1, 2, 3, 4, 5].map((seed) => ({ order, seed }))))(
    'holds the row, the rows near it and the bound, $order, seed $seed',
    async ({ order, seed }) => {
      vi.useFakeTimers();
      onTestFinished(() => void vi.useRealTimers());
      const next = random(seed);
      const pick = (count: number) => Math.floor(next() * count);
      const list = world(order);
      await settle();
      let reads = 0;
      for (let step = 0; step < 60; step += 1) {
        scrollTo(frame().scrollTop + (pick(21) - 8) * ROW + pick(ROW));
        await settle();
        const seenTop = inView()[0]!;
        const near = within(VIEW);
        const atTop = frame().scrollTop === 0;
        const all = list.keys();
        const gone = new Set<string>();
        const some = all[pick(all.length)]!;
        const kind = pick(4);
        if (kind === 0) list.bring(`live${step}-`, some, 1 + pick(4), true);
        if (kind === 1) {
          gone.add(some);
          list.change((items) => items.filter((item) => item.id !== some));
        }
        if (kind === 2) {
          gone.add(some);
          const first = list.keys()[0]!;
          list.change((items) => [
            { id: some, rank: items.find((item) => item.id === first)!.rank + (order === 'descending' ? 3 : -3) },
            ...items.filter((item) => item.id !== some),
          ]);
        }
        const asked = list.loadMore.mock.calls.length > reads;
        if (kind === 3) list.bring(`page${step}-`, order === 'hub' ? all.at(-1)! : some, 1 + pick(PAGE), false);
        if (asked) reads = list.loadMore.mock.calls.length;
        const places = new Map(near.map((id) => [id, placeOf(id)]));
        const row = near.slice(near.indexOf(seenTop)).find((id) => !gone.has(id))!;
        list.show({ loading: false });
        const shown = rows().map((one) => one.dataset.key!);
        if (atTop) expect(frame().scrollTop).toBe(0);
        else {
          expect(shown, `step ${step}`).toEqual(expect.arrayContaining(near.filter((id) => !gone.has(id))));
          // at the edge of the frame there may be nothing left to scroll
          if (frame().scrollTop > 0 && frame().scrollTop < deepest())
            expect(placeOf(row), `step ${step}`).toBe(places.get(row));
        }
        const keys = list.keys();
        const from = keys.indexOf(shown[0]!);
        expect(shown, `step ${step}`).toEqual(keys.slice(from, from + shown.length));
        await act(async () => vi.advanceTimersByTime(PAUSE_MS));
        await settle();
      }
    },
  );
});
