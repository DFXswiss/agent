// What a task has consumed (ADR-477, 06-web.md section 5.2c; `GET /v1/tasks/{task}/consumption`): the summary over all
// its sessions (main sessions and subagents at every depth) and their work VMs - AI requests and tokens, per model; the
// real charges beside the comparison value of the usage counters (never money spent); the runtime; the CPU as core
// time, mean and peak; the memory as mean, peak and GiB-hours, null when never measured - and the breakdown, one row
// per session and per work VM (newest first). A malformed answer is `unavailable`. The measured CPU and memory are
// never priced; `equivalent` (ADR-477 section 7) is the USD equivalent at market prices of the tokens and the reserved
// capacity, a comparison value never shown as money spent; its `vcpu` and `memory` quantities are the task's one
// reserved-capacity figure, shown once, in the equivalent. The summary also carries the figures of the chat's usage
// strip - the cache tokens and the main session's context-window share, the hub's `usage_totals` - and `sizes` the cores
// and memory of each work VM size: the hub computes all of them, the web only shows them. Every session row carries
// the subscriptions that served it (`subscriptions`, ADR-103 section 5; null from an older hub). Twin of
// `agent_platform/consumption.py`.
import { parseTime } from '../encoding/time';
import { HubError } from '../net/signedFetch';
import { LIMIT, type ListPage, readHubPage } from '../org/pages';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';
import { hubAddress, type SealedAddress } from '../subscriptions/addresses';

export const AI = [
  'requests',
  'inputTokens',
  'outputTokens',
  'cacheReadTokens',
  'cacheWriteTokens',
  'thinkingTokens',
  'tokens',
] as const;
type AiName = (typeof AI)[number];
const WIRE: Readonly<Record<AiName, string>> = {
  requests: 'requests',
  inputTokens: 'input_tokens',
  outputTokens: 'output_tokens',
  cacheReadTokens: 'cache_read_tokens',
  cacheWriteTokens: 'cache_write_tokens',
  thinkingTokens: 'thinking_tokens',
  tokens: 'tokens',
};

export type Ai = Readonly<Record<AiName, number>>;

export interface Cpu {
  readonly coreSeconds: number;
  readonly meanCores: number;
  readonly peakCores: number;
  readonly measuredSeconds: number;
}

export interface Memory {
  readonly meanBytes: number;
  readonly peakBytes: number;
  readonly gibHours: number;
  readonly measuredSeconds: number;
}

export interface Measured {
  /** Null: never measured (not 0). */
  readonly cpu: Cpu | null;
  readonly memory: Memory | null;
}

export const PRICED_RESOURCES = ['vcpu', 'memory', 'disk', 'mac', 'egress'] as const;
export type PricedResource = (typeof PRICED_RESOURCES)[number];

/** The capacity of one resource the VMs reserved over the time they were held, in the unit of its price. */
export interface ReservedResource {
  readonly resource: PricedResource;
  readonly unit: string;
  readonly quantity: number;
  readonly amountMicroUsd: number;
  /** What no price was in force for: left out of the total. */
  readonly unpricedQuantity: number;
}

/** The USD equivalent at market prices (ADR-477 section 7): a comparison value, never money spent. */
export interface Equivalent {
  readonly totalMicroUsd: number;
  readonly tokensMicroUsd: number;
  readonly resources: readonly ReservedResource[];
  readonly heldMs: number;
  readonly unpriced: readonly string[];
}

export interface Priced {
  readonly equivalent: Equivalent;
}

export interface Total extends Ai, Measured, Priced {
  /** Cache read plus cache write tokens, as the hub sums them. */
  readonly cacheTokens: number;
  /** The share of its context window the current main session's last request filled (0…1), null when not known. */
  readonly contextShare: number | null;
  readonly sessions: number;
  readonly workvms: number;
  readonly valueMicroUsd: number;
  readonly valueBases: readonly string[];
  readonly chargedMicroUsd: number;
  readonly runtimeMs: number;
  readonly workvmMeasuredMs: number;
}

export interface ModelRow extends Ai {
  /** Null: what no model was reported for. */
  readonly modelId: string | null;
  /** The name of that model in the hub's catalog as the answer carries it (`labelledModel` checks it). */
  readonly modelLabel?: unknown;
  readonly valueMicroUsd: number;
}

/** One subscription that served a session (ADR-103 section 5): its record, owner, first and last use (Unix ms,
 * exact to five minutes), requests and tokens, and its share of the session's tokens. */
