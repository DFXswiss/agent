// U-WEB-direct-messages (ADR-1050 sections 1, 2 and 5): the conversations and messages of the hub read at request
// time, every message verified against the verified log of the org and opened for the signed-in person (a third
// person, the hub or a forged row gets no content), the readers from the log, sealing and sending with one new seal
// after `readers_changed`, and marking as read. The hub is a scriptable client double; the log and the messages are
// built with the real code (tests/core/direct/world.ts).
import { beforeEach, describe, expect, it } from 'vitest';
import * as D from '../../../src/core/crypto/direct';
import type { Sealed } from '../../../src/core/crypto/signed';
import { b64uDecode } from '../../../src/core/encoding/b64u';
import {
  CONVERSATIONS_MAX,
  loadConversations,
  loadThread,
  markRead,
  parseConversations,
  readersChanged,
  readersOf,
  sealDraft,
  sendSealed,
} from '../../../src/core/direct/messages';
import { HubError } from '../../../src/core/net/signedFetch';
import { setIdentity } from '../../../src/core/store/slices/me';
import { blockOrg } from '../../../src/core/store/slices/orgs';
import { SendError } from '../../../src/core/tasks/send';
import { idOf, T0 } from '../log/world';
import { type DirectWorld, directWorld } from './world';
import conversationsBasic from '../../../../contracts/fixtures/api/direct-messages-conversations.response/valid/basic.json';
import conversationsEmpty from '../../../../contracts/fixtures/api/direct-messages-conversations.response/valid/empty.json';
import conversationsPaged from '../../../../contracts/fixtures/api/direct-messages-conversations.response/valid/paged.json';
import conversationsNoTotal from '../../../../contracts/fixtures/api/direct-messages-conversations.response/invalid/no-total.json';
import conversationsNextBefore from '../../../../contracts/fixtures/api/direct-messages-conversations.response/invalid/next-before-not-uuid.json';
import conversationsExtra from '../../../../contracts/fixtures/api/direct-messages-conversations.response/invalid/extra-field.json';
import requestBefore from '../../../../contracts/fixtures/api/direct-messages-conversations.request/valid/before.json';
import requestBeforeInvalid from '../../../../contracts/fixtures/api/direct-messages-conversations.request/invalid/before-not-uuid.json';
import listBasic from '../../../../contracts/fixtures/api/direct-messages-list.response/valid/basic.json';
import listReply from '../../../../contracts/fixtures/api/direct-messages-list.response/valid/reply.json';
import noTotal from '../../../../contracts/fixtures/api/direct-messages-list.response/invalid/no-total.json';
import textInClear from '../../../../contracts/fixtures/api/direct-messages-list.response/invalid/text-in-clear.json';
import totalNegative from '../../../../contracts/fixtures/api/direct-messages-list.response/invalid/total-negative.json';

const codeOf = async (run: () => Promise<unknown>): Promise<string> => {
  try {
    await run();
  } catch (error) {
    if (error instanceof SendError || error instanceof HubError) return error.code;
    throw error;
  }
  return 'none';
};

let w: DirectWorld;

beforeEach(async () => {
  w = await directWorld();
});

