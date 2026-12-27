// U-WEB-ui-subscriptions (KOR-68, calm pages ADR-796): one subscription as a row, in every state and of every owner - the
// row of the full list of the waiting ones (`OverviewRow`) and the columns of the card table of the landing page
// (`useOverviewColumns`), which orders by each of them. The figures come from the hub's answer (`answer.ts`).
import { fireEvent, screen, within } from '@testing-library/react';
import type { ReactElement } from 'react';
import { describe, expect, it, vi } from 'vitest';
import { setPhase } from '../../src/core/store/slices/session';
import type { Status, SubscriptionRow } from '../../src/core/subscriptions/subscriptions';
import { entries, parseSummary } from '../../src/core/subscriptions/summary';
import { ResponsiveTable } from '../../src/ui/calm/ResponsiveTable';
import { useTableSort } from '../../src/ui/calm/useTableSort';
import {
  type OverviewEntry,
  overviewKey,
  OverviewRow,
  useOverviewColumns,
} from '../../src/ui/subscriptions/SubscriptionRows';
import { credWorld } from '../core/credentials/world';
import { account, asked, factor, figure, iso, variant } from '../core/subscriptions/answer';
import { mount } from './chat-world';

const NOW = Date.UTC(2026, 11, 8, 12);
const H = 3600_000;
const READ = iso(NOW - 600_000);
const id = (n: number) => `0190f000-0000-7000-8000-0000000009${String(n).padStart(2, '0')}`;
const [USABLE, VIEW, AGAIN, OPEN, RENEWING, NEW, CHECK, SHARED] = [1, 2, 3, 4, 5, 6, 7, 8].map(id) as [
  string,
  string,
  string,
  string,
  string,
  string,
  string,
  string,
];

const row = (key: string, email: string, status: Status, extra: Partial<SubscriptionRow> = {}): SubscriptionRow => ({
  key,
  provider: 'claude',
  source: 'record',
  primary: false,
  name: null,
  note: null,
  email,
  status,
  code: null,
  use: { pool: true, orgs: [] },
  state: null,
  reading: null,
  changedAt: null,
  need: null,
  mailbox: false,
  ...extra,
});

const onLogin = vi.fn();

/** One subscription per state, by its ID: usable, view only, not usable with and without a known time, one the platform
 *  logs in again, one not measured yet, one that asks its owner for a check, and a usable one of another owner. */
function items(): OverviewEntry[] {
  const need = { cause: 'token_expired', blocker: null, since: NOW - H };
  const rows = [
    row(USABLE, 'c@example.com', 'measured'),
    row(VIEW, 'g@example.com', 'measured'),
    row(AGAIN, 'a@example.com', 'measured'),
    row(OPEN, 'b@example.com', 'measured'),
    row(RENEWING, 'e@example.com', 'renewing', { need }),
    row(NEW, 'f@example.com', 'logged_in'),
    row(CHECK, 'd@example.com', 'check_needed', { need: { ...need, cause: 'token_expiring', blocker: 'human_check' } }),
    row(SHARED, '', 'measured', {
      source: 'shared',
      email: null,
      shared: { address: { status: 'found', email: 'shared@example.com' } },
    } as Partial<SubscriptionRow>),
  ];
  const read = (key: string, free: number, at: number, extra: Record<string, unknown> = {}) =>
    account(key, {
      measured_at: READ,
      state: 'usable',
      figure: figure(free, true, at),
      factors: [factor('five_hour', 100 - free, at, free)],
      ...extra,
    });
  const subs = [
    read(USABLE, 60, NOW + 3 * H),
    read(VIEW, 90, NOW + 4 * H, { category: 'view' }),
    account(AGAIN, {
      measured_at: READ,
      state: 'exhausted',
      figure: figure(0, false, NOW + 2 * H),
      factors: [factor('seven_day', 100, NOW + 2 * H, 0)],
    }),
    account(OPEN, {
      measured_at: READ,
      state: 'exhausted',
      figure: figure(0, false, null),
      factors: [factor('seven_day', 100, null, 0)],
    }),
    account(RENEWING),
    account(NEW),
    read(CHECK, 30, NOW + H),
    read(SHARED, 45, NOW + 5 * H, { source: 'shared' }),
  ];
  const summary = parseSummary(asked(NOW, [CHECK], variant(NOW, subs)));
  return [...entries(rows, summary.general!).values()].map((entry) => ({ entry, now: NOW, onLogin }));
}

function Table({ found }: { readonly found: readonly OverviewEntry[] }) {
  const columns = useOverviewColumns();
  const sorted = useTableSort(columns, found);
  return (
    <ResponsiveTable
      label="Subscriptions"
      columns={columns}
      rows={sorted.rows}
      getKey={overviewKey}
      sort={sorted.sort}
      onSort={sorted.onSort}
      card
      testId="list"
    />
  );
}

