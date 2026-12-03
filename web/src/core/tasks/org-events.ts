// Sealed org-scope events of the captured tasks (ADR-107 section 3, ADR-455 sections 2, 3 and 6): `topic.profile`,
// `topic.fields`, `label.profile` and `view.profile` share one rule – any member of the org writes them (right
// `org_member`), header `ref` = the ID of the thing, `wg` and `task` empty, sealed under the org key – and one reading:
// the newest verified event of each `ref` describes the thing (`newestByRef`), the older ones are its history.
//
// - `writeOrgEvent` seals the body, sends it (`POST /v1/events`) and reads it into the store at once; returns the `ref`.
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
import type { StoredEvent } from '../net/sse';
import { isRecord } from '../registry';
import type { EventEntry, ScopeEvents } from '../store/slices/events';
import { orgEntry } from '../store/slices/orgs';
import { memoize } from '../store/selectors';
import type { StoreState } from '../store/store';
import type { TasksContext } from './pull';
import { SendError } from './send';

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

/** The `ref` of a stored event's header (null without one). */
function refOf(item: StoredEvent): string | null {
  const event = item.event as unknown;
  const header = isRecord(event) && isRecord(event.header) ? event.header : null;
  return header !== null && typeof header.ref === 'string' ? header.ref : null;
}

/**
 * Reads the newest event of `kind` of every one of `refs` from the hub into the store: the kind's events of the org
 * newest first (`GET /v1/scopes/{org}/events?kinds=<kind>`), page by page until each `ref` was met or the start is
 * reached (a `ref` without any event is new). Any failure to read is passed on: nothing may build on an unknown event;
 * a page that does not lead further back (`next_before` not below its own `before`) is `unavailable` (`eventsBefore`).
 */
export async function readRefs(
  context: TasksContext,
  org: string,
  kind: string,
  refs: readonly string[],
): Promise<void> {
  const wanted = new Set(refs);
  for (let before: number | null = NEWEST; before !== null && wanted.size > 0;) {
    const read = await readEvents(context, org, { kinds: [kind] }, before, PAGE_MAX);
    await context.ingest(org, org, read.events);
    // newest first: the first event met of a ref is its newest; one that did not verify leaves the ref unknown
    for (const item of [...read.events].reverse()) {
      const ref = refOf(item);
      if (ref === null || !wanted.delete(ref)) continue;
      if (!settled(context.store.getState(), org, item.scope_seq)) fail(LOCKED_CODE[kind] ?? 'locked');
    }
    before = read.nextBefore;
  }
}

/**
 * Reads every event of `kind` with `ref` from the hub into the store, newest first to the start
 * (`GET /v1/scopes/{org}/events?kinds=<kind>&ref=<ref>`): what is decided by the first event of a `ref` (the owner of a
 * view) is never decided on the bounded pull. Failures are passed on; a page that leads no further back is
 * `unavailable` (`eventsBefore`).
 */
export async function readRefToStart(context: TasksContext, org: string, kind: string, ref: string): Promise<void> {
  for (let before: number | null = NEWEST; before !== null;) {
    const read = await readEvents(context, org, { kinds: [kind], ref }, before, PAGE_MAX);
    await context.ingest(org, org, read.events);
    // the ref's newest event (the first page's last) must have verified or be locked (`readRefs`)
    const newest = before === NEWEST ? read.events.at(-1) : undefined;
    if (newest !== undefined && !settled(context.store.getState(), org, newest.scope_seq)) {
      fail(LOCKED_CODE[kind] ?? 'locked');
    }
    before = read.nextBefore;
  }
}

/**
 * Reads every event of `kind` of the org from the hub into the store, newest first to the start: what must hold for
 * every thing of a kind (a label name is free in the organization) is never decided on the bounded pull. Failures are
 * passed on.
 */
export async function readKindToStart(context: TasksContext, org: string, kind: string): Promise<void> {
  for (let before: number | null = NEWEST; before !== null;) {
    const read = await readEvents(context, org, { kinds: [kind] }, before, PAGE_MAX);
    await context.ingest(org, org, read.events);
    before = read.nextBefore;
  }
}

/** The code that refuses a change of a `ref` whose newest event is locked, by kind (the agent tool's codes). */
const LOCKED_CODE: Readonly<Record<string, string>> = {
  'topic.fields': 'definitions_locked',
  'label.profile': 'label_locked',
  'view.profile': 'view_locked',
};

/** Whether the newest event of `kind` with `ref` in `scope` is locked (this browser holds no key for it). */
export function refLocked(scope: ScopeEvents | undefined, kind: string, ref: string): boolean {
  if (scope === undefined) return false;
  let newest: EventEntry | null = null;
  for (const entry of scope.entries.values()) {
    if (entry.status !== 'verified' && entry.status !== 'locked') continue;
    if (entry.header!.kind !== kind || entry.header!.ref !== ref) continue;
    if (newest === null || entry.scopeSeq > newest.scopeSeq) newest = entry;
  }
  return newest?.status === 'locked';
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
