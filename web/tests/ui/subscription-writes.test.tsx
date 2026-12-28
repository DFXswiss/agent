// U-WEB-ui-subscriptions: the writes of one subscription (`ui/subscriptions/writes.ts`), for both providers wherever the
// form exists. A write that never ends is given up after its time and holds no later one back, also when the hub stored
// it all the same; none is sent once the browser is unlocked with other keys, which see neither the failures nor the
// labels of the ones before; and the focus is back where it was after a save that failed.
import { act as flush, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { Subscription } from '../../src/core/credentials/subscriptions';
import { HubError, type RequestOptions } from '../../src/core/net/signedFetch';
import { setIdentity } from '../../src/core/store/slices/me';
import { SubscriptionCard } from '../../src/ui/subscriptions/SubscriptionCard';
import { SubscriptionManager } from '../../src/ui/subscriptions/SubscriptionManager';
import { fill, manageDevices, type ManageWorld, manageWorld, P2, SEAT } from '../core/credentials/manage-hub';
import { A, body } from '../core/credentials/sub-hub';
import { actor } from '../core/log/world';
import { mount } from './chat-world';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const LABELLED = [
  { provider: 'claude' as const, id: SEAT, own: true, name: 'My seat', note: 'the review seat' },
  { provider: 'openai' as const, id: P2, own: false, name: 'Second', note: 'for reviews' },
];
const MAILBOX = {
  imap_host: 'imap.example.com',
  imap_port: 993,
  imap_user: 'box',
  imap_password: 'not-real',
  email: 'box@example.com',
};
/** The time a write gets (`WRITE_MS`). */
const BOUND = 45_000;

async function page() {
  const w = await manageWorld();
  await fill(w);
  manageDevices(w);
  mount(w.t, [{ path: '/subscriptions/manage', element: <SubscriptionManager /> }], '/subscriptions/manage');
  return w;
}

const card = async (id: string) => within(await screen.findByTestId(`subcard.${id}`));
async function act(id: string, action: string) {
  const found = await card(id);
  fireEvent.click(found.getByTestId('subcard.actions.more'));
  fireEvent.click(found.getByTestId(`subcard.${action}`));
  return found;
}
const change = async (id: string, field: 'name' | 'note', value: string) => {
  const found = await act(id, 'edit');
  fireEvent.change(found.getByTestId(`subcard.${field}`), { target: { value } });
  fireEvent.click(found.getByTestId('subcard.save'));
  return found;
};
const putsOf = (w: ManageWorld, id: string) => w.hub.puts.filter((put) => put.id === id);
const settle = () => flush(() => new Promise<void>((resolve) => setTimeout(resolve, 50)));

/** The timers of the bound, which run out only by `end` (the first one that still runs). */
function bounds() {
  const real = globalThis.setTimeout;
  const running = new Map<unknown, () => void>();
  vi.spyOn(globalThis, 'setTimeout').mockImplementation(((run: () => void, ms?: number, ...rest: unknown[]) => {
    const timer = real(run, ms, ...rest);
    if (ms === BOUND) running.set(timer, run);
    return timer;
  }) as typeof setTimeout);
  const clear = globalThis.clearTimeout;
  vi.spyOn(globalThis, 'clearTimeout').mockImplementation((timer) => {
    running.delete(timer);
    clear(timer);
  });
  return {
    end: () => {
      const [first] = running;
      expect(first).toBeDefined();
      clearTimeout(first![0] as ReturnType<typeof setTimeout>);
      flush(() => first![1]());
    },
    running,
  };
}

/** Holds the first read of the record `id` a write makes until `release`. */
async function held(w: ManageWorld, id: string) {
  await card(id);
  let release: () => void = () => undefined;
  w.hub.heldGet.set(id, new Promise<void>((resolve) => (release = resolve)));
  const asked = vi.spyOn(w.hub.heldGet, 'get');
  const reads = () => asked.mock.calls.filter(([read]) => read === id).length;
  return {
    release: () => release(),
    reads,
    begun: async () => {
      await waitFor(() => expect(reads()).toBe(1));
      w.hub.heldGet.clear();
    },
  };
}

/** The browser takes the focus from an element that is disabled; the document of the tests does not. */
const loseFocus = () =>
  flush(() => {
    const other = document.createElement('button');
    document.body.append(other);
    other.focus();
    other.remove();
    expect(document.body).toHaveFocus();
  });

describe('a write that never ends', () => {
  it.each(LABELLED)('is given up after its time, and the later one is written ($provider)', async ({ id }) => {
    const w = await page();
    const request = vi.spyOn(w.t.client, 'request');
    const time = bounds();
    const read = await held(w, id);
    const first = await change(id, 'name', 'Earlier');
    await read.begun();
    const sent = request.mock.calls.findLast(([, target]) => target.endsWith(`/subscriptions/${id}`));
    const signal = (sent?.[2] as RequestOptions | undefined)?.signal;
    expect(signal?.aborted).toBe(false);
    fireEvent.click(first.getByTestId('subcard.cancel'));
    await change(id, 'name', 'Later');
    await settle();
    expect(putsOf(w, id)).toHaveLength(0);
    time.end();
    expect(signal?.aborted).toBe(true);
    const failed = await (await card(id)).findByTestId('subcard.failed');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(failed).toHaveTextContent('Not saved (name “Earlier”): ');
    await waitFor(() => expect(screen.queryByTestId('subcard.labels')).toBeNull());
    expect(await w.opened(id)).toMatchObject({ name: 'Later' });
    // answered at last, the one given up sends nothing more
    read.release();
    await settle();
    expect(putsOf(w, id)).toHaveLength(1);
    expect(await w.opened(id)).toMatchObject({ name: 'Later' });
    expect(time.running.size).toBe(0);
  });

  it.each(LABELLED)('may have reached the hub: the next one keeps what it stored ($provider)', async ({ id }) => {
    const w = await page();
    await card(id);
    const time = bounds();
    const request = w.t.client.request.bind(w.t.client);
    // the hub stores the first write, and its answer never comes
    let lost = false;
    w.t.client.request = async (method: string, target: string, options?: { body?: unknown }) => {
      const answer = await request(method, target, options);
      if (method !== 'PUT' || lost) return answer;
      lost = true;
      return new Promise(() => undefined);
    };
    const found = await change(id, 'name', 'Reached');
    await waitFor(() => expect(lost).toBe(true));
    time.end();
    expect(await found.findByTestId('subcard.failed')).toHaveAttribute('data-code', 'unavailable');
    // the row says what the hub holds now
    await waitFor(() => expect(found.getByTestId('subcard.detail')).toHaveTextContent(/^Reached$/));
    fireEvent.click(found.getByTestId('subcard.cancel'));
    await change(id, 'note', 'a new note');
    await waitFor(() => expect(screen.queryByTestId('subcard.labels')).toBeNull());
    expect(await w.opened(id)).toMatchObject({ name: 'Reached', note: 'a new note' });
  });

  // the second provider has no mailbox form until #3379
  it.each([SEAT, A])('of a mailbox is given up as well, and its form can be used again (%s)', async (id) => {
    const w = await page();
    await w.put(id, body({ name: 'Boxed', mailbox: MAILBOX }), id === SEAT ? { own: true } : {});
    cleanup();
    mount(w.t, [{ path: '/subscriptions/manage', element: <SubscriptionManager /> }], '/subscriptions/manage');
    const time = bounds();
    const read = await held(w, id);
    const found = await act(id, 'mailbox.open');
    fireEvent.click(found.getByTestId('submailbox.remove'));
    await read.begun();
    expect(found.getByTestId('submailbox.remove')).toBeDisabled();
    time.end();
    expect(await found.findByTestId('submailbox.failed')).toHaveAttribute('data-code', 'unavailable');
    fireEvent.click(found.getByTestId('submailbox.remove'));
    await waitFor(() => expect(screen.queryByTestId('submailbox')).toBeNull());
    expect(await w.opened(id)).not.toHaveProperty('mailbox');
  });
});

describe('after the browser is unlocked with other keys', () => {
  const fixed = async (seat: (typeof LABELLED)[number]) => {
    const w = await manageWorld();
    await fill(w);
    const item: Subscription = {
      id: seat.id,
      provider: seat.provider,
      primary: false,
      status: 'logged_in',
      code: null,
      name: seat.name,
      note: seat.note,
      email: 'seat@example.com',
      use: null,
      reading: null,
      mailbox: null,
      ...(!seat.own && { owned: { org: w.t.org, sameAs: null } }),
    };
    mount(w.t, [{ path: '/s', element: <SubscriptionCard item={item} onChanged={() => undefined} /> }], '/s');
    const other = (await actor('another one')).identity;
    return { w, unlock: () => flush(() => setIdentity(w.t.store, other)) };
  };

  it.each(LABELLED)('sends no write that still waited ($provider)', async (seat) => {
    const { w, unlock } = await fixed(seat);
    const read = await held(w, seat.id);
    const found = await change(seat.id, 'name', 'Earlier');
    await read.begun();
    fireEvent.click(found.getByTestId('subcard.cancel'));
    await change(seat.id, 'name', 'Later');
    unlock();
    read.release();
    await settle();
    expect(putsOf(w, seat.id)).toHaveLength(0);
    expect(read.reads()).toBe(1);
    expect(screen.queryByTestId('subcard.failed')).toBeNull();
  });

  it.each(LABELLED)('shows neither a failure nor a label of before ($provider)', async (seat) => {
    const { w, unlock } = await fixed(seat);
    // the name is written, the note is not
    w.hub.failPut = [undefined as never, new HubError('forbidden', 403)];
    const found = await act(seat.id, 'edit');
    fireEvent.change(found.getByTestId('subcard.name'), { target: { value: 'Typed' } });
    fireEvent.change(found.getByTestId('subcard.note'), { target: { value: 'typed note' } });
    fireEvent.click(found.getByTestId('subcard.save'));
    expect(await found.findByTestId('subcard.failed')).toHaveTextContent('typed note');
    fireEvent.click(found.getByTestId('subcard.cancel'));
    await act(seat.id, 'edit');
    expect(found.getByTestId('subcard.name')).toHaveValue('Typed');
    fireEvent.click(found.getByTestId('subcard.cancel'));
    unlock();
    expect(screen.queryByTestId('subcard.failed')).toBeNull();
    await act(seat.id, 'edit');
    expect(found.getByTestId('subcard.name')).toHaveValue(seat.name);
  });
});

describe('the focus after a save that failed', () => {
  it.each(LABELLED)('is back in the field it was sent from ($provider)', async ({ id }) => {
    const w = await page();
    const read = await held(w, id);
    w.hub.failPut = [new HubError('forbidden', 403)];
    const found = await act(id, 'edit');
    const field = found.getByTestId('subcard.name');
    fireEvent.change(field, { target: { value: 'New' } });
    flush(() => field.focus());
    fireEvent.submit(found.getByTestId('subcard.labels'));
    await read.begun();
    loseFocus();
    read.release();
    await found.findByTestId('subcard.failed');
    await waitFor(() => expect(field).toHaveFocus());
  });

  it.each(LABELLED)('stays where the person went meanwhile ($provider)', async ({ id }) => {
    const w = await page();
    const read = await held(w, id);
    w.hub.failPut = [new HubError('forbidden', 403)];
    const found = await act(id, 'edit');
    const field = found.getByTestId('subcard.name');
    fireEvent.change(field, { target: { value: 'New' } });
    flush(() => field.focus());
    fireEvent.submit(found.getByTestId('subcard.labels'));
    await read.begun();
    flush(() => found.getByTestId('subcard.cancel').focus());
    read.release();
    await found.findByTestId('subcard.failed');
    await settle();
    expect(found.getByTestId('subcard.cancel')).toHaveFocus();
  });

  it.each([
    { form: 'mailbox.open', button: 'submailbox.remove', failed: 'submailbox.failed', id: SEAT },
    { form: 'mailbox.open', button: 'submailbox.remove', failed: 'submailbox.failed', id: A },
    { form: 'use', button: 'subuse.save', failed: 'subuse.failed', id: SEAT },
  ])('is back on $button ($id)', async ({ form, button, failed, id }) => {
    const w = await page();
    await w.put(id, body({ name: 'Boxed', mailbox: MAILBOX }), id === SEAT ? { own: true } : {});
    cleanup();
    mount(w.t, [{ path: '/subscriptions/manage', element: <SubscriptionManager /> }], '/subscriptions/manage');
    const read = await held(w, id);
    w.hub.failPut = [new HubError('forbidden', 403)];
    const found = await act(id, form);
    const pressed = found.getByTestId(button);
    flush(() => pressed.focus());
    fireEvent.click(pressed);
    await read.begun();
    loseFocus();
    read.release();
    await found.findByTestId(failed);
    await waitFor(() => expect(pressed).toHaveFocus());
  });
});
