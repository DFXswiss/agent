// The parts Claude Code draws a conversation with (ADR-105 addendum of 2026-12-02, reference Claude Code 2.1.330), for
// the renderers of the tab "Claude Code" (`ui/claude-items/<kind>.tsx`): a line; `●` and its content with a hanging
// indent of two columns; `  ⎿  ` and its content with a hanging indent of five; the right-aligned dim line of time and
// author or model that Claude Code's detailed transcript (Ctrl+O) shows above an item; and a button that looks like
// the line it is (no frame; a touch target on a touch screen, 06-web.md section 12.1). Columns are `ch` of the
// terminal font, so the indents stay aligned on every width and long lines wrap below their marker as in Claude Code.
import { logTime } from '../../../core/calm/time';
import { createContext, memo, type ReactNode, useContext } from 'react';
import { localTimeZone } from '../../../core/i18n';
import { useNow } from '../../countdown/useNow';
import { useI18n } from '../../i18n';
import { BAR_INACTIVE, BULLET, CLAUDE, PROMPT_MARK, RESULT_MARK } from './theme';

/** Whether the detailed transcript is shown (Ctrl+O, as in Claude Code; ADR-105 addendum of 2026-12-02). */
export const DetailedContext = createContext(false);
export const useDetailed = (): boolean => useContext(DetailedContext);

/** How the lines of the tab call the agent of the task: by the short name the catalog holds for its program
 *  (`combination.agent.<program>`), else by the program's name; the tab sets it for every program alike. */
export const AgentContext = createContext('Claude');
export const useAgentWord = (): string => useContext(AgentContext);

const WRAP = 'whitespace-pre-wrap break-words [overflow-wrap:anywhere]';

/**
 * The class of a wrapper around controls and boxes the tab reuses from the chat (the waiting card's connect controls,
 * the log of a job or test run): inside it `index.css` draws them as lines – no frame, no fill, no rounding, a control
 * in Claude Code's permission blue – as Claude Code draws its own.
 */
export const CLAUDE_LINES = 'claude-lines';

/**
 * A button in the look of its line: no frame, the text's colour, underlined on hover and focus. Its touch target is
 * 44 × 44 CSS pixels (06-web.md section 12): 12 pixels of padding above and below its 20-pixel line, taken back by as
 * much negative margin, so the line keeps its height. A prompt bar is drawn over it (`PromptBar` is positioned), so a
 * click on a queued message's text never reaches the "Withdraw" of the line below it.
 */
export const LINE_BUTTON = 'min-w-11 -my-3 py-3 text-left hover:underline focus-visible:underline disabled:opacity-50';

export function ClaudeLine({
  children,
  dim = false,
  color,
  testId,
  role,
}: {
  readonly children: ReactNode;
  /** Claude Code's secondary text colour (`inactive`). */
  readonly dim?: boolean;
  readonly color?: string | undefined;
  readonly testId?: string | undefined;
  readonly role?: 'alert' | 'status';
}) {
  return (
    <div
      className={WRAP}
      style={{ color: color ?? (dim ? CLAUDE.inactive : undefined) }}
      data-testid={testId}
      role={role}
    >
      {children}
    </div>
  );
}

/** `●` in `color` and the content beside it (module comment). */
export function Bullet({
  color,
  children,
  testId,
}: {
  readonly color: string;
  readonly children: ReactNode;
  readonly testId?: string | undefined;
}) {
  return (
    <div className="flex" data-testid={testId}>
      <span aria-hidden="true" className="w-[2ch] shrink-0" style={{ color }} data-testid="claude.bullet">
        {BULLET}
      </span>
      <div className={`min-w-0 flex-1 ${WRAP}`}>{children}</div>
    </div>
  );
}

/** `  ⎿  ` (or, `first` false, the five columns of its indent) and the content beside it. */
export function Branch({
  children,
  color,
  testId,
  first = true,
  role,
}: {
  readonly children: ReactNode;
  readonly color?: string | undefined;
  readonly testId?: string | undefined;
  readonly first?: boolean;
  readonly role?: 'alert' | 'status';
}) {
  return (
    <div className="flex" style={{ color }} data-testid={testId} role={role}>
      <span aria-hidden="true" className="w-[5ch] shrink-0 whitespace-pre" style={{ color: CLAUDE.inactive }}>
        {first ? `  ${RESULT_MARK}  ` : '     '}
      </span>
      <div className={`min-w-0 flex-1 ${WRAP}`}>{children}</div>
    </div>
  );
}

/**
 * A prompt as Claude Code draws it in the conversation: `❯` in the secondary colour and the text, on the prompt bar
 * across the width; `dim` (a queued prompt) draws the text in the secondary colour too.
 */
export function PromptBar({
  children,
  dim = false,
  testId,
}: {
  readonly children: ReactNode;
  readonly dim?: boolean;
  readonly testId?: string;
}) {
  return (
    <div className="relative flex" style={{ background: CLAUDE.userMessageBackground }} data-testid={testId}>
      <span aria-hidden="true" className="w-[2ch] shrink-0 whitespace-pre" style={{ color: BAR_INACTIVE }}>
        {`${PROMPT_MARK} `}
      </span>
      <div className={`min-w-0 flex-1 ${WRAP}`} style={{ color: dim ? BAR_INACTIVE : CLAUDE.text }}>
        {children}
      </div>
    </div>
  );
}

/** A text with `{count}`, the count in bold (Claude Code's "Read **2** files"). */
export function Counted({ text, count }: { readonly text: string; readonly count: string }) {
  const at = text.indexOf('{count}');
  if (at === -1) return <>{text}</>;
  return (
    <>
      {text.slice(0, at)}
      <b>{count}</b>
      {text.slice(at + '{count}'.length)}
    </>
  );
}

/**
 * The right-aligned dim line above an item in the detailed transcript: its time (the log time without milliseconds) and who wrote it
 * (the author of a prompt, the model of an answer). Nothing in the normal view, as in Claude Code.
 */
export const Meta = memo(function Meta({ at, who }: { readonly at: number; readonly who: string | null }) {
  const detailed = useDetailed();
  const { locale } = useI18n();
  const now = useNow(false);
  if (!detailed || at === 0) return null;
  return (
    <div className={`text-right ${WRAP}`} style={{ color: CLAUDE.inactive }} data-testid="claude.meta">
      <time dateTime={new Date(at).toISOString()} data-testid="chat.item.time">
        {logTime(at, { locale, timeZone: localTimeZone(), now })}
      </time>
      {who === null ? null : ` ${who}`}
    </div>
  );
});
