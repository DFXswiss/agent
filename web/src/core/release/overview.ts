// What the release pull request `staging` -> `main` of DFXswiss/agent brings, as the hub answers it, and the one
// function that decides whether its page offers the approval (ADR-1821 section 12).
//
// - `loadOverview`: `GET /v1/workgroups/{wg}/release-overview?repo=&number=` in its strict form, from the Agent API
//   alone. The hub answers what it read of exactly the current head and the current head of `main`, or nothing
//   (`brings` null) - never what belongs to another head.
// - `lockOf`: exactly one reason why the approval is locked, null when it is offered: first what only the page knows (a
//   closed pull request, an expired proposal, no overview, a proposal of another head or base), then the hub's own
//   `lock`, which `POST release-approvals` refuses with as well. Only the locks of the checks (`CHECK_LOCKS`) give way,
//   only where the hub says that this person may except them (`exception`: an admin of the organization, no check
//   GitHub itself requires), and only to an exception that names every check the hub holds open for this head, none in a
//   worse state than the person saw (`covers`); where the person may not, the hub's reason for that is the one shown.
import { isPlainObject } from '../encoding/json';
import { HubError } from '../net/signedFetch';
import type { RequestsContext } from '../requests/client';
import { RELEASE_REPOSITORY } from './releaseText';

type Context = Pick<RequestsContext, 'client'>;
const invalid = (): never => {
  throw new HubError('unavailable', 200);
};

/** The states of a check, the worst first. */
export const CHECK_STATES = ['failed', 'missing', 'running', 'skipped', 'passed'] as const;
export type CheckState = (typeof CHECK_STATES)[number];
export const CHECKS_STATES = ['unread', 'running', 'missing', 'unclear', 'red', 'green'] as const;
export type ChecksState = (typeof CHECKS_STATES)[number];
export const SERIES = ['hub', 'runner'] as const;

/** Why the asking person can give no exception for the open checks. */
export const EXCEPTION_REASONS = ['exception_not_admin', 'github_rules_unread', 'github_requires_checks'] as const;
export type ExceptionReason = (typeof EXCEPTION_REASONS)[number];

/** Whether the asking person may except the open checks: `reason` null, or why not. */
export interface Exceptable {
  readonly reason: ExceptionReason | null;
  /** The checks GitHub itself requires (`github_requires_checks`), else none. */
  readonly checks: readonly string[];
}

/** One check of the head; `run` is GitHub's ID of the check run, null for a commit status and a missing check. */
export interface ReleaseCheck {
  readonly name: string;
  readonly state: CheckState;
  readonly run: number | null;
}

export interface ReleasePullItem {
  readonly number: number;
  /** The title the hub keeps, null for a pull request it does not keep. */
  readonly title: string | null;
}

/** One migration `main` does not have yet. */
export interface Migration {
  readonly series: string;
  readonly name: string;
}

/** What the hub read of exactly the head and base of the overview. */
export interface Brings {
  readonly readAt: string;
  readonly pulls: readonly ReleasePullItem[];
  readonly pullsTotal: number;
  readonly migrations: readonly Migration[];
  readonly switches: readonly string[];
}

export interface ReleaseOverview {
  readonly head: string;
  readonly base: string | null;
  readonly brings: Brings | null;
  readonly checks: readonly ReleaseCheck[];
  readonly checksState: ChecksState;
  /** The checks an exception must name, all of them: the failed, missing and running ones, or the skipped ones where no
   *  other check is open (GitHub takes a skipped check as passed). */
  readonly open: readonly string[];
  /** Null when something else than these checks holds the release. */
  readonly exception: Exceptable | null;
  /** The hub's one reason why the release takes no approval now, null for none. */
  readonly lock: string | null;
}

const SHA = /^[0-9a-f]{40}$/;
const CODE = /^[a-z_]{1,40}$/;
const TIME = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$/;
const count = (value: unknown, least: number): value is number =>
  Number.isSafeInteger(value) && (value as number) >= least;
const text = (value: unknown): string => (typeof value === 'string' && value !== '' ? value : invalid());
const listOf = <T>(value: unknown, item: (entry: unknown) => T): T[] =>
  Array.isArray(value) ? value.map(item) : invalid();

function pullOf(value: unknown): ReleasePullItem {
  if (!isPlainObject(value) || !count(value.number, 1)) return invalid();
  if (value.title !== null && typeof value.title !== 'string') return invalid();
  return { number: value.number, title: value.title };
}

function migrationsOf(value: unknown): Migration[] {
  return listOf(value, (entry) => {
    if (!isPlainObject(entry) || !(SERIES as readonly unknown[]).includes(entry.series)) return invalid();
    return listOf(entry.names, text).map((name) => ({ series: entry.series as string, name }));
  }).flat();
}

function checkOf(value: unknown): ReleaseCheck {
  if (!isPlainObject(value) || !(CHECK_STATES as readonly unknown[]).includes(value.state)) return invalid();
  if (value.run !== null && !count(value.run, 1)) return invalid();
  return { name: text(value.name), state: value.state as CheckState, run: value.run };
}

