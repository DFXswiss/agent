// The user's one hosted orchestrator behind the menu entry "Orchestrator" (ADR-320, ADR-763; 11-agent-access.md
// section 11a). Exactly one per user, always the same one: the page gets it, creates it on first use, and opens it;
// there is no list and no second one (the hub refuses it).
//
// `startHosted` runs in the background, without a dialog and without another passkey gesture (decision of the owner,
// ADR-320 section 2): the unlocked identity of the signed-in browser session is the approval. Steps, each reported
// through `progress` with the task once it is known and the hub's status:
//
// 1. `find`: `GET /v1/me/orchestrator` names the user's hosted orchestrator (task, newest main session, its agent and
//    the `status` the hub computes, ADR-320 section 1a), also when its task is closed. The page shows that status as
//    it is and derives nothing.
//    `create` (only while the user has none): a task in the default workgroup of the user's private organization (the
//    verified log: private, founded by the user, no other active user member, `privateOf`) with the fixed first prompt,
//    the sealed title and `orchestrator: true` (`POST /v1/tasks`; the hub gives it the built-in profile
//    `orchestrator`). The hub refuses a second one (`orchestrator_unavailable` with reason `exists`): a creation that
//    raced with another tab, or a retry after an answer that was lost, then reads the one again and goes on with it -
//    get or create, never two. No private organization: `orchestrator_unavailable`.
// 2. `session`: the page follows the status (read every `POLL_MS`) until it is `running` or `connecting`. A status that
//    is `resumable` (the hub's: ended, closed, or paused and able to go on, and no prompt waits for it yet) gets one
//    prompt - the first prompt again for an `ended` or `closed` one, which starts a new main session (and reopens a
//    closed task: the orchestrator stays the same one, ADR-763 section 5), the resume prompt (`resume`) for a `paused`
//    one: opening the orchestrator continues it when it is paused (ADR-320 section 4). A `paused` one that is not
//    resumable (its quota or its organization's credit still used up, a prompt already waiting), one still paused
//    `RESUME_MS` after the prompt, and any state that lasts longer than `START_MS` (a long start, a stop, a failover)
//    end the start with `Held`: the page shows why and since when, when it continues by itself, follows it live and
//    offers "Continue now" where possible.
// 2a. `reconnect`: `connecting` with the reason `claim_missing` (`reconnecting`; ADR-320 section 4): the agent is
//    connected and the session moved to another VM, which the hub restores the orchestrator into by itself. The page
//    never pairs then: it follows the status (every `POLL_MS`) until it is `running` (step 4), `connecting` without that
//    reason (the hub revoked the agent: step 3 as usual), another phase or `START_MS` passed (`Held`, followed live).
// 3. `pairing`: unless the status is `running` (its agent `active`), the steps of ADR-082 section 6 without a dialog: the
//    request (`requestOrchestrator`), the keys the session's device registers (`waitForPairing`), the check of the
//    private organization, the keys' fingerprint and the device's signature under the device key of the verified
//    platform log (`checkSessionPairing`; `pairing_mismatch` stops here), the confirmation (`preparePairing`,
//    `confirmPairing`: certificate, one batch per organization that adds the agent next to the user's other agents,
//    `alongside`, ADR-432 – the user's other orchestrators stay connected), the signed handover (`handOver`) and the
//    session's claim (the agent list, every `POLL_MS`, at most `CLAIM_MS`). The start gives the orchestrator full
//    access (ADR-4749 group C): once it claimed, the entry `agent_access` states it in every log whose certificate
//    names no kind (`grantFullAccess`), and the browser remembers the confirmation so the job `agents` goes on where
//    a log did not take it. The user is asked nothing besides the start.
//    Until the hub accepted the confirmation, it ends at the latest when the pairing expires (stop `expired`; nothing is
//    sent from then on): it waits for the browser's own jobs, which have no bound of their own, and an expired pairing
//    can never be confirmed. From the hub's acceptance on, the rest of the confirmation (its log jobs and the
//    credential-key rotation) and the handover end at the latest `CLAIM_MS` later (stop `unfinished`; no handover
//    from then on): the hub holds an accepted pairing only for a short claim window.
//    A confirmation or handover the hub refuses with `id_conflict` was made for the same pairing with other values by
//    another tab or browser of the user (the hub takes a repeat only with the same values): this start sends nothing
//    more and waits for that claim like its own, it never shows the refusal.
// 4. `ready`: the answer names the organization, the task and the session; the page opens it.
//
// One start at a time per user across the tabs of the browser (`locks`, the page's Web Locks, `lockName`): a tab that
// opens the page while another one starts waits for it (step `other`) and then starts itself, which finds the
// orchestrator running and opens it - one pairing, never two.
//
// Without an unlocked identity the step is the normal sign-in (`unauthorized`; the page sends the user to the login
// and back). Any refusal ends with its code; the page offers to try again. A wait that ends without what the page waited
// for ends with `unavailable` and `detail.stop` (`STOPS`, `stopOf`): the hub answered, but the session's keys or its
// claim did not come in time, the claim failed, the confirmation outlasted the pairing (`expired`), this browser's own
// steps after the hub accepted the confirmation did not end in time (`unfinished`), or the hub names another
// orchestrator meanwhile; the page says which
// (never "the platform is not reachable", which stays for requests that got no answer).
import type { Prefs } from '../account/prefs';
import { parseTime } from '../encoding/time';
import { HubError } from '../net/signedFetch';
import { verifiedPlatform } from '../org/batch';
import { isRecord } from '../registry';
import { orgEntry } from '../store/slices/orgs';
import type { TasksContext } from '../tasks/pull';
import { loadTask, prepareFollowUp, prepareTask, sendFollowUp, sendTask } from '../tasks/send';
import { grantFullAccess } from './grant';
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
import {
  type ConfirmContext,
  type ConfirmGate,
  confirmPairing,
  pairingGen,
  pairingOutcome,
  preparePairing,
} from './pairing';

