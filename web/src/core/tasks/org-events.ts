// Sealed org-scope events of the captured tasks (ADR-107 section 3, ADR-455 sections 2, 3 and 6): `topic.profile`,
// `topic.fields`, `label.profile` and `view.profile` share one rule – any member of the org writes them (right
// `org_member`), header `ref` = the ID of the thing, `wg` and `task` empty, sealed under the org key – and one reading:
// the newest verified event of each `ref` describes the thing (`newestByRef`), the older ones are its history.
//
// - `writeOrgEvent` seals the body, sends it (`POST /v1/events`) and reads it into the store at once (not after a
//   sign-out); returns the `ref`.
//   A change of an existing `ref` (`changeOrgEvent`) never builds on the bounded pull of the store: it reads the
//   `ref`'s newest event from the hub first (`readRefs`) and refuses while that is unknown – the read failed, or the
//   newest event is locked.
// - `newestByRef` is memoized per scope and kind: `ref` → the newest verified entry (ascending `scope_seq`).
// - `refEntries` lists the verified entries of every `ref` in `scope_seq` order (the views need the first author).
// - A hub that does not know one of the kinds of ADR-455 refuses a write with `kind_not_allowed`; it is
//   `ticketing_unsupported` here (the screens say the hub does not support it yet, like the links of an older hub).
import { bodyJson } from '../encoding/json';
import { uuid7 } from '../encoding/ids';
import { formatTime } from '../encoding/time';
import { newHeader, sealEvent } from '../crypto/event';
import { epochKey, ORG } from '../log/state';
import { eventsBefore, type EventsBefore, type EventsQuery, NEWEST, PAGE_MAX } from '../net/pages';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { type EventEntry, kindOf, type ScopeEvents } from '../store/slices/events';
import { orgEntry } from '../store/slices/orgs';
import { memoize } from '../store/selectors';
import { setPage } from '../store/slices/pages';
import type { Store, StoreState } from '../store/store';
import { pagesKey } from './paged-list';
import type { TasksContext } from './pull';
import { SendError, sendErrorCode } from './send';

function fail(code: string): never {
  throw new SendError(code);
}

/** The kinds of ADR-455 an older hub does not accept yet. */
export const TICKETING_KINDS: ReadonlySet<string> = new Set([
  'topic.fields',
  'task.fields',
  'label.profile',
  'view.profile',
]);

/**
 * A failed read of events of `kinds` as the screens name it (ADR-455 section 9): an older hub answers a query that
 * names one of `TICKETING_KINDS` with `400 request_invalid` (the kind is unknown to it; `eventsBefore` passes it on
 * without taking it for a hub without `before`) – that is `ticketing_unsupported`, as a refused write. Any other failure
 * as it came. The one place every read of the new kinds goes through.
 */
export function ticketingRead(error: unknown, kinds: readonly string[]): unknown {
  const unknownKind = error instanceof HubError && error.code === 'request_invalid';
  return unknownKind && kinds.some((kind) => TICKETING_KINDS.has(kind))
    ? new SendError('ticketing_unsupported')
    : error;
}

/** `eventsBefore` of `kinds`, its refusal named by `ticketingRead`. */
export async function readEvents(
  context: TasksContext,
  scopeId: string,
  query: EventsQuery & { readonly kinds: readonly string[] },
  before: number,
  limit: number,
): Promise<EventsBefore> {
  try {
    return await eventsBefore(context.client, scopeId, query, before, limit);
  } catch (error) {
    throw ticketingRead(error, query.kinds);
  }
}

/**
 * Sends one sealed event (`POST /v1/events`) and returns the hub's result. A hub that refuses one of
 * `TICKETING_KINDS` with `kind_not_allowed` does not support it yet: `ticketing_unsupported`.
 */
export async function postEvent(context: TasksContext, kind: string, event: unknown): Promise<unknown> {
  try {
    return await context.client.request('POST', '/v1/events', { body: { events: [{ event }] } });
  } catch (error) {
    if (error instanceof HubError && error.code === 'kind_not_allowed' && TICKETING_KINDS.has(kind)) {
      fail('ticketing_unsupported');
    }
    throw error;
  }
}

/**
 * Whether the store holds the event `seq` of `scope` verified or locked: an event that did not verify (or was not kept)
 * leaves what it says unknown, so a writer refuses to build on what is older.
 */
export function settled(state: StoreState, scope: string, seq: number): boolean {
  const status = state.events[scope]?.entries.get(seq)?.status;
  return status === 'verified' || status === 'locked';
}

