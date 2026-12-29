// U-WEB-ui-subscriptions (ADR-1892 section 6d): a subscription that was just logged in is listed by the hub only once its
// first measurement ended, seconds later. Until then "Manage subscriptions" says that the platform reads it now and reads
// its list again by itself until the record is there; the check for a second login of one account waits for it, and an
// awaited login keeps the ID it began with, so a second one beside it never takes its place. A listed record whose newest
// measurement failed names the cause on its card, without a reading and beside one. Every address is invented.
import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { useCallback } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { loadOwnManaged, type OwnManaged, type Reading } from '../../src/core/subscriptions/ownmanage';
import { useAppEnv } from '../../src/ui/shell/context';
import { AddedNote, useAdded, useLoaded } from '../../src/ui/subscriptions/managed';
import { SubscriptionManager } from '../../src/ui/subscriptions/SubscriptionManager';
import { HubError } from '../../src/core/net/signedFetch';
import { manageDevices, manageWorld, MINE, P1, P2, programBody } from '../core/credentials/manage-hub';
import { A, B, body, reading, world } from '../core/credentials/sub-hub';
import { TS } from '../core/log/world';
import { ownedEntry } from './addresses-world';
import { mount } from './chat-world';
import { device, features, PARALLEL } from './device-requests';

// the pace of the page (5 s) shortened: what is read again and until when is the subject here
vi.mock('../../src/ui/subscriptions/addedPace', () => ({ RELOAD_MS: 25 }));

const READING = 'Logged in. The platform reads the subscription now; it appears in the list by itself.';
const PAGES = [{ path: '/s', element: <SubscriptionManager /> }];
const OWN = 'GET /v1/me/subscriptions';
const EARLIER = '2026-01-01T00:00:00.000Z';

afterEach(cleanup);

const type = (testId: string, value: string) => fireEvent.change(screen.getByTestId(testId), { target: { value } });
const pause = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

describe('an own subscription that was just logged in', () => {
  it('is announced and the list read again by itself until the hub names it', async () => {
    const { t, hub } = await world();
    let listed = false;
    t.client.on(OWN, () => (listed ? hub.list() : { subscriptions: [] }));
    features(t, PARALLEL);
    const d = device(t);
    mount(t, PAGES, '/s');
    fireEvent.click(await screen.findByTestId('submanage.add'));
    await screen.findByTestId('subadd.mailbox');
    type('subadd.name', 'Team');
    fireEvent.click(screen.getByTestId('subadd.start'));
    await waitFor(() => expect(d.sent).toHaveLength(1));
    // the device stores the record, then ends the login
    const id = (await d.opened(0)).subscription_id as string;
    await hub.add(id, body({ name: 'Team' }));
    await d.respond(0, { step: 'done', email: 'team@example.com' }, true);
    expect(await screen.findByTestId('submanage.reading')).toHaveTextContent(READING);
    // never "no subscription" beside it, and the list is read again without a click
    const reads = t.client.of(OWN).length;
    await waitFor(() => expect(t.client.of(OWN).length).toBeGreaterThan(reads + 1));
    expect(screen.queryByTestId('submanage.empty')).toBeNull();
    listed = true;
    expect(await screen.findByTestId(`subcard.${id}`)).toBeVisible();
    await waitFor(() => expect(screen.queryByTestId('submanage.reading')).toBeNull());
    // it is there: nothing is read again for it
    const after = t.client.of(OWN).length;
    await pause(100);
    expect(t.client.of(OWN)).toHaveLength(after);
  });
});

/** The own list of both providers with what was just logged in, as the page reads it: whole, or with `first` the first
 *  ones alone. */
function OwnList({ first = false }: { readonly first?: boolean }) {
  const { app } = useAppEnv();
  const load = useCallback((read: Reading<OwnManaged>) => loadOwnManaged(app.tasks, read, first), [app, first]);
  const { state, reload } = useLoaded<OwnManaged>(load);
  const items = state.found?.items ?? null;
  const unlisted = state.found?.whole === true ? (state.found.numbers?.unlisted ?? null) : null;
  const { waiting, expect: added } = useAdded(state, items, unlisted, reload);
  return (
    <>
      <button type="button" data-testid="own.added" onClick={() => added([MINE])} />
      <AddedNote waiting={waiting} testId="own" />
      {(items ?? []).map((item) => (
        <p key={item.id} data-testid={`own.${item.id}`}>
          {item.status}
        </p>
      ))}
    </>
  );
}

