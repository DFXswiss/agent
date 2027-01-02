// The measuring runs of an organization (ADR-2852; twin of `agent_platform.measuring`): each measures every test run and
// every endpoint of a repository's develop. The hub plans, counts and judges them; this module checks the form of an
// answer and computes no figure.
//
// - `rereadRuns`: the pages of `loadRuns` a shown list needs to be current.
// - `loadRuns`: `GET /v1/orgs/{org}/measuring-runs` - one page of runs, the newest first, the repositories a run can be
//   started for, the setting, without which no run starts, the newest nights without a run, and the rows of develop that
//   are about to be too old and need a person.
// - `loadNights`: the same read, one page of the nights in which a measured repository got no run, with the reason,
//   the newest or the oldest first.
// - `loadGivenUp`: the same read, one page of the rows that need a person, the first too old first.
// - `startRuns`: `POST /v1/orgs/{org}/measuring-runs` - one repository or every one; a run under way is joined.
// - `stopRun`: `POST …/measuring-runs/{id}/stop`; `saveSetting`: `PUT /v1/orgs/{org}/measuring-setting`.
//
// The writes are for the administrators of the organization; the hub refuses everyone else.
import { isUuid7 } from '../encoding/ids';
import { type HubView, readViewed } from '../lists/view';
import { isRecord } from '../registry';
import type { TasksContext } from '../tasks/pull';
import { isDay } from '../work/days';

export const RUN_STATES = ['listing', 'measuring', 'entering', 'publishing', 'done', 'failed', 'stopped'] as const;
export type RunState = (typeof RUN_STATES)[number];
/** The states of a run that goes on. */
export const UNDER_WAY: ReadonlySet<RunState> = new Set(['listing', 'measuring', 'entering', 'publishing']);
/** Free memory of every device while nobody chose another share, as in the agent tool. */
export const FREE_PERCENT = 30;
export const FREE_PERCENT_MAX = 90;
/** How many of the runs' VMs run at the same time, with how many cores, and how many hours before a row of develop is
 *  too old the hub renews it: by the hub's name of each number the value it begins with, as the hub sets it by itself,
 *  and the least and the largest one it takes. A run may need a VM of 16 cores, so fewer in all would leave its rows
 *  unmeasured. */
export const BOUNDS = {
  device_vms: { first: 2, min: 1, max: 4 },
  device_cores: { first: 4, min: 1, max: 6 },
  total_vms: { first: 8, min: 1, max: 32 },
  total_cores: { first: 24, min: 16, max: 64 },
  renew_hours: { first: 24, min: 4, max: 48 },
} as const;
export type Bound = keyof typeof BOUNDS;
export const BOUND_NAMES = Object.keys(BOUNDS) as readonly Bound[];

/** A repository by its name, or by its alias while the hub knows no more; one of both is there. */
export interface Measured {
  readonly repo: string | null;
  readonly alias: string | null;
}

/** A run under way that stands still: since when nothing moved it, when the hub noticed, and why as far as it knew then.
 *  The hub reads the reason that one time, so it says nothing about a later moment. */
export interface Standstill {
  readonly since: string;
  readonly at: string;
  readonly reason: string;
}

/** A run under way whose standstill the hub cannot write: since when it fails, and the code of the error. */
export interface StandsFailure {
  readonly since: string;
  readonly reason: string;
}

/** The repository whose source GitHub refused for good, and the code of that refusal. */
export interface Lacking extends Measured {
  readonly reason: string;
}

export interface Run extends Measured {
  readonly id: string;
  readonly head: string;
  /** The night the hub's clock started it for, null for a start by hand; null as `startedBy` as well for a run the hub
   *  started to renew rows before they are too old. */
  readonly night: string | null;
  readonly startedBy: string | null;
  readonly state: RunState;
  readonly reason: string | null;
  readonly stoppedBy: string | null;
  /** The number of the pull request with the results. */
  readonly number: number | null;
  readonly createdAt: string;
  readonly endedAt: string | null;
  /** Null while it moves, once it ended, and from a hub that names none. */
  readonly stands: Standstill | null;
  /** Null while the hub can write it, once the run ended, and from a hub that names none. */
  readonly standsFailed: StandsFailure | null;
  /** Null for a run that got every source, and from a hub that names none. */
  readonly lacks: Lacking | null;
  readonly vms: Readonly<Record<'waiting' | 'placed' | 'done' | 'unfinished', number>>;
  readonly rows: Readonly<Record<'total' | 'passed' | 'failed', number>>;
}

