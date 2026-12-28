// The support area of a DFX support person (ADR-096 section 4; route `/support`, shown only for a person of the roster
// of the browser's verified platform log). Support never holds the org key and never opens the org's live channel:
// everything is read by request and refreshed by polling.
//
// - `loadReleases`: the active releases page by page (`GET /v1/support/releases`; `404` = the hub does not know the
//   user as support).
// - `openOrg`: the organization's membership log (`GET /v1/orgs/{org}/log`, allowed for a person with a release in that
//   org) verified from `seq` 0 against the verified platform log – the founder from `genesis`, as on a first visit of a
//   member (the person holds no pin); later calls extend it – and the workgroup wraps addressed to the person (`GET
//   /v1/wraps?scope=wg`) checked by W2 with the roster of the platform log (`checkWrap`) and opened.
// - `pullSupport`: the newest page of a query of a released workgroup (`GET /v1/scopes/{wg}/events`), each event
//   checked like the member's reader does (`checkEvent` with the support authors of the platform log, decertified
//   platform devices excluded) and opened with the person's keys; an `lh` beyond the verified head re-reads the log
//   first. The entries go to the `events` slice, so the chat timeline and the titles of the task screens read them.
// - `supportReader`: the same reader for a list page of a released task, which reads its own pages and stores nothing.
// - `selectInfo`: the names of the newest verified `support.info` of a workgroup (org, workgroup, members).
// - `sendSupportPrompt`: a `prompt` into an existing task, signed by the person's identity (`author` = its own ID),
//   with a `write` release (`OrgState.supportWrites` with the roster, the hub checks again).
import { b64uDecode } from '../encoding/b64u';
import { fromUtf8 } from '../encoding/bytes';
import { uuid7 } from '../encoding/ids';
import { bodyJson } from '../encoding/json';
import { formatTime } from '../encoding/time';
import { CryptoError, fail } from '../crypto/errors';
import { newHeader, openEvent, sealEvent } from '../crypto/event';
import type { Secret } from '../crypto/secret';
import { unwrapKey } from '../crypto/wrap';
import { type Head, refusalCode } from '../log/entries';
import { checkEvent } from '../log/events';
import { excludedFor, type PlatformState } from '../log/platform';
import { epochKey, WG } from '../log/state';
import { extendLog, verifyLog } from '../log/verify';
import { checkWrap, WRAP_KEYS } from '../log/wraps';
import { fetchLog } from '../jobs/log-verify';
import { eventsBefore, NEWEST, PAGE_MAX } from '../net/pages';
import { HubError } from '../net/signedFetch';
import type { StoredEvent } from '../net/sse';
import { isRecord } from '../registry';
import { refuse } from '../org/batch';
import { type EventEntry, putEvents, type ScopeEvents } from '../store/slices/events';
import { type Access, type OpenedOrg, setArea, setOpened, type SupportRelease } from '../store/slices/support';
import type { StoreState } from '../store/store';
import type { TasksContext } from '../tasks/pull';
import { PROMPT_MAX, sendable, sendErrorCode } from '../tasks/send';
import { authorsOf, rosterOf } from './names';
import { INFO_KIND } from './release';

/** How often an open support view reads again (ms): support has no live channel. */
export const POLL_MS = 4000;

type Context = Pick<TasksContext, 'store' | 'client' | 'now'>;

const isRelease = (value: unknown): value is SupportRelease =>
  isRecord(value) &&
  typeof value.org_id === 'string' &&
  typeof value.wg_id === 'string' &&
  (value.access === 'read' || value.access === 'write') &&
  Number.isSafeInteger(value.granted_seq) &&
  typeof value.granted_at === 'string';

/** The releases of one page. */
export const RELEASES_READ = 100;

/** The page of the active releases below `before` (null: the newest). */
async function readReleases(context: Context, before: string | null) {
  const from = before === null ? '' : `&before=${encodeURIComponent(before)}`;
  const body = await context.client.request('GET', `/v1/support/releases?limit=${RELEASES_READ}${from}`);
  if (!isRecord(body) || !Array.isArray(body.releases) || !body.releases.every(isRelease))
    throw new HubError('unavailable', 200);
  return { releases: body.releases, nextBefore: typeof body.next_before === 'string' ? body.next_before : null };
}

/**
 * Loads the active releases into `support.area`: as many pages as it holds, at least the newest one, read one after the
 * other and shown at once; or with `more` the next page (nothing at the end or while a read is on its way). Failures
 * are recorded, never thrown, and keep the releases read before.
 */
