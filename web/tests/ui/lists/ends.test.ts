// U-WEB-lists-ends (ADR-086 section 1): when the reader is near an end of a windowed list - what is watched (the end of
// the list, or the row at the edge of a box that scrolls inside the list), in which box, and which rows count as near.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  endMark,
  Eye,
  NEAR_END_MARGIN,
  nearView,
  rowBelowInserted,
  rowHeldOn,
  scrollParent,
  watchEdges,
  watchEnds,
  watchReturn,
  watchStop,
} from '../../../src/ui/lists/ends';

const box = (top: number, height: number) => () => ({ top, bottom: top + height, height }) as DOMRect;

/** A box that scrolls, with three rows in it, and the end of the list below it. */
function build(place: 'inner' | 'outer' | 'page') {
  document.body.innerHTML =
    '<div id="outer"><div id="list"><div id="inner"><p data-key="a"></p><p data-key="b"></p><p data-key="c"></p>' +
    '</div></div><div id="end"></div></div>';
  const get = (id: string) => document.getElementById(id)!;
  if (place !== 'page') {
    get(place).style.overflowY = place === 'inner' ? 'auto' : 'scroll';
    Object.defineProperty(get(place), 'scrollHeight', { value: 500 });
    Object.defineProperty(get(place), 'clientHeight', { value: 100 });
  }
  const row = (key: string) => document.querySelector<HTMLElement>(`[data-key="${key}"]`)!;
  return { get, row, list: get('list'), end: get('end') };
}

afterEach(() => {
  document.body.innerHTML = '';
});

describe('scrollParent', () => {
  it('is the nearest ancestor that scrolls, else the page', () => {
    expect(scrollParent(build('page').row('a'))).toBe(window);
    const inner = build('inner');
    expect(scrollParent(inner.row('a'))).toBe(inner.get('inner'));
    const outer = build('outer');
    expect(scrollParent(outer.row('a'))).toBe(outer.get('outer'));
    // a box that could scroll and has nothing to scroll is none
    outer.get('inner').style.overflowY = 'auto';
    expect(scrollParent(outer.row('a'))).toBe(outer.get('outer'));
  });
});

describe('endMark', () => {
  it('is the end of the list where the page or a box around the list scrolls', () => {
    for (const place of ['page', 'outer'] as const) {
      const { list, end } = build(place);
      expect(endMark(list, end, true)).toBe(end);
      expect(endMark(list, end, false)).toBe(end);
    }
  });

  it('is the row at the edge where the rows scroll in a box of the list', () => {
    const { list, end, row } = build('inner');
    expect(endMark(list, end, true)).toBe(row('a'));
    expect(endMark(list, end, false)).toBe(row('c'));
  });

  it('is the end of the list without a list or without rows', () => {
    const { list, end } = build('inner');
    expect(endMark(null, end, true)).toBe(end);
    list.innerHTML = '';
    expect(endMark(list, end, false)).toBe(end);
  });
});

describe('rowHeldOn', () => {
  const row = (key: string, index: number) => ({ key, index, offset: index * 40, loadedAbove: index });
  const view = { rows: [row('a', 0), row('b', 1), row('c', 2)], loaded: ['a', 'b', 'c'] };
  const among = (keys: readonly string[]) => (key: string) => (keys.includes(key) ? keys.indexOf(key) : undefined);

  it('is the held row, or the next one that stays when it goes', () => {
    expect(rowHeldOn(view, 'b', among(['a', 'b', 'c']))).toBe(view.rows[1]);
    expect(rowHeldOn(view, 'b', among(['a', 'c']))).toBe(view.rows[2]);
  });

  it('is none when neither the held row nor one below it stays', () => {
    expect(rowHeldOn(view, 'b', among(['a']))).toBeUndefined();
    expect(rowHeldOn(view, 'b', among([]))).toBeUndefined();
  });
});

describe('rowBelowInserted', () => {
  it('is the first row below the place where older rows came in', () => {
    const row = (key: string, index: number, loadedAbove: number) => ({ key, index, offset: index * 40, loadedAbove });
    // a header above the loaded rows stands whatever page is loaded
    const view = { rows: [row('head', 0, 0), row('b', 1, 0), row('c', 2, 1)], loaded: ['b', 'c'] };
    const now = (places: Readonly<Record<string, number>>) => (key: string) => places[key];
    expect(rowBelowInserted(view, now({ head: 0, b: 3, c: 4 }))).toBe(view.rows[1]);
    expect(rowBelowInserted(view, now({ head: 0, b: 1, c: 2 }))).toBeUndefined();
  });
});

