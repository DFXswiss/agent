// The operations sources (06-web.md section 7.7, ADR-4755): `GET /v1/platform/ops-sources`, the registered sources
// with their stored results, for platform admins only.
//
// The hub stores the colour of a result. Here a result only ever loses it: from the moment its `stale_at` passes, or
// when it has none, it is grey (`shownResult`), so an old or a missing result is never green.
import { parseTime } from '../encoding/time';
import { HubError, type SignedClient } from '../net/signedFetch';
import { isRecord } from '../registry';

type Client = Pick<SignedClient, 'request'>;

export const COLOURS = ['green', 'yellow', 'red', 'grey'] as const;
export type Colour = (typeof COLOURS)[number];

/** What is measured of a source, in the order of the hub. */
export const RESULT_KINDS = ['hub', 'postgres', 'tunnel', 'backup', 'host', 'log_access', 'live_tests'] as const;
export type ResultKind = (typeof RESULT_KINDS)[number];

/** The states of a result (`contracts/api/platform-ops-sources.response.json`). */
export const RESULT_STATES = [
  'not_reported',
  'outdated',
  'stale',
  'ok',
  'unreachable',
  'unknown',
  'failing',
  'not_measured',
  'degraded',
  'failed',
  'high',
  'full',
  'passed',
  'not_checked',
] as const;
export type ResultState = (typeof RESULT_STATES)[number];

/** The state of a result whose `stale_at` has passed, as the hub stores it too. */
export const OUTDATED: ResultState = 'outdated';

export interface OpsResult {
  readonly kind: ResultKind;
  readonly state: ResultState;
  readonly colour: Colour;
  /** The measured values of the kind, each absent where it was not measured. */
  readonly value: Readonly<Record<string, unknown>>;
  /** Unix milliseconds; null for a result that never came. */
  readonly measuredAt: number | null;
  readonly staleAt: number | null;
}

export interface OpsSource {
  readonly id: string;
  readonly name: string;
  readonly retired: boolean;
  readonly items: readonly OpsResult[];
}

const isOneOf = <T extends string>(set: readonly T[], value: unknown): value is T =>
  (set as readonly unknown[]).includes(value);

const refuse = (): never => {
  throw new HubError('unavailable', 200);
};

function timeOrNull(value: unknown): number | null {
  if (value === null) return null;
  try {
    return parseTime(value);
  } catch {
    return refuse();
  }
}

function result(raw: unknown): OpsResult {
  if (
    !isRecord(raw) ||
    !isOneOf(RESULT_KINDS, raw.kind) ||
    !isOneOf(RESULT_STATES, raw.state) ||
    !isOneOf(COLOURS, raw.colour) ||
    !isRecord(raw.value)
  )
    return refuse();
  return {
    kind: raw.kind,
    state: raw.state,
    colour: raw.colour,
    value: raw.value,
    measuredAt: timeOrNull(raw.measured_at),
    staleAt: timeOrNull(raw.stale_at),
  };
}

function source(raw: unknown): OpsSource {
  if (!isRecord(raw) || typeof raw.id !== 'string' || typeof raw.name !== 'string' || !Array.isArray(raw.items))
    return refuse();
  const retired = timeOrNull(raw.retired_at) !== null;
  return { id: raw.id, name: raw.name, retired, items: raw.items.map(result) };
}

/** The sources with their results in the order of the hub (`unavailable` for a malformed answer). */
export async function readOpsSources(client: Client): Promise<readonly OpsSource[]> {
  const answer = await client.request('GET', '/v1/platform/ops-sources');
  if (!isRecord(answer) || !Array.isArray(answer.sources)) return refuse();
  return answer.sources.map(source);
}

/** The state and colour of a result at `now` (module comment): out of date once `stale_at` has passed; without a
 *  `stale_at` never better than grey. */
export function shownResult(item: OpsResult, now: number): { readonly state: ResultState; readonly colour: Colour } {
  if (item.staleAt === null) return { state: item.state, colour: 'grey' };
  return now < item.staleAt ? { state: item.state, colour: item.colour } : { state: OUTDATED, colour: 'grey' };
}

/** How long before the end of a result the list is read once more. */
export const LEAD_MS = 10_000;

/** When the first of `ends` after `now` comes, null without one: the moment a result turns grey. */
export function nextEnd(ends: readonly number[], now: number): number | null {
  const later = ends.filter((end) => end > now);
  return later.length === 0 ? null : Math.min(...later);
}

/** When the list is read again without a frame after a read at `readAt`: `LEAD_MS` before the first end that comes, or
 *  at that end where the read was already closer to it. So each end brings at most two reads, and none after it. */
export function nextRead(ends: readonly number[], readAt: number): number | null {
  return nextEnd(
    ends.map((end) => (end - LEAD_MS > readAt ? end - LEAD_MS : end)),
    readAt,
  );
}