/** A night (the calendar day in Zurich) that passed without a run of a measured repository, and the hub's reason. */
export interface Night extends Measured {
  readonly id: string;
  readonly night: string;
  readonly reason: string;
}

export interface NightPage {
  readonly nights: readonly Night[];
  readonly next: string | null;
  readonly repositories: readonly Measured[];
  /** Whether the hub took the order asked for; absent when none was. */
  readonly viewed?: boolean;
}

export interface Setting {
  readonly taskId: string;
  readonly freePercent: number;
  readonly bounds: Readonly<Record<Bound, number>>;
}

export const LISTS = ['test-results', 'response-times'] as const;

/** The reason of a row whose new result waits in an open pull request for its merge. */
export const TO_MERGE = 'to_merge';

/** A row of develop that needs a person: when it is too old, and either `TO_MERGE` or how many runs tried to renew it
 *  and why the last one failed. */
export interface GivenUpRow extends Measured {
  readonly list: (typeof LISTS)[number];
  readonly entry: string;
  readonly dueAt: string;
  readonly tries: number;
  readonly reason: string;
  /** The open pull request with the new result. */
  readonly number: number | null;
}

/** How many such rows there are, and the first ones that are too old. */
export interface GivenUp {
  readonly total: number;
  readonly rows: readonly GivenUpRow[];
}

/** One page of them; `next` is the place of the page after it. */
export interface GivenUpPage extends GivenUp {
  readonly next: string | null;
}

export interface RunPage {
  readonly runs: readonly Run[];
  readonly next: string | null;
  readonly repositories: readonly Measured[];
  readonly setting: Setting | null;
  /** The newest nights without a run. */
  readonly nights: readonly Night[];
  /** Whether the hub has more of them. */
  readonly moreNights: boolean;
  readonly givenUp: GivenUp;
}

/** What a start gave for one repository: the run that began, the one under way (`joined`), or why there is none. */
export interface Start extends Measured {
  readonly id: string | null;
  readonly joined: boolean;
  readonly reason: string | null;
}

/** A refused answer: the hub sent something outside the API form. */
export class MeasuringError extends Error {
  constructor(readonly code: string) {
    super(code);
    this.name = 'MeasuringError';
  }
}

function invalid(): never {
  throw new MeasuringError('response_invalid');
}

type Json = Readonly<Record<string, unknown>>;

const record = (value: unknown): Json => (isRecord(value) ? value : invalid());
const list = (value: unknown): readonly unknown[] => (Array.isArray(value) ? value : invalid());
const str = (value: unknown): string => (typeof value === 'string' ? value : invalid());
const uuid = (value: unknown): string => (isUuid7(value) ? (value as string) : invalid());
const day = (value: unknown): string => (isDay(value) ? value : invalid());
const flag = (value: unknown): boolean => (typeof value === 'boolean' ? value : invalid());
const count = (value: unknown): number =>
  typeof value === 'number' && Number.isInteger(value) && value >= 0 ? value : invalid();
const orNull = <T>(value: unknown, read: (value: unknown) => T): T | null => (value === null ? null : read(value));

function counts<K extends string>(value: unknown, names: readonly K[]): Record<K, number> {
  const found = record(value);
  return Object.fromEntries(names.map((name) => [name, count(found[name])])) as Record<K, number>;
}

function measured(found: Json): Measured {
  const named = { repo: orNull(found.repo, str), alias: orNull(found.alias, str) };
  return named.repo === null && named.alias === null ? invalid() : named;
}

function standstill(value: unknown): Standstill {
  const found = record(value);
  return { since: str(found.since), at: str(found.at), reason: str(found.reason) };
}

