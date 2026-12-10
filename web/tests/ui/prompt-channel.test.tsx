// The mark "via Telegram" of a prompt an agent signed whose verified body names the channel `telegram` (a Telegram text
// the hosted orchestrator's agent signed as a prompt): next to the author in the tab Chat and in the meta line of the
// detailed Claude Code look; a prompt without the field, with any other value or signed by a person (author kind
// `user`, also with the field in its body) has no mark. English and German.
import { screen, within } from '@testing-library/react';
import type { ReactNode } from 'react';
import { describe, expect, it } from 'vitest';
import type { TimelineItem } from '../../src/core/chat/timeline';
import { putSession, putTasks } from '../../src/core/store/slices/tasks';
import { Prompt } from '../../src/ui/chat-items/prompt';
import { ClaudePrompt } from '../../src/ui/claude-items/prompt';
import { DetailedContext } from '../../src/ui/task-tabs/terminal/look';
import { sessionRow, taskRow, taskWorld } from '../core/tasks/world';
import { MAIN, mount, TASK } from './chat-world';

const item = (author: string, body: unknown, eventId: string, authorKind = 'agent'): TimelineItem => ({
  key: `k-${eventId}`,
  kind: 'prompt',
  source: 'event',
  at: Date.parse('2026-11-21T12:00:05.000Z'),
  seq: 1,
  sessionId: MAIN,
  author,
  authorKind,
  eventId,
  body,
  code: null,
  subagent: null,
});

async function show(render: (me: string) => ReactNode, locale: 'en' | 'de' = 'en') {
  const t = await taskWorld();
  putTasks(t.store, [taskRow(t) as never]);
  putSession(t.store, sessionRow(t, { state: 'idle' }) as never, [], 0);
  mount(
    t,
    [
      {
        path: '/o/:org/t/:task',
        element: <DetailedContext.Provider value={true}>{render(t.me.id)}</DetailedContext.Provider>,
      },
    ],
    `/o/${t.org}/t/${TASK}`,
    locale,
  );
}

const BODIES = {
  telegram: { text: 'from the phone', attachments: [], channel: 'telegram' },
  web: { text: 'from the web', attachments: [] },
  other: { text: 'odd channel', attachments: [], channel: 'mail' },
};

describe('the mark "via Telegram"', () => {
  it('marks only an agent-signed prompt of the channel telegram in the tab Chat', async () => {
    await show((me) => (
      <>
        <Prompt item={item(me, BODIES.telegram, 'e1')} />
        <Prompt item={item(me, BODIES.web, 'e2')} />
        <Prompt item={item(me, BODIES.other, 'e3')} />
        <Prompt item={item(me, BODIES.telegram, 'e4', 'user')} />
      </>
    ));
    const prompts = screen.getAllByTestId('chat.prompt');
    const mark = within(prompts[0]!).getByTestId('chat.prompt.channel');
    expect(mark).toHaveTextContent('via Telegram');
    expect(mark).toHaveAttribute('data-channel', 'telegram');
    expect(within(prompts[0]!).getByTestId('chat.prompt.author')).toHaveTextContent('You');
    expect(within(prompts[1]!).queryByTestId('chat.prompt.channel')).toBeNull();
    expect(within(prompts[2]!).queryByTestId('chat.prompt.channel')).toBeNull();
    // a person who writes the field into a prompt of their own: no mark
    expect(within(prompts[3]!).queryByTestId('chat.prompt.channel')).toBeNull();
    expect(within(prompts[3]!).getByTestId('chat.prompt.text')).toHaveTextContent('from the phone');
  });

  it('marks only an agent-signed prompt of the channel telegram in the Claude Code look, in German', async () => {
    await show(
      (me) => (
        <>
          <ClaudePrompt item={item(me, BODIES.telegram, 'e1')} />
          <ClaudePrompt item={item(me, BODIES.web, 'e2')} />
          <ClaudePrompt item={item(me, BODIES.telegram, 'e3', 'user')} />
        </>
      ),
      'de',
    );
    const prompts = screen.getAllByTestId('claude.prompt');
    expect(prompts[0]).toHaveAttribute('data-channel', 'telegram');
    expect(within(prompts[0]!).getByTestId('claude.meta')).toHaveTextContent('Du · über Telegram');
    expect(prompts[1]).not.toHaveAttribute('data-channel');
    expect(within(prompts[1]!).getByTestId('claude.meta')).not.toHaveTextContent('Telegram');
    // a person who writes the field into a prompt of their own: no mark
    expect(prompts[2]).not.toHaveAttribute('data-channel');
    expect(within(prompts[2]!).getByTestId('claude.meta')).not.toHaveTextContent('Telegram');
  });
});
