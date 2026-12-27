// The send sequence of a prompt (06-web.md section 4.3, 03-api.md section 4.6.1): every send creates a task.
//
// 1. `prepareTask`: the title (`title.ts`), `task.meta` and `prompt` sealed with the workgroup's current key at
//    `lh` = the verified head, a fresh `task_id`. The prepared body is kept by the caller: a retry sends the identical
//    request (same IDs, same bytes), which the hub answers `replayed` (03-api.md section 1). An optional GitHub
//    identity chosen for the task goes along as `github_identity` (ADR-078 section 3; without it: automatic). An
//    analysis task (ADR-097, `core/analysis/`) brings its fixed `title` instead of the derived one and its plaintext
//    `analysis` (scope and period) for the body. The working modes the person chose go along as `modes` (ADR-098
//    section 3); the field is left out when none was chosen. A model chosen for the task goes along as `model_id`
//    (ADR-641 section 1; without it: the person's default, `settings.model_id`). The handling the person chose goes
//    along as `handling` (ADR-1012, `handling.ts`; only while the hub has the feature on). Where the hub has
//    `multi_agent` on, the agent combination the person chose goes along as `agent_program`, `provider_family` and
//    `access_kind` (ADR-1027 section 4; without them: the workgroup's default, taken by the hub at creation).
// 2. `ensureDevice` (step 1 of the first-task flow): if the workgroup has no assigned device, an admin of an org with
//    platform access (ADR-026; in a private org the single member is the admin) assigns the first platform candidate
//    that the verified platform log certifies with the same keys (`GET …/device-candidates`, compiled root key): one
//    `POST /v1/orgs/{org}/log` batch `device_assign` + the wraps of the current `WK` and `OK` for the device (built by
//    `buildBatch` from the verified log, keys from the platform log, ADR-007), then the wrap of the user's own `CK`
//    for the device (`POST /v1/wraps`: the hub stores `cred` wraps only there, decision WEB-04). Anyone else, or no
//    candidate: nothing is assigned and the task is created anyway – it waits for a device (ADR-075 section 7) and the
//    countdown offers "Assign a device" (`assignFirstCandidate`, which refuses with `no_device_available`).
// 3. `sendTask`: `POST /v1/tasks` without a `placement`: the platform chooses the device (rules E-78 and E-79; only
//    a platform operator names one, with the agent tool). The answer's rows enter the
//    `tasks` slice, the sealed events the reader
//    (title and prompt are readable at once), and the launch is recorded for the countdown. The sealed texts of the
//    order's to-dos (`todos`, `orderTodos.ts`, only while the hub has `task_todos` on) enter the reader with the
//    positions of the answer's `todos`.
//
// `sendFollowUp` seals another `prompt` of a task (`POST /v1/tasks/{task}/prompts`, section 4.6.3); `retryPrompt` is
// the countdown's "Retry" after `failed`: the task's newest prompt again as a follow-up. A prompt names the files
// attached to it (ADR-109, `core/attachments/transfer.ts`) in its `attachments`; they are committed at the hub before
// the prompt is sealed, and a retry names the same objects again.
import { b64uDecode } from '../encoding/b64u';
import { bodyJson } from '../encoding/json';
import { uuid7 } from '../encoding/ids';
import { formatTime } from '../encoding/time';
import { type AttachmentRef, checkRefs } from '../crypto/attachment';
import { CryptoError } from '../crypto/errors';
import { newHeader, sealEvent } from '../crypto/event';
import type { Identity } from '../crypto/keys';
import type { Secret } from '../crypto/secret';
import { signWrap, unwrapKey, verifyWrap, wrapKey } from '../crypto/wrap';
import type { PlatformState } from '../log/platform';
import type { TASK_WORKLOG } from '../work/kinds';
import { buildBatch } from '../log/rotation';
import { epochKey, ORG, type OrgState, WG } from '../log/state';
import type { VerifiedLog } from '../log/verify';
import { HubError } from '../net/signedFetch';
import type { ReleaseType } from '../records/model';
import { isRecord } from '../registry';
import { isAttentionRow, putAttention } from '../store/slices/attention';
import { findEvents } from '../store/slices/events';
import { orgEntry, setLog } from '../store/slices/orgs';
import { putTaskTotals, putTaskUsage } from '../store/slices/usage';
import {
  isSessionRow,
  isTaskRow,
  isTransition,
  putLaunch,
  putModelSwitch,
  putSession,
  putTasks,
  putUrgencyHold,
  type TaskRow,
} from '../store/slices/tasks';
import type { Store } from '../store/store';
import type { TasksContext } from './pull';
import { pullEvents } from './pull';
import type { AgentTriple } from './combination';
import { deriveTitle } from './title';
import { putTaskReader } from '../work/reader';
import { readWithZone } from '../work/zone';

