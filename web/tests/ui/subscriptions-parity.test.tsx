// U-WEB-ui-subscriptions-parity (ADR-091 sections 3b-3d as of 2026-12-04): the page "My subscriptions" shows exactly what
// the hub computed – the same figures as the agent tool, from one source. The hub's tests write a real answer to fixed
// readings (`contracts/fixtures/api/subscriptions-summary.response/valid/fixed-readings.json`) and what a reader must see
// of it (`tests/platform/hub/models/subscriptions-summary.shown.json`: per variant – the switch "Fable" off and on –
// every category with its number of subscriptions, "usable now: x of y", net free and the next release, and every
// subscription with its net free). This test serves that answer as the route's answer, with list and record mocks of
// the same keys, and reads the rendered page.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { fireEvent, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { formatClock, localTimeZone } from '../../src/core/i18n/format';
import { HubError } from '../../src/core/net/signedFetch';
import { setPhase } from '../../src/core/store/slices/session';
import { KIND } from '../../src/core/subscriptions/subscriptions';
import { SubscriptionsScreen } from '../../src/ui/screens/subscriptions/SubscriptionsScreen';
import { credWorld, type CredWorld, storedRecord, SUBSCRIPTION } from '../core/credentials/world';
import { SUMMARY } from '../core/subscriptions/answer';
import { actor } from '../core/log/world';
import { mount } from './chat-world';

/** A file of the repository by its path from the root. */
const fixture = (path: string): unknown =>
  JSON.parse(readFileSync(join(import.meta.dirname, '../../..', path), 'utf8'));

interface Account {
  readonly key: string;
  readonly source: 'record' | 'operator';
  readonly category: 'workspace' | 'view';
  readonly verdict: 'verified' | 'unverifiable' | 'unloaded';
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

const ANSWER = fixture('contracts/fixtures/api/subscriptions-summary.response/valid/fixed-readings.json') as {
  readonly at: string;
  readonly general: { readonly subscriptions: Account[] };
};
const SHOWN = (
  fixture('tests/platform/hub/models/subscriptions-summary.shown.json') as {
    readonly variants: Record<'general' | 'fable', Shown>;
  }
).variants;
const NOW = Date.parse(ANSWER.at);
const RECORDS = ANSWER.general.subscriptions.filter((found) => found.source === 'record');

/** The list and the records of the fixture's keys, as the browser finds them: a record the hub's answer names
 *  `unloaded` is refused now, one it names `unverifiable` is written by somebody who may not, one of "View only" is
 *  measured only; every other one serves the pool. */
async function world(): Promise<CredWorld> {
  const t = await credWorld();
  setPhase(t.store, 'unlocked');
  t.client.on('GET /v1/me/subscriptions', () => ({
    subscriptions: RECORDS.map((found) => ({
      id: found.key,
      owner_id: t.me.id,
      primary: false,
      version: 1,
      epoch: 1,
      created_at: ANSWER.at,
      updated_at: ANSWER.at,
      reading: null,
    })),
  }));
  const stranger = await actor('no writer');
  for (const [index, found] of RECORDS.entries()) {
    const route = `GET /v1/subscriptions/${found.key}`;
    if (found.verdict === 'unloaded') {
      t.client.on(route, () => {
        throw new HubError('forbidden', 403);
      });
      continue;
    }
    const use = found.category === 'view' ? { pool: false, orgs: [] } : { pool: true, orgs: [] };
    const record = await storedRecord(
      t,
      KIND,
      { ...SUBSCRIPTION, name: `Seat ${index + 1}`, use },
      { id: found.key, ...(found.verdict === 'unverifiable' && { author: stranger }) },
    );
    t.client.on(route, () => ({ owner_id: t.me.id, primary: false, record }));
  }
  t.client.on(SUMMARY, () => ANSWER);
  return t;
}

/** What the page shows, in the form of `shown.json`. */
function rendered(): Shown {
  const sections = screen.getAllByTestId('subscriptions.section').map((line) => {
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
  const accounts = screen.getAllByTestId('subscriptions.account').map((line) => {
    const free = within(line).queryByTestId('subscriptions.account.free');
    return { key: line.dataset.key!, net: free === null ? null : /^net (.+) free$/.exec(free.textContent!)![1]! };
  });
  return { sections, accounts };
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

beforeEach(() => {
  vi.useFakeTimers({ now: NOW, toFake: ['Date'] });
});

afterEach(() => {
  vi.useRealTimers();
});

describe('the page shows the figures of the hub as they are', () => {
  it('with the switch "Fable" off and on', async () => {
    const t = await world();
    mount(t, [{ path: '/subscriptions', element: <SubscriptionsScreen /> }], '/subscriptions');
    await screen.findAllByTestId('subscriptions.section');
    for (const line of screen.getAllByTestId('subscriptions.section'))
      fireEvent.click(within(line).getByTestId('subscriptions.section.toggle'));
    const general = rendered();
    expect(general).toEqual(expected(SHOWN.general));
    expect(general.accounts).toHaveLength(SHOWN.general.accounts.length);
    fireEvent.click(screen.getByTestId('subscriptions.fable'));
    const fable = rendered();
    expect(fable).toEqual(expected(SHOWN.fable));
    expect(fable.accounts).toHaveLength(SHOWN.fable.accounts.length);
    // the browser told the hub what it found: the record it could not load and the one that does not verify
    const query = new URLSearchParams(t.client.of(SUMMARY).at(-1)!.target.split('?')[1]);
    expect(query.get('unloaded')).toBe(
      RECORDS.filter((found) => found.verdict === 'unloaded')
        .map((found) => found.key)
        .join(','),
    );
    expect(query.get('skip')).toBe(
      RECORDS.filter((found) => found.verdict === 'unverifiable')
        .map((found) => found.key)
        .join(','),
    );
  });
});
