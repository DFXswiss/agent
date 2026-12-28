// A choice of the form "Use" whose save got no answer (06-web.md, "Subscriptions"): the form names it, and a later save
// in which the person changes something else neither gives it again nor withdraws it. A save that failed before anything
// was sent leaves nothing in doubt.
import { act as flush, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { HubError, type RequestOptions } from '../../src/core/net/signedFetch';
import { SubscriptionManager } from '../../src/ui/subscriptions/SubscriptionManager';
import { fill, manageDevices, type ManageWorld, manageWorld, programBody, SEAT } from '../core/credentials/manage-hub';
import { body } from '../core/credentials/sub-hub';
import { mount } from './chat-world';

afterEach(cleanup);

const MANAGE = '/subscriptions/manage';
/** An own further subscription of the second provider. */
const SECOND = '0190f000-0000-7000-8000-0000000000fb';
/** Organization B; A is the one the person is a member of (`w.t.org`). */
const B = '0190f000-0000-7000-8000-00000000000a';

interface Use {
  readonly pool: boolean;
  readonly orgs: readonly string[];
}
const FURTHER = [
  { provider: 'claude', id: SEAT, login: body, program: false },
  { provider: 'openai', id: SECOND, login: programBody, program: true },
] as const;
type One = (typeof FURTHER)[number];
const store = (w: ManageWorld, { id, login, program }: One, use: Use) =>
  w.put(id, login({ name: 'Shared', email: 'shared@example.com', use }), { own: true, program });

/** `answer lost`: the hub stores the change, its answer does not arrive. `never sent`: the read before the write fails,
 *  and another window makes the same change. */
const CASES = ['answer lost', 'never sent'] as const;
/** The list read after the failed save: it fails, or arrives only once the form is open again. */
const LISTS = ['fails', 'late'] as const;
/** The change whose save fails; B is released before and after it. */
const CHANGES = {
  'A withdrawn': (A: string) => ({
    choice: A,
    before: { pool: false, orgs: [A, B] },
    after: { pool: false, orgs: [B] },
  }),
  'A given': (A: string) => ({ choice: A, before: { pool: false, orgs: [B] }, after: { pool: false, orgs: [A, B] } }),
  'the pool withdrawn': () => ({
    choice: 'pool',
    before: { pool: true, orgs: [B] },
    after: { pool: false, orgs: [B] },
  }),
} as const;
type Change = keyof typeof CHANGES;

const settle = () => flush(() => new Promise<void>((resolve) => setTimeout(resolve, 50)));

/** Saves `change` as `how` says, closes the form and opens it again. */
async function reopened(one: One, how: (typeof CASES)[number], lists: (typeof LISTS)[number], change: Change) {
  const w = await manageWorld();
  await fill(w);
  const A = w.t.org;
  const { choice, before, after } = CHANGES[change](A);
  await store(w, one, before);
  manageDevices(w);
  const { router } = mount(w.t, [{ path: MANAGE, element: <SubscriptionManager /> }], MANAGE);
  const card = within(await screen.findByTestId(`subcard.${one.id}`));

  const request = w.t.client.request.bind(w.t.client);
  const hub = { broken: true, list: lists === 'fails' ? 'fails' : 'waits', puts: [] as unknown[] };
  let arrive: () => void = () => undefined;
  const arrived = new Promise<void>((resolve) => (arrive = resolve));
  w.t.client.request = async (method: string, target: string, options?: RequestOptions) => {
    if (method === 'GET' && /\/subscriptions(\?|$)/.test(target)) {
      if (hub.list === 'fails') throw new HubError('unavailable', 503);
      if (hub.list === 'waits') await arrived;
      return request(method, target, options);
    }
    if (!target.endsWith(`/${one.id}`)) return request(method, target, options);
    if (method === 'GET' && hub.broken && how === 'never sent') {
      hub.broken = false;
      throw new HubError('unavailable', 0);
    }
    if (method !== 'PUT') return request(method, target, options);
    hub.puts.push((options?.body as { use?: unknown } | undefined)?.use);
    const answer = await request(method, target, options);
    if (!hub.broken) return answer;
    hub.broken = false;
    throw new HubError('unavailable', 0);
  };

  const open = () => {
    fireEvent.click(card.getByTestId('subcard.actions.more'));
    fireEvent.click(card.getByTestId('subcard.use'));
  };
  const box = (name: string) => card.getByTestId(name === 'pool' ? 'subuse.pool' : `subuse.org.${name}`);
  open();
  fireEvent.click(box(choice));
  fireEvent.click(card.getByTestId('subuse.save'));
  expect(await card.findByTestId('subuse.failed')).toHaveAttribute('data-code', 'unavailable');
  expect(hub.puts).toHaveLength(how === 'answer lost' ? 1 : 0);
  if (how === 'never sent') await store(w, one, after);
  const held = (await w.opened(one.id)).use as Use;
  expect({ ...held, orgs: [...held.orgs].sort() }).toEqual({ ...after, orgs: [...after.orgs].sort() });
  await settle();
  fireEvent.click(card.getByTestId('subcard.use.close'));
  open();
  const again = async () => {
    hub.list = 'arrives';
    arrive();
    await settle();
  };
  return { w, A, hub, card, box, choice, router, again };
}

const BOTH = FURTHER.flatMap((one) => CASES.map((how) => ({ ...one, how })));

describe('a release that was withdrawn', () => {
  it.each(BOTH.flatMap((row) => LISTS.map((lists) => ({ ...row, lists }))))(
    'does not come back when only B is unticked ($provider, $how, the list $lists)',
    async ({ how, lists, ...one }) => {
      const { w, hub, card, box, choice, again } = await reopened(one, how, lists, 'A withdrawn');
      if (lists === 'late') await again();
      // the form was opened with the record of before, and the person leaves A as it is shown
      expect(box(choice)).toBeChecked();
      const sent = hub.puts.length;
      fireEvent.click(box(B));
      fireEvent.click(card.getByTestId('subuse.save'));
      await card.findByTestId('subuse.saved');
      expect(hub.puts).toHaveLength(sent + 1);
      expect.soft(hub.puts.at(-1), 'the mirror the hub grants by').toEqual({ pool: false, orgs: [] });
      expect((await w.opened(one.id)).use, 'the sealed use').toBeUndefined();
    },
  );

  it.each(BOTH)('does not come back as the pool when only B is unticked ($provider, $how)', async ({ how, ...one }) => {
    const { w, hub, card, box } = await reopened(one, how, 'fails', 'the pool withdrawn');
    expect(box('pool')).toBeChecked();
    fireEvent.click(box(B));
    fireEvent.click(card.getByTestId('subuse.save'));
    await card.findByTestId('subuse.saved');
    expect.soft(hub.puts.at(-1), 'the mirror the hub grants by').toEqual({ pool: false, orgs: [] });
    expect((await w.opened(one.id)).use, 'the sealed use').toBeUndefined();
  });

  // once a later read of the list is there before the form opens, nothing is in doubt
  it.each(BOTH)('is unticked after a later read, and stays withdrawn ($provider, $how)', async ({ how, ...one }) => {
    const { w, router, again, A } = await reopened(one, how, 'late', 'A withdrawn');
    await again();
    await flush(() => router.navigate('/elsewhere'));
    await flush(() => router.navigate(MANAGE));
    const next = within(await screen.findByTestId(`subcard.${one.id}`));
    await settle();
    fireEvent.click(next.getByTestId('subcard.actions.more'));
    fireEvent.click(next.getByTestId('subcard.use'));
    await waitFor(() => expect(next.getByTestId(`subuse.org.${A}`)).not.toBeChecked());
    expect(next.queryByTestId('subuse.doubt')).toBeNull();
    fireEvent.click(next.getByTestId(`subuse.org.${B}`));
    fireEvent.click(next.getByTestId('subuse.save'));
    await next.findByTestId('subuse.saved');
    expect((await w.opened(one.id)).use).toBeUndefined();
  });
});

describe('a release that was given without an answer', () => {
  it.each(FURTHER)('stays when only B is unticked ($provider)', async (one) => {
    const { w, A, hub, card, box } = await reopened(one, 'answer lost', 'fails', 'A given');
    expect(box(A)).not.toBeChecked();
    fireEvent.click(box(B));
    fireEvent.click(card.getByTestId('subuse.save'));
    await card.findByTestId('subuse.saved');
    expect(hub.puts.at(-1)).toEqual({ pool: false, orgs: [A] });
    expect((await w.opened(one.id)).use).toEqual({ pool: false, orgs: [A] });
    // the form shows what is stored
    expect(box(A)).toBeChecked();
    expect(card.queryByTestId('subuse.doubt')).toBeNull();
  });

  it.each(FURTHER)('is withdrawn by "Only measure" ($provider)', async (one) => {
    const { w, card } = await reopened(one, 'answer lost', 'fails', 'A given');
    fireEvent.click(card.getByTestId('subuse.measure'));
    fireEvent.click(card.getByTestId('subuse.save'));
    await card.findByTestId('subuse.saved');
    expect((await w.opened(one.id)).use).toBeUndefined();
  });
});

describe('the form "Use" after a save that failed', () => {
  it.each(
    FURTHER.flatMap((one) => (['A withdrawn', 'the pool withdrawn'] as const).map((change) => ({ ...one, change }))),
  )(
    'names $change as in doubt when its answer was lost, until the person changes it ($provider)',
    async ({ change, ...one }) => {
      const { card, box, choice } = await reopened(one, 'answer lost', 'fails', change);
      expect(card.getByTestId('subuse.doubt')).toHaveTextContent(/^In doubt: .+\. The last save got no answer/);
      if (choice === 'pool') expect(card.getByTestId('subuse.doubt')).toHaveTextContent(/pool/i);
      fireEvent.click(box(choice));
      expect(card.queryByTestId('subuse.doubt')).toBeNull();
    },
  );

  it.each(FURTHER)('has nothing in doubt when nothing was sent ($provider)', async (one) => {
    const { card } = await reopened(one, 'never sent', 'fails', 'A withdrawn');
    expect(card.queryByTestId('subuse.doubt')).toBeNull();
  });
});
