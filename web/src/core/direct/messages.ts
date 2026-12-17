// Direct messages between members of an organization in the web client (ADR-1050): the hub's conversations and
// messages read at request time (nothing is kept across loads, CONTRIBUTING.md "The frontend shows what the database
// holds"), every message verified and opened in this browser, and sending and marking as read.
//
// - Readers (section 1): the two persons and the active agents of both in the verified log of the organization; the
//   client computes them from its own log, the hub only refuses a set that differs from its log (`409 conflict`
//   `readers_changed`), and the client then reads the log once more and seals once more.
// - Verification (section 5): the row names the two persons of the conversation; the header matches the row (`id`,
//   `org`, `author`, `to`, `reply_to`); the author is in the verified log and acts for the sender; every reader of the
//   header is one of the two persons or an agent of one of them, both persons are readers; the signature verifies
//   under the author's signing key of the log. Only then the wrap of the signed-in user opens `DMK` and the body. A
//   message that fails any check shows no content (`unverifiable`).
// - Figures: the unread counts are the hub's; the client counts nothing.
import { b64uDecode } from '../encoding/b64u';
import { isUuid7, uuid7 } from '../encoding/ids';
import { formatTime, parseTime } from '../encoding/time';
import * as D from '../crypto/direct';
import { cleanText } from '../crypto/community';
import type { Identity } from '../crypto/keys';
import type { Sealed } from '../crypto/signed';
import { type OrgState, USER } from '../log/state';
import { HubError } from '../net/signedFetch';
import { isRecord } from '../registry';
import { orgEntry } from '../store/slices/orgs';
import type { TasksContext } from '../tasks/pull';
import { SendError } from '../tasks/send';

/** The page size of a conversation and of the list of conversations (the hub's default). */
export const PAGE = 50;

/** One conversation of the signed-in person, as the hub lists it. */
export interface Conversation {
  /** The other person. */
  readonly with: string;
  readonly lastId: string;
  /** The time of the newest message (Unix ms; 0 if the hub's time cannot be read). */
  readonly lastAt: number;
  /** The hub's count of messages to the signed-in person not read yet. */
  readonly unread: number;
  /** The hub's count of messages of the conversation. */
  readonly messages: number;
}

/** One page of the signed-in person's conversations, as the hub lists them. */
export interface Conversations {
  readonly unread: number;
  /** The hub's count of all conversations of the signed-in person in the org (counted in the database). */
  readonly total: number;
  /** False when conversations follow after this page (`nextBefore` is then set). */
  readonly complete: boolean;
  /** The `before` of the next page (the other person of this page's last conversation), null on the last page. */
  readonly nextBefore: string | null;
  readonly conversations: readonly Conversation[];
}

/** One message as the screen shows it. */
export interface DirectMessage {
  readonly id: string;
  /** The sender person. */
  readonly from: string;
  /** The principal that signed it: the sender or one of its agents. */
  readonly author: string;
  readonly to: string;
  readonly replyTo: string | null;
  /** The hub's receive time (Unix ms). */
  readonly at: number;
  /** Sent to the signed-in person and not read yet (the hub's `read_at`). */
  readonly unread: boolean;
  /** `verified`: every check passed and `text` is the opened body; `unverifiable`: no content is shown. */
  readonly status: 'verified' | 'unverifiable';
  readonly text: string | null;
  /** A verified message signed by an agent of the sender (not the person's own browser). */
  readonly agent: boolean;
}

export interface Thread {
  /** The hub's count of the messages of the whole conversation. */
  readonly total: number;
  /** The hub's count of messages to the signed-in person not read yet. */
  readonly unread: number;
  /** Newest first, as the hub pages them. */
  readonly messages: readonly DirectMessage[];
  /** The message to page on from (`before`), null at the start of the conversation. */
  readonly nextBefore: string | null;
}

function invalid(): never {
  throw new HubError('request_invalid', 200);
}

const isText = (value: unknown): value is string => typeof value === 'string' && value !== '';
const isCount = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) >= 0;

function timeOf(text: string): number {
  try {
    return parseTime(text);
  } catch {
    return 0;
  }
}

/** The most conversations of one page (`limit` 1-100 of `GET /v1/direct-messages/conversations`). */
export const CONVERSATIONS_MAX = 100;

const CONVERSATION_KEYS = new Set(['with', 'last_id', 'last_at', 'unread', 'messages']);
const CONVERSATIONS_KEYS = new Set(['org', 'unread', 'total', 'complete', 'next_before', 'conversations']);

/** Whether `value` holds no field besides `keys` (the hub's answer has `additionalProperties: false`). */
const onlyKeys = (value: Readonly<Record<string, unknown>>, keys: ReadonlySet<string>): boolean =>
  Object.keys(value).every((key) => keys.has(key));

function parseConversation(value: unknown): Conversation {
  if (
    !isRecord(value) ||
    !onlyKeys(value, CONVERSATION_KEYS) ||
    !isUuid7(value.with) ||
    !isUuid7(value.last_id) ||
    !isText(value.last_at) ||
    !isCount(value.unread) ||
    !isCount(value.messages) ||
    value.messages < 1
  ) {
    invalid();
  }
  return {
    with: value.with,
    lastId: value.last_id,
    lastAt: timeOf(value.last_at),
    unread: value.unread,
    messages: value.messages,
  };
}

