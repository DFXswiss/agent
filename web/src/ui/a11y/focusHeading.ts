// Where the focus goes when the words of a failed read go because a reload read again (`ReadState` of
// `ui/calm/ReadState.tsx`): to the heading of the page that replaced them, never to the body. The words go in the same
// commit that renders the new page, so the heading is looked for once that commit is done (the next task), in the page's
// content (`CONTENT_ID` of the shell's layout, else the document); a page whose heading is not there yet - a view whose
// chunk still loads - gets the focus on its content first and on its heading once it appears, for at most
// `HEADING_WAIT_MS`. A focus the person moved meanwhile is never taken away.
import { CONTENT_ID } from './SkipLink';

/** How long a page's heading is waited for. */
export const HEADING_WAIT_MS = 5000;

/** Moves the focus to the page's heading after the current commit (module comment). */
export function focusHeadingAfter(): void {
  setTimeout(() => {
    const scope = document.getElementById(CONTENT_ID) ?? document.body;
    // only a focus that fell to the body, or that this module put on the content, moves
    const free = () => document.activeElement === document.body || document.activeElement === scope;
    const go = (heading: HTMLElement) => {
      if (!free()) return;
      heading.setAttribute('tabindex', '-1');
      heading.focus({ preventScroll: true });
    };
    const found = scope.querySelector<HTMLElement>('h1');
    if (found !== null) return go(found);
    if (scope !== document.body && free()) scope.focus({ preventScroll: true });
    const observer = new MutationObserver(() => {
      const late = scope.querySelector<HTMLElement>('h1');
      if (late === null) return;
      observer.disconnect();
      clearTimeout(stop);
      go(late);
    });
    observer.observe(scope, { childList: true, subtree: true });
    const stop = setTimeout(() => observer.disconnect(), HEADING_WAIT_MS);
  }, 0);
}
