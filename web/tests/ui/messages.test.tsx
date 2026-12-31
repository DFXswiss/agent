// U-WEB-ui-messages (ADR-1050 C8): the screens of the direct messages in jsdom against the world of
// tests/core/direct/world.ts (a verified log, real sealed messages) and a scripted hub - the routes behind the switch
// `direct_messages` and the hidden navigation entry, the landing page of the conversations (figures, rows, "Show all",
// "Write to"), their full list, a conversation (figures, the newest five messages, unverifiable messages, replies, the
// read position, the composer with its refusals and the repeat of the same sealed message) and its full list with
// "Load more", the reads again on the live frame and after a reconnect, and the link of the member list.
import { act, cleanup, fireEvent, renderHook, screen, waitFor, within } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { PlatformConfig } from '../../src/core/config/check';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { setConfig } from '../../src/core/store/slices/config';
import { setOnline } from '../../src/core/store/slices/connection';
import { pulse } from '../../src/core/store/slices/direct';
import { setIdentity } from '../../src/core/store/slices/me';
import { setLog } from '../../src/core/store/slices/orgs';
import { featureCheck } from '../../src/core/work/features';
import { I18nProvider } from '../../src/ui/i18n';
import { preloadScreens } from '../../src/ui/lazy/screen';
import { servedRoutes } from '../../src/ui/router';
import {
  ConversationScreen,
  MESSAGES_SHOWN,
  PREVIEW_CHARS,
  previewOf,
  quote,
  QUOTE_CHARS,
  ThreadScreen,
} from '../../src/ui/screens/messages/ConversationScreen';
import { useConversations, useThread } from '../../src/ui/screens/messages/data';
import { ConversationsScreen, MessagesScreen } from '../../src/ui/screens/messages/MessagesScreen';
import { nav } from '../../src/ui/screens/messages/nav';
import { routes } from '../../src/ui/screens/messages/routes';
import { MembersScreen } from '../../src/ui/screens/members/MembersScreen';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { type DirectWorld, directWorld } from '../core/direct/world';
import { idOf, T0 } from '../core/log/world';
import basic from '../../../contracts/fixtures/api/config.response/valid/basic.json';
import conversationsBasic from '../../../contracts/fixtures/api/direct-messages-conversations.response/valid/basic.json';
import conversationsPaged from '../../../contracts/fixtures/api/direct-messages-conversations.response/valid/paged.json';
import conversationsNoTotal from '../../../contracts/fixtures/api/direct-messages-conversations.response/invalid/no-total.json';
import listReply from '../../../contracts/fixtures/api/direct-messages-list.response/valid/reply.json';
import textInClear from '../../../contracts/fixtures/api/direct-messages-list.response/invalid/text-in-clear.json';
import { mount, names } from './org-world';
import { appStandIn } from './app-stand-in';
import { readOn } from './reach';

afterEach(() => vi.restoreAllMocks());

const config = (on: boolean) => ({ ...basic, features: { direct_messages: on } }) as PlatformConfig;

const ROUTES = [
  { path: '/o/:org/messages', element: <MessagesScreen /> },
  { path: '/o/:org/messages/all', element: <ConversationsScreen /> },
  { path: '/o/:org/messages/:member', element: <ConversationScreen /> },
  { path: '/o/:org/messages/:member/all', element: <ThreadScreen /> },
  { path: '/o/:org/members', element: <MembersScreen /> },
];

/** The world as the org-world helpers take it (ada is the signed-in user). */
const asOrg = (w: DirectWorld) => ({ ...w, me: w.ada }) as never;

