// U-WEB-ui-open-pulls (ADR-1516, a calm page without exception by the owner's decision of 2026-12-18): the open pull
// request overview in jsdom against the core task world and a fake hub - the landing page `/o/:org/pulls` (the one
// entry "Pull Requests", owner decision of 2026-12-19, whose former addresses lead there) opens
// with its heading and the hub's two summary figures (C14), then at most ten rows of "Organization" / "Repository" /
// "Open pull requests" in the setting's order and "Show all {n}" when the setting names more (C3); a dash where the hub holds no
// count and a zero where it counts none, read again on every live frame `pulls`; a failed read says so with "Reload"
// and shows no row; the sub-page `/o/:org/pulls/repos` holds every row in the shared shell with its search (C4); the page
// `/o/:org/settings/pull-overview` lets an admin save the whole list, names the refused lines and is read-only for a
// member; the core reads refuse an answer outside the contract.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { putEvents } from '../../src/core/store/slices/events';
import { NEXT, STATES } from '../../src/core/repos/openAll';
import {
  loadOpenCounts,
  loadOpenList,
  loadOverviewSetting,
  parseLines,
  parseRepos,
  refusedEntries,
  refusedLines,
} from '../../src/core/repos/openCounts';
import { frames } from '../../src/core/store/slices/repos';
import { navEntries } from '../../src/ui/nav';
import { screenRoutes } from '../../src/ui/router';
import {
  AllOpenPullsScreen,
  FALLBACK_MS,
  FormerAllOpenPulls,
  FormerOpenPulls,
  OpenPullsScreen,
  splitRepo,
} from '../../src/ui/screens/open-pulls/OpenPullsScreen';
import { RepoPullsScreen } from '../../src/ui/screens/open-pulls/RepoPullsScreen';
import { routes as workgroupRoutes } from '../../src/ui/screens/pulls/routes';
import { SAME_RETURN_MS } from '../../src/ui/hooks/useFreshReload';
import { PullOverviewScreen } from '../../src/ui/screens/pull-overview/PullOverviewScreen';
import { taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';
import { explained } from './explained';
import { withoutLazyScreens } from './lazy-screens';
import { readOn, toEnd } from './reach';

// the screens are imported and mounted directly (`PAGES`), and the routes read here are redirects: no lazy screen
withoutLazyScreens();

const COUNTS = {
  repos: [
    { repo: 'example-org/app', open: 1234 },
    { repo: 'example-org/docs', open: 0 },
    { repo: 'example-org/unread', open: null },
  ],
  total: 1234,
  uncounted: 1,
  counted_at: null,
};

/** The setting of `count` repositories, each counted, as the hub answers it. */
function long(count: number) {
  const repos = Array.from({ length: count }, (_, index) => ({ repo: `example-org/r${index}`, open: index }));
  return { repos, total: repos.reduce((sum, repo) => sum + repo.open, 0), uncounted: 0, counted_at: null };
}

const PAGES = [
  { path: '/o/:org/pulls', element: <OpenPullsScreen /> },
  { path: '/o/:org/pulls/repos', element: <AllOpenPullsScreen /> },
  { path: '/o/:org/pulls/repos/:owner/:name', element: <RepoPullsScreen /> },
  { path: '/o/:org/open-pulls', element: <FormerOpenPulls /> },
  { path: '/o/:org/open-pulls/all', element: <FormerAllOpenPulls /> },
  { path: '/o/:org/w/:wg/pulls', element: <p data-testid="wg-pulls">workgroup</p> },
];

/** The hub's answer of `target`: with `limit` the first repositories of the setting and the number of all. */
function limited(target: string, answer: { readonly repos: readonly unknown[] }) {
  const limit = new URL(target, 'https://hub.example').searchParams.get('limit');
  if (limit === null) return answer;
  return { ...answer, repos: answer.repos.slice(0, Number(limit)), repos_total: answer.repos.length };
}

function serveCounts(t: TaskWorld, answer: () => { readonly repos: readonly unknown[] } = () => COUNTS) {
  const state = { reads: 0, fail: false };
  t.client.on(`GET /v1/orgs/${t.org}/pulls/open-counts`, (_body: unknown, target: string) => {
    state.reads += 1;
    if (state.fail) throw new HubError('unavailable', 503);
    return limited(target, answer());
  });
  return state;
}

describe('the page "Open pull requests"', () => {
  it('is the landing page of the one entry "Pull Requests", and the setting a page of "Organization"', () => {
    // one entry: no second navigation entry of pull requests
    expect(navEntries().filter((entry) => entry.id === 'open-pulls')).toEqual([]);
    const page = navEntries().find((entry) => entry.id === 'pulls')!;
    expect([page.to, page.category]).toEqual(['/o/:org/pulls', 'work']);
    expect(page.also).toEqual(
      expect.arrayContaining([
        '/o/:org/pulls/open',
        '/o/:org/pulls/repos',
        '/o/:org/pulls/repos/:owner/:name',
        '/o/:org/open-pulls',
        '/o/:org/open-pulls/all',
        '/o/:org/w/:wg/pulls',
        '/o/:org/pulls/all',
        '/o/:org/pulls/people',
        '/o/:org/pulls/obligations',
      ]),
    );
    const setting = navEntries().find((entry) => entry.id === 'pull-overview')!;
    expect([setting.to, setting.category]).toEqual(['/o/:org/settings/pull-overview', 'org']);
    const paths = screenRoutes().map((route) => route.path);
    for (const path of [
      '/o/:org/pulls',
      '/o/:org/pulls/open',
      '/o/:org/pulls/repos',
      '/o/:org/pulls/repos/:owner/:name',
      '/o/:org/open-pulls',
      '/o/:org/open-pulls/all',
      '/o/:org/w/:wg/pulls',
      '/o/:org/pulls/all',
    ]) {
      expect(paths.filter((found) => found === path)).toHaveLength(1);
    }
    expect(paths).toContain('/o/:org/settings/pull-overview');
  });

  it('opens with its heading and the hub summary, then the table, a dash for a missing count, live', async () => {
    const t = await taskWorld();
    const state = serveCounts(t);
    mount(t, PAGES, `/o/${t.org}/pulls`);
    const table = await screen.findByTestId('open-pulls.table');
    await waitFor(() => expect(within(table).getAllByTestId('open-pulls.table.row')).toHaveLength(3));
    // C14: the heading, then the summary of the hub's two figures as they are (the page sums nothing)
    // the compact heading "<org> · Open pull requests" (or "Open pull requests" while the directory names no org) and the time of the
    // newest Agent API answer beside it
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(/Open pull requests$/);
    expect(screen.getByTestId('open-pulls.read-at')).toHaveTextContent(/^Agent API/);
    expect(screen.getByTestId('open-pulls.read-at.time')).toHaveAttribute('data-variant', 'log');
    expect(screen.getByTestId('open-pulls.read-at.fallback')).toHaveTextContent('every 20 s');
    // the three-column table in its card, the explanation behind the (i) of the heading
    expect(screen.getByTestId('open-pulls.repos')).toContainElement(table);
    expect(screen.getByTestId('open-pulls.info')).toBeInTheDocument();
    expect(screen.getByTestId('open-pulls.overview.figure.total')).toHaveTextContent('1,234');
    expect(screen.getByTestId('open-pulls.overview.figure.uncounted')).toHaveTextContent('1');
    const rows = within(table).getAllByTestId('open-pulls.table.row');
    expect(rows.map((row) => row.dataset.repo)).toEqual(['example-org/app', 'example-org/docs', 'example-org/unread']);
    expect(within(rows[0]!).getByTestId('open-pulls.owner')).toHaveTextContent('example-org');
    expect(within(rows[0]!).getByTestId('open-pulls.name')).toHaveTextContent(/^app$/);
    expect(rows[0]).toHaveTextContent('1,234');
    expect(rows[1]).toHaveTextContent('0');
    expect(within(rows[2]!).getByTestId('open-pulls.absent')).toHaveTextContent('–');
    expect(table).toHaveAttribute('aria-label', 'Open pull requests per repository');
    expect(
      within(table)
        .getAllByRole('columnheader')
        .map((cell) => cell.textContent),
    ).toEqual(['Organization', 'Repository', 'Open pull requests']);
    // the compact page: no sorting, no search card, no filter tile and no further control on the landing page
    expect(screen.queryByTestId('open-pulls.table.sort')).toBeNull();
    expect(screen.queryByRole('search')).toBeNull();
    expect(screen.queryByRole('button', { pressed: false })).toBeNull();
    expect(rows[0]!.className).toContain('md:h-[52px]');
    // three rows: no way to a sub-page, nothing to show beyond them
    expect(screen.queryByTestId('open-pulls.overview.show-all')).toBeNull();
    // the live frame of the org reads again; a newer answer replaces the rows
    const before = state.reads;
    act(() => frames.pulls(t.store, { org_id: t.org }));
    await waitFor(() => expect(state.reads).toBe(before + 1));
    // a failed read shows no row and no figure, never a false zero, and says so with "Reload"; the line of the read
    // time keeps the time of the newest answer, which the alert beside it puts in context
    await waitFor(() => expect(screen.getAllByTestId('open-pulls.table.row')).toHaveLength(3));
    const answered = screen.getByTestId('open-pulls.read-at').getAttribute('data-at');
    state.fail = true;
    act(() => frames.pulls(t.store, { org_id: t.org }));
    const failed = await screen.findByTestId('open-pulls.failed');
    expect(failed).toHaveAttribute('role', 'alert');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(screen.queryAllByTestId('open-pulls.table.row')).toHaveLength(0);
    expect(screen.queryByTestId('open-pulls.overview.figure.total')).toBeNull();
    expect(screen.getByTestId('open-pulls.read-at')).toHaveAttribute('data-at', answered);
    state.fail = false;
    const reads = state.reads;
    fireEvent.click(screen.getByTestId('open-pulls.reload'));
    await waitFor(() => expect(screen.getAllByTestId('open-pulls.table.row')).toHaveLength(3));
    expect(state.reads).toBe(reads + 1);
  });

  it('gives the heading and the history chart the full content column, the table the 680 px column (ADR-3757)', async () => {
    const t = await taskWorld();
    serveCounts(t);
    mount(t, PAGES, `/o/${t.org}/pulls`);
    await screen.findByTestId('open-pulls.table');
    const page = screen.getByTestId('open-pulls');
    const top = screen.getByTestId('open-pulls.top');
    const history = screen.getByTestId('open-pulls.history');
    expect(top).toContainElement(history);
    expect(top).toContainElement(screen.getByRole('heading', { level: 1 }));
    expect(top.parentElement).toBe(page);
    expect(top).toHaveClass('w-full');
    // no maximum width, margin or padding between the chart and the page's content column
    for (let node = history.parentElement; node !== null && node !== page; node = node.parentElement)
      expect(node.className).not.toMatch(/(^|\s)([\w-]+:)*(max-w-|m[xlrse]?-(?!0(\s|$))|p[xlrse]-)/);
    // the 680 px column holds the table and stands apart from the chart, below it
    const column = screen.getByTestId('open-pulls.overview').closest<HTMLElement>('.max-w-\\[680px\\]');
    expect(column).not.toBeNull();
    expect(column).not.toContainElement(history);
    expect(top.contains(column)).toBe(false);
    expect(top.compareDocumentPosition(column!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('says that it reads before the first answer, and a dash for a total the hub does not hold', async () => {
    const t = await taskWorld();
    let release: (() => void) | null = null;
    t.client.on(
      `GET /v1/orgs/${t.org}/pulls/open-counts`,
      () =>
        new Promise((resolve) => {
          release = () =>
            resolve({
              repos: [{ repo: 'example-org/unread', open: null }],
              repos_total: 1,
              total: null,
              uncounted: 1,
              counted_at: null,
            });
        }),
    );
    mount(t, PAGES, `/o/${t.org}/pulls`);
    expect(await screen.findByTestId('open-pulls.loading')).toHaveAttribute('role', 'status');
    await act(async () => {
      release!();
      await Promise.resolve();
    });
    expect(await screen.findByTestId('open-pulls.overview.figure.total')).toHaveTextContent('–');
    expect(screen.getByTestId('open-pulls.overview.figure.uncounted')).toHaveTextContent('1');
    expect(screen.queryByTestId('open-pulls.loading')).toBeNull();
  });

  it('names a setting without a repository instead of an empty table', async () => {
    const t = await taskWorld();
    serveCounts(t, () => ({ repos: [], total: null, uncounted: 0, counted_at: null }));
    mount(t, PAGES, `/o/${t.org}/pulls`);
    expect(await screen.findByTestId('open-pulls.empty')).toHaveTextContent('No repository is set');
    expect(screen.queryByTestId('open-pulls.table')).toBeNull();
  });

  it.each([
    ['answer', true],
    ['failure', false],
  ] as const)(
    'coalesces live frames during a pending read into one follow-up after its %s',
    async (_kind, succeeds) => {
      const t = await taskWorld();
      let release: (() => void) | null = null;
      let calls = 0;
      t.client.on(`GET /v1/orgs/${t.org}/pulls/open-counts`, () => {
        calls += 1;
        if (calls === 1) {
          // the first read waits while the live frames come
          return new Promise((resolve, reject) => {
            release = () =>
              succeeds
                ? resolve({
                    repos: [{ repo: 'example-org/old', open: 1 }],
                    repos_total: 1,
                    total: 1,
                    uncounted: 0,
                    counted_at: null,
                  })
                : reject(new HubError('unavailable', 503));
          });
        }
        return {
          repos: [{ repo: 'example-org/new', open: 2 }],
          repos_total: 1,
          total: 2,
          uncounted: 0,
          counted_at: null,
        };
      });
      mount(t, PAGES, `/o/${t.org}/pulls`);
      await waitFor(() => expect(release).not.toBeNull());
      // frames faster than the answer start no second read beside the running one
      act(() => frames.pulls(t.store, { org_id: t.org }));
      act(() => frames.pulls(t.store, { org_id: t.org }));
      expect(calls).toBe(1);
      await act(async () => {
        release!();
        await Promise.resolve();
      });
      // exactly one follow-up read, whose answer the page shows
      await waitFor(() =>
        expect(screen.getAllByTestId('open-pulls.table.row').map((row) => row.dataset.repo)).toEqual([
          'example-org/new',
        ]),
      );
      expect(calls).toBe(2);
    },
  );

  it('names the org in the heading from the verified directory, and only "Open pull requests" without a name', async () => {
    const t = await taskWorld();
    serveCounts(t);
    mount(t, PAGES, `/o/${t.org}/pulls`);
    await waitFor(() => expect(screen.getAllByTestId('open-pulls.table.row')).toHaveLength(3));
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(/^Open pull requests$/);
    // the name the store already holds; the page itself fetches no profile
    act(() =>
      putEvents(t.store, t.org, [
        {
          org: t.org,
          scopeId: t.org,
          scopeSeq: 100,
          receivedAt: null,
          event: {},
          status: 'verified' as const,
          code: null,
          header: { kind: 'org.profile', ref: '', author: t.me.id, wg: '', id: 'org-name' },
          body: { name: 'Acme' },
        },
      ]),
    );
    await waitFor(() =>
      expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(/^Acme · Open pull requests$/),
    );
    expect(t.client.of(`GET /v1/orgs/${t.org}/pulls/open-counts`)).toHaveLength(1);
  });

  it('starts the read of a new org at once and drops the late answer and the follow-up of the old one', async () => {
    const t = await taskWorld();
    const other = 'example-other-org';
    let release: (() => void) | null = null;
    let oldCalls = 0;
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-counts`, () => {
      oldCalls += 1;
      return new Promise((resolve) => {
        release = () =>
          resolve({
            repos: [{ repo: 'example-org/old', open: 1 }],
            repos_total: 1,
            total: 1,
            uncounted: 0,
            counted_at: null,
          });
      });
    });
    let newCalls = 0;
    t.client.on(`GET /v1/orgs/${other}/pulls/open-counts`, () => {
      newCalls += 1;
      return {
        repos: [{ repo: 'example-org/new', open: 2 }],
        repos_total: 1,
        total: 2,
        uncounted: 0,
        counted_at: null,
      };
    });
    const { router } = mount(t, PAGES, `/o/${t.org}/pulls`);
    await waitFor(() => expect(release).not.toBeNull());
    // a frame of the old org asks for a follow-up while its read runs
    act(() => frames.pulls(t.store, { org_id: t.org }));
    await act(async () => {
      await router.navigate(`/o/${other}/pulls`);
    });
    await waitFor(() => expect(newCalls).toBe(1));
    await waitFor(() =>
      expect(screen.getAllByTestId('open-pulls.table.row').map((row) => row.dataset.repo)).toEqual(['example-org/new']),
    );
    await act(async () => {
      release!();
      await Promise.resolve();
    });
    expect(screen.getAllByTestId('open-pulls.table.row').map((row) => row.dataset.repo)).toEqual(['example-org/new']);
    expect(oldCalls).toBe(1);
  });

  it.each([
    ['answer', true],
    ['failure', false],
  ] as const)('reads nothing more once the page closed during a read, after its %s', async (_kind, succeeds) => {
    const t = await taskWorld();
    let release: (() => void) | null = null;
    let calls = 0;
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-counts`, () => {
      calls += 1;
      return new Promise((resolve, reject) => {
        release = () => (succeeds ? resolve({ ...COUNTS, repos_total: 3 }) : reject(new HubError('unavailable', 503)));
      });
    });
    mount(t, PAGES, `/o/${t.org}/pulls`);
    await waitFor(() => expect(release).not.toBeNull());
    act(() => frames.pulls(t.store, { org_id: t.org }));
    cleanup();
    await act(async () => {
      release!();
      await Promise.resolve();
    });
    expect(calls).toBe(1);
  });

  it('shows the first ten of a long setting and every repository on its sub-page (C3, C4)', async () => {
    const t = await taskWorld();
    serveCounts(t, () => long(50));
    mount(t, PAGES, `/o/${t.org}/pulls`);
    await waitFor(() => expect(screen.getAllByTestId('open-pulls.table.row')).toHaveLength(10));
    expect(screen.getAllByTestId('open-pulls.table.row').map((row) => row.dataset.repo)).toEqual(
      Array.from({ length: 10 }, (_, index) => `example-org/r${index}`),
    );
    expect(screen.getByTestId('open-pulls.overview.figure.total')).toHaveTextContent('1,225');
    const all = screen.getByTestId('open-pulls.overview.show-all');
    expect(all).toHaveTextContent('Show all 50');
    expect(all).toHaveAttribute('href', `/o/${t.org}/pulls/repos`);
    // the landing page asks the hub for ten repositories only
    expect(t.client.calls.filter((call) => /open-counts\?limit=10$/.test(call.target))).toHaveLength(1);
    fireEvent.click(all);
    // the sub-page: the way back, its heading, the number of rows, the search and every repository in its order
    const back = await screen.findByTestId('open-pulls.all.back');
    expect(back).toHaveAttribute('href', `/o/${t.org}/pulls`);
    expect(screen.getByTestId('open-pulls.all')).toHaveAttribute('data-calm-page', 'full-list');
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(
      'All repositories with their open pull requests',
    );
    const shown = () => screen.getAllByTestId('open-pulls.all.row');
    await waitFor(() => expect(shown().length).toBeGreaterThan(10));
    // the one number of the page is the hub's total of the pull requests; it counts no rows
    expect(screen.getByTestId('open-pulls.all.total')).toHaveAttribute('data-total', '1225');
    expect(screen.queryByTestId('open-pulls.all.count')).toBeNull();
    expect(within(shown()[0]!).getByTestId('open-pulls.all.name')).toHaveTextContent(/r0$/);
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search a repository' }), { target: { value: 'r49' } });
    await waitFor(() => expect(shown()).toHaveLength(1));
    expect(within(shown()[0]!).getByTestId('open-pulls.all.owner')).toHaveTextContent(/example-org$/);
    expect(within(shown()[0]!).getByTestId('open-pulls.all.name')).toHaveTextContent(/r49$/);
    expect(within(shown()[0]!).getByTestId('open-pulls.all.open')).toHaveTextContent(/49$/);
  });

  it('finds each of 150 repositories, and names to an admin the ones the hub cannot read with the reason', async () => {
    const t = await taskWorld();
    const unreadable = [
      { name: 'other-org/old', reason: 'archived' },
      { name: 'other-org/closed', reason: 'not_installed' },
      { name: 'other-org/refused', reason: 'forbidden' },
      { name: 'other-org/new', reason: 'a_later_reason' },
    ];
    serveCounts(t, () => ({ ...long(150), unreadable_total: 4, unreadable }));
    mount(t, PAGES, `/o/${t.org}/pulls`);
    await waitFor(() => expect(screen.getAllByTestId('open-pulls.table.row')).toHaveLength(10));
    expect(screen.getByTestId('open-pulls.overview.show-all')).toHaveTextContent('Show all 150');
    // the landing page says how many and leads to the names; no figure counts them
    expect(screen.getByTestId('open-pulls.unreadable')).toHaveTextContent('they are archived: 4.');
    expect(screen.getByTestId('open-pulls.overview.figure.total')).toHaveTextContent('11,175');
    const way = screen.getByTestId('open-pulls.unreadable.link');
    expect(way).toHaveAttribute('href', `/o/${t.org}/pulls/repos`);
    fireEvent.click(way);
    // the one number of that page is the hub's total, which counts none of them either
    expect(await screen.findByTestId('open-pulls.all.total')).toHaveAttribute('data-total', '11175');
    // the page that holds the names leads nowhere for them
    expect(screen.getByTestId('open-pulls.unreadable')).toHaveAttribute('data-total', '4');
    expect(screen.queryByTestId('open-pulls.unreadable.link')).toBeNull();
    const search = (value: string) =>
      fireEvent.change(screen.getByRole('searchbox', { name: 'Search a repository' }), { target: { value } });
    search('r149');
    await waitFor(() => expect(screen.getAllByTestId('open-pulls.all.row')).toHaveLength(1));
    expect(screen.getByTestId('open-pulls.all.open')).toHaveTextContent(/149$/);
    search('other-org/');
    await waitFor(() => expect(screen.getAllByTestId('open-pulls.all.row')).toHaveLength(4));
    expect(
      screen.getAllByTestId('open-pulls.all.unreadable').map((reason) => [reason.dataset.reason, reason.textContent]),
    ).toEqual([
      ['archived', 'not counted: archived on GitHub'],
      ['not_installed', "read failed: the hub's GitHub App is not installed on this repository"],
      ['forbidden', "read failed: GitHub refuses the hub's GitHub App access to this repository"],
      ['a_later_reason', 'read failed'],
    ]);
    // it has no list of its own: a name, no link, no count
    const line = screen.getAllByTestId('open-pulls.all.row')[0]!;
    expect(within(line).getByTestId('open-pulls.all.name')).toHaveTextContent('Repository: old');
    expect(within(line).queryByRole('link')).toBeNull();
    expect(within(line).queryByTestId('open-pulls.all.open')).toBeNull();
  });

  it('tells a member only how many repositories the hub cannot read, and nothing when it reads them all', async () => {
    const t = await taskWorld();
    let total = 2;
    serveCounts(t, () => ({ ...COUNTS, unreadable_total: total, unreadable: null }));
    mount(t, PAGES, `/o/${t.org}/pulls`);
    expect(await screen.findByTestId('open-pulls.unreadable')).toHaveAttribute('data-total', '2');
    expect(screen.queryByTestId('open-pulls.unreadable.link')).toBeNull();
    total = 0;
    act(() => frames.pulls(t.store, { org_id: t.org }));
    await waitFor(() => expect(screen.queryByTestId('open-pulls.unreadable')).toBeNull());
    expect(screen.getAllByTestId('open-pulls.table.row')).toHaveLength(3);
  });

  it('says how many repositories the hub has not read completely yet, beside the ones it cannot read', async () => {
    const t = await taskWorld();
    let more: Record<string, unknown> = { unreadable_total: 1, unreadable: null, pending_total: 3, pending: null };
    serveCounts(t, () => ({ ...COUNTS, ...more }));
    mount(t, PAGES, `/o/${t.org}/pulls`);
    expect(await screen.findByTestId('open-pulls.pending')).toHaveTextContent(
      'Repositories in no figure yet, because the hub has not read them completely: 3.',
    );
    expect(screen.getByTestId('open-pulls.unreadable')).toHaveAttribute('data-total', '1');
    // a member gets the number alone: no way to names the hub does not tell
    expect(screen.queryByTestId('open-pulls.pending.link')).toBeNull();
    // it stands alone as well, and a hub from before the field says nothing
    more = { unreadable_total: 0, unreadable: null, pending_total: 2, pending: null };
    act(() => frames.pulls(t.store, { org_id: t.org }));
    await waitFor(() => expect(screen.queryByTestId('open-pulls.unreadable')).toBeNull());
    expect(screen.getByTestId('open-pulls.pending')).toHaveAttribute('data-total', '2');
    more = {};
    act(() => frames.pulls(t.store, { org_id: t.org }));
    await waitFor(() => expect(screen.queryByTestId('open-pulls.pending')).toBeNull());
  });

  it('names to an admin each repository the hub has not read completely yet, with the reason', async () => {
    // Review of #4518: the client dropped the hub's `pending`, so an admin got the number and no name
    const t = await taskWorld();
    const pending = [
      { name: 'other-org/first', reason: 'not_read_yet' },
      { name: 'other-org/broken', reason: 'read_failing' },
      { name: 'other-org/held', reason: 'budget_pause' },
      { name: 'other-org/later', reason: 'a_later_reason' },
    ];
    const unreadable = [{ name: 'other-org/old', reason: 'archived' }];
    serveCounts(t, () => ({ ...COUNTS, unreadable_total: 1, unreadable, pending_total: 4, pending }));
    mount(t, PAGES, `/o/${t.org}/pulls`);
    const way = await screen.findByTestId('open-pulls.pending.link');
    expect(way).toHaveAttribute('href', `/o/${t.org}/pulls/repos`);
    expect(screen.getByTestId('open-pulls.pending')).toHaveAttribute('data-total', '4');
    fireEvent.click(way);
    await waitFor(() => expect(screen.getAllByTestId('open-pulls.all.pending')).toHaveLength(4));
    expect(
      screen.getAllByTestId('open-pulls.all.pending').map((reason) => [reason.dataset.reason, reason.textContent]),
    ).toEqual([
      ['not_read_yet', 'not counted yet: the hub is reading its open pull requests for the first time'],
      ['read_failing', "not counted yet: the hub's newest try to read it failed, and it tries again by itself"],
      ['budget_pause', "not counted yet: the hub waits for GitHub's rate limit and reads it afterwards"],
      ['a_later_reason', 'not counted yet: the hub is reading its open pull requests for the first time'],
    ]);
    // after the counted ones and the one the hub cannot read; a name, no link, no count
    const lines = screen.getAllByTestId('open-pulls.all.row');
    const line = lines[lines.length - 4]!;
    expect(within(lines[lines.length - 5]!).getByTestId('open-pulls.all.unreadable')).toBeInTheDocument();
    expect(within(line).getByTestId('open-pulls.all.name')).toHaveTextContent('Repository: first');
    expect(within(line).queryByRole('link')).toBeNull();
    expect(within(line).queryByTestId('open-pulls.all.open')).toBeNull();
    // the page that holds the names leads nowhere for them
    expect(screen.queryByTestId('open-pulls.pending.link')).toBeNull();
  });

  it('shows the organization and the repository apart for mixed owners, keeping the full identifier', async () => {
    const t = await taskWorld();
    const mixed = {
      repos: [
        { repo: 'DFXswiss/Agent', open: 7 },
        { repo: 'example-org/app', open: 0 },
        { repo: 'Other-Org/web.site', open: null },
      ],
      total: 7,
      uncounted: 1,
      counted_at: null,
    };
    serveCounts(t, () => mixed);
    const { router } = mount(t, PAGES, `/o/${t.org}/pulls`);
    const table = await screen.findByTestId('open-pulls.table');
    await waitFor(() => expect(within(table).getAllByTestId('open-pulls.table.row')).toHaveLength(3));
    const rows = within(table).getAllByTestId('open-pulls.table.row');
    // the identity of a row stays the full `owner/name` in the hub's casing
    expect(rows.map((row) => row.dataset.repo)).toEqual(['DFXswiss/Agent', 'example-org/app', 'Other-Org/web.site']);
    const parts = (row: HTMLElement) => [
      within(row)
        .getByTestId('open-pulls.owner')
        .textContent?.replace(/^Organization: /, ''),
      within(row).getByTestId('open-pulls.name').textContent,
    ];
    expect(rows.map(parts)).toEqual([
      ['DFXswiss', 'Agent'],
      ['example-org', 'app'],
      ['Other-Org', 'web.site'],
    ]);
    // the cells in the order of the columns: organization, repository, then the count at the end, a zero a zero and
    // an unknown count a dash
    expect(
      within(rows[0]!)
        .getAllByTestId('open-pulls.table.cell')
        .map((cell) => cell.dataset.column),
    ).toEqual(['owner', 'repo', 'open']);
    const count = (row: HTMLElement) => within(row).getAllByTestId('open-pulls.table.cell')[2]!;
    expect(count(rows[0]!)).toHaveAttribute('data-kind', 'num');
    expect(count(rows[0]!)).toHaveTextContent(/7$/);
    expect(count(rows[1]!)).toHaveTextContent(/0$/);
    expect(within(count(rows[2]!)).getByTestId('open-pulls.absent')).toHaveTextContent('–');
    // the phone's labels name each cell for a screen reader where the head row is hidden
    expect(within(count(rows[0]!)).getByText('Open pull requests:', { exact: false })).toHaveClass(
      'sr-only',
      'md:hidden',
    );
    // each repository is the link to its open pull requests inside the Agent, named by its full identifier
    expect(
      within(table)
        .getAllByRole('link')
        .map((link) => link.getAttribute('href')),
    ).toEqual([
      `/o/${t.org}/pulls/repos/DFXswiss/Agent`,
      `/o/${t.org}/pulls/repos/example-org/app`,
      `/o/${t.org}/pulls/repos/Other-Org/web.site`,
    ]);
    expect(within(table).getByRole('link', { name: 'Open pull requests of DFXswiss/Agent' })).toBeInTheDocument();
    // the sub-page: the same three parts, and the search over the full identifier, across the slash
    await act(async () => {
      await router.navigate(`/o/${t.org}/pulls/repos`);
    });
    await waitFor(() => expect(screen.getAllByTestId('open-pulls.all.row')).toHaveLength(3));
    const line = screen.getAllByTestId('open-pulls.all.row')[0]!;
    expect(within(line).getByTestId('open-pulls.all.owner')).toHaveTextContent('Organization: DFXswiss');
    expect(within(line).getByTestId('open-pulls.all.name')).toHaveTextContent('Repository: Agent');
    expect(within(line).getByTestId('open-pulls.all.open')).toHaveTextContent('Open pull requests: 7');
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search a repository' }), {
      target: { value: 'other-org/web' },
    });
    // the row's identity is the full `owner/name` on the shared list's item around the row
    const repoOf = (row: HTMLElement) => row.closest('[data-repo]')?.getAttribute('data-repo');
    await waitFor(() =>
      expect(screen.getAllByTestId('open-pulls.all.row').map(repoOf)).toEqual(['Other-Org/web.site']),
    );
  });

  it('splits an identifier only at its first slash and keeps one without an owner whole', () => {
    expect(splitRepo('DFXswiss/agent')).toEqual({ owner: 'DFXswiss', name: 'agent' });
    expect(splitRepo('a/b/c')).toEqual({ owner: 'a', name: 'b/c' });
    expect(splitRepo('noslash')).toEqual({ owner: '', name: 'noslash' });
    expect(splitRepo('/x')).toEqual({ owner: '', name: '/x' });
    expect(splitRepo('x/')).toEqual({ owner: '', name: 'x/' });
  });

  it('names a repository without an owner as plain text on both pages, because it has no page of its own', async () => {
    const t = await taskWorld();
    serveCounts(t, () => ({ repos: [{ repo: 'noslash', open: 2 }], total: 2, uncounted: 0, counted_at: null }));
    const { router } = mount(t, PAGES, `/o/${t.org}/pulls`);
    const table = await screen.findByTestId('open-pulls.table');
    expect(within(table).getByTestId('open-pulls.name')).toHaveTextContent(/^noslash$/);
    expect(within(table).queryAllByRole('link')).toEqual([]);
    await act(async () => {
      await router.navigate(`/o/${t.org}/pulls/repos`);
    });
    const line = await screen.findByTestId('open-pulls.all.row');
    expect(within(line).getByTestId('open-pulls.all.link')).toHaveTextContent(/^noslash$/);
    expect(within(line).queryAllByRole('link')).toEqual([]);
  });

  it('shows a dash on the sub-page where the hub holds no count, and the failure of its read', async () => {
    const t = await taskWorld();
    const state = serveCounts(t);
    mount(t, PAGES, `/o/${t.org}/pulls/repos`);
    await waitFor(() => expect(screen.getAllByTestId('open-pulls.all.row')).toHaveLength(3));
    const unread = screen.getAllByTestId('open-pulls.all.row')[2]!;
    expect(unread.closest('[data-repo]')).toHaveAttribute('data-repo', 'example-org/unread');
    expect(within(unread).getByTestId('open-pulls.all.name')).toHaveTextContent(/unread$/);
    expect(within(unread).getByTestId('open-pulls.absent')).toHaveTextContent('–');
    state.fail = true;
    act(() => frames.pulls(t.store, { org_id: t.org }));
    expect(await screen.findByTestId('open-pulls.failed')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.queryAllByTestId('open-pulls.all.row')).toHaveLength(0);
  });
});

describe('the fallback read of "Open pull requests"', () => {
  let hidden = false;
  beforeEach(() => {
    hidden = false;
    Object.defineProperty(document, 'visibilityState', {
      configurable: true,
      get: () => (hidden ? 'hidden' : 'visible'),
    });
  });
  afterEach(() => {
    delete (document as { visibilityState?: unknown }).visibilityState;
    vi.restoreAllMocks();
  });

  const visibility = (to: 'hidden' | 'visible') =>
    act(() => {
      hidden = to === 'hidden';
      document.dispatchEvent(new Event('visibilitychange'));
    });
  const focus = () => act(() => void window.dispatchEvent(new Event('focus')));
  /** One turn of the fallback interval of every read of the page: the counts and their course have one each. */
  const ticksOf = (intervals: { readonly mock: { readonly calls: readonly (readonly unknown[])[] } }) => {
    const ticks = intervals.mock.calls.filter(([, ms]) => ms === FALLBACK_MS).map(([tick]) => tick as () => void);
    expect(ticks.length).toBeGreaterThan(0);
    return () => ticks.forEach((tick) => tick());
  };
  /** Lets every read that started answer and every follow-up start, so a count after it is exact. */
  const settle = () =>
    act(async () => {
      for (let round = 0; round < 5; round += 1) await new Promise((resolve) => setTimeout(resolve, 0));
    });

  it('reads through the shared fresh reload every 20 s, on focus and when visible again, never hidden', async () => {
    // the page's interval, taken from the shared hook instead of waiting for it
    const intervals = vi.spyOn(window, 'setInterval');
    const t = await taskWorld();
    const state = serveCounts(t);
    mount(t, PAGES, `/o/${t.org}/pulls`);
    await waitFor(() => expect(screen.getAllByTestId('open-pulls.table.row')).toHaveLength(3));
    expect(state.reads).toBe(1);
    const tick = ticksOf(intervals);
    act(() => tick());
    await settle();
    expect(state.reads).toBe(2);
    // hidden: neither the interval, the change nor a focus reads
    visibility('hidden');
    act(() => tick());
    focus();
    await settle();
    expect(state.reads).toBe(2);
    // back to the tab: the browser fires the change of visibility and then the focus, one read for both
    const start = Date.now();
    const clock = vi.spyOn(Date, 'now').mockReturnValue(start);
    visibility('visible');
    focus();
    await settle();
    expect(state.reads).toBe(3);
    // a later focus of the window: exactly one read
    clock.mockReturnValue(start + SAME_RETURN_MS);
    focus();
    await settle();
    expect(state.reads).toBe(4);
    expect(screen.getAllByTestId('open-pulls.table.row')).toHaveLength(3);
  });

  it('adds no read beside a read that still runs, and one follow-up after it', async () => {
    const intervals = vi.spyOn(window, 'setInterval');
    const t = await taskWorld();
    let release: (() => void) | null = null;
    let calls = 0;
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-counts`, () => {
      calls += 1;
      const answer = { ...COUNTS, repos_total: 3 };
      if (calls > 1) return answer;
      return new Promise((resolve) => {
        release = () => resolve(answer);
      });
    });
    mount(t, PAGES, `/o/${t.org}/pulls`);
    await waitFor(() => expect(release).not.toBeNull());
    const tick = ticksOf(intervals);
    act(() => tick());
    focus();
    visibility('visible');
    expect(calls).toBe(1);
    await act(async () => {
      release!();
      await Promise.resolve();
    });
    await waitFor(() => expect(screen.getAllByTestId('open-pulls.table.row')).toHaveLength(3));
    // exactly one follow-up, however many asks came while the first read ran
    await settle();
    expect(calls).toBe(2);
  });
});

describe('the page "Open pull request overview"', () => {
  async function page(options: { member?: boolean; read?: () => unknown; save?: (body: unknown) => unknown } = {}) {
    const t = await taskWorld({ member: options.member ?? false });
    t.client.on(`GET /v1/orgs/${t.org}/pull-overview`, options.read ?? (() => ({ repos: [], set_at: null })));
    t.client.on(
      `PUT /v1/orgs/${t.org}/pull-overview`,
      options.save ?? ((body) => ({ repos: (body as { repos: string[] }).repos, set_at: '2026-12-17T20:00:00.000Z' })),
    );
    mount(
      t,
      [{ path: '/o/:org/settings/pull-overview', element: <PullOverviewScreen /> }],
      `/o/${t.org}/settings/pull-overview`,
    );
    return t;
  }

  it('lets an admin save the whole list in its order', async () => {
    const t = await page();
    expect(await screen.findByTestId('pull-overview.form')).toHaveAttribute('data-admin', 'true');
    expect(screen.getByTestId('pull-overview.title')).toHaveTextContent('Open pull request overview');
    expect(screen.getByTestId('pull-overview.stored')).toHaveTextContent('No repository is set yet.');
    expect(screen.getByTestId('pull-overview.page')).toHaveAttribute('href', `/o/${t.org}/pulls`);
    fireEvent.change(screen.getByTestId('pull-overview.repos'), {
      target: { value: 'example-org/app\n\n  example-org/backend \nexample-org/agent' },
    });
    fireEvent.click(screen.getByTestId('pull-overview.save'));
    expect(await screen.findByTestId('pull-overview.saved')).toBeInTheDocument();
    expect(t.client.of(`PUT /v1/orgs/${t.org}/pull-overview`).map((call) => call.body)).toEqual([
      { repos: ['example-org/app', 'example-org/backend', 'example-org/agent'] },
    ]);
    expect(screen.getByTestId('pull-overview.repos')).toHaveValue(
      'example-org/app\nexample-org/backend\nexample-org/agent',
    );
    expect(screen.getByTestId('pull-overview.stored')).toHaveTextContent('Changed');
    // the design's page: the way to the page in the head's tools, the form in the card "Repositories" with their number
    expect(screen.getByTestId('pull-overview.tools')).toContainElement(screen.getByTestId('pull-overview.page'));
    expect(screen.getByTestId('pull-overview.card')).toContainElement(screen.getByTestId('pull-overview.form'));
    expect(screen.getByTestId('pull-overview.card.count')).toHaveTextContent('3');
    expect(screen.getByTestId('pull-overview.screen')).not.toHaveTextContent('keeps their counts current');
  });

  it('leads to every pull request of the list: the link names both filters of the one page as all', async () => {
    const t = await page();
    act(() =>
      t.store.update('config', (config) => ({
        ...config,
        config: { ...config.config, features: { pulls_one_page: true, pulls_age_filter: true } } as never,
      })),
    );
    expect(await screen.findByTestId('pull-overview.page')).toHaveAttribute(
      'href',
      `/o/${t.org}/pulls?person=all&age=all`,
    );
  });

  it('names the lines the hub refuses', async () => {
    await page({
      save: () => {
        throw new HubError('params_invalid', 400, { pointers: ['/repos/1', '/repos/2', '/other'] });
      },
    });
    fireEvent.change(await screen.findByTestId('pull-overview.repos'), {
      target: { value: 'example-org/app\nno slash\nExample-Org/App' },
    });
    fireEvent.click(screen.getByTestId('pull-overview.save'));
    expect(await screen.findByTestId('pull-overview.invalid')).toHaveTextContent('2, 3');
    expect(screen.getByTestId('pull-overview.failed')).toHaveAttribute('data-code', 'params_invalid');
    expect(screen.getByTestId('pull-overview.repos')).toHaveAttribute('aria-invalid', 'true');
  });

  it('names the lines of the field, also below blank lines (Review 2 of #1516)', async () => {
    const t = await page({
      save: () => {
        throw new HubError('params_invalid', 400, { pointers: ['/repos/1'] });
      },
    });
    fireEvent.change(await screen.findByTestId('pull-overview.repos'), {
      target: { value: '\nexample-org/app\n\n  \nno slash\n' },
    });
    fireEvent.click(screen.getByTestId('pull-overview.save'));
    // the hub refuses the second entry; it stands on line 5 of the field
    expect(await screen.findByTestId('pull-overview.invalid')).toHaveTextContent(/\b5\b/);
    expect(screen.getByTestId('pull-overview.invalid')).not.toHaveTextContent(/\b2\b/);
    expect(t.client.of(`PUT /v1/orgs/${t.org}/pull-overview`).map((call) => call.body)).toEqual([
      { repos: ['example-org/app', 'no slash'] },
    ]);
  });

  it('is read-only for a member', async () => {
    const t = await page({
      member: true,
      read: () => ({ repos: ['example-org/app'], set_at: '2026-12-17T20:00:00.000Z' }),
    });
    expect(await screen.findByTestId('pull-overview.form')).toHaveAttribute('data-admin', 'false');
    expect(screen.getByTestId('pull-overview.repos')).toBeDisabled();
    expect(screen.getByTestId('pull-overview.repos')).toHaveValue('example-org/app');
    expect(screen.getByTestId('pull-overview.readonly')).toHaveTextContent(
      'Only an admin of the organization changes this list.',
    );
    expect(screen.queryByTestId('pull-overview.save')).toBeNull();
    expect(t.client.of(`PUT /v1/orgs/${t.org}/pull-overview`)).toHaveLength(0);
  });

  it('says a failed read and reads again on request', async () => {
    let fail = true;
    await page({
      read: () => {
        if (fail) throw new HubError('unavailable', 503);
        return { repos: [], set_at: null };
      },
    });
    expect(await screen.findByTestId('pull-overview.load-failed')).toHaveAttribute('data-code', 'unavailable');
    fail = false;
    fireEvent.click(screen.getByTestId('pull-overview.reload'));
    expect(await screen.findByTestId('pull-overview.form')).toBeInTheDocument();
  });
});

describe('the core reads of the overview', () => {
  it('refuse an answer outside the contract', async () => {
    const t = await taskWorld();
    const states = Object.fromEntries(STATES.map((state) => [state, 1]));
    const next = Object.fromEntries(NEXT.map((actor) => [actor, 1]));
    const kind = { open: 7, states, next, no_task: 0 };
    const figures = { all: kind, feature: kind, release: kind };
    const whole = { repos: [], total: 7, uncounted: 0, figures, counted_at: '2026-12-29T10:00:00.000Z' };
    const answers: unknown[] = [
      null,
      // the stored figures are whole or null: a missing kind, state or actor is refused, never shown as a zero
      { ...whole, figures: 'x' },
      { ...whole, figures: { all: kind, feature: kind } },
      { ...whole, figures: { ...figures, all: { ...kind, open: null } } },
      { ...whole, figures: { ...figures, all: { ...kind, no_task: undefined } } },
      { ...whole, figures: { ...figures, all: { ...kind, states: null } } },
      { ...whole, figures: { ...figures, all: { ...kind, next: { ...next, hub: -1 } } } },
      { ...whole, counted_at: 5 },
      { repos: 'x', total: null, uncounted: 0 },
      { repos: [{ repo: 'a/b', open: -1 }], total: null, uncounted: 0 },
      { repos: [{ repo: 'a/b', open: 1.5 }], total: null, uncounted: 0 },
      { repos: [{ repo: 1, open: 1 }], total: null, uncounted: 0 },
      // the summary is the hub's: an answer without it, or with a figure that is no count, is refused
      { repos: [] },
      { repos: [], total: -1, uncounted: 0 },
      { repos: [], total: null, uncounted: null },
      { repos: [], total: 1.5, uncounted: 0 },
      // the repositories the hub cannot read: a count, and with names each a name and a reason
      { repos: [], total: null, uncounted: 0, unreadable_total: -1 },
      { repos: [], total: null, uncounted: 0, unreadable_total: null },
      { repos: [], total: null, uncounted: 0, unreadable_total: 1, unreadable: 'x' },
      { repos: [], total: null, uncounted: 0, unreadable_total: 1, unreadable: ['a/b'] },
      { repos: [], total: null, uncounted: 0, unreadable_total: 1, unreadable: [{ name: 1, reason: 'archived' }] },
      { repos: [], total: null, uncounted: 0, unreadable_total: 1, unreadable: [{ name: 'a/b' }] },
      { repos: [], total: null, uncounted: 0, pending_total: -1 },
      { repos: [], total: null, uncounted: 0, pending_total: 1, pending: 'x' },
      { repos: [], total: null, uncounted: 0, pending_total: 1, pending: [{ name: 'a/b' }] },
    ];
    for (const answer of answers) {
      t.client.on(`GET /v1/orgs/${t.org}/pulls/open-counts`, () => answer);
      await expect(loadOpenCounts(t.context, t.org)).rejects.toThrow('response_invalid');
    }
    // a hub from before these fields names none
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-counts`, () => ({ repos: [], total: null, uncounted: 0 }));
    expect(await loadOpenCounts(t.context, t.org)).toMatchObject({
      unreadableTotal: 0,
      unreadable: [],
      pendingTotal: 0,
      pending: [],
    });
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-counts`, () => whole);
    expect((await loadOpenCounts(t.context, t.org)).figures?.release).toEqual({ open: 7, states, next, noTask: 0 });
    for (const answer of [null, { repos: [1], set_at: null }, { repos: [], set_at: 1 }, { set_at: null }]) {
      t.client.on(`GET /v1/orgs/${t.org}/pull-overview`, () => answer);
      await expect(loadOverviewSetting(t.context, t.org)).rejects.toThrow('response_invalid');
    }
  });

  it('take the lines of the field and the refused entries', () => {
    expect(parseRepos(' a/b \n\n c/d\n')).toEqual(['a/b', 'c/d']);
    expect(parseRepos('')).toEqual([]);
    expect(refusedEntries(new HubError('params_invalid', 400, { pointers: ['/repos/0', '/repos/4', 7] }))).toEqual([
      1, 5,
    ]);
    expect(refusedEntries(new HubError('params_invalid', 400, null))).toEqual([]);
    expect(refusedEntries(new HubError('params_invalid', 400, { pointers: 'x' }))).toEqual([]);
    expect(refusedEntries(new Error('x'))).toEqual([]);
    expect(parseLines('\n a/b \n\n c/d\n')).toEqual({ repos: ['a/b', 'c/d'], lines: [2, 4] });
    const refused = new HubError('params_invalid', 400, { pointers: ['/repos/1', '/repos/9'] });
    expect(refusedLines(refused, [2, 4])).toEqual([4]);
  });
});

/** One pull request of `GET /v1/orgs/{org}/pulls/open-list` as the hub answers it. */
function openPull(number: number, extra: Record<string, unknown> = {}) {
  return {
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
  };
}

/** The hub's pages of `repo`: 50 rows, then the rest after the number `next`. */
function serveList(t: TaskWorld, repo: string, open: number | null = 55) {
  const state = { reads: [] as string[] };
  t.client.on(`GET /v1/orgs/${t.org}/pulls/open-list`, (_body: unknown, target: string) => {
    const query = new URL(target, 'https://hub.example').searchParams;
    state.reads.push(query.toString());
    if (query.get('repo') !== repo) throw new HubError('not_found', 404);
    if (open === null) return { repo, open: null, pulls: [], more: false, next: null };
    const after = query.get('after');
    if (after === null) {
      const pulls = Array.from({ length: 50 }, (_, index) => openPull(open - index));
      pulls[0] = openPull(open, { draft: true, release: true, ignored: true });
      return { repo, open, pulls, more: true, next: open - 49 };
    }
    const pulls = Array.from({ length: Number(after) - 1 }, (_, index) => openPull(Number(after) - 1 - index));
    return { repo, open, pulls, more: false, next: null };
  });
  return state;
}

describe('one entry "Pull Requests"', () => {
  it('replaces the former addresses of the overview, query and fragment kept', async () => {
    const t = await taskWorld();
    serveCounts(t, () => long(12));
    const { router } = mount(t, PAGES, `/o/${t.org}/open-pulls?x=1#top`);
    await screen.findByTestId('open-pulls.table');
    expect(router.state.location.pathname).toBe(`/o/${t.org}/pulls`);
    expect(router.state.location.search).toBe('?x=1');
    expect(router.state.location.hash).toBe('#top');
    // a replace: the former address is no entry of the history
    expect(router.state.historyAction).toBe('REPLACE');
    await act(async () => {
      await router.navigate(`/o/${t.org}/open-pulls/all?q=r1#list`);
    });
    await screen.findByTestId('open-pulls.all');
    expect(router.state.location.pathname).toBe(`/o/${t.org}/pulls/repos`);
    expect(router.state.location.search).toBe('?q=r1');
    expect(router.state.location.hash).toBe('#list');
  });

  it("leads the former workgroup landing's people link to the default workgroup's page", async () => {
    const t = await taskWorld();
    serveCounts(t);
    const { router } = mount(t, PAGES, `/o/${t.org}/pulls?people=1#p`);
    await screen.findByTestId('wg-pulls');
    expect(router.state.location.pathname).toBe(`/o/${t.org}/w/${t.wg}/pulls`);
    expect(router.state.location.search).toBe('?people=1');
    expect(router.state.location.hash).toBe('#p');
    // without the query the address is the overview, which shows no single pull request and links the workgroups
    await act(async () => {
      await router.navigate(`/o/${t.org}/pulls`);
    });
    await screen.findByTestId('open-pulls.table');
    expect(screen.queryByTestId('open-pulls.repo.row')).toBeNull();
    expect(screen.getByTestId('open-pulls.workgroup.link')).toHaveAttribute('href', `/o/${t.org}/w/${t.wg}/pulls`);
  });

  it.each(['all', 'people', 'obligations'])(
    "leads the default workgroup's former sub-page /pulls/%s to the default workgroup, filters kept",
    async (page) => {
      const t = await taskWorld();
      const redirects = workgroupRoutes.filter((route) => route.path === `/o/:org/pulls/${page}`);
      const { router } = mount(
        t,
        [
          ...redirects.map((route) => ({ path: route.path!, element: route.element })),
          { path: `/o/:org/w/:wg/pulls/${page}`, element: <p data-testid="wg-sub">workgroup</p> },
        ],
        `/o/${t.org}/pulls/${page}?state=conflict&person=mine#q=fix`,
      );
      await screen.findByTestId('wg-sub');
      expect(router.state.location.pathname).toBe(`/o/${t.org}/w/${t.wg}/pulls/${page}`);
      expect(router.state.location.search).toBe('?state=conflict&person=mine');
      expect(router.state.location.hash).toBe('#q=fix');
      expect(router.state.historyAction).toBe('REPLACE');
    },
  );

  it("opens a repository's open pull requests inside the Agent, in pages with the way back", async () => {
    const t = await taskWorld();
    serveCounts(t, () => ({
      repos: [{ repo: 'Example-Org/App', open: 55 }],
      total: 55,
      uncounted: 0,
      counted_at: null,
    }));
    const list = serveList(t, 'Example-Org/App');
    const { router } = mount(t, PAGES, `/o/${t.org}/pulls`);
    const link = await screen.findByRole('link', { name: 'Open pull requests of Example-Org/App' });
    // keyboard: the link is reached and followed like every link
    link.focus();
    expect(link).toHaveFocus();
    fireEvent.click(link);
    await waitFor(() => expect(screen.getAllByTestId('open-pulls.repo.row')).toHaveLength(50));
    expect(router.state.location.pathname).toBe(`/o/${t.org}/pulls/repos/Example-Org/App`);
    expect(screen.getByTestId('open-pulls.repo.title')).toHaveTextContent('Example-Org/App · open pull requests');
    expect(screen.getByTestId('open-pulls.repo.open')).toHaveTextContent('55');
    expect(list.reads).toEqual(['repo=Example-Org%2FApp']);
    // the shared full-list shell (C4): its search, its orders and the filter bar with the person
    expect(screen.getByTestId('open-pulls.repo')).toHaveAttribute('data-calm-page', 'full-list');
    expect(screen.getByRole('searchbox', { name: 'Search a pull request' })).toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: 'Responsible person' })).toHaveValue('');
    const first = screen.getAllByTestId('open-pulls.repo.row')[0]!;
    expect(first).toHaveAttribute('data-number', '55');
    for (const badge of ['draft', 'release', 'ignored']) {
      expect(within(first).getByTestId(`open-pulls.repo.${badge}`)).toBeInTheDocument();
    }
    expect(within(first).getByTestId('open-pulls.repo.number')).toHaveAttribute(
      'href',
      'https://github.com/Example-Org/App/pull/55',
    );
    // the end of the shared list reads the next page; how many are loaded stands in the address
    readOn('open-pulls.repo.rows');
    const total = () => screen.getByTestId('open-pulls.repo.rows').getAttribute('data-total');
    await waitFor(() => expect(total()).toBe('55'));
    expect(router.state.location.search).toBe('?pages=2');
    // the first page is not read again for the second
    expect(list.reads).toEqual(['repo=Example-Org%2FApp', 'repo=Example-Org%2FApp&after=6']);
    expect(screen.queryByTestId('open-pulls.repo.rows.older')).toBeNull();
    // a live frame reads the same two pages again, the rows kept
    const before = list.reads.length;
    act(() => frames.pulls(t.store, { org_id: t.org }));
    await waitFor(() => expect(list.reads.length).toBe(before + 2));
    expect(list.reads.slice(-2)).toEqual(['repo=Example-Org%2FApp', 'repo=Example-Org%2FApp&after=6']);
    expect(total()).toBe('55');
    // a reload of the address shows the same rows, and the way back leads to the landing page
    cleanup();
    mount(t, PAGES, `/o/${t.org}/pulls/repos/Example-Org/App?pages=2`);
    await waitFor(() => expect(total()).toBe('55'));
    expect(screen.getByTestId('open-pulls.repo.back')).toHaveAttribute('href', `/o/${t.org}/pulls`);
  });

  it('keeps the loaded rows, the list and the focus while the next page is read', async () => {
    const t = await taskWorld();
    let release: (() => void) | null = null;
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-list`, (_body: unknown, target: string) => {
      const after = new URL(target, 'https://hub.example').searchParams.get('after');
      if (after === null) {
        const pulls = Array.from({ length: 50 }, (_, index) => openPull(55 - index));
        return { repo: 'example-org/app', open: 55, pulls, more: true, next: 6 };
      }
      const pulls = Array.from({ length: 5 }, (_, index) => openPull(5 - index));
      return new Promise((resolve) => {
        release = () => resolve({ repo: 'example-org/app', open: 55, pulls, more: false, next: null });
      });
    });
    mount(t, PAGES, `/o/${t.org}/pulls/repos/example-org/app`);
    const list = await screen.findByTestId('open-pulls.repo.rows');
    await waitFor(() => expect(list).toHaveAttribute('data-total', '50'));
    act(() => list.querySelector<HTMLElement>('[data-key]')!.focus());
    readOn('open-pulls.repo.rows');
    await waitFor(() => expect(release).not.toBeNull());
    // while the next page is read, the same list with its loaded rows stays, and its end says it loads
    expect(screen.getByTestId('open-pulls.repo.rows')).toBe(list);
    expect(list).toHaveAttribute('data-total', '50');
    expect(screen.getByTestId('open-pulls.repo.rows.older')).toHaveTextContent('Loading');
    await act(async () => {
      release!();
      await Promise.resolve();
    });
    await waitFor(() => expect(list).toHaveAttribute('data-total', '55'));
    expect(screen.getByTestId('open-pulls.repo.rows')).toBe(list);
    expect(document.activeElement).toBe(list.querySelector('[data-key]'));
  });

  /** 210 open pull requests in five pages; a read of a page waits while `gate.held` is set, until `release`, which
   *  may let it fail; `gate.down` fails the others. */
  function serveFive(t: TaskWorld) {
    const gate = {
      reads: [] as (number | null)[],
      held: false,
      waiting: [] as ((down: boolean) => void)[],
      down: false,
    };
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-list`, async (_body: unknown, target: string) => {
      const value = new URL(target, 'https://hub.example').searchParams.get('after');
      const after = value === null ? 211 : Number(value);
      gate.reads.push(value === null ? null : after);
      const down = gate.held ? await new Promise<boolean>((resolve) => gate.waiting.push(resolve)) : gate.down;
      if (down) throw new Error('down');
      const pulls = Array.from({ length: Math.min(50, after - 1) }, (_, index) => openPull(after - 1 - index));
      const next = after - 50;
      return { repo: 'example-org/app', open: 210, pulls, more: next > 1, next: next > 1 ? next : null };
    });
    const release = (down = false) =>
      act(async () => {
        gate.held = false;
        for (const go of gate.waiting.splice(0)) go(down);
        await Promise.resolve();
      });
    return { gate, release };
  }
  const loaded = () => screen.getByTestId('open-pulls.repo.rows').getAttribute('data-total');

  it('reads each further page alone, and every page again only on a live frame', async () => {
    const t = await taskWorld();
    const { gate } = serveFive(t);
    mount(t, PAGES, `/o/${t.org}/pulls/repos/example-org/app`);
    await waitFor(() => expect(loaded()).toBe('50'));
    for (const total of ['100', '150', '200', '210']) {
      toEnd('open-pulls.repo.rows');
      readOn('open-pulls.repo.rows');
      await waitFor(() => expect(loaded()).toBe(total));
    }
    // five pages are five reads, not fifteen
    expect(gate.reads).toEqual([null, 161, 111, 61, 11]);
    act(() => frames.pulls(t.store, { org_id: t.org }));
    await waitFor(() => expect(gate.reads).toHaveLength(10));
    expect(gate.reads.slice(5)).toEqual([null, 161, 111, 61, 11]);
    expect(loaded()).toBe('210');
  });

  it('reads the next page from the focus on the last row without a synchronous update inside an effect', async () => {
    const t = await taskWorld();
    const { gate } = serveFive(t);
    const { router } = mount(t, PAGES, `/o/${t.org}/pulls/repos/example-org/app`);
    await waitFor(() => expect(loaded()).toBe('50'));
    const told: boolean[] = [];
    const stop = router.subscribe((_state, { flushSync }) => told.push(flushSync));
    const rows = screen.getByTestId('open-pulls.repo.rows').querySelectorAll<HTMLElement>('[data-key]');
    act(() => rows[rows.length - 1]!.focus());
    await waitFor(() => expect(loaded()).toBe('100'));
    stop();
    expect(router.state.location.search).toBe('?pages=2');
    expect(gate.reads).toEqual([null, 161]);
    expect(new Set(told)).toEqual(new Set([false]));
  });

  it('reads on from the newest answer after a read that runs, and everything again when a live frame came too', async () => {
    const t = await taskWorld();
    const { gate, release } = serveFive(t);
    mount(t, PAGES, `/o/${t.org}/pulls/repos/example-org/app`);
    await waitFor(() => expect(loaded()).toBe('50'));
    // a live read runs while the reader comes to the end: the further page follows it, alone
    gate.held = true;
    act(() => frames.pulls(t.store, { org_id: t.org }));
    await waitFor(() => expect(gate.waiting).toHaveLength(1));
    toEnd('open-pulls.repo.rows');
    readOn('open-pulls.repo.rows');
    await release();
    await waitFor(() => expect(loaded()).toBe('100'));
    expect(gate.reads).toEqual([null, null, 161]);
    // a live frame while the third page is read: that read ends, then all three pages are read again
    gate.held = true;
    toEnd('open-pulls.repo.rows');
    readOn('open-pulls.repo.rows');
    await waitFor(() => expect(gate.waiting).toHaveLength(1));
    act(() => frames.pulls(t.store, { org_id: t.org }));
    await release();
    await waitFor(() => expect(gate.reads).toHaveLength(7));
    expect(gate.reads.slice(3)).toEqual([111, null, 161, 111]);
    await waitFor(() => expect(loaded()).toBe('150'));
  });

  it('reads a failed further page again alone, and every page after a failed live read', async () => {
    const t = await taskWorld();
    const { gate, release } = serveFive(t);
    mount(t, PAGES, `/o/${t.org}/pulls/repos/example-org/app`);
    await waitFor(() => expect(loaded()).toBe('50'));
    toEnd('open-pulls.repo.rows');
    gate.down = true;
    readOn('open-pulls.repo.rows');
    const retry = await screen.findByTestId('open-pulls.repo.rows.retry');
    gate.down = false;
    fireEvent.click(retry);
    await waitFor(() => expect(loaded()).toBe('100'));
    expect(gate.reads).toEqual([null, 161, 161]);
    // a live read fails while a further page waits for it: no page is appended to rows that are not confirmed
    gate.held = true;
    act(() => frames.pulls(t.store, { org_id: t.org }));
    await waitFor(() => expect(gate.waiting).toHaveLength(1));
    toEnd('open-pulls.repo.rows');
    readOn('open-pulls.repo.rows');
    await release(true);
    await waitFor(() => expect(loaded()).toBe('150'));
    expect(gate.reads.slice(3)).toEqual([null, null, 161, 111]);
  });

  it('keeps the loaded rows when a further page fails, reads it again on request, and shows no part as sorted', async () => {
    const t = await taskWorld();
    let fail = true;
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-list`, (_body: unknown, target: string) => {
      const after = new URL(target, 'https://hub.example').searchParams.get('after');
      if (after === null) {
        const pulls = Array.from({ length: 50 }, (_, index) => openPull(55 - index));
        return { repo: 'example-org/app', open: 55, pulls, more: true, next: 6 };
      }
      if (fail) throw new Error('down');
      const pulls = Array.from({ length: 5 }, (_, index) => openPull(5 - index));
      return { repo: 'example-org/app', open: 55, pulls, more: false, next: null };
    });
    mount(t, PAGES, `/o/${t.org}/pulls/repos/example-org/app`);
    const total = () => screen.getByTestId('open-pulls.repo.rows').getAttribute('data-total');
    await waitFor(() => expect(total()).toBe('50'));
    toEnd('open-pulls.repo.rows');
    readOn('open-pulls.repo.rows');
    const retry = await screen.findByTestId('open-pulls.repo.rows.retry');
    expect(total()).toBe('50');
    expect(screen.queryByTestId('open-pulls.repo.failed')).toBeNull();
    fail = false;
    fireEvent.click(retry);
    await waitFor(() => expect(total()).toBe('55'));
    expect(screen.queryByTestId('open-pulls.repo.rows.retry')).toBeNull();
    // an order of the whole list whose pages cannot all be read is the failure, never the sorted first page
    cleanup();
    fail = true;
    const { router } = mount(t, PAGES, `/o/${t.org}/pulls/repos/example-org/app`);
    await waitFor(() => expect(total()).toBe('50'));
    await act(async () => {
      await router.navigate(`/o/${t.org}/pulls/repos/example-org/app?sort=oldest`);
    });
    expect(await screen.findByTestId('open-pulls.repo.failed')).toBeInTheDocument();
    expect(screen.queryByTestId('open-pulls.repo.row')).toBeNull();
  });

  it('shows no row beside a dash when the count goes away between two pages', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-list`, (_body: unknown, target: string) => {
      const after = new URL(target, 'https://hub.example').searchParams.get('after');
      if (after === null) {
        const pulls = Array.from({ length: 50 }, (_, index) => openPull(55 - index));
        return { repo: 'example-org/app', open: 55, pulls, more: true, next: 6 };
      }
      // the repository's read failed meanwhile: the hub holds no current count
      return { repo: 'example-org/app', open: null, pulls: [], more: false, next: null };
    });
    mount(t, PAGES, `/o/${t.org}/pulls/repos/example-org/app?pages=2`);
    expect(await screen.findByTestId('open-pulls.repo.empty')).toHaveTextContent('no current read');
    expect(screen.getByTestId('open-pulls.repo.open')).toHaveTextContent('–');
    expect(screen.queryAllByTestId('open-pulls.repo.row')).toHaveLength(0);
  });

  it('says when an order covers only the newest pages, beyond the most it reads', async () => {
    const t = await taskWorld();
    let reads = 0;
    // 1,050 open pull requests: 21 pages of 50, one more than the page reads
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-list`, (_body: unknown, target: string) => {
      reads += 1;
      const after = Number(new URL(target, 'https://hub.example').searchParams.get('after') ?? 1051);
      const pulls = Array.from({ length: 50 }, (_, index) => openPull(after - 1 - index));
      const next = after - 50;
      return { repo: 'example-org/app', open: 1050, pulls, more: next > 1, next: next > 1 ? next : null };
    });
    mount(t, PAGES, `/o/${t.org}/pulls/repos/example-org/app?sort=oldest`);
    expect(await screen.findByTestId('open-pulls.repo.capped')).toHaveTextContent(
      'Only the newest open pull requests are loaded; the order covers those.',
    );
    expect(reads).toBe(20);
    // the hub's count is the one number: none of the loaded rows
    expect(screen.getByTestId('open-pulls.repo.open')).toHaveTextContent(/1,050$/);
    expect(screen.queryByTestId('open-pulls.repo.count')).toBeNull();
    expect(screen.getAllByTestId('open-pulls.repo.row')[0]).toHaveAttribute('data-number', '51');
    // the end of the loaded rows is the end of the list: no page beyond the most is read
    toEnd('open-pulls.repo.rows');
    expect(screen.queryByTestId('open-pulls.repo.rows.older')).toBeNull();
    expect(reads).toBe(20);
  });

  it('sorts the whole list for "Oldest number first", reading every page first', async () => {
    const t = await taskWorld();
    const list = serveList(t, 'Example-Org/App');
    mount(t, PAGES, `/o/${t.org}/pulls/repos/Example-Org/App?sort=oldest`);
    await waitFor(() => expect(screen.getByTestId('open-pulls.repo.rows')).toHaveAttribute('data-total', '55'));
    // both pages read before any row is shown, and the oldest open pull request first - not the newest page reversed
    expect(list.reads).toEqual(['repo=Example-Org%2FApp', 'repo=Example-Org%2FApp&after=6']);
    expect(screen.getAllByTestId('open-pulls.repo.row')[0]).toHaveAttribute('data-number', '1');
    // the whole list is loaded: its end reads no further page
    toEnd('open-pulls.repo.rows');
    expect(list.reads).toHaveLength(2);
    expect(screen.queryByTestId('open-pulls.repo.rows.older')).toBeNull();
  });

  it('shows no row while the hub holds no current read, and the refusal of a repository outside the setting', async () => {
    const t = await taskWorld();
    serveList(t, 'example-org/never', null);
    const { router } = mount(t, PAGES, `/o/${t.org}/pulls/repos/example-org/never`);
    expect(await screen.findByTestId('open-pulls.repo.empty')).toHaveTextContent('no current read');
    expect(screen.getByTestId('open-pulls.repo.open')).toHaveTextContent('–');
    expect(screen.queryAllByTestId('open-pulls.repo.row')).toHaveLength(0);
    await act(async () => {
      await router.navigate(`/o/${t.org}/pulls/repos/example-org/elsewhere`);
    });
    expect(await screen.findByTestId('open-pulls.repo.failed')).toBeInTheDocument();
    expect(screen.queryAllByTestId('open-pulls.repo.row')).toHaveLength(0);
  });

  it('refuses an answer of the repository read outside the contract', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-list`, () => ({
      repo: 'example-org/app',
      open: 1,
      pulls: [{ ...openPull(1), number: '1' }],
      more: false,
      next: null,
    }));
    await expect(loadOpenList(t.context, t.org, 'example-org/app', null)).rejects.toThrow();
  });
});