export async function loadReleases(context: Context, more = false): Promise<void> {
  const { store } = context;
  const generation = store.generation;
  const known = store.getState().support.area;
  if (more && (known.nextBefore === null || known.reading)) return;
  const read = known.read + 1;
  setArea(store, { ...known, status: known.status === 'idle' ? 'loading' : known.status, read, reading: true });
  const current = () => store.generation === generation && store.getState().support.area.read === read;
  try {
    const wanted = more ? 1 : Math.ceil(known.releases.length / RELEASES_READ);
    let releases = more ? known.releases : [];
    let nextBefore = more ? known.nextBefore : null;
    let pages = 0;
    do {
      const page = await readReleases(context, nextBefore);
      if (!current()) return;
      releases = [...releases, ...page.releases];
      nextBefore = page.nextBefore;
      pages += 1;
    } while (nextBefore !== null && pages < wanted);
    setArea(store, { status: 'ready', code: null, releases, nextBefore, read, reading: false });
  } catch (error) {
    if (!current()) return;
    const none = error instanceof HubError && error.code === 'not_found';
    setArea(store, { ...known, status: none ? 'none' : 'error', code: sendErrorCode(error), read, reading: false });
  }
}

/** The verified platform state, required to verify anything of a foreign organization. */
function platformOf(context: Context): PlatformState {
  return context.store.getState().orgs.platform?.state ?? refuse('unavailable');
}

/** The signing key of `genesis` (the founder of a log the person sees for the first time). */
function founderOf(entries: readonly unknown[]): string {
  const body = isRecord(entries[0]) && isRecord(entries[0].body) ? entries[0].body : {};
  return isRecord(body.pub) && typeof body.pub.sig === 'string' ? body.pub.sig : '';
}

/** The served head must be the head of what was verified. */
function requireHead(verified: Head, served: Head | null): void {
  if (served === null || served.seq !== verified.seq || served.hash !== verified.hash) fail('log_chain');
}

const isStoredWrap = (
  value: unknown,
): value is {
  scope: string;
  scope_id: string;
  epoch: number;
  recipient_id: string;
  wrap: string;
  sig: string;
  wrapped_by: string;
} =>
  isRecord(value) &&
  value.scope === WG &&
  typeof value.scope_id === 'string' &&
  Number.isSafeInteger(value.epoch) &&
  typeof value.recipient_id === 'string' &&
  typeof value.wrap === 'string' &&
  typeof value.sig === 'string' &&
  typeof value.wrapped_by === 'string';

/**
 * Verifies (first time) or extends the membership log of `org` and opens the workgroup wraps addressed to the person
 * (module comment). Refusals are thrown (`CryptoError` codes); a wrap that does not verify or open is left out.
 */
export async function openOrg(context: Context, org: string): Promise<OpenedOrg> {
  const { store } = context;
  const { userId, identity } = store.getState().me;
  if (userId === null || identity === null) refuse('unauthorized');
  const platform = platformOf(context);
  const generation = store.generation;
  const path = `/v1/orgs/${encodeURIComponent(org)}/log`;
  const known = store.getState().support.opened[org];
  let log;
  if (known === undefined) {
    const read = await fetchLog(context, path, null);
    log = await verifyLog(read.entries, founderOf(read.entries), platform);
    requireHead(log.head, read.head);
  } else {
    const read = await fetchLog(context, path, known.log.head.seq);
    log = read.entries.length === 0 ? known.log : await extendLog(known.log, read.entries, platform);
    requireHead(log.head, read.head);
  }
  if (log.state.org !== org) fail('log_genesis');
  const body = await context.client.request('GET', '/v1/wraps?scope=wg');
  const wraps = isRecord(body) && Array.isArray(body.wraps) ? body.wraps.filter(isStoredWrap) : [];
  const roster = rosterOf(platform);
  const excluded = excludedFor(platform, log.state);
  const keys = new Map<string, Secret>(known?.keys ?? []);
  for (const found of wraps) {
    if (found.recipient_id !== userId || !log.state.workgroups.has(found.scope_id)) continue;
    const key = epochKey(WG, found.scope_id, found.epoch);
    if (keys.has(key)) continue;
    try {
      // the wrap object of the signature (`GET /v1/wraps` adds `wrapped_by` and `created_at`)
      const wrap = Object.fromEntries(WRAP_KEYS.map((key) => [key, found[key as keyof typeof found]]));
      const slot = await checkWrap(wrap, found.wrapped_by, log, excluded, false, roster);
      keys.set(key, await unwrapKey(identity.kem, slot, found.wrap));
    } catch {
      // a wrap the verified logs do not allow, or that does not open, is never used
    }
  }
  const opened = { log, keys };
  if (store.generation === generation) setOpened(store, org, opened);
  return opened;
}

const unverifiable = (entry: EventEntry, code: string): EventEntry => ({
  ...entry,
  status: 'unverifiable',
  code,
  header: null,
  body: null,
});

