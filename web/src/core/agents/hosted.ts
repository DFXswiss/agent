// The user's hosted orchestrators behind the menu entry "Orchestrator" (ADR-320, ADR-432 section 7; 11-agent-access.md
// section 11a). A user has any number of them; the page lists them (`loadHosted`: at most 100, the newest, `truncated`
// when there are more) and does nothing else by itself. The hub numbers the open ones (the smallest number no other open
// one holds); the page names them by it (`numberedTitle`: "Orchestrator", "Orchestrator 2", ...).
//
// `startHosted` runs for the one the person chose ("Open": its task ID) or for a new one ("New orchestrator": null), in
// the background, without a dialog and without another passkey gesture (decision of the owner, ADR-320 section 2): the
// unlocked identity of the signed-in browser session is the approval. Steps, each reported through `progress` with the
// task once it is known:
//
// 1. `create` (only for a new one): a task in the default workgroup of the user's private organization (the verified
//    log: private, founded by the user, no other active user member, `privateOf`) with the fixed first prompt and
//    `orchestrator: true` (`POST /v1/tasks`; the hub gives it the built-in profile `orchestrator` and its number; the
//    user's other hosted orchestrators stay as they are). The sealed title is the numbered default name of the number
//    the hub will give it (`nextNumber` of the list read just before; the hub, which never reads the title, decides the
//    number). No private organization: `orchestrator_unavailable`.
//    `find` (only for an existing one): `GET /v1/me/orchestrator` names it (task, newest main session, its agent); a
//    task that is closed or gone meanwhile is `unavailable`.
// 2. `session`: the main session runs (`working` or `idle`, read every `POLL_MS`, at most `START_MS`). A task whose main
//    session ended gets the first prompt again as a follow-up, which starts a new main session.
// 3. `pairing`: unless the session's agent is `active` already, the steps of ADR-082 section 6 without a dialog: the
//    request (`requestOrchestrator`), the keys the session's device registers (`waitForPairing`), the check of the
//    private organization, the keys' fingerprint and the device's signature under the device key of the verified
//    platform log (`checkSessionPairing`; `pairing_mismatch` stops here), the confirmation (`preparePairing`,
//    `confirmPairing`: certificate, one batch per organization that adds the agent next to the user's other agents,
//    `alongside`, ADR-432 – the user's other orchestrators stay connected), the signed handover (`handOver`) and the
//    session's claim (the agent list, every `POLL_MS`, at most `CLAIM_MS`).
// 4. `ready`: the answer names the organization, the task and the session; the page opens it.
//
// `closeHosted` closes one of them: its task is closed (`POST /v1/tasks/{task}/close`), the hub ends its session and
// revokes its agent (`session_ended`); the others are not touched.
//
// Without an unlocked identity the step is the normal sign-in (`unauthorized`; the page sends the user to the login
// and back). Any refusal ends with its code; the page offers to try again.
import { closeTask } from '../chat/actions';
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

export interface HostedAgent {
  readonly agentId: string;
  readonly state: string;
  /** Epoch ms of the agent's last request, null while it was never used. */
  readonly lastUsedAt: number | null;
}

export interface Hosted {
  readonly taskId: string;
  /** The hub's number among the user's open hosted orchestrators (1, 2, ...): its default name. */
  readonly number: number;
  readonly orgId: string;
  readonly wgId: string;
  readonly taskState: string;
  readonly createdAt: number;
  readonly session: HostedSession | null;
  readonly agent: HostedAgent | null;
}

function fail(code: string): never {
  throw new HubError(code, 0);
}

const text = (value: unknown): string => (typeof value === 'string' ? value : fail('header_invalid'));
const nullableText = (value: unknown): string | null => (value === null ? null : text(value));
const positive = (value: unknown): number =>
  typeof value === 'number' && Number.isInteger(value) && value >= 1 ? value : fail('header_invalid');

function parseSession(value: unknown): HostedSession | null {
  if (value === null) return null;
  if (!isRecord(value)) fail('header_invalid');
  return { sessionId: text(value.session_id), state: text(value.state), deviceId: nullableText(value.device_id) };
}

function parseAgent(value: unknown): HostedAgent | null {
  if (value === null) return null;
  if (!isRecord(value)) fail('header_invalid');
  const used = value.last_used_at;
  return {
    agentId: text(value.agent_id),
    state: text(value.state),
    lastUsedAt: used === null ? null : parseTime(used),
  };
}

