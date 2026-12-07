// "Im Browser öffnen" (KONZEPT E-56 change of 2026-12-04, ADR-647; 06-web.md section 5.5): the session's Claude Code
// as a terminal over the whole page, loaded lazily with its xterm.js screen (`xterm.ts`). The view is one connection
// of `core/terminal/attach.ts`: the page makes the key of the connection, asks the session's device, joins the hub's
// terminal tunnel and speaks SSH to the VM itself, so the hub and the runner see ciphertext only; nothing of the
// stream is stored. The screen and the connection are joined by `session.ts` (keys only for a person the hub granted
// `write`, the size of the screen is the size of the pty). The line above the screen says what is going on and, when
// the connection ended, why; "Connect again" starts a new connection of the same view (the slot of the device
// request, so it replaces the former one), "Close" ends it. It is a modal dialog with the focus handling of every
// other (`a11y/focus.ts`, as `responsive/Sheet.tsx` uses it: focus on its first control when it opens and back on the
// opener when it closes, Tab kept inside, Escape closes) - but not `Sheet` itself, whose job is a white sheet or card
// with a title around a form, and whose Escape would take the key from the terminal: inside the screen every key is
// the program's, and Shift+Escape is the keyboard way from the screen to the view's controls.
import { type KeyboardEvent, useEffect, useMemo, useRef, useState } from 'react';
import { uuid7 } from '../../core/encoding/ids';
import type { I18n } from '../../core/i18n';
import { attach, type AttachState, type TunnelSocket } from '../../core/terminal/attach';
import { trapKey, useInitialFocus } from '../a11y/focus';
import { useI18n } from '../i18n';
import { useReason } from '../settings/sections/github/reason';
import { useAppEnv } from '../shell/context';
import { terminalSession } from './session';
import '../../core/i18n/lazy/terminal';

/** The ends only a terminal connection has, each with words of its own (`terminal.end.<reason>`). */
export const END_TEXTS: ReadonlySet<string> = new Set(['closed', 'refused', 'not_joined', 'host_key', 'lost']);
/** The ends of the SSH connection or the tunnel that say nothing to a person: one text that names the code. */
export const TECHNICAL_ENDS: ReadonlySet<string> = new Set([
  'auth',
  'protocol',
  'rekey',
  'broken',
  'unpaired',
  'unreachable',
]);
const BUTTON = 'min-h-11 rounded border border-gray-400 px-4 text-sm';

/**
 * What the line above the screen says for `state`. An end that is a failure code of the device request or a code of
 * the hub (`no_terminal`, `timeout`, `request_failed`, `device_not_assigned`, ...) is said by `reason`, the texts of
 * every device request flow (`useReason`).
 */
export function stateText(t: I18n['t'], reason: (code: string) => string, state: AttachState): string {
  if (state.step === 'attached') return t(`terminal.state.${state.access}`);
  if (state.step !== 'ended') return t(`terminal.state.${state.step}`);
  if (END_TEXTS.has(state.reason)) return t(`terminal.end.${state.reason}`);
  if (TECHNICAL_ENDS.has(state.reason)) return t('terminal.end.failed', { reason: state.reason });
  return reason(state.reason);
}

export interface BrowserTerminalProps {
  readonly session: string;
  /** The device the session runs on. */
  readonly device: string;
  readonly onClose: () => void;
}

export default function BrowserTerminal({ session, device, onClose }: BrowserTerminalProps) {
  const { app, origin } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const box = useRef<HTMLDivElement>(null);
  const host = useRef<HTMLDivElement>(null);
  const closing = useRef<HTMLButtonElement>(null);
  const view = useMemo(() => uuid7(), []);
  const [state, setState] = useState<AttachState>({ step: 'requesting' });
  const [round, setRound] = useState(0);
  // focus on the view's first control when it opens, back on "Open in browser" when it closes
  useInitialFocus(box);

  useEffect(() => {
    const env = {
      context: app.tasks,
      client: app.client,
      origin: origin.replace(/^http/, 'ws'),
      socket: (url: string, protocols: string[]) => new WebSocket(url, protocols) as unknown as TunnelSocket,
    };
    const start: Parameters<typeof terminalSession>[1] = (size, handlers) =>
      attach(env, { session, device, window: view, ...size }, handlers);
    return terminalSession(host.current!, start, setState, () => closing.current!.focus()).dispose;
  }, [app, origin, session, device, view, round]);

  const ended = state.step === 'ended';
  // "Connect again" goes away with the new connection: the focus moves on to "Close" first, so it stays in the view
  const reconnect = (): void => {
    closing.current!.focus();
    setRound(round + 1);
  };
  // outside the screen the view is a dialog like every other (`a11y/focus.ts`): Tab stays inside, Escape closes;
  // inside the screen every key is the terminal's (Shift+Escape leaves it, `session.ts`)
  const onKeyDown = (event: KeyboardEvent<HTMLElement>): void => {
    if (!host.current!.contains(event.target as Node)) trapKey(event, box.current!, onClose);
  };
  return (
    <div
      ref={box}
      className="fixed inset-0 z-50 flex flex-col bg-[#1e1e1e] text-gray-100"
      role="dialog"
      aria-modal="true"
      aria-label={t('terminal.title')}
      onKeyDown={onKeyDown}
      data-testid="terminal.view"
      data-step={state.step}
      data-reason={ended ? state.reason : ''}
    >
      <header className="flex flex-wrap items-center gap-2 border-b border-gray-600 px-3 py-1">
        <h2 className="text-sm font-semibold">{t('terminal.title')}</h2>
        <p className="min-w-0 flex-1 text-sm" role="status" data-testid="terminal.state">
          {stateText(t, reason, state)}
        </p>
        {ended && (
          <button type="button" className={BUTTON} onClick={reconnect} data-testid="terminal.reconnect">
            {t('terminal.reconnect')}
          </button>
        )}
        <button ref={closing} type="button" className={BUTTON} onClick={onClose} data-testid="terminal.close">
          {t('terminal.close')}
        </button>
      </header>
      <p className="px-3 py-1 text-xs text-gray-200" data-testid="terminal.encrypted">
        {t('terminal.encrypted')} {t('terminal.keys')}
      </p>
      <div
        ref={host}
        className="min-h-0 flex-1 overflow-hidden"
        role="group"
        aria-label={t('terminal.screen')}
        data-testid="terminal.screen"
      />
    </div>
  );
}
