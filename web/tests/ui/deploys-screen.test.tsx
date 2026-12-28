// Every open deploy request of the user on the sub-page `/o/:org/deploys` (ADR-849 section 7, `DeploysScreen.tsx`):
// the full list in the shared shell and windowed list, each row with its workgroup and the link to its approval page;
// the empty sentence while none waits, a failed read (also an answer of another form) in the shared calm read state
// with "Reload", above the rows of the last good read when there are some, and a
// neutral workgroup name while the organization is not read yet. A page that shows another list as a whole leads there by
// one link with the hub's number (`DeployApprovalsLink`).
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, describe, expect, it } from 'vitest';
import { DEPLOYS_COUNTED } from '../../src/core/deploy/attention';
import { createI18n } from '../../src/core/i18n';
import { createStore } from '../../src/core/store';
import { putPage } from '../../src/core/store/slices/notifications';
import type { Store } from '../../src/core/store/store';
import { I18nProvider } from '../../src/ui/i18n';
import { DeployApprovalsLink } from '../../src/ui/screens/home/DeployApprovals';
import { DeploysScreen } from '../../src/ui/screens/home/DeploysScreen';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { notification } from '../core/notifications/rows';
import { taskWorld } from '../core/tasks/world';
import { appStandIn } from './app-stand-in';
import { readOn, toEnd } from './reach';

afterEach(() => cleanup());

const WG = '0190f000-0000-7000-8000-0000000000ab';
const T1 = '0190f000-0000-7000-8000-0000000000d1';
const R1 = 'ab'.repeat(32);
const ITEM = {
  target: T1,
  request: R1,
  wg: WG,
  category: 'needs_decision',
  reason: 'approval',
  ref: `deploy:${T1}:${R1}`,
  link: `/deploy/${T1}/${R1}`,
  since: '2026-12-21T09:00:00.000Z',
  not_after: '2026-12-22T09:00:00.000Z',
};

function mount(
  store: Store,
  org: string,
  items: readonly unknown[],
  element: ReactNode,
  path: string,
  request: (method: string, target: string) => Promise<unknown> = () =>
    Promise.resolve({ items, next_before: null, total: items.length }),
) {
  const client = { request };
  const app = appStandIn({ store, tasks: { store, client, now: () => 0 }, userId: 'me', config: {} });
  const router = createMemoryRouter([{ path, element }], { initialEntries: [path.replace(':org', org)] });
  render(
    <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n('en')}>
        <RouterProvider router={router} />
      </I18nProvider>
    </AppEnvProvider>,
  );
}