/** How often the page reads the hosted orchestrator while it starts, and how long it waits at most. */
export const POLL_MS = 2_000;
export const START_MS = 10 * 60_000;
export const CLAIM_MS = 3 * 60_000;
/** How long a paused orchestrator may stay paused after the resume prompt before the page shows it as held. */
export const RESUME_MS = 60_000;

export const STEPS = ['other', 'find', 'create', 'session', 'resume', 'reconnect', 'pairing', 'ready'] as const;
export type Step = (typeof STEPS)[number];

/** The hub's `reason` of `connecting` while the orchestrator's agent is connected and its session's new VM does not
 * serve it yet (ADR-320 section 4): the hub restores it there, the page waits and never pairs anew. */
export const CLAIM_MISSING = 'claim_missing';

/** Whether the hub says the orchestrator reconnects by itself (`CLAIM_MISSING`); the page derives nothing else. */
export const reconnecting = (status: HostedStatus): boolean =>
  status.phase === 'connecting' && status.reason === CLAIM_MISSING;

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

/** Why a wait ended without what it waited for (module comment): `keys` the session's VM registered no keys within
 * `WAIT_MS`, `claim` it did not claim within `CLAIM_MS`, `claim_failed` the agent list no longer names the pairing as
 * confirmed, `changed` the hub names no or another orchestrator meanwhile, `expired` the confirmation did not end
 * before the pairing expired, `unfinished` the browser's own steps after the hub accepted the confirmation did not end
 * within `CLAIM_MS` (nothing was handed over). */
export const STOPS = ['keys', 'claim', 'claim_failed', 'changed', 'expired', 'unfinished'] as const;
export type Stop = (typeof STOPS)[number];

function stop(kind: Stop): never {
  throw new HubError('unavailable', 0, { stop: kind });
}

/** The `Stop` of a refusal, null for any other refusal (a real `unavailable` has none). */
export function stopOf(caught: unknown): Stop | null {
  if (!(caught instanceof HubError) || caught.code !== 'unavailable' || !isRecord(caught.detail)) return null;
  const kind = caught.detail.stop;
  return (STOPS as readonly unknown[]).includes(kind) ? (kind as Stop) : null;
}

/** Whether `caught` is the hub's refusal of a confirmation or handover made for the same pairing with other values:
 * another tab or browser of the user got there first (module comment, step 3). */
export function isTaken(caught: unknown): boolean {
  return caught instanceof HubError && caught.code === 'id_conflict';
}

/** A start the page no longer follows (left, or replaced by a newer start) sends nothing more: `unavailable` before
 * each request that changes something (the creation, a prompt, each step of the approval). */
