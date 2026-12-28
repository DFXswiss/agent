// Scrolling in the tests of the windowed lists: jsdom lays nothing out and has no `IntersectionObserver`, so a file
// that imports this module gets one that reports an end of a list (`src/ui/lists/ends.ts`) only when the test says the
// reader came near it. Heavy row content (`src/ui/lists/near.tsx`) counts as near at once, as without an observer.
import { act, fireEvent, screen, within } from '@testing-library/react';
import { createRoot } from 'react-dom/client';
import { NEAR_MARGIN } from '../../src/ui/lists/near';

const live = new Set<ReachObserver>();

class ReachObserver implements IntersectionObserver {
  readonly root = null;
  readonly rootMargin: string;
  readonly scrollMargin = '';
  readonly thresholds = [0];
  readonly targets = new Set<Element>();

  constructor(
    private readonly callback: IntersectionObserverCallback,
    options: IntersectionObserverInit = {},
  ) {
    this.rootMargin = options.rootMargin ?? '';
    live.add(this);
  }

  report(target: Element, isIntersecting = true): void {
    this.callback([{ target, isIntersecting } as unknown as IntersectionObserverEntry], this);
  }

  observe(target: Element): void {
    this.targets.add(target);
    if (this.rootMargin === NEAR_MARGIN) this.report(target);
  }

  unobserve(target: Element): void {
    this.targets.delete(target);
  }

  disconnect(): void {
    live.delete(this);
  }

  takeRecords(): IntersectionObserverEntry[] {
    return [];
  }
}

globalThis.IntersectionObserver = ReachObserver;

/** Whether an observer watches `mark` now. */
export const watched = (mark: Element): boolean => [...live].some((observer) => observer.targets.has(mark));

/** A root of its own that shows nothing (`runEffects`). */
const aside = createRoot(document.createElement('div'));

/**
 * Runs the effects of every change that is on screen. A list watches its ends in an effect, and React runs the effects
 * of an answer of the hub some time after its rows are there: a test that saw the rows (`waitFor`) may come before
 * them, when nothing watches the end yet or only the observer of the rows before, which has done its step. A browser's
 * observer reports an end that is near as soon as it watches it; this one reports only once, so it must not be asked
 * too early. React runs all waiting effects before it renders again, whichever root that is. Inside an `act` of the test
 * nothing runs before that one ends, so a test scrolls outside of it.
 */
const runEffects = (): void => act(() => aside.render(null));

/** The reader comes near `mark` (or leaves it): every observer that watches it reports that once. */
export function reach(mark: Element, isIntersecting = true): void {
  runEffects();
  if (!watched(mark)) throw new Error('nothing watches this element');
  act(() => {
    for (const observer of [...live]) if (observer.targets.has(mark)) observer.report(mark, isIntersecting);
  });
}

/** One step at an end of a list: the reader scrolls there, or presses the control that a list of the form `byHand` has
 *  there (`src/ui/lists/WindowedList.tsx`). */
const step = (end: HTMLElement): void => {
  if (end instanceof HTMLButtonElement) fireEvent.click(end);
  else reach(end);
};

/** One step at the older end of the list `testId`, or "Try again" where the last read failed. `inside` narrows the
 *  search to an element. */
export function readOn(testId: string, inside: HTMLElement = document.body): void {
  runEffects();
  const retry = within(inside).queryByTestId(`${testId}.retry`);
  if (retry !== null) fireEvent.click(retry);
  else step(within(inside).getByTestId(`${testId}.older`));
}

/** One step at the newer end of the list `testId`. */
export function readBack(testId: string): void {
  runEffects();
  step(screen.getByTestId(`${testId}.newer`));
}

/** The reader scrolls to the last entry the list `testId` holds; the next step there reads a page of the hub. */
export function toEnd(testId: string, inside: HTMLElement = document.body): void {
  runEffects();
  const list = within(inside).getByTestId(testId);
  const atEnd = () => list.querySelector(`[aria-posinset="${list.dataset.total}"]`) !== null;
  for (let step = 0; !atEnd(); step += 1) {
    if (step === 60) throw new Error(`${testId} does not reach its end`);
    readOn(testId, inside);
  }
}
