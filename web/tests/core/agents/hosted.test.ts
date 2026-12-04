// U-WEB-core (ADR-320): the hosted orchestrator started in the background – found or created in the user's private
// organization with `orchestrator: true`, its main session waited for (an ended one prompted again), the approval of
// ADR-082 section 6 run without a dialog with the unlocked identity, the claim waited for; every refusal ends the start
// with its code, a locked identity with `unauthorized`.
import { beforeEach, describe, expect, it, vi } from 'vitest';
import {
  CLAIM_MS,
  type HostedEnv,
  type HostedStatus,
  loadHosted,
  parseHosted,
  privateOrg,
  RESUME_MS,
  START_MS,
  type Started,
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

/** The status the hub computes (`agent_hub.agents.hosted.status`) for the answer's session and agent. */
function statusOf(session: Answer | null, agent: Answer | null, taskState: string): Answer {
  const base = { step: null, since: T, reason: null, until: null, resumable: false, prompt_waiting: false };
  if (taskState === 'closed') return { ...base, phase: 'closed' };
  const state = session?.state as string | undefined;
  if (state === undefined || state === 'stopped' || state === 'failed')
    return { ...base, phase: 'ended', resumable: true };
  if (state === 'working' || state === 'idle')
    return { ...base, phase: agent?.state === 'active' ? 'running' : 'connecting' };
  if (state === 'suspended') return { ...base, phase: 'paused', resumable: true };
  return { ...base, phase: 'starting', step: state };
}

function hosted(
  t: TaskWorld,
  session: Answer | null,
  agent: Answer | null = null,
  taskState = 'working',
  status: Answer = statusOf(session, agent, taskState),
): Answer {
  return {
    orchestrator: {
      task_id: TASK,
      org_id: t.org,
      wg_id: t.wg,
      task_state: taskState,
      created_at: T,
      session,
      agent,
      status,
    },
  };
}

const running = (state = 'idle'): Answer => ({ session_id: SESSION, state, device_id: null });
const ACTIVE = { agent_id: PAIRING, state: 'active' };
const UNTIL = '2026-11-30T13:00:00.000Z';
const QUOTA = {
  phase: 'paused',
  step: null,
  since: T,
  reason: 'model_quota_exhausted',
  until: UNTIL,
  resumable: false,
  prompt_waiting: false,
};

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
    resume: 'Continue.',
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
    expect(full?.status).toEqual({
      phase: 'running',
      step: null,
      since: Date.parse(T),
      reason: null,
      until: null,
      resumable: false,
      promptWaiting: false,
    });
    const paused = parseHosted(hosted(t, running('suspended'), ACTIVE, 'idle', QUOTA));
    expect(paused?.status).toMatchObject({
      phase: 'paused',
      reason: 'model_quota_exhausted',
      until: Date.parse(UNTIL),
    });
    const base = hosted(t, null).orchestrator as Answer;
    const status = base.status as Answer;
    for (const bad of [
      null,
      {},
      { orchestrator: 1 },
      { orchestrator: { ...base, task_id: 3 } },
      { orchestrator: { ...base, session: 'x' } },
      { orchestrator: { ...base, agent: 'x' } },
      { orchestrator: { ...base, status: undefined } },
      { orchestrator: { ...base, status: { ...status, phase: 'sleeping' } } },
      { orchestrator: { ...base, status: { ...status, resumable: 'yes' } } },
      { orchestrator: { ...base, status: { ...status, prompt_waiting: undefined } } },
      { orchestrator: { ...base, status: { ...status, step: 4 } } },
    ]) {
      expect(() => parseHosted(bad)).toThrow(HubError);
    }
    // a malformed time is refused by the time parser, as `created_at` is
    expect(() => parseHosted({ orchestrator: { ...base, status: { ...status, until: 'soon' } } })).toThrow(
      'header_invalid',
    );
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
    const started = (await startHosted(s.env, (step) => steps.push(step))) as Started;
    expect(started.sessionId).toBe(SESSION);
    expect([...new Set(steps)]).toEqual(['find', 'create', 'session', 'resume', 'pairing', 'ready']);
    expect(mocks.prepareTask).toHaveBeenCalledWith(s.t.context, {
      org: s.t.org,
      wg: s.t.wg,
      prompt: 'You are my orchestrator.',
      title: 'Orchestrator',
    });
    expect(mocks.sendTask.mock.calls[0]![1].body.orchestrator).toBe(true);
    // a task without a session yet is prompted once, then waited for
    expect(mocks.sendFollowUp).toHaveBeenCalledTimes(1);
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
    await startHosted(s.env);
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

  it('holds a pause that cannot go on now, without a prompt, and reports the status with each step', async () => {
    const s = await scene();
    s.answers.push(hosted(s.t, running('suspended'), ACTIVE, 'idle', QUOTA));
    const seen: [Step, HostedStatus | null][] = [];
    const outcome = await startHosted(s.env, (step, status) => seen.push([step, status]));
    expect(outcome).toEqual({
      held: {
        phase: 'paused',
        step: null,
        since: Date.parse(T),
        reason: 'model_quota_exhausted',
        until: Date.parse(UNTIL),
        resumable: false,
        promptWaiting: false,
      },
      resumed: false,
    });
    expect(mocks.sendFollowUp).not.toHaveBeenCalled();
    expect(seen.map(([step, status]) => [step, status?.phase ?? null])).toEqual([
      ['find', null],
      ['session', 'paused'],
    ]);
  });

  it('never sends a second prompt while one waits: a paused one is held, an ended one is waited for', async () => {
    const waits = { ...QUOTA, until: null, resumable: false, prompt_waiting: true };
    const paused = await scene();
    paused.answers.push(hosted(paused.t, running('suspended'), ACTIVE, 'idle', waits));
    expect(await startHosted(paused.env)).toMatchObject({ held: { promptWaiting: true }, resumed: false });
    const ended = await scene();
    const carried = { ...waits, phase: 'ended', reason: 'agent_exited' };
    ended.answers.push(
      hosted(ended.t, running('failed'), null, 'failed', carried),
      hosted(ended.t, running('working'), ACTIVE),
    );
    expect(await startHosted(ended.env)).toMatchObject({ taskId: TASK });
    expect(mocks.sendFollowUp).not.toHaveBeenCalled();
  });

  it('continues a resumable pause with the resume prompt once and opens it when it runs', async () => {
    const s = await scene();
    s.answers.push(
      hosted(s.t, running('suspended'), ACTIVE, 'idle'),
      hosted(s.t, running('suspended'), ACTIVE, 'idle'),
      hosted(s.t, running('resuming'), ACTIVE),
      hosted(s.t, running('working'), ACTIVE),
    );
    const started = (await startHosted(s.env)) as Started;
    expect(started.sessionId).toBe(SESSION);
    expect(mocks.sendFollowUp).toHaveBeenCalledTimes(1);
    expect(mocks.prepareFollowUp.mock.calls[0]![2]).toBe('Continue.');
    expect(mocks.requestOrchestrator).not.toHaveBeenCalled();
  });

  it('holds a pause that stays after the resume prompt, and fails when the task is closed meanwhile', async () => {
    const s = await scene();
    s.answers.push(hosted(s.t, running('suspended'), ACTIVE, 'idle'));
    const outcome = await startHosted(s.env);
    expect(outcome).toMatchObject({ held: { phase: 'paused', resumable: true }, resumed: true });
    expect(s.t.clock.now - RESUME_MS).toBeGreaterThanOrEqual(0);
    expect(mocks.sendFollowUp).toHaveBeenCalledTimes(1);
    const closed = await scene();
    closed.answers.push(hosted(closed.t, running('suspended'), ACTIVE, 'idle'), hosted(closed.t, null, null, 'closed'));
    await expect(startHosted(closed.env)).rejects.toMatchObject({ code: 'unavailable' });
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

  it('hands a start longer than START_MS to the live view, and stops when the page left or it disappears', async () => {
    const slow = await scene();
    slow.answers.push(hosted(slow.t, running('vm_assigning')));
    expect(await startHosted(slow.env)).toMatchObject({
      held: { phase: 'starting', step: 'vm_assigning' },
      resumed: false,
    });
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
