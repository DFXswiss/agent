// U-WEB-ui-browser (KOR-44, ADR-085): the chat card of `browser.state` in every state (countdown, "Delayed", reason,
// "Watch live" into the Browser tab), the operation cards of `browser.open` / `browser.close`, and the Browser tab of
// the session detail: the live picture ("Live", its age, only the newest open browser session), the bandwidth choice,
// the ten newest entries of the record without pictures (typed text as stored, errors, notices, unreadable entries, older
// stored entries with their former picture fields), refusal, failures, the work VM note, and a record of 5 000 actions
// with bounded rows.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { Prefs } from '../../src/core/account/prefs';
import type { BrowserContext } from '../../src/core/browser/watch';
import type { BrowserListener } from '../../src/core/browser/watchlist';
import { CryptoError } from '../../src/core/crypto/errors';
import { HubError } from '../../src/core/net/signedFetch';
import { putEvents } from '../../src/core/store/slices/events';
import { putSession, putTasks } from '../../src/core/store/slices/tasks';
import BrowserTab from '../../src/ui/browser/BrowserTab';
import { RECORD_FIRST, RECORD_READ, recordPath } from '../../src/ui/browser/record';
import { chatItem } from '../../src/ui/chat-items/browser.state';
import { KNOWN_TYPES } from '../../src/ui/chat-items/operation/Card';
import { SessionScreen } from '../../src/ui/screens/session/SessionScreen';
import { BrowserRecordScreen } from '../../src/ui/screens/task/BrowserRecordScreen';
import { TaskOrg } from '../../src/ui/task-org';
import {
  action,
  BROWSER,
  BROWSER2,
  legacyAction,
  read,
  RecordHub,
  SESSION,
  state,
  TASK as BROWSER_TASK,
  WG,
} from '../core/browser/world';
import { sessionRow, taskRow, type TaskWorld, taskWorld } from '../core/tasks/world';
import { MAIN, mount, TASK, verified } from './chat-world';
import { readOn, toEnd } from './reach';

const START = Date.parse('2026-11-25T12:00:00.000Z');

afterEach(() => vi.useRealTimers());

/** The pictures in the page (live frames are data URLs of decoded JPEGs; the CSP allows no `blob:`). */
const shownPictures = () => document.querySelectorAll('img').length;

