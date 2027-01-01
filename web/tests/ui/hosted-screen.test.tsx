// U-WEB-ui (ADR-320 sections 1 and 1a, ADR-763): opening the page starts the user's one hosted orchestrator and shows
// the state the hub computes - starting with its real step, paused with the reason in plain words, since when and when
// it continues, "Continue now" where a resume is possible - and never "Starting" for a session that does not start; a
// held start follows the status of its orchestrator live and goes on by itself once it can; a refusal offers "Try
// again"; a start that runs opens the orchestrator's task.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { act, configure, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { AppSession } from '../../src/core/account/session';
import type { Held, Hosted, HostedStatus, Progress } from '../../src/core/agents/hosted';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { I18nProvider } from '../../src/ui/i18n';
import {
  goesOn,
  HELD_POLL_MS,
  OrchestratorScreen,
  OWN_REASONS,
  withTab,
} from '../../src/ui/screens/orchestrator/OrchestratorScreen';
import { setProfile } from '../../src/core/store/slices/me';
import { setActiveOrg } from '../../src/core/store/slices/session';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { SUBSCRIPTIONS } from '../../src/core/subscriptions/kinds';
import { taskRow, type TaskWorld, taskWorld } from '../core/tasks/world';
import { WEB_DIR } from '../helpers';
import { appStandIn } from './app-stand-in';

configure({ asyncUtilTimeout: 10_000 });

const mocks = vi.hoisted(() => ({
  startHosted: vi.fn(),
  loadHosted: vi.fn(),
  show: vi.fn<AppSession['show']>(),
  ended: vi.fn(),
}));
vi.mock('../../src/core/agents/hosted', async (original) => ({
  ...(await original<typeof import('../../src/core/agents/hosted')>()),
  startHosted: mocks.startHosted,
  loadHosted: mocks.loadHosted,
}));
// the task page itself is tested with the task's tabs; here: which task the orchestrator page shows and where "Back" leads
vi.mock('../../src/ui/screens/task/TaskScreen', async () => {
  const { Link } = await vi.importActual<typeof import('react-router-dom')>('react-router-dom');
  const own = '/o/01a20964-2442-7c23-b94c-42cbc7f9d1fe/t/01a23640-0acc-7a10-bd28-7c9c4c0abcfb';
  return {
    TaskScreen: ({ taskId, back }: { taskId?: string; back?: string }) => (
      <div data-testid="hosted.task" data-task={taskId} data-back={back}>
        {/* links the task page builds to its own task (an operation), to another task and into a new tab */}
        {/* the test's own handlers keep jsdom from following a link the page leaves to the browser */}
        <Link to={`${own}?tab=operations&op=o1`} onClick={(event) => event.preventDefault()} data-testid="link.own">
          <span data-testid="link.own.text">operation</span>
        </Link>
        <Link to="/o/x/t/y" data-testid="link.other">
          other
        </Link>
        <a
          href={`${own}?tab=chat`}
          target="_blank"
          rel="noreferrer"
          onClick={(event) => event.preventDefault()}
          data-testid="link.blank"
        >
          new tab
        </a>
        {/* the browser's router writes the org's unique name into an address (`ui/history.ts`) */}
        <a href="/o/private-ada/t/01a23640-0acc-7a10-bd28-7c9c4c0abcfb?tab=git" data-testid="link.named">
          named
        </a>
        {/* the page's own address, as the navigation names it */}
        <a href="/orchestrator" data-testid="link.hosted">
          orchestrator
        </a>
        <p data-testid="link.none">no link</p>
      </div>
    ),
  };
});

// the conversation is the task's chat tab, tested with the task's tabs; here: which task it shows
vi.mock('../../src/ui/task-tabs/chat/ChatTab', () => ({
  ChatTab: ({ orgId, taskId }: { orgId: string; taskId: string }) => (
    <div data-testid="hosted.chat" data-org={orgId} data-task={taskId} />
  ),
}));

const ORG = '01a20964-2442-7c23-b94c-42cbc7f9d1fe';
const TASK = '01a23640-0acc-7a10-bd28-7c9c4c0abcfb';
const OTHER = '01a23640-0acc-7aaa-bd28-7c9c4c0abcfb';
const DFX = '01a20964-2442-7c23-b94c-000000000dfx';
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

