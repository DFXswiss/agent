// The one input of the task tab "Claude Code" (KONZEPT E-43, E-46, ADR-105) against a scripted composer: docked below
// the text protocol like the input box of Claude Code's TUI (rule, marker, rule), it grows with the text, sends with
// Enter, starts lines with Shift+Enter or Alt+Enter, leaves Enter to an IME, interrupts with Esc anywhere and shows
// failures and offline as TUI lines.
import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { I18nProvider } from '../../src/ui/i18n';
import type { Composer } from '../../src/ui/task-tabs/chat/ChatComposer';
import { ClaudeInput, textRows } from '../../src/ui/task-tabs/terminal/ClaudeInput';
import { PROMPT_MARK, RULE_COLOR, THEME } from '../../src/ui/task-tabs/terminal/theme';

function composer(overrides: Partial<Composer> = {}): Composer {
  return {
    text: '',
    setText: vi.fn(),
    online: true,
    sending: false,
    attachments: {
      items: [],
      problem: null,
      add: vi.fn(async () => undefined),
      remove: vi.fn(),
      clear: vi.fn(),
      upload: vi.fn(async () => []),
    },
    handlers: { onDrop: vi.fn(), onDragOver: vi.fn(), onPaste: vi.fn() },
    disabled: false,
    tooMany: null,
    failure: null,
    working: false,
    alive: true,
    send: vi.fn(async () => undefined),
    control: vi.fn(async () => undefined),
    work: false,
    mentions: null,
    earlier: [],
    folded: [],
    tellAgain: vi.fn(),
    tellFolded: vi.fn(),
    ...overrides,
  };
}

const RULE = '─'.repeat(160);

function show(props: Parameters<typeof ClaudeInput>[0]) {
  return render(
    <I18nProvider value={createI18n('en')}>
      <ClaudeInput {...props} />
    </I18nProvider>,
  );
}

describe('the Claude Code input', () => {
  it('is docked like the TUI box: a plain rule above and below, the marker, one focused touch target', () => {
    show({ composer: composer() });
    const input = screen.getByTestId('terminal.input');
    expect(input).toHaveAttribute('data-rows', '1');
    expect(input).toHaveStyle({ width: '100%', fontSize: '14px', lineHeight: '17px', background: THEME.background });
    expect(screen.getByTestId('terminal.input.rule')).toHaveTextContent(RULE);
    expect(screen.getByTestId('terminal.input.rule')).toHaveStyle({ color: RULE_COLOR });
    expect(screen.getByTestId('terminal.input.marker')).toHaveTextContent(PROMPT_MARK);
    expect(screen.getByTestId('terminal.input.marker')).toHaveStyle({ color: THEME.foreground });
    // the text starts two cells after the marker, on the marker's row; the field is a touch target
    const field = screen.getByTestId('chat.composer.prompt');
    expect(field).toHaveStyle({ paddingTop: '17px', paddingLeft: '16.8px' });
    expect(field.parentElement).toHaveStyle({ height: '51px' });
    expect(document.activeElement).toBe(field);
    expect(document.querySelectorAll('textarea')).toHaveLength(1);
  });

  it('grows with the text, also for long lines', () => {
    show({ composer: composer({ text: 'one\ntwo\nthree' }) });
    expect(screen.getByTestId('terminal.input')).toHaveAttribute('data-rows', '3');
    expect(screen.getByTestId('chat.composer.prompt').parentElement).toHaveStyle({ height: '85px' });
    expect(textRows('x'.repeat(157), 156)).toBe(2);
    expect(textRows('', 10)).toBe(1);
  });

  it('sends with Enter, starts lines with Shift+Enter or Alt+Enter and leaves Enter to an IME', () => {
    const state = composer();
    show({ composer: state });
    const field = screen.getByTestId('chat.composer.prompt');
    fireEvent.change(field, { target: { value: 'Fix it' } });
    expect(state.setText).toHaveBeenCalledWith('Fix it');
    fireEvent.keyDown(field, { key: 'Enter', shiftKey: true });
    fireEvent.keyDown(field, { key: 'Enter', altKey: true });
    fireEvent.keyDown(field, { key: 'Enter', isComposing: true });
    fireEvent.keyDown(field, { key: 'a' });
    expect(state.send).not.toHaveBeenCalled();
    fireEvent.keyDown(field, { key: 'Enter' });
    expect(state.send).toHaveBeenCalledTimes(1);
  });

  it('interrupts a working session with Esc wherever the focus is, and nothing else', () => {
    const idle = composer();
    const { unmount } = show({ composer: idle });
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(idle.control).not.toHaveBeenCalled();
    unmount();
    const working = composer({ working: true });
    show({ composer: working });
    fireEvent.keyDown(window, { key: 'x' });
    fireEvent.keyDown(document.body, { key: 'Escape' });
    expect(working.control).toHaveBeenCalledWith('interrupt');
  });

  it('shows a failed send and being offline as lines of the TUI above the box', () => {
    show({ composer: composer({ online: false, failure: { key: 'task.chat.send.failed', code: 'rate_limited' } }) });
    const failure = screen.getByTestId('terminal.input.failure');
    expect(failure).toHaveAttribute('role', 'alert');
    expect(failure).toHaveAttribute('data-code', 'rate_limited');
    expect(failure).toHaveTextContent(`⎿ Not sent: ${createI18n('en').error('rate_limited').title}`);
    expect(failure).toHaveStyle({ color: THEME.brightRed });
    const offline = screen.getByTestId('terminal.input.offline');
    expect(offline).not.toHaveAttribute('role');
    expect(offline).not.toHaveAttribute('data-code');
    expect(offline).toHaveTextContent('Offline – the input is kept');
  });
});