function going(env: HostedEnv): void {
  if (env.live?.() === false) fail('unavailable');
}

const text = (value: unknown): string => (typeof value === 'string' ? value : fail('header_invalid'));
const nullableText = (value: unknown): string | null => (value === null ? null : text(value));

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
    orgId: text(found.org_id),
    wgId: text(found.wg_id),
    taskState: text(found.task_state),
    createdAt: parseTime(found.created_at),
    session: parseSession(found.session),
    agent: parseAgent(found.agent),
    status: parseStatus(found.status),
  };
}

/** The checked `orchestrator` of `GET /v1/me/orchestrator`: the user's one hosted orchestrator, null without one
 * (`header_invalid` when malformed). */
export function parseHosted(body: unknown): Hosted | null {
  if (!isRecord(body) || !('orchestrator' in body)) fail('header_invalid');
  return body.orchestrator === null ? null : parseEntry(body.orchestrator);
}

/** The user's hosted orchestrator (also when its task is closed), null while the user has none. */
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
  /** This browser's preferences: the start remembers there that the user gave the orchestrator full access. */
  readonly prefs?: Pick<Prefs, 'addStatedFull'>;
  readonly userId: string;
  readonly rootKey: string;
  /** The first prompt of the orchestrator's task, its title and the label the browser seals for it (in the user's
   * language). */
  readonly prompt: string;
  /** The prompt that continues a paused orchestrator (in the user's language). */
  readonly resume: string;
  readonly title: string;
  readonly label: string;
  /** One start at a time across the tabs of this browser (`navigator.locks`); absent: each tab on its own. */
  readonly locks?: HostedLocks | undefined;
}

export interface Started {
  readonly orgId: string;
  readonly taskId: string;
  readonly sessionId: string;
}

/**
 * `progress(step, task, status)`: the step that begins, the task of the start once it is known (null before it is
 * read or created) and the hub's status of the orchestrator at that moment (null before it is read).
 */
export type Progress = (step: Step, task: string | null, status: HostedStatus | null) => void;

/** Whether `caught` is the hub's refusal of a second hosted orchestrator (ADR-763): the user has one already. */
export function isExists(caught: unknown): boolean {
  return (
    caught instanceof HubError &&
    caught.code === 'orchestrator_unavailable' &&
    isRecord(caught.detail) &&
    caught.detail.reason === 'exists'
  );
}

/** Creates the task of the user's hosted orchestrator; a refusal because it exists already is no error (the caller
 * reads the one again). */
async function create(env: HostedEnv, progress: Progress): Promise<void> {
  const org = privateOrg(env.tasks, env.userId) ?? fail('orchestrator_unavailable');
  const wg = orgEntry(env.tasks.store.getState().orgs, org).log!.state.defaultWg;
  const prepared = await prepareTask(env.tasks, { org, wg, prompt: env.prompt, title: env.title });
  progress('create', prepared.taskId, null);
  going(env);
  try {
    await sendTask(env.tasks, { ...prepared, body: { ...prepared.body, orchestrator: true } });
  } catch (caught) {
    if (!isExists(caught)) throw caught;
  }
}

/** The user's hosted orchestrator as the hub names it now; `task`: the one this start follows (stop `changed` when the
 * hub names none or another one meanwhile). */
async function find(env: HostedEnv, task: string): Promise<Hosted> {
  const found = await loadHosted(env.tasks.client);
  return found !== null && found.taskId === task ? found : stop('changed');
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
  const prepared = await prepareFollowUp(env.tasks, task, words);
  going(env);
  await sendFollowUp(env.tasks, task, prepared);
}

/** The hosted orchestrator once its main session runs, or `Held` (step 2 of the module comment). */
async function follow(env: HostedEnv, first: Hosted, progress: Progress): Promise<Hosted | Held> {
  const until = env.now() + START_MS;
  let current = first;
  let prompted: number | null = null;
  for (;;) {
    const { status } = current;
    if (status.phase === 'running' || status.phase === 'connecting') return current;
    if (prompted === null && status.resumable) {
      // an ended, closed or paused orchestrator that no prompt waits for yet (the hub's `resumable`)
      prompted = env.now();
      progress('resume', current.taskId, status);
      await prompt(env, current.taskId, status.phase === 'paused' ? env.resume : env.prompt);
    } else if (status.phase === 'paused' && (prompted === null || env.now() - prompted >= RESUME_MS)) {
      // a pause that cannot go on now (credit, quota ahead, a prompt that already waits), or one that stays
      return { held: status, resumed: prompted !== null };
    }
    going(env);
    // a long start or stop is not an error: the page shows its state and follows it live
    if (env.now() >= until) return { held: status, resumed: prompted !== null };
    await env.sleep(POLL_MS);
    current = await find(env, first.taskId);
    progress('session', current.taskId, current.status);
  }
}

