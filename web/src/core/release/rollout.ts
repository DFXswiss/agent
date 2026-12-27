// The rollout of a release as the receiving device reports it (ADR-1821 section 11): one JSON line per step inside the
// device's signed status text (`dfx-deploy-status-v1`, ADR-849), so the device's one signature covers the records. The
// agent tool's twin is `agent_platform.release_rollout`; both read the shared cases of
// `contracts/release/rollout-status.json` alike.
//
// - `parseRollout`: the records of one release request in a status text. A record is a line after the five head lines
//   that starts with `{`; every other line is the gate's own (`parseStatus`), which in turn ignores the records. A
//   later line with the same `n` replaces the earlier one. A record of another request is ignored. A record that is not
//   exactly of version 1 is kept as not readable, never guessed or skipped: under its `n` where that is known, else
//   counted - so are the device's lines `{"cut":n}` and `{"unreadable":true}`.
// - `flowOf`: what the records together say, in one word for the page. `reportOf`: what a whole status text says of the
//   release, also by its head and its result lines when it holds no record of it, and whether it is too old to tell.
// - `readRollout`: the newest release request of the pull request the hub ordered, the one production target an operator
//   bound (the hub names it; no other target is read), and the device's newest status whose signature verifies. Through
//   the Agent API only; a repeated read follows the mailbox from where the last one stopped.
import { type StatusView, newestStatus } from '../deploy/approval';
import { readEntries } from '../deploy/mailbox';
import { parseStatus } from '../deploy/request';
import { type DeployTarget, isRelease, loadTarget } from '../deploy/targets';
import { utf8 } from '../encoding/bytes';
import { isUuid7 } from '../encoding/ids';
import { isPlainObject, isWellFormed, parseJson } from '../encoding/json';
import { HubError } from '../net/signedFetch';
import type { TasksContext } from '../tasks/pull';
import { type ApprovalRequest, approvalOf } from './releaseApproval';
import { RELEASE_REPOSITORY } from './releaseText';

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
const MAX_CAUSE = 200;
/** The label of a device: its number in the rollout, never a host name. */
const DEVICE = /^runner-[1-9]\d{0,2}$/;
/** What a cause begins with that says more than its text, and the one state it belongs to. */
const CAUSES = { 'State unknown: ': 'failed', 'Not available: ': 'not_permitted' } as const;
/** The begin of the cause of a step `done` that is `not_permitted`: the rollout ended and is not whole. */
const INCOMPLETE = 'Incomplete: ';
/** The end of the gate's reason for a request it tried to start once and does not start again. */
const USED = 'nonce already used';
/** The gate's reasons for a request it did not start yet and looks at again in its next run: signatures are missing,
 *  the merge is missing, or another rollout runs. Every other reason of a `rejected` line is a refusal. */