/**
 * Reads the events of `kind` with `ref` from the hub into the store, newest first
 * (`GET /v1/scopes/{org}/events?kinds=<kind>&ref=<ref>`), page by page: with `toStart` to the start, else until the
 * `ref`'s newest event was met (the last event of the first non-empty page; a page may be empty and still lead further
 * back) or the start is reached (a `ref` without any event is new). The newest event must have verified or be locked:
 * one that did not leaves the `ref` unknown (`definitions_locked`, `label_locked`, `view_locked`; else `locked`).
 * Failures are passed on; a page that leads no further back is `unavailable` (`eventsBefore`). An answer after a
 * sign-out enters nothing and is `unauthorized`: nothing may build on the next person's store.
 */
async function readRef(context: TasksContext, org: string, kind: string, ref: string, toStart: boolean) {
  const generation = context.store.generation;
  const track = toStart ? tracker(context.store, org, kind, ref) : null;
  let found = false;
  try {
    for (let before: number | null = NEWEST; before !== null && (toStart || !found);) {
      const read = await readEvents(context, org, { kinds: [kind], ref }, before, PAGE_MAX);
      // an answer after a sign-out writes nothing into the next person's store
      if (context.store.generation !== generation) fail('unauthorized');
      // the store evicted what this read holds: the ref is not read to the start (`tracker`)
      if (track !== null && !track.held()) break;
      track?.claim(read.nextBefore);
      await context.ingest(org, org, read.events);
      // a sign-out while the page entered the store: refused as such, not as a lock of the next person's store
      if (context.store.generation !== generation) fail('unauthorized');
      const newest = found ? undefined : read.events.at(-1);
      if (newest !== undefined) {
        found = true;
        if (!settled(context.store.getState(), org, newest.scope_seq)) fail(LOCKED_CODE[kind] ?? 'locked');
      }
      before = read.nextBefore;
    }
  } catch (error) {
    track?.failed(error);
    throw error;
  }
  track?.ended();
}

/**
 * The paged list of a read to the start (`readToStart`), kept in the `pages` slice while the read runs: it exists
 * from the first page on with the boundary of what is read so far (`claim`: `next_before` of the page, before the page
 * enters the store; null at the start), so when the store evicts one of its events the boundary rises
 * (`slices/events.ts` `raiseBoundaries`) – the read stops before its next claim (`held` false; a raise after the last
 * claim stays in the list as it is) and the kind or `ref` does not count as read to the start until it is read again.
 * After a sign-out the tracker writes nothing and holds nothing: `setPage` would start from an empty list and mark the
 * kind or `ref` read to the start in the next person's store.
 */
function tracker(store: Store, org: string, kind: string, ref?: string) {
  const generation = store.generation;
  const key = toStartKey(org, kind, ref);
  const query = { kinds: [kind], ...(ref !== undefined && { ref }) };
  let claimed: number | null = NEWEST;
  // an answer after a sign-out writes nothing into the next person's store
  const live = () => store.generation === generation;
  setPage(store, key, { status: 'loading', code: null, before: NEWEST, list: { scope: org, query } });
  return {
    // only called right after `held` was true (no await in between): the store was not reset
    claim(before: number | null) {
      claimed = before;
      setPage(store, key, { before });
    },
    held: () => live() && store.getState().pages[key]?.before === claimed,
    ended: () => {
      if (live()) setPage(store, key, { status: 'ready' });
    },
    failed: (error: unknown) => {
      if (live()) setPage(store, key, { status: 'error', code: sendErrorCode(error) });
    },
  };
}

/**
 * Reads the newest event of `kind` of every one of `refs` from the hub into the store (`readRef`, one `ref` filter
 * each). Any failure to read is passed on: nothing may build on an unknown event.
 */
export async function readRefs(
  context: TasksContext,
  org: string,
  kind: string,
  refs: readonly string[],
): Promise<void> {
  for (const ref of new Set(refs)) await readRef(context, org, kind, ref, false);
}

/**
 * Reads every event of `kind` with `ref` from the hub into the store, newest first to the start (`readRef`): what is
 * decided by the first event of a `ref` (the owner of a view) is never decided on the bounded pull.
 */
export async function readRefToStart(context: TasksContext, org: string, kind: string, ref: string): Promise<void> {
  await readRef(context, org, kind, ref, true);
}

/** The paged list of the events of `kind` in `org` (with `ref`: of that `ref` only), in the `pages` slice. */
const toStartKey = (org: string, kind: string, ref?: string): string =>
  pagesKey({ org, scope: org, query: { kinds: [kind], ...(ref !== undefined && { ref }) } });

