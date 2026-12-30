// U-WEB-ui-repo-pulls: the open pull requests of one repository (`/o/:org/pulls/repos/:owner/:name`,
// `ui/screens/open-pulls/RepoPullsScreen.tsx`) in jsdom against the core task world and a fake hub, beside the walk
// through its pages in `open-pulls.test.tsx`: the browser's back to fewer pages, the order by the last change and the
// search over rows whose time or author GitHub does not name; and the landing page's former "people" link while the
// organization is not verified yet.
import { act, cleanup, fireEvent, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { OpenPullsScreen, repoPullsPath } from '../../src/ui/screens/open-pulls/OpenPullsScreen';
import { RepoPullsScreen } from '../../src/ui/screens/open-pulls/RepoPullsScreen';
import { taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';
import { readOn, toEnd } from './reach';

const PAGES = [
  { path: '/o/:org/pulls', element: <OpenPullsScreen /> },
  { path: '/o/:org/pulls/repos/:owner/:name', element: <RepoPullsScreen /> },
  { path: '/o/:org/w/:wg/pulls', element: <p data-testid="wg-pulls">workgroup</p> },
];

/** One pull request of `GET /v1/orgs/{org}/pulls/open-list` as the hub answers it. */
const openPull = (number: number, extra: Record<string, unknown> = {}) => ({
  number,
  title: `Change ${number}`,
  author: 'someone',
  draft: false,
  base: 'develop',
  release: false,
  created_at: '2026-12-19T10:00:00.000Z',
  updated_at: '2026-12-19T11:00:00.000Z',
  ignored: false,
  ...extra,
});

/** Serves the pages of `example-org/app` and answers the numbers each read asked to read after. */
function serve(t: TaskWorld, page: (after: number | null) => { pulls: unknown[]; next: number | null; open: number }) {
  const reads: (number | null)[] = [];
  t.client.on(`GET /v1/orgs/${t.org}/pulls/open-list`, (_body: unknown, target: string) => {
    const value = new URL(target, 'https://hub.example').searchParams.get('after');
    const after = value === null ? null : Number(value);
    reads.push(after);
    const { next, ...answer } = page(after);
    return { repo: 'example-org/app', ...answer, more: next !== null, next, counted_at: null };
  });
  return reads;
}

const numbers = () => screen.getAllByTestId('open-pulls.repo.row').map((row) => row.dataset.number);

afterEach(cleanup);

describe('the open pull requests of one repository', () => {
  it("reads the first page again when the browser's back asks for fewer pages", async () => {
    const t = await taskWorld();
    const reads = serve(t, (after) =>
      after === null
        ? { open: 55, pulls: Array.from({ length: 50 }, (_, index) => openPull(55 - index)), next: 6 }
        : { open: 55, pulls: Array.from({ length: 5 }, (_, index) => openPull(5 - index)), next: null },
    );
    const path = `/o/${t.org}/pulls/repos/example-org/app`;
    const { router } = mount(t, PAGES, path);
    const total = () => screen.getByTestId('open-pulls.repo.rows').getAttribute('data-total');
    await waitFor(() => expect(total()).toBe('50'));
    toEnd('open-pulls.repo.rows');
    readOn('open-pulls.repo.rows');
    await waitFor(() => expect(total()).toBe('55'));
    expect(reads).toEqual([null, 6]);
    await act(() => router.navigate(path));
    await waitFor(() => expect(total()).toBe('50'));
    // the first page alone: the rows of the second are gone, not read
    expect(reads).toEqual([null, 6, null]);
  });

  it('orders by the last change with the unknown ones last, and finds a pull request without an author', async () => {
    const t = await taskWorld();
    serve(t, () => ({
      open: 3,
      pulls: [
        openPull(9, { updated_at: null }),
        openPull(8, { updated_at: '2026-12-19T11:00:00.000Z', author: null }),
        openPull(7, { updated_at: '2026-12-20T11:00:00.000Z' }),
      ],
      next: null,
    }));
    mount(t, PAGES, `/o/${t.org}/pulls/repos/example-org/app?sort=updated`);
    await waitFor(() => expect(numbers()).toEqual(['7', '8', '9']));
    const search = screen.getByRole('searchbox', { name: 'Search a pull request' });
    fireEvent.change(search, { target: { value: 'someone' } });
    await waitFor(() => expect(numbers()).toEqual(['7', '9']));
    fireEvent.change(search, { target: { value: 'change 8' } });
    await waitFor(() => expect(numbers()).toEqual(['8']));
    expect(screen.queryByTestId('open-pulls.repo.author')).toBeNull();
  });

  it('reads nothing for "Mine" before the signed-in user is known, never everyone\'s pull requests', async () => {
    const t = await taskWorld();
    const reads = serve(t, () => ({ open: 1, pulls: [openPull(1)], next: null }));
    const me = t.store.getState().me.userId;
    act(() => t.store.update('me', (state) => ({ ...state, userId: null })));
    mount(t, PAGES, `/o/${t.org}/pulls/repos/example-org/app?person=mine`);
    expect(await screen.findByTestId('open-pulls.repo')).toBeInTheDocument();
    await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
    expect(reads).toEqual([]);
    act(() => t.store.update('me', (state) => ({ ...state, userId: me })));
    await waitFor(() => expect(numbers()).toEqual(['1']));
    expect(reads).toEqual([null]);
    const asked = t.client.calls.filter((call) => call.target.includes('/pulls/open-list'));
    expect(asked.map((call) => new URL(call.target, 'https://hub.example').searchParams.get('person'))).toEqual([me]);
  });

  it('leads with the one page on to the list of every open pull request with the repository as its filter', async () => {
    const t = await taskWorld();
    act(() =>
      t.store.update('config', (config) => ({
        ...config,
        config: { ...config.config, features: { pulls_one_page: true, pulls_stale_by_person: true } } as never,
      })),
    );
    const reads = serve(t, () => ({ open: 1, pulls: [openPull(1)], next: null }));
    const listed = [...PAGES, { path: '/o/:org/pulls/open', element: <p data-testid="open-list" /> }];
    // `updated` is this page's name of the order the list calls `changed`; every other order has one name
    for (const [sort, there] of [
      ['updated', 'changed'],
      ['oldest', 'oldest'],
    ]) {
      const from = `?person=mine&age=3d&wg=${t.wg}&sort=${sort}#q=some+text`;
      const { router } = mount(t, listed, `/o/${t.org}/pulls/repos/example-org/app${from}`);
      await screen.findByTestId('open-list');
      const { pathname, search, hash } = router.state.location;
      expect(pathname).toBe(`/o/${t.org}/pulls/open`);
      const query = Object.fromEntries(new URLSearchParams(search));
      expect(query).toMatchObject({ orepo: 'example-org/app', person: 'mine', wg: t.wg, sort: there });
      // the search text stays in the fragment, which no request carries
      expect(hash).toBe('#q=some+text');
      cleanup();
    }
    expect(reads).toEqual([]);
  });

  it('names the address of a repository for either form of the list, and none without an owner', () => {
    expect(repoPullsPath('o', 'example-org/app', 'mine', '3d', '')).toBe(
      '/o/o/pulls/repos/example-org/app?person=mine&age=3d',
    );
    // the workgroup a person's pull requests are of goes along on either way
    expect(repoPullsPath('o', 'example-org/app', 'mine', '', 'a-wg')).toBe(
      '/o/o/pulls/repos/example-org/app?person=mine&wg=a-wg',
    );
    expect(repoPullsPath('o', 'example-org/app', '', '', 'a-wg', true)).toBe(
      '/o/o/pulls/open?wg=a-wg&orepo=example-org%2Fapp',
    );
    expect(repoPullsPath('o', 'app', '', '', '', true)).toBeNull();
  });
});

describe('the former "people" link of the landing page', () => {
  it('waits for the verified organization before it leads to the workgroup, and reads nothing meanwhile', async () => {
    const t = await taskWorld();
    const { router } = mount(t, PAGES, '/o/example-other-org/pulls?people=1');
    expect(await screen.findByTestId('open-pulls.redirecting')).toBeInTheDocument();
    expect(router.state.location.pathname).toBe('/o/example-other-org/pulls');
    expect(screen.queryByTestId('wg-pulls')).toBeNull();
    expect(t.client.calls.filter((call) => call.target.includes('/pulls/'))).toEqual([]);
  });
});