async function show(element: ReactElement) {
  const t = await credWorld();
  setPhase(t.store, 'unlocked');
  mount(t, [{ path: '/', element }], '/');
}

describe('a subscription as a row', () => {
  it('says its state, its share and when it resets or is usable again', async () => {
    await show(
      <ul>
        {items().map((item) => (
          <li key={overviewKey(item)} data-testid="item" data-key={overviewKey(item)}>
            <OverviewRow item={item} />
          </li>
        ))}
      </ul>,
    );
    await screen.findAllByTestId('item');
    const of = (key: string) => within(screen.getAllByTestId('item').find((node) => node.dataset.key === key)!);
    const said = (key: string) => {
      const state = of(key).getByTestId('subscriptions.row.state');
      return [
        state.textContent,
        state.dataset.tone,
        of(key).queryByTestId('subscriptions.row.free')?.textContent ?? null,
        of(key).getByTestId('subscriptions.row.when').textContent,
      ];
    };
    expect(said(USABLE)).toEqual(['usable', 'good', 'net 60% free', 'Reset in 3 hr']);
    expect(said(VIEW)).toEqual(['view only', 'neutral', 'net 90% free', 'Reset in 4 hr']);
    expect(said(AGAIN)).toEqual(['not usable', 'bad', 'net 0% free', 'usable again in 2 hr']);
    expect(said(OPEN)).toEqual(['not usable', 'bad', 'net 0% free', 'not known when usable again']);
    // the platform logs it in again: at work, not wrong, and why in place of the time
    expect(said(RENEWING)).toEqual(['Login being renewed', 'busy', null, 'the login has ended']);
    expect(said(NEW)).toEqual(['not measured yet', 'neutral', null, '']);
    expect(said(CHECK)).toEqual(['Check needed', 'bad', 'net 30% free', 'the login ends soon']);
    // another owner's by its address, its ID only behind the copy control
    expect(said(SHARED)).toEqual(['usable', 'good', 'net 45% free', 'Reset in 5 hr']);
    expect(of(SHARED).getByRole('button', { name: 'Copy the ID of shared@example.com' })).toBeVisible();
    expect(of(USABLE).queryByRole('button', { name: /^Copy the ID/ })).toBeNull();
    // only the one that asks its owner has an action, which opens on the page
    expect(screen.getAllByTestId('subscriptions.row.login')).toHaveLength(1);
    const check = of(CHECK).getByTestId('subscriptions.row.login');
    expect(check).toHaveTextContent('Check now');
    fireEvent.click(check);
    expect(onLogin).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ key: CHECK }));
  });

  it('is ordered by every column of the card table, one without a figure or a time last', async () => {
    await show(<Table found={items()} />);
    await screen.findByTestId('list');
    const keys = () => screen.getAllByTestId('list.row').map((node) => node.dataset.key);
    const sort = (column: string) =>
      fireEvent.click(screen.getAllByTestId('list.sort').find((button) => button.dataset.column === column)!);
    sort('name');
    expect(keys()).toEqual([AGAIN, OPEN, USABLE, CHECK, RENEWING, NEW, VIEW, SHARED]);
    // by the word of the state: Check needed, Login being renewed, not measured yet, not usable (two), usable
    // (two), view only
    sort('state');
    expect(keys()).toEqual([CHECK, RENEWING, NEW, AGAIN, OPEN, USABLE, SHARED, VIEW]);
    sort('free');
    expect(keys()).toEqual([VIEW, USABLE, SHARED, CHECK, AGAIN, OPEN, RENEWING, NEW]);
    sort('when');
    expect(keys()).toEqual([CHECK, AGAIN, USABLE, VIEW, SHARED, OPEN, RENEWING, NEW]);
  });

  it('copies the ID of a shared one from its menu, also in a browser that refuses the clipboard', async () => {
    const writeText = vi.fn<(text: string) => Promise<void>>(() => Promise.resolve());
    vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText } });
    try {
      await show(<Table found={items()} />);
      await screen.findByTestId('list');
      const shared = within(screen.getAllByTestId('list.row').find((node) => node.dataset.key === SHARED)!);
      const copy = () => {
        fireEvent.click(shared.getByTestId('subscriptions.row.actions.more'));
        fireEvent.click(shared.getByTestId('subscriptions.row.copy-id'));
      };
      copy();
      expect(writeText).toHaveBeenLastCalledWith(SHARED);
      writeText.mockRejectedValue(new Error('refused'));
      copy();
      await Promise.resolve();
      expect(writeText).toHaveBeenCalledTimes(2);
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