describe('the sub-page of the open deploy requests', () => {
  it('lists every request with its workgroup and approval page', async () => {
    const t = await taskWorld();
    mount(t.store, t.org, [ITEM], <DeploysScreen />, '/o/:org/deploys');
    await waitFor(() => expect(screen.getByTestId('home.deploys.open')).toHaveAttribute('href', ITEM.link));
    expect(screen.getByTestId('home.deploys.page')).toBeVisible();
  });

  it('says so while none waits, and names a workgroup neutrally before the organization is read', async () => {
    mount(createStore(), '0190f000-0000-7000-8000-00000000000a', [], <DeploysScreen />, '/o/:org/deploys');
    await waitFor(() => expect(screen.getByText('No production deploy waits for your approval.')).toBeVisible());
    cleanup();
    mount(createStore(), '0190f000-0000-7000-8000-00000000000a', [ITEM], <DeploysScreen />, '/o/:org/deploys');
    await waitFor(() => expect(screen.getByText('Workgroup “a workgroup”')).toBeVisible());
  });

  it('says that a failed first read failed with its reason, never that none waits, and reads again on "Reload"', async () => {
    let fail = true;
    const request = () =>
      fail ? Promise.reject(new Error('offline')) : Promise.resolve({ items: [ITEM], next_before: null, total: 1 });
    mount(createStore(), '0190f000-0000-7000-8000-00000000000a', [], <DeploysScreen />, '/o/:org/deploys', request);
    expect(await screen.findByTestId('home.deploys.failed')).toHaveTextContent(
      /^The deploy requests could not be read: \S/,
    );
    expect(screen.queryByText('No production deploy waits for your approval.')).toBeNull();
    fail = false;
    fireEvent.click(screen.getByTestId('home.deploys.reload'));
    await waitFor(() => expect(screen.getByTestId('home.deploys.open')).toHaveAttribute('href', ITEM.link));
    expect(screen.queryByTestId('home.deploys.failed')).toBeNull();
  });

  it('says that an answer of another form failed, never that none waits', async () => {
    const request = () => Promise.resolve({ other: true });
    mount(createStore(), '0190f000-0000-7000-8000-00000000000a', [], <DeploysScreen />, '/o/:org/deploys', request);
    expect(await screen.findByTestId('home.deploys.failed')).toBeVisible();
    expect(screen.queryByText('No production deploy waits for your approval.')).toBeNull();
  });

  it('keeps the rows of the last good read when a read again fails, and says that it failed', async () => {
    const store = createStore();
    let fail = false;
    const request = () =>
      fail ? Promise.reject(new Error('offline')) : Promise.resolve({ items: [ITEM], next_before: null, total: 1 });
    mount(store, '0190f000-0000-7000-8000-00000000000a', [], <DeploysScreen />, '/o/:org/deploys', request);
    await waitFor(() => expect(screen.getByTestId('home.deploys.open')).toHaveAttribute('href', ITEM.link));
    fail = true;
    // a new deploy.attention notice reads the list again
    act(() => putPage(store, [notification('n1', { kind: 'deploy.attention' })], null));
    expect(await screen.findByTestId('home.deploys.failed')).toBeVisible();
    expect(screen.getByTestId('home.deploys.open')).toHaveAttribute('href', ITEM.link);
    expect(screen.queryByText('No production deploy waits for your approval.')).toBeNull();
  });

  it('never shows the rows of the previous organization as those of the next one, pending or failed', async () => {
    const A = '0190f000-0000-7000-8000-00000000000a';
    const B = '0190f000-0000-7000-8000-00000000000b';
    let answerB: { resolve: (value: unknown) => void; reject: (reason: unknown) => void } | null = null;
    const client = {
      request: (_method: string, target: string) =>
        target.includes(A)
          ? Promise.resolve({ items: [ITEM], next_before: null, total: 1 })
          : new Promise((resolve, reject) => (answerB = { resolve, reject })),
    };
    const store = createStore();
    const app = appStandIn({ store, tasks: { store, client, now: () => 0 }, userId: 'me', config: {} });
    const router = createMemoryRouter([{ path: '/o/:org/deploys', element: <DeploysScreen /> }], {
      initialEntries: [`/o/${A}/deploys`],
    });
    render(
      <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
        <I18nProvider value={createI18n('en')}>
          <RouterProvider router={router} />
        </I18nProvider>
      </AppEnvProvider>,
    );
    await waitFor(() => expect(screen.getByTestId('home.deploys.open')).toHaveAttribute('href', ITEM.link));
    // the same screen stays for the next organization: while its read is pending, no row of the previous one
    await act(() => router.navigate(`/o/${B}/deploys`));
    await waitFor(() => expect(answerB).not.toBeNull());
    expect(screen.queryByTestId('home.deploys.open')).toBeNull();
    // its read fails: the failure, and still no row of the previous organization
    act(() => answerB!.reject(new Error('offline')));
    expect(await screen.findByTestId('home.deploys.failed')).toBeVisible();
    expect(screen.queryByTestId('home.deploys.open')).toBeNull();
    expect(screen.queryByText('No production deploy waits for your approval.')).toBeNull();
  });

  it('reads every page before it orders the requests by workgroup', async () => {
    const asked: string[] = [];
    const request = (_method: string, target: string) => {
      asked.push(target.split('?')[1]!);
      const second = target.includes('before=');
      const id = T1.slice(0, -2) + (second ? '02' : '01');
      const item = { ...ITEM, target: id, ref: `deploy:${id}:${R1}`, link: `/deploy/${id}/${R1}` };
      return Promise.resolve({ items: [item], next_before: second ? null : 'c1', total: 2 });
    };
    mount(createStore(), '0190f000-0000-7000-8000-00000000000a', [], <DeploysScreen />, '/o/:org/deploys', request);
    await screen.findByTestId('home.deploys.open');
    expect(asked).toEqual(['limit=50']);
    fireEvent.change(screen.getByTestId('home.deploys.page.sort'), { target: { value: 'workgroup' } });
    await waitFor(() => expect(screen.getAllByTestId('home.deploys.open')).toHaveLength(2));
    expect(asked).toEqual(['limit=50', 'limit=50&before=c1']);
  });

  it('reads the next page as the list is scrolled, and again to where it stands after a new notice', async () => {
    const at = (n: number) => {
      const target = T1.slice(0, -2) + n.toString(16).padStart(2, '0');
      return { ...ITEM, target, ref: `deploy:${target}:${R1}`, link: `/deploy/${target}/${R1}` };
    };
    const asked: string[] = [];
    const request = (_method: string, target: string) => {
      asked.push(target.split('?')[1]!);
      const second = target.includes('before=');
      const items = Array.from({ length: second ? 2 : 50 }, (_, index) => at(index + (second ? 50 : 0)));
      return Promise.resolve({ items, next_before: second ? null : 'c1', total: 52 });
    };
    const store = createStore();
    mount(store, '0190f000-0000-7000-8000-00000000000a', [], <DeploysScreen />, '/o/:org/deploys', request);
    await waitFor(() => expect(screen.getAllByTestId('home.deploys.open').length).toBeGreaterThan(0));
    expect(asked).toEqual(['limit=50']);
    toEnd('home.deploys.page.rows');
    readOn('home.deploys.page.rows');
    await waitFor(() => expect(asked).toEqual(['limit=50', 'limit=50&before=c1']));
    await waitFor(() => expect(screen.getByTestId('home.deploys.page.rows')).toHaveAttribute('data-total', '52'));
    act(() => putPage(store, [notification('n1', { kind: 'deploy.attention' })], null));
    await waitFor(() => expect(asked).toHaveLength(4));
    expect(asked.slice(2)).toEqual(['limit=50', 'limit=50&before=c1']);
    await waitFor(() => expect(screen.getByTestId('home.deploys.page.rows')).toHaveAttribute('data-total', '52'));
  });

  it("leads to the full list with the hub's number, and shows nothing while no request waits", async () => {
    const org = '0190f000-0000-7000-8000-00000000000a';
    const asked: string[] = [];
    const page = (total: number) =>
      mount(createStore(), org, [], <DeployApprovalsLink org={org} testId="way" />, '/o/:org', (_method, target) => {
        asked.push(target);
        return Promise.resolve({ items: total === 0 ? [] : [ITEM], next_before: total > 1 ? 'c1' : null, total });
      });
    page(1);
    const way = await screen.findByTestId('way');
    expect(way).toHaveTextContent(/^Production deploys waiting for your approval \(1\)$/);
    expect(way).toHaveAttribute('href', '/o/0190f000-0000-7000-8000-00000000000a/deploys');
    // only the number is wanted: one entry is read, whatever waits
    expect(asked).toEqual([`/v1/orgs/${org}/deploy-attention?limit=1`]);
    cleanup();
    page(DEPLOYS_COUNTED + 1);
    expect(await screen.findByTestId('way')).toHaveTextContent('(more than 10,000)');
    cleanup();
    page(0);
    await waitFor(() => expect(asked).toHaveLength(3));
    await act(async () => undefined);
    expect(screen.queryByTestId('way')).toBeNull();
  });
});