describe('chat item browser.state', () => {
  // the card is a lazy chunk: it is loaded once here, so no test waits for the module to be transformed and the
  // card's `waitFor` keeps its default
  beforeAll(async () => {
    await import('../../src/ui/browser/StateCard');
  });

  /** The chat item of `body` (its card is a lazy chunk: resolves once it is shown). */
  async function card(t: TaskWorld, body: unknown, sessionId: string | null = MAIN, at = START) {
    const { Component } = chatItem;
    const item = { key: 'k', kind: 'browser.state', at, seq: 1, sessionId, author: null, body };
    const mounted = mount(
      t,
      [{ path: '/o/:org/t/:task', element: <Component item={item} /> }],
      `/o/${t.org}/t/${TASK}`,
    );
    await waitFor(() =>
      expect(
        document.querySelector('[data-testid="chat.browser.state"], [data-testid="chat.workvm.invalid"]'),
      ).not.toBeNull(),
    );
    return mounted;
  }

  it('counts down while starting and says "Delayed" after the 10 s target', async () => {
    const t = await taskWorld();
    vi.useFakeTimers({ now: START + 4000, toFake: ['setInterval', 'clearInterval', 'Date'] });
    await card(
      t,
      state({ state: 'starting', implicit: true, operation_id: null, workvm_id: null, url: null, ready_ms: null }),
    );
    expect(screen.getByTestId('chat.browser.state')).toHaveAttribute('data-state', 'starting');
    expect(screen.getByTestId('chat.browser.state.title')).toHaveTextContent('Browser starting');
    expect(screen.getByTestId('chat.browser.state.implicit')).toHaveTextContent('Opened by a browser tool');
    const text = screen.getByTestId('chat.browser.countdown.text');
    expect(text).toHaveTextContent('Starting for 4.0 s, target under 10 s.');
    await waitFor(() => expect(vi.getTimerCount()).toBeGreaterThan(0));
    act(() => vi.advanceTimersByTime(7000));
    expect(text).toHaveAttribute('data-overdue', 'true');
    expect(text).toHaveTextContent('Delayed: starting for 11.0 s.');
    expect(screen.queryByTestId('chat.browser.state.url')).toBeNull();
    expect(screen.queryByTestId('chat.browser.state.ready')).toBeNull();
  });

  it('shows an open browser with page, actions, VM ready time and "Watch live" into the Browser tab', async () => {
    const t = await taskWorld();
    const { router } = await card(t, state({ actions: 3 }));
    expect(screen.getByTestId('chat.browser.state')).toHaveAttribute('data-browser', BROWSER);
    expect(screen.getByTestId('chat.browser.state.title')).toHaveTextContent('Browser open');
    expect(screen.queryByTestId('chat.browser.state.implicit')).toBeNull();
    expect(screen.queryByTestId('chat.browser.countdown')).toBeNull();
    expect(screen.getByTestId('chat.browser.state.url')).toHaveTextContent('Page: https://example.com/');
    expect(screen.getByTestId('chat.browser.state.actions')).toHaveTextContent('Actions: 3');
    expect(screen.getByTestId('chat.browser.state.ready')).toHaveTextContent('VM ready after 4.0 s');
    expect(screen.getByTestId('chat.browser.state.opened')).toHaveTextContent('Opened');
    fireEvent.click(screen.getByTestId('browser.watch'));
    expect(router.state.location.pathname).toBe(`/o/${t.org}/s/${MAIN}`);
    expect(router.state.location.search).toBe('?tab=browser');
  });

  it.each([
    [{ state: 'restarted', reason: 'vm_lost' }, 'Browser started again (the VM failed)', true],
    [{ state: 'restarted' }, 'Browser started again', true],
    [{ state: 'closed', reason: 'browser_idle' }, 'Browser closed (idle)', false],
    [{ state: 'closed', url: '', opened_at: null }, 'Browser closed', false],
  ])('shows %o', async (overrides, title, watch) => {
    const t = await taskWorld();
    await card(t, state(overrides));
    expect(screen.getByTestId('chat.browser.state.title')).toHaveTextContent(title);
    expect(screen.queryByTestId('browser.watch') !== null).toBe(watch);
    // a closed browser session keeps the way to its record (idea 44: the record stays after the teardown)
    expect(screen.queryByTestId('browser.record.open') !== null).toBe(!watch);
  });

  it("leads into the task's org on a page whose address names none (the hosted orchestrator, ADR-763 §3a)", async () => {
    const t = await taskWorld();
    const { Component } = chatItem;
    const item = { key: 'k', kind: 'browser.state', at: START, seq: 1, sessionId: MAIN, author: null, body: state() };
    // the task page provides its task's org; the address `/orchestrator` has none
    const { router } = mount(
      t,
      [
        {
          path: '/orchestrator',
          element: (
            <TaskOrg.Provider value={t.org}>
              <Component item={item} />
            </TaskOrg.Provider>
          ),
        },
      ],
      '/orchestrator',
    );
    fireEvent.click(await screen.findByTestId('browser.watch'));
    expect(router.state.location.pathname).toBe(`/o/${t.org}/s/${MAIN}`);
    // without a task page and without an org in the address there is no way into a session
    cleanup();
    mount(t, [{ path: '/orchestrator', element: <Component item={item} /> }], '/orchestrator');
    await screen.findByTestId('chat.browser.state');
    expect(screen.queryByTestId('browser.watch')).toBeNull();
  });

  it('has no "Watch live" without a session and a neutral row for a body that does not follow the contract', async () => {
    const t = await taskWorld();
    await card(t, state(), null);
    expect(screen.queryByTestId('browser.watch')).toBeNull();
    expect(screen.queryByTestId('browser.record.open')).toBeNull();
    const other = await taskWorld();
    await card(other, { ...state(), extra: 1 });
    expect(screen.getByTestId('chat.workvm.invalid')).toBeInTheDocument();
  });
});

describe('operation cards', () => {
  it('know browser.open and browser.close', () => {
    expect(KNOWN_TYPES.has('browser.open')).toBe(true);
    expect(KNOWN_TYPES.has('browser.close')).toBe(true);
  });
});