export interface ServedBy {
  readonly subscriptionId: string;
  readonly ownerId: string;
  readonly primary: boolean;
  /** The provider family (`claude`, `openai`): `providerName` names it; null from an older hub, which names none. */
  readonly provider: string | null;
  readonly firstAt: number;
  readonly lastAt: number;
  readonly requests: number;
  readonly inputTokens: number;
  readonly outputTokens: number;
  readonly cacheReadTokens: number;
  readonly cacheWriteTokens: number;
  readonly tokens: number;
  readonly tokenShare: number;
  /** Its address as the hub returns it with the entry (ADR-1892 section 6e), sealed for the session's organization. The
   *  page opens it with the organization's member key at every load. */
  readonly address: SealedAddress | null;
}

/** The subscription in use now: its record and the owner of the use. A record that was transferred during a session has
 *  one entry per owner in `served`, so only both name one of them. */
export interface InUse {
  readonly subscriptionId: string;
  readonly ownerId: string;
}

/** The subscriptions that served a session: `access` its model access (only `subscription` is served by one), the one
 * in use now (null: none, the session runs on another access or was served by none yet), every one that served it, the
 * latest use first, and the tokens no subscription holds. `decision`: why the session runs on its model access, the
 * hub's newest decision - only the block of `GET /v1/sessions/{id}` carries it (ADR-818 section 8; null for a session
 * the hub never decided for and for a malformed one, absent in every other block). */
export interface SessionSubscriptions {
  readonly access: string | null;
  readonly current: InUse | null;
  readonly served: readonly ServedBy[];
  readonly unattributedTokens: number;
  readonly decision?: AccessDecision | null;
}

export interface SessionRow extends Ai, Measured, Priced {
  readonly sessionId: string;
  readonly role: 'main' | 'subagent';
  readonly depth: number;
  readonly state: string;
  /** What the session does, stored by the hub (ADR-4759, `sessions/shown.ts`); undefined from an older hub. */
  readonly meaning?: unknown;
  readonly modelId: string | null;
  /** The name of that model in the hub's catalog as the answer carries it (`labelledModel` checks it). */
  readonly modelLabel?: unknown;
  readonly runtimeMs: number;
  readonly valueMicroUsd: number;
  readonly costBasis: string | null;
  readonly chargedMicroUsd: number;
  /** When the session was created (Unix ms): its place in the newest-first breakdown. */
  readonly createdAt: number;
  /** The subscriptions that served it; null from an older hub. */
  readonly subscriptions: SessionSubscriptions | null;
}

export interface WorkvmRow extends Measured {
  readonly workvmId: string;
  readonly sessionId: string;
  readonly measuredMs: number;
  /** The end of its newest measured bucket (Unix ms): its place in the newest-first breakdown. */
  readonly lastAt: number;
}

export interface TaskConsumption {
  readonly taskId: string;
  /** The newest CPU and memory sample, null without any. */
  readonly measuredAt: string | null;
  readonly total: Total;
  readonly models: readonly ModelRow[];
  readonly sessions: readonly SessionRow[];
  readonly workvms: readonly WorkvmRow[];
  /** Cores and MiB each old work VM size reserves (the hub's table, history; empty from a hub that names none): a
   *  test run of an old size is shown with them, one of the VM packages names its own cores. */
  readonly sizes: Sizes;
  readonly truncated: boolean;
}

/** The capacity of a work VM size. */
export interface SizeCapacity {
  readonly cpus: number;
  readonly memoryMib: number;
}

export type Sizes = Readonly<Record<string, SizeCapacity>>;

const count = (value: unknown): number | null =>
  typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : null;
const finite = (value: unknown): number | null =>
  typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : null;
const textOrNull = (value: unknown): string | null | undefined =>
  value === null ? null : typeof value === 'string' ? value : undefined;
const time = (value: unknown): number | null => {
  try {
    return parseTime(value);
  } catch {
    return null;
  }
};

