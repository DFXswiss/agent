// A choice of the form "Use" whose save has no answer, or none yet (06-web.md, "Subscriptions"): the form names it, and
// an access is given or withdrawn only by a choice the person toggled in the open form, or by "Only measure" when that is
// saved. A save that failed before anything was sent leaves nothing in doubt.
import { act as flush, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError, type RequestOptions } from '../../src/core/net/signedFetch';
import { setProfile } from '../../src/core/store/slices/me';
import { SubscriptionManager, SubscriptionManagerAll } from '../../src/ui/subscriptions/SubscriptionManager';
import {
  fill,
  manageDevices,
  type ManageWorld,
  manageWorld,
  MINE,
  programBody,
  SEAT,
} from '../core/credentials/manage-hub';
import { body } from '../core/credentials/sub-hub';
import { putVerified } from '../core/records/fixtures';
import { mount } from './chat-world';

/** Whether the person is an operator of the platform now: only then the form offers the pool by itself. */
const role = vi.hoisted(() => ({ operator: false }));
vi.mock('../../src/core/platform/admin', async (original) => ({
  ...(await original<typeof import('../../src/core/platform/admin')>()),
  isPlatformOperator: () => role.operator,
}));

afterEach(() => {
  cleanup();
  role.operator = false;
});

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
/** Stores the subscription with `use`; null: nobody chose its use yet and it has no name, so it serves the person's own
 *  sessions, of either provider. */
const store = (w: ManageWorld, { id, login, program }: One, use: Use | null) =>
  w.put(id, login({ email: 'shared@example.com', ...(use !== null && { name: 'Shared', use }) }), {
    own: true,
    program,
    primary: use === null,
  });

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

/** The page with the subscription `one` used as `before` says; `cards`: how often the page shows it; `all`: the full list
 *  instead. */
async function scene(one: One, before: (A: string, me: string) => Use | null, cards = 1, all = false) {
  const w = await manageWorld();
  await fill(w);
  const A = w.t.org;
  const use = before(A, w.t.me.id);
  // a person has one subscription of the own sessions per provider
  if (use === null) w.hub.rows.delete(MINE);
  await store(w, one, use);
  manageDevices(w);
  const Page = all ? SubscriptionManagerAll : SubscriptionManager;
  const pages = Array.from({ length: cards }, (_, key) => <Page key={key} />);
  const { router } = mount(w.t, [{ path: MANAGE, element: <>{pages}</> }], MANAGE);
  await waitFor(() => expect(screen.getAllByTestId(`subcard.${one.id}`)).toHaveLength(cards));

  const request = w.t.client.request.bind(w.t.client);
  let arrive: () => void = () => undefined;
  const hub = {
    /** How the next write goes wrong. */
    next: null as (typeof CASES)[number] | null,
    /** What the next write waits for before the hub stores it, or before its read fails (`never sent`). */
    hold: null as Promise<void> | null,
    list: 'arrives' as 'arrives' | 'fails' | 'waits',
    /** The page whose list alone cannot be read (null: every one is read as `list` says). Each reload reads the lists
     *  in the order of the pages. */
    stale: null as number | null,
    reads: 0,
    arrived: new Promise<void>((resolve) => (arrive = resolve)),
    puts: [] as unknown[],
    /** How the record is read once a write reached the hub: it cannot be read, or does not open (null: as it is). */
    record: null as 'unchecked' | 'unverifiable' | null,
  };
  w.t.client.request = async (method: string, target: string, options?: RequestOptions) => {
    if (method === 'GET' && /\/subscriptions(\?|$)/.test(target)) {
      const page = hub.reads % cards;
      hub.reads += 1;
      if (hub.list === 'fails' || page === hub.stale) throw new HubError('unavailable', 503);
      if (hub.list === 'waits') await hub.arrived;
      return request(method, target, options);
    }
    if (!target.endsWith(`/${one.id}`)) return request(method, target, options);
    if (method === 'GET' && hub.next === 'never sent') {
      hub.next = null;
      const { hold } = hub;
      hub.hold = null;
      await hold;
      throw new HubError('unavailable', 0);
    }
    if (method === 'GET' && hub.record !== null && hub.puts.length > 0) {
      if (hub.record === 'unchecked') throw new HubError('unavailable', 503);
      return { ...((await request(method, target, options)) as object), record: {} };
    }
    if (method !== 'PUT') return request(method, target, options);
    hub.puts.push((options?.body as { use?: unknown } | undefined)?.use);
    const { hold } = hub;
    hub.hold = null;
    await hold;
    const answer = await request(method, target, options);
    if (hub.next === null) return answer;
    hub.next = null;
    throw new HubError('unavailable', 0);
  };

  /** The form of the card at `index`. */
  const formOf = (index: number) => {
    const card = within(screen.getAllByTestId(`subcard.${one.id}`)[index]!);
    const box = (name: string) => card.getByTestId(name === 'pool' ? 'subuse.pool' : `subuse.org.${name}`);
    return {
      card,
      box,
      open: () => {
        fireEvent.click(card.getByTestId('subcard.actions.more'));
        fireEvent.click(card.getByTestId('subcard.use'));
      },
      close: () => fireEvent.click(card.getByTestId('subcard.use.close')),
      toggle: (...names: readonly string[]) => names.forEach((name) => fireEvent.click(box(name))),
      send: () => fireEvent.click(card.getByTestId('subuse.save')),
      saved: async () => {
        fireEvent.click(card.getByTestId('subuse.save'));
        await card.findByTestId('subuse.saved');
      },
    };
  };
  const again = async () => {
    hub.list = 'arrives';
    arrive();
    await settle();
  };
  /** The use the hub holds, sealed and as the mirror it grants by (`own` of a write says that it adds the person). */
  const held = async () => {
    const { use } = (await w.opened(one.id)) as { use?: Use };
    const sorted = { pool: use?.pool ?? false, orgs: [...(use?.orgs ?? [])].sort() };
    const { own: _, ...mirror } = hub.puts.at(-1) as Use & { readonly own?: true };
    expect(mirror, 'the mirror the hub grants by').toEqual(sorted);
    return sorted;
  };
  return { w, A, me: w.t.me.id, hub, router, again, held, formOf, ...formOf(0) };
}

