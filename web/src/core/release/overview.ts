// What the release pull request `staging` -> `main` of DFXswiss/agent brings, as the hub answers it, and the one
// function that decides whether its page offers the approval (ADR-1821 section 12).
//
// - `loadOverview`: `GET /v1/workgroups/{wg}/release-overview?repo=&number=&limit=&conditions=` in its strict form, from
//   the Agent API alone: at most `limit` entries of each list and how many there are (`totals`). The short list of the
//   checks begins with those that did not pass, then those an exception must name; of the conditions of the person's own
//   act it asks for the first ones too (`conditionsTotal`). Such a list is shown and never signed (`isWhole`): only
//   `loadSigned` (`confirm.ts`) reads all of them. The hub answers what it read of exactly the
//   current head and the current head of `main`, or nothing (`brings` null) - never what belongs to another head.
// - `loadPart`: one page of one list of it (`?part=&before=`), in the order of the overview; `loadEntries` reads the
//   lists of the list page one after the other. A page of the checks also says whole what a person confirms
//   (`confirm.ts`).
// - `lockOf`: exactly one reason why the approval is locked, null when it is offered: first what only the page knows (a
//   closed pull request, an expired proposal, no overview, a proposal of another head or base), then the hub's own
//   `lock`, which `POST release-approvals` refuses with as well. Only the locks of the checks (`CHECK_LOCKS`) give way,
//   only where the hub says that this person may except them (`exception`: an admin of the organization, no check
//   GitHub itself requires), and only to an exception that names every check the hub holds open for this head, none in a
//   worse state than the person saw (`covers`); where the person may not, the hub's reason for that is the one shown.
// - `ownOffer`: what the person may do beside the approval (ADR-3726): merge the release with a GitHub account they
//   connected themselves, as GitHub lets them, where the platform's own way is closed to them, or roll out one that was
//   merged on GitHub. The approval with an exception goes first wherever it is possible (`liftable`): a release needs no
//   GitHub account of a person.
import { isPlainObject } from '../encoding/json';
import { HubError } from '../net/signedFetch';
import { type GithubRight, isNodeOrNull, isOffer, isRight, isTotalOf, type Offer } from '../personacts/acts';
import type { RequestsContext } from '../requests/client';
import { RELEASE_REPOSITORY } from './releaseText';