/**
 * Records that every event of `kind` in `org` (with `ref`: of that `ref`) is in the store, to the start: a paged list
 * without a further page (`before` null). The reads to the start keep that list themselves (`tracker`); this is for a
 * state built otherwise (tests).
 */
export function markReadToStart(store: Store, org: string, kind: string, ref?: string): void {
  const query = { kinds: [kind], ...(ref !== undefined && { ref }) };
  setPage(store, toStartKey(org, kind, ref), {
    status: 'ready',
    code: null,
    before: null,
    list: { scope: org, query },
  });
}

/** Whether every event of `kind` in `org` (with `ref`: of that `ref`) is in the store (`markReadToStart`). */
export function readToStart(state: StoreState, org: string, kind: string, ref?: string): boolean {
  const page = state.pages[toStartKey(org, kind, ref)];
  return page !== undefined && page.status === 'ready' && page.before === null;
}

/**
 * Reads every event of `kind` of the org from the hub into the store, newest first to the start (`tracker`): what must
 * hold for every thing of a kind (a label name is free in the organization) is never decided on the bounded pull.
 * Returns the number of events read. Failures are passed on. After a sign-out nothing enters the store and the read
 * stops.
 */
export async function readKindToStart(context: TasksContext, org: string, kind: string): Promise<number> {
  const track = tracker(context.store, org, kind);
  let count = 0;
  try {
    for (let before: number | null = NEWEST; before !== null;) {
      const read = await readEvents(context, org, { kinds: [kind] }, before, PAGE_MAX);
      // the store evicted what this read holds, or a sign-out reset it: the kind is not read to the start (`tracker`)
      if (!track.held()) break;
      track.claim(read.nextBefore);
      await context.ingest(org, org, read.events);
      count += read.events.length;
      before = read.nextBefore;
    }
  } catch (error) {
    track.failed(error);
    throw error;
  }
  track.ended();
  return count;
}

const loads = new WeakMap<object, Map<string, Promise<number>>>();

/**
 * The list of views, labels or field definitions of `org`: every event of `kind`, to the start (`readKindToStart`) –
 * what a list shows is decided by events older than any bounded pull (the owner of a view is the author of its first
 * event; a label or a topic's definitions whose newest event lies far back must not vanish from the list). Read once
 * while it stays read to the start (`readToStart`); a boundary the store raised by evicting one of its events reads it
 * again. Concurrent callers share one read; returns the number of events read (0 when nothing was read).
 */
export function loadKindToStart(context: TasksContext, org: string, kind: string): Promise<number> {
  const store = context.store;
  if (readToStart(store.getState(), org, kind)) return Promise.resolve(0);
  const running = loads.get(store) ?? new Map<string, Promise<number>>();
  loads.set(store, running);
  const key = `${store.generation} ${org} ${kind}`;
  const known = running.get(key);
  if (known !== undefined) return known;
  const read = readKindToStart(context, org, kind).finally(() => running.delete(key));
  running.set(key, read);
  return read;
}

/** The code that refuses a change of a `ref` whose newest event is locked, by kind (the agent tool's codes). */
const LOCKED_CODE: Readonly<Record<string, string>> = {
  'topic.fields': 'definitions_locked',
  'label.profile': 'label_locked',
  'view.profile': 'view_locked',
};

/**
 * Whether the newest event of `kind` with `ref` in `scope` leaves its content unknown: locked (this browser holds no
 * key for it) or unverifiable (by its unchecked header).
 */
export function refLocked(scope: ScopeEvents | undefined, kind: string, ref: string): boolean {
  if (scope === undefined) return false;
  let newest: EventEntry | null = null;
  for (const entry of scope.entries.values()) {
    if (entry.status === 'pending') continue;
    const raw = isRecord(entry.event) && isRecord(entry.event.header) ? entry.event.header : {};
    if (kindOf(entry) !== kind || (entry.header?.ref ?? raw.ref) !== ref) continue;
    if (newest === null || entry.scopeSeq > newest.scopeSeq) newest = entry;
  }
  return newest !== null && newest.status !== 'verified';
}

/**
 * Seals `body` as an org-scope event of `kind` with `ref` (a new UUIDv7 when absent), sends it and reads it into the
 * store; returns the `ref`. A given `ref` is a change: `changeOrgEvent` (read first, refused while unknown).
 */
export function writeOrgEvent(
  context: TasksContext,
  org: string,
  kind: string,
  body: unknown,
  ref?: string,
): Promise<string> {
  return ref === undefined
    ? sendOrgEvent(context, org, kind, body, uuid7(context.now()))
    : changeOrgEvent(context, org, kind, ref, () => body);
}