async function setup() {
  const w = await directWorld();
  w.client.on(`GET /v1/scopes/${w.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
  names(asOrg(w), { [w.ada.id]: 'Ada', [w.bob.id]: 'Bob', [w.carol.id]: 'Carol' });
  setConfig(w.store, config(true));
  return w;
}

/** The newest message of a conversation (a UUIDv7, as the hub names it). */
const LAST = '01930020-0000-7000-8000-000000000020';

const conversation = (other: string, patch: Record<string, unknown> = {}) => ({
  with: other,
  last_id: LAST,
  last_at: '2026-11-21T12:05:00.000Z',
  unread: 0,
  messages: 3,
  ...patch,
});

/** The hub's answer of one page of conversations: by default the whole list, its `total` the hub's count. */
const page = (org: string, list: unknown[], extra: Record<string, unknown> = {}) => ({
  org,
  unread: 3,
  total: list.length,
  complete: true,
  next_before: null,
  conversations: list,
  ...extra,
});

function conversations(w: DirectWorld, list: unknown[], extra: Record<string, unknown> = {}) {
  w.client.on('GET /v1/direct-messages/conversations', () => page(w.org, list, extra));
}

const open = (w: DirectWorld, path: string) => mount(asOrg(w), ROUTES, path);

describe('routes and navigation', () => {
  it('registers four lazy routes of the feature, which none serves while it is off', async () => {
    expect(routes.map((route) => route.path)).toEqual([
      '/o/:org/messages',
      '/o/:org/messages/all',
      '/o/:org/messages/:member',
      '/o/:org/messages/:member/all',
    ]);
    expect(routes.every((route) => (route.handle as { feature: string }).feature === 'direct_messages')).toBe(true);
    expect(servedRoutes(routes, featureCheck(config(false)))).toEqual([]);
    expect(servedRoutes(routes, featureCheck(config(true)))).toHaveLength(4);
    await preloadScreens();
  });

  it('hides the navigation entry while the hub has the feature off', async () => {
    const w = await setup();
    expect(nav[0]!.hidden!(w.store.getState())).toBe(false);
    setConfig(w.store, config(false));
    expect(nav[0]!.hidden!(w.store.getState())).toBe(true);
    expect(nav[0]).toMatchObject({ to: '/o/:org/messages', category: 'org', nested: true, labelKey: 'messages.nav' });
  });
});

describe('the landing page of the conversations', () => {
  it('shows the figures, the newest ten conversations, "Show all" and the way to write to a member', async () => {
    const w = await setup();
    const others = await Promise.all(Array.from({ length: 8 }, (_, n) => idOf(`someone ${n}`)));
    // the newest ten of 1234 conversations: the figure and "Show all" are the hub's count, not the rows of the page
    conversations(
      w,
      [
        conversation(w.bob.id, { unread: 2, messages: 14 }),
        conversation(w.carol.id, { messages: 1, last_at: 'not a time' }),
        ...others.map((id) => conversation(id)),
      ],
      { complete: false, total: 1234, next_before: others[7] },
    );
    const { router } = open(w, `/o/${w.org}/messages`);
    expect(screen.getByTestId('direct.loading')).toBeInTheDocument();
    const rows = await screen.findAllByTestId('direct.conversation');
    expect(rows).toHaveLength(10);
    // the design's two-pane page: the newest conversation opens beside the list, marked in it
    expect(await screen.findByTestId('direct.conversation.screen')).toHaveAttribute('data-member', w.bob.id);
    expect(screen.getAllByTestId('direct.list.item')[0]).toHaveAttribute('data-current', 'true');
    expect(w.client.of('GET /v1/direct-messages/conversations')[0]!.target).toBe(
      `/v1/direct-messages/conversations?org=${w.org}&limit=10`,
    );
    expect(screen.getByTestId('direct.overview.figure.unread')).toHaveTextContent('3');
    expect(screen.getByTestId('direct.overview.figure.conversations')).toHaveTextContent('1,234');
    expect(screen.getByTestId('direct.overview.show-all')).toHaveTextContent('Show all 1,234');
    expect(within(rows[0]!).getByTestId('direct.conversation.name')).toHaveTextContent('Bob');
    expect(within(rows[0]!).getByTestId('direct.conversation.unread')).toHaveTextContent('2 unread');
    expect(within(rows[0]!).getByTestId('direct.conversation.count')).toHaveTextContent('14 messages');
    expect(within(rows[0]!).getByTestId('direct.conversation.time')).toBeInTheDocument();
    expect(rows[0]).toHaveAttribute('href', `/o/${w.org}/messages/${w.bob.id}`);
    expect(within(rows[1]!).queryByTestId('direct.conversation.unread')).toBeNull();
    expect(within(rows[1]!).getByTestId('direct.conversation.count')).toHaveTextContent('1 message');
    expect(within(rows[1]!).queryByTestId('direct.conversation.time')).toBeNull();
    expect(within(rows[2]!).getByTestId('direct.conversation.name')).toHaveTextContent('Name not known yet');
    expect(screen.getByTestId('direct.overview.show-all')).toHaveAttribute('href', `/o/${w.org}/messages/all`);
    // "Write to": the other user members only (no device, no agent, not oneself)
    const select = screen.getByTestId('direct.start.member');
    const options = within(select)
      .getAllByRole('option')
      .map((option) => option.textContent);
    expect(options).toEqual(['Choose a member', 'Bob', 'Carol']);
    expect(screen.getByTestId('direct.start.open')).toBeDisabled();
    fireEvent.submit(screen.getByTestId('direct.start'));
    expect(router.state.location.pathname).toBe(`/o/${w.org}/messages`);
    fireEvent.change(select, { target: { value: w.carol.id } });
    fireEvent.click(screen.getByTestId('direct.start.open'));
    expect(router.state.location.pathname).toBe(`/o/${w.org}/messages/${w.carol.id}`);
  });

  it('says so without conversations and without another member, and offers nothing to write before the log', async () => {
    const w = await setup();
    conversations(w, [], { unread: 0 });
    await w.world.batch(w.ada, [{ type: 'remove', subject: w.bob.id }]);
    await w.world.batch(w.ada, [{ type: 'remove', subject: w.carol.id }]);
    setLog(w.store, w.org, w.world.log!);
    open(w, `/o/${w.org}/messages`);
    expect(await screen.findByTestId('direct.empty')).toBeInTheDocument();
    expect(screen.getByTestId('direct.start.none')).toBeInTheDocument();
    expect(screen.queryByTestId('direct.overview.show-all')).toBeNull();
  });

  it.each([
    ['the landing page', ''],
    ['the full list', '/all'],
  ])(
    'shows nothing of the organization before on %s of another one while its read is pending',
    async (_name, suffix) => {
      const w = await setup();
      const pending: ((value: unknown) => void)[] = [];
      // A answers at once, B's read waits: the same screen stays mounted, only the organization of the address moves
      w.client.on('GET /v1/direct-messages/conversations', (_body, target) =>
        target.includes(`org=${w.org}&`)
          ? page(w.org, [conversation(w.bob.id, { unread: 7 })], { unread: 7 })
          : new Promise((resolve) => pending.push(resolve)),
      );
      const { router } = open(w, `/o/${w.org}/messages${suffix}`);
      expect(await screen.findByTestId('direct.conversation')).toBeInTheDocument();
      await act(() => router.navigate(`/o/other-org/messages${suffix}`));
      await waitFor(() => expect(pending).toHaveLength(1));
      expect(screen.getAllByTestId('direct.loading').length).toBeGreaterThan(0);
      expect(screen.queryByTestId('direct.conversation')).toBeNull();
      expect(screen.queryByTestId('direct.overview.figure.unread')).toBeNull();
      expect(screen.queryByText('7')).toBeNull();
      // B's own answer is shown once it is there
      await act(async () => pending[0]!(page('other-org', [conversation(w.carol.id)], { unread: 0 })));
      const [row] = await screen.findAllByTestId('direct.conversation');
      expect(row).toHaveAttribute('href', `/o/other-org/messages/${w.carol.id}`);
    },
  );

  it('shows a failure with "Try again", and reads again on the live frame and after a reconnect', async () => {
    const w = await setup();
    const answers: unknown[] = [new HubError('unavailable', 503)];
    w.client.on('GET /v1/direct-messages/conversations', () => {
      const next = answers.shift();
      if (next instanceof HubError) throw next;
      return page('unknown-org', [conversation(w.bob.id)], { unread: 0 });
    });
    open(w, '/o/unknown-org/messages');
    // the shared error page of a load (LoadError): the catalog's text, the code and "Try again"
    const failure = await screen.findByTestId('direct.error');
    expect(within(failure).getByTestId('load-error.code')).toHaveTextContent('unavailable');
    // without the log of the org there is nothing to write to yet
    expect(screen.queryByTestId('direct.start')).toBeNull();
    fireEvent.click(screen.getByTestId('load-error.retry'));
    expect(await screen.findByTestId('direct.conversation')).toBeInTheDocument();
    const reads = () => w.client.of('GET /v1/direct-messages/conversations').length;
    expect(reads()).toBe(2);
    act(() => pulse(w.store, 'unknown-org', w.bob.id));
    await waitFor(() => expect(reads()).toBe(3));
    act(() => w.store.update('connection', (c) => ({ ...c, round: c.round + 1 })));
    await waitFor(() => expect(reads()).toBe(4));
  });
});

describe('the full list of the conversations', () => {
  it('lists every conversation with its order, and its states', async () => {
    const w = await setup();
    conversations(w, [
      conversation(w.carol.id, { last_at: '2026-11-21T12:01:00.000Z' }),
      conversation(w.bob.id, { last_at: '2026-11-21T12:09:00.000Z' }),
      conversation(w.ada.id, { last_at: '2026-11-21T12:01:00.000Z' }),
    ]);
    const { router } = open(w, `/o/${w.org}/messages/all`);
    const names = async () =>
      (await screen.findAllByTestId('direct.conversation.name')).map((name) => name.textContent);
    // newest first; the same time orders by the other person's ID, descending
    const tie = [w.carol, w.ada].sort((a, b) => (a.id < b.id ? 1 : -1)).map((person) => person.name);
    expect(await names()).toEqual(['Bob', ...tie.map((name) => name[0]!.toUpperCase() + name.slice(1))]);
    fireEvent.change(screen.getByTestId('direct.all.sort'), { target: { value: 'name' } });
    await waitFor(() => expect(router.state.location.search).toBe('?sort=name'));
    expect(await names()).toEqual(['Ada', 'Bob', 'Carol']);
    expect(screen.getByTestId('direct.all.back')).toHaveAttribute('href', `/o/${w.org}/messages`);
  });

  it('reads the whole list page by page with "Load more" (the shared fixture of a paged answer)', async () => {
    const w = await setup();
    const older = await idOf('an older one');
    // the first page as the hub answers it (contracts/fixtures/api/direct-messages-conversations.response/valid/
    // paged.json); the next page repeats its last conversation (shown once) and adds an older one
    w.client.on('GET /v1/direct-messages/conversations', (_body, target) =>
      target.includes('before=')
        ? page(w.org, [conversationsPaged.conversations[0]!, conversation(older)], { unread: 0, total: 2 })
        : { ...conversationsPaged, org: w.org },
    );
    open(w, `/o/${w.org}/messages/all`);
    expect(await screen.findAllByTestId('direct.conversation')).toHaveLength(1);
    expect(w.client.of('GET /v1/direct-messages/conversations')[0]!.target).toBe(
      `/v1/direct-messages/conversations?org=${w.org}&limit=100`,
    );
    readOn('direct.all.rows');
    await waitFor(() => expect(screen.getAllByTestId('direct.conversation')).toHaveLength(2));
    expect(w.client.of('GET /v1/direct-messages/conversations')[1]!.target).toBe(
      `/v1/direct-messages/conversations?org=${w.org}&limit=100&before=${conversationsPaged.next_before}`,
    );
    // the last page has nothing more
    expect(screen.queryByTestId('direct.all.rows.older')).toBeNull();
  });

  it('says when "Load more" failed, keeps the rows and loads the page on the next try', async () => {
    const w = await setup();
    const older = await idOf('an older one');
    let fail = true;
    w.client.on('GET /v1/direct-messages/conversations', (_body, target) => {
      if (!target.includes('before=')) return { ...conversationsPaged, org: w.org };
      if (fail) throw new HubError('unavailable', 503);
      return page(w.org, [conversation(older)], { unread: 0, total: 2 });
    });
    open(w, `/o/${w.org}/messages/all`);
    expect(await screen.findAllByTestId('direct.conversation')).toHaveLength(1);
    expect(screen.queryByTestId('direct.all.more-error')).toBeNull();
    readOn('direct.all.rows');
    const alert = await screen.findByTestId('direct.all.more-error');
    // the error catalog's title of the code, as the paged lists of the members and devices say it
    expect(alert).toHaveAttribute('data-code', 'unavailable');
    expect(alert).toHaveAttribute('role', 'alert');
    expect(alert.textContent).not.toBe('');
    expect(screen.getAllByTestId('direct.conversation')).toHaveLength(1);
    fail = false;
    readOn('direct.all.rows');
    await waitFor(() => expect(screen.getAllByTestId('direct.conversation')).toHaveLength(2));
    expect(screen.queryByTestId('direct.all.more-error')).toBeNull();
  });

  it('keeps the order of the hub until every page is read, also after a failed one, and then orders by name', async () => {
    const w = await setup();
    const first = [conversation(w.carol.id, { last_at: '2026-11-21T12:09:00.000Z' }), conversation(w.bob.id)];
    let answer: (list: unknown[] | null) => void = () => undefined;
    w.client.on('GET /v1/direct-messages/conversations', (_body, target) => {
      if (!target.includes('before='))
        return page(w.org, first, { total: 3, complete: false, next_before: conversationsPaged.next_before });
      return new Promise((resolve, reject) => {
        answer = (list) =>
          list === null ? reject(new HubError('unavailable', 503)) : resolve(page(w.org, list, { total: 3 }));
      });
    });
    open(w, `/o/${w.org}/messages/all?sort=name`);
    const shown = () => screen.getAllByTestId('direct.conversation.name').map((name) => name.textContent);
    // the page asks for the rest by itself; a part of the list is never ordered by name
    await waitFor(() => expect(w.client.of('GET /v1/direct-messages/conversations')).toHaveLength(2));
    expect(shown()).toEqual(['Carol', 'Bob']);
    expect(screen.getByTestId('direct.all.reading')).toHaveTextContent('once the whole list is loaded');
    await act(async () => answer(null));
    expect(await screen.findByTestId('direct.all.more-error')).toHaveAttribute('data-code', 'unavailable');
    expect(shown()).toEqual(['Carol', 'Bob']);
    expect(screen.getByTestId('direct.all.reading')).toBeInTheDocument();
    // a failed page is read again on request only
    expect(w.client.of('GET /v1/direct-messages/conversations')).toHaveLength(2);
    readOn('direct.all.rows');
    await waitFor(() => expect(w.client.of('GET /v1/direct-messages/conversations')).toHaveLength(3));
    await act(async () => answer([conversation(w.ada.id, { last_at: '2026-11-21T12:01:00.000Z' })]));
    await waitFor(() => expect(shown()).toEqual(['Ada', 'Bob', 'Carol']));
    expect(screen.queryByTestId('direct.all.reading')).toBeNull();
    expect(screen.queryByTestId('direct.all.more-error')).toBeNull();
  });

  it('shows the loading state and the failure in place of the list, and the empty list', async () => {
    const w = await setup();
    w.client.on('GET /v1/direct-messages/conversations', () => {
      throw new HubError('forbidden', 403);
    });
    open(w, `/o/${w.org}/messages/all`);
    expect(screen.getByTestId('direct.loading')).toBeInTheDocument();
    // "forbidden" is the neutral page that never says whether something exists
    expect(await screen.findByTestId('direct.error')).toBeInTheDocument();
    expect(screen.getByTestId('not-available.title')).toBeInTheDocument();
    cleanup();
    const empty = await setup();
    conversations(empty, []);
    open(empty, `/o/${empty.org}/messages/all`);
    expect(await screen.findByTestId('direct.empty')).toBeInTheDocument();
    cleanup();
    // an answer without the hub's count is out of form: the page shows the failure, no count of its own
    const noTotal = await setup();
    noTotal.client.on('GET /v1/direct-messages/conversations', () => ({ ...conversationsNoTotal, org: noTotal.org }));
    open(noTotal, `/o/${noTotal.org}/messages`);
    expect(await screen.findByTestId('direct.error')).toBeInTheDocument();
    expect(screen.queryByTestId('direct.overview')).toBeNull();
  });
});

/** Bob's conversation with ada: bob's first message, ada's reply, one of bob's agent, one that fails its check. */
async function bobThread(w: DirectWorld, options: { more?: boolean } = {}) {
  const first = await w.seal(w.bob, w.ada, 'Hallo Ada, wie geht es?', { minutes: 1 });
  const reply = await w.seal(w.ada, w.bob, 'Gut, danke', { minutes: 2, replyTo: first.id });
  const agent = await w.seal(w.bobBot, w.ada, 'from the agent', { from: w.bob, minutes: 3 });
  const lost = await w.seal(w.bob, w.ada, 'answer to an old one', { minutes: 4, replyTo: await idOf('old') });
  const old = await w.seal(w.bob, w.ada, 'very old', { minutes: 0 });
  const rows = [
    w.row(lost, w.bob, w.bob, w.ada, { created_at: 'garbage' }),
    w.row(agent, w.bob, w.bobBot, w.ada),
    w.row(first, w.bob, w.carol, w.ada, { id: 'forged' }),
    w.row(reply, w.ada, w.ada, w.bob, { read_at: '2026-11-21T12:03:00.000Z' }),
    w.row(first, w.bob, w.bob, w.ada),
  ];
  w.client.on('GET /v1/direct-messages', (_body, target) => ({
    org: w.org,
    // the person asked for (a test that moves on to another conversation reads this answer for that person too)
    with: new URLSearchParams(target.split('?')[1]).get('with'),
    unread: 3,
    // the hub counts the whole conversation, more than this page holds
    total: 14,
    next_before: options.more === true && !target.includes('before=') ? 'page-2' : null,
    // the older page repeats the last message of the first one (read once) and adds the oldest
    messages: target.includes('before=') ? [rows[4], w.row(old, w.bob, w.bob, w.ada)] : rows,
  }));
  return { first, reply, agent, lost };
}

describe('a conversation', () => {
  it('shows the unread count and the newest messages newest first, with replies and unverifiable ones', async () => {
    const w = await setup();
    vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
    // the row of the conversations counts otherwise: "Show all" takes the hub's `total` of the conversation
    conversations(w, [conversation(w.bob.id, { messages: 3 })]);
    const { first } = await bobThread(w);
    open(w, `/o/${w.org}/messages/${w.bob.id}`);
    // the design's layout: the page "Messages", the card "Conversation with Bob" with the composer on top
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Messages');
    expect(screen.getByRole('heading', { level: 2, name: /^Conversation with/ })).toHaveTextContent(
      'Conversation with Bob',
    );
    // newest first on the page; read oldest first below, in the order of a chat
    const messages = (await screen.findAllByTestId('direct.message')).reverse();
    expect(messages.map((m) => within(m).getByTestId('direct.message.from').textContent)).toEqual([
      'Bob',
      'You',
      'Bob',
      'Bob (sent by an agent)',
      'Bob',
    ]);
    expect(within(messages[0]!).getByTestId('community.message.text')).toHaveTextContent('Hallo Ada, wie geht es?');
    expect(within(messages[0]!).getByTestId('direct.message.new')).toBeInTheDocument();
    expect(within(messages[1]!).queryByTestId('direct.message.new')).toBeNull();
    expect(within(messages[1]!).getByTestId('direct.message.reply-to')).toHaveTextContent(
      'In reply to: Hallo Ada, wie geht es?',
    );
    expect(within(messages[2]!).getByTestId('direct.message.unverifiable')).toBeInTheDocument();
    expect(within(messages[2]!).queryByTestId('direct.message.reply')).toBeNull();
    expect(within(messages[4]!).getByTestId('direct.message.reply-to')).toHaveTextContent(
      'In reply to an earlier message',
    );
    expect(within(messages[4]!).queryByTestId('direct.message.time')).toBeNull();
    expect(within(messages[0]!).getByTestId('direct.message.time')).toBeInTheDocument();
    expect(screen.getByTestId('direct.thread.figure.unread')).toHaveTextContent('3');
    expect(screen.queryByTestId('direct.thread.figure.last')).toBeNull();
    expect(screen.getByTestId('direct.thread.show-all')).toHaveTextContent('Show all 14');
    // beside the conversation the card of the conversations, with the shown one marked
    expect(screen.getByTestId('direct.side')).toBeInTheDocument();
    // a hidden page marks nothing read
    expect(w.client.of('PUT /v1/direct-messages/read')).toHaveLength(0);
    expect(first.id).toBeTruthy();
    // the page asks for the five messages it shows, no more
    const asked = w.client.of('GET /v1/direct-messages');
    const limits = asked.map((call) => new URL(call.target, 'https://hub').searchParams.get('limit'));
    expect(new Set(limits)).toEqual(new Set(['5']));
  });

  it('marks the newest unread message of the other person read while the page is visible', async () => {
    const w = await setup();
    vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible');
    conversations(w, []);
    const { lost } = await bobThread(w);
    let fail = true;
    w.client.on('PUT /v1/direct-messages/read', () => {
      if (fail) throw new HubError('unavailable', 503);
      return { unread: 0 };
    });
    open(w, `/o/${w.org}/messages/${w.bob.id}`);
    await waitFor(() => expect(w.client.of('PUT /v1/direct-messages/read')).toHaveLength(1));
    // the newest unread message from bob (newest first as the hub pages them)
    expect(w.client.of('PUT /v1/direct-messages/read')[0]!.body).toEqual({
      org: w.org,
      with: w.bob.id,
      until: lost.id,
    });
    // a failed mark is not repeated for the same answer of the hub, also when the page is hidden and shown again
    const reads = w.client.of('GET /v1/direct-messages').length;
    const visibility = vi.spyOn(document, 'visibilityState', 'get');
    for (const state of ['hidden', 'visible'] as const) {
      visibility.mockReturnValue(state);
      act(() => void document.dispatchEvent(new Event('visibilitychange')));
    }
    await act(async () => undefined);
    expect(w.client.of('PUT /v1/direct-messages/read')).toHaveLength(1);
    // the next answer (a live frame) still names the message unread: the mark is tried again, and its success reads
    // the conversation again
    fail = false;
    act(() => pulse(w.store, w.org, w.bob.id));
    await waitFor(() => expect(w.client.of('PUT /v1/direct-messages/read')).toHaveLength(2));
    expect(w.client.of('PUT /v1/direct-messages/read')[1]!.body).toEqual({
      org: w.org,
      with: w.bob.id,
      until: lost.id,
    });
    await waitFor(() => expect(w.client.of('GET /v1/direct-messages').length).toBe(reads + 2));
    // a mark that succeeded is not sent again, also when a later answer still names the message unread
    act(() => pulse(w.store, w.org, w.bob.id));
    await waitFor(() => expect(w.client.of('GET /v1/direct-messages').length).toBe(reads + 3));
    expect(w.client.of('PUT /v1/direct-messages/read')).toHaveLength(2);
  });

  it('moves no read position without an unread message of the other person among those shown', async () => {
    const w = await setup();
    vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible');
    conversations(w, []);
    const own = await Promise.all(
      Array.from({ length: MESSAGES_SHOWN }, (_, n) => w.seal(w.ada, w.bob, `mine ${n}`, { minutes: 20 - n })),
    );
    const old = await w.seal(w.bob, w.ada, 'unread and not shown', { minutes: 1 });
    w.client.on('GET /v1/direct-messages', () => ({
      org: w.org,
      with: w.bob.id,
      unread: 1,
      total: MESSAGES_SHOWN + 1,
      next_before: null,
      messages: [...own.map((m) => w.row(m, w.ada, w.ada, w.bob)), w.row(old, w.bob, w.bob, w.ada)],
    }));
    w.client.on('PUT /v1/direct-messages/read', () => ({ unread: 0 }));
    open(w, `/o/${w.org}/messages/${w.bob.id}`);
    expect(await screen.findAllByTestId('direct.message')).toHaveLength(MESSAGES_SHOWN);
    // the one more message is one link away
    expect(screen.getByTestId('direct.thread.show-all')).toHaveTextContent(`Show all ${MESSAGES_SHOWN + 1}`);
    expect(screen.queryByText('unread and not shown')).toBeNull();
    expect(w.client.of('PUT /v1/direct-messages/read')).toHaveLength(0);
  });

  it('sends the newest shown unread message as the read position, also with more unread ones than shown', async () => {
    const w = await setup();
    vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible');
    conversations(w, []);
    // 15 unread messages of bob, newest first as the hub pages them; the page shows the newest `MESSAGES_SHOWN`
    const sealed = await Promise.all(
      Array.from({ length: 15 }, (_, n) => w.seal(w.bob, w.ada, `unread ${n}`, { minutes: 30 - n })),
    );
    w.client.on('GET /v1/direct-messages', () => ({
      org: w.org,
      with: w.bob.id,
      unread: 15,
      total: 15,
      next_before: null,
      messages: sealed.map((m) => w.row(m, w.bob, w.bob, w.ada)),
    }));
    w.client.on('PUT /v1/direct-messages/read', () => ({ unread: 0 }));
    open(w, `/o/${w.org}/messages/${w.bob.id}`);
    expect(await screen.findAllByTestId('direct.message')).toHaveLength(MESSAGES_SHOWN);
    await waitFor(() => expect(w.client.of('PUT /v1/direct-messages/read')).toHaveLength(1));
    // one call with the newest shown message as `until`: the hub marks it and every older message of bob (a read
    // position); the client sends nothing per message and nothing for those it does not show
    expect(w.client.of('PUT /v1/direct-messages/read')[0]!.body).toEqual({
      org: w.org,
      with: w.bob.id,
      until: sealed[0]!.id,
    });
  });

  it('reads the conversation again after the read position moved', async () => {
    const w = await setup();
    vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible');
    conversations(w, []);
    await bobThread(w);
    w.client.on('PUT /v1/direct-messages/read', () => ({ unread: 0 }));
    open(w, `/o/${w.org}/messages/${w.bob.id}`);
    await waitFor(() => expect(w.client.of('GET /v1/direct-messages').length).toBe(2));
    // the figure "Last message" of a conversation whose newest message has a readable time
    cleanup();
    const w2 = await setup();
    vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
    conversations(w2, []);
    const message = await w2.seal(w2.bob, w2.ada, 'only one', { minutes: 5 });
    w2.client.on('GET /v1/direct-messages', () => ({
      org: w2.org,
      with: w2.bob.id,
      unread: 0,
      total: 1,
      next_before: null,
      messages: [w2.row(message, w2.bob, w2.bob, w2.ada, { read_at: '2026-11-21T12:06:00.000Z' })],
    }));
    open(w2, `/o/${w2.org}/messages/${w2.bob.id}`);
    expect(await screen.findAllByTestId('direct.message.time')).toHaveLength(1);
    // the whole conversation is on the page: no "Show all"
    expect(screen.queryByTestId('direct.thread.show-all')).toBeNull();
  });

  it("shows the hub's answers of the shared fixtures: a message it cannot verify, never a text in the clear", async () => {
    // contracts/fixtures/api/direct-messages-*: the persons of the fixtures are not in this org's log
    const w = await setup();
    vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
    w.client.on('GET /v1/direct-messages/conversations', () => conversationsBasic);
    w.client.on('GET /v1/direct-messages', () => textInClear);
    open(w, `/o/${w.org}/messages/${textInClear.with}`);
    // a page with a text in the clear is out of form: the failure, never the text
    expect(
      await within(await screen.findByTestId('direct.conversation.screen')).findByTestId('direct.error'),
    ).toBeInTheDocument();
    expect(screen.getByTestId('direct.conversation.screen')).not.toHaveTextContent(/\bhi\b/);
    cleanup();
    const reply = await setup();
    vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
    reply.client.on('GET /v1/direct-messages', () => ({ ...listReply, org: reply.org }));
    open(reply, `/o/${reply.org}/messages/${listReply.with}`);
    expect(await screen.findAllByTestId('direct.message')).toHaveLength(listReply.messages.length);
    expect(screen.getAllByTestId('direct.message.unverifiable')).toHaveLength(listReply.messages.length);
    expect(screen.getByTestId('direct.thread.figure.unread')).toHaveTextContent(String(listReply.unread));
    cleanup();
    const list = await setup();
    list.client.on('GET /v1/direct-messages/conversations', () => conversationsBasic);
    open(list, `/o/${conversationsBasic.org}/messages`);
    const row = await screen.findByTestId('direct.conversation');
    expect(within(row).getByTestId('direct.conversation.count')).toHaveTextContent('3 messages');
  });

  it('sends a message and a reply, with Enter, and reads the conversation again', async () => {
    const w = await setup();
    vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
    conversations(w, []);
    w.client.on('GET /v1/direct-messages', () => ({
      org: w.org,
      with: w.bob.id,
      unread: 0,
      total: 1,
      next_before: null,
      messages: [],
    }));
    open(w, `/o/${w.org}/messages/${w.bob.id}`);
    expect(await screen.findByTestId('direct.conversation.empty')).toBeInTheDocument();
    const posts: Record<string, unknown>[] = [];
    let release: () => void = () => undefined;
    w.client.on('POST /v1/direct-messages', async (body) => {
      posts.push((body as { message: Record<string, unknown> }).message);
      await new Promise<void>((resolve) => {
        release = resolve;
      });
      // the hub names the message it stored
      return { id: (body as { message: { header: { id: string } } }).message.header.id, replayed: false };
    });
    const field = screen.getByTestId('direct.composer.text');
    const send = screen.getByTestId('direct.composer.send');
    expect(send).toBeDisabled();
    // an empty text sends nothing, also not by the form
    fireEvent.submit(screen.getByTestId('direct.composer'));
    fireEvent.change(field, { target: { value: 'Hallo Bob' } });
    fireEvent.keyDown(field, { key: 'Enter', shiftKey: true });
    fireEvent.keyDown(field, { key: 'Enter', isComposing: true });
    fireEvent.keyDown(field, { key: 'a' });
    expect(posts).toHaveLength(0);
    fireEvent.keyDown(field, { key: 'Enter' });
    await waitFor(() => expect(posts).toHaveLength(1));
    expect(send).toHaveTextContent('Sending…');
    // what is typed while it is sent stays
    fireEvent.change(field, { target: { value: 'next one' } });
    const reads = w.client.of('GET /v1/direct-messages').length;
    await act(async () => release());
    await waitFor(() => expect(send).toHaveTextContent('Send'));
    expect(field).toHaveValue('next one');
    await waitFor(() => expect(w.client.of('GET /v1/direct-messages').length).toBe(reads + 1));
    const header = posts[0]!.header as Record<string, unknown>;
    expect([header.to, header.reply_to, header.author]).toEqual([w.bob.id, '', w.ada.id]);
    // a sent text is cleared
    fireEvent.click(send);
    await waitFor(() => expect(posts).toHaveLength(2));
    await act(async () => release());
    await waitFor(() => expect(field).toHaveValue(''));
  });

  it('answers a message and lets the answer be cancelled', async () => {
    const w = await setup();
    vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
    conversations(w, []);
    const { first } = await bobThread(w);
    const posts: Record<string, unknown>[] = [];
    w.client.on('POST /v1/direct-messages', (body) => {
      posts.push((body as { message: Record<string, unknown> }).message);
      // the hub names the message it stored
      return { id: (body as { message: { header: { id: string } } }).message.header.id, replayed: false };
    });
    open(w, `/o/${w.org}/messages/${w.bob.id}`);
    // the oldest message, last on the page (newest first)
    const messages = (await screen.findAllByTestId('direct.message')).reverse();
    fireEvent.click(within(messages[0]!).getByTestId('direct.message.reply'));
    expect(screen.getByTestId('direct.composer.replying')).toHaveTextContent('Replying to: Hallo Ada, wie geht es?');
    fireEvent.click(screen.getByTestId('direct.composer.replying.cancel'));
    expect(screen.queryByTestId('direct.composer.replying')).toBeNull();
    fireEvent.click(within(messages[0]!).getByTestId('direct.message.reply'));
    fireEvent.change(screen.getByTestId('direct.composer.text'), { target: { value: 'Ja' } });
    fireEvent.click(screen.getByTestId('direct.composer.send'));
    await waitFor(() => expect(posts).toHaveLength(1));
    expect((posts[0]!.header as Record<string, unknown>).reply_to).toBe(first.id);
    await waitFor(() => expect(screen.queryByTestId('direct.composer.replying')).toBeNull());
  });

  it('shows the refusals, and sends the same sealed message again after a failure with an unknown outcome', async () => {
    const w = await setup();
    vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
    conversations(w, []);
    w.client.on('GET /v1/direct-messages', () => ({
      org: w.org,
      with: w.bob.id,
      unread: 0,
      total: 1,
      next_before: null,
      messages: [],
    }));
    const refusals: HubError[] = [
      new HubError('unavailable', 503),
      new HubError('rate_limited', 429, null, 4),
      new HubError('rate_limited', 429),
      new HubError('forbidden', 403),
    ];
    const ids: unknown[] = [];
    w.client.on('POST /v1/direct-messages', (body) => {
      ids.push((body as { message: { header: Record<string, unknown> } }).message.header.id);
      const next = refusals.shift();
      if (next !== undefined) throw next;
      // the hub names the message it stored
      return { id: (body as { message: { header: { id: string } } }).message.header.id, replayed: true };
    });
    open(w, `/o/${w.org}/messages/${w.bob.id}`);
    const field = await screen.findByTestId('direct.composer.text');
    fireEvent.change(field, { target: { value: 'Hallo' } });
    const send = screen.getByTestId('direct.composer.send');
    const error = () => screen.findByTestId('direct.composer.error');
    fireEvent.click(send);
    expect(await error()).toHaveAttribute('data-code', 'unavailable');
    fireEvent.click(send);
    await waitFor(async () => expect(await error()).toHaveTextContent('wait 4 seconds'));
    fireEvent.click(send);
    await waitFor(async () => expect(await error()).toHaveTextContent('wait a moment'));
    fireEvent.click(send);
    await waitFor(async () => expect(await error()).toHaveAttribute('data-code', 'forbidden'));
    fireEvent.click(send);
    await waitFor(() => expect(field).toHaveValue(''));
    // the same bytes after `unavailable` and `rate_limited`, a new seal after the refusal `forbidden`
    expect(ids[1]).toBe(ids[0]);
    expect(ids[2]).toBe(ids[0]);
    expect(ids[3]).toBe(ids[0]);
    expect(ids[4]).not.toBe(ids[0]);
    // a changed text is sealed anew
    expect(ids).toHaveLength(5);
  });

  it('starts afresh in another conversation: no kept seal, text or answer of the one before reaches it', async () => {
    const w = await setup();
    vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
    conversations(w, []);
    const { first } = await bobThread(w);
    const posts: { header: Record<string, unknown> }[] = [];
    let fail = true;
    w.client.on('POST /v1/direct-messages', (body) => {
      posts.push((body as { message: { header: Record<string, unknown> } }).message);
      if (fail) throw new HubError('unavailable', 503);
      // the hub names the message it stored
      return { id: (body as { message: { header: { id: string } } }).message.header.id, replayed: false };
    });
    const { router } = open(w, `/o/${w.org}/messages/${w.bob.id}`);
    // an answer to bob, refused with an unknown outcome: its sealed bytes are kept for a repeat to bob
    fireEvent.click(
      within((await screen.findAllByTestId('direct.message')).at(-1)!).getByTestId('direct.message.reply'),
    );
    fireEvent.change(screen.getByTestId('direct.composer.text'), { target: { value: 'Hallo' } });
    fireEvent.click(screen.getByTestId('direct.composer.send'));
    expect(await screen.findByTestId('direct.composer.error')).toHaveAttribute('data-code', 'unavailable');
    expect(posts[0]!.header).toMatchObject({ to: w.bob.id, reply_to: first.id });
    // the same route, another person: a new page without the text, the answer or the refusal of bob's
    await act(() => router.navigate(`/o/${w.org}/messages/${w.carol.id}`));
    await waitFor(() =>
      expect(screen.getByRole('heading', { level: 2, name: /^Conversation with/ })).toHaveTextContent(
        'Conversation with Carol',
      ),
    );
    expect(screen.getByTestId('direct.composer.text')).toHaveValue('');
    expect(screen.queryByTestId('direct.composer.replying')).toBeNull();
    expect(screen.queryByTestId('direct.composer.error')).toBeNull();
    // the same text to carol is sealed anew, for carol
    fail = false;
    fireEvent.change(screen.getByTestId('direct.composer.text'), { target: { value: 'Hallo' } });
    fireEvent.click(screen.getByTestId('direct.composer.send'));
    await waitFor(() => expect(posts).toHaveLength(2));
    expect(posts[1]!.header).toMatchObject({ to: w.carol.id, reply_to: '' });
    expect(posts[1]!.header.id).not.toBe(posts[0]!.header.id);
  });

  it('counts down near the limit, refuses a text over it and says offline', async () => {
    const w = await setup();
    vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
    conversations(w, []);
    w.client.on('GET /v1/direct-messages', () => ({
      org: w.org,
      with: w.bob.id,
      unread: 0,
      total: 1,
      next_before: null,
      messages: [],
    }));
    open(w, `/o/${w.org}/messages/${w.bob.id}`);
    const field = await screen.findByTestId('direct.composer.text');
    expect(screen.queryByTestId('direct.composer.counter')).toBeNull();
    fireEvent.change(field, { target: { value: 'x'.repeat(1900) } });
    expect(screen.getByTestId('direct.composer.counter')).toHaveTextContent('100 characters left');
    fireEvent.change(field, { target: { value: 'x'.repeat(2003) } });
    expect(screen.getByTestId('direct.composer.counter')).toHaveTextContent('3 characters too many');
    expect(screen.getByTestId('direct.composer.send')).toBeDisabled();
    // a failure of this browser (no unlocked identity) is shown from the error catalog
    fireEvent.change(field, { target: { value: 'ok' } });
    act(() => setIdentity(w.store, null));
    fireEvent.click(screen.getByTestId('direct.composer.send'));
    expect(await screen.findByTestId('direct.composer.error')).toHaveAttribute('data-code', 'unauthorized');
    act(() => setOnline(w.store, false));
    expect(screen.getByTestId('direct.composer.send')).toHaveTextContent('Offline');
    expect(screen.getByTestId('direct.composer.send')).toBeDisabled();
  });

  it('offers no composer to a person who is no member, and waits for the log of an unknown org', async () => {
    const w = await setup();
    vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
    conversations(w, []);
    // what the hub still holds of a former conversation is shown, without "Reply"
    const former = await w.seal(w.carol, w.ada, 'from a former member', { minutes: 1 });
    await w.world.batch(w.ada, [{ type: 'remove', subject: w.carol.id }]);
    setLog(w.store, w.org, w.world.log!);
    w.client.on('GET /v1/direct-messages', () => ({
      org: w.org,
      with: w.carol.id,
      unread: 0,
      total: 1,
      next_before: null,
      messages: [w.row(former, w.carol, w.carol, w.ada)],
    }));
    open(w, `/o/${w.org}/messages/${w.carol.id}`);
    expect(await screen.findByTestId('direct.not-member')).toBeInTheDocument();
    expect(await screen.findByTestId('community.message.text')).toHaveTextContent('from a former member');
    expect(screen.queryByTestId('direct.message.reply')).toBeNull();
    expect(screen.queryByTestId('direct.composer')).toBeNull();
    cleanup();
    const other = await setup();
    conversations(other, []);
    open(other, `/o/unknown-org/messages/${other.bob.id}`);
    expect(screen.getAllByTestId('direct.loading').length).toBeGreaterThan(0);
    expect(screen.queryByTestId('direct.not-member')).toBeNull();
  });

  it('waits while the signed-in user is not known yet and reads the conversation once they are', async () => {
    const w = await setup();
    vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
    conversations(w, []);
    await bobThread(w);
    act(() => w.store.update('me', (me) => ({ ...me, userId: null })));
    open(w, `/o/${w.org}/messages/${w.bob.id}/all`);
    expect(screen.getByTestId('direct.loading')).toBeInTheDocument();
    expect(w.client.of('GET /v1/direct-messages')).toHaveLength(0);
    act(() => w.store.update('me', (me) => ({ ...me, userId: w.ada.id })));
    // whose own message is then "You"
    const senders = (await screen.findAllByTestId('direct.message.from')).map((node) => node.textContent);
    expect(senders).toContain('You');
    expect(screen.queryByTestId('direct.loading')).toBeNull();
  });

  it('shows a failure of the conversation with "Try again"', async () => {
    const w = await setup();
    conversations(w, []);
    w.client.on('GET /v1/direct-messages', () => {
      throw new HubError('unavailable', 503);
    });
    open(w, `/o/${w.org}/messages/${w.bob.id}`);
    expect(await screen.findByTestId('direct.error')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('load-error.retry'));
    await waitFor(() => expect(w.client.of('GET /v1/direct-messages')).toHaveLength(2));
    cleanup();
    // an expired session offers a fresh sign-in in place of the conversation
    const expired = await setup();
    conversations(expired, []);
    expired.client.on('GET /v1/direct-messages', () => {
      throw new HubError('session_expired', 401);
    });
    open(expired, `/o/${expired.org}/messages/${expired.bob.id}`);
    expect(await screen.findByTestId('session-expired.renew')).toBeInTheDocument();
  });
});

describe('the full list of a conversation', () => {
  it('lists the messages newest first, orders them and loads older ones', async () => {
    const w = await setup();
    await bobThread(w, { more: true });
    open(w, `/o/${w.org}/messages/${w.bob.id}/all`);
    const texts = async () =>
      (await screen.findAllByTestId('direct.message')).map(
        (m) => within(m).queryByTestId('community.message.text')?.textContent ?? null,
      );
    expect(await texts()).toHaveLength(5);
    expect(screen.queryByTestId('direct.message.reply')).toBeNull();
    readOn('direct.thread.all.rows');
    await waitFor(async () => expect(await texts()).toHaveLength(6));
    expect(w.client.of('GET /v1/direct-messages')[1]!.target).toContain('limit=50&before=page-2');
    fireEvent.change(screen.getByTestId('direct.thread.all.sort'), { target: { value: 'oldest' } });
    // a message without a readable time counts as the oldest
    await waitFor(async () => expect((await texts()).slice(0, 2)).toEqual(['answer to an old one', 'very old']));
    expect(screen.getByTestId('direct.thread.all.back')).toHaveAttribute('href', `/o/${w.org}/messages/${w.bob.id}`);
    // a new frame reads both loaded pages again, and the older one stays
    act(() => pulse(w.store, w.org, w.bob.id));
    await waitFor(() => expect(w.client.of('GET /v1/direct-messages')).toHaveLength(4));
    expect(w.client.of('GET /v1/direct-messages')[3]!.target).toContain('before=page-2');
    expect(await texts()).toHaveLength(6);
  });

  it('reads the older messages by itself when the oldest come first', async () => {
    const w = await setup();
    await bobThread(w, { more: true });
    open(w, `/o/${w.org}/messages/${w.bob.id}/all?sort=oldest`);
    await waitFor(() => expect(screen.getAllByTestId('direct.message')).toHaveLength(6));
    expect(w.client.of('GET /v1/direct-messages')[1]!.target).toContain('before=page-2');
  });

  it('says when "Load more" of the messages failed, until the newest page is read again', async () => {
    const w = await setup();
    const one = await w.seal(w.bob, w.ada, 'eins', { minutes: 1 });
    w.client.on('GET /v1/direct-messages', (_body, target) => {
      if (target.includes('before=')) throw new HubError('unavailable', 503);
      return {
        org: w.org,
        with: w.bob.id,
        unread: 0,
        total: 2,
        next_before: 'page-2',
        messages: [w.row(one, w.bob, w.bob, w.ada, { read_at: '2026-11-21T12:30:00.000Z' })],
      };
    });
    open(w, `/o/${w.org}/messages/${w.bob.id}/all`);
    expect(await screen.findAllByTestId('direct.message')).toHaveLength(1);
    readOn('direct.thread.all.rows');
    expect(await screen.findByTestId('direct.thread.all.more-error')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.getAllByTestId('direct.message')).toHaveLength(1);
    // a new read of the newest page (a live frame) starts the pages again, without the failure of the one before
    act(() => pulse(w.store, w.org, w.bob.id));
    await waitFor(() => expect(screen.queryByTestId('direct.thread.all.more-error')).toBeNull());
    expect(screen.getAllByTestId('direct.message')).toHaveLength(1);
  });

  it('shows the failure in place of the list, and an empty conversation', async () => {
    const w = await setup();
    w.client.on('GET /v1/direct-messages', () => {
      throw new HubError('forbidden', 403);
    });
    open(w, `/o/${w.org}/messages/${w.bob.id}/all`);
    expect(await screen.findByTestId('direct.error')).toBeInTheDocument();
    cleanup();
    const empty = await setup();
    empty.client.on('GET /v1/direct-messages', () => ({
      org: empty.org,
      with: empty.bob.id,
      unread: 0,
      total: 1,
      next_before: null,
      messages: [],
    }));
    open(empty, `/o/${empty.org}/messages/${empty.bob.id}/all`);
    expect(await screen.findByTestId('direct.conversation.empty')).toBeInTheDocument();
  });
});

describe('the reads of the screens', () => {
  function wrapper(w: DirectWorld) {
    const app = { store: w.store, tasks: w.context, client: w.client };
    return ({ children }: { readonly children: ReactNode }) => (
      <AppEnvProvider value={{ app: appStandIn(app), credentials: {} as never, origin: 'https://hub.example' }}>
        <I18nProvider value={createI18n('en')}>{children}</I18nProvider>
      </AppEnvProvider>
    );
  }

  it('shows the newest of two reads, also when the older one answers last', async () => {
    const w = await setup();
    const pending: ((value: unknown) => void)[] = [];
    w.client.on('GET /v1/direct-messages/conversations', () => new Promise((resolve) => pending.push(resolve)));
    const { result } = renderHook(() => useConversations(w.org), { wrapper: wrapper(w) });
    await waitFor(() => expect(pending).toHaveLength(1));
    act(() => pulse(w.store, w.org, w.bob.id));
    await waitFor(() => expect(pending).toHaveLength(2));
    await act(async () => pending[1]!(page(w.org, [], { unread: 2 })));
    await act(async () => pending[0]!(page(w.org, [], { unread: 1 })));
    expect(result.current.load).toEqual({
      status: 'ready',
      data: { unread: 2, total: 0, complete: true, nextBefore: null, conversations: [] },
    });
    // a failed read that was replaced says nothing either
    const failing = await setup();
    const waiting: ((error: unknown) => void)[] = [];
    failing.client.on(
      'GET /v1/direct-messages/conversations',
      () => new Promise((_resolve, reject) => waiting.push(reject)),
    );
    const second = renderHook(() => useConversations(failing.org), { wrapper: wrapper(failing) });
    await waitFor(() => expect(waiting).toHaveLength(1));
    second.unmount();
    await act(async () => waiting[0]!(new HubError('forbidden', 403)));
  });

  it('loads older pages only when there are some and one at a time, and keeps the view after a failure', async () => {
    const w = await setup();
    let older: (value: unknown) => void = () => undefined;
    let fail = false;
    w.client.on('GET /v1/direct-messages', (_body, target) => {
      if (!target.includes('before='))
        return { org: w.org, with: w.bob.id, unread: 0, total: 1, next_before: 'p2', messages: [] };
      if (fail) throw new HubError('unavailable', 503);
      return new Promise((resolve) => {
        older = resolve;
      });
    });
    const { result } = renderHook(({ ready }) => useThread(w.org, w.bob.id, ready), {
      wrapper: wrapper(w),
      initialProps: { ready: false },
    });
    // nothing to page from before the first page
    act(() => result.current.more());
    expect(result.current.load.status).toBe('loading');
    expect(w.client.of('GET /v1/direct-messages')).toHaveLength(0);
    // the log is there: the first page
    const hook = renderHook(() => useThread(w.org, w.bob.id, true), { wrapper: wrapper(w) });
    await waitFor(() => expect(hook.result.current.load.status).toBe('ready'));
    act(() => hook.result.current.more());
    expect(hook.result.current.busy).toBe(true);
    act(() => hook.result.current.more());
    expect(w.client.of('GET /v1/direct-messages').filter((c) => c.target.includes('before='))).toHaveLength(1);
    await act(async () => older({ org: w.org, with: w.bob.id, unread: 0, total: 1, next_before: null, messages: [] }));
    await waitFor(() => expect(hook.result.current.busy).toBe(false));
    const view = hook.result.current.load;
    expect(view.status === 'ready' && view.data.nextBefore).toBeNull();
    // at the start of the conversation there is nothing more
    act(() => hook.result.current.more());
    expect(hook.result.current.busy).toBe(false);
    // a failed page keeps what is shown
    fail = true;
    act(() => pulse(w.store, w.org, w.bob.id));
    await waitFor(() => {
      const load = hook.result.current.load;
      expect(load.status === 'ready' && load.data.nextBefore).toBe('p2');
    });
    act(() => hook.result.current.more());
    await waitFor(() => expect(hook.result.current.busy).toBe(false));
    expect(hook.result.current.load.status).toBe('ready');
  });
});

describe('a new read of a paged list', () => {
  const ids = (load: { readonly status: string; readonly data?: { readonly conversations: readonly unknown[] } }) =>
    load.data?.conversations.map((row) => (row as { readonly with: string }).with) ?? load.status;

  /** The conversations of `w` in pages of one row, each answer held until the test lets it go. */
  async function held() {
    const w = await setup();
    const rows = [w.bob.id, w.carol.id, w.ada.id];
    const waiting: { readonly before: string | null; readonly answer: (error?: Error) => Promise<void> }[] = [];
    w.client.on('GET /v1/direct-messages/conversations', (_body, target) => {
      const before = new URLSearchParams(target.split('?')[1]).get('before');
      const at = before === null ? 0 : rows.indexOf(before) + 1;
      return new Promise((resolve, reject) => {
        waiting.push({
          before,
          answer: (error) =>
            act(async () => {
              if (error !== undefined) reject(error);
              else
                resolve({
                  ...page(w.org, [conversation(rows[at]!)], { total: 3 }),
                  complete: at === rows.length - 1,
                  next_before: at === rows.length - 1 ? null : rows[at],
                });
            }),
        });
      });
    });
    const app = { store: w.store, tasks: w.context, client: w.client };
    const { result } = renderHook(() => useConversations(w.org, true), {
      wrapper: ({ children }: { readonly children: ReactNode }) => (
        <AppEnvProvider value={{ app: appStandIn(app), credentials: {} as never, origin: 'https://hub.example' }}>
          <I18nProvider value={createI18n('en')}>{children}</I18nProvider>
        </AppEnvProvider>
      ),
    });
    const next = async () => {
      await waitFor(() => expect(waiting.length).toBeGreaterThan(0));
      return waiting.shift()!;
    };
    const again = () => act(() => pulse(w.store, w.org, w.bob.id));
    await (await next()).answer();
    return { w, rows, result, next, again, waiting };
  }

  it('reads every loaded page again and shows them at once', async () => {
    const { rows, result, next, again, waiting } = await held();
    act(() => result.current.more());
    await (await next()).answer();
    expect(ids(result.current.load)).toEqual([rows[0], rows[1]]);
    again();
    await (await next()).answer();
    // the first page alone changes nothing yet
    expect(ids(result.current.load)).toEqual([rows[0], rows[1]]);
    const second = await next();
    expect(second.before).toBe(rows[0]);
    await second.answer();
    expect(ids(result.current.load)).toEqual([rows[0], rows[1]]);
    expect(result.current.load).toMatchObject({ data: { nextBefore: rows[1], complete: false, total: 3 } });
    // never more than what was loaded
    expect(waiting).toHaveLength(0);
  });

  it('counts a page that was read meanwhile, and drops one that answers after the new read', async () => {
    const { rows, result, next, again } = await held();
    // a further page answers while the list is read again: the new read holds it too
    act(() => result.current.more());
    const further = await next();
    again();
    const first = await next();
    await further.answer();
    expect(ids(result.current.load)).toEqual([rows[0], rows[1]]);
    await first.answer();
    await (await next()).answer();
    expect(ids(result.current.load)).toEqual([rows[0], rows[1]]);
    // a further page answers after the new read: dropped, whether it is there or failed
    for (const error of [undefined, new HubError('unavailable', 503)]) {
      act(() => result.current.more());
      const late = await next();
      again();
      await (await next()).answer();
      await (await next()).answer();
      await late.answer(error);
      expect(ids(result.current.load)).toEqual([rows[0], rows[1]]);
      expect(result.current).toMatchObject({ busy: false, moreError: null });
    }
  });

  it('keeps the newest page when a further one fails, and reads all of them after a failed newest page', async () => {
    const { rows, result, next, again, waiting } = await held();
    act(() => result.current.more());
    await (await next()).answer();
    again();
    await (await next()).answer(new HubError('unavailable', 503));
    expect(result.current.load).toEqual({ status: 'error', code: 'unavailable' });
    // nothing to page from below a failure
    act(() => result.current.more());
    expect(waiting).toHaveLength(0);
    act(() => result.current.reload());
    await (await next()).answer();
    await (await next()).answer();
    expect(ids(result.current.load)).toEqual([rows[0], rows[1]]);
    again();
    await (await next()).answer();
    await (await next()).answer(new HubError('unavailable', 503));
    expect(ids(result.current.load)).toEqual([rows[0]]);
    expect(result.current.moreError).toBe('unavailable');
    act(() => result.current.more());
    expect(result.current.moreError).toBeNull();
    await (await next()).answer();
    expect(ids(result.current.load)).toEqual([rows[0], rows[1]]);
  });
});

describe('the member list', () => {
  it('links every other member to the conversation while the feature is on', async () => {
    const w = await setup();
    const { router } = open(w, `/o/${w.org}/members`);
    const items = await screen.findAllByTestId('members.item');
    const row = (id: string) => items.find((item) => item.dataset.member === id)!;
    // "Write a message" is an item of the row menu of every other member
    const offered = (id: string) => {
      fireEvent.click(within(row(id)).getByTestId('members.item.menu.more'));
      const item = within(row(id)).queryByTestId('members.item.write');
      fireEvent.keyDown(within(row(id)).getByTestId('members.item.menu.menu'), { key: 'Escape' });
      return item !== null;
    };
    expect(offered(w.ada.id)).toBe(false);
    expect(offered(w.carol.id)).toBe(true);
    fireEvent.click(within(row(w.bob.id)).getByTestId('members.item.menu.more'));
    fireEvent.click(within(row(w.bob.id)).getByTestId('members.item.write'));
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${w.org}/messages/${w.bob.id}`));
  });
});

