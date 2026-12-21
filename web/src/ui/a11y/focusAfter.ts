// The focus after a part closes or changes what it shows (WM-17): `focusAfter(target)` names the element that takes the
// focus once React has committed the change that closes the form or the panel - the opener of a form, the prompt after
// a mention -, so the focus never falls to the body between the removal of the focused element and the next frame. A
// frame callback (`requestAnimationFrame`) runs before a commit that a store update or a slow device delays; an effect
// runs after it. A later call replaces the element named before (`() => null` names none); the function is the same on
// every render.
import { useCallback, useEffect, useRef } from 'react';

export function useFocusAfter(): (target: () => HTMLElement | null, then?: (element: HTMLElement) => void) => void {
  const pending = useRef<{ target: () => HTMLElement | null; then?: (element: HTMLElement) => void } | null>(null);
  // after every commit: the named element, once it is mounted
  useEffect(() => {
    const wanted = pending.current;
    if (wanted === null) return;
    const element = wanted.target();
    if (element === null) return;
    pending.current = null;
    element.focus();
    wanted.then?.(element);
  });
  return useCallback((target: () => HTMLElement | null, then?: (element: HTMLElement) => void) => {
    pending.current = { target, ...(then !== undefined && { then }) };
  }, []);
}