function servedBy(value: unknown): ServedBy | null {
  if (!isRecord(value)) return null;
  const counts = [
    count(value.requests),
    count(value.input_tokens),
    count(value.output_tokens),
    count(value.cache_read_tokens),
    count(value.cache_write_tokens),
    count(value.tokens),
  ];
  const [firstAt, lastAt] = [time(value.first_at), time(value.last_at)];
  const share = finite(value.token_share);
  if (typeof value.subscription_id !== 'string' || typeof value.owner_id !== 'string') return null;
  if (typeof value.primary !== 'boolean' || counts.includes(null) || share === null || share > 1) return null;
  if (firstAt === null || lastAt === null) return null;
  const [requests, inputTokens, outputTokens, cacheReadTokens, cacheWriteTokens, tokens] = counts as number[];
  return {
    subscriptionId: value.subscription_id,
    ownerId: value.owner_id,
    primary: value.primary,
    // an older hub names none, also for a subscription of the second program: never guessed
    provider: typeof value.provider === 'string' ? value.provider : null,
    firstAt,
    lastAt,
    requests: requests!,
    inputTokens: inputTokens!,
    outputTokens: outputTokens!,
    cacheReadTokens: cacheReadTokens!,
    cacheWriteTokens: cacheWriteTokens!,
    tokens: tokens!,
    tokenShare: share,
    address: hubAddress(value.address),
  };
}

/** The subscription in use now, named by its ID, owner and flag, as the agent tool checks it (`_served_valid`);
 *  undefined when malformed. */
function inUse(value: unknown): InUse | null | undefined {
  if (value === null) return null;
  if (!isRecord(value) || typeof value.subscription_id !== 'string') return undefined;
  if (typeof value.owner_id !== 'string' || typeof value.primary !== 'boolean') return undefined;
  return { subscriptionId: value.subscription_id, ownerId: value.owner_id };
}

/** The `subscriptions` of a session row: null when the hub sent none (an older hub), undefined when malformed. */
export function sessionSubscriptions(value: unknown): SessionSubscriptions | null | undefined {
  if (value === undefined) return null;
  if (!isRecord(value) || !Array.isArray(value.served)) return undefined;
  const access = textOrNull(value.access);
  const current = inUse(value.current);
  const unattributedTokens = count(value.unattributed_tokens);
  const served = value.served.map(servedBy);
  if (access === undefined || unattributedTokens === null || served.includes(null)) return undefined;
  if (current === undefined) return undefined;
  const found = { access, current, served: served as ServedBy[], unattributedTokens };
  // the decision of the model access comes in the block of the session's detail answer only; a malformed one is
  // none, and the rest of the block stays
  return 'decision' in value ? { ...found, decision: accessDecision(value.decision) ?? null } : found;
}

/** One subscription a decision of the model access looked at (ADR-818 section 8): named by its record ID or the label
 * of its token file where the hub shows it to the reader (both null otherwise), with the figure the decision was made
 * with (`freePercent`, the hub's number - never computed here: for an eligible one the product of its 5-hour and week
 * share, for an excluded one the figure "net free"), the sessions placed on it since that reading, its rank and, when
 * it was excluded, the reason and the release (Unix ms). Source `own` is the owner's own subscription, listed without
 * a name - excluded as refused or needing a login, or eligible when it competed with the organization's
 * subscriptions and lost (ADR-818 amendments 2026-12-16). */
export interface AccessCandidate {
  readonly source: 'own' | 'shared' | 'file';
  readonly subscriptionId: string | null;
  readonly label: string | null;
  readonly eligible: boolean;
  readonly reason: string | null;
  readonly freePercent: number | null;
  readonly measuredAt: number | null;
  readonly placements: number;
  readonly rank: number | null;
  readonly until: number | null;
}

/** Why a session runs on its model access: the hub's newest decision (`subscriptions.decision` of
 * `GET /v1/sessions/{id}`, ADR-818 section 8). `chosen`: the subscription of the organization it was placed on, else
 * null; `mostFree`: the hub's statement that it had the most free quota (by its rank); `inFlight`: the hub's
 * statement that the starts in flight decided - another one had the higher figure and ranked behind it;
 * `candidates`: the others it looked at. */
export interface AccessDecision {
  readonly seq: number;
  readonly trigger: string;
  readonly decidedAt: number;
  readonly applied: boolean;
  readonly kind: string | null;
  readonly source: string | null;
  readonly wait: { readonly until: number; readonly dfxChoice: boolean } | null;
  readonly reason: string | null;
  readonly chosen: AccessCandidate | null;
  readonly mostFree: boolean;
  readonly inFlight: boolean;
  readonly candidates: readonly AccessCandidate[];
}

const numberOrNull = (value: unknown): number | null | undefined =>
  value === null ? null : typeof value === 'number' && Number.isFinite(value) ? value : undefined;
