// The open deploy requests of the user as a calm overview (ADR-849 section 7, `ui/screens/home/DeployApprovals.tsx`,
// REVIEW.md "Calm pages"): at most the first ten rows, each with its times as `TimeLabel`s and the link to its approval
// page, and "Show all {n}" to the one sub-page of the full list; nothing while no request waits.
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { createStore } from '../../src/core/store';
import { I18nProvider } from '../../src/ui/i18n';
import { DeployApprovalList } from '../../src/ui/screens/home/DeployApprovals';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { appStandIn } from './app-stand-in';

afterEach(() => cleanup());

const ORG = '0190f000-0000-7000-8000-00000000000a';
const WG = '0190f000-0000-7000-8000-0000000000ab';

const target = (index: number) => `0190f000-0000-7000-8000-${index.toString(16).padStart(12, '0')}`;
const item = (index: number) => {
  const request = index.toString(16).padStart(2, '0').repeat(32);
  return {
    target: target(index + 1),
    request,
    wg: WG,
    category: 'needs_decision',
    reason: 'approval',
    ref: `deploy:${target(index + 1)}:${request}`,
    link: `/deploy/${target(index + 1)}/${request}`,
    since: '2026-12-21T09:00:00.000Z',
    not_after: '2026-12-22T09:00:00.000Z',
  };
};

function show(count: number) {
  const items = Array.from({ length: count }, (_, index) => item(index));
  const client = { request: () => Promise.resolve({ items, next_before: null }) };
  const store = createStore();
  const app = appStandIn({ store, tasks: { store, client, now: () => 0 }, userId: 'me', config: {} });
  return render(
    <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n('en')}>
        <MemoryRouter>
          <DeployApprovalList org={ORG} wgName={() => 'Ops'} />
        </MemoryRouter>
      </I18nProvider>
    </AppEnvProvider>,
  );
}

describe('the open deploy requests of the user', () => {
  it('shows at most ten rows with their times and the way to all of them', async () => {
    show(12);
    await waitFor(() => expect(screen.getAllByTestId('home.deploys.list.item')).toHaveLength(10));
    expect(screen.getAllByTestId('home.deploys.since')).toHaveLength(10);
    expect(screen.getAllByTestId('home.deploys.until')).toHaveLength(10);
    expect(screen.getAllByTestId('home.deploys.open')[0]).toHaveAttribute('href', item(0).link);
    const all = screen.getByTestId('home.deploys.show-all');
    expect(all).toHaveAttribute('href', `/o/${ORG}/deploys`);
    expect(all).toHaveAttribute('data-total', '12');
  });

  it('needs no way to all of them while they fit', async () => {
    show(3);
    await waitFor(() => expect(screen.getAllByTestId('home.deploys.list.item')).toHaveLength(3));
    expect(screen.queryByTestId('home.deploys.show-all')).toBeNull();
  });

  it('shows nothing while no request waits', async () => {
    const { container } = show(0);
    await waitFor(() => expect(container).toBeEmptyDOMElement());
  });
});
