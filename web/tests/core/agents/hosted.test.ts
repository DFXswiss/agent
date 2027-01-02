// U-WEB-core (ADR-320, ADR-763): the user's one hosted orchestrator and its start in the background – found, or created
// once in the user's private organization with `orchestrator: true` (a refusal because it exists already reads it
// again: get or create, never two), its main session waited for (an ended or closed one prompted again), the approval of
// ADR-082 section 6 run without a dialog with the unlocked identity, the claim waited for; every other refusal ends the
// start with its code, a locked identity with `unauthorized`.
import { beforeEach, describe, expect, it, vi } from 'vitest';
import {
  CLAIM_MISSING,
  CLAIM_MS,
  type HostedEnv,
  type HostedLocks,
  type HostedStatus,
  isExists,
  isTaken,
  loadHosted,
  lockName,
  parseHosted,
  privateOrg,
  reconnecting,
  RESUME_MS,
  START_MS,
  type Started,
  startHosted,
  type Step,
  stopOf,
} from '../../../src/core/agents/hosted';
import type { ConfirmGate } from '../../../src/core/agents/pairing';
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
  grantFullAccess: vi.fn(),
}));
vi.mock('../../../src/core/agents/grant', async (original) => ({
  ...(await original<typeof import('../../../src/core/agents/grant')>()),
  grantFullAccess: mocks.grantFullAccess,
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
const OTHER = '01a22cd6-b129-7aaa-b1b6-1149bfc846bc';
const SESSION = '01a22cdd-9c7d-774b-b550-7da7c7bb9bee';
const PAIRING = '01a22cdd-9c7d-7aaa-b550-7da7c7bb9bee';
const T = '2026-11-30T12:00:00.000Z';
const USED = '2026-11-30T12:05:00.000Z';

type Answer = Record<string, unknown>;

/** The status the hub computes (`agent_hub.agents.hosted.status`) for the answer's session and agent. */
function statusOf(session: Answer | null, agent: Answer | null, taskState: string): Answer {
  const base = { step: null, since: T, reason: null, until: null, resumable: false, prompt_waiting: false };
  if (taskState === 'closed') return { ...base, phase: 'closed', resumable: true };
  const state = session?.state as string | undefined;
  if (state === undefined || state === 'stopped' || state === 'failed')
    return { ...base, phase: 'ended', resumable: true };
  if (state === 'working' || state === 'idle')
    return { ...base, phase: agent?.state === 'active' ? 'running' : 'connecting' };
  if (state === 'suspended') return { ...base, phase: 'paused', resumable: true };
  return { ...base, phase: 'starting', step: state };
}

function entry(
  t: TaskWorld,
  session: Answer | null,
  agent: Answer | null = null,
  task = TASK,
  taskState = 'working',
  status: Answer = statusOf(session, agent, taskState),
): Answer {
  return {
    task_id: task,
    number: 1,
    org_id: t.org,
    wg_id: t.wg,
    task_state: taskState,
    created_at: T,
    session,
    agent,
    status,
  };
}

/** The answer of `GET /v1/me/orchestrator` naming `found` (null: the user has none). */
function named(found: Answer | null): Answer {
  return { orchestrator: found, orchestrators: found === null || found.task_state === 'closed' ? [] : [found] };
}

/** The answer with the orchestrator of `TASK` in this state. */
function hosted(
  t: TaskWorld,
  session: Answer | null,
  agent: Answer | null = null,
  taskState = 'working',
  status: Answer = statusOf(session, agent, taskState),
): Answer {
  return named(entry(t, session, agent, TASK, taskState, status));
}

const NONE = { orchestrator: null, orchestrators: [] };
const running = (state = 'idle'): Answer => ({ session_id: SESSION, state, device_id: null });
const ACTIVE = { agent_id: PAIRING, state: 'active', last_used_at: USED };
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
const EXISTS = () => new HubError('orchestrator_unavailable', 409, { reason: 'exists' });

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
  mocks.prepareTask.mockResolvedValue({ taskId: TASK, body: { task_id: TASK, wg_id: 'w', events: [] } });
  mocks.sendTask.mockResolvedValue({});
  mocks.loadTask.mockResolvedValue({ task_id: TASK });
  mocks.prepareFollowUp.mockResolvedValue({ event: 1 });
  mocks.sendFollowUp.mockResolvedValue(SESSION);
  mocks.requestOrchestrator.mockResolvedValue({ sessionId: SESSION });
  mocks.waitForPairing.mockResolvedValue({ sessionId: SESSION, pairing: { pairingId: PAIRING } });
  // a pairing that does not expire while a test runs (the tests of the expiry name their own)
  mocks.checkSessionPairing.mockResolvedValue({ pairingId: PAIRING, expiresAt: Number.MAX_SAFE_INTEGER });
  mocks.pairingGen.mockResolvedValue(2);
  mocks.preparePairing.mockResolvedValue({ pairingId: PAIRING });
  mocks.confirmPairing.mockImplementation(async (_context, prepared) => prepared);
  mocks.handOver.mockResolvedValue(undefined);
  mocks.grantFullAccess.mockResolvedValue(undefined);
});

describe('parseHosted', () => {
  it('reads none, a task without a session, a closed one and a full answer, and refuses a malformed one', async () => {
    const { t } = await scene();
    expect(parseHosted(NONE)).toBeNull();
    expect(parseHosted(hosted(t, null))).toMatchObject({ taskId: TASK, orgId: t.org, session: null, agent: null });
    expect(parseHosted(hosted(t, null, null, 'closed'))?.status).toMatchObject({ phase: 'closed', resumable: true });
    const full = parseHosted(
      hosted(t, { ...running(), device_id: 'd' }, { agent_id: PAIRING, state: 'confirmed', last_used_at: null }),
    );
    expect(full?.session).toEqual({ sessionId: SESSION, state: 'idle', deviceId: 'd' });
    expect(full?.agent).toEqual({ agentId: PAIRING, state: 'confirmed', lastUsedAt: null });
    expect(full?.status).toEqual({
      phase: 'connecting',
      step: null,
      since: Date.parse(T),
      reason: null,
      until: null,
      resumable: false,
      promptWaiting: false,
    });
    expect(parseHosted(hosted(t, running(), ACTIVE))?.agent).toEqual({
      agentId: PAIRING,
      state: 'active',
      lastUsedAt: Date.parse(USED),
    });
    const paused = parseHosted(hosted(t, running('suspended'), ACTIVE, 'idle', QUOTA));
    expect(paused?.status).toMatchObject({
      phase: 'paused',
      reason: 'model_quota_exhausted',
      until: Date.parse(UNTIL),
    });
    const base = entry(t, null);
    const status = base.status as Answer;
    for (const bad of [
      null,
      {},
      { orchestrators: [] },
      { orchestrator: 1 },
      { orchestrator: { ...base, task_id: 3 } },
      { orchestrator: { ...base, session: 'x' } },
      { orchestrator: { ...base, agent: 'x' } },
      { orchestrator: { ...base, agent: { ...ACTIVE, last_used_at: 3 } } },
      { orchestrator: { ...base, status: undefined } },
      { orchestrator: { ...base, status: { ...status, phase: 'sleeping' } } },
      { orchestrator: { ...base, status: { ...status, resumable: 'yes' } } },
      { orchestrator: { ...base, status: { ...status, prompt_waiting: undefined } } },
      { orchestrator: { ...base, status: { ...status, step: 4 } } },
    ]) {
      expect(() => parseHosted(bad)).toThrow('header_invalid');
    }
    // a malformed time is refused by the time parser, as `created_at` is
    expect(() => parseHosted({ orchestrator: { ...base, status: { ...status, until: 'soon' } } })).toThrow(
      'header_invalid',
    );
  });

  it('loads through the client and finds only the private organization', async () => {
    const s = await scene();
    s.answers.push(NONE);
    expect(await loadHosted(s.t.client)).toBeNull();
    ensureOrg(s.t.store, '01a22cdd-0000-7000-8000-000000000000'); // known, its log not read yet
    expect(privateOrg(s.t.context, s.t.me.id)).toBe(s.t.org);
    expect(privateOrg(s.t.context, s.t.devices[0]!.id)).toBeNull();
    const shared = await scene({ private: false });
    expect(privateOrg(shared.t.context, shared.t.me.id)).toBeNull();
  });

  it('knows the refusal of a second one', () => {
    expect(isExists(EXISTS())).toBe(true);
    expect(isExists(new HubError('orchestrator_unavailable', 409, { reason: 'not_private' }))).toBe(false);
    expect(isExists(new HubError('orchestrator_unavailable', 409, null))).toBe(false);
    expect(isExists(new HubError('unavailable', 0, { reason: 'exists' }))).toBe(false);
    expect(isExists(new Error('exists'))).toBe(false);
  });
});

describe('startHosted', () => {
  it('opens the active orchestrator at once and creates nothing', async () => {
    const s = await scene();
    s.answers.push(hosted(s.t, running('working'), ACTIVE));
    const steps: [Step, string | null][] = [];
    const started = await startHosted(s.env, (step, task) => steps.push([step, task]));
    expect(started).toEqual({ orgId: s.t.org, taskId: TASK, sessionId: SESSION });
    expect(steps).toEqual([
      ['find', null],
      ['session', TASK],
      ['ready', TASK],
    ]);
    expect(mocks.requestOrchestrator).not.toHaveBeenCalled();
    expect(mocks.prepareTask).not.toHaveBeenCalled();
    expect(mocks.sendTask).not.toHaveBeenCalled();
    expect(await startHosted(s.env)).toEqual(started); // the default progress reports nowhere; the same one again
  });

  it('creates it on first use, waits for the session and approves it in the background', async () => {
    const s = await scene();
    s.answers.push(NONE, hosted(s.t, null), hosted(s.t, running('starting')), hosted(s.t, running('idle')));
    agentsSay(s.t, 'confirmed', 'active');
    const steps: [Step, string | null][] = [];
    const started = (await startHosted(s.env, (step, task) => steps.push([step, task]))) as Started;
    expect(started.sessionId).toBe(SESSION);
    expect(steps.slice(0, 3)).toEqual([
      ['find', null],
      ['create', null],
      // the page learns the prepared task before it is sent
      ['create', TASK],
    ]);
    expect([...new Set(steps.slice(3).map(([step]) => step))]).toEqual(['session', 'resume', 'pairing', 'ready']);
    expect(mocks.prepareTask).toHaveBeenCalledWith(s.t.context, {
      org: s.t.org,
      wg: s.t.wg,
      prompt: 'You are my orchestrator.',
      title: 'Orchestrator',
    });
    expect(mocks.sendTask).toHaveBeenCalledTimes(1);
    expect(mocks.sendTask.mock.calls[0]![1].body.orchestrator).toBe(true);
    // a task without a session yet is prompted once, then waited for
    expect(mocks.sendFollowUp).toHaveBeenCalledTimes(1);
    expect(mocks.checkSessionPairing.mock.calls[0]![4]).toBe(s.t.me.id);
    expect(mocks.preparePairing.mock.calls[0]![1]).toMatchObject({ name: 'My hosted orchestrator', host: 'DFX' });
    expect(mocks.confirmPairing).toHaveBeenCalledTimes(1);
    expect(mocks.handOver.mock.calls[0]![3]).toBe(SESSION);
    expect(mocks.loadAgents).toHaveBeenCalledTimes(2);
  });

  it('gives the orchestrator its full access with the start: remembered first, stated once it claimed (ADR-4749)', async () => {
    const s = await scene();
    s.answers.push(hosted(s.t, running('idle')));
    agentsSay(s.t, 'confirmed', 'active');
    const order: string[] = [];
    const remembered: [string, readonly string[]][] = [];
    const prefs = {
      addStatedFull: (user: string, agents: readonly string[]) => {
        order.push('remembered');
        remembered.push([user, agents]);
      },
    };
    mocks.confirmPairing.mockImplementation(async (_context, prepared) => (order.push('confirmed'), prepared));
    mocks.grantFullAccess.mockImplementation(async () => void order.push('stated'));
    const started = (await startHosted({ ...s.env, prefs })) as Started;
    expect(started.sessionId).toBe(SESSION);
    // one start, nothing asked: the statement is sent only after the claim, when the hub takes it
    expect(remembered).toEqual([[s.t.me.id, [PAIRING]]]);
    expect(order).toEqual(['remembered', 'confirmed', 'stated']);
    expect(mocks.loadAgents).toHaveBeenCalledTimes(2);
    expect(mocks.grantFullAccess.mock.calls.map(([context, agent]) => [context === s.t.context, agent])).toEqual([
      [true, PAIRING],
    ]);
    // a log that does not take the statement yet never fails the start: the job `agents` goes on there
    mocks.grantFullAccess.mockReset().mockRejectedValue(new HubError('peer_outdated', 409));
    s.answers.length = 0;
    s.answers.push(hosted(s.t, running('idle')));
    agentsSay(s.t, 'active');
    expect(((await startHosted({ ...s.env, prefs })) as Started).sessionId).toBe(SESSION);
    expect(mocks.grantFullAccess).toHaveBeenCalledTimes(1);
  });

  it('goes on with the one the hub stored when a creation raced with another one (get or create)', async () => {
    const s = await scene();
    // another tab created it between the reading and the sending: the hub refuses this one and names the other
    s.answers.push(NONE, named(entry(s.t, running('working'), ACTIVE, OTHER)));
    mocks.sendTask.mockRejectedValueOnce(EXISTS());
    const started = await startHosted(s.env);
    expect(started).toEqual({ orgId: s.t.org, taskId: OTHER, sessionId: SESSION });
    expect(mocks.sendTask).toHaveBeenCalledTimes(1);
    expect(mocks.sendFollowUp).not.toHaveBeenCalled();
  });

  it('checks the pairing without a log state while the organization log is not read yet', async () => {
    const s = await scene();
    const unread = '01a22cdd-0000-7000-8000-000000000000';
    ensureOrg(s.t.store, unread);
    s.answers.push(named({ ...entry(s.t, running('idle')), org_id: unread }));
    agentsSay(s.t, 'active');
    await startHosted(s.env);
    expect(mocks.checkSessionPairing.mock.calls[0]![3]).toBeNull();
  });

  it('prompts an ended session again with the first prompt', async () => {
    const s = await scene();
    s.answers.push(
      hosted(s.t, running('stopped')),
      hosted(s.t, running('stopped')),
      hosted(s.t, running('working'), ACTIVE),
    );
    await startHosted(s.env);
    expect(mocks.sendTask).not.toHaveBeenCalled();
    expect(mocks.sendFollowUp).toHaveBeenCalledTimes(1);
    expect(mocks.prepareFollowUp.mock.calls[0]![2]).toBe('You are my orchestrator.');
  });

  it('reopens a closed one with the first prompt: the same task, no new one (ADR-763 section 5)', async () => {
    const s = await scene();
    s.answers.push(
      hosted(s.t, running('stopped'), null, 'closed'),
      hosted(s.t, running('requested')),
      hosted(s.t, running('working'), ACTIVE),
    );
    const started = await startHosted(s.env);
    expect(started).toMatchObject({ taskId: TASK });
    expect(mocks.sendTask).not.toHaveBeenCalled();
    expect(mocks.loadTask).toHaveBeenCalledWith(s.t.context, TASK);
    expect(mocks.prepareFollowUp.mock.calls[0]![2]).toBe('You are my orchestrator.');
  });

  it('holds a pause that cannot go on now, without a prompt, and reports the status with each step', async () => {
    const s = await scene();
    s.answers.push(hosted(s.t, running('suspended'), ACTIVE, 'idle', QUOTA));
    const seen: [Step, HostedStatus | null][] = [];
    const outcome = await startHosted(s.env, (step, _task, status) => seen.push([step, status]));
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

  it('never sends a second prompt to a paused orchestrator a prompt already waits for', async () => {
    const waits = { ...QUOTA, until: null, resumable: false, prompt_waiting: true };
    const paused = await scene();
    paused.answers.push(hosted(paused.t, running('suspended'), ACTIVE, 'idle', waits));
    expect(await startHosted(paused.env)).toMatchObject({ held: { promptWaiting: true }, resumed: false });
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

  it('holds a pause that stays after the resume prompt, and fails when the hub names another one meanwhile', async () => {
    const s = await scene();
    s.answers.push(hosted(s.t, running('suspended'), ACTIVE, 'idle'));
    const outcome = await startHosted(s.env);
    expect(outcome).toMatchObject({ held: { phase: 'paused', resumable: true }, resumed: true });
    expect(s.t.clock.now - RESUME_MS).toBeGreaterThanOrEqual(0);
    expect(mocks.sendFollowUp).toHaveBeenCalledTimes(1);
    const other = await scene();
    other.answers.push(
      hosted(other.t, running('suspended'), ACTIVE, 'idle'),
      named(entry(other.t, running('working'), ACTIVE, OTHER)),
    );
    await expect(startHosted(other.env)).rejects.toMatchObject({ code: 'unavailable', detail: { stop: 'changed' } });
  });

  it('refuses without an unlocked identity, without a private organization, on other refusals and when nothing comes', async () => {
    const s = await scene();
    s.answers.push(NONE);
    setIdentity(s.t.store, null);
    await expect(startHosted(s.env)).rejects.toMatchObject({ code: 'unauthorized' });
    const shared = await scene({ private: false });
    shared.answers.push(NONE);
    await expect(startHosted(shared.env)).rejects.toMatchObject({ code: 'orchestrator_unavailable' });
    // created, but the hub names none afterwards
    const lost = await scene();
    lost.answers.push(NONE);
    await expect(startHosted(lost.env)).rejects.toMatchObject({ code: 'unavailable', detail: { stop: 'changed' } });
    // the sending fails otherwise: the refusal ends the start (a retry reads the hub first)
    const unsent = await scene();
    unsent.answers.push(NONE);
    mocks.sendTask.mockRejectedValueOnce(new HubError('orchestrator_unavailable', 409, { reason: 'not_private' }));
    const unsentSteps: [Step, string | null][] = [];
    await expect(startHosted(unsent.env, (step, task) => unsentSteps.push([step, task]))).rejects.toMatchObject({
      code: 'orchestrator_unavailable',
    });
    expect(unsentSteps).toEqual([
      ['find', null],
      ['create', null],
      ['create', TASK],
    ]);
  });

  it('sends nothing more once the page no longer follows the start (left, or a newer start began)', async () => {
    // before the creation is sent
    const create = await scene();
    create.answers.push(NONE);
    const notSent = { ...create.env, live: () => mocks.prepareTask.mock.calls.length === 0 };
    await expect(startHosted(notSent)).rejects.toMatchObject({ code: 'unavailable' });
    expect(mocks.prepareTask).toHaveBeenCalledTimes(1);
    expect(mocks.sendTask).not.toHaveBeenCalled();
    // before the prompt of an ended (or closed) one is sent
    const ended = await scene();
    ended.answers.push(hosted(ended.t, running('stopped'), null, 'closed'));
    const noPrompt = { ...ended.env, live: () => mocks.prepareFollowUp.mock.calls.length === 0 };
    await expect(startHosted(noPrompt)).rejects.toMatchObject({ code: 'unavailable' });
    expect(mocks.prepareFollowUp).toHaveBeenCalledTimes(1);
    expect(mocks.sendFollowUp).not.toHaveBeenCalled();
    // before each step of the approval: the request, the confirmation, the handover
    const pairing = await scene();
    pairing.answers.push(hosted(pairing.t, running()));
    await expect(startHosted({ ...pairing.env, live: () => false })).rejects.toMatchObject({ code: 'unavailable' });
    expect(mocks.requestOrchestrator).not.toHaveBeenCalled();
    const confirm = await scene();
    confirm.answers.push(hosted(confirm.t, running()));
    const noConfirm = { ...confirm.env, live: () => mocks.preparePairing.mock.calls.length === 0 };
    await expect(startHosted(noConfirm)).rejects.toMatchObject({ code: 'unavailable' });
    expect(mocks.requestOrchestrator).toHaveBeenCalledTimes(1);
    expect(mocks.confirmPairing).not.toHaveBeenCalled();
    const hand = await scene();
    hand.answers.push(hosted(hand.t, running()));
    const before = mocks.confirmPairing.mock.calls.length;
    const noHandOver = { ...hand.env, live: () => mocks.confirmPairing.mock.calls.length === before };
    await expect(startHosted(noHandOver)).rejects.toMatchObject({ code: 'unavailable' });
    expect(mocks.confirmPairing).toHaveBeenCalledTimes(before + 1);
    expect(mocks.handOver).not.toHaveBeenCalled();
  });

  it('hands a start longer than START_MS to the live view, and stops when the page left or the one disappears', async () => {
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
    gone.answers.push(hosted(gone.t, running('starting')), NONE);
    await expect(startHosted(gone.env)).rejects.toMatchObject({ code: 'unavailable', detail: { stop: 'changed' } });
  });

  it('fails when the claim fails, takes too long or the page left, and passes refusals on', async () => {
    const failed = await scene();
    failed.answers.push(hosted(failed.t, running()));
    agentsSay(failed.t, 'confirmed', null);
    await expect(startHosted(failed.env)).rejects.toMatchObject({
      code: 'unavailable',
      detail: { stop: 'claim_failed' },
    });
    // the claim did not come within CLAIM_MS: said as such, never as a platform that cannot be reached
    const slow = await scene();
    slow.answers.push(hosted(slow.t, running()));
    agentsSay(slow.t, 'confirmed');
    const late = startHosted(slow.env).catch((caught: unknown) => caught);
    expect(stopOf(await late)).toBe('claim');
    expect(slow.t.clock.now - CLAIM_MS).toBeGreaterThanOrEqual(0);
    const left = await scene();
    left.answers.push(hosted(left.t, running()));
    agentsSay(left.t, 'confirmed');
    // live through the three steps of the approval, left while the claim is awaited
    let reads = 0;
    const handedOver = mocks.handOver.mock.calls.length;
    await expect(startHosted({ ...left.env, live: () => reads++ < 3 })).rejects.toMatchObject({
      code: 'unavailable',
      detail: null,
    });
    expect(mocks.handOver).toHaveBeenCalledTimes(handedOver + 1);
    expect(reads).toBe(4);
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

/** `navigator.locks` of one browser: exclusive locks by name, granted in the order requested; `ifAvailable` answers
 * null at once while the lock is held. */
function browserLocks(): HostedLocks & { readonly names: string[] } {
  const held = new Set<string>();
  const queues = new Map<string, (() => void)[]>();
  const names: string[] = [];
  return {
    names,
    async request<T>(name: string, options: { readonly ifAvailable?: boolean }, run: (lock: unknown) => Promise<T>) {
      names.push(name);
      if (held.has(name)) {
        if (options.ifAvailable === true) return run(null);
        await new Promise<void>((resolve) => {
          const queue = queues.get(name) ?? [];
          queues.set(name, queue);
          queue.push(resolve);
        });
      }
      held.add(name);
      try {
        return await run({ name });
      } finally {
        held.delete(name);
        queues.get(name)?.shift()?.();
      }
    },
  };
}

describe('startHosted across tabs and waits', () => {
  it('says why a wait ended (stopOf) and knows a pairing another tab confirmed first (isTaken)', () => {
    for (const kind of ['keys', 'claim', 'claim_failed', 'changed', 'expired', 'unfinished'] as const) {
      expect(stopOf(new HubError('unavailable', 0, { stop: kind }))).toBe(kind);
    }
    // a real `unavailable` (no answer) has no stop; a foreign or malformed one neither
    expect(stopOf(new HubError('unavailable', 0))).toBeNull();
    expect(stopOf(new HubError('unavailable', 0, { stop: 'later' }))).toBeNull();
    expect(stopOf(new HubError('id_conflict', 409, { stop: 'keys' }))).toBeNull();
    expect(stopOf(new Error('unavailable'))).toBeNull();
    expect(isTaken(new HubError('id_conflict', 409))).toBe(true);
    expect(isTaken(new HubError('pairing_unknown', 404))).toBe(false);
    expect(isTaken(new Error('id_conflict'))).toBe(false);
  });

  it('pairs once when two tabs open the page: the second waits for the first and opens the same one', async () => {
    const s = await scene();
    const locks = browserLocks();
    // tab A reads the session before its approval; tab B, after A, reads it running
    s.answers.push(hosted(s.t, running()), hosted(s.t, running('working'), ACTIVE));
    agentsSay(s.t, 'confirmed', 'active');
    // a second confirmation of the same pairing with other values is the hub's id_conflict
    mocks.confirmPairing.mockResolvedValueOnce(undefined).mockRejectedValue(new HubError('id_conflict', 409));
    const stepsA: Step[] = [];
    const stepsB: Step[] = [];
    const tabA = startHosted({ ...s.env, locks }, (step) => stepsA.push(step));
    const tabB = startHosted({ ...s.env, locks }, (step) => stepsB.push(step));
    const [a, b] = await Promise.all([tabA, tabB]);
    expect(a).toEqual({ orgId: s.t.org, taskId: TASK, sessionId: SESSION });
    expect(b).toEqual(a);
    // one pairing: one request, one confirmation, one handover
    expect(mocks.requestOrchestrator).toHaveBeenCalledTimes(1);
    expect(mocks.confirmPairing).toHaveBeenCalledTimes(1);
    expect(mocks.handOver).toHaveBeenCalledTimes(1);
    expect(stepsA).toEqual(['find', 'session', 'pairing', 'ready']);
    expect(stepsB).toEqual(['other', 'find', 'session', 'ready']);
    expect(new Set(locks.names)).toEqual(new Set([lockName(s.t.me.id)]));
  });

  it('starts at once when no other tab holds the lock, and a waiting tab left meanwhile sends nothing', async () => {
    const s = await scene();
    const locks = browserLocks();
    s.answers.push(hosted(s.t, running('working'), ACTIVE));
    expect(await startHosted({ ...s.env, locks })).toMatchObject({ taskId: TASK });
    // B waits behind A, and its page is left before A ends
    const busy = await scene();
    busy.answers.push(hosted(busy.t, running('working'), ACTIVE));
    let release: () => void = () => undefined;
    const holding = locks.request(lockName(busy.t.me.id), {}, () => new Promise<void>((r) => (release = r)));
    let live = true;
    const steps: Step[] = [];
    const waiting = startHosted({ ...busy.env, locks, live: () => live }, (step) => steps.push(step));
    await Promise.resolve();
    live = false;
    release();
    await holding;
    await expect(waiting).rejects.toMatchObject({ code: 'unavailable', detail: null });
    expect(steps).toEqual(['other']);
  });

  it('waits for the claim of a pairing another tab or browser confirmed or handed over first, never failing on it', async () => {
    const confirmed = await scene();
    confirmed.answers.push(hosted(confirmed.t, running()));
    agentsSay(confirmed.t, 'confirmed', 'active');
    mocks.confirmPairing.mockRejectedValueOnce(new HubError('id_conflict', 409));
    expect(await startHosted(confirmed.env)).toMatchObject({ sessionId: SESSION });
    expect(mocks.handOver).not.toHaveBeenCalled();
    expect(mocks.loadAgents).toHaveBeenCalledTimes(2);
    const handed = await scene();
    handed.answers.push(hosted(handed.t, running()));
    agentsSay(handed.t, 'active');
    mocks.handOver.mockRejectedValueOnce(new HubError('id_conflict', 409));
    expect(await startHosted(handed.env)).toMatchObject({ sessionId: SESSION });
    // any other refusal of the confirmation still ends the start with its code
    const refused = await scene();
    refused.answers.push(hosted(refused.t, running()));
    mocks.confirmPairing.mockRejectedValueOnce(new HubError('pairing_unknown', 404));
    await expect(startHosted(refused.env)).rejects.toMatchObject({ code: 'pairing_unknown' });
  });

  it('ends a confirmation that outlasts the pairing with the stop expired and sends nothing more (no silent hang)', async () => {
    const s = await scene();
    s.answers.push(hosted(s.t, running()));
    const expiresAt = s.t.clock.now + 10 * 60_000;
    mocks.checkSessionPairing.mockResolvedValueOnce({ pairingId: PAIRING, expiresAt });
    // the browser's own jobs never let the confirmation go on (the log job of an org, the credential-key lock)
    let finish: () => void = () => undefined;
    mocks.confirmPairing.mockImplementationOnce(() => new Promise<void>((resolve) => (finish = resolve)));
    const caught = await startHosted(s.env).catch((error: unknown) => error);
    expect(stopOf(caught)).toBe('expired');
    expect(s.t.clock.now).toBeGreaterThanOrEqual(expiresAt);
    // a confirmation that ends after the stop hands nothing over
    finish();
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(mocks.handOver).not.toHaveBeenCalled();
    expect(mocks.loadAgents).not.toHaveBeenCalled();
  });

  it('sends no confirmation once the pairing expired: the gate refuses right before the request', async () => {
    const s = await scene();
    s.answers.push(hosted(s.t, running()));
    const expiresAt = s.t.clock.now + 10 * 60_000;
    mocks.checkSessionPairing.mockResolvedValueOnce({ pairingId: PAIRING, expiresAt });
    // the browser's jobs end only after the stop; then the confirmation asks the gate before its request
    let release: () => void = () => undefined;
    const refused: unknown[] = [];
    mocks.confirmPairing.mockImplementationOnce(async (_context, _prepared, gate: ConfirmGate) => {
      await new Promise<void>((resolve) => (release = resolve));
      try {
        gate.before();
      } catch (error) {
        refused.push(error);
        throw error;
      }
    });
    expect(stopOf(await startHosted(s.env).catch((error: unknown) => error))).toBe('expired');
    release();
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(refused.map(stopOf)).toEqual(['expired']);
    expect(mocks.handOver).not.toHaveBeenCalled();
  });

  it('refuses the request once the clock passed the expiry, also before the next read of the expiry', async () => {
    const s = await scene();
    s.answers.push(hosted(s.t, running()));
    mocks.checkSessionPairing.mockResolvedValueOnce({ pairingId: PAIRING, expiresAt: s.t.clock.now + 1 });
    mocks.confirmPairing.mockImplementationOnce(async (_context, _prepared, gate: ConfirmGate) => {
      s.t.clock.now += 5; // past the expiry, before the watch read it again
      gate.before();
    });
    expect(stopOf(await startHosted(s.env).catch((error: unknown) => error))).toBe('expired');
    expect(mocks.handOver).not.toHaveBeenCalled();
  });

  it('hands over a confirmation the hub accepted shortly before the expiry when its last steps end within CLAIM_MS', async () => {
    const s = await scene();
    s.answers.push(hosted(s.t, running()));
    agentsSay(s.t, 'active');
    const expiresAt = s.t.clock.now + 60_000;
    mocks.checkSessionPairing.mockResolvedValueOnce({ pairingId: PAIRING, expiresAt });
    mocks.confirmPairing.mockImplementationOnce(async (_context, _prepared, gate: ConfirmGate) => {
      gate.before();
      gate.answered(true);
      // the log jobs and the credential-key rotation after the request outlast the pairing's expiry, not the claim window
      await s.env.sleep(CLAIM_MS - 10_000);
    });
    expect(await startHosted(s.env)).toMatchObject({ sessionId: SESSION });
    expect(s.t.clock.now).toBeGreaterThan(expiresAt);
    expect(mocks.handOver).toHaveBeenCalledTimes(1);
  });

  it('ends a confirmation whose last steps outlast CLAIM_MS after the acceptance with the stop unfinished and hands nothing over', async () => {
    const s = await scene();
    s.answers.push(hosted(s.t, running()));
    let accepted = 0;
    let finish: () => void = () => undefined;
    mocks.confirmPairing.mockImplementationOnce(async (_context, _prepared, gate: ConfirmGate) => {
      gate.before();
      gate.answered(true);
      accepted = s.t.clock.now;
      // the credential-key lock never comes free
      await new Promise<void>((resolve) => (finish = resolve));
    });
    expect(stopOf(await startHosted(s.env).catch((error: unknown) => error))).toBe('unfinished');
    expect(s.t.clock.now - accepted).toBeGreaterThanOrEqual(CLAIM_MS);
    finish();
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(mocks.handOver).not.toHaveBeenCalled();
    // a last step that ends after the claim window, before the next read of the bound, hands nothing over either
    const late = await scene();
    late.answers.push(hosted(late.t, running()));
    mocks.confirmPairing.mockImplementationOnce(async (_context, _prepared, gate: ConfirmGate) => {
      gate.before();
      gate.answered(true);
      late.t.clock.now += CLAIM_MS;
    });
    expect(stopOf(await startHosted(late.env).catch((error: unknown) => error))).toBe('unfinished');
    expect(mocks.handOver).not.toHaveBeenCalled();
  });

  it('never stops while a confirmation is on its way to the hub, and goes on once the hub accepted it', async () => {
    const s = await scene();
    s.answers.push(hosted(s.t, running()));
    agentsSay(s.t, 'active');
    const expiresAt = s.t.clock.now + 10 * 60_000;
    mocks.checkSessionPairing.mockResolvedValueOnce({ pairingId: PAIRING, expiresAt });
    mocks.confirmPairing.mockImplementationOnce(async (_context, _prepared, gate: ConfirmGate) => {
      // a refused first attempt (seq_conflict) is no acceptance
      gate.before();
      gate.answered(false);
      gate.before();
      // the answer of the second request comes after the expiry
      while (s.t.clock.now < expiresAt + 60_000) await Promise.resolve();
      gate.answered(true);
    });
    expect(await startHosted(s.env)).toMatchObject({ sessionId: SESSION });
    expect(mocks.handOver).toHaveBeenCalledTimes(1);
  });

  it('opens the orchestrator when the confirmation ends before the pairing expires, and passes its refusal on', async () => {
    const s = await scene();
    s.answers.push(hosted(s.t, running()));
    agentsSay(s.t, 'active');
    const expiresAt = s.t.clock.now + 10 * 60_000;
    mocks.checkSessionPairing.mockResolvedValue({ pairingId: PAIRING, expiresAt });
    expect(await startHosted(s.env)).toMatchObject({ sessionId: SESSION });
    expect(mocks.handOver).toHaveBeenCalledTimes(1);
    expect(s.t.clock.now).toBeLessThan(expiresAt);
    // an organization whose log is blocked refuses the confirmation with its own code, never as unreachable
    const blocked = await scene();
    blocked.answers.push(hosted(blocked.t, running()));
    mocks.checkSessionPairing.mockResolvedValue({ pairingId: PAIRING, expiresAt: blocked.t.clock.now + 10 * 60_000 });
    mocks.confirmPairing.mockRejectedValueOnce(new HubError('log_fork', 0));
    await expect(startHosted(blocked.env)).rejects.toMatchObject({ code: 'log_fork' });
    expect(mocks.handOver).toHaveBeenCalledTimes(1);
  });

  it('says that the session registered no keys in time instead of an unreachable platform', async () => {
    const s = await scene();
    s.answers.push(hosted(s.t, running()));
    mocks.waitForPairing.mockRejectedValueOnce(new HubError('unavailable', 0, { stop: 'keys' }));
    const caught = await startHosted(s.env).catch((error: unknown) => error);
    expect(stopOf(caught)).toBe('keys');
    expect(mocks.confirmPairing).not.toHaveBeenCalled();
  });
});

describe('startHosted while the orchestrator reconnects by itself (ADR-320 section 4)', () => {
  /** `connecting` with the hub's reason `claim_missing`: the agent is active, the session's new VM takes it over. */
  const RECONNECTING = { ...statusOf(running(), ACTIVE, 'working'), phase: 'connecting', reason: 'claim_missing' };
  const reconnectingAnswer = (t: TaskWorld) => hosted(t, running(), ACTIVE, 'working', RECONNECTING);

  it('never pairs: it follows the status until the hub says running and then opens the orchestrator', async () => {
    const s = await scene();
    s.answers.push(reconnectingAnswer(s.t), reconnectingAnswer(s.t), hosted(s.t, running(), ACTIVE));
    const steps: [Step, string | null][] = [];
    const started = await startHosted(s.env, (step, task) => steps.push([step, task]));
    expect(started).toEqual({ orgId: s.t.org, taskId: TASK, sessionId: SESSION });
    expect(steps.map(([step]) => step)).toEqual(['find', 'session', 'reconnect', 'reconnect', 'reconnect', 'ready']);
    expect(mocks.requestOrchestrator).not.toHaveBeenCalled();
    expect(mocks.confirmPairing).not.toHaveBeenCalled();
    expect(mocks.sendFollowUp).not.toHaveBeenCalled();
  });

  it.each([null, 'claim_lost'])('pairs as usual once the agent was revoked (reason %s)', async (reason) => {
    const s = await scene();
    const revoked = { ...statusOf(running(), null, 'working'), phase: 'connecting', reason };
    s.answers.push(reconnectingAnswer(s.t), hosted(s.t, running(), null, 'working', revoked));
    agentsSay(s.t, 'active');
    const steps: Step[] = [];
    await startHosted(s.env, (step) => steps.push(step));
    expect(steps).toEqual(['find', 'session', 'reconnect', 'reconnect', 'pairing', 'ready']);
    expect(mocks.requestOrchestrator).toHaveBeenCalledTimes(1);
    expect(mocks.confirmPairing).toHaveBeenCalledTimes(1);
  });

  it('hands another phase or a reconnect longer than START_MS to the live view, and stops when the page left', async () => {
    const paused = await scene();
    paused.answers.push(reconnectingAnswer(paused.t), hosted(paused.t, running('suspended'), ACTIVE));
    expect(await startHosted(paused.env)).toMatchObject({ held: { phase: 'paused' }, resumed: false });
    const slow = await scene();
    slow.answers.push(reconnectingAnswer(slow.t));
    expect(await startHosted(slow.env)).toMatchObject({
      held: { phase: 'connecting', reason: 'claim_missing' },
      resumed: false,
    });
    expect(slow.t.clock.now - START_MS).toBeGreaterThanOrEqual(0);
    expect(mocks.requestOrchestrator).not.toHaveBeenCalled();
    const left = await scene();
    left.answers.push(reconnectingAnswer(left.t));
    await expect(startHosted({ ...left.env, live: () => false })).rejects.toMatchObject({ code: 'unavailable' });
  });

  it('reads the reconnect from the hub only: connecting without its reason is no reconnect', () => {
    const status = (phase: string, reason: string | null) => ({ phase, reason }) as HostedStatus;
    expect(reconnecting(status('connecting', 'claim_missing'))).toBe(true);
    expect(reconnecting(status('connecting', null))).toBe(false);
    expect(reconnecting(status('connecting', 'claim_lost'))).toBe(false);
    expect(reconnecting(status('running', 'claim_missing'))).toBe(false);
    expect(CLAIM_MISSING).toBe('claim_missing');
  });
});
