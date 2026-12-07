// U-WEB-ui-browser-terminal: "Open in browser" on the session page and the terminal view (KONZEPT E-56 change of
// 2026-12-04, ADR-647) in jsdom. Everything below the view is real - the sealed device request, the tunnel's records and
// the SSH client against the double of the VM's server (`../core/terminal/rig.ts`); only xterm.js is replaced by a
// recording double (jsdom has no canvas) and the browser's `WebSocket` by the rig's. The real xterm.js and the real
// server run in `tests/platform/hub/stream/test_browser_terminal_e2e.py`.
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fromUtf8 } from '../../src/core/encoding/bytes';
import { createI18n } from '../../src/core/i18n';
import { putSession, putTasks } from '../../src/core/store/slices/tasks';
import { type AttachState, POLICY_VIOLATION } from '../../src/core/terminal/attach';
import { I18nProvider } from '../../src/ui/i18n';
import { TerminalAction } from '../../src/ui/screens/session/TerminalAction';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { stateText } from '../../src/ui/terminal/BrowserTerminal';
import { FONT_SIZE, fitScreen, hasWebgl2, openScreen, SCROLLBACK, THEME } from '../../src/ui/terminal/xterm';
import { sessionRow, taskRow } from '../core/tasks/world';
import { closeAll, rig, SESSION, typed } from '../core/terminal/rig';
import { resized } from './resize-observer';

const xterm = vi.hoisted(() => {
  const terminals: FakeTerminal[] = [];
  const fit: { proposed: { cols: number; rows: number } | undefined } = { proposed: { cols: 132, rows: 43 } };
  class FakeTerminal {
    readonly options: Record<string, unknown>;
    readonly writes: Uint8Array[] = [];
    readonly addons: string[] = [];
    readonly typed: ((data: string) => void)[] = [];
    readonly reported: ((data: string) => void)[] = [];
    readonly sizes: [number, number][] = [];
    host: HTMLElement | null = null;
    cols = 80;
    rows = 24;
    focused = 0;
    disposed = false;
    constructor(options: Record<string, unknown>) {
      this.options = { ...options };
      terminals.push(this);
    }
    loadAddon(addon: { name: string }) {
      this.addons.push(addon.name);
    }
    open(host: HTMLElement) {
      this.host = host;
    }
    write(data: Uint8Array) {
      this.writes.push(data);
    }
    resize(cols: number, rows: number) {
      this.sizes.push([cols, rows]);
      this.cols = cols;
      this.rows = rows;
    }
    focus() {
      this.focused += 1;
    }
    /** The view's own key rule: false for a key the program must not get. */
    keys: (event: { key: string; shiftKey: boolean; type: string }) => boolean = () => true;
    attachCustomKeyEventHandler(handler: (event: { key: string; shiftKey: boolean; type: string }) => boolean) {
      this.keys = handler;
    }
    dispose() {
      this.disposed = true;
    }
    onData(listener: (data: string) => void) {
      this.typed.push(listener);
      return { dispose: () => this.typed.splice(this.typed.indexOf(listener), 1) };
    }
    onBinary(listener: (data: string) => void) {
      this.reported.push(listener);
      return { dispose: () => this.reported.splice(this.reported.indexOf(listener), 1) };
    }
  }
  return { terminals, fit, FakeTerminal };
});

vi.mock('@xterm/xterm', () => ({ Terminal: xterm.FakeTerminal }));
const lost = vi.hoisted(() => ({ listeners: [] as (() => void)[] }));
vi.mock('@xterm/addon-webgl', () => ({
  WebglAddon: class {
    name = 'webgl';
    onContextLoss(listener: () => void) {
      lost.listeners.push(listener);
    }
  },
}));
vi.mock('@xterm/addon-canvas', () => ({
  CanvasAddon: class {
    name = 'canvas';
  },
}));
vi.mock('@xterm/addon-fit', () => ({
  FitAddon: class {
    name = 'fit';
    proposeDimensions() {
      return xterm.fit.proposed;
    }
  },
}));

let webgl = true;