function exceptableOf(value: unknown): Exceptable | null {
  if (value === null) return null;
  if (!isPlainObject(value)) return invalid();
  if (value.reason !== null && !(EXCEPTION_REASONS as readonly unknown[]).includes(value.reason)) return invalid();
  return { reason: value.reason as ExceptionReason | null, checks: listOf(value.checks, text) };
}

/** What the hub read of the pair, null while it read nothing: all five fields or none. */
function bringsOf(value: Record<string, unknown>): Brings | null {
  const { read_at: readAt, pulls, pulls_total: total, migrations, switches } = value;
  if (readAt === null) {
    return [pulls, total, migrations, switches].every((field) => field === null) ? null : invalid();
  }
  if (typeof readAt !== 'string' || !TIME.test(readAt)) return invalid();
  const listed = listOf(pulls, pullOf);
  if (!count(total, listed.length)) return invalid();
  return {
    readAt,
    pulls: listed,
    pullsTotal: total,
    migrations: migrationsOf(migrations),
    switches: listOf(switches, text),
  };
}

/** The strict form of the hub's answer for pull request `number`; `unavailable` for any other form. */
export function overviewOf(value: unknown, number: number): ReleaseOverview {
  if (!isPlainObject(value) || value.pull !== number) return invalid();
  const { head, base, lock, checks_state: state } = value;
  if (typeof head !== 'string' || !SHA.test(head)) return invalid();
  if (base !== null && (typeof base !== 'string' || !SHA.test(base))) return invalid();
  if (lock !== null && (typeof lock !== 'string' || !CODE.test(lock))) return invalid();
  if (!(CHECKS_STATES as readonly unknown[]).includes(state)) return invalid();
  return {
    head,
    base,
    brings: bringsOf(value),
    checks: listOf(value.checks, checkOf),
    checksState: state as ChecksState,
    open: listOf(value.open, text),
    exception: exceptableOf(value.exception),
    lock,
  };
}

export async function loadOverview(context: Context, wg: string, number: number): Promise<ReleaseOverview> {
  const query = new URLSearchParams({ repo: RELEASE_REPOSITORY, number: String(number) });
  const path = `/v1/workgroups/${encodeURIComponent(wg)}/release-overview?${query.toString()}`;
  return overviewOf(await context.client.request('GET', path), number);
}

/** GitHub's page of a check run. */
export const checkUrl = (run: number): string => `https://github.com/${RELEASE_REPOSITORY}/runs/${run}`;

/** One excepted check with the state the page showed, as `POST release-approvals` takes it. */
export type ExceptedCheck = Pick<ReleaseCheck, 'name' | 'state'>;

/** The checks a person saw when they ticked the box, for exactly one head. */
export interface Exception {
  readonly head: string;
  readonly checks: readonly ExceptedCheck[];
}

/** The checks an exception must name now, each with its state. */
export const openChecks = (overview: ReleaseOverview): ExceptedCheck[] =>
  overview.checks.filter((check) => overview.open.includes(check.name)).map(({ name, state }) => ({ name, state }));

/** `now` is the check the person saw, in the same state or a better one (the order of `CHECK_STATES`). */
const stillSeen = (now: ExceptedCheck, seen: readonly ExceptedCheck[]): boolean =>
  seen.some((item) => item.name === now.name && CHECK_STATES.indexOf(now.state) >= CHECK_STATES.indexOf(item.state));

/** Whether the person may give an exception now and `exception` names every check that is open now, for exactly this
 *  head: a further open check, one that got worse since (a running one that failed), a new head or a lost right takes
 *  the tick away; one that passed or runs again since does not. */
export function covers(exception: Exception | null, overview: ReleaseOverview): boolean {
  if (exception === null || overview.exception?.reason !== null || exception.head !== overview.head) return false;
  const open = openChecks(overview);
  return (
    open.length > 0 && open.length === overview.open.length && open.every((now) => stillSeen(now, exception.checks))
  );
}

/** The page has read no overview: still reading, or the read failed. */
export const UNREAD_OVERVIEW = 'overview_unread';
/** The hub's locks that an exception may lift. */
export const CHECK_LOCKS: readonly string[] = ['checks_red', 'checks_missing', 'checks_running'];

/** The one reason why the approval of a proposal is locked, null when it is offered (module comment). */
export function lockOf(input: {
  readonly open: boolean;
  readonly expired: boolean;
  /** The commits the device's proposal names. */
  readonly head: string;
  readonly base: string;
  readonly overview: ReleaseOverview | null;
  readonly exception: Exception | null;
}): string | null {
  const { overview } = input;
  if (!input.open) return 'not_open';
  if (input.expired) return 'expired';
  if (overview === null) return UNREAD_OVERVIEW;
  if (overview.head !== input.head) return 'stale_head';
  if (overview.base !== null && overview.base !== input.base) return 'stale_base';
  if (overview.lock === null || !CHECK_LOCKS.includes(overview.lock)) return overview.lock;
  return covers(input.exception, overview) ? null : (overview.exception?.reason ?? overview.lock);
}
