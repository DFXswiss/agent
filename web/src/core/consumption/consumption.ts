// What a task has consumed (ADR-477, 06-web.md section 5.2c; `GET /v1/tasks/{task}/consumption`): the summary over all
// its sessions (main sessions and subagents at every depth) and their work VMs - AI requests and tokens, per model; the
// real charges beside the comparison value of the usage counters (never money spent); the runtime; the CPU as core
// time, mean and peak; the memory as mean, peak and GiB-hours, null when never measured - and the breakdown, one row
// per session and per work VM (newest first). A malformed answer is `unavailable`. The measured CPU and memory are
// never priced; `equivalent` (ADR-477 section 7) is the USD equivalent at market prices of the tokens and the reserved
// capacity, a comparison value never shown as money spent; its `vcpu` and `memory` quantities are the task's one
// reserved-capacity figure (`reservedHours`). The summary also carries the figures of the chat's usage strip - the
// cache tokens and the main session's context-window share - and `sizes` the cores and memory of each work VM size: the
// hub computes all of them, the web only shows them. Twin of `agent_platform/consumption.py`.
import { parseTime } from '../encoding/time';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';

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
  readonly valueMicroUsd: number;
}

export interface SessionRow extends Ai, Measured, Priced {
  readonly sessionId: string;
  readonly role: 'main' | 'subagent';
  readonly depth: number;
  readonly state: string;
  readonly modelId: string | null;
  readonly runtimeMs: number;
  readonly valueMicroUsd: number;
  readonly costBasis: string | null;
  readonly chargedMicroUsd: number;
  /** When the session was created (Unix ms): its place in the newest-first breakdown. */
  readonly createdAt: number;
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
  /** Cores and MiB each work VM size reserves (the hub's table): a test run's size is shown with them. */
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
    : { ...tokens, modelId: id, valueMicroUsd: value };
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
  if (modelId === undefined || costBasis === undefined || createdAt === null) return null;
  const [depth, runtimeMs, valueMicroUsd, chargedMicroUsd] = numbers as number[];
  return {
    ...tokens,
    ...figures,
    equivalent: priced,
    sessionId: row.session_id,
    role,
    depth: depth!,
    state: row.state,
    modelId,
    runtimeMs: runtimeMs!,
    valueMicroUsd: valueMicroUsd!,
    costBasis,
    chargedMicroUsd: chargedMicroUsd!,
    createdAt,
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
  const capacities = sizes(body.sizes);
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

/** The reserved capacity of a total (ADR-477 section 7, the hub's `equivalent.resources`): vCPU-hours and GiB-hours of
 * memory, 0 for a resource nothing was reserved of. */
export function reservedHours(total: Total): { readonly coreHours: number; readonly gibHours: number } {
  const quantity = (resource: PricedResource) =>
    total.equivalent.resources.find((item) => item.resource === resource)?.quantity ?? 0;
  return { coreHours: quantity('vcpu'), gibHours: quantity('memory') };
}

export async function loadTaskConsumption(context: RequestsContext, task: string): Promise<TaskConsumption> {
  const found = taskConsumption(
    await context.client.request('GET', `/v1/tasks/${encodeURIComponent(task)}/consumption`),
    task,
  );
  if (found === null) throw new HubError('unavailable', 200);
  return found;
}
