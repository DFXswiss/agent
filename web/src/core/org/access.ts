// The accounts and access of an organization's members (ADR-1811; `GET /v1/orgs/{org}/access`, admins): the hub's
// totals of the organization - accounts and roles, the permanent access split into sign-in passkeys and active agent
// pairings, the valid browser sessions apart, the inactive items apart, the organization's devices by kind - as the
// hub's job counted them (`totals` with their time; null before the first count, `counting` while a count runs or is
// due), and per member its figures (`detail=false`). A page asks for exactly the members it shows (`loadAccess`); the
// list page of every member reads all of them (`access-all.ts`). The single passkeys, agents and sessions of a member
// come from `GET /v1/orgs/{org}/access/{user}/entries`, one list at a time and page by page (`readEntries`). Every
// figure and every total is the hub's; the client adds nothing up (the owner rule "the frontend shows what the
// database holds"). A time the hub withheld is null and the answer names it in `restricted` (`times`: the times of
// another account's credentials and sessions; `registered_at`: the registration of an account this organization did not
// invite): the page shows it as private, never as a zero. A malformed answer is `unavailable`. Twin of
// `agent-platform member access`.
import { type HubView, readViewed } from '../lists/view';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import type { RequestsContext } from '../requests/client';
import { type ListPage, pageTotal } from './pages';

export type AgentKind = 'local' | 'remote' | 'hosted';
export type Restricted = 'registered_at' | 'times';

/** The lists of one member the hub answers, as `kind` names them. */
export const ENTRY_KINDS = ['passkey', 'agent', 'session'] as const;
export type EntryKind = (typeof ENTRY_KINDS)[number];

/** A passkey, an agent or a session of a member. The hub numbers the passkeys and agents of each member and names no
 *  ID; `place` tells the rows of one list apart (a session has neither a number nor, withheld, a time). */
export type AccessEntry = {
  readonly place: string;
  /** The hub withheld the times: a missing one is private, not one that never was. */
  readonly withheld: boolean;
} & (
  | {
      readonly kind: 'passkey';
      readonly number: number;
      readonly createdAt: string | null;
      readonly lastUsedAt: string | null;
      /** The valid browser sessions signed in with it. */
      readonly sessions: number;
    }
  | {
      readonly kind: 'agent';
      readonly number: number;
      readonly agent: AgentKind;
      readonly createdAt: string | null;
      readonly activatedAt: string | null;
      readonly lastUsedAt: string | null;
    }
  | {
      readonly kind: 'session';
      /** The number of the passkey it signed in with. */
      readonly passkey: number;
      readonly startedAt: string | null;
      readonly expiresAt: string | null;
    }
);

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
  /** Per user ID; the members asked for. */
  readonly members: ReadonlyMap<string, MemberAccessInfo>;
  /** The list was cut: the members after the last page read are not known here (`access-all.ts`). */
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

const KINDS: readonly string[] = ['local', 'remote', 'hosted'];

/** The fields of an entry of `kind`, or null when they are malformed. */
function entry(kind: EntryKind, value: unknown): DistributiveOmit<AccessEntry, 'place' | 'withheld'> | null {
  if (!isRecord(value)) return null;
  if (kind === 'session') {
    if (!count(value.passkey) || !maybeTime(value.started_at) || !maybeTime(value.expires_at)) return null;
    return { kind, passkey: value.passkey, startedAt: value.started_at, expiresAt: value.expires_at };
  }
  if (!count(value.number) || !maybeTime(value.created_at) || !maybeTime(value.last_used_at)) return null;
  const shared = { number: value.number, createdAt: value.created_at, lastUsedAt: value.last_used_at };
  if (kind === 'passkey') return count(value.sessions) ? { kind, ...shared, sessions: value.sessions } : null;
  if (typeof value.kind !== 'string' || !KINDS.includes(value.kind) || !maybeTime(value.activated_at)) return null;
  return { kind, ...shared, agent: value.kind as AgentKind, activatedAt: value.activated_at };
}

type DistributiveOmit<T, K extends PropertyKey> = T extends unknown ? Omit<T, K> : never;

