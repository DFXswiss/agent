// U-WEB-lists-ends (ADR-086 section 1): when the reader is near an end of a windowed list - what is watched (the end of
// the list, or the row at the edge of a box that scrolls inside the list), in which box, and which rows count as near.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  endMark,
  Eye,
  NEAR_END_MARGIN,
  nearView,
  rowHeldOn,
  scrollParent,
  watchEdges,
  watchEnds,
  watchReturn,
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
  it('reads the rows in view and near, and whether the reader is at the newest end', () => {
    const { get, row, list } = build('inner');
    get('inner').getBoundingClientRect = box(200, 100);
    for (const [key, top] of Object.entries({ a: 60, b: 150, c: 210 })) row(key).getBoundingClientRect = box(top, 60);
    const eye = new Eye();
    expect(eye.reading('start')).toEqual({ inView: [], near: [], atNewest: false });
    eye.look(list);
    expect(eye.reading('start')).toEqual({ inView: ['b', 'c'], near: ['a', 'b', 'c'], atNewest: false });
    expect(eye.reading('end').atNewest).toBe(true);
    row('c').getBoundingClientRect = box(250, 60);
    expect(eye.reading('end').atNewest).toBe(false);
    row('a').getBoundingClientRect = box(200, 60);
    expect(eye.reading('start').atNewest).toBe(true);
    list.innerHTML = '';
    expect(eye.reading('end')).toEqual({ inView: [], near: [], atNewest: false });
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
