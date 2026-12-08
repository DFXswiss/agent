// The user's hosted orchestrators behind the menu entry "Orchestrator" (ADR-320, ADR-432 section 7; 11-agent-access.md
// section 11a). A user has any number of them; the page lists them (`loadHosted`: at most 100, the newest, `truncated`
// when there are more) and does nothing else by itself. The hub numbers the open ones (the smallest number no other open
// one holds); the page names them by it (`numberedTitle`: "Orchestrator", "Orchestrator 2", ...).
//
// `startHosted` runs for the one the person chose ("Open": its task ID) or for a new one ("New orchestrator": null), in
// the background, without a dialog and without another passkey gesture (decision of the owner, ADR-320 section 2): the
// unlocked identity of the signed-in browser session is the approval. Steps, each reported through `progress` with the
// task once it is known and the hub's status:
//
// 1. `create` (only for a new one): a task in the default workgroup of the user's private organization (the verified
//    log: private, founded by the user, no other active user member, `privateOf`) with the fixed first prompt and
//    `orchestrator: true` (`POST /v1/tasks`; the hub gives it the built-in profile `orchestrator` and its number; the
//    user's other hosted orchestrators stay as they are). The sealed title is the numbered default name of the number
//    the hub will give it (`nextNumber` of the list read just before; the hub, which never reads the title, decides the
//    number). No private organization: `orchestrator_unavailable`.
//    `find` (only for an existing one): `GET /v1/me/orchestrator` names it (task, newest main session, its agent and the
//    `status` the hub computes, ADR-320 section 1a); a task that is closed or gone meanwhile is `unavailable`. The page
//    shows that status as it is and derives nothing.
// 2. `session`: the page follows the status (read every `POLL_MS`) until it is `running` or `connecting`. A status that
//    is `resumable` (the hub's: ended, or paused and able to go on, and no prompt waits for it yet) gets one prompt -
//    the first prompt again for an `ended` one, which starts a new main session, the resume prompt (`resume`) for a
//    `paused` one: opening an orchestrator continues it when it is paused (ADR-320 section 4). A `paused` one that is
//    not resumable (its quota or its organization's credit still used up, a prompt already waiting), one still paused
//    `RESUME_MS` after the prompt, and any state that lasts longer than `START_MS` (a long start, a stop, a failover)
//    end the start with `Held`: the page shows why and since when, when it continues by itself, follows it live and
//    offers "Continue now" where possible.
// 3. `pairing`: unless the status is `running` (its agent `active`), the steps of ADR-082 section 6 without a dialog: the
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
/** How long a paused orchestrator may stay paused after the resume prompt before the page shows it as held. */
export const RESUME_MS = 60_000;

export const STEPS = ['find', 'create', 'session', 'resume', 'pairing', 'ready'] as const;
export type Step = (typeof STEPS)[number];

/** The phases of `status` (`contracts/api/me-orchestrator-get.response.json`). */
export const PHASES = [
  'closed',
  'ended',
  'stopping',
  'waiting',
  'starting',
  'paused',
  'connecting',
  'running',
] as const;
export type Phase = (typeof PHASES)[number];

/** The state the hub computes for the page (ADR-320 section 1a). */
export interface HostedStatus {
  readonly phase: Phase;
  /** The session state of a start (`starting`), else null. */
  readonly step: string | null;
  readonly since: number;
  /** The failure, pause or waiting reason, else null. */
  readonly reason: string | null;
  /** When a model-quota pause ends by itself, else null. */
  readonly until: number | null;
  /** A prompt of the user continues the orchestrator now (never while a prompt already waits for it). */
  readonly resumable: boolean;
  /** A prompt of the task waits undelivered for the session. */
  readonly promptWaiting: boolean;
}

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
  readonly status: HostedStatus;
}

function fail(code: string): never {
  throw new HubError(code, 0);
}

const text = (value: unknown): string => (typeof value === 'string' ? value : fail('header_invalid'));
const nullableText = (value: unknown): string | null => (value === null ? null : text(value));
const positive = (value: unknown): number =>
  typeof value === 'number' && Number.isInteger(value) && value >= 1 ? value : fail('header_invalid');

function parseStatus(value: unknown): HostedStatus {
  if (!isRecord(value)) fail('header_invalid');
  const phase = text(value.phase);
  const flags = [value.resumable, value.prompt_waiting];
  if (!(PHASES as readonly string[]).includes(phase) || flags.some((flag) => typeof flag !== 'boolean'))
    fail('header_invalid');
  return {
    phase: phase as Phase,
    step: nullableText(value.step),
    since: parseTime(value.since),
    reason: nullableText(value.reason),
    until: value.until === null ? null : parseTime(value.until),
    resumable: value.resumable as boolean,
    promptWaiting: value.prompt_waiting as boolean,
  };
}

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
    status: parseStatus(found.status),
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
  /** The prompt that continues a paused orchestrator (in the user's language). */
  readonly resume: string;
  readonly title: string;
  readonly label: string;
}

export interface Started {
  readonly orgId: string;
  readonly taskId: string;
  readonly sessionId: string;
}

