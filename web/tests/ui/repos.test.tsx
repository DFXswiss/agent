// U-WEB-ui-repos (ADR-1035 section 7 as ADR-1137 sections 7 and 9 keep it, 06-web.md section 5.5b): the repository
// overview in jsdom against the core test world and a fake hub with the routes of ADR-1137 section 7 - the landing page
// with the note of a red develop, the reader's state in plain words, the table with the total row (the one place of
// the totals) and the link to a repository; a repository's pull requests with the filters the route offers, pages,
// tasks and the user's own ignore list; the live reload on the frame `pulls`; failures as readable texts.
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import type { ReactNode } from 'react';
import { matchRoutes, MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import lightFixture from '../../../contracts/fixtures/api/pulls-summary.response/valid/light.json';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { frames } from '../../src/core/store/slices/repos';
import { I18nProvider } from '../../src/ui/i18n';
import { BranchListScreen } from '../../src/ui/screens/repos/BranchListScreen';
import { RepoListScreen } from '../../src/ui/screens/repos/RepoListScreen';
import { RepoScreen } from '../../src/ui/screens/repos/RepoScreen';
import { AllReposScreen, ReposScreen } from '../../src/ui/screens/repos/ReposScreen';
import { routes } from '../../src/ui/screens/repos/routes';
import { nav } from '../../src/ui/screens/repos/nav';
import { Verdicts } from '../../src/ui/screens/repos/verdicts';
import { ReaderLabel, repoLabel } from '../../src/ui/screens/repos/parts';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { AT, COUNTS, pullRow, summary, summaryRepo, TASK, taskOf, ZERO } from '../core/repos/answers';
import { type TaskWorld, taskWorld } from '../core/tasks/world';
import { appStandIn } from './app-stand-in';
import { readOn } from './reach';

function wrap(t: TaskWorld, children: ReactNode, locale: 'en' | 'de' = 'en') {
  const app = appStandIn({ store: t.store, tasks: t.context });
  return (
    <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n(locale)}>{children}</I18nProvider>
    </AppEnvProvider>
  );
}

/** The address the page stands at. */
function Address() {
  const { pathname, search, hash } = useLocation();
  return <output data-testid="address">{`${pathname}${search}${hash}`}</output>;
}

function mount(t: TaskWorld, path: string, locale: 'en' | 'de' = 'en') {
  return render(
    wrap(
      t,
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/o/:org/repos" element={<ReposScreen />} />
          <Route path="/o/:org/repos/all" element={<AllReposScreen />} />
          <Route path="/o/:org/repos/:owner/:name" element={<RepoScreen />} />
          <Route path="/o/:org/repos/:owner/:name/pulls" element={<RepoListScreen />} />
          <Route path="/o/:org/repos/:owner/:name/branches" element={<BranchListScreen />} />
        </Routes>
        <Address />
      </MemoryRouter>,
      locale,
    ),
  );
}

interface Answer {
  readonly repos: readonly {
    readonly repo: string | null;
    readonly alias: string | null;
    readonly blocked: boolean;
    readonly counts: Readonly<Record<string, number | null>>;
  }[];
}

/** The repositories the query of the summary asks for, as the hub chooses them (`agent_hub.pulls.read.Choice`). */
function chosen(answer: Answer, query: URLSearchParams): Answer & { readonly repos_total: number } {
  const show = query.get('show');
  const repo = query.get('repo')?.toLowerCase();
  const [, name, way] = /^(.+)_(asc|desc)$/.exec(query.get('sort') ?? '') ?? [];
  const found = answer.repos.filter(
    (row) =>
      (repo === undefined || row.repo === repo) &&
      (show !== 'blocked' || row.blocked) &&
      (show !== 'superseded' || row.counts.superseded! > 0),
  );
  const sign = way === 'desc' ? -1 : 1;
  if (name === 'name') found.sort((a, b) => sign * (a.repo ?? '').localeCompare(b.repo ?? ''));
  else if (name !== undefined) found.sort((a, b) => sign * (a.counts[name]! - b.counts[name]!));
  return { ...answer, repos: found.slice(0, Number(query.get('limit') ?? found.length)), repos_total: found.length };
}

function serveSummary(t: TaskWorld, answer: () => unknown = () => summary([summaryRepo()])) {
  const state = { reads: 0, fail: false, queries: [] as URLSearchParams[] };
  t.client.on(`GET /v1/orgs/${t.org}/pulls/summary`, (_body, target) => {
    state.reads += 1;
    const query = new URLSearchParams(target.split('?')[1] ?? '');
    state.queries.push(query);
    if (state.fail) throw new HubError('unavailable', 503);
    return chosen(answer() as Answer, query);
  });
  return state;
}

/** The pull requests of `dfxswiss/backend`: with `release=1` the release one, with `ignored=1` the ignored one, with
 *  `after` the second page; the query of every read is kept. */
function servePulls(t: TaskWorld) {
  const queries: URLSearchParams[] = [];
  t.client.on(`GET /v1/orgs/${t.org}/pulls`, (_body, target) => {
    const query = new URLSearchParams(target.split('?')[1] ?? '');
    queries.push(query);
    if (query.get('release') === '1') {
      return { pulls: [pullRow(3, { class: 'release', release: true, counted: false })], more: false, next: null };
    }
    if (query.get('ignored') === '1') return { pulls: [pullRow(5, { ignored: true })], more: false, next: null };
    if (query.get('after') !== null) return { pulls: [pullRow(4)], more: false, next: null };
    return {
      pulls: [
        pullRow(1, { task: taskOf() }),
        pullRow(2, { class: 'draft', draft: true, review_decision: 'CHANGES_REQUESTED', task: null }),
      ],
      more: true,
      next: '0190f000-0000-7000-8000-0000000b0002',
      ...(query.get('total') === 'true' && { total: 3 }),
    };
  });
  return queries;
}