function standsFailure(value: unknown): StandsFailure {
  const found = record(value);
  return { since: str(found.since), reason: str(found.reason) };
}

function lacking(value: unknown): Lacking {
  const found = record(value);
  return { ...measured(found), reason: str(found.reason) };
}

function run(value: unknown): Run {
  const found = record(value);
  const state = RUN_STATES.find((name) => name === found.state);
  return {
    ...measured(found),
    id: uuid(found.id),
    head: str(found.head),
    night: orNull(found.night, str),
    startedBy: orNull(found.started_by, str),
    state: state ?? invalid(),
    reason: orNull(found.reason, str),
    stoppedBy: orNull(found.stopped_by, str),
    number: orNull(found.number, count),
    createdAt: str(found.created_at),
    endedAt: orNull(found.ended_at, str),
    stands: orNull(found.stands ?? null, standstill),
    standsFailed: orNull(found.stands_failed ?? null, standsFailure),
    lacks: orNull(found.lacks ?? null, lacking),
    vms: counts(found.vms, ['waiting', 'placed', 'done', 'unfinished']),
    rows: counts(found.rows, ['total', 'passed', 'failed']),
  };
}

/** A hub from before the renewal names no hours; the ones it will begin with stand for them. */
function setting(value: unknown): Setting {
  const found = { renew_hours: BOUNDS.renew_hours.first, ...record(value) } as Json;
  return { taskId: uuid(found.task_id), freePercent: count(found.free_percent), bounds: counts(found, BOUND_NAMES) };
}

/** The rows that need a person of an answer; a hub from before the renewal names none. */
function givenUp(value: unknown): GivenUp {
  const found = record(value ?? { total: 0, rows: [] });
  const rows = list(found.rows).map((item): GivenUpRow => {
    const row = record(item);
    return {
      ...measured(row),
      list: LISTS.find((name) => name === row.list) ?? invalid(),
      entry: str(row.entry),
      dueAt: str(row.due_at),
      tries: count(row.tries),
      reason: str(row.reason),
      number: orNull(row.number, count),
    };
  });
  return { total: count(found.total), rows };
}

/** The name a repository is started by: `owner/name`, else its alias (one of both is there, `measured`). */
export const nameOf = (found: Measured): string => (found.repo ?? found.alias)!;

const path = (org: string): string => `/v1/orgs/${encodeURIComponent(org)}/measuring-runs`;

/** The nights of an answer and the place of the next page; a hub from before them names none. */
function nightsOf(body: Json): NightPage {
  return {
    nights: list(body.nights ?? []).map((value) => {
      const found = record(value);
      return { ...measured(found), id: uuid(found.id), night: day(found.night), reason: str(found.reason) };
    }),
    next: orNull(body.next_nights_before ?? null, uuid),
    repositories: list(body.repositories).map((item) => measured(record(item))),
  };
}

/** One page of runs; `before` is the `next` of the page before. */
export async function loadRuns(context: TasksContext, org: string, before?: string): Promise<RunPage> {
  const query = before === undefined ? '' : `?${new URLSearchParams({ before }).toString()}`;
  const body = record(await context.client.request('GET', `${path(org)}${query}`));
  const { nights, next, repositories } = nightsOf(body);
  return {
    runs: list(body.runs).map(run),
    next: orNull(body.next_before, uuid),
    repositories,
    setting: orNull(body.setting, setting),
    nights,
    moreNights: next !== null,
    givenUp: givenUp(body.given_up),
  };
}

/** One page of the nights without a run in the order of `view`, without one the newest first; `before` is the `next` of
 *  the page before in the same order. A hub from before the orders is read without one (`readViewed`). */
export function loadNights(
  context: TasksContext,
  org: string,
  before: string | null,
  view?: HubView,
): Promise<NightPage> {
  return readViewed(context.client, path(org), view, before, async (asked) => {
    const params = new URLSearchParams({
      ...(before !== null && { nights_before: before }),
      ...(asked !== null && { nights_sort: asked.sort }),
    }).toString();
    return nightsOf(record(await context.client.request('GET', `${path(org)}${params === '' ? '' : `?${params}`}`)));
  });
}