/** The user's hosted orchestrator, with `current` as the hub's status. */
function entry(current: HostedStatus = status({ phase: 'running' }), task = TASK): Hosted {
  return {
    taskId: task,
    orgId: ORG,
    wgId: ORG,
    taskState: 'working',
    createdAt: SINCE,
    session: null,
    agent: null,
    status: current,
  };
}

const catalog = (locale: string): Record<string, string> =>
  JSON.parse(readFileSync(join(WEB_DIR, `src/core/i18n/lazy/hosted.${locale}.json`), 'utf8')) as Record<string, string>;
const enumOf = (name: string): Record<string, unknown> =>
  JSON.parse(readFileSync(join(WEB_DIR, `../contracts/enums/${name}`), 'utf8')) as Record<string, unknown>;

const QUOTA = status({ reason: 'model_quota_exhausted', until: UNTIL });

/** A start that reports `status` for the orchestrator and then ends with `Held`. */
function holds(held: HostedStatus, resumed = false) {
  return async (_env: unknown, progress: Progress) => {
    progress('session', TASK, held);
    return { held, resumed } satisfies Held;
  };
}

/** The page, opened. */
async function show(
  locale: 'de' | 'en' = 'de',
  entry: string | { pathname: string; search?: string; state?: unknown } = '/orchestrator',
  prepare: (t: TaskWorld) => void = () => undefined,
) {
  const t = await taskWorld();
  prepare(t);
  const app = {
    store: t.store,
    tasks: t.context,
    client: t.client,
    userId: t.me.id,
    rootKey: 'k',
    prefs: {},
    show: mocks.show,
  };
  const router = createMemoryRouter(
    [
      { path: '/orchestrator', element: <OrchestratorScreen /> },
      { path: '/o/:org/t/:task', element: <p data-testid="task.page">task</p> },
    ],
    { initialEntries: [entry] },
  );
  const view = render(
    <AppEnvProvider value={{ app: appStandIn(app), credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n(locale)}>
        <RouterProvider router={router} />
      </I18nProvider>
    </AppEnvProvider>,
  );
  return { router, view, store: t.store };
}

beforeEach(() => {
  mocks.startHosted.mockReset();
  mocks.loadHosted.mockReset();
  mocks.loadHosted.mockResolvedValue(entry());
  mocks.ended.mockReset();
  mocks.show.mockReset();
  mocks.show.mockReturnValue(mocks.ended);
});

afterEach(() => {
  vi.useRealTimers();
});

describe('OrchestratorScreen', () => {
  it('starts the one orchestrator when it opens, shows the real step of the start and opens the task once it runs', async () => {
    let finish: (value: unknown) => void = () => undefined;
    mocks.startHosted.mockImplementation(
      async (
        env: { resume: string; title: string; live: () => boolean; sleep: (ms: number) => Promise<void> },
        progress: Progress,
      ) => {
        expect(env.resume).toContain('Orchestrator');
        expect(env.title).toBe('Orchestrator');
        expect(env.live()).toBe(true);
        await env.sleep(1);
        progress('find', null, null);
        progress('session', TASK, status({ phase: 'starting', step: 'vm_assigning', reason: 'capacity_exhausted' }));
        return new Promise((resolve) => (finish = resolve));
      },
    );
    const { router, view } = await show();
    await waitFor(() => expect(screen.getByTestId('hosted.phase')).toHaveAttribute('data-phase', 'starting'));
    expect(mocks.startHosted).toHaveBeenCalledTimes(1);
    // while it starts, no organization's channel is switched
    expect(mocks.show).not.toHaveBeenCalled();
    // no list, no second one: the page names the one orchestrator in the singular
    // no sentence explains the page (the DFX Work design): the one orchestrator is the card's summary
    expect(screen.queryByTestId('hosted.about')).toBeNull();
    expect(screen.queryByTestId('hosted.new')).toBeNull();
    expect(screen.queryByTestId('hosted.list')).toBeNull();
    // the card "Orchestrators" names the one orchestrator as a summary: nothing to choose, no link
    expect(screen.getByTestId('hosted.summary').querySelector('a, button')).toBeNull();
    expect(screen.getByTestId('hosted.phase')).toHaveTextContent('Orchestrator wird gestartet …');
    expect(screen.getByTestId('hosted.step')).toHaveTextContent('Die Sitzung des Orchestrators wird verfolgt');
    expect(screen.getByTestId('hosted.state.step')).toHaveTextContent('Eine virtuelle Maschine wird zugeteilt');
    // the error catalog's words, as the session and countdown views say them
    expect(screen.getByTestId('hosted.reason')).toHaveTextContent('Wartet auf ein freies Gerät: Kein Ausführungsgerät');
    expect(screen.getByTestId('hosted.since')).toHaveTextContent('Seit');
    await act(async () => finish({ orgId: ORG, taskId: TASK, sessionId: 's' }));
    // the running orchestrator at the page's own address, never below its organization (the DFX Work design): the
    // card "Orchestrators" with its one orchestrator, then its conversation, the task's chat
    await waitFor(() => expect(screen.getByTestId('hosted.chat')).toHaveAttribute('data-task', TASK));
    expect(screen.getByTestId('hosted.chat')).toHaveAttribute('data-org', ORG);
    expect(screen.getByTestId('hosted.state')).toHaveTextContent('Läuft');
    expect(screen.getByTestId('hosted.summary')).toBeVisible();
    expect(router.state.location.pathname).toBe('/orchestrator');
    expect(router.state.location.search).toBe('');
    expect(screen.queryByTestId('hosted.task')).toBeNull();
    // its organization's channel runs while the page shows it, without making it the active one
    expect(mocks.show).toHaveBeenCalledTimes(1);
    expect(mocks.show).toHaveBeenCalledWith(ORG);
    // "Claude Code" opens the task page on its tab "Claude Code" at the same address
    // (without a name here: this page has not read the task)
    expect(screen.getByTestId('hosted.terminal')).toHaveTextContent('Agentenprogramm');
    fireEvent.click(screen.getByTestId('hosted.terminal'));
    await waitFor(() => expect(router.state.location.search).toBe('?tab=terminal'));
    expect(screen.getByTestId('hosted.task')).toHaveAttribute('data-task', TASK);
    // "Back" leads to the way into the app while no org is selected in this tab
    expect(screen.getByTestId('hosted.task')).toHaveAttribute('data-back', '/app');
    // a tab of the page changes neither the start nor the shown organization
    await act(async () => {
      await router.navigate('/orchestrator?tab=chat');
    });
    expect(mocks.startHosted).toHaveBeenCalledTimes(1);
    expect(mocks.show).toHaveBeenCalledTimes(1);
    expect(mocks.ended).not.toHaveBeenCalled();
    // leaving the page ends the showing
    view.unmount();
    expect(mocks.ended).toHaveBeenCalledTimes(1);
  });

  it("keeps a click on a link to the orchestrator's own task on the page, and leads back to the selected org", async () => {
    mocks.startHosted.mockResolvedValue({ orgId: ORG, taskId: TASK, sessionId: 's' });
    // the task page of a tab of the orchestrator's task
    const { router, store } = await show('en', '/orchestrator?tab=chat');
    // the org selected in this tab (DFX): "Back" leads to its start page
    act(() => setActiveOrg(store, DFX));
    await waitFor(() => expect(screen.getByTestId('hosted.task')).toHaveAttribute('data-back', `/o/${DFX}`));
    // an operation of its own task: the same view at the page's address, no new start, no new showing
    fireEvent.click(screen.getByTestId('link.own.text'));
    await waitFor(() => expect(router.state.location.search).toBe('?tab=operations&op=o1'));
    expect(router.state.location.pathname).toBe('/orchestrator');
    expect(mocks.startHosted).toHaveBeenCalledTimes(1);
    expect(mocks.show).toHaveBeenCalledTimes(1);
    expect(mocks.ended).not.toHaveBeenCalled();
    // the same link with the unique name of the org in its address (ADR-2813)
    act(() =>
      setProfile(store, { orgs: [{ org_id: ORG, unique_name: 'private-ada', former_names: [], private: true }] }),
    );
    fireEvent.click(screen.getByTestId('link.named'));
    await waitFor(() => expect(router.state.location.search).toBe('?tab=git'));
    expect(router.state.location.pathname).toBe('/orchestrator');
    fireEvent.click(screen.getByTestId('link.own.text'));
    await waitFor(() => expect(router.state.location.search).toBe('?tab=operations&op=o1'));
    // a click with a modifier, a link into a new tab and a click beside any link are left to the browser
    fireEvent.click(screen.getByTestId('link.own'), { ctrlKey: true });
    fireEvent.click(screen.getByTestId('link.blank'));
    fireEvent.click(screen.getByTestId('link.none'));
    fireEvent.click(screen.getByTestId('link.own'), { button: 1 });
    expect(router.state.location.search).toBe('?tab=operations&op=o1');
    // a link to the page's own address stays on the task page: it names the tab Details, no new start
    fireEvent.click(screen.getByTestId('link.hosted'));
    await waitFor(() => expect(router.state.location.search).toBe('?tab=details'));
    expect(router.state.location.pathname).toBe('/orchestrator');
    expect(screen.getByTestId('hosted.task')).toBeVisible();
    expect(mocks.startHosted).toHaveBeenCalledTimes(1);
    // a link to another task keeps its address (an explicit click into that task's org)
    fireEvent.click(screen.getByTestId('link.other'));
    await waitFor(() => expect(router.state.location.pathname).toBe('/o/x/t/y'));
  });

  it("takes the shell's showing over from its first render after the redirect of an old link", async () => {
    let finish: (value: unknown) => void = () => undefined;
    mocks.startHosted.mockImplementationOnce(() => new Promise((resolve) => (finish = resolve)));
    const { view } = await show('en', { pathname: '/orchestrator', search: '?tab=chat', state: { shown: ORG } });
    // while it still starts, the org the shell showed keeps its channel: no stream of the selected org in between
    await waitFor(() => expect(mocks.show).toHaveBeenCalledWith(ORG));
    expect(screen.getByTestId('hosted.progress')).toBeVisible();
    // the running orchestrator of the same org: the showing goes on as it is
    await act(async () => finish({ orgId: ORG, taskId: TASK, sessionId: 's' }));
    await waitFor(() => expect(screen.getByTestId('hosted.task')).toHaveAttribute('data-task', TASK));
    expect(mocks.show).toHaveBeenCalledTimes(1);
    expect(mocks.ended).not.toHaveBeenCalled();
    view.unmount();
    expect(mocks.ended).toHaveBeenCalledTimes(1);
  });

  it('keeps the tab an address names (an old link to the task) when its orchestrator runs', async () => {
    mocks.startHosted.mockResolvedValueOnce({ orgId: ORG, taskId: TASK, sessionId: 's' });
    const { router } = await show('en', '/orchestrator?tab=chat');
    await waitFor(() => expect(screen.getByTestId('hosted.task')).toHaveAttribute('data-task', TASK));
    expect(router.state.location.pathname).toBe('/orchestrator');
    expect(router.state.location.search).toBe('?tab=chat');
    expect(mocks.show).toHaveBeenCalledWith(ORG);
  });

  it('says in English that there is exactly one, created on first use', async () => {
    mocks.startHosted.mockImplementation(async (_env: unknown, progress: Progress) => {
      progress('create', null, null);
      return new Promise(() => undefined);
    });
    await show('en');
    // no sentence explains the page (the DFX Work design): the one orchestrator is the card's summary
    expect(screen.queryByTestId('hosted.about')).toBeNull();
    await waitFor(() =>
      expect(screen.getByTestId('hosted.step')).toHaveTextContent(
        'Creating your orchestrator in your private organization',
      ),
    );
  });

  it('says that a closed one is reopened', async () => {
    mocks.startHosted.mockImplementation(async (_env: unknown, progress: Progress) => {
      progress('resume', TASK, status({ phase: 'closed', resumable: true }));
      return new Promise(() => undefined);
    });
    await show('en');
    await waitFor(() => expect(screen.getByTestId('hosted.phase')).toHaveTextContent('it is being reopened'));
  });

  /** A start in the step in which the agent program of its session starts. */
  const agentStarts = (ran: Promise<unknown>) => async (_env: unknown, progress: Progress) => {
    progress('session', TASK, status({ phase: 'starting', step: 'agent_starting' }));
    return ran;
  };

  it.each(SUBSCRIPTIONS)('names the agent program that starts, then runs: $program', async ({ program, family }) => {
    let finish: (value: unknown) => void = () => undefined;
    mocks.startHosted.mockImplementation(agentStarts(new Promise((resolve) => (finish = resolve))));
    const combination = {
      agent_program: program,
      provider_family: family,
      access_kind: 'subscription',
      model_id: null,
    };
    await show('de', '/orchestrator', (t) =>
      t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task: taskRow(t, { task_id: TASK, combination }), sessions: [] })),
    );
    const name = { 'claude-code': 'Claude Code', 'codex-app-server': 'Codex' }[program];
    await waitFor(() => expect(screen.getByTestId('hosted.state.step')).toHaveTextContent(`${name} startet`));
    await act(async () => finish({ orgId: ORG, taskId: TASK, sessionId: 's' }));
    expect(await screen.findByTestId('hosted.terminal')).toHaveTextContent(name);
  });

  it('names no agent program while the task of the orchestrator cannot be read', async () => {
    mocks.startHosted.mockImplementation(agentStarts(new Promise(() => undefined)));
    const read = vi.fn(() => {
      throw new HubError('unavailable', 503);
    });
    await show('de', '/orchestrator', (t) => t.client.on(`GET /v1/tasks/${TASK}`, read));
    await waitFor(() => expect(read).toHaveBeenCalledTimes(1));
    expect(screen.getByTestId('hosted.state.step')).toHaveTextContent('Das Agentenprogramm startet');
  });

  it.each([
    ['en', 'Agent program', /agent program/i],
    ['de', 'Agentenprogramm', /Agentenprogramm/],
  ] as const)('names no agent program of a task whose row names none: %s', async (locale, link, step) => {
    let finish: (value: unknown) => void = () => undefined;
    mocks.startHosted.mockImplementation(agentStarts(new Promise((resolve) => (finish = resolve))));
    // the row of an older hub: neither `agent_program` nor a combination (contracts/changes/TASK-AGENT-PROGRAM.md)
    const { store } = await show(locale, '/orchestrator', (t) =>
      t.client.on(`GET /v1/tasks/${TASK}`, () => ({
        task: taskRow(t, { task_id: TASK, agent_program: undefined }),
        sessions: [],
      })),
    );
    await waitFor(() => expect(store.getState().tasks.tasks[TASK]).toBeDefined());
    expect(store.getState().tasks.tasks[TASK]?.agent_program).toBeUndefined();
    expect(screen.getByTestId('hosted.state.step')).toHaveTextContent(step);
    await act(async () => finish({ orgId: ORG, taskId: TASK, sessionId: 's' }));
    const terminal = await screen.findByTestId('hosted.terminal');
    expect(terminal).toHaveTextContent(new RegExp(`^${link}$`));
    for (const registered of ['Claude Code', 'Codex']) {
      expect(screen.getByTestId('hosted.screen')).not.toHaveTextContent(registered);
    }
  });

  it('says why a paused orchestrator waits and until when, without "Starting" and without a resume', async () => {
    mocks.startHosted.mockImplementation(holds(QUOTA));
    await show();
    await waitFor(() => expect(screen.getByTestId('hosted.held')).toBeVisible());
    expect(screen.getByTestId('hosted.phase')).toHaveTextContent('Der Orchestrator ist pausiert');
    expect(screen.getByTestId('hosted.reason')).toHaveTextContent('Modellkontingent erschöpft');
    expect(screen.getByTestId('hosted.until')).toHaveTextContent('Setzt um');
    expect(screen.getByTestId('hosted.screen')).not.toHaveTextContent('wird gestartet');
    expect(screen.queryByTestId('hosted.step')).toBeNull();
    expect(screen.queryByTestId('hosted.resume')).toBeNull();
  });

  it('follows a held start live and goes on by itself once the pause can end', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    mocks.startHosted.mockImplementationOnce(holds(QUOTA));
    mocks.startHosted.mockImplementation(() => new Promise(() => undefined));
    mocks.loadHosted
      .mockRejectedValueOnce(new HubError('unavailable', 0)) // a failed read changes nothing
      .mockResolvedValueOnce(entry(status({ reason: 'model_quota_exhausted', until: UNTIL + 60_000 })))
      .mockResolvedValueOnce(entry(status({ reason: 'model_quota_exhausted', resumable: true })));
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
    expect(screen.getByTestId('hosted.progress')).toBeVisible();
  });

  it('ends a held start when the hub names none or another one', async () => {
    for (const named of [null, entry(QUOTA, OTHER)]) {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      mocks.startHosted.mockReset();
      mocks.startHosted.mockImplementationOnce(holds(QUOTA));
      mocks.loadHosted.mockReset();
      mocks.loadHosted.mockResolvedValue(named);
      const { view } = await show('en');
      await waitFor(() => expect(screen.getByTestId('hosted.held')).toBeVisible());
      await act(async () => {
        await vi.advanceTimersByTimeAsync(HELD_POLL_MS);
      });
      expect(await screen.findByTestId('hosted.error')).toHaveAttribute('data-code', 'unavailable');
      expect(screen.getByTestId('hosted.error')).toHaveAttribute('data-stop', 'changed');
      expect(screen.getByTestId('hosted.error')).toHaveTextContent('Your orchestrator changed');
      expect(screen.queryByTestId('hosted.held')).toBeNull();
      expect(mocks.startHosted).toHaveBeenCalledTimes(1);
      // nothing follows it any more
      const reads = mocks.loadHosted.mock.calls.length;
      await act(async () => {
        await vi.advanceTimersByTimeAsync(HELD_POLL_MS);
      });
      expect(mocks.loadHosted.mock.calls.length).toBe(reads);
      view.unmount();
      vi.useRealTimers();
    }
  });

  it('ignores a read of a held start that ends after the page was left', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    mocks.startHosted.mockImplementationOnce(holds(QUOTA));
    let answer: (value: unknown) => void = () => undefined;
    mocks.loadHosted.mockImplementationOnce(() => new Promise((resolve) => (answer = resolve))); // still under way
    const { router } = await show('en');
    await waitFor(() => expect(screen.getByTestId('hosted.held')).toBeVisible());
    await act(async () => {
      await vi.advanceTimersByTimeAsync(HELD_POLL_MS);
    });
    expect(mocks.loadHosted).toHaveBeenCalledTimes(1);
    await act(async () => {
      await router.navigate('/o/x/t/y');
    });
    // the late answer names no orchestrator: the page is gone, nothing comes back with an error
    await act(async () => answer(null));
    expect(screen.getByTestId('task.page')).toBeVisible();
    expect(screen.queryByTestId('hosted.error')).toBeNull();
    expect(mocks.startHosted).toHaveBeenCalledTimes(1);
  });

  it('offers "Continue now" when the resume prompt was sent and the pause stays, and continues on a click', async () => {
    mocks.startHosted.mockImplementationOnce(holds(status({ resumable: true }), true));
    mocks.startHosted.mockImplementation(() => new Promise(() => undefined));
    await show();
    await waitFor(() => expect(screen.getByTestId('hosted.resume')).toHaveTextContent('Jetzt fortsetzen'));
    expect(screen.queryByTestId('hosted.reason')).toBeNull(); // an idle pause has no reason
    fireEvent.click(screen.getByTestId('hosted.resume'));
    await waitFor(() => expect(mocks.startHosted).toHaveBeenCalledTimes(2));
  });

  it('names an unknown reason by its code and offers "Try again" after a refusal', async () => {
    mocks.startHosted.mockImplementationOnce(async (_env: unknown, progress: Progress) => {
      progress('session', TASK, status({ phase: 'ended', reason: 'future_reason', resumable: true }));
      throw new HubError('unavailable', 0);
    });
    mocks.startHosted.mockImplementation(async (_env: unknown, progress: Progress) => {
      progress('session', TASK, status({ phase: 'ended', reason: 'future_reason', resumable: true }));
      return new Promise(() => undefined);
    });
    await show('en');
    await waitFor(() => expect(screen.getByTestId('hosted.error')).toHaveAttribute('data-code', 'unavailable'));
    fireEvent.click(screen.getByTestId('hosted.retry'));
    await waitFor(() => expect(screen.getByTestId('hosted.reason')).toHaveTextContent('future_reason'));
    expect(mocks.startHosted).toHaveBeenCalledTimes(2);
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
    // a reconnect held past the start goes on once the hub no longer says `claim_missing` (revoked: pair anew)
    const back: Held = { held: status({ phase: 'connecting', reason: 'claim_missing' }), resumed: false };
    expect(goesOn(back, status({ phase: 'connecting', reason: 'claim_missing' }))).toBe(false);
    expect(goesOn(back, status({ phase: 'connecting' }))).toBe(true);
    // a plain `connecting` held stays held while it stays so
    expect(goesOn({ held: status({ phase: 'connecting' }), resumed: false }, status({ phase: 'connecting' }))).toBe(
      false,
    );
  });

  it('starts anew and pairs when a held reconnect ends in a revoked agent (11-agent-access, step 3)', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const missing = status({ phase: 'connecting', reason: 'claim_missing' });
    mocks.startHosted.mockImplementationOnce(async (_env: unknown, progress: Progress) => {
      // `reconnect` gave up after `START_MS`: the start ends held with `claim_missing`
      progress('reconnect', TASK, missing);
      return { held: missing, resumed: false } satisfies Held;
    });
    mocks.startHosted.mockImplementation(async (_env: unknown, progress: Progress) => {
      progress('pairing', TASK, status({ phase: 'connecting' }));
      return new Promise(() => undefined);
    });
    mocks.loadHosted
      .mockResolvedValueOnce(entry(missing))
      .mockResolvedValueOnce(entry(status({ phase: 'connecting' })));
    await show();
    await waitFor(() => expect(screen.getByTestId('hosted.held')).toBeVisible());
    expect(screen.getByTestId('hosted.reason')).toHaveAttribute('data-reason', 'claim_missing');
    await act(async () => {
      await vi.advanceTimersByTimeAsync(HELD_POLL_MS);
    });
    // still reconnecting: the page stays held
    expect(mocks.startHosted).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId('hosted.held')).toBeVisible();
    // the hub revoked the agent (`connecting` without a reason): never stuck on "being connected", a new start pairs
    await act(async () => {
      await vi.advanceTimersByTimeAsync(HELD_POLL_MS);
    });
    await waitFor(() => expect(mocks.startHosted).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.getByTestId('hosted.progress')).toHaveAttribute('data-step', 'pairing'));
    expect(screen.getByTestId('hosted.step')).toHaveTextContent('Der Orchestrator wird freigegeben');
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
      // the same keys in both languages, and no word of a list or of several hosted orchestrators
      expect(Object.keys(texts).sort()).toEqual(Object.keys(catalog('en')).sort());
      expect(Object.values(texts).join('\n')).not.toMatch(/mehrere gleichzeitig|several at once/);
    }
  });

  it('says that the orchestrator reconnects by itself and names no approval (ADR-320 section 4)', async () => {
    mocks.startHosted.mockImplementationOnce(async (_env: unknown, progress: Progress) => {
      progress('reconnect', TASK, status({ phase: 'connecting', reason: 'claim_missing' }));
      return new Promise(() => undefined);
    });
    await show();
    await waitFor(() =>
      expect(screen.getByTestId('hosted.step')).toHaveTextContent('die Plattform verbindet ihn selbst wieder'),
    );
    expect(screen.getByTestId('hosted.reason')).toHaveTextContent('es muss nichts neu freigegeben werden');
    expect(screen.getByTestId('hosted.progress')).toHaveAttribute('data-step', 'reconnect');
    expect(screen.queryByText('Der Orchestrator wird freigegeben')).toBeNull();
  });

  it('says that the connection was lost with the move and is approved again (ADR-320 section 4)', async () => {
    mocks.startHosted.mockImplementationOnce(async (_env: unknown, progress: Progress) => {
      progress('pairing', TASK, status({ phase: 'connecting', reason: 'claim_lost' }));
      return new Promise(() => undefined);
    });
    await show();
    await waitFor(() => expect(screen.getByTestId('hosted.reason')).toHaveAttribute('data-reason', 'claim_lost'));
    expect(screen.getByTestId('hosted.reason')).toHaveTextContent('er wird neu freigegeben');
    expect(screen.getByTestId('hosted.progress')).toHaveAttribute('data-step', 'pairing');
  });

  it('says the approval only once', async () => {
    mocks.startHosted.mockImplementationOnce(async (_env: unknown, progress: Progress) => {
      progress('pairing', TASK, status({ phase: 'connecting' }));
      return new Promise(() => undefined);
    });
    await show();
    await waitFor(() =>
      expect(screen.getByTestId('hosted.step')).toHaveTextContent('Der Orchestrator wird freigegeben'),
    );
    // `connecting`: the session runs, its claim is not confirmed yet - being connected (also the first pairing, so
    // never "again"; a reconnect is told by `step.reconnect` and `reason.claim_missing`), never "runs"
    expect(screen.getByTestId('hosted.phase')).toHaveTextContent('Der Orchestrator wird verbunden');
    expect(screen.getByTestId('hosted.phase')).not.toHaveTextContent('wieder');
    expect(screen.getByTestId('hosted.phase')).not.toHaveTextContent('läuft');
    expect(screen.getByTestId('hosted.phase')).not.toHaveTextContent('freigegeben');
  });

  it('says that the session or the claim did not come in time, with "Try again", never an unreachable platform', async () => {
    for (const [stop, words] of [
      ['keys', 'The session has not answered yet'],
      ['claim', 'Still waiting for the orchestrator'],
      ['claim_failed', 'The approval was not taken over'],
      ['changed', 'Your orchestrator changed'],
      ['expired', 'The approval expired'],
      ['unfinished', 'This browser did not finish the approval'],
    ] as const) {
      mocks.startHosted.mockReset();
      mocks.startHosted.mockImplementationOnce(async (_env: unknown, progress: Progress) => {
        progress('pairing', TASK, status({ phase: 'connecting' }));
        throw new HubError('unavailable', 0, { stop });
      });
      mocks.startHosted.mockImplementation(() => new Promise(() => undefined));
      const { view } = await show('en');
      const shown = await screen.findByTestId('hosted.error');
      expect(shown).toHaveAttribute('data-stop', stop);
      expect(shown).toHaveAttribute('role', 'status');
      expect(shown).toHaveTextContent(words);
      expect(shown).not.toHaveTextContent('not reachable');
      fireEvent.click(screen.getByTestId('hosted.retry'));
      await waitFor(() => expect(mocks.startHosted).toHaveBeenCalledTimes(2));
      view.unmount();
    }
    // a request without an answer stays the platform that cannot be reached
    mocks.startHosted.mockReset();
    mocks.startHosted.mockRejectedValueOnce(new HubError('unavailable', 0));
    await show('en');
    const alert = await screen.findByTestId('hosted.error');
    expect(alert).toHaveAttribute('role', 'alert');
    expect(alert).not.toHaveAttribute('data-stop');
  });

  it("starts under the page's Web Lock and says when another tab starts the orchestrator", async () => {
    const locks = { request: vi.fn() };
    Object.defineProperty(navigator, 'locks', { value: locks, configurable: true });
    try {
      let seen: unknown;
      mocks.startHosted.mockImplementationOnce(async (env: { locks: unknown }, progress: Progress) => {
        seen = env.locks;
        progress('other', null, null);
        return new Promise(() => undefined);
      });
      await show();
      await waitFor(() =>
        expect(screen.getByTestId('hosted.step')).toHaveTextContent('Ein anderer Tab dieses Browsers startet'),
      );
      expect(seen).toBe(locks);
    } finally {
      delete (navigator as { locks?: unknown }).locks;
    }
  });

  it('says a pause reason the error catalog does not know with words of its own', async () => {
    mocks.startHosted.mockImplementationOnce(holds(status({ reason: 'model_switched' })));
    await show('en');
    await waitFor(() =>
      expect(screen.getByTestId('hosted.reason')).toHaveTextContent('The model access is being switched.'),
    );
  });

  it('names a prompt that already waits for the orchestrator', async () => {
    mocks.startHosted.mockImplementationOnce(holds(status({ reason: 'model_quota_exhausted', promptWaiting: true })));
    await show();
    await waitFor(() =>
      expect(screen.getByTestId('hosted.prompt-waiting')).toHaveTextContent('Deine Nachricht wartet'),
    );
    expect(screen.queryByTestId('hosted.resume')).toBeNull();
    expect(screen.getByTestId('hosted.reason')).toHaveTextContent('Modellkontingent erschöpft');
  });

  it('ignores the answers of a start the page left', async () => {
    let finish: (value: unknown) => void = () => undefined;
    let fail: (error: unknown) => void = () => undefined;
    let report: Progress = () => undefined;
    let env: { live: () => boolean } = { live: () => true };
    mocks.startHosted.mockImplementationOnce(async (given: { live: () => boolean }, progress: Progress) => {
      env = given;
      report = progress;
      return new Promise((resolve) => (finish = resolve));
    });
    const { router } = await show();
    await waitFor(() => expect(mocks.startHosted).toHaveBeenCalled());
    await act(async () => {
      await router.navigate('/o/x/t/y');
    });
    expect(env.live()).toBe(false);
    report('session', TASK, QUOTA);
    await act(async () => finish({ held: QUOTA, resumed: false }));
    expect(screen.getByTestId('task.page')).toBeVisible();
    // a refusal after the page was left shows nothing either
    mocks.startHosted.mockImplementationOnce(() => new Promise((_resolve, reject) => (fail = reject)));
    const again = await show();
    await waitFor(() => expect(mocks.startHosted).toHaveBeenCalledTimes(2));
    again.view.unmount();
    await act(async () => fail(new HubError('unavailable', 0)));
  });
});

describe('the task page of the running orchestrator', () => {
  it("keeps a link to the task's default tab on the task page: it names the tab Details", () => {
    expect(withTab('/orchestrator')).toBe('/orchestrator?tab=details');
    expect(withTab('/orchestrator?op=o1#x')).toBe('/orchestrator?op=o1&tab=details#x');
    expect(withTab('/orchestrator?tab=pulls')).toBe('/orchestrator?tab=pulls');
  });
});