interface Tab {
  readonly t: TaskWorld;
  readonly hub: RecordHub;
  readonly listeners: BrowserListener[];
  readonly handle: { setKbps: ReturnType<typeof vi.fn>; release: ReturnType<typeof vi.fn> };
  readonly watch: ReturnType<typeof vi.fn>;
  readonly opener: ReturnType<typeof vi.fn>;
  readonly prefs: Prefs;
  readonly unmount: () => void;
}

/** The Browser tab of the browser world's session with `entries` in the record and `states` in the store. */
async function tab(
  entries: ReturnType<typeof read>[],
  states: Record<string, unknown>[] = [state()],
  storage: Record<string, string> = {},
): Promise<Tab> {
  const t = await taskWorld();
  const hub = new RecordHub(entries);
  const listeners: BrowserListener[] = [];
  const handle = { setKbps: vi.fn(), release: vi.fn() };
  const watch = vi.fn((_org: string, _session: string, listener: BrowserListener) => {
    listeners.push(listener);
    return handle;
  });
  const opener = vi.fn(() => async (frame: unknown) => {
    const { browser, seq, ts } = frame as { browser: string; seq: number; ts: string };
    return { browser, seq, ts: Date.parse(ts), jpeg: new Uint8Array([seq]) };
  });
  const context: BrowserContext = { ...hub.context(), store: t.store, watches: () => ({ watch }), opener };
  const items = new Map(Object.entries(storage));
  const prefs = new Prefs({
    getItem: (key) => items.get(key) ?? null,
    setItem: (key, value) => items.set(key, value),
    removeItem: (key) => items.delete(key),
  });
  putEvents(
    t.store,
    WG,
    states.map((body, index) => read(1_000_000 + index, { kind: 'browser.state', body })),
  );
  const element = <BrowserTab org={t.org} wg={WG} task={BROWSER_TASK} session={SESSION} />;
  mount(t, [{ path: '/', element }], '/', 'en', context, prefs);
  await waitFor(() => expect(hub.requests.length).toBeGreaterThan(0));
  await waitFor(() => expect(screen.queryByTestId('browser.record.loading')).toBeNull(), { timeout: 30_000 });
  return {
    t,
    hub,
    listeners,
    handle,
    watch,
    opener,
    prefs,
    unmount: () => cleanup(),
  };
}

const rows = () => screen.queryAllByTestId('browser.record.row');
const live = (seq: number, ts = new Date().toISOString(), browser = BROWSER) => ({
  session_id: SESSION,
  frame: { browser, seq, ts },
});

