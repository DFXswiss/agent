// U-WEB-ui-community (14-community.md section 6): the community screen in jsdom with the real store slice and the
// real `Community` client of the store, whose network actions are spied: redirect while locked, start and live
// channel, the states (loading, absent, error with retry, waiting for the key and after two minutes, failed key,
// empty, muted), messages grouped by day with name, mark, moderator badge, time, links and the removed, unverifiable
// and pending forms, "Load older messages", the read position while visible, the composer (first-post notice with the
// editable name, Enter and Shift+Enter, counter, offline, rate limit and catalog errors), the message menu (delete,
// remove, mute) and the muted users of a moderator; the navigation badge and the settings section "Account".
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createMemoryRouter, MemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { AppSession } from '../../src/core/account/session';
import { Prefs } from '../../src/core/account/prefs';
import { community, type MutesPage } from '../../src/core/community/engine';
import { senderMark } from '../../src/core/community/mark';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { createStore, type Store } from '../../src/core/store';
import {
  applyFigures,
  type CommunityMessage,
  type CommunityState,
  type MessageAction,
  patchCommunity,
} from '../../src/core/store/slices/community';
import { setOnline } from '../../src/core/store/slices/connection';
import { setSession } from '../../src/core/store/slices/me';
import { setActiveOrg, setPhase } from '../../src/core/store/slices/session';
import { I18nProvider } from '../../src/ui/i18n';
import { badgeText, type NavEntry } from '../../src/ui/nav';
import { BottomNav } from '../../src/ui/responsive/BottomNav';
import { CommunityScreen, LONG_WAIT_MS } from '../../src/ui/screens/community/CommunityScreen';
import { lastName } from '../../src/ui/screens/community/MutedUsers';
import { MutesScreen } from '../../src/ui/screens/community/MutesScreen';
import { communityHidden, communityUnread, nav } from '../../src/ui/screens/community/nav';
import { routes } from '../../src/ui/screens/community/routes';
import { AccountSection, section } from '../../src/ui/settings/sections/account';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { Nav } from '../../src/ui/shell/Nav';
import { MemoryStorage } from './harness';
import reader from '../../../contracts/fixtures/api/community-messages-list.response/valid/reader.json';
import { type AppParts, appStandIn } from './app-stand-in';
import { readOn, toEnd } from './reach';

/** The shared fixture: what the hub answers its moderator reader (produced by the hub test, printed by the tool). */
const READER = reader as {
  messages: { seq: number; id: string; author: string; actions: MessageAction[] }[];
  unread: number;
  head_seq: number;
};

const ME = '0190f000-0000-7000-8000-0000000000e1';
const BOB = '0190f000-0000-7000-8000-0000000000b0';
const MOD = '0190f000-0000-7000-8000-0000000000d0';
const NOON = new Date();
NOON.setHours(12, 0, 0, 0);
const DAY = 86_400_000;

afterEach(() => vi.useRealTimers());

const mutesPage = (rows: MutesPage['rows'], total: number | null = rows.length, nextBefore: string | null = null) => ({
  rows,
  total,
  nextBefore,
});

function message(seq: number, patch: Partial<CommunityMessage> = {}): CommunityMessage {
  return {
    seq,
    id: `m${seq}`,
    author: BOB,
    at: NOON.getTime() + seq * 60_000,
    removed: false,
    status: 'verified',
    name: 'Bob',
    text: `hello ${seq}`,
    moderator: false,
    actions: [],
    ...patch,
  };
}

function world(options: { phase?: 'unlocked' | 'locked'; landing?: string | null } = {}) {
  const store = createStore();
  setSession(store, ME, { keyId: 'k', expiresAt: Date.now() + 3_600_000 });
  setPhase(store, options.phase ?? 'unlocked');
  const storage = new MemoryStorage();
  const prefs = new Prefs(storage);
  const client = { request: vi.fn(async () => ({})) };
  const app = {
    store,
    client,
    prefs,
    landingOrg: vi.fn(() => (options.landing === undefined ? 'o1' : options.landing)),
    activate: vi.fn<AppSession['activate']>(),
  };
  const engine = community({ store, client, prefs });
  const spies = {
    start: vi.spyOn(engine, 'start').mockResolvedValue(),
    refresh: vi.spyOn(engine, 'refresh').mockResolvedValue(),
    readLatest: vi.spyOn(engine, 'readLatest').mockResolvedValue(),
    pullNew: vi.spyOn(engine, 'pullNew').mockResolvedValue(),
    markRead: vi.spyOn(engine, 'markRead').mockResolvedValue(),
    post: vi.spyOn(engine, 'post').mockResolvedValue(),
    remove: vi.spyOn(engine, 'remove').mockResolvedValue(),
    loadOlder: vi.spyOn(engine, 'loadOlder').mockResolvedValue(),
    mutes: vi.spyOn(engine, 'mutes').mockResolvedValue(mutesPage([])),
    setMuted: vi.spyOn(engine, 'setMuted').mockResolvedValue(),
  };
  return { store, app, engine, prefs, storage, spies };
}

type World = ReturnType<typeof world>;

function ready(store: Store, patch: Partial<CommunityState> = {}) {
  patchCommunity(store, { phase: 'ready', key: 'ready', me: ME, loaded: true, posted: true, ...patch });
}

