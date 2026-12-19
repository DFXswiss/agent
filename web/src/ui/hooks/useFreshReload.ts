// Keeps what a page shows as the database holds it (owner rule 2026-12-10: "Das Frontend zeigt an, was in der Datenbank
// steht."): a page that reads its data once on mount reads it again every `every` ms while the page is visible, when it
// becomes visible again and after every (re)connect of the live channel (`useLiveReload`). Not when it mounts: it reads
// there itself. The interval is the caller's, one that already serves the same data elsewhere (the credit badge's for
// the balance, the subscription list's for quotas and credential records, the presence's for agents) or the page's own
// fallback beside its live frames (the open pull request overview's 20 s). With `focus` it also reads when the window
// gets the focus again while visible (a page shown beside other windows, which changes no visibility).
import { useEffect, useRef } from 'react';
import type { Store } from '../../core/store/store';
import { useLiveReload } from './useLiveReload';

export interface FreshReloadOptions {
  /** Read also when the window gets the focus again while the page is visible. */
  readonly focus?: boolean;
}

export function useFreshReload(
  store: Store,
  reload: () => void,
  every: number,
  options: FreshReloadOptions = {},
): void {
  const latest = useRef(reload);
  const focus = options.focus === true;
  // the newest closure (it names the page's current organization, …); runs before the effect below
  useEffect(() => {
    latest.current = reload;
  });
  useLiveReload(store, () => latest.current());
  useEffect(() => {
    // on the interval, when the page becomes visible and, with `focus`, when the window gets the focus; never while
    // it is hidden
    const again = () => {
      if (document.visibilityState !== 'hidden') latest.current();
    };
    const timer = setInterval(again, every);
    document.addEventListener('visibilitychange', again);
    if (focus) window.addEventListener('focus', again);
    return () => {
      clearInterval(timer);
      document.removeEventListener('visibilitychange', again);
      if (focus) window.removeEventListener('focus', again);
    };
  }, [every, focus]);
}
