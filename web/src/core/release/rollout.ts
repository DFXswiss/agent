// The rollout of a release as the receiving device reports it (ADR-1821 section 11): one JSON line per step inside the
// device's signed status text (`dfx-deploy-status-v1`, ADR-849), so the device's one signature covers the records.
//
// - `parseRollout`: the records of one release request in a status text. A record is a line after the five head lines
//   that starts with `{`; every other line is the gate's own (`parseStatus`), which in turn ignores the records. A
//   later line with the same `n` replaces the earlier one. A record of another request is ignored. A record that is not
//   exactly of version 1 is kept as not readable, never guessed: under its `n` where that is known, else counted.
// - `flowOf`: what the records together say, in one word for the page.
// - `readRollout`: the newest release request of the pull request the hub ordered, the workgroup's release target, and
//   the device's newest status whose signature verifies. Through the Agent API only; a repeated read follows the
//   mailbox from where the last one stopped.
import { type StatusView, newestStatus } from '../deploy/approval';
import { readEntries } from '../deploy/mailbox';
import { type DeployTarget, listTargets } from '../deploy/targets';
import { utf8 } from '../encoding/bytes';
import { isPlainObject, isWellFormed, parseJson } from '../encoding/json';
import type { TasksContext } from '../tasks/pull';
import { listApprovals, releaseTarget } from './releaseApproval';

export const STEPS = ['pause', 'backup', 'hub', 'canary', 'device', 'executor', 'reopen', 'done'] as const;
export type StepName = (typeof STEPS)[number];
export const STEP_STATES = ['running', 'done', 'failed', 'not_permitted', 'skipped'] as const;
export type StepState = (typeof STEP_STATES)[number];

const KEYS = 'cause,device,ended,n,request,started,state,step,v';
const REQUEST_ID = /^[0-9a-f]{64}$/;
const TIME = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$/;
/** The lines of a status text before its results and records: version, target, time, deployed, request. */
const HEAD_LINES = 5;
/** The highest `n`; more steps do not fit into one status text. */
export const MAX_N = 99;
const MAX_DEVICE = 100;
const MAX_CAUSE = 200;

/** One step of the rollout as the device recorded it. */
export interface Step {
  readonly n: number;
  readonly step: StepName;
  readonly device: string | null;
  readonly state: StepState;
  /** Unix ms. */
  readonly started: number;
  readonly ended: number | null;
  readonly cause: string | null;
}

/** One number of the flow: its record, or null for one this version of the page cannot read. */
export interface Row {
  readonly n: number;
  readonly record: Step | null;
}

export interface Records {
  /** By `n`, ascending. */
  readonly rows: readonly Row[];
  /** Records that are not readable and name no usable `n` of this request. */
  readonly lost: number;
}

/** A time of the record's form that names a real moment, else null. */
function timeOf(value: unknown): number | null {
  if (typeof value !== 'string' || !TIME.test(value)) return null;
  const at = Date.parse(value);
  return Number.isFinite(at) && new Date(at).toISOString() === value ? at : null;
}

/** Null or a text of 1 to `limit` characters without control characters. */
const isLabel = (value: unknown, limit: number): value is string | null =>
  value === null ||
  (typeof value === 'string' &&
    value.length > 0 &&
    [...value].length <= limit &&
    isWellFormed(value) &&
    !/\p{Cc}/u.test(value));

const isNumber = (value: unknown): value is number =>
  Number.isSafeInteger(value) && (value as number) >= 1 && (value as number) <= MAX_N;

/** The record of exactly version 1, or null. */
function stepOf(value: Record<string, unknown>): Step | null {
  const { v, n, step, device, state, cause } = value;
  if (Object.keys(value).sort().join() !== KEYS || v !== 1 || !isNumber(n)) return null;
  if (!(STEPS as readonly unknown[]).includes(step) || !(STEP_STATES as readonly unknown[]).includes(state))
    return null;
  if (!isLabel(device, MAX_DEVICE) || !isLabel(cause, MAX_CAUSE)) return null;
  const started = timeOf(value.started);
  const ended = timeOf(value.ended);
  if (started === null || (ended === null && value.ended !== null) || (ended !== null && ended < started)) return null;
  // a running step has no end, one that did its work or failed has one
  if (state === 'running' && ended !== null) return null;
  if ((state === 'done' || state === 'failed') && ended === null) return null;
  return { n, step: step as StepName, device, state: state as StepState, started, ended, cause };
}