const WAITING =
  /^(?:[^:]*: )?(?:[0-9]+ of [0-9]+ keys(?: \[[^\n]*)?|approved, waiting for the merge of pull [0-9]+ into main|the rollout of request [0-9a-f]{64} still runs)$/;
/** A flow that still goes on in a report older than this is `stale`: a gate at work reports again at the latest after
 *  four hours without a new step. */
export const STALE_MS = 5 * 3_600_000;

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

/** A time of the record's form that names a real moment (from the year 1 on, as the agent tool reads it), else null. */
function timeOf(value: unknown): number | null {
  if (typeof value !== 'string' || !TIME.test(value) || value.startsWith('0000')) return null;
  const at = Date.parse(value);
  return Number.isFinite(at) && new Date(at).toISOString() === value ? at : null;
}

const isDevice = (value: unknown): value is string | null =>
  value === null || (typeof value === 'string' && DEVICE.test(value));

/** The cause that `state` asks for: null while a step runs or when it did its work, else a text of 1 to 200 characters
 *  without control characters, whose known begin fits the state. */
function isCause(value: unknown, state: StepState): value is string | null {
  if (state === 'running' || state === 'done') return value === null;
  return (
    typeof value === 'string' &&
    value.length > 0 &&
    [...value].length <= MAX_CAUSE &&
    isWellFormed(value) &&
    !/\p{Cc}/u.test(value) &&
    Object.entries(CAUSES).every(([begin, of]) => !value.startsWith(begin) || state === of)
  );
}

const isNumber = (value: unknown): value is number =>
  Number.isSafeInteger(value) && (value as number) >= 1 && (value as number) <= MAX_N;

/** The record of exactly version 1, or null. */
function stepOf(value: Record<string, unknown>): Step | null {
  const { v, n, step, device, cause } = value;
  const state = value.state as StepState;
  if (Object.keys(value).sort().join() !== KEYS || v !== 1 || !isNumber(n)) return null;
  if (!(STEPS as readonly unknown[]).includes(step) || !(STEP_STATES as readonly unknown[]).includes(state))
    return null;
  if (!isDevice(device) || !isCause(cause, state)) return null;
  // the end is written once it is known, and a reopen without a device says that none was paused
  if (step === 'done' && (state === 'running' || state === 'skipped')) return null;
  if (step === 'reopen' && device === null && state !== 'running' && state !== 'skipped') return null;
  const started = timeOf(value.started);
  const ended = timeOf(value.ended);
  if (started === null || (ended === null && value.ended !== null) || (ended !== null && ended < started)) return null;
  // a running step has no end, one that did its work or failed has one
  if (state === 'running' && ended !== null) return null;
  if ((state === 'done' || state === 'failed') && ended === null) return null;
  return { n, step: step as StepName, device, state, started, ended, cause };
}

/** The object of a line that begins with `{`, or null when it does not parse. */
function objectOf(line: string): Record<string, unknown> | null {
  try {
    return parseJson(utf8(line)) as Record<string, unknown>;
  } catch {
    return null;
  }
}

/** The lines of a status text after its head. */
const tailOf = (text: string): string[] => text.split('\n').slice(HEAD_LINES);

/** The records of `requestId` in a status text (module comment). */
export function parseRollout(text: string, requestId: string): Records {
  const rows = new Map<number, Step | null>();
  let lost = 0;
  for (const line of tailOf(text)) {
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

/** What the target says of the release. The step `done` alone ends the flow; while it is missing the rollout is running.
 *  From the records of the release:
 *  - `refused`: the only record is a failed `done`: the request was refused before the start (`at`);
 *  - `stopped`: `done` failed or was not permitted (`at`: the last other step that failed or was not permitted, else
 *    `done`);
 *  - `incomplete`: `done` was not permitted and its cause begins with `Incomplete: ` (`at`), never a success;
 *  - `unclear`: a record is not readable or missing, or the records contradict each other - also a done `done` beside a
 *    step that still runs or without a done `hub` -, so nothing more is said;
 *  - `ended_faulty`: `done` is done although a step failed or was not permitted (`at`);
 *  - `finished`: `done` is done, every earlier step has ended and the step `hub` is done;
 *  - `running_faulty`: the flow goes on after a step that failed or was not permitted (`at`);
 *  - `running`: a step runs (`at`);
 *  - `between`: the last reported step ended and no next one is reported.
 *
 *  From a report without a record of the release:
 *  - `deployed`: its head names the release as the one deployed last;
 *  - `failed`: the last run failed (`why`);
 *  - `begun`: the target took the release and no step is reported yet (`why`: what keeps the steps from being read);
 *  - `waiting`: the target did not start the release yet, because signatures, the merge or the end of another rollout
 *    are missing (`why`): no refusal;
 *  - `used`: the target tried to start the release once and does not repeat it; whether it ran is not said;
 *  - `rejected`: the last run refused the release (`why`), which may still change;
 *  - `other_release`: it holds the steps of another release only;
 *  - `unnamed`: it does not name the release at all.
 *
 *  - `stuck`: the records say nothing clear, and the target itself names why it cannot tell how the rollout stands
 *    (`why`, its line `running <request> <reason>`): it cannot read the steps, or no new one came for four hours.
 *  - `stale`: the flow still went on in a report older than `STALE_MS`, so how it stands now is not known.
 *  - `unreported`: no report of the target was read; `unbound`: the hub names no bound target; `unopened`: the bound
 *    target's record does not open here or is not the release's. */
export type FlowKind =
  | 'refused'
  | 'stopped'
  | 'incomplete'
  | 'unclear'
  | 'ended_faulty'
  | 'finished'
  | 'running_faulty'
  | 'running'
  | 'between'
  | 'deployed'
  | 'failed'
  | 'begun'
  | 'waiting'
  | 'used'
  | 'rejected'
  | 'other_release'
  | 'unnamed'
  | 'stuck'
  | 'stale'
  | 'unreported'
  | 'unbound'
  | 'unopened';
export interface FlowState {
  readonly kind: FlowKind;
  readonly at: Step | null;
  /** The target's own reason from its result line. */
  readonly why: string | null;
}

/** The flows a newer report may still turn into another one while they are read again, and that end as `stale`. */
const GOING_ON: readonly FlowKind[] = ['running', 'running_faulty', 'between', 'begun', 'waiting'];
/** The flows that say the release's last word: nothing newer is awaited. */
const OVER: readonly FlowKind[] = [
  'refused',
  'stopped',
  'incomplete',
  'ended_faulty',
  'finished',
  'deployed',
  'failed',
  'used',
];

const says = (kind: FlowKind, at: Step | null = null, why: string | null = null): FlowState => ({ kind, at, why });

/** Whether a step is the end of a rollout that is not whole. */
export const isIncomplete = (step: Step): boolean =>
  step.step === 'done' && step.state === 'not_permitted' && step.cause!.startsWith(INCOMPLETE);

/** What the known begin of a step's cause means and the text after it, else null: a text the page shows as it is. */
export function knownCause(
  step: Step,
): { readonly kind: 'unknown' | 'unavailable' | 'incomplete'; readonly rest: string } | null {
  const { cause } = step;
  if (cause === null) return null;
  if (cause.startsWith('State unknown: ')) return { kind: 'unknown', rest: cause.slice('State unknown: '.length) };
  if (cause.startsWith('Not available: ')) return { kind: 'unavailable', rest: cause.slice('Not available: '.length) };
  // the words mean that only at the end
  return isIncomplete(step) ? { kind: 'incomplete', rest: cause.slice(INCOMPLETE.length) } : null;
}

/** Whether every record is there and readable: the numbers count from 1 without a gap, `done` is the last one, and no
 *  step stands twice for a device (the first device is the `canary` and never a `device` again). */
function isWhole({ rows, lost }: Records): boolean {
  const seen = new Set<string>();
  return (
    lost === 0 &&
    rows.every(({ n, record }, index) => {
      if (record === null || n !== index + 1) return false;
      if (record.step === 'done' && n !== rows.length) return false;
      const key = `${record.step === 'device' ? 'canary' : record.step} ${record.device ?? ''}`;
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    })
  );
}

/** What the records together say (at least one, `FlowKind`). */
export function flowOf(records: Records): FlowState {
  const { rows, lost } = records;
  const steps = rows.flatMap((row) => (row.record === null ? [] : [row.record]));
  const last = (test: (step: Step) => boolean): Step | null => steps.filter(test).at(-1) ?? null;
  const end = last((step) => step.step === 'done');
  const fault = last((step) => step.step !== 'done' && (step.state === 'failed' || step.state === 'not_permitted'));
  if (end !== null && end.state !== 'done') {
    if (isIncomplete(end)) return says('incomplete', end);
    if (end.state === 'failed' && end.n === 1 && rows.length === 1 && lost === 0) return says('refused', end);
    return says('stopped', fault ?? end);
  }
  if (!isWhole(records)) return says('unclear');
  const running = last((step) => step.state === 'running');
  if (end !== null) {
    if (running !== null) return says('unclear');
    if (fault !== null) return says('ended_faulty', fault);
    return says(steps.some((step) => step.step === 'hub' && step.state === 'done') ? 'finished' : 'unclear');
  }
  if (fault !== null) return says('running_faulty', fault);
  return running === null ? says('between', steps.at(-1)!) : says('running', running);
}

/** The rest of the first result line of `kind` for `requestId`, null without the line. */
function resultLine(lines: readonly string[], kind: string, requestId: string): string | null {
  const begin = `${kind} ${requestId}`;
  const line = lines.find((item) => item === begin || item.startsWith(`${begin} `));
  return line === undefined ? null : line.slice(begin.length + 1);
}

/** What a status text without a record of `requestId` says of it, by its head and its result lines (`FlowKind`). */
function resultOf(text: string, requestId: string): FlowState {
  const lines = tailOf(text);
  const result = (kind: string): string | null => resultLine(lines, kind, requestId);
  if (text.split('\n')[HEAD_LINES - 1] === `request ${requestId}`) return says('deployed');
  const failed = result('failed');
  if (failed !== null) return says('failed', null, failed || null);
  const running = result('running');
  if (running !== null || result('approved') !== null) return says('begun', null, running || null);
  const rejected = result('rejected');
  if (rejected !== null) {
    if (rejected.endsWith(USED)) return says('used');
    return says(WAITING.test(rejected) ? 'waiting' : 'rejected', null, rejected || null);
  }
  return says(lines.some((line) => line.startsWith('{')) ? 'other_release' : 'unnamed');
}

/** What a status text of the release target says of the release `requestId` at `now`. */
export function reportOf(
  text: string,
  requestId: string,
  now: number,
): { readonly records: Records; readonly flow: FlowState } {
  const records = parseRollout(text, requestId);
  const told = records.rows.length === 0 && records.lost === 0 ? resultOf(text, requestId) : flowOf(records);
  const stuck = told.kind === 'unclear' ? resultLine(tailOf(text), 'running', requestId) : null;
  const flow = stuck ? says('stuck', null, stuck) : told;
  const old = now - parseStatus(text).time > STALE_MS;
  return { records, flow: old && GOING_ON.includes(flow.kind) ? { ...flow, kind: 'stale' } : flow };
}

/** The rollout of the pull request's ordered release as last read. */
export interface Rollout {
  readonly requestId: string;
  /** The bound target, null while the hub names none or its record does not open here. */
  readonly target: DeployTarget | null;
  /** The highest mailbox `seq` read. */
  readonly seq: number;
  /** More entries exist than the reads followed: a newer status may be among them. */
  readonly cut: boolean;
  /** The device's newest verified status; its time is when the records were reported. */
  readonly status: StatusView | null;
  /** That status is older than the newest approval, so the target did not count that one in it. */
  readonly beforeApproval: boolean;
  readonly records: Records;
  readonly flow: FlowState;
}

/** Whether the target said its last word on the release, so the page need not read again. */
export const isOver = (rollout: Rollout): boolean => OVER.includes(rollout.flow.kind) && !rollout.cut;

/** The newest ordered request of the pull request and the ID of the target an operator bound, null when the hub names
 *  none (an older hub names none either). */
async function orderedOf(
  context: TasksContext,
  wg: string,
  number: number,
): Promise<{ readonly ordered: ApprovalRequest | undefined; readonly bound: string | null }> {
  const query = new URLSearchParams({ repo: RELEASE_REPOSITORY, number: String(number) });
  const answer = await context.client.request(
    'GET',
    `/v1/workgroups/${encodeURIComponent(wg)}/release-approvals?${query.toString()}`,
  );
  const bound = isPlainObject(answer) ? (answer.target ?? null) : null;
  if (!isPlainObject(answer) || !Array.isArray(answer.requests) || !(bound === null || isUuid7(bound))) {
    throw new HubError('unavailable', 200);
  }
  // the hub answers the newest request first
  const own = answer.requests.map(approvalOf).filter((item) => item.pull === number);
  return { ordered: own.find((item) => item.state === 'ordered'), bound };
}

/** The rollout of the newest ordered release request of pull request `number` in `wg`, or null while none is ordered.
 *  `before` is the last read, continued when it is of the same request and target. */
export async function readRollout(
  context: TasksContext,
  org: string,
  wg: string,
  number: number,
  before: Rollout | null,
): Promise<Rollout | null> {
  const { ordered, bound } = await orderedOf(context, wg, number);
  if (ordered === undefined) return null;
  const { requestId } = ordered;
  const records = { rows: [], lost: 0 };
  const nothing = { requestId, target: null, seq: 0, cut: false, status: null, beforeApproval: false, records };
  if (bound === null) return { ...nothing, flow: says('unbound') };
  const known = before?.requestId === requestId && before.target?.id === bound ? before : null;
  const target = known?.target ?? (await loadTarget(context, org, wg, bound));
  if (target.secret === null || !isRelease(target.secret.repository, target.secret.target)) {
    return { ...nothing, flow: says('unopened') };
  }
  const { entries, cut } = await readEntries(context, target.id, known?.seq ?? 0);
  const status = (await newestStatus(target, entries)) ?? known?.status ?? null;
  const report =
    status === null ? { records, flow: says('unreported') } : reportOf(status.text, requestId, context.now());
  const beforeApproval = status !== null && ordered.approvals.some(({ at }) => Date.parse(at) > status.status.time);
  const seq = entries.at(-1)?.seq ?? known?.seq ?? 0;
  return { requestId, target, seq, cut, status, beforeApproval, ...report };
}
