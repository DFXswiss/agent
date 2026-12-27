// The button "Take over the screen" (ADR-106 section 3a): only for the task's owner and only while the browser is open,
// on the chat card (in the live view: `browser.test.tsx`); one click asks the device, shows the one-time password and
// follows the link without it; the missing helper, a refused pass, every end and the new start; the end stays after the browser closed.
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { sealResponse } from '../../src/core/crypto/request';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { setLog } from '../../src/core/store/slices/orgs';
import { putSession, putTasks } from '../../src/core/store/slices/tasks';
import { TakeOver } from '../../src/ui/browser/TakeOver';
import { I18nProvider } from '../../src/ui/i18n';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { HANDLER_WAIT_MS } from '../../src/ui/window-link';
import { BROWSER, state } from '../core/browser/world';
import { type Actor, actor } from '../core/log/world';
import { sessionRow, taskRow, type TaskWorld, taskWorld } from '../core/tasks/world';
import { appStandIn } from './app-stand-in';
import { MAIN, mount, TASK } from './chat-world';

const KEY = `${'A'.repeat(42)}A`;
const PASS = `${'B'.repeat(42)}E`;
const OFFER = { step: 'vnc', key: KEY, password: 'Ab3dEf7h', idle_seconds: 120 };

/** The links followed (jsdom follows no link of another scheme; the test keeps it from trying). */
let followed: string[] = [];
const stayHere = (event: Event) => {
  if (!(event.target instanceof HTMLAnchorElement)) return;
  event.preventDefault();
  followed.push(event.target.getAttribute('href')!);
};

beforeEach(() => {
  followed = [];
  document.addEventListener('click', stayHere);
});
afterEach(() => {
  document.removeEventListener('click', stayHere);
  vi.useRealTimers();
});

interface Desk {
  readonly t: TaskWorld;
  /** The requests posted, in order. */
  readonly requests: string[];
  /** The device answers the newest request with `body`; the page learns it by the frame of the live channel. */
  readonly answer: (body: Record<string, unknown>, final?: boolean) => Promise<void>;
  readonly passes: () => number;
}

/** The task world with the session on a device of the org that answers the page's requests. */
async function desk(owner?: string): Promise<Desk> {
  const t = await taskWorld();
  const device: Actor = await actor('org-device');
  await t.world.admitDevice(t.me, device, [t.wg]);
  setLog(t.store, t.org, t.world.log!);
  putTasks(t.store, [taskRow(t, owner === undefined ? {} : { owner_id: owner }) as never]);
  putSession(t.store, sessionRow(t, { state: 'working', device_id: device.id }) as never, [], 0);
  const requests: string[] = [];
  const responses = new Map<string, unknown[]>();
  const states = new Map<string, string>();
  t.client.on('POST /v1/device-requests', (body) => {
    const id = (body as { envelope: { header: { id: string } } }).envelope.header.id;
    requests.push(id);
    responses.set(id, []);
    states.set(id, 'delivered');
    t.client.on(`GET /v1/device-requests/${id}`, () => ({
      request_id: id,
      kind: 'vnc.open',
      device_id: device.id,
      state: states.get(id),
      created_at: '2026-11-21T12:00:00.000Z',
      expires_at: '2026-11-21T12:15:00.000Z',
      responses: responses.get(id),
    }));
    t.client.on(`POST /v1/vnc/${id}/passes`, () => ({ pass: PASS, expires_in: 60 }));
    return { request_id: id, state: 'pending' };
  });
  const answer = async (body: Record<string, unknown>, final = false) => {
    const id = requests.at(-1)!;
    const seq = responses.get(id)!.length + 1;
    const envelope = await sealResponse(
      {
        v: 1,
        id: `01a1ee56-5e00-7000-8000-0000000000f${seq}`,
        user: t.me.id,
        device: device.id,
        kind: 'vnc.open',
        in_reply_to: id,
        seq,
        final,
        ts: '2026-11-21T12:00:00.000Z',
        enc_alg: 'HPKE-X25519-A256GCM',
      },
      t.me.identity.kemPublic(),
      new TextEncoder().encode(JSON.stringify(body)),
      device.identity.sig.privateKey,
    );
    responses.get(id)!.push({ seq, envelope, created_at: '2026-11-21T12:00:01.000Z' });
    if (final) states.set(id, 'answered');
    await act(async () => {
      t.store.update('requests', (known) => ({ ...known, seqs: { ...known.seqs, [id]: seq } }));
    });
  };
  const passes = () => t.client.calls.filter((call) => call.target.endsWith('/passes')).length;
  return { t, requests, answer, passes };
}

