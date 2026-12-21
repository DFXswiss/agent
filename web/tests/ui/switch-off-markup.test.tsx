// U-WEB-switch-off-markup (ADR-906 sections 9 and 13; WM-17): while the hub has work management off, every renderer of
// existing text the package touches renders exactly the markup it rendered before the package - the chat's prompt and
// its clip, the prompt of the Claude Code look and its clip, a queued prompt of that look, Markdown, the sentence of an
// existing notification kind, a stored notification of a kind new with work management (the unknown kind's
// sentence), the chat's composer (also with mention notices kept for the task), an item of the detail column without
// the new options, and the
// failed first read of the children's page (the shared sub-page part). Every
// expected markup and count below was taken from these renderers before the package (develop at the package's base).
import { cleanup, render, screen } from '@testing-library/react';
import type { ReactNode } from 'react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, describe, expect, it } from 'vitest';
import type { TimelineItem } from '../../src/core/chat/timeline';
import { createI18n } from '../../src/core/i18n';
import { CLIP_CHARS } from '../../src/core/lists/text';
import { HubError } from '../../src/core/net/signedFetch';
import type { NotificationRow } from '../../src/core/store/slices/notifications';
import { putSession, putTasks } from '../../src/core/store/slices/tasks';
import { Prompt } from '../../src/ui/chat-items/prompt';
import { ClaudePrompt } from '../../src/ui/claude-items/prompt';
import { I18nProvider } from '../../src/ui/i18n';
import { NotificationMessage, NotificationText } from '../../src/ui/screens/notifications/text';
import { ChildrenScreen } from '../../src/ui/screens/task/work/ChildrenScreen';
import { DetailItem } from '../../src/ui/screens/task/work/parts';
import { ChatComposer } from '../../src/ui/task-tabs/chat/ChatComposer';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { heldNotices } from '../../src/ui/task-tabs/chat/Mentions';
import Markdown from '../../src/ui/task-tabs/chat/Markdown';
import { PromptQueue } from '../../src/ui/task-tabs/chat/PromptQueue';
import { DetailedContext } from '../../src/ui/task-tabs/terminal/look';
import { setSwitch } from '../core/work/fixtures';
import { sessionRow, taskRow, type TaskWorld, taskWorld } from '../core/tasks/world';
import { MAIN, mount, TASK } from './chat-world';
import { named, stored, TASK as WORK_TASK } from './task-page/kit';
import { workWorld } from './work/world';

afterEach(cleanup);

const ADA = '0190f000-0000-7000-8000-0000000000ad';
/** A mention as the writing client stores it (`mentionText` of WM-17). */
const MENTION = `@[Ada](user:${ADA})`;
const TEXT = `see https://example.com/x now, ask ${MENTION} & <b>`;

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

