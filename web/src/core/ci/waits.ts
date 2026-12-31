// The checks of a task that wait for a device in the hub's own queue (contracts/changes/CI-WAITS.md): `waiting` and
// `waiting_total` of `GET /v1/tasks/{task}/ci-runs`. No event tells of such a check before a device has it, and its
// check run is public and says nothing about the devices, so the reason of each device stands here alone.
//
// - `readCiWaits`: the list as the hub keeps it now, the same on every page of the runs, so the smallest page is read; a
//   hub before CI-WAITS names none;
// - `waitGroups`: the checks of one run that wait for the same reason as one entry, in the order of the queue.
import { type Check, count, integer, matches, nullable, oneOf, pattern, time, uuid } from '../chat/shape';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { TasksContext } from '../tasks/pull';

/** Why a check waits: no device may take it, it stands behind an earlier check, or other placements went first. */
export const WAIT_WHYS = ['room', 'queue', 'busy'] as const;
export type WaitWhy = (typeof WAIT_WHYS)[number];

/** The first point a device fails on, in the order the hub checks them. */
export const WAIT_REASONS = [
  'offline',
  'paused',
  'outside',
  'organization',
  'version',
  'credit',
  'refused',
  'feature',
  'size',
  'cpu',
  'memory',
  'disk',
] as const;
export type WaitReason = (typeof WAIT_REASONS)[number];

export interface WaitDevice {
  readonly device_id: string;
  readonly reason: WaitReason;
}

/** One check that waits for a device. */
export interface CiWait {
  /** The run its events will name. */
  readonly run: string;
  readonly repo: string;
  readonly number: number;
  readonly head_sha: string;
  readonly check: string;
  readonly cpus: number;
  readonly asked_at: string;
  /** Null: no round of the hub kept a reason yet. */
  readonly why: WaitWhy | null;
  readonly since: string | null;
  readonly devices: readonly WaitDevice[];
}

export interface CiWaits {
  /** The first of the queue, as many as the hub names. */
  readonly waiting: readonly CiWait[];
  /** How many checks of the task wait. */
  readonly total: number;
}

const DEVICE: Readonly<Record<keyof WaitDevice, Check>> = { device_id: uuid, reason: oneOf(...WAIT_REASONS) };

const SHAPE: Readonly<Record<keyof CiWait, Check>> = {
  run: uuid,
  repo: pattern(/^[A-Za-z0-9-]{1,39}\/[A-Za-z0-9._-]{1,100}$/),
  number: integer(1, 2147483647),
  head_sha: pattern(/^(?:[0-9a-f]{40}|[0-9a-f]{64})$/),
  check: pattern(/^[a-z0-9][a-z0-9_-]{0,39}$/),
  cpus: integer(1, 64),
  asked_at: time,
  why: nullable(oneOf(...WAIT_WHYS)),
  since: nullable(time),
  devices: (value) => Array.isArray(value) && value.every((device) => matches(device, DEVICE)),
};

/** The checks of `task` that wait for a device now (module comment). */
export async function readCiWaits(context: TasksContext, task: string): Promise<CiWaits> {
  const path = `/v1/tasks/${encodeURIComponent(task)}/ci-runs?limit=1&events=1`;
  const answer = await context.client.request('GET', path);
  if (!isRecord(answer)) throw new HubError('unavailable', 200);
  const { waiting = [], waiting_total: total = 0 } = answer;
  if (!Array.isArray(waiting) || !waiting.every((item) => matches(item, SHAPE)) || !count(total))
    throw new HubError('unavailable', 200);
  return { waiting: waiting as unknown as readonly CiWait[], total: total as number };
}

/** The checks of one run that wait for the same reason. */
export interface WaitGroup {
  readonly id: string;
  /** The first of them: what they all share is read from it. */
  readonly first: CiWait;
  readonly checks: readonly CiWait[];
}

export function waitGroups(waiting: readonly CiWait[]): readonly WaitGroup[] {
  const groups = new Map<string, CiWait[]>();
  for (const wait of waiting) {
    const id = JSON.stringify([wait.run, wait.why, wait.since, wait.devices.map((of) => [of.device_id, of.reason])]);
    const found = groups.get(id);
    if (found === undefined) groups.set(id, [wait]);
    else found.push(wait);
  }
  return [...groups].map(([id, checks]) => ({ id, first: checks[0]!, checks }));
}

/** The devices of a wait by their reason, in the order the hub checks the points. */
export function byReason(devices: readonly WaitDevice[]): readonly (readonly [WaitReason, readonly string[]])[] {
  return WAIT_REASONS.map(
    (reason) => [reason, devices.filter((of) => of.reason === reason).map((of) => of.device_id)] as const,
  ).filter(([, ids]) => ids.length > 0);
}