describe('the own login of the second provider that was just logged in', () => {
  it('is in no list and waited for until the hub names it', async () => {
    const w = await manageWorld();
    await w.put(MINE, programBody({ email: 'mine@example.com' }), { program: true, own: true, primary: true });
    w.unlisted.add(MINE);
    mount(w.t, [{ path: '/s', element: <OwnList /> }], '/s');
    fireEvent.click(await screen.findByTestId('own.added'));
    expect(await screen.findByTestId('own.reading')).toHaveTextContent(READING);
    const reads = w.t.client.of(OWN).length;
    await waitFor(() => expect(w.t.client.of(OWN).length).toBeGreaterThan(reads + 1));
    expect(screen.queryByTestId(`own.${MINE}`)).toBeNull();
    expect(screen.getByTestId('own.reading')).toBeVisible();
    w.unlisted.clear();
    expect(await screen.findByTestId(`own.${MINE}`)).toHaveTextContent('logged_in');
    await waitFor(() => expect(screen.queryByTestId('own.reading')).toBeNull());
    // it is there: nothing is read again for it
    const after = w.t.client.of(OWN).length;
    await pause(100);
    expect(w.t.client.of(OWN)).toHaveLength(after);
  });

  it('is announced also before the first list is there', async () => {
    const w = await manageWorld();
    const answer = w.t.client.routes.get(OWN)!;
    let release: () => void = () => undefined;
    const held = new Promise<void>((resolve) => (release = resolve));
    w.t.client.on(OWN, async (sent, target) => {
      await held;
      return answer(sent, target);
    });
    mount(w.t, [{ path: '/s', element: <OwnList /> }], '/s');
    fireEvent.click(await screen.findByTestId('own.added'));
    expect(await screen.findByTestId('own.reading')).toHaveTextContent(READING);
    expect(screen.queryByTestId(`own.${MINE}`)).toBeNull();
    await w.put(MINE, programBody({ email: 'mine@example.com' }), { program: true, own: true, primary: true });
    release();
    expect(await screen.findByTestId(`own.${MINE}`)).toHaveTextContent('logged_in');
    await waitFor(() => expect(screen.queryByTestId('own.reading')).toBeNull());
  });
});

/** Ten subscriptions of either owner that wait for a login: they stand first and take every row of the page. */
async function crowd(w: Awaited<ReturnType<typeof manageWorld>>, own: boolean): Promise<void> {
  for (let index = 0; index < 10; index += 1) {
    const id = `0190f000-0000-7000-8000-0000000008${String(index).padStart(2, '0')}`;
    await w.put(id, body({ name: `Seat ${index}` }), { own });
    w.needs.set(id, { cause: 'token_refused', blocker: 'manual', since: TS });
  }
}

describe('a login that the first rows of the list never name', () => {
  it('ends the note of the own list once the hub lists it behind ten waiting ones', async () => {
    const w = await manageWorld();
    await crowd(w, true);
    let down = false;
    const request = w.t.client.request.bind(w.t.client);
    w.t.client.request = async (method: string, target: string, sent: { body?: unknown } = {}) => {
      if (down && target.startsWith('/v1/me/subscriptions?')) throw new HubError('unavailable', 503);
      return request(method, target, sent);
    };
    mount(w.t, [{ path: '/s', element: <OwnList first /> }], '/s');
    await waitFor(() => expect(screen.getAllByText('login_needed')).toHaveLength(10));
    await w.put(MINE, programBody({ email: 'mine@example.com' }), { program: true, own: true, primary: true });
    w.unlisted.add(MINE);
    // the answer from before the login names nothing of it, and a failed read says nothing new
    down = true;
    fireEvent.click(screen.getByTestId('own.added'));
    expect(await screen.findByTestId('own.reading')).toHaveTextContent(READING);
    await pause(100);
    expect(screen.getByTestId('own.reading')).toBeVisible();
    down = false;
    const reads = w.t.client.of(OWN).length;
    await waitFor(() => expect(w.t.client.of(OWN).length).toBeGreaterThan(reads + 1));
    expect(screen.getByTestId('own.reading')).toBeVisible();
    w.unlisted.clear();
    await waitFor(() => expect(screen.queryByTestId('own.reading')).toBeNull());
    // it is listed, and no row of the page names it
    expect(screen.queryByTestId(`own.${MINE}`)).toBeNull();
    const after = w.t.client.of(OWN).length;
    await pause(100);
    expect(w.t.client.of(OWN)).toHaveLength(after);
  });

  it("ends the note of an organization's list once the hub lists it behind ten waiting ones", async () => {
    const w = await manageWorld();
    await crowd(w, false);
    manageDevices(w);
    const d = device(w.t);
    mount(w.t, PAGES, '/s');
    fireEvent.click(await screen.findByTestId('orgmanage.add'));
    fireEvent.click(screen.getByTestId('orgadd.program.openai'));
    fireEvent.click(screen.getByTestId('orgadd.start'));
    await waitFor(() => expect(d.sent).toHaveLength(1));
    const { subscription_id: id } = (await d.opened(0)) as { subscription_id: string };
    await w.put(id, programBody({ email: 'new@example.com' }), { program: true });
    w.unlisted.add(id);
    await d.respond(0, { step: 'done' }, true);
    await screen.findByTestId('sublogin.checking');
    fireEvent.click(screen.getByTestId('sublogin.close'));
    expect(await screen.findByTestId('orgmanage.reading')).toHaveTextContent(READING);
    await pause(100);
    expect(screen.getByTestId('orgmanage.reading')).toBeVisible();
    w.unlisted.clear();
    await waitFor(() => expect(screen.queryByTestId('orgmanage.reading')).toBeNull());
    expect(screen.queryByTestId(`subcard.${id}`)).toBeNull();
  });
});