async function show(render: (t: TaskWorld) => ReactNode) {
  const t = await taskWorld();
  setSwitch(t.store, false);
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

const html = (testId: string, index = 0) => screen.getAllByTestId(testId)[index]!.outerHTML;

describe('with work management off, the renderers of existing text render as before the package', () => {
  it('the prompt of the chat and of the Claude Code look', async () => {
    await show((t) => (
      <>
        <Prompt item={item(t.me.id, TEXT, 'e1')} />
        <ClaudePrompt item={item(t.me.id, TEXT, 'e2')} />
      </>
    ));
    expect(html('chat.prompt.text', 0)).toMatchInlineSnapshot(
      `"<p class="whitespace-pre-wrap break-words" data-testid="chat.prompt.text">see <a class="text-blue-800 underline" href="https://example.com/x" rel="noopener noreferrer nofollow" target="_blank" data-inline-link="">https://example.com/x</a> now, ask @[Ada](user:0190f000-0000-7000-8000-0000000000ad) &amp; &lt;b&gt;</p>"`,
    );
    expect(html('chat.prompt.text', 1)).toMatchInlineSnapshot(
      `"<div class="relative flex" style="background: rgb(55, 55, 55);" data-testid="chat.prompt.text"><span aria-hidden="true" class="w-[2ch] shrink-0 whitespace-pre" style="color: rgb(166, 166, 166);">❯ </span><div class="min-w-0 flex-1 whitespace-pre-wrap break-words [overflow-wrap:anywhere]" style="color: rgb(255, 255, 255);">see <a class="text-blue-800 underline" href="https://example.com/x" rel="noopener noreferrer nofollow" target="_blank" data-inline-link="">https://example.com/x</a> now, ask @[Ada](user:0190f000-0000-7000-8000-0000000000ad) &amp; &lt;b&gt;</div></div>"`,
    );
  });

  it('the clip of a long prompt with a mention at its limit, in the chat and in the Claude Code look', async () => {
    const text = `${'x'.repeat(CLIP_CHARS - 5)}${MENTION}${'y'.repeat(100)}`;
    await show((t) => (
      <>
        <Prompt item={item(t.me.id, text, 'e1')} />
        <ClaudePrompt item={item(t.me.id, text, 'e2')} />
      </>
    ));
    const shown = screen.getAllByTestId('chat.prompt.text').map((text) => text.textContent!.length);
    const more = screen.getAllByTestId('chat.more').map((button) => button.outerHTML);
    expect(shown).toMatchInlineSnapshot(`
      [
        20000,
        20002,
      ]
    `);
    expect(more).toMatchInlineSnapshot(`
      [
        "<button type="button" class="min-h-11 self-start py-2 text-left text-sm text-blue-800 underline" data-testid="chat.more">Show more (144 more characters)</button>",
        "<button type="button" class="min-h-11 self-start py-2 text-left text-sm text-blue-800 underline" data-testid="chat.more">Show more (144 more characters)</button>",
      ]
    `);
  });

  it('a queued prompt of the Claude Code look', async () => {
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
    setSwitch(t.store, false);
    putTasks(t.store, [taskRow(t) as never]);
    mount(
      t,
      [
        {
          path: '/o/:org/t/:task',
          element: (
            <PromptQueue task={taskRow(t) as never} writer prompts={1} look="claude" texts={new Map([[event, TEXT]])} />
          ),
        },
      ],
      `/o/${t.org}/t/${TASK}`,
    );
    const text = await screen.findByTestId('chat.queue.text');
    // the plain text: no link, no mark
    expect(text.querySelectorAll('a')).toHaveLength(0);
    expect(text.outerHTML).toMatchInlineSnapshot(
      `"<div class="relative flex" style="background: rgb(55, 55, 55);" data-testid="chat.queue.text"><span aria-hidden="true" class="w-[2ch] shrink-0 whitespace-pre" style="color: rgb(166, 166, 166);">❯ </span><div class="min-w-0 flex-1 whitespace-pre-wrap break-words [overflow-wrap:anywhere]" style="color: rgb(166, 166, 166);">see https://example.com/x now, ask @[Ada](user:0190f000-0000-7000-8000-0000000000ad) &amp; &lt;b&gt;</div></div>"`,
    );
  });

  it('Markdown', async () => {
    await show(() => (
      <Markdown text={`Ask ${MENTION} about https://example.com/x and [the page](https://example.com/p).`} />
    ));
    expect(html('markdown')).toMatchInlineSnapshot(
      `"<div class="flex min-w-0 flex-col gap-2 [overflow-wrap:anywhere]" data-testid="markdown"><p>Ask @<span data-testid="markdown.link-removed">Ada</span> about <a href="https://example.com/x" rel="noopener noreferrer nofollow" target="_blank">https://example.com/x</a> and <a href="https://example.com/p" rel="noopener noreferrer nofollow" target="_blank">the page</a>.</p></div>"`,
    );
  });

  it('the sentence of an existing notification kind', async () => {
    const t = await taskWorld();
    setSwitch(t.store, false);
    const row = (detail: NotificationRow['detail']): NotificationRow => ({
      notification_id: '01930050-0000-7000-8000-000000000050',
      kind: 'pr.conflict_unfixable',
      org_id: t.org,
      wg_id: t.wg,
      task_id: TASK,
      ref: null,
      detail,
      target: { kind: 'task', org: t.org, task: TASK },
      created_at: '2026-12-14T10:00:00.000Z',
      read_at: null,
    });
    const names = { org: 'Acme', wg: 'Research', task: 'Fix', subject: 'Bob', agent: null };
    mount(
      t,
      [
        {
          path: '/',
          element: (
            <>
              <NotificationMessage
                row={row({ order_id: t.org, pull_id: t.wg, reason: 'fork_unwritable' })}
                names={names}
              />
              <NotificationMessage row={row({ reason: 'because' })} names={names} />
            </>
          ),
        },
      ],
      '/',
    );
    expect(html('notifications.text', 0)).toMatchInlineSnapshot(
      `"<span data-testid="notifications.text">Task “Fix”: a merge conflict could not be fixed automatically: the task cannot write the fork's branch – its pull requests show the next step</span>"`,
    );
    expect(html('notifications.text', 1)).toMatchInlineSnapshot(
      `"<span data-testid="notifications.text">Task “Fix”: a merge conflict could not be fixed automatically – its pull requests show the next step</span>"`,
    );
  });

  it('the sentence of a stored notification of a kind new with work management', async () => {
    const t = await taskWorld();
    setSwitch(t.store, false);
    const row = (kind: string, detail: NotificationRow['detail']): NotificationRow => ({
      notification_id: `01930050-0000-7000-8000-0000000000${kind.length}`,
      kind,
      org_id: t.org,
      wg_id: t.wg,
      task_id: TASK,
      ref: null,
      detail,
      target: { kind: 'task', org: t.org, task: TASK },
      created_at: '2026-12-14T10:00:00.000Z',
      read_at: null,
    });
    mount(
      t,
      [
        {
          path: '/',
          element: (
            <>
              <NotificationText row={row('task.assigned', { by: t.me.id })} />
              <NotificationText row={row('task.changed', { by: null, fields: ['urgency'] })} />
              <NotificationText row={row('pr.conflict_unfixable', { reason: 'fork_unwritable' })} />
            </>
          ),
        },
      ],
      '/',
    );
    expect(html('notifications.text', 0)).toMatchInlineSnapshot(
      `"<span data-testid="notifications.text">New notification in “…”</span>"`,
    );
    expect(html('notifications.text', 1)).toMatchInlineSnapshot(
      `"<span data-testid="notifications.text">New notification in “…”</span>"`,
    );
    expect(html('notifications.text', 2)).toMatchInlineSnapshot(
      `"<span data-testid="notifications.text">Task “…”: a merge conflict could not be fixed automatically: the task cannot write the fork's branch – its pull requests show the next step</span>"`,
    );
  });

  it('the composer of the chat (no mention picker, no notice)', async () => {
    await show((t) => <ChatComposer task={taskRow(t) as never} main={null} />);
    expect(screen.queryByTestId('chat.mention')).toBeNull();
    expect(screen.queryByTestId('chat.mention.notice')).toBeNull();
    expect(html('chat.composer.box')).toMatchInlineSnapshot(
      `"<div class="flex min-w-0 flex-col rounded-xl border border-gray-200 bg-white" data-testid="chat.composer.box"><textarea id=":r0:" class="min-h-24 w-full resize-y rounded-t-xl border-0 bg-transparent p-4 text-sm text-gray-900 focus-visible:outline focus-visible:outline-2 focus-visible:outline-blue-700" placeholder="Write a follow-up…" data-testid="chat.composer.prompt"></textarea><div class="flex flex-wrap items-center gap-2 border-t border-gray-200 px-4 py-2"><span class="hidden text-xs text-gray-500 md:inline">Ctrl+Enter to send</span><span class="flex-1" aria-hidden="true"></span><label for=":r1:" class="sr-only">Attach files or images</label><input id=":r1:" type="file" multiple="" class="hidden" data-testid="chat.composer.attach.input"><button type="button" class="min-h-11 rounded border border-gray-300 px-4 disabled:opacity-50" data-testid="chat.composer.attach.button">Attach file</button><button type="submit" class="inline-flex min-h-11 items-center rounded-lg bg-blue-700 px-4 text-sm font-medium text-white disabled:opacity-50 md:min-h-8" disabled="" data-testid="chat.composer.send">Send</button></div></div>"`,
    );
  });

  it('the composer of the chat with mention notices kept for the task (none of them renders)', async () => {
    // the markup of the composer while nothing is kept: develop's (the composer's box is pinned by the case above)
    // React's generated IDs (`:r2:`) count up with every mount: compared as one placeholder
    const form = () => html('chat.composer').replace(/:r[0-9a-z]+:/g, ':id:');
    await show((world) => <ChatComposer task={taskRow(world) as never} main={null} />);
    const plain = form();
    cleanup();
    // notices kept for the task from while the switch was on: the last one, three earlier ones and a fold
    const failed = (eventId: string) =>
      ({ status: 'failed', eventId, users: [ADA], code: 'unavailable', again: false }) as const;
    await show((world) => {
      heldNotices(world.store, TASK).notices = {
        mentions: failed('e5'),
        earlier: [failed('e2'), failed('e3'), failed('e4')],
        folded: [failed('e1')],
      };
      return <ChatComposer task={taskRow(world) as never} main={null} />;
    });
    expect(screen.queryByTestId('chat.mention.notice')).toBeNull();
    expect(screen.queryByTestId('chat.mention.folded')).toBeNull();
    expect(form()).toBe(plain);
  });

  it('an item of the detail column without the new options', () => {
    render(
      <DetailItem label="Urgency" testId="task.urgency">
        normal
      </DetailItem>,
    );
    expect(html('task.urgency')).toMatchInlineSnapshot(
      `"<div class="flex min-w-0 flex-col gap-2" data-testid="task.urgency"><dt class="text-xs text-theme-text-subtle">Urgency</dt><dd class="flex min-w-0 flex-wrap items-center gap-2 break-words text-sm text-theme-text">normal</dd></div>"`,
    );
  });

  it('the failed first read of the children’s page', async () => {
    const t = await workWorld();
    named(t);
    stored(t, { issue_type: 'story' });
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => {
      throw new HubError('unavailable', 503);
    });
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
    const router = createMemoryRouter([{ path: '/o/:org/t/:task/children', element: <ChildrenScreen /> }], {
      initialEntries: [`/o/${t.org}/t/${WORK_TASK}/children`],
    });
    render(
      <AppEnvProvider value={{ app: t.app, credentials: {} as never, origin: 'https://agent.test' }}>
        <I18nProvider value={createI18n('en')}>
          <RouterProvider router={router} />
        </I18nProvider>
      </AppEnvProvider>,
    );
    const failed = await screen.findByTestId('task.children.page.failed');
    // the test ID names the sentence alone, without "Try again"
    expect(failed).toHaveTextContent('could not be read');
    expect(failed).not.toHaveTextContent('Try again');
    expect(failed.closest('[role="alert"]')!.outerHTML).toMatchInlineSnapshot(
      `"<p class="flex flex-wrap items-center gap-2 text-sm text-theme-danger-text" role="alert" data-code="unavailable"><span data-testid="task.children.page.failed">The children could not be read: Service unavailable</span><button type="button" class="min-h-11 rounded border border-theme-border px-4 text-theme-text" data-testid="task.children.page.retry">Read the children again</button></p>"`,
    );
  });
});