function mount(w: World, locale: 'en' | 'de' = 'en', at = '/community') {
  const router = createMemoryRouter(
    [
      { path: routes[0]!.path!, element: <CommunityScreen /> },
      { path: routes[1]!.path!, element: <MutesScreen /> },
      { path: '/login', element: <p data-testid="login">login</p> },
      { path: '*', element: <p data-testid="elsewhere">elsewhere</p> },
    ],
    { initialEntries: [at] },
  );
  render(
    <AppEnvProvider value={{ app: appStandIn(w.app), credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n(locale)}>
        <RouterProvider router={router} />
      </I18nProvider>
    </AppEnvProvider>,
  );
  return router;
}

describe('community screen states', () => {
  it('loads the screen lazily from its route', async () => {
    const loaded = await routes[0]!.lazy!();
    expect(loaded).toMatchObject({ Component: CommunityScreen });
    expect(routes[0]!.path).toBe('/community');
    expect(await routes[1]!.lazy!()).toMatchObject({ Component: MutesScreen });
    expect(routes[1]!.path).toBe('/community/mutes');
  });

  it.each(['/community', '/community/mutes'])('sends a locked browser to the sign-in and back: %s', async (at) => {
    const w = world({ phase: 'locked' });
    const router = mount(w, 'en', at);
    await screen.findByTestId('login');
    expect(router.state.location.search).toBe(`?next=${encodeURIComponent(at)}`);
    expect(w.spies.start).not.toHaveBeenCalled();
    expect(w.spies.mutes).not.toHaveBeenCalled();
  });

  it('starts the client, opens the landing org channel and shows loading', () => {
    const w = world();
    mount(w);
    expect(screen.getByTestId('community.loading')).toHaveTextContent('Loading the community');
    expect(w.spies.start).toHaveBeenCalled();
    expect(w.app.activate).toHaveBeenCalledWith('o1');
  });

  it('keeps an active org, and does without a landing org', () => {
    const active = world();
    setActiveOrg(active.store, 'o7');
    mount(active);
    expect(active.app.activate).not.toHaveBeenCalled();
    const lonely = world({ landing: null });
    mount(lonely);
    expect(lonely.app.activate).not.toHaveBeenCalled();
  });

  it('says when the hub has no community', () => {
    const w = world();
    patchCommunity(w.store, { phase: 'absent' });
    mount(w);
    expect(screen.getByTestId('community.absent')).toHaveTextContent('not available');
  });

  it('shows a start error from the catalog and tries again', () => {
    const w = world();
    patchCommunity(w.store, { phase: 'error', code: 'unavailable' });
    mount(w, 'de');
    const failure = screen.getByTestId('community.error');
    expect(failure).toHaveAttribute('data-code', 'unavailable');
    w.spies.start.mockClear();
    fireEvent.click(within(failure).getByTestId('community.retry'));
    expect(w.spies.start).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId('community.retry')).toHaveTextContent('Erneut versuchen');
  });

  it('marks the screen read once the start of a new client is back and ready', async () => {
    const w = world();
    w.spies.start.mockImplementation(async () => ready(w.store));
    mount(w);
    expect(screen.getByTestId('community.screen')).toHaveAttribute('data-read', 'false');
    await waitFor(() => expect(screen.getByTestId('community.screen')).toHaveAttribute('data-read', 'true'));
    expect(w.spies.start).toHaveBeenCalledTimes(1);
    expect(w.spies.refresh).not.toHaveBeenCalled();
    expect(w.spies.readLatest).not.toHaveBeenCalled();
  });

  it('does not mark a failed start read', async () => {
    const w = world();
    w.spies.start.mockImplementation(async () => patchCommunity(w.store, { phase: 'error', code: 'unavailable' }));
    mount(w);
    await screen.findByTestId('community.error');
    await act(async () => undefined);
    expect(screen.getByTestId('community.screen')).toHaveAttribute('data-read', 'false');
    // the start error carries the catalog's title and text, like the failed read of a visit
    expect(screen.getByTestId('community.error').querySelectorAll('p')).toHaveLength(2);
    // "Try again" starts the client again as a read of the visit: once it is ready, the visit is read
    w.spies.start.mockImplementation(async () => ready(w.store));
    fireEvent.click(screen.getByTestId('community.retry'));
    await waitFor(() => expect(screen.getByTestId('community.screen')).toHaveAttribute('data-read', 'true'));
    expect(w.spies.start).toHaveBeenCalledTimes(2);
    expect(screen.queryByTestId('community.error')).toBeNull();
  });

  it('reads the state and the newest page again at every visit of a running client, showing what it holds meanwhile', async () => {
    const w = world();
    ready(w.store, { messages: [message(1)] });
    let back: () => void = () => undefined;
    w.spies.readLatest.mockImplementation(() => new Promise<void>((resolve) => (back = resolve)));
    mount(w);
    expect(w.spies.start).not.toHaveBeenCalled();
    expect(w.spies.refresh).toHaveBeenCalledTimes(1);
    expect(w.spies.readLatest).toHaveBeenCalledTimes(1);
    // what the store holds shows while the read of the visit runs; the screen is marked read once it is back
    expect(screen.getByTestId('community.message')).toHaveTextContent('hello 1');
    expect(screen.getByTestId('community.screen')).toHaveAttribute('data-read', 'false');
    await act(async () => back());
    expect(screen.getByTestId('community.screen')).toHaveAttribute('data-read', 'true');
    expect(screen.queryByTestId('community.read-error')).toBeNull();
  });

  it('shows a failed read of the visit from the catalog and reads again', async () => {
    const w = world();
    ready(w.store);
    w.spies.refresh.mockRejectedValueOnce(new HubError('unavailable', 503));
    mount(w);
    const failure = await screen.findByTestId('community.read-error');
    expect(failure).toHaveAttribute('data-code', 'unavailable');
    expect(failure.querySelectorAll('p')).toHaveLength(2);
    expect(screen.getByTestId('community.screen')).toHaveAttribute('data-read', 'false');
    fireEvent.click(within(failure).getByTestId('community.read-retry'));
    expect(screen.queryByTestId('community.read-error')).toBeNull();
    await waitFor(() => expect(screen.getByTestId('community.screen')).toHaveAttribute('data-read', 'true'));
    expect(w.spies.refresh).toHaveBeenCalledTimes(2);
    expect(w.spies.readLatest).toHaveBeenCalledTimes(2);
  });

  it('lets a late answer of an earlier read change nothing', async () => {
    const w = world();
    ready(w.store);
    // the first read hangs; a new read starts (a new app environment), succeeds, and then the first one fails
    let late: (error: unknown) => void = () => undefined;
    w.spies.refresh.mockImplementationOnce(() => new Promise<void>((_resolve, reject) => (late = reject)));
    const router = createMemoryRouter([{ path: '/community', element: <CommunityScreen /> }], {
      initialEntries: ['/community'],
    });
    const tree = (app: AppParts) => (
      <AppEnvProvider value={{ app: appStandIn(app), credentials: {} as never, origin: 'https://hub.example' }}>
        <I18nProvider value={createI18n('en')}>
          <RouterProvider router={router} />
        </I18nProvider>
      </AppEnvProvider>
    );
    const { rerender } = render(tree(w.app));
    expect(w.spies.refresh).toHaveBeenCalledTimes(1);
    rerender(tree({ ...w.app }));
    await waitFor(() => expect(screen.getByTestId('community.screen')).toHaveAttribute('data-read', 'true'));
    expect(w.spies.refresh).toHaveBeenCalledTimes(2);
    await act(async () => late(new HubError('unavailable', 503)));
    expect(screen.getByTestId('community.screen')).toHaveAttribute('data-read', 'true');
    expect(screen.queryByTestId('community.read-error')).toBeNull();
  });

  it('waits for the key, and says after two minutes that another user must be online', () => {
    const w = world();
    ready(w.store, { key: 'waiting', waitingSince: Date.now() });
    mount(w);
    expect(screen.getByTestId('community.waiting')).toHaveAttribute('data-long', 'false');
    expect(screen.getByTestId('community.waiting')).toHaveTextContent('Community is being unlocked…');
    expect(screen.queryByTestId('community.composer')).toBeNull();
    act(() => patchCommunity(w.store, { waitingSince: Date.now() - LONG_WAIT_MS - 1000 }));
    expect(screen.getByTestId('community.waiting')).toHaveAttribute('data-long', 'true');
    expect(screen.getByTestId('community.waiting')).toHaveTextContent('as soon as another user is online');
    act(() => patchCommunity(w.store, { key: 'none', waitingSince: null }));
    expect(screen.getByTestId('community.waiting')).toHaveAttribute('data-long', 'false');
  });

  it('shows a failed key, the empty state and the muted state', () => {
    const w = world();
    ready(w.store, { key: 'failed', keyCode: 'decrypt_failed', muted: true });
    mount(w);
    expect(screen.getByTestId('community.key-failed')).toHaveTextContent('could not be unlocked');
    expect(screen.getByTestId('community.empty')).toHaveTextContent('No messages yet – write the first one.');
    expect(screen.getByTestId('community.muted')).toHaveTextContent('You have been muted in the community');
    expect(screen.queryByTestId('community.composer')).toBeNull();
    act(() => patchCommunity(w.store, { key: 'ready', muted: false }));
    expect(screen.getByTestId('community.composer')).toBeInTheDocument();
    // before the newest page arrived, "empty" is not claimed
    act(() => patchCommunity(w.store, { loaded: false }));
    expect(screen.queryByTestId('community.empty')).toBeNull();
  });
});