const FIRST = {
  program: 'claude',
  login: (extra: Record<string, unknown>) => body(extra),
  place: {},
  primary: {},
  retry: 'claude.retry',
};
const SECOND = {
  program: 'openai',
  login: programBody,
  place: { program: true },
  primary: { program: true, primary: true },
  retry: 'openai-login.retry',
};

describe.each([FIRST, SECOND])("an organization's login ($program)", ({ program, login, place, primary, retry }) => {
  async function page(seed: (w: Awaited<ReturnType<typeof manageWorld>>) => Promise<void>) {
    const w = await manageWorld();
    await seed(w);
    manageDevices(w);
    const d = device(w.t);
    mount(w.t, PAGES, '/s');
    return { ...w, d };
  }
  const start = async () => {
    fireEvent.click(await screen.findByTestId('orgmanage.add'));
    fireEvent.click(screen.getByTestId(`orgadd.program.${program}`));
    fireEvent.click(screen.getByTestId('orgadd.start'));
  };

  it('leaves nothing behind when it fails, is tried again and is closed', async () => {
    const w = await page(async () => undefined);
    fireEvent.click(await screen.findByTestId('orgmanage.add'));
    fireEvent.click(screen.getByTestId(`orgadd.program.${program}`));
    type('orgadd.name', 'Docs');
    fireEvent.click(screen.getByTestId('orgadd.start'));
    await waitFor(() => expect(w.d.sent).toHaveLength(1));
    await w.d.respond(0, { step: 'failed', code: 'timeout' }, true);
    fireEvent.click(await screen.findByTestId(retry));
    await waitFor(() => expect(w.d.sent).toHaveLength(2));
    // the same subscription again
    expect(await w.d.opened(1)).toEqual(await w.d.opened(0));
    fireEvent.click(await screen.findByTestId('sublogin.close'));
    await screen.findByTestId('orgmanage.add');
    expect(w.hub.rows.size).toBe(0);
    const writes = w.t.client.calls.filter((call) => call.method === 'PUT');
    expect(writes.filter((call) => call.target.startsWith('/v1/subscriptions'))).toEqual([]);
  });

  it('is compared with the others once it is listed, and taken back when its account is there already', async () => {
    const w = await page(async (world) => {
      await world.put(P1, login({ email: 'first@example.com' }), { ...primary, ts: EARLIER });
    });
    await start();
    await waitFor(() => expect(w.d.sent).toHaveLength(1));
    const { subscription_id: id } = (await w.d.opened(0)) as { subscription_id: string };
    await w.put(id, login({ email: 'first@example.com' }), place);
    w.unlisted.add(id);
    await w.d.respond(0, { step: 'done' }, true);
    expect(await screen.findByTestId('sublogin.checking')).toHaveTextContent('The platform reads it now');
    // not listed yet: the check goes on, the login is neither kept in silence nor refused
    await pause(100);
    expect(screen.getByTestId('sublogin.checking')).toBeVisible();
    expect(w.hub.rows.has(id)).toBe(true);
    w.unlisted.clear();
    expect(await screen.findByTestId('sublogin.refused')).toHaveTextContent('this account: first@example.com.');
    expect(w.hub.rows.has(id)).toBe(false);
    // one that was taken back is not waited for
    fireEvent.click(screen.getByTestId('sublogin.close'));
    await screen.findByTestId('orgmanage.add');
    expect(screen.queryByTestId('orgmanage.reading')).toBeNull();
  });

  it('is awaited under the ID it began with, and a second login beside it gets another one', async () => {
    const w = await page(async () => undefined);
    await start();
    await waitFor(() => expect(w.d.sent).toHaveLength(1));
    const { subscription_id: id } = (await w.d.opened(0)) as { subscription_id: string };
    await w.put(id, login({ email: 'first@example.com' }), place);
    w.unlisted.add(id);
    await w.d.respond(0, { step: 'done' }, true);
    await screen.findByTestId('sublogin.checking');
    fireEvent.click(screen.getByTestId('sublogin.close'));
    expect(await screen.findByTestId('orgmanage.reading')).toHaveTextContent(READING);
    expect(screen.queryByTestId('orgmanage.empty')).toBeNull();
    await start();
    await waitFor(() => expect(w.d.sent).toHaveLength(2));
    const second = (await w.d.opened(1)) as { subscription_id: string };
    expect(second.subscription_id).toMatch(/^[0-9a-f-]{36}$/);
    expect(second.subscription_id).not.toBe(id);
    fireEvent.click(screen.getByTestId('sublogin.close'));
    w.unlisted.clear();
    expect(await screen.findByTestId(`subcard.${id}`)).toBeVisible();
    await waitFor(() => expect(screen.queryByTestId('orgmanage.reading')).toBeNull());
  });
});

