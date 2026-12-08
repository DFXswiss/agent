// U-WEB-ui (ADR-320, ADR-432 section 7): the page "Orchestrator" lists the user's hosted orchestrators (title, state,
// device, created) and does nothing else when it opens; "New orchestrator" and "Open" start one in the background with
// the progress and open its task, a refusal offers "Try again" (for the created task) and "Back to the list"; "Close"
// asks first and closes only that one; a failed load offers to load again; nothing reports after the page was left.
import { act, configure, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { Hosted, HostedEnv, HostedStatus, Progress, Started } from '../../src/core/agents/hosted';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { I18nProvider } from '../../src/ui/i18n';
import { OrchestratorScreen } from '../../src/ui/screens/orchestrator/OrchestratorScreen';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { type TaskWorld, taskWorld } from '../core/tasks/world';

configure({ asyncUtilTimeout: 10_000 });

const mocks = vi.hoisted(() => ({
  loadHosted: vi.fn(),
  startHosted: vi.fn(),
  closeHosted: vi.fn(),
  useTaskTitle: vi.fn(),
}));
vi.mock('../../src/core/agents/hosted', async (original) => ({
  ...(await original<typeof import('../../src/core/agents/hosted')>()),
  loadHosted: mocks.loadHosted,
  startHosted: mocks.startHosted,
  closeHosted: mocks.closeHosted,
}));
vi.mock('../../src/ui/pulls/hooks', async (original) => ({
  ...(await original<typeof import('../../src/ui/pulls/hooks')>()),
  useTaskTitle: mocks.useTaskTitle,
}));

const FIRST = '01a22cd6-b129-723e-b1b6-1149bfc846bc';
const SECOND = '01a22cd6-b129-7aaa-b1b6-1149bfc846bc';
const NEW = '01a22cd6-b129-7bbb-b1b6-1149bfc846bc';
const SESSION = '01a22cdd-9c7d-774b-b550-7da7c7bb9bee';
const T = Date.parse('2026-11-30T12:00:00.000Z');
const RUNNING: HostedStatus = {
  phase: 'running',
  step: null,
  since: T,
  reason: null,
  until: null,
  resumable: false,
  promptWaiting: false,
};

function hosted(t: TaskWorld, task: string, overrides: Partial<Hosted> = {}): Hosted {
  return {
    taskId: task,
    number: task === FIRST ? 1 : 2,
    orgId: t.org,
    wgId: t.wg,
    taskState: 'working',
    createdAt: T,
    session: { sessionId: SESSION, state: 'working', deviceId: t.devices[0]!.id },
    agent: { agentId: SESSION, state: 'active', lastUsedAt: T + 60_000 },
    status: RUNNING,
    ...overrides,
  };
}

/** A promise the test settles later. */
function later<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((yes, no) => {
    resolve = yes;
    reject = no;
  });
  return { promise, resolve, reject };
}

/** `startHosted` reports `step` for `task` and then waits for the returned promise. */
function starts(step: Parameters<Progress>[0], task: string) {
  const pending = later<Started>();
  let report: Progress = () => undefined;
  mocks.startHosted.mockImplementationOnce(async (_env: HostedEnv, _target: string | null, progress: Progress) => {
    report = progress;
    progress(step, task, null);
    return pending.promise;
  });
  return { ...pending, report: (...args: Parameters<Progress>) => report(...args) };
}