describe('community messages', () => {
  it('groups by day and shows name, mark, badge, time, links and the special forms', async () => {
    const w = world();
    ready(w.store, {
      messages: [
        message(1, { at: NOON.getTime() - 5 * DAY, name: 'Old' }),
        message(2, { at: NOON.getTime() - DAY, author: MOD, name: 'Mia', moderator: true }),
        message(3, { text: 'see https://dfx.swiss/x. and <b>bold</b>\nnext line' }),
        message(4, { removed: true, name: null, text: null }),
        message(5, { status: 'unverifiable', name: null, text: null }),
        message(6, { status: 'pending', name: null, text: null, at: 0 }),
        message(7, { author: ME, name: 'Me' }),
        message(8, { name: 'Ada', agent: true }),
      ],
    });
    mount(w);
    // the rows in the order of the hub's sequence, oldest first, for the checks below
    const items = screen.getAllByTestId('community.message').reverse();
    expect(items.map((item) => Number(item.dataset.seq))).toEqual([1, 2, 3, 4, 5, 6, 7, 8]);
    // no separator between days: each message names its day with its time (today the time alone)
    expect(screen.queryByTestId('community.day')).toBeNull();
    const timeOf = (item: HTMLElement) => within(item).queryByTestId('community.message.time')?.textContent ?? null;
    expect(timeOf(items[0]!)).toBe(
      `${new Intl.DateTimeFormat('en', { day: 'numeric', month: 'short' }).format(NOON.getTime() - 5 * DAY)} 12:00`,
    );
    expect(timeOf(items[1]!)).toBe('Yesterday 12:00');
    expect(timeOf(items[5]!)).toBeNull();
    expect(timeOf(items[7]!)).toMatch(/^\d\d:\d\d$/);
    expect(items.map((item) => item.dataset.status)).toEqual([
      'verified',
      'verified',
      'verified',
      'removed',
      'unverifiable',
      'pending',
      'verified',
      'verified',
    ]);
    // a message of an own-identity agent (ADR-082)
    expect(within(items[7]!).getByTestId('community.message.name')).toHaveTextContent('Agent of Ada');
    const mia = items[1]!;
    expect(within(mia).getByTestId('community.message.name')).toHaveTextContent('Mia');
    expect(within(mia).getByTestId('community.message.moderator')).toHaveTextContent('Moderator');
    const mark = await senderMark(MOD);
    await waitFor(() => expect(within(mia).getByTestId('community.message.mark')).toHaveTextContent(mark));
    expect(mark).toMatch(/^#[A-Z2-7]{4}$/);
    const time = within(items[2]!).getByTestId('community.message.time');
    expect(time).toHaveTextContent('12:03');
    expect(time).toHaveAttribute('dateTime', new Date(NOON.getTime() + 3 * 60_000).toISOString());
    expect(time.getAttribute('title')).toMatch(/12:03:00/);
    const text = within(items[2]!).getByTestId('community.message.text');
    expect(text.textContent).toBe('see https://dfx.swiss/x (opens in a new tab). and <b>bold</b>\nnext line');
    expect(text.querySelector('b')).toBeNull();
    const link = within(text).getByTestId('community.message.link');
    expect(link).toHaveAttribute('href', 'https://dfx.swiss/x');
    expect(link).toHaveAttribute('target', '_blank');
    expect(link).toHaveAttribute('rel', 'noopener noreferrer nofollow');
    expect(within(items[3]!).getByTestId('community.message.removed')).toHaveTextContent('Message removed');
    expect(within(items[4]!).getByTestId('community.message.unverifiable')).toHaveTextContent(
      'Message could not be verified',
    );
    expect(within(items[5]!).getByTestId('community.message.pending')).toBeInTheDocument();
    expect(within(items[5]!).queryByTestId('community.message.time')).toBeNull();
    expect(within(items[4]!).queryByTestId('community.message.name')).toBeNull();
    expect(items[6]).toHaveAttribute('data-own', 'true');
    expect(items[0]).toHaveAttribute('data-own', 'false');
    // the mark of a known user comes from the cache at once
    act(() => patchCommunity(w.store, { messages: [message(8, { author: MOD })] }));
    expect(screen.getByTestId('community.message.mark')).toHaveTextContent(mark);
  });

  it('names the day of a message in German', () => {
    const w = world();
    ready(w.store, { messages: [message(1, { at: NOON.getTime() - DAY }), message(2, { at: NOON.getTime() })] });
    mount(w, 'de');
    const times = screen.getAllByTestId('community.message.time').map((time) => time.textContent);
    // the newest message first
    expect(times).toEqual(['12:00', 'Gestern 12:00']);
  });

  it('loads older messages as the reader scrolls to them, and says a failure', async () => {
    const w = world();
    ready(w.store, { older: true, messages: [message(5)] });
    mount(w);
    w.spies.loadOlder.mockImplementationOnce(() => {
      patchCommunity(w.store, { messages: [message(4), message(5)] });
      return Promise.resolve();
    });
    readOn('community.list');
    await waitFor(() => expect(screen.getAllByTestId('community.message')).toHaveLength(2));
    w.spies.loadOlder.mockRejectedValueOnce(new HubError('unavailable', 503));
    readOn('community.list');
    expect(await screen.findByTestId('community.list.retry')).toBeVisible();
    // no read by itself after a failure; "Try again" reads on
    const calls = w.spies.loadOlder.mock.calls.length;
    readOn('community.list');
    await waitFor(() => expect(w.spies.loadOlder).toHaveBeenCalledTimes(calls + 1));
    act(() => patchCommunity(w.store, { older: false }));
    expect(screen.queryByTestId('community.list.retry')).toBeNull();
  });

  it('moves the read position to the newest message while the page is visible', async () => {
    const w = world();
    ready(w.store, { lastRead: 2, messages: [message(1), message(2)] });
    mount(w);
    expect(w.spies.markRead).not.toHaveBeenCalled();
    act(() => patchCommunity(w.store, { messages: [message(1), message(2), message(3)] }));
    await waitFor(() => expect(w.spies.markRead).toHaveBeenCalledWith(3));
    // a failure is quiet; a hidden page sets nothing
    w.spies.markRead.mockClear();
    w.spies.markRead.mockRejectedValueOnce(new HubError('unavailable', 503));
    act(() => patchCommunity(w.store, { messages: [message(1), message(2), message(3), message(4)] }));
    await waitFor(() => expect(w.spies.markRead).toHaveBeenCalledWith(4));
    w.spies.markRead.mockClear();
    const hidden = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'));
      patchCommunity(w.store, { messages: [message(1), message(5)] });
    });
    expect(w.spies.markRead).not.toHaveBeenCalled();
    hidden.mockReturnValue('visible');
    act(() => document.dispatchEvent(new Event('visibilitychange')));
    await waitFor(() => expect(w.spies.markRead).toHaveBeenCalledWith(5));
  });

  it('keeps the reader where they are for new messages of others and shows the top after an own post', () => {
    const scroll = vi.fn();
    Element.prototype.scrollIntoView = scroll;
    try {
      const w = world();
      ready(w.store, { messages: [message(1)] });
      mount(w);
      // the newest message is at the top, where the list opens: nothing to scroll
      expect(scroll).not.toHaveBeenCalled();
      act(() => patchCommunity(w.store, { messages: [message(1), message(2)] }));
      expect(scroll).not.toHaveBeenCalled();
      expect(screen.getAllByTestId('community.message').map((item) => Number(item.dataset.seq))).toEqual([2, 1]);
      // an own post: the list shows its top, where the post is
      act(() => patchCommunity(w.store, { messages: [message(1), message(2), message(3, { author: ME })] }));
      expect(scroll).toHaveBeenCalledTimes(1);
      // a re-render without a new message does not scroll
      act(() => patchCommunity(w.store, { lastRead: 3 }));
      expect(scroll).toHaveBeenCalledTimes(1);
    } finally {
      delete (Element.prototype as { scrollIntoView?: unknown }).scrollIntoView;
    }
  });
});