const timeOrNull = (value: unknown): number | null | undefined => (value === null ? null : (time(value) ?? undefined));

const CANDIDATE_SOURCES: readonly unknown[] = ['own', 'shared', 'file'];

function accessCandidate(value: unknown): AccessCandidate | undefined {
  if (!isRecord(value) || !CANDIDATE_SOURCES.includes(value.source)) return undefined;
  const [subscriptionId, label] = [textOrNull(value.subscription_id ?? null), textOrNull(value.label ?? null)];
  const [reason, placements] = [textOrNull(value.reason), count(value.placements)];
  const [freePercent, rank] = [numberOrNull(value.free_percent), numberOrNull(value.rank)];
  const [measuredAt, until] = [timeOrNull(value.measured_at), timeOrNull(value.until)];
  if (subscriptionId === undefined || label === undefined || reason === undefined || placements === null)
    return undefined;
  if (freePercent === undefined || rank === undefined || measuredAt === undefined || until === undefined)
    return undefined;
  if (typeof value.eligible !== 'boolean') return undefined;
  const [source, eligible] = [value.source as AccessCandidate['source'], value.eligible];
  return { source, subscriptionId, label, eligible, reason, freePercent, measuredAt, placements, rank, until };
}

function accessWait(value: unknown): AccessDecision['wait'] | undefined {
  if (value === null) return null;
  const until = isRecord(value) ? time(value.until) : null;
  return until === null || !isRecord(value) || typeof value.dfx_choice !== 'boolean'
    ? undefined
    : { until, dfxChoice: value.dfx_choice };
}

/** `subscriptions.decision` of a session's detail answer: null when the hub sent none (an older hub, a session it
 * never decided for), undefined when malformed. */
export function accessDecision(value: unknown): AccessDecision | null | undefined {
  if (value === undefined || value === null) return null;
  if (!isRecord(value) || !Array.isArray(value.candidates)) return undefined;
  const [seq, decidedAt, wait] = [count(value.seq), time(value.decided_at), accessWait(value.wait)];
  const [kind, source, reason] = [textOrNull(value.kind), textOrNull(value.source), textOrNull(value.reason)];
  const chosen = value.chosen === null ? null : accessCandidate(value.chosen);
  const candidates = value.candidates.map(accessCandidate);
  if (seq === null || decidedAt === null || wait === undefined || typeof value.trigger !== 'string') return undefined;
  if (kind === undefined || source === undefined || reason === undefined || chosen === undefined) return undefined;
  if (typeof value.applied !== 'boolean' || typeof value.most_free !== 'boolean') return undefined;
  if (typeof value.in_flight !== 'boolean' || candidates.includes(undefined)) return undefined;
  const { trigger, applied, most_free: mostFree, in_flight: inFlight } = value;
  const others = candidates as AccessCandidate[];
  const access = { kind, source, wait, reason, chosen, mostFree, inFlight, candidates: others };
  return { seq, trigger, decidedAt, applied, ...access };
}

function ai(row: Record<string, unknown>): Ai | null {
  const found: Partial<Record<AiName, number>> = {};
  for (const name of AI) {
    const value = count(row[WIRE[name]]);
    if (value === null) return null;
    found[name] = value;
  }
  return found as Ai;
}

/** The CPU of an answer: null when never measured, undefined when malformed. */
export function cpu(value: unknown): Cpu | null | undefined {
  if (value === null) return null;
  if (!isRecord(value)) return undefined;
  const found = [finite(value.core_seconds), finite(value.mean_cores), finite(value.peak_cores)];
  const seconds = count(value.measured_seconds);
  if (found.includes(null) || seconds === null) return undefined;
  const [coreSeconds, meanCores, peakCores] = found as number[];
  return { coreSeconds: coreSeconds!, meanCores: meanCores!, peakCores: peakCores!, measuredSeconds: seconds };
}

/** The memory of an answer: null when never measured, undefined when malformed. */
export function memory(value: unknown): Memory | null | undefined {
  if (value === null) return null;
  if (!isRecord(value)) return undefined;
  const mean = count(value.mean_bytes);
  const peak = count(value.peak_bytes);
  const gibHours = finite(value.gib_hours);
  const seconds = count(value.measured_seconds);
  if (mean === null || peak === null || gibHours === null || seconds === null) return undefined;
  return { meanBytes: mean, peakBytes: peak, gibHours, measuredSeconds: seconds };
}

