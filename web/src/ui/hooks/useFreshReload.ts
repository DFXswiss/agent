// Keeps what a page shows as the database holds it (owner rule 2026-12-10: "Das Frontend zeigt an, was in der Datenbank
// steht."): a page that reads its data once on mount reads it again every `every` ms while the page is visible, when it
// becomes visible again and after every (re)connect of the live channel (`useLiveReload`). Not when it mounts: it reads
// there itself. The interval is the caller's, one that already serves the same data elsewhere (the credit badge's for
// the balance, the subscription list's for quotas and credential records, the presence's for agents).
import { useEffect, useRef } from 'react';
import type { Store } from '../../core/store/store';
import { useLiveReload } from './useLiveReload';

export function useFreshReload(store: Store, reload: () => void, every: number): void {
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