/** Prompts are 1–65 536 characters (`contracts/events/prompt.json`). */
export const PROMPT_MAX = 65536;
/** Attempts of a log batch that meets `seq_conflict` (the log is re-read and the batch rebuilt each time). */
export const ASSIGN_ATTEMPTS = 3;

/** A refused send with a catalog code (`forbidden`, `epoch_stale`, hub and crypto codes; `no_device_available` of
 *  `assignFirstCandidate`). */
export class SendError extends Error {
  readonly code: string;

  constructor(code: string) {
    super(code);
    this.name = 'SendError';
    this.code = code;
  }
}

/** The catalog code of any failure of a send. */
export function sendErrorCode(error: unknown): string {
  if (error instanceof SendError || error instanceof HubError || error instanceof CryptoError) return error.code;
  return 'unavailable';
}

/** Whether the hub refused to write into a task because it is a review of a release that still runs (`409 conflict`,
 *  docs/platform/pull-request-records.md): the catalog text of the code says nothing of it. */
export const isReviewRunning = (error: unknown): boolean =>
  error instanceof HubError &&
  error.code === 'conflict' &&
  isRecord(error.detail) &&
  error.detail.reason === 'release_review_running';

/**
 * Whether a `POST /v1/tasks` that failed may have created its task - its answer was lost, so the request is kept and
 * sent again with the same task ID (WM-18). `posted` is false when the failure came before the request went out (its
 * preparation, the device step of a start): nothing was created. A refusal (`400`-`499`) created nothing - `429` and
 * `401 time_skew` too, the request is kept and its retry names the same ID - except `409 id_conflict`: the hub holds a
 * task under that ID (`agent_hub.tasks.service`, a repeated request with other content). A refusal is signed by the
 * hub, or unsigned where `unsignedAllowed` admits it (`400`, `401`, `413`, `429`: answered before the hub's signature
 * gate, or by a proxy in front of it); either way the request was refused before the hub stored anything, so an
 * unsigned refusal created nothing either. Everything else is in doubt: no answer (status 0), an answer whose
 * signature does not verify, a `2xx` whose body does not fit, a `5xx`, and a failure that is no `HubError`.
 */
export function answerInDoubt(failure: unknown, posted: boolean): boolean {
  if (!posted) return false;
  if (!(failure instanceof HubError)) return true;
  // an answer whose signature does not verify may be anything; `time_skew` is decided by its status like any refusal
  if (failure.code === 'signature_invalid') return true;
  if (failure.status >= 400 && failure.status < 500) return failure.code === 'id_conflict';
  return true;
}

interface Writer {
  readonly userId: string;
  readonly identity: Identity;
  readonly log: VerifiedLog;
}

/** The signed-in user, the unlocked identity and the verified log of `org` (a blocked org refuses every write). */
function writer(store: Store, org: string): Writer {
  const { userId, identity } = store.getState().me;
  const entry = orgEntry(store.getState().orgs, org);
  if (userId === null || identity === null) throw new SendError('unauthorized');
  if (entry.blocked !== null) throw new SendError(entry.blocked.code);
  if (entry.log === null) throw new SendError('log_empty');
  return { userId, identity, log: entry.log };
}

/** Workgroups in which the user may create tasks (`wg:write`), the default workgroup first, then by ID. */
export function writableWorkgroups(state: OrgState | null, userId: string | null): string[] {
  if (state === null || userId === null) return [];
  return [...state.workgroups.keys()]
    .filter((wg) => state.canWriteWg(userId, wg))
    .sort((a, b) => Number(b === state.defaultWg) - Number(a === state.defaultWg) || Number(a > b) - Number(a < b));
}

/**
 * "New task" while the start page of net free is on (ADR-1189), whose page has no composer: the workgroup the start
 * page's composer preselected – the default workgroup when the user may write it, else the first one they may write
 * (`writableWorkgroups`) – and the address of its page with "New task" open (`?new=1`); null for a user who may write
 * no workgroup. The start page's address `?new=1` and the empty state of the landing page of the tasks lead there.
 */
