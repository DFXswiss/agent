// U-WEB-ui (ADR-763): the page "Orchestrator" runs one start at a time for the user's one hosted orchestrator. When
// React mounts it twice (StrictMode in development), the first start becomes stale at once: it reports nothing and
// opens nothing, and only the newest start drives the page. "Try again" also makes every earlier start stale.
import { act, configure, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { StrictMode } from 'react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { HostedStatus, Progress, Started } from '../../src/core/agents/hosted';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { I18nProvider } from '../../src/ui/i18n';
import { OrchestratorScreen } from '../../src/ui/screens/orchestrator/OrchestratorScreen';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { taskWorld } from '../core/tasks/world';
import { appStandIn } from './app-stand-in';

configure({ asyncUtilTimeout: 10_000 });

const mocks = vi.hoisted(() => ({ startHosted: vi.fn(), loadHosted: vi.fn() }));
vi.mock('../../src/core/agents/hosted', async (original) => ({
  ...(await original<typeof import('../../src/core/agents/hosted')>()),
  startHosted: mocks.startHosted,
  loadHosted: mocks.loadHosted,
}));
// the task page itself is tested with the task's tabs; here: which task the orchestrator page shows, if any
vi.mock('../../src/ui/screens/task/TaskScreen', () => ({
  TaskScreen: ({ taskId }: { taskId?: string }) => <div data-testid="hosted.task" data-task={taskId} />,
}));
// the running orchestrator's conversation is the task's chat (tested with the task's tabs): which task it shows
vi.mock('../../src/ui/task-tabs/chat/ChatTab', () => ({
  ChatTab: ({ orgId, taskId }: { orgId: string; taskId: string }) => (
    <div data-testid="hosted.chat" data-org={orgId} data-task={taskId} />
  ),
}));

const TASK = '01a22cd6-b129-723e-b1b6-1149bfc846bc';
const SESSION = '01a22cdd-9c7d-774b-b550-7da7c7bb9bee';
const ENDED: HostedStatus = {
  phase: 'ended',
  step: null,
  since: Date.parse('2026-11-30T12:00:00.000Z'),
  reason: null,
  until: null,
  resumable: true,
  promptWaiting: false,
};

interface Run {
  readonly live: () => boolean;
  readonly progress: Progress;
  readonly settle: { resolve: (value: Started) => void; reject: (error: unknown) => void };
}

async function mount(strict: boolean) {
  const t = await taskWorld();
  // `show` runs the live channel of the shown orchestrator's organization (AppSession.show); no stream here
  const show = vi.fn(() => () => undefined);
  const app = { store: t.store, tasks: t.context, client: t.client, userId: t.me.id, rootKey: 'k', prefs: {}, show };
  const router = createMemoryRouter(
    [
      { path: '/orchestrator', element: <OrchestratorScreen /> },
      { path: '/o/:org/t/:task', element: <p data-testid="task.page">task</p> },
    ],
    { initialEntries: ['/orchestrator'] },
  );
  const page = (
    <AppEnvProvider value={{ app: appStandIn(app), credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n('en')}>
        <RouterProvider router={router} />
      </I18nProvider>
    </AppEnvProvider>
  );
  render(strict ? <StrictMode>{page}</StrictMode> : page);
  return { t, router, show };
}

const runs: Run[] = [];

beforeEach(() => {
  runs.length = 0;
  mocks.startHosted.mockReset();
  mocks.loadHosted.mockReset();
  mocks.startHosted.mockImplementation(
    (env: { live: () => boolean }, progress: Progress) =>
      new Promise<Started>((resolve, reject) => runs.push({ live: env.live, progress, settle: { resolve, reject } })),
  );
});

describe('OrchestratorScreen starts', () => {
  it('runs only the newest start when the page mounts twice', async () => {
    const { t, router, show } = await mount(true);
    await waitFor(() => expect(runs).toHaveLength(2));
    const [stale, newest] = runs;
    expect(stale!.live()).toBe(false);
    expect(newest!.live()).toBe(true);
    // the stale start reports nothing and opens nothing
    act(() => stale!.progress('session', TASK, { ...ENDED, reason: 'stale_reason' }));
    expect(screen.queryByTestId('hosted.reason')).toBeNull();
    await act(async () => stale!.settle.resolve({ orgId: t.org, taskId: TASK, sessionId: SESSION }));
    expect(router.state.location.pathname).toBe('/orchestrator');
    expect(router.state.location.search).toBe('');
    expect(screen.queryByTestId('hosted.task')).toBeNull();
    expect(show).not.toHaveBeenCalled();
    // the newest one does: the running orchestrator shows at the page's own address (OrchestratorScreen, ADR-763) in the
    // DFX Work design's frame, its conversation the task's chat, without a tab of the task page
    act(() => newest!.progress('resume', TASK, ENDED));
    expect(screen.getByTestId('hosted.step')).toHaveTextContent('Continuing the orchestrator');
    await act(async () => newest!.settle.resolve({ orgId: t.org, taskId: TASK, sessionId: SESSION }));
    await waitFor(() => expect(screen.getByTestId('hosted.task-frame')).toBeInTheDocument());
    expect(screen.getByTestId('hosted.chat')).toHaveAttribute('data-task', TASK);
    expect(screen.getByTestId('hosted.chat')).toHaveAttribute('data-org', t.org);
    expect(screen.getByTestId('hosted.terminal')).toBeInTheDocument();
    expect(screen.queryByTestId('hosted.task')).toBeNull();
    expect(router.state.location.pathname).toBe('/orchestrator');
    expect(router.state.location.search).toBe('');
    expect(screen.queryByTestId('task.page')).toBeNull();
    expect(show).toHaveBeenCalledWith(t.org);
  });

  it('makes an earlier start stale on "Try again"', async () => {
    await mount(false);
    await waitFor(() => expect(runs).toHaveLength(1));
    await act(async () => runs[0]!.settle.reject(new HubError('unavailable', 0)));
    fireEvent.click(await screen.findByTestId('hosted.retry'));
    await waitFor(() => expect(runs).toHaveLength(2));
    expect(runs[0]!.live()).toBe(false);
    expect(runs[1]!.live()).toBe(true);
    expect(screen.getByTestId('hosted.progress')).toHaveAttribute('data-step', 'find');
  });
});