describe('watchEdges', () => {
  /** The observer reports in a microtask. */
  const settled = () => Promise.resolve();

  it('says once that another row stands at an edge, and nothing for a change between them', async () => {
    const { get, row, list } = build('inner');
    const onChange = vi.fn();
    watchEdges(list, onChange);
    row('b').remove();
    row('a').append('text');
    await settled();
    expect(onChange).not.toHaveBeenCalled();
    get('inner').append(row('a'));
    await settled();
    expect(onChange).toHaveBeenCalledTimes(1);
    row('a').remove();
    await settled();
    expect(onChange).toHaveBeenCalledTimes(1);
  });

  it('says nothing after it was ended', async () => {
    const { row, list } = build('inner');
    const onChange = vi.fn();
    watchEdges(list, onChange)();
    row('a').remove();
    await settled();
    expect(onChange).not.toHaveBeenCalled();
  });
});

describe('nearView', () => {
  it('counts a row in the page or within one height of it', () => {
    const { row } = build('page');
    const at = (top: number, height = 40) => {
      row('a').getBoundingClientRect = box(top, height);
      return nearView(row('a'));
    };
    const high = window.innerHeight;
    expect(at(10)).toBe(true);
    expect(at(-high - 30)).toBe(true);
    expect(at(-high - 50)).toBe(false);
    expect(at(2 * high - 10)).toBe(true);
    expect(at(2 * high + 10)).toBe(false);
    // a row without a height (not laid out) is nowhere
    expect(at(10, 0)).toBe(false);
  });

  it('measures by the box the row scrolls in', () => {
    const { get, row } = build('inner');
    get('inner').getBoundingClientRect = box(200, 100);
    row('a').getBoundingClientRect = box(380, 40);
    expect(nearView(row('a'))).toBe(true);
    row('a').getBoundingClientRect = box(420, 40);
    expect(nearView(row('a'))).toBe(false);
  });
});

describe('Eye', () => {
  /** Rows of 60 px at the given places in a frame whose visible part goes from 200 to 300. */
  const seen = (places: Readonly<Record<string, number>>) => {
    const built = build('inner');
    built.get('inner').getBoundingClientRect = box(200, 100);
    const place = (next: Readonly<Record<string, number>>) => {
      for (const [key, top] of Object.entries(next)) built.row(key).getBoundingClientRect = box(top, 60);
    };
    place(places);
    const eye = new Eye();
    eye.look(built.list);
    const anchor = (...stays: string[]) => eye.anchor(new Set(stays), (key) => stays.indexOf(key))?.key;
    return { ...built, eye, place, anchor };
  };

  it('reads the rows near the reader, and whether they are at the newest end', () => {
    const { eye, place, row, list } = seen({ a: 60, b: 150, c: 210 });
    expect(eye.reading('start')).toMatchObject({ near: ['a', 'b', 'c'], atNewest: false });
    expect(eye.reading('end').atNewest).toBe(true);
    place({ c: 250 });
    expect(eye.reading('end').atNewest).toBe(false);
    place({ a: 200, b: 260 });
    expect(eye.reading('start').atNewest).toBe(true);
    row('a').dataset.standing = 'true';
    expect(eye.reading('end').near).toEqual(['b', 'c']);
    list.innerHTML = '';
    const none = eye.reading('end');
    expect(none).toMatchObject({ near: [], atNewest: false });
    expect(none.anchor(new Set(['a']), new Map())).toBeUndefined();
    expect(new Eye().rows()).toEqual([]);
  });

  it('keeps the place by the row that is held, while it or one below it stays', () => {
    const { eye, row } = seen({ a: 60, b: 210, c: 240 });
    eye.hold({ row: row('c'), moved: () => 0, place: () => undefined });
    const { anchor } = eye.reading('start');
    const all = new Map(['a', 'b', 'c'].map((key, index) => [key, index] as const));
    expect(anchor(new Set(all.keys()), all)).toBe('c');
    eye.hold(null);
    expect(eye.reading('start').anchor(new Set(all.keys()), all)).toBe('b');
  });

  it('takes the topmost row in view by its place on the screen, not by its place in the document', () => {
    // two columns: the second one holds the topmost card
    const { anchor, place } = seen({ a: 90, b: 230, c: 170 });
    expect(anchor('a', 'b', 'c')).toBe('c');
    // it goes: the next one below, else the nearest one above
    expect(anchor('a', 'b')).toBe('b');
    expect(anchor('a')).toBe('a');
    expect(anchor()).toBeUndefined();
    place({ b: 120 });
    expect(anchor('a', 'b')).toBe('b');
  });

  it('never takes a row that stands whatever page is loaded, and none while only such a row is in view', () => {
    const { anchor, place, row } = seen({ a: 200, b: 260, c: 320 });
    row('a').dataset.standing = 'true';
    expect(anchor('a', 'b', 'c')).toBe('b');
    expect(anchor('a', 'c')).toBe('c');
    expect(anchor('a')).toBeUndefined();
    place({ b: 300, c: 360 });
    expect(anchor('a', 'b', 'c')).toBeUndefined();
  });

  it('counts no key inside a row, and no row that draws nothing', () => {
    const { anchor, row, eye } = seen({ a: 200, b: 260, c: 320 });
    row('a').innerHTML = '<a data-key="link"></a>';
    expect(eye.rows()).toHaveLength(3);
    expect(anchor('link', 'b')).toBe('b');
    row('a').getBoundingClientRect = box(200, 0);
    expect(anchor('a', 'b')).toBe('b');
  });
});