/** The reader's verdict on stored events of `wg` of `org` (module comment). */
export async function readEntries(
  opened: OpenedOrg,
  platform: PlatformState,
  org: string,
  wg: string,
  items: readonly StoredEvent[],
): Promise<EventEntry[]> {
  const out: EventEntry[] = [];
  const options = { excluded: excludedFor(platform, opened.log.state), support: authorsOf(platform) };
  for (const item of items) {
    const entry: EventEntry = {
      org,
      scopeId: wg,
      scopeSeq: item.scope_seq,
      receivedAt: item.received_at,
      event: item.event,
      status: 'pending',
      code: null,
      header: null,
      body: null,
    };
    const raw = isRecord(item.event) && isRecord(item.event.header) ? item.event.header : {};
    if (raw.org !== org || raw.scope_id !== wg) {
      out.push(unverifiable(entry, 'header_invalid'));
      continue;
    }
    try {
      const { header, authorSig, authorKind } = await checkEvent(item.event, opened.log, options);
      const key = opened.keys.get(epochKey(WG, wg, header.epoch as number));
      if (key === undefined) {
        out.push({ ...entry, status: 'locked', header });
        continue;
      }
      const plaintext = await openEvent(key, item.event, b64uDecode(authorSig));
      const body = parseBody(plaintext);
      out.push({ ...entry, status: 'verified', header, body, bodyBytes: plaintext.length, authorKind });
    } catch (error) {
      out.push(unverifiable(entry, refusalCode(error)));
    }
  }
  return out;
}

function parseBody(plaintext: Uint8Array): unknown {
  try {
    return JSON.parse(fromUtf8(plaintext)) as unknown;
  } catch {
    throw new CryptoError('header_invalid');
  }
}

/** A query of a released workgroup: its kinds, optionally of one task or of one operation (`ref`). */
export interface SupportQuery {
  readonly kinds: readonly string[];
  readonly task?: string;
  readonly ref?: string;
}

const lhOf = (item: StoredEvent): number => {
  const header = isRecord(item.event) && isRecord(item.event.header) ? item.event.header : {};
  return Number.isSafeInteger(header.lh) ? (header.lh as number) : -1;
};

const sigOf = (event: unknown): string | null => (isRecord(event) && typeof event.sig === 'string' ? event.sig : null);

/**
 * The inputs this reader verified an entry with, by identity: the platform state and the verified log of the
 * organization. `openOrg` runs before every poll and wraps them anew, but keeps the same log while the hub has no new
 * entry; the keys do not change the verdict of an entry already verified.
 */
interface Inputs {
  readonly platform: PlatformState;
  readonly log: OpenedOrg['log'];
}

/** Each entry `pullSupport` stored verified, with the inputs it was verified with. */
const verifiedWith = new WeakMap<EventEntry, Inputs>();

/**
 * Whether the store holds `item` verified already under the inputs of this poll: the same signed event (its
 * signature) at its `scope_seq`, verified by this reader with the same platform state and the same verified log. The
 * support view polls the newest page again and again; checking and opening the events it holds once more was the most
 * of each poll's work and froze a phone for most of a second (ADR-086 section 1). Any change of those inputs (a
 * decertified platform device, a longer log) checks the whole page again (04-crypto.md section 5.12); locked and
 * unverifiable entries are always read again (a key or a log may have arrived).
 */
function heldVerified(held: ReadonlyMap<number, EventEntry> | undefined, item: StoredEvent, now: Inputs): boolean {
  const known = held?.get(item.scope_seq);
  const sig = sigOf(item.event);
  if (known === undefined || known.status !== 'verified' || sig === null || sigOf(known.event) !== sig) return false;
  const inputs = verifiedWith.get(known);
  return inputs !== undefined && inputs.platform === now.platform && inputs.log === now.log;
}

/** The opened organization for `items`; an `lh` beyond its verified head reads the log first. */
async function openedFor(context: Context, org: string, items: readonly StoredEvent[]): Promise<OpenedOrg> {
  const opened = context.store.getState().support.opened[org] ?? (await openOrg(context, org));
  return items.some((item) => lhOf(item) > opened.log.head.seq) ? openOrg(context, org) : opened;
}

/** The reader of a released workgroup for a list read page by page (`core/chat/session-files.ts`): it opens events with
 *  the person's own keys, as `pullSupport` does, and stores nothing. */
export function supportReader(context: Context) {
  return {
    client: context.client,
    read: async (org: string, wg: string, items: readonly StoredEvent[]): Promise<EventEntry[]> =>
      readEntries(await openedFor(context, org, items), platformOf(context), org, wg, items),
  };
}

/**
 * Reads the newest page of the query into the `events` slice – only the events the store does not hold verified yet
 * are checked and stored (`heldVerified`); returns the number of events of the page.
 */