function measured(row: Record<string, unknown>): Measured | null {
  const found = { cpu: cpu(row.cpu), memory: memory(row.memory) };
  return found.cpu === undefined || found.memory === undefined ? null : (found as Measured);
}

const texts = (value: unknown): readonly string[] | null =>
  Array.isArray(value) && value.every((item) => typeof item === 'string') ? (value as string[]) : null;

function reservedResource(value: unknown): ReservedResource | null {
  if (!isRecord(value)) return null;
  const resource = PRICED_RESOURCES.find((name) => name === value.resource);
  const quantity = finite(value.quantity);
  const amount = count(value.amount_micro_usd);
  const unpriced = finite(value.unpriced_quantity);
  if (resource === undefined || typeof value.unit !== 'string' || quantity === null || amount === null) return null;
  if (unpriced === null) return null;
  return { resource, unit: value.unit, quantity, amountMicroUsd: amount, unpricedQuantity: unpriced };
}

/** The USD equivalent of an answer, null when malformed. */
export function equivalent(value: unknown): Equivalent | null {
  if (!isRecord(value)) return null;
  const totalMicroUsd = count(value.total_micro_usd);
  const tokensMicroUsd = count(value.tokens_micro_usd);
  const heldMs = count(value.held_ms);
  const resources = Array.isArray(value.resources) ? value.resources.map(reservedResource) : null;
  const unpriced = texts(value.unpriced);
  if (totalMicroUsd === null || tokensMicroUsd === null || heldMs === null || unpriced === null) return null;
  if (resources === null || resources.includes(null)) return null;
  return { totalMicroUsd, tokensMicroUsd, resources: resources as ReservedResource[], heldMs, unpriced };
}

function total(value: unknown): Total | null {
  if (!isRecord(value)) return null;
  const tokens = ai(value);
  const figures = measured(value);
  const numbers = [
    'sessions',
    'workvms',
    'value_micro_usd',
    'charged_micro_usd',
    'runtime_ms',
    'workvm_measured_ms',
    'cache_tokens',
  ].map((name) => count(value[name]));
  const bases = value.value_bases;
  const basesOk = Array.isArray(bases) && bases.every((item) => typeof item === 'string');
  const priced = equivalent(value.equivalent);
  const contextShare = value.context_share === null ? null : finite(value.context_share);
  if (tokens === null || figures === null || numbers.includes(null) || !basesOk || priced === null) return null;
  if (contextShare === null && value.context_share !== null) return null;
  const [sessions, workvms, valueMicroUsd, chargedMicroUsd, runtimeMs, workvmMeasuredMs, cacheTokens] =
    numbers as number[];
  return {
    ...tokens,
    ...figures,
    equivalent: priced,
    cacheTokens: cacheTokens!,
    contextShare,
    sessions: sessions!,
    workvms: workvms!,
    valueMicroUsd: valueMicroUsd!,
    valueBases: bases as string[],
    chargedMicroUsd: chargedMicroUsd!,
    runtimeMs: runtimeMs!,
    workvmMeasuredMs: workvmMeasuredMs!,
  };
}

function model(row: Record<string, unknown>): ModelRow | null {
  const tokens = ai(row);
  const id = textOrNull(row.model_id);
  const value = count(row.value_micro_usd);
  return tokens === null || id === undefined || value === null
    ? null
    : { ...tokens, modelId: id, modelLabel: row.model_label, valueMicroUsd: value };
}

function session(row: Record<string, unknown>): SessionRow | null {
  const tokens = ai(row);
  const figures = measured(row);
  const numbers = [count(row.depth), count(row.runtime_ms), count(row.value_micro_usd), count(row.charged_micro_usd)];
  const [modelId, costBasis] = [textOrNull(row.model_id), textOrNull(row.cost_basis)];
  const role = row.role === 'main' || row.role === 'subagent' ? row.role : null;
  const priced = equivalent(row.equivalent);
  if (tokens === null || figures === null || numbers.includes(null) || role === null || priced === null) return null;
  if (typeof row.session_id !== 'string' || typeof row.state !== 'string') return null;
  const createdAt = time(row.created_at);
  const subscriptions = sessionSubscriptions(row.subscriptions);
  if (modelId === undefined || costBasis === undefined || createdAt === null || subscriptions === undefined)
    return null;
  const [depth, runtimeMs, valueMicroUsd, chargedMicroUsd] = numbers as number[];
  return {
    ...tokens,
    ...figures,
    equivalent: priced,
    sessionId: row.session_id,
    role,
    depth: depth!,
    state: row.state,
    ...(row.meaning !== undefined && { meaning: row.meaning }),
    modelId,
    modelLabel: row.model_label,
    runtimeMs: runtimeMs!,
    valueMicroUsd: valueMicroUsd!,
    costBasis,
    chargedMicroUsd: chargedMicroUsd!,
    createdAt,
    subscriptions,
  };
}