describe('community composer', () => {
  it('shows the notice and the editable name before the first post, then sends with Enter', async () => {
    const w = world();
    w.prefs.setCommunityName(ME, 'Ada');
    ready(w.store, { posted: false, messages: [message(1)] });
    mount(w);
    expect(screen.getByTestId('community.notice.text')).toHaveTextContent(
      'Your name is visible to all users of agent.dfx.swiss.',
    );
    expect(screen.getByTestId('community.notice.text')).toHaveTextContent('do not share confidential information');
    expect(screen.getByTestId('community.notice.security')).toHaveAttribute('href', '/security');
    const name = screen.getByTestId('community.name');
    expect(name).toHaveValue('Ada');
    fireEvent.change(name, { target: { value: '  Ada L.  ' } });
    const field = screen.getByTestId('community.composer.text');
    const send = screen.getByTestId('community.composer.send');
    expect(send).toBeDisabled();
    fireEvent.change(field, { target: { value: '  first line\r\nsecond​  ' } });
    // Shift+Enter breaks the line, an Enter while composing (IME) does nothing
    fireEvent.keyDown(field, { key: 'Enter', shiftKey: true });
    fireEvent.keyDown(field, { key: 'Enter', isComposing: true });
    fireEvent.keyDown(field, { key: 'a' });
    expect(w.spies.post).not.toHaveBeenCalled();
    fireEvent.keyDown(field, { key: 'Enter' });
    await waitFor(() => expect(w.spies.post).toHaveBeenCalledWith('Ada L.', 'first line\nsecond'));
    await waitFor(() => expect(field).toHaveValue(''));
  });

  it('keeps what was typed while a post was on its way', async () => {
    const w = world();
    ready(w.store);
    w.prefs.setCommunityName(ME, 'Ada');
    mount(w);
    let finish: () => void = () => undefined;
    w.spies.post.mockImplementationOnce(() => new Promise<void>((resolve) => (finish = resolve)));
    const field = screen.getByTestId('community.composer.text');
    fireEvent.change(field, { target: { value: 'one' } });
    fireEvent.keyDown(field, { key: 'Enter' });
    expect(screen.getByTestId('community.composer.send')).toBeDisabled();
    fireEvent.change(field, { target: { value: 'two' } });
    // Enter while the post runs sends nothing more
    fireEvent.keyDown(field, { key: 'Enter' });
    await act(async () => finish());
    expect(field).toHaveValue('two');
    expect(w.spies.post).toHaveBeenCalledTimes(1);
  });

  it('asks for a name, and offers to change it after the first post', () => {
    const w = world();
    ready(w.store, { posted: false });
    mount(w);
    expect(screen.getByTestId('community.name')).toHaveValue('');
    expect(screen.getByTestId('community.name.missing')).toBeInTheDocument();
    fireEvent.change(screen.getByTestId('community.composer.text'), { target: { value: 'hi' } });
    expect(screen.getByTestId('community.composer.send')).toBeDisabled();
    fireEvent.keyDown(screen.getByTestId('community.composer.text'), { key: 'Enter' });
    expect(w.spies.post).not.toHaveBeenCalled();
    // the hub's `posted` alone decides: an own message loaded while the hub has not counted it changes nothing
    act(() => patchCommunity(w.store, { messages: [message(1, { author: ME, name: 'Ada' })] }));
    expect(screen.getByTestId('community.notice')).toBeInTheDocument();
    // after a post the name comes from the newest own message and can be changed
    act(() => patchCommunity(w.store, { posted: true }));
    expect(screen.getByTestId('community.name.as')).toHaveTextContent('You write as Ada.');
    expect(screen.queryByTestId('community.notice')).toBeNull();
    fireEvent.click(screen.getByTestId('community.name.change'));
    expect(screen.getByTestId('community.name')).toHaveValue('Ada');
  });

  it('counts the characters near the limit and refuses too long a text', () => {
    const w = world();
    ready(w.store, { textChars: 100 });
    w.prefs.setCommunityName(ME, 'Ada');
    mount(w);
    const field = screen.getByTestId('community.composer.text');
    fireEvent.change(field, { target: { value: 'x'.repeat(80) } });
    expect(screen.queryByTestId('community.composer.counter')).toBeNull();
    fireEvent.change(field, { target: { value: 'x'.repeat(95) } });
    expect(screen.getByTestId('community.composer.counter')).toHaveTextContent('5 characters left');
    expect(screen.getByTestId('community.composer.send')).toBeEnabled();
    fireEvent.change(field, { target: { value: '😀'.repeat(102) } });
    expect(screen.getByTestId('community.composer.counter')).toHaveTextContent('2 characters too many');
    expect(screen.getByTestId('community.composer.send')).toBeDisabled();
  });

  it('says Offline without a connection', () => {
    const w = world();
    ready(w.store);
    w.prefs.setCommunityName(ME, 'Ada');
    setOnline(w.store, false);
    mount(w, 'de');
    expect(screen.getByTestId('community.composer.send')).toHaveTextContent('Offline');
    expect(screen.getByTestId('community.composer.send')).toBeDisabled();
  });

  it('shows the wait time of the rate limit and catalog errors, keeping the text', async () => {
    const w = world();
    ready(w.store);
    w.prefs.setCommunityName(ME, 'Ada');
    mount(w);
    const field = screen.getByTestId('community.composer.text');
    fireEvent.change(field, { target: { value: 'fast' } });
    w.spies.post.mockRejectedValueOnce(new HubError('rate_limited', 429, null, 7));
    fireEvent.click(screen.getByTestId('community.composer.send'));
    expect(await screen.findByTestId('community.composer.error')).toHaveTextContent(
      'You are writing very fast. Please wait 7 seconds, then send again.',
    );
    expect(field).toHaveValue('fast');
    w.spies.post.mockRejectedValueOnce(new HubError('rate_limited', 429));
    fireEvent.submit(screen.getByTestId('community.composer'));
    await waitFor(() =>
      expect(screen.getByTestId('community.composer.error')).toHaveTextContent('Please wait a moment'),
    );
    w.spies.post.mockRejectedValueOnce(new HubError('community_muted', 403));
    fireEvent.click(screen.getByTestId('community.composer.send'));
    await waitFor(() =>
      expect(screen.getByTestId('community.composer.error')).toHaveAttribute('data-code', 'community_muted'),
    );
    expect(screen.getByTestId('community.composer.error')).toHaveTextContent('Muted in the community');
    w.spies.post.mockRejectedValueOnce(new Error('network'));
    fireEvent.click(screen.getByTestId('community.composer.send'));
    await waitFor(() =>
      expect(screen.getByTestId('community.composer.error')).toHaveAttribute('data-code', 'unavailable'),
    );
  });
});