function objectOf(line: string): Record<string, unknown> | null {
  try {
    const value = parseJson(utf8(line));
    return isPlainObject(value) ? value : null;
  } catch {
    return null;
  }
}

/** The records of `requestId` in a status text (module comment). */
export function parseRollout(text: string, requestId: string): Records {
  const rows = new Map<number, Step | null>();
  let lost = 0;
  for (const line of text.split('\n').slice(HEAD_LINES)) {
    if (!line.startsWith('{')) continue;
    const value = objectOf(line);
    const request = value?.request;
    const named = typeof request === 'string' && REQUEST_ID.test(request);
    if (named && request !== requestId) continue;
    if (value !== null && named && isNumber(value.n)) rows.set(value.n, stepOf(value));
    else lost += 1;
  }
  return {
    rows: [...rows].sort(([a], [b]) => a - b).map(([n, record]) => ({ n, record })),
    lost,
  };
}

/** What the records together say:
 *  - `unreported`: no record of this release;
 *  - `stopped`: a step failed or was not permitted and the flow did not end after it (`at`: the last such step);
 *  - `ended_faulty`: the flow ended although a step failed or was not permitted (`at`);
 *  - `unclear`: a record is not readable, so nothing more is said;
 *  - `finished`: the step `done` is done;
 *  - `running`: a step runs (`at`);
 *  - `between`: the last reported step ended and no next one is reported. */
export type FlowKind = 'unreported' | 'stopped' | 'ended_faulty' | 'unclear' | 'finished' | 'running' | 'between';
export interface FlowState {
  readonly kind: FlowKind;
  readonly at: Step | null;
}

export function flowOf({ rows, lost }: Records): FlowState {
  if (rows.length === 0 && lost === 0) return { kind: 'unreported', at: null };
  const steps = rows.flatMap((row) => (row.record === null ? [] : [row.record]));
  const last = (test: (step: Step) => boolean): Step | null => steps.filter(test).at(-1) ?? null;
  const ended = last((step) => step.step === 'done' && step.state === 'done') !== null;
  const fault = last((step) => step.state === 'failed' || step.state === 'not_permitted');
  if (fault !== null) return { kind: ended ? 'ended_faulty' : 'stopped', at: fault };
  if (lost > 0 || steps.length < rows.length) return { kind: 'unclear', at: null };
  if (ended) return { kind: 'finished', at: null };
  const running = last((step) => step.state === 'running');
  return running === null ? { kind: 'between', at: steps.at(-1)! } : { kind: 'running', at: running };
}

/** The rollout of the pull request's ordered release as last read. */
export interface Rollout {
  readonly requestId: string;
  readonly target: DeployTarget;
  /** The highest mailbox `seq` read. */
  readonly seq: number;
  /** More entries exist than the reads followed: a newer status may be among them. */
  readonly cut: boolean;
  /** The device's newest verified status; its time is when the records were reported. */
  readonly status: StatusView | null;
  readonly records: Records;
  readonly flow: FlowState;
}

/** The rollout of the newest ordered release request of pull request `number` in `wg`, or null while none is ordered
 *  or the workgroup has no release target that opens. `before` is the last read, continued when it is of the same
 *  request. */
export async function readRollout(
  context: TasksContext,
  org: string,
  wg: string,
  number: number,
  before: Rollout | null,
): Promise<Rollout | null> {
  // the hub answers the newest request first
  const ordered = (await listApprovals(context, wg, number)).find((item) => item.state === 'ordered');
  if (ordered === undefined) return null;
  const { requestId } = ordered;
  const known = before?.requestId === requestId ? before : null;
  const target = known?.target ?? releaseTarget(await listTargets(context, org, wg));
  if (target === null) return null;
  const { entries, cut } = await readEntries(context, target.id, known?.seq ?? 0);
  const status = (await newestStatus(target, entries)) ?? known?.status ?? null;
  const records = status === null ? { rows: [], lost: 0 } : parseRollout(status.text, requestId);
  return {
    requestId,
    target,
    seq: entries.at(-1)?.seq ?? known?.seq ?? 0,
    cut,
    status,
    records,
    flow: flowOf(records),
  };
}
