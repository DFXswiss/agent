// The end of a list page's window comes near while the person scrolls (06-web.md section 12.4): the shared windowed list
// (`WindowedList`, option `scrolls`) then shows the next rows or reads the hub's next page, without a control for more.
// Moving the focus or the page by the keyboard scrolls as well, so it brings the next rows the same way.
import { type RefObject, useEffect, useRef } from 'react';

/** Half a screen before the end is in view. */
export const END_MARGIN = '50% 0px';

/**
 * Calls `reached` while `on` when the element `end` comes near the viewport, and again after each change of `state`
 * while it is still near: an end the last step did not move away goes on step by step. Without `IntersectionObserver`
 * nothing is called.
 */
export function useEndReached(end: RefObject<Element | null>, on: boolean, state: string, reached: () => void): void {
  const latest = useRef(reached);
  useEffect(() => {
    latest.current = reached;
  });
  useEffect(() => {
    const target = end.current;
    if (!on || target === null || typeof IntersectionObserver === 'undefined') return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) latest.current();
      },
      { rootMargin: END_MARGIN },
    );
    observer.observe(target);
    return () => observer.disconnect();
  }, [end, on, state]);
}
