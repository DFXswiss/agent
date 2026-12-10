// The button "tmux starten" of a session (KONZEPT E-56, change of 2026-12-04; 06-web.md section 5.3): one click opens
// Terminal on the person's Mac and attaches it to the session's Claude Code - a subagent's session as well as the main
// session. A browser cannot start a program by itself: the button is a link `dfx-agent://open?task=<id>&session=<id>`
// that the handler `agent-platform window install` registered on the Mac opens (`agent_platform.window.window_url`,
// which takes only this exact form and runs `agent-platform window open <task> --session <session>` in a new Terminal
// window). The hub decides the rights there, as for every window: a writer of the task attaches read-write, a reader
// read-only.
//
// When nothing took the link (the handler is not installed), the browser keeps the focus: after `HANDLER_WAIT_MS`
// without the page losing it, the row says in words how to install the handler once.

import { useEffect, useRef, useState } from 'react';
import { useI18n } from '../../i18n';

/** The command that installs the handler on the Mac (once). */
export const INSTALL_COMMAND = 'agent-platform window install';

/** How long the page waits for the handler to take the focus before it names the install command. */
export const HANDLER_WAIT_MS = 2000;

/** Session states without a pane any more: no button (the session ended or ends). */
export const NO_PANE: ReadonlySet<string> = new Set(['stopping', 'stopped', 'failed']);

/** The link of a session's button: exactly the form the handler takes. */
export const tmuxLink = (task: string, session: string): string =>
  `dfx-agent://open?task=${encodeURIComponent(task)}&session=${encodeURIComponent(session)}`;

export function TmuxButton({
  task,
  session,
  state,
}: {
  readonly task: string;
  readonly session: string;
  readonly state: string;
}) {
  const { t } = useI18n();
  const [missing, setMissing] = useState(false);
  const pending = useRef<(() => void) | null>(null);
  // a check still waiting when the row goes is ended with it
  useEffect(() => () => pending.current?.(), []);
  if (NO_PANE.has(state)) return null;
  const opened = () => {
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
      setMissing(!left);
    }, HANDLER_WAIT_MS);
    pending.current = stop;
  };
  return (
    <div className="flex flex-wrap items-center gap-2 px-2 text-xs">
      <a
        // a touch target of at least 44 × 44 px like every control (06-web.md section 12)
        className="inline-flex min-h-11 min-w-11 items-center rounded border border-gray-300 px-3 font-medium text-gray-900 hover:bg-gray-50"
        href={tmuxLink(task, session)}
        title={t('task.sessions.tmux.title')}
        onClick={opened}
        data-testid="sessions.tmux"
        data-session={session}
      >
        {t('task.sessions.tmux')}
      </a>
      {missing && (
        <span className="text-gray-700" data-testid="sessions.tmux.missing">
          {t('task.sessions.tmux.missing', { command: INSTALL_COMMAND })}
        </span>
      )}
    </div>
  );
}
