// U-WEB-ui-claude-code: the task tab "Claude Code" (KONZEPT E-43 and E-46, ADR-105) and the session detail in jsdom
// against the core task world. The tab shows the task's text protocol – prompts, outputs, tool calls, hook decisions,
// file changes, status lines – in Claude Code's look with the one docked input; there is no terminal recording, no
// terminal view and no watched terminal. The session detail opens on its chat (the text protocol of the session); an old
// link to the former tab `terminal` opens the chat as well.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { setLoad } from '../../src/core/store/slices/chat';
import { putEvents } from '../../src/core/store/slices/events';
import { putSession } from '../../src/core/store/slices/tasks';
import { settling } from '../../src/ui/lists/ends';
import { SessionScreen } from '../../src/ui/screens/session/SessionScreen';
import { TaskScreen } from '../../src/ui/screens/task/TaskScreen';
import { atEnd, END_SLACK_PX, fillHeight, MIN_HEIGHT_PX, useFollowEnd } from '../../src/ui/task-tabs/terminal/follow';
import { TerminalTab } from '../../src/ui/task-tabs/terminal/TerminalTab';
import { THEME } from '../../src/ui/task-tabs/terminal/theme';
import { ownLookShown } from '../../src/ui/theme/ownLook';
import { sessionRow, taskRow, type TaskWorld, taskWorld } from '../core/tasks/world';
import { MAIN, mount, TASK, verified } from './chat-world';
import { resized } from './resize-observer';
import { readOn } from './reach';

afterEach(() => vi.useRealTimers());

/** The task page on "Claude Code" (`?tab=terminal`); the hub has no events, the store gets them from the test. */
async function taskPage(
  t: TaskWorld,
  options: {
    session?: Record<string, unknown> | null;
    transitions?: readonly Record<string, unknown>[];
    task?: Record<string, unknown>;
    search?: string;
    locale?: 'en' | 'de';
  } = {},
) {
  t.client.on(`GET /v1/tasks/${TASK}`, () => ({
    task: taskRow(t, options.task ?? {}),
    sessions:
      options.session === null
        ? []
        : [
            {
              session: sessionRow(t, { state: 'working', ...options.session }),
              transitions: options.transitions ?? [],
            },
          ],
  }));
  const targets: string[] = [];
  t.client.on(`GET /v1/scopes/${t.wg}/events`, (_body, target) => {
    targets.push(target);
    return { events: [], next_before: null, next_after: null, head: 0 };
  });
  const mounted = mount(
    t,
    [{ path: '/o/:org/t/:task', element: <TaskScreen /> }],
    `/o/${t.org}/t/${TASK}${options.search ?? '?tab=terminal'}`,
    options.locale,
  );
  await screen.findByTestId('task.screen');
  return { ...mounted, targets };
}

