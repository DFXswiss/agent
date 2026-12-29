// U-WEB-ui-subscriptions-parity (ADR-091 sections 3b-3d as of 2026-12-04): the page "My subscriptions" shows exactly what
// the hub computed – the same figures as the agent tool, from one source. The hub's tests write a real answer to fixed
// readings (`contracts/fixtures/api/subscriptions-summary.response/valid/fixed-readings.json`) and what a reader must see
// of it (`tests/platform/hub/models/subscriptions-summary.shown.json`: per variant – the switch "Fable" off and on –
// every category with its number of subscriptions, "usable now: x of y", net free and the next release, and every
// subscription with its net free). This test serves that answer as the route's answer, with list and record mocks of
// the same keys, and reads the rendered page.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { formatClock, localTimeZone } from '../../src/core/i18n/format';
import { HubError } from '../../src/core/net/signedFetch';
import { setPhase } from '../../src/core/store/slices/session';
import { type Subscription, SUBSCRIPTIONS } from '../../src/core/subscriptions/kinds';
import { SubscriptionsAllScreen } from '../../src/ui/screens/subscriptions/SubscriptionsAllScreen';
import { SubscriptionsScreen } from '../../src/ui/screens/subscriptions/SubscriptionsScreen';
import { STORED } from '../core/credentials/stored';
import { credWorld, type CredWorld, storedRecord } from '../core/credentials/world';
import { assertHubAnswer, assertServedPair, iso, listedReading, SUMMARY } from '../core/subscriptions/answer';
import { actor } from '../core/log/world';
import { mount } from './chat-world';

// the chart of the course (uPlot needs a browser; drawn in the browser specs): its data are not what this test reads
vi.mock('../../src/ui/charts/UPlotChart', () => ({ default: () => <p data-testid="uplot" /> }));

/** A file of the repository by its path from the root. */
const fixture = (path: string): unknown =>
  JSON.parse(readFileSync(join(import.meta.dirname, '../../..', path), 'utf8'));

interface Account {
  readonly key: string;
  readonly source: 'record';
  readonly category: 'workspace' | 'view';
  readonly verdict: 'verified' | 'unverifiable';
}
interface Shown {
  readonly sections: readonly {
    readonly category: string;
    readonly subscriptions: number;
    readonly usable: number;
    readonly counted: number;
    readonly net: string | null;
    readonly next_release: string | null;
  }[];
  readonly accounts: readonly { readonly key: string; readonly net: string | null }[];
}

/** A variant of the hub's answer as far as a test adds a subscription to it. */
interface SharedVariant {
  readonly subscriptions: Record<string, unknown>[];
  readonly sections: {
    readonly subscriptions: Record<string, unknown>[];
    readonly groups: { readonly subscriptions: Record<string, unknown>[] }[];
  }[];
}

const ANSWER = fixture('contracts/fixtures/api/subscriptions-summary.response/valid/fixed-readings.json') as {
  readonly at: string;
  readonly general: { readonly subscriptions: Account[] };
};
/** The hub's answer to the same readings of subscriptions of `family`: the hub computes both kinds alike, so what a
 *  reader must see (`SHOWN`) is the same for each. */
const answerOf = (family: string) =>
  JSON.parse(JSON.stringify(ANSWER).replaceAll('"provider":"claude"', `"provider":"${family}"`)) as typeof ANSWER;
const SHOWN = (
  fixture('tests/platform/hub/models/subscriptions-summary.shown.json') as {
    readonly variants: Record<'general' | 'fable', Shown>;
  }
).variants;
const NOW = Date.parse(ANSWER.at);
const RECORDS = ANSWER.general.subscriptions;

const a = (n: number) => `0193002d-0000-7000-8000-0000000000a${n}`;
/** The records of the hub's fixture (`test_subscription_summary.py`) with the names of the tool's test
 *  (`tests/platform/tool/test_subsummary.py`): a1 the primary one "Main", a2 "Zeta" for the pool, a3 "seat-a" for an
 *  organization, a4 "Look" measure only, a7 "seat-b" for the pool. */