/** Saves `change` as `how` says, closes the form and opens it again. */
async function reopened(one: One, how: (typeof CASES)[number], lists: (typeof LISTS)[number], change: Change) {
  const s = await scene(one, (A) => CHANGES[change](A).before);
  const { w, A, hub, card, open, close, toggle, send } = s;
  const { choice, after } = CHANGES[change](A);
  hub.next = how;
  hub.list = lists === 'fails' ? 'fails' : 'waits';
  open();
  toggle(choice);
  send();
  expect(await card.findByTestId('subuse.failed')).toHaveAttribute('data-code', 'unavailable');
  expect(hub.puts).toHaveLength(how === 'answer lost' ? 1 : 0);
  if (how === 'never sent') await store(w, one, after);
  const held = (await w.opened(one.id)).use as Use;
  expect({ ...held, orgs: [...held.orgs].sort() }).toEqual({ ...after, orgs: [...after.orgs].sort() });
  await settle();
  close();
  open();
  return { ...s, choice };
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
      expect((await w.opened(one.id)).use, 'the sealed use').toEqual({ pool: false, orgs: [] });
    },
  );

  it.each(BOTH)('does not come back as the pool when only B is unticked ($provider, $how)', async ({ how, ...one }) => {
    const { w, hub, card, box } = await reopened(one, how, 'fails', 'the pool withdrawn');
    expect(box('pool')).toBeChecked();
    fireEvent.click(box(B));
    fireEvent.click(card.getByTestId('subuse.save'));
    await card.findByTestId('subuse.saved');
    expect.soft(hub.puts.at(-1), 'the mirror the hub grants by').toEqual({ pool: false, orgs: [] });
    expect((await w.opened(one.id)).use, 'the sealed use').toEqual({ pool: false, orgs: [] });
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
    expect((await w.opened(one.id)).use).toEqual({ pool: false, orgs: [] });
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
    expect((await w.opened(one.id)).use).toEqual({ pool: false, orgs: [] });
  });
});

describe('the form "Use" after a save that failed', () => {
  it.each(
    FURTHER.flatMap((one) => (['A withdrawn', 'the pool withdrawn'] as const).map((change) => ({ ...one, change }))),
  )(
    'names $change as in doubt when its answer was lost, until the person changes it ($provider)',
    async ({ change, ...one }) => {
      const { card, box, choice } = await reopened(one, 'answer lost', 'fails', change);
      expect(card.getByTestId('subuse.doubt')).toHaveTextContent(/^In doubt: .+\. An earlier save may have changed it/);
      if (choice === 'pool') expect(card.getByTestId('subuse.doubt')).toHaveTextContent(/pool/i);
      fireEvent.click(box(choice));
      expect(card.queryByTestId('subuse.doubt')).toBeNull();
    },
  );

  it.each(FURTHER)('names the own sessions in doubt, never as an organization ($provider)', async (one) => {
    const { hub, card, open, close, send } = await scene(one, (_, me) => ({ pool: false, orgs: [me, B].sort() }));
    hub.next = 'answer lost';
    hub.list = 'fails';
    open();
    fireEvent.click(card.getByTestId('subuse.own-sessions'));
    send();
    await card.findByTestId('subuse.failed');
    await settle();
    close();
    open();
    expect(card.getByTestId('subuse.doubt')).toHaveTextContent(/^In doubt: Your own sessions\. An earlier save/);
  });

  it.each(FURTHER)('names each organization in doubt, in words while its name is unknown ($provider)', async (one) => {
    const s = await scene(one, (A) => ({ pool: false, orgs: [A, B].sort() }));
    flush(() => {
      putVerified(s.w.t, 'org.profile', { author: s.w.t.me.id }, { name: 'Acme' }, s.A);
    });
    s.hub.next = 'answer lost';
    s.hub.list = 'fails';
    s.open();
    s.toggle(s.A, B);
    s.send();
    await s.card.findByTestId('subuse.failed');
    await settle();
    s.close();
    s.open();
    // never by its ID
    expect(s.card.getByTestId('subuse.doubt')).toHaveTextContent(/^In doubt: Acme, Organization\. An earlier save/);
  });

  it.each(FURTHER)('has nothing in doubt when nothing was sent ($provider)', async (one) => {
    const { card } = await reopened(one, 'never sent', 'fails', 'A withdrawn');
    expect(card.queryByTestId('subuse.doubt')).toBeNull();
  });
});