/** Step 2a of the module comment: the orchestrator reconnects by itself (`reconnecting`); the hub's status is read every
 * `POLL_MS` until it says otherwise - the orchestrator once it is `running` or `connecting` without that reason (its
 * agent was revoked: the page pairs as usual), `Held` for any other phase or after `START_MS` (the page follows it
 * live). Nothing is sent. */
async function reconnect(env: HostedEnv, first: Hosted, progress: Progress): Promise<Hosted | Held> {
  const until = env.now() + START_MS;
  let current = first;
  while (reconnecting(current.status)) {
    going(env);
    if (env.now() >= until) return { held: current.status, resumed: false };
    await env.sleep(POLL_MS);
    current = await find(env, first.taskId);
    progress('reconnect', current.taskId, current.status);
  }
  const { phase } = current.status;
  return phase === 'running' || phase === 'connecting' ? current : { held: current.status, resumed: false };
}

/** What `work` of `beforeExpiry` is given: `still` before each step that sends something, `gate` for the confirmation
 * (`confirmPairing`, which asks it right before its request and tells it the hub's answer). */
interface Bound {
  readonly still: () => void;
  readonly gate: ConfirmGate;
}

/**
 * `work` - the confirmation and the handover - bounded in time, read every `POLL_MS` and never while a confirmation is on
 * its way to the hub: the confirmation waits for the browser's own jobs (the log job of every organization, the
 * credential-key lock), which have no bound of their own, before and after its request.
 * - Until the hub accepted the confirmation, by the pairing's expiry `expiresAt` (epoch ms), stop `expired`: a pairing
 *   the hub no longer holds open can never be confirmed.
 * - From the acceptance on, by `CLAIM_MS` after it, stop `unfinished`: the hub holds an accepted pairing only for a
 *   short claim window, so the rest of the confirmation and the handover must end within it.
 * Once the bound passed, `work` sends nothing more: `still` and the gate's `before` refuse at once (also the request a
 * confirmation would send once its waits ended, and the handover).
 */
async function beforeExpiry(env: HostedEnv, expiresAt: number, work: (bound: Bound) => Promise<void>): Promise<void> {
  let over = false;
  let settled = false;
  let sending = false;
  let deadline = expiresAt;
  let kind: Stop = 'expired';
  const still = () => {
    if (over || env.now() >= deadline) stop(kind);
    going(env);
  };
  const gate: ConfirmGate = {
    before: () => {
      still();
      sending = true;
    },
    answered: (accepted) => {
      sending = false;
      if (!accepted) return;
      // the hub accepted: from now on the claim window bounds the rest
      deadline = env.now() + CLAIM_MS;
      kind = 'unfinished';
    },
  };
  const done = work({ still, gate }).finally(() => {
    settled = true;
  });
  done.catch(() => undefined); // a work that fails after the bound ended the start changes nothing
  const bound = (async () => {
    while (!settled && (sending || env.now() < deadline)) await env.sleep(POLL_MS);
    // a work that ended meanwhile decides, also with a refusal (it must never be read as a success here)
    if (settled) return done;
    over = true;
    return stop(kind);
  })();
  await Promise.race([done, bound]);
}

