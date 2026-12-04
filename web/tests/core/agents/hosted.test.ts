// U-WEB-core (ADR-320): the hosted orchestrator started in the background – found or created in the user's private
// organization with `orchestrator: true`, its main session waited for (an ended one prompted again), the approval of
// ADR-082 section 6 run without a dialog with the unlocked identity, the claim waited for; every refusal ends the start
// with its code, a locked identity with `unauthorized`.
import { beforeEach, describe, expect, it, vi } from 'vitest';
import {
  CLAIM_MS,
  type HostedEnv,
  loadHosted,
  parseHosted,
  privateOrg,
  START_MS,
  startHosted,
  type Step,
} from '../../../src/core/agents/hosted';
import { HubError } from '../../../src/core/net/signedFetch';
import { setAgents } from '../../../src/core/store/slices/agents';
import { setIdentity } from '../../../src/core/store/slices/me';
import { ensureOrg } from '../../../src/core/store/slices/orgs';
import { taskWorld, type TaskWorld } from '../tasks/world';

const mocks = vi.hoisted(() => ({
  prepareTask: vi.fn(),
  sendTask: vi.fn(),
  loadTask: vi.fn(),
  prepareFollowUp: vi.fn(),
  sendFollowUp: vi.fn(),
  requestOrchestrator: vi.fn(),
  waitForPairing: vi.fn(),
  checkSessionPairing: vi.fn(),
  handOver: vi.fn(),
  pairingGen: vi.fn(),
  preparePairing: vi.fn(),
  confirmPairing: vi.fn(),
  loadAgents: vi.fn(),
}));
vi.mock('../../../src/core/tasks/send', async (original) => ({
  ...(await original<typeof import('../../../src/core/tasks/send')>()),
  prepareTask: mocks.prepareTask,
  sendTask: mocks.sendTask,
  loadTask: mocks.loadTask,
  prepareFollowUp: mocks.prepareFollowUp,
  sendFollowUp: mocks.sendFollowUp,
}));
vi.mock('../../../src/core/agents/orchestrator', async (original) => ({
  ...(await original<typeof import('../../../src/core/agents/orchestrator')>()),
  requestOrchestrator: mocks.requestOrchestrator,
  waitForPairing: mocks.waitForPairing,
  checkSessionPairing: mocks.checkSessionPairing,
  handOver: mocks.handOver,
}));
vi.mock('../../../src/core/agents/pairing', async (original) => ({
  ...(await original<typeof import('../../../src/core/agents/pairing')>()),
  pairingGen: mocks.pairingGen,
  preparePairing: mocks.preparePairing,
  confirmPairing: mocks.confirmPairing,
}));
vi.mock('../../../src/core/agents/list', async (original) => ({
  ...(await original<typeof import('../../../src/core/agents/list')>()),
  loadAgents: mocks.loadAgents,
}));

const TASK = '01a22cd6-b129-723e-b1b6-1149bfc846bc';
const SESSION = '01a22cdd-9c7d-774b-b550-7da7c7bb9bee';
const PAIRING = '01a22cdd-9c7d-7aaa-b550-7da7c7bb9bee';
const T = '2026-11-30T12:00:00.000Z';

type Answer = Record<string, unknown>;

function hosted(t: TaskWorld, session: Answer | null, agent: Answer | null = null, taskState = 'working'): Answer {
  return {
    orchestrator: { task_id: TASK, org_id: t.org, wg_id: t.wg, task_state: taskState, created_at: T, session, agent },
  };
}

const running = (state = 'idle'): Answer => ({ session_id: SESSION, state, device_id: null });
const ACTIVE = { agent_id: PAIRING, state: 'active' };

interface Scene {
  readonly t: TaskWorld;
  readonly env: HostedEnv;
  /** The answers of `GET /v1/me/orchestrator` in order; the last one repeats. */
  readonly answers: Answer[];
}

async function scene(options: { private?: boolean } = {}): Promise<Scene> {
  const t = await taskWorld(options);
  const answers: Answer[] = [];
  t.client.on('GET /v1/me/orchestrator', () => (answers.length > 1 ? answers.shift() : answers[0]));
  const env: HostedEnv = {
    tasks: t.context,
    confirm: t.context,
    userId: t.me.id,
    rootKey: 'A'.repeat(43),
    now: () => t.clock.now,
    sleep: async (ms) => {
      t.clock.now += ms;
    },
    prompt: 'You are my orchestrator.',
    title: 'Orchestrator',
    label: 'My hosted orchestrator',
  };
  return { t, env, answers };
}

