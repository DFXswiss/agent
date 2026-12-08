// U-WEB-core (ADR-320, ADR-432 section 7): the list of the user's hosted orchestrators, and the start of one of them in
// the background – a new one created in the user's private organization with `orchestrator: true`, an existing one
// found by its task, its main session waited for (an ended one prompted again), the approval of ADR-082 section 6 run
// without a dialog with the unlocked identity, the claim waited for; every refusal ends the start with its code, a
// locked identity with `unauthorized`; closing one closes only its task.
import { beforeEach, describe, expect, it, vi } from 'vitest';
import {
  CLAIM_MS,
  closeHosted,
  type HostedEnv,
  type HostedStatus,
  loadHosted,
  nextNumber,
  numberedTitle,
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
  closeTask: vi.fn(),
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
vi.mock('../../../src/core/chat/actions', async (original) => ({
  ...(await original<typeof import('../../../src/core/chat/actions')>()),
  closeTask: mocks.closeTask,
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
  if (taskState === 'closed') return { ...base, phase: 'closed' };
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
  number = 2,
  taskState = 'working',
  status: Answer = statusOf(session, agent, taskState),
): Answer {
  return {
    task_id: task,
    number,
    org_id: t.org,
    wg_id: t.wg,
    task_state: taskState,
    created_at: T,
    session,
    agent,
    status,
  };
}

/** The answer of `GET /v1/me/orchestrator` with `entries` (newest first). */
function listed(...entries: Answer[]): Answer {
  return { orchestrator: entries[0] ?? null, orchestrators: entries };
}

/** The answer with the orchestrator of `TASK` in this state, next to another one. */
function hosted(
  t: TaskWorld,
  session: Answer | null,
  agent: Answer | null = null,
  taskState = 'working',
  status: Answer = statusOf(session, agent, taskState),
): Answer {
  return listed(entry(t, running('working'), ACTIVE, OTHER, 1), entry(t, session, agent, TASK, 2, taskState, status));
}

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
  mocks.checkSessionPairing.mockResolvedValue({ pairingId: PAIRING });
  mocks.pairingGen.mockResolvedValue(2);
  mocks.preparePairing.mockResolvedValue({ pairingId: PAIRING });
  mocks.confirmPairing.mockResolvedValue(undefined);
  mocks.handOver.mockResolvedValue(undefined);
  mocks.closeTask.mockResolvedValue(undefined);
});

describe('parseHosted', () => {
  it('reads none, several, a task without a session and a full answer, and refuses a malformed one', async () => {
    const { t } = await scene();
    expect(parseHosted(listed())).toEqual({ entries: [], truncated: false });
    expect(parseHosted({ ...listed(), truncated: true }).truncated).toBe(true);
    const [other, one] = parseHosted(hosted(t, null)).entries;
    expect(other).toMatchObject({
      taskId: OTHER,
      number: 1,
      agent: { agentId: PAIRING, lastUsedAt: Date.parse(USED) },
    });
    expect(one).toMatchObject({ taskId: TASK, number: 2, orgId: t.org, session: null, agent: null });
    const [, full] = parseHosted(
      hosted(t, { ...running(), device_id: 'd' }, { agent_id: PAIRING, state: 'confirmed', last_used_at: null }),
    ).entries;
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
    const [, paused] = parseHosted(hosted(t, running('suspended'), ACTIVE, 'idle', QUOTA)).entries;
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
      { orchestrator: null },
      { orchestrators: {} },
      { orchestrators: [1] },
      { orchestrators: [{ ...base, task_id: 3 }] },
      { orchestrators: [{ ...base, number: 0 }] },
      { orchestrators: [{ ...base, number: 1.5 }] },
      { orchestrators: [{ ...base, number: '2' }] },
      { orchestrators: [{ ...base, session: 'x' }] },
      { orchestrators: [{ ...base, agent: 'x' }] },
      { orchestrators: [{ ...base, agent: { ...ACTIVE, last_used_at: 3 } }] },
      { orchestrators: [{ ...base, status: undefined }] },
      { orchestrators: [{ ...base, status: { ...status, phase: 'sleeping' } }] },
      { orchestrators: [{ ...base, status: { ...status, resumable: 'yes' } }] },
      { orchestrators: [{ ...base, status: { ...status, prompt_waiting: undefined } }] },
      { orchestrators: [{ ...base, status: { ...status, step: 4 } }] },
    ]) {
      expect(() => parseHosted(bad)).toThrow('header_invalid');
    }
    // a malformed time is refused by the time parser, as `created_at` is
    expect(() => parseHosted({ orchestrators: [{ ...base, status: { ...status, until: 'soon' } }] })).toThrow(
      'header_invalid',
    );
  });

  it('loads through the client and finds only the private organization', async () => {
    const s = await scene();
    s.answers.push(listed());
    expect(await loadHosted(s.t.client)).toEqual({ entries: [], truncated: false });
    ensureOrg(s.t.store, '01a22cdd-0000-7000-8000-000000000000'); // known, its log not read yet
    expect(privateOrg(s.t.context, s.t.me.id)).toBe(s.t.org);
    expect(privateOrg(s.t.context, s.t.devices[0]!.id)).toBeNull();
    const shared = await scene({ private: false });
    expect(privateOrg(shared.t.context, shared.t.me.id)).toBeNull();
  });
});