/**
 * `progress(step, task, status)`: the step that begins, the task of the start once it is known (null before `create`)
 * and the hub's status of the orchestrator at that moment (null before it is read).
 */
export type Progress = (step: Step, task: string | null, status: HostedStatus | null) => void;

/** Creates the task of a new hosted orchestrator; `known` gets its ID before it is sent, whatever the sending does. */
async function create(env: HostedEnv, known: (task: string) => void): Promise<string> {
  const org = privateOrg(env.tasks, env.userId) ?? fail('orchestrator_unavailable');
  const wg = orgEntry(env.tasks.store.getState().orgs, org).log!.state.defaultWg;
  const title = numberedTitle(env.title, nextNumber((await loadHosted(env.tasks.client)).entries));
  const prepared = await prepareTask(env.tasks, { org, wg, prompt: env.prompt, title });
  known(prepared.taskId);
  await sendTask(env.tasks, { ...prepared, body: { ...prepared.body, orchestrator: true } });
  return prepared.taskId;
}

/** The hosted orchestrator of `task` as the hub lists it now (`unavailable` when it is closed or gone). */
async function find(env: HostedEnv, task: string): Promise<Hosted> {
  return (await loadHosted(env.tasks.client)).entries.find((entry) => entry.taskId === task) ?? fail('unavailable');
}

/** A start that ends without a running orchestrator (step 2 of the module comment): the page shows `status`;
 * `resumed` says the resume prompt was sent already (the page then offers "Continue now" instead of sending it again by
 * itself). */
export interface Held {
  readonly held: HostedStatus;
  readonly resumed: boolean;
}

async function prompt(env: HostedEnv, taskId: string, words: string): Promise<void> {
  const task = await loadTask(env.tasks, taskId);
  await sendFollowUp(env.tasks, task, await prepareFollowUp(env.tasks, task, words));
}

/** The hosted orchestrator once its main session runs, or `Held` (step 2 of the module comment). */
async function follow(env: HostedEnv, first: Hosted, progress: Progress): Promise<Hosted | Held> {
  const until = env.now() + START_MS;
  let current = first;
  let prompted: number | null = null;
  for (;;) {
    const { status } = current;
    if (status.phase === 'running' || status.phase === 'connecting') return current;
    if (status.phase === 'closed') fail('unavailable'); // closed while the page waited: it left the list
    if (prompted === null && status.resumable) {
      // an ended or paused orchestrator that no prompt waits for yet (the hub's `resumable`)
      prompted = env.now();
      progress('resume', current.taskId, status);
      await prompt(env, current.taskId, status.phase === 'ended' ? env.prompt : env.resume);
    } else if (status.phase === 'paused' && (prompted === null || env.now() - prompted >= RESUME_MS)) {
      // a pause that cannot go on now (credit, quota ahead, a prompt that already waits), or one that stays
      return { held: status, resumed: prompted !== null };
    }
    if (env.live?.() === false) fail('unavailable');
    // a long start or stop is not an error: the page shows its state and follows it live
    if (env.now() >= until) return { held: status, resumed: prompted !== null };
    await env.sleep(POLL_MS);
    current = await find(env, first.taskId);
    progress('session', current.taskId, current.status);
  }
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
 * Starts the hosted orchestrator of `target` (its task), or a new one for null, or holds it with its status (module
 * comment); `progress` names each step as it begins, with the task once it is known and the hub's status. `unsure`:
 * the creation of `target` failed, so the hub may or may not have stored it - the start goes on with it when the hub
 * lists it and creates a new one only when it does not.
 */
export async function startHosted(
  env: HostedEnv,
  target: string | null,
  progress: Progress = () => undefined,
  unsure = false,
): Promise<Started | Held> {
  if (env.tasks.store.getState().me.identity === null) fail('unauthorized');
  let task = target;
  if (task !== null && unsure) {
    const stored = (await loadHosted(env.tasks.client)).entries.some((entry) => entry.taskId === target);
    if (!stored) task = null;
  }
  if (task === null) {
    progress('create', null, null);
    // the page holds the task before it is sent, so a retry after a failed creation never creates a second one
    task = await create(env, (prepared) => progress('create', prepared, null));
  }
  // and before it is read, so a retry after a failed reading goes to this task, never a new one
  progress('find', task, null);
  let hosted = await find(env, task);
  progress('session', task, hosted.status);
  const followed = await follow(env, hosted, progress);
  if ('held' in followed) return followed;
  hosted = followed;
  // `running` and `connecting` name a running main session
  const session = hosted.session!;
  if (hosted.status.phase !== 'running') {
    progress('pairing', task, hosted.status);
    await pair(env, hosted.orgId, session.sessionId);
  }
  progress('ready', task, hosted.status);
  return { orgId: hosted.orgId, taskId: hosted.taskId, sessionId: session.sessionId };
}

/** Closes the hosted orchestrator of `task` (its task; module comment). */
export async function closeHosted(context: TasksContext, task: string): Promise<void> {
  await closeTask(context, task);
}