function parseEntry(found: unknown): Hosted {
  if (!isRecord(found)) fail('header_invalid');
  return {
    taskId: text(found.task_id),
    number: positive(found.number),
    orgId: text(found.org_id),
    wgId: text(found.wg_id),
    taskState: text(found.task_state),
    createdAt: parseTime(found.created_at),
    session: parseSession(found.session),
    agent: parseAgent(found.agent),
  };
}

/** The list of `GET /v1/me/orchestrator`: newest first, `truncated` when the hub cut it at its bound. */
export interface HostedList {
  readonly entries: readonly Hosted[];
  readonly truncated: boolean;
}

/** The checked list of `GET /v1/me/orchestrator` (`header_invalid` when malformed). */
export function parseHosted(body: unknown): HostedList {
  if (!isRecord(body) || !Array.isArray(body.orchestrators)) fail('header_invalid');
  return { entries: body.orchestrators.map(parseEntry), truncated: body.truncated === true };
}

/** The user's hosted orchestrators whose task is not closed, newest first. */
export async function loadHosted(client: TasksContext['client']): Promise<HostedList> {
  return parseHosted(await client.request('GET', '/v1/me/orchestrator'));
}

/** The default name of the hosted orchestrator with `number`: `base` for the first, else `base` and the number. */
export function numberedTitle(base: string, number: number): string {
  return number === 1 ? base : `${base} ${number}`;
}

/** The number the hub gives a new hosted orchestrator: the smallest that none of `entries` holds. */
export function nextNumber(entries: readonly Hosted[]): number {
  const taken = new Set(entries.map((entry) => entry.number));
  let number = 1;
  while (taken.has(number)) number += 1;
  return number;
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
  /**
   * The first prompt of the orchestrator's task, the base of its numbered title and the label the browser seals for it
   * (in the user's language).
   */
  readonly prompt: string;
  readonly title: string;
  readonly label: string;
}

export interface Started {
  readonly orgId: string;
  readonly taskId: string;
  readonly sessionId: string;
}

/** `progress(step, task)`: the step that begins and the task of the start once it is known (null before `create`). */
export type Progress = (step: Step, task: string | null) => void;

async function create(env: HostedEnv): Promise<string> {
  const org = privateOrg(env.tasks, env.userId) ?? fail('orchestrator_unavailable');
  const wg = orgEntry(env.tasks.store.getState().orgs, org).log!.state.defaultWg;
  const title = numberedTitle(env.title, nextNumber((await loadHosted(env.tasks.client)).entries));
  const prepared = await prepareTask(env.tasks, { org, wg, prompt: env.prompt, title });
  await sendTask(env.tasks, { ...prepared, body: { ...prepared.body, orchestrator: true } });
  return prepared.taskId;
}

/** The hosted orchestrator of `task` as the hub lists it now (`unavailable` when it is closed or gone). */
async function find(env: HostedEnv, task: string): Promise<Hosted> {
  return (await loadHosted(env.tasks.client)).entries.find((entry) => entry.taskId === task) ?? fail('unavailable');
}

/** The hosted orchestrator once its main session runs (step 2 of the module comment). */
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
    current = await find(env, first.taskId);
  }
  return current;
}

/** Step 3 of the module comment for the running session `sessionId` of `org`. */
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

/**
 * Starts the hosted orchestrator of `target` (its task), or a new one for null (module comment); `progress` names each
 * step as it begins, with the task once it is known.
 */
export async function startHosted(
  env: HostedEnv,
  target: string | null,
  progress: Progress = () => undefined,
): Promise<Started> {
  if (env.tasks.store.getState().me.identity === null) fail('unauthorized');
  let task = target;
  if (task === null) {
    progress('create', null);
    task = await create(env);
  } else {
    progress('find', task);
  }
  let hosted = await find(env, task);
  progress('session', task);
  hosted = await running(env, hosted);
  const session = hosted.session!;
  if (hosted.agent?.state !== 'active') {
    progress('pairing', task);
    await pair(env, hosted.orgId, session.sessionId);
  }
  progress('ready', task);
  return { orgId: hosted.orgId, taskId: hosted.taskId, sessionId: session.sessionId };
}

/** Closes the hosted orchestrator of `task` (its task; module comment). */
export async function closeHosted(context: TasksContext, task: string): Promise<void> {
  await closeTask(context, task);
}