export type Context = Pick<RequestsContext, 'client'>;
export const invalid = (): never => {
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

/** What the person may do with their own GitHub account, with what they pass over (ADR-1821 section 16). */
export interface OwnRelease extends Offer<'merge' | 'rollout'> {
  /** How many conditions there are, beside the first ones of the short overview; absent: `conditions` is all of them. */
  readonly conditions_total?: number;
  readonly right: GithubRight;
  readonly node_id: string | null;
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
  /** Null from an older hub. */
  readonly own: OwnRelease | null;
}

/** How many entries each list of the short overview has, as the hub counts them; 0 for what it has not read. */
export interface Totals {
  /** Every check of the head. */
  readonly checks: number;
  /** The checks that failed, are missing or run. */
  readonly notPassed: number;
  /** The checks an exception must name (`open`). */
  readonly open: number;
  /** The checks GitHub itself requires and that did not pass (`exception.checks`). */
  readonly required: number;
  readonly migrations: number;
  readonly switches: number;
}

/** The overview with at most `limit` entries of each list (the pull requests have `brings.pullsTotal`). */
export interface ShownOverview extends ReleaseOverview {
  readonly totals: Totals;
}

/** What the overview says of the checks: what a person confirms (`openChecks`), whole on every page of the checks. */
export type Checks = Pick<ReleaseOverview, 'head' | 'checks' | 'checksState' | 'open' | 'exception' | 'lock'>;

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

/** The commits an answer for pull request `number` is about. */
export function pairOf(value: unknown, number: number) {
  if (!isPlainObject(value) || value.pull !== number) return invalid();
  const { head, base } = value;
  if (typeof head !== 'string' || !SHA.test(head)) return invalid();
  if (base !== null && (typeof base !== 'string' || !SHA.test(base))) return invalid();
  return { answer: value, head, base };
}

export function checksOf(value: Record<string, unknown>): Omit<Checks, 'head'> {
  const { lock, checks_state: state } = value;
  if (lock !== null && (typeof lock !== 'string' || !CODE.test(lock))) return invalid();
  if (!(CHECKS_STATES as readonly unknown[]).includes(state)) return invalid();
  return {
    checks: listOf(value.checks, checkOf),
    checksState: state as ChecksState,
    open: listOf(value.open, text),
    exception: exceptableOf(value.exception),
    lock,
  };
}

const isOwn = isOffer(['merge', 'rollout']);

export function ownOf(value: unknown): OwnRelease | null {
  if (value === undefined) return null;
  const { right, node_id: node, conditions_total: total } = value as Partial<OwnRelease>;
  const fits = isOwn(value) && isTotalOf(total, value.conditions) && isRight(right) && isNodeOrNull(node);
  return fits ? (value as OwnRelease) : invalid();
}

/** How many conditions the person's own act passes over, as the hub counts them. */
export const conditionsTotal = (own: Pick<OwnRelease, 'conditions' | 'conditions_total'>): number =>
  own.conditions_total ?? own.conditions.length;

/** Whether the act names every condition: only then a person may confirm it. */
export const isWhole = (own: Pick<OwnRelease, 'conditions' | 'conditions_total'>): boolean =>
  conditionsTotal(own) === own.conditions.length;

/** The strict form of the hub's answer for pull request `number`; `unavailable` for any other form. */
export function overviewOf(value: unknown, number: number): ReleaseOverview {
  const { answer, head, base } = pairOf(value, number);
  return { head, base, brings: bringsOf(answer), ...checksOf(answer), own: ownOf(answer.own) };
}

/** The totals of an answer with `limit`: none is below what the answer lists. */
function totalsOf(answer: Record<string, unknown>, overview: ReleaseOverview): Totals {
  const { checks_total: checks, checks_not_passed: notPassed, open_total: open } = answer;
  const { migrations_total: migrations, switches_total: switches } = answer;
  const { brings, exception } = overview;
  if (!count(checks, overview.checks.length) || !count(open, overview.open.length)) return invalid();
  if (!count(notPassed, 0) || notPassed > checks) return invalid();
  const required = exception === null ? 0 : (answer.exception as Record<string, unknown>).checks_total;
  if (!count(required, exception?.checks.length ?? 0)) return invalid();
  const known = { checks, notPassed, open, required };
  if (brings === null) {
    return migrations === null && switches === null ? { ...known, migrations: 0, switches: 0 } : invalid();
  }
  if (!count(migrations, brings.migrations.length) || !count(switches, brings.switches.length)) return invalid();
  return { ...known, migrations, switches };
}

type Page = Readonly<Record<string, string>>;
export const read = (context: Context, wg: string, number: number, page: Page): Promise<unknown> => {
  const query = new URLSearchParams({ repo: RELEASE_REPOSITORY, number: String(number), ...page });
  return context.client.request('GET', `/v1/workgroups/${encodeURIComponent(wg)}/release-overview?${query.toString()}`);
};

/** The first `limit` entries of each list, also of the conditions of the person's own act, with the totals. */
export async function loadOverview(
  context: Context,
  wg: string,
  number: number,
  limit: number,
): Promise<ShownOverview> {
  const answer = await read(context, wg, number, { limit: String(limit), conditions: String(limit) });
  const overview = overviewOf(answer, number);
  return { ...overview, totals: totalsOf(answer as Record<string, unknown>, overview) };
}

/** The lists of the overview, as the hub pages them, in the order of the list page. */
export const PARTS = ['checks', 'pulls', 'migrations', 'switches'] as const;
export type Part = (typeof PARTS)[number];

/** One entry of the overview with its list. */
export type Entry =
  | { readonly part: 'checks'; readonly check: ReleaseCheck }
  | { readonly part: 'pulls'; readonly pull: ReleasePullItem }
  | { readonly part: 'migrations'; readonly migration: Migration }
  | { readonly part: 'switches'; readonly name: string };

/** One page of one list. */
export interface PartPage {
  readonly head: string;
  readonly base: string | null;
  readonly part: Part;
  readonly entries: readonly Entry[];
  /** How many the list has, 0 for one the hub has not read. */
  readonly total: number;
  /** Whether the hub read what the commit brings; the checks it knows without that. */
  readonly known: boolean;
  /** The hub's place of the next page of this list, null at its end. */
  readonly next: string | null;
}

function entriesOf(part: Part, value: unknown): Entry[] {
  switch (part) {
    case 'checks':
      return listOf(value, checkOf).map((check) => ({ part, check }));
    case 'pulls':
      return listOf(value, pullOf).map((pull) => ({ part, pull }));
    case 'migrations':
      return migrationsOf(value).map((migration) => ({ part, migration }));
    case 'switches':
      return listOf(value, text).map((name) => ({ part, name }));
  }
}

/** The page of the list `part` behind the hub's place `before`, at most `limit` entries. */
export async function loadPart(
  context: Context,
  wg: string,
  number: number,
  { part, before, limit }: { readonly part: Part; readonly before: string | null; readonly limit: number },
): Promise<PartPage> {
  const page = { part, limit: String(limit), ...(before !== null && { before }) };
  const { answer, head, base } = pairOf(await read(context, wg, number, page), number);
  const { read_at: readAt, total, next_before: next } = answer;
  if (answer.part !== part || (readAt !== null && (typeof readAt !== 'string' || !TIME.test(readAt)))) return invalid();
  if (next !== null && (typeof next !== 'string' || next === '')) return invalid();
  const known = readAt !== null;
  if (part !== 'checks' && !known) {
    if (answer[part] !== null || total !== null || next !== null) return invalid();
    return { head, base, part, entries: [], total: 0, known, next };
  }
  const entries = entriesOf(part, answer[part]);
  if (!count(total, entries.length)) return invalid();
  return { head, base, part, entries, total, known, next };
}

/** The first page at the place `at` that has entries: the lists `parts` follow one another, and what the hub has not
 *  read of the commit ends them. `at` and `next` name a list and the hub's place in it (`<part>:<before>`). */
export async function loadEntries(
  context: Context,
  wg: string,
  number: number,
  { parts, at, limit }: { readonly parts: readonly Part[]; readonly at: string | null; readonly limit: number },
): Promise<PartPage> {
  const [name = '', before = ''] = (at ?? `${parts[0]}:`).split(':');
  const part = name as Part;
  const page = await loadPart(context, wg, number, { part, before: before === '' ? null : before, limit });
  const following = page.known ? parts[parts.indexOf(part) + 1] : undefined;
  const next = page.next !== null ? `${part}:${page.next}` : following === undefined ? null : `${following}:`;
  if (page.entries.length > 0 || next === null) return { ...page, next };
  return loadEntries(context, wg, number, { parts, at: next, limit });
}

/** GitHub's page of a check run. */
export const checkUrl = (run: number): string => `https://github.com/${RELEASE_REPOSITORY}/runs/${run}`;

/** One excepted check with the state the page showed, as `POST release-approvals` takes it. */
export type ExceptedCheck = Pick<ReleaseCheck, 'name' | 'state'>;

/** The checks a person saw as a whole when they confirmed them, for exactly one head. */
export interface Exception {
  readonly head: string;
  readonly checks: readonly ExceptedCheck[];
}

/** The checks an exception must name now, each with its state. */
export const openChecks = (overview: Pick<Checks, 'checks' | 'open'>): ExceptedCheck[] =>
  overview.checks.filter((check) => overview.open.includes(check.name)).map(({ name, state }) => ({ name, state }));

/** The exception for exactly the open checks a page names, null where nobody may give one or the page names only some of
 *  them: what a person confirms, they saw. */
export function shownException(overview: ReleaseOverview & Partial<ShownOverview>): Exception | null {
  const checks = openChecks(overview);
  const exception = { head: overview.head, checks };
  return covers(exception, overview) ? exception : null;
}

/** `now` is the check the person saw, in the same state or a better one (the order of `CHECK_STATES`). */
const stillSeen = (now: ExceptedCheck, seen: readonly ExceptedCheck[]): boolean =>
  seen.some((item) => item.name === now.name && CHECK_STATES.indexOf(now.state) >= CHECK_STATES.indexOf(item.state));

/** Whether the person may give an exception now and `exception` names every check that is open now, for exactly this
 *  head: a further open check, one that got worse since (a running one that failed), a new head or a lost right takes
 *  the confirmation away; one that passed or runs again since does not. Of a short overview the first open checks,
 *  the worst ones, are compared and the number of all of them; the hub compares every one (`exception_mismatch`). */
export function covers(exception: Exception | null, overview: ReleaseOverview & Partial<ShownOverview>): boolean {
  if (exception === null || overview.exception?.reason !== null || exception.head !== overview.head) return false;
  const open = openChecks(overview);
  return (
    open.length > 0 &&
    open.length === overview.open.length &&
    (overview.totals?.open ?? open.length) <= exception.checks.length &&
    open.every((now) => stillSeen(now, exception.checks))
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
  readonly overview: (ReleaseOverview & Partial<ShownOverview>) | null;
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

/** Whether this person may approve the release now or after they confirm the open checks: nothing but those checks
 *  holds it, and the hub lets the person except them. */
export const liftable = (overview: ReleaseOverview | null, lock: string | null): boolean =>
  overview?.exception?.reason === null && (lock === null || CHECK_LOCKS.includes(lock));

/** The person's own act beside a proposal, null when none is offered (module comment): not for a text that expired or
 *  names another head or base. A merge is offered to a person who connected a GitHub account of their own, where a lock
 *  holds the approval that no exception of theirs lifts, or without a merge grant of the platform (`granted` false); a
 *  rollout, which writes nothing on GitHub, once the release was merged there. */
export function ownOffer(input: {
  readonly open: boolean;
  readonly expired: boolean;
  readonly head: string;
  readonly base: string;
  readonly overview: ReleaseOverview | null;
  readonly lock: string | null;
  readonly granted: boolean;
  readonly connected: boolean;
}): OwnRelease | null {
  const { overview, open, granted, lock } = input;
  const own = overview?.own ?? null;
  if (own === null || own.refusal !== null || input.expired || overview!.head !== input.head) return null;
  if (own.act === 'rollout') return open ? null : own;
  const moved = overview!.base !== null && overview!.base !== input.base;
  if (!open || moved || !input.connected) return null;
  return !granted || (lock !== null && !liftable(overview, lock)) ? own : null;
}
