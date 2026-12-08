// U-WEB-ui (ADR-320 sections 1 and 1a, ADR-432 section 7): a start of one of the user's hosted orchestrators ("Open")
// shows the state the hub computes - starting with its real step, paused with the reason in plain words, since when and
// when it continues, "Continue now" where a resume is possible - and never "Starting" for a session that does not
// start; a held start follows the status of its orchestrator live and goes on by itself once it can; a refusal offers
// "Try again"; a start that runs opens the orchestrator's task.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { act, configure, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Held, Hosted, HostedStatus, Progress } from '../../src/core/agents/hosted';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { I18nProvider } from '../../src/ui/i18n';
import {
  goesOn,
  HELD_POLL_MS,
  OrchestratorScreen,
  OWN_REASONS,
} from '../../src/ui/screens/orchestrator/OrchestratorScreen';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { taskWorld } from '../core/tasks/world';
import { WEB_DIR } from '../helpers';

configure({ asyncUtilTimeout: 10_000 });

const mocks = vi.hoisted(() => ({ startHosted: vi.fn(), loadHosted: vi.fn(), useTaskTitle: vi.fn() }));
vi.mock('../../src/core/agents/hosted', async (original) => ({
  ...(await original<typeof import('../../src/core/agents/hosted')>()),
  startHosted: mocks.startHosted,
  loadHosted: mocks.loadHosted,
}));
vi.mock('../../src/ui/pulls/hooks', async (original) => ({
  ...(await original<typeof import('../../src/ui/pulls/hooks')>()),
  useTaskTitle: mocks.useTaskTitle,
}));

const ORG = '01a20964-2442-7c23-b94c-42cbc7f9d1fe';
const TASK = '01a23640-0acc-7a10-bd28-7c9c4c0abcfb';
const SINCE = Date.parse('2026-12-02T12:56:03.000Z');
const UNTIL = Date.parse('2026-12-02T17:50:00.000Z');

function status(overrides: Partial<HostedStatus> = {}): HostedStatus {
  return {
    phase: 'paused',
    step: null,
    since: SINCE,
    reason: null,
    until: null,
    resumable: false,
    promptWaiting: false,
    ...overrides,
  };
}

/** The orchestrator the page lists, with `current` as the hub's status. */
function entry(current: HostedStatus = status({ phase: 'running' })): Hosted {
  return {
    taskId: TASK,
    number: 1,
    orgId: ORG,
    wgId: ORG,
    taskState: 'working',
    createdAt: SINCE,
    session: null,
    agent: null,
    status: current,
  };
}

/** The answer of `loadHosted` that lists `entries`. */
const list = (...entries: Hosted[]) => ({ entries, truncated: false });

const catalog = (locale: string): Record<string, string> =>
  JSON.parse(readFileSync(join(WEB_DIR, `src/core/i18n/lazy/hosted.${locale}.json`), 'utf8')) as Record<string, string>;
const enumOf = (name: string): Record<string, unknown> =>
  JSON.parse(readFileSync(join(WEB_DIR, `../contracts/enums/${name}`), 'utf8')) as Record<string, unknown>;

const QUOTA = status({ reason: 'model_quota_exhausted', until: UNTIL });