/** Every kind of choice for both providers: `name` gives the choice, A being the organization of the person. */
const CHOICES = FURTHER.flatMap((one) =>
  (['organization', 'pool'] as const).map((kind) => ({
    ...one,
    kind,
    name: (A: string) => (kind === 'pool' ? 'pool' : A),
    /** B is released, and the choice when `given`. */
    use: (A: string, given: boolean): Use => ({
      pool: given && kind === 'pool',
      orgs: given && kind === 'organization' ? [A, B].sort() : [B],
    }),
  })),
);
const only = (use: Use): Use => ({ ...use, orgs: use.orgs.filter((org) => org !== B) });
/** `use` with the own sessions of the person `me` beside it. */
const withOwn = (use: Use, me: string): Use => ({ ...use, orgs: [...use.orgs, me].sort() });

describe('two saves of the use that overlap', () => {
  /** A first save that toggles the choice from `given` runs, its form is closed and opened again. */
  const running = async ({ name, use, ...one }: (typeof CHOICES)[number], given: boolean) => {
    role.operator = true;
    const s = await scene(one as One, (A) => use(A, given));
    let store: () => void = () => undefined;
    s.hub.hold = new Promise<void>((resolve) => (store = resolve));
    s.open();
    s.toggle(name(s.A));
    s.send();
    await waitFor(() => expect(s.hub.puts).toHaveLength(1));
    s.close();
    s.open();
    expect(s.card.getByTestId('subuse.doubt')).toBeVisible();
    const stored = async () => {
      store();
      await settle();
    };
    return { ...s, choice: name(s.A), stored };
  };

  it.each(CHOICES)('withdraw what the first one gave when it is toggled back ($provider, $kind)', async (row) => {
    const { box, choice, stored, toggle, saved, held } = await running(row, false);
    expect(box(choice)).not.toBeChecked();
    await stored();
    toggle(choice, choice, B);
    await saved();
    expect(await held()).toEqual({ pool: false, orgs: [] });
  });

  it.each(CHOICES)('withdraw it also when the second one is sent before ($provider, $kind)', async (row) => {
    const { choice, stored, toggle, send, card, held } = await running(row, false);
    toggle(choice, choice, B);
    send();
    await stored();
    await card.findByTestId('subuse.saved');
    expect(await held()).toEqual({ pool: false, orgs: [] });
  });

  it.each(CHOICES)('leave what the first one gave when only B is unticked ($provider, $kind)', async (row) => {
    const { A, stored, toggle, saved, held } = await running(row, false);
    await stored();
    toggle(B);
    await saved();
    expect(await held()).toEqual(only(row.use(A, true)));
  });

  it.each(CHOICES)('do not give again what the first one withdrew ($provider, $kind)', async (row) => {
    const { box, choice, stored, toggle, saved, held } = await running(row, true);
    expect(box(choice)).toBeChecked();
    await stored();
    toggle(B);
    await saved();
    expect(await held()).toEqual({ pool: false, orgs: [] });
  });

  it.each(CHOICES)('know each other when the other form was open before ($provider, $kind)', async (row) => {
    const { name, use, ...one } = row;
    role.operator = true;
    const { A, formOf, held } = await scene(one as unknown as One, (org) => use(org, false), 2);
    const [first, second] = [formOf(0), formOf(1)];
    second.open();
    first.open();
    first.toggle(name(A));
    await first.saved();
    expect(await held()).toEqual(use(A, true));
    second.toggle(name(A), name(A), B);
    await second.saved();
    expect(await held()).toEqual({ pool: false, orgs: [] });
  });
});

/** Both directions: the choice is released before, or not. */
const TOLD = CHOICES.flatMap((row) => [true, false].map((given) => ({ ...row, given })));

