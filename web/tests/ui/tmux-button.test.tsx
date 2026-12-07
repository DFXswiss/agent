// The button "tmux starten" of a session (KONZEPT E-56, change of 2026-12-04; 06-web.md section 5.3): every session
// of the Sessions tab that has not ended has one, a subagent's as well as the main session, with the link the handler
// of `agent-platform window install` takes; when no handler takes the link, the row names the install command.
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { putSession, putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { I18nProvider } from '../../src/ui/i18n';
import { TaskScreen } from '../../src/ui/screens/task/TaskScreen';
import {
  HANDLER_WAIT_MS,
  INSTALL_COMMAND,
  NO_PANE,
  TmuxButton,
  tmuxLink,
} from '../../src/ui/task-tabs/sessions/TmuxButton';
import { sessionRow, taskRow, taskWorld } from '../core/tasks/world';
import { MAIN, mount, TASK } from './chat-world';

const CHILD = '0190f000-0000-7000-8000-0000000000c1';
const ENDED = '0190f000-0000-7000-8000-0000000000c2';
const SESSION = '0190f000-0000-7000-8000-0000000000c3';

/** jsdom follows no link of another scheme; the test keeps it from trying. */
const stayHere = (event: Event) => event.preventDefault();

beforeEach(() => document.addEventListener('click', stayHere));
afterEach(() => {
  document.removeEventListener('click', stayHere);
  vi.useRealTimers();
});

function button(state = 'working', locale: 'en' | 'de' = 'en') {
  return render(
    <I18nProvider value={createI18n(locale)}>
      <TmuxButton task={TASK} session={SESSION} state={state} />
    </I18nProvider>,
  );
}

describe('the sessions tab', () => {
  it('gives every session that runs its own button, a subagent too, and none to an ended one', async () => {
    const t = await taskWorld();
    const task = taskRow(t) as TaskRow;
    putTasks(t.store, [task]);
    t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task, sessions: [] }));
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
    putSession(t.store, sessionRow(t, { state: 'working' }) as never, [], 0);
    putSession(
      t.store,
      sessionRow(t, { session_id: CHILD, parent_session_id: MAIN, depth: 1, state: 'idle' }) as never,
      [],
      0,
    );
    putSession(
      t.store,
      sessionRow(t, { session_id: ENDED, parent_session_id: MAIN, depth: 1, state: 'stopped' }) as never,
      [],
      0,
    );
    mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${TASK}?tab=sessions`);
    const tree = await screen.findByTestId('sessions.tree');
    const node = (session: string) =>
      within(tree)
        .getAllByTestId('sessions.node')
        .find((item) => item.dataset.session === session)!;
    for (const session of [MAIN, CHILD]) {
      const link = within(node(session)).getByTestId('sessions.tmux');
      expect(link).toHaveAttribute('href', `dfx-agent://open?task=${TASK}&session=${session}`);
      expect(link).toHaveTextContent('Start tmux');
      // outside the row's link to the session detail: no link inside a link
      expect(link.closest('[data-testid="sessions.link"]')).toBeNull();
    }
    expect(within(node(ENDED)).queryByTestId('sessions.tmux')).toBeNull();
  });
});

describe('TmuxButton', () => {
  it('links exactly the form the handler takes', () => {
    expect(tmuxLink(TASK, SESSION)).toBe(`dfx-agent://open?task=${TASK}&session=${SESSION}`);
    expect(tmuxLink('a&b', 'c d')).toBe('dfx-agent://open?task=a%26b&session=c%20d');
    expect([...NO_PANE].sort()).toEqual(['failed', 'stopped', 'stopping']);
  });

  it('names the install command when no handler took the link', () => {
    vi.useFakeTimers();
    button();
    expect(screen.getByTestId('sessions.tmux')).toHaveAttribute('title', expect.stringContaining('Terminal'));
    fireEvent.click(screen.getByTestId('sessions.tmux'));
    act(() => vi.advanceTimersByTime(HANDLER_WAIT_MS - 1));
    expect(screen.queryByTestId('sessions.tmux.missing')).toBeNull();
    act(() => vi.advanceTimersByTime(1));
    expect(screen.getByTestId('sessions.tmux.missing')).toHaveTextContent(INSTALL_COMMAND);
  });

  it('says nothing when the handler took the focus or the page went to the background', () => {
    vi.useFakeTimers();
    button();
    fireEvent.click(screen.getByTestId('sessions.tmux'));
    act(() => {
      window.dispatchEvent(new Event('blur'));
      vi.advanceTimersByTime(HANDLER_WAIT_MS);
    });
    expect(screen.queryByTestId('sessions.tmux.missing')).toBeNull();
    const visibility = vi.spyOn(document, 'visibilityState', 'get');
    fireEvent.click(screen.getByTestId('sessions.tmux'));
    act(() => {
      visibility.mockReturnValue('visible');
      document.dispatchEvent(new Event('visibilitychange'));
    });
    act(() => {
      visibility.mockReturnValue('hidden');
      document.dispatchEvent(new Event('visibilitychange'));
      vi.advanceTimersByTime(HANDLER_WAIT_MS);
    });
    expect(screen.queryByTestId('sessions.tmux.missing')).toBeNull();
  });

  it('starts the wait again on a second click and ends it with the row', () => {
    vi.useFakeTimers();
    const view = button('idle', 'de');
    expect(screen.getByTestId('sessions.tmux')).toHaveTextContent('tmux starten');
    fireEvent.click(screen.getByTestId('sessions.tmux'));
    act(() => vi.advanceTimersByTime(HANDLER_WAIT_MS / 2));
    fireEvent.click(screen.getByTestId('sessions.tmux'));
    act(() => vi.advanceTimersByTime(HANDLER_WAIT_MS / 2));
    expect(screen.queryByTestId('sessions.tmux.missing')).toBeNull(); // the first wait was ended by the second
    act(() => vi.advanceTimersByTime(HANDLER_WAIT_MS / 2));
    expect(screen.getByTestId('sessions.tmux.missing')).toHaveTextContent(
      `Kein Terminal aufgegangen? Einmal auf dem Mac im Terminal ausführen: ${INSTALL_COMMAND}`,
    );
    fireEvent.click(screen.getByTestId('sessions.tmux'));
    view.unmount(); // the wait ends with the row: no listener and no state update are left behind
    act(() => vi.advanceTimersByTime(HANDLER_WAIT_MS));
    button('stopping');
    expect(screen.queryByTestId('sessions.tmux')).toBeNull();
  });
});