export function newTaskTarget(
  org: string,
  state: OrgState | null,
  userId: string | null,
): { readonly wg: string; readonly to: string } | null {
  const wg = writableWorkgroups(state, userId)[0];
  if (wg === undefined) return null;
  return { wg, to: `/o/${encodeURIComponent(org)}/w/${encodeURIComponent(wg)}?new=1` };
}

/** A prompt the composer may send: not only whitespace and at most `PROMPT_MAX` characters. */
export function sendable(prompt: string): boolean {
  return deriveTitle(prompt) !== '' && prompt.length <= PROMPT_MAX;
}

/** The current key of a workgroup; asks the log and wrap jobs once if it is not in memory yet. */
export async function workgroupKey(context: TasksContext, org: string, wg: string): Promise<[number, Secret]> {
  const lookup = (): [number, Secret] | null => {
    const entry = orgEntry(context.store.getState().orgs, org);
    const epoch = entry.log!.state.epoch(WG, wg);
    const key = entry.keys.get(epochKey(WG, wg, epoch));
    return key === undefined ? null : [epoch, key];
  };
  const known = lookup();
  if (known !== null) return known;
  await context.refreshLog(org);
  return lookup() ?? fail('epoch_stale');
}

function fail(code: string): never {
  throw new SendError(code);
}

/**
 * A sealed task-level event of the user (`task.meta`, `task.fields`, `prompt`, `task.agent_name`, and the note of a work
 * log `task.worklog` with the log's ID as `ref`, ADR-906 section 9) of a task in workgroup `wg`.
 */
export async function sealWg(
  context: TasksContext,
  org: string,
  wg: string,
  task: string,
  kind: 'task.meta' | 'task.fields' | 'prompt' | 'task.agent_name' | typeof TASK_WORKLOG,
  body: unknown,
  ref?: string,
): Promise<unknown> {
  const { userId, identity, log } = writer(context.store, org);
  const [epoch, key] = await workgroupKey(context, org, wg);
  const now = context.now();
  const header = newHeader({
    id: uuid7(now),
    org,
    scope: WG,
    scope_id: wg,
    epoch,
    author: userId,
    kind,
    ts: formatTime(now),
    lh: log.head.seq,
    wg,
    task,
    ...(ref !== undefined && { ref }),
  });
  return sealEvent(key, header, bodyJson(body), identity.sig.privateKey);
}

/** The plaintext `analysis` of `POST /v1/tasks` (ADR-097 section 1). */
export interface TaskAnalysis {
  readonly scope: 'org' | 'wg';
  readonly since: string;
  readonly until: string;
}

/** The plaintext `release_review` of `POST /v1/tasks`: the pull request, the kind of review and the commits the hub
 *  named for it; `builds_on` is the task of the earlier run. */
export interface TaskReleaseReview {
  readonly repo: string;
  readonly number: number;
  readonly type: ReleaseType;
  readonly head_sha: string;
  readonly base_sha: string;
  readonly from_sha: string | null;
  readonly builds_on: string | null;
}

/** A task ready to send; keep it to retry with the same IDs. */
export interface PreparedTask {
  readonly org: string;
  readonly wg: string;
  readonly taskId: string;
  readonly prompt: string;
  /** The files the prompt names (ADR-109; committed at the hub before the prompt was sealed). */
  readonly attachments: readonly AttachmentRef[];
  readonly title: string;
  readonly body: {
    readonly task_id: string;
    readonly wg_id: string;
    readonly events: readonly unknown[];
    /** The GitHub identity chosen for the task (ADR-078 section 3); absent for "automatic". */
    readonly github_identity?: string;
    /** Scope and period of an analysis task (ADR-097 section 1); absent for every other task. */
    readonly analysis?: TaskAnalysis;
    /** The working modes the person chose (ADR-098 section 3), the preselected `coordinator` too while it stays ticked
     *  (ADR-1417); absent when none was chosen. */
    readonly modes?: readonly string[];
    /** The user's hosted orchestrator (ADR-320, `core/agents/hosted.ts`); absent for every other task. */
    readonly orchestrator?: boolean;
    /** The model chosen for the task (ADR-641 section 1); absent for the person's default. */
    readonly model_id?: string;
    /** How the task is handled (ADR-1012, `handling.ts`); absent while the hub has the feature off. */
    readonly handling?: 'session' | 'orchestrator';
    /** The ticket fields of a task the capture form starts at once (ADR-107, `handling.ts` `prepareStarted`). */
    readonly urgency?: string;
    readonly assignee_id?: string;
    readonly topic_id?: string;
    /** The agent combination chosen for the task (ADR-1027 section 4); all three absent: the workgroup's default. */
    readonly agent_program?: string;
    readonly provider_family?: string;
    readonly access_kind?: string;
    /** The release request whose canary the task is (ADR-1821 section 13, `core/release/canary.ts`); absent for every
     *  other task. */
    readonly release_request?: string;
    /** The review of a release the task is (`core/release/reviewStart.ts`); absent for every other task. */
    readonly release_review?: TaskReleaseReview;
    /** The sealed `task.todo` events of the task's first to-dos, origin `order` (`orderTodos.ts`, only while the hub
     *  has `task_todos` on); absent without a list. */
    readonly todos?: readonly unknown[];
  };
}

