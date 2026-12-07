// The xterm.js screen of the browser terminal (KONZEPT E-56 change of 2026-12-04, ADR-647; 06-web.md section 5.5;
// taken from the former read-only terminal view that went with the recording, KONZEPT E-46). The renderer addon is
// loaded *before* `open()` - WebGL, or the canvas renderer where WebGL2 is unavailable - because xterm's default DOM
// renderer injects `<style>` elements the CSP forbids (ADR-019, decision WEB-01 19). When the WebGL context is lost
// for good, the canvas renderer takes over on the same terminal, keeping its buffer; the WebGL addon is not disposed,
// because its disposal installs the DOM renderer (KOR-05).
//
// The screen looks like a local terminal (KONZEPT E-43): a dark theme, the usual monospace fonts of macOS, Windows and
// Linux at line height 1. It starts without input (`disableStdin`); the view opens input for a person who may write.
// `fitScreen` gives the terminal the columns and rows that fill its host - the size the pty of the session then gets.
// Nothing of what the screen shows is stored: xterm keeps its buffer in the page's memory and it goes with the view.
import { CanvasAddon } from '@xterm/addon-canvas';
import { FitAddon } from '@xterm/addon-fit';
import { WebglAddon } from '@xterm/addon-webgl';
import { Terminal } from '@xterm/xterm';
import '@xterm/xterm/css/xterm.css';

export const FONT_SIZE = 13;
/** The terminal fonts of macOS, Windows and Linux, as a local terminal uses them. */
export const FONT_FAMILY =
  '"SF Mono", Menlo, Monaco, "Cascadia Mono", Consolas, "DejaVu Sans Mono", "Liberation Mono", monospace';
/** Lines the screen keeps above its rows, in memory only. */
export const SCROLLBACK = 10_000;
export const THEME = {
  background: '#1e1e1e',
  foreground: '#cccccc',
  black: '#000000',
  red: '#cd3131',
  green: '#0dbc79',
  yellow: '#e5e510',
  blue: '#2472c8',
  magenta: '#bc3fbc',
  cyan: '#11a8cd',
  white: '#e5e5e5',
  brightBlack: '#666666',
  brightRed: '#f14c4c',
  brightGreen: '#23d18b',
  brightYellow: '#f5f543',
  brightBlue: '#3b8eea',
  brightMagenta: '#d670d6',
  brightCyan: '#29b8db',
  brightWhite: '#e5e5e5',
} as const;

export interface Screen {
  readonly terminal: Terminal;
  readonly fit: FitAddon;
}

/** Whether the browser offers WebGL2 (the WebGL renderer needs it). */
export function hasWebgl2(): boolean {
  return document.createElement('canvas').getContext('webgl2') !== null;
}

/** The WebGL renderer of `terminal`, handing over to the canvas renderer when its context is lost for good. */
function webglRenderer(terminal: Terminal): WebglAddon {
  const addon = new WebglAddon();
  addon.onContextLoss(() => terminal.loadAddon(new CanvasAddon()));
  return addon;
}

/** A terminal opened in `host`, without input until the view opens it. */
export function openScreen(host: HTMLElement, webgl: boolean = hasWebgl2()): Screen {
  const terminal = new Terminal({
    disableStdin: true,
    cursorBlink: true,
    theme: THEME,
    fontFamily: FONT_FAMILY,
    lineHeight: 1,
    fontSize: FONT_SIZE,
    scrollback: SCROLLBACK,
  });
  terminal.loadAddon(webgl ? webglRenderer(terminal) : new CanvasAddon());
  const fit = new FitAddon();
  terminal.loadAddon(fit);
  terminal.open(host);
  return { terminal, fit };
}

/** Gives the terminal the columns and rows that fill its host (as it is while the host has no size); its size. */
export function fitScreen(screen: Screen): { readonly cols: number; readonly rows: number } {
  const { terminal, fit } = screen;
  const proposed = fit.proposeDimensions();
  const fits = proposed !== undefined && proposed.cols >= 1 && proposed.rows >= 1;
  if (fits && (proposed.cols !== terminal.cols || proposed.rows !== terminal.rows)) {
    terminal.resize(proposed.cols, proposed.rows);
  }
  return { cols: terminal.cols, rows: terminal.rows };
}