describe('quotes of a reply', () => {
  it('shows a text on one line and cuts it after the limit', () => {
    expect(quote('one\n two')).toBe('one two');
    const long = 'ä'.repeat(QUOTE_CHARS + 5);
    expect(quote(long)).toBe(`${'ä'.repeat(QUOTE_CHARS)}…`);
    expect(T0).toBeGreaterThan(0);
  });

  it('previews a long or multi-line text on the landing page, and shows a short line as it is', () => {
    expect(previewOf('Hallo Bob')).toBeNull();
    expect(previewOf('x'.repeat(PREVIEW_CHARS))).toBeNull();
    expect(previewOf('x'.repeat(PREVIEW_CHARS + 1))).toBe(`${'x'.repeat(PREVIEW_CHARS)}…`);
    // shorter than the quote of a reply: it fits the line of the sender and the time
    expect(PREVIEW_CHARS).toBeLessThan(QUOTE_CHARS);
    expect(previewOf('first\nsecond')).toBe('first second');
  });
});

describe('the landing page of a long conversation (ADR-796 C2, C6)', () => {
  it('shows each long message as its preview, opens the whole text on request and keeps "Reply"', async () => {
    const w = await setup();
    vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
    conversations(w, []);
    const long = `${'Ein langer Absatz. '.repeat(100)}\n\nDas Ende.`;
    const sealed = await Promise.all(
      Array.from({ length: 12 }, (_, n) => w.seal(w.bob, w.ada, `${n} ${long}`, { minutes: 20 - n })),
    );
    const short = await w.seal(w.bob, w.ada, 'kurz', { minutes: 30 });
    w.client.on('GET /v1/direct-messages', () => ({
      org: w.org,
      with: w.bob.id,
      unread: 0,
      total: 40,
      next_before: null,
      messages: [short, ...sealed].map((m) => w.row(m, w.bob, w.bob, w.ada, { read_at: '2026-11-21T12:30:00.000Z' })),
    }));
    open(w, `/o/${w.org}/messages/${w.bob.id}`);
    const messages = await screen.findAllByTestId('direct.message');
    expect(MESSAGES_SHOWN).toBe(5);
    expect(messages).toHaveLength(MESSAGES_SHOWN);
    expect(screen.getByTestId('direct.thread.show-all')).toHaveTextContent('Show all 40');
    // a short line is shown as it is; every long one as its first line, the whole text closed
    expect(within(messages[0]!).getByTestId('community.message.text')).toHaveTextContent('kurz');
    const previews = screen.getAllByTestId('direct.message.more');
    expect(previews).toHaveLength(MESSAGES_SHOWN - 1);
    expect(previews.every((preview) => preview.dataset.open === 'false')).toBe(true);
    expect(screen.queryByText(/Das Ende\./)).toBeNull();
    const last = messages[MESSAGES_SHOWN - 1]!;
    const first = within(last).getByTestId('direct.message.more.toggle');
    expect(first).toHaveTextContent(`3 ${'Ein langer Absatz. '.repeat(5)}`.slice(0, 40));
    expect(first).toHaveTextContent('…');
    // the preview breaks into lines inside the row on a narrow phone, never wider than it (ADR-796 C12)
    expect(first).toHaveClass('max-w-full');
    expect(first.querySelector('span.underline')).toHaveClass('min-w-0', '[overflow-wrap:anywhere]');
    // the preview stands in the line of the sender; no text below it while it is closed
    expect(first.closest('header')).toBe(within(last).getByTestId('direct.message.from').closest('header'));
    expect(within(last).queryByTestId('community.message.text')).toBeNull();
    fireEvent.click(first);
    expect(within(last).getByTestId('community.message.text')).toHaveTextContent('Das Ende.');
    expect(within(last).getByTestId('direct.message.reply')).toBeInTheDocument();
    cleanup();
    // the full list shows every text whole
    open(w, `/o/${w.org}/messages/${w.bob.id}/all`);
    expect(await screen.findAllByTestId('direct.message')).toHaveLength(13);
    expect(screen.queryByTestId('direct.message.more')).toBeNull();
  });
});