function page(t: TaskWorld, open = true, locale: 'en' | 'de' = 'en') {
  const app = appStandIn({ store: t.store, tasks: t.context, userId: null, config: {} });
  const tree = (now: boolean, browser: string | null = BROWSER, session = MAIN) => (
    <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n(locale)}>
        <TakeOver session={session} browser={browser} open={now} />
      </I18nProvider>
    </AppEnvProvider>
  );
  const view = render(tree(open));
  return {
    ...view,
    setOpen: (now: boolean) => view.rerender(tree(now)),
    /** The live view: the newest open browser of the session, null without one. */
    show: (browser: string | null, session = MAIN) => view.rerender(tree(browser !== null, browser, session)),
  };
}

const start = () => fireEvent.click(screen.getByTestId('browser.takeover.start'));
/** Clicks the button and lets the device offer the screen. */
async function offered(d: Desk) {
  const count = d.requests.length;
  start();
  await waitFor(() => expect(d.requests).toHaveLength(count + 1));
  await screen.findByTestId('browser.takeover.waiting');
  await d.answer(OFFER);
  await screen.findByTestId('browser.takeover.password');
}

describe('who sees the button', () => {
  it("is the task's owner while the browser is open", async () => {
    const d = await desk();
    const view = page(d.t, true, 'de');
    expect(screen.getByTestId('browser.takeover.start')).toHaveTextContent('Bildschirm übernehmen');
    view.setOpen(false);
    expect(screen.queryByTestId('browser.takeover')).toBeNull();
  });

  it('is nobody else', async () => {
    page((await desk('0190f000-0000-7000-8000-0000000000ee')).t);
    expect(screen.queryByTestId('browser.takeover')).toBeNull();
  });

  it('stands on the chat card of an open browser, not of a closed one', async () => {
    const { default: StateCard } = await import('../../src/ui/browser/StateCard');
    const d = await desk();
    const item = (key: string, body: unknown) =>
      ({ key, kind: 'browser.state', at: 0, seq: 1, sessionId: MAIN, author: null, body }) as never;
    const element = (
      <>
        <StateCard item={item('a', state())} />
        <StateCard item={item('b', state({ state: 'closed', reason: 'browser_idle' }))} />
        <StateCard item={item('c', state({ state: 'starting' }))} />
      </>
    );
    mount(d.t, [{ path: '/o/:org/t/:task', element }], `/o/${d.t.org}/t/${TASK}`);
    expect(screen.getAllByTestId('chat.browser.state')).toHaveLength(3);
    const button = screen.getByTestId('browser.takeover.start');
    expect(button.closest('[data-testid="chat.browser.state"]')).toHaveAttribute('data-state', 'open');
  });
});

