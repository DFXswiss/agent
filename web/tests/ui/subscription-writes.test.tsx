// U-WEB-ui-subscriptions: the writes of one subscription (`ui/subscriptions/writes.ts`), for both providers wherever the
// form exists. A write that never ends is given up after its time and holds no later one back, also when the hub stored
// it all the same; none is sent once the browser is unlocked with other keys, which see neither the failures nor the
// labels of the ones before; and the focus is back where it was after a save that failed. Nothing opened is kept once the
// cards are gone. The form "Use" is locked while it is saved and says when there are too many organizations.
import { act as flush, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { MAX_ORGS, type Subscription } from '../../src/core/credentials/subscriptions';
import { HubError, type RequestOptions } from '../../src/core/net/signedFetch';
import { setIdentity } from '../../src/core/store/slices/me';
import { SubscriptionCard } from '../../src/ui/subscriptions/SubscriptionCard';
import { SubscriptionManager } from '../../src/ui/subscriptions/SubscriptionManager';
import { Writes } from '../../src/ui/subscriptions/writes';
import { fill, manageDevices, type ManageWorld, manageWorld, MINE, P2, SEAT } from '../core/credentials/manage-hub';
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
  ])('is back on $button ($id)', async ({ form, button, failed, id }) => {
    const w = await page();
    await w.put(id, body({ name: 'Boxed', mailbox: MAILBOX }), id === SEAT ? { own: true } : {});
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

// an organization's subscription and one of the second provider have no use of their own
describe('the form "Use"', () => {
  it('is there for an own further subscription of the first provider alone', async () => {
    await page();
    for (const id of [SEAT, A, P2, MINE]) {
      const found = await card(id);
      fireEvent.click(found.getByTestId('subcard.actions.more'));
      expect(found.queryByTestId('subcard.use') !== null, id).toBe(id === SEAT);
    }
  });

  it('is locked while it is saved and keeps what was chosen when the save fails', async () => {
    const w = await page();
    const read = await holdRead(w, SEAT);
    w.hub.failPut = [new HubError('forbidden', 403)];
    const found = await act(SEAT, 'use');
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
    expect(await w.opened(SEAT)).toMatchObject({ use: { pool: false, orgs: [w.t.org] } });
  });

  const TOO_MANY = {
    en: 'At most 50 organizations can use a subscription',
    de: 'Höchstens 50 Organisationen können ein Abo nutzen',
  } as const;
  const some = (count: number) =>
    Array.from({ length: count }, (_, n) => `0190f000-0000-7000-8000-${(n + 1).toString(16).padStart(12, '0')}`);

  it.each([
    { locale: 'en', closed: false },
    { locale: 'de', closed: false },
    { locale: 'en', closed: true },
    { locale: 'de', closed: true },
  ] as const)('says that another device filled it up ($locale, closed: $closed)', async ({ locale, closed }) => {
    const store = (w: ManageWorld, orgs: string[]) =>
      w.put(SEAT, body({ name: 'Shared', use: { pool: false, orgs } }), { own: true });
    const w = await page((world) => store(world, some(MAX_ORGS - 1)), locale);
    const read = await holdRead(w, SEAT);
    const found = await act(SEAT, 'use');
    fireEvent.click(found.getByTestId(`subuse.org.${w.t.org}`));
    // the last place goes to another organization on the other device
    await store(w, some(MAX_ORGS));
    const lists = vi.spyOn(w.t.client, 'request');
    fireEvent.click(found.getByTestId('subuse.save'));
    await read.begun();
    if (closed) fireEvent.click(found.getByTestId('subcard.use.close'));
    read.release();
    const failed = await found.findByTestId(closed ? 'subcard.failed' : 'subuse.failed');
    expect(failed).toHaveAttribute('data-code', 'invalid_argument');
    expect(failed).toHaveTextContent(TOO_MANY[locale]);
    expect(putsOf(w, SEAT)).toHaveLength(0);
    expect(await w.opened(SEAT)).toMatchObject({ use: { orgs: some(MAX_ORGS) } });
    // the list is read again, so the form opens with the current use
    await waitFor(() =>
      expect(lists.mock.calls.some(([, target]) => target.startsWith('/v1/me/subscriptions'))).toBe(true),
    );
  });
});
