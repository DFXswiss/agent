// U-WEB-ui-subscriptions: the writes of one subscription (`ui/subscriptions/writes.ts`), for both providers wherever the
// form exists. A write that never ends is given up after its time and holds no later one back, also when the hub stored
// it all the same, and so is a logout or a removal; none is sent once the browser is unlocked with other keys, which see
// neither the failures nor the labels of the ones before; and the focus is back where it was after a save that failed.
// Nothing opened is kept once the cards are gone. "how a write ends" has one test for each end a write can have, the lines
// of the table in pull request 3719: what becomes of the queue, the labels, the form, the message, the list and what is
// kept. "a record whose read started before a write ended" holds every comparison with a record to one that was read
// later, and "a save that waits is settled when it is sent" has one test for each write that can wait while its card is
// replaced or the subscription is logged out, removed or moved. "what a save of name and note writes" has every
// combination of what the person, an own save, somebody else and a later read did. The form "Use" is locked while it is saved and says when there are too many organizations.
import { act as flush, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { useState } from 'react';
import { flushSync } from 'react-dom';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { type Labels, MAX_ORGS, type Subscription } from '../../src/core/credentials/subscriptions';
import { HubError, type RequestOptions } from '../../src/core/net/signedFetch';
import { setIdentity } from '../../src/core/store/slices/me';
import { setPhase } from '../../src/core/store/slices/session';
import { nextInOrder } from '../../src/core/subscriptions/order';
import { routes } from '../../src/ui/screens/subscriptions/routes';
import { useFocusReturn } from '../../src/ui/subscriptions/focusReturn';
import { SubscriptionCard } from '../../src/ui/subscriptions/SubscriptionCard';
import { SubscriptionManager, SubscriptionManagerAll } from '../../src/ui/subscriptions/SubscriptionManager';
import { OWN, useWrites, Writes } from '../../src/ui/subscriptions/writes';
import {
  fill,
  manageDevices,
  type ManageWorld,
  manageWorld,
  MINE,
  P2,
  programBody,
  SEAT,
} from '../core/credentials/manage-hub';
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
/** An own further subscription of the second provider. */
const SECOND = '0190f000-0000-7000-8000-0000000000fb';
const MAILBOX = {
  imap_host: 'imap.example.com',
  imap_port: 993,
  imap_user: 'box',
  imap_password: 'not-real',
  email: 'box@example.com',
};
/** An own further subscription and one of the organization, of either provider. */
const BOXED = [SEAT, SECOND, A, P2];
/** Stores the one of `BOXED` with its own mailbox. */
const boxed = (w: ManageWorld, id: string) => {
  const program = id === SECOND || id === P2;
  const login = program ? programBody : body;
  const content = { name: 'Boxed', email: 'boxed@example.com', mailbox: MAILBOX };
  return w.put(id, login(content), { program, own: id === SEAT || id === SECOND });
};
/** The time a write gets (`WRITE_MS`). */
const BOUND = 45_000;

const MANAGE = '/subscriptions/manage';
const ALL = '/subscriptions/manage/all';
/** The full list the subscription stands in. */
const fullList = (own: boolean) => (org: string) => (own ? ALL : `${ALL}?org=${org}`);

async function page(
  seed: (w: ManageWorld) => Promise<void> = async () => undefined,
  locale: 'en' | 'de' = 'en',
  path: (org: string) => string = () => MANAGE,
) {
  const w = await manageWorld();
  await fill(w);
  await seed(w);
  manageDevices(w);
  const pages = [
    { path: MANAGE, element: <SubscriptionManager /> },
    { path: ALL, element: <SubscriptionManagerAll /> },
  ];
  const { router } = mount(w.t, pages, path(w.t.org), locale);
  const go = (to: string) => flush(() => router.navigate(to));
  return { ...w, go, leave: () => go('/elsewhere'), back: () => go(path(w.t.org)) };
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
async function holdRead(w: ManageWorld, id: string) {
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

/** The first `method` request of the record `id` gets no answer; `reaches`: the hub does what it asks all the same. */
function silent(w: ManageWorld, method: string, id: string, reaches = false) {
  const request = w.t.client.request.bind(w.t.client);
  const found = { sent: false, signal: undefined as AbortSignal | undefined, calls: [] as string[] };
  w.t.client.request = async (sent: string, target: string, options?: RequestOptions) => {
    found.calls.push(`${sent} ${target}`);
    if (sent !== method || !target.endsWith(`/${id}`) || found.sent) return request(sent, target, options);
    found.signal = options?.signal;
    if (reaches) await request(sent, target, options);
    found.sent = true;
    return new Promise(() => undefined);
  };
  return found;
}

/** Holds the answer of the first `method` request of the record `id` until `end`, which gives it, also once the request
 *  was aborted, or drops the connection with an error; `reaches`: the hub does what the request asks. */
function answerLater(w: ManageWorld, method: string, id: string, reaches = true) {
  const request = w.t.client.request.bind(w.t.client);
  const found = { sent: false, calls: [] as string[], end: (() => undefined) as (error?: HubError) => void };
  let taken = false;
  w.t.client.request = async (sent: string, target: string, options?: RequestOptions) => {
    found.calls.push(`${sent} ${target}`);
    if (sent !== method || !target.endsWith(`/${id}`) || taken) return request(sent, target, options);
    taken = true;
    const answer = reaches ? await request(sent, target, options) : undefined;
    return new Promise((resolve, reject) => {
      found.end = (error) => (error === undefined ? resolve(answer) : reject(error));
      found.sent = true;
    });
  };
  return {
    is: found,
    begun: () => waitFor(() => expect(found.sent).toBe(true)),
    end: async (error?: HubError) => {
      found.end(error);
      await settle();
    },
    /** How often the list of the subscription's owner was asked for since. */
    lists: (own: boolean) =>
      found.calls.filter((call) =>
        (own ? /^GET \/v1\/me\/subscriptions(\?|$)/ : /^GET \/v1\/orgs\/[^/]+\/subscriptions(\?|$)/).test(call),
      ).length,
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

/** Everything that can be read from `from`: values, objects and the content of maps and sets. A `WeakMap` holds its
 *  keys only as long as somebody else does. */
const readable = (from: readonly unknown[]): Set<unknown> => {
  const found = new Set<unknown>();
  const open = [...from];
  while (open.length > 0) {
    const next = open.pop();
    if (found.has(next)) continue;
    found.add(next);
    if (typeof next !== 'object' || next === null) continue;
    if (next instanceof Map) open.push(...next.keys(), ...next.values());
    if (next instanceof Set) open.push(...next);
    for (const key of Reflect.ownKeys(next)) open.push(Object.getOwnPropertyDescriptor(next, key)?.value);
  }
  return found;
};
/** What the writes of every card shown since hold, and how many subscriptions and lists are still kept. */
const watch = () => {
  const shown = vi.spyOn(Writes.prototype, 'show');
  const all = () => readable(shown.mock.contexts);
  return {
    all,
    texts: () => JSON.stringify([...all()].filter((value) => typeof value === 'string')),
    /** The lists that are read again. */
    lists: () =>
      [...all()]
        .flatMap((value) => (value instanceof Map ? [...value.keys()] : []))
        .filter((key) => typeof key === 'function').length,
    /** The owners of these lists, each as often as a list shows it. */
    owners: () =>
      [...all()]
        .flatMap((value) => (value instanceof Map ? [...value] : []))
        .flatMap(([key, owners]) => (typeof key === 'function' ? (owners as readonly string[]) : []))
        .sort(),
    kept: () => {
      const values = [...all()].flatMap((value) => (value instanceof Map ? [...value.values()] : []));
      return values.filter((value) => value instanceof Writes).length;
    },
  };
};
const opened = (all: Set<unknown>) =>
  [...all].filter((value) => typeof value === 'object' && value !== null && 'email' in value);

describe('a write that never ends', () => {
  it.each(LABELLED)('is given up after its time, and the later one is written ($provider)', async ({ id }) => {
    const w = await page();
    const request = vi.spyOn(w.t.client, 'request');
    const time = bounds();
    const read = await holdRead(w, id);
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
    // the row says what the hub holds now, so nothing says that it was not saved
    await waitFor(() => expect(found.getByTestId('subcard.detail')).toHaveTextContent(/^Reached$/));
    expect(found.queryByTestId('subcard.failed')).toBeNull();
    fireEvent.click(found.getByTestId('subcard.cancel'));
    await change(id, 'note', 'a new note');
    await waitFor(() => expect(screen.queryByTestId('subcard.labels')).toBeNull());
    expect(await w.opened(id)).toMatchObject({ name: 'Reached', note: 'a new note' });
  });

  it.each(
    LABELLED.flatMap((seat) =>
      (['name', 'note'] as const).flatMap((field) => [true, false].map((reread) => ({ ...seat, field, reread }))),
    ),
  )(
    'may have stored the $field: the former one typed again is sent ($provider, read again: $reread)',
    async ({ id, field, reread, ...seat }) => {
      const w = await page();
      await card(id);
      const time = bounds();
      const lost = silent(w, 'PUT', id, true);
      const found = await change(id, field, 'Reached');
      await waitFor(() => expect(lost.sent).toBe(true));
      if (!reread) {
        // the list that is read again does not arrive
        const request = w.t.client.request.bind(w.t.client);
        w.t.client.request = (method: string, target: string, options?: RequestOptions) =>
          method === 'GET' && /\/subscriptions(\?|$)/.test(target)
            ? new Promise(() => undefined)
            : request(method, target, options);
      }
      time.end();
      if (!reread) expect(await found.findByTestId('subcard.failed')).toHaveAttribute('data-code', 'unavailable');
      const shown = field === 'name' ? 'subcard.detail' : 'subcard.note.text';
      if (reread) {
        if (field === 'note') fireEvent.click(found.getByText('Details'));
        await waitFor(() => expect(found.getByTestId(shown)).toHaveTextContent(/^Reached$/));
        expect(found.queryByTestId('subcard.failed')).toBeNull();
      }
      expect(await w.opened(id)).toMatchObject({ [field]: 'Reached' });
      fireEvent.change(found.getByTestId(`subcard.${field}`), { target: { value: seat[field] } });
      fireEvent.click(found.getByTestId('subcard.save'));
      await waitFor(() => expect(screen.queryByTestId('subcard.labels')).toBeNull());
      expect(await w.opened(id)).toMatchObject({ name: seat.name, note: seat.note });
      expect(putsOf(w, id)).toHaveLength(2);
    },
  );

  it.each(BOXED)('of a mailbox is given up as well, and its form can be used again (%s)', async (id) => {
    const w = await page();
    await boxed(w, id);
    cleanup();
    mount(w.t, [{ path: '/subscriptions/manage', element: <SubscriptionManager /> }], '/subscriptions/manage');
    const time = bounds();
    const read = await holdRead(w, id);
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

describe('how a write ends', () => {
  const WHAT = ['labels', 'logout', 'remove'] as const;
  const DROPPED = new HubError('unavailable', 0);
  type Seat = (typeof LABELLED)[number];
  const EACH = LABELLED.flatMap((seat) => WHAT.map((what) => ({ ...seat, what })));

  /** Starts the write `what` of the card; a save writes the name and the note. */
  const begin = async (id: string, what: (typeof WHAT)[number]) => {
    const found = await act(id, what === 'labels' ? 'edit' : what);
    if (what === 'remove') fireEvent.click(found.getByTestId('subcard.remove.yes'));
    if (what !== 'labels') return found;
    fireEvent.change(found.getByTestId('subcard.name'), { target: { value: 'Written' } });
    fireEvent.change(found.getByTestId('subcard.note'), { target: { value: 'written too' } });
    fireEvent.click(found.getByTestId('subcard.save'));
    return found;
  };
  const method = (what: (typeof WHAT)[number]) => (what === 'remove' ? 'DELETE' : 'PUT');
  /** The list says what the hub holds after the write `what`, and nothing says that it failed. */
  const saysDone = async (id: string, what: (typeof WHAT)[number]) => {
    if (what === 'remove') await waitFor(() => expect(screen.queryByTestId(`subcard.${id}`)).toBeNull());
    else {
      const found = await card(id);
      if (what === 'labels')
        await waitFor(() => expect(found.getByTestId('subcard.detail')).toHaveTextContent(/^Written$/));
      else
        await waitFor(() =>
          expect(found.getByTestId('subcard.status')).toHaveAttribute('data-status', 'not_logged_in'),
        );
      if (what === 'logout') expect(await found.findByTestId('subcard.revoke')).toBeVisible();
    }
    // a list read before the write ended may show it already; the message goes with the one read after it
    await waitFor(() => expect(screen.queryByTestId('subcard.failed')).toBeNull());
  };
  /** The list says what the hub still holds after the write `what` was not done. */
  const saysNotDone = async ({ id, name }: Seat, code: string) => {
    const found = await card(id);
    expect(await found.findByTestId('subcard.failed')).toHaveAttribute('data-code', code);
    expect(found.getByTestId('subcard.detail')).toHaveTextContent(new RegExp(`^${name}$`));
    expect(found.getByTestId('subcard.status')).not.toHaveAttribute('data-status', 'not_logged_in');
    return found;
  };

  it.each(EACH)('answered: the form closes and the list is read again ($provider, $what)', async (row) => {
    const { id, own, what } = row;
    const w = await page();
    await card(id);
    const sent = answerLater(w, method(what), id);
    await begin(id, what);
    await sent.begun();
    const before = sent.lists(own);
    await sent.end();
    await saysDone(id, what);
    expect(sent.lists(own)).toBe(before + 1);
    expect(screen.queryByTestId('subcard.labels')).toBeNull();
    // the name and the note are one write
    expect(sent.is.calls.filter((call) => call.startsWith(`${method(what)} `))).toHaveLength(1);
  });

  it.each(EACH)('refused: the form stays, nothing is read, the next one is written ($provider, $what)', async (row) => {
    const { id, own, what } = row;
    const w = await page();
    await card(id);
    const sent = answerLater(w, method(what), id, false);
    await begin(id, what);
    await sent.begun();
    const before = sent.lists(own);
    await sent.end(new HubError('forbidden', 403));
    const found = await saysNotDone(row, 'forbidden');
    expect(sent.lists(own)).toBe(before);
    if (what === 'labels') {
      expect(found.getByTestId('subcard.failed')).toHaveTextContent('Not saved (name “Written”, note “written too”): ');
      expect(found.getByTestId('subcard.note')).toHaveValue('written too');
      fireEvent.click(found.getByTestId('subcard.save'));
    } else if (what === 'remove') fireEvent.click(found.getByTestId('subcard.remove.yes'));
    else await begin(id, what);
    await saysDone(id, what);
  });

  it.each(LABELLED)('conflict: the second try keeps what the other device stored ($provider)', async ({ id, own }) => {
    const w = await page();
    await card(id);
    const { email } = await w.opened(id);
    const request = w.t.client.request.bind(w.t.client);
    let puts = 0;
    w.t.client.request = async (sent: string, target: string, options?: RequestOptions) => {
      if (sent === 'PUT' && ++puts === 1) {
        // another device is faster
        const content = { name: 'By another', note: 'by another', email };
        await w.put(id, own ? body(content) : programBody(content), own ? { own: true } : { program: true });
      }
      return request(sent, target, options);
    };
    const found = await change(id, 'name', 'Written');
    await waitFor(() => expect(found.getByTestId('subcard.detail')).toHaveTextContent(/^Written$/));
    expect(puts).toBe(2);
    expect(await w.opened(id)).toMatchObject({ name: 'Written', note: 'by another' });
    expect(screen.queryByTestId('subcard.labels')).toBeNull();
    expect(screen.queryByTestId('subcard.failed')).toBeNull();
  });

  it.each(LABELLED)('conflict twice: it is refused, and nothing is read ($provider)', async (seat) => {
    const { id, own } = seat;
    const w = await page();
    await card(id);
    const sent = answerLater(w, 'none', id);
    w.hub.failPut = [new HubError('version_conflict', 409), new HubError('version_conflict', 409)];
    const before = sent.lists(own);
    await begin(id, 'labels');
    const found = await saysNotDone(seat, 'version_conflict');
    await settle();
    expect(sent.lists(own)).toBe(before);
    expect(putsOf(w, id)).toHaveLength(2);
    expect(found.getByTestId('subcard.name')).toHaveValue('Written');
  });

  it.each(LABELLED)('given up while sending: the next one is written, the message stays ($provider)', async (seat) => {
    const { id, own } = seat;
    const w = await page();
    await card(id);
    const time = bounds();
    const sent = answerLater(w, 'PUT', id, false);
    const found = await begin(id, 'labels');
    await sent.begun();
    fireEvent.click(found.getByTestId('subcard.cancel'));
    const before = sent.lists(own);
    time.end();
    await saysNotDone(seat, 'unavailable');
    await waitFor(() => expect(sent.lists(own)).toBe(before + 1));
    await sent.end();
    expect(sent.lists(own)).toBe(before + 1);
    await saysNotDone(seat, 'unavailable');
    await change(id, 'name', 'Later');
    await waitFor(() => expect(found.getByTestId('subcard.detail')).toHaveTextContent(/^Later$/));
    expect(await w.opened(id)).toMatchObject({ name: 'Later', note: seat.note });
    expect(found.queryByTestId('subcard.failed')).toBeNull();
  });

  // merge_blocker of the review of #3698: the hub stored the first one, whose answer is checked for longer than its time
  it.each(LABELLED)('given up while checked: it changes nothing after the next one ($provider)', async (seat) => {
    const { id, own } = seat;
    const w = await page();
    await card(id);
    const time = bounds();
    const sent = answerLater(w, 'PUT', id);
    const found = await begin(id, 'labels');
    await sent.begun();
    fireEvent.click(found.getByTestId('subcard.cancel'));
    time.end();
    await waitFor(() => expect(found.getByTestId('subcard.detail')).toHaveTextContent(/^Written$/));
    await change(id, 'name', 'Later');
    await waitFor(() => expect(found.getByTestId('subcard.detail')).toHaveTextContent(/^Later$/));
    await act(id, 'edit');
    fireEvent.change(found.getByTestId('subcard.note'), { target: { value: 'half typed' } });
    const before = sent.lists(own);
    await sent.end();
    // neither the open form nor the list, nor the form opened next, and no message
    expect(found.getByTestId('subcard.note')).toHaveValue('half typed');
    expect(sent.lists(own)).toBe(before);
    fireEvent.click(found.getByTestId('subcard.cancel'));
    await act(id, 'edit');
    expect(found.getByTestId('subcard.name')).toHaveValue('Later');
    expect(found.getByTestId('subcard.note')).toHaveValue('written too');
    expect(found.queryByTestId('subcard.failed')).toBeNull();
    expect(await w.opened(id)).toMatchObject({ name: 'Later', note: 'written too' });
    expect(putsOf(w, id)).toHaveLength(2);
  });

  it.each(LABELLED.flatMap((seat) => (['logout', 'remove'] as const).map((what) => ({ ...seat, what }))))(
    'given up while checked: a late one changes nothing ($provider, $what)',
    async ({ id, own, what }) => {
      const w = await page();
      await card(id);
      const time = bounds();
      const sent = answerLater(w, method(what), id);
      await begin(id, what);
      await sent.begun();
      time.end();
      await saysDone(id, what);
      const before = sent.lists(own);
      if (what === 'logout') await act(id, 'edit');
      await sent.end();
      expect(sent.lists(own)).toBe(before);
      expect(screen.queryByTestId('subcard.labels') !== null).toBe(what === 'logout');
      expect(screen.queryByTestId('subcard.failed')).toBeNull();
    },
  );

  // an organization's subscription has no use to choose
  it.each([...BOXED.map((id) => ({ form: 'mailbox', id })), { form: 'use', id: SEAT }, { form: 'use', id: SECOND }])(
    'given up while checked: a late one closes no form ($form, $id)',
    async ({ form, id }) => {
      const own = id === SEAT || id === SECOND;
      const w = await page((world) => boxed(world, id));
      await card(id);
      const time = bounds();
      const sent = answerLater(w, 'PUT', id);
      const [action, button, failed] =
        form === 'mailbox'
          ? ['mailbox.open', 'submailbox.remove', 'submailbox.failed']
          : ['use', 'subuse.save', 'subuse.failed'];
      const found = await act(id, action!);
      if (form === 'use') {
        fireEvent.click(found.getByTestId('subuse.shared'));
        fireEvent.click(found.getByTestId(`subuse.org.${w.t.org}`));
      }
      fireEvent.click(found.getByTestId(button!));
      await sent.begun();
      const before = sent.lists(own);
      time.end();
      expect(await found.findByTestId(failed!)).toHaveAttribute('data-code', 'unavailable');
      await waitFor(() => expect(sent.lists(own)).toBe(before + 1));
      await sent.end();
      // the form is open with its message, and can be used again
      expect(found.getByTestId(failed!)).toHaveAttribute('data-code', 'unavailable');
      expect(sent.lists(own)).toBe(before + 1);
      if (form === 'use') {
        expect(found.getByTestId(`subuse.org.${w.t.org}`)).toBeChecked();
        fireEvent.click(found.getByTestId(button!));
        await found.findByTestId('subuse.saved');
        expect(await w.opened(id)).toMatchObject({ use: { orgs: [w.t.org] } });
      } else expect(await w.opened(id)).not.toHaveProperty('mailbox');
    },
  );

  it.each(
    EACH.flatMap((row) => [
      { ...row, reaches: true, code: 'unavailable' },
      { ...row, reaches: true, code: 'signature_invalid' },
      { ...row, reaches: false, code: 'unavailable' },
    ]),
  )('connection dropped: the list is read again ($provider, $what, done: $reaches, $code)', async (row) => {
    const { id, own, what, reaches, code } = row;
    const w = await page();
    await card(id);
    const sent = answerLater(w, method(what), id, reaches);
    await begin(id, what);
    await sent.begun();
    const before = sent.lists(own);
    await sent.end(new HubError(code, code === 'unavailable' ? 0 : 200));
    await waitFor(() => expect(sent.lists(own)).toBe(before + 1));
    if (reaches) await saysDone(id, what);
    else {
      const found = await saysNotDone(row, code);
      if (what === 'labels') expect(found.getByTestId('subcard.name')).toHaveValue('Written');
    }
  });

  it.each(EACH)('keys changed: a late answer changes nothing and nothing is read ($provider, $what)', async (row) => {
    const { id, own, what } = row;
    const w = await page();
    const held = watch();
    await w.leave();
    await w.back();
    await card(id);
    const sent = answerLater(w, method(what), id);
    await begin(id, what);
    await sent.begun();
    const other = (await actor('another one')).identity;
    // with the list still there
    await flush(async () => setIdentity(w.t.store, other));
    await settle();
    const before = sent.lists(own);
    await sent.end();
    expect(sent.lists(own)).toBe(before);
    expect(screen.queryByTestId('subcard.failed')).toBeNull();
    expect(screen.queryByTestId('subcard.revoke')).toBeNull();
    expect(held.texts()).not.toMatch(/Written|written too/);
  });

  it.each(
    EACH.flatMap((row) => [
      { ...row, how: 'time' },
      { ...row, how: 'dropped' },
    ]),
  )('card gone: the list still there is read again ($provider, $what, $how)', async ({ id, own, what, how }) => {
    const w = await page(undefined, 'en', fullList(own));
    await card(id);
    const time = bounds();
    const sent = answerLater(w, method(what), id);
    const found = await begin(id, what);
    await sent.begun();
    const search = (value: string) =>
      fireEvent.change(screen.getByRole('searchbox', { name: 'Search subscriptions' }), { target: { value } });
    if (what !== 'logout')
      fireEvent.click(found.getByTestId(what === 'labels' ? 'subcard.cancel' : 'subcard.remove.no'));
    search('no such subscription');
    await waitFor(() => expect(screen.queryByTestId(`subcard.${id}`)).toBeNull());
    const before = sent.lists(own);
    if (how === 'time') time.end();
    else await sent.end(DROPPED);
    await waitFor(() => expect(sent.lists(own)).toBe(before + 1));
    await settle();
    search('');
    await saysDone(id, what);
  });

  it.each(EACH)('list gone: the one that is there is read, not the gone one ($provider, $what)', async (row) => {
    const { id, own, what } = row;
    const w = await page();
    const held = watch();
    await w.leave();
    await w.back();
    await card(id);
    const time = bounds();
    const sent = answerLater(w, method(what), id);
    await begin(id, what);
    await sent.begun();
    await w.go(fullList(own)(w.t.org));
    if (what !== 'remove') await card(id);
    await settle();
    const before = sent.lists(own);
    // the page before showed both lists
    expect(held.lists()).toBe(1);
    time.end();
    await waitFor(() => expect(sent.lists(own)).toBe(before + 1));
    await saysDone(id, what);
    await sent.end();
    expect(sent.lists(own)).toBe(before + 1);
  });

  it.each(EACH)('page left: nothing is read and no list is kept ($provider, $what)', async (row) => {
    const { id, own, what } = row;
    const w = await page();
    const held = watch();
    await w.leave();
    await w.back();
    await card(id);
    expect(held.lists()).toBe(2);
    const time = bounds();
    const sent = answerLater(w, method(what), id);
    await begin(id, what);
    await sent.begun();
    await w.leave();
    expect(held.lists()).toBe(0);
    expect(held.kept()).toBe(1);
    const before = sent.lists(own);
    time.end();
    await settle();
    await sent.end();
    expect(sent.lists(own)).toBe(before);
    // what failed waits for a card; the list that is there again says what the hub holds
    expect(held.kept()).toBe(1);
    await w.back();
    await saysDone(id, what);
  });
});

// merge_blocker of the review of 315bd25d: the record on the screen was read before the write that is compared with it
describe('a record whose read started before a write ended says nothing of that write', () => {
  type Seat = (typeof LABELLED)[number];
  type Lists = 'arrives' | 'hangs' | 'fails';
  /** `stored`: written, answered. `unanswered`: written, the connection dropped. `lost`: dropped before the hub had it. */
  type Put = 'stored' | 'unanswered' | 'lost';

  /** The hub's connection: how each write of the record `id` ends, in their order, and what becomes of the lists that are
   *  read; `before` a write ends something else may happen. */
  function connection(
    w: ManageWorld,
    id: string,
    puts: Put[],
    before: (put: number) => Promise<void> = async () => {},
  ) {
    const request = w.t.client.request.bind(w.t.client);
    const found = { lists: 'arrives' as Lists, puts: 0, asked: 0 };
    w.t.client.request = async (method: string, target: string, options?: RequestOptions) => {
      if (method === 'GET' && /\/subscriptions(\?|$)/.test(target)) {
        found.asked += 1;
        if (found.lists === 'hangs') return new Promise(() => undefined);
        if (found.lists === 'fails') throw new HubError('unavailable', 503);
      }
      if (method !== 'PUT' || !target.endsWith(`/${id}`)) return request(method, target, options);
      const put = puts[found.puts] ?? 'stored';
      found.puts += 1;
      const number = found.puts;
      const answer = put === 'lost' ? undefined : await request(method, target, options);
      await before(number);
      if (put !== 'stored') throw new HubError('unavailable', 0);
      return answer;
    };
    return found;
  }
  /** Another device stores `labels`. */
  const byAnother = async (w: ManageWorld, { id, own }: Seat, labels: { name: string; note: string }) => {
    const { email } = await w.opened(id);
    const content = { ...labels, email };
    await w.put(id, own ? body(content) : programBody(content), own ? { own: true } : { program: true });
  };
  const again = async (w: { leave: () => Promise<void> | void; back: () => Promise<void> | void }) => {
    await w.leave();
    await w.back();
  };

  it.each(
    LABELLED.flatMap((seat) =>
      (['stored', 'unanswered'] as const).flatMap((first) =>
        (['hangs', 'fails'] as const).map((lists) => ({ ...seat, first, lists })),
      ),
    ),
  )(
    'the message stays until a later read holds the value ($provider, first write $first, the read after it $lists)',
    async ({ first, lists, ...seat }) => {
      const { id, name, note } = seat;
      const w = await page();
      await card(id);
      const hub = connection(w, id, [first, 'lost']);
      hub.lists = lists;
      const found = await change(id, 'name', 'Renamed');
      if (first === 'stored') {
        await waitFor(() => expect(screen.queryByTestId('subcard.labels')).toBeNull());
        await change(id, 'name', name);
      } else {
        await found.findByTestId('subcard.failed');
        fireEvent.change(found.getByTestId('subcard.name'), { target: { value: name } });
        fireEvent.click(found.getByTestId('subcard.save'));
      }
      await waitFor(() => expect(hub.puts).toBe(2));
      await settle();
      // the row still shows the record of before both writes, which has the name that was not stored
      expect(found.getByTestId('subcard.detail')).toHaveTextContent(new RegExp(`^${name}$`));
      expect(found.getByTestId('subcard.failed')).toHaveTextContent(`Not saved (name “${name}”): `);
      expect(await w.opened(id)).toMatchObject({ name: 'Renamed', note });
      // read again, the record holds the other name
      hub.lists = 'arrives';
      await again(w);
      const next = await card(id);
      await waitFor(() => expect(next.getByTestId('subcard.detail')).toHaveTextContent(/^Renamed$/));
      expect(next.getByTestId('subcard.failed')).toHaveTextContent(`Not saved (name “${name}”): `);
      await byAnother(w, seat, { name, note });
      await again(w);
      const last = await card(id);
      await waitFor(() => expect(last.getByTestId('subcard.detail')).toHaveTextContent(new RegExp(`^${name}$`)));
      await waitFor(() => expect(last.queryByTestId('subcard.failed')).toBeNull());
    },
  );

  it.each(LABELLED)('also when no row showed it as it failed ($provider)', async (seat) => {
    const { id, own, name } = seat;
    const w = await page(undefined, 'en', fullList(own));
    await card(id);
    let drop: () => void = () => undefined;
    const dropped = new Promise<void>((resolve) => (drop = resolve));
    const hub = connection(w, id, ['stored', 'lost'], (put) => (put === 2 ? dropped : Promise.resolve()));
    hub.lists = 'hangs';
    await change(id, 'name', 'Renamed');
    await waitFor(() => expect(screen.queryByTestId('subcard.labels')).toBeNull());
    const found = await change(id, 'name', name);
    await waitFor(() => expect(hub.puts).toBe(2));
    fireEvent.click(found.getByTestId('subcard.cancel'));
    const search = (value: string) =>
      fireEvent.change(screen.getByRole('searchbox', { name: 'Search subscriptions' }), { target: { value } });
    search('no such subscription');
    await waitFor(() => expect(screen.queryByTestId(`subcard.${id}`)).toBeNull());
    drop();
    await settle();
    search('');
    const next = await card(id);
    expect(next.getByTestId('subcard.detail')).toHaveTextContent(new RegExp(`^${name}$`));
    expect(await next.findByTestId('subcard.failed')).toHaveTextContent(`Not saved (name “${name}”): `);
    // the form opens with what the hub was last known to hold
    await act(id, 'edit');
    expect(next.getByTestId('subcard.name')).toHaveValue('Renamed');
  });

  it.each(LABELLED)('nor does one already under way, only one started after it ($provider)', async (seat) => {
    const w = await manageWorld();
    await fill(w);
    const item = (labels: Partial<Subscription>): Subscription => ({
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
      failure: null,
      mailbox: null,
      ...(!seat.own && { owned: { org: w.t.org, sameAs: null } }),
      ...labels,
    });
    let read: (next: Subscription) => void = () => undefined;
    function Row() {
      const [shown, setShown] = useState(item({ readAt: nextInOrder() }));
      read = setShown;
      return <SubscriptionCard item={shown} onChanged={() => undefined} />;
    }
    mount(w.t, [{ path: '/s', element: <Row /> }], '/s');
    connection(w, seat.id, ['lost']);
    const underWay = nextInOrder();
    const found = await change(seat.id, 'name', 'Written');
    await found.findByTestId('subcard.failed');
    flush(() => read(item({ name: 'Written', readAt: underWay })));
    expect(found.getByTestId('subcard.detail')).toHaveTextContent(/^Written$/);
    expect(found.getByTestId('subcard.failed')).toHaveTextContent('Not saved (name “Written”): ');
    // one that could not be opened says nothing either
    flush(() => read(item({ name: 'Written', status: 'unchecked', code: 'unavailable', readAt: nextInOrder() })));
    expect(found.getByTestId('subcard.failed')).toBeVisible();
    flush(() => read(item({ name: 'Written', readAt: nextInOrder() })));
    expect(found.queryByTestId('subcard.failed')).toBeNull();
  });

  it.each(
    LABELLED.flatMap((seat) => [
      { ...seat, held: 'name' as const, message: 'Not saved (note “written too”): ' },
      { ...seat, held: 'note' as const, message: 'Not saved (name “Written”): ' },
    ]),
  )('names only what the record does not hold ($provider, it holds the $held)', async ({ held, message, ...seat }) => {
    const { id, name, note } = seat;
    const w = await page();
    await card(id);
    // the save is lost, and another device stores one of the two texts
    const others = held === 'name' ? { name: 'Written', note } : { name, note: 'written too' };
    connection(w, id, ['lost'], () => byAnother(w, seat, others));
    const found = await act(id, 'edit');
    fireEvent.change(found.getByTestId('subcard.name'), { target: { value: 'Written' } });
    fireEvent.change(found.getByTestId('subcard.note'), { target: { value: 'written too' } });
    fireEvent.click(found.getByTestId('subcard.save'));
    await waitFor(() => expect(found.getByTestId('subcard.failed').textContent?.startsWith(message)).toBe(true));
  });

  it.each(LABELLED)('a name typed back while the save before still runs is written ($provider)', async (seat) => {
    const { id, name, note } = seat;
    const w = await page();
    await card(id);
    let answer: () => void = () => undefined;
    const answered = new Promise<void>((resolve) => (answer = resolve));
    const hub = connection(w, id, ['stored'], (put) => (put === 1 ? answered : Promise.resolve()));
    const found = await change(id, 'name', 'Renamed');
    await waitFor(() => expect(hub.puts).toBe(1));
    fireEvent.click(found.getByTestId('subcard.cancel'));
    await act(id, 'edit');
    fireEvent.change(found.getByTestId('subcard.name'), { target: { value: 'x' } });
    fireEvent.change(found.getByTestId('subcard.name'), { target: { value: name } });
    fireEvent.click(found.getByTestId('subcard.save'));
    answer();
    await waitFor(() => expect(screen.queryByTestId('subcard.labels')).toBeNull());
    expect(await w.opened(id)).toMatchObject({ name, note });
    expect(hub.puts).toBe(2);
  });

  it.each(LABELLED)('the refresh of the page by itself is such a later read ($provider)', async (seat) => {
    const { id, note } = seat;
    const w = await page();
    await card(id);
    const hub = connection(w, id, ['lost']);
    hub.lists = 'hangs';
    const found = await change(id, 'name', 'Written');
    await found.findByTestId('subcard.failed');
    await byAnother(w, seat, { name: 'Written', note });
    hub.lists = 'arrives';
    // the page becomes visible again (`useFreshReload`)
    fireEvent(document, new Event('visibilitychange'));
    await waitFor(() => expect(found.getByTestId('subcard.detail')).toHaveTextContent(/^Written$/));
    await waitFor(() => expect(found.queryByTestId('subcard.failed')).toBeNull());
  });

  it.each(LABELLED)('a save refused as nobody can name its address is not sent ($provider)', async ({ id, own }) => {
    // the hub holds an address that does not open here
    const w = await page((world) =>
      world.put(
        id,
        own ? body({ name: 'Old', email: null }) : programBody({ name: 'Old' }),
        own ? { own } : { program: true },
      ),
    );
    await card(id);
    const hub = connection(w, id, []);
    const found = await change(id, 'name', 'Written');
    const failed = await found.findByTestId('subcard.failed');
    expect(failed.getAttribute('data-code')).toMatch(/^address_/);
    expect(failed).toHaveTextContent('Not saved (name “Written”): ');
    await settle();
    // the one read is the write's own, of the address the hub holds (`readStoredAddress`): the page reads nothing again
    expect(hub).toMatchObject({ puts: 0, asked: 1 });
    expect(found.getByTestId('subcard.name')).toHaveValue('Written');
  });

  // an organization's subscription has no use to choose; every own one of a person has
  it.each(
    [
      { provider: 'claude', id: SEAT },
      { provider: 'openai', id: SECOND },
    ].flatMap((one) =>
      (['arrives', 'hangs'] as const).flatMap((lists) =>
        (['the organization unticked', 'only measured', 'only measured, opened again'] as const).map((choice) => ({
          ...one,
          lists,
          choice,
        })),
      ),
    ),
  )(
    'a release stored without an answer is withdrawn ($provider, $choice, the read after it $lists)',
    async ({ provider, id, lists, choice }) => {
      const program = provider === 'openai';
      const w = await page((world) =>
        world.put(id, (program ? programBody : body)({ name: 'Shared', email: 'shared@example.com' }), {
          own: true,
          program,
        }),
      );
      await card(id);
      const hub = connection(w, id, ['unanswered']);
      hub.lists = lists;
      const found = await act(id, 'use');
      fireEvent.click(found.getByTestId('subuse.shared'));
      fireEvent.click(found.getByTestId(`subuse.org.${w.t.org}`));
      const before = hub.asked;
      fireEvent.click(found.getByTestId('subuse.save'));
      expect(await found.findByTestId('subuse.failed')).toHaveAttribute('data-code', 'unavailable');
      expect(await w.opened(id)).toMatchObject({ use: { orgs: [w.t.org] } });
      await waitFor(() => expect(hub.asked).toBeGreaterThan(before));
      await settle();
      if (choice === 'the organization unticked') fireEvent.click(found.getByTestId(`subuse.org.${w.t.org}`));
      else {
        if (choice === 'only measured, opened again') {
          fireEvent.click(found.getByTestId('subcard.use.close'));
          await act(id, 'use');
        }
        fireEvent.click(found.getByTestId('subuse.measure'));
      }
      fireEvent.click(found.getByTestId('subuse.save'));
      await found.findByTestId('subuse.saved');
      expect((await w.opened(id)).use).toEqual({ pool: false, orgs: [] });
    },
  );

  // merge_blocker of the review of 571dcd20: a save that waited was compared at its turn with the record of its own card,
  // which was gone by then
  describe('and a save that waits is settled when it is sent', () => {
    /** The own further subscriptions, whose use can be chosen. */
    const USED = [
      { provider: 'claude', id: SEAT, login: body, program: false },
      { provider: 'openai', id: SECOND, login: programBody, program: true },
    ] as const;
    const gate = () => {
      let open: () => void = () => undefined;
      const passed = new Promise<void>((resolve) => (open = resolve));
      return { open, passed };
    };
    /** `connection` that answers the write number `held` only after `release`. */
    const slow = (w: ManageWorld, id: string, puts: Put[], held: number) => {
      const { open, passed } = gate();
      const hub = connection(w, id, puts, (put) => (put === held ? passed : Promise.resolve()));
      return { hub, release: open };
    };
    /** Starts a slow save of the name and closes its form: whatever is saved next waits. */
    const busy = async (w: ManageWorld, id: string, puts: Put[] = []) => {
      await card(id);
      const { hub, release } = slow(w, id, puts, 1);
      const found = await change(id, 'name', 'Renamed');
      await waitFor(() => expect(hub.puts).toBe(1));
      fireEvent.click(found.getByTestId('subcard.cancel'));
      return { hub, release };
    };

    /** 'Renamed' is stored and the list after it hangs; a note is slow; `value` is typed in a form that opened with
     *  'Renamed' and waits, while another card with a later record takes the place of the one it was sent from. */
    const replaced = async ({ id }: Seat, value: string, third: Put) => {
      const w = await page();
      await card(id);
      const { hub, release } = slow(w, id, ['stored', 'stored', third], 2);
      hub.lists = 'hangs';
      await change(id, 'name', 'Renamed');
      await waitFor(() => expect(screen.queryByTestId('subcard.labels')).toBeNull());
      const found = await change(id, 'note', 'slow note');
      await waitFor(() => expect(hub.puts).toBe(2));
      fireEvent.click(found.getByTestId('subcard.cancel'));
      await act(id, 'edit');
      expect(found.getByTestId('subcard.name')).toHaveValue('Renamed');
      fireEvent.change(found.getByTestId('subcard.name'), { target: { value } });
      fireEvent.click(found.getByTestId('subcard.save'));
      hub.lists = 'arrives';
      await again(w);
      const next = await card(id);
      await waitFor(() => expect(next.getByTestId('subcard.detail')).toHaveTextContent(/^Renamed$/));
      return { w, hub, release, next };
    };

    it.each(LABELLED)('a name typed back is written, though its card is replaced ($provider)', async (seat) => {
      const { id, name } = seat;
      const { w, hub, release, next } = await replaced(seat, name, 'stored');
      release();
      await waitFor(() => expect(hub.puts).toBe(3));
      await waitFor(() => expect(next.getByTestId('subcard.detail')).toHaveTextContent(new RegExp(`^${name}$`)));
      expect(await w.opened(id)).toMatchObject({ name, note: 'slow note' });
    });

    it.each(LABELLED)('the form then opens with what the newest card shows ($provider)', async (seat) => {
      const { w, hub, release, next } = await replaced(seat, 'Third', 'lost');
      hub.lists = 'hangs';
      release();
      expect(await next.findByTestId('subcard.failed')).toHaveTextContent('Not saved (name “Third”): ');
      await act(seat.id, 'edit');
      expect(next.getByTestId('subcard.name')).toHaveValue('Renamed');
      expect(await w.opened(seat.id)).toMatchObject({ name: 'Renamed' });
    });

    it.each(USED.flatMap((one) => (['stored', 'unanswered'] as const).map((first) => ({ ...one, first }))))(
      'the use starts from what the save before left ($provider, that one $first)',
      async ({ id, login, program, first }) => {
        const other = '0190f000-0000-7000-8000-00000000000a';
        const content = { name: 'Shared', email: 'shared@example.com', use: { pool: false, orgs: [other] } };
        const w = await page((world) => world.put(id, login(content), { own: true, program }));
        await card(id);
        const { hub, release } = slow(w, id, [first, 'unanswered'], 1);
        hub.lists = 'fails';
        const found = await act(id, 'use');
        const chosen = (org: string) => found.getByTestId(`subuse.org.${org}`);
        fireEvent.click(chosen(w.t.org));
        fireEvent.click(found.getByTestId('subuse.save'));
        await waitFor(() => expect(hub.puts).toBe(1));
        fireEvent.click(found.getByTestId('subcard.use.close'));
        await act(id, 'use');
        fireEvent.click(chosen(other));
        fireEvent.click(found.getByTestId('subuse.save'));
        release();
        await found.findByTestId('subuse.failed');
        expect(hub.puts).toBe(2);
        expect(await w.opened(id)).toMatchObject({ use: { orgs: [w.t.org] } });
        fireEvent.click(found.getByTestId('subcard.use.close'));
        await act(id, 'use');
        if (first === 'stored') expect(chosen(w.t.org)).toBeChecked();
        fireEvent.click(found.getByTestId('subuse.measure'));
        fireEvent.click(found.getByTestId('subuse.save'));
        await found.findByTestId('subuse.saved');
        expect((await w.opened(id)).use).toEqual({ pool: false, orgs: [] });
      },
    );

    it.each(USED)('a use is written, though its card is replaced ($provider)', async ({ id, login, program }) => {
      const content = { name: 'Shared', email: 'shared@example.com' };
      const w = await page((world) => world.put(id, login(content), { own: true, program }));
      const { hub, release } = await busy(w, id);
      const found = await act(id, 'use');
      fireEvent.click(found.getByTestId('subuse.shared'));
      fireEvent.click(found.getByTestId(`subuse.org.${w.t.org}`));
      fireEvent.click(found.getByTestId('subuse.save'));
      await again(w);
      await card(id);
      release();
      await waitFor(() => expect(hub.puts).toBe(2));
      await settle();
      expect(await w.opened(id)).toMatchObject({ name: 'Renamed', use: { orgs: [w.t.org] } });
    });

    it.each(BOXED)('a mailbox is removed, though its card is replaced (%s)', async (id) => {
      const w = await page((world) => boxed(world, id));
      const { hub, release } = await busy(w, id);
      fireEvent.click((await act(id, 'mailbox.open')).getByTestId('submailbox.remove'));
      await again(w);
      await card(id);
      release();
      await waitFor(() => expect(hub.puts).toBe(2));
      await settle();
      expect(await w.opened(id)).toMatchObject({ name: 'Renamed' });
      expect(await w.opened(id)).not.toHaveProperty('mailbox');
    });

    it.each(LABELLED)('a logout meanwhile stays, and the name is written ($provider)', async ({ id }) => {
      const w = await page();
      const { hub, release } = await busy(w, id);
      const found = await change(id, 'name', 'Third');
      fireEvent.click(found.getByTestId('subcard.cancel'));
      await act(id, 'logout');
      await waitFor(() => expect(hub.puts).toBe(2));
      release();
      await waitFor(() => expect(hub.puts).toBe(3));
      await settle();
      expect(await w.opened(id)).toMatchObject({ name: 'Third' });
      expect(await w.opened(id)).not.toHaveProperty('token');
    });

    it.each(LABELLED.flatMap((seat) => (['removed', 'moved'] as const).map((end) => ({ ...seat, end }))))(
      'one of a subscription $end meanwhile is refused ($provider)',
      async ({ id, own, end }) => {
        const w = await page();
        const saves = vi.spyOn(Writes.prototype, 'saveLabels');
        const { hub, release } = await busy(w, id);
        const found = await change(id, 'name', 'Third');
        fireEvent.click(found.getByTestId('subcard.cancel'));
        if (end === 'removed') {
          await act(id, 'remove');
          fireEvent.click(found.getByTestId('subcard.remove.yes'));
          await waitFor(() => expect(w.hub.rows.has(id)).toBe(false));
        } else {
          // the other owner holds it now, sealed under the other key
          const content = { name: 'Moved', email: 'moved@example.com' };
          await w.put(id, own ? body(content) : programBody(content), own ? {} : { own: true, program: true });
        }
        release();
        await expect(saves.mock.results[1]!.value).rejects.toBeInstanceOf(Error);
        await settle();
        expect(hub.puts).toBe(1);
        if (end === 'removed') expect(w.hub.rows.has(id)).toBe(false);
        else expect(await w.opened(id)).toMatchObject({ name: 'Moved' });
      },
    );

    it.each(LABELLED.flatMap((seat) => (['logout', 'save'] as const).map((what) => ({ ...seat, what }))))(
      'one with nothing to write leaves the message of the $what that failed ($provider)',
      async ({ id, what }) => {
        const w = await page();
        await card(id);
        const hub = connection(w, id, ['lost']);
        const found = what === 'logout' ? await act(id, 'logout') : await change(id, 'name', 'Written');
        await found.findByTestId('subcard.failed');
        if (what === 'save') fireEvent.click(found.getByTestId('subcard.cancel'));
        await act(id, 'edit');
        fireEvent.click(found.getByTestId('subcard.save'));
        await waitFor(() => expect(screen.queryByTestId('subcard.labels')).toBeNull());
        await settle();
        expect(found.getByTestId('subcard.failed')).toHaveTextContent(
          what === 'logout' ? /^The logout failed: / : /^Not saved \(name “Written”\): /,
        );
        expect(hub.puts).toBe(1);
      },
    );
  });

  // merge_blocker of the review of 46b994be: a field typed back to what the form opened with was compared with the newer
  // record of somebody else
  it.each(LABELLED.flatMap((seat) => (['arrives', 'fails'] as const).map((lists) => ({ ...seat, lists }))))(
    'a name typed back is no change, so the one somebody else stored meanwhile stays ($provider, the read $lists)',
    async ({ lists, ...seat }) => {
      const { id, name, note } = seat;
      const w = await page();
      await card(id);
      const hub = connection(w, id, []);
      const found = await act(id, 'edit');
      fireEvent.change(found.getByTestId('subcard.name'), { target: { value: `${name}x` } });
      fireEvent.change(found.getByTestId('subcard.name'), { target: { value: name } });
      await byAnother(w, seat, { name: 'New', note });
      hub.lists = lists;
      const before = hub.asked;
      fireEvent(document, new Event('visibilitychange'));
      await waitFor(() => expect(hub.asked).toBeGreaterThan(before));
      if (lists === 'arrives')
        await waitFor(() => expect(found.getByTestId('subcard.detail')).toHaveTextContent(/^New$/));
      else await settle();
      expect(found.getByTestId('subcard.name')).toHaveValue(name);
      fireEvent.change(found.getByTestId('subcard.note'), { target: { value: 'mine' } });
      fireEvent.click(found.getByTestId('subcard.save'));
      await waitFor(() => expect(screen.queryByTestId('subcard.labels')).toBeNull());
      expect(await w.opened(id)).toMatchObject({ name: 'New', note: 'mine' });
    },
  );

  it.each(LABELLED)('a name typed and emptied again does not lock "Save" ($provider)', async (seat) => {
    const { id, own } = seat;
    const content = { email: 'seat@example.com' };
    const w = await page((world) =>
      world.put(id, own ? body(content) : programBody(content), own ? { own } : { program: true }),
    );
    const found = await act(id, 'edit');
    fireEvent.change(found.getByTestId('subcard.name'), { target: { value: 'x' } });
    fireEvent.change(found.getByTestId('subcard.name'), { target: { value: '' } });
    fireEvent.change(found.getByTestId('subcard.note'), { target: { value: 'mine' } });
    await byAnother(w, seat, { name: 'New', note: 'theirs' });
    fireEvent(document, new Event('visibilitychange'));
    await waitFor(() => expect(found.getByTestId('subcard.detail')).toHaveTextContent(/^New$/));
    expect(found.getByTestId('subcard.save')).toBeEnabled();
    fireEvent.click(found.getByTestId('subcard.save'));
    await waitFor(() => expect(screen.queryByTestId('subcard.labels')).toBeNull());
    expect(await w.opened(id)).toMatchObject({ name: 'New', note: 'mine' });
  });
});

// The rule: a field the person did not touch is never written; one that differs from what its form opened with is; one
// typed back to that is written only when an own save may have changed it since. "Save" is locked when it would write an
// empty name. The expected column follows from these sentences alone: neither what somebody else stored nor what became of
// a later read has a part in it. The own saves come from a second card of the same subscription, as a save that is stored
// closes the form it was sent from.
describe('what a save of name and note writes', () => {
  /** What an own save of the field does before the form opens and while it is open, and whether it may have changed the
   *  field since the form opened. `queued`: it waits for a save of the other field. */
  const OWN_SAVES = [
    { own: 'none', before: [], since: [], moved: false },
    { own: 'stored before the opening', before: ['sent', 'stored'], since: [], moved: false },
    { own: 'running at the opening', before: ['sent'], since: [], moved: true },
    { own: 'running at the opening, stored since', before: ['sent'], since: ['stored'], moved: true },
    { own: 'running at the opening, refused since', before: ['sent'], since: ['refused'], moved: false },
    { own: 'waiting at the opening', before: ['queued'], since: [], moved: true },
    { own: 'unanswered at the opening', before: ['sent', 'unanswered'], since: [], moved: true },
    // stored, as a record read after it says before the form opens: nothing is in doubt any more
    { own: 'unanswered, proved before the opening', before: ['sent', 'unanswered', 'read'], since: [], moved: false },
    { own: 'sent and stored since', before: [], since: ['sent', 'stored'], moved: true },
    { own: 'sent and unanswered since', before: [], since: ['sent', 'unanswered'], moved: true },
    { own: 'sent and refused since', before: [], since: ['sent', 'refused'], moved: false },
  ] as const;
  const ROWS = LABELLED.flatMap(({ provider, own: mine }) =>
    [
      { field: 'name' as const, held: 'Old' },
      { field: 'name' as const, held: '' },
      { field: 'note' as const, held: 'Old' },
    ].flatMap((one) =>
      (['untouched', 'changed', 'typed back'] as const).flatMap((touched) =>
        OWN_SAVES.flatMap((save) =>
          (['unchanged', 'changed'] as const).flatMap((elsewhere) =>
            (['arrived', 'failed', 'still running'] as const).map((read) => {
              const known = save.before.some((step) => step === 'stored' || step === 'read');
              const opens = known ? 'Own' : one.held;
              const value = touched === 'changed' ? 'Typed' : opens;
              const written = touched === 'changed' || (touched === 'typed back' && save.moved);
              const locked = written && one.field === 'name' && value === '';
              return { provider, mine, ...one, touched, ...save, elsewhere, read, opens, value, written, locked };
            }),
          ),
        ),
      ),
    ),
  );

  let w: ManageWorld;
  let rows = 0;
  const written: Partial<Labels>[] = [];
  const sends: { readonly resolve: () => void; readonly reject: (error: HubError) => void }[] = [];
  const ticks = () =>
    flush(async () => {
      for (let tick = 0; tick < 20; tick += 1) await Promise.resolve();
    });
  beforeAll(async () => {
    w = await manageWorld();
  });
  beforeEach(() => {
    written.length = 0;
    // every save goes its way, its request alone ends when the test says so
    const { saveLabels } = Writes.prototype;
    vi.spyOn(Writes.prototype, 'saveLabels').mockImplementation(function (this: Writes, context, labels) {
      written.push(labels);
      const send = () => new Promise<void>((resolve, reject) => sends.push({ resolve, reject }));
      return saveLabels.call(this, context, labels, send);
    });
  });
  afterEach(async () => {
    while (sends.length > 0) {
      for (const { resolve } of sends.splice(0)) resolve();
      await ticks();
    }
  });

  it('has a row for every combination', () => {
    expect(ROWS).toHaveLength(2 * 3 * 3 * OWN_SAVES.length * 2 * 3);
  });

  it.each(ROWS)(
    '$provider, $field "$held" $touched, own save $own, elsewhere $elsewhere, later read $read: written $written',
    async (row) => {
      const { provider, mine, field, held, touched, before, since, elsewhere, read } = row;
      const beside = field === 'name' ? 'note' : 'name';
      rows += 1;
      const id = `0190f000-0000-7000-8000-${(0xabc0000 + rows).toString(16).padStart(12, '0')}`;
      const item = (labels: Partial<Subscription>): Subscription => ({
        id,
        provider,
        primary: false,
        status: 'logged_in',
        code: null,
        name: null,
        note: null,
        email: 'seat@example.com',
        use: null,
        reading: null,
        failure: null,
        mailbox: null,
        ...(!mine && { owned: { org: w.t.org, sameAs: null } }),
        readAt: nextInOrder(),
        ...labels,
      });
      let show: (next: Subscription) => void = () => undefined;
      function Rows() {
        const [shown, setShown] = useState(() => item({ [field]: held === '' ? null : held }));
        show = setShown;
        return [0, 1].map((key) => <SubscriptionCard key={key} item={shown} onChanged={() => undefined} />);
      }
      mount(w.t, [{ path: '/s', element: <Rows /> }], '/s');
      const [form, other] = (await screen.findAllByTestId(`subcard.${id}`)).map((found) => within(found));
      const open = (one: typeof form) => {
        fireEvent.click(one!.getByTestId('subcard.actions.more'));
        fireEvent.click(one!.getByTestId('subcard.edit'));
      };
      const type = (one: typeof form, label: 'name' | 'note', value: string) =>
        fireEvent.change(one!.getByTestId(`subcard.${label}`), { target: { value } });
      const send = async (label: 'name' | 'note') => {
        open(other);
        type(other, label, 'Own');
        fireEvent.click(other!.getByTestId('subcard.save'));
        await ticks();
        fireEvent.click(other!.getByTestId('subcard.cancel'));
      };
      const does = async (step: string) => {
        if (step === 'queued') await send(beside);
        if (step === 'queued' || step === 'sent') return send(field);
        if (step === 'read') return flush(() => show(item({ [field]: 'Own' })));
        const last = sends.at(-1)!;
        if (step === 'stored') last.resolve();
        else last.reject(step === 'refused' ? new HubError('forbidden', 403) : new HubError('unavailable', 0));
        return ticks();
      };

      for (const step of before) await does(step);
      open(form);
      expect(form!.getByTestId(`subcard.${field}`)).toHaveValue(row.opens);
      type(form, beside, 'Beside');
      if (touched !== 'untouched') type(form, field, 'Typed');
      if (touched === 'typed back') type(form, field, row.opens);
      for (const step of since) await does(step);
      const stored = [...before, ...since].some((step) => step === 'stored' || step === 'read') ? 'Own' : held;
      const now = elsewhere === 'changed' ? 'Elsewhere' : stored;
      if (read === 'arrived') flush(() => show(item({ [field]: now === '' ? null : now })));
      if (read === 'failed') flush(() => show(item({ status: 'unchecked', code: 'unavailable', email: null })));

      const save = form!.getByTestId('subcard.save');
      if (row.locked) return expect(save).toBeDisabled();
      expect(save).toBeEnabled();
      fireEvent.click(save);
      expect(written.at(-1)).toEqual({ [beside]: 'Beside', ...(row.written && { [field]: row.value }) });
    },
  );
});

describe('a logout or a removal that never ends', () => {
  it.each(
    LABELLED.flatMap(({ provider, id }) =>
      (['logout', 'remove'] as const).flatMap((what) =>
        [true, false].map((reaches) => ({ provider, id, what, reaches })),
      ),
    ),
  )('is given up after its time ($provider, $what, reached the hub: $reaches)', async ({ id, what, reaches }) => {
    const w = await page();
    await card(id);
    const time = bounds();
    const lost = silent(w, what === 'logout' ? 'PUT' : 'DELETE', id, reaches);
    const start = async () => {
      const found = await act(id, what);
      if (what === 'remove') fireEvent.click(found.getByTestId('subcard.remove.yes'));
      return found;
    };
    const found = await start();
    await waitFor(() => expect(lost.sent).toBe(true));
    const lists = () => lost.calls.filter((call) => /^GET .*\/subscriptions(\?|$)/.test(call)).length;
    const before = lists();
    time.end();
    expect(lost.signal?.aborted).toBe(true);
    await waitFor(() => expect(lists()).toBeGreaterThan(before));
    if (what === 'remove' && reaches) {
      // the list that is read again no longer holds it
      await waitFor(() => expect(screen.queryByTestId(`subcard.${id}`)).toBeNull());
      return;
    }
    if (reaches) {
      // the record that is read again holds no login: it was logged out, and the token is still to be revoked
      const provider = id === SEAT ? 'claude.ai/settings' : 'https://chatgpt.com/';
      expect(await found.findByTestId('subcard.revoke')).toHaveTextContent(provider);
      expect(screen.getByTestId(`subcard.${id}`)).toHaveAttribute('data-status', 'not_logged_in');
      await settle();
      expect(found.queryByTestId('subcard.failed')).toBeNull();
      expect(await w.opened(id)).not.toHaveProperty('token');
      return;
    }
    const failed = await found.findByTestId('subcard.failed');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(failed).toHaveTextContent(what === 'logout' ? /^The logout failed: / : /^The removal failed: /);
    // nothing was done: the next one does it
    if (what === 'remove') fireEvent.click(found.getByTestId('subcard.remove.yes'));
    else await start();
    if (what === 'remove') await waitFor(() => expect(w.hub.rows.has(id)).toBe(false));
    else await waitFor(async () => expect(await w.opened(id)).not.toHaveProperty('token'));
    await waitFor(() => expect(time.running.size).toBe(0));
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
      failure: null,
      mailbox: null,
      ...(!seat.own && { owned: { org: w.t.org, sameAs: null } }),
    };
    mount(w.t, [{ path: '/s', element: <SubscriptionCard item={item} onChanged={() => undefined} /> }], '/s');
    const other = (await actor('another one')).identity;
    return { w, unlock: () => flush(() => setIdentity(w.t.store, other)) };
  };

  it.each(LABELLED)('sends no write that still waited ($provider)', async (seat) => {
    const { w, unlock } = await fixed(seat);
    const read = await holdRead(w, seat.id);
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
    // the name is written, the note after it is not
    const found = await change(seat.id, 'name', 'Typed');
    await waitFor(() => expect(screen.queryByTestId('subcard.labels')).toBeNull());
    w.hub.failPut = [new HubError('forbidden', 403)];
    await act(seat.id, 'edit');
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

describe('the writes themselves when the keys change', () => {
  /** What each shown part got as the writes of the subscription, by its name. */
  const got = new Map<string, Writes>();
  function Shown({ name }: { readonly name: string }) {
    const { writes, failures } = useWrites(SEAT, undefined);
    got.set(name, writes);
    return <p data-testid={name}>{failures.map(({ code }) => code).join()}</p>;
  }
  /** The parts `names` on a page; `show` shows others. */
  const parts = async (...names: readonly string[]) => {
    const { t } = await manageWorld();
    let show: (next: readonly string[]) => void = () => undefined;
    function Parts() {
      const [shown, setShown] = useState(names);
      show = setShown;
      return shown.map((name) => <Shown key={name} name={name} />);
    }
    got.clear();
    const other = (await actor('another one')).identity;
    return {
      t,
      open: () => mount(t, [{ path: '/s', element: <Parts /> }], '/s'),
      show: (...next: readonly string[]) => show(next),
      unlock: () => setIdentity(t.store, other),
    };
  };
  /** A request whose answer is there right before the keys change; `begun` once it was sent. */
  const answeredBefore = <T,>(unlock: () => void, answer: T) => {
    let give: () => void = () => undefined;
    const request = new Promise<T>((resolve) => (give = () => resolve(answer)));
    void request.then(unlock);
    const send = vi.fn(() => request);
    return { send, begun: () => waitFor(() => expect(send).toHaveBeenCalledOnce()), give: () => give() };
  };
  const held = { name: 'Held', note: '' };
  const item: Subscription = {
    id: SEAT,
    provider: 'claude',
    primary: false,
    status: 'logged_in',
    code: null,
    name: held.name,
    note: null,
    email: 'seat@example.com',
    use: { pool: false, orgs: [] },
    reading: null,
    failure: null,
    mailbox: null,
  };

  it('keep no label whose answer came right before', async () => {
    const s = await parts('card');
    s.open();
    const writes = got.get('card')!;
    const { send, begun, give } = answeredBefore(s.unlock, undefined);
    const saved = writes.saveLabels(s.t.context, { name: 'Typed' }, send);
    await begun();
    await flush(async () => {
      give();
      await saved;
    });
    expect(got.get('card')).not.toBe(writes);
    expect(writes.startLabels(item).values).toEqual(held);
    expect(writes.settled()).toBe(true);
  });

  it('keep no use whose answer came right before', async () => {
    const s = await parts('card');
    s.open();
    const writes = got.get('card')!;
    const stored = { pool: true, orgs: [A] };
    const { send, begun, give } = answeredBefore(s.unlock, stored);
    const saved = writes.chooseUse(s.t.context, { pool: true, orgs: [] }, send);
    await begun();
    await flush(async () => {
      give();
      // the form that sent it still gets its result
      expect(await saved).toEqual(stored);
    });
    expect(got.get('card')).not.toBe(writes);
    expect(writes.useNow({ pool: false, orgs: [] }, 0).use).toEqual({ pool: false, orgs: [] });
  });

  it('are the same for every card shown since, also for one that was drawn before they ended', async () => {
    const s = await parts('before');
    const first = s.t.store.getState().me.identity;
    // told of the change before the writes are, as it listens since before the first of them
    const stop = s.t.store.subscribe(() => {
      if (s.t.store.getState().me.identity === first) return;
      stop();
      flushSync(() => s.show('before', 'early'));
    });
    s.open();
    const ended = got.get('before');
    flush(s.unlock);
    const early = got.get('early')!;
    expect(early).not.toBe(ended);
    flush(() => s.show('before', 'early', 'late'));
    expect(got.get('late')).toBe(early);
    flush(() => early.failed('logout', new HubError('forbidden', 403)));
    for (const name of ['before', 'early', 'late']) expect(screen.getByTestId(name)).toHaveTextContent(/^forbidden$/);
  });

  it('tell a failure that is no error as one without an answer, at the time it is told', async () => {
    const s = await parts('card');
    s.open();
    const writes = got.get('card')!;
    const before = nextInOrder();
    const failure = await writes.atOnce(s.t.context, () => Promise.reject('gone')).catch((error: unknown) => error);
    expect(failure).toBe('gone');
    flush(() => writes.failed('logout', failure));
    expect(screen.getByTestId('card')).toHaveTextContent(/^unavailable$/);
    expect(writes.outcome().failures).toEqual([{ code: 'unavailable', what: 'logout', at: expect.any(Number) }]);
    expect(writes.outcome().failures[0]!.at).toBeGreaterThan(before);
  });
});

describe('the focus after a save that failed', () => {
  it('waits for the form to be open again, also when it is drawn before that', () => {
    let form: { readonly lock: (locked: boolean) => void; readonly draw: () => void; readonly hold: () => () => void };
    function Form() {
      const [locked, lock] = useState(false);
      const [drawn, setDrawn] = useState(0);
      form = { lock, draw: () => setDrawn(drawn + 1), hold: useFocusReturn() };
      return <input disabled={locked} data-drawn={drawn} data-testid="field" />;
    }
    render(<Form />);
    const field = screen.getByTestId('field');
    flush(() => field.focus());
    const giveBack = form!.hold();
    flush(() => form.lock(true));
    loseFocus();
    flush(() => {
      giveBack();
      form.draw();
    });
    expect(field).toHaveAttribute('data-drawn', '1');
    expect(document.body).toHaveFocus();
    flush(() => form.lock(false));
    expect(field).toHaveFocus();
  });

  it.each(LABELLED)('is back in the field it was sent from ($provider)', async ({ id }) => {
    const w = await page();
    const read = await holdRead(w, id);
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
    const read = await holdRead(w, id);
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
    ...BOXED.map((id) => ({ form: 'mailbox.open', button: 'submailbox.remove', failed: 'submailbox.failed', id })),
    { form: 'use', button: 'subuse.save', failed: 'subuse.failed', id: SEAT },
    { form: 'use', button: 'subuse.save', failed: 'subuse.failed', id: SECOND },
  ])('is back on $button ($id)', async ({ form, button, failed, id }) => {
    const w = await page();
    await boxed(w, id);
    cleanup();
    mount(w.t, [{ path: '/subscriptions/manage', element: <SubscriptionManager /> }], '/subscriptions/manage');
    const read = await holdRead(w, id);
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

// two lists of one owner could stand at different records, and what a save left is forgotten with the last card while the
// newer one proves it: the pages show no such two
describe('the pages that show subscriptions', () => {
  it('have at most one list of each owner, also after going from one to the next', async () => {
    const w = await manageWorld();
    await fill(w);
    manageDevices(w);
    setPhase(w.t.store, 'unlocked');
    const held = watch();
    const { router } = mount(w.t, routes as never, MANAGE);
    const both = [OWN, w.t.org];
    for (const [path, owners] of [
      [MANAGE, both],
      [ALL, [OWN]],
      [`${ALL}?org=${w.t.org}`, [w.t.org]],
      ['/subscriptions/orgs', [w.t.org]],
      [MANAGE, both],
    ] as const) {
      await flush(() => router.navigate(path));
      await waitFor(() => expect(held.owners(), path).toEqual(owners));
      await settle();
      expect(held.owners(), path).toEqual(owners);
    }
  });
});

describe('what is kept of a subscription once its card is gone', () => {
  it('is nothing after the page was left', async () => {
    const w = await page();
    const held = watch();
    // shown again by a new read
    await w.leave();
    await w.back();
    for (const { id } of LABELLED) await card(id);
    expect(opened(held.all())).toEqual([]);
    expect(held.kept()).toBeGreaterThan(1);
    await w.leave();
    expect(held.kept()).toBe(0);
    expect(opened(held.all())).toEqual([]);
    expect(held.texts()).not.toMatch(/example\.com|the review seat|for reviews/);
  });

  it.each(LABELLED)('is no label that a read has made obsolete ($provider)', async ({ id }) => {
    const w = await page();
    const held = watch();
    await w.leave();
    await w.back();
    await change(id, 'name', 'Written');
    await waitFor(() => expect(screen.queryByTestId('subcard.labels')).toBeNull());
    await waitFor(async () => expect((await card(id)).getByTestId('subcard.detail')).toHaveTextContent(/^Written$/));
    expect(opened(held.all())).toEqual([]);
    expect(held.texts()).not.toContain('Written');
  });

  it.each(LABELLED)('is a write that runs and its failure, until the keys change ($provider)', async ({ id }) => {
    const w = await page();
    const held = watch();
    await w.leave();
    await w.back();
    const read = await holdRead(w, id);
    w.hub.failPut = [new HubError('forbidden', 403)];
    await change(id, 'name', 'Earlier');
    await read.begun();
    await w.leave();
    expect(held.kept()).toBe(1);
    read.release();
    await waitFor(() => expect(held.texts()).toContain('forbidden'));
    expect(held.kept()).toBe(1);
    expect(opened(held.all())).toEqual([]);
    expect(held.texts()).not.toMatch(/example\.com|the review seat|for reviews/);
    await w.back();
    const failed = await (await card(id)).findByTestId('subcard.failed');
    expect(failed).toHaveTextContent('Not saved (name “Earlier”): ');
    await w.leave();
    expect(held.kept()).toBe(1);
    const other = (await actor('another one')).identity;
    // with no card there
    setIdentity(w.t.store, other);
    expect(held.kept()).toBe(0);
    expect(held.texts()).not.toContain('Earlier');
  });

  it.each(
    BOXED.flatMap((id) => [
      { id, end: 'sign-out' },
      { id, end: 'other keys' },
    ]),
  )('is no mailbox save that hangs nor one that waits after $end ($id)', async ({ id, end }) => {
    const w = await page((world) => boxed(world, id));
    const turns = vi.spyOn(Writes.prototype, 'saveMailbox');
    const found = await act(id, 'mailbox.open');
    const lost = silent(w, 'PUT', id);
    for (const [field, value] of [
      ['host', 'imap.example.org'],
      ['user', 'other'],
      ['password', 'not-real-either'],
      ['email', 'other@example.org'],
    ] as const)
      fireEvent.change(found.getByTestId(`submailbox.fields.${field}`), { target: { value } });
    fireEvent.click(found.getByTestId('submailbox.save'));
    await waitFor(() => expect(lost.sent).toBe(true));
    fireEvent.click(found.getByTestId('submailbox.close'));
    await act(id, 'mailbox.open');
    fireEvent.click(found.getByTestId('submailbox.remove'));
    await w.leave();
    const other = (await actor('another one')).identity;
    const over: unknown[] = [];
    for (const { value } of turns.mock.results)
      (value as Promise<unknown>).catch((error: unknown) => over.push((error as HubError).code));
    await settle();
    expect(over).toEqual([]);
    const calls = lost.calls.length;
    if (end === 'sign-out') w.t.store.reset();
    else setIdentity(w.t.store, other);
    expect(lost.signal?.aborted).toBe(true);
    // both are over without waiting for the time of a write, and nothing more is sent
    await settle();
    expect(over).toEqual(['unavailable', 'unavailable']);
    expect(lost.calls).toHaveLength(calls);
  });

  it.each(LABELLED)('is no name that was stored, beside the failure of a later note ($provider)', async ({ id }) => {
    const w = await page();
    const held = watch();
    await w.leave();
    await w.back();
    // the note is sent once the page was left, and refused
    const request = w.t.client.request.bind(w.t.client);
    let release: () => void = () => undefined;
    const left = new Promise<void>((resolve) => (release = resolve));
    let puts = 0;
    w.t.client.request = async (method: string, target: string, options?: RequestOptions) => {
      if (method === 'PUT' && ++puts === 2) {
        await left;
        throw new HubError('forbidden', 403);
      }
      return request(method, target, options);
    };
    await change(id, 'name', 'Stored name');
    await waitFor(() => expect(screen.queryByTestId('subcard.labels')).toBeNull());
    await change(id, 'note', 'typed note');
    await waitFor(() => expect(puts).toBe(2));
    await w.leave();
    release();
    await waitFor(() => expect(held.texts()).toContain('forbidden'));
    expect(held.texts()).toContain('typed note');
    expect(held.texts()).not.toContain('Stored name');
    expect(await w.opened(id)).toMatchObject({ name: 'Stored name' });
  });

  it.each(LABELLED)('is no longer a write that is done ($provider)', async ({ id }) => {
    const w = await page();
    const held = watch();
    await w.leave();
    await w.back();
    const read = await holdRead(w, id);
    await change(id, 'name', 'Written');
    await read.begun();
    await w.leave();
    expect(held.kept()).toBe(1);
    read.release();
    await waitFor(() => expect(held.kept()).toBe(0));
    expect(await w.opened(id)).toMatchObject({ name: 'Written' });
    await w.back();
    await waitFor(async () => expect((await card(id)).getByTestId('subcard.detail')).toHaveTextContent(/^Written$/));
  });
});

// an organization's subscription has no use to choose; every own one of a person has
describe('the form "Use"', () => {
  const FURTHER = [
    { provider: 'claude', id: SEAT, login: body },
    { provider: 'openai', id: SECOND, login: programBody },
  ] as const;
  const store = (w: ManageWorld, one: (typeof FURTHER)[number], orgs: string[] = []) => {
    const content = {
      name: 'Shared',
      email: 'shared@example.com',
      ...(orgs.length > 0 && { use: { pool: false, orgs } }),
    };
    return w.put(one.id, one.login(content), { own: true, program: one.provider === 'openai' });
  };

  it('is there for every own subscription of both providers and for none of an organization', async () => {
    await page((w) => store(w, FURTHER[1]));
    for (const id of [SEAT, SECOND, A, P2, MINE]) {
      const found = await card(id);
      fireEvent.click(found.getByTestId('subcard.actions.more'));
      expect(found.queryByTestId('subcard.use') !== null, id).toBe(id !== A && id !== P2);
    }
  });

  it.each(FURTHER)('is locked while it is saved and keeps the choice when that fails ($provider)', async (one) => {
    const { id: subscription } = one;
    const w = await page((world) => store(world, one));
    const read = await holdRead(w, subscription);
    w.hub.failPut = [new HubError('forbidden', 403)];
    const found = await act(subscription, 'use');
    fireEvent.click(found.getByTestId('subuse.shared'));
    fireEvent.click(found.getByTestId(`subuse.org.${w.t.org}`));
    const controls = ['subuse.measure', 'subuse.shared', `subuse.org.${w.t.org}`, 'subuse.save'];
    for (const id of controls) expect(found.getByTestId(id), id).toBeEnabled();
    fireEvent.click(found.getByTestId('subuse.save'));
    await read.begun();
    for (const id of controls) expect(found.getByTestId(id), id).toBeDisabled();
    expect(found.getByTestId('subcard.use.close')).toBeEnabled();
    read.release();
    expect(await found.findByTestId('subuse.failed')).toHaveAttribute('data-code', 'forbidden');
    for (const id of controls) expect(found.getByTestId(id), id).toBeEnabled();
    expect(found.getByTestId('subuse.shared')).toBeChecked();
    expect(found.getByTestId(`subuse.org.${w.t.org}`)).toBeChecked();
    fireEvent.click(found.getByTestId('subuse.save'));
    await found.findByTestId('subuse.saved');
    expect(await w.opened(subscription)).toMatchObject({ use: { pool: false, orgs: [w.t.org] } });
  });

  it.each(FURTHER)(
    'opens with the use of a record that does not say when it was read, then with what was saved since ($provider)',
    async (one) => {
      const w = await manageWorld();
      const orgs = [w.t.org];
      await store(w, one, orgs);
      const item: Subscription = {
        id: one.id,
        provider: one.provider,
        primary: false,
        status: 'logged_in',
        code: null,
        name: 'Shared',
        note: null,
        email: 'shared@example.com',
        use: { pool: false, orgs },
        reading: null,
        failure: null,
        mailbox: null,
      };
      mount(w.t, [{ path: '/s', element: <SubscriptionCard item={item} onChanged={() => undefined} /> }], '/s');
      const found = await act(one.id, 'use');
      expect(found.getByTestId('subuse.shared')).toBeChecked();
      expect(found.getByTestId(`subuse.org.${w.t.org}`)).toBeChecked();
      fireEvent.click(found.getByTestId('subuse.measure'));
      fireEvent.click(found.getByTestId('subuse.save'));
      await found.findByTestId('subuse.saved');
      expect(await w.opened(one.id)).toMatchObject({ use: { pool: false, orgs: [] } });
      fireEvent.click(found.getByTestId('subcard.use.close'));
      // the card still shows the record of before
      await act(one.id, 'use');
      expect(found.getByTestId('subuse.measure')).toBeChecked();
      expect(found.queryByTestId('subuse.doubt')).toBeNull();
    },
  );

  it.each(FURTHER)('opens with the own sessions chosen for the one that serves them ($provider)', async (one) => {
    const w = await manageWorld();
    const item: Subscription = {
      id: one.id,
      provider: one.provider,
      primary: true,
      status: 'logged_in',
      code: null,
      name: null,
      note: null,
      email: 'own@example.com',
      use: null,
      reading: null,
      failure: null,
      mailbox: null,
      readAt: nextInOrder(),
    };
    mount(w.t, [{ path: '/s', element: <SubscriptionCard item={item} onChanged={() => undefined} /> }], '/s');
    const found = await act(one.id, 'use');
    expect(found.getByTestId('subuse.own')).toBeVisible();
    expect(found.getByTestId('subuse.measure')).not.toBeChecked();
    expect(found.getByTestId('subuse.shared')).toBeChecked();
    expect(found.getByTestId('subuse.own-sessions')).toBeChecked();
    expect(found.getByTestId('subuse.save')).toBeDisabled();
    // signed out below the open form: nobody's own sessions are left to name, and the form does not turn to "Only
    // measure" by itself
    flush(() => w.t.store.update('me', (me) => ({ ...me, userId: null })));
    expect(found.queryByTestId('subuse.own-sessions')).toBeNull();
    expect(found.getByTestId('subuse.measure')).not.toBeChecked();
    expect(found.getByTestId('subuse.shared')).toBeChecked();
  });

  const TOO_MANY = {
    en: 'At most 50 places can use a subscription: organizations, and your own sessions count as one. The ones another device added meanwhile are counted. Nothing was saved. Close the use, open it again and choose fewer.',
    de: 'Höchstens 50 Orte können ein Abo nutzen: Organisationen, und deine eigenen Sessions zählen als einer. Mitgezählt sind die, die ein anderes Gerät inzwischen hinzugefügt hat. Es wurde nichts gespeichert. Schliesse die Verwendung, öffne sie erneut und wähle weniger aus.',
  } as const;
  const some = (count: number) =>
    Array.from({ length: count }, (_, n) => `0190f000-0000-7000-8000-${(n + 1).toString(16).padStart(12, '0')}`);

  it.each(
    FURTHER.flatMap((one) => [
      { ...one, locale: 'en' as const, closed: false },
      { ...one, locale: 'de' as const, closed: false },
      { ...one, locale: 'en' as const, closed: true },
      { ...one, locale: 'de' as const, closed: true },
    ]),
  )('says that another device filled it up ($provider, $locale, closed: $closed)', async (row) => {
    const { id, locale, closed } = row;
    const w = await page((world) => store(world, row, some(MAX_ORGS - 1)), locale);
    const read = await holdRead(w, id);
    const found = await act(id, 'use');
    fireEvent.click(found.getByTestId(`subuse.org.${w.t.org}`));
    // the last place goes to another organization on the other device
    await store(w, row, some(MAX_ORGS));
    const lists = vi.spyOn(w.t.client, 'request');
    fireEvent.click(found.getByTestId('subuse.save'));
    await read.begun();
    if (closed) fireEvent.click(found.getByTestId('subcard.use.close'));
    read.release();
    const failed = await found.findByTestId(closed ? 'subcard.failed' : 'subuse.failed');
    expect(failed).toHaveAttribute('data-code', 'invalid_argument');
    expect(failed).toHaveTextContent(TOO_MANY[locale]);
    expect(putsOf(w, id)).toHaveLength(0);
    expect(await w.opened(id)).toMatchObject({ use: { orgs: some(MAX_ORGS) } });
    // the list is read again, so the form opens with the current use
    await waitFor(() =>
      expect(lists.mock.calls.some(([, target]) => target.startsWith('/v1/me/subscriptions'))).toBe(true),
    );
  });
});