/** The agent list the claim reads, one state per read (the last repeats; null: the agent is gone). */
function agentsSay(t: TaskWorld, ...states: (string | null)[]) {
  mocks.loadAgents.mockImplementation(async () => {
    const state = states.length > 1 ? states.shift()! : states[0]!;
    setAgents(t.store, state === null ? [] : ([{ agentId: PAIRING, state }] as never));
  });
}

beforeEach(() => {
  for (const mock of Object.values(mocks)) mock.mockReset();
  mocks.prepareTask.mockResolvedValue({ body: { task_id: TASK, wg_id: 'w', events: [] } });
  mocks.sendTask.mockResolvedValue({});
  mocks.loadTask.mockResolvedValue({ task_id: TASK });
  mocks.prepareFollowUp.mockResolvedValue({ event: 1 });
  mocks.sendFollowUp.mockResolvedValue(SESSION);
  mocks.requestOrchestrator.mockResolvedValue({ sessionId: SESSION });
  mocks.waitForPairing.mockResolvedValue({ sessionId: SESSION, pairing: { pairingId: PAIRING } });
  mocks.checkSessionPairing.mockResolvedValue({ pairingId: PAIRING });
  mocks.pairingGen.mockResolvedValue(2);
  mocks.preparePairing.mockResolvedValue({ pairingId: PAIRING });
  mocks.confirmPairing.mockResolvedValue(undefined);
  mocks.handOver.mockResolvedValue(undefined);
});

describe('parseHosted', () => {
  it('reads none, a task without a session and a full answer, and refuses a malformed one', async () => {
    const { t } = await scene();
    expect(parseHosted({ orchestrator: null })).toBeNull();
    expect(parseHosted(hosted(t, null))).toMatchObject({ taskId: TASK, orgId: t.org, session: null, agent: null });
    const full = parseHosted(hosted(t, { ...running(), device_id: 'd' }, ACTIVE));
    expect(full?.session).toEqual({ sessionId: SESSION, state: 'idle', deviceId: 'd' });
    expect(full?.agent).toEqual({ agentId: PAIRING, state: 'active' });
    const base = hosted(t, null).orchestrator as Answer;
    for (const bad of [
      null,
      {},
      { orchestrator: 1 },
      { orchestrator: { ...base, task_id: 3 } },
      { orchestrator: { ...base, session: 'x' } },
      { orchestrator: { ...base, agent: 'x' } },
    ]) {
      expect(() => parseHosted(bad)).toThrow(HubError);
    }
  });

  it('loads through the client and finds only the private organization', async () => {
    const s = await scene();
    s.answers.push({ orchestrator: null });
    expect(await loadHosted(s.t.client)).toBeNull();
    ensureOrg(s.t.store, '01a22cdd-0000-7000-8000-000000000000'); // known, its log not read yet
    expect(privateOrg(s.t.context, s.t.me.id)).toBe(s.t.org);
    expect(privateOrg(s.t.context, s.t.devices[0]!.id)).toBeNull();
    const shared = await scene({ private: false });
    expect(privateOrg(shared.t.context, shared.t.me.id)).toBeNull();
  });
});

