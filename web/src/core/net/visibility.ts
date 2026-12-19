// Whether the page is shown, for the reads a hidden tab defers (ADR-1191, the hidden tabs of 2026-12-19: five tabs
// nobody looked at sent 806 reads in 60 s, 254 of them refused with 429). A hidden tab shows nothing, so a reason to
// read again (a live frame, a reconnect) only marks it; the read happens at once when the tab is shown again, before
// anyone can see the old figures for longer than that read. Outside a browser (tests of the core, a worker) the page
// counts as shown.

/** Whether the document is hidden now (`document.visibilityState`); false without a document. */
export const pageHidden = (): boolean => typeof document !== 'undefined' && document.visibilityState === 'hidden';

/** Calls `run` once, as soon as the page is shown (at once when it is shown now); returns a cancel. */
export function onceShown(run: () => void): () => void {
  if (!pageHidden()) {
    run();
    return () => undefined;
  }
  const changed = () => {
    if (pageHidden()) return;
    document.removeEventListener('visibilitychange', changed);
    run();
  };
  document.addEventListener('visibilitychange', changed);
  return () => document.removeEventListener('visibilitychange', changed);
}

/** Subscribes `listener` to the changes of the page's visibility (for `useSyncExternalStore`); returns the end. */
export function subscribeVisibility(listener: () => void): () => void {
  if (typeof document === 'undefined') return () => undefined;
  document.addEventListener('visibilitychange', listener);
  return () => document.removeEventListener('visibilitychange', listener);
}
