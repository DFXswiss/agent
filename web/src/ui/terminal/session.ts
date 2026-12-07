// The xterm.js screen joined with one connection of the browser terminal (`core/terminal/attach.ts`): what the
// connection receives is written to the screen, what the person types (`onData`, and `onBinary` for the mouse reports
// of a terminal program) goes to the connection, and the size of the screen - the columns and rows that fill its host,
// kept up to date while the host changes - is the size of the pty. Input is open and focused only while the hub
// granted `write`; a reader's screen and an ended connection take none. Shift+Escape leaves the screen (`onLeave`): the
// one key the program does not get, so a person at the keyboard reaches the view's controls. Used by the view
// (`BrowserTerminal.tsx`) and,
// with the same code, by the page of the end-to-end test (`web/e2e/terminal/`).
import { utf8 } from '../../core/encoding/bytes';
import type { AttachHandlers, Attachment, AttachState } from '../../core/terminal/attach';
import { fitScreen, openScreen, type Screen } from './xterm';

export interface TerminalSession {
  readonly screen: Screen;
  /** Ends the connection and takes the screen away. */
  readonly dispose: () => void;
}

/** Opens a screen in `host` and starts a connection of its size with `start`; `onState` hears every state. */
export function terminalSession(
  host: HTMLElement,
  start: (size: { readonly cols: number; readonly rows: number }, handlers: AttachHandlers) => Attachment,
  onState: (state: AttachState) => void,
  onLeave: () => void,
): TerminalSession {
  const screen = openScreen(host);
  const { terminal } = screen;
  // every key in the screen is the terminal's, also Tab and Escape; Shift+Escape alone is the view's: the keyboard
  // way out of the screen (to the view's controls), never sent to the program
  terminal.attachCustomKeyEventHandler((event) => {
    const leaves = event.key === 'Escape' && event.shiftKey;
    if (leaves && event.type === 'keydown') onLeave();
    return !leaves;
  });
  const attachment = start(fitScreen(screen), {
    onData: (bytes) => terminal.write(bytes),
    onState: (next) => {
      const writes = next.step === 'attached' && next.access === 'write';
      terminal.options.disableStdin = !writes;
      if (writes) terminal.focus();
      onState(next);
    },
  });
  const typed = terminal.onData((data) => void attachment.write(utf8(data)));
  const reported = terminal.onBinary(
    (data) => void attachment.write(Uint8Array.from(data, (char) => char.charCodeAt(0))),
  );
  const observer = new ResizeObserver(() => {
    const size = fitScreen(screen);
    attachment.resize(size.cols, size.rows);
  });
  observer.observe(host);
  return {
    screen,
    dispose: () => {
      observer.disconnect();
      typed.dispose();
      reported.dispose();
      attachment.close();
      terminal.dispose();
    },
  };
}
