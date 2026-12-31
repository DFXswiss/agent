// A menu of the header closes when the user goes elsewhere (06-web.md section 4.0, ADR-4707): on a press outside of it
// and when the focus moves to something outside of it. So one of the menus that use it (the organization switcher, the
// period of the start page) is open at a time without one knowing the other. It listens on the document and
// does not wait for the button to lose the focus: a browser that gives a clicked button no focus (Safari) would then
// close the menu too early, before a second click, or not at all.
import { type RefObject, useLayoutEffect } from 'react';

/** Calls `leave` on a press or a focus outside of `root`, also while the menu is closed. `leave` stays the same
 *  function between renders. */
export function useLeave(root: RefObject<HTMLElement | null>, leave: () => void): void {
  // a layout effect: its listeners end in the same step that empties `root`
  useLayoutEffect(() => {
    const elsewhere = (event: Event) => {
      if (!root.current!.contains(event.target as Node)) leave();
    };
    document.addEventListener('pointerdown', elsewhere, true);
    document.addEventListener('focusin', elsewhere, true);
    return () => {
      document.removeEventListener('pointerdown', elsewhere, true);
      document.removeEventListener('focusin', elsewhere, true);
    };
  }, [root, leave]);
}