describe('an open form when the save of another one ends', () => {
  it.each(TOLD)(
    'no longer names the choice once nothing was sent ($provider, $kind, released before: $given)',
    async ({ given, name, use, ...one }) => {
      role.operator = true;
      const s = await scene(one as unknown as One, (A) => use(A, given));
      let fail: () => void = () => undefined;
      s.hub.hold = new Promise<void>((resolve) => (fail = resolve));
      s.hub.next = 'never sent';
      s.open();
      s.toggle(name(s.A));
      s.send();
      await waitFor(() => expect(s.hub.next).toBeNull());
      s.close();
      s.open();
      expect(s.card.getByTestId('subuse.doubt')).toBeVisible();
      s.toggle(B);
      fail();
      await waitFor(() => expect(s.card.queryByTestId('subuse.doubt')).toBeNull());
      expect(s.hub.puts).toHaveLength(0);
      // what the person changed meanwhile stays, and only that is written
      expect(s.box(B)).not.toBeChecked();
      await s.saved();
      expect(await s.held()).toEqual(only(use(s.A, given)));
    },
  );

  it.each(TOLD)(
    'names the choice once it got no answer ($provider, $kind, released before: $given)',
    async ({ given, name, use, ...one }) => {
      role.operator = true;
      const { A, hub, formOf, held } = await scene(one as unknown as One, (org) => use(org, given), 2);
      const [first, second] = [formOf(0), formOf(1)];
      second.open();
      second.toggle(B);
      expect(second.card.queryByTestId('subuse.doubt')).toBeNull();
      hub.next = 'answer lost';
      hub.list = 'fails';
      first.open();
      first.toggle(name(A));
      first.send();
      await first.card.findByTestId('subuse.failed');
      expect(await held()).toEqual(use(A, !given));
      await waitFor(() => expect(second.card.getByTestId('subuse.doubt')).toBeVisible());
      expect(second.box(B)).not.toBeChecked();
      await second.saved();
      // left alone it stays as the hub holds it
      expect(await held()).toEqual(only(use(A, !given)));
      expect(second.card.queryByTestId('subuse.doubt')).toBeNull();
    },
  );
});

/** What the person does in the open form: nothing, toggles the choice once, or there and back, or takes "Only measure". */
const ACTS = ['leaves it', 'toggles it', 'toggles it there and back', 'takes "Only measure"'] as const;

/** Every state a choice can have when a form is saved: what the form shows, what the hub holds then, whether the form
 *  knows of a save that may have changed it (another form's; else another device did), and how the list of the form was
 *  read after that. `then`: what the hub holds after the save; null: the save is refused and the form shows the state. */
const STATES = [true, false].flatMap((shown) =>
  [true, false].flatMap((stored) =>
    [true, false].flatMap((known) =>
      (['is read', 'fails'] as const).flatMap((list) =>
        ACTS.map((act) => {
          const then = {
            'leaves it': stored,
            'toggles it': !shown,
            'toggles it there and back': shown,
            'takes "Only measure"': stored && !shown && !known ? null : false,
          }[act];
          return { shown, stored, known, list, act, then };
        }),
      ),
    ),
  ),
);

describe('a choice is written as the open form shows it once the person toggled it, else it stays', () => {
  describe.each(CHOICES)('$provider, $kind', ({ name, use, ...one }) => {
    it.each(STATES)(
      'shown $shown, held $stored, doubt known $known, the list $list, the person $act: $then',
      async ({ shown, stored, known, list, act, then }) => {
        role.operator = true;
        const row = one as unknown as One;
        const { w, A, hub, formOf, held } = await scene(row, (org) => use(org, shown), 2);
        const [other, form] = [formOf(0), formOf(1)];
        const choice = name(A);
        form.open();
        other.open();
        hub.stale = list === 'fails' ? 1 : null;
        if (known) {
          other.toggle(choice);
          await other.saved();
          await settle();
        }
        // another device made the change, or took back the one of the other form
        if (known ? stored === shown : stored !== shown) await store(w, row, use(A, stored));
        // a save that changes nothing: the lists are read again after all that
        await other.saved();
        await settle();
        expect(await held()).toEqual(use(A, stored));
        expect(form.box(choice).matches(':checked')).toBe(shown);
        expect(form.card.queryByTestId('subuse.doubt') !== null).toBe(known);
        if (act === 'toggles it') form.toggle(choice);
        if (act === 'toggles it there and back') form.toggle(choice, choice);
        if (act === 'takes "Only measure"') fireEvent.click(form.card.getByTestId('subuse.measure'));
        const sent = hub.puts.length;
        if (then === null) {
          form.send();
          expect(await form.card.findByTestId('subuse.failed')).toHaveAttribute('data-code', 'use_changed');
          expect(hub.puts).toHaveLength(sent);
          expect((await w.opened(row.id)).use).toEqual(use(A, stored));
          expect(form.box(choice)).toBeChecked();
          return;
        }
        await form.saved();
        const all = act === 'takes "Only measure"';
        expect(await held()).toEqual(all ? { pool: false, orgs: [] } : use(A, then));
      },
    );
  });
});