describe('taking the screen over', () => {
  it('shows the one-time password and opens the viewer through a link without it', async () => {
    const d = await desk();
    const write = vi.fn(async () => undefined);
    vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText: write } });
    page(d.t);
    await offered(d);
    expect(screen.getByTestId('browser.takeover.password')).toHaveTextContent('Ab3dEf7h');
    expect(screen.queryByTestId('browser.takeover.start')).toBeNull(); // one connection at a time
    await waitFor(() =>
      expect(followed).toEqual([`dfx-agent://screen?request=${d.requests[0]}&pass=${PASS}&key=${KEY}`]),
    );
    fireEvent.click(screen.getByTestId('browser.takeover.copy'));
    expect(await screen.findByText('Copied')).toBeInTheDocument();
    expect(write).toHaveBeenCalledWith('Ab3dEf7h');
    // a further answer read by the watch does not open the viewer again; the button does, with a pass of its own
    await d.answer(OFFER);
    expect(d.passes()).toBe(1);
    fireEvent.click(screen.getByTestId('browser.takeover.reopen'));
    await waitFor(() => expect(followed).toHaveLength(2));
    expect(d.passes()).toBe(2);
    vi.unstubAllGlobals();
  });

  it('names the one step to install the helper when nothing took the link', async () => {
    const d = await desk();
    page(d.t);
    await offered(d);
    await waitFor(() => expect(followed).toHaveLength(1));
    const missing = await screen.findByTestId('browser.takeover.missing', {}, { timeout: HANDLER_WAIT_MS + 2000 });
    expect(missing).toHaveTextContent('agent-platform window install');
    // the next try is taken: the page loses the focus
    fireEvent.click(screen.getByTestId('browser.takeover.reopen'));
    await waitFor(() => expect(followed).toHaveLength(2));
    act(() => void window.dispatchEvent(new Event('blur')));
    await waitFor(() => expect(screen.queryByTestId('browser.takeover.missing')).toBeNull(), {
      timeout: HANDLER_WAIT_MS + 2000,
    });
  }, 15_000);

  it('says that the pass was refused and keeps the way to try again', async () => {
    const d = await desk();
    page(d.t);
    start();
    await waitFor(() => expect(d.requests).toHaveLength(1));
    d.t.client.on(`POST /v1/vnc/${d.requests[0]}/passes`, () => {
      throw new HubError('rate_limited', 429);
    });
    await d.answer(OFFER);
    expect(await screen.findByTestId('browser.takeover.link.failed')).toHaveAttribute('data-code', 'rate_limited');
    expect(followed).toEqual([]);
    d.t.client.on(`POST /v1/vnc/${d.requests[0]}/passes`, () => ({ pass: PASS, expires_in: 60 }));
    fireEvent.click(screen.getByTestId('browser.takeover.reopen'));
    await waitFor(() => expect(followed).toHaveLength(1));
    expect(screen.queryByTestId('browser.takeover.link.failed')).toBeNull();
  });

  it.each([
    ['idle', 'Connection ended: there was no input for too long.'],
    ['closed', 'Connection ended.'],
    ['unpaired', 'Your Mac did not connect. Run this there once in Terminal: agent-platform window install.'],
    ['timeout', 'Connection ended: the time for this take-over ran out.'],
    ['broken', 'Connection ended: the data of the connection was damaged.'],
    ['unreachable', "Connection ended: the session's device could not reach the platform."],
  ])('says why the connection ended (%s) and starts again', async (reason, text) => {
    const d = await desk();
    page(d.t);
    await offered(d);
    await d.answer({ step: 'done', reason }, true);
    expect(await screen.findByTestId('browser.takeover.ended')).toHaveTextContent(text);
    expect(screen.queryByTestId('browser.takeover.password')).toBeNull();
    expect(screen.getByTestId('browser.takeover.start')).toHaveTextContent('Take over the screen again');
    await offered(d);
    expect(d.requests).toHaveLength(2);
    expect(screen.queryByTestId('browser.takeover.ended')).toBeNull();
  });

  it('keeps the reason after the browser closed, without a way to start', async () => {
    const d = await desk();
    const view = page(d.t);
    await offered(d);
    view.setOpen(false);
    expect(screen.getByTestId('browser.takeover.password')).toBeInTheDocument();
    await d.answer({ step: 'done', reason: 'ended' }, true);
    expect(await screen.findByTestId('browser.takeover.ended')).toHaveTextContent(
      'Connection ended: the browser of the session was closed.',
    );
    expect(screen.queryByTestId('browser.takeover.start')).toBeNull();
  });

  it('never shows the password of one browser at another one that took its place', async () => {
    const d = await desk();
    const view = page(d.t);
    await offered(d);
    view.show(null); // closed: its state stays
    expect(screen.getByTestId('browser.takeover.password')).toBeInTheDocument();
    expect(screen.queryByTestId('browser.takeover.start')).toBeNull();
    view.show('br-0123456789ff');
    expect(screen.queryByTestId('browser.takeover.password')).toBeNull();
    expect(screen.getByTestId('browser.takeover.start')).toHaveTextContent('Take over the screen');
    await offered(d);
    expect(d.requests).toHaveLength(2);
  });

  it('never shows the password of one session at another one, also with the same browser ID', async () => {
    const d = await desk();
    const other = '0190f000-0000-7000-8000-0000000000a2';
    putSession(d.t.store, sessionRow(d.t, { state: 'working', session_id: other }) as never, [], 0);
    const view = page(d.t);
    await offered(d);
    view.show(BROWSER, other);
    expect(screen.queryByTestId('browser.takeover.password')).toBeNull();
    expect(screen.getByTestId('browser.takeover.start')).toHaveTextContent('Take over the screen');
    view.show(BROWSER); // back at the first one: its connection is still there
    expect(await screen.findByTestId('browser.takeover.password')).toHaveTextContent('Ab3dEf7h');
  });

  it('keeps the connection when the chat replaces the card, without opening the viewer again', async () => {
    const d = await desk();
    const first = page(d.t);
    await offered(d);
    await waitFor(() => expect(followed).toHaveLength(1));
    first.unmount();
    page(d.t, false); // the new card of the browser that closed
    expect(await screen.findByTestId('browser.takeover.password')).toHaveTextContent('Ab3dEf7h');
    expect(followed).toHaveLength(1);
    expect(d.passes()).toBe(1);
    await d.answer({ step: 'done', reason: 'ended' }, true);
    expect(await screen.findByTestId('browser.takeover.ended')).toHaveAttribute('data-reason', 'ended');
    expect(screen.queryByTestId('browser.takeover.start')).toBeNull();
  });

  it('keeps a request whose card was replaced before it was sent, and why it could not be sent', async () => {
    const d = await desk();
    let send!: () => void;
    d.t.client.on(
      'POST /v1/device-requests',
      () =>
        new Promise((_, reject) => {
          send = () => reject(new HubError('device_not_assigned', 403));
        }),
    );
    const first = page(d.t);
    start();
    await waitFor(() => expect(send).toBeDefined());
    first.unmount();
    page(d.t, false);
    expect(screen.getByTestId('browser.takeover.waiting')).toBeInTheDocument();
    await act(async () => send());
    expect(await screen.findByTestId('browser.takeover.failed')).toHaveAttribute('data-code', 'device_not_assigned');
  });

  it('shows a failure of the device and a request that could not be sent', async () => {
    const d = await desk();
    page(d.t);
    start();
    await waitFor(() => expect(d.requests).toHaveLength(1));
    await d.answer({ step: 'failed', code: 'no_screen' }, true);
    expect(await screen.findByTestId('browser.takeover.failed')).toHaveAttribute('data-code', 'no_screen');
    d.t.client.on('POST /v1/device-requests', () => {
      throw new HubError('device_not_assigned', 403);
    });
    start();
    await waitFor(() =>
      expect(screen.getByTestId('browser.takeover.failed')).toHaveAttribute('data-code', 'device_not_assigned'),
    );
  });

  it('opens nothing for a page that was left while the pass was on its way', async () => {
    const d = await desk();
    const view = page(d.t);
    start();
    await waitFor(() => expect(d.requests).toHaveLength(1));
    let give!: (value: unknown) => void;
    d.t.client.on(`POST /v1/vnc/${d.requests[0]}/passes`, () => new Promise((resolve) => (give = resolve)));
    await d.answer(OFFER);
    await waitFor(() => expect(d.passes()).toBe(1));
    view.unmount();
    await act(async () => give({ pass: PASS, expires_in: 60 }));
    expect(followed).toEqual([]);
  });

  it('says no refused pass of a card that was replaced while the pass was on its way', async () => {
    const d = await desk();
    const first = page(d.t);
    start();
    await waitFor(() => expect(d.requests).toHaveLength(1));
    let refuse!: () => void;
    d.t.client.on(
      `POST /v1/vnc/${d.requests[0]}/passes`,
      () => new Promise((_, reject) => (refuse = () => reject(new HubError('rate_limited', 429)))),
    );
    await d.answer(OFFER);
    await waitFor(() => expect(d.passes()).toBe(1));
    first.unmount();
    page(d.t, false);
    expect(await screen.findByTestId('browser.takeover.password')).toHaveTextContent('Ab3dEf7h');
    await act(async () => refuse());
    expect(screen.queryByTestId('browser.takeover.link.failed')).toBeNull();
    expect(followed).toEqual([]);
  });

  it('follows a request that was sent after its page was left only on the next page of the browser', async () => {
    const d = await desk();
    const store = d.t.client.routes.get('POST /v1/device-requests')!;
    let send!: () => void;
    d.t.client.on(
      'POST /v1/device-requests',
      (body, target) => new Promise((resolve) => (send = () => resolve(store(body, target)))),
    );
    const first = page(d.t);
    start();
    await waitFor(() => expect(send).toBeDefined());
    first.unmount();
    await act(async () => send());
    await waitFor(() => expect(d.requests).toHaveLength(1));
    // the time the page would need to follow it
    await act(() => new Promise((resolve) => setTimeout(resolve, 0)));
    const reads = () => d.t.client.of(`GET /v1/device-requests/${d.requests[0]}`);
    expect(reads()).toHaveLength(0);
    page(d.t);
    await waitFor(() => expect(reads().length).toBeGreaterThan(0));
    await d.answer(OFFER);
    expect(await screen.findByTestId('browser.takeover.password')).toHaveTextContent('Ab3dEf7h');
  });
});
