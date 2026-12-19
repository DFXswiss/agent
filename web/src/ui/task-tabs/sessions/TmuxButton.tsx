// "Start tmux" of a session (KONZEPT E-56, change of 2026-12-04; 06-web.md section 5.3), an entry of the session's row
// menu in the tab "Sessions": one click opens Terminal on the person's Mac and attaches it to the session's Claude Code
// - a subagent's session as well as the main session. A browser cannot start a program by itself: the entry follows the
// link `dfx-agent://open?task=<id>&session=<id>` that the handler `agent-platform window install` registered on the Mac
// opens (`agent_platform.window.window_url`, which takes only this exact form and runs `agent-platform window open
// <task> --session <session>` in a new Terminal window). The hub decides the rights there, as for every window: a writer
// of the task attaches read-write, a reader read-only.
//
// When nothing took the link (the handler is not installed), the browser keeps the focus: after `HANDLER_WAIT_MS`
// without the page losing it, the row says in words how to install the handler once.

import { useCallback, useEffect, useRef, useState } from 'react';

/** The command that installs the handler on the Mac (once). */
export const INSTALL_COMMAND = 'agent-platform window install';

/** How long the page waits for the handler to take the focus before it names the install command. */
export const HANDLER_WAIT_MS = 2000;

/** Session states without a pane any more: no "Start tmux" (the session ended or ends). */
export const NO_PANE: ReadonlySet<string> = new Set(['stopping', 'stopped', 'failed']);

/** The link of a session's entry: exactly the form the handler takes. */
export const tmuxLink = (task: string, session: string): string =>
  `dfx-agent://open?task=${encodeURIComponent(task)}&session=${encodeURIComponent(session)}`;

/** Follows `href` as a click on a link would (a menu entry is a button, the handler takes a link). */
function follow(href: string): void {
  const link = document.createElement('a');
  link.href = href;
  link.hidden = true;
  link.dataset.testid = 'sessions.tmux.link';
  document.body.append(link);
  link.click();
  link.remove();
}

/**
 * "Start tmux" of the rows of one table: the sessions whose link no handler took (module comment) and the action that
 * opens a session's link. A check still waiting when the table goes is ended with it.
 */
export function useTmux(): [ReadonlySet<string>, (task: string, session: string) => void] {
  const [missing, setMissing] = useState<ReadonlySet<string>>(new Set());
  const pending = useRef<(() => void) | null>(null);
  useEffect(() => () => pending.current?.(), []);
  const open = useCallback((task: string, session: string) => {
    pending.current?.();
    let left = false;
    const leave = () => {
      left = true;
    };
    const hidden = () => {
      if (document.visibilityState === 'hidden') left = true;
    };
    let timer = 0;
    const stop = () => {
      window.clearTimeout(timer);
      window.removeEventListener('blur', leave);
      document.removeEventListener('visibilitychange', hidden);
      pending.current = null;
    };
    window.addEventListener('blur', leave);
    document.addEventListener('visibilitychange', hidden);
    timer = window.setTimeout(() => {
      stop();
      setMissing((was) => {
        const next = new Set(was);
        if (left) next.delete(session);
        else next.add(session);
        return next;
      });
    }, HANDLER_WAIT_MS);
    pending.current = stop;
    follow(tmuxLink(task, session));
  }, []);
  return [missing, open];
}