describe('the conversations', () => {
  it('reads a page of the conversations of the org with the hub figures, and the next page after `before`', async () => {
    const [m1, m2] = [await idOf('m1'), await idOf('m2')];
    w.client.on('GET /v1/direct-messages/conversations', () => ({
      org: w.org,
      unread: 3,
      total: 140,
      complete: false,
      next_before: w.carol.id,
      conversations: [
        { with: w.bob.id, last_id: m2, last_at: '2026-11-21T12:05:00.000Z', unread: 2, messages: 14 },
        { with: w.carol.id, last_id: m1, last_at: 'not a time', unread: 1, messages: 1 },
      ],
    }));
    const list = await loadConversations(w.context, w.org, 20);
    expect(w.client.calls[0]!.target).toBe(`/v1/direct-messages/conversations?org=${w.org}&limit=20`);
    expect(list).toEqual({
      unread: 3,
      total: 140,
      complete: false,
      nextBefore: w.carol.id,
      conversations: [
        { with: w.bob.id, lastId: m2, lastAt: Date.parse('2026-11-21T12:05:00.000Z'), unread: 2, messages: 14 },
        { with: w.carol.id, lastId: m1, lastAt: 0, unread: 1, messages: 1 },
      ],
    });
    await loadConversations(w.context, w.org);
    expect(w.client.calls[1]!.target).toBe(`/v1/direct-messages/conversations?org=${w.org}&limit=50`);
    await loadConversations(w.context, w.org, CONVERSATIONS_MAX, w.carol.id);
    expect(w.client.calls[2]!.target).toBe(
      `/v1/direct-messages/conversations?org=${w.org}&limit=100&before=${w.carol.id}`,
    );
  });

  it('refuses an answer out of form', async () => {
    const id = await idOf('a conversation');
    const good = { with: id, last_id: id, last_at: 't', unread: 0, messages: 1 };
    const page = { org: w.org, unread: 0, total: 1, complete: true, next_before: null, conversations: [good] };
    const without = (field: string) => Object.fromEntries(Object.entries(page).filter(([key]) => key !== field));
    for (const body of [
      null,
      ...Object.keys(page).map(without),
      { ...page, extra: 1 },
      { ...page, org: id },
      { ...page, unread: -1 },
      { ...page, total: 1.5 },
      { ...page, complete: 'yes' },
      { ...page, next_before: 'page-2', complete: false },
      // `complete` exactly when there is no next page
      { ...page, next_before: id },
      { ...page, complete: false },
      { ...page, conversations: {} },
      { ...page, conversations: Array.from({ length: CONVERSATIONS_MAX + 1 }, () => good) },
      { ...page, conversations: [null] },
      { ...page, conversations: [{ ...good, text: 'x' }] },
      { ...page, conversations: [{ ...good, messages: 0 }] },
      ...['with', 'last_id', 'last_at', 'unread', 'messages'].map((field) => ({
        ...page,
        conversations: [{ ...good, [field]: field === 'unread' || field === 'messages' ? 1.5 : '' }],
      })),
    ]) {
      expect(await codeOf(async () => parseConversations(body, w.org))).toBe('request_invalid');
    }
    expect(parseConversations({ ...page, conversations: Array(CONVERSATIONS_MAX).fill(good) }, w.org).total).toBe(1);
  });
});