/** Step 3 of the module comment for the running session `sessionId` of `org`. */
async function pair(env: HostedEnv, org: string, sessionId: string): Promise<void> {
  const { client, store } = env.tasks;
  const identity = store.getState().me.identity ?? fail('unauthorized');
  going(env);
  const view = await waitForPairing(client, await requestOrchestrator(client, sessionId), env);
  const state = orgEntry(store.getState().orgs, org).log?.state ?? null;
  const found = await checkSessionPairing(view, verifiedPlatform(store), view.pairing!, state, env.userId);
  const gen = await pairingGen(client, found.pairingId);
  // the start is the user's one confirmation of the orchestrator's full access: remembered before anything is sent, so
  // the job `agents` states it also when this page is left before the claim (`grant.ts`)
  env.prefs?.addStatedFull(env.userId, [found.pairingId]);
  await beforeExpiry(env, found.expiresAt, async ({ still, gate }) => {
    const label = sessionLabel(null, env.label);
    const prepared = await preparePairing(found, label, env.userId, identity, env.rootKey, gen, 'full');
    still();
    try {
      const accepted = await confirmPairing(env.confirm, prepared, gate);
      still();
      await handOver(client, accepted, found, sessionId, identity, env.rootKey);
    } catch (caught) {
      // another tab or browser confirmed or handed over this pairing first: its claim is awaited like this one's
      if (!isTaken(caught)) throw caught;
    }
  });
  const until = env.now() + CLAIM_MS;
  for (;;) {
    await loadAgents(env.tasks);
    const outcome = pairingOutcome(store.getState().agents.entries, found.pairingId);
    if (outcome === 'connected') {
      // where the certificate names no kind, the entry states it now that the agent is active: with the same start,
      // never as a second act of the user. A log that refuses it does not stop the start: the job `agents` goes on.
      await grantFullAccess(env.tasks, found.pairingId).catch(() => undefined);
      return;
    }
    if (outcome === 'failed') stop('claim_failed');
    if (env.live?.() === false) fail('unavailable');
    if (env.now() >= until) stop('claim');
    await env.sleep(POLL_MS);
  }
}

/** The Web Locks the start takes (`navigator.locks`; absent: each tab starts on its own). */
export interface HostedLocks {
  request<T>(name: string, options: { readonly ifAvailable?: boolean }, run: (lock: unknown) => Promise<T>): Promise<T>;
}

/** The lock of the starts of `userId`'s hosted orchestrator, shared by the tabs of this browser. */
export const lockName = (userId: string): string => `agent-platform.hosted-orchestrator.${userId}`;

const BUSY = Symbol('busy');

/**
 * Starts the user's hosted orchestrator - found, or created on first use - or holds it with its status (module
 * comment); `progress` names each step as it begins, with the task once it is known and the hub's status. A retry is
 * the same call: whatever an earlier start stored, the hub names the one (get or create, never two). With `env.locks`
 * one start runs at a time across the tabs: a start that finds another one running reports `other` and waits for it.
 */
export async function startHosted(env: HostedEnv, progress: Progress = () => undefined): Promise<Started | Held> {
  if (env.tasks.store.getState().me.identity === null) fail('unauthorized');
  const { locks } = env;
  if (locks === undefined) return run(env, progress);
  const name = lockName(env.userId);
  const first = await locks.request(name, { ifAvailable: true }, async (lock) =>
    lock === null ? BUSY : run(env, progress),
  );
  if (first !== BUSY) return first;
  // another tab starts the orchestrator: this one goes on once that start ended (and then finds it running)
  progress('other', null, null);
  return locks.request(name, {}, async () => {
    going(env);
    return run(env, progress);
  });
}

async function run(env: HostedEnv, progress: Progress): Promise<Started | Held> {
  progress('find', null, null);
  let hosted = await loadHosted(env.tasks.client);
  if (hosted === null) {
    progress('create', null, null);
    await create(env, progress);
    // the one the hub stored: this start's task, or the one another tab or an earlier try created
    hosted = (await loadHosted(env.tasks.client)) ?? stop('changed');
  }
  const task = hosted.taskId;
  progress('session', task, hosted.status);
  const followed = await follow(env, hosted, progress);
  if ('held' in followed) return followed;
  hosted = followed;
  if (reconnecting(hosted.status)) {
    progress('reconnect', task, hosted.status);
    const back = await reconnect(env, hosted, progress);
    if ('held' in back) return back;
    hosted = back;
  }
  // `running` and `connecting` name a running main session
  const session = hosted.session!;
  if (hosted.status.phase !== 'running') {
    progress('pairing', task, hosted.status);
    await pair(env, hosted.orgId, session.sessionId);
  }
  progress('ready', task, hosted.status);
  return { orgId: hosted.orgId, taskId: hosted.taskId, sessionId: session.sessionId };
}