/**
 * Changes `ref`: reads its newest event from the hub (`readRefs`), then `change` builds the body over the store that
 * now holds it (it may refuse by throwing), and the body is sent. Refuses without a signed-in identity
 * (`unauthorized`), a usable log (the blocked code, `log_empty`), membership (`forbidden`) or the org key
 * (`epoch_stale`) before reading; a failed read is passed on, and a `ref` whose newest event is locked – its current
 * content is unknown – is refused (`definitions_locked`, `label_locked`, `view_locked`; else `locked`).
 */
export async function changeOrgEvent(
  context: TasksContext,
  org: string,
  kind: string,
  ref: string,
  change: (state: StoreState) => unknown,
  read: 'newest' | 'all' = 'newest',
): Promise<string> {
  writable(context, org);
  if (read === 'all') await readRefToStart(context, org, kind, ref);
  else await readRefs(context, org, kind, [ref]);
  const state = context.store.getState();
  if (refLocked(state.events[org], kind, ref)) fail(LOCKED_CODE[kind] ?? 'locked');
  return sendOrgEvent(context, org, kind, change(state), ref);
}

/** What a write needs, or the refusal (`changeOrgEvent`). */
function writable(context: TasksContext, org: string) {
  const { userId, identity } = context.store.getState().me;
  const entry = orgEntry(context.store.getState().orgs, org);
  if (userId === null || identity === null) fail('unauthorized');
  if (entry.blocked !== null) fail(entry.blocked.code);
  const log = entry.log ?? fail('log_empty');
  if (log.state.member(userId) === null) fail('forbidden');
  const epoch = log.state.epoch(ORG, org);
  const key = entry.keys.get(epochKey(ORG, org, epoch)) ?? fail('epoch_stale');
  return { userId, identity, log, epoch, key };
}

async function sendOrgEvent(
  context: TasksContext,
  org: string,
  kind: string,
  body: unknown,
  id: string,
): Promise<string> {
  const { userId, identity, log, epoch, key } = writable(context, org);
  const generation = context.store.generation;
  const now = context.now();
  const header = newHeader({
    id: uuid7(now),
    org,
    scope: ORG,
    scope_id: org,
    epoch,
    author: userId,
    kind,
    ts: formatTime(now),
    lh: log.head.seq,
    ref: id,
  });
  const event = await sealEvent(key, header, bodyJson(body), identity.sig.privateKey);
  const answer = await postEvent(context, kind, event);
  const result = isRecord(answer) && Array.isArray(answer.results) ? answer.results[0] : null;
  if (!isRecord(result) || result.scope_id !== org || !Number.isSafeInteger(result.scope_seq)) {
    throw new HubError('unavailable', 200);
  }
  // an answer after a sign-out writes nothing into the next person's store
  if (context.store.generation !== generation) return id;
  await context.ingest(org, org, [{ scope_seq: result.scope_seq as number, received_at: null, event }]);
  return id;
}

type ByRef = ReadonlyMap<string, readonly EventEntry[]>;
const byScope = new WeakMap<ScopeEvents, Map<string, ByRef>>();

/**
 * `ref` → the verified entries of `kind` in `scope` in ascending `scope_seq` (memoized per scope and kind); with
 * `locked` the locked ones too (the first event of a view names its owner whether this browser opens it or not, as
 * the agent tool counts it).
 */
export function refEntries(scope: ScopeEvents, kind: string, locked = false): ByRef {
  let kinds = byScope.get(scope);
  if (kinds === undefined) {
    kinds = new Map();
    byScope.set(scope, kinds);
  }
  const key = locked ? `${kind}|locked` : kind;
  const known = kinds.get(key);
  if (known !== undefined) return known;
  const found = new Map<string, EventEntry[]>();
  const counted = (entry: EventEntry) => entry.status === 'verified' || (locked && entry.status === 'locked');
  const entries = [...scope.entries.values()]
    .filter((entry) => counted(entry) && entry.header!.kind === kind)
    .sort((a, b) => a.scopeSeq - b.scopeSeq);
  for (const entry of entries) {
    const ref = entry.header!.ref as string;
    const list = found.get(ref);
    if (list === undefined) found.set(ref, [entry]);
    else list.push(entry);
  }
  kinds.set(key, found);
  return found;
}

const newest = memoize(
  (found: ByRef): ReadonlyMap<string, EventEntry> => new Map([...found].map(([ref, list]) => [ref, list.at(-1)!])),
);

/** `ref` → the newest verified entry of `kind` in `scope` (the same map while the scope is unchanged). */
export function newestByRef(scope: ScopeEvents, kind: string): ReadonlyMap<string, EventEntry> {
  return newest(refEntries(scope, kind));
}