export async function pullSupport(context: Context, org: string, wg: string, query: SupportQuery): Promise<number> {
  const { store } = context;
  const generation = store.generation;
  const platform = platformOf(context);
  const page = await eventsBefore(context.client, wg, query, NEWEST, PAGE_MAX);
  const opened = await openedFor(context, org, page.events);
  const now: Inputs = { platform, log: opened.log };
  const held = store.getState().events[wg]?.entries;
  const fresh = page.events.filter((item) => !heldVerified(held, item, now));
  const entries = await readEntries(opened, platform, org, wg, fresh);
  if (store.generation !== generation) return page.events.length;
  putEvents(store, wg, entries);
  for (const entry of entries) if (entry.status === 'verified') verifiedWith.set(entry, now);
  return page.events.length;
}

/** The names of a released workgroup from its newest verified `support.info`. */
export interface SupportInfo {
  readonly orgName: string;
  readonly wgName: string;
  /** User ID → name. */
  readonly members: ReadonlyMap<string, string>;
  /** The user that wrote it (a member with the release right). */
  readonly author: string;
}

const text = (value: unknown, max: number): value is string =>
  typeof value === 'string' && value.length > 0 && [...value].length <= max;

function infoOf(entry: EventEntry): SupportInfo | null {
  const body = entry.body;
  if (!isRecord(body) || !text(body.org_name, 200) || !text(body.wg_name, 200) || !isRecord(body.members)) return null;
  const members = Object.entries(body.members).filter((pair): pair is [string, string] => text(pair[1], 100));
  return {
    orgName: body.org_name,
    wgName: body.wg_name,
    members: new Map(members),
    author: entry.header!.author as string,
  };
}

const infos = new WeakMap<ScopeEvents, SupportInfo | null>();

/** Selector: the newest valid `support.info` of `wg` (null if none was read). */
export const selectInfo =
  (wg: string) =>
  (state: StoreState): SupportInfo | null => {
    const scope = state.events[wg];
    if (scope === undefined) return null;
    if (infos.has(scope)) return infos.get(scope)!;
    let found: SupportInfo | null = null;
    let seq = -1;
    for (const entry of scope.entries.values()) {
      if (entry.status !== 'verified' || entry.header!.kind !== INFO_KIND || entry.scopeSeq < seq) continue;
      const info = infoOf(entry);
      if (info === null) continue;
      found = info;
      seq = entry.scopeSeq;
    }
    infos.set(scope, found);
    return found;
  };

/** The access the person has on `wg` by the verified log and its roster (null: no release, or not in the roster). */
export function accessOf(state: StoreState, org: string, wg: string): Access | null {
  const opened = state.support.opened[org];
  const user = state.me.userId;
  const roster = rosterOf(state.orgs.platform?.state ?? null);
  if (opened === undefined || user === null || !opened.log.state.supportReads(roster, user, wg)) return null;
  return opened.log.state.supportWrites(roster, user, wg) ? 'write' : 'read';
}

/** Sends `text` as a prompt of `task` in `wg` of `org`, signed by the support person; returns its `scope_seq`. */
export async function sendSupportPrompt(
  context: Context,
  org: string,
  wg: string,
  task: string,
  text: string,
): Promise<number> {
  if (!sendable(text)) refuse(text.length > PROMPT_MAX ? 'size_exceeded' : 'request_invalid');
  const { store } = context;
  const generation = store.generation;
  const { userId, identity } = store.getState().me;
  if (userId === null || identity === null) refuse('unauthorized');
  const opened = await openOrg(context, org);
  if (accessOf(store.getState(), org, wg) !== 'write') refuse('forbidden');
  const state = opened.log.state;
  const epoch = state.epoch(WG, wg);
  const key = opened.keys.get(epochKey(WG, wg, epoch)) ?? refuse('epoch_stale');
  const now = context.now();
  const header = newHeader({
    id: uuid7(now),
    org,
    scope: WG,
    scope_id: wg,
    epoch,
    author: userId,
    kind: 'prompt',
    ts: formatTime(now),
    lh: opened.log.head.seq,
    wg,
    task,
  });
  const event = await sealEvent(key, header, bodyJson({ text, attachments: [] }), identity.sig.privateKey);
  const answer = await context.client.request('POST', `/v1/tasks/${encodeURIComponent(task)}/prompts`, {
    body: { event },
  });
  if (!isRecord(answer) || !Number.isSafeInteger(answer.scope_seq)) throw new HubError('unavailable', 200);
  const seq = answer.scope_seq as number;
  // an answer after a sign-out writes nothing into the next person's store (and reads nothing of it)
  if (store.generation !== generation) return seq;
  const entries = await readEntries(opened, platformOf(context), org, wg, [
    { scope_seq: seq, received_at: null, event },
  ]);
  if (store.generation !== generation) return seq;
  putEvents(store, wg, entries);
  return seq;
}
