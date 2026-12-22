// The accounts and access of an organization's members (ADR-1811; `GET /v1/orgs/{org}/access`, admins): the hub's
// totals of the organization - accounts and roles, the permanent access split into sign-in passkeys and active agent
// pairings, the valid browser sessions apart, the inactive items apart, the organization's devices by kind - as the
// hub's job counted them (`totals` with their time; null before the first count, `counting` while a count runs or is
// due), and per member its figures and its numbered items. Every figure is the hub's, also how many sessions are not
// listed and how many members were read; the client adds nothing up (the owner rule "the frontend shows what the
// database holds"). A time the hub withheld is null and the member names it in `restricted` (`times`: the times of
// another account's credentials and sessions; `registered_at`: the registration of an account this organization did not
// invite): the page shows it as private, never as a zero. The pages are read one after the other (`after`), at most
// `ACCESS_PAGES`; the totals come with the first. A malformed answer is `unavailable`. Twin of
// `agent-platform member access`.
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';

/** The page size asked for (the hub's most) and the most pages read in one load (10 000 members). */
export const ACCESS_PAGE = 200;
export const ACCESS_PAGES = 50;

export type AgentKind = 'local' | 'remote' | 'hosted';
export type Restricted = 'registered_at' | 'times';

export interface AccessSession {
  readonly startedAt: string | null;
  readonly expiresAt: string | null;
}

export interface AccessPasskey {
  readonly number: number;
  readonly createdAt: string | null;
  readonly lastUsedAt: string | null;
  /** The valid browser sessions signed in with it (complete; `sessionList` holds at most 20). */
  readonly sessions: number;
  readonly sessionList: readonly AccessSession[];
}

export interface AccessAgent {
  readonly number: number;
  readonly kind: AgentKind;
  readonly createdAt: string | null;
  readonly activatedAt: string | null;
  readonly lastUsedAt: string | null;
}

export interface AccessCounts {
  readonly passkeys: number;
  readonly agents: number;
  readonly permanent: number;
  readonly sessions: number;
}

export interface Inactive {
  readonly passkeys: number;
  readonly agents: number;
}

export interface MemberAccessInfo {
  readonly userId: string;
  readonly role: 'admin' | 'member';
  readonly own: boolean;
  readonly enabled: boolean;
  /** When the member joined this organization: always given by the hub. */
  readonly joinedAt: string;
  readonly registeredAt: string | null;
  readonly restricted: readonly Restricted[];
  /** Null for a disabled account. */
  readonly counts: AccessCounts | null;
  readonly inactive: Inactive | null;
  /** The hub's count of the member's valid sessions beyond the listed ones. */
  readonly sessionsUnlisted: number;
  readonly passkeys: readonly AccessPasskey[];
  readonly agents: readonly AccessAgent[];
}

/** The totals of the whole organization as the hub's job counted them at `asOf`. */
export interface AccessTotals {
  readonly asOf: string;
  readonly accounts: { readonly total: number; readonly admins: number; readonly members: number };
  readonly access: AccessCounts;
  readonly inactive: Inactive;
  readonly devices: { readonly org: number; readonly platform: number };
}

export interface AccessOverview {
  readonly orgId: string;
  /** The time of the read of the members. */
  readonly asOf: string;
  /** Null before the hub's first count. */
  readonly totals: AccessTotals | null;
  /** A count of the totals runs or is due: newer totals follow. */
  readonly counting: boolean;
  /** Per user ID; the members of every page read. */
  readonly members: ReadonlyMap<string, MemberAccessInfo>;
  /** More pages than `ACCESS_PAGES`: the members after the last page read are not known here. */
  readonly truncated: boolean;
}

const count = (value: unknown): value is number =>
  typeof value === 'number' && Number.isSafeInteger(value) && value >= 0;
const text = (value: unknown): value is string => typeof value === 'string' && value.length > 0;
const maybeTime = (value: unknown): value is string | null => value === null || text(value);

function counts(value: unknown, names: readonly string[]): Record<string, number> | null {
  if (!isRecord(value)) return null;
  const found: Record<string, number> = {};
  for (const name of names) {
    const item = value[name];
    if (!count(item)) return null;
    found[name] = item;
  }
  return found;
}

const ACCESS_FIELDS = ['passkeys', 'agents', 'permanent', 'sessions'] as const;
const INACTIVE_FIELDS = ['passkeys', 'agents'] as const;

function session(value: unknown): AccessSession | null {
  if (!isRecord(value) || !maybeTime(value.started_at) || !maybeTime(value.expires_at)) return null;
  return { startedAt: value.started_at, expiresAt: value.expires_at };
}

function passkey(value: unknown): AccessPasskey | null {
  if (!isRecord(value) || !count(value.number) || !count(value.sessions) || !Array.isArray(value.session_list))
    return null;
  if (!maybeTime(value.created_at) || !maybeTime(value.last_used_at)) return null;
  const list = value.session_list.map(session);
  if (list.includes(null)) return null;
  return {
    number: value.number,
    createdAt: value.created_at,
    lastUsedAt: value.last_used_at,
    sessions: value.sessions,
    sessionList: list as AccessSession[],
  };
}

const KINDS: readonly string[] = ['local', 'remote', 'hosted'];