async function mount(locale: 'en' | 'de' = 'en') {
  const t = await taskWorld();
  const app = {
    store: t.store,
    tasks: t.context,
    client: t.client,
    userId: t.me.id,
    rootKey: 'A'.repeat(43),
    prefs: undefined,
  };
  const router = createMemoryRouter(
    [
      { path: '/orchestrator', element: <OrchestratorScreen /> },
      { path: '/o/:org/t/:task', element: <p data-testid="task.page">task page</p> },
    ],
    { initialEntries: ['/orchestrator'] },
  );
  const view = render(
    <AppEnvProvider value={{ app: app as never, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n(locale)}>
        <RouterProvider router={router} />
      </I18nProvider>
    </AppEnvProvider>,
  );
  return { t, router, view };
}

beforeEach(() => {
  for (const mock of Object.values(mocks)) mock.mockReset();
  mocks.useTaskTitle.mockImplementation((task: string) =>
    task === FIRST
      ? { status: 'verified', text: 'My first orchestrator' }
      : { status: 'verified', text: 'Orchestrator 2' },
  );
  mocks.closeHosted.mockResolvedValue(undefined);
  mocks.loadHosted.mockResolvedValue(list());
});

/** The answer of `loadHosted`. */
function list(entries: Hosted[] = [], truncated = false) {
  return { entries, truncated };
}

describe('OrchestratorScreen', () => {
  it('lists the hosted orchestrators and starts, pairs or revokes nothing when it opens', async () => {
    const t = await taskWorld();
    mocks.loadHosted.mockResolvedValue(
      list([hosted(t, FIRST), hosted(t, SECOND, { taskState: 'idle', session: null, agent: null })]),
    );
    await mount();
    const items = await screen.findAllByTestId('hosted.item');
    expect(items.map((item) => item.dataset.task)).toEqual([FIRST, SECOND]);
    const [first, second] = items;
    // the numbered name, and the sealed title only where it differs
    expect(first!.querySelector('[data-testid="hosted.item.title"]')).toHaveTextContent(/^Orchestrator$/);
    expect(first!.querySelector('[data-testid="hosted.item.sealed-title"]')).toHaveTextContent('My first orchestrator');
    expect(second!.querySelector('[data-testid="hosted.item.title"]')).toHaveTextContent('Orchestrator 2');
    expect(second!.querySelector('[data-testid="hosted.item.sealed-title"]')).toBeNull();
    expect(screen.queryByTestId('hosted.truncated')).toBeNull();
    expect(first).toHaveTextContent('Working');
    expect(first).toHaveTextContent('Device:');
    // the last use of an orchestrator's agent stands in the settings list only (every view in one place, ADR-642)
    expect(screen.queryByTestId('hosted.item.last-used')).toBeNull();
    expect(second).toHaveTextContent('Idle');
    expect(second).toHaveTextContent('Device: not assigned yet');
    expect(mocks.startHosted).not.toHaveBeenCalled();
    expect(mocks.closeHosted).not.toHaveBeenCalled();
  });

  it('says when the hub cut the list', async () => {
    const t = await taskWorld();
    mocks.loadHosted.mockResolvedValue(list([hosted(t, FIRST)], true));
    await mount();
    expect(await screen.findByTestId('hosted.truncated')).toHaveTextContent('100 newest');
    document.body.innerHTML = '';
    await mount('de');
    expect(await screen.findByTestId('hosted.truncated')).toHaveTextContent('100 neusten');
  });

  it('says when there is none, in German too, and loads again after a failure', async () => {
    await mount('de');
    expect(await screen.findByTestId('hosted.empty')).toHaveTextContent('noch keinen Orchestrator');
    expect(screen.getByTestId('hosted.new')).toHaveTextContent('Neuer Orchestrator');
    document.body.innerHTML = '';
    mocks.loadHosted.mockRejectedValueOnce(new HubError('unavailable', 503));
    await mount();
    fireEvent.click(await screen.findByTestId('hosted.reload'));
    expect(await screen.findByTestId('hosted.empty')).toBeInTheDocument();
    expect(mocks.loadHosted).toHaveBeenCalledTimes(3);
  });

  it('shows the loading state and ignores answers that come after the page was left', async () => {
    const pending = later<ReturnType<typeof list>>();
    mocks.loadHosted.mockReturnValueOnce(pending.promise);
    const { view } = await mount();
    expect(screen.getByTestId('hosted.loading')).toBeInTheDocument();
    view.unmount();
    await act(async () => pending.resolve(list()));
    const failing = later<ReturnType<typeof list>>();
    mocks.loadHosted.mockReturnValueOnce(failing.promise);
    const again = await mount();
    again.view.unmount();
    await act(async () => failing.reject(new HubError('unavailable', 503)));
  });

  it('creates a new one with the progress and opens its task', async () => {
    const { t } = await mount();
    const run = starts('session', NEW);
    fireEvent.click(await screen.findByTestId('hosted.new'));
    const [env, target] = mocks.startHosted.mock.calls[0]! as [HostedEnv, string | null];
    expect(target).toBeNull();
    expect(env.prompt).toContain('You are my orchestrator');
    expect(env.live?.()).toBe(true);
    await env.sleep(0);
    expect(await screen.findByTestId('hosted.step')).toHaveTextContent("Following the orchestrator's session");
    await act(async () => run.resolve({ orgId: t.org, taskId: NEW, sessionId: SESSION }));
    expect(await screen.findByTestId('task.page')).toBeInTheDocument();
  });

  it('opens one, tries again after a refusal (a created one by its task) and goes back to the list', async () => {
    const t = await taskWorld();
    mocks.loadHosted.mockResolvedValue(list([hosted(t, FIRST)]));
    await mount();
    mocks.startHosted.mockRejectedValueOnce(new HubError('pairing_mismatch', 0));
    fireEvent.click(await screen.findByTestId('hosted.item.open'));
    expect(mocks.startHosted.mock.calls[0]![1]).toBe(FIRST);
    expect(screen.getByTestId('hosted.progress')).toHaveAttribute('data-step', 'find');
    expect(await screen.findByTestId('hosted.error')).toHaveAttribute('data-code', 'pairing_mismatch');
    fireEvent.click(screen.getByTestId('hosted.back'));
    expect(await screen.findByTestId('hosted.list')).toBeInTheDocument();
    // "New orchestrator" fails after its task was created: "Try again" starts that task, not another new one
    const created = starts('session', NEW);
    fireEvent.click(screen.getByTestId('hosted.new'));
    expect(screen.getByTestId('hosted.progress')).toHaveAttribute('data-step', 'session');
    await act(async () => created.reject(new HubError('unavailable', 0)));
    mocks.startHosted.mockRejectedValueOnce(new HubError('unavailable', 0));
    fireEvent.click(await screen.findByTestId('hosted.retry'));
    expect(mocks.startHosted.mock.calls.at(-1)![1]).toBe(NEW);
    expect(mocks.startHosted.mock.calls.at(-1)![3]).toBe(false); // the hub listed it: nothing to ask
    expect(await screen.findByTestId('hosted.error')).toBeInTheDocument();
  });

  it('asks the hub about a task whose creation failed before it tries again', async () => {
    await mount();
    // the task was prepared and its sending failed: the hub may or may not have stored it
    const sending = starts('create', NEW);
    fireEvent.click(await screen.findByTestId('hosted.new'));
    expect(screen.getByTestId('hosted.progress')).toHaveAttribute('data-step', 'create');
    await act(async () => sending.reject(new HubError('unavailable', 0)));
    // the retry cannot read the hub's list and fails before any step: the next one still asks the hub
    mocks.startHosted.mockRejectedValueOnce(new HubError('unavailable', 0));
    fireEvent.click(await screen.findByTestId('hosted.retry'));
    expect(mocks.startHosted.mock.calls.at(-1)![1]).toBe(NEW);
    expect(mocks.startHosted.mock.calls.at(-1)![3]).toBe(true);
    await waitFor(() => expect(mocks.startHosted).toHaveBeenCalledTimes(2));
    mocks.startHosted.mockImplementationOnce(() => new Promise(() => undefined));
    fireEvent.click(await screen.findByTestId('hosted.retry'));
    expect(mocks.startHosted).toHaveBeenCalledTimes(3);
    expect(mocks.startHosted.mock.calls.at(-1)![1]).toBe(NEW);
    expect(mocks.startHosted.mock.calls.at(-1)![3]).toBe(true);
    expect(screen.getByTestId('hosted.progress')).toHaveAttribute('data-step', 'create');
  });

  it('reports nothing of a start that ends after the page was left', async () => {
    const { view } = await mount();
    const resolved = starts('create', NEW);
    fireEvent.click(await screen.findByTestId('hosted.new'));
    view.unmount();
    const env = mocks.startHosted.mock.calls[0]![0] as HostedEnv;
    expect(env.live?.()).toBe(false);
    resolved.report('session', NEW, null);
    await act(async () => resolved.resolve({ orgId: 'o', taskId: NEW, sessionId: SESSION }));
    const again = await mount();
    const rejected = starts('create', NEW);
    fireEvent.click(await screen.findByTestId('hosted.new'));
    again.view.unmount();
    await act(async () => rejected.reject(new HubError('unavailable', 0)));
  });

  it('closes one after asking, says when closing fails, and closes nothing when cancelled', async () => {
    const t = await taskWorld();
    mocks.loadHosted.mockResolvedValue(list([hosted(t, FIRST), hosted(t, SECOND)]));
    await mount();
    const [, second] = await screen.findAllByTestId('hosted.item.close');
    fireEvent.click(second!);
    expect(screen.getByTestId('hosted.close-dialog.body')).toHaveTextContent('Your other orchestrators');
    fireEvent.click(screen.getByTestId('hosted.close-dialog.cancel'));
    expect(screen.queryByTestId('hosted.close-dialog')).toBeNull();
    expect(mocks.closeHosted).not.toHaveBeenCalled();
    // a refusal stays in the dialog
    fireEvent.click(screen.getAllByTestId('hosted.item.close')[1]!);
    const pending = later<void>();
    mocks.closeHosted.mockReturnValueOnce(pending.promise);
    fireEvent.click(screen.getByTestId('hosted.close-dialog.confirm'));
    expect(await screen.findByTestId('hosted.close-dialog.busy')).toBeInTheDocument();
    await act(async () => pending.reject(new HubError('forbidden', 403)));
    expect(await screen.findByTestId('hosted.close-dialog.error')).toHaveAttribute('data-code', 'forbidden');
    // closed: the list is read again and names only the other one
    mocks.loadHosted.mockResolvedValue(list([hosted(t, FIRST)]));
    fireEvent.click(screen.getByTestId('hosted.close-dialog.confirm'));
    await waitFor(() => expect(screen.queryByTestId('hosted.close-dialog')).toBeNull());
    expect(mocks.closeHosted.mock.calls.at(-1)![1]).toBe(SECOND);
    await waitFor(() => expect(screen.getAllByTestId('hosted.item')).toHaveLength(1));
  });
});
