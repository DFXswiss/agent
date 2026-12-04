// The user's hosted orchestrator behind the menu entry "Orchestrator" (ADR-320; 11-agent-access.md section 11a).
//
// `startHosted` runs everything in the background, without a dialog and without another passkey gesture (decision of
// the owner, ADR-320 section 2): the unlocked identity of the signed-in browser session is the approval. Steps, each
// reported through `progress`:
//
// 1. `find`: `GET /v1/me/orchestrator` names the hosted orchestrator (task, newest main session, its agent) or none.
// 2. `create` (none, or its task is closed): a task in the default workgroup of the user's private organization (the
//    verified log: private, founded by the user, no other active user member, `privateOf`) with the fixed first prompt
//    and `orchestrator: true` (`POST /v1/tasks`; the hub gives it the built-in profile `orchestrator` and refuses a
//    second one). No private organization: `orchestrator_unavailable`.
// 3. `session`: the main session runs (`working` or `idle`, read every `POLL_MS`, at most `START_MS`). A task whose main
//    session ended gets the first prompt again as a follow-up, which starts a new main session.
// 4. `pairing`: unless the session's agent is `active` already, the steps of ADR-082 section 6 without a dialog: the
//    request (`requestOrchestrator`), the keys the session's device registers (`waitForPairing`), the check of the
//    private organization, the keys' fingerprint and the device's signature under the device key of the verified
//    platform log (`checkSessionPairing`; `pairing_mismatch` stops here), the confirmation (`preparePairing`,
//    `confirmPairing`: certificate, one batch per organization that adds the agent next to the user's other agents,
//    `alongside`, ADR-432 – the user's local agents stay connected), the signed handover (`handOver`) and the session's claim (the agent list, every `POLL_MS`, at most `CLAIM_MS`).
// 5. The answer names the organization and the session; the page opens it.
//
// Without an unlocked identity the step is the normal sign-in (`unauthorized`; the page sends the user to the login
// and back). Any refusal ends with its code; the page offers to try again.
import { parseTime } from '../encoding/time';
import { HubError } from '../net/signedFetch';
import { verifiedPlatform } from '../org/batch';
import { isRecord } from '../registry';
import { orgEntry } from '../store/slices/orgs';
import type { TasksContext } from '../tasks/pull';
import { loadTask, prepareFollowUp, prepareTask, sendFollowUp, sendTask } from '../tasks/send';
import { loadAgents } from './list';
import {
  checkSessionPairing,
  handOver,
  privateOf,
  requestOrchestrator,
  sessionLabel,
  waitForPairing,
  type Waiting,
} from './orchestrator';
import { type ConfirmContext, confirmPairing, pairingGen, pairingOutcome, preparePairing } from './pairing';

/** How often the page reads the hosted orchestrator while it starts, and how long it waits at most. */
export const POLL_MS = 2_000;
export const START_MS = 10 * 60_000;
export const CLAIM_MS = 3 * 60_000;
/** The session states in which the session's VM runs and can draw the keys. */
export const RUNNING: readonly string[] = ['working', 'idle'];
/** The states of a main session that ended: a follow-up starts a new one. */
export const ENDED: readonly string[] = ['stopped', 'failed'];

export const STEPS = ['find', 'create', 'session', 'pairing', 'ready'] as const;
export type Step = (typeof STEPS)[number];

export interface HostedSession {
  readonly sessionId: string;
  readonly state: string;
  readonly deviceId: string | null;
}

export interface Hosted {
  readonly taskId: string;
  readonly orgId: string;
  readonly wgId: string;
  readonly taskState: string;
  readonly createdAt: number;
  readonly session: HostedSession | null;
  readonly agent: { readonly agentId: string; readonly state: string } | null;
}

function fail(code: string): never {
  throw new HubError(code, 0);
}

const text = (value: unknown): string => (typeof value === 'string' ? value : fail('header_invalid'));
const nullableText = (value: unknown): string | null => (value === null ? null : text(value));

function parseSession(value: unknown): HostedSession | null {
  if (value === null) return null;
  if (!isRecord(value)) fail('header_invalid');
  return { sessionId: text(value.session_id), state: text(value.state), deviceId: nullableText(value.device_id) };
}

function parseAgent(value: unknown): Hosted['agent'] {
  if (value === null) return null;
  if (!isRecord(value)) fail('header_invalid');
  return { agentId: text(value.agent_id), state: text(value.state) };
}