describe('community message menu', () => {
  it('deletes an own message after confirmation and reports a failure', async () => {
    const w = world();
    ready(w.store, { messages: [message(1, { author: ME, name: 'Ada', actions: ['delete'] }), message(2)] });
    mount(w);
    // newest first: the rows reversed into the hub's order
    const [own, other] = screen.getAllByTestId('community.message').reverse();
    expect(within(other!).queryByTestId('community.message.menu')).toBeNull();
    const menu = within(own!).getByTestId('community.message.menu');
    expect(menu).toHaveAttribute('aria-label', 'Actions for the message of Ada');
    fireEvent.click(menu);
    const sheet = screen.getByTestId('community.actions');
    expect(within(sheet).queryByTestId('community.actions.remove')).toBeNull();
    fireEvent.click(within(sheet).getByTestId('community.actions.delete'));
    expect(within(sheet).getByTestId('community.actions.question')).toHaveTextContent(
      'Delete this message for everyone?',
    );
    w.spies.remove.mockRejectedValueOnce(new HubError('forbidden', 403));
    fireEvent.click(within(sheet).getByTestId('community.actions.confirm'));
    expect(await within(sheet).findByTestId('community.actions.error')).toHaveTextContent('No access');
    fireEvent.click(within(sheet).getByTestId('community.actions.confirm'));
    await waitFor(() => expect(screen.queryByTestId('community.actions')).toBeNull());
    expect(w.spies.remove).toHaveBeenLastCalledWith('m1');
    // cancelling closes without action
    fireEvent.click(within(own!).getByTestId('community.message.menu'));
    fireEvent.click(screen.getByTestId('community.actions.cancel'));
    expect(screen.queryByTestId('community.actions')).toBeNull();
    expect(w.spies.remove).toHaveBeenCalledTimes(2);
  });

  it('lets a moderator remove and mute, but not mute another moderator', async () => {
    const w = world();
    ready(w.store, {
      moderator: true,
      messages: [
        message(1, { actions: ['remove', 'mute'] }),
        message(2, { author: MOD, name: 'Mia', moderator: true, actions: ['remove'] }),
        message(3, { removed: true }),
      ],
    });
    mount(w);
    const [bob, mia, removed] = screen.getAllByTestId('community.message').reverse();
    expect(within(removed!).queryByTestId('community.message.menu')).toBeNull();
    fireEvent.click(within(mia!).getByTestId('community.message.menu'));
    expect(screen.queryByTestId('community.actions.mute')).toBeNull();
    fireEvent.click(screen.getByTestId('community.actions.remove'));
    expect(screen.getByTestId('community.actions.question')).toHaveTextContent('Remove this message for everyone?');
    fireEvent.click(screen.getByTestId('community.actions.confirm'));
    await waitFor(() => expect(w.spies.remove).toHaveBeenCalledWith('m2'));
    fireEvent.click(within(bob!).getByTestId('community.message.menu'));
    fireEvent.click(screen.getByTestId('community.actions.mute'));
    expect(screen.getByTestId('community.actions.question')).toHaveTextContent('Mute Bob?');
    fireEvent.click(screen.getByTestId('community.actions.confirm'));
    await waitFor(() => expect(w.spies.setMuted).toHaveBeenCalledWith(BOB, true));
    expect(await screen.findByTestId('community.status')).toHaveTextContent('Bob is muted.');
    expect(screen.queryByTestId('community.actions')).toBeNull();
  });

  it('names a message without a name "Unknown"', () => {
    const w = world();
    const unknown = message(1, { status: 'unverifiable', name: null, text: null, actions: ['remove', 'mute'] });
    ready(w.store, { moderator: true, messages: [unknown] });
    mount(w);
    expect(screen.getByTestId('community.message.menu')).toHaveAttribute(
      'aria-label',
      'Actions for the message of Unknown',
    );
  });

  it("renders the hub's actions of the shared fixture, whatever the client knows of the reader", () => {
    const w = world();
    // the reader of the fixture is no moderator in this browser's state and none of its authors is "me": the menus
    // follow the hub's `actions` alone
    const rows = [...READER.messages].reverse();
    ready(w.store, {
      moderator: false,
      messages: rows.map((row) => message(row.seq, { id: row.id, author: row.author, actions: row.actions })),
    });
    mount(w);
    const items = screen.getAllByTestId('community.message').reverse();
    const offered = items.map((item) => {
      const menu = within(item).queryByTestId('community.message.menu');
      if (menu === null) return [];
      fireEvent.click(menu);
      const sheet = screen.getByTestId('community.actions');
      const names = [...sheet.querySelectorAll<HTMLElement>('button[data-testid^="community.actions."]')]
        .map((button) => button.dataset.testid!.replace('community.actions.', ''))
        .filter((name) => name !== 'cancel');
      fireEvent.click(screen.getByTestId('community.actions.cancel'));
      return names;
    });
    expect(offered).toEqual(rows.map((row) => row.actions));
  });
});

