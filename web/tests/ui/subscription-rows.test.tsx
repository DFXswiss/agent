// U-WEB-ui-subscriptions (KOR-68, calm pages ADR-796): one subscription as a row of the list `/subscriptions/all`
// (`ListRow`) - one of another owner, whose ID stands only behind "Copy ID" of its menu. The figures come from the hub's
// answer (`answer.ts`); the list with its orders and states is `subscriptions.test.tsx`.
import { fireEvent, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { setPhase } from '../../src/core/store/slices/session';
import type { SubscriptionRow } from '../../src/core/subscriptions/subscriptions';
import { entries, parseSummary } from '../../src/core/subscriptions/summary';
import { ListRow } from '../../src/ui/subscriptions/SubscriptionRows';
import { credWorld } from '../core/credentials/world';
import { account, asked, variant } from '../core/subscriptions/answer';
import { UnfiguredList } from '../../src/ui/subscriptions/UnfiguredList';
import { mount } from './chat-world';

const NOW = Date.UTC(2026, 11, 8, 12);
const SHARED = '0190f000-0000-7000-8000-000000000908';

const row = {
  key: SHARED,
  provider: 'claude',
  source: 'shared',
  ownSessions: false,
  plainLogin: false,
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
  shared: { address: { status: 'found', email: 'shared@example.com' } },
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

it('names a shared one before the figures of an older hub, with its menu and no way to manage it', async () => {
  const t = await credWorld();
  setPhase(t.store, 'unlocked');
  const props = { now: NOW, onLogin: vi.fn(), only: false, query: '', provider: '', category: '' };
  mount(t, [{ path: '/', element: <UnfiguredList rows={[row]} {...props} /> }], '/');
  expect(await screen.findByTestId('subscriptions.unfigured.state')).toHaveTextContent('Not checked yet');
  expect(screen.queryByTestId('subscriptions.unfigured.manage')).toBeNull();
  fireEvent.click(screen.getByTestId('subscriptions.row.actions.more'));
  expect(screen.getByTestId('subscriptions.row.copy-id')).toBeVisible();
});