/** One page of the rows that need a person; `from` is the `next` of the page before. */
export async function loadGivenUp(context: TasksContext, org: string, from: string | null): Promise<GivenUpPage> {
  const query = from === null ? '' : `?${new URLSearchParams({ given_from: from }).toString()}`;
  const body = record(await context.client.request('GET', `${path(org)}${query}`));
  const next = orNull(body.next_given_from ?? null, count);
  return { ...givenUp(body.given_up), next: next === null ? null : String(next) };
}

/** The newest page read again, with the pages after it as far as a run shown under way (`shown`) stands on one of them:
 *  an ended run changes no more, so only for such a run an older page is read again. */
export async function rereadRuns(context: TasksContext, org: string, shown: RunPage | null): Promise<RunPage> {
  const open = new Set((shown?.runs ?? []).filter((item) => UNDER_WAY.has(item.state)).map((item) => item.id));
  let read = await loadRuns(context, org);
  for (const item of read.runs) open.delete(item.id);
  while (open.size > 0 && read.next !== null) {
    const further = await loadRuns(context, org, read.next);
    for (const item of further.runs) open.delete(item.id);
    read = extended(read, further);
  }
  return read;
}

/** The runs shown after the newest page was read again: its rows as they are now, then the older ones shown before.
 *  Without a row in both there may be runs between the two, so only the newest page stays. */
export function refreshed(shown: RunPage, newest: RunPage): RunPage {
  const now = new Set(newest.runs.map((item) => item.id));
  const older = shown.runs.filter((item) => !now.has(item.id));
  if (older.length === shown.runs.length || older.length === 0) return newest;
  return { ...newest, runs: [...newest.runs, ...older], next: shown.next };
}

/** The runs shown with the page after them. */
export function extended(shown: RunPage, further: RunPage): RunPage {
  const known = new Set(shown.runs.map((item) => item.id));
  return { ...further, runs: [...shown.runs, ...further.runs.filter((item) => !known.has(item.id))] };
}

/** Starts a run of `repo` (`nameOf`), or of every measured repository with null. */
export async function startRuns(context: TasksContext, org: string, repo: string | null): Promise<readonly Start[]> {
  const body = record(await context.client.request('POST', path(org), { body: { repo } }));
  return list(body.runs).map((item) => {
    const found = record(item);
    return {
      ...measured(found),
      id: orNull(found.id, uuid),
      joined: flag(found.joined),
      reason: orNull(found.reason, str),
    };
  });
}

/** Stops a run; the results it has stay. */
export async function stopRun(context: TasksContext, org: string, id: string): Promise<void> {
  await context.client.request('POST', `${path(org)}/${encodeURIComponent(id)}/stop`, { body: {} });
}

/** The numbers of the setting by the hub's names: the share of each device's VM memory the VMs leave free, `BOUNDS`. */
export type Numbers = Readonly<Record<'free_percent' | Bound, number>>;

/** Names the task the runs' VMs belong to and the numbers a person changed: the hub keeps every other one as it is by
 *  then, whoever changed it meanwhile, and answers with the whole setting. */
export async function saveSetting(
  context: TasksContext,
  org: string,
  taskId: string,
  changed: Partial<Numbers>,
): Promise<Setting> {
  const target = `/v1/orgs/${encodeURIComponent(org)}/measuring-setting`;
  return setting(await context.client.request('PUT', target, { body: { task_id: taskId, ...changed } }));
}

/** The ID of a task from its address, also of a page below it, or from the ID itself, null when the text holds none.
 * The browser reads the address, so it is the task a click on it would open. */
export function taskIn(text: string): string | null {
  const said = text.trim();
  const address = URL.canParse(said) ? new URL(said) : null;
  if (address !== null && !/^https?:$/.test(address.protocol)) return null;
  const id = address === null ? said : (/^\/o\/[^/]+\/t\/([^/]+)/.exec(address.pathname)?.[1] ?? '');
  return isUuid7(id.toLowerCase()) ? id.toLowerCase() : null;
}