describe('the messages of a conversation', () => {
  it('verifies and opens the messages of both persons, also one an agent of the other person signed', async () => {
    const first = await w.seal(w.bob, w.ada, 'Hallo Ada', { minutes: 1 });
    const second = await w.seal(w.ada, w.bob, 'Hallo Bob', { minutes: 2, replyTo: first.id });
    const third = await w.seal(w.bobBot, w.ada, 'from the agent of Bob', { from: w.bob, minutes: 3 });
    w.client.on('GET /v1/direct-messages', () => ({
      org: w.org,
      with: w.bob.id,
      unread: 2,
      total: 14,
      next_before: 'older',
      messages: [
        w.row(third, w.bob, w.bobBot, w.ada),
        w.row(second, w.ada, w.ada, w.bob, { read_at: '2026-11-21T12:10:00.000Z' }),
        w.row(first, w.bob, w.bob, w.ada),
      ],
    }));
    const thread = await loadThread(w.context, w.org, w.bob.id, 'before-id', 10);
    expect(w.client.calls[0]!.target).toBe(
      `/v1/direct-messages?org=${w.org}&with=${w.bob.id}&limit=10&before=before-id`,
    );
    expect(thread.unread).toBe(2);
    expect(thread.total).toBe(14);
    expect(thread.nextBefore).toBe('older');
    expect(thread.messages.map((m) => [m.text, m.status, m.from, m.agent, m.unread, m.replyTo])).toEqual([
      ['from the agent of Bob', 'verified', w.bob.id, true, true, null],
      ['Hallo Bob', 'verified', w.ada.id, false, false, first.id],
      ['Hallo Ada', 'verified', w.bob.id, false, true, null],
    ]);
    expect(thread.messages[2]!.at).toBe(T0 + 60_000);
    await loadThread(w.context, w.org, w.bob.id);
    expect(w.client.calls[1]!.target).toBe(`/v1/direct-messages?org=${w.org}&with=${w.bob.id}&limit=50`);
  });

  it('shows no content of a message that fails a check', async () => {
    const good = await w.seal(w.bob, w.ada, 'genuine', { minutes: 1 });
    const toCarol = await w.seal(w.bob, w.carol, 'for carol', { minutes: 2 });
    // a message sealed without the readers of the hub's log: ada holds no wrap
    const unwrapped = await D.sealMessage(
      { id: await idOf('no wrap'), org: w.org, author: w.bob.id, to: w.ada.id, reply_to: '', ts: good.at },
      w.readers(w.bob, w.carol),
      'no wrap for ada',
      w.bob.identity.sig.privateKey,
    );
    const noWrap = { id: unwrapped.header.id as string, sealed: unwrapped, at: good.at };
    // a reader that is no agent of either person
    const extra = await D.sealMessage(
      { id: await idOf('extra'), org: w.org, author: w.bob.id, to: w.ada.id, reply_to: '', ts: good.at },
      [...w.readers(w.bob, w.ada), { id: w.carol.id, kem: w.world.state.principals.get(w.carol.id)!.kem }],
      'carol reads along',
      w.bob.identity.sig.privateKey,
    );
    const extraReader = { id: extra.header.id as string, sealed: extra, at: good.at };
    const notPerson = await D.sealMessage(
      { id: await idOf('not to'), org: w.org, author: w.bob.id, to: w.ada.id, reply_to: '', ts: good.at },
      [{ id: w.bob.id, kem: w.world.state.principals.get(w.bob.id)!.kem }, ...w.readers(w.carol, w.carol).slice(0, 1)],
      'ada is no reader',
      w.bob.identity.sig.privateKey,
    );
    const noAda = { id: notPerson.header.id as string, sealed: notPerson, at: good.at };
    // every check passes, but the wrap named for ada is sealed to another key: it does not open
    const wrongKey = await D.sealMessage(
      { id: await idOf('wrong key'), org: w.org, author: w.bob.id, to: w.ada.id, reply_to: '', ts: good.at },
      w
        .readers(w.bob, w.ada)
        .map((reader) => (reader.id === w.ada.id ? { id: w.ada.id, kem: w.carol.identity.public().kem } : reader)),
      'closed to ada',
      w.bob.identity.sig.privateKey,
    );
    const closed = { id: wrongKey.header.id as string, sealed: wrongKey, at: good.at };
    const tampered: Sealed = { ...good.sealed, sig: good.sealed.sig.replace(/^./, (c) => (c === 'A' ? 'B' : 'A')) };
    const rows = [
      w.row(good, w.bob, w.bob, w.ada, { id: 'another-id' }),
      w.row(good, w.bob, w.bob, w.ada, { org: 'another-org' }),
      w.row(good, w.carol, w.carol, w.ada),
      w.row(good, w.bob, w.bob, w.ada, { reply_to: good.id }),
      w.row(good, w.bob, w.carol, w.ada),
      w.row(good, w.bob, w.stranger, w.ada),
      w.row(toCarol, w.bob, w.bob, w.carol),
      w.row({ ...good, sealed: tampered }, w.bob, w.bob, w.ada),
      w.row(good, w.bob, w.bob, w.ada, { message: { header: good.sealed.header } }),
      w.row(noWrap, w.bob, w.bob, w.ada),
      w.row(extraReader, w.bob, w.bob, w.ada),
      w.row(noAda, w.bob, w.bob, w.ada),
      w.row(closed, w.bob, w.bob, w.ada),
      w.row(good, w.bob, w.bob, w.ada, { created_at: 'garbage' }),
    ];
    w.client.on('GET /v1/direct-messages', () => ({
      org: w.org,
      with: w.bob.id,
      unread: 0,
      total: 1,
      next_before: null,
      messages: rows,
    }));
    const thread = await loadThread(w.context, w.org, w.bob.id);
    expect(thread.messages.map((m) => m.status)).toEqual([...Array(13).fill('unverifiable'), 'verified']);
    expect(thread.messages.every((m) => (m.status === 'verified') === (m.text !== null))).toBe(true);
    expect(thread.messages[13]!.at).toBe(0);
    expect(thread.nextBefore).toBeNull();
  });

  it('refuses an answer out of form and needs the session, the identity and a verified, unblocked log', async () => {
    const head = { org: w.org, with: w.bob.id, unread: 0, total: 1, next_before: null };
    w.client.on('GET /v1/direct-messages', () => ({ ...head, messages: [{ id: 'x' }] }));
    expect(await codeOf(() => loadThread(w.context, w.org, w.bob.id))).toBe('request_invalid');
    for (const body of [
      null,
      // an answer about another organization or another person than asked for, or without them
      { ...head, org: await idOf('another org'), messages: [] },
      { ...head, with: w.carol.id, messages: [] },
      { ...head, org: undefined, with: undefined, messages: [] },
      { ...head, unread: 'x', messages: [] },
      { ...head, messages: {} },
      { ...head, next_before: 5, messages: [] },
      { org: w.org, with: w.bob.id, unread: 0, next_before: null, messages: [] },
      { ...head, total: 1.5, messages: [] },
      // the hub's answers out of form (contracts/fixtures/api/direct-messages-list.response/invalid), for this person
      { ...noTotal, org: w.org, with: w.bob.id },
      { ...totalNegative, org: w.org, with: w.bob.id },
    ]) {
      w.client.on('GET /v1/direct-messages', () => body);
      expect(await codeOf(() => loadThread(w.context, w.org, w.bob.id))).toBe('request_invalid');
    }
    // the same answer for the person asked for is read
    w.client.on('GET /v1/direct-messages', () => ({ ...head, messages: [] }));
    expect((await loadThread(w.context, w.org, w.bob.id)).total).toBe(1);
    const base = { id: 'i', org: 'o', from: 'f', author: 'a', to: 't', reply_to: null, created_at: 'c', read_at: null };
    // a field the hub never sends (like a text in the clear) makes the row out of form, as in the list of conversations
    for (const patch of [{ reply_to: 5 }, { read_at: 5 }, { from: '' }, { text: 'hi' }, { extra: null }]) {
      w.client.on('GET /v1/direct-messages', () => ({ ...head, messages: [{ ...base, ...patch }] }));
      expect(await codeOf(() => loadThread(w.context, w.org, w.bob.id))).toBe('request_invalid');
    }
    expect(await codeOf(() => loadThread(w.context, 'unknown-org', w.bob.id))).toBe('log_empty');
    blockOrg(w.store, w.org, { code: 'log_fork', stored: null, served: null, lh: null });
    expect(await codeOf(() => loadThread(w.context, w.org, w.bob.id))).toBe('log_fork');
    setIdentity(w.store, null);
    expect(await codeOf(() => loadThread(w.context, w.org, w.bob.id))).toBe('unauthorized');
    w.store.update('me', (me) => ({ ...me, userId: null }));
    expect(await codeOf(() => loadThread(w.context, w.org, w.bob.id))).toBe('unauthorized');
  });
});