function agent(value: unknown): AccessAgent | null {
  if (!isRecord(value) || !count(value.number) || typeof value.kind !== 'string' || !KINDS.includes(value.kind))
    return null;
  if (!maybeTime(value.created_at) || !maybeTime(value.activated_at) || !maybeTime(value.last_used_at)) return null;
  return {
    number: value.number,
    kind: value.kind as AgentKind,
    createdAt: value.created_at,
    activatedAt: value.activated_at,
    lastUsedAt: value.last_used_at,
  };
}

const RESTRICTED: readonly string[] = ['registered_at', 'times'];

function member(value: unknown): MemberAccessInfo | null {
  if (!isRecord(value) || !text(value.user_id) || (value.role !== 'admin' && value.role !== 'member')) return null;
  if (typeof value.own !== 'boolean' || typeof value.enabled !== 'boolean') return null;
  // `joined_at` is always given (the member's joining entry of the log); a missing one is a malformed answer
  if (!text(value.joined_at) || !maybeTime(value.registered_at) || !count(value.sessions_unlisted)) return null;
  const { restricted } = value;
  if (!Array.isArray(restricted) || !restricted.every((item) => typeof item === 'string' && RESTRICTED.includes(item)))
    return null;
  if (!Array.isArray(value.passkeys) || !Array.isArray(value.agents)) return null;
  const figures = value.counts === null ? null : counts(value.counts, ACCESS_FIELDS);
  const inactive = value.inactive === null ? null : counts(value.inactive, INACTIVE_FIELDS);
  if ((figures === null) !== (value.counts === null) || (inactive === null) !== (value.inactive === null)) return null;
  const passkeys = value.passkeys.map(passkey);
  const agents = value.agents.map(agent);
  if (passkeys.includes(null) || agents.includes(null)) return null;
  return {
    userId: value.user_id,
    role: value.role,
    own: value.own,
    enabled: value.enabled,
    joinedAt: value.joined_at,
    registeredAt: value.registered_at,
    restricted: restricted as Restricted[],
    counts: figures as AccessCounts | null,
    inactive: inactive as Inactive | null,
    sessionsUnlisted: value.sessions_unlisted,
    passkeys: passkeys as AccessPasskey[],
    agents: agents as AccessAgent[],
  };
}

/** The totals of an answer, null when it carries none; undefined when they are malformed. */
function totals(value: unknown): AccessTotals | null | undefined {
  if (value === null) return null;
  if (!isRecord(value) || !text(value.as_of)) return undefined;
  const accounts = counts(value.accounts, ['total', 'admins', 'members']);
  const access = counts(value.access, ACCESS_FIELDS);
  const inactive = counts(value.inactive, INACTIVE_FIELDS);
  const devices = counts(value.devices, ['org', 'platform']);
  if (accounts === null || access === null || inactive === null || devices === null) return undefined;
  return {
    asOf: value.as_of,
    accounts: accounts as AccessTotals['accounts'],
    access: access as unknown as AccessCounts,
    inactive: inactive as unknown as Inactive,
    devices: devices as AccessTotals['devices'],
  };
}

/** One page of `GET /v1/orgs/{org}/access`, or null when it is malformed. */
export interface AccessPage {
  readonly orgId: string;
  readonly asOf: string;
  readonly totals: AccessTotals | null;
  readonly counting: boolean;
  readonly members: readonly MemberAccessInfo[];
  readonly nextAfter: string | null;
}

export function accessPage(body: unknown): AccessPage | null {
  if (!isRecord(body) || !text(body.org_id) || !text(body.as_of) || !Array.isArray(body.members)) return null;
  if (typeof body.counting !== 'boolean') return null;
  const found = totals(body.totals);
  if (found === undefined) return null;
  if (body.next_after !== null && !text(body.next_after)) return null;
  const members = body.members.map(member);
  if (members.includes(null)) return null;
  return {
    orgId: body.org_id,
    asOf: body.as_of,
    totals: found,
    counting: body.counting,
    members: members as MemberAccessInfo[],
    nextAfter: body.next_after,
  };
}

/** Every page of the organization's accounts and access (`unavailable` for a malformed page; the hub's refusal as it
 *  comes, `not_found` for a reader who is no admin of it). The totals and their state are those of the first page. */
export async function loadAccess(context: RequestsContext, org: string): Promise<AccessOverview> {
  const path = `/v1/orgs/${encodeURIComponent(org)}/access?limit=${ACCESS_PAGE}`;
  const members = new Map<string, MemberAccessInfo>();
  let first: AccessPage | null = null;
  let after: string | null = null;
  for (let number = 0; number < ACCESS_PAGES; number += 1) {
    const query: string = after === null ? '' : `&after=${encodeURIComponent(after)}`;
    const page = accessPage(await context.client.request('GET', path + query));
    if (page === null) throw new HubError('unavailable', 200);
    first ??= page;
    for (const row of page.members) members.set(row.userId, row);
    if (page.nextAfter === null) return overview(first, members, false);
    after = page.nextAfter;
  }
  return overview(first!, members, true);
}

function overview(first: AccessPage, members: Map<string, MemberAccessInfo>, truncated: boolean): AccessOverview {
  return { orgId: first.orgId, asOf: first.asOf, totals: first.totals, counting: first.counting, members, truncated };
}
