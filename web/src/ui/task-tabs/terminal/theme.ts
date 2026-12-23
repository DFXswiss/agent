// The look of Claude Code for the task tab "Claude Code" (KONZEPT E-43, E-46, ADR-105 addendum of 2026-12-02): the
// colours of its dark theme, read from the program of the version the platform ran when the look was taken (Claude
// Code 2.1.330, theme `dark`), its symbols and a terminal font. The tab shows the task's text protocol in this look; nothing of a terminal
// screen is recorded or replayed (E-46).

/** Claude Code's dark theme (the entries the tab uses, with the theme's own names). */
export const CLAUDE = {
  /** The accent: the logo, the spinner and its verb. */
  claude: '#d77757',
  text: '#ffffff',
  /** Secondary text: `⎿`, summaries, the spinner's details, the status line's hints. */
  inactive: '#999999',
  success: '#4eba65',
  error: '#ff6b80',
  warning: '#ffc107',
  /** Inline code and links. */
  permission: '#b1b9f9',
  /** The rules of the input box. */
  promptBorder: '#888888',
  /** The bar of a prompt in the conversation. */
  userMessageBackground: '#373737',
  diffAdded: '#225c2b',
  diffRemoved: '#7a2936',
  diffAddedWord: '#38a660',
  diffRemovedWord: '#b3596b',
} as const;

/**
 * The secondary colour on the prompt bar (the `❯` and a queued prompt's text): a little lighter than `inactive`, whose
 * contrast on `userMessageBackground` (4.2:1) is below WCAG AA (06-web.md section 12.3); 4.9:1.
 */
export const BAR_INACTIVE = '#a6a6a6';

/**
 * The line number and sign of an added or removed diff row: lighter than Claude Code's `success` and `error`, whose
 * contrast on `diffAdded` (3.2:1) and `diffRemoved` (3.5:1) is below WCAG AA (06-web.md section 12.3); 5.4:1 and 4.8:1.
 */
export const DIFF_ADDED_SIGN = '#9be6a8';
export const DIFF_REMOVED_SIGN = '#ff9aa8';

/** Background of the page (the terminal's; Claude Code draws none), its text and the colour of failures. */
export const THEME = {
  background: '#1e1e1e',
  foreground: CLAUDE.text,
  brightRed: CLAUDE.error,
} as const;

/** The rules of the input box and quiet lines (readable on the background, WCAG AA). */
export const RULE_COLOR = CLAUDE.promptBorder;

/** Claude Code's accent (the ✻ of its spinner). */
export const ACCENT = CLAUDE.claude;

/** The prompt marker of Claude Code's input box and of a prompt in the conversation. */
export const PROMPT_MARK = '❯';

/** The marker of a message, a tool call and a notification. */
export const BULLET = '●';

/** The marker of a result line below a tool call. */
export const RESULT_MARK = '⎿';

/** The terminal fonts of macOS, Windows and Linux, as a local terminal uses them. */
export const FONT_FAMILY =
  '"SF Mono", Menlo, Monaco, "Cascadia Mono", Consolas, "DejaVu Sans Mono", "Liberation Mono", monospace';
