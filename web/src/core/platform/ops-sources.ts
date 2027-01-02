// The operations sources (06-web.md section 7.7, ADR-4755): `GET /v1/platform/ops-sources`, the registered sources
// with their stored results, for platform admins only.
//
// The hub stores the colour of a result. Here a result only ever loses it: from the moment its `stale_at` passes, or
// when it has none, it is grey (`shownResult`), so an old or a missing result is never green. Every time here stays
// exactly the hub's, and so is the time it is compared with (`hub-clock.ts`): a colour never holds too long, whatever
// this browser's clock says and whenever it is set.
import { parseTime } from '../encoding/time';
import { HubError, type SignedClient } from '../net/signedFetch';
import { isRecord } from '../registry';
import { type HubClock, moment } from './hub-clock';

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

/** One test of a run of the live tests, as its report named it. */
export interface SingleTest {
  readonly name: string;
  readonly group: string;
  readonly durationMs: number;
}

export interface OpsResult {
  readonly kind: ResultKind;
  readonly state: ResultState;
  readonly colour: Colour;
  /** The measured values of the kind, each absent where it was not measured. */
  readonly value: Readonly<Record<string, unknown>>;
  /** The single tests of a run, both empty where its report named none. */
  readonly failedTests: readonly SingleTest[];
  readonly passedTests: readonly SingleTest[];
  /** When it was measured, as the hub dated it (Unix ms); null for a result that never came. */
  readonly measuredAt: number | null;
  /** Until when its colour holds, as the hub dated it; null for a result that never came. */
  readonly staleAt: number | null;
}

export interface OpsSource {
  readonly id: string;
  readonly name: string;
  readonly retired: boolean;
  readonly items: readonly OpsResult[];
}

export interface OpsSources {
  /** What every time of the answer is compared with. */
  readonly clock: HubClock;
  /** The sources with their results in the order of the hub. */
  readonly sources: readonly OpsSource[];
}

const isOneOf = <T extends string>(set: readonly T[], value: unknown): value is T =>
  (set as readonly unknown[]).includes(value);

const refuse = (): never => {
  throw new HubError('unavailable', 200);
};

function timeOf(value: unknown): number {
  try {
    return parseTime(value);
  } catch {
    return refuse();
  }
}

const timeOrNull = (value: unknown): number | null => (value === null ? null : timeOf(value));

function singleTests(raw: unknown): readonly SingleTest[] {
  if (raw === undefined) return [];
  if (!Array.isArray(raw)) return refuse();
  return raw.map((test: unknown) => {
    if (
      !isRecord(test) ||
      typeof test.name !== 'string' ||
      typeof test.group !== 'string' ||
      typeof test.duration_ms !== 'number'
    )
      return refuse();
    return { name: test.name, group: test.group, durationMs: test.duration_ms };
  });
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
    failedTests: singleTests(raw.value.failed_tests),
    passedTests: singleTests(raw.value.passed_tests),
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

/** The sources as the hub answers them now (`unavailable` for a malformed answer). */
export async function readOpsSources(client: Client): Promise<OpsSources> {
  const asked = moment();
  const answer = await client.request('GET', '/v1/platform/ops-sources');
  if (!isRecord(answer) || !Array.isArray(answer.sources)) return refuse();
  return { clock: { asOf: timeOf(answer.as_of), asked }, sources: answer.sources.map(source) };
}

/** The state and colour of a result at `now` of the hub (module comment): out of date once `stale_at` has passed;
 *  without a `stale_at` never better than grey. */
export function shownResult(item: OpsResult, now: number): { readonly state: ResultState; readonly colour: Colour } {
  if (item.staleAt === null) return { state: item.state, colour: 'grey' };
  return now < item.staleAt ? { state: item.state, colour: item.colour } : { state: OUTDATED, colour: 'grey' };
}

/** When the first of `ends` after `now` comes, null without one: the moment a result turns grey. */
export function nextEnd(ends: readonly number[], now: number): number | null {
  const later = ends.filter((end) => end > now);
  return later.length === 0 ? null : Math.min(...later);
}