const PRIMARY = a(1);
const SEAT_A = a(3);
/** The record the hub verifies but the browser cannot load now: its figures are the hub's all the same. */
const UNOPENED = a(6);
const NAMES: Readonly<Record<string, string>> = {
  [a(1)]: 'Main',
  [a(2)]: 'Zeta',
  [a(3)]: 'seat-a',
  [a(4)]: 'Look',
  [a(7)]: 'seat-b',
};

/** The list and the records of the fixture's keys, as the browser finds them: `UNOPENED` is refused now, one the hub
 *  names `unverifiable` is written by somebody who may not, one of "View only" is measured only, a3 is used by an
 *  organization; every other one serves the pool. */
async function worldOf({ kind, family }: Subscription): Promise<CredWorld> {
  const answer = answerOf(family);
  const t = await credWorld();
  setPhase(t.store, 'unlocked');
  t.client.on('GET /v1/me/subscriptions', () => ({
    subscriptions: RECORDS.map((found) => ({
      id: found.key,
      kind,
      provider: family,
      owner_id: t.me.id,
      primary: found.key === PRIMARY,
      version: 1,
      epoch: 1,
      created_at: ANSWER.at,
      updated_at: ANSWER.at,
      // the reading each row of the hub's answer comes from (`listedReading`)
      reading: listedReading(answer as unknown as Record<string, unknown>, found.key),
    })),
  }));
  const stranger = await actor('no writer');
  for (const found of RECORDS) {
    const route = `GET /v1/subscriptions/${found.key}`;
    if (found.key === UNOPENED) {
      t.client.on(route, () => {
        throw new HubError('forbidden', 403);
      });
      continue;
    }
    const use =
      found.category === 'view'
        ? { pool: false, orgs: [] }
        : found.key === SEAT_A
          ? { pool: false, orgs: [t.org] }
          : { pool: true, orgs: [] };
    const record = await storedRecord(
      t,
      kind,
      { ...STORED[kind].body, name: NAMES[found.key] ?? 'never shown', use },
      {
        id: found.key,
        ...(found.key === PRIMARY && { author: t.device }),
        ...(found.verdict === 'unverifiable' && { author: stranger }),
      },
    );
    t.client.on(route, () => ({ owner_id: t.me.id, primary: found.key === PRIMARY, record }));
  }
  t.client.on(SUMMARY, () => answer);
  // the real hub's answer and the list beside it are a pair the hub sends
  assertHubAnswer(answer as unknown as Record<string, unknown>);
  await assertServedPair(t.client);
  return t;
}

/** The totals the overview shows, in the form of `shown.json`. */
function renderedSections(): Shown['sections'] {
  return screen.getAllByTestId('subscriptions.section').map((line) => {
    const usable = within(line).queryByTestId('subscriptions.section.usable');
    const counts = /(\d+) of (\d+)/.exec(usable?.textContent ?? '0 of 0')!;
    const release = within(line).queryByTestId('subscriptions.section.release');
    const free = within(line).queryByTestId('subscriptions.section.free');
    return {
      category: line.dataset.category!,
      subscriptions: Number(/^(\d+)/.exec(within(line).getByTestId('subscriptions.section.total').textContent!)![1]),
      usable: Number(counts[1]),
      counted: Number(counts[2]),
      net: free === null ? null : /^net (.+) free$/.exec(free.textContent!)![1]!,
      next_release: release?.textContent ?? null,
    };
  });
}

/** The subscriptions the list shows, in the form of `shown.json`. */
function renderedAccounts(): Shown['accounts'] {
  return screen.getAllByTestId('subscriptions.account').map((line) => {
    const free = within(line).queryByTestId('subscriptions.account.free');
    return { key: line.dataset.key!, net: free === null ? null : /^net (.+) free$/.exec(free.textContent!)![1]! };
  });
}

