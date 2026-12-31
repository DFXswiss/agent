// Keeps what a page shows as the database holds it (owner rule 2026-12-10: "Das Frontend zeigt an, was in der Datenbank
// steht."): a page that reads its data once on mount reads it again every `every` ms while the page is visible, when it
// becomes visible again and after every (re)connect of the live channel (`useLiveReload`). Not when it mounts: it reads
// there itself. The interval is the caller's, one that already serves the same data elsewhere (the credit badge's for
// the balance, the subscription list's for quotas and credential records, the presence's for agents) or the page's own
// fallback beside its live frames (the open pull request overview's 20 s). With `focus` it also reads when the window
// gets the focus again while visible (a page shown beside other windows, which changes no visibility); a browser that
// fires both on one return to the tab (the change of visibility, then the focus) asks once, since asks of one return
// within `SAME_RETURN_MS` count as one. With `timed` the interval alone reads that instead, less than all, where a live
// frame brings the news.
import { useEffect, useRef } from 'react';
import type { Store } from '../../core/store/store';
import { useLiveReload } from './useLiveReload';

/** With `focus`: a change of visibility and a focus this close together are one return to the page, one read. */
export const SAME_RETURN_MS = 1_000;

export interface FreshReloadOptions {
  /** Read also when the window gets the focus again while the page is visible. */
  readonly focus?: boolean;
  /** What the interval reads instead of `reload`: less than all, where a live frame is the path of the news and a
   *  silent timer must not stand in for a lost one. */
  readonly timed?: () => void;
}

export function useFreshReload(
  store: Store,
  reload: () => void,
  every: number,
  options: FreshReloadOptions = {},
): void {
  const latest = useRef(reload);
  const timed = useRef(options.timed ?? reload);
  const focus = options.focus === true;
  // the newest closures (they name the page's current organization, …); runs before the effect below
  useEffect(() => {
    latest.current = reload;
    timed.current = options.timed ?? reload;
  });
  useLiveReload(store, () => latest.current());
  useEffect(() => {
    // on the interval, when the page becomes visible and, with `focus`, when the window gets the focus; never while
    // it is hidden
    const again = () => {
      if (document.visibilityState !== 'hidden') latest.current();
    };
    const tick = () => {
      if (document.visibilityState !== 'hidden') timed.current();
    };
    // with `focus`, one return to the page asks once (module comment); without it a change of visibility reads as before
    let returned = Number.NEGATIVE_INFINITY;
    const back = () => {
      if (document.visibilityState === 'hidden') return;
      const now = Date.now();
      if (now - returned < SAME_RETURN_MS) return;
      returned = now;
      latest.current();
    };
    const onReturn = focus ? back : again;
    const timer = setInterval(tick, every);
    document.addEventListener('visibilitychange', onReturn);
    if (focus) window.addEventListener('focus', back);
    return () => {
      clearInterval(timer);
      document.removeEventListener('visibilitychange', onReturn);
      if (focus) window.removeEventListener('focus', back);
    };
  }, [every, focus]);
}
