// The open deploy requests of the user as a calm overview (ADR-849 section 7, `ui/screens/home/DeployApprovals.tsx`,
// REVIEW.md "Calm pages"): at most the first ten rows, each with its times as `TimeLabel`s and the link to its approval
// page, and "Show all {n}" to the one sub-page of the full list; nothing while no request waits.
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { createStore } from '../../src/core/store';
import { putPage } from '../../src/core/store/slices/notifications';
import { I18nProvider } from '../../src/ui/i18n';
import { DeployApprovalList } from '../../src/ui/screens/home/DeployApprovals';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { notification } from '../core/notifications/rows';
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

const asked: string[] = [];

/** The list of a hub with `count` requests, which answers as many as it is asked for. */
function show(count: number, answer?: () => Promise<unknown>) {
  asked.length = 0;
  const hub = (_method: string, target: string) => {
    asked.push(target);
    const limit = Number(new URLSearchParams(target.split('?')[1]).get('limit'));
    const items = Array.from({ length: Math.min(count, limit) }, (_, index) => item(index));
    return Promise.resolve({ items, next_before: count > limit ? 'c1' : null, total: count });
  };
  const client = { request: answer ?? hub };
  const store = createStore();
  // a notice of a deploy request among other notices: the list reads its requests again on each new one
  putPage(store, [notification('n1'), notification('n2', { kind: 'deploy.attention' })], null);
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
    // ten are shown, so ten are read
    expect(asked).toEqual([`/v1/orgs/${ORG}/deploy-attention?limit=10`]);
  });

  it('needs no way to all of them while they fit', async () => {
    show(3);
    await waitFor(() => expect(screen.getAllByTestId('home.deploys.list.item')).toHaveLength(3));
    expect(screen.queryByTestId('home.deploys.show-all')).toBeNull();
  });

  it('shows nothing when the read fails, and keeps nothing of an answer after it is gone', async () => {
    let failed = false;
    const { container } = show(0, () => {
      failed = true;
      return Promise.reject(new Error('offline'));
    });
    await waitFor(() => expect(failed).toBe(true));
    expect(container).toBeEmptyDOMElement();
    cleanup();
    let answer: (value: unknown) => void = () => undefined;
    const { unmount } = show(0, () => new Promise((resolve) => (answer = resolve)));
    unmount();
    answer({ items: [item(0)], next_before: null, total: 1 });
    let late: (value: unknown) => void = () => undefined;
    const second = show(0, () => new Promise((_resolve, reject) => (late = reject)));
    second.unmount();
    late(new Error('late'));
  });

  it('shows nothing while no request waits', async () => {
    const { container } = show(0);
    await waitFor(() => expect(container).toBeEmptyDOMElement());
  });
});
