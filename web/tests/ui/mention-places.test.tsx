// U-WEB-mention-places (ADR-906 section 9; WM-17; calm pages C9): every place that shows a prompt's text reads a mention
// as `@<name>` and never shows its raw form or the person's full ID - the chat, the Claude Code look and the queued
// prompts -, a clipped prompt never cuts a mention in half, and with the switch off every place shows the text as before.
import { screen, within } from '@testing-library/react';
import type { ReactNode } from 'react';
import { describe, expect, it } from 'vitest';
import type { TimelineItem } from '../../src/core/chat/timeline';
import { CLIP_CHARS } from '../../src/core/lists/text';
import { putSession, putTasks } from '../../src/core/store/slices/tasks';
import { mentionClip, mentionText } from '../../src/core/work/watchers';
import { Prompt } from '../../src/ui/chat-items/prompt';
import { ClaudePrompt } from '../../src/ui/claude-items/prompt';
import { PromptQueue } from '../../src/ui/task-tabs/chat/PromptQueue';
import { DetailedContext } from '../../src/ui/task-tabs/terminal/look';
import { setSwitch } from '../core/work/fixtures';
import { sessionRow, taskRow, type TaskWorld, taskWorld } from '../core/tasks/world';
import { MAIN, mount, TASK } from './chat-world';

const ADA = '0190f000-0000-7000-8000-0000000000ad';
const MENTION = mentionText('Ada', ADA);

const item = (author: string, text: string, eventId: string): TimelineItem => ({
  key: `k-${eventId}`,
  kind: 'prompt',
  source: 'event',
  at: Date.parse('2026-11-21T12:00:05.000Z'),
  seq: 1,
  sessionId: MAIN,
  author,
  authorKind: 'user',
  eventId,
  body: { text, attachments: [] },
  code: null,
  subagent: null,
});

async function show(on: boolean, render: (t: TaskWorld) => ReactNode) {
  const t = await taskWorld();
  setSwitch(t.store, on);
  putTasks(t.store, [taskRow(t) as never]);
  putSession(t.store, sessionRow(t, { state: 'idle' }) as never, [], 0);
  mount(
    t,
    [
      {
        path: '/o/:org/t/:task',
        element: <DetailedContext.Provider value={true}>{render(t)}</DetailedContext.Provider>,
      },
    ],
    `/o/${t.org}/t/${TASK}`,
  );
  return t;
}

const noRawForm = (element: HTMLElement) => {
  expect(element).not.toHaveTextContent(ADA);
  expect(element).not.toHaveTextContent('(user:');
};

describe('a mention at every place that shows a prompt', () => {
  it('reads as @<name> in the chat and in the Claude Code look, never with the raw form or the ID', async () => {
    await show(true, (t) => (
      <>
        <Prompt item={item(t.me.id, `Ask ${MENTION} now`, 'e1')} />
        <ClaudePrompt item={item(t.me.id, `Ask ${MENTION} now`, 'e2')} />
      </>
    ));
    const chat = screen.getByTestId('chat.prompt');
    const claude = screen.getByTestId('claude.prompt');
    for (const place of [chat, claude]) {
      expect(within(place).getByTestId('chat.mention.inline')).toHaveTextContent('@Ada');
      noRawForm(place);
    }
  });

  it('reads as @<name> in the queued prompts of the Claude Code look', async () => {
    const t = await taskWorld();
    const event = '0190f000-0000-7000-8000-0000000000e1';
    t.client.on(`GET /v1/tasks/${TASK}/queue`, () => ({
      prompts: [
        {
          event_id: event,
          author_id: t.me.id,
          via_agent: false,
          scope_seq: 1,
          received_at: '2026-11-21T12:00:06.000Z',
          session_id: MAIN,
          device_id: null,
          state: 'waiting',
        },
      ],
      withdrawals: [],
    }));
    setSwitch(t.store, true);
    putTasks(t.store, [taskRow(t) as never]);
    mount(
      t,
      [
        {
          path: '/o/:org/t/:task',
          element: (
            <PromptQueue
              task={taskRow(t) as never}
              writer
              prompts={1}
              look="claude"
              texts={new Map([[event, `Ask ${MENTION} now`]])}
            />
          ),
        },
      ],
      `/o/${t.org}/t/${TASK}`,
    );
    const text = await screen.findByTestId('chat.queue.text');
    expect(within(text).getByTestId('chat.mention.inline')).toHaveTextContent('@Ada');
    noRawForm(text);
  });

  it('clips a long prompt without cutting a mention in half, in the chat and in the Claude Code look', async () => {
    // the clip's limit falls into the mention: the mention is shown whole, then "Show more"
    const head = 'x'.repeat(CLIP_CHARS - 5);
    const text = `${head}${MENTION}${'y'.repeat(100)}`;
    expect(mentionClip(text, CLIP_CHARS)).toBe(head.length + MENTION.length);
    await show(true, (t) => (
      <>
        <Prompt item={item(t.me.id, text, 'e1')} />
        <ClaudePrompt item={item(t.me.id, text, 'e2')} />
      </>
    ));
    for (const place of [screen.getByTestId('chat.prompt'), screen.getByTestId('claude.prompt')]) {
      expect(within(place).getByTestId('chat.mention.inline')).toHaveTextContent('@Ada');
      noRawForm(place);
      expect(within(place).getByTestId('chat.more')).toHaveTextContent(/100/);
    }
  });

  it('keeps the text as before while the switch is off, at every place', async () => {
    await show(false, (t) => (
      <>
        <Prompt item={item(t.me.id, `Ask ${MENTION}`, 'e1')} />
        <ClaudePrompt item={item(t.me.id, `Ask ${MENTION}`, 'e2')} />
      </>
    ));
    expect(screen.queryByTestId('chat.mention.inline')).toBeNull();
    expect(screen.getByTestId('claude.prompt')).toHaveTextContent(`Ask ${MENTION}`);
  });
});

describe('mentionClip', () => {
  it('keeps the limit outside a mention and moves it to the end of a mention it falls into', () => {
    const text = `ab${MENTION}cd`;
    expect(mentionClip(text, 1)).toBe(1);
    expect(mentionClip(text, 2)).toBe(2);
    expect(mentionClip(text, 3)).toBe(2 + MENTION.length);
    expect(mentionClip(text, 2 + MENTION.length)).toBe(2 + MENTION.length);
    expect(mentionClip('no mention here', 4)).toBe(4);
  });
});