const RESTRICTED: readonly unknown[] = ['registered_at', 'times'];
const isRestricted = (value: unknown): value is Restricted[] =>
  Array.isArray(value) && value.every((item) => RESTRICTED.includes(item));

function member(value: unknown): MemberAccessInfo | null {
  if (!isRecord(value) || !text(value.user_id) || (value.role !== 'admin' && value.role !== 'member')) return null;
  if (typeof value.own !== 'boolean' || typeof value.enabled !== 'boolean') return null;
  // `joined_at` is always given (the member's joining entry of the log); a missing one is a malformed answer
  if (!text(value.joined_at) || !maybeTime(value.registered_at)) return null;
  const { restricted } = value;
  if (!isRestricted(restricted)) return null;
  const figures = value.counts === null ? null : counts(value.counts, ACCESS_FIELDS);
  const inactive = value.inactive === null ? null : counts(value.inactive, INACTIVE_FIELDS);
  if ((figures === null) !== (value.counts === null) || (inactive === null) !== (value.inactive === null)) return null;
  return {
    userId: value.user_id,
    role: value.role,
    own: value.own,
    enabled: value.enabled,
    joinedAt: value.joined_at,
    registeredAt: value.registered_at,
    restricted,
    counts: figures as AccessCounts | null,
    inactive: inactive as Inactive | null,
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

const accessPath = (org: string): string => `/v1/orgs/${encodeURIComponent(org)}/access`;

/** One page of the figures under `query` (`unavailable` for a malformed one; the hub's refusal as it comes,
 *  `not_found` for a reader who is no admin of the organization). */
export async function readAccessPage(context: RequestsContext, org: string, query: string): Promise<AccessPage> {
  const page = accessPage(await context.client.request('GET', `${accessPath(org)}?detail=false${query}`));
  if (page === null) throw new HubError('unavailable', 200);
  return page;
}

/** The totals of the organization and the figures of `members`, the rows a page shows; one the hub does not know as a
 *  current member is absent. */
export async function loadAccess(
  context: RequestsContext,
  org: string,
  members: readonly string[],
): Promise<AccessOverview> {
  const page = await readAccessPage(context, org, `&members=${members.join(',')}`);
  return overview(page, new Map(page.members.map((row) => [row.userId, row])), false);
}

export function overview(
  first: AccessPage,
  members: ReadonlyMap<string, MemberAccessInfo>,
  truncated: boolean,
): AccessOverview {
  return { orgId: first.orgId, asOf: first.asOf, totals: first.totals, counting: first.counting, members, truncated };
}

/** One page of a member's passkeys, agents or valid sessions, with the hub's number of them, in the order of the kind or
 *  of the `view` asked for. */
export async function readEntries(
  context: RequestsContext,
  list: { readonly org: string; readonly user: string; readonly kind: EntryKind },
  before: string | null,
  limit: number,
  view?: HubView,
): Promise<ListPage<AccessEntry>> {
  const path = `${accessPath(list.org)}/${encodeURIComponent(list.user)}/entries`;
  return readViewed(context.client, path, view, before, async (asked) => {
    const query = new URLSearchParams({
      kind: list.kind,
      limit: String(limit),
      ...(asked !== null && { sort: asked.sort }),
      ...(before !== null && { before }),
    });
    const body = await context.client.request('GET', `${path}?${query.toString()}`);
    if (!isRecord(body) || body.kind !== list.kind || !isRestricted(body.restricted) || !Array.isArray(body.entries)) {
      throw new HubError('unavailable', 200);
    }
    if (body.next_before !== null && !text(body.next_before)) throw new HubError('unavailable', 200);
    const withheld = body.restricted.includes('times');
    const rows = body.entries.map((value, index): AccessEntry => {
      const found = entry(list.kind, value);
      if (found === null) throw new HubError('unavailable', 200);
      return { ...found, withheld, place: `${before ?? ''}:${index}` };
    });
    return { rows, nextBefore: body.next_before, truncated: false, ...pageTotal(body) };
  });
}
