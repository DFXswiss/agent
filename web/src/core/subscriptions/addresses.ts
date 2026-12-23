// The e-mail address of every subscription a reader may see, the one name of a subscription (owner order of
// 2026-12-23: "bei all diesen abos muss die email addresse des abos stehen. 'name nocht nicht bekannt' ist nicht
// erlaubt"; ADR-1892 amendment of 2026-12-23).
//
// The address stands in the subscription's sealed record, which only its owner opens - a person with the own `CK`,
// an organization's admins with the organization's credential key (ADR-1892 section 2). A member who sees a
// subscription only because its sessions may use it (ADR-703, ADR-788) opens nothing of it. So the client that opened
// the record wrote its address once more until the writes were stopped (below), sealed for the members: the event
// `subscription.address` (`ref` the record ID, body `{email}`), like every sealed name of the organization (ADR-073
// `member.name`, ADR-906 `topic.key`). Every member opens it in the browser; the hub stores ciphertext and never sees
// the address; a member of another organization holds no key of that scope and gets none of its events.
//
// - Who may write it (`Writer`): the hub takes the kind only from an author who may open the record its `ref` names
//   (`agent_hub.events.addresses`: an active admin of the organization for a record it owns, the owner or the owner's
//   agent for a person's, which includes the operator for a record of its pool) and at most `ADDRESSES_PER_REF` of it
//   per record and scope. A reader checks the same once more as a second line: it accepts the newest verified event of
//   a ref only from an active admin of the scope's organization for one the organization owns, the owner itself (or an
//   agent of the owner, ADR-082) for one a person shares, a holder of the platform role `operator` by the verified
//   platform log for one of the operator's pool whose owner the hub does not name. Whether a row is an
//   organization's, a person's or the pool's the reader takes from the hub's `owner_id` (null for the pool), as the
//   grouping of ADR-754 does: the reader relies on the hub for that fact. Every other author is ignored.
// - Reading (`loadAddresses`): up to `ADDRESS_PAGES` requests per organization the reader opens, newest first, at the
//   first visit of a page that names subscriptions in a sign-in. The hub's bound per record keeps a flood from pushing
//   trusted events out of them. A read that fails stays failed (`unloaded`): its rows say so, with the reload.
// - Writing: no client writes the kind (ADR-1892 section 6b, the stop of the writes); this module only reads the
//   addresses stored before.
// - The operator's pool reaches organizations the operator is no member of: an organization's scope has no public
//   key a non-member could seal to (its key is wrapped only for its members, 04-crypto.md section 6), and the hub
//   takes an event only from a member, so nobody can store the address of such a row there (`outside`); its row says
//   that the operator is no member of the organization.
import { meOrgs } from '../account/session';
import { AGENT, type OrgState } from '../log/state';
import { isPlatformOperator } from '../platform/admin';
import type { PlatformState } from '../log/platform';
import { isRecord } from '../registry';
import { memoize } from '../store/selectors';
import type { ScopeEvents } from '../store/slices/events';
import { orgEntry } from '../store/slices/orgs';
import type { StoreState } from '../store/store';
import { pullEvents, type TasksContext } from '../tasks/pull';
import { orgSealed } from '../work/names';

export const ADDRESS_KIND = 'subscription.address';
/** Pages of the kind read per organization, newest first (`PAGE_MAX` events each): the hub keeps at most 10 events per
 *  record and scope (`agent_hub.events.addresses.ADDRESSES_PER_REF`) and takes them only from who may open the record,
 *  so these hold every trusted address of an organization with up to 500 subscriptions even when each was written to
 *  the bound. */
export const ADDRESS_PAGES = 5;
/** The claim of the provider's access token that names the account's profile (`{email}`), beside a plain `email`. */
export const PROFILE_CLAIM = 'https://api.openai.com/profile';

const EMAIL_RE = /^[!-?A-~]{1,64}@[A-Za-z0-9-]{1,63}(\.[A-Za-z0-9-]{1,63}){0,8}$/;

/** An address in the form of `body_subscription_address` (the pattern of the subscription record). */
export const isAddress = (value: unknown): value is string =>
  typeof value === 'string' && value.length <= 254 && EMAIL_RE.test(value);

/**
 * The address the access token of the second program's login names (decision of 2026-12-23: no contract change): the
 * stored record (`openai_subscription`) holds the program's access token, a JWT whose payload names the account in
 * `https://api.openai.com/profile`.`email` (else a plain `email` claim). Its payload is only read, not verified: the
 * record itself is verified and opened with the owner's key before, and nothing but the address is taken from it. Null
 * for a token that is no JWT or names no address in the form of the record (a token pasted by hand may be neither).
 */
export function tokenAddress(token: unknown): string | null {
  if (typeof token !== 'string') return null;
  const parts = token.split('.');
  if (parts.length !== 3 || parts[1]!.length > 16384) return null;
  try {
    const base = parts[1]!.replace(/-/g, '+').replace(/_/g, '/');
    const text = new TextDecoder('utf-8', { fatal: true }).decode(
      Uint8Array.from(atob(base + '='.repeat((4 - (base.length % 4)) % 4)), (char) => char.charCodeAt(0)),
    );
    const claims: unknown = JSON.parse(text);
    if (!isRecord(claims)) return null;
    const profile = claims[PROFILE_CLAIM];
    const email = isRecord(profile) && isAddress(profile.email) ? profile.email : claims.email;
    return isAddress(email) ? email : null;
  } catch {
    return null;
  }
}