describe('a list that is still old while another one was read', () => {
  const SIDES = CHOICES.flatMap((row) =>
    [0, 1].flatMap((stale) => [true, false].map((given) => ({ ...row, stale, given }))),
  );

  /** The other form changes the choice (`given`: from released) and its list alone is read again; the form of the old
   *  list then changes only B without an answer, every later read fails, and it is opened again. */
  const reopenedBelowOld = async ({ stale, given, name, use, ...one }: (typeof SIDES)[number]) => {
    role.operator = true;
    const s = await scene(one as unknown as One, (A) => use(A, given), 2);
    const [other, form] = [s.formOf(1 - stale), s.formOf(stale)];
    const choice = name(s.A);
    form.open();
    other.open();
    s.hub.stale = stale;
    other.toggle(choice);
    await other.saved();
    await settle();
    // the list of the other form was read: it has no doubt
    other.close();
    other.open();
    expect(other.box(choice).matches(':checked')).toBe(!given);
    expect(other.card.queryByTestId('subuse.doubt')).toBeNull();
    s.hub.list = 'fails';
    s.hub.next = 'answer lost';
    form.toggle(B);
    form.send();
    await form.card.findByTestId('subuse.failed');
    await settle();
    form.close();
    form.open();
    expect(form.box(choice).matches(':checked')).toBe(given);
    return { ...s, form, choice };
  };

  it.each(SIDES)(
    'names the choice, and writes it as shown once toggled ($provider, $kind, old list $stale, released before: $given)',
    async (row) => {
      const { A, form, choice, held } = await reopenedBelowOld(row);
      const named = form.card.queryByTestId('subuse.doubt');
      expect.soft(named, 'the choice is in doubt').not.toBeNull();
      form.toggle(B, B);
      expect.soft(form.card.queryByTestId('subuse.doubt'), 'also when B is toggled').not.toBeNull();
      form.toggle(B, choice, choice);
      await form.saved();
      expect(await held()).toEqual(only(row.use(A, row.given)));
    },
  );

  it.each(SIDES)(
    'leaves the choice as the hub holds it when it is not toggled ($provider, $kind, old list $stale, released before: $given)',
    async (row) => {
      const { A, form, held } = await reopenedBelowOld(row);
      await form.saved();
      expect(await held()).toEqual(only(row.use(A, !row.given)));
    },
  );
});

/** What the save of another form does while a form without a chosen use is open, and what the list says after it: it
 *  cannot be read, or is read again, so that the subscription is none of the own sessions once the hub stored a use. */
const OTHERS = [
  { save: 'runs', list: 'fails' },
  { save: 'is stored', list: 'fails' },
  { save: 'is stored', list: 'arrives' },
  { save: 'got no answer', list: 'fails' },
  { save: 'got no answer', list: 'arrives' },
  { save: 'ended unsent', list: 'fails' },
  { save: 'ended unsent', list: 'arrives' },
] as const;
type Other = (typeof OTHERS)[number];
const UNCHOSEN = CHOICES.flatMap((row) => OTHERS.map((other) => ({ ...row, ...other })));
const NOTHING: Use = { pool: false, orgs: [] };