describe('the filter by responsible person', () => {
  /** The hub's counts per person: Ada's, Bob's and every open pull request (two repositories). */
  function servePeople(t: TaskWorld, ada: string, bob: string) {
    const reads: (string | null)[] = [];
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-counts`, (_body: unknown, target: string) => {
      const person = new URL(target, 'https://hub.example').searchParams.get('person');
      reads.push(person);
      const [app, lib] = person === ada ? [2, 0] : person === bob ? [1, 3] : [5, 3];
      return {
        repos: [
          { repo: 'example-org/app', open: app },
          { repo: 'example-org/lib', open: lib },
        ],
        repos_total: 2,
        total: app + lib,
        uncounted: 0,
        counted_at: null,
      };
    });
    return reads;
  }

  it('shows every pull request by default, then a chosen person by ID in the address, kept across live reads', async () => {
    const t = await taskWorld({ member: true });
    const ada = t.ada.id;
    const bob = t.me.id;
    const reads = servePeople(t, ada, bob);
    const { router } = mount(t, PAGES, `/o/${t.org}/pulls`);
    await waitFor(() => expect(screen.getAllByTestId('open-pulls.table.row')).toHaveLength(2));
    const select = screen.getByRole('combobox', { name: 'Responsible person' });
    // "All" by default: the unfiltered counts, read without a person
    expect(select).toHaveValue('');
    expect(screen.getByTestId('open-pulls.overview.figure.total')).toHaveTextContent('8');
    expect(reads).toEqual([null]);
    // the options: All, Mine and the people of the organization by name, never an ID
    const options = within(select).getAllByRole('option');
    expect(options.map((option) => option.getAttribute('value'))).toEqual(
      expect.arrayContaining(['', 'mine', ada, bob]),
    );
    expect(options.every((option) => !option.textContent!.includes(ada.slice(0, 8)))).toBe(true);
    // a person: the opaque ID in the address, the counts and the total the hub's for that person
    select.focus();
    fireEvent.change(select, { target: { value: ada } });
    await waitFor(() => expect(screen.getByTestId('open-pulls.overview.figure.total')).toHaveTextContent('2'));
    // the same select keeps its place and the keyboard focus while the new choice is read (Review 2 of #1828)
    expect(screen.getByRole('combobox', { name: 'Responsible person' })).toBe(select);
    expect(select).toHaveFocus();
    expect(router.state.location.search).toBe(`?person=${ada}`);
    expect(reads.at(-1)).toBe(ada);
    expect(explained('open-pulls.person.info')).toContain('responsible task');
    // the repository links and "Show all" keep the choice
    expect(within(screen.getByTestId('open-pulls.table')).getAllByRole('link')[0]).toHaveAttribute(
      'href',
      `/o/${t.org}/pulls/repos/example-org/app?person=${ada}`,
    );
    // a live frame reads the same person again
    const before = reads.length;
    act(() => frames.pulls(t.store, { org_id: t.org }));
    await waitFor(() => expect(reads.length).toBe(before + 1));
    expect(reads.at(-1)).toBe(ada);
    expect(screen.getByRole('combobox', { name: 'Responsible person' })).toHaveValue(ada);
    // the calm filter bar (C5): the choice is a chip that removes it, with "Reset"
    const chip = screen.getByTestId('open-pulls.filter.chip');
    expect(chip).toHaveAttribute('data-key', 'person');
    expect(screen.getByTestId('open-pulls.filter.reset')).toBeInTheDocument();
    // "Mine" (the signed-in user)
    fireEvent.change(select, { target: { value: 'mine' } });
    await waitFor(() => expect(screen.getByTestId('open-pulls.overview.figure.total')).toHaveTextContent('4'));
    expect(router.state.location.search).toBe('?person=mine');
    expect(reads.at(-1)).toBe(bob);
    // "Reset" returns to All: the unfiltered counts, no person in the address
    fireEvent.click(screen.getByTestId('open-pulls.filter.reset'));
    await waitFor(() => expect(screen.getByTestId('open-pulls.overview.figure.total')).toHaveTextContent('8'));
    expect(router.state.location.search).toBe('');
    expect(reads.at(-1)).toBe(null);
    // what the filter counts stays behind its (i), also without a choice
    expect(explained('open-pulls.person.info')).toContain('responsible task');
  });

  it("filters a repository's page by the person of the address and keeps it in its pages and the way back", async () => {
    const t = await taskWorld({ member: true });
    const ada = t.ada.id;
    const reads: string[] = [];
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-list`, (_body: unknown, target: string) => {
      const query = new URL(target, 'https://hub.example').searchParams;
      reads.push(query.toString());
      const after = query.get('after');
      if (after === null) {
        return {
          repo: 'example-org/app',
          open: 51,
          pulls: Array.from({ length: 50 }, (_, index) => openPull(60 - index)),
          more: true,
          next: 11,
          counted_at: null,
        };
      }
      return { repo: 'example-org/app', open: 51, pulls: [openPull(3)], more: false, next: null, counted_at: null };
    });
    const { router } = mount(t, PAGES, `/o/${t.org}/pulls/repos/example-org/app?person=${ada}`);
    await waitFor(() => expect(screen.getAllByTestId('open-pulls.repo.row')).toHaveLength(50));
    expect(reads).toEqual([`repo=example-org%2Fapp&person=${ada}&form=3`]);
    expect(screen.getByRole('combobox', { name: 'Responsible person' })).toHaveValue(ada);
    expect(screen.getByTestId('open-pulls.repo.back')).toHaveAttribute('href', `/o/${t.org}/pulls?person=${ada}`);
    readOn('open-pulls.repo.rows');
    await waitFor(() => expect(screen.getByTestId('open-pulls.repo.rows')).toHaveAttribute('data-total', '51'));
    expect(router.state.location.search).toBe(`?person=${ada}&pages=2`);
    expect(reads.at(-1)).toBe(`repo=example-org%2Fapp&after=11&person=${ada}&form=3`);
    // "All" through the shell's filter bar: the same pages, read without a person
    fireEvent.change(screen.getByRole('combobox', { name: 'Responsible person' }), { target: { value: '' } });
    await waitFor(() => expect(reads.at(-1)).toBe('repo=example-org%2Fapp&after=11'));
    expect(router.state.location.search).toBe('?pages=2');
  });
});