describe('muted users', () => {
  it('lists the muted users with the last known name and mark, and unmutes', async () => {
    const w = world();
    const mutedAt = NOON.getTime() - DAY;
    ready(w.store, { moderator: true, messages: [message(1, { name: 'Old Bob' }), message(2, { name: 'Bob' })] });
    w.spies.mutes.mockResolvedValueOnce(
      mutesPage([
        { user: BOB, mutedAt },
        { user: MOD, mutedAt: 0 },
      ]),
    );
    mount(w);
    fireEvent.click(screen.getByTestId('community.mutes.open'));
    expect(screen.getByTestId('community.mutes.loading')).toBeInTheDocument();
    const items = await screen.findAllByTestId('community.mutes.item');
    expect(within(items[0]!).getByTestId('community.mutes.name')).toHaveTextContent('Bob');
    expect(within(items[0]!).getByTestId('community.mutes.time')).toHaveTextContent('muted since');
    expect(within(items[1]!).queryByTestId('community.mutes.name')).toBeNull();
    expect(within(items[1]!).queryByTestId('community.mutes.time')).toBeNull();
    await waitFor(() =>
      expect(within(items[1]!).getByTestId('community.mutes.mark').textContent).toMatch(/^#[A-Z2-7]{4}$/),
    );
    // a failed unmute, then one that works and reads the list again
    w.spies.setMuted.mockRejectedValueOnce(new HubError('unavailable', 503));
    fireEvent.click(within(items[0]!).getByTestId('community.mutes.unmute'));
    expect(await screen.findByTestId('community.mutes.error')).toHaveTextContent('Service unavailable');
    // ten of two are all of them: no link
    expect(screen.queryByTestId('community.mutes.show-all')).toBeNull();
    w.spies.mutes.mockResolvedValueOnce(mutesPage([]));
    fireEvent.click(within(screen.getAllByTestId('community.mutes.item')[0]!).getByTestId('community.mutes.unmute'));
    expect(await screen.findByTestId('community.mutes.empty')).toHaveTextContent('Nobody is muted.');
    expect(w.spies.setMuted).toHaveBeenLastCalledWith(BOB, false);
    expect(screen.queryByTestId('community.mutes.error')).toBeNull();
    fireEvent.click(screen.getByTestId('community.mutes.close'));
    expect(screen.queryByTestId('community.mutes')).toBeNull();
    // Escape closes the sheet too
    fireEvent.click(screen.getByTestId('community.mutes.open'));
    fireEvent.keyDown(screen.getByTestId('community.mutes'), { key: 'Escape' });
    expect(screen.queryByTestId('community.mutes')).toBeNull();
  });

  it('reports a list that cannot be read', async () => {
    const w = world();
    ready(w.store, { moderator: true });
    w.spies.mutes.mockRejectedValueOnce(new HubError('forbidden', 403));
    mount(w);
    fireEvent.click(screen.getByTestId('community.mutes.open'));
    expect(await screen.findByTestId('community.mutes.error')).toHaveTextContent('No access');
    expect(screen.queryByTestId('community.mutes.loading')).toBeNull();
  });

  it('keeps the newest list when the answer of an older read arrives last', async () => {
    const w = world();
    ready(w.store, { moderator: true });
    const both = [BOB, MOD].map((user) => ({ user, mutedAt: 0 }));
    const waiting: { resolve: (page: MutesPage) => void; reject: (failure: unknown) => void }[] = [];
    w.spies.mutes.mockResolvedValueOnce(mutesPage(both));
    w.spies.mutes.mockImplementation(() => new Promise((resolve, reject) => waiting.push({ resolve, reject })));
    mount(w);
    fireEvent.click(screen.getByTestId('community.mutes.open'));
    await screen.findAllByTestId('community.mutes.item');
    // three changes, each reads the list again before the read before it is answered
    for (const reads of [1, 2, 3]) {
      await waitFor(() => expect(screen.getAllByTestId('community.mutes.unmute')[0]).toBeEnabled());
      fireEvent.click(screen.getAllByTestId('community.mutes.unmute')[0]!);
      await waitFor(() => expect(waiting).toHaveLength(reads));
    }
    await act(async () => waiting[2]!.resolve(mutesPage([])));
    expect(screen.getByTestId('community.mutes.empty')).toBeInTheDocument();
    await act(async () => waiting[0]!.resolve(mutesPage(both.slice(1))));
    await act(async () => waiting[1]!.reject(new HubError('unavailable', 503)));
    expect(screen.getByTestId('community.mutes.empty')).toBeInTheDocument();
    expect(screen.queryByTestId('community.mutes.error')).toBeNull();
  });

  const many = (count: number, from = 0) =>
    Array.from({ length: count }, (_, index) => ({ user: `u${from + index}`, mutedAt: NOON.getTime() }));

  it('shows ten and leads to the list page with the number of the hub', async () => {
    const w = world();
    ready(w.store, { moderator: true });
    w.spies.mutes.mockResolvedValueOnce(mutesPage(many(10), 42, 'next'));
    mount(w);
    fireEvent.click(screen.getByTestId('community.mutes.open'));
    expect(await screen.findAllByTestId('community.mutes.item')).toHaveLength(10);
    expect(w.spies.mutes).toHaveBeenLastCalledWith(10);
    const link = screen.getByTestId('community.mutes.show-all');
    expect(link).toHaveTextContent('Show all 42');
    expect(link).toHaveAttribute('href', '/community/mutes');
  });

  it('lists every mute on its page, reads on while scrolling and unmutes there', async () => {
    const w = world();
    ready(w.store, { moderator: true });
    let muted = many(101);
    w.spies.mutes.mockImplementation((_limit, before) =>
      Promise.resolve(
        before == null
          ? mutesPage(muted.slice(0, 100), muted.length, muted.length > 100 ? 'b1' : null)
          : mutesPage(muted.slice(100), muted.length),
      ),
    );
    const row = (user: string) => document.querySelector<HTMLElement>(`[data-key="${user}"]`);
    mount(w, 'en', '/community/mutes');
    await screen.findAllByTestId('community.mutes.item');
    expect(w.spies.mutes).toHaveBeenLastCalledWith(100, null);
    // the end is watched once the page is settled
    await waitFor(() => toEnd('community.mutes.page.rows'));
    await waitFor(() => readOn('community.mutes.page.rows'));
    await waitFor(() => expect(w.spies.mutes).toHaveBeenLastCalledWith(100, 'b1'));
    // the row of the second page stands in the list
    await waitFor(() => expect(row('u100')).not.toBeNull());
    expect(screen.getByTestId('community.mutes.page.rows')).toHaveAttribute('data-total', '101');
    w.spies.setMuted.mockRejectedValueOnce(new HubError('unavailable', 503));
    fireEvent.click(screen.getAllByTestId('community.mutes.unmute')[0]!);
    expect(await screen.findByTestId('community.mutes.error')).toHaveTextContent('Service unavailable');
    // an unmute that succeeds: the list is read again and the user is gone, the refusal as well
    w.spies.setMuted.mockImplementationOnce(async (user) => {
      muted = muted.filter((mute) => mute.user !== user);
    });
    fireEvent.click(within(row('u100')!).getByTestId('community.mutes.unmute'));
    await waitFor(() => expect(row('u100')).toBeNull());
    expect(w.spies.setMuted).toHaveBeenLastCalledWith('u100', false);
    expect(screen.getByTestId('community.mutes.page.rows')).toHaveAttribute('data-total', '100');
    expect(screen.queryByTestId('community.mutes.error')).toBeNull();
    expect(screen.getByTestId('community.mutes.page.back')).toHaveAttribute('href', '/community');
  });

  it('shows the names on the list page opened directly, and its search finds them', async () => {
    const w = world();
    const watch = vi.spyOn(w.engine, 'watch');
    // a new client: the visit starts it, and the start reads the messages because the page follows them
    w.spies.start.mockImplementation(async () => {
      expect(watch).toHaveBeenCalledTimes(1);
      ready(w.store, { moderator: true, messages: [message(1, { name: 'Old Bob' }), message(2, { name: 'Bob' })] });
    });
    w.spies.mutes.mockResolvedValue(
      mutesPage([
        { user: MOD, mutedAt: 0 },
        { user: BOB, mutedAt: 0 },
      ]),
    );
    mount(w, 'en', '/community/mutes');
    await waitFor(() => expect(screen.getByTestId('community.mutes.name')).toHaveTextContent('Bob'));
    expect(w.spies.start).toHaveBeenCalledTimes(1);
    expect(w.app.activate).toHaveBeenCalledWith('o1');
    // a user without a readable name keeps the mark alone
    expect(screen.getAllByTestId('community.mutes.item')).toHaveLength(2);
    expect(screen.getAllByTestId('community.mutes.mark')).toHaveLength(2);
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search by name' }), { target: { value: 'bob' } });
    await waitFor(() => expect(screen.getAllByTestId('community.mutes.item')).toHaveLength(1));
    expect(screen.getByTestId('community.mutes.name')).toHaveTextContent('Bob');
    // a name that arrives while the page is open is shown as well
    act(() => patchCommunity(w.store, { messages: [message(2, { name: 'Bob' }), message(3, { name: 'Bobby' })] }));
    await waitFor(() => expect(screen.getByTestId('community.mutes.name')).toHaveTextContent('Bobby'));
    expect(w.spies.markRead).not.toHaveBeenCalled();
  });

  it('says on the list page that the names could not be read, and reads them again', async () => {
    const w = world();
    ready(w.store, { moderator: true });
    w.spies.mutes.mockResolvedValue(mutesPage([{ user: BOB, mutedAt: 0 }]));
    w.spies.pullNew.mockRejectedValueOnce(new HubError('unavailable', 503));
    mount(w, 'en', '/community/mutes');
    const failure = await screen.findByTestId('community.mutes.page.names-failed');
    expect(failure).toHaveTextContent('The names could not be loaded: Service unavailable');
    expect(screen.getAllByTestId('community.mutes.item')).toHaveLength(1);
    fireEvent.click(screen.getByTestId('community.mutes.page.names-failed.retry'));
    await waitFor(() => expect(screen.queryByTestId('community.mutes.page.names-failed')).toBeNull());
    expect(w.spies.pullNew).toHaveBeenCalledTimes(2);
    // a failed start of the client is said the same way
    act(() => patchCommunity(w.store, { phase: 'error', code: 'unavailable' }));
    expect(screen.getByTestId('community.mutes.page.names-failed')).toHaveAttribute('data-code', 'unavailable');
  });

  it('keeps the list page when a later read fails, and reads the further page or the list again from there', async () => {
    const w = world();
    ready(w.store, { moderator: true });
    const muted = many(101);
    let failing: string | null = 'b1';
    w.spies.mutes.mockImplementation((_limit, before) => {
      if (failing === (before ?? 'first')) return Promise.reject(new HubError('unavailable', 503));
      return Promise.resolve(
        before == null ? mutesPage(muted.slice(0, 100), 101, 'b1') : mutesPage(muted.slice(100), 101),
      );
    });
    const rows = () => screen.getByTestId('community.mutes.page.rows');
    mount(w, 'en', '/community/mutes');
    await screen.findAllByTestId('community.mutes.item');
    await waitFor(() => toEnd('community.mutes.page.rows'));
    await waitFor(() => readOn('community.mutes.page.rows'));
    // the further page failed: its retry reads that page
    const failed = await screen.findByTestId('community.mutes.page.more-failed');
    expect(failed).toHaveTextContent('The muted users could not be loaded: Service unavailable');
    expect(rows()).toHaveAttribute('data-total', '100');
    failing = null;
    fireEvent.click(screen.getByTestId('community.mutes.page.more-failed.retry'));
    await waitFor(() => expect(rows()).toHaveAttribute('data-total', '101'));
    expect(w.spies.mutes).toHaveBeenLastCalledWith(100, 'b1');
    expect(screen.queryByTestId('community.mutes.page.more-failed')).toBeNull();
    // the read after an unmute failed: its retry reads the list from the start
    failing = 'first';
    fireEvent.click(screen.getAllByTestId('community.mutes.unmute')[0]!);
    expect(await screen.findByTestId('community.mutes.page.more-failed')).toHaveAttribute('data-code', 'unavailable');
    expect(rows()).toHaveAttribute('data-total', '101');
    failing = null;
    w.spies.mutes.mockClear();
    fireEvent.click(screen.getByTestId('community.mutes.page.more-failed.retry'));
    await waitFor(() => expect(screen.queryByTestId('community.mutes.page.more-failed')).toBeNull());
    expect(w.spies.mutes.mock.calls).toEqual([
      [100, null],
      [100, 'b1'],
    ]);
  });

  it('says why the list page has no list', async () => {
    const w = world();
    ready(w.store);
    w.spies.mutes.mockRejectedValueOnce(new HubError('forbidden', 403));
    mount(w, 'en', '/community/mutes');
    expect(await screen.findByTestId('community.mutes.page.failed')).toHaveTextContent('No access');
    fireEvent.click(screen.getByTestId('community.mutes.page.failed.retry'));
    expect(await screen.findByTestId('community.mutes.page.empty')).toHaveTextContent('Nobody is muted.');
  });

  it('finds the last known name', () => {
    expect(lastName([message(1, { name: 'A' }), message(2, { name: null })], BOB)).toBe('A');
    expect(lastName([message(1)], ME)).toBeNull();
  });
});

describe('community navigation', () => {
  function shell(w: World, entries: NavEntry[]) {
    // the sidebar's profile row names the signed-in person: the stand-in carries the user ID
    const app = appStandIn({ ...w.app, userId: ME });
    return render(
      <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
        <I18nProvider value={createI18n('en')}>
          <MemoryRouter>
            <Nav entries={entries} />
            <BottomNav entries={entries} />
          </MemoryRouter>
        </I18nProvider>
      </AppEnvProvider>,
    );
  }

  it('shows the entry with the unread count, on the phone in More (More says so to a screen reader)', () => {
    const w = world();
    setActiveOrg(w.store, 'o1');
    const entries = [{ id: 'home', order: 10, to: '/o/:org', labelKey: 'home.nav' }, ...nav];
    shell(w, entries);
    expect(screen.getByTestId('shell.nav.community')).toHaveAttribute('href', '/community');
    expect(screen.queryByTestId('shell.nav.community.badge')).toBeNull();
    expect(screen.getByTestId('shell.bottom.more')).toHaveAttribute('data-unread', 'no');
    // the badge is the hub's count of the shared fixture as it is
    act(() => ready(w.store));
    act(() => applyFigures(w.store, { unread: READER.unread, head: READER.head_seq, lastRead: 1, posted: true }));
    expect(screen.getByTestId('shell.nav.community.badge')).toHaveTextContent(String(READER.unread));
    expect(screen.getByTestId('shell.bottom.more')).toHaveAttribute('data-unread', 'yes');
    expect(screen.getByTestId('shell.bottom.more')).toHaveAccessibleName(/New messages/);
    fireEvent.click(screen.getByTestId('shell.bottom.more'));
    expect(screen.getByTestId('shell.more.community.badge')).toHaveTextContent(String(READER.unread));
    expect(screen.queryByTestId('shell.more.security.badge')).toBeNull();
    act(() => applyFigures(w.store, { unread: 150, head: 150, lastRead: 1, posted: true }));
    expect(screen.getByTestId('shell.nav.community.badge')).toHaveTextContent('99+');
    act(() => patchCommunity(w.store, { phase: 'absent' }));
    expect(screen.queryByTestId('shell.nav.community')).toBeNull();
    expect(screen.queryByTestId('shell.more.community')).toBeNull();
    expect(screen.getByTestId('shell.bottom.more')).toHaveAttribute('data-unread', 'no');
  });

  it('hides the entry while signed out', () => {
    const w = world({ phase: 'locked' });
    shell(w, nav);
    expect(screen.queryByTestId('shell.nav')).toBeNull();
    expect(communityHidden(w.store.getState())).toBe(true);
    expect(communityUnread(w.store.getState())).toBe(0);
    expect(badgeText(0)).toBeNull();
    expect(badgeText(100)).toBe('99+');
  });
});

describe('settings section "Account"', () => {
  function account(w: World) {
    return render(
      <AppEnvProvider value={{ app: appStandIn(w.app), credentials: {} as never, origin: 'https://hub.example' }}>
        <I18nProvider value={createI18n('en')}>
          <AccountSection />
        </I18nProvider>
      </AppEnvProvider>,
    );
  }

  it('shows the user ID and copies it', async () => {
    expect(section).toMatchObject({ id: 'account', titleKey: 'account.title' });
    const w = world();
    const writeText = vi.fn(async () => undefined);
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
    account(w);
    expect(screen.getByTestId('settings.account.user-id')).toHaveTextContent(ME);
    fireEvent.click(screen.getByTestId('settings.account.copy'));
    expect(await screen.findByTestId('settings.account.copied')).toHaveTextContent('Copied.');
    expect(writeText).toHaveBeenCalledWith(ME);
    writeText.mockRejectedValueOnce(new Error('denied'));
    fireEvent.click(screen.getByTestId('settings.account.copy'));
    expect(await screen.findByTestId('settings.account.failed')).toHaveTextContent('select the ID');
  });

  it('shows nothing without a signed-in user', () => {
    const w = world();
    w.store.update('me', (me) => ({ ...me, userId: null }));
    const { container } = account(w);
    expect(container.innerHTML).toBe('');
  });
});
