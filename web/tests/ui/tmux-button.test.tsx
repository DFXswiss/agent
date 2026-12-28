// "Start tmux" of a session (KONZEPT E-56, change of 2026-12-04; 06-web.md section 5.3): every session of the Sessions
// tab that has not ended has the entry in its row menu, a subagent's as well as the main session, which follows the
// link the handler of `agent-platform window install` takes; when no handler takes the link, the row names the install
// command.
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { putSession, putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { I18nProvider } from '../../src/ui/i18n';
import { TaskScreen } from '../../src/ui/screens/task/TaskScreen';
import { NO_PANE, tmuxLink, useTmux } from '../../src/ui/task-tabs/sessions/TmuxButton';
import { HANDLER_WAIT_MS, INSTALL_COMMAND } from '../../src/ui/window-link';
import { sessionRow, taskRow, taskWorld } from '../core/tasks/world';
import { MAIN, mount, TASK } from './chat-world';

const CHILD = '0190f000-0000-7000-8000-0000000000c1';
const ENDED = '0190f000-0000-7000-8000-0000000000c2';
const SESSION = '0190f000-0000-7000-8000-0000000000c3';

/** The links followed (jsdom follows no link of another scheme; the test keeps it from trying). */
let followed: string[] = [];
const stayHere = (event: Event) => {
  event.preventDefault();
  if (event.target instanceof HTMLAnchorElement) followed.push(event.target.getAttribute('href')!);
};

beforeEach(() => {
  followed = [];
  document.addEventListener('click', stayHere);
});
afterEach(() => {
  document.removeEventListener('click', stayHere);
  vi.useRealTimers();
});

/** A row of one session with the hook's action and its hint. */
function Harness({ session = SESSION }: { readonly session?: string }) {
  const [missing, open] = useTmux();
  return (
    <div>
      <button type="button" onClick={() => open(TASK, session)} data-testid="open">
        open
      </button>
      {missing.has(session) && <span data-testid="sessions.tmux.missing">{INSTALL_COMMAND}</span>}
    </div>
  );
}

function harness(locale: 'en' | 'de' = 'en') {
  return render(
    <I18nProvider value={createI18n(locale)}>
      <Harness />
    </I18nProvider>,
  );
}

describe('the sessions tab', () => {
  it('gives every session that runs the entry in its row menu, a subagent too, and none to an ended one', async () => {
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
    const tree = await screen.findByTestId('sessions.overview');
    const node = (session: string) =>
      within(tree)
        .getAllByTestId('sessions.node')
        .find((item) => item.dataset.session === session)!;
    for (const session of [MAIN, CHILD]) {
      fireEvent.click(within(node(session)).getByTestId('sessions.menu.more'));
      const entry = within(node(session)).getByTestId('sessions.tmux');
      expect(entry).toHaveTextContent('Start tmux');
      fireEvent.click(entry);
      expect(followed.at(-1)).toBe(`dfx-agent://open?task=${TASK}&session=${session}`);
    }
    fireEvent.click(within(node(ENDED)).getByTestId('sessions.menu.more'));
    expect(within(node(ENDED)).queryByTestId('sessions.tmux')).toBeNull();
    expect(within(node(ENDED)).getByTestId('sessions.details')).toBeInTheDocument();
  });

  it('names the install command below the session whose link no handler took, and below no other', async () => {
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
    mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${TASK}?tab=sessions`);
    await screen.findByTestId('sessions.overview');
    const node = (session: string) =>
      screen.getAllByTestId('sessions.node').find((item) => item.dataset.session === session)!;
    vi.useFakeTimers();
    fireEvent.click(within(node(CHILD)).getByTestId('sessions.menu.more'));
    fireEvent.click(within(node(CHILD)).getByTestId('sessions.tmux'));
    act(() => vi.advanceTimersByTime(HANDLER_WAIT_MS));
    expect(within(node(CHILD)).getByTestId('sessions.tmux.missing')).toHaveTextContent(INSTALL_COMMAND);
    expect(within(node(MAIN)).queryByTestId('sessions.tmux.missing')).toBeNull();
  });
});

describe('useTmux', () => {
  it('links exactly the form the handler takes', () => {
    expect(tmuxLink(TASK, SESSION)).toBe(`dfx-agent://open?task=${TASK}&session=${SESSION}`);
    expect(tmuxLink('a&b', 'c d')).toBe('dfx-agent://open?task=a%26b&session=c%20d');
    expect([...NO_PANE].sort()).toEqual(['failed', 'stopped', 'stopping']);
  });

  it('names the install command when no handler took the link', () => {
    vi.useFakeTimers();
    harness();
    fireEvent.click(screen.getByTestId('open'));
    expect(followed).toEqual([tmuxLink(TASK, SESSION)]);
    expect(document.querySelector('[data-testid="sessions.tmux.link"]')).toBeNull(); // the link went with the click
    act(() => vi.advanceTimersByTime(HANDLER_WAIT_MS - 1));
    expect(screen.queryByTestId('sessions.tmux.missing')).toBeNull();
    act(() => vi.advanceTimersByTime(1));
    expect(screen.getByTestId('sessions.tmux.missing')).toHaveTextContent(INSTALL_COMMAND);
    // a later try the handler took clears the hint
    fireEvent.click(screen.getByTestId('open'));
    act(() => {
      window.dispatchEvent(new Event('blur'));
      vi.advanceTimersByTime(HANDLER_WAIT_MS);
    });
    expect(screen.queryByTestId('sessions.tmux.missing')).toBeNull();
  });

  it('says nothing when the handler took the focus or the page went to the background', () => {
    vi.useFakeTimers();
    harness();
    fireEvent.click(screen.getByTestId('open'));
    act(() => {
      window.dispatchEvent(new Event('blur'));
      vi.advanceTimersByTime(HANDLER_WAIT_MS);
    });
    expect(screen.queryByTestId('sessions.tmux.missing')).toBeNull();
    const visibility = vi.spyOn(document, 'visibilityState', 'get');
    fireEvent.click(screen.getByTestId('open'));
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

  it('starts the wait again on a second click and ends it with the table', () => {
    vi.useFakeTimers();
    const view = harness('de');
    fireEvent.click(screen.getByTestId('open'));
    act(() => vi.advanceTimersByTime(HANDLER_WAIT_MS / 2));
    fireEvent.click(screen.getByTestId('open'));
    act(() => vi.advanceTimersByTime(HANDLER_WAIT_MS / 2));
    expect(screen.queryByTestId('sessions.tmux.missing')).toBeNull(); // the first wait was ended by the second
    act(() => vi.advanceTimersByTime(HANDLER_WAIT_MS / 2));
    expect(screen.getByTestId('sessions.tmux.missing')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('open'));
    view.unmount(); // the wait ends with the table: no listener and no state update are left behind
    act(() => vi.advanceTimersByTime(HANDLER_WAIT_MS));
  });
});
