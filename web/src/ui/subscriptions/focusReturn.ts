// The focus after a save that failed: the fields and the buttons of the form are locked while the save runs, so the
// browser takes the focus from the one that had it. It goes back there once the form is open again.
import { useCallback } from 'react';
import { useFocusAfter } from '../a11y/focusAfter';

/** Names the element that has the focus when a save is sent; the returned function gives it back after the save, unless
 *  the person went on to another element or closed the form meanwhile. */
export function useFocusReturn(): () => () => void {
  const focusAfter = useFocusAfter();
  return useCallback(() => {
    const held = document.activeElement;
    return () => {
      const now = document.activeElement;
      if (!(held instanceof HTMLElement) || held === document.body) return;
      if (!held.isConnected || (now !== null && now !== document.body && now !== held)) return;
      focusAfter(() => (held.matches(':disabled') ? null : held));
    };
  }, [focusAfter]);
}