describe('the shared fixtures of the hub (contracts/fixtures/api/direct-messages-*)', () => {
  it('reads the conversations as the hub answers them', () => {
    expect(parseConversations(conversationsBasic, conversationsBasic.org)).toEqual({
      unread: 1,
      total: 1,
      complete: true,
      nextBefore: null,
      conversations: [
        {
          with: conversationsBasic.conversations[0]!.with,
          lastId: conversationsBasic.conversations[0]!.last_id,
          lastAt: Date.parse(conversationsBasic.conversations[0]!.last_at),
          unread: 1,
          messages: 3,
        },
      ],
    });
    expect(parseConversations(conversationsEmpty, conversationsEmpty.org)).toEqual({
      unread: 0,
      total: 0,
      complete: true,
      nextBefore: null,
      conversations: [],
    });
    // a page with more after it: the hub's total of all conversations, and the `before` of the next page
    expect(parseConversations(conversationsPaged, conversationsPaged.org)).toMatchObject({
      unread: 4,
      total: 140,
      complete: false,
      nextBefore: conversationsPaged.next_before,
    });
  });

  it('refuses the answers the hub never gives', async () => {
    for (const body of [conversationsNoTotal, conversationsNextBefore, conversationsExtra]) {
      expect(await codeOf(async () => parseConversations(body, body.org))).toBe('request_invalid');
    }
  });

  it('asks for the pages as the shared request fixtures name them', async () => {
    w.client.on('GET /v1/direct-messages/conversations', () => ({ ...conversationsEmpty, org: requestBefore.org }));
    await loadConversations(w.context, requestBefore.org, Number(requestBefore.limit), requestBefore.before);
    const query = new URL(w.client.calls[0]!.target, 'https://hub.example').searchParams;
    expect(Object.fromEntries(query)).toEqual(requestBefore);
    // the client pages only from a `next_before` it checked: an answer naming a `before` the hub refuses is refused
    const page = { ...conversationsPaged, next_before: requestBeforeInvalid.before };
    expect(await codeOf(async () => parseConversations(page, page.org))).toBe('request_invalid');
  });

  it('reads a page of a conversation with its total, and refuses a page with a text the hub sends in the clear', async () => {
    // a row with a field besides those of `direct_message_row` (here the text in the clear) is out of form
    w.client.on('GET /v1/direct-messages', () => textInClear);
    expect(await codeOf(() => loadThread(w.context, w.org, textInClear.with))).toBe('request_invalid');
    // the persons of the fixtures are not in this org's log: their messages are read, but none is verified
    for (const [body, total, next] of [
      [listBasic, 1, null],
      [listReply, 2, listReply.next_before],
    ] as const) {
      // the answer as for this org (the org the client asked for); its rows keep the fixture's org
      w.client.on('GET /v1/direct-messages', () => ({ ...body, org: w.org }));
      const thread = await loadThread(w.context, w.org, body.with);
      expect([thread.total, thread.unread, thread.nextBefore]).toEqual([total, body.unread, next]);
      expect(thread.messages.map((m) => [m.id, m.status, m.text])).toEqual(
        body.messages.map((m) => [m.id, 'unverifiable', null]),
      );
    }
  });
});