/**
 * `GET /v1/direct-messages/conversations` of `org` (`request_invalid` for an answer out of form: every field present,
 * no other field, the org asked for, `complete` exactly when `next_before` is null, at most `CONVERSATIONS_MAX` rows).
 */
export function parseConversations(body: unknown, org: string): Conversations {
  if (
    !isRecord(body) ||
    !onlyKeys(body, CONVERSATIONS_KEYS) ||
    body.org !== org ||
    !isCount(body.unread) ||
    !isCount(body.total) ||
    typeof body.complete !== 'boolean' ||
    !(body.next_before === null || isUuid7(body.next_before)) ||
    body.complete !== (body.next_before === null) ||
    !Array.isArray(body.conversations) ||
    body.conversations.length > CONVERSATIONS_MAX
  ) {
    invalid();
  }
  return {
    unread: body.unread,
    total: body.total,
    complete: body.complete,
    nextBefore: body.next_before,
    conversations: body.conversations.map(parseConversation),
  };
}

/** The signed-in person, the unlocked identity and the verified log of `org` (a blocked org refuses everything). */
function viewer(context: TasksContext, org: string): { me: string; identity: Identity; state: OrgState } {
  const { userId, identity } = context.store.getState().me;
  const entry = orgEntry(context.store.getState().orgs, org);
  if (userId === null || identity === null) throw new SendError('unauthorized');
  if (entry.blocked !== null) throw new SendError(entry.blocked.code);
  if (entry.log === null) throw new SendError('log_empty');
  return { me: userId, identity, state: entry.log.state };
}

/**
 * One page of the signed-in person's conversations in `org`, newest first, with the hub's counts; `before` is the
 * `nextBefore` of the page before it (null: the newest page).
 */
export async function loadConversations(
  context: TasksContext,
  org: string,
  limit = PAGE,
  before: string | null = null,
): Promise<Conversations> {
  const query = new URLSearchParams({ org, limit: String(limit) });
  if (before !== null) query.set('before', before);
  return parseConversations(await context.client.request('GET', `/v1/direct-messages/conversations?${query}`), org);
}

interface Row {
  readonly id: string;
  readonly org: string;
  readonly from: string;
  readonly author: string;
  readonly to: string;
  readonly reply_to: string | null;
  readonly created_at: string;
  readonly read_at: string | null;
  readonly message: unknown;
}

/** The fields of a row of `GET /v1/direct-messages` (`objects.json#/$defs/direct_message_row`, no other field). */
const ROW_KEYS = new Set([
  'id',
  'org',
  'from',
  'author',
  'to',
  'reply_to',
  'thread',
  'created_at',
  'read_at',
  'message',
]);

function parseRow(value: unknown): Row {
  if (
    !isRecord(value) ||
    !onlyKeys(value, ROW_KEYS) ||
    !isText(value.id) ||
    !isText(value.org) ||
    !isText(value.from) ||
    !isText(value.author) ||
    !isText(value.to) ||
    !(value.reply_to === null || isText(value.reply_to)) ||
    !isText(value.created_at) ||
    !(value.read_at === null || isText(value.read_at))
  ) {
    invalid();
  }
  return value as unknown as Row;
}

/** Whether `principal` is `user` or one of its agents in `state` (removed ones included: the log keeps them). */
const actsFor = (state: OrgState, principal: string, user: string): boolean =>
  principal === user || state.principals.get(principal)?.parent === user;

/** Whether a row's message is signed by its author and matches the row and the log (section 5). */
async function checked(state: OrgState, row: Row): Promise<boolean> {
  const author = state.principals.get(row.author);
  if (author === undefined || !actsFor(state, row.author, row.from)) return false;
  let header: Record<string, unknown>;
  try {
    header = await D.verifyMessage(row.message, b64uDecode(author.sig, 32));
  } catch {
    return false;
  }
  const readers = Object.keys(header.keys as Record<string, string>);
  return (
    header.id === row.id &&
    header.org === row.org &&
    header.author === row.author &&
    header.to === row.to &&
    header.reply_to === (row.reply_to ?? '') &&
    readers.includes(row.from) &&
    readers.includes(row.to) &&
    readers.every((reader) => actsFor(state, reader, row.from) || actsFor(state, reader, row.to))
  );
}

/** Verifies and opens one row for the signed-in person (`me`) of the conversation with `other`. */
async function readRow(
  state: OrgState,
  me: string,
  identity: Identity,
  other: string,
  org: string,
  row: Row,
): Promise<DirectMessage> {
  const base = {
    id: row.id,
    from: row.from,
    author: row.author,
    to: row.to,
    replyTo: row.reply_to,
    at: timeOf(row.created_at),
    unread: row.to === me && row.read_at === null,
  };
  // an unverifiable message claims nothing about its author
  const failed = { ...base, status: 'unverifiable', text: null, agent: false } as const;
  const between = (row.from === me && row.to === other) || (row.from === other && row.to === me);
  if (row.org !== org || !between || !(await checked(state, row))) return failed;
  try {
    const sig = b64uDecode(state.principals.get(row.author)!.sig, 32);
    const body = await D.openMessage(row.message, sig, me, identity.kem);
    return { ...base, status: 'verified', text: body.text, agent: row.author !== row.from };
  } catch {
    return failed;
  }
}

