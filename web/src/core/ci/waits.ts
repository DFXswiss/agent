// The checks of a task that wait for a device in the hub's own queue (contracts/changes/CI-WAITS.md): `waiting` and
// its fields beside it of `GET /v1/tasks/{task}/ci-runs`. No event tells of such a check before a device has it, and its
// check run is public and says nothing about the devices, so the reason of each device stands here alone.
//
// - `readCiWaits`: one page of the list as the hub keeps it now, ten checks in the order of the queue, of one run alone or
//   of the whole task. It stands beside the page of the runs, so the smallest one of these is read. A hub before CI-WAITS
//   names none, and refuses the parameters of the list;
// - `waitGroups`: the checks of one run that wait since the same time for the same reason as one entry, in the order of
//   the queue.
import { type Check, integer, matches, nullable, oneOf, pattern, time, uuid } from '../chat/shape';
import { HubError } from '../net/signedFetch';
import type { ListPage } from '../org/pages';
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
  /** Null: the hub keeps no reason now, as before its first round or after a device gave it back. */
  readonly why: WaitWhy | null;
  readonly since: string | null;
  readonly devices: readonly WaitDevice[];
}

/** A check of a run stands in the queue once. */
export const waitKey = ({ run, check }: CiWait): string => `${run} ${check}`;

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

const cursor = nullable(uuid);

/** One page of the checks of `task` that wait for a device now, those of `run` alone where it names one, behind the
 *  cursor `before` (module comment). */
export async function readCiWaits(
  context: TasksContext,
  task: string,
  run: string | null,
  before: string | null,
): Promise<ListPage<CiWait>> {
  const query = new URLSearchParams({ limit: '1', events: '1' });
  if (run !== null) query.set('waiting_run', run);
  if (before !== null) query.set('waiting_before', before);
  const path = `/v1/tasks/${encodeURIComponent(task)}/ci-runs?${query.toString()}`;
  let answer: unknown;
  try {
    answer = await context.client.request('GET', path);
  } catch (failure) {
    // without a cursor only the parameter `waiting_run` can be refused, by a hub that does not know it
    if (before !== null || run === null || !(failure instanceof HubError) || failure.code !== 'request_invalid')
      throw failure;
    answer = {};
  }
  if (!isRecord(answer)) throw new HubError('unavailable', 200);
  const { waiting = [], waiting_next_before: next = null } = answer;
  if (!Array.isArray(waiting) || !waiting.every((item) => matches(item, SHAPE)) || !cursor(next))
    throw new HubError('unavailable', 200);
  return { rows: waiting as unknown as CiWait[], nextBefore: next as string | null, truncated: false };
}

/** The checks of one run that wait since the same time for the same reason. */
export interface WaitGroup {
  readonly id: string;
  /** The first of them: what they all share is read from it. */
  readonly first: CiWait;
  readonly checks: readonly CiWait[];
}

export function waitGroups(waiting: readonly CiWait[]): readonly WaitGroup[] {
  const groups = new Map<string, CiWait[]>();
  for (const wait of waiting) {
    const devices = wait.devices.map((of) => [of.device_id, of.reason]);
    const id = JSON.stringify([wait.run, wait.asked_at, wait.why, wait.since, devices]);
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