/**
 * Step 1: title, sealed `task.meta` and `prompt`, a fresh task ID (`forbidden` without `wg:write`); `title` replaces
 * the derived title
 * (an analysis task's fixed title) and `analysis` goes into the body.
 */
export async function prepareTask(
  context: TasksContext,
  input: {
    readonly org: string;
    readonly wg: string;
    readonly prompt: string;
    readonly attachments?: readonly AttachmentRef[];
    readonly githubIdentity?: string;
    readonly title?: string;
    readonly analysis?: TaskAnalysis;
    readonly modes?: readonly string[];
    readonly modelId?: string;
    readonly handling?: 'session' | 'orchestrator';
    /** Program, family and access kind chosen in the composer (ADR-1027); the model stays `modelId`. */
    readonly agent?: AgentTriple;
    readonly releaseRequest?: string;
    readonly releaseReview?: TaskReleaseReview;
  },
): Promise<PreparedTask> {
  const { userId, log } = writer(context.store, input.org);
  if (!log.state.canWriteWg(userId, input.wg)) fail('forbidden');
  if (!sendable(input.prompt)) fail(input.prompt.length > PROMPT_MAX ? 'size_exceeded' : 'request_invalid');
  const attachments = input.attachments ?? [];
  const title = input.title ?? deriveTitle(input.prompt);
  const taskId = uuid7(context.now());
  const meta = await sealWg(context, input.org, input.wg, taskId, 'task.meta', { title });
  const prompt = await sealWg(context, input.org, input.wg, taskId, 'prompt', { text: input.prompt, attachments });
  return {
    org: input.org,
    wg: input.wg,
    taskId,
    prompt: input.prompt,
    attachments,
    title,
    body: {
      task_id: taskId,
      wg_id: input.wg,
      events: [meta, prompt],
      ...(input.githubIdentity !== undefined && { github_identity: input.githubIdentity }),
      ...(input.analysis !== undefined && { analysis: input.analysis }),
      ...(input.modes !== undefined && input.modes.length > 0 && { modes: [...input.modes] }),
      ...(input.modelId !== undefined && { model_id: input.modelId }),
      ...(input.handling !== undefined && { handling: input.handling }),
      ...(input.agent !== undefined && {
        agent_program: input.agent.agent_program,
        provider_family: input.agent.provider_family,
        access_kind: input.agent.access_kind,
      }),
      ...(input.releaseRequest !== undefined && { release_request: input.releaseRequest }),
      ...(input.releaseReview !== undefined && { release_review: input.releaseReview }),
    },
  };
}

// --- step 2: the execution device ---

/** A platform candidate (`GET /v1/workgroups/{wg}/device-candidates`). */
interface Candidate {
  readonly device_id: string;
  readonly platform_seq: number;
  readonly pub: { readonly kem: string; readonly sig: string };
}

const isCandidate = (value: unknown): value is Candidate =>
  isRecord(value) &&
  typeof value.device_id === 'string' &&
  Number.isSafeInteger(value.platform_seq) &&
  isRecord(value.pub) &&
  typeof value.pub.kem === 'string' &&
  typeof value.pub.sig === 'string';

/** Whether the verified platform log certifies the candidate, still valid and with the keys the hub listed. */
export function certified(platform: PlatformState, candidate: Candidate): boolean {
  const found = platform.certification(candidate.platform_seq);
  return (
    found !== null &&
    found.device === candidate.device_id &&
    platform.valid(candidate.platform_seq) &&
    found.kem === candidate.pub.kem &&
    found.sig === candidate.pub.sig
  );
}