describe('the repository overview', () => {
  it('shows the red develop, the table with its total row and reloads on the live frame', async () => {
    const t = await taskWorld();
    t.clock.now = Date.parse(AT);
    const state = serveSummary(t);
    mount(t, `/o/${t.org}/repos`);
    expect(await screen.findByTestId('repos.blocked')).toHaveTextContent('dfxswiss/backend');
    expect(screen.getByTestId('repos.row.link')).toHaveAttribute('href', `/o/${t.org}/repos/dfxswiss/backend`);
    expect(screen.getByTestId('repos.total')).toHaveTextContent('Total');
    // the summary names what no column shows; the column totals stand once, in the total row
    expect(screen.getByTestId('repos.overview.figure.blocked')).toHaveTextContent('1');
    expect(screen.getByTestId('repos.overview.figure.superseded')).toHaveTextContent('0');
    expect(screen.queryByTestId('repos.overview.figure.open')).toBeNull();
    expect(screen.getAllByTestId('repos.read-at')).toHaveLength(1);
    expect(screen.queryByTestId('repos.reader.note')).toBeNull();
    expect(screen.queryByTestId('repos.manage')).toBeNull();
    expect(screen.queryByTestId('repos.ignored')).toBeNull();
    // the design's card table: the CI of each branch as a ring in its own column, the totals in the footer row
    const table = screen.getByTestId('repos.table');
    expect(
      within(table)
        .getAllByRole('columnheader')
        .map((cell) => cell.dataset.column),
    ).toEqual(['repo', 'develop', 'staging', 'main', 'open', 'ready', 'red', 'conflict', 'draft', 'issues', 'read']);
    expect(within(table).getByTestId('repos.table.footer')).toHaveAttribute('data-repo', 'total');
    const develop = within(table)
      .getAllByTestId('repos.ci')
      .find((cell) => cell.dataset.branch === 'develop')!;
    expect(within(develop).getByTestId('calm.state')).toHaveAttribute('data-tone', 'bad');
    // the tile of the blocked repositories filters the table
    const repos = () =>
      within(table)
        .queryAllByTestId('repos.table.row')
        .map((row) => row.dataset.repo);
    const every = repos();
    expect(every).toHaveLength(1);
    fireEvent.click(screen.getByTestId('repos.filter.blocked'));
    expect(screen.getByTestId('repos.filter.blocked')).toHaveAttribute('aria-pressed', 'true');
    expect(repos()).toEqual(every);
    // no repository has a superseded pull request
    fireEvent.click(screen.getByTestId('repos.filter.superseded'));
    expect(screen.getByTestId('repos.filter.blocked')).toHaveAttribute('aria-pressed', 'false');
    await waitFor(() => expect(repos()).toEqual([]));
    // the figures stay those of every repository
    expect(screen.getByTestId('repos.overview.figure.blocked')).toHaveTextContent('1');
    fireEvent.click(screen.getByTestId('repos.filter.clear'));
    await waitFor(() => expect(repos()).toEqual(every));
    const before = state.reads;
    act(() => frames.pulls(t.store, { org_id: t.org }));
    await waitFor(() => expect(state.reads).toBe(before + 1));
    state.fail = true;
    act(() => frames.pulls(t.store, { org_id: t.org }));
    const failed = await screen.findByTestId('repos.failed');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(failed).toHaveTextContent('The overview could not be read: Service unavailable');
  });

  it('reads ten repositories in the order of the hub and leads to all of them with its tile', async () => {
    const t = await taskWorld();
    const many = Array.from({ length: 14 }, (_, index) =>
      summaryRepo({
        id: `0190f000-0000-7000-8000-0000000a1${String(index).padStart(3, '0')}`,
        repo: `dfxswiss/r${index}`,
        blocked: index < 12,
        counts: { ...COUNTS, open: index },
      }),
    );
    const names = many.slice(0, 10).map((row) => row.repo);
    const state = serveSummary(t, () => summary(many, { blocked: 12, blocked_repos: names }));
    mount(t, `/o/${t.org}/repos`);
    const rows = () => screen.queryAllByTestId('repos.row.link').map((row) => row.textContent);
    await waitFor(() => expect(rows()).toHaveLength(10));
    expect(state.queries.map(String)).toEqual(['limit=10']);
    const all = screen.getByTestId('repos.overview.show-all');
    expect(all).toHaveTextContent('Show all 14');
    expect(all).toHaveAttribute('href', `/o/${t.org}/repos/all`);
    // the note names ten of the twelve blocked repositories and leads to the rest
    expect(screen.getByTestId('repos.blocked')).toHaveTextContent('dfxswiss/r9');
    expect(screen.getByTestId('repos.blocked')).not.toHaveTextContent('dfxswiss/r10');
    const blocked = screen.getByTestId('repos.blocked.show-all');
    expect(blocked).toHaveTextContent('Show all 12');
    expect(blocked).toHaveAttribute('href', `/o/${t.org}/repos/all?show=blocked`);
    // the order is the hub's, over all fourteen
    const header = within(screen.getByTestId('repos.table')).getAllByRole('columnheader');
    fireEvent.click(within(header.find((cell) => cell.dataset.column === 'open')!).getByRole('button'));
    await waitFor(() => expect(rows()[0]).toBe('dfxswiss/r13'));
    expect(state.queries.at(-1)!.toString()).toBe('sort=open_desc&limit=10');
    fireEvent.click(screen.getByTestId('repos.filter.blocked'));
    await waitFor(() => expect(screen.getByTestId('repos.overview.show-all')).toHaveTextContent('Show all 12'));
    expect(state.queries.at(-1)!.toString()).toBe('show=blocked&sort=open_desc&limit=10');
    expect(screen.getByTestId('repos.overview.show-all')).toHaveAttribute('href', `/o/${t.org}/repos/all?show=blocked`);
    // the search looks through all of them: it opens the list page with its text and the tile
    const reads = state.reads;
    fireEvent.change(screen.getByTestId('repos.filter.search'), { target: { value: ' r1 ' } });
    expect(state.reads).toBe(reads);
    fireEvent.submit(screen.getByRole('search'));
    expect(screen.getByTestId('address')).toHaveTextContent(`/o/${t.org}/repos/all?show=blocked#q=r1`);
    const found = await screen.findAllByTestId('repos.all.row');
    expect(found.map((row) => within(row).getByRole('link').textContent)).toEqual([
      'dfxswiss/r1',
      'dfxswiss/r10',
      'dfxswiss/r11',
    ]);
  });

  it('names no number of the filter before while the hub answers another one, on both pages', async () => {
    const t = await taskWorld();
    const rows = Array.from({ length: 14 }, (_, n) =>
      summaryRepo({ id: `0190f000-0000-7000-8000-00000000b0${10 + n}`, repo: `dfxswiss/r${n}`, blocked: n < 12 }),
    );
    let answer = () => {};
    t.client.on(`GET /v1/orgs/${t.org}/pulls/summary`, async (_body, target) => {
      const query = new URLSearchParams(target.split('?')[1] ?? '');
      if (query.has('show')) await new Promise<void>((resolve) => (answer = resolve));
      return chosen(summary(rows) as unknown as Answer, query);
    });
    const landing = mount(t, `/o/${t.org}/repos`);
    const all = () => screen.getByTestId('repos.overview.show-all');
    await waitFor(() => expect(all()).toHaveTextContent('Show all 14'));
    fireEvent.click(screen.getByTestId('repos.filter.blocked'));
    // the link leads to the blocked ones already: the number of all of them is not theirs
    expect(all()).toHaveAttribute('href', `/o/${t.org}/repos/all?show=blocked`);
    expect(all()).toHaveTextContent(/^Show all$/);
    expect(all()).not.toHaveAttribute('data-total');
    act(() => answer());
    await waitFor(() => expect(all()).toHaveTextContent('Show all 12'));
    landing.unmount();
    mount(t, `/o/${t.org}/repos/all`);
    await waitFor(() => expect(screen.getByTestId('repos.all.count')).toHaveTextContent(/^14 entries$/));
    fireEvent.change(screen.getByLabelText('Show'), { target: { value: 'blocked' } });
    expect(screen.queryByTestId('repos.all.count')).toBeNull();
    expect(screen.queryAllByTestId('repos.all.row')).toHaveLength(0);
    act(() => answer());
    await waitFor(() => expect(screen.getAllByTestId('repos.all.row')).toHaveLength(12));
    expect(screen.queryByTestId('repos.all.count')).toBeNull();
  });

  it('keeps the tile of the landing page on the list page as a filter of the hub', async () => {
    const t = await taskWorld();
    const state = serveSummary(t, () =>
      summary([
        summaryRepo(),
        summaryRepo({ id: '0190f000-0000-7000-8000-00000000a002', repo: 'dfxswiss/web', blocked: false }),
      ]),
    );
    mount(t, `/o/${t.org}/repos/all?show=blocked`);
    await waitFor(() => expect(screen.getAllByTestId('repos.all.row')).toHaveLength(1));
    expect(state.queries.map(String)).toEqual(['show=blocked']);
    // under a filter the page states no number (E-101)
    expect(screen.queryByTestId('repos.all.count')).toBeNull();
    fireEvent.change(screen.getByLabelText('Show'), { target: { value: 'superseded' } });
    expect(await screen.findByTestId('repos.empty')).toHaveTextContent('No repository matches');
    fireEvent.change(screen.getByLabelText('Show'), { target: { value: '' } });
    await waitFor(() => expect(screen.getAllByTestId('repos.all.row')).toHaveLength(2));
  });

  it('says in plain words that the reader is not configured', async () => {
    const t = await taskWorld();
    serveSummary(t, () =>
      summary([
        summaryRepo({ read_at: null, reader: { state: 'not_configured', reconcile_seconds: null, reset_at: null } }),
      ]),
    );
    mount(t, `/o/${t.org}/repos`);
    expect(await screen.findByTestId('repos.reader.note')).toHaveTextContent(
      "The hub's GitHub reader is not set up on this hub",
    );
    const cells = screen.getAllByTestId('repos.reader');
    expect(cells.map((cell) => cell.textContent)).toEqual(['not configured', 'not configured']);
    expect(screen.queryByTestId('repos.read-never')).toBeNull();
  });

  it('says until when GitHub throttles the reader', async () => {
    const t = await taskWorld();
    serveSummary(t, () =>
      summary([summaryRepo({ reader: { state: 'throttled', reconcile_seconds: null, reset_at: AT } })], { ignored: 1 }),
    );
    mount(t, `/o/${t.org}/repos`);
    expect(await screen.findByTestId('repos.reader.note')).toHaveTextContent('GitHub holds the hub');
    expect(screen.getByTestId('repos.ignored')).toHaveTextContent('1 open pull request you ignore is left out');
    for (const cell of screen.getAllByTestId('repos.reader')) {
      expect(cell).toHaveAttribute('data-state', 'throttled');
      expect(cell).toHaveTextContent(/^throttled until \S/);
    }
  });

  it('says that GitHub throttles the reader without a time when GitHub named none', async () => {
    const t = await taskWorld();
    serveSummary(t, () =>
      summary([summaryRepo({ reader: { state: 'throttled', reconcile_seconds: null, reset_at: null } })]),
    );
    mount(t, `/o/${t.org}/repos`);
    expect(await screen.findByTestId('repos.reader.note')).toHaveTextContent('GitHub holds the hub');
    for (const cell of screen.getAllByTestId('repos.reader')) expect(cell).toHaveTextContent(/^throttled$/);
    expect(screen.queryByTestId('repos.reader.reset')).toBeNull();
  });

  it('names why a read failed, a repository known only by its alias, one not read yet and ignored ones', async () => {
    const t = await taskWorld();
    serveSummary(t, () =>
      summary(
        [
          summaryRepo({ read_error: 'not_installed', blocked: false }),
          summaryRepo({
            id: '0190f000-0000-7000-8000-00000000a002',
            repo: null,
            alias: 'app',
            read_at: null,
            read_error: 'alias_unmapped',
            blocked: false,
            counts: { ...ZERO, open_issues: null },
          }),
          summaryRepo({
            id: '0190f000-0000-7000-8000-00000000a003',
            repo: 'dfxswiss/web',
            read_at: null,
            blocked: false,
          }),
          summaryRepo({ id: '0190f000-0000-7000-8000-00000000a004', repo: 'dfxswiss/x', read_error: 'new_code' }),
        ],
        { ignored: 3 },
      ),
    );
    mount(t, `/o/${t.org}/repos`);
    const errors = await screen.findAllByTestId('repos.read-error');
    expect(errors.map((item) => item.textContent)).toEqual([
      "read failed: the hub's GitHub App is not installed on this repository",
      'read failed: the hub does not know which repository this name stands for',
      'read failed',
    ]);
    expect(screen.getByTestId('repos.row.alias')).toHaveTextContent('app');
    expect(screen.getByTestId('repos.read-never')).toHaveTextContent('not read yet');
    expect(screen.getByTestId('repos.ignored')).toHaveTextContent('3 open pull requests you ignore');
    expect(screen.getByTestId('repos.blocked')).toHaveTextContent('dfxswiss/x');
  });

  it('narrows the table by a tile until it is pressed again, asks the hub for the order of a column and leads to every repository', async () => {
    const t = await taskWorld();
    const id = (n: number) => `0190f000-0000-7000-8000-00000000a0${String(n).padStart(2, '0')}`;
    // eleven repositories: one is known only by its alias, one was never read (no open issues), one has a superseded one
    const state = serveSummary(t, () =>
      summary(
        Array.from({ length: 11 }, (_, index) =>
          summaryRepo({
            id: id(index),
            ...(index === 3 ? { repo: null, alias: 'aaa' } : { repo: `dfxswiss/r${index}` }),
            blocked: false,
            counts: { ...ZERO, open: index === 7 ? 40 : index, superseded: index === 5 ? 2 : 0, open_issues: null },
          }),
        ),
      ),
    );
    mount(t, `/o/${t.org}/repos`);
    const rows = () => screen.queryAllByTestId('repos.table.row').map((row) => row.dataset.repo);
    await waitFor(() => expect(rows()).toHaveLength(10));
    // the table holds ten rows: the way to all of them with their number
    const all = screen.getByTestId('repos.overview.show-all');
    expect(all).toHaveTextContent('Show all 11');
    expect(all).toHaveAttribute('href', `/o/${t.org}/repos/all`);
    const tile = screen.getByTestId('repos.filter.superseded');
    fireEvent.click(tile);
    await waitFor(() => expect(rows()).toEqual([id(5)]));
    fireEvent.click(tile);
    expect(tile).toHaveAttribute('aria-pressed', 'false');
    await waitFor(() => expect(rows()).toHaveLength(10));
    // a column orders over all eleven, so the hub does it
    const sortBy = (column: string) =>
      fireEvent.click(screen.getAllByTestId('repos.table.sort').find((button) => button.dataset.column === column)!);
    sortBy('repo');
    await waitFor(() => expect(state.queries.at(-1)!.get('sort')).toMatch(/^name_/));
    sortBy('open');
    await waitFor(() => expect(rows().slice(0, 3)).toEqual([id(7), id(10), id(9)]));
    sortBy('open');
    await waitFor(() => expect(rows().slice(0, 3)).toEqual([id(0), id(1), id(2)]));
    expect(state.queries.at(-1)!.toString()).toBe('sort=open_asc&limit=10');
  });

  it('shows the empty landing page', async () => {
    const t = await taskWorld();
    serveSummary(t, () => summary([]));
    mount(t, `/o/${t.org}/repos`);
    expect(await screen.findByTestId('repos.empty')).toHaveTextContent('no core repository');
  });

  it('lists every repository on its sub-page', async () => {
    const t = await taskWorld();
    serveSummary(t, () =>
      summary([summaryRepo(), summaryRepo({ id: '0190f000-0000-7000-8000-00000000a002', repo: null, alias: 'app' })]),
    );
    mount(t, `/o/${t.org}/repos/all`);
    const rows = await screen.findAllByTestId('repos.all.row');
    expect(rows[0]).toHaveTextContent('dfxswiss/backend');
    expect(rows[0]).toHaveTextContent('Open 2 · Conflicts 0 · Red CI 0');
    expect(rows[0]).toHaveTextContent('develop red');
    expect(within(rows[0]!).getByRole('link')).toHaveAttribute('href', `/o/${t.org}/repos/dfxswiss/backend`);
    expect(rows[1]).toHaveTextContent('app');
    expect(within(rows[1]!).queryByRole('link')).toBeNull();
  });

  it('says why the sub-page cannot be read', async () => {
    const t = await taskWorld();
    const state = serveSummary(t);
    state.fail = true;
    mount(t, `/o/${t.org}/repos/all`);
    expect(await screen.findByTestId('repos.failed')).toHaveAttribute('data-code', 'unavailable');
    // the reader reads it again on the page itself
    state.fail = false;
    fireEvent.click(screen.getByTestId('repos.reload'));
    expect(await screen.findByTestId('repos.all.row')).toHaveTextContent('dfxswiss/backend');
    expect(screen.queryByTestId('repos.failed')).toBeNull();
    expect(state.reads).toBe(2);
  });

  it.each([
    ['', '', ['dfxswiss/middle', 'dfxswiss/zebra', 'dfxswiss/alpha']],
    ['?sort=name', 'sort=name_asc', ['dfxswiss/alpha', 'dfxswiss/middle', 'dfxswiss/zebra']],
    ['?sort=open', 'sort=open_desc', ['dfxswiss/zebra', 'dfxswiss/alpha', 'dfxswiss/middle']],
    // no order of the list: the hub's own one
    ['?sort=toString', '', ['dfxswiss/middle', 'dfxswiss/zebra', 'dfxswiss/alpha']],
  ])('asks the hub for all repositories in the order the address %s says', async (search, asked, order) => {
    const t = await taskWorld();
    const repo = (name: string, open: number) =>
      summaryRepo({
        id: `0190f000-0000-7000-8000-0000000c000${open}`,
        repo: `dfxswiss/${name}`,
        counts: { ...ZERO, open },
      });
    const state = serveSummary(t, () => summary([repo('middle', 1), repo('zebra', 9), repo('alpha', 4)]));
    mount(t, `/o/${t.org}/repos/all${search}`);
    const rows = await screen.findAllByTestId('repos.all.row');
    expect(rows.map((row) => /dfxswiss\/(?:alpha|middle|zebra)/.exec(row.textContent!)?.[0])).toEqual(order);
    expect(state.queries.map(String)).toEqual([asked]);
  });
});

