// What a task has consumed (ADR-477, 06-web.md section 5.2c; `GET /v1/tasks/{task}/consumption`): the summary over all
// its sessions (main sessions and subagents at every depth) and their work VMs - AI requests and tokens, per model; the
// real charges beside the comparison value of the usage counters (never money spent); the runtime; the CPU as core
// time, mean and peak; the memory as mean, peak and GiB-hours, null when never measured - and the breakdown, one row per
// session and per work VM (newest first). A malformed answer is `unavailable`. CPU and memory have no price: nothing
// here converts them into money. Twin of `agent_platform/consumption.py`.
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

export interface Total extends Ai, Measured {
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

export interface SessionRow extends Ai, Measured {
  readonly sessionId: string;
  readonly role: 'main' | 'subagent';
  readonly depth: number;
  readonly state: string;
  readonly modelId: string | null;
  readonly runtimeMs: number;
  readonly valueMicroUsd: number;
  readonly costBasis: string | null;
  readonly chargedMicroUsd: number;
}

export interface WorkvmRow extends Measured {
  readonly workvmId: string;
  readonly sessionId: string;
  readonly measuredMs: number;
}

export interface TaskConsumption {
  readonly taskId: string;
  /** The newest CPU and memory sample, null without any. */
  readonly measuredAt: string | null;
  readonly total: Total;
  readonly models: readonly ModelRow[];
  readonly sessions: readonly SessionRow[];
  readonly workvms: readonly WorkvmRow[];
  readonly truncated: boolean;
}

const count = (value: unknown): number | null =>
  typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : null;
const finite = (value: unknown): number | null =>
  typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : null;
const textOrNull = (value: unknown): string | null | undefined =>
  value === null ? null : typeof value === 'string' ? value : undefined;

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
  ].map((name) => count(value[name]));
  const bases = value.value_bases;
  const basesOk = Array.isArray(bases) && bases.every((item) => typeof item === 'string');
  if (tokens === null || figures === null || numbers.includes(null) || !basesOk) return null;
  const [sessions, workvms, valueMicroUsd, chargedMicroUsd, runtimeMs, workvmMeasuredMs] = numbers as number[];
  return {
    ...tokens,
    ...figures,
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
  if (tokens === null || figures === null || numbers.includes(null) || role === null) return null;
  if (typeof row.session_id !== 'string' || typeof row.state !== 'string') return null;
  if (modelId === undefined || costBasis === undefined) return null;
  const [depth, runtimeMs, valueMicroUsd, chargedMicroUsd] = numbers as number[];
  return {
    ...tokens,
    ...figures,
    sessionId: row.session_id,
    role,
    depth: depth!,
    state: row.state,
    modelId,
    runtimeMs: runtimeMs!,
    valueMicroUsd: valueMicroUsd!,
    costBasis,
    chargedMicroUsd: chargedMicroUsd!,
  };
}

function workvm(row: Record<string, unknown>): WorkvmRow | null {
  const figures = measured(row);
  const ms = count(row.measured_ms);
  if (figures === null || ms === null || typeof row.workvm_id !== 'string' || typeof row.session_id !== 'string')
    return null;
  return { ...figures, workvmId: row.workvm_id, sessionId: row.session_id, measuredMs: ms };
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
  if (summary === null || measuredAt === undefined || models === null || sessions === null || workvms === null)
    return null;
  return { taskId: task, measuredAt, total: summary, models, sessions, workvms, truncated: body.truncated === true };
}

export async function loadTaskConsumption(context: RequestsContext, task: string): Promise<TaskConsumption> {
  const found = taskConsumption(
    await context.client.request('GET', `/v1/tasks/${encodeURIComponent(task)}/consumption`),
    task,
  );
  if (found === null) throw new HubError('unavailable', 200);
  return found;
}