async function assignedDevices(context: TasksContext, wg: string): Promise<number> {
  const body = await context.client.request('GET', `/v1/workgroups/${encodeURIComponent(wg)}`);
  if (!isRecord(body) || !Array.isArray(body.devices)) throw new HubError('unavailable', 200);
  return body.devices.length;
}

/**
 * Wraps the user's current `CK` for a newly assigned device (best effort: the device needs it only for the user's own
 * credentials, and catch-up wrapping offers the slot again later). Uses the newest own `cred` wrap that the user made
 * and that opens.
 */
export async function wrapCredentialKey(
  context: TasksContext,
  writerInfo: { readonly userId: string; readonly identity: Identity },
  device: { readonly id: string; readonly kem: string },
): Promise<boolean> {
  const { userId, identity } = writerInfo;
  try {
    const query = `/v1/wraps?scope=cred&scope_id=${encodeURIComponent(userId)}`;
    const body = await context.client.request('GET', query);
    const wraps = isRecord(body) && Array.isArray(body.wraps) ? body.wraps.filter(isRecord) : [];
    const own = wraps
      .filter(
        (w) => w.scope === 'cred' && w.scope_id === userId && w.recipient_id === userId && w.wrapped_by === userId,
      )
      .filter((w) => Number.isSafeInteger(w.epoch) && typeof w.wrap === 'string')
      .sort((a, b) => (b.epoch as number) - (a.epoch as number));
    for (const found of own) {
      const slot = { scope: 'cred', scope_id: userId, epoch: found.epoch as number, recipient: userId };
      try {
        await verifyWrap(identity.sigPublic(), slot, found.wrap as string, found.sig);
        const key = await unwrapKey(identity.kem, slot, found.wrap as string);
        const target = { ...slot, recipient: device.id };
        const wrap = await wrapKey(b64uDecode(device.kem), target, key);
        const sig = await signWrap(identity.sig.privateKey, target, wrap);
        const record = { scope: 'cred', scope_id: userId, epoch: slot.epoch, recipient_id: device.id, wrap, sig };
        await context.client.request('POST', '/v1/wraps', { body: { wraps: [record] } });
        return true;
      } catch (error) {
        if (error instanceof HubError) return false;
      }
    }
    return false;
  } catch {
    return false;
  }
}

/** The keys the user holds in `org` (for the wraps of the batch). */
function keyRing(store: Store, org: string) {
  const keys = orgEntry(store.getState().orgs, org).keys;
  return (scope: string, scopeId: string, epoch: number) => keys.get(epochKey(scope, scopeId, epoch)) ?? null;
}

/**
 * Step 2: makes sure the workgroup has an assigned device where the user may assign one. Returns null if one was
 * assigned already or none can be assigned (the task then waits for a device, ADR-075 section 7), else the time the
 * automatic assignment took (ms). `onAssigning` is called when the assignment starts (the countdown's first step
 * "Assigning execution device").
 */
export async function ensureDevice(
  context: TasksContext,
  org: string,
  wg: string,
  onAssigning?: () => void,
): Promise<number | null> {
  if ((await assignedDevices(context, wg)) > 0) return null;
  try {
    return await assignFirstCandidate(context, org, wg, onAssigning);
  } catch (error) {
    if (error instanceof SendError && error.code === 'no_device_available') return null;
    throw error;
  }
}

/**
 * Assigns the first platform candidate that the verified platform log certifies to the workgroup (step 2 of the send
 * sequence; "Assign a device" of a task that waits with `no_device`). Returns the time it took (ms);
 * `no_device_available` when the user is no admin, the org has no platform access or there is no candidate.
 */