describe('task tab "Claude Code" (KONZEPT E-43, E-46)', () => {
  it('is not where the plain link of a task opens: that is the task itself, its tab "Details"', async () => {
    const t = await taskWorld();
    const { router } = await taskPage(t, { search: '' });
    expect(screen.getByTestId('task.tabs.details')).toHaveAttribute('aria-current', 'page');
    expect(screen.queryByTestId('task.terminal')).toBeNull();
    expect(screen.getByTestId('task.screen')).not.toHaveAttribute('data-layout');
    // the other tabs of the task take part in the theme (`ui/theme/ownLook.tsx`)
    expect(ownLookShown()).toBe(false);
    // an unknown tab opens the task too; a link that names the tab opens "Claude Code"
    await act(() => router.navigate(`/o/${t.org}/t/${TASK}?tab=nope`));
    expect(screen.getByTestId('task.tabs.details')).toHaveAttribute('aria-current', 'page');
    await act(() => router.navigate(`/o/${t.org}/t/${TASK}?tab=terminal`));
    expect(await screen.findByTestId('task.terminal')).toBeInTheDocument();
  });

  it('opens in the page frame: a slim bar, the text protocol in the dark look and one docked input', async () => {
    const t = await taskWorld();
    const { targets } = await taskPage(t);
    expect(screen.getByTestId('task.screen')).toHaveAttribute('data-layout', 'terminal');
    // in the page frame like every other tab (pull request #1014): not laid over the whole window
    expect(screen.getByTestId('task.screen')).toHaveAttribute('data-frame', 'framed');
    expect(screen.getByTestId('task.screen')).not.toHaveClass('fixed');
    expect(screen.getByTestId('task.screen')).not.toHaveClass('inset-0');
    // the protocol keeps its own dark look in both themes: it carries the light set of tokens itself (06-web.md 12.3a)
    expect(screen.getByTestId('task.screen')).toHaveClass('theme-base');
    // and the frame around it keeps the theme (`ui/theme/ownLook.tsx`)
    expect(ownLookShown()).toBe(false);
    expect(screen.getByTestId('task.tabs.terminal')).toHaveAttribute('aria-current', 'page');
    expect(screen.getByTestId('task.back')).toHaveAttribute('href', `/o/${t.org}/w/${t.wg}`);
    expect(screen.queryByTestId('task.menu')).toBeNull();
    const tab = screen.getByTestId('task.terminal');
    expect(tab).toHaveClass('claude-protocol');
    expect(tab).toHaveStyle({ background: THEME.background, color: THEME.foreground });
    expect(tab.style.fontFamily).toContain('monospace');
    // the full session as text (#363): the start of the main session is Claude Code's header, the protocol's first item
    const protocol = within(tab).getByTestId('task.terminal.protocol');
    expect(protocol).toContainElement(screen.getByTestId('chat.timeline'));
    expect(within(protocol).getByTestId('claude.header')).toBeInTheDocument();
    expect(await screen.findByTestId('terminal.input')).toBeInTheDocument();
    expect(document.querySelectorAll('textarea')).toHaveLength(1);
    expect(screen.queryByTestId('terminal.start')).toBeNull();
    // the protocol is the chat's paged pull: text kinds only, never a terminal recording
    await waitFor(() => expect(targets.length).toBeGreaterThan(0));
    for (const target of targets) {
      expect(target).toContain('kinds=');
      expect(target).not.toContain('terminal');
    }
  });

  it('shows a task at the address of a page of no organization, with its tabs there and its own "Back"', async () => {
    // the hosted orchestrator's page (`/orchestrator`, ADR-763): the task of the private org without its org in the path
    const t = await taskWorld();
    t.client.on(`GET /v1/tasks/${TASK}`, () => ({
      task: taskRow(t),
      sessions: [{ session: sessionRow(t, { state: 'working' }), transitions: [] }],
    }));
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null, next_after: null, head: 0 }));
    const { router } = mount(
      t,
      [{ path: '/orchestrator', element: <TaskScreen taskId={TASK} back="/app" /> }],
      '/orchestrator?tab=terminal',
    );
    await screen.findByTestId('task.screen');
    expect(screen.getByTestId('task.tabs.terminal')).toHaveAttribute('aria-current', 'page');
    expect(screen.getByTestId('task.back')).toHaveAttribute('href', '/app');
    expect(await screen.findByTestId('terminal.input')).toBeInTheDocument();
    // its tabs stay at the page's address
    expect(screen.getByTestId('task.tabs.chat')).toHaveAttribute('href', '/orchestrator?tab=chat');
    fireEvent.click(screen.getByTestId('task.tabs.chat'));
    await waitFor(() => expect(router.state.location.search).toBe('?tab=chat'));
    expect(router.state.location.pathname).toBe('/orchestrator');
  });

  it('shows prompts, outputs, tool calls, file changes, hook decisions and status lines as text', async () => {
    const t = await taskWorld();
    await taskPage(t);
    await screen.findByTestId('terminal.input');
    act(() =>
      putEvents(t.store, t.wg, [
        verified(t, 'prompt', { text: 'Fix the expiry check' }, { ts: '2026-11-21T12:00:01.000Z' }),
        verified(t, 'session.output', { text: 'Fixed.' }, { session: MAIN, ts: '2026-11-21T12:00:02.000Z' }),
        verified(
          t,
          'session.tool',
          { name: 'Bash', input_summary: 'npm test' },
          { session: MAIN, ts: '2026-11-21T12:00:03.000Z' },
        ),
        verified(t, 'session.file', { path: 'a.ts', op: 'edit' }, { session: MAIN, ts: '2026-11-21T12:00:04.000Z' }),
        verified(
          t,
          'session.hook',
          { decision: 'deny', tool: 'Bash' },
          { session: MAIN, ts: '2026-11-21T12:00:05.000Z' },
        ),
        verified(t, 'session.status', { state: 'failed' }, { session: MAIN, ts: '2026-11-21T12:00:06.000Z' }),
      ]),
    );
    const protocol = screen.getByTestId('task.terminal.protocol');
    const kinds = within(protocol)
      .getAllByTestId('chat.item')
      .map((item) => item.dataset.kind);
    // the tool call is a run of its own, folded into Claude Code's summary line (ADR-105 addendum of 2026-12-02)
    expect(kinds).toEqual(
      expect.arrayContaining(['prompt', 'session.output', 'tool-group', 'session.hook', 'session.status']),
    );
    expect(protocol).toHaveTextContent('Fix the expiry check');
    expect(protocol).toHaveTextContent('Fixed.');
    expect(protocol).toHaveTextContent('Ran 1 shell command');
    expect(protocol).not.toHaveTextContent('npm test');
    fireEvent.click(within(protocol).getByTestId('claude.tools.summary'));
    expect(protocol).toHaveTextContent('Bash(npm test)');
    expect(protocol).toHaveTextContent('a.ts');
  });

  it('is the full view: every hook decision and the routine-call summaries in the detailed transcript', async () => {
    const t = await taskWorld();
    await taskPage(t);
    await screen.findByTestId('terminal.input');
    act(() =>
      putEvents(t.store, t.wg, [
        verified(
          t,
          'session.hook',
          { event: 'PreToolUse', tool: 'Bash', decision: 'allow', reason: 'rule 3', rule: 3 },
          { session: MAIN, ts: '2026-11-21T12:00:01.000Z' },
        ),
        verified(
          t,
          'session.hook',
          { event: 'Stop', decision: 'none' },
          { session: MAIN, ts: '2026-11-21T12:00:02.000Z' },
        ),
        verified(t, 'session.hook', { decision: 'block' }, { session: MAIN, ts: '2026-11-21T12:00:03.000Z' }),
        verified(
          t,
          'session.hook',
          {
            event: 'summary',
            decision: 'allow',
            counts: { PreToolUse: 3, PostToolUse: 2 },
            tools: { Read: 2, Bash: 1 },
            from: '2026-11-21T12:00:04.000Z',
            to: '2026-11-21T12:00:05.000Z',
          },
          { session: MAIN, ts: '2026-11-21T12:00:05.000Z' },
        ),
        verified(
          t,
          'session.hook',
          { event: 'summary', decision: 'allow', counts: { PostToolUse: 4 }, tools: {}, from: '', to: '' },
          { session: MAIN, ts: '2026-11-21T12:00:06.000Z' },
        ),
        verified(
          t,
          'session.hook',
          { event: 'PreToolUse', tool: 'Bash', decision: 'deny', reason: 'outside the workspace' },
          { session: MAIN, ts: '2026-11-21T12:00:07.000Z' },
        ),
      ]),
    );
    // Claude Code's normal view shows the denial only, as Claude Code shows a hook's denial
    const protocol = screen.getByTestId('task.terminal.protocol');
    expect(
      within(protocol)
        .getAllByTestId('chat.hook')
        .map((hook) => hook.textContent),
    ).toEqual(['Reason: PreToolUse:Bash hook error: outside the workspace']);
    expect(within(protocol).getByTestId('claude.denied')).toHaveTextContent('1 action not run · permission denied');
    // the detailed transcript (Ctrl+O) shows every decision with its time
    fireEvent.keyDown(window, { key: 'o', ctrlKey: true });
    const hooks = within(protocol).getAllByTestId('chat.hook');
    expect(hooks.map((hook) => hook.textContent)).toEqual([
      'PreToolUse:Bash hook: allow (rule 3)',
      'Stop hook: none',
      'action hook: block',
      'Hooks: 5 routine calls allowed (Read 2, Bash 1)',
      'Hooks: 4 routine calls allowed',
      'PreToolUse:Bash hook: deny (outside the workspace)',
    ]);
    expect(hooks.map((hook) => hook.dataset.decision)).toEqual(['allow', 'none', 'block', 'allow', 'allow', 'deny']);
    expect(within(protocol).getAllByTestId('claude.hook')[0]).toHaveTextContent('· ');
    fireEvent.keyDown(window, { key: 'o', ctrlKey: true });
    // the chat of the same task shows only the denial
    fireEvent.click(screen.getByTestId('task.tabs.chat'));
    await waitFor(() => expect(screen.getAllByTestId('chat.hook')).toHaveLength(1));
    expect(screen.getByTestId('chat.hook')).toHaveTextContent('Blocked: Bash (outside the workspace)');
  });

  it("sends with Enter as a signed prompt, reports a refusal in the TUI's style and interrupts with Esc", async () => {
    const t = await taskWorld();
    await taskPage(t);
    await screen.findByTestId('terminal.input');
    const controls: unknown[] = [];
    t.client.on(`POST /v1/sessions/${MAIN}/control`, (body) => {
      controls.push(body);
      return {};
    });
    t.client.on(`POST /v1/tasks/${TASK}/prompts`, () => {
      throw new HubError('rate_limited', 429);
    });
    // the working session's line below the input: the mode, then how to interrupt, each set off by a dot
    expect(screen.getByTestId('claude.status.interrupt')).toHaveTextContent(/^· esc to interrupt$/);
    expect(screen.getByTestId('claude.status')).toHaveTextContent(/^⏵⏵ don't ask on · esc to interrupt · /);
    const prompt = screen.getByTestId('chat.composer.prompt');
    fireEvent.change(prompt, { target: { value: 'first\nsecond' } });
    expect(screen.getByTestId('terminal.input')).toHaveAttribute('data-rows', '2');
    fireEvent.keyDown(prompt, { key: 'Enter' });
    expect(await screen.findByTestId('terminal.input.failure')).toHaveAttribute('data-code', 'rate_limited');
    expect(prompt).toHaveValue('first\nsecond');
    t.client.on(`POST /v1/tasks/${TASK}/prompts`, () => ({ scope_seq: 9, session_id: MAIN }));
    fireEvent.keyDown(prompt, { key: 'Enter' });
    await waitFor(() => expect(prompt).toHaveValue(''));
    expect(screen.queryByTestId('terminal.input.failure')).toBeNull();
    fireEvent.keyDown(window, { key: 'Escape' });
    await waitFor(() => expect(controls).toEqual([{ action: 'interrupt' }]));
  });

  it('shows the start as lines with Retry for writers; readers see the protocol and no input', async () => {
    const t = await taskWorld();
    await taskPage(t, { session: { state: 'failed', state_reason: 'oom' } });
    expect(await screen.findByTestId('terminal.start')).toHaveAttribute('data-phase', 'failed');
    // Retry sends the task's prompt again; here the prompt cannot be read, which the line reports
    fireEvent.click(screen.getByTestId('terminal.start.retry'));
    expect(await screen.findByTestId('terminal.start.retry-error')).toBeInTheDocument();
    expect(screen.getByTestId('terminal.input')).toBeInTheDocument();
    act(() => t.store.update('me', (me) => ({ ...me, userId: 'reader' })));
    expect(screen.queryByTestId('terminal.start.retry')).toBeNull();
    expect(screen.queryByTestId('terminal.input')).toBeNull();
    expect(screen.getByTestId('chat.read-only')).toHaveTextContent('You have read access');
    expect(screen.getByTestId('task.terminal.protocol')).toBeInTheDocument();
    // a reader reaches the detailed transcript too, also without a keyboard
    expect(screen.getByTestId('claude.status')).toHaveTextContent(/^ctrl\+o to expand$/);
    fireEvent.click(screen.getByTestId('claude.status.expand'));
    expect(screen.getByTestId('task.terminal')).toHaveAttribute('data-detailed', 'true');
  });

  it('waits for the main session with the start lines, the protocol and the docked input', async () => {
    const t = await taskWorld();
    await taskPage(t, { session: null, task: { main_session_id: null } });
    expect(await screen.findByTestId('terminal.start')).toBeInTheDocument();
    expect(screen.getByTestId('task.terminal.protocol')).toBeInTheDocument();
    expect(screen.getByTestId('terminal.input')).toBeInTheDocument();
  });

  it('shows the load failure of the protocol with a working "Try again" and the loading text', async () => {
    const t = await taskWorld();
    await taskPage(t, { session: null, task: { main_session_id: null } });
    act(() => setLoad(t.store, TASK, 'error', 'unavailable'));
    const failure = screen.getByTestId('chat.error');
    expect(failure).toHaveAttribute('data-code', 'unavailable');
    expect(failure).toHaveAttribute('role', 'alert');
    expect(failure).toHaveStyle({ color: THEME.brightRed });
    fireEvent.click(screen.getByTestId('chat.reload'));
    await waitFor(() => expect(screen.queryByTestId('chat.error')).toBeNull());
    act(() => setLoad(t.store, TASK, 'loading'));
    expect(screen.getByTestId('chat.empty')).toHaveTextContent('Loading the chat…');
  });

  it('shows nothing for a task that is not loaded', async () => {
    const t = await taskWorld();
    mount(t, [{ path: '/', element: <TerminalTab orgId={t.org} taskId="not-loaded" /> }], '/');
    expect(screen.queryByTestId('task.terminal')).toBeNull();
  });

  it('reads an ended local session of KONZEPT E-47 like any other: its text log, and prompts for writers', async () => {
    // the local session is removed (ADR-484): an old row may still name `local_session`, its stored messages read as
    // prompts, and a writer's prompt starts the task again on the platform
    const t = await taskWorld();
    await taskPage(t, {
      session: { state: 'failed', state_reason: 'local_session_removed', local_session: true, triggered_by: t.me.id },
    });
    await waitFor(() => expect(screen.getByTestId('terminal.input')).toBeInTheDocument());
    expect(screen.queryByTestId('task.terminal.local-session')).toBeNull();
    expect(screen.queryByTestId('chat.read-only')).toBeNull();
    const field = screen.getByTestId('chat.composer.prompt');
    fireEvent.change(field, { target: { value: 'Go on in the cloud.' } });
    fireEvent.keyDown(field, { key: 'Enter' });
    await waitFor(() => expect(t.client.of(`POST /v1/tasks/${TASK}/prompts`)).toHaveLength(1));
  });
});

