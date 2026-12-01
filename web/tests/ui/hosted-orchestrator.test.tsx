// The hosted orchestrator screen (ADR-320): progress from the core service, routing to the real task URL on success,
// and a refusal that stays on the screen and can be retried. The core hosted service is the only mocked seam.
import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { Started, Step } from '../../src/core/agents/hosted';
import { HubError } from '../../src/core/net/signedFetch';
import { OrchestratorScreen } from '../../src/ui/screens/orchestrator/OrchestratorScreen';
import { taskWorld } from '../core/tasks/world';
import { mount } from './chat-world';

const mocks = vi.hoisted(() => ({ startHosted: vi.fn() }));
vi.mock('../../src/core/agents/hosted', async (original) => ({
  ...(await original<typeof import('../../src/core/agents/hosted')>()),
  startHosted: mocks.startHosted,
}));

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((yes, no) => {
    resolve = yes;
    reject = no;
  });
  return { promise, resolve, reject };
}

beforeEach(() => {
  mocks.startHosted.mockReset();
});

describe('OrchestratorScreen', () => {
  it('renders progress and opens the started orchestrator task', async () => {
    const t = await taskWorld();
    const taskId = '0190f000-0000-7000-8000-000000000001';
    const started = deferred<Started>();
    mocks.startHosted.mockImplementation((_env, progress: (step: Step) => void) => {
      progress('session');
      return started.promise;
    });
    const view = mount(t, [{ path: '/orchestrator', element: <OrchestratorScreen /> }], '/orchestrator');

    expect(await screen.findByTestId('hosted.progress')).toHaveAttribute('data-step', 'session');
    expect(screen.getByTestId('hosted.step')).toHaveTextContent('The session is starting');
    await act(async () => started.resolve({ orgId: t.org, taskId, sessionId: 'session' }));
    await waitFor(() => expect(view.router.state.location.pathname).toBe(`/o/${t.org}/t/${taskId}`));
  });

  it('shows a failure and starts the hosted service again on retry', async () => {
    const t = await taskWorld();
    const first = deferred<Started>();
    const second = deferred<Started>();
    let retryProgress!: (step: Step) => void;
    mocks.startHosted
      .mockReturnValueOnce(first.promise)
      .mockImplementationOnce((_env: unknown, progress: (step: Step) => void) => {
        retryProgress = progress;
        return second.promise;
      });
    mount(t, [{ path: '/orchestrator', element: <OrchestratorScreen /> }], '/orchestrator');

    await act(async () => first.reject(new HubError('unavailable', 503)));
    expect(await screen.findByTestId('hosted.error')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.queryByTestId('hosted.progress')).toBeNull();
    fireEvent.click(screen.getByTestId('hosted.retry'));
    await waitFor(() => expect(mocks.startHosted).toHaveBeenCalledTimes(2));
    act(() => retryProgress('pairing'));
    expect(screen.getByTestId('hosted.progress')).toHaveAttribute('data-step', 'pairing');
    expect(screen.getByTestId('hosted.step')).toHaveTextContent('Approving the orchestrator');
  });
});
