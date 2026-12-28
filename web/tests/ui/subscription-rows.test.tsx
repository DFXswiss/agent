// U-WEB-ui-subscriptions (KOR-68, calm pages ADR-796): one subscription as a row of the list `/subscriptions/all`
// (`ListRow`) - one of another owner, whose ID stands only behind "Copy ID" of its menu. The figures come from the hub's
// answer (`answer.ts`); the list with its orders and states is `subscriptions.test.tsx`. And the list of an older hub before
// its figures for a person without an own subscription: with shared ones only, and with none.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { setPhase } from '../../src/core/store/slices/session';
import type { SubscriptionRow } from '../../src/core/subscriptions/subscriptions';
import { entries, parseSummary } from '../../src/core/subscriptions/summary';
import { SubscriptionsAllScreen } from '../../src/ui/screens/subscriptions/SubscriptionsAllScreen';
import { ListRow } from '../../src/ui/subscriptions/SubscriptionRows';
import { manageWorld } from '../core/credentials/manage-hub';
import { credWorld } from '../core/credentials/world';
import { account, asked, SUMMARY, variant } from '../core/subscriptions/answer';
import { mount } from './chat-world';

const NOW = Date.UTC(2026, 11, 8, 12);
const SHARED = '0190f000-0000-7000-8000-000000000908';

const row = {
  key: SHARED,
  provider: 'claude',
  source: 'shared',
  primary: false,
  name: null,
  note: null,
  email: null,
  status: 'measured',
  code: null,
  use: { pool: true, orgs: [] },
  reading: null,
  changedAt: null,
  need: null,
  mailbox: false,
  shared: { address: 'shared@example.com' },
} as unknown as SubscriptionRow;

it('copies the ID of a shared one from its menu, also in a browser that refuses the clipboard', async () => {
  const writeText = vi.fn<(text: string) => Promise<void>>(() => Promise.resolve());
  vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText } });
  try {
    const t = await credWorld();
    setPhase(t.store, 'unlocked');
    const summary = parseSummary(asked(NOW, [], variant(NOW, [account(SHARED, { source: 'shared' })])));
    const entry = entries([row], summary.general!).get(SHARED)!;
    const item = { entry, now: NOW, fable: false, onLogin: vi.fn() };
    mount(t, [{ path: '/', element: <ListRow item={item} /> }], '/');
    const more = await screen.findByTestId('subscriptions.row.actions.more');
    expect(document.body).toHaveTextContent('shared@example.com');
    expect(document.body).not.toHaveTextContent(SHARED);
    const copy = () => {
      fireEvent.click(more);
      fireEvent.click(screen.getByTestId('subscriptions.row.copy-id'));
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

const STATES = [
  { state: 'pending', answer: () => ({ order: { id: 'o1' } }) },
  {
    state: 'failing',
    answer: () => {
      // an answer the page cannot use: a failure the read does not ask again, unlike a 503 (`ordered`)
      throw new HubError('unavailable', 200);
    },
  },
];

/** An older hub whose figures are not there (`answer`) and that lists `shared` for a person without an own one. */
async function olderHub(answer: () => unknown, shared: (org: string) => readonly unknown[]) {
  const { t } = await manageWorld({ older: true });
  const list = t.client.routes.get('GET /v1/me/subscriptions')!;
  t.client.on('GET /v1/me/subscriptions', (sent, target) => ({
    ...(list(sent, target) as Record<string, unknown>),
    shared: shared(t.org),
  }));
  t.client.on(SUMMARY, answer);
  setPhase(t.store, 'unlocked');
  const show = (search = '') =>
    mount(t, [{ path: '/subscriptions/all', element: <SubscriptionsAllScreen /> }], `/subscriptions/all${search}`);
  return { t, show };
}

it.each(STATES)('lists shared ones alone while the figures of an older hub are $state', async ({ answer }) => {
  const id = (n: number) => `0190f000-0000-7000-8000-00000000091${n}`;
  const item = (org: string, n: number, orgs: readonly string[], extra: Record<string, unknown> = {}) => ({
    id: id(n),
    via: { pool: orgs.length === 0, orgs },
    // a row without an address is no row (ADR-1892 section 6e); this one does not open here and names the reason
    address: { sealed: { org_id: org, epoch: 1, sealed: 'not-opening-here' } },
    reading: null,
    ...extra,
  });
  const { show } = await olderHub(answer, (org) => [
    item(org, 1, []),
    item(org, 3, [org]),
    item(org, 2, [org], { provider: 'openai' }),
  ]);
  show();
  const rows = () => screen.queryAllByTestId('subscriptions.unfigured');
  // those of the organization before those of the pool, each by name
  await waitFor(() => expect(rows().map((found) => found.dataset.key)).toEqual([id(2), id(3), id(1)]));
  // an unnamed provider is no choice, and one alone needs none
  expect(screen.queryByLabelText('Provider')).toBeNull();
  const [named, unnamed] = rows();
  expect(named).toHaveTextContent('ChatGPT');
  // this hub names no provider for the others: none is claimed
  expect(unnamed).toHaveTextContent('Provider not reported');
  expect(unnamed).not.toHaveTextContent('Claude');
  const found = within(unnamed!);
  expect(found.getByTestId('subscriptions.unfigured.state')).toHaveTextContent('Not checked yet');
  expect(found.queryByTestId('subscriptions.unfigured.manage')).toBeNull();
  fireEvent.click(found.getByTestId('subscriptions.row.actions.more'));
  expect(found.getByTestId('subscriptions.row.copy-id')).toBeVisible();
  expect(screen.getByTestId('subscriptions.shared.info')).toBeInTheDocument();
  cleanup();
  show('?provider=claude');
  expect(await screen.findByTestId('subscriptions.unfigured.none')).toHaveTextContent(
    'No entry loaded so far matches this selection.',
  );
  expect(rows()).toHaveLength(0);
  cleanup();
  show('?provider=openai');
  await waitFor(() => expect(rows().map((one) => one.dataset.key)).toEqual([id(2)]));
});

it.each(STATES)('says at once that there is none while the figures of an older hub are $state', async (hub) => {
  const { show } = await olderHub(hub.answer, () => []);
  show();
  expect(await screen.findByTestId('subscriptions.empty')).toHaveTextContent('No subscription yet');
  expect(screen.queryByTestId('subscriptions.loading')).toBeNull();
  if (hub.state === 'failing')
    expect(await screen.findByTestId('subscriptions.load-failed')).toHaveAttribute('data-code', 'unavailable');
  expect(screen.getByTestId('subscriptions.empty')).toBeVisible();
});

it.each(STATES)('leaves open whether one waits once a later read of the list fails ($state figures)', async (hub) => {
  const { t, show } = await olderHub(hub.answer, () => []);
  show('?waiting=1');
  expect(await screen.findByTestId('subscriptions.empty')).toBeVisible();
  t.client.on('GET /v1/me/subscriptions', () => {
    throw new HubError('unavailable', 503);
  });
  // a notification reads the list again
  act(() =>
    t.store.update('notifications', (notifications) => ({
      ...notifications,
      rows: {
        ...notifications.rows,
        signal: {
          notification_id: 'signal',
          kind: 'subscription.attention',
          created_at: '2099-01-01T00:00:00.000Z',
        } as never,
      },
    })),
  );
  expect(await screen.findByTestId('subscriptions.all.none')).toHaveTextContent('It is not known right now');
  expect(screen.queryByTestId('subscriptions.empty')).toBeNull();
});
