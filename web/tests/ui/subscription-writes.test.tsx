// U-WEB-ui-subscriptions: the writes of one subscription (`ui/subscriptions/writes.ts`), for both providers wherever the
// form exists. A write that never ends is given up after its time and holds no later one back, also when the hub stored
// it all the same, and so is a logout or a removal; none is sent once the browser is unlocked with other keys, which see
// neither the failures nor the labels of the ones before; and the focus is back where it was after a save that failed.
// Nothing opened is kept once the cards are gone. The form "Use" is locked while it is saved and says when there are too
// many organizations.
import { act as flush, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { MAX_ORGS, type Subscription } from '../../src/core/credentials/subscriptions';
import { HubError, type RequestOptions } from '../../src/core/net/signedFetch';
import { setIdentity } from '../../src/core/store/slices/me';
import { SubscriptionCard } from '../../src/ui/subscriptions/SubscriptionCard';
import { SubscriptionManager } from '../../src/ui/subscriptions/SubscriptionManager';
import { Writes } from '../../src/ui/subscriptions/writes';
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
/** The time a write gets (`WRITE_MS`). */
const BOUND = 45_000;

const MANAGE = '/subscriptions/manage';

async function page(seed: (w: ManageWorld) => Promise<void> = async () => undefined, locale: 'en' | 'de' = 'en') {
  const w = await manageWorld();
  await fill(w);
  await seed(w);
  manageDevices(w);
  const { router } = mount(w.t, [{ path: MANAGE, element: <SubscriptionManager /> }], MANAGE, locale);
  const go = (path: string) => flush(() => router.navigate(path));
  return { ...w, leave: () => go('/elsewhere'), back: () => go(MANAGE) };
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
    expect(await found.findByTestId('subcard.failed')).toHaveAttribute('data-code', 'unavailable');
    // the row says what the hub holds now
    await waitFor(() => expect(found.getByTestId('subcard.detail')).toHaveTextContent(/^Reached$/));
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
      expect(await found.findByTestId('subcard.failed')).toHaveAttribute('data-code', 'unavailable');
      const shown = field === 'name' ? 'subcard.detail' : 'subcard.note.text';
      if (reread) {
        if (field === 'note') fireEvent.click(found.getByText('Details'));
        await waitFor(() => expect(found.getByTestId(shown)).toHaveTextContent(/^Reached$/));
      }
      expect(await w.opened(id)).toMatchObject({ [field]: 'Reached' });
      fireEvent.change(found.getByTestId(`subcard.${field}`), { target: { value: seat[field] } });
      fireEvent.click(found.getByTestId('subcard.save'));
      await waitFor(() => expect(screen.queryByTestId('subcard.labels')).toBeNull());
      expect(await w.opened(id)).toMatchObject({ name: seat.name, note: seat.note });
      expect(putsOf(w, id)).toHaveLength(2);
    },
  );

  // the second provider has no mailbox form until #3379
  it.each([SEAT, A])('of a mailbox is given up as well, and its form can be used again (%s)', async (id) => {
    const w = await page();
    await w.put(id, body({ name: 'Boxed', mailbox: MAILBOX }), id === SEAT ? { own: true } : {});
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
    { form: 'mailbox.open', button: 'submailbox.remove', failed: 'submailbox.failed', id: SEAT },
    { form: 'mailbox.open', button: 'submailbox.remove', failed: 'submailbox.failed', id: A },
    { form: 'use', button: 'subuse.save', failed: 'subuse.failed', id: SEAT },
    { form: 'use', button: 'subuse.save', failed: 'subuse.failed', id: SECOND },
  ])('is back on $button ($id)', async ({ form, button, failed, id }) => {
    const w = await page();
    if (id === SECOND) await w.put(id, programBody({ name: 'Further' }), { own: true, program: true });
    else await w.put(id, body({ name: 'Boxed', mailbox: MAILBOX }), id === SEAT ? { own: true } : {});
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

describe('what is kept of a subscription once its card is gone', () => {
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
  /** What the writes of every card shown since hold, and how many subscriptions are still kept. */
  const watch = () => {
    const shown = vi.spyOn(Writes.prototype, 'show');
    const all = () => readable(shown.mock.contexts);
    return {
      all,
      texts: () => JSON.stringify([...all()].filter((value) => typeof value === 'string')),
      kept: () => {
        const values = [...all()].flatMap((value) => (value instanceof Map ? [...value.values()] : []));
        return values.filter((value) => value instanceof Writes).length;
      },
    };
  };
  const opened = (all: Set<unknown>) =>
    [...all].filter((value) => typeof value === 'object' && value !== null && 'email' in value);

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

  // the second provider has no mailbox form until #3379
  it.each(
    [SEAT, A].flatMap((id) => [
      { id, end: 'sign-out' },
      { id, end: 'other keys' },
    ]),
  )('is no mailbox save that hangs nor one that waits after $end ($id)', async ({ id, end }) => {
    const w = await page((world) =>
      world.put(id, body({ name: 'Boxed', mailbox: MAILBOX }), id === SEAT ? { own: true } : {}),
    );
    const turns = vi.spyOn(Writes.prototype, 'inTurn');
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

  it.each(LABELLED)('is no name that was stored, beside the failure of its note ($provider)', async ({ id }) => {
    const w = await page();
    const held = watch();
    await w.leave();
    await w.back();
    const found = await act(id, 'edit');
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
    fireEvent.change(found.getByTestId('subcard.name'), { target: { value: 'Stored name' } });
    fireEvent.change(found.getByTestId('subcard.note'), { target: { value: 'typed note' } });
    fireEvent.click(found.getByTestId('subcard.save'));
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

// an organization's subscription and a person's primary one have no use to choose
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

  it('is there for the own further subscriptions of both providers alone', async () => {
    await page((w) => store(w, FURTHER[1]));
    for (const id of [SEAT, SECOND, A, P2, MINE]) {
      const found = await card(id);
      fireEvent.click(found.getByTestId('subcard.actions.more'));
      expect(found.queryByTestId('subcard.use') !== null, id).toBe(id === SEAT || id === SECOND);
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

  const TOO_MANY = {
    en: 'At most 50 organizations can use a subscription',
    de: 'Höchstens 50 Organisationen können ein Abo nutzen',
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