describe('numberedTitle and nextNumber', () => {
  it('names the first one plainly and the others with their number, and finds the smallest free number', async () => {
    const { t } = await scene();
    expect(numberedTitle('Orchestrator', 1)).toBe('Orchestrator');
    expect(numberedTitle('Orchestrator', 3)).toBe('Orchestrator 3');
    const [first, second] = parseHosted(hosted(t, null)).entries;
    expect(nextNumber([])).toBe(1);
    expect(nextNumber([first!, second!])).toBe(3);
    expect(nextNumber([second!])).toBe(1);
    expect(nextNumber([first!, { ...second!, number: 3 }])).toBe(2);
  });
});

describe('startHosted', () => {
  it('opens an active orchestrator at once', async () => {
    const s = await scene();
    s.answers.push(hosted(s.t, running('working'), ACTIVE));
    const steps: [Step, string | null][] = [];
    const started = await startHosted(s.env, TASK, (step, task) => steps.push([step, task]));
    expect(started).toEqual({ orgId: s.t.org, taskId: TASK, sessionId: SESSION });
    expect(steps).toEqual([
      ['find', TASK],
      ['session', TASK],
      ['ready', TASK],
    ]);
    expect(mocks.requestOrchestrator).not.toHaveBeenCalled();
    expect(mocks.sendTask).not.toHaveBeenCalled();
    expect(await startHosted(s.env, TASK)).toEqual(started); // the default progress reports nowhere
  });

  it('creates a new one next to the others, waits for the session and approves it in the background', async () => {
    const s = await scene();
    s.answers.push(
      listed(entry(s.t, running('working'), ACTIVE, OTHER, 1)),
      hosted(s.t, null),
      hosted(s.t, running('starting')),
      hosted(s.t, running('idle')),
    );
    agentsSay(s.t, 'confirmed', 'active');
    const steps: [Step, string | null][] = [];
    const started = (await startHosted(s.env, null, (step, task) => steps.push([step, task]))) as Started;
    expect(started.sessionId).toBe(SESSION);
    expect(steps[0]).toEqual(['create', null]);
    // the page learns the prepared task before it is sent
    expect(steps[1]).toEqual(['create', TASK]);
    expect([...new Set(steps.slice(2).map(([step]) => step))]).toEqual([
      'find',
      'session',
      'resume',
      'pairing',
      'ready',
    ]);
    expect(steps.slice(1).every(([, task]) => task === TASK)).toBe(true);
    expect(mocks.prepareTask).toHaveBeenCalledWith(s.t.context, {
      org: s.t.org,
      wg: s.t.wg,
      prompt: 'You are my orchestrator.',
      title: 'Orchestrator 2',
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

  it('asks the hub about a task whose creation failed: goes on with a stored one, creates anew otherwise', async () => {
    // the hub stored it: the start goes on with that task and sends nothing
    const stored = await scene();
    stored.answers.push(hosted(stored.t, running('working'), ACTIVE));
    const steps: [Step, string | null][] = [];
    const started = await startHosted(stored.env, TASK, (step, task) => steps.push([step, task]), true);
    expect(started).toMatchObject({ taskId: TASK });
    expect(steps[0]).toEqual(['find', TASK]);
    expect(mocks.sendTask).not.toHaveBeenCalled();
    // the hub never got it: one new orchestrator is created
    const gone = await scene();
    gone.answers.push(listed(), listed(), hosted(gone.t, running('working'), ACTIVE));
    const again: [Step, string | null][] = [];
    await startHosted(gone.env, OTHER, (step, task) => again.push([step, task]), true);
    expect(again.slice(0, 3)).toEqual([
      ['create', null],
      ['create', TASK],
      ['find', TASK],
    ]);
    expect(mocks.sendTask).toHaveBeenCalledTimes(1);
  });

  it('checks the pairing without a log state while the organization log is not read yet', async () => {
    const s = await scene();
    const unread = '01a22cdd-0000-7000-8000-000000000000';
    ensureOrg(s.t.store, unread);
    s.answers.push(listed({ ...entry(s.t, running('idle')), org_id: unread }));
    agentsSay(s.t, 'active');
    await startHosted(s.env, TASK);
    expect(mocks.checkSessionPairing.mock.calls[0]![3]).toBeNull();
  });

  it('prompts an ended session of the chosen one again', async () => {
    const s = await scene();
    s.answers.push(
      hosted(s.t, running('stopped')),
      hosted(s.t, running('stopped')),
      hosted(s.t, running('working'), ACTIVE),
    );
    await startHosted(s.env, TASK);
    expect(mocks.sendTask).not.toHaveBeenCalled();
    expect(mocks.sendFollowUp).toHaveBeenCalledTimes(1);
  });

  it('holds a pause that cannot go on now, without a prompt, and reports the status with each step', async () => {
    const s = await scene();
    s.answers.push(hosted(s.t, running('suspended'), ACTIVE, 'idle', QUOTA));
    const seen: [Step, HostedStatus | null][] = [];
    const outcome = await startHosted(s.env, TASK, (step, _task, status) => seen.push([step, status]));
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
    expect(await startHosted(paused.env, TASK)).toMatchObject({ held: { promptWaiting: true }, resumed: false });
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
    const started = (await startHosted(s.env, TASK)) as Started;
    expect(started.sessionId).toBe(SESSION);
    expect(mocks.sendFollowUp).toHaveBeenCalledTimes(1);
    expect(mocks.prepareFollowUp.mock.calls[0]![2]).toBe('Continue.');
    expect(mocks.requestOrchestrator).not.toHaveBeenCalled();
  });

  it('holds a pause that stays after the resume prompt, and fails when the task is closed meanwhile', async () => {
    const s = await scene();
    s.answers.push(hosted(s.t, running('suspended'), ACTIVE, 'idle'));
    const outcome = await startHosted(s.env, TASK);
    expect(outcome).toMatchObject({ held: { phase: 'paused', resumable: true }, resumed: true });
    expect(s.t.clock.now - RESUME_MS).toBeGreaterThanOrEqual(0);
    expect(mocks.sendFollowUp).toHaveBeenCalledTimes(1);
    const closed = await scene();
    closed.answers.push(hosted(closed.t, running('suspended'), ACTIVE, 'idle'), hosted(closed.t, null, null, 'closed'));
    await expect(startHosted(closed.env, TASK)).rejects.toMatchObject({ code: 'unavailable' });
  });

  it('refuses without an unlocked identity, without a private organization and when nothing comes', async () => {
    const s = await scene();
    s.answers.push(listed());
    setIdentity(s.t.store, null);
    await expect(startHosted(s.env, null)).rejects.toMatchObject({ code: 'unauthorized' });
    const shared = await scene({ private: false });
    shared.answers.push(listed());
    await expect(startHosted(shared.env, null)).rejects.toMatchObject({ code: 'orchestrator_unavailable' });
    const lost = await scene();
    lost.answers.push(listed());
    const lostSteps: [Step, string | null][] = [];
    await expect(startHosted(lost.env, null, (step, task) => lostSteps.push([step, task]))).rejects.toMatchObject({
      code: 'unavailable',
    });
    // the page holds the created task before reading it, so a retry goes to this task and never creates another
    expect(lostSteps).toEqual([
      ['create', null],
      ['create', TASK],
      ['find', TASK],
    ]);
    // the sending itself fails: the page still holds the prepared task
    const unsent = await scene();
    unsent.answers.push(listed());
    mocks.sendTask.mockRejectedValueOnce(new HubError('unavailable', 0));
    const unsentSteps: [Step, string | null][] = [];
    await expect(startHosted(unsent.env, null, (step, task) => unsentSteps.push([step, task]))).rejects.toMatchObject({
      code: 'unavailable',
    });
    expect(unsentSteps).toEqual([
      ['create', null],
      ['create', TASK],
    ]);
    // the chosen one was closed meanwhile (only the other one is listed)
    const closed = await scene();
    closed.answers.push(listed(entry(closed.t, running('working'), ACTIVE, OTHER)));
    await expect(startHosted(closed.env, TASK)).rejects.toMatchObject({ code: 'unavailable' });
  });

  it('hands a start longer than START_MS to the live view, and stops when the page left or it disappears', async () => {
    const slow = await scene();
    slow.answers.push(hosted(slow.t, running('vm_assigning')));
    expect(await startHosted(slow.env, TASK)).toMatchObject({
      held: { phase: 'starting', step: 'vm_assigning' },
      resumed: false,
    });
    expect(slow.t.clock.now - START_MS).toBeGreaterThanOrEqual(0);
    const left = await scene();
    left.answers.push(hosted(left.t, running('starting')));
    await expect(startHosted({ ...left.env, live: () => false }, TASK)).rejects.toMatchObject({ code: 'unavailable' });
    const gone = await scene();
    gone.answers.push(hosted(gone.t, running('starting')), listed());
    await expect(startHosted(gone.env, TASK)).rejects.toMatchObject({ code: 'unavailable' });
  });

  it('fails when the claim fails, takes too long or the page left, and passes refusals on', async () => {
    const failed = await scene();
    failed.answers.push(hosted(failed.t, running()));
    agentsSay(failed.t, 'confirmed', null);
    await expect(startHosted(failed.env, TASK)).rejects.toMatchObject({ code: 'unavailable' });
    const slow = await scene();
    slow.answers.push(hosted(slow.t, running()));
    agentsSay(slow.t, 'confirmed');
    await expect(startHosted(slow.env, TASK)).rejects.toMatchObject({ code: 'unavailable' });
    expect(slow.t.clock.now - CLAIM_MS).toBeGreaterThanOrEqual(0);
    const left = await scene();
    left.answers.push(hosted(left.t, running()));
    agentsSay(left.t, 'confirmed');
    let reads = 0;
    await expect(startHosted({ ...left.env, live: () => reads++ < 1 }, TASK)).rejects.toMatchObject({
      code: 'unavailable',
    });
    const refused = await scene();
    refused.answers.push(hosted(refused.t, running()));
    mocks.checkSessionPairing.mockRejectedValueOnce(new HubError('pairing_mismatch', 0));
    await expect(startHosted(refused.env, TASK)).rejects.toMatchObject({ code: 'pairing_mismatch' });
    // the identity locked while the page waited: the normal sign-in
    const locked = await scene();
    locked.t.client.on('GET /v1/me/orchestrator', () => {
      setIdentity(locked.t.store, null);
      return hosted(locked.t, running());
    });
    await expect(startHosted(locked.env, TASK)).rejects.toMatchObject({ code: 'unauthorized' });
  });
});

describe('closeHosted', () => {
  it('closes only the task of the chosen one', async () => {
    const s = await scene();
    await closeHosted(s.t.context, TASK);
    expect(mocks.closeTask).toHaveBeenCalledWith(s.t.context, TASK);
  });
});
