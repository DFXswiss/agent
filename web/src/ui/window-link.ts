// Following a `dfx-agent://` link of the handler that `agent-platform window install` registers on the person's Mac
// (KONZEPT E-56): a browser cannot start a program by itself, the handler does. When nothing took the link (the handler
// is not installed), the browser keeps the focus: after `HANDLER_WAIT_MS` without the page losing it, the caller names
// the install command.

/** The command that installs the handler on the Mac (once). */
export const INSTALL_COMMAND = 'agent-platform window install';

/** How long the page waits for the handler to take the focus before it names the install command. */
export const HANDLER_WAIT_MS = 2000;

/** Follows `href` as a click on a link would (the control is a button, the handler takes a link). */
function follow(href: string, testId: string): void {
  const link = document.createElement('a');
  link.href = href;
  link.hidden = true;
  link.dataset.testid = testId;
  document.body.append(link);
  link.click();
  link.remove();
}

/**
 * Follows `href` and calls `done` after `HANDLER_WAIT_MS` with whether a handler took it. The returned function ends
 * the wait without a call.
 */
export function followWithHandler(href: string, testId: string, done: (taken: boolean) => void): () => void {
  let left = false;
  const leave = () => {
    left = true;
  };
  const hidden = () => {
    if (document.visibilityState === 'hidden') left = true;
  };
  const stop = () => {
    window.clearTimeout(timer);
    window.removeEventListener('blur', leave);
    document.removeEventListener('visibilitychange', hidden);
  };
  window.addEventListener('blur', leave);
  document.addEventListener('visibilitychange', hidden);
  const timer = window.setTimeout(() => {
    stop();
    done(left);
  }, HANDLER_WAIT_MS);
  follow(href, testId);
  return stop;
}