describe('watchStop', () => {
  it('says that the stop is back only when it is near the view, and nothing without an observer', () => {
    let report: ((entries: { isIntersecting: boolean }[]) => void) | undefined;
    const disconnect = vi.fn();
    vi.stubGlobal(
      'IntersectionObserver',
      class {
        readonly observe = vi.fn();
        readonly disconnect = disconnect;
        constructor(callback: typeof report) {
          report = callback;
        }
      },
    );
    const { end, get } = build('outer');
    get('outer').getBoundingClientRect = box(0, 100);
    const onBack = vi.fn();
    const leave = watchStop(end, onBack);
    end.getBoundingClientRect = box(500, 10);
    report!([{ isIntersecting: true }]);
    end.getBoundingClientRect = box(50, 10);
    report!([{ isIntersecting: false }]);
    expect(onBack).not.toHaveBeenCalled();
    report!([{ isIntersecting: true }]);
    expect(onBack).toHaveBeenCalledTimes(1);
    leave();
    expect(disconnect).toHaveBeenCalledTimes(1);
    vi.stubGlobal('IntersectionObserver', undefined);
    expect(watchStop(end, onBack)()).toBeUndefined();
    vi.unstubAllGlobals();
  });
});

describe('watchEnds', () => {
  interface Made {
    readonly options: IntersectionObserverInit;
    readonly targets: Element[];
    readonly report: (...near: boolean[]) => void;
    readonly disconnect: ReturnType<typeof vi.fn>;
  }
  let made: Made[] = [];

  beforeEach(() => {
    made = [];
    vi.stubGlobal(
      'IntersectionObserver',
      class {
        readonly targets: Element[] = [];
        readonly disconnect = vi.fn();
        constructor(callback: (entries: { isIntersecting: boolean }[]) => void, options: IntersectionObserverInit) {
          const report = (...near: boolean[]) => callback(near.map((isIntersecting) => ({ isIntersecting })));
          made.push({ options, targets: this.targets, report, disconnect: this.disconnect });
        }
        observe(target: Element) {
          this.targets.push(target);
        }
      },
    );
  });
  afterEach(() => vi.unstubAllGlobals());

  it('watches each mark in the box that scrolls it and says which end is near', () => {
    const { get, row, end } = build('inner');
    const onNear = vi.fn(() => false);
    const stop = watchEnds(
      new Map([
        ['newer', row('a')],
        ['older', end],
      ]),
      onNear,
    );
    expect(made.map(({ options }) => options)).toEqual([
      { root: get('inner'), rootMargin: NEAR_END_MARGIN },
      { root: null, rootMargin: NEAR_END_MARGIN },
    ]);
    expect(made.map(({ targets }) => targets)).toEqual([[row('a')], [end]]);
    made[0]!.report(false);
    expect(onNear).not.toHaveBeenCalled();
    made[0]!.report(false, true);
    made[1]!.report(true);
    expect(onNear.mock.calls).toEqual([['newer'], ['older']]);
    stop();
    for (const { disconnect } of made) expect(disconnect).toHaveBeenCalledTimes(1);
  });

  it('reports nothing more once a report led to something', () => {
    const { end } = build('page');
    const onNear = vi.fn(() => true);
    watchEnds(new Map([['older', end]]), onNear);
    made[0]!.report(true);
    made[0]!.report(true);
    expect(onNear).toHaveBeenCalledTimes(1);
  });

  it('watches nothing in a browser without the observer', () => {
    vi.stubGlobal('IntersectionObserver', undefined);
    const onNear = vi.fn(() => true);
    expect(watchEnds(new Map([['older', build('page').end]]), onNear)()).toBeUndefined();
    expect(made).toEqual([]);
    expect(onNear).not.toHaveBeenCalled();
  });

  it('reports the return to the end at the top until one led to something, and forgets then that it was left', () => {
    const { end } = build('page');
    const below = { current: false };
    const onReturn = vi.fn(() => false);
    watchReturn(end, null, below, onReturn);
    // past the end and back: nothing to do there yet, so the next return is reported again
    made[0]!.report(false);
    made[0]!.report(true);
    expect(onReturn).toHaveBeenCalledTimes(1);
    expect(below.current).toBe(true);
    onReturn.mockReturnValue(true);
    made[0]!.report(true);
    expect(onReturn).toHaveBeenCalledTimes(2);
    expect(below.current).toBe(false);
    made[0]!.report(true);
    expect(onReturn).toHaveBeenCalledTimes(2);
  });
});