beforeEach(() => {
  xterm.terminals.length = 0;
  lost.listeners.length = 0;
  xterm.fit.proposed = { cols: 132, rows: 43 };
  webgl = true;
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(() => (webgl ? ({} as never) : null));
});
afterEach(() => {
  closeAll();
  vi.unstubAllGlobals();
});

type Rig = Awaited<ReturnType<typeof rig>>;

/** The session page's action for the rig's session, with the rig's hub and WebSocket. */
async function scene(row: Record<string, unknown> = {}, depth = 0, locale: 'en' | 'de' = 'en'): Promise<Rig> {
  const made = await rig();
  vi.stubGlobal(
    'WebSocket',
    class {
      constructor(url: string, protocols: string[]) {
        return made.socket(url, protocols);
      }
    },
  );
  putTasks(made.t.store, [taskRow(made.t) as never]);
  const session = sessionRow(made.t, { session_id: SESSION, device_id: made.device.id, state: 'idle', ...row });
  putSession(made.t.store, session as never, [], 0);
  const entry = made.t.store.getState().tasks.sessions[SESSION]!;
  const client = {
    request: made.t.client.request.bind(made.t.client),
    upgradeProtocols: async () => ['agent-tunnel-v1', 'auth'],
  };
  const app = { store: made.t.store, tasks: made.t.context, client };
  render(
    <AppEnvProvider value={{ app: app as never, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n(locale)}>
        <TerminalAction entry={entry} depth={depth} />
      </I18nProvider>
    </AppEnvProvider>,
  );
  return made;
}

const view = () => screen.getByTestId('terminal.view');
const shown = (terminal: InstanceType<typeof xterm.FakeTerminal>): string =>
  terminal.writes.map((part) => fromUtf8(part)).join('');

async function attached(made: Rig, access = 'write') {
  fireEvent.click(screen.getByTestId('terminal.open'));
  await waitFor(() => expect(view()).toBeInTheDocument());
  const socket = await made.terminal();
  const server = await made.pair(socket, access);
  await waitFor(() => expect(view()).toHaveAttribute('data-step', 'attached'));
  return { socket, server, terminal: xterm.terminals.at(-1)! };
}

describe('"Open in browser" on the session page', () => {
  it('is offered for a main session with a device that has not ended', async () => {
    await scene();
    expect(screen.getByTestId('terminal.open')).toHaveTextContent('Open in browser');
    expect(screen.queryByTestId('terminal.view')).toBeNull();
  });

  it('says "Im Browser öffnen" in German', async () => {
    await scene({}, 0, 'de');
    expect(screen.getByTestId('terminal.open')).toHaveTextContent('Im Browser öffnen');
  });

  it('is not offered for a subagent, a session without a device or an ended one', async () => {
    for (const [row, depth] of [
      [{}, 1],
      [{ device_id: null }, 0],
      [{ state: 'stopping' }, 0],
      [{ state: 'stopped' }, 0],
      [{ state: 'failed' }, 0],
    ] as const) {
      await scene(row, depth);
      expect(screen.queryByTestId('terminal.open')).toBeNull();
    }
  });
});

describe('the terminal view', () => {
  it("opens the session's Claude Code over the whole page: screen, keys, sizes, and ends when it is closed", async () => {
    const made = await scene();
    const { socket, server, terminal } = await attached(made);
    // the tunnel of this session at the hub the page came from, as a WebSocket
    expect(socket.url).toBe(`wss://hub.example/v1/sessions/${SESSION}/terminal/${made.id()}`);
    expect(view()).toHaveAttribute('aria-modal', 'true');
    expect(screen.getByTestId('terminal.state')).toHaveTextContent('Connected – you work directly in Claude Code.');
    expect(screen.getByTestId('terminal.encrypted')).toHaveTextContent('End-to-end encrypted');
    // the screen: opened in the view with the renderer first, sized to its space, which is the size of the pty
    expect(terminal.host).toBe(screen.getByTestId('terminal.screen'));
    expect(terminal.addons).toEqual(['webgl', 'fit']);
    expect(terminal.sizes).toEqual([[132, 43]]);
    expect(server.sizes).toEqual([[132, 43]]);
    // a writer's input is open and has the focus; what is typed reaches the program, its output the screen
    expect([terminal.options.disableStdin, terminal.focused]).toEqual([false, 1]);
    await server.output('TUI');
    await waitFor(() => expect(shown(terminal)).toBe('TUI'));
    act(() => terminal.typed[0]!('ls ä\r'));
    act(() => terminal.reported[0]!('\x1b[M\xe0!!'));
    await waitFor(() => expect(server.data.flatMap((part) => [...part])).toHaveLength(6 + 6));
    expect(fromUtf8(server.data[0]!)).toBe('ls ä\r');
    expect([...server.data.at(-1)!].slice(-3)).toEqual([0xe0, 0x21, 0x21]);
    // a new size of the page is a new size of the pty; no size (a hidden page) changes nothing
    xterm.fit.proposed = { cols: 100, rows: 30 };
    act(() => resized());
    await waitFor(() => expect(server.sizes.at(-1)).toEqual([100, 30]));
    xterm.fit.proposed = undefined;
    act(() => resized());
    xterm.fit.proposed = { cols: Number.NaN, rows: 30 };
    act(() => resized());
    xterm.fit.proposed = { cols: 100, rows: 0 };
    act(() => resized());
    expect(terminal.sizes).toEqual([
      [132, 43],
      [100, 30],
    ]);
    // closing ends the connection and takes the screen away
    fireEvent.click(screen.getByTestId('terminal.close'));
    expect(screen.queryByTestId('terminal.view')).toBeNull();
    expect([socket.closed, terminal.disposed, terminal.typed, terminal.reported]).toEqual([true, true, [], []]);
    expect(screen.getByTestId('terminal.open')).toBeInTheDocument();
  });

  it('is a dialog at the keyboard: focus in and back, Tab kept inside, Escape closes, the screen keeps its keys', async () => {
    const made = await scene();
    const opener = screen.getByTestId('terminal.open');
    opener.focus();
    const { terminal } = await attached(made);
    const close = screen.getByTestId('terminal.close');
    // the terminal's keys: everything goes to the program but Shift+Escape, which leaves the screen for the controls
    expect(terminal.keys({ key: 'Escape', shiftKey: false, type: 'keydown' })).toBe(true);
    expect(terminal.keys({ key: 'Tab', shiftKey: true, type: 'keydown' })).toBe(true);
    (document.activeElement as HTMLElement).blur();
    expect(terminal.keys({ key: 'Escape', shiftKey: true, type: 'keyup' })).toBe(false);
    expect(document.activeElement).not.toBe(close);
    expect(terminal.keys({ key: 'Escape', shiftKey: true, type: 'keydown' })).toBe(false);
    expect(document.activeElement).toBe(close);
    expect(screen.getByTestId('terminal.encrypted')).toHaveTextContent('Shift+Esc leaves the terminal');
    // Tab stays inside the view; a key inside the screen is not the view's
    fireEvent.keyDown(close, { key: 'Tab' });
    expect(document.activeElement).toBe(close);
    fireEvent.keyDown(screen.getByTestId('terminal.screen'), { key: 'Escape' });
    expect(view()).toBeInTheDocument();
    // Escape on the controls closes the view and gives the focus back to the button that opened it
    fireEvent.keyDown(close, { key: 'Escape' });
    expect(screen.queryByTestId('terminal.view')).toBeNull();
    expect(document.activeElement).toBe(screen.getByTestId('terminal.open'));
  });

  it('opens with the focus on its first control', async () => {
    await scene();
    fireEvent.click(screen.getByTestId('terminal.open'));
    await waitFor(() => expect(view()).toBeInTheDocument());
    expect(document.activeElement).toBe(screen.getByTestId('terminal.close'));
  });

  it('lets a reader watch without input', async () => {
    const made = await scene();
    const { server, terminal } = await attached(made, 'read');
    expect(screen.getByTestId('terminal.state')).toHaveTextContent('Read only');
    expect([terminal.options.disableStdin, terminal.focused]).toEqual([true, 0]);
    act(() => terminal.typed[0]!('nope'));
    await server.output('seen');
    await waitFor(() => expect(shown(terminal)).toBe('seen'));
    expect(typed(server)).toBe('');
  });

  it('says why a connection ended and connects again in the same view', async () => {
    const made = await scene();
    const { socket, terminal } = await attached(made);
    act(() => socket.onclose!({ code: POLICY_VIOLATION }));
    await waitFor(() => expect(view()).toHaveAttribute('data-reason', 'refused'));
    expect(screen.getByTestId('terminal.state')).toHaveTextContent('The hub ended the connection');
    expect(terminal.options.disableStdin).toBe(true);
    const window = JSON.stringify(made.posted[0]!.slot);
    const again = screen.getByTestId('terminal.reconnect');
    again.focus();
    fireEvent.click(again);
    // the button goes with the new connection; the focus stays in the view, on "Close"
    expect(document.activeElement).toBe(screen.getByTestId('terminal.close'));
    await waitFor(() => expect(made.posted).toHaveLength(2));
    expect(JSON.stringify(made.posted[1]!.slot)).toBe(window); // the same view: its new connection replaces the old one
    expect([terminal.disposed, xterm.terminals.length]).toEqual([true, 2]);
    expect(screen.queryByTestId('terminal.reconnect')).toBeNull();
  });

  it('says a failure of the device request in the words of every device request flow', async () => {
    const made = await scene();
    fireEvent.click(screen.getByTestId('terminal.open'));
    await waitFor(() => expect(made.posted).toHaveLength(1));
    await act(() => made.respond({ step: 'failed', code: 'no_terminal' }, true));
    await waitFor(() => expect(view()).toHaveAttribute('data-reason', 'no_terminal'));
    expect(screen.getByTestId('terminal.state')).toHaveTextContent(
      'The session does not run on this device with its terminal.',
    );
  });

  it('names the steps before the connection and each kind of end', async () => {
    const { t, error } = createI18n('en');
    const reason = (code: string) => `reason:${error(code).title}`;
    const texts = (
      [
        { step: 'requesting' },
        { step: 'connecting' },
        { step: 'ended', reason: 'closed' },
        { step: 'ended', reason: 'not_joined' },
        { step: 'ended', reason: 'broken' },
        { step: 'ended', reason: 'device_not_assigned' },
      ] as AttachState[]
    ).map((state) => stateText(t, reason, state));
    expect(texts[0]).toBe("Asking the session's device…");
    expect(texts[1]).toBe('Setting up the encrypted connection…');
    expect(texts[2]).toContain('has ended');
    expect(texts[3]).toContain('did not take the connection');
    expect(texts[4]).toContain('(broken)');
    expect(texts[5]).toBe(`reason:${error('device_not_assigned').title}`);
  });
});

describe('the xterm screen', () => {
  it('uses the WebGL renderer, or the canvas renderer without WebGL2 and after a lost context', () => {
    const host = document.createElement('div');
    expect(hasWebgl2()).toBe(true);
    const first = openScreen(host);
    const terminal = xterm.terminals[0]!;
    expect(terminal.addons).toEqual(['webgl', 'fit']);
    expect(terminal.options).toMatchObject({
      disableStdin: true,
      scrollback: SCROLLBACK,
      fontSize: FONT_SIZE,
      lineHeight: 1,
      theme: THEME,
    });
    lost.listeners[0]!();
    expect(terminal.addons).toEqual(['webgl', 'fit', 'canvas']);
    expect(fitScreen(first)).toEqual({ cols: 132, rows: 43 });
    expect(fitScreen(first)).toEqual({ cols: 132, rows: 43 });
    expect(terminal.sizes).toHaveLength(1);
    xterm.fit.proposed = { cols: 132, rows: 40 };
    expect(fitScreen(first)).toEqual({ cols: 132, rows: 40 });
    webgl = false;
    expect(hasWebgl2()).toBe(false);
    openScreen(host);
    expect(xterm.terminals[1]!.addons).toEqual(['canvas', 'fit']);
    openScreen(host, true);
    expect(xterm.terminals[2]!.addons).toEqual(['webgl', 'fit']);
  });
});