/** The page with the listed orchestrator, after "Open". */
async function show(locale: 'de' | 'en' = 'de') {
  const t = await taskWorld();
  const app = { store: t.store, tasks: t.context, client: t.client, userId: t.me.id, rootKey: 'k', prefs: {} };
  const router = createMemoryRouter(
    [
      { path: '/orchestrator', element: <OrchestratorScreen /> },
      { path: '/o/:org/t/:task', element: <p data-testid="task.page">task</p> },
    ],
    { initialEntries: ['/orchestrator'] },
  );
  render(
    <AppEnvProvider value={{ app: app as never, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n(locale)}>
        <RouterProvider router={router} />
      </I18nProvider>
    </AppEnvProvider>,
  );
  fireEvent.click(await screen.findByTestId('hosted.item.open'));
  return router;
}

beforeEach(() => {
  mocks.startHosted.mockReset();
  mocks.loadHosted.mockReset();
  mocks.useTaskTitle.mockReset();
  mocks.useTaskTitle.mockReturnValue({ status: 'verified', text: 'Orchestrator' });
  mocks.loadHosted.mockResolvedValue(list(entry()));
});

afterEach(() => {
  vi.useRealTimers();
});

describe('OrchestratorScreen', () => {
  it('shows the real step of a start and opens the task once it runs', async () => {
    let finish: (value: unknown) => void = () => undefined;
    mocks.startHosted.mockImplementation(
      async (
        env: { resume: string; live: () => boolean; sleep: (ms: number) => Promise<void> },
        target: string | null,
        progress: Progress,
      ) => {
        expect(target).toBe(TASK);
        expect(env.resume).toContain('Orchestrator');
        expect(env.live()).toBe(true);
        await env.sleep(1);
        progress('find', TASK, null);
        progress('session', TASK, status({ phase: 'starting', step: 'vm_assigning', reason: 'capacity_exhausted' }));
        return new Promise((resolve) => (finish = resolve));
      },
    );
    const router = await show();
    await waitFor(() => expect(screen.getByTestId('hosted.phase')).toHaveAttribute('data-phase', 'starting'));
    expect(screen.getByTestId('hosted.phase')).toHaveTextContent('Orchestrator wird gestartet …');
    expect(screen.getByTestId('hosted.step')).toHaveTextContent('Die Sitzung des Orchestrators wird verfolgt');
    expect(screen.getByTestId('hosted.state.step')).toHaveTextContent('Eine virtuelle Maschine wird zugeteilt');
    // the error catalog's words, as the session and countdown views say them
    expect(screen.getByTestId('hosted.reason')).toHaveTextContent('Wartet auf ein freies Gerät: Kein Ausführungsgerät');
    expect(screen.getByTestId('hosted.since')).toHaveTextContent('Seit');
    await act(async () => finish({ orgId: ORG, taskId: TASK, sessionId: 's' }));
    await waitFor(() => expect(screen.getByTestId('task.page')).toBeVisible());
    expect(router.state.location.search).toBe('?tab=terminal');
  });

  it('says why a paused orchestrator waits and until when, without "Starting" and without a resume', async () => {
    mocks.startHosted.mockImplementation(async (_env: unknown, _target: unknown, progress: Progress) => {
      progress('session', TASK, QUOTA);
      return { held: QUOTA, resumed: false } satisfies Held;
    });
    await show();
    await waitFor(() => expect(screen.getByTestId('hosted.held')).toBeVisible());
    expect(screen.getByTestId('hosted.phase')).toHaveTextContent('Der Orchestrator ist pausiert');
    expect(screen.getByTestId('hosted.reason')).toHaveTextContent('Modellkontingent erschöpft');
    expect(screen.getByTestId('hosted.until')).toHaveTextContent('Setzt um');
    expect(screen.getByTestId('hosted.screen')).not.toHaveTextContent('wird gestartet');
    expect(screen.queryByTestId('hosted.step')).toBeNull();
    expect(screen.queryByTestId('hosted.resume')).toBeNull();
    // a held start goes back to the list on request
    fireEvent.click(screen.getByTestId('hosted.back'));
    await waitFor(() => expect(screen.getByTestId('hosted.list')).toBeVisible());
  });

  it('follows a held start live and goes on by itself once the pause can end', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    mocks.startHosted.mockResolvedValueOnce({ held: QUOTA, resumed: false });
    mocks.startHosted.mockImplementation(() => new Promise(() => undefined));
    mocks.loadHosted
      .mockResolvedValueOnce(list(entry())) // the list the page opens with
      .mockRejectedValueOnce(new HubError('unavailable', 0)) // a failed read changes nothing
      .mockResolvedValueOnce(list(entry(status({ reason: 'model_quota_exhausted', until: UNTIL + 60_000 }))))
      .mockResolvedValueOnce(list(entry(status({ reason: 'model_quota_exhausted', resumable: true }))));
    await show('en');
    await waitFor(() => expect(screen.getByTestId('hosted.held')).toBeVisible());
    for (let read = 0; read < 2; read += 1) {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(HELD_POLL_MS);
      });
    }
    expect(mocks.startHosted).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId('hosted.until')).toHaveTextContent('Continues by itself at');
    await act(async () => {
      await vi.advanceTimersByTimeAsync(HELD_POLL_MS);
    });
    await waitFor(() => expect(mocks.startHosted).toHaveBeenCalledTimes(2));
    expect(mocks.startHosted.mock.calls[1]![1]).toBe(TASK); // the same orchestrator again
    expect(screen.getByTestId('hosted.progress')).toBeVisible();
  });

  it('ends a held start whose orchestrator left the list', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    mocks.startHosted.mockResolvedValueOnce({ held: QUOTA, resumed: false });
    mocks.loadHosted
      .mockResolvedValueOnce(list(entry())) // the list the page opens with
      .mockResolvedValue(list()); // closed elsewhere meanwhile
    await show('en');
    await waitFor(() => expect(screen.getByTestId('hosted.held')).toBeVisible());
    await act(async () => {
      await vi.advanceTimersByTimeAsync(HELD_POLL_MS);
    });
    expect(await screen.findByTestId('hosted.error')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.queryByTestId('hosted.held')).toBeNull();
    expect(mocks.startHosted).toHaveBeenCalledTimes(1);
    // nothing follows it any more
    const reads = mocks.loadHosted.mock.calls.length;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(HELD_POLL_MS);
    });
    expect(mocks.loadHosted.mock.calls.length).toBe(reads);
  });

  it('ignores a read of a held start that ends after "Back to the list"', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    mocks.startHosted.mockResolvedValueOnce({ held: QUOTA, resumed: false });
    let answer: (value: unknown) => void = () => undefined;
    mocks.loadHosted
      .mockResolvedValueOnce(list(entry())) // the list the page opens with
      .mockImplementationOnce(() => new Promise((resolve) => (answer = resolve))); // the read still under way
    await show('en');
    await waitFor(() => expect(screen.getByTestId('hosted.held')).toBeVisible());
    await act(async () => {
      await vi.advanceTimersByTimeAsync(HELD_POLL_MS);
    });
    expect(mocks.loadHosted).toHaveBeenCalledTimes(2);
    fireEvent.click(screen.getByTestId('hosted.back'));
    await waitFor(() => expect(screen.getByTestId('hosted.list')).toBeVisible());
    // the late answer no longer lists the orchestrator: the list stays, no start comes back with an error
    await act(async () => answer(list()));
    expect(screen.getByTestId('hosted.list')).toBeVisible();
    expect(screen.queryByTestId('hosted.error')).toBeNull();
    expect(mocks.startHosted).toHaveBeenCalledTimes(1);
  });

  it('offers "Continue now" when the resume prompt was sent and the pause stays, and continues on a click', async () => {
    const stays = status({ resumable: true });
    mocks.startHosted.mockResolvedValueOnce({ held: stays, resumed: true });
    mocks.startHosted.mockImplementation(() => new Promise(() => undefined));
    await show();
    await waitFor(() => expect(screen.getByTestId('hosted.resume')).toHaveTextContent('Jetzt fortsetzen'));
    expect(screen.queryByTestId('hosted.reason')).toBeNull(); // an idle pause has no reason
    fireEvent.click(screen.getByTestId('hosted.resume'));
    await waitFor(() => expect(mocks.startHosted).toHaveBeenCalledTimes(2));
    expect(mocks.startHosted.mock.calls[1]![1]).toBe(TASK);
  });

  it('names an unknown reason by its code and offers "Try again" after a refusal', async () => {
    mocks.startHosted.mockImplementationOnce(async (_env: unknown, _target: unknown, progress: Progress) => {
      progress('session', TASK, status({ phase: 'ended', reason: 'future_reason', resumable: true }));
      throw new HubError('unavailable', 0);
    });
    mocks.startHosted.mockImplementation(async (_env: unknown, _target: unknown, progress: Progress) => {
      progress('session', TASK, status({ phase: 'ended', reason: 'future_reason', resumable: true }));
      return new Promise(() => undefined);
    });
    await show('en');
    await waitFor(() => expect(screen.getByTestId('hosted.error')).toHaveAttribute('data-code', 'unavailable'));
    fireEvent.click(screen.getByTestId('hosted.retry'));
    await waitFor(() => expect(screen.getByTestId('hosted.reason')).toHaveTextContent('future_reason'));
  });

  it('goes on when the phase changed, or the pause became resumable before any resume prompt', () => {
    const held: Held = { held: QUOTA, resumed: false };
    expect(goesOn(held, status({ phase: 'running' }))).toBe(true);
    expect(goesOn(held, status({ resumable: true }))).toBe(true);
    expect(goesOn(held, QUOTA)).toBe(false);
    expect(goesOn({ ...held, resumed: true }, status({ resumable: true }))).toBe(false);
    // a long start held for the live view goes on once its phase changes
    const start: Held = { held: status({ phase: 'starting', step: 'vm_assigning' }), resumed: false };
    expect(goesOn(start, status({ phase: 'starting', step: 'agent_starting' }))).toBe(false);
    expect(goesOn(start, status({ phase: 'connecting' }))).toBe(true);
  });

  it('has words for every reason the platform reports, in both languages', () => {
    const failures = enumOf('session-failure-reasons.json').reasons as string[];
    const scheduling = enumOf('task-states.json').scheduling_reasons as string[];
    for (const locale of ['de', 'en'] as const) {
      // the error catalog says every failure and scheduling reason; the page adds only what it does not know
      const { error } = createI18n(locale);
      for (const reason of [...failures, ...scheduling]) expect(error(reason).known, `${locale} ${reason}`).toBe(true);
      const texts = catalog(locale);
      for (const reason of OWN_REASONS) {
        expect(error(reason).known, `${locale} ${reason}`).toBe(false);
        expect(texts[`reason.${reason}`], `${locale} ${reason}`).toBeTruthy();
      }
    }
  });

  it('says the approval only once', async () => {
    mocks.startHosted.mockImplementationOnce(async (_env: unknown, _target: unknown, progress: Progress) => {
      progress('pairing', TASK, status({ phase: 'connecting' }));
      return new Promise(() => undefined);
    });
    await show();
    await waitFor(() =>
      expect(screen.getByTestId('hosted.step')).toHaveTextContent('Der Orchestrator wird freigegeben'),
    );
    expect(screen.getByTestId('hosted.phase')).toHaveTextContent('Die Sitzung des Orchestrators läuft');
    expect(screen.getByTestId('hosted.phase')).not.toHaveTextContent('freigegeben');
  });

  it('says a pause reason the error catalog does not know with words of its own', async () => {
    mocks.startHosted.mockResolvedValueOnce({ held: status({ reason: 'model_switched' }), resumed: false });
    await show('en');
    await waitFor(() =>
      expect(screen.getByTestId('hosted.reason')).toHaveTextContent('The model access is being switched.'),
    );
  });

  it('names a prompt that already waits for the orchestrator', async () => {
    const waits = status({ reason: 'model_quota_exhausted', promptWaiting: true });
    mocks.startHosted.mockResolvedValueOnce({ held: waits, resumed: false });
    await show();
    await waitFor(() =>
      expect(screen.getByTestId('hosted.prompt-waiting')).toHaveTextContent('Deine Nachricht wartet'),
    );
    expect(screen.queryByTestId('hosted.resume')).toBeNull();
    expect(screen.getByTestId('hosted.reason')).toHaveTextContent('Modellkontingent erschöpft');
  });

  it('ignores the answers of a start the page left', async () => {
    let finish: (value: unknown) => void = () => undefined;
    let report: Progress = () => undefined;
    mocks.startHosted.mockImplementation(async (_env: unknown, _target: unknown, progress: Progress) => {
      report = progress;
      return new Promise((resolve) => (finish = resolve));
    });
    const router = await show();
    await waitFor(() => expect(mocks.startHosted).toHaveBeenCalled());
    await act(async () => {
      await router.navigate('/o/x/t/y');
    });
    report('session', TASK, QUOTA);
    await act(async () => finish({ held: QUOTA, resumed: false }));
    expect(screen.getByTestId('task.page')).toBeVisible();
  });
});