// jsdom lays nothing out: the protocol's scroll box (at the top of the window) gets a line of `LINE` pixels above its
// items and each item the height `heights` names for it (`LINE` by default), a visible height of `geometry.client` and
// a scroll position clamped to its range, as a browser keeps it; an item's box is where that puts it
const LINE = 40;
const geometry = { client: 200 };
const tops = new WeakMap<Element, number>();
const heights = new Map<string, number>();
const isBox = (node: HTMLElement) => node.dataset.testid === 'task.terminal.protocol';
const itemsOf = (node: Element) => [...node.querySelectorAll<HTMLElement>('li[data-key]')];
const heightOf = (item: HTMLElement) => heights.get(item.dataset.key!) ?? LINE;
const contentHeight = (node: Element) => itemsOf(node).reduce((sum, item) => sum + heightOf(item), LINE);
const originalRect = HTMLElement.prototype.getBoundingClientRect;

function rect(this: HTMLElement): DOMRect {
  if (isBox(this)) return { top: 0, bottom: geometry.client } as DOMRect;
  const box =
    this.dataset.key === undefined ? null : this.closest<HTMLElement>('[data-testid="task.terminal.protocol"]');
  if (box === null) return originalRect.call(this);
  const items = itemsOf(box);
  const above = items.slice(0, items.indexOf(this)).reduce((sum, item) => sum + heightOf(item), LINE);
  const top = above - box.scrollTop;
  return { top, bottom: top + heightOf(this) } as DOMRect;
}

/** The distance of the item showing `text` from the top of the protocol's box. */
const topOf = (protocol: HTMLElement, text: string) =>
  within(protocol).getByText(text).closest<HTMLElement>('[data-key]')!.getBoundingClientRect().top;

function installGeometry(): void {
  heights.clear();
  // the list finds the protocol as its scroll box by the style, which jsdom does not take from the classes
  const style = document.createElement('style');
  style.textContent = '[data-testid="task.terminal.protocol"] { overflow-y: auto }';
  style.dataset.geometry = '';
  document.head.append(style);
  // the list's own jump scrolls its newest row into view; the protocol's own position is what counts
  Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { configurable: true, value: () => undefined });
  Object.defineProperty(HTMLElement.prototype, 'scrollBy', {
    configurable: true,
    value(this: HTMLElement, _left: number, by: number) {
      this.scrollTop += by;
    },
  });
  Object.defineProperty(HTMLElement.prototype, 'getBoundingClientRect', { configurable: true, value: rect });
  Object.defineProperty(HTMLElement.prototype, 'scrollHeight', {
    configurable: true,
    get(this: HTMLElement) {
      return isBox(this) ? contentHeight(this) : 0;
    },
  });
  Object.defineProperty(HTMLElement.prototype, 'clientHeight', {
    configurable: true,
    get(this: HTMLElement) {
      return isBox(this) ? geometry.client : 0;
    },
  });
  Object.defineProperty(HTMLElement.prototype, 'scrollTop', {
    configurable: true,
    get(this: HTMLElement) {
      return tops.get(this) ?? 0;
    },
    set(this: HTMLElement, value: number) {
      tops.set(this, Math.max(0, Math.min(value, this.scrollHeight - this.clientHeight)));
    },
  });
}

function removeGeometry(): void {
  const names = ['scrollIntoView', 'scrollBy', 'scrollHeight', 'clientHeight', 'scrollTop', 'getBoundingClientRect'];
  for (const name of names) delete (HTMLElement.prototype as unknown as Record<string, unknown>)[name];
  document.head.querySelector('style[data-geometry]')!.remove();
}

/** `count` answers of the main session, from `from` on. */
function outputs(t: TaskWorld, count: number, from = 0) {
  return Array.from({ length: count }, (_, index) =>
    verified(t, 'session.output', { text: `Line ${from + index}` }, { session: MAIN }),
  );
}

/** The person scrolls the protocol to `top`. */
function scrollTo(protocol: HTMLElement, top: number): void {
  protocol.scrollTop = top;
  fireEvent.scroll(protocol);
}

const settle = () => act(() => new Promise<void>((resolve) => setTimeout(resolve, 0)));

/** A protocol of the lines `keys` alone, so a test names which of them come and go. */
function Lines({ keys }: { readonly keys: readonly string[] }) {
  const { box, content } = useFollowEnd();
  return (
    <div ref={box} data-testid="task.terminal.protocol">
      <div ref={content}>
        <ul>
          {keys.map((key) => (
            <li key={key} data-key={key}>
              {key}
            </li>
          ))}
        </ul>
      </div>
    </div>
  );
}

