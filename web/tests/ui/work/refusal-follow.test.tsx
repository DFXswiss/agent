// The refusal of a move follows the changes of the page's size while it settles (`Refusal` of DragDrop.tsx): which
// element it observes, where there is no ResizeObserver, and when it stops following.
import { act, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../../src/core/i18n';
import { type DragState, IDLE } from '../../../src/core/work/dnd';
import { CONTENT_ID } from '../../../src/ui/a11y/SkipLink';
import { I18nProvider } from '../../../src/ui/i18n';
import { type DragDrop, Refusal, SETTLE_MS } from '../../../src/ui/work/DragDrop';

interface Observed {
  readonly callback: ResizeObserverCallback;
  target: Element | null;
  on: boolean;
}

/**
 * The person's own scrolling, in the order the refusal listens for it: the wheel, a touch, the keyboard, and a press
 * of any pointer button (dragging a scrollbar, the middle button's autoscroll).
 */
const PERSON_KINDS: readonly string[] = ['wheel', 'touchmove', 'keydown', 'pointerdown'];

const REFUSED: DragState = {
  phase: 'refused',
  item: 'task-a',
  from: 'todo',
  to: 'completed',
  reason: 'transition',
  conditions: [],
};

/** The parts of a `DragDrop` the refusal reads. */
function dragOf(state: DragState): DragDrop {
  return { state, refusedWords: () => 'Refused.', dismiss: () => undefined } as unknown as DragDrop;
}

function show(state: DragState = REFUSED) {
  return render(
    <I18nProvider value={createI18n('en')}>
      <Refusal drag={dragOf(state)} />
    </I18nProvider>,
  );
}

describe('a refusal that follows the page while it settles', () => {
  let observers: Observed[];
  let scrolled: Element[];
  let before: typeof ResizeObserver | undefined;
  let original: PropertyDescriptor | undefined;

  beforeEach(() => {
    observers = [];
    scrolled = [];
    before = globalThis.ResizeObserver;
    original = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'scrollIntoView');
    HTMLElement.prototype.scrollIntoView = function (this: HTMLElement) {
      scrolled.push(this);
    };
    // jsdom has no layout: the observer of the page's size is driven by hand
    globalThis.ResizeObserver = class {
      private readonly entry: Observed;
      constructor(callback: ResizeObserverCallback) {
        this.entry = { callback, target: null, on: true };
        observers.push(this.entry);
      }
      observe(target: Element) {
        this.entry.target = target;
      }
      unobserve() {}
      disconnect() {
        this.entry.on = false;
      }
    } as unknown as typeof ResizeObserver;
  });

  afterEach(() => {
    vi.useRealTimers();
    document.getElementById(CONTENT_ID)?.remove();
    globalThis.ResizeObserver = before as typeof ResizeObserver;
    if (original === undefined) delete (HTMLElement.prototype as Partial<HTMLElement>).scrollIntoView;
    else Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', original);
  });

  it("observes the shell's content column where there is one, and brings the refusal into view on its changes", () => {
    const content = document.createElement('main');
    content.id = CONTENT_ID;
    document.body.append(content);
    show();
    const refused = screen.getByTestId('work.dnd.refused');
    expect(scrolled).toEqual([refused]);
    expect(observers).toHaveLength(1);
    expect(observers[0]!.target).toBe(content);
    act(() => observers[0]!.callback([], {} as ResizeObserver));
    expect(scrolled).toEqual([refused, refused]);
  });

  it('observes the body where the shell has no content column', () => {
    show();
    expect(observers[0]!.target).toBe(document.body);
  });

  it('only brings the refusal into view once where the browser has no ResizeObserver', () => {
    delete (globalThis as { ResizeObserver?: unknown }).ResizeObserver;
    const added = vi.spyOn(window, 'addEventListener');
    show();
    expect(scrolled).toEqual([screen.getByTestId('work.dnd.refused')]);
    expect(observers).toHaveLength(0);
    // no following, so nothing listens for the person's scrolling
    expect(added.mock.calls.filter(([kind]) => PERSON_KINDS.includes(kind))).toEqual([]);
    added.mockRestore();
  });

  it('stops following after SETTLE_MS', () => {
    vi.useFakeTimers();
    show();
    expect(observers[0]!.on).toBe(true);
    act(() => vi.advanceTimersByTime(SETTLE_MS - 1));
    expect(observers[0]!.on).toBe(true);
    act(() => vi.advanceTimersByTime(1));
    expect(observers[0]!.on).toBe(false);
    // and no longer listens for the person's scrolling: a later key changes nothing
    window.dispatchEvent(new Event('keydown'));
    expect(observers[0]!.on).toBe(false);
  });

  it('stops following when the person scrolls the wheel, uses the keyboard, touches or presses a pointer button (a scrollbar, the middle button), and when the refusal goes', () => {
    for (const kind of PERSON_KINDS) {
      const { unmount } = show();
      const entry = observers.at(-1)!;
      window.dispatchEvent(new Event(kind));
      expect(entry.on).toBe(false);
      unmount();
    }
    const { unmount } = show();
    const entry = observers.at(-1)!;
    unmount();
    expect(entry.on).toBe(false);
  });

  it("removes its listeners of the person's scrolling, after SETTLE_MS and when the refusal goes", () => {
    const kinds = [...PERSON_KINDS];
    const added = vi.spyOn(window, 'addEventListener');
    const removed = vi.spyOn(window, 'removeEventListener');
    const listened = () => added.mock.calls.filter(([kind]) => kinds.includes(kind));
    const ended = () => removed.mock.calls.filter(([kind]) => kinds.includes(kind));
    try {
      vi.useFakeTimers();
      const settling = show();
      expect(listened().map(([kind, , capture]) => [kind, capture])).toEqual(kinds.map((kind) => [kind, true]));
      expect(ended()).toEqual([]);
      act(() => vi.advanceTimersByTime(SETTLE_MS));
      // the same listener of each kind, with the capture it was added with
      expect(ended()).toEqual(listened());
      settling.unmount();
      added.mockClear();
      removed.mockClear();
      const going = show();
      expect(listened()).toHaveLength(kinds.length);
      expect(ended()).toEqual([]);
      going.unmount();
      expect(ended()).toEqual(listened());
    } finally {
      added.mockRestore();
      removed.mockRestore();
    }
  });

  it('neither scrolls nor observes while no move is refused', () => {
    show(IDLE);
    expect(screen.queryByTestId('work.dnd.refused')).toBeNull();
    expect(scrolled).toEqual([]);
    expect(observers).toEqual([]);
  });
});