describe('the readers', () => {
  it('are both persons and their active agents from the verified log', () => {
    expect(readersOf(w.world.state, w.ada.id, w.bob.id).map((r) => r.id)).toEqual([w.ada.id, w.bob.id, w.bobBot.id]);
    expect(readersOf(w.world.state, w.ada.id, w.bob.id)[2]!.kem).toBe(w.bobBot.identity.public().kem);
  });

  it('refuses oneself, a device, an agent, a stranger and a sender who is no member', async () => {
    for (const [a, b] of [
      [w.ada.id, w.ada.id],
      [w.ada.id, w.dev.id],
      [w.ada.id, w.bobBot.id],
      [w.ada.id, w.stranger.id],
      [w.stranger.id, w.ada.id],
    ] as const) {
      expect(await codeOf(async () => readersOf(w.world.state, a, b))).toBe('forbidden');
    }
  });
});

describe('sending', () => {
  const draft = () => ({ org: w.org, to: w.bob.id, text: '  Hallo Bob\r\n  ', replyTo: null });

  it('seals a cleaned text for the readers of the log, signed by the signed-in person', async () => {
    const sealed = await sealDraft(w.context, { ...draft(), replyTo: await idOf('earlier') });
    const header = sealed.header;
    expect([header.org, header.author, header.to, header.reply_to]).toEqual([
      w.org,
      w.ada.id,
      w.bob.id,
      await idOf('earlier'),
    ]);
    expect(Object.keys(header.keys as object).sort()).toEqual([w.ada.id, w.bob.id, w.bobBot.id].sort());
    const body = await D.openMessage(sealed, b64uDecode(w.ada.identity.public().sig), w.bob.id, w.bob.identity.kem);
    expect(body.text).toBe('Hallo Bob');
    expect((await sealDraft(w.context, draft())).header.reply_to).toBe('');
  });

  it('sends the sealed message and returns the hub answer', async () => {
    const sealed = await sealDraft(w.context, draft());
    const id = sealed.header.id as string;
    w.client.on('POST /v1/direct-messages', () => ({ id, replayed: true, org: w.org }));
    expect(await sendSealed(w.context, draft(), sealed)).toEqual({ id, replayed: true });
    expect(w.client.calls[0]!.body).toEqual({ message: sealed });
    // an answer without `replayed`, or one that names another message than the sealed one, is out of form
    for (const answer of [{ id }, { id: await idOf('another message'), replayed: false }, { replayed: false }]) {
      w.client.on('POST /v1/direct-messages', () => answer);
      expect(await codeOf(() => sendSealed(w.context, draft(), sealed))).toBe('request_invalid');
    }
  });

  it('reads the log once more and seals once more when the readers changed, and gives up after that', async () => {
    const answers: unknown[] = [new HubError('conflict', 409, { reason: 'readers_changed', readers: [] })];
    w.client.on('POST /v1/direct-messages', (body) => {
      const next = answers.shift();
      if (next instanceof HubError) throw next;
      // the hub names the message it stored: the new seal
      return { id: (body as { message: Sealed }).message.header.id, replayed: false };
    });
    const sealed = await sealDraft(w.context, draft());
    const seen: Sealed[] = [];
    const sent = await sendSealed(w.context, draft(), sealed, (again) => seen.push(again));
    expect(sent).toEqual({ id: seen[0]!.header.id, replayed: false });
    expect(w.context.refreshLog).toHaveBeenCalledWith(w.org);
    expect(seen).toHaveLength(1);
    expect(seen[0]!.header.id).not.toBe(sealed.header.id);
    expect(w.client.of('POST /v1/direct-messages').map((call) => call.body)).toEqual([
      { message: sealed },
      { message: seen[0] },
    ]);
    // a second refusal is the answer; the default listener is used without one
    w.client.on('POST /v1/direct-messages', () => {
      throw new HubError('conflict', 409, { reason: 'readers_changed', readers: [] });
    });
    expect(await codeOf(() => sendSealed(w.context, draft(), sealed))).toBe('conflict');
  });

  it('reads no log and seals nothing again when the person signed out while the hub refused', async () => {
    const sealed = await sealDraft(w.context, draft());
    w.client.on('POST /v1/direct-messages', () => {
      w.context.store.reset();
      throw new HubError('conflict', 409, { reason: 'readers_changed', readers: [] });
    });
    const seen: Sealed[] = [];
    expect(await codeOf(() => sendSealed(w.context, draft(), sealed, (again) => seen.push(again)))).toBe('conflict');
    expect(w.context.refreshLog).not.toHaveBeenCalled();
    expect(seen).toEqual([]);
    expect(w.client.of('POST /v1/direct-messages')).toHaveLength(1);
  });

  it('passes every other refusal on', async () => {
    w.client.on('POST /v1/direct-messages', () => {
      throw new HubError('rate_limited', 429, null, 4);
    });
    const sealed = await sealDraft(w.context, draft());
    expect(await codeOf(() => sendSealed(w.context, draft(), sealed))).toBe('rate_limited');
    expect(w.context.refreshLog).not.toHaveBeenCalled();
  });

  it('tells readers_changed apart from other conflicts', () => {
    expect(readersChanged(new HubError('conflict', 409, { reason: 'readers_changed' }))).toBe(true);
    expect(readersChanged(new HubError('conflict', 409, { reason: 'other' }))).toBe(false);
    expect(readersChanged(new HubError('conflict', 409, null))).toBe(false);
    expect(readersChanged(new HubError('id_conflict', 409, { reason: 'readers_changed' }))).toBe(false);
    expect(readersChanged(new Error('conflict'))).toBe(false);
  });
});

describe('marking as read', () => {
  it('sends the conversation and the last message and returns the hub unread count', async () => {
    w.client.on('PUT /v1/direct-messages/read', () => ({ org: w.org, with: w.bob.id, unread: 1, marked: 2 }));
    expect(await markRead(w.context, w.org, w.bob.id, 'm9')).toBe(1);
    expect(w.client.calls[0]!.body).toEqual({ org: w.org, with: w.bob.id, until: 'm9' });
    w.client.on('PUT /v1/direct-messages/read', () => ({ unread: 'one' }));
    expect(await codeOf(() => markRead(w.context, w.org, w.bob.id, 'm9'))).toBe('request_invalid');
  });
});
