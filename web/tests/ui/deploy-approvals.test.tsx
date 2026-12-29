// The first tile of the start page (ADR-849 section 7, ADR-3861, `ui/screens/home/DeployApprovals.tsx`): the hub's
// number of the open deploy requests that wait for the person, read with the smallest page, as the link to their list;
// a dash until the first answer, 0 while none waits, and a failed read said with "Reload". The rows of the list are
// tested with its page (`deploys-screen.test.tsx`).
import { act, cleanup, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { createStore } from '../../src/core/store';
import { putPage } from '../../src/core/store/slices/notifications';
import { I18nProvider } from '../../src/ui/i18n';
import { DeployTile, useDeployEntries } from '../../src/ui/screens/home/DeployApprovals';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { notification } from '../core/notifications/rows';
import { appStandIn } from './app-stand-in';

afterEach(() => cleanup());

const ORG = '0190f000-0000-7000-8000-00000000000a';

const REQUEST = 'ab'.repeat(32);
const TARGET = '0190f000-0000-7000-8000-000000000001';
const ITEM = {
  target: TARGET,
  request: REQUEST,
  wg: '0190f000-0000-7000-8000-0000000000ab',
  category: 'needs_decision',
  reason: 'approval',
  ref: `deploy:${TARGET}:${REQUEST}`,
  link: `/deploy/${TARGET}/${REQUEST}`,
  since: '2026-12-21T09:00:00.000Z',
  not_after: '2026-12-22T09:00:00.000Z',
};
/** The hub's answer to a page of one request while `total` of them wait. */
const page = (total: number) => ({
  items: total === 0 ? [] : [ITEM],
  next_before: total > 1 ? 'c1' : null,
  total,
});

/** An app over a hub that answers `answer`, with the requests it was asked for. */
function hub(answer: () => unknown, locale: 'en' | 'de' = 'en') {
  const asked: string[] = [];
  const client = {
    request: async (_method: string, target: string) => {
      asked.push(target);
      return answer();
    },
  };
  const store = createStore();
  const app = appStandIn({ store, tasks: { store, client, now: () => 0 }, userId: 'me', config: {} });
  const env = { app, credentials: {} as never, origin: 'https://hub.example' };
  const i18n = createI18n(locale);
  const wrapper = ({ children }: { readonly children: ReactNode }) => (
    <AppEnvProvider value={env}>
      <I18nProvider value={i18n}>
        <MemoryRouter>{children}</MemoryRouter>
      </I18nProvider>
    </AppEnvProvider>
  );
  return { wrapper, asked, store };
}

/** The tile over the hub (`hub`). */
function show(answer: () => unknown, locale: 'en' | 'de' = 'en') {
  const { wrapper, asked, store } = hub(answer, locale);
  return { ...render(<DeployTile org={ORG} />, { wrapper }), asked, store };
}

const tile = () => screen.getByTestId('home.deploys');

describe('the tile of the open deploy requests of the user', () => {
  it("shows the hub's number of them and leads to their list, reading no more than one", async () => {
    const { asked } = show(() => page(12), 'de');
    // before the first answer the number is unknown, not zero
    expect(tile()).toHaveTextContent(/^Produktions-Deploys, die auf deine Freigabe warten –$/);
    expect(tile()).toHaveAttribute('data-count', '');
    await waitFor(() => expect(tile()).toHaveAttribute('data-count', '12'));
    expect(tile()).toHaveTextContent(/^Produktions-Deploys, die auf deine Freigabe warten 12$/);
    expect(tile()).toHaveAttribute('href', `/o/${ORG}/deploys`);
    expect(asked).toEqual([`/v1/orgs/${ORG}/deploy-attention?limit=1`]);
    // no request itself: the tile is the only link
    expect(screen.getAllByRole('link')).toEqual([tile()]);
  });

  it('keeps its place with 0 while no request waits', async () => {
    show(() => page(0));
    await waitFor(() => expect(tile()).toHaveAttribute('data-count', '0'));
    expect(tile()).toHaveTextContent(/ 0$/);
    expect(screen.queryByTestId('home.deploys.failed')).toBeNull();
  });

  it('says that there are more than the hub counts', async () => {
    show(() => page(10_001));
    await waitFor(() => expect(tile()).toHaveTextContent(/ more than 10,000$/));
  });

  it('says that a read failed, never that none waits, and reads again on "Reload" and on a new notice', async () => {
    let fail = true;
    const { store, asked } = show(() => {
      if (fail) throw new Error('offline');
      return page(3);
    });
    expect(await screen.findByTestId('home.deploys.failed')).toHaveTextContent(
      /^The deploy requests could not be read: \S/,
    );
    expect(tile()).toHaveTextContent(/–$/);
    fail = false;
    fireEvent.click(screen.getByTestId('home.deploys.reload'));
    await waitFor(() => expect(tile()).toHaveAttribute('data-count', '3'));
    expect(screen.queryByTestId('home.deploys.failed')).toBeNull();
    // a later failed read keeps the last number and says that it is not the newest
    fail = true;
    act(() => putPage(store, [notification('n1'), notification('n2', { kind: 'deploy.attention' })], null));
    expect(await screen.findByTestId('home.deploys.failed')).toBeInTheDocument();
    expect(tile()).toHaveAttribute('data-count', '3');
    expect(asked).toHaveLength(3);
  });

  it('keeps nothing of an answer after it is gone', async () => {
    const waiting: { resolve: (value: unknown) => void; reject: (reason: unknown) => void }[] = [];
    for (const settle of [0, 1]) {
      const { unmount, container } = show(() => new Promise((resolve, reject) => waiting.push({ resolve, reject })));
      await waitFor(() => expect(waiting).toHaveLength(settle + 1));
      unmount();
      if (settle === 0) waiting[0]!.resolve(page(1));
      else waiting[1]!.reject(new Error('late'));
      await act(async () => undefined);
      expect(container).toBeEmptyDOMElement();
    }
  });
});

describe('the read of the open deploy requests', () => {
  it('asks for no further page before the first answer, nor after the last page', async () => {
    let answer: (value: unknown) => void = () => undefined;
    const { wrapper, asked } = hub(() => new Promise((resolve) => (answer = resolve)));
    const wgName = () => 'Core';
    const { result } = renderHook(() => useDeployEntries(ORG, wgName, 50), { wrapper });
    await waitFor(() => expect(asked).toHaveLength(1));
    act(() => result.current.further());
    expect(asked).toHaveLength(1);
    expect(result.current).toMatchObject({ entries: null, loading: false, more: false });
    await act(async () => answer(page(1)));
    await waitFor(() => expect(result.current.entries).toHaveLength(1));
    act(() => result.current.further());
    expect(asked).toHaveLength(1);
    expect(result.current).toMatchObject({ total: 1, loading: false, more: false });
  });
});
