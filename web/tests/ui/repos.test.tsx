// U-WEB-ui-repos (ADR-1035 section 7 as ADR-1137 sections 7 and 9 keep it, 06-web.md section 5.5b): the repository
// overview in jsdom against the core test world and a fake hub with the routes of ADR-1137 section 7 - the landing page
// with the note of a red develop, the reader's state in plain words, the table with the total row (the one place of
// the totals) and the link to a repository; a repository's pull requests with the filters the route offers, pages,
// tasks and the user's own ignore list; the live reload on the frame `pulls`; failures as readable texts.
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import type { ReactNode } from 'react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { frames } from '../../src/core/store/slices/repos';
import { I18nProvider } from '../../src/ui/i18n';
import { RepoScreen } from '../../src/ui/screens/repos/RepoScreen';
import { AllReposScreen, ReposScreen } from '../../src/ui/screens/repos/ReposScreen';
import { routes } from '../../src/ui/screens/repos/routes';
import { nav } from '../../src/ui/screens/repos/nav';
import { ReaderLabel, repoLabel } from '../../src/ui/screens/repos/parts';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { AT, COUNTS, pullRow, summary, summaryRepo, TASK, taskOf, ZERO } from '../core/repos/answers';
import { type TaskWorld, taskWorld } from '../core/tasks/world';
import { appStandIn } from './app-stand-in';
import { readOn } from './reach';

function wrap(t: TaskWorld, children: ReactNode) {
  const app = appStandIn({ store: t.store, tasks: t.context });
  return (
    <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n('en')}>{children}</I18nProvider>
    </AppEnvProvider>
  );
}

function mount(t: TaskWorld, path: string) {
  return render(
    wrap(
      t,
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/o/:org/repos" element={<ReposScreen />} />
          <Route path="/o/:org/repos/all" element={<AllReposScreen />} />
          <Route path="/o/:org/repos/:owner/:name" element={<RepoScreen />} />
        </Routes>
      </MemoryRouter>,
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

/** The repositories the query of the summary asks for, as the hub chooses them (`agent_hub.pulls.read.View`). */
function chosen(answer: Answer, query: URLSearchParams): Answer & { readonly repos_total: number } {
  const q = (query.get('q') ?? '').toLowerCase();
  const show = query.get('show');
  const sort = query.get('sort');
  const found = answer.repos.filter(
    (row) =>
      (row.repo ?? row.alias ?? '').includes(q) &&
      (show !== 'blocked' || row.blocked) &&
      (show !== 'superseded' || row.counts.superseded! > 0),
  );
  if (sort !== null && sort !== 'repo') {
    const sign = query.get('desc') === '1' ? -1 : 1;
    found.sort((a, b) => sign * (a.counts[sort]! - b.counts[sort]!));
  }
  return { ...answer, repos: found.slice(0, Number(query.get('limit') ?? 50)), repos_total: found.length };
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
      authors: ['other', 'someone', 'third'],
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
    // the tile of the blocked repositories filters the table, the search card too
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
    fireEvent.change(screen.getByTestId('repos.filter.search'), { target: { value: 'nothing-matches' } });
    await waitFor(() => expect(repos()).toEqual([]));
    expect(screen.getByTestId('repos.table.empty')).toBeInTheDocument();
    fireEvent.change(screen.getByTestId('repos.filter.search'), { target: { value: '' } });
    await waitFor(() => expect(repos()).toEqual(every));
    const before = state.reads;
    act(() => frames.pulls(t.store, { org_id: t.org }));
    await waitFor(() => expect(state.reads).toBe(before + 1));
    state.fail = true;
    act(() => frames.pulls(t.store, { org_id: t.org }));
    const failed = await screen.findByTestId('repos.error');
    expect(failed).toHaveAttribute('data-code', 'unavailable');
    expect(failed).toHaveTextContent('The overview could not be read: Service unavailable');
  });

  it('reads ten repositories in the order of the hub and leads to all of them with search and tile', async () => {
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
    const state = serveSummary(t, () => summary(many, { blocked: 12, blocked_names: names }));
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
    expect(state.queries.at(-1)!.toString()).toBe('sort=open&desc=1&limit=10');
    fireEvent.click(screen.getByTestId('repos.filter.blocked'));
    fireEvent.change(screen.getByTestId('repos.filter.search'), { target: { value: 'dfx' } });
    await waitFor(() => expect(screen.getByTestId('repos.overview.show-all')).toHaveTextContent('Show all 12'));
    expect(state.queries.at(-1)!.toString()).toBe('q=dfx&show=blocked&sort=open&desc=1&limit=10');
    expect(screen.getByTestId('repos.overview.show-all')).toHaveAttribute(
      'href',
      `/o/${t.org}/repos/all?show=blocked#q=dfx`,
    );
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
    expect(await screen.findByTestId('repos.error')).toHaveAttribute('data-code', 'unavailable');
  });
});