export async function assignFirstCandidate(
  context: TasksContext,
  org: string,
  wg: string,
  onAssigning?: () => void,
): Promise<number> {
  const started = context.now();
  const { store } = context;
  const generation = store.generation;
  // the platform log is verified by the log job: a new org has not run it yet, a newly certified device needs a
  // fresh run – once per assignment
  let refreshed = false;
  const platformState = async (): Promise<PlatformState | null> => {
    const known = store.getState().orgs.platform?.state ?? null;
    if (known !== null || refreshed) return known;
    refreshed = true;
    await context.refreshLog(org);
    return store.getState().orgs.platform?.state ?? null;
  };
  for (let attempt = 1; ; attempt += 1) {
    const admin = writer(store, org);
    if (!admin.log.state.isAdmin(admin.userId)) fail('no_device_available');
    if (attempt === 1) onAssigning?.();
    let platform = await platformState();
    if (platform === null || !platform.platformAccess(org, admin.log.state.private)) fail('no_device_available');
    const body = await context.client.request('GET', `/v1/workgroups/${encodeURIComponent(wg)}/device-candidates`);
    const offered = isRecord(body) && Array.isArray(body.candidates) ? body.candidates.filter(isCandidate) : [];
    let candidate = offered.find((item) => certified(platform!, item));
    if (candidate === undefined && !refreshed) {
      refreshed = true;
      await context.refreshLog(org);
      platform = store.getState().orgs.platform!.state;
      candidate = offered.find((item) => certified(platform!, item));
    }
    if (candidate === undefined) fail('no_device_available');
    const { userId, identity, log } = writer(store, org);
    // the device gets the current WK and OK from this batch (ADR-007): the user must hold both
    const held = keyRing(store, org);
    const state = log.state;
    if (held(ORG, org, state.epoch(ORG, org)) === null || held(WG, wg, state.epoch(WG, wg)) === null) {
      fail('epoch_stale');
    }
    const built = await buildBatch({
      log,
      author: { id: userId, identity },
      entries: [{ type: 'device_assign', device: candidate.device_id, wg, platform_seq: candidate.platform_seq }],
      keys: held,
      platform,
      ts: formatTime(context.now()),
    });
    try {
      const answer = await context.client.request('POST', `/v1/orgs/${encodeURIComponent(org)}/log`, {
        body: built.body,
      });
      const head = isRecord(answer) && isRecord(answer.head) ? answer.head : null;
      if (head?.seq !== built.log.head.seq || head.hash !== built.log.head.hash) throw new HubError('unavailable', 200);
    } catch (error) {
      const code = error instanceof HubError ? error.code : null;
      if (code === 'already_assigned' && (await assignedDevices(context, wg)) > 0) return context.now() - started;
      if (code !== 'seq_conflict' || attempt >= ASSIGN_ATTEMPTS) throw error;
      await context.refreshLog(org);
      if ((await assignedDevices(context, wg)) > 0) return context.now() - started;
      continue;
    }
    // an answer after a sign-out writes nothing into the next person's store
    if (store.generation === generation) setLog(store, org, built.log);
    const kem = platform.certification(candidate.platform_seq)!.kem;
    await wrapCredentialKey(context, { userId, identity }, { id: candidate.device_id, kem });
    return context.now() - started;
  }
}

// --- step 3: the task ---

/** What `POST /v1/tasks` created. */
export interface SentTask {
  readonly task: TaskRow;
  readonly sessionId: string;
  readonly estimateMs: number | null;
  readonly replayed: boolean;
}

interface EventResult {
  readonly id: string;
  readonly scope_id: string;
  readonly scope_seq: number;
}

const isEventResult = (value: unknown): value is EventResult =>
  isRecord(value) &&
  typeof value.id === 'string' &&
  typeof value.scope_id === 'string' &&
  Number.isSafeInteger(value.scope_seq);

/** Hands own sealed events with the positions the hub gave them to the reader. */
async function readOwn(
  context: TasksContext,
  org: string,
  events: readonly unknown[],
  results: readonly unknown[],
): Promise<void> {
  const byScope = new Map<string, { scope_seq: number; received_at: null; event: unknown }[]>();
  events.forEach((event, index) => {
    const result = results[index];
    if (!isEventResult(result)) return;
    const items = byScope.get(result.scope_id) ?? [];
    items.push({ scope_seq: result.scope_seq, received_at: null, event });
    byScope.set(result.scope_id, items);
  });
  for (const [scope, items] of byScope) await context.ingest(org, scope, items);
}

/** The sealed `events` of a request with the results the answer's list `results` gave them, by position: a result the
 *  answer lacks is `undefined`, which `readOwn` skips. */
function ownResults(events: readonly unknown[], results: unknown): { events: unknown[]; results: unknown[] } {
  const list: readonly unknown[] = Array.isArray(results) ? results : [];
  return { events: [...events], results: events.map((_, index) => list[index]) };
}