describe('the protocol opens at its newest line and follows it (pull request #1014)', () => {
  beforeEach(() => {
    geometry.client = 200;
    installGeometry();
  });
  afterEach(removeGeometry);

  it('opens at the newest line when the lines are there before it is shown', async () => {
    const t = await taskWorld();
    await taskPage(t);
    await screen.findByTestId('terminal.input');
    act(() => putEvents(t.store, t.wg, outputs(t, 12)));
    cleanup();
    // the tab shown again with the lines already in the store: at its newest line before anything else happens
    mount(t, [{ path: '/', element: <TerminalTab orgId={t.org} taskId={TASK} /> }], '/');
    const protocol = screen.getByTestId('task.terminal.protocol');
    expect(contentHeight(protocol)).toBeGreaterThan(geometry.client);
    expect(protocol.scrollTop).toBe(contentHeight(protocol) - geometry.client);
    expect(atEnd(protocol)).toBe(true);
    expect(protocol).toHaveAttribute('data-follow', 'end');
    expect(screen.queryByTestId('task.terminal.newest')).toBeNull();
  });

  it('stays at the newest line while lines arrive, also when its box changes its size', async () => {
    const t = await taskWorld();
    await taskPage(t);
    await screen.findByTestId('terminal.input');
    const protocol = screen.getByTestId('task.terminal.protocol');
    act(() => putEvents(t.store, t.wg, outputs(t, 10)));
    await waitFor(() => expect(protocol.scrollTop).toBe(contentHeight(protocol) - geometry.client));
    act(() => putEvents(t.store, t.wg, outputs(t, 5, 10)));
    await waitFor(() => expect(protocol.scrollTop).toBe(contentHeight(protocol) - geometry.client));
    // a smaller box (a window made smaller) without a new line: still at the newest line
    geometry.client = 120;
    expect(atEnd(protocol)).toBe(false);
    act(() => resized());
    expect(protocol.scrollTop).toBe(contentHeight(protocol) - geometry.client);
  });

  it('stays where the person scrolled to, offers the way back, and follows again from there', async () => {
    const t = await taskWorld();
    await taskPage(t);
    await screen.findByTestId('terminal.input');
    const protocol = screen.getByTestId('task.terminal.protocol');
    act(() => putEvents(t.store, t.wg, outputs(t, 10)));
    await waitFor(() => expect(atEnd(protocol)).toBe(true));
    // a little above the end still counts as the end
    scrollTo(protocol, contentHeight(protocol) - geometry.client - END_SLACK_PX);
    expect(protocol).toHaveAttribute('data-follow', 'end');
    expect(screen.queryByTestId('task.terminal.newest')).toBeNull();
    scrollTo(protocol, 0);
    expect(protocol).toHaveAttribute('data-follow', 'away');
    const newest = screen.getByTestId('task.terminal.newest');
    expect(newest).toHaveTextContent('↓ Jump to the latest item');
    expect(newest.tagName).toBe('BUTTON');
    // new lines do not move it
    act(() => putEvents(t.store, t.wg, outputs(t, 5, 10)));
    await settle();
    expect(within(protocol).getByText('Line 14')).toBeInTheDocument();
    expect(protocol.scrollTop).toBe(0);
    act(() => resized());
    expect(protocol.scrollTop).toBe(0);
    // the way back: at the newest line, and it follows again; the focus goes from the control, which goes away, to the
    // newest line (the list holds no rows back here, so its own jump is not there)
    expect(within(protocol).queryByTestId('chat.latest')).toBeNull();
    newest.focus();
    fireEvent.click(newest);
    expect(document.activeElement).toBe(itemsOf(protocol).at(-1));
    expect(document.activeElement).toHaveTextContent('Line 14');
    expect(protocol.scrollTop).toBe(contentHeight(protocol) - geometry.client);
    expect(protocol).toHaveAttribute('data-follow', 'end');
    expect(screen.queryByTestId('task.terminal.newest')).toBeNull();
    act(() => putEvents(t.store, t.wg, outputs(t, 3, 15)));
    await waitFor(() => expect(protocol.scrollTop).toBe(contentHeight(protocol) - geometry.client));
  });

  it('shows the rows the list holds back first when it jumps to the newest line', async () => {
    const t = await taskWorld();
    await taskPage(t);
    await screen.findByTestId('terminal.input');
    const protocol = screen.getByTestId('task.terminal.protocol');
    act(() => putEvents(t.store, t.wg, outputs(t, 260)));
    await waitFor(() => expect(within(protocol).getByText('Line 259')).toBeInTheDocument());
    // the person scrolls up twice to the oldest line shown: the list window then holds the newest rows back
    scrollTo(protocol, 0);
    readOn('chat.timeline', protocol);
    readOn('chat.timeline', protocol);
    expect(within(protocol).getByTestId('chat.timeline.newer')).toBeInTheDocument();
    expect(within(protocol).queryByText('Line 259')).toBeNull();
    scrollTo(protocol, 0);
    const newest = screen.getByTestId('task.terminal.newest');
    newest.focus();
    fireEvent.click(newest);
    expect(within(protocol).getByText('Line 259')).toBeInTheDocument();
    // the list's own jump focused its newest row
    expect(document.activeElement).toBe(itemsOf(protocol).at(-1));
    expect(document.activeElement).toHaveTextContent('Line 259');
    expect(within(protocol).queryByTestId('chat.timeline.newer')).toBeNull();
    await waitFor(() => expect(protocol.scrollTop).toBe(contentHeight(protocol) - geometry.client));
  });

  it('keeps the first line in view in its place while away: lines drawn later above it, lines loaded above it', async () => {
    const t = await taskWorld();
    await taskPage(t);
    await screen.findByTestId('terminal.input');
    const protocol = screen.getByTestId('task.terminal.protocol');
    act(() => putEvents(t.store, t.wg, outputs(t, 20, 0)));
    await waitFor(() => expect(atEnd(protocol)).toBe(true));
    // scrolled up: the line in view at the top edge, half covered
    scrollTo(protocol, 300);
    const top = topOf(protocol, 'Line 5');
    expect(top).toBeLessThan(0);
    // three lines above the view are drawn at their real height only now (no change of the DOM)
    for (const text of ['Line 0', 'Line 1', 'Line 2'])
      heights.set(within(protocol).getByText(text).closest<HTMLElement>('[data-key]')!.dataset.key!, 100);
    act(() => resized());
    expect(topOf(protocol, 'Line 5')).toBe(top);
    expect(protocol.scrollTop).toBe(480);
    // earlier lines come in above it (as a page loaded by "Load more")
    act(() =>
      putEvents(t.store, t.wg, [verified(t, 'session.output', { text: 'Earlier' }, { session: MAIN, seq: 1 })]),
    );
    expect(within(protocol).getByText('Earlier')).toBeInTheDocument();
    await waitFor(() => expect(topOf(protocol, 'Line 5')).toBe(top));
    expect(protocol.scrollTop).toBe(520);
    expect(protocol).toHaveAttribute('data-follow', 'away');
  });

  it('keeps the lines in view when the line at the top edge gets its real height, and a line that fills the view', async () => {
    const t = await taskWorld();
    await taskPage(t);
    await screen.findByTestId('terminal.input');
    const protocol = screen.getByTestId('task.terminal.protocol');
    act(() => putEvents(t.store, t.wg, outputs(t, 20, 0)));
    await waitFor(() => expect(atEnd(protocol)).toBe(true));
    const draw = (text: string, height: number) =>
      heights.set(within(protocol).getByText(text).closest<HTMLElement>('[data-key]')!.dataset.key!, height);
    // "Line 5" begins above the top edge, "Line 6" is the first line that begins in view
    scrollTo(protocol, 300);
    expect(topOf(protocol, 'Line 5')).toBeLessThan(0);
    const top = topOf(protocol, 'Line 6');
    expect(top).toBeGreaterThan(0);
    // the browser draws "Line 5" lower than its estimated height (no change of the DOM)
    draw('Line 5', LINE / 4);
    act(() => resized());
    expect(topOf(protocol, 'Line 6')).toBe(top);
    expect(protocol.scrollTop).toBe(300 - LINE * 0.75);
    // a line higher than the view, of which neither end is in view: it stays when a line above it is drawn
    draw('Line 5', geometry.client * 3);
    scrollTo(protocol, protocol.scrollTop + topOf(protocol, 'Line 5') + geometry.client);
    expect(topOf(protocol, 'Line 5')).toBe(-geometry.client);
    draw('Line 0', LINE * 2);
    act(() => resized());
    expect(topOf(protocol, 'Line 5')).toBe(-geometry.client);
  });

  it('keeps a line that begins above the view when it changes itself: a part of it opened, its text grown', async () => {
    const t = await taskWorld();
    await taskPage(t);
    await screen.findByTestId('terminal.input');
    const protocol = screen.getByTestId('task.terminal.protocol');
    act(() => putEvents(t.store, t.wg, outputs(t, 20, 0)));
    await waitFor(() => expect(atEnd(protocol)).toBe(true));
    const line = within(protocol).getByText('Line 5').closest<HTMLElement>('[data-key]')!;
    const change = (height: number) => {
      heights.set(line.dataset.key!, height);
      act(() => resized());
    };
    scrollTo(protocol, 300);
    const top = topOf(protocol, 'Line 5');
    expect(top).toBeLessThan(0);
    expect(topOf(protocol, 'Line 6')).toBeGreaterThan(0);
    // the person opens a part of it (a click changes the size alone, as `<details>` does)
    fireEvent.click(within(protocol).getByText('Line 5'));
    change(LINE * 3);
    expect(topOf(protocol, 'Line 5')).toBe(top);
    expect(protocol.scrollTop).toBe(300);
    // the next scroll notes the lines anew; its text grows without a click
    change(LINE);
    scrollTo(protocol, 300);
    heights.set(line.dataset.key!, LINE * 2);
    within(protocol).getByText('Line 5').append(document.createTextNode(' and more'));
    await settle();
    act(() => resized());
    expect(protocol.scrollTop).toBe(300);
    // so does a change of a text that stands there already
    heights.set(line.dataset.key!, LINE);
    scrollTo(protocol, 300);
    heights.set(line.dataset.key!, LINE * 2);
    within(protocol).getByText(/^Line 5/).lastChild!.nodeValue = ' and still more';
    await settle();
    expect(protocol.scrollTop).toBe(300);
    // a click in another line changes nothing about which line is held
    heights.set(line.dataset.key!, LINE);
    scrollTo(protocol, 300);
    fireEvent.click(within(protocol).getByText('Line 7'));
    const next = topOf(protocol, 'Line 6');
    change(LINE / 2);
    expect(topOf(protocol, 'Line 6')).toBe(next);
    expect(protocol.scrollTop).toBe(300 - LINE / 2);
  });

  it('takes no link of a task key for a line, and no content built late for a change of the line', async () => {
    const t = await taskWorld();
    await taskPage(t);
    await screen.findByTestId('terminal.input');
    const protocol = screen.getByTestId('task.terminal.protocol');
    act(() => putEvents(t.store, t.wg, outputs(t, 20, 0)));
    await waitFor(() => expect(atEnd(protocol)).toBe(true));
    // the same task key, a link with a `data-key` (`KeyText`), in a line above the view and in the one over its top edge
    for (const [text, top] of [
      ['Line 0', -200],
      ['Line 5', 10],
    ] as const) {
      const link = document.createElement('a');
      link.textContent = 'PAY-9';
      link.dataset.key = 'PAY-9';
      Object.defineProperty(link, 'getBoundingClientRect', { value: () => ({ top, bottom: top + 10 }) as DOMRect });
      within(protocol).getByText(text).append(link);
    }
    await settle();
    const line = within(protocol).getByText('Line 5').closest<HTMLElement>('li[data-key]')!;
    // the line over the top edge still shows its placeholder (`Near`)
    const placeholder = document.createElement('p');
    placeholder.dataset.testid = 'list.placeholder';
    line.append(placeholder);
    await settle();
    scrollTo(protocol, 300);
    expect(line.getBoundingClientRect().top).toBeLessThan(0);
    const next = topOf(protocol, 'Line 6');
    expect(next).toBeGreaterThan(0);
    act(() => resized());
    expect(protocol.scrollTop).toBe(300);
    // its content takes the place of the placeholder, in two steps as React does it, and is higher
    heights.set(line.dataset.key!, LINE * 3);
    placeholder.remove();
    line.append(document.createElement('p'));
    await settle();
    expect(topOf(protocol, 'Line 6')).toBe(next);
    expect(protocol.scrollTop).toBe(300 + LINE * 2);
    // a click on the link is one in its line, which is held then
    scrollTo(protocol, protocol.scrollTop);
    const top = line.getBoundingClientRect().top;
    fireEvent.click(within(line).getByText('PAY-9'));
    heights.set(line.dataset.key!, LINE * 4);
    act(() => resized());
    expect(line.getBoundingClientRect().top).toBe(top);
  });

  it('keeps the lines in view when older ones come in below a header that is wholly in view', async () => {
    const t = await taskWorld();
    await taskPage(t);
    await screen.findByTestId('terminal.input');
    const protocol = screen.getByTestId('task.terminal.protocol');
    act(() => putEvents(t.store, t.wg, outputs(t, 20, 0)));
    await waitFor(() => expect(atEnd(protocol)).toBe(true));
    scrollTo(protocol, LINE / 2);
    expect(itemsOf(protocol)[0]!.getBoundingClientRect()).toMatchObject({ top: LINE / 2 });
    const top = topOf(protocol, 'Line 0');
    act(() =>
      putEvents(t.store, t.wg, [verified(t, 'session.output', { text: 'Earlier' }, { session: MAIN, seq: 1 })]),
    );
    expect(itemsOf(protocol)[1]).toHaveTextContent('Earlier');
    await waitFor(() => expect(protocol.scrollTop).toBe(LINE * 1.5));
    expect(topOf(protocol, 'Line 0')).toBe(top);
  });

  it('keeps the lines in view when older ones come in below a header that is still partly in view', async () => {
    const t = await taskWorld();
    await taskPage(t);
    await screen.findByTestId('terminal.input');
    const protocol = screen.getByTestId('task.terminal.protocol');
    act(() => putEvents(t.store, t.wg, outputs(t, 20, 0)));
    await waitFor(() => expect(atEnd(protocol)).toBe(true));
    // the lower half of the header, the first item, is in view, and the first line below it
    scrollTo(protocol, LINE * 1.5);
    const header = itemsOf(protocol)[0]!;
    expect(header).toContainElement(within(protocol).getByTestId('claude.header'));
    expect(header.getBoundingClientRect()).toMatchObject({ top: -LINE / 2, bottom: LINE / 2 });
    expect(topOf(protocol, 'Line 0')).toBe(LINE / 2);
    act(() =>
      putEvents(t.store, t.wg, [verified(t, 'session.output', { text: 'Earlier' }, { session: MAIN, seq: 1 })]),
    );
    expect(itemsOf(protocol)[1]).toHaveTextContent('Earlier');
    await waitFor(() => expect(protocol.scrollTop).toBe(LINE * 2.5));
    expect(topOf(protocol, 'Line 0')).toBe(LINE / 2);
    // new lines at the end part nothing
    act(() => putEvents(t.store, t.wg, outputs(t, 3, 20)));
    await settle();
    expect(protocol.scrollTop).toBe(LINE * 2.5);
  });

  it('keeps the lines in view when older ones come in below and between several rows above the loaded lines', async () => {
    const t = await taskWorld();
    // the header and two stops of the session stand above the loaded lines, whatever page is loaded
    const stop = (seq: number, state: string, at: string) => ({ seq, state, reason: null, at, received_at: at });
    await taskPage(t, {
      transitions: [stop(1, 'suspended', '2026-11-21T12:00:01.000Z'), stop(2, 'stopped', '2026-11-21T12:00:03.000Z')],
    });
    await screen.findByTestId('terminal.input');
    const protocol = screen.getByTestId('task.terminal.protocol');
    act(() => putEvents(t.store, t.wg, outputs(t, 20, 0)));
    await waitFor(() => expect(atEnd(protocol)).toBe(true));
    expect(itemsOf(protocol)[3]).toHaveTextContent('Line 0');
    // the header is half in view, both stops and the first line are wholly in view
    scrollTo(protocol, LINE * 1.5);
    const top = topOf(protocol, 'Line 0');
    expect(top).toBe(LINE * 2.5);
    const earlier = (text: string, seq: number, ts: string) =>
      verified(t, 'session.output', { text }, { session: MAIN, seq, ts });
    act(() =>
      putEvents(t.store, t.wg, [
        earlier('Between the stops', 1, '2026-11-21T12:00:02.000Z'),
        earlier('Below the stops', 2, '2026-11-21T12:00:04.000Z'),
      ]),
    );
    expect(itemsOf(protocol)[2]).toHaveTextContent('Between the stops');
    expect(itemsOf(protocol)[4]).toHaveTextContent('Below the stops');
    await waitFor(() => expect(protocol.scrollTop).toBe(LINE * 3.5));
    expect(topOf(protocol, 'Line 0')).toBe(top);
  });

  it.each([
    ['with the header above it in view', LINE * 1.5],
    ['as the first line in view', LINE * 2],
  ])('keeps the lines in view when older calls join the first run of tool calls: %s', async (_name, place) => {
    const t = await taskWorld();
    await taskPage(t);
    await screen.findByTestId('terminal.input');
    const protocol = screen.getByTestId('task.terminal.protocol');
    const call = (options: { seq?: number }) =>
      verified(t, 'session.tool', { name: 'Read', input_summary: 'a.ts' }, { session: MAIN, ...options });
    act(() => putEvents(t.store, t.wg, [call({}), ...outputs(t, 20)]));
    await waitFor(() => expect(atEnd(protocol)).toBe(true));
    const run = itemsOf(protocol)[1]!;
    expect(run).toHaveAttribute('data-kind', 'tool-group');
    expect(itemsOf(protocol)[2]).toHaveTextContent('Line 0');
    scrollTo(protocol, place);
    const top = topOf(protocol, 'Line 0');
    // the run gets the key of its new first call, and is higher (as in the detailed transcript)
    heights.set('te1', LINE * 3);
    act(() => putEvents(t.store, t.wg, [call({ seq: 1 })]));
    expect(itemsOf(protocol)[1]!.dataset.key).toBe('te1');
    expect(run).not.toBeInTheDocument();
    expect(itemsOf(protocol)[2]).toHaveTextContent('Line 0');
    await waitFor(() => expect(protocol.scrollTop).toBe(place + LINE * 2));
    expect(topOf(protocol, 'Line 0')).toBe(top);
  });

  it.each([
    ['the header partly in view', LINE * 1.5],
    ['the run in view after the correction', LINE / 2],
  ])('holds the line below a run that is drawn late, and the line in view after a scroll: %s', async (_name, place) => {
    const t = await taskWorld();
    await taskPage(t);
    await screen.findByTestId('terminal.input');
    const protocol = screen.getByTestId('task.terminal.protocol');
    // a second holder in the browser would move the box as well
    expect(protocol).toHaveClass('[overflow-anchor:none]');
    const call = (options: { seq?: number }) =>
      verified(t, 'session.tool', { name: 'Read', input_summary: 'a.ts' }, { session: MAIN, ...options });
    act(() => putEvents(t.store, t.wg, [call({}), ...outputs(t, 20)]));
    await waitFor(() => expect(atEnd(protocol)).toBe(true));
    scrollTo(protocol, place);
    const top = topOf(protocol, 'Line 0');
    // the hold ends some time after the last correction: that time does not pass by itself here
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    // the run is replaced by a row that has an estimated height until it is drawn
    heights.set('te1', LINE * 2);
    act(() => putEvents(t.store, t.wg, [call({ seq: 1 })]));
    await act(async () => undefined);
    expect(protocol.scrollTop).toBe(place + LINE);
    expect(settling.has(protocol)).toBe(true);
    // the scroll event of that correction comes before the row is drawn
    fireEvent.scroll(protocol);
    heights.set('te1', LINE);
    act(() => resized());
    expect(protocol.scrollTop).toBe(place);
    expect(topOf(protocol, 'Line 0')).toBe(top);
    // a further size before the scroll event of this correction: only the list holds a line
    act(() => resized());
    expect(protocol.scrollTop).toBe(place);
    // the person scrolls: from there on the first line in view is held
    scrollTo(protocol, 300);
    expect(settling.has(protocol)).toBe(false);
    heights.set('te1', LINE * 3);
    act(() => resized());
    expect(protocol.scrollTop).toBe(300 + LINE * 2);
  });

  it.each([
    ['the header wholly in view', LINE / 2],
    ['the header partly in view', LINE * 1.5],
    ['the run as the first line in view', LINE * 2],
    ['the run over the top edge', LINE * 2.5],
  ])('opens a run that older calls just joined in its place: %s', async (_name, place) => {
    const t = await taskWorld();
    await taskPage(t);
    await screen.findByTestId('terminal.input');
    const protocol = screen.getByTestId('task.terminal.protocol');
    const call = (options: { seq?: number }) =>
      verified(t, 'session.tool', { name: 'Read', input_summary: 'a.ts' }, { session: MAIN, ...options });
    act(() => putEvents(t.store, t.wg, [call({}), ...outputs(t, 20)]));
    await waitFor(() => expect(atEnd(protocol)).toBe(true));
    scrollTo(protocol, place);
    // the new row is as high as the old one: the box does not move, and no scroll event comes
    act(() => putEvents(t.store, t.wg, [call({ seq: 1 })]));
    await settle();
    const run = itemsOf(protocol)[1]!;
    expect(run.dataset.key).toBe('te1');
    expect(protocol.scrollTop).toBe(place);
    const top = run.getBoundingClientRect().top;
    fireEvent.click(run);
    heights.set('te1', LINE * 5);
    act(() => resized());
    expect(run.getBoundingClientRect().top).toBe(top);
    expect(protocol.scrollTop).toBe(place);
  });

  it.each([
    [
      'an answer above a prompt written during its turn',
      (t: TaskWorld) => [
        verified(t, 'session.output', { text: 'First answer', turn: 1 }, { session: MAIN }),
        verified(t, 'prompt', { text: 'Below it' }),
      ],
      (t: TaskWorld) => verified(t, 'session.output', { text: 'Came in', turn: 1 }, { session: MAIN }),
      'Came in',
      'Below it',
    ],
    [
      'the line of a finished turn above a later row',
      (t: TaskWorld) => [
        verified(t, 'prompt', { text: 'A question' }),
        verified(t, 'session.output', { text: 'Its answer' }, { session: MAIN }),
        verified(t, 'session.status', { state: 'failed' }, { session: MAIN }),
      ],
      (t: TaskWorld) => verified(t, 'prompt', { text: 'The next question' }),
      'Worked for',
      'failed',
    ],
  ])('keeps the lines in view when newer ones come in between them: %s', async (_name, rows, next, came, below) => {
    const t = await taskWorld();
    await taskPage(t);
    await screen.findByTestId('terminal.input');
    const protocol = screen.getByTestId('task.terminal.protocol');
    act(() => putEvents(t.store, t.wg, [...outputs(t, 20), ...rows(t)]));
    await waitFor(() => expect(atEnd(protocol)).toBe(true));
    const last = itemsOf(protocol).length - 1;
    expect(itemsOf(protocol)[last]).toHaveTextContent(below);
    // away from the end, and the last row still in view
    scrollTo(protocol, contentHeight(protocol) - geometry.client - 30);
    const place = protocol.scrollTop;
    expect(protocol).toHaveAttribute('data-follow', 'away');
    expect(itemsOf(protocol)[last]!.getBoundingClientRect().top).toBeLessThan(geometry.client);
    act(() => putEvents(t.store, t.wg, [next(t)]));
    await settle();
    expect(itemsOf(protocol)[last]).toHaveTextContent(came);
    expect(itemsOf(protocol)[last + 1]).toHaveTextContent(below);
    expect(protocol.scrollTop).toBe(place);
  });

  it('lets go of a line that is no longer shown, and of none when no line is in view', async () => {
    const t = await taskWorld();
    await taskPage(t);
    await screen.findByTestId('terminal.input');
    const protocol = screen.getByTestId('task.terminal.protocol');
    act(() => putEvents(t.store, t.wg, outputs(t, 160, 0)));
    await waitFor(() => expect(within(protocol).getByText('Line 159')).toBeInTheDocument());
    // away at the top: its first line is the anchor; new lines slide the full list window over it
    scrollTo(protocol, 0);
    const first = itemsOf(protocol)[0]!.dataset.key!;
    act(() => putEvents(t.store, t.wg, outputs(t, 5, 160)));
    await waitFor(() => expect(within(protocol).getByText('Line 164')).toBeInTheDocument());
    await settle();
    expect(itemsOf(protocol).some((item) => item.dataset.key === first)).toBe(false);
    expect(protocol.scrollTop).toBe(0);
    act(() => resized());
    expect(protocol.scrollTop).toBe(0);
    cleanup();
    // a protocol without lines and taller than its box, scrolled away: nothing to keep, nothing moves
    const empty = await taskWorld();
    geometry.client = 10;
    await taskPage(empty, { session: null, task: { main_session_id: null } });
    const box = screen.getByTestId('task.terminal.protocol');
    expect(itemsOf(box)).toHaveLength(0);
    scrollTo(box, 0);
    expect(box).toHaveAttribute('data-follow', 'away');
    act(() => resized());
    expect(box.scrollTop).toBe(0);
    // the way back without a line to focus: the control goes, nothing breaks
    fireEvent.click(screen.getByTestId('task.terminal.newest'));
    expect(box).toHaveAttribute('data-follow', 'end');
    expect(screen.queryByTestId('task.terminal.newest')).toBeNull();
  });

  it('holds its line over a moment without any of the lines in view, and the next one that stays when it goes', async () => {
    const a = Array.from({ length: 10 }, (_, index) => `a${index}`);
    const view = render(<Lines keys={a} />);
    const protocol = screen.getByTestId('task.terminal.protocol');
    const show = async (keys: readonly string[]) => {
      view.rerender(<Lines keys={keys} />);
      await settle();
    };
    // "a0" lies over the top edge, "a1" is the first line that begins in view
    scrollTo(protocol, LINE * 1.5);
    expect(topOf(protocol, 'a1')).toBe(LINE / 2);
    // none of the lines in view is there: nothing moves, and the line is still the held one when it comes back
    await show(a.map((key) => `b${key}`));
    expect(protocol.scrollTop).toBe(LINE * 1.5);
    await show(['n0', 'n1', ...a]);
    expect(topOf(protocol, 'a1')).toBe(LINE / 2);
    // the line over the top edge goes: the held one stays in its place
    await show(['n0', 'n1', ...a.slice(1)]);
    expect(topOf(protocol, 'a1')).toBe(LINE / 2);
    // a line that begins right at the top edge, with none over it: held as the lines come in above it
    scrollTo(protocol, LINE);
    expect(topOf(protocol, 'n0')).toBe(0);
    act(() => resized());
    expect(topOf(protocol, 'n0')).toBe(0);
    await show(['m', 'n0', 'n1', ...a.slice(1)]);
    expect(topOf(protocol, 'n0')).toBe(0);
    // it goes: the next one that stays keeps its place
    await show(['m', 'n1', ...a.slice(1)]);
    expect(topOf(protocol, 'n1')).toBe(LINE);
  });
});

