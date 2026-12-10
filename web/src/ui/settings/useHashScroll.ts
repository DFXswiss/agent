// A settings page opened with an anchor (`/settings/connections#settings-telegram`, the heading of a section,
// `sectionAnchor`) scrolls that section into view. The router changes the address without the browser's own jump to
// the anchor, and the sections render lazily (their chunks and their reads load after the page): the element is
// scrolled into view as soon as it is on the page, and again whenever the page changes below `container` (a lazy
// section above or the section itself rendered), until the user scrolls, touches, clicks or types, or `SETTLE_MS`
// passed - then the page belongs to the user.
import { type RefObject, useEffect } from 'react';

/** How long the page follows its anchor while its sections render. */
export const SETTLE_MS = 10_000;

/** The user's own inputs that end the following. */
const INPUTS = ['wheel', 'touchstart', 'pointerdown', 'keydown'] as const;

export function useHashScroll(container: RefObject<HTMLElement | null>, hash: string): void {
  useEffect(() => {
    const root = container.current;
    if (root === null || hash.length <= 1) return;
    let id: string;
    try {
      id = decodeURIComponent(hash.slice(1));
    } catch {
      return; // no anchor of the app
    }
    const scroll = () => {
      const target = root.ownerDocument.getElementById(id);
      // jsdom has no `scrollIntoView`
      if (target !== null && root.contains(target)) target.scrollIntoView?.({ block: 'start' });
    };
    const observer = new MutationObserver(scroll);
    const stop = () => {
      observer.disconnect();
      clearTimeout(timer);
      for (const name of INPUTS) window.removeEventListener(name, stop);
    };
    const timer = setTimeout(stop, SETTLE_MS);
    scroll();
    observer.observe(root, { childList: true, subtree: true });
    for (const name of INPUTS) window.addEventListener(name, stop, { passive: true });
    return stop;
  }, [container, hash]);
}