async function postTask(context: TasksContext, prepared: PreparedTask): Promise<Record<string, unknown>> {
  const answer = await context.client.request('POST', '/v1/tasks', { body: prepared.body });
  if (!isRecord(answer) || !isTaskRow(answer.task) || !isRecord(answer.session)) throw new HubError('unavailable', 200);
  return answer;
}

/** Steps 2 and 3 for a prepared task (send it again unchanged to retry). */
export async function sendTask(
  context: TasksContext,
  prepared: PreparedTask,
  options: { readonly onAssigning?: () => void; readonly onPosting?: () => void } = {},
): Promise<SentTask> {
  const generation = context.store.generation;
  const assignedMs = await ensureDevice(context, prepared.org, prepared.wg, options.onAssigning);
  // the device step is done: the request goes out now (`answerInDoubt`)
  options.onPosting?.();
  const answer = await postTask(context, prepared);
  const task = answer.task as TaskRow;
  const session = answer.session as Record<string, unknown>;
  if (task.task_id !== prepared.taskId || typeof session.session_id !== 'string') {
    throw new HubError('unavailable', 200);
  }
  const estimateMs = Number.isSafeInteger(session.estimate_ms) ? (session.estimate_ms as number) : null;
  const sent = { task, sessionId: session.session_id, estimateMs, replayed: answer.replayed === true };
  // an answer after a sign-out writes nothing into the next person's store: no row, no launch, no own event
  if (context.store.generation !== generation) return sent;
  putTasks(context.store, [task]);
  putLaunch(context.store, task.task_id, {
    sessionId: session.session_id,
    localAt: context.now(),
    estimateMs,
    assignedMs,
  });
  // the task's own events and the texts of the order's to-dos (`orderTodos.ts`) with the positions of the answer's
  // `events` and `todos`, in one ingestion under the generation checked above: a sign-out while it runs adds no event
  // of this session to the next one's store
  const own = ownResults(prepared.body.events, answer.events);
  const todos = ownResults(prepared.body.todos ?? [], answer.todos);
  await readOwn(context, prepared.org, [...own.events, ...todos.events], [...own.results, ...todos.results]);
  return sent;
}

/**
 * Loads a task with its sessions and transitions (`GET /v1/tasks/{task}`) into the `tasks` slice, its attention
 * record (the state of its agent; absent from an older hub, null before the hub derived it) into `attention`, and the
 * usage counters per session and the task totals of the chat's usage strip into `usage`.
 */
export async function loadTask(context: TasksContext, task: string): Promise<TaskRow> {
  const generation = context.store.generation;
  // the reader's zone of `reader.overdue` while the hub has work management on (`core/work/zone.ts`)
  const path = `/v1/tasks/${encodeURIComponent(task)}`;
  const body = await readWithZone(context.store.getState(), (tz) =>
    context.client.request('GET', tz === null ? path : `${path}?${new URLSearchParams({ tz }).toString()}`),
  );
  if (!isRecord(body) || !isTaskRow(body.task) || !Array.isArray(body.sessions)) throw new HubError('unavailable', 200);
  // an answer after a sign-out writes nothing into the next user's store (KOR-11: reloads run after every reconnect)
  if (context.store.generation !== generation) return body.task;
  putTasks(context.store, [body.task]);
  // the per-reader object of the task (work management, ADR-906 section 11; absent while the switch is off)
  putTaskReader(context.store, body, body.task.task_id);
  // the task's newest model switch (an older hub names none; `core/credentials/switches.ts` checks its form)
  putModelSwitch(context.store, body.task.task_id, body.model_switch ?? null);
  // its open hold by urgency (ADR-1148; absent while the feature is off; `core/urgency/hold.ts` checks its form)
  putUrgencyHold(context.store, body.task.task_id, body.urgency_hold ?? null);
  // a malformed record, or one of another task, is ignored (never half-applied)
  if (isAttentionRow(body.attention) && body.attention.task_id === body.task.task_id) {
    putAttention(context.store, body.task.org_id, body.attention);
  }
  putTaskUsage(context.store, body.task.task_id, body.sessions);
  // the task totals of the chat's usage strip, computed by the hub (a malformed or absent object stores nothing)
  putTaskTotals(context.store, body.task.task_id, body.usage);
  for (const item of body.sessions) {
    if (!isRecord(item) || !isSessionRow(item.session)) continue;
    const transitions = Array.isArray(item.transitions) ? item.transitions.filter(isTransition) : [];
    putSession(context.store, item.session, transitions, context.now());
  }
  return body.task;
}