describe('the protocol in the page frame and over the whole window (pull request #1014)', () => {
  it('says in the status line that Esc leaves full screen there, in both languages and for readers', async () => {
    const t = await taskWorld();
    await taskPage(t);
    await screen.findByTestId('terminal.input');
    const status = screen.getByTestId('claude.status');
    expect(status).toHaveTextContent(/^⏵⏵ don't ask on · esc to interrupt · ctrl\+o to expand$/);
    fireEvent.click(screen.getByTestId('task.fullscreen'));
    expect(status).toHaveTextContent(/^⏵⏵ don't ask on · esc to exit full screen · ctrl\+o to expand$/);
    expect(screen.queryByTestId('claude.status.interrupt')).toBeNull();
    // a reader has no mode before it
    act(() => t.store.update('me', (me) => ({ ...me, userId: 'reader' })));
    expect(screen.getByTestId('claude.status')).toHaveTextContent(/^esc to exit full screen · ctrl\+o to expand$/);
    fireEvent.keyDown(window, { key: 'Escape' });
    expect(screen.getByTestId('claude.status')).toHaveTextContent(/^ctrl\+o to expand$/);
    cleanup();
    const de = await taskWorld();
    await taskPage(de, { locale: 'de' });
    await screen.findByTestId('terminal.input');
    fireEvent.click(screen.getByTestId('task.fullscreen'));
    expect(screen.getByTestId('claude.status.full')).toHaveTextContent(/^· esc beendet Vollbild$/);
  });

  const height = () => `${Math.max(MIN_HEIGHT_PX, Math.floor(window.innerHeight))}px`;

  it('fills the height left in the frame, goes full screen on request and back with the button or Esc', async () => {
    const t = await taskWorld();
    const controls: unknown[] = [];
    t.client.on(`POST /v1/sessions/${MAIN}/control`, (body) => {
      controls.push(body);
      return {};
    });
    await taskPage(t);
    await screen.findByTestId('terminal.input');
    const page = screen.getByTestId('task.screen');
    const button = screen.getByTestId('task.fullscreen');
    expect(page).toHaveAttribute('data-frame', 'framed');
    expect(page.style.height).toBe(height());
    expect(button).toHaveTextContent('Full screen');
    expect(button).toHaveAttribute('data-full', 'false');
    expect(ownLookShown()).toBe(false);
    // over the whole window: no theme on the document while it is there
    fireEvent.click(button);
    expect(page).toHaveAttribute('data-frame', 'full');
    expect(page).toHaveClass('fixed', 'inset-0', 'theme-base');
    expect(page.style.height).toBe('');
    expect(button).toHaveTextContent('Exit full screen');
    expect(ownLookShown()).toBe(true);
    // the same button brings it back into the frame
    fireEvent.click(button);
    expect(page).toHaveAttribute('data-frame', 'framed');
    expect(page).not.toHaveClass('fixed');
    expect(page.style.height).toBe(height());
    expect(ownLookShown()).toBe(false);
    // Esc leaves full screen and does not interrupt the working session; other keys leave it as it is
    fireEvent.click(button);
    fireEvent.keyDown(window, { key: 'a' });
    expect(page).toHaveAttribute('data-frame', 'full');
    fireEvent.keyDown(screen.getByTestId('chat.composer.prompt'), { key: 'Escape' });
    expect(page).toHaveAttribute('data-frame', 'framed');
    expect(ownLookShown()).toBe(false);
    await settle();
    expect(controls).toEqual([]);
    // in the frame Esc interrupts, as before
    fireEvent.keyDown(window, { key: 'Escape' });
    await waitFor(() => expect(controls).toEqual([{ action: 'interrupt' }]));
    expect(page).toHaveAttribute('data-frame', 'framed');
  });

  it('follows the window: a new size, a banner above it, a smaller window', async () => {
    const t = await taskWorld();
    await taskPage(t);
    const page = screen.getByTestId('task.screen');
    const inner = window.innerHeight;
    try {
      window.innerHeight = 700;
      fireEvent(window, new Event('resize'));
      expect(page.style.height).toBe('700px');
      window.innerHeight = 650;
      act(() => resized());
      expect(page.style.height).toBe('650px');
      window.innerHeight = 100;
      fireEvent(window, new Event('resize'));
      expect(page.style.height).toBe(`${MIN_HEIGHT_PX}px`);
    } finally {
      window.innerHeight = inner;
    }
  });

  it('takes the height below its top and above the bottom navigation or keyboard of the shell', () => {
    const shell = document.createElement('div');
    shell.dataset.testid = 'shell.layout';
    const node = document.createElement('main');
    shell.append(node);
    document.body.append(shell);
    vi.spyOn(node, 'getBoundingClientRect').mockReturnValue({ top: 100 } as DOMRect);
    try {
      expect(fillHeight(node)).toBe(window.innerHeight - 100);
      shell.style.paddingBottom = '56px';
      expect(fillHeight(node)).toBe(window.innerHeight - 156);
      // outside the shell nothing is taken off below
      document.body.append(node);
      expect(fillHeight(node)).toBe(window.innerHeight - 100);
    } finally {
      shell.remove();
      node.remove();
    }
  });
});

describe('session screen', () => {
  async function sessionPage(t: TaskWorld, path: string) {
    return mount(t, [{ path: '/o/:org/s/:session', element: <SessionScreen /> }], path);
  }

  it('opens on the session chat (its text protocol), shows the subagent title and the children', async () => {
    const t = await taskWorld();
    const child = sessionRow(t, {
      session_id: 'child-1',
      parent_session_id: MAIN,
      depth: 1,
      model_id: 'm',
      created_at: '2026-11-21T12:00:02.000Z',
    });
    t.client.on('GET /v1/sessions/child-1', () => ({ session: child, transitions: [], children: [] }));
    t.client.on(`GET /v1/tasks/${TASK}/sessions`, () => ({ sessions: [], next_before: null, total: 0 }));
    t.client.on(`GET /v1/tasks/${TASK}`, () => ({
      task: taskRow(t),
      sessions: [
        { session: sessionRow(t), transitions: [] },
        { session: child, transitions: [] },
      ],
    }));
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => {
      throw new HubError('unavailable', 503);
    });
    const { router } = await sessionPage(t, `/o/${t.org}/s/child-1`);
    expect(screen.getByTestId('session.loading')).toHaveTextContent('Loading the session…');
    // the design's head: the task's title, the session's name and who started it as its sub-line
    expect(await screen.findByTestId('session.title')).toHaveTextContent('Subagent 1');
    expect(screen.getByTestId('session.started-by')).toHaveTextContent('started by the main session');
    expect(screen.getByRole('heading', { level: 1 })).toHaveAttribute('data-testid', 'session.task-title');
    // the tabs of the prototype: Chat, Subagents, Browser, Details
    const tabs = screen.getAllByTestId(/^session\.tabs\.[a-z]+$/).map((tab) => tab.dataset.testid);
    expect(tabs).toEqual([
      'session.tabs.chat',
      'session.tabs.children',
      'session.tabs.browser',
      'session.tabs.details',
    ]);
    expect(screen.getByTestId('session.tabs.children')).toHaveTextContent('Subagents');
    expect(screen.getByTestId('session.tabs.chat')).toHaveAttribute('aria-current', 'page');
    expect(await screen.findByTestId('chat.empty')).toHaveTextContent('This session has no output yet.');
    act(() =>
      putEvents(t.store, t.wg, [
        verified(t, 'session.output', { text: 'mine' }, { session: 'child-1' }),
        verified(t, 'session.output', { text: 'not mine' }, { session: MAIN }),
      ]),
    );
    expect(screen.getAllByTestId('chat.output')).toHaveLength(1);
    fireEvent.click(screen.getByTestId('session.tabs.children'));
    expect(await screen.findByTestId('session.children.empty')).toBeInTheDocument();
    // the tab "Details": the session's whole ID in the monospace and its start
    fireEvent.click(screen.getByTestId('session.tabs.details'));
    expect(screen.getByTestId('session.facts.id')).toHaveTextContent('child-1');
    expect(screen.getByTestId('session.facts.started.time')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('session.back'));
    expect(router.state.location.pathname).toBe(`/o/${t.org}/t/${TASK}`);
  });

  it('opens an old link to the former terminal tab on the chat (KONZEPT E-46)', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/sessions/${MAIN}`, () => ({ session: sessionRow(t), transitions: [], children: [] }));
    t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task: taskRow(t), sessions: [] }));
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null, next_after: null, head: 0 }));
    await sessionPage(t, `/o/${t.org}/s/${MAIN}?tab=terminal`);
    expect(await screen.findByTestId('session.tabs.chat')).toHaveAttribute('aria-current', 'page');
    expect(screen.queryByTestId('session.tabs.terminal')).toBeNull();
    expect(await screen.findByTestId('chat.empty')).toHaveTextContent('This session has no output yet.');
  });

  it('lists the children of a main session and shows a load failure', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/sessions/${MAIN}`, () => ({ session: sessionRow(t), children: ['c'] }));
    t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task: taskRow(t), sessions: [] }));
    const { router } = await sessionPage(t, `/o/${t.org}/s/${MAIN}?tab=children`);
    expect(await screen.findByTestId('session.title')).toHaveTextContent('Main session');
    expect(screen.queryByTestId('session.started-by')).toBeNull();
    act(() =>
      putSession(t.store, sessionRow(t, { session_id: 'c', parent_session_id: MAIN, depth: 1 }) as never, [], 0),
    );
    fireEvent.click(screen.getByTestId('session.child').querySelector('a')!);
    expect(router.state.location.pathname).toBe(`/o/${t.org}/s/c`);
    const other = await taskWorld();
    await sessionPage(other, `/o/${other.org}/s/missing`);
    expect(await screen.findByTestId('session.error')).toHaveTextContent('Not available');
  });

  it('loads a session again with "Try again" after a failure that can pass', async () => {
    const t = await taskWorld();
    let down = true;
    t.client.on(`GET /v1/sessions/${MAIN}`, () => {
      if (down) throw new HubError('unavailable', 503);
      return { session: sessionRow(t), children: [] };
    });
    t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task: taskRow(t), sessions: [] }));
    await sessionPage(t, `/o/${t.org}/s/${MAIN}`);
    const failed = await screen.findByTestId('session.error');
    down = false;
    fireEvent.click(within(failed).getByTestId('load-error.retry'));
    expect(await screen.findByTestId('session.title')).toBeInTheDocument();
  });
});
