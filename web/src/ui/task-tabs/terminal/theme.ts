// The look of Claude Code's TUI for the task tab "Claude Code" (KONZEPT E-43, E-46): the dark background, the text
// colours, the accent of its spinner, the prompt marker and a terminal font. The tab shows the task's text protocol in
// this look; nothing of a terminal screen is recorded or replayed (E-46).

/** Background (also the page's), foreground and the red of failures. */
export const THEME = {
  background: '#1e1e1e',
  foreground: '#cccccc',
  brightRed: '#f14c4c',
} as const;

/** Dim grey (entry 246 of the 256-colour palette) of the input's rules and of quiet lines; readable on the background (WCAG AA). */
export const RULE_COLOR = '#949494';

/** Claude Code's accent (the ✻ of its spinner). */
export const ACCENT = '#d77757';

/** The prompt marker of Claude Code's input box. */
export const PROMPT_MARK = '❯';

/** The terminal fonts of macOS, Windows and Linux, as a local terminal uses them. */
export const FONT_FAMILY =
  '"SF Mono", Menlo, Monaco, "Cascadia Mono", Consolas, "DejaVu Sans Mono", "Liberation Mono", monospace';