describe('the form of a subscription without a chosen use while another form saves', () => {
  /** Two open forms; the first one releases the choice, or with `measure` saves "Only measure". */
  const beside = async (one: One, { save, list }: Other, name: ((A: string) => string) | 'measure') => {
    role.operator = true;
    const s = await scene(one, () => null, 2);
    const [first, second] = [s.formOf(0), s.formOf(1)];
    second.open();
    expect(second.card.getByTestId('subuse.own')).toBeVisible();
    first.open();
    fireEvent.click(first.card.getByTestId(name === 'measure' ? 'subuse.measure' : 'subuse.shared'));
    if (name !== 'measure') first.toggle(name(s.A));
    let end: () => void = () => undefined;
    if (save === 'runs') s.hub.hold = new Promise<void>((resolve) => (end = resolve));
    if (save === 'got no answer') s.hub.next = 'answer lost';
    if (save === 'ended unsent') s.hub.next = 'never sent';
    s.hub.list = list;
    first.send();
    if (save === 'runs') await waitFor(() => expect(s.hub.puts).toHaveLength(1));
    else await first.card.findByTestId(save === 'is stored' ? 'subuse.saved' : 'subuse.failed');
    await settle();
    const kind = second.card.getByTestId('subcard.use-kind');
    const known = list === 'arrives' && save !== 'ended unsent';
    if (known) expect(kind).not.toHaveAttribute('data-use', 'own');
    else expect(kind).toHaveAttribute('data-use', 'own');
    /** Saves the second form; a save that runs ends first. */
    const saved = async () => {
      second.send();
      end();
      await second.card.findByTestId('subuse.saved');
    };
    const pick = (what: 'measure' | 'shared') => fireEvent.click(second.card.getByTestId(`subuse.${what}`));
    /** A release without a place: not to be saved while the record on the screen says "own sessions", and the form says
     *  why. */
    const placeless = () => {
      // why it cannot be saved is said, whatever another save may have changed
      expect(second.card.queryByTestId('subuse.place') === null).toBe(known);
      if (known) expect(second.card.getByTestId('subuse.save')).toBeEnabled();
      else expect(second.card.getByTestId('subuse.save')).toBeDisabled();
    };
    return { ...s, first, second, saved, pick, end, known, placeless };
  };
  /** The form shows the own sessions as chosen, as it opened. */
  const ownChosen = ({ card }: Awaited<ReturnType<typeof beside>>['second']) => {
    expect(card.getByTestId('subuse.measure')).not.toBeChecked();
    expect(card.getByTestId('subuse.shared')).toBeChecked();
    expect(card.getByTestId('subuse.own-sessions')).toBeChecked();
  };

  // one radio group for both would leave the choice checked in the form rendered last alone
  it.each(FURTHER)('keeps its choice checked when another form of it opens or changes ($provider)', async (one) => {
    const { formOf } = await scene(one, () => null, 2);
    const [first, second] = [formOf(0), formOf(1)];
    second.open();
    ownChosen(second);
    first.open();
    ownChosen(first);
    ownChosen(second);
    fireEvent.click(first.card.getByTestId('subuse.measure'));
    expect(first.card.getByTestId('subuse.measure')).toBeChecked();
    ownChosen(second);
  });

  it.each(UNCHOSEN)(
    'keeps the own sessions chosen, and changes nothing without another choice ($provider, $kind, the other $save, the list $list)',
    async ({ name, use, save, list, ...one }) => {
      const s = await beside(one as unknown as One, { save, list } as Other, name);
      const { A, me, hub, second, saved, pick, held, end, known, placeless } = s;
      ownChosen(second);
      const unsent = save === 'ended unsent';
      expect(second.card.queryByTestId('subuse.doubt') === null).toBe(unsent);
      // the own sessions use it now: only while no other save may have ended that
      expect(second.card.queryByTestId('subuse.own') !== null).toBe(unsent);
      pick('shared');
      expect(second.box(name(A))).not.toBeChecked();
      placeless();
      expect(second.card.queryByTestId('subuse.own') !== null).toBe(unsent);
      if (known) await saved();
      end();
      await settle();
      if (unsent) expect(hub.puts).toHaveLength(0);
      else expect(await held()).toEqual(withOwn(only(use(A, true)), me));
    },
  );

  it.each(UNCHOSEN)(
    'writes a toggled choice as it is shown ($provider, $kind, the other $save, the list $list)',
    async ({ name, use, save, list, ...one }) => {
      const s = await beside(one as unknown as One, { save, list } as Other, name);
      const { A, me, second, saved, pick, held, known, placeless } = s;
      pick('shared');
      second.toggle(name(A), name(A));
      expect(second.box(name(A))).not.toBeChecked();
      placeless();
      if (known) {
        await saved();
        expect(await held()).toEqual(withOwn(NOTHING, me));
      }
      second.toggle(name(A));
      expect(second.box(name(A))).toBeChecked();
      await saved();
      // nobody toggled the own sessions, so they go on using it
      expect(await held()).toEqual(withOwn(only(use(A, true)), me));
    },
  );

  it.each(UNCHOSEN)(
    'withdraws with "Only measure" what it names ($provider, $kind, the other $save, the list $list)',
    async ({ name, save, list, ...one }) => {
      const { saved, pick, held } = await beside(one as unknown as One, { save, list } as Other, name);
      pick('measure');
      await saved();
      expect(await held()).toEqual(NOTHING);
    },
  );

  // the save that runs meets the other device's record first and is written onto it
  it.each(CHOICES)(
    'refuses "Only measure" for a release another device made while the other save ran ($provider, $kind)',
    async ({ name, use, ...one }) => {
      const row = one as unknown as One;
      const s = await beside(row, { save: 'runs', list: 'fails' }, name);
      const { w, A, me, hub, first, second, pick, end, held } = s;
      await store(w, row, use(A, false));
      pick('measure');
      second.send();
      end();
      expect(await second.card.findByTestId('subuse.failed')).toHaveAttribute('data-code', 'use_changed');
      expect(first.card.getByTestId('subuse.saved')).toBeVisible();
      // the first save alone was sent, refused once for the version and then stored beside the other release
      // (its second try gives the own sessions no use again, which the other device ended)
      expect(hub.puts).toEqual([{ ...withOwn(only(use(A, true)), me), own: true }, use(A, true)]);
      expect(await held()).toEqual(use(A, true));
      // the form shows what the hub holds
      expect(second.box(name(A))).toBeChecked();
      expect(second.box(B)).toBeChecked();
    },
  );

  it.each(UNCHOSEN.filter(({ save }) => save !== 'runs'))(
    'refuses "Only measure" for a release of another device ($provider, $kind, the other $save, the list $list)',
    async ({ name, use, save, list, ...one }) => {
      const row = one as unknown as One;
      const { w, A, hub, second, pick } = await beside(row, { save, list } as Other, name);
      await store(w, row, use(A, true));
      const sent = hub.puts.length;
      pick('measure');
      second.send();
      expect(await second.card.findByTestId('subuse.failed')).toHaveAttribute('data-code', 'use_changed');
      expect(hub.puts).toHaveLength(sent);
      expect((await w.opened(row.id)).use).toEqual(use(A, true));
      // the form shows what the hub holds
      expect(second.box(name(A))).toBeChecked();
      expect(second.box(B)).toBeChecked();
    },
  );

  it.each(
    FURTHER.flatMap((one) =>
      (['runs', 'is stored', 'got no answer', 'ended unsent'] as const).map((save) => ({ ...one, save })),
    ),
  )('says "own sessions" no longer once "Only measure" may be stored ($provider, the other $save)', async (row) => {
    const { save, ...one } = row;
    const { second, placeless } = await beside(one as One, { save, list: 'fails' }, 'measure');
    const said = save === 'ended unsent';
    ownChosen(second);
    placeless();
    expect(second.card.queryByTestId('subuse.own') !== null).toBe(said);
    // a form that opens only now, below the list read before that save, shows what is known to be stored
    second.close();
    second.open();
    if (save === 'is stored') expect(second.card.getByTestId('subuse.measure')).toBeChecked();
    else {
      ownChosen(second);
      placeless();
      const doubt = second.card.queryByTestId('subuse.doubt');
      if (said) expect(doubt).toBeNull();
      else expect(doubt).toHaveTextContent('In doubt: Your own sessions.');
    }
    expect(second.card.queryByTestId('subuse.own') !== null).toBe(said);
  });
});

