// Scrolling in jsdom, which has no `IntersectionObserver`: the ends a list observes (`ui/lists/useEndReached.ts`) and
// `near`, which brings one of them near the viewport or away from it.
import { act } from '@testing-library/react';
import { vi } from 'vitest';

interface Observed {
  readonly target: HTMLElement;
  readonly callback: IntersectionObserverCallback;
}

export interface ScrollEnds {
  /** Brings the observed element with the test id near the viewport (`inView` false: away); false when none is observed. */
  readonly near: (testId: string, inView?: boolean) => boolean;
}

/** Replaces `IntersectionObserver` until `vi.unstubAllGlobals()`. */
export function scrollEnds(): ScrollEnds {
  const live = new Map<object, Observed>();
  vi.stubGlobal(
    'IntersectionObserver',
    class {
      constructor(private readonly callback: IntersectionObserverCallback) {}
      observe(target: HTMLElement) {
        live.set(this, { target, callback: this.callback });
      }
      unobserve() {
        live.delete(this);
      }
      disconnect() {
        live.delete(this);
      }
    },
  );
  return {
    near: (testId, inView = true) => {
      const found = [...live.values()].filter((entry) => entry.target.dataset.testid === testId);
      act(() => {
        for (const { target, callback } of found) {
          const entry = { target, isIntersecting: inView } as unknown as IntersectionObserverEntry;
          callback([entry], {} as IntersectionObserver);
        }
      });
      return found.length > 0;
    },
  };
}
