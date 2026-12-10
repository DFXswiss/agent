// Keeps what a page shows as the database holds it (owner rule 2026-12-10: "Das Frontend zeigt an, was in der Datenbank
// steht."): a page that reads its data once on mount reads it again every `every` ms while the page is visible, when it
// becomes visible again and after every (re)connect of the live channel (`useLiveReload`). Not when it mounts: it reads
// there itself.
import { useEffect, useRef } from 'react';
import type { Store } from '../../core/store/store';
import { useLiveReload } from './useLiveReload';

/** How often a page re-reads data that changes without a live frame (a balance, a quota, a list of settings). */
export const FRESH_MS = 30_000;

export function useFreshReload(store: Store, reload: () => void, every: number = FRESH_MS): void {
  const latest = useRef(reload);
  // the newest closure (it names the page's current organization, …); runs before the effect below
  useEffect(() => {
    latest.current = reload;
  });
  useLiveReload(store, () => latest.current());
  useEffect(() => {
    // on the interval and when the page becomes visible; never while it is hidden
    const again = () => {
      if (document.visibilityState !== 'hidden') latest.current();
    };
    const timer = setInterval(again, every);
    document.addEventListener('visibilitychange', again);
    return () => {
      clearInterval(timer);
      document.removeEventListener('visibilitychange', again);
    };
  }, [every]);
}