/** The checked answer of `GET /v1/me/orchestrator` (`header_invalid` when malformed). */
export function parseHosted(body: unknown): Hosted | null {
  if (!isRecord(body) || !('orchestrator' in body)) fail('header_invalid');
  const found = body.orchestrator;
  if (found === null) return null;
  if (!isRecord(found)) fail('header_invalid');
  return {
    taskId: text(found.task_id),
    orgId: text(found.org_id),
    wgId: text(found.wg_id),
    taskState: text(found.task_state),
    createdAt: parseTime(found.created_at),
    session: parseSession(found.session),
    agent: parseAgent(found.agent),
  };
}

/** The user's hosted orchestrator, or null. */
export async function loadHosted(client: TasksContext['client']): Promise<Hosted | null> {
  return parseHosted(await client.request('GET', '/v1/me/orchestrator'));
}

/** The user's private organization in the verified logs of the store (the smallest ID when there are several). */
export function privateOrg(context: TasksContext, userId: string): string | null {
  const { byId } = context.store.getState().orgs;
  const found = Object.keys(byId)
    .filter((org) => privateOf(orgEntry(context.store.getState().orgs, org).log?.state ?? null, userId))
    .sort();
  return found[0] ?? null;
}

export interface HostedEnv extends Waiting {
  readonly tasks: TasksContext;
  readonly confirm: ConfirmContext;
  readonly userId: string;
  readonly rootKey: string;
  /** The first prompt of the orchestrator's task and the label the browser seals for it (in the user's language). */
  readonly prompt: string;
  readonly title: string;
  readonly label: string;
}

export interface Started {
  readonly orgId: string;
  readonly taskId: string;
  readonly sessionId: string;
}

async function create(env: HostedEnv): Promise<void> {
  const org = privateOrg(env.tasks, env.userId) ?? fail('orchestrator_unavailable');
  const wg = orgEntry(env.tasks.store.getState().orgs, org).log!.state.defaultWg;
  const prepared = await prepareTask(env.tasks, { org, wg, prompt: env.prompt, title: env.title });
  await sendTask(env.tasks, { ...prepared, body: { ...prepared.body, orchestrator: true } });
}

/** The hosted orchestrator once its main session runs (step 3 of the module comment). */
async function running(env: HostedEnv, first: Hosted): Promise<Hosted> {
  const until = env.now() + START_MS;
  let current = first;
  let prompted = false;
  while (current.session === null || !RUNNING.includes(current.session.state)) {
    if (!prompted && (current.session === null || ENDED.includes(current.session.state))) {
      prompted = true;
      const task = await loadTask(env.tasks, current.taskId);
      await sendFollowUp(env.tasks, task, await prepareFollowUp(env.tasks, task, env.prompt));
    }
    if (env.now() >= until || env.live?.() === false) fail('unavailable');
    await env.sleep(POLL_MS);
    current = (await loadHosted(env.tasks.client)) ?? fail('unavailable');
  }
  return current;
}

/** Steps 4 of the module comment for the running session `sessionId` of `org`. */
async function pair(env: HostedEnv, org: string, sessionId: string): Promise<void> {
  const { client, store } = env.tasks;
  const identity = store.getState().me.identity ?? fail('unauthorized');
  const view = await waitForPairing(client, await requestOrchestrator(client, sessionId), env);
  const state = orgEntry(store.getState().orgs, org).log?.state ?? null;
  const found = await checkSessionPairing(view, verifiedPlatform(store), view.pairing!, state, env.userId);
  const gen = await pairingGen(client, found.pairingId);
  const prepared = await preparePairing(found, sessionLabel(null, env.label), env.userId, identity, env.rootKey, gen);
  await confirmPairing(env.confirm, prepared);
  await handOver(client, prepared, found, sessionId, identity, env.rootKey);
  const until = env.now() + CLAIM_MS;
  for (;;) {
    await loadAgents(env.tasks);
    const outcome = pairingOutcome(store.getState().agents.entries, found.pairingId);
    if (outcome === 'connected') return;
    if (outcome === 'failed' || env.now() >= until || env.live?.() === false) fail('unavailable');
    await env.sleep(POLL_MS);
  }
}

/** The hosted orchestrator started (module comment); `progress` names each step as it begins. */
export async function startHosted(env: HostedEnv, progress: (step: Step) => void = () => undefined): Promise<Started> {
  if (env.tasks.store.getState().me.identity === null) fail('unauthorized');
  progress('find');
  let hosted = await loadHosted(env.tasks.client);
  if (hosted === null || hosted.taskState === 'closed') {
    progress('create');
    await create(env);
    hosted = (await loadHosted(env.tasks.client)) ?? fail('unavailable');
  }
  progress('session');
  hosted = await running(env, hosted);
  const session = hosted.session!;
  if (hosted.agent?.state !== 'active') {
    progress('pairing');
    await pair(env, hosted.orgId, session.sessionId);
  }
  progress('ready');
  return { orgId: hosted.orgId, taskId: hosted.taskId, sessionId: session.sessionId };
}