describe('a repository', () => {
  it('shows its pull requests with tasks and links, and its facts', async () => {
    const t = await taskWorld();
    const state = serveSummary(t);
    const queries = servePulls(t);
    mount(t, `/o/${t.org}/repos/DFXswiss/Backend`);
    const rows = await screen.findAllByTestId('repos.pull');
    expect(rows.map((row) => row.getAttribute('data-number'))).toEqual(['1', '2']);
    expect(queries[0]!.toString()).toBe('repo=DFXswiss%2FBackend&limit=5&total=true');
    expect(within(rows[0]!).getByRole('link', { name: /#1 Change 1/ })).toHaveAttribute(
      'href',
      'https://github.com/dfxswiss/backend/pull/1',
    );
    const tasks = screen.getAllByTestId('repos.pull.task');
    expect(tasks[0]).toHaveAttribute('href', `/o/${t.org}/t/${TASK}`);
    expect(tasks[0]).toHaveTextContent('Task #4');
    expect(tasks[1]).toHaveTextContent('no task');
    expect(rows[0]).toHaveTextContent('ready to merge');
    expect(rows[1]).toHaveTextContent('changes requested');
    expect(state.queries.map(String)).toEqual(['repo=DFXswiss%2FBackend&limit=1']);
    const facts = screen.getByTestId('repos.repo.facts');
    expect(facts).toHaveTextContent('Issues 3');
    expect(facts).toHaveTextContent('develop red');
    expect(screen.getByTestId('repos.repo.github')).toHaveAttribute('href', 'https://github.com/DFXswiss/Backend');
    expect(screen.getByTestId('repos.blocked')).toBeInTheDocument();
    // three are no more than ten: no link to a list page, and no further page is read
    expect(screen.queryByTestId('repos.repo.show-all')).toBeNull();
    expect(queries).toHaveLength(1);
  });

  it.each([
    [
      'en',
      'waiting',
      'Not ready to merge – Every required check: The aggregate status of the light checks judged an earlier definition',
      'ready to merge',
    ],
    [
      'de',
      'wartet',
      'Nicht bereit zum Mergen – Alle verlangten Prüfungen: Der Sammelstatus der leichten Prüfungen beurteilte eine',
      'bereit zum Merge',
    ],
  ] as const)('names the condition that holds a pull request, in %s', async (locale, word, line, ready) => {
    const t = await taskWorld();
    serveSummary(t);
    const hold = { kind: 'all_checks', found: { code: 'aggregate_earlier', values: {} } };
    const held = pullRow(1, { class: 'waiting', merge_ready: false, merge_hold: hold });
    t.client.on(`GET /v1/orgs/${t.org}/pulls`, () => ({ pulls: [held, pullRow(2)], more: false, next: null }));
    mount(t, `/o/${t.org}/repos/dfxswiss/backend`, locale);
    const [first, second] = await screen.findAllByTestId('repos.pull');
    expect(within(first!).getByTestId('repos.pull.class')).toHaveTextContent(word);
    expect(within(first!).getByTestId('repos.pull.hold')).toHaveTextContent(line);
    expect(within(second!).getByTestId('repos.pull.class')).toHaveTextContent(ready);
    expect(within(second!).queryByTestId('repos.pull.hold')).toBeNull();
  });

  it('shows five pull requests and leads with the number of the hub and the filters to all of them', async () => {
    const t = await taskWorld();
    serveSummary(t);
    const queries: string[] = [];
    let total: number | undefined = 1000;
    t.client.on(`GET /v1/orgs/${t.org}/pulls`, (_body, target) => {
      queries.push(target.split('?')[1] ?? '');
      const pulls = Array.from({ length: 5 }, (_, index) => pullRow(index + 1));
      return { pulls, more: true, next: pulls[4]!.id, total };
    });
    mount(t, `/o/${t.org}/repos/dfxswiss/backend?class=draft&author=other&release=1`);
    expect(await screen.findAllByTestId('repos.pull')).toHaveLength(5);
    const all = screen.getByTestId('repos.repo.show-all');
    expect(all).toHaveTextContent('Show all 1,000');
    expect(all).toHaveAttribute('href', `/o/${t.org}/repos/dfxswiss/backend/pulls?class=draft&author=other&release=1`);
    // the hub counts up to 1,000: one more says that there are more, never a number that is not true
    total = 1001;
    act(() => frames.pulls(t.store, { org_id: t.org }));
    await waitFor(() =>
      expect(screen.getByTestId('repos.repo.show-all')).toHaveTextContent('Show all, more than 1,000'),
    );
    // a hub that names no number: five of more are never shown as all of them
    total = undefined;
    act(() => frames.pulls(t.store, { org_id: t.org }));
    await waitFor(() => expect(screen.getByTestId('repos.repo.show-all')).toHaveTextContent(/^Show all$/));
    expect(queries).toEqual(
      Array(3).fill('repo=dfxswiss%2Fbackend&class=draft&author=other&release=1&limit=5&total=true'),
    );
  });

  it('leads to the search of the list page however few there are, and an old address with a search goes on there', async () => {
    const t = await taskWorld();
    serveSummary(t);
    const queries = servePulls(t);
    const page = `/o/${t.org}/repos/dfxswiss/backend`;
    const view = mount(t, `${page}?class=draft`);
    expect(await screen.findAllByTestId('repos.pull')).toHaveLength(2);
    expect(screen.queryByTestId('repos.repo.show-all')).toBeNull();
    const open = screen.getByTestId('repos.repo.search.open');
    expect(open).toHaveTextContent('Search a pull request');
    expect(open).toHaveAttribute('href', `${page}/pulls?class=draft`);
    view.unmount();
    queries.length = 0;
    mount(t, `${page}?class=draft#q=%232`);
    await waitFor(() => expect(screen.getAllByTestId('repos.pull').map((row) => row.dataset.number)).toEqual(['2']));
    expect(screen.getByTestId('address')).toHaveTextContent(`${page}/pulls?class=draft#q=%232`);
    expect(screen.getByTestId('calm.filter.search')).toHaveValue('#2');
    // the landing page read nothing on the way
    expect(queries.every((query) => !query.has('total') && query.get('class') === 'draft')).toBe(true);
    // the way back leads to the page itself, not to the search again
    fireEvent.click(screen.getByTestId('repos.repo.all.back'));
    expect(screen.getByTestId('address')).toHaveTextContent(new RegExp(`${page}\\?class=draft$`));
    expect(await screen.findByTestId('repos.repo.search.open')).toBeVisible();
  });

  it('filters by an author typed by name on both pages and clears it with its chip', async () => {
    for (const page of ['', '/pulls']) {
      const t = await taskWorld();
      serveSummary(t);
      const queries = servePulls(t);
      const view = mount(t, `/o/${t.org}/repos/dfxswiss/backend${page}?task=none`);
      await screen.findAllByTestId('repos.pull');
      fireEvent.click(screen.getByTestId('calm.filter.more'));
      const field = screen.getByTestId('repos.repo.author');
      fireEvent.change(field, { target: { value: ' other ' } });
      expect(queries.at(-1)!.get('author')).toBeNull();
      // the button, as a person presses it: the browser checks the form first, which a dispatched event would skip
      fireEvent.click(screen.getByTestId('repos.repo.author.set'));
      await waitFor(() => expect(queries.at(-1)!.get('author')).toBe('other'));
      expect(screen.getByTestId('repos.repo.author')).toHaveValue('other');
      // a name the hub does not take never reaches it
      fireEvent.change(screen.getByTestId('repos.repo.author'), { target: { value: 'not one name' } });
      expect(screen.getByTestId('repos.repo.author')).toBeInvalid();
      fireEvent.click(screen.getByTestId('repos.repo.author.set'));
      expect(screen.getByTestId('address')).toHaveTextContent('author=other');
      const chip = screen.getAllByTestId('calm.filter.chip').find((found) => found.dataset.key === 'author')!;
      fireEvent.click(chip);
      await waitFor(() => expect(queries.at(-1)!.get('author')).toBeNull());
      // the field follows the address
      expect(screen.getByTestId('repos.repo.author')).toHaveValue('');
      fireEvent.click(screen.getByTestId('calm.filter.reset'));
      await waitFor(() => expect(queries.at(-1)!.get('task')).toBeNull());
      view.unmount();
    }
  });

  it('lists every pull request on its list page while scrolling and leads back with the filters', async () => {
    const t = await taskWorld();
    serveSummary(t);
    const queries = servePulls(t);
    mount(t, `/o/${t.org}/repos/dfxswiss/backend/pulls?class=draft`);
    await screen.findAllByTestId('repos.pull');
    expect(queries[0]!.toString()).toBe('repo=dfxswiss%2Fbackend&class=draft&limit=50');
    expect(screen.getByTestId('repos.repo.all.back')).toHaveAttribute(
      'href',
      `/o/${t.org}/repos/dfxswiss/backend?class=draft`,
    );
    readOn('repos.repo.all.rows');
    await waitFor(() => expect(screen.getAllByTestId('repos.pull')).toHaveLength(3));
    expect(queries[1]!.get('after')).toBe('0190f000-0000-7000-8000-0000000b0002');
    expect(queries[1]!.get('limit')).toBe('50');
  });

  it('names the number of a filter of the hub alone, and "x of y" once the search narrows its rows', async () => {
    const t = await taskWorld();
    serveSummary(t);
    t.client.on(`GET /v1/orgs/${t.org}/pulls`, () => ({
      pulls: [pullRow(1), pullRow(2)],
      more: false,
      next: null,
    }));
    mount(t, `/o/${t.org}/repos/dfxswiss/backend/pulls?class=draft&author=other`);
    expect(await screen.findAllByTestId('repos.pull')).toHaveLength(2);
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'Change 2' } });
    expect(screen.getAllByTestId('repos.pull').map((row) => row.dataset.number)).toEqual(['2']);
    expect(screen.queryByTestId('repos.repo.all.count')).toBeNull();
  });

  it('reads the first page of the list page again on request after it failed', async () => {
    const t = await taskWorld();
    serveSummary(t);
    let fail = true;
    let reads = 0;
    t.client.on(`GET /v1/orgs/${t.org}/pulls`, () => {
      reads += 1;
      if (fail) throw new HubError('unavailable', 503);
      return { pulls: [pullRow(1)], more: false, next: null };
    });
    mount(t, `/o/${t.org}/repos/dfxswiss/backend/pulls`);
    const failed = await screen.findByTestId('repos.repo.all.failed');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(screen.queryByTestId('repos.repo.all.empty')).toBeNull();
    expect(reads).toBe(1);
    fireEvent.click(screen.getByTestId('repos.repo.all.reload'));
    expect(screen.getByTestId('repos.repo.all.empty')).toHaveTextContent('Reading the pull requests…');
    // a second failure offers it again
    expect(await screen.findByTestId('repos.repo.all.failed')).toBeInTheDocument();
    expect(reads).toBe(2);
    fail = false;
    fireEvent.click(screen.getByTestId('repos.repo.all.reload'));
    expect((await screen.findAllByTestId('repos.pull')).map((row) => row.dataset.number)).toEqual(['1']);
    expect(screen.queryByTestId('repos.repo.all.failed')).toBeNull();
  });

  it('orders the whole list by age, and reads the further pages for it', async () => {
    const t = await taskWorld();
    serveSummary(t);
    const queries = servePulls(t);
    mount(t, `/o/${t.org}/repos/dfxswiss/backend/pulls`);
    await waitFor(() => expect(screen.getAllByTestId('repos.pull')).toHaveLength(2));
    const numbers = () => screen.getAllByTestId('repos.pull').map((node) => /#(\d+)/.exec(node.textContent)![1]);
    fireEvent.change(screen.getByTestId('repos.repo.all.sort'), { target: { value: 'oldest' } });
    await waitFor(() => expect(numbers()).toEqual(['1', '2', '4']));
    expect(queries).toHaveLength(2);
  });

  it('orders the list by the last change, the newest first', async () => {
    const t = await taskWorld();
    serveSummary(t);
    const at = (number: number, day: number) => pullRow(number, { updated_at: `2026-12-${day}T12:00:00.000Z` });
    t.client.on(`GET /v1/orgs/${t.org}/pulls`, () => ({
      pulls: [at(9, 10), at(7, 12), at(5, 11)],
      more: false,
      next: null,
    }));
    mount(t, `/o/${t.org}/repos/dfxswiss/backend/pulls`);
    const numbers = () => screen.queryAllByTestId('repos.pull').map((row) => row.dataset.number);
    await waitFor(() => expect(numbers()).toEqual(['9', '7', '5']));
    fireEvent.change(screen.getByTestId('repos.repo.all.sort'), { target: { value: 'updated' } });
    await waitFor(() => expect(numbers()).toEqual(['7', '5', '9']));
  });

  it('names no blocked branch where none is red, and says that no pull request is open', async () => {
    const t = await taskWorld();
    serveSummary(t, () => summary([summaryRepo({ blocked: false })], { blocked: 0 }));
    t.client.on(`GET /v1/orgs/${t.org}/pulls`, () => ({ pulls: [], more: false, next: null, total: 0 }));
    mount(t, `/o/${t.org}/repos/dfxswiss/backend`);
    expect(await screen.findByTestId('repos.repo.empty')).toBeVisible();
    expect(await screen.findByTestId('repos.repo.facts')).toBeVisible();
    expect(screen.queryByTestId('repos.blocked')).toBeNull();
    expect(screen.queryByTestId('repos.repo.pulls')).toBeNull();
  });

  it('sends the filters of the address and the switches for release and ignored pull requests to the hub', async () => {
    const t = await taskWorld();
    serveSummary(t);
    const queries = servePulls(t);
    mount(t, `/o/${t.org}/repos/dfxswiss/backend?class=draft&author=other&task=none`);
    await screen.findAllByTestId('repos.pull');
    expect(queries[0]!.toString()).toBe(
      'repo=dfxswiss%2Fbackend&class=draft&author=other&task=none&limit=5&total=true',
    );
    fireEvent.click(screen.getByTestId('repos.repo.release'));
    await waitFor(() =>
      expect(screen.getAllByTestId('repos.pull').map((row) => row.dataset.class)).toEqual(['release']),
    );
    expect(queries.at(-1)!.get('release')).toBe('1');
    // one fixed label per switch; its state is aria-pressed alone
    expect(screen.getByRole('button', { name: 'Release pull requests', pressed: true })).toBe(
      screen.getByTestId('repos.repo.release'),
    );
    expect(screen.getByTestId('repos.repo.ignored')).toHaveTextContent(/^Show ignored$/);
    expect(screen.getByTestId('repos.repo.ignored')).toHaveAttribute('aria-pressed', 'false');
    fireEvent.click(screen.getByTestId('repos.repo.release'));
    expect(screen.getByRole('button', { name: 'Release pull requests', pressed: false })).toBe(
      screen.getByTestId('repos.repo.release'),
    );
    fireEvent.click(screen.getByTestId('repos.repo.ignored'));
    await waitFor(() => expect(screen.getAllByTestId('repos.pull').map((row) => row.dataset.number)).toEqual(['5']));
    expect(queries.at(-1)!.get('ignored')).toBe('1');
    expect(screen.getByTestId('repos.repo.ignored')).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByTestId('repos.repo.ignored')).toHaveTextContent(/^Show ignored$/);
    expect(screen.getByTestId('repos.pull.ignored')).toHaveTextContent('ignored by you');
    // switched off again: the hub lists the pull requests the user does not ignore
    fireEvent.click(screen.getByTestId('repos.repo.ignored'));
    await waitFor(() =>
      expect(screen.getAllByTestId('repos.pull').map((row) => row.dataset.number)).toEqual(['1', '2']),
    );
    expect(queries.at(-1)!.get('ignored')).toBeNull();
    expect(screen.getByTestId('repos.repo.ignored')).toHaveAttribute('aria-pressed', 'false');
  });

  it('lists exactly the pull requests of a count of the overview page, without the switches that contradict it', async () => {
    const t = await taskWorld();
    serveSummary(t);
    const queries = servePulls(t);
    mount(t, `/o/${t.org}/repos/dfxswiss/backend?counted=review&release=1`);
    await screen.findAllByTestId('repos.pull');
    expect(queries[0]!.toString()).toBe('repo=dfxswiss%2Fbackend&counted_as=review&limit=5&total=true');
    const filter = screen.getByTestId('calm.filter.chip');
    expect(filter).toHaveTextContent('Counts on the GitHub overview as: in review');
    for (const id of ['release', 'ignored']) expect(screen.queryByTestId(`repos.repo.${id}`)).toBeNull();
    // the count of the summary leaves the ignored ones out, this list does not: never both
    expect(await screen.findByTestId('repos.repo.facts')).not.toHaveTextContent('Open');
    // without the count, the switches are back
    fireEvent.click(filter);
    await waitFor(() => expect(queries.at(-1)!.get('counted_as')).toBeNull());
    expect(screen.getByTestId('repos.repo.ignored')).toBeInTheDocument();
    expect(screen.getByTestId('repos.repo.facts')).toHaveTextContent('Open');
  });

  it('drops the failure of a first page a newer read replaced', async () => {
    const t = await taskWorld();
    serveSummary(t);
    const held: { fail?: () => void } = {};
    let reads = 0;
    t.client.on(`GET /v1/orgs/${t.org}/pulls`, async () => {
      reads += 1;
      if (reads === 1) {
        await new Promise<void>((resolve) => (held.fail = resolve));
        throw new HubError('unavailable', 503);
      }
      return { pulls: [pullRow(1)], more: false, next: null };
    });
    mount(t, `/o/${t.org}/repos/dfxswiss/backend`);
    await waitFor(() => expect(held.fail).toBeDefined());
    act(() => frames.pulls(t.store, { org_id: t.org }));
    await screen.findAllByTestId('repos.pull');
    await act(async () => {
      held.fail!();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(screen.queryByTestId('repos.failed')).toBeNull();
    expect(screen.getAllByTestId('repos.pull').map((row) => row.dataset.number)).toEqual(['1']);
  });

  it('says that the open issues of a repository were never read', async () => {
    const t = await taskWorld();
    serveSummary(t, () => summary([summaryRepo({ counts: { ...ZERO, open: 2, open_issues: null } })]));
    servePulls(t);
    mount(t, `/o/${t.org}/repos/dfxswiss/backend`);
    const facts = await screen.findByTestId('repos.repo.facts');
    expect(facts).toHaveTextContent('Open 2');
    expect(facts).toHaveTextContent('Issues –');
  });

  it('keeps the pull requests when a further page fails, and drops that failure with a new first page', async () => {
    const t = await taskWorld();
    serveSummary(t);
    const held: { reject?: () => void } = {};
    let mode: 'fail' | 'hold' = 'fail';
    t.client.on(`GET /v1/orgs/${t.org}/pulls`, async (_body, target) => {
      const query = new URLSearchParams(target.split('?')[1] ?? '');
      if (query.get('after') !== null) {
        if (mode === 'fail') throw new HubError('unavailable', 503);
        await new Promise<void>((resolve) => (held.reject = resolve));
        throw new HubError('unavailable', 503);
      }
      return { pulls: [pullRow(1)], more: true, next: '0190f000-0000-7000-8000-0000000b0001' };
    });
    mount(t, `/o/${t.org}/repos/dfxswiss/backend/pulls`);
    await screen.findAllByTestId('repos.pull');
    readOn('repos.repo.all.rows');
    expect(await screen.findByTestId('repos.repo.all.rows.retry')).toBeInTheDocument();
    expect(screen.getAllByTestId('repos.pull').map((row) => row.dataset.number)).toEqual(['1']);
    expect(screen.queryByTestId('repos.repo.all.failed')).toBeNull();
    // a live frame reads the first page again; a further page that fails after a newer first page arrived is dropped
    mode = 'hold';
    act(() => frames.pulls(t.store, { org_id: t.org }));
    await waitFor(() => expect(screen.queryByTestId('repos.repo.all.rows.retry')).toBeNull());
    readOn('repos.repo.all.rows');
    await waitFor(() => expect(held.reject).toBeDefined());
    act(() => frames.pulls(t.store, { org_id: t.org }));
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    await act(async () => {
      held.reject!();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(screen.queryByTestId('repos.repo.all.failed')).toBeNull();
    expect(screen.queryByTestId('repos.repo.all.rows.retry')).toBeNull();
    expect(screen.getAllByTestId('repos.pull').map((row) => row.dataset.number)).toEqual(['1']);
  });

  it('drops a further page of the previous filter that arrives after the filter changed', async () => {
    const t = await taskWorld();
    serveSummary(t);
    const held: { release?: () => void } = {};
    t.client.on(`GET /v1/orgs/${t.org}/pulls`, async (_body, target) => {
      const query = new URLSearchParams(target.split('?')[1] ?? '');
      if (query.get('after') !== null) {
        await new Promise<void>((resolve) => (held.release = resolve));
        return { pulls: [pullRow(4)], more: false, next: null };
      }
      if (query.get('ignored') === '1') return { pulls: [pullRow(5, { ignored: true })], more: false, next: null };
      return { pulls: [pullRow(1)], more: true, next: '0190f000-0000-7000-8000-0000000b0001' };
    });
    mount(t, `/o/${t.org}/repos/dfxswiss/backend/pulls`);
    await screen.findAllByTestId('repos.pull');
    readOn('repos.repo.all.rows');
    await waitFor(() => expect(held.release).toBeDefined());
    fireEvent.click(screen.getByTestId('repos.repo.ignored'));
    await waitFor(() => expect(screen.getAllByTestId('repos.pull').map((row) => row.dataset.number)).toEqual(['5']));
    await act(async () => {
      held.release!();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(screen.getAllByTestId('repos.pull').map((row) => row.dataset.number)).toEqual(['5']);
  });

  it('reads no further page of the old list while the first page of a new filter is on its way', async () => {
    const t = await taskWorld();
    serveSummary(t);
    const held: { first?: () => void } = {};
    const further: URLSearchParams[] = [];
    t.client.on(`GET /v1/orgs/${t.org}/pulls`, async (_body, target) => {
      const query = new URLSearchParams(target.split('?')[1] ?? '');
      if (query.get('after') !== null) {
        further.push(query);
        return { pulls: [pullRow(4)], more: false, next: null };
      }
      if (query.get('ignored') === '1') {
        await new Promise<void>((resolve) => (held.first = resolve));
        return { pulls: [pullRow(50, { ignored: true })], more: false, next: null };
      }
      return {
        pulls: [pullRow(1), pullRow(2)],
        more: true,
        next: '0190f000-0000-7000-8000-0000000b0002',
      };
    });
    mount(t, `/o/${t.org}/repos/dfxswiss/backend/pulls`);
    await screen.findAllByTestId('repos.pull');
    // while the new filter's first page is on its way, neither the old rows nor the end that reads more of them stand
    // under it
    fireEvent.click(screen.getByTestId('repos.repo.ignored'));
    await waitFor(() => expect(held.first).toBeDefined());
    expect(screen.queryAllByTestId('repos.pull')).toEqual([]);
    expect(screen.queryByTestId('repos.repo.all.rows.older')).toBeNull();
    expect(screen.getByTestId('repos.repo.all.empty')).toHaveTextContent('Reading the pull requests…');
    await act(async () => {
      held.first!();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(screen.getAllByTestId('repos.pull').map((row) => row.dataset.number)).toEqual(['50']);
    expect(further).toHaveLength(0);
  });

  it('brings the rows of a filter back only with a new answer', async () => {
    const t = await taskWorld();
    serveSummary(t);
    const held: Record<string, () => void> = {};
    let first = true;
    t.client.on(`GET /v1/orgs/${t.org}/pulls`, async (_body, target) => {
      const ignored = new URLSearchParams(target.split('?')[1] ?? '').get('ignored') === '1';
      if (first) {
        first = false;
        return { pulls: [pullRow(1)], more: true, next: '0190f000-0000-7000-8000-0000000b0001' };
      }
      await new Promise<void>((resolve) => (held[ignored ? 'between' : 'back'] = resolve));
      return { pulls: [pullRow(ignored ? 50 : 7, { ignored })], more: false, next: null };
    });
    mount(t, `/o/${t.org}/repos/dfxswiss/backend/pulls`);
    await screen.findByTestId('repos.pull');
    fireEvent.click(screen.getByTestId('repos.repo.ignored'));
    await waitFor(() => expect(held.between).toBeDefined());
    // back at the first filter before the one between is answered: its old rows stay away until it is read again
    fireEvent.click(screen.getByTestId('repos.repo.ignored'));
    await waitFor(() => expect(held.back).toBeDefined());
    expect(screen.queryAllByTestId('repos.pull')).toEqual([]);
    expect(screen.getByTestId('repos.repo.all.empty')).toHaveTextContent('Reading the pull requests…');
    await act(async () => {
      held.between!();
      held.back!();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(screen.getAllByTestId('repos.pull').map((row) => row.dataset.number)).toEqual(['7']);
  });

  it('keeps the rows while a live frame reads them again, and reads no further page after their old end', async () => {
    const t = await taskWorld();
    serveSummary(t);
    const cursor = (n: number) => `0190f000-0000-7000-8000-0000000b000${n}`;
    const held: { frame?: () => void } = {};
    const further: (string | null)[] = [];
    let first = true;
    t.client.on(`GET /v1/orgs/${t.org}/pulls`, async (_body, target) => {
      const after = new URLSearchParams(target.split('?')[1] ?? '').get('after');
      if (after !== null) {
        further.push(after);
        return { pulls: [pullRow(4)], more: false, next: null };
      }
      if (first) {
        first = false;
        return { pulls: [pullRow(1), pullRow(2)], more: true, next: cursor(2) };
      }
      await new Promise<void>((resolve) => (held.frame = resolve));
      return { pulls: [pullRow(1), pullRow(3)], more: true, next: cursor(3) };
    });
    const numbers = () => screen.getAllByTestId('repos.pull').map((row) => row.dataset.number);
    const more = () =>
      act(async () => {
        readOn('repos.repo.all.rows');
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
    mount(t, `/o/${t.org}/repos/dfxswiss/backend/pulls`);
    await screen.findAllByTestId('repos.pull');
    act(() => frames.pulls(t.store, { org_id: t.org }));
    await waitFor(() => expect(held.frame).toBeDefined());
    expect(numbers()).toEqual(['1', '2']);
    await more();
    expect(further).toEqual([]);
    expect(numbers()).toEqual(['1', '2']);
    await act(async () => {
      held.frame!();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(numbers()).toEqual(['1', '3']);
    await more();
    expect(further).toEqual([cursor(3)]);
    expect(numbers()).toEqual(['1', '3', '4']);
  });

  it('reads further pages again once the first page of a live frame arrived', async () => {
    const t = await taskWorld();
    serveSummary(t);
    const queries = servePulls(t);
    mount(t, `/o/${t.org}/repos/dfxswiss/backend/pulls`);
    await screen.findAllByTestId('repos.pull');
    const before = queries.length;
    act(() => frames.pulls(t.store, { org_id: t.org }));
    await waitFor(() => expect(queries.length).toBe(before + 1));
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    readOn('repos.repo.all.rows');
    await waitFor(() => expect(screen.getAllByTestId('repos.pull')).toHaveLength(3));
    expect(queries.at(-1)!.get('after')).toBe('0190f000-0000-7000-8000-0000000b0002');
  });

  it('ignores and unignores a pull request for the user and reads the page again', async () => {
    const t = await taskWorld();
    const state = serveSummary(t);
    servePulls(t);
    const row = '0190f000-0000-7000-8000-00000000c001';
    const ignored = pullRow(5).id as string;
    let refuse = false;
    t.client
      .on(`POST /v1/orgs/${t.org}/pulls/ignores`, () => {
        if (refuse) throw new HubError('not_found', 404);
        return { id: row, pull_id: pullRow(1).id, added: true };
      })
      .on(`GET /v1/orgs/${t.org}/pulls/ignores`, () => ({
        ignores: [
          {
            id: row,
            pull_id: ignored,
            repo: 'dfxswiss/backend',
            alias: null,
            number: 5,
            title: 'x',
            state: 'open',
            created_at: AT,
          },
        ],
        max: 500,
      }))
      .on(`POST /v1/orgs/${t.org}/pulls/ignores/${row}/remove`, () => ({ id: row, pull_id: ignored, removed: true }));
    mount(t, `/o/${t.org}/repos/dfxswiss/backend`);
    const buttons = await screen.findAllByTestId('repos.pull.ignore');
    expect(buttons[0]).toHaveTextContent('Ignore');
    // each row's button names its pull request, so assistive technology tells the rows apart
    expect(screen.getByRole('button', { name: 'Ignore #1 Change 1' })).toBe(buttons[0]);
    expect(screen.getByRole('button', { name: 'Ignore #2 Change 2' })).toBe(buttons[1]);
    const reads = state.reads;
    fireEvent.click(buttons[0]!);
    await waitFor(() => expect(state.reads).toBe(reads + 1));
    expect(t.client.of(`POST /v1/orgs/${t.org}/pulls/ignores`)[0]!.body).toEqual({
      repo: 'dfxswiss/backend',
      number: 1,
    });
    refuse = true;
    fireEvent.click(screen.getAllByTestId('repos.pull.ignore')[1]!);
    expect(await screen.findByTestId('repos.pull.ignore.failed')).toHaveTextContent('The change was refused');
    fireEvent.click(screen.getByTestId('repos.repo.ignored'));
    await waitFor(() => expect(screen.getAllByTestId('repos.pull').map((item) => item.dataset.number)).toEqual(['5']));
    const unignore = screen.getByTestId('repos.pull.ignore');
    expect(unignore).toHaveTextContent('Unignore');
    expect(unignore).toHaveAccessibleName('Unignore #5 Change 5');
    fireEvent.click(unignore);
    await waitFor(() => expect(t.client.of(`POST /v1/orgs/${t.org}/pulls/ignores/${row}/remove`)).toHaveLength(1));
  });

  it('names an unnumbered and an ended task, and says why the pull requests cannot be read', async () => {
    const t = await taskWorld();
    serveSummary(t);
    let fail = false;
    t.client.on(`GET /v1/orgs/${t.org}/pulls`, () => {
      if (fail) throw new HubError('not_found', 404);
      return {
        pulls: [
          pullRow(1, { task: taskOf({ number: null }) }),
          pullRow(2, { task: taskOf({ living: false, state: 'closed' }) }),
        ],
        more: false,
        next: null,
      };
    });
    mount(t, `/o/${t.org}/repos/dfxswiss/backend`);
    const tasks = await screen.findAllByTestId('repos.pull.task');
    expect(tasks[0]).toHaveTextContent(/^Task$/);
    expect(tasks[1]).toHaveTextContent('Task #4 (ended)');
    expect(tasks[1]).toHaveAttribute('data-living', 'false');
    fail = true;
    act(() => frames.pulls(t.store, { org_id: t.org }));
    expect(await screen.findByTestId('repos.failed')).toHaveAttribute('data-code', 'not_found');
    // the failed read is no read in progress: no loading text stays next to the error
    expect(screen.queryByText('Reading the pull requests…')).toBeNull();
    expect(screen.queryByTestId('repos.repo.empty')).toBeNull();
  });

  it('says why the facts are missing beside its pull requests, and reads them again on request', async () => {
    const t = await taskWorld();
    const state = serveSummary(t);
    state.fail = true;
    const queries = servePulls(t);
    mount(t, `/o/${t.org}/repos/dfxswiss/backend`);
    const failed = await screen.findByTestId('repos.failed');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(await screen.findAllByTestId('repos.pull')).toHaveLength(2);
    expect(screen.queryByTestId('repos.repo.facts')).toBeNull();
    state.fail = false;
    fireEvent.click(within(failed).getByTestId('repos.reload'));
    expect(await screen.findByTestId('repos.repo.facts')).toHaveTextContent('Issues 3');
    expect(screen.queryByTestId('repos.failed')).toBeNull();
    // only the facts were read again
    expect([state.reads, queries.length]).toEqual([2, 1]);
  });

  it('shows no facts for a repository the summary does not list', async () => {
    const t = await taskWorld();
    serveSummary(t, () => summary([]));
    servePulls(t);
    mount(t, `/o/${t.org}/repos/other/repo`);
    await screen.findAllByTestId('repos.pull');
    expect(screen.queryByTestId('repos.repo.facts')).toBeNull();
    expect(screen.getByTestId('repos.repo.title')).toHaveTextContent('other/repo');
  });
});

describe('the verdict of the hub on the branches (ADR-4679)', () => {
  const [develop, staging, main] = lightFixture.repos[0]!.branches;
  const [rows, code] = develop!.light!.red!.causes;
  const branches = (causes: readonly unknown[]) => [
    { ...develop, light: { ...develop!.light, red: { ...develop!.light!.red, causes } } },
    staging,
    main,
  ];

  it('names the causes of a red branch in the table', async () => {
    const t = await taskWorld();
    serveSummary(t, () => summary([summaryRepo({ branches: branches([rows, code]) })]));
    mount(t, `/o/${t.org}/repos`);
    const words = await screen.findAllByTestId('repos.causes');
    expect(words.map((found) => [found.dataset.branch, found.textContent])).toEqual([
      ['develop', 'Row of a list, Code (repair ordered)'],
    ]);
  });

  it('shows with each cause where its repair stands, who works on it, or why nobody does (ADR-4983)', async () => {
    const t = await taskWorld();
    t.clock.now = Date.parse(AT);
    const given = {
      reason: 'x',
      since: AT,
      attempt: 0,
      attempts: 3,
      task: null,
      run_id: null,
      pull: null,
      shares: null,
    };
    const causes = [
      rows,
      { ...code, repair: { ...given, state: 'ordered', attempt: 2, task: { id: 'task-1', number: 12 }, pull: 9 } },
      { ...rows, kind: 'infrastructure', repair: { ...given, state: 'waiting', reason: 'no_owner' } },
      { ...rows, kind: 'unclear', repair: { ...given, state: 'person', reason: 'storm', attempt: 3 } },
    ];
    const stagingRed = {
      ...develop,
      name: 'staging',
      light: {
        ...develop!.light,
        red: {
          ...develop!.light!.red,
          causes: [
            { ...rows, repair: { ...given, state: 'measuring', run_id: 'run-1', shares: 'develop' } },
            { ...rows, repair: { ...given, state: 'measuring', reason: 'waits_for_merge', run_id: 'run-2', pull: 11 } },
            { ...code, repair: { ...given, state: 'ordered', reason: 'waits_for_start', attempt: 1 } },
          ],
        },
      },
    };
    serveSummary(t, () => summary([summaryRepo({ branches: [branches(causes)[0], stagingRed, main] })]));
    servePulls(t);
    const check = (found: readonly HTMLElement[]) => {
      const states = ['none', 'ordered', 'waiting', 'person', 'measuring', 'measuring', 'ordered'];
      expect(found.map((line) => line.dataset.state)).toEqual(states);
      expect(found[0]).toHaveTextContent('No repair decided yet');
      expect(found[1]).toHaveTextContent('attempt 2 of 3');
      expect(found[1]).not.toHaveTextContent('–');
      expect(within(found[1]!).getByRole('link', { name: 'Task #12' })).toHaveAttribute('href', `/o/${t.org}/t/task-1`);
      expect(within(found[1]!).getByTestId('repos.repair.pull')).toHaveAttribute(
        'href',
        'https://github.com/dfxswiss/backend/pull/9',
      );
      expect(found[2]).toHaveTextContent('no repair ordered – nobody is named to own the task');
      expect(found[3]).toHaveTextContent('a person is needed – storm');
      expect(found[4]).toHaveTextContent('a measuring run renews the rows (develop)');
      expect(within(found[4]!).getByTestId('repos.repair.run')).toHaveAttribute(
        'href',
        `/o/${t.org}/repos/measuring/runs/all`,
      );
      expect(found[4]).not.toHaveTextContent('–');
      expect(found[5]).toHaveTextContent('a measuring run renews the rows – its pull request waits for the merge');
      expect(within(found[5]!).getByTestId('repos.repair.pull')).toHaveTextContent('11');
      expect(found[6]).toHaveTextContent('repair ordered – the session waits for its start');
    };
    const page = mount(t, `/o/${t.org}/repos/dfxswiss/backend`);
    check(within(await screen.findByTestId('repos.lights')).getAllByTestId('repos.repair'));
    page.unmount();
    mount(t, `/o/${t.org}/repos/dfxswiss/backend/branches`);
    check(within(await screen.findByTestId('repos.repairs')).getAllByTestId('repos.repair'));
  });

  it('shows on the page of the repository since when and why a branch is red, with its commits and pull requests', async () => {
    const t = await taskWorld();
    t.clock.now = Date.parse(AT);
    serveSummary(t, () => summary([summaryRepo({ branches: branches([rows, code]) })]));
    servePulls(t);
    mount(t, `/o/${t.org}/repos/dfxswiss/backend`);
    const card = await screen.findByTestId('repos.lights');
    const lights = within(card).getAllByTestId('repos.light');
    expect(lights.map((light) => light.dataset.branch)).toEqual(['develop', 'staging']);
    expect(within(lights[0]!).getByTestId('repos.light.since')).toBeInTheDocument();
    expect(within(lights[0]!).getByTestId('repos.light.checks')).toHaveTextContent(
      'Red checks: heavy results check, types',
    );
    const [row, defect] = within(lights[0]!).getAllByTestId('repos.cause');
    expect(row).toHaveTextContent('Row of a list – the check of the test runs or response times failed');
    expect(within(row!).getByTestId('repos.cause.entries')).toHaveTextContent('repository/contracts');
    expect(within(row!).getByTestId('repos.cause.origin')).toHaveTextContent('No commit brought it.');
    expect(defect).toHaveTextContent('Code – a check of the code failed');
    expect(within(defect!).queryByTestId('repos.cause.entries')).toBeNull();
    const origin = within(defect!).getByTestId('repos.cause.origin');
    expect(origin).toHaveTextContent('First red commit cccccccc');
    expect(origin).toHaveTextContent('Last commit without it aaaaaaaa');
    expect(origin).toHaveTextContent('Commits between them without a result: 1');
    expect(within(origin).getByRole('link', { name: '#7' })).toHaveAttribute(
      'href',
      'https://github.com/dfxswiss/backend/pull/7',
    );
    expect(within(origin).getByRole('link', { name: 'cccccccc' })).toHaveAttribute(
      'href',
      `https://github.com/dfxswiss/backend/commit/${'c'.repeat(40)}`,
    );
    expect(within(lights[1]!).queryByTestId('repos.cause')).toBeNull();
    expect(within(lights[1]!).queryByTestId('repos.light.checks')).toBeNull();
    // the lists are short: no way to a longer one
    expect(within(card).queryByTestId(/^repos\.light\.show-all/)).toBeNull();
  });

  it('shows one state per branch: the verdict, and the CI only while there is none', async () => {
    const t = await taskWorld();
    // the CI of the newest commits says the opposite of both verdicts
    const opposed = [{ ...develop, ci: 'success' }, { ...staging, ci: 'failure' }, main];
    serveSummary(t, () => summary([summaryRepo({ branches: opposed })]));
    servePulls(t);
    const states = () => screen.getAllByTestId('repos.ci').map((ring) => [ring.dataset.branch, ring.dataset.state]);
    const judged = [
      ['develop', 'failure'],
      ['staging', 'success'],
      ['main', main!.ci],
    ];
    const table = mount(t, `/o/${t.org}/repos`);
    await screen.findByTestId('repos.table');
    expect(states()).toEqual(judged);
    table.unmount();
    const list = mount(t, `/o/${t.org}/repos/all`);
    await screen.findByTestId('repos.all.row');
    expect(states()).toEqual(judged);
    list.unmount();
    // on the page of the repository the card shows the judged ones, so the facts name only the branch without a verdict
    mount(t, `/o/${t.org}/repos/dfxswiss/backend`);
    const facts = await screen.findByTestId('repos.repo.facts');
    const beside = within(facts).getAllByTestId('repos.ci');
    expect(beside.map((ring) => ring.dataset.branch)).toEqual(['main']);
    const lights = within(screen.getByTestId('repos.lights')).getAllByTestId('repos.light');
    expect(lights.map((light) => within(light).getByTestId('calm.state').dataset.tone)).toEqual(['bad', 'good']);
  });

  it('names no branch beside the card once every one is judged', async () => {
    const t = await taskWorld();
    const every = [develop, staging, { ...main, light: staging!.light }];
    serveSummary(t, () => summary([summaryRepo({ branches: every })]));
    servePulls(t);
    mount(t, `/o/${t.org}/repos/dfxswiss/backend`);
    expect(within(await screen.findByTestId('repos.lights')).getAllByTestId('repos.light')).toHaveLength(3);
    expect(screen.queryByTestId('repos.branches')).toBeNull();
  });

  const NUMBERS = Array.from({ length: 12 }, (_, index) => index + 1);
  const named = (what: string) => NUMBERS.map((number) => `${what} ${String(number).padStart(2, '0')}`);
  /** A red develop with twelve of each list: the first ten of them, or with `evidence=all` every one. */
  const many = (all: boolean) => {
    const cut = <T,>(items: readonly T[]): readonly T[] => (all ? items : items.slice(0, 10));
    const entries = cut(named('row').map((entry) => ({ list: 'tests', entry })));
    const red = {
      ...develop!.light!.red,
      checks: cut(named('check')),
      checks_total: 12,
      causes: [
        { ...rows, entries, entries_total: 12 },
        { ...code, pulls: cut(NUMBERS), pulls_total: 12 },
      ],
    };
    return [{ ...develop, light: { ...develop!.light, red } }, staging, main];
  };

  it('shows ten of each list and leads with the number of all of them to their page', async () => {
    const t = await taskWorld();
    // a hub that answered more than ten: the card still shows ten
    serveSummary(t, () => summary([summaryRepo({ branches: many(true) })]));
    servePulls(t);
    mount(t, `/o/${t.org}/repos/dfxswiss/backend`);
    const card = await screen.findByTestId('repos.lights');
    expect(within(card).getByTestId('repos.light.checks')).toHaveTextContent('check 10');
    expect(card).not.toHaveTextContent('check 11');
    expect(card).toHaveTextContent('row 10');
    expect(card).not.toHaveTextContent('row 11');
    expect(within(card).getAllByRole('link', { name: /^#/ })).toHaveLength(10);
    const page = `/o/${t.org}/repos/dfxswiss/backend/branches?branch=develop`;
    for (const [what, query] of [
      ['rows', '&cause=rows&what=rows'],
      ['pulls', '&cause=code&what=pulls'],
      ['checks', '&what=checks'],
    ]) {
      const all = within(card).getByTestId(`repos.light.show-all.${what}`);
      expect(all).toHaveTextContent('Show all 12');
      expect(all).toHaveAttribute('href', `${page}${query}`);
    }
  });

  it('names the task of a repair without its number while the hub knows none', async () => {
    const t = await taskWorld();
    const repair = {
      state: 'ordered',
      reason: 'x',
      since: AT,
      attempt: 1,
      attempts: 3,
      task: { id: 'task-1', number: null },
      run_id: null,
      pull: null,
      shares: null,
    };
    serveSummary(t, () => summary([summaryRepo({ branches: branches([{ ...code, repair }]) })]));
    mount(t, `/o/${t.org}/repos/dfxswiss/backend/branches`);
    expect(await screen.findByTestId('repos.repair.task')).toHaveTextContent(/^Task$/);
  });

  it('orders the entries behind the red branches by their name', async () => {
    const t = await taskWorld();
    serveSummary(t, () => summary([summaryRepo({ branches: many(true) })]));
    mount(t, `/o/${t.org}/repos/dfxswiss/backend/branches?sort=name`);
    const names = () => screen.queryAllByTestId('repos.evidence').map((row) => row.firstChild!.textContent!);
    await waitFor(() => expect(names().length).toBeGreaterThan(1));
    expect(names()).toEqual([...names()].sort((a, b) => a.localeCompare(b, undefined, { numeric: true })));
  });

  it('shows no verdict where nothing is red', async () => {
    render(wrap(await taskWorld(), <Verdicts red={{ judged: [], unjudged: [] }} />));
    expect(screen.queryByTestId('repos.verdicts')).toBeNull();
  });

  it('lists everything behind the red branches on its page, narrowed by the filters of the address', async () => {
    const t = await taskWorld();
    const state: ReturnType<typeof serveSummary> = serveSummary(t, () => {
      const all = state.queries.at(-1)?.get('evidence') === 'all';
      return summary([summaryRepo({ branches: many(all) })]);
    });
    const names = () => screen.queryAllByTestId('repos.evidence').map((row) => row.firstChild?.textContent);
    const first = mount(t, `/o/${t.org}/repos/dfxswiss/backend/branches?branch=develop&cause=code&what=pulls`);
    await waitFor(() => expect(names()).toEqual(NUMBERS.map((number) => `#${number}`)));
    expect(state.queries.map(String)).toEqual(['repo=dfxswiss%2Fbackend&limit=1&evidence=all']);
    expect(screen.getByRole('link', { name: '#12' })).toHaveAttribute(
      'href',
      'https://github.com/dfxswiss/backend/pull/12',
    );
    expect(screen.getByTestId('repos.evidence.all.back')).toHaveAttribute('href', `/o/${t.org}/repos/dfxswiss/backend`);
    first.unmount();
    mount(t, `/o/${t.org}/repos/dfxswiss/backend/branches`);
    await waitFor(() => expect(screen.getByTestId('repos.evidence.all.count')).toHaveTextContent('36 entries'));
    expect(screen.queryByTestId('repos.evidence.capped')).toBeNull();
    fireEvent.change(screen.getByLabelText('Search a check, row or pull request'), { target: { value: 'check 1' } });
    await waitFor(() => expect(names()).toEqual(['check 10', 'check 11', 'check 12']));
    // a new verdict arrives by the live frame
    const before = state.reads;
    act(() => frames.pulls(t.store, { org_id: t.org }));
    await waitFor(() => expect(state.reads).toBe(before + 1));
  });

  it('says on that page what the hub leaves out, that nothing is red and that the read failed', async () => {
    const t = await taskWorld();
    let shown: readonly unknown[] = branches([{ ...rows, entries_total: 300 }]);
    const state = serveSummary(t, () => summary([summaryRepo({ branches: shown })]));
    const path = `/o/${t.org}/repos/dfxswiss/backend/branches`;
    const capped = mount(t, path);
    expect(await screen.findByTestId('repos.evidence.capped')).toHaveTextContent('The hub names 1 of the 300 rows');
    expect(screen.queryByTestId('repos.evidence.all.count')).toBeNull();
    capped.unmount();
    shown = [staging];
    const green = mount(t, path);
    expect(await screen.findByTestId('repos.evidence.empty')).toHaveTextContent('stands behind a red branch here');
    expect(screen.queryByTestId('repos.verdict')).toBeNull();
    green.unmount();
    state.fail = true;
    mount(t, path);
    expect(await screen.findByTestId('repos.failed')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.queryByTestId('repos.evidence.empty')).toBeNull();
    state.fail = false;
    fireEvent.click(screen.getByTestId('repos.reload'));
    expect(await screen.findByTestId('repos.evidence.empty')).toBeInTheDocument();
  });

  it('shows in the table and on the list page since when a branch is red', async () => {
    const t = await taskWorld();
    t.clock.now = Date.parse(AT);
    serveSummary(t, () => summary([summaryRepo({ branches: branches([rows, code]) })]));
    for (const [path, ready] of [
      ['/repos', 'repos.table'],
      ['/repos/all', 'repos.all.row'],
    ] as const) {
      const page = mount(t, `/o/${t.org}${path}`);
      await screen.findByTestId(ready);
      // the green staging and main without a verdict name no time
      const [since, ...others] = screen.getAllByTestId('repos.red-since');
      expect([since!.dataset.branch, others]).toEqual(['develop', []]);
      expect(since).toHaveTextContent(/^since /);
      expect(Date.parse(since!.querySelector('time')!.dateTime)).toBe(Date.parse(develop!.light!.since));
      page.unmount();
    }
  });

  it('shows the verdict, the cause and since when of a red branch without any evidence', async () => {
    const t = await taskWorld();
    const stuck = {
      ...code,
      kind: 'infrastructure',
      reason: 'unfinished_run',
      entries: [],
      entries_total: 0,
      pulls: [],
      pulls_total: 0,
    };
    let causes: readonly unknown[] = [stuck];
    const bare = () => {
      const red = { ...develop!.light!.red, checks: [], checks_total: 0, causes };
      return [{ ...develop, light: { ...develop!.light, red } }, staging, main];
    };
    serveSummary(t, () => summary([summaryRepo({ branches: bare() })]));
    const path = `/o/${t.org}/repos/dfxswiss/backend/branches`;
    const first = mount(t, path);
    const verdict = await screen.findByTestId('repos.verdict');
    expect(verdict.dataset.branch).toBe('develop');
    const at = (id: string) => Date.parse(within(verdict).getByTestId(id).querySelector('time')!.dateTime);
    expect(at('repos.verdict.since')).toBe(Date.parse(develop!.light!.since));
    const cause = within(verdict).getByTestId('repos.verdict.cause');
    expect(cause).toHaveTextContent('Infrastructure – a run never ended, since');
    expect(at('repos.verdict.cause.since')).toBe(Date.parse(code!.since));
    expect(screen.queryAllByTestId('repos.evidence')).toEqual([]);
    expect(screen.getByTestId('repos.evidence.empty')).toHaveTextContent(
      'The branch is red, but the hub names no check',
    );
    first.unmount();
    // also without an open cause the page says that the branch is red and since when
    causes = [];
    mount(t, path);
    expect(within(await screen.findByTestId('repos.verdict')).getByTestId('repos.verdict.since')).toBeInTheDocument();
    expect(screen.queryByTestId('repos.verdict.cause')).toBeNull();
  });

  it('calls no green branch red because another one is', async () => {
    const t = await taskWorld();
    const red = { ...develop!.light!.red, checks: [], checks_total: 0, causes: [] };
    const shown = [{ ...develop, light: { ...develop!.light, red } }, staging, { ...main, light: staging!.light }];
    serveSummary(t, () => summary([summaryRepo({ branches: shown })]));
    for (const [query, text] of [
      ['?branch=main', 'stands behind a red branch here'],
      ['?cause=code', 'stands behind a red branch here'],
      ['?branch=develop', 'The branch is red, but the hub names no check'],
    ] as const) {
      const page = mount(t, `/o/${t.org}/repos/dfxswiss/backend/branches${query}`);
      expect(await screen.findByTestId('repos.evidence.empty')).toHaveTextContent(text);
      expect(screen.queryAllByTestId('repos.verdict')).toHaveLength(query === '?branch=develop' ? 1 : 0);
      page.unmount();
    }
  });

  it('says that a branch is red without evidence although another red one has some', async () => {
    const t = await taskWorld();
    const red = { ...develop!.light!.red, checks: [], checks_total: 0, causes: [] };
    const bare = { ...develop, light: { ...develop!.light, red } };
    const [full] = branches([{ ...rows, entries_total: 300 }, code]);
    const unjudged = { ...develop, ci: 'failure', light: null };
    let shown: readonly unknown[] = [];
    serveSummary(t, () => summary([summaryRepo({ branches: shown })]));
    for (const first of [bare, unjudged]) {
      shown = [first, { ...staging, light: full!.light }, main];
      const page = mount(t, `/o/${t.org}/repos/dfxswiss/backend/branches?branch=develop`);
      expect(await screen.findByTestId('repos.evidence.empty')).toHaveTextContent(
        'The branch is red, but the hub names no check',
      );
      for (const other of ['repos.evidence.all.none', 'repos.evidence.capped', 'repos.evidence']) {
        expect(screen.queryByTestId(other)).toBeNull();
      }
      page.unmount();
    }
    // the branch with evidence still lists it and says what the hub leaves out
    mount(t, `/o/${t.org}/repos/dfxswiss/backend/branches?branch=staging`);
    expect((await screen.findAllByTestId('repos.evidence')).length).toBeGreaterThan(0);
    expect(screen.getByTestId('repos.evidence.capped')).toBeInTheDocument();
    expect(screen.queryByTestId('repos.evidence.empty')).toBeNull();
  });

  it('says what the hub leaves out only where the filters leave that branch and cause', async () => {
    const t = await taskWorld();
    const [full] = branches([{ ...rows, entries_total: 300 }, code]);
    const green = staging!.light;
    const shown = [
      { ...develop, light: green },
      { ...staging, light: full!.light },
      { ...main, light: green },
    ];
    serveSummary(t, () => summary([summaryRepo({ branches: shown })]));
    const path = `/o/${t.org}/repos/dfxswiss/backend/branches`;
    // the list of the green branch is whole: no entry matches, and not only none of the loaded ones
    const other = mount(t, `${path}?branch=main`);
    expect(await screen.findByTestId('repos.evidence.all.none')).toBeInTheDocument();
    expect(screen.queryByTestId('repos.evidence.capped')).toBeNull();
    expect(screen.queryByTestId('repos.evidence.all.intro')).toBeNull();
    other.unmount();
    for (const [query, capped] of [
      ['?branch=staging&cause=code', false],
      ['?branch=staging&cause=rows', true],
      ['', true],
    ] as const) {
      const page = mount(t, `${path}${query}`);
      expect((await screen.findAllByTestId('repos.evidence')).length).toBeGreaterThan(0);
      expect(screen.queryByTestId('repos.evidence.capped') !== null).toBe(capped);
      page.unmount();
    }
  });

  it('names a branch without a verdict whose checks failed, also from an older hub', async () => {
    const t = await taskWorld();
    const { light: _light, ...older } = develop!;
    let shown: readonly unknown[] = [{ ...develop, ci: 'failure', light: null }, staging, main];
    serveSummary(t, () => summary([summaryRepo({ branches: shown })]));
    const path = `/o/${t.org}/repos/dfxswiss/backend/branches`;
    const unjudged = () => screen.queryAllByTestId('repos.verdict.unjudged').map((found) => found.dataset.branch);
    for (const branches of [shown, [{ ...older, ci: 'failure' }, staging, main]]) {
      shown = branches;
      const page = mount(t, path);
      expect(await screen.findByTestId('repos.verdict.unjudged')).toHaveTextContent(
        'develop red by the checks of its newest commit; the hub has no verdict on the branch yet',
      );
      expect(unjudged()).toEqual(['develop']);
      expect(screen.getByTestId('repos.evidence.empty')).toHaveTextContent('The branch is red');
      page.unmount();
    }
    for (const query of ['?branch=main', '?cause=code']) {
      const page = mount(t, `${path}${query}`);
      expect(await screen.findByTestId('repos.evidence.empty')).toHaveTextContent('stands behind a red branch here');
      expect(unjudged()).toEqual([]);
      page.unmount();
    }
  });

  it('narrows the verdicts of the list page to the branch and the cause of the address', async () => {
    const t = await taskWorld();
    const both = [...branches([rows, code]).slice(0, 1), { ...staging, light: develop!.light }, main];
    serveSummary(t, () => summary([summaryRepo({ branches: both })]));
    const seen = () =>
      screen.queryAllByTestId('repos.verdict').map((found) => [
        found.dataset.branch,
        ...within(found)
          .queryAllByTestId('repos.verdict.cause')
          .map((cause) => cause.dataset.kind),
      ]);
    for (const [query, expected] of [
      [
        '',
        [
          ['develop', 'rows', 'code'],
          ['staging', 'rows', 'code'],
        ],
      ],
      ['?branch=staging', [['staging', 'rows', 'code']]],
      ['?branch=develop&cause=code', [['develop', 'code']]],
      ['?cause=unclear', []],
    ] as const) {
      const page = mount(t, `/o/${t.org}/repos/dfxswiss/backend/branches${query}`);
      await screen.findAllByTestId(expected.length > 0 ? 'repos.verdict' : 'repos.evidence.all.none');
      expect(seen()).toEqual(expected);
      // one repair for each cause named there, and none of a cause the filters leave out
      expect(screen.queryAllByTestId('repos.repair')).toHaveLength(seen().flat().length - seen().length);
      page.unmount();
    }
  });

  it('names no pull request for a cause none of them brought', async () => {
    const t = await taskWorld();
    const stopped = { ...code, kind: 'infrastructure', reason: 'stopped_run', pulls: [], pulls_total: 0 };
    serveSummary(t, () => summary([summaryRepo({ branches: branches([stopped]) })]));
    servePulls(t);
    mount(t, `/o/${t.org}/repos/dfxswiss/backend`);
    const cause = await screen.findByTestId('repos.cause');
    expect(cause).toHaveTextContent('Infrastructure');
    expect(within(cause).getByTestId('repos.cause.pulls')).toHaveTextContent(/^No pull request brought it\.$/);
  });

  it('says what the hub does not know', async () => {
    const t = await taskWorld();
    const unknown = { ...code, reason: 'storm', last_good_sha: null, unjudged: 0, pulls: null, pulls_total: null };
    const unnamed = { ...code, kind: 'unclear', pulls: [], pulls_total: 0, pulls_unnamed: 2 };
    serveSummary(t, () => summary([summaryRepo({ branches: branches([unknown, unnamed]) })]));
    servePulls(t);
    mount(t, `/o/${t.org}/repos/dfxswiss/backend`);
    const [first, second] = await screen.findAllByTestId('repos.cause');
    expect(first).not.toHaveTextContent('–');
    expect(first).toHaveTextContent('The hub does not know the last commit without it.');
    expect(within(first!).getByTestId('repos.cause.pulls')).toHaveTextContent(
      'The hub does not know which pull requests are in question.',
    );
    expect(within(second!).getByTestId('repos.cause.pulls')).toHaveTextContent(
      'Commits without a known pull request: 2',
    );
  });

  it('shows no card before the hub judged a branch', async () => {
    const t = await taskWorld();
    serveSummary(t);
    servePulls(t);
    mount(t, `/o/${t.org}/repos/dfxswiss/backend`);
    await screen.findByTestId('repos.repo.facts');
    expect(screen.queryByTestId('repos.lights')).toBeNull();
  });
});

describe('the routes and navigation', () => {
  it('have no feature switch and no manage page', () => {
    expect(routes.map((route) => route.path)).toEqual([
      '/o/:org/repos',
      '/o/:org/repos/all',
      '/o/:org/repos/measuring',
      '/o/:org/repos/measuring/runs/all',
      '/o/:org/repos/measuring/nights/all',
      '/o/:org/repos/measuring/given/all',
      '/o/:org/repos/:owner/:name',
      '/o/:org/repos/:owner/:name/pulls',
      '/o/:org/repos/:owner/:name/branches',
      '/o/:org/repos/:former',
    ]);
    expect(routes.every((route) => route.handle === undefined)).toBe(true);
    expect(nav[0]).not.toHaveProperty('hidden');
  });

  it('lead from the overview to the measuring runs of the same organization', async () => {
    const t = await taskWorld();
    serveSummary(t);
    mount(t, `/o/${t.org}/repos`);
    const link = await screen.findByRole('link', { name: 'Measuring runs' });
    expect(link).toHaveAttribute('href', `/o/${t.org}/repos/measuring`);
  });

  it('leave every address of two segments to the repository of that name', () => {
    const paths = routes.map((each) => ({ path: each.path! }));
    const route = (path: string) => matchRoutes(paths, `/o/org/repos/${path}`)?.at(-1)?.route.path;
    expect(route('measuring/all')).toBe('/o/:org/repos/:owner/:name');
    expect(route('measuring/runs/all')).toBe('/o/:org/repos/measuring/runs/all');
    expect(route('measuring/nights/all')).toBe('/o/:org/repos/measuring/nights/all');
    expect(route('measuring/given/all')).toBe('/o/:org/repos/measuring/given/all');
    expect(route('measuring')).toBe('/o/:org/repos/measuring');
  });

  it('name a row without repository and alias with nothing, and show no reader state while it reads', () => {
    expect(repoLabel({ repo: null, alias: null })).toBe('');
    const { container } = render(
      <I18nProvider value={createI18n('en')}>
        <ReaderLabel reader={{ state: 'ok', resetAt: null }} />
      </I18nProvider>,
    );
    expect(container).toBeEmptyDOMElement();
  });

  it('lead the addresses of before to the landing page', async () => {
    for (const former of ['manage', '0190f000-0000-7000-8000-00000000d001']) {
      const t = await taskWorld();
      serveSummary(t);
      const view = render(
        wrap(
          t,
          <MemoryRouter initialEntries={[`/o/${t.org}/repos/${former}`]}>
            <Routes>
              {routes.map((route) => (
                <Route key={route.path} path={route.path} element={route.element} />
              ))}
            </Routes>
          </MemoryRouter>,
        ),
      );
      expect(await screen.findByTestId('repos.blocked')).toHaveTextContent('dfxswiss/backend');
      view.unmount();
    }
  });
});