/** Who may write the address of a subscription (module comment). */
export type Writer =
  | { readonly kind: 'admins'; readonly org: string }
  | { readonly kind: 'person'; readonly id: string }
  | { readonly kind: 'operators' };

/** The writer of a subscription by its owner as the hub names it (`owner_id`): an organization (one of `orgs`, the
 *  organizations the reader knows by ID: `knownOrgs`) - its admins -, a person, or nobody named (the operator's
 *  pool). The hub's list names no kind of owner; a row is usable through the reader's own organizations, so an
 *  organization that owns one is one the reader knows. */
export function writerOf(owner: string | null, orgs: readonly string[]): Writer {
  if (owner === null) return { kind: 'operators' };
  return orgs.includes(owner) ? { kind: 'admins', org: owner } : { kind: 'person', id: owner };
}

/** Every organization the reader knows by ID, sorted: its own (`me.profile`) and every one whose log the browser
 *  holds - also one whose sealed events it does not open (an organization, never a person, for `writerOf`). */
export function knownOrgs(state: StoreState): string[] {
  return [...new Set([...meOrgs(state.me.profile).map((item) => item.org_id), ...Object.keys(state.orgs.byId)])].sort();
}

/** Whether a holder of the platform role `operator` is an active member of `org` by its verified log: only then can
 *  the address of a pool's subscription be stored there (module comment). */
export function operatorIn(state: StoreState, org: string): boolean {
  const log = orgEntry(state.orgs, org).log?.state ?? null;
  const platform = state.orgs.platform?.state ?? null;
  if (log === null || platform === null) return false;
  return [...log.principals.keys()].some((id) => log.member(id) !== null && isPlatformOperator(platform, id));
}

interface Written {
  readonly email: string;
  readonly author: string;
  readonly scopeSeq: number;
}

/** The verified addresses of a scope by `ref`, oldest first; a body out of its contract is no address. */
const writtenOf = memoize((scope: ScopeEvents): ReadonlyMap<string, readonly Written[]> => {
  const found = new Map<string, Written[]>();
  const entries = [...scope.entries.values()]
    .filter((entry) => entry.status === 'verified' && entry.header!.kind === ADDRESS_KIND)
    .sort((a, b) => a.scopeSeq - b.scopeSeq);
  for (const entry of entries) {
    const ref = entry.header!.ref;
    const email = isRecord(entry.body) && Object.keys(entry.body).length === 1 ? entry.body.email : undefined;
    if (typeof ref !== 'string' || !isAddress(email)) continue;
    const item = { email, author: entry.header!.author as string, scopeSeq: entry.scopeSeq };
    found.set(ref, [...(found.get(ref) ?? []), item]);
  }
  return found;
});

/** Whether `author` may write the address for `writer` by the verified log of the scope's organization and the
 *  verified platform log (module comment); an agent writes as its user (ADR-082). */
export function trustedAuthor(
  author: string,
  writer: Writer,
  log: OrgState | null,
  platform: PlatformState | null,
): boolean {
  if (log === null) return false;
  const user = log.principals.get(author)?.kind === AGENT ? log.acting(author) : author;
  if (writer.kind === 'admins') return log.isAdmin(author);
  if (writer.kind === 'person') return user === writer.id;
  return isPlatformOperator(platform, user);
}

/** The newest trusted address of `ref` in the org scope of `org` the reader has read, null without one. */
export function addressIn(state: StoreState, org: string, ref: string, writer: Writer): string | null {
  const scope = state.events[org];
  if (scope === undefined) return null;
  const log = orgEntry(state.orgs, org).log?.state ?? null;
  const platform = state.orgs.platform?.state ?? null;
  const items = writtenOf(scope).get(ref) ?? [];
  for (let index = items.length - 1; index >= 0; index -= 1) {
    if (trustedAuthor(items[index]!.author, writer, log, platform)) return items[index]!.email;
  }
  return null;
}

/** The organizations whose sealed events the signed-in person opens by their verified logs, sorted (`orgSealed`): its
 *  own organizations and every one the browser verified the log of. */
export function readableOrgs(state: StoreState): string[] {
  const known = new Set([...meOrgs(state.me.profile).map((item) => item.org_id), ...Object.keys(state.orgs.byId)]);
  return [...known].filter((org) => orgSealed(org)(state)).sort();
}

/**
 * The address of the subscription `ref` whose owner the hub names `owner` (null: the pool), as the reader may read it:
 * in the organization that owns it, else in every organization the reader opens, sorted - the first trusted one.
 */
export function findAddress(state: StoreState, ref: string, owner: string | null): string | null {
  const orgs = readableOrgs(state);
  const writer = writerOf(owner, knownOrgs(state));
  for (const org of writer.kind === 'admins' ? [writer.org] : orgs) {
    const found = addressIn(state, org, ref, writer);
    if (found !== null) return found;
  }
  return null;
}

/** Reads the addresses of `orgs` (up to `ADDRESS_PAGES` requests per organization, newest first; module comment) and
 *  returns the organizations whose read failed, which stay unread: their rows say that the address is not loaded,
 *  with the reload, and the next page that names subscriptions reads them again. */
export async function loadAddresses(context: TasksContext, orgs: readonly string[]): Promise<string[]> {
  const failed = await Promise.all(
    orgs.map((org) =>
      pullEvents(context, org, org, { kinds: [ADDRESS_KIND], pages: ADDRESS_PAGES }).then(
        () => null,
        () => org,
      ),
    ),
  );
  return failed.filter((org) => org !== null);
}
