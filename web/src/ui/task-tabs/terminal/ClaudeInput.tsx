// The one input of the task tab "Claude Code" (KONZEPT E-43, E-46, ADR-105): it looks like the input box of Claude
// Code's TUI – the rule above in the rule's colour, the prompt marker ❯, the text in the terminal font, the rule below –
// and is docked at the bottom of the text protocol, so the page shows a single input. It grows with the text.
//
// Enter sends the text as a signed prompt (`useComposer`, the same path as the chat); Shift+Enter or Alt+Enter start a
// new line, Enter while an IME composes belongs to the IME. Esc interrupts the main session's turn (`interrupt`)
// wherever the focus is. A failed send or control and being offline are lines above the box in the TUI's own style
// (`⎿`). The text area covers the box from rule to rule and at least 44 px (a touch target, 06-web.md section 12.1);
// it is transparent, the rows below show through.
import { type CSSProperties, type KeyboardEvent, useEffect, useId, useRef } from 'react';
import { useI18n } from '../../i18n';
import type { Composer } from '../chat/ChatComposer';
import { FONT_FAMILY, PROMPT_MARK, RULE_COLOR, THEME } from './theme';

/** Metrics of the box: columns of its rules, cell size and font size (px). */
const BOX = { cols: 160, cellWidth: 8.4, cellHeight: 17, fontSize: 14 };
const MIN_TARGET = 44;

export interface ClaudeInputProps {
  readonly composer: Composer;
}

/** Rows the text takes at `perLine` characters a row (each line at least one row). */
export function textRows(text: string, perLine: number): number {
  return text.split('\n').reduce((rows, line) => rows + Math.max(1, Math.ceil(line.length / perLine)), 0);
}

export function ClaudeInput({ composer }: ClaudeInputProps) {
  const { t, error } = useI18n();
  const label = useId();
  const field = useRef<HTMLTextAreaElement>(null);
  const latest = useRef(composer);
  useEffect(() => {
    latest.current = composer;
  });
  // Esc interrupts the turn, as in Claude Code
  useEffect(() => {
    const onKey = (event: globalThis.KeyboardEvent) => {
      if (event.key === 'Escape' && latest.current.working) void latest.current.control('interrupt');
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);
  useEffect(() => field.current!.focus(), []);

  const { cols, cellWidth, cellHeight, fontSize } = BOX;
  const rule = '─'.repeat(cols);
  const rows = textRows(composer.text, cols - 2);
  const font: CSSProperties = { fontFamily: FONT_FAMILY, fontSize, lineHeight: `${cellHeight}px` };
  const height = Math.max((rows + 2) * cellHeight, MIN_TARGET);
  const notices = [
    ...(composer.failure === null
      ? []
      : [
          {
            key: 'failure',
            color: THEME.brightRed,
            text: t(composer.failure.key, { reason: error(composer.failure.code).title }),
          },
        ]),
    ...(composer.online ? [] : [{ key: 'offline', color: RULE_COLOR, text: t('task.terminal.offline') }]),
  ];

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key !== 'Enter' || event.shiftKey || event.altKey || event.nativeEvent.isComposing) return;
    event.preventDefault();
    void composer.send();
  };

  return (
    <div
      className="z-10 overflow-hidden whitespace-pre"
      style={{ ...font, width: '100%', background: THEME.background, color: THEME.foreground }}
      data-testid="terminal.input"
      data-rows={rows}
    >
      {notices.map((notice) => (
        <div
          key={notice.key}
          role={notice.key === 'failure' ? 'alert' : undefined}
          style={{ color: notice.color }}
          data-testid={`terminal.input.${notice.key}`}
          data-code={notice.key === 'failure' ? composer.failure!.code : undefined}
        >
          {`  ⎿  ${notice.text}`}
        </div>
      ))}
      <div className="relative">
        <div aria-hidden="true" style={{ color: RULE_COLOR }} data-testid="terminal.input.rule">
          {rule}
        </div>
        <div aria-hidden="true" style={{ height: rows * cellHeight }}>
          <span style={{ color: THEME.foreground }} data-testid="terminal.input.marker">
            {PROMPT_MARK}
          </span>
        </div>
        <div aria-hidden="true" style={{ color: RULE_COLOR }}>
          {rule}
        </div>
        <div className="absolute left-0 top-0 w-full" style={{ height }}>
          <label htmlFor={label} className="sr-only">
            {t('task.chat.prompt.label')}
          </label>
          <textarea
            id={label}
            ref={field}
            rows={rows}
            className="block h-full w-full resize-none overflow-hidden border-0 bg-transparent p-0 outline-none"
            style={{
              ...font,
              paddingTop: cellHeight,
              paddingLeft: 2 * cellWidth,
              color: THEME.foreground,
              caretColor: THEME.foreground,
            }}
            spellCheck={false}
            autoCapitalize="off"
            autoComplete="off"
            value={composer.text}
            onChange={(event) => composer.setText(event.target.value)}
            onKeyDown={onKeyDown}
            data-testid="chat.composer.prompt"
          />
        </div>
      </div>
    </div>
  );
}