// --- follow-ups ---

/** Seals `text` with the files it names (ADR-109) as a further `prompt` of `task`. */
export async function prepareFollowUp(
  context: TasksContext,
  task: TaskRow,
  text: string,
  attachments: readonly AttachmentRef[] = [],
): Promise<unknown> {
  if (!sendable(text)) fail(text.length > PROMPT_MAX ? 'size_exceeded' : 'request_invalid');
  return sealWg(context, task.org_id, task.wg_id, task.task_id, 'prompt', { text, attachments });
}

/**
 * Sends a further prompt of `task` (section 4.6.3; `event` from `prepareFollowUp`, sent again unchanged to retry); the
 * countdown follows the session the hub names.
 */
export async function sendFollowUp(context: TasksContext, task: TaskRow, event: unknown): Promise<string> {
  const generation = context.store.generation;
  const answer = await context.client.request('POST', `/v1/tasks/${encodeURIComponent(task.task_id)}/prompts`, {
    body: { event },
  });
  if (!isRecord(answer) || typeof answer.session_id !== 'string' || !Number.isSafeInteger(answer.scope_seq)) {
    throw new HubError('unavailable', 200);
  }
  // an answer after a sign-out writes nothing into the next person's store: no launch, no own event
  if (context.store.generation !== generation) return answer.session_id;
  putLaunch(context.store, task.task_id, {
    sessionId: answer.session_id,
    localAt: context.now(),
    estimateMs: null,
    assignedMs: null,
  });
  await context.ingest(task.org_id, task.wg_id, [{ scope_seq: answer.scope_seq as number, received_at: null, event }]);
  return answer.session_id;
}

/** The newest verified prompt of a task in the store (bodies without text are skipped), or null: its text and the
 *  files it names (none when its `attachments` are not valid references, ADR-109). */
export function latestPromptBody(
  store: Store,
  task: TaskRow,
): { readonly text: string; readonly attachments: readonly AttachmentRef[] } | null {
  const texts = findEvents(
    store.getState().events,
    (entry) =>
      entry.scopeId === task.wg_id &&
      entry.status === 'verified' &&
      entry.header!.kind === 'prompt' &&
      entry.header!.task === task.task_id &&
      isRecord(entry.body) &&
      typeof entry.body.text === 'string',
  ).sort((a, b) => b.scopeSeq - a.scopeSeq);
  if (texts.length === 0) return null;
  const body = texts[0]!.body as { text: string; attachments?: unknown };
  return { text: body.text, attachments: promptAttachments(body) };
}

/** The text of the newest verified prompt of a task in the store, or null (`latestPromptBody`). */
export function latestPrompt(store: Store, task: TaskRow): string | null {
  return latestPromptBody(store, task)?.text ?? null;
}

/** The checked attachment references of a prompt body; none when they are missing or not valid. */
export function promptAttachments(body: unknown): readonly AttachmentRef[] {
  if (!isRecord(body)) return [];
  try {
    return checkRefs(body.attachments);
  } catch {
    return [];
  }
}

const retries = new WeakMap<Store, Map<string, { readonly generation: number; readonly event: unknown }>>();

/**
 * "Retry" after a failed start: the task's newest prompt once more as a follow-up (pulled if not read yet). The sealed
 * event is kept until the hub took it, so a retry after a lost answer re-sends the same event (same ID, 06-web.md
 * section 12.5).
 */
export async function retryPrompt(context: TasksContext, task: TaskRow): Promise<string> {
  const { store } = context;
  const pending = retries.get(store) ?? new Map<string, { generation: number; event: unknown }>();
  retries.set(store, pending);
  let kept = pending.get(task.task_id);
  if (kept === undefined || kept.generation !== store.generation) {
    let latest = latestPromptBody(store, task);
    if (latest === null) {
      await pullEvents(context, task.org_id, task.wg_id, { kinds: ['prompt'], task: task.task_id });
      latest = latestPromptBody(store, task) ?? fail('decrypt_failed');
    }
    kept = {
      generation: store.generation,
      event: await prepareFollowUp(context, task, latest.text, latest.attachments),
    };
    pending.set(task.task_id, kept);
  }
  const session = await sendFollowUp(context, task, kept.event);
  pending.delete(task.task_id);
  return session;
}