describe('browser tab', () => {
  it("offers the task's owner to take the screen over while the browser is open", async () => {
    const { t } = await tab([]);
    expect(screen.queryByTestId('browser.takeover.start')).toBeNull(); // the store knows no task of this person yet
    act(() => {
      putTasks(t.store, [taskRow(t, { task_id: BROWSER_TASK, main_session_id: SESSION }) as never]);
      putSession(t.store, sessionRow(t, { session_id: SESSION, task_id: BROWSER_TASK }) as never, [], 0);
    });
    expect(within(screen.getByTestId('browser.tab')).getByTestId('browser.takeover.start')).toBeInTheDocument();
    act(() => {
      const body = state({ state: 'closed', reason: 'browser_idle' });
      putEvents(t.store, WG, [read(1_000_100, { kind: 'browser.state', body })]);
    });
    expect(screen.queryByTestId('browser.takeover.start')).toBeNull();
  });

  it('shows the record newest first with every field and without any picture', async () => {
    const t = await tab([
      read(1, { body: action(1, { tool: 'browser_navigate', action: 'navigate', target: null }) }),
      read(2, { body: action(2, { tool: 'browser_type', action: 'type', text: '••••', target: '#password' }) }),
      read(3, { body: action(3, { ok: false, error: 'No such element', notice: 'Dialog accepted', title: '' }) }),
      read(4, { body: action(4) }),
      read(5, { body: action(5) }),
      read(6, { status: 'unverifiable' }),
      read(7, { body: action(7, { ok: false, error: null }) }),
    ]);
    expect(screen.getByTestId('browser.watch-only')).toHaveTextContent('Watch only – no input reaches the page.');
    expect(screen.getByTestId('browser.note.workvm')).toHaveTextContent(
      'The browser of the work VM (workvm_browse and scripts there) is neither recorded nor live.',
    );
    expect(screen.queryByTestId('browser.none')).toBeNull();
    expect(rows().map((row) => row.getAttribute('data-seq'))).toEqual(['7', '6', '5', '4', '3', '2', '1']);
    expect(rows()[1]).toHaveTextContent('This entry could not be read (signature_invalid).');
    const [seven, , , , three, two, one] = rows();
    expect(within(seven!).getByTestId('browser.record.result')).toHaveTextContent(/^Failed$/);
    expect(within(three!).getByTestId('browser.record.result')).toHaveTextContent('Failed: No such element');
    expect(within(three!).getByTestId('browser.record.notice')).toHaveTextContent('Dialog accepted');
    expect(within(three!).queryByTestId('browser.record.title')).toBeNull();
    expect(two).toHaveAttribute('data-tool', 'browser_type');
    expect(within(two!).getByTestId('browser.record.action')).toHaveTextContent('browser_type · type');
    expect(within(two!).getByTestId('browser.record.text')).toHaveTextContent('••••');
    expect(within(two!).getByTestId('browser.record.target')).toHaveTextContent('#password');
    expect(within(one!).getByTestId('browser.record.result')).toHaveTextContent('Done');
    expect(within(one!).queryByTestId('browser.record.target')).toBeNull();
    expect(within(one!).getByTestId('browser.record.url')).toHaveTextContent('https://example.com/1');
    expect(within(one!).getByTestId('browser.record.title')).toHaveTextContent('Page 1');
    // no picture of an action, and without a live frame no main picture either
    expect(shownPictures()).toBe(0);
    expect(screen.queryByTestId('browser.live')).toBeNull();
    expect(screen.queryByTestId('browser.live.badge')).toBeNull();
    expect(screen.getByTestId('browser.picture.none')).toHaveTextContent('No live picture.');
    expect(screen.queryByTestId('browser.record.older')).toBeNull();
    expect(t.watch).toHaveBeenCalledWith(t.t.org, SESSION, expect.anything(), 1000);
  });

  it('shows an older stored action with its former picture fields like any other entry, without picture or error', async () => {
    await tab([
      read(1, { body: legacyAction(1) }),
      read(2, { body: legacyAction(2, { image: null, image_omitted: 'too_large' }) }),
      read(3, { body: action(3) }),
    ]);
    expect(rows().map((row) => row.getAttribute('data-seq'))).toEqual(['3', '2', '1']);
    for (const [index, row] of rows().entries()) {
      const seq = 3 - index;
      expect(within(row).getByTestId('browser.record.action')).toHaveTextContent('browser_click · click');
      expect(within(row).getByTestId('browser.record.result')).toHaveTextContent('Done');
      expect(within(row).getByTestId('browser.record.url')).toHaveTextContent(`https://example.com/${seq}`);
      expect(row).not.toHaveTextContent('could not be read');
    }
    expect(shownPictures()).toBe(0);
    expect(screen.queryByTestId('browser.record.failed')).toBeNull();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('shows live frames of the newest open browser session with "Live" and the age after 30 s', async () => {
    const t = await tab([read(1)]);
    const [listener] = t.listeners;
    await act(async () => listener!.live(live(4)));
    const picture = await screen.findByTestId('browser.live');
    expect(picture).toHaveAttribute('data-seq', '4');
    expect(picture).toHaveAttribute('data-browser', BROWSER);
    expect(picture.getAttribute('src')).toMatch(/^data:image\/jpeg;base64,/);
    expect(screen.queryByTestId('browser.picture.none')).toBeNull();
    expect(picture).toHaveAttribute('alt', "Live picture of the session's browser");
    expect(screen.getByTestId('browser.live.badge')).toHaveTextContent('Live');
    expect(screen.getByTestId('browser.live.age')).not.toBeVisible();
    // an older frame and a frame of another browser session are not shown
    await act(async () => listener!.live(live(3)));
    await act(async () => listener!.live(live(9, undefined, BROWSER2)));
    expect(screen.getByTestId('browser.live')).toHaveAttribute('data-seq', '4');
    await act(async () => listener!.live(live(5, new Date(Date.now() - 45_000).toISOString())));
    await waitFor(() => expect(screen.getByTestId('browser.live.age')).toBeVisible());
    await waitFor(() => expect(screen.getByTestId('browser.live.age')).toHaveTextContent(/4[45] s old/), {
      timeout: 3000,
    });
    // a live entry arrives as a frame
    await act(async () => listener!.action({ scope_id: WG, scope_seq: 2, event: { header: {}, entry: read(2) } }));
    await waitFor(() => expect(rows()).toHaveLength(2));
    // the browser session closes: no picture is shown any more (the record holds none)
    act(() => putEvents(t.t.store, WG, [read(2_000_000, { kind: 'browser.state', body: state({ state: 'closed' }) })]));
    await waitFor(() => expect(screen.queryByTestId('browser.live')).toBeNull());
    expect(screen.queryByTestId('browser.live.badge')).toBeNull();
    expect(screen.getByTestId('browser.picture.none')).toHaveTextContent('No live picture.');
    expect(shownPictures()).toBe(0);
  });

  it('keeps the bandwidth choice in this browser and hands it to the watch', async () => {
    const t = await tab([], [state()], { 'agent-platform.browser-bandwidth': 'economical' });
    expect(t.watch).toHaveBeenCalledWith(t.t.org, SESSION, expect.anything(), 250);
    const select = screen.getByTestId('browser.kbps');
    expect(select).toHaveValue('economical');
    expect(
      within(select)
        .getAllByRole('option')
        .map((option) => option.textContent),
    ).toEqual(['Economical (250 kbit/s)', 'Standard (1000 kbit/s)', 'Sharp (3000 kbit/s)']);
    expect(screen.getByLabelText('Bandwidth of the live picture')).toBe(select);
    fireEvent.change(select, { target: { value: 'sharp' } });
    expect(select).toHaveValue('sharp');
    expect(t.prefs.browserBandwidth()).toBe('sharp');
    expect(t.handle.setKbps).toHaveBeenCalledWith(3000);
    expect(t.watch).toHaveBeenCalledTimes(1);
  });

  it('says when nothing is there yet, when the watch is refused and when a picture does not open', async () => {
    const t = await tab([], []);
    expect(screen.getByTestId('browser.none')).toHaveTextContent('This session has not opened a browser yet.');
    expect(screen.getByTestId('browser.record.empty')).toHaveTextContent('No actions recorded yet.');
    expect(screen.getByTestId('browser.picture.none')).toHaveTextContent(
      "No live picture. It appears while the session's browser is open.",
    );
    expect(screen.queryByTestId('browser.live.badge')).toBeNull();
    expect(screen.queryByTestId('browser.refused')).toBeNull();
    act(() => t.listeners[0]!.refused());
    expect(screen.getByTestId('browser.refused')).toHaveTextContent('The browser of this session cannot be watched.');
    expect(screen.queryByTestId('browser.live.failed')).toBeNull();
  });

  it('shows the code of a live frame that does not open', async () => {
    const t = await taskWorld();
    const listeners: BrowserListener[] = [];
    const context: BrowserContext = {
      ...new RecordHub([]).context(),
      store: t.store,
      watches: () => ({
        watch: (_org: string, _session: string, listener: BrowserListener) => {
          listeners.push(listener);
          return { setKbps: () => undefined, release: () => undefined };
        },
      }),
      opener: () => () => Promise.reject(new CryptoError('decrypt_failed')),
    };
    putEvents(t.store, WG, [read(10, { kind: 'browser.state', body: state() })]);
    mount(
      t,
      [{ path: '/', element: <BrowserTab org={t.org} wg={WG} task={BROWSER_TASK} session={SESSION} /> }],
      '/',
      'en',
      context,
    );
    await act(async () => listeners[0]!.live(live(1)));
    expect(await screen.findByTestId('browser.live.failed')).toHaveTextContent(
      'A live picture could not be opened: Cannot be opened',
    );
  });

  it('reports a failed record and shows what was read while loading', async () => {
    const t = await taskWorld();
    const hub = new RecordHub([read(1)]);
    const context: BrowserContext = {
      ...hub.context(),
      store: t.store,
      watches: () => ({ watch: () => ({ setKbps: () => undefined, release: () => undefined }) }),
      opener: () => () => Promise.reject(new Error('none')),
    };
    let release!: () => void;
    hub.request.mockImplementationOnce(
      () =>
        new Promise((_resolve, reject) => {
          release = () => reject(new HubError('rate_limited', 429));
        }),
    );
    mount(
      t,
      [{ path: '/', element: <BrowserTab org={t.org} wg={WG} task={BROWSER_TASK} session={SESSION} /> }],
      '/',
      'en',
      context,
    );
    expect(await screen.findByTestId('browser.record.loading')).toHaveTextContent('Loading the record…');
    act(() => release());
    expect(await screen.findByTestId('browser.record.failed')).toHaveTextContent(
      'The record could not be loaded: Too many attempts. It is tried again.',
    );
    expect(screen.queryByTestId('browser.record.loading')).toBeNull();
  });

  it('shows the ten newest entries, leads to the record and releases on unmount', async () => {
    const t = await tab(Array.from({ length: 45 }, (_, index) => read(index + 1)));
    expect(rows()).toHaveLength(RECORD_FIRST);
    expect(rows()[0]).toHaveAttribute('data-seq', '45');
    // only the newest page was read, and nothing reads on here
    expect(t.hub.requests).toHaveLength(1);
    expect(t.hub.requests[0]).toContain(`limit=${RECORD_FIRST}&`);
    const link = screen.getByTestId('browser.record.show-all');
    expect(link).toHaveTextContent(/^Show all$/);
    expect(link).toHaveAttribute('href', recordPath(t.t.org, BROWSER_TASK, SESSION));
    t.unmount();
    expect(t.handle.release).toHaveBeenCalled();
    expect(shownPictures()).toBe(0);
  });

  it('has no link while the ten entries are all', async () => {
    await tab(Array.from({ length: RECORD_FIRST }, (_, index) => read(index + 1)));
    expect(rows()).toHaveLength(RECORD_FIRST);
    expect(screen.queryByTestId('browser.record.show-all')).toBeNull();
  });
});

describe('record volume', () => {
  it('opens a record of 5 000 actions with one request of ten', async () => {
    const t = await tab(Array.from({ length: 5000 }, (_, index) => read(index + 1)));
    expect(rows()).toHaveLength(RECORD_FIRST);
    expect(t.hub.requests).toHaveLength(1);
    expect(t.hub.read.mock.calls.flatMap(([, , items]) => items)).toHaveLength(RECORD_FIRST);
  }, 60_000);
});

describe('record page', () => {
  /** The page of the record `hub` holds. */
  async function page(hub: RecordHub) {
    const t = await taskWorld();
    const listeners: BrowserListener[] = [];
    const context: BrowserContext = {
      ...hub.context(),
      store: t.store,
      watches: () => ({
        watch: (_org, _session, listener) => {
          listeners.push(listener);
          return { setKbps: () => undefined, release: () => undefined };
        },
      }),
      opener: () => () => Promise.reject(new Error('none')),
    };
    const task = taskRow(t, { task_id: BROWSER_TASK, wg_id: WG, main_session_id: SESSION });
    t.client.on(`GET /v1/tasks/${BROWSER_TASK}`, () => ({ task, sessions: [] }));
    mount(
      t,
      [{ path: '/o/:org/t/:task/sessions/:session/record', element: <BrowserRecordScreen /> }],
      recordPath(t.org, BROWSER_TASK, SESSION),
      'en',
      context,
    );
    return { t, listeners };
  }

  it('reads every entry page by page while it is scrolled, and shows a new one by itself', async () => {
    const hub = new RecordHub(Array.from({ length: 130 }, (_, index) => read(index + 1)));
    const { t, listeners } = await page(hub);
    await waitFor(() => expect(rows()[0]).toHaveAttribute('data-seq', '130'));
    expect(hub.requests).toHaveLength(1);
    expect(hub.requests[0]).toContain(`limit=${RECORD_READ}&`);
    expect(screen.getByTestId('browser.record.page.back')).toHaveAttribute(
      'href',
      `/o/${t.org}/s/${SESSION}?tab=browser`,
    );
    // the end is watched once the page is settled
    await waitFor(() => toEnd('browser.record.page.rows'));
    await waitFor(() => readOn('browser.record.page.rows'));
    await waitFor(() => expect(hub.requests).toHaveLength(2));
    expect(listeners).toHaveLength(1);
  });

  it('says that the record could not be read and reads it again on request', async () => {
    const hub = new RecordHub([read(1), read(2)]);
    hub.fail = new HubError('unavailable', 503);
    await page(hub);
    expect(await screen.findByTestId('browser.record.page.failed')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.queryByTestId('browser.record.page.empty')).toBeNull();
    hub.fail = null;
    fireEvent.click(screen.getByTestId('browser.record.page.failed.retry'));
    await waitFor(() => expect(rows().map((row) => row.getAttribute('data-seq'))).toEqual(['2', '1']));
    expect(screen.queryByTestId('browser.record.page.failed')).toBeNull();
    expect(hub.requests).toHaveLength(2);
  });

  it('says when the record has no entry', async () => {
    const hub = new RecordHub();
    await page(hub);
    // the same paragraph says that the record is read before it says that there is nothing
    await waitFor(() =>
      expect(screen.getByTestId('browser.record.page.empty')).toHaveTextContent('No actions recorded yet.'),
    );
    expect(hub.requests).toHaveLength(1);
    expect(screen.queryByTestId('browser.record.page.failed')).toBeNull();
  });

  it('keeps the entries beside a failed read of an older page, which is read again on request', async () => {
    const hub = new RecordHub(Array.from({ length: 130 }, (_, index) => read(index + 1)));
    await page(hub);
    await waitFor(() => expect(rows()[0]).toHaveAttribute('data-seq', '130'));
    await waitFor(() => toEnd('browser.record.page.rows'));
    hub.fail = new HubError('unavailable', 503);
    await waitFor(() => readOn('browser.record.page.rows'));
    expect(await screen.findByTestId('browser.record.page.more-failed')).toHaveAttribute('data-code', 'unavailable');
    expect(rows().length).toBeGreaterThan(0);
    hub.fail = null;
    fireEvent.click(screen.getByTestId('browser.record.page.more-failed.retry'));
    await waitFor(() => expect(screen.queryByTestId('browser.record.page.more-failed')).toBeNull());
    expect(hub.requests.at(-1)).toContain('before=31&');
    await waitFor(() => expect(screen.getByTestId('browser.record.page.rows')).toHaveAttribute('data-total', '130'));
  });

  it('finds an entry by what its row says; one that could not be read says nothing to find', async () => {
    const hub = new RecordHub([
      read(1, { body: action(1, { title: 'Invoice overview' }) }),
      read(2, { status: 'unverifiable' }),
      read(3),
    ]);
    await page(hub);
    await waitFor(() => expect(rows()).toHaveLength(3));
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'invoice' } });
    await waitFor(() => expect(rows().map((row) => row.getAttribute('data-seq'))).toEqual(['1']));
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'signature_invalid' } });
    expect(await screen.findByTestId('browser.record.page.none')).toBeInTheDocument();
    expect(screen.queryAllByTestId('browser.record.page.empty')).toHaveLength(0);
  });
});

describe('session screen', () => {
  it('has a Browser tab that shows the platform browser of the session', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/sessions/${MAIN}`, () => ({ session: sessionRow(t), transitions: [], children: [] }));
    t.client.on(`GET /v1/tasks/${TASK}`, () => ({
      task: taskRow(t),
      sessions: [{ session: sessionRow(t), transitions: [] }],
    }));
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
    mount(t, [{ path: '/o/:org/s/:session', element: <SessionScreen /> }], `/o/${t.org}/s/${MAIN}?tab=browser`);
    const link = await screen.findByTestId('session.tabs.browser');
    expect(link).toHaveTextContent('Browser');
    expect(link).toHaveAttribute('aria-current', 'page');
    expect(await screen.findByTestId('browser.tab')).toBeInTheDocument();
    expect(screen.queryByTestId('terminal.label')).toBeNull();
    act(() => putEvents(t.store, t.wg, [verified(t, 'browser.state', state({ state: 'closed' }), { session: MAIN })]));
    expect(screen.queryByTestId('browser.none')).toBeNull();
  });
});