// a list that stays old beside the ones read again still says "own sessions" once another device has chosen the use; no
// doubt tells the two saves apart, as neither of them names a choice
describe('two saves of a chosen use without a toggled choice', () => {
  const gate = () => {
    let open: () => void = () => undefined;
    const hold = new Promise<void>((resolve) => (open = resolve));
    return { hold, open: () => open() };
  };

  it.each(FURTHER.flatMap((one) => (['is stored', 'ends unsent'] as const).map((end) => ({ ...one, end }))))(
    'are two: the form of the old list says "own sessions" only once both ended unsent ($provider, the second $end)',
    async ({ end, ...one }) => {
      const { w, A, hub, formOf, held } = await scene(one as One, () => null, 3);
      const [first, second, old] = [formOf(0), formOf(1), formOf(2)];
      const said = () => old.card.queryByTestId('subuse.own') !== null;
      old.open();
      const chosen: Use = { pool: false, orgs: [A, B].sort() };
      await store(w, one as One, chosen);
      // a save that ends unsent changes nothing: the lists are read again after it, the last one fails
      hub.stale = 2;
      hub.next = 'never sent';
      first.open();
      fireEvent.click(first.card.getByTestId('subuse.measure'));
      first.send();
      await first.card.findByTestId('subuse.failed');
      await settle();
      first.close();
      const kinds = [first, second, old].map(({ card }) => card.getByTestId('subcard.use-kind').dataset.use);
      expect(kinds).toEqual([kinds[0], kinds[0], 'own']);
      expect(kinds[0]).not.toBe('own');
      expect(said()).toBe(true);
      const [earlier, later] = [gate(), gate()];
      hub.list = 'fails';
      hub.next = 'never sent';
      hub.hold = earlier.hold;
      first.open();
      first.send();
      await waitFor(() => expect(hub.next).toBeNull());
      hub.next = end === 'ends unsent' ? 'never sent' : null;
      hub.hold = later.hold;
      second.open();
      second.send();
      expect(said()).toBe(false);
      earlier.open();
      await first.card.findByTestId('subuse.failed');
      await settle();
      // the second one still runs
      expect(second.card.getByTestId('subuse.save')).toBeDisabled();
      expect(said()).toBe(false);
      later.open();
      await second.card.findByTestId(end === 'is stored' ? 'subuse.saved' : 'subuse.failed');
      await settle();
      expect(said()).toBe(end === 'ends unsent');
      // saved as it was
      if (end === 'is stored') expect(await held()).toEqual(chosen);
    },
  );
});

