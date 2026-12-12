// A page that keeps its own look (06-web.md sections 2.4a and 12.3a; ADR-906 section 10, WM-04): the public landing
// page in the look of dfx.swiss (KONZEPT E-42) and the dark page of a task's text protocol while it is in full screen
// (KONZEPT E-43; in the page frame it is only a dark box and the frame keeps the theme, pull request #1014). Such a
// page takes no part in the theme, and that holds for the whole document while it is shown: no `data-theme` on the
// root, so the canvas behind the page, the scheme of the root's scroll bar and the browser's `theme-color` are those
// of before the theme, whatever the person chose and whatever the device asks for.
//
// The page says so itself by rendering `<OwnLook />`; `useLook` (`useTheme.ts`) applies no look while one is shown.
// So it holds on every way to and from such a page - a first load, a client-side navigation, a tab of the task page -
// without a list of addresses. What is counted is which pages are on the screen, nothing a hub answered.
import { useLayoutEffect, useSyncExternalStore } from 'react';

let shown = 0;
const listeners = new Set<() => void>();

function change(by: number): void {
  shown += by;
  for (const listener of listeners) listener();
}

function watch(notify: () => void): () => void {
  listeners.add(notify);
  return () => listeners.delete(notify);
}

/** Whether a page that keeps its own look is shown now. */
export const ownLookShown = (): boolean => shown > 0;

/** Follows `ownLookShown`. */
export function useOwnLookShown(): boolean {
  return useSyncExternalStore(watch, ownLookShown);
}

/** Rendered by a page that keeps its own look, for as long as it is shown. */
export function OwnLook(): null {
  // before the browser paints, so the page never shows for a frame on the canvas of a theme
  useLayoutEffect(() => {
    change(1);
    return () => change(-1);
  }, []);
  return null;
}
