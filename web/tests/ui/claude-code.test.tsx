// U-WEB-ui-claude-code: the task tab "Claude Code" (KONZEPT E-43 and E-46, ADR-105) and the session detail in jsdom
// against the core task world. The tab shows the task's text protocol – prompts, outputs, tool calls, hook decisions,
// file changes, status lines – in Claude Code's look with the one docked input; there is no terminal recording, no
// terminal view and no watched terminal. The session detail opens on its chat (the text protocol of the session); an old
// link to the former tab `terminal` opens the chat as well.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { setLoad } from '../../src/core/store/slices/chat';
import { putEvents } from '../../src/core/store/slices/events';
import { putSession } from '../../src/core/store/slices/tasks';
import { SessionScreen } from '../../src/ui/screens/session/SessionScreen';
import { TaskScreen } from '../../src/ui/screens/task/TaskScreen';
import { TerminalTab } from '../../src/ui/task-tabs/terminal/TerminalTab';
import { THEME } from '../../src/ui/task-tabs/terminal/theme';
import { sessionRow, taskRow, type TaskWorld, taskWorld } from '../core/tasks/world';
import { MAIN, mount, TASK, verified } from './chat-world';

afterEach(() => vi.useRealTimers());

/** The task page on "Claude Code" (`?tab=terminal`); the hub has no events, the store gets them from the test. */
async function taskPage(
  t: TaskWorld,
  options: { session?: Record<string, unknown> | null; task?: Record<string, unknown>; search?: string } = {},
) {
  t.client.on(`GET /v1/tasks/${TASK}`, () => ({
    task: taskRow(t, options.task ?? {}),
    sessions:
      options.session === null
        ? []
        : [{ session: sessionRow(t, { state: 'working', ...options.session }), transitions: [] }],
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
    // an unknown tab opens the task too; a link that names the tab opens "Claude Code"
    await act(() => router.navigate(`/o/${t.org}/t/${TASK}?tab=nope`));
    expect(screen.getByTestId('task.tabs.details')).toHaveAttribute('aria-current', 'page');
    await act(() => router.navigate(`/o/${t.org}/t/${TASK}?tab=terminal`));
    expect(await screen.findByTestId('task.terminal')).toBeInTheDocument();
  });

  it('opens on the whole window: a slim bar, the text protocol in the dark look and one docked input', async () => {
    const t = await taskWorld();
    const { targets } = await taskPage(t);
    expect(screen.getByTestId('task.screen')).toHaveAttribute('data-layout', 'terminal');
    expect(screen.getByTestId('task.screen')).toHaveClass('fixed', 'inset-0');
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

  describe('a local session (KONZEPT E-47, ADR-308)', () => {
    const local = (t: TaskWorld, extra: Record<string, unknown> = {}) => ({
      session: { local_session: true, triggered_by: t.me.id, ...extra },
    });

    it('lets its starter write text messages here: session.input events, no prompt, refusals shown', async () => {
      const t = await taskWorld();
      await taskPage(t, local(t));
      await waitFor(() =>
        expect(screen.getByTestId('task.terminal.local-session')).toHaveAttribute('data-typing', 'true'),
      );
      const line = screen.getByTestId('task.terminal.local-session');
      expect(line).toHaveTextContent(`agent-platform local open ${MAIN}`);
      expect(line).toHaveTextContent('write to it here or in the tab Chat');
      expect(screen.getByTestId('task.terminal.protocol')).toBeInTheDocument();
      expect(screen.queryByTestId('chat.read-only')).toBeNull();
      // the one input of the tab writes text messages to the session, as the chat does (ADR-105 addendum)
      expect(screen.getByTestId('terminal.input')).toBeInTheDocument();
      expect(document.querySelectorAll('textarea')).toHaveLength(1);
      const posted: { event: { header: Record<string, unknown> } }[] = [];
      t.client.on(`POST /v1/sessions/${MAIN}/input`, (body) => {
        posted.push(body as (typeof posted)[number]);
        return { scope_seq: 3 };
      });
      const field = screen.getByTestId('chat.composer.prompt');
      fireEvent.change(field, { target: { value: 'Run the tests again.' } });
      fireEvent.keyDown(field, { key: 'Enter' });
      await waitFor(() => expect(posted).toHaveLength(1));
      expect(posted[0]!.event.header).toMatchObject({ kind: 'session.input', session: MAIN, task: TASK });
      await waitFor(() => expect(field).toHaveValue(''));
      expect(t.client.of(`POST /v1/tasks/${TASK}/prompts`)).toHaveLength(0);
      t.client.on(`POST /v1/sessions/${MAIN}/input`, () => {
        throw new HubError('input_forbidden', 403);
      });
      fireEvent.change(field, { target: { value: 'again' } });
      fireEvent.keyDown(field, { key: 'Enter' });
      expect(await screen.findByTestId('terminal.input.failure')).toHaveAttribute('data-code', 'input_forbidden');
      expect(field).toHaveValue('again');
    });

    it('says so to every other reader; prompts come back after it ended', async () => {
      const t = await taskWorld();
      await taskPage(t, local(t, { triggered_by: 'someone-else' }));
      await waitFor(() =>
        expect(screen.getByTestId('task.terminal.local-session')).toHaveAttribute('data-typing', 'false'),
      );
      expect(screen.getByTestId('task.terminal.local-session')).toHaveTextContent('only the person who started it');
      expect(screen.queryByTestId('terminal.input')).toBeNull();
      act(() =>
        putSession(
          t.store,
          sessionRow(t, { state: 'stopped', local_session: true, triggered_by: t.me.id }) as never,
          [],
          0,
        ),
      );
      // ended: the writer's prompt input is back (a prompt starts a platform session)
      await waitFor(() => expect(screen.getByTestId('terminal.input')).toBeInTheDocument());
      expect(screen.getByTestId('task.terminal.local-session')).toHaveAttribute('data-typing', 'false');
    });

    it('lets its starter write text messages in the chat: session.input events, no files, refusals shown', async () => {
      const t = await taskWorld();
      await taskPage(t, { ...local(t), search: '?tab=chat' });
      const composer = await screen.findByTestId('chat.composer');
      expect(composer).toHaveAttribute('data-local', 'true');
      expect(screen.queryByTestId('chat.composer.attach')).toBeNull();
      expect(screen.queryByTestId('chat.composer.attachments')).toBeNull();
      const prompt = screen.getByTestId('chat.composer.prompt');
      expect(prompt).toHaveAttribute('placeholder', 'Message to Claude Code on your Mac');
      const posted: { event: { header: Record<string, unknown> } }[] = [];
      t.client.on(`POST /v1/sessions/${MAIN}/input`, (body) => {
        posted.push(body as (typeof posted)[number]);
        return { scope_seq: 3 };
      });
      // blank text is not sent
      fireEvent.change(prompt, { target: { value: '   ' } });
      expect(screen.getByTestId('chat.composer.send')).toBeDisabled();
      fireEvent.change(prompt, { target: { value: 'Run the tests again.' } });
      fireEvent.click(screen.getByTestId('chat.composer.send'));
      await waitFor(() => expect(posted).toHaveLength(1));
      expect(posted[0]!.event.header).toMatchObject({ kind: 'session.input', session: MAIN, task: TASK });
      await waitFor(() => expect(prompt).toHaveValue(''));
      expect(t.client.of(`POST /v1/tasks/${TASK}/prompts`)).toHaveLength(0);
      t.client.on(`POST /v1/sessions/${MAIN}/input`, () => {
        throw new HubError('input_forbidden', 403);
      });
      fireEvent.change(prompt, { target: { value: 'again' } });
      fireEvent.click(screen.getByTestId('chat.composer.send'));
      expect(await screen.findByTestId('chat.composer.error')).toHaveAttribute('data-code', 'input_forbidden');
      expect(prompt).toHaveValue('again');
    });

    it('shows every other reader in the chat that only its starter writes', async () => {
      const t = await taskWorld();
      await taskPage(t, { ...local(t, { triggered_by: 'someone-else' }), search: '?tab=chat' });
      expect(await screen.findByTestId('chat.local-session')).toHaveTextContent(
        'only the person who started it can write here',
      );
      expect(screen.queryByTestId('chat.composer.prompt')).toBeNull();
    });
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
    expect(await screen.findByTestId('session.title')).toHaveTextContent('Subagent 1');
    const tabs = screen.getAllByTestId(/^session\.tabs\.[a-z]+$/).map((tab) => tab.dataset.testid);
    expect(tabs).toEqual(['session.tabs.chat', 'session.tabs.children', 'session.tabs.browser']);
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
    expect(screen.getByTestId('session.children.empty')).toBeInTheDocument();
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
    expect(await screen.findByTestId('session.title')).toHaveTextContent('Session');
    act(() =>
      putSession(t.store, sessionRow(t, { session_id: 'c', parent_session_id: MAIN, depth: 1 }) as never, [], 0),
    );
    fireEvent.click(screen.getByTestId('session.child').querySelector('a')!);
    expect(router.state.location.pathname).toBe(`/o/${t.org}/s/c`);
    const other = await taskWorld();
    await sessionPage(other, `/o/${other.org}/s/missing`);
    expect(await screen.findByTestId('session.error')).toHaveTextContent('Not available');
  });
});