describe('startHosted', () => {
  it('opens an active orchestrator at once', async () => {
    const s = await scene();
    s.answers.push(hosted(s.t, running('working'), ACTIVE));
    const steps: Step[] = [];
    const started = await startHosted(s.env, (step) => steps.push(step));
    expect(started).toEqual({ orgId: s.t.org, taskId: TASK, sessionId: SESSION });
    expect(steps).toEqual(['find', 'session', 'ready']);
    expect(mocks.requestOrchestrator).not.toHaveBeenCalled();
    expect(await startHosted(s.env)).toEqual(started); // the default progress reports nowhere
  });

  it('creates it in the private organization, waits for the session and approves it in the background', async () => {
    const s = await scene();
    s.answers.push(
      { orchestrator: null },
      hosted(s.t, null),
      hosted(s.t, running('starting')),
      hosted(s.t, running('idle')),
    );
    agentsSay(s.t, 'confirmed', 'active');
    const steps: Step[] = [];
    const started = await startHosted(s.env, (step) => steps.push(step));
    expect(started.sessionId).toBe(SESSION);
    expect(steps).toEqual(['find', 'create', 'session', 'pairing', 'ready']);
    expect(mocks.prepareTask).toHaveBeenCalledWith(s.t.context, {
      org: s.t.org,
      wg: s.t.wg,
      prompt: 'You are my orchestrator.',
      title: 'Orchestrator',
    });
    expect(mocks.sendTask.mock.calls[0]![1].body.orchestrator).toBe(true);
    // a task without a session yet is prompted once, then waited for
    expect(mocks.sendFollowUp).toHaveBeenCalledTimes(1);
    expect(mocks.checkSessionPairing.mock.calls[0]![3]).toBe(s.t.world.state);
    expect(mocks.checkSessionPairing.mock.calls[0]![4]).toBe(s.t.me.id);
    expect(mocks.preparePairing.mock.calls[0]![1]).toMatchObject({ name: 'My hosted orchestrator', host: 'DFX' });
    expect(mocks.confirmPairing).toHaveBeenCalledTimes(1);
    expect(mocks.handOver.mock.calls[0]![3]).toBe(SESSION);
    expect(mocks.loadAgents).toHaveBeenCalledTimes(2);
  });

  it('checks the pairing without a log state while the organization log is not read yet', async () => {
    const s = await scene();
    const unread = '01a22cdd-0000-7000-8000-000000000000';
    ensureOrg(s.t.store, unread);
    const answer = hosted(s.t, running('idle'));
    s.answers.push({ orchestrator: { ...(answer.orchestrator as Answer), org_id: unread } });
    agentsSay(s.t, 'active');
    await expect(startHosted(s.env)).resolves.toEqual({ orgId: unread, taskId: TASK, sessionId: SESSION });
    expect(mocks.checkSessionPairing.mock.calls[0]![3]).toBeNull();
  });

  it('prompts an ended session again and replaces a closed orchestrator', async () => {
    const s = await scene();
    s.answers.push(
      hosted(s.t, running('stopped'), null, 'closed'),
      hosted(s.t, running('stopped')),
      hosted(s.t, running('stopped')),
      hosted(s.t, running('working'), ACTIVE),
    );
    await startHosted(s.env);
    expect(mocks.sendTask).toHaveBeenCalledTimes(1);
    expect(mocks.sendFollowUp).toHaveBeenCalledTimes(1);
  });

  it('refuses without an unlocked identity, without a private organization and when nothing comes', async () => {
    const s = await scene();
    s.answers.push({ orchestrator: null });
    setIdentity(s.t.store, null);
    await expect(startHosted(s.env)).rejects.toMatchObject({ code: 'unauthorized' });
    const shared = await scene({ private: false });
    shared.answers.push({ orchestrator: null });
    await expect(startHosted(shared.env)).rejects.toMatchObject({ code: 'orchestrator_unavailable' });
    const lost = await scene();
    lost.answers.push({ orchestrator: null });
    await expect(startHosted(lost.env)).rejects.toMatchObject({ code: 'unavailable' });
  });

  it('gives up waiting for the session after START_MS, when the page left or when it disappears', async () => {
    const slow = await scene();
    slow.answers.push(hosted(slow.t, running('starting')));
    await expect(startHosted(slow.env)).rejects.toMatchObject({ code: 'unavailable' });
    expect(slow.t.clock.now - START_MS).toBeGreaterThanOrEqual(0);
    const left = await scene();
    left.answers.push(hosted(left.t, running('starting')));
    await expect(startHosted({ ...left.env, live: () => false })).rejects.toMatchObject({ code: 'unavailable' });
    const gone = await scene();
    gone.answers.push(hosted(gone.t, running('starting')), { orchestrator: null });
    await expect(startHosted(gone.env)).rejects.toMatchObject({ code: 'unavailable' });
  });

  it('fails when the claim fails, takes too long or the page left, and passes refusals on', async () => {
    const failed = await scene();
    failed.answers.push(hosted(failed.t, running()));
    agentsSay(failed.t, 'confirmed', null);
    await expect(startHosted(failed.env)).rejects.toMatchObject({ code: 'unavailable' });
    const slow = await scene();
    slow.answers.push(hosted(slow.t, running()));
    agentsSay(slow.t, 'confirmed');
    await expect(startHosted(slow.env)).rejects.toMatchObject({ code: 'unavailable' });
    expect(slow.t.clock.now - CLAIM_MS).toBeGreaterThanOrEqual(0);
    const left = await scene();
    left.answers.push(hosted(left.t, running()));
    agentsSay(left.t, 'confirmed');
    let reads = 0;
    await expect(startHosted({ ...left.env, live: () => reads++ < 1 })).rejects.toMatchObject({ code: 'unavailable' });
    const refused = await scene();
    refused.answers.push(hosted(refused.t, running()));
    mocks.checkSessionPairing.mockRejectedValueOnce(new HubError('pairing_mismatch', 0));
    await expect(startHosted(refused.env)).rejects.toMatchObject({ code: 'pairing_mismatch' });
    // the identity locked while the page waited: the normal sign-in
    const locked = await scene();
    locked.t.client.on('GET /v1/me/orchestrator', () => {
      setIdentity(locked.t.store, null);
      return hosted(locked.t, running());
    });
    await expect(startHosted(locked.env)).rejects.toMatchObject({ code: 'unauthorized' });
  });
});