// the only page whose rows go and come back while its list is shown
describe('a form of the full list opened after a search had taken its row away', () => {
  it.each(CHOICES.flatMap((row) => (['fails', 'arrives'] as const).map((list) => ({ ...row, list }))))(
    'names the choice as long as the row is older than the save ($provider, $kind, the list $list)',
    async ({ name, use, list, ...one }) => {
      role.operator = true;
      const s = await scene(one as unknown as One, (A) => use(A, false), 1, true);
      const choice = name(s.A);
      s.hub.next = 'answer lost';
      s.hub.list = list;
      s.open();
      s.toggle(choice);
      s.send();
      await s.card.findByTestId('subuse.failed');
      await settle();
      s.close();
      // no later read says anything
      s.hub.list = 'fails';
      const search = (value: string) =>
        fireEvent.change(screen.getByRole('searchbox', { name: 'Search subscriptions' }), { target: { value } });
      search('no such subscription');
      await waitFor(() => expect(screen.queryByTestId(`subcard.${one.id}`)).toBeNull());
      search('');
      await screen.findByTestId(`subcard.${one.id}`);
      const again = s.formOf(0);
      again.open();
      expect(again.box(choice).matches(':checked')).toBe(list === 'arrives');
      expect(again.card.queryByTestId('subuse.doubt') !== null).toBe(list === 'fails');
    },
  );
});

describe('the form of the first subscription once its use was saved', () => {
  it.each(FURTHER.flatMap((one) => (['unchecked', 'unverifiable'] as const).map((record) => ({ ...one, record }))))(
    'stays open while the record read again is $record ($provider)',
    async ({ record, ...one }) => {
      const s = await scene(one as One, () => null);
      const { A, hub, card, box } = s;
      hub.record = record;
      s.open();
      fireEvent.click(card.getByTestId('subuse.shared'));
      s.toggle(A);
      s.send();
      await waitFor(() =>
        expect(screen.getByTestId(`subcard.${one.id}`).querySelector('[data-testid="subcard.status"]')).toHaveAttribute(
          'data-status',
          record,
        ),
      );
      await settle();
      expect(card.getByTestId('subuse.saved')).toBeVisible();
      expect(box(A)).toBeChecked();
      expect(card.getByTestId('subuse.own-sessions')).toBeChecked();
      expect(await s.held()).toEqual(withOwn({ pool: false, orgs: [A] }, s.me));
      // and it can be saved again once the record is there
      hub.record = null;
      s.toggle(A);
      s.send();
      await waitFor(async () => expect(await s.held()).toEqual(withOwn(NOTHING, s.me)));
    },
  );
});

describe('"Only measure" without an answer', () => {
  const measured = async ({ name, use, ...one }: (typeof CHOICES)[number]) => {
    role.operator = true;
    const s = await scene(one as One, (A) => use(A, true));
    s.hub.next = 'answer lost';
    s.hub.list = 'fails';
    s.open();
    fireEvent.click(s.card.getByTestId('subuse.measure'));
    s.send();
    await s.card.findByTestId('subuse.failed');
    expect(await s.held()).toEqual({ pool: false, orgs: [] });
    fireEvent.click(s.card.getByTestId('subuse.shared'));
    expect(s.box(name(s.A))).toBeChecked();
    expect(s.card.getByTestId('subuse.doubt')).toBeVisible();
    return { ...s, choice: name(s.A) };
  };

  it.each(CHOICES)('gives nothing again when the person goes back and unticks B ($provider, $kind)', async (row) => {
    const { toggle, saved, held, card } = await measured(row);
    toggle(B);
    // the other choice is still named
    expect(card.getByTestId('subuse.doubt')).toBeVisible();
    await saved();
    expect(await held()).toEqual({ pool: false, orgs: [] });
  });

  it.each(CHOICES)('gives again what the person toggles ($provider, $kind)', async (row) => {
    const { A, toggle, saved, held, choice } = await measured(row);
    toggle(choice, choice, B);
    await saved();
    expect(await held()).toEqual(only(row.use(A, true)));
  });

  it.each(CHOICES)('withdraws all when it is saved again ($provider, $kind)', async (row) => {
    const { card, saved, held } = await measured(row);
    fireEvent.click(card.getByTestId('subuse.measure'));
    await saved();
    expect(await held()).toEqual({ pool: false, orgs: [] });
  });
});

describe('a choice in doubt whose right the person lost', () => {
  it.each(CHOICES)('keeps its check box, so it can be withdrawn ($provider, $kind)', async ({ name, use, ...one }) => {
    role.operator = true;
    const s = await scene(one as unknown as One, (A) => use(A, false));
    const choice = name(s.A);
    s.hub.next = 'answer lost';
    s.hub.list = 'fails';
    s.open();
    s.toggle(choice);
    s.send();
    await s.card.findByTestId('subuse.failed');
    expect(await s.held()).toEqual(use(s.A, true));
    s.close();
    role.operator = false;
    flush(() => setProfile(s.w.t.store, { ...s.w.t.store.getState().me.profile, orgs: [] }));
    s.open();
    expect(s.card.getByTestId('subuse.doubt')).toBeVisible();
    expect(s.box(choice)).not.toBeChecked();
    s.toggle(choice, choice);
    await s.saved();
    expect(await s.held()).toEqual({ pool: false, orgs: [B] });
  });
});