/** `shown.json` as the page writes it: the next release as a time of day with the time to it. */
const expected = (variant: Shown): Shown => ({
  sections: variant.sections.map((found) => ({
    ...found,
    next_release:
      found.next_release === null
        ? null
        : expect.stringContaining(
            `next release ${formatClock(Date.parse(found.next_release), { locale: 'en', timeZone: localTimeZone(), now: NOW })}`,
          ),
  })),
  // every subscription once, in whatever order the page lists it
  accounts: expect.arrayContaining(variant.accounts.map((found) => expect.objectContaining(found))),
});

/** The keys of "DFX Workspace" in the one list of the page once "Sort by" is set to `choice` (the tool prints a list per
 *  category, the page one list, so the ones of "View only" are left out here). */
function order(choice: string): (string | undefined)[] {
  const view = new Set(ANSWER.general.subscriptions.filter((one) => one.category === 'view').map((one) => one.key));
  fireEvent.change(screen.getByTestId('subscriptions.all.sort'), { target: { value: choice } });
  return screen
    .getAllByTestId('subscriptions.account')
    .map((line) => line.dataset.key)
    .filter((key) => key === undefined || !view.has(key));
}

/** The list with its records opened: the figures come first, and until the names behind them are there the rows stand by
 *  their keys (`subscriptions.opening`). */
async function openedList(): Promise<void> {
  await screen.findAllByTestId('subscriptions.account');
  await waitFor(() => expect(screen.queryByTestId('subscriptions.opening')).toBeNull());
}

const PAGES = [
  { path: '/subscriptions', element: <SubscriptionsScreen /> },
  { path: '/subscriptions/all', element: <SubscriptionsAllScreen /> },
];

beforeEach(() => {
  vi.useFakeTimers({ now: NOW, toFake: ['Date'] });
});

afterEach(() => {
  vi.useRealTimers();
});