/**
 * One page of the conversation with `other`, newest first, every message verified and opened (`request_invalid` for an
 * answer out of form or one about another organization or person than asked for).
 */
export async function loadThread(
  context: TasksContext,
  org: string,
  other: string,
  before: string | null = null,
  limit = PAGE,
): Promise<Thread> {
  const { me, identity, state } = viewer(context, org);
  const query = new URLSearchParams({ org, with: other, limit: String(limit) });
  if (before !== null) query.set('before', before);
  const body = await context.client.request('GET', `/v1/direct-messages?${query}`);
  if (
    !isRecord(body) ||
    body.org !== org ||
    body.with !== other ||
    !isCount(body.total) ||
    !isCount(body.unread) ||
    !Array.isArray(body.messages) ||
    !(body.next_before === null || isText(body.next_before))
  ) {
    invalid();
  }
  const rows = body.messages.map(parseRow);
  const messages: DirectMessage[] = [];
  for (const row of rows) messages.push(await readRow(state, me, identity, other, org, row));
  return { total: body.total, unread: body.unread, messages, nextBefore: body.next_before };
}

/** The readers of a message between `sender` and `recipient` (section 1): both persons and their active agents. */
export function readersOf(state: OrgState, sender: string, recipient: string): D.Reader[] {
  const persons = [sender, recipient];
  if (sender === recipient || persons.some((person) => state.member(person)?.kind !== USER)) {
    throw new SendError('forbidden');
  }
  const principals = [
    ...persons.map((person) => state.member(person)!),
    ...persons.flatMap((p) => state.activeAgents(p)),
  ];
  return principals.map((principal) => ({ id: principal.id, kem: principal.kem }));
}

/** What a person writes: the text (cleaned like a community text) to `to` in `org`, as an answer to `replyTo`. */
export interface Draft {
  readonly org: string;
  readonly to: string;
  readonly text: string;
  /** The message this one answers, null for none. */
  readonly replyTo: string | null;
}

/** Seals a draft for the readers of the verified log (`header_invalid` for a text that breaks the text rule). */
export async function sealDraft(context: TasksContext, draft: Draft): Promise<Sealed> {
  const { me, identity, state } = viewer(context, draft.org);
  const readers = readersOf(state, me, draft.to);
  const now = context.now();
  const input = {
    id: uuid7(now),
    org: draft.org,
    author: me,
    to: draft.to,
    reply_to: draft.replyTo ?? '',
    ts: formatTime(now),
  };
  return D.sealMessage(input, readers, cleanText(draft.text), identity.sig.privateKey);
}

/** `409 conflict` with the reason `readers_changed`: the hub's log names other readers than the client's. */
export function readersChanged(error: unknown): boolean {
  return (
    error instanceof HubError &&
    error.code === 'conflict' &&
    isRecord(error.detail) &&
    error.detail.reason === 'readers_changed'
  );
}

/** The hub's answer to a stored message. */
export interface Sent {
  readonly id: string;
  readonly replayed: boolean;
}

/** The hub's answer to the message `sealed` (`request_invalid` when it names another message). */
function parseSent(body: unknown, sealed: Sealed): Sent {
  if (!isRecord(body) || !isText(body.id) || body.id !== sealed.header.id || typeof body.replayed !== 'boolean') {
    invalid();
  }
  return { id: body.id, replayed: body.replayed };
}

/**
 * Sends a sealed draft. A hub whose log names other readers (`readers_changed`) makes the client read the log once
 * more, seal once more and send once more; `onSealed` hears of every sealed message, so that a caller can send the same
 * bytes again after a failure whose outcome is unknown (the hub answers `replayed` if the first attempt was stored).
 */
export async function sendSealed(
  context: TasksContext,
  draft: Draft,
  sealed: Sealed,
  onSealed: (sealed: Sealed) => void = () => undefined,
): Promise<Sent> {
  const generation = context.store.generation;
  const post = (message: Sealed) => context.client.request('POST', '/v1/direct-messages', { body: { message } });
  try {
    return parseSent(await post(sealed), sealed);
  } catch (error) {
    if (!readersChanged(error)) throw error;
    // an answer after a sign-out writes nothing into the next person's store: no log job, no second attempt
    if (context.store.generation !== generation) throw error;
  }
  await context.refreshLog(draft.org);
  const again = await sealDraft(context, draft);
  onSealed(again);
  return parseSent(await post(again), again);
}

/** Marks the messages from `other` up to and including `until` as read; returns the hub's unread count after it. */
export async function markRead(context: TasksContext, org: string, other: string, until: string): Promise<number> {
  const body = await context.client.request('PUT', '/v1/direct-messages/read', { body: { org, with: other, until } });
  if (!isRecord(body) || !isCount(body.unread)) invalid();
  return body.unread;
}