function workvm(row: Record<string, unknown>): WorkvmRow | null {
  const figures = measured(row);
  const ms = count(row.measured_ms);
  const lastAt = time(row.last_at);
  if (figures === null || ms === null || lastAt === null) return null;
  if (typeof row.workvm_id !== 'string' || typeof row.session_id !== 'string') return null;
  return { ...figures, workvmId: row.workvm_id, sessionId: row.session_id, measuredMs: ms, lastAt };
}

function rows<T>(value: unknown, make: (row: Record<string, unknown>) => T | null): T[] | null {
  if (!Array.isArray(value)) return null;
  const found = value.map((row) => (isRecord(row) ? make(row) : null));
  return found.includes(null) ? null : (found as T[]);
}

/** The answer of `GET /v1/tasks/{task}/consumption` for `task`, or null when it is malformed or of another task. */
export function taskConsumption(body: unknown, task: string): TaskConsumption | null {
  if (!isRecord(body) || body.task_id !== task) return null;
  const summary = total(body.total);
  const measuredAt = textOrNull(body.measured_at);
  const models = rows(body.models, model);
  const sessions = rows(body.sessions, session);
  const workvms = rows(body.workvms, workvm);
  // a hub of the VM packages may name no sizes: its records carry their cores themselves
  const capacities = body.sizes === undefined ? {} : sizes(body.sizes);
  if (summary === null || measuredAt === undefined || models === null || sessions === null || workvms === null)
    return null;
  if (capacities === null) return null;
  return {
    taskId: task,
    measuredAt,
    total: summary,
    models,
    sessions,
    workvms,
    sizes: capacities,
    truncated: body.truncated === true,
  };
}

function sizes(value: unknown): Sizes | null {
  if (!isRecord(value)) return null;
  const found: Record<string, SizeCapacity> = {};
  for (const [size, capacity] of Object.entries(value)) {
    const cpus = isRecord(capacity) ? count(capacity.cpus) : null;
    const memoryMib = isRecord(capacity) ? count(capacity.memory_mib) : null;
    if (cpus === null || memoryMib === null) return null;
    found[size] = { cpus, memoryMib };
  }
  return found;
}

const pathOf = (task: string): string => `/v1/tasks/${encodeURIComponent(task)}/consumption`;

/** The consumption of `task`; with `limit` at most that many of its newest sessions and work VMs (the numbers of all
 *  are `total.sessions` and `total.workvms`). */
export async function loadTaskConsumption(
  context: RequestsContext,
  task: string,
  limit?: number,
): Promise<TaskConsumption> {
  const query = limit === undefined ? '' : `?limit=${limit}`;
  const found = taskConsumption(await context.client.request('GET', `${pathOf(task)}${query}`), task);
  if (found === null) throw new HubError('unavailable', 200);
  return found;
}

async function rowsPage<T>(
  context: RequestsContext,
  task: string,
  key: 'sessions' | 'workvms',
  before: string | null,
  make: (row: Record<string, unknown>) => T | null,
): Promise<ListPage<T>> {
  const page = await readHubPage(context.client, `${pathOf(task)}/${key}`, key, before, LIMIT);
  const found = rows(page.items, make);
  if (found === null) throw new HubError('unavailable', 200);
  return { rows: found, nextBefore: page.nextBefore, truncated: page.truncated };
}

/** A page of the sessions of `task` with their consumption, newest first by creation. */
export const loadConsumptionSessions = (
  context: RequestsContext,
  task: string,
  before: string | null,
): Promise<ListPage<SessionRow>> => rowsPage(context, task, 'sessions', before, session);

/** A page of the measured work VMs of `task`, newest first by their last measurement. */
export const loadConsumptionWorkvms = (
  context: RequestsContext,
  task: string,
  before: string | null,
): Promise<ListPage<WorkvmRow>> => rowsPage(context, task, 'workvms', before, workvm);