describe.each(SUBSCRIPTIONS)('the pages show the figures of the hub for a $kind as they are', (entry) => {
  const world = () => worldOf(entry);
  const answer = answerOf(entry.family);

  it('with the switch "Fable" off and on', async () => {
    const t = await world();
    mount(t, PAGES, '/subscriptions/all');
    await screen.findAllByTestId('subscriptions.account');
    expect(renderedAccounts()).toEqual(expected(SHOWN.general).accounts);
    expect(renderedAccounts()).toHaveLength(SHOWN.general.accounts.length);
    // the other variant is read behind the shown one (SUB-VARIANT): the switch shows it at once once it is there
    const fable = () => t.client.of(SUMMARY).filter((call) => call.target.includes('variant=fable'));
    const settled = async (reads: number) => {
      await waitFor(() => expect(fable().length).toBeGreaterThanOrEqual(reads));
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
    };
    await settled(1);
    fireEvent.click(screen.getByTestId('subscriptions.fable'));
    expect(renderedAccounts()).toEqual(expected(SHOWN.fable).accounts);
    expect(renderedAccounts()).toHaveLength(SHOWN.fable.accounts.length);
    // the browser never tells the hub what it could open or load (owner rule 2026-12-10): the figures are the
    // database's, also of the record it could not load and of the one that does not open here
    const query = new URLSearchParams(t.client.of(SUMMARY).at(-1)!.target.split('?')[1]);
    expect(query.has('unloaded')).toBe(false);
    expect(query.has('skip')).toBe(false);
    expect(query.has('names')).toBe(false);
    // the totals stand on the overview
    cleanup();
    const before = fable().length;
    mount(t, PAGES, '/subscriptions');
    await screen.findAllByTestId('subscriptions.section');
    expect(renderedSections()).toEqual(expected(SHOWN.general).sections);
    await settled(before + 1);
    fireEvent.click(screen.getByTestId('subscriptions.fable'));
    expect(renderedSections()).toEqual(expected(SHOWN.fable).sections);
  });

  it('orders "DFX Workspace" for every choice of "Sorted by" exactly as the tool does', async () => {
    const t = await world();
    mount(t, PAGES, '/subscriptions/all');
    await openedList();
    // the orders of `tests/platform/tool/test_subsummary.py`, "Fable" off
    expect(order('name')).toEqual([a(1), a(5), a(3), a(7), a(2)]);
    expect(order('least-free')).toEqual([a(7), a(2), a(3), a(1), a(5)]);
    expect(order('usable-again')).toEqual([a(1), a(3), a(2), a(7), a(5)]);
  });

  it('lists a subscription of another owner after the own ones for every choice, exactly as the tool does', async () => {
    // ADR-703: the hub counts a shared subscription in "DFX Workspace"; page and tool list the own ones in the
    // chosen order and then the shared ones (`test_subsummary.py`, the same expected orders)
    const other = '0193002d-0000-7000-8000-00000000b0b0';
    const withShared = structuredClone(answer) as unknown as Record<'general' | 'fable', SharedVariant>;
    for (const variant of [withShared.general, withShared.fable]) {
      const template = variant.subscriptions.find((found) => found.key === a(2))!;
      variant.subscriptions.push({ ...template, key: other, source: 'shared' });
      const workspace = variant.sections[0]!;
      const part = workspace.subscriptions.find((found) => found.key === a(2))!;
      workspace.subscriptions.push({ ...part, key: other });
      workspace.groups[0]!.subscriptions.push({ ...part, key: other });
    }
    const t = await world();
    const listed = t.client.routes.get('GET /v1/me/subscriptions')!;
    const nothing = { since: ANSWER.at, until: ANSWER.at, measured: null, requests: 0, tokens: 0, sessions: 0 };
    const mine = { ...nothing, token_share: 0, estimated_percent: null };
    t.client.on('GET /v1/me/subscriptions', async (body, target) => ({
      ...((await listed(body, target)) as object),
      shared: [
        {
          id: other,
          via: { pool: true, orgs: [] },
          address: { sealed: { org_id: t.org, epoch: 1, sealed: 'not-opening-here' } },
          reading: null,
          state: null,
          fable_state: null,
          mine: { five_hour: mine, week: mine },
          tasks: [],
        },
      ],
    }));
    t.client.on(SUMMARY, () => withShared);
    await assertServedPair(t.client);
    mount(t, PAGES, '/subscriptions/all');
    await openedList();
    expect(order('name')).toEqual([a(1), a(5), a(3), a(7), a(2), other]);
    expect(order('least-free')).toEqual([a(7), a(2), a(3), a(1), a(5), other]);
    expect(order('usable-again')).toEqual([a(1), a(3), a(2), a(7), a(5), other]);
    expect(screen.getAllByTestId('subscriptions.account.shared')).toHaveLength(1);
  });

  it('shows no token file of an older hub, and every figure as without it', async () => {
    // a hub before 2026-12-27 lists the holder's token files after the own records (`operator:<label>`, its `entry`)
    const file = 'operator:seat-c';
    const older = structuredClone(answer) as unknown as Record<'general' | 'fable', SharedVariant>;
    for (const variant of [older.general, older.fable]) {
      const template = variant.subscriptions.find((found) => found.key === a(7))!;
      const entry = { label: 'seat-c', state: 'exhausted', readable: true, used_percent: 100, fetched_at: iso(NOW) };
      variant.subscriptions.push({ ...template, key: file, source: 'operator', by_file: true, entry });
    }
    const t = await world();
    t.client.on(SUMMARY, () => older);
    mount(t, PAGES, '/subscriptions/all');
    await screen.findAllByTestId('subscriptions.account');
    expect(renderedAccounts()).toEqual(expected(SHOWN.general).accounts);
    expect(renderedAccounts()).toHaveLength(SHOWN.general.accounts.length);
    expect(document.body).not.toHaveTextContent('seat-c');
    cleanup();
    mount(t, PAGES, '/subscriptions');
    await screen.findAllByTestId('subscriptions.section');
    expect(renderedSections()).toEqual(expected(SHOWN.general).sections);
  });
});