describe('a repository', () => {
  it('shows its pull requests with tasks and links, its facts, and the next page of the hub', async () => {
    const t = await taskWorld();
    serveSummary(t);
    const queries = servePulls(t);
    mount(t, `/o/${t.org}/repos/DFXswiss/Backend`);
    const rows = await screen.findAllByTestId('repos.pull');
    expect(rows.map((row) => row.getAttribute('data-number'))).toEqual(['1', '2']);
    expect(queries[0]!.toString()).toBe('repo=DFXswiss%2FBackend&limit=50');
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
    const facts = screen.getByTestId('repos.repo.facts');
    expect(facts).toHaveTextContent('Issues 3');
    expect(facts).toHaveTextContent('develop red');
    expect(screen.getByTestId('repos.repo.github')).toHaveAttribute('href', 'https://github.com/DFXswiss/Backend');
    expect(screen.getByTestId('repos.blocked')).toBeInTheDocument();
    readOn('repos.repo.rows');
    await waitFor(() => expect(screen.getAllByTestId('repos.pull')).toHaveLength(3));
    expect(queries[1]!.get('after')).toBe('0190f000-0000-7000-8000-0000000b0002');
  });

  it('sends the filters of the address and the switches for release and ignored pull requests to the hub', async () => {
    const t = await taskWorld();
    serveSummary(t);
    const queries = servePulls(t);
    mount(t, `/o/${t.org}/repos/dfxswiss/backend?class=draft&author=other&task=none`);
    await screen.findAllByTestId('repos.pull');
    expect(queries[0]!.toString()).toBe('repo=dfxswiss%2Fbackend&class=draft&author=other&task=none&limit=50');
    // the authors to choose from are the hub's, also those of no loaded pull request
    const authors = within(screen.getByLabelText('Author')).getAllByRole('option');
    expect(authors.map((option) => option.getAttribute('value'))).toEqual(['', 'other', 'someone', 'third']);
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
    expect(screen.queryByTestId('repos.error')).toBeNull();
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
    mount(t, `/o/${t.org}/repos/dfxswiss/backend`);
    await screen.findAllByTestId('repos.pull');
    readOn('repos.repo.rows');
    expect(await screen.findByTestId('repos.repo.rows.retry')).toBeInTheDocument();
    expect(screen.getAllByTestId('repos.pull').map((row) => row.dataset.number)).toEqual(['1']);
    expect(screen.queryByTestId('repos.error')).toBeNull();
    // a live frame reads the first page again; a further page that fails after a newer first page arrived is dropped
    mode = 'hold';
    act(() => frames.pulls(t.store, { org_id: t.org }));
    await waitFor(() => expect(screen.queryByTestId('repos.repo.rows.retry')).toBeNull());
    readOn('repos.repo.rows');
    await waitFor(() => expect(held.reject).toBeDefined());
    act(() => frames.pulls(t.store, { org_id: t.org }));
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    await act(async () => {
      held.reject!();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(screen.queryByTestId('repos.error')).toBeNull();
    expect(screen.queryByTestId('repos.repo.rows.retry')).toBeNull();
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
    mount(t, `/o/${t.org}/repos/dfxswiss/backend`);
    await screen.findAllByTestId('repos.pull');
    readOn('repos.repo.rows');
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
    mount(t, `/o/${t.org}/repos/dfxswiss/backend`);
    await screen.findAllByTestId('repos.pull');
    // the new filter's first page is still on its way when the reader reaches the end of the old list
    fireEvent.click(screen.getByTestId('repos.repo.ignored'));
    await waitFor(() => expect(held.first).toBeDefined());
    // the old list's cursor belongs to the old filter: in either order of the answers it would mix the two lists
    await act(async () => {
      readOn('repos.repo.rows');
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(further).toHaveLength(0);
    expect(screen.getAllByTestId('repos.pull').map((row) => row.dataset.number)).toEqual(['1', '2']);
    await act(async () => {
      held.first!();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(screen.getAllByTestId('repos.pull').map((row) => row.dataset.number)).toEqual(['50']);
    expect(further).toHaveLength(0);
  });

  it('reads further pages again once the first page of a live frame arrived', async () => {
    const t = await taskWorld();
    serveSummary(t);
    const queries = servePulls(t);
    mount(t, `/o/${t.org}/repos/dfxswiss/backend`);
    await screen.findAllByTestId('repos.pull');
    const before = queries.length;
    act(() => frames.pulls(t.store, { org_id: t.org }));
    await waitFor(() => expect(queries.length).toBe(before + 1));
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    readOn('repos.repo.rows');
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
    expect(await screen.findByTestId('repos.error')).toHaveAttribute('data-code', 'not_found');
    // the failed read is no read in progress: no loading text stays next to the error
    expect(screen.queryByText('Reading the overview…')).toBeNull();
    expect(screen.queryByTestId('repos.repo.empty')).toBeNull();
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

describe('the routes and navigation', () => {
  it('have no feature switch and no manage page', () => {
    expect(routes.map((route) => route.path)).toEqual([
      '/o/:org/repos',
      '/o/:org/repos/all',
      '/o/:org/repos/:owner/:name',
      '/o/:org/repos/:former',
    ]);
    expect(routes.every((route) => route.handle === undefined)).toBe(true);
    expect(nav[0]).not.toHaveProperty('hidden');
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