describe('a listed subscription whose newest measurement failed', () => {
  it('is titled by its stored address and names the cause on its card, in both languages', async () => {
    const w = await manageWorld();
    await w.put(A, { ...body({ name: 'Docs' }), email: null });
    await w.put(P1, programBody({ email: 'first@example.com' }), { program: true, primary: true });
    await w.put(P2, programBody({ email: 'second@example.com' }), { program: true });
    w.stored.org = [await ownedEntry(w.t.org, w.key, A, 'stored@example.com')];
    w.failures.set(A, { cause: 'no_windows', at: TS });
    w.failures.set(P1, { cause: 'later', at: null });
    manageDevices(w);
    mount(w.t, PAGES, '/s');
    const card = async (id: string) => within(await screen.findByTestId(`subcard.${id}`));
    expect((await card(A)).getByTestId('subcard.title')).toHaveTextContent(/^stored@example\.com$/);
    expect((await card(A)).getByTestId('subcard.detail')).toHaveTextContent(/^Docs$/);
    expect((await card(A)).getByTestId('subcard.failure')).toHaveTextContent(
      'Measurement failed: the provider named no quota for this subscription.',
    );
    // a cause this page does not know: that it failed; none from the hub: nothing
    expect((await card(P1)).getByTestId('subcard.failure')).toHaveTextContent(/^Measurement failed\.$/);
    expect((await card(P2)).queryByTestId('subcard.failure')).toBeNull();
    cleanup();
    mount(w.t, PAGES, '/s', 'de');
    expect((await card(P1)).getByTestId('subcard.failure')).toHaveTextContent(/^Messung fehlgeschlagen\.$/);
  });

  it('names the cause also beside an earlier reading', async () => {
    const w = await manageWorld();
    await w.put(A, body({ name: 'Docs' }), { reading: reading(40) });
    await w.put(B, body({ name: 'Team' }), { reading: reading(40) });
    w.failures.set(A, { cause: 'unopened', at: TS });
    manageDevices(w);
    mount(w.t, PAGES, '/s');
    const card = async (id: string) => within(await screen.findByTestId(`subcard.${id}`));
    expect((await card(A)).getByTestId('subcard.failure')).toHaveTextContent(
      /^Measurement failed: the measuring device cannot open this subscription\./,
    );
    expect((await card(B)).queryByTestId('subcard.failure')).toBeNull();
    cleanup();
    mount(w.t, PAGES, '/s', 'de');
    expect((await card(A)).getByTestId('subcard.failure')).toHaveTextContent(
      /^Messung fehlgeschlagen: Das messende Gerät kann dieses Abo nicht öffnen\./,
    );
  });
});
