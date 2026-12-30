// The overview page of a GitHub owner and its lists in jsdom (ADR-2895, `ui/screens/github-owner`): the figures and
// where each leads, absent and stale data, the ignored entries and who repairs them, the card of a repository with what
// holds its release, the same page for an unknown owner and one of a foreign organization, a failed read, the lists with
// their filters and pages, and German.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { putEvents } from '../../src/core/store/slices/events';
import { routes } from '../../src/ui/screens/github-owner/routes';
import { needsUnlock } from '../../src/ui/shell/guard';
import { cell, counts, entries, entry, file, ignoredRow, type Json, NO_FILE, page, repo } from '../core/github/answers';
import { taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';

const PATH = '/github/invented';
const SCREEN = routes.map(({ path, element }) => ({ path: path!, element }));

function profile(t: TaskWorld, orgs: readonly string[] = [t.org]) {
  act(() =>
    t.store.update('me', (me) => ({
      ...me,
      profile: { orgs: orgs.map((org) => ({ org_id: org, role: 'member', private: false, default_wg: t.wg })) },
    })),
  );
}

async function world(answer?: Json) {
  const t = await taskWorld();
  profile(t);
  if (answer !== undefined) t.client.on(`GET /v1/orgs/${t.org}/github/invented`, () => answer);
  return t;
}

/** The Tab key reaches the end of the list (jsdom has no `IntersectionObserver`). */
const toEnd = () => act(() => screen.getByTestId('github-owner.entries.rows.older').focus());

/** A live frame `pulls` of the organization arrives. */
const frame = (t: TaskWorld) =>
  act(() =>
    t.store.update('repos', (state) => ({
      ...state,
      changes: { ...state.changes, [t.org]: (state.changes[t.org] ?? 0) + 1 },
    })),
  );

/** An answer that waits until the test gives it. */
function held() {
  let give = (_answer: Json): void => undefined;
  const answer = new Promise<Json>((resolve) => (give = resolve));
  return { answer, give: (value: Json) => act(async () => give(value)) };
}

const rows = (t: TaskWorld) => `GET /v1/orgs/${t.org}/github/invented/entries`;

describe('the overview', () => {
  it('needs the unlocked identity on each of its addresses', () => {
    expect(routes.map((route) => route.path)).toEqual([
      '/github/:owner',
      '/github/:owner/tests',
      '/github/:owner/endpoints',
      '/github/:owner/ignored',
      '/github/:owner/ignored/repositories',
    ]);
    for (const path of [PATH, `${PATH}/`, '/GitHub/Invented/tests']) expect(needsUnlock(path), path).toBe(true);
  });

  it('links every figure to the rows it counts and says what is absent', async () => {
    const t = await world(
      page({
        totals: { repos: 2, pulls: null, ignored: 0, tests_red: 4, tests_due: 14, times_due: 0, times_slow: null },
        missing: { repos: 1, pulls: 1, 'test-results': 1, 'response-times': 0 },
      }),
    );
    mount(t, SCREEN, PATH);
    const red = await screen.findByRole('link', { name: '4' });
    expect(red).toHaveAttribute('href', `${PATH}/tests?state=red&org=${t.org}`);
    expect(screen.getByRole('link', { name: '14' })).toHaveAttribute('href', `${PATH}/tests?state=due&org=${t.org}`);
    // an absent figure is a dash that is read as "no data", never a zero
    expect(screen.getAllByText('no data')).toHaveLength(2);
    const missing = screen.getByTestId('github-owner.missing');
    expect(missing).toHaveTextContent('Repositories not up to date: Pull requests 1, Test runs 1');
    expect(missing).not.toHaveTextContent('Endpoints');
    expect(missing).toHaveTextContent('1 maintained repository without a known name');
  });

  it('says nothing about missing data while everything is up to date, and puts only several cards side by side', async () => {
    const columns = () => screen.getAllByTestId('github-owner.repo')[0]!.parentElement!.className;
    mount(await world(page()), SCREEN, PATH);
    expect(await screen.findByTestId('github-owner.repo')).toBeInTheDocument();
    expect(screen.queryByTestId('github-owner.missing')).toBeNull();
    expect(columns()).not.toContain('grid-cols-2');
    cleanup();
    mount(await world(page({ repos: [repo(), repo({ repo: 'invented/two' })] })), SCREEN, PATH);
    expect(await screen.findAllByTestId('github-owner.repo')).toHaveLength(2);
    expect(columns()).toContain('min-[1181px]:grid-cols-2');
  });

  it('names the figures of the last list only where the hub holds one', async () => {
    const develop = (values: Json) => ({
      develop: { 'test-results': file(values), 'response-times': NO_FILE },
      staging: { 'test-results': file(), 'response-times': file() },
    });
    for (const [state, held, never] of [
      ['waiting', 'a newer list is still being read, figures of the last one', 'list not read yet'],
      ['refused', 'the new list is not readable, figures of the last one', 'list not readable'],
      ['failed', 'answer for this list, figures of the last one', 'GitHub does not answer for this list'],
    ] as const) {
      const lists = [develop({ state }), develop({ state, counts: null, written_at: null })];
      const answer = page({ repos: lists.map((item, at) => repo({ repo: `invented/${at}`, lists: item })) });
      mount(await world(answer), SCREEN, PATH);
      const [first, second] = await screen.findAllByTestId('github-owner.tests');
      expect(first).toHaveTextContent(held);
      expect(second).toHaveTextContent(never);
      expect(second).not.toHaveTextContent('figures of the last one');
      cleanup();
    }
  });

  it('marks an ignored entry nobody repairs, and names the pull request or task of the others', async () => {
    const ignored = [
      { entry: 'alone', target: null },
      { entry: 'pulled', target: { kind: 'pull', repo: 'invented/one', number: 5 } },
      { entry: 'tasked', target: { kind: 'task', task_id: '0190f000-0000-7000-8000-000000000001' } },
      { entry: 'hidden', target: { kind: 'task', task_id: null } },
    ].map((values) =>
      entry({ state: 'ignored', ignored_until: '2027-01-10T00:00:00.000Z', result: 'fail', ...values }),
    );
    const t = await world(
      page({
        ignored,
        totals: { repos: 1, pulls: 0, ignored: 12, tests_red: 0, tests_due: 0, times_due: 0, times_slow: 0 },
      }),
    );
    mount(t, SCREEN, PATH);
    const card = await screen.findByTestId('github-owner.ignored');
    expect(within(card).getAllByText('Assigned to nobody').length).toBeGreaterThan(0);
    expect(within(card).getAllByText('PR #5').length).toBeGreaterThan(0);
    expect(within(card).getAllByText('Task').length).toBeGreaterThan(0);
    expect(within(card).getAllByText('Task of another workgroup').length).toBeGreaterThan(0);
    expect(within(card).getByRole('link', { name: /12/ })).toHaveAttribute('href', `${PATH}/ignored?org=${t.org}`);
  });

  it('shows five ignored entries, and "Show all" as soon as there are more', async () => {
    const some = (count: number) =>
      page({
        ignored: Array.from({ length: count }, (_, at) => entry({ entry: `run ${at}`, state: 'ignored' })),
        totals: { repos: 1, pulls: 0, ignored: count, tests_red: 0, tests_due: 0, times_due: 0, times_slow: 0 },
      });
    mount(await world(some(6)), SCREEN, PATH);
    const names = (await screen.findAllByTestId('github-owner.ignored.table.row')).map((row) => row.textContent);
    expect(names).toHaveLength(5);
    for (const [at, name] of names.entries()) expect(name).toContain(`run ${at}`);
    expect(screen.getByTestId('github-owner.ignored.all.show-all')).toHaveAttribute('data-total', '6');
    cleanup();
    mount(await world(some(5)), SCREEN, PATH);
    expect(await screen.findAllByTestId('github-owner.ignored.table.row')).toHaveLength(5);
    expect(screen.queryByTestId('github-owner.ignored.all.show-all')).toBeNull();
  });

  it('lists per repository its ignored measurements and tests in the order of the hub, each a link to its entries', async () => {
    const answer = page({
      ignored_by_repo: [
        ignoredRow({ repo: 'invented/two', measurements: cell({ count: 1200 }), tests: cell({ count: 0 }) }),
        ignoredRow({ measurements: cell({ count: 0 }), tests: cell({ count: 7 }) }),
      ],
      repos: [repo(), repo({ repo: 'invented/two' })],
    });
    for (const [locale, title, big, name] of [
      ['en', 'Ignored per repository', '1,200', '7 ignored tests of one'],
      ['de', 'Ignoriert je Repository', '1.200', '7 ignorierte Tests von one'],
    ] as const) {
      const t = await world(answer);
      mount(t, SCREEN, PATH, locale);
      const card = await screen.findByTestId('github-owner.by-repo');
      expect(within(card).getByRole('heading', { name: title })).toBeInTheDocument();
      const table = within(card).getAllByTestId('github-owner.by-repo.table.row');
      expect(table).toHaveLength(2);
      const repos = table.map((row) => within(row).getAllByTestId('github-owner.by-repo.repo')[0]!);
      expect(repos.map((link) => [link.textContent, link.getAttribute('href')])).toEqual([
        ['two', `/o/${t.org}/repos/invented/two`],
        ['one', `/o/${t.org}/repos/invented/one`],
      ]);
      const measured = within(table[0]!).getAllByText(big)[0]!;
      expect(measured).toHaveAttribute('href', `${PATH}/endpoints?state=ignored&repo=two&org=${t.org}`);
      expect(within(table[1]!).getAllByRole('link', { name })[0]).toHaveAttribute(
        'href',
        `${PATH}/tests?state=skipped&repo=one&org=${t.org}`,
      );
      expect(within(card).queryByTestId('github-owner.by-repo.state')).toBeNull();
      cleanup();
    }
  });

  describe('of more than ten repositories', () => {
    const many = (count: number) =>
      page({
        ignored_by_repo: Array.from({ length: count }, (_, at) =>
          ignoredRow({ repo: `invented/repo-${at}`, tests: cell({ count: count - at }) }),
        ),
        totals: { repos: count, pulls: 0, ignored: 0, tests_red: 0, tests_due: 0, times_due: 0, times_slow: 0 },
      });
    const LIST = `${PATH}/ignored/repositories`;
    const asked = (t: TaskWorld) => t.client.of(`GET /v1/orgs/${t.org}/github/invented`).map((call) => call.target);
    const listed = () => screen.queryAllByTestId('github-owner.by-repo.repo').map((link) => link.textContent);

    it('shows ten in the table with a link to the list of all, and no link for ten', async () => {
      const t = await world(many(12));
      mount(t, SCREEN, PATH);
      const table = await screen.findAllByTestId('github-owner.by-repo.table.row');
      expect(table).toHaveLength(10);
      expect(table[9]).toHaveTextContent('repo-9');
      const all = screen.getByTestId('github-owner.by-repo.all.show-all');
      expect(all).toHaveAttribute('data-total', '12');
      expect(all).toHaveAttribute('href', `${LIST}?org=${t.org}`);
      // the page reads no more than it shows
      expect(asked(t)).toEqual([`/v1/orgs/${t.org}/github/invented?limit=10`]);
      cleanup();
      mount(await world(many(10)), SCREEN, PATH);
      expect(await screen.findAllByTestId('github-owner.by-repo.table.row')).toHaveLength(10);
      expect(screen.queryByTestId('github-owner.by-repo.all.show-all')).toBeNull();
    });

    it('lists every one on its page in the order of the hub, with its numbers and a search', async () => {
      const t = await world(many(12));
      mount(t, SCREEN, `${LIST}?org=${t.org}`);
      expect(screen.getByTestId('github-owner.loading')).toBeInTheDocument();
      expect(await screen.findAllByTestId('github-owner.ignored-repo')).toHaveLength(12);
      expect(listed()).toEqual(Array.from({ length: 12 }, (_, at) => `repo-${at}`));
      expect(asked(t)).toEqual([`/v1/orgs/${t.org}/github/invented`]);
      expect(screen.getByTestId('github-owner.ignored-repos.back')).toHaveAttribute('href', PATH);
      expect(screen.getByRole('link', { name: '12 ignored tests of repo-0' })).toHaveAttribute(
        'href',
        `${PATH}/tests?state=skipped&repo=repo-0&org=${t.org}`,
      );
      fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'repo-11' } });
      await waitFor(() => expect(listed()).toEqual(['repo-11']));
    });

    it('orders by the hub or by name, the choice in the address beside the organization', async () => {
      const three = page({
        ignored_by_repo: ['beta', 'Alpha', 'gamma'].map((name, at) =>
          ignoredRow({ repo: `invented/${name}`, tests: cell({ count: 9 - at }) }),
        ),
        repos: [],
      });
      for (const [locale, hub, name] of [
        ['en', 'most ignored first', 'alphabetical'],
        ['de', 'am meisten ignoriert zuerst', 'alphabetisch'],
      ] as const) {
        const t = await world(three);
        const { router } = mount(t, SCREEN, `${LIST}?org=${t.org}`, locale);
        const sort = await screen.findByTestId('github-owner.ignored-repos.sort');
        expect(
          within(sort)
            .getAllByRole('option')
            .map((node) => node.textContent),
        ).toEqual([hub, name]);
        expect(sort).toHaveValue('hub');
        expect(listed()).toEqual(['beta', 'Alpha', 'gamma']);
        // no failed read, so no introduction and no empty space of one
        expect(screen.queryByTestId('github-owner.ignored-repos.intro')).toBeNull();
        fireEvent.change(sort, { target: { value: 'name' } });
        expect(listed()).toEqual(['Alpha', 'beta', 'gamma']);
        expect(new URLSearchParams(router.state.location.search).get('sort')).toBe('name');
        expect(new URLSearchParams(router.state.location.search).get('org')).toBe(t.org);
        fireEvent.change(sort, { target: { value: 'hub' } });
        expect(router.state.location.search).toBe(`?org=${t.org}`);
        cleanup();
        mount(t, SCREEN, `${LIST}?org=${t.org}&sort=name`, locale);
        await waitFor(() => expect(listed()).toEqual(['Alpha', 'beta', 'gamma']));
        cleanup();
      }
    });

    it('shows the organization of the address, and the first that knows the owner for none or a foreign one', async () => {
      const t = await world();
      const other = '0190f000-0000-7000-8000-0000000000d2';
      profile(t, [t.org, other]);
      const asked: string[] = [];
      for (const org of [t.org, other])
        t.client.on(`GET /v1/orgs/${org}/github/invented`, () => {
          asked.push(org);
          return page({ ignored_by_repo: [ignoredRow({ repo: `invented/of-${org === other ? 'other' : 'first'}` })] });
        });
      mount(t, SCREEN, `${LIST}?org=${other}`);
      await waitFor(() => expect(listed()).toEqual(['of-other']));
      expect(asked).toEqual([other]);
      for (const query of ['', '?org=0190f000-0000-7000-8000-0000000000d3']) {
        cleanup();
        asked.length = 0;
        mount(t, SCREEN, `${LIST}${query}`);
        await waitFor(() => expect(listed()).toEqual(['of-first']));
        expect(asked).toEqual([t.org, other]);
      }
    });

    it('waits for the profile when it is opened before that, then asks for the organization of the address', async () => {
      const t = await taskWorld();
      const other = '0190f000-0000-7000-8000-0000000000d2';
      const asked: string[] = [];
      for (const org of [t.org, other])
        t.client.on(`GET /v1/orgs/${org}/github/invented`, () => {
          asked.push(org);
          return many(11);
        });
      for (const [query, orgs] of [
        [`?org=${other}`, [other]],
        ['', [t.org, other]],
      ] as const) {
        act(() => t.store.update('me', (me) => ({ ...me, profile: null })));
        asked.length = 0;
        mount(t, SCREEN, `${LIST}${query}`);
        // neither "unknown owner" nor a failure, and no organization asked yet
        expect(screen.getByTestId('github-owner.loading')).toBeInTheDocument();
        expect(screen.queryByTestId('github-owner.none')).toBeNull();
        expect(asked).toEqual([]);
        profile(t, [t.org, other]);
        await waitFor(() => expect(listed()).toHaveLength(11));
        expect(asked).toEqual(orgs);
        expect(screen.queryByTestId('github-owner.loading')).toBeNull();
        cleanup();
      }
    });

    it('says a failed read and reads again, and shows no list for an unknown owner', async () => {
      const t = await world();
      let failing = true;
      t.client.on(`GET /v1/orgs/${t.org}/github/invented`, () => {
        if (failing) throw new HubError('unavailable', 503);
        return many(11);
      });
      mount(t, SCREEN, LIST);
      expect(await screen.findByTestId('github-owner.failed')).toHaveAttribute('data-org', t.org);
      expect(listed()).toEqual([]);
      failing = false;
      fireEvent.click(screen.getByTestId('github-owner.retry'));
      await waitFor(() => expect(listed()).toHaveLength(11));
      expect(screen.queryByTestId('github-owner.failed')).toBeNull();
      cleanup();
      const other = await world();
      other.client.on(`GET /v1/orgs/${other.org}/github/invented`, () => {
        throw new HubError('not_found', 404);
      });
      mount(other, SCREEN, LIST);
      expect(await screen.findByTestId('github-owner.none')).toBeInTheDocument();
    });
  });

  it('says why a number of the table is not the newest, and never a zero where nothing is kept or known', async () => {
    const absent = { count: null, read_at: null };
    for (const [values, text, code] of [
      [{ state: 'none', ...absent }, 'none kept here', null],
      [{ state: 'unread', ...absent }, 'not read yet', 'unread'],
      [{ state: 'running', count: 3 }, '3being read', 'running'],
      [{ state: 'waiting', count: 3 }, '3newer state to follow', 'waiting'],
      [{ state: 'failed', count: 3 }, '3last read failed', 'failed'],
      [{ state: 'failed', ...absent }, 'last read failed', 'failed'],
    ] as const) {
      mount(await world(page({ ignored_by_repo: [ignoredRow({ tests: cell(values) })] })), SCREEN, PATH);
      const row = await screen.findByTestId('github-owner.by-repo.table.row');
      expect(row).toHaveTextContent(text);
      const state = within(row).queryByTestId('github-owner.by-repo.state');
      if (code === null) expect(state).toBeNull();
      else expect(state).toHaveAttribute('data-state', code);
      const [measurements, ...tests] = within(row).getAllByTestId('github-owner.by-repo.count');
      expect(measurements).toHaveTextContent('0');
      expect(tests).toHaveLength('count' in values && values.count === null ? 0 : 1);
      cleanup();
    }
  });

  it('writes the date an ignored entry expires beside the time left, in German and English', async () => {
    const ignored = [entry({ state: 'ignored', ignored_until: '2027-01-10T12:00:00.000Z', result: 'fail' })];
    for (const [locale, date, left] of [
      ['de', '10.1.2027', 'in 2 Wochen'],
      ['en', '1/10/2027', 'in 2 wk.'],
    ] as const) {
      const t = await world(page({ now: '2026-12-26T12:00:00.000Z', ignored }));
      t.client.on(rows(t), () => entries({ now: '2026-12-26T12:00:00.000Z', entries: ignored }));
      for (const path of [PATH, `${PATH}/ignored`]) {
        mount(t, SCREEN, path, locale);
        const expiry = await screen.findByTestId('github-owner.expiry');
        expect(within(expiry).getByText(date), path).toHaveAttribute('datetime', ignored[0]!.ignored_until);
        expect(within(expiry).getByText(left), path).toBeInTheDocument();
        cleanup();
      }
    }
  });

  it('links the ignored entries of a card to exactly the rows of its repository and its list', async () => {
    const both = {
      'test-results': file({ counts: counts({ total: 40, ignored: 37, fresh: 3 }) }),
      'response-times': file({ counts: counts({ total: 20, ignored: 20 }) }),
    };
    const lists = { develop: both, staging: both };
    const t = await world(page({ repos: [repo({ lists }), repo({ repo: 'invented/two', lists })] }));
    mount(t, SCREEN, PATH);
    const cards = await screen.findAllByTestId('github-owner.repo');
    for (const [at, name] of ['one', 'two'].entries()) {
      for (const [number, list] of [
        [37, 'tests'],
        [20, 'endpoints'],
      ] as const) {
        expect(within(cards[at]!).getByRole('link', { name: `${number} ignored` })).toHaveAttribute(
          'href',
          `${PATH}/${list}?state=ignored&repo=${name}&org=${t.org}`,
        );
      }
    }
  });

  it('shows the branches in the order of the release flow, then the others by name', async () => {
    const branches = ['main', 'zeta', 'staging', 'alpha', 'develop'].map((name) => ({
      name,
      ci: 'success',
      read_at: '2026-12-26T09:59:00.000Z',
    }));
    mount(await world(page({ repos: [repo({ branches })] })), SCREEN, PATH);
    const ci = await screen.findByTestId('github-owner.ci');
    expect([...ci.querySelectorAll('[data-branch]')].map((item) => item.getAttribute('data-branch'))).toEqual([
      'develop',
      'staging',
      'main',
      'alpha',
      'zeta',
    ]);
  });

  it('says when a branch was never read, and how old it is once that is long ago', async () => {
    const branches = [
      { name: 'develop', ci: 'success', read_at: '2026-12-26T09:51:00.000Z' },
      { name: 'staging', ci: 'failure', read_at: '2026-12-26T07:00:00.000Z' },
      { name: 'main', ci: 'none', read_at: null },
    ];
    mount(await world(page({ repos: [repo({ branches })] })), SCREEN, PATH);
    const ci = await screen.findByTestId('github-owner.ci');
    const branch = (name: string) => ci.querySelector<HTMLElement>(`[data-branch="${name}"]`)!;
    expect(branch('develop')).toHaveTextContent(/^developgreen$/);
    expect(branch('staging')).toHaveTextContent('red');
    expect(within(branch('staging')).getByTestId('github-owner.branch.age')).toHaveTextContent('3 h ago');
    // never read is not "no checks"
    expect(branch('main')).toHaveTextContent(/^mainnever read yet$/);
  });

  it('leads from every count of pull requests to exactly those on the page of the repository', async () => {
    const pulls = { open: 5, conflict: 1, red: 1, ready: 1, review: 1, progress: 1 };
    const t = await world(page({ repos: [repo({ pulls })] }));
    mount(t, SCREEN, PATH);
    const links = within(await screen.findByTestId('github-owner.pulls')).getAllByRole('link');
    expect(links.map((link) => link.textContent)).toEqual([
      '5 open',
      '1 ready',
      '1 in review',
      '1 red',
      '1 with a conflict',
      '1 in progress',
    ]);
    expect(links.map((link) => link.getAttribute('href'))).toEqual(
      ['open', 'ready', 'review', 'red', 'conflict', 'progress'].map(
        (state) => `/o/${t.org}/repos/invented/one?counted=${state}`,
      ),
    );
  });

  it('says that no list is kept instead of waiting for one', async () => {
    const none = { 'test-results': NO_FILE, 'response-times': NO_FILE };
    const totals = { repos: 1, pulls: 0, ignored: null, tests_red: 0, tests_due: 0, times_due: 0, times_slow: 0 };
    mount(await world(page({ totals, repos: [repo({ lists: { develop: none, staging: none } })] })), SCREEN, PATH);
    expect(await screen.findByTestId('github-owner.ignored')).toHaveTextContent('No such list is kept.');
    cleanup();
    mount(await world(page({ totals })), SCREEN, PATH);
    expect(await screen.findByTestId('github-owner.ignored')).toHaveTextContent('The hub has not read a list yet.');
  });

  it('calls the time of an ignored endpoint neither good nor bad, as the hub does not judge it', async () => {
    const slow = entry({ list: 'response-times', state: 'ignored', duration: 185.5, result: null, slow: false });
    mount(await world(page({ ignored: [slow] })), SCREEN, PATH);
    const card = await screen.findByTestId('github-owner.ignored');
    const labels = within(card).getAllByText('185.5 ms');
    expect(labels.length).toBeGreaterThan(0);
    for (const label of labels) expect(label.closest('[data-tone]')).toHaveAttribute('data-tone', 'neutral');
  });

  it('shows a repository with what holds its release, each number a link to its rows on staging', async () => {
    const holds = [
      { kind: 'conflict' },
      { kind: 'merge_state' },
      { kind: 'draft' },
      { kind: 'checks', red: 1, running: 2 },
      { kind: 'list', list: 'test-results', state: 'waiting' },
      { kind: 'entries', list: 'test-results', red: 102, due: 14, never: 0, invalid: 0 },
      { kind: 'entries', list: 'response-times', red: 0, due: 0, never: 3, invalid: 1 },
      { kind: 'gate', item: 'something new', state: 'missing' },
      ...['light checks', 'heavy test runs', 'release review', 'response times'].map((item) => ({
        kind: 'gate',
        item,
        state: 'missing',
      })),
    ];
    const t = await world(
      page({
        repos: [
          repo({
            private: true,
            pulls: { open: 5, conflict: 1, red: 1, ready: 1, review: 1, progress: 1 },
            releases: [{ number: 9, title: 'Release', head: 'staging', base: 'main', holds }],
            lists: {
              develop: {
                'test-results': file({ counts: counts({ total: 3, red: 1, fresh: 2, expiring: 1 }) }),
                'response-times': NO_FILE,
              },
              staging: { 'test-results': file(), 'response-times': file() },
            },
          }),
          repo({ repo: 'invented/two', pulls: null, branches: [], problem: 'stale' }),
        ],
      }),
    );
    mount(t, SCREEN, PATH);
    const [one, two] = await screen.findAllByTestId('github-owner.repo');
    expect(within(one!).getByText('private')).toBeInTheDocument();
    expect(within(one!).getByTestId('github-owner.pulls')).toHaveTextContent('5 open');
    for (const text of ['Conflict with main', 'Still a draft', '1 check red', '2 checks running'])
      expect(within(one!).getByTestId('github-owner.releases')).toHaveTextContent(text);
    expect(within(one!).getByTestId('github-owner.releases')).toHaveTextContent('something new: missing');
    // one line per kind, the items of the gate in the last one: never more than ten entries (C3)
    const lines = within(within(one!).getByTestId('github-owner.release')).getAllByRole('listitem');
    expect(lines).toHaveLength(8);
    expect(within(lines[7]!).getAllByTestId('github-owner.hold')).toHaveLength(5);
    const red = within(one!).getByRole('link', { name: '102 test runs red' });
    expect(red.getAttribute('href')).toContain('branch=staging');
    expect(red.getAttribute('href')).toContain('state=red');
    expect(within(one!).getByRole('link', { name: '3 endpoints never measured' })).toBeInTheDocument();
    // a repository without a list says so
    expect(within(one!).getByTestId('github-owner.times')).toHaveTextContent('keeps no list');
    expect(within(one!).getByTestId('github-owner.tests')).toHaveTextContent('1 expires within the next 12 hours');
    expect(within(two!).getByTestId('github-owner.pulls')).toHaveTextContent('never read yet');
    expect(two).toHaveTextContent('Older than ten minutes');
    // what was never read is not "none"
    for (const id of ['ci', 'releases'])
      expect(within(two!).getByTestId(`github-owner.${id}`)).toHaveTextContent(/never read yet$/);
  });

  it('says one sentence for an unknown owner and for one of a foreign organization', async () => {
    const t = await world();
    mount(t, SCREEN, PATH);
    expect(await screen.findByTestId('github-owner.none')).toHaveTextContent('You see no maintained repository');
    expect(screen.queryByTestId('github-owner.screen')).toBeNull();
  });

  it('names a failed read, reads again on request and on a live frame', async () => {
    const t = await world();
    t.client.on(`GET /v1/orgs/${t.org}/github/invented`, () => {
      throw new HubError('unavailable', 503);
    });
    mount(t, SCREEN, PATH);
    expect(await screen.findByTestId('github-owner.failed')).toBeInTheDocument();
    t.client.on(`GET /v1/orgs/${t.org}/github/invented`, () => page());
    fireEvent.click(screen.getByTestId('github-owner.retry'));
    expect(await screen.findByTestId('github-owner.repo')).toBeInTheDocument();
    expect(screen.queryByTestId('github-owner.failed')).toBeNull();
    const read = t.client.of(`GET /v1/orgs/${t.org}/github/invented`).length;
    act(() => t.store.update('repos', (state) => ({ ...state, changes: { ...state.changes, [t.org]: 1 } })));
    await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/github/invented`)).toHaveLength(read + 1));
  });

  it('keeps the page when it cannot be read again, and says so', async () => {
    const t = await world(page());
    mount(t, SCREEN, PATH);
    await screen.findByTestId('github-owner.repo');
    t.client.on(`GET /v1/orgs/${t.org}/github/invented`, () => {
      throw new HubError('unavailable', 503);
    });
    frame(t);
    expect(await screen.findByTestId('github-owner.failed')).toHaveTextContent('it shows the last state');
    expect(screen.getByTestId('github-owner.repo')).toBeInTheDocument();
    t.client.on(`GET /v1/orgs/${t.org}/github/invented`, () => page());
    fireEvent.click(screen.getByTestId('github-owner.retry'));
    await waitFor(() => expect(screen.queryByTestId('github-owner.failed')).toBeNull());
    expect(screen.getByTestId('github-owner.repo')).toBeInTheDocument();
  });

  it('shows an answer although a newer frame arrived meanwhile, and never an older one after it', async () => {
    const t = await world();
    const answers = [held(), held(), held()];
    let asked = 0;
    t.client.on(`GET /v1/orgs/${t.org}/github/invented`, () => answers[asked++]!.answer);
    const named = (name: string) => page({ repos: [repo({ repo: `invented/${name}` })] });
    mount(t, SCREEN, PATH);
    frame(t);
    frame(t);
    await waitFor(() => expect(asked).toBe(3));
    await answers[0]!.give(named('first'));
    expect(await screen.findByRole('heading', { name: 'first' })).toBeInTheDocument();
    await answers[2]!.give(named('third'));
    expect(await screen.findByRole('heading', { name: 'third' })).toBeInTheDocument();
    await answers[1]!.give(named('second'));
    expect(screen.getByRole('heading', { name: 'third' })).toBeInTheDocument();
  });

  /** Each read of the page waits for its own answer; `{ code }` lets that read fail. */
  async function reads(count: number, orgs: (t: TaskWorld) => readonly string[] = (t) => [t.org], spare = 0) {
    const t = await world();
    const each = orgs(t);
    profile(t, each);
    const answers = each.map((org) => {
      const mine = Array.from({ length: count + spare }, held);
      let asked = 0;
      t.client.on(`GET /v1/orgs/${org}/github/invented`, async () => {
        const answer = await mine[asked++]!.answer;
        if (typeof answer.code === 'string') throw new HubError(answer.code, 503);
        return answer;
      });
      return mine;
    });
    mount(t, SCREEN, PATH);
    for (let more = 1; more < count; more += 1) frame(t);
    for (const org of each)
      await waitFor(() => expect(t.client.of(`GET /v1/orgs/${org}/github/invented`)).toHaveLength(count));
    return { t, mine: answers[0]!, other: answers[1] ?? [] };
  }

  const named = (name: string) => page({ repos: [repo({ repo: `invented/${name}` })] });
  const FAILED = { code: 'unavailable' };
  const UNKNOWN = { code: 'not_found' };
  const names = () => screen.queryAllByTestId('github-owner.repo').map((card) => within(card).getByRole('heading'));

  it('shows the older answer that arrives after the newer read failed, and says that the newer one failed', async () => {
    const { mine } = await reads(2);
    await mine[1]!.give(FAILED);
    expect(await screen.findByTestId('github-owner.failed')).toBeInTheDocument();
    expect(screen.queryByTestId('github-owner.repo')).toBeNull();
    await mine[0]!.give(named('first'));
    expect(await screen.findByRole('heading', { name: 'first' })).toBeInTheDocument();
    expect(screen.getByTestId('github-owner.failed')).toHaveTextContent('it shows the last state');
  });

  describe.each([[[0, 1, 2]], [[0, 2, 1]], [[1, 0, 2]], [[1, 2, 0]], [[2, 0, 1]], [[2, 1, 0]]])(
    'three reads whose answers arrive in the order %j',
    (order) => {
      it('shows the newer of two answers when the newest read failed', async () => {
        const { mine } = await reads(3);
        const answers = [named('first'), named('second'), FAILED];
        for (const read of order) await mine[read]!.give(answers[read]!);
        expect(await screen.findByRole('heading', { name: 'second' })).toBeInTheDocument();
        expect(names()).toHaveLength(1);
        expect(screen.getByTestId('github-owner.failed')).toHaveTextContent('it shows the last state');
      });

      it('never brings back an organization a newer answer no longer knows, and leaves the other one alone', async () => {
        const { mine, other } = await reads(3, (t) => [t.org, 'other']);
        const answers = [named('first'), UNKNOWN, FAILED];
        for (const read of order) {
          await mine[read]!.give(answers[read]!);
          await other[read]!.give(named('other'));
        }
        const failed = await screen.findByTestId('github-owner.failed');
        expect(await screen.findByRole('heading', { name: 'other' })).toBeInTheDocument();
        expect(names()).toHaveLength(1);
        expect(failed).not.toHaveTextContent('it shows the last state');
      });
    },
  );

  it('fills only the organization whose newest read failed, in the order of the organizations', async () => {
    const { mine, other } = await reads(2, (t) => [t.org, 'other']);
    await mine[1]!.give(FAILED);
    await other[1]!.give(named('other-new'));
    expect(await screen.findByRole('heading', { name: 'other-new' })).toBeInTheDocument();
    await mine[0]!.give(named('mine-old'));
    await other[0]!.give(named('other-old'));
    await screen.findByRole('heading', { name: 'mine-old' });
    expect(names().map((name) => name.textContent)).toEqual(['mine-old', 'other-new']);
    expect(screen.getByTestId('github-owner.failed').querySelectorAll('p')).toHaveLength(1);
  });

  it('says which organization could not be read, directly above its own figures or above all', async () => {
    const { t, mine, other } = await reads(2, (world) => [world.org, 'other']);
    const ORG = { role: 'member', private: false, default_wg: t.wg };
    act(() =>
      t.store.update('me', (me) => ({
        ...me,
        profile: {
          orgs: [
            { ...ORG, org_id: t.org, unique_name: 'first-org' },
            { ...ORG, org_id: 'other', unique_name: 'second-org' },
          ],
        },
      })),
    );
    await mine[0]!.give(named('mine'));
    await other[1]!.give(FAILED);
    const alone = await screen.findByTestId('github-owner.failed');
    expect(alone).toHaveTextContent('“second-org” could not be read:');
    const before = (a: Element, b: Element) => (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0;
    expect(before(alone, screen.getByTestId('github-owner.summary'))).toBe(true);
    // with an older page of its own, the notice stands between the two organizations
    await other[0]!.give(named('other-old'));
    await screen.findByRole('heading', { name: 'other-old' });
    const kept = screen.getByTestId('github-owner.failed');
    expect(kept).toHaveAttribute('data-org', 'other');
    expect(kept).toHaveTextContent('“second-org” could not be read again, it shows the last state');
    const [first, second] = screen.getAllByTestId('github-owner.summary');
    expect([before(first!, kept), before(kept, second!)]).toEqual([true, true]);
  });

  it('counts what one organization answered while another one of the same read is still asked', async () => {
    const { mine, other } = await reads(3, (t) => [t.org, 'other']);
    await mine[1]!.give(UNKNOWN);
    await mine[2]!.give(FAILED);
    await other[2]!.give(named('other'));
    await mine[0]!.give(named('first'));
    await other[0]!.give(named('other-old'));
    expect(await screen.findByRole('heading', { name: 'other' })).toBeInTheDocument();
    expect(names()).toHaveLength(1);
  });

  it('counts no answer to a read of an earlier visit', async () => {
    const { t, mine } = await reads(2, undefined, 1);
    t.client.on('GET /v1/orgs/other/github/invented', () => named('other'));
    await mine[1]!.give(UNKNOWN);
    expect(await screen.findByTestId('github-owner.none')).toBeInTheDocument();
    profile(t, ['other']);
    expect(await screen.findByRole('heading', { name: 'other' })).toBeInTheDocument();
    profile(t);
    await waitFor(() => expect(t.client.of(`GET /v1/orgs/${t.org}/github/invented`)).toHaveLength(3));
    await mine[2]!.give(FAILED);
    expect(await screen.findByTestId('github-owner.failed')).toBeInTheDocument();
    await mine[0]!.give(named('first'));
    expect(names()).toHaveLength(0);
  });

  it('shows nothing a former visit had read, not even an answer that waited for another organization', async () => {
    const { t, mine, other } = await reads(1, (world) => [world.org, 'other'], 1);
    const both = [t.org, 'other'];
    let third = 0;
    t.client.on('GET /v1/orgs/third/github/invented', () => {
      third += 1;
      return held().answer;
    });
    await mine[0]!.give(named('first'));
    expect(screen.getByTestId('github-owner.loading')).toBeInTheDocument();
    profile(t, ['third']);
    await waitFor(() => expect(third).toBe(1));
    profile(t, both);
    await waitFor(() => expect(t.client.of('GET /v1/orgs/other/github/invented')).toHaveLength(2));
    await other[1]!.give(named('other'));
    expect(names()).toHaveLength(0);
    await mine[1]!.give(FAILED);
    expect(await screen.findByRole('heading', { name: 'other' })).toBeInTheDocument();
    expect(names()).toHaveLength(1);
  });

  it('never brings back an owner the newest answer no longer knows', async () => {
    const { mine } = await reads(2);
    await mine[1]!.give(UNKNOWN);
    expect(await screen.findByTestId('github-owner.none')).toBeInTheDocument();
    await mine[0]!.give(named('first'));
    expect(screen.getByTestId('github-owner.none')).toBeInTheDocument();
    expect(screen.queryByTestId('github-owner.repo')).toBeNull();
  });

  it('leads from the figures of the page itself to its cards', async () => {
    const t = await world(
      page({ totals: { repos: 2, pulls: 7, ignored: 0, tests_red: 0, tests_due: 0, times_due: 0, times_slow: 0 } }),
    );
    const scrolled: Element[] = [];
    const scroll = vi.fn(function (this: Element) {
      scrolled.push(this);
    });
    Element.prototype.scrollIntoView = scroll;
    try {
      mount(t, SCREEN, PATH);
      const figure = await screen.findByRole('link', { name: '7' });
      expect(figure).toHaveAttribute('href', `${PATH}#repositories-${t.org}`);
      expect(scroll).not.toHaveBeenCalled();
      for (const times of [1, 2]) {
        fireEvent.click(figure);
        await waitFor(() => expect(scrolled).toHaveLength(times));
      }
      const cards = screen.getByRole('region', { name: 'Maintained repositories' });
      expect(cards).toContainElement(screen.getByTestId('github-owner.repo'));
      expect(scrolled[0]).toBe(cards);
      expect(cards).toHaveFocus();
    } finally {
      Reflect.deleteProperty(Element.prototype, 'scrollIntoView');
    }
  });

  it('goes to the cards of the address once a later read brings them, after the first one failed', async () => {
    const t = await world();
    profile(t, [t.org, 'other']);
    t.client.on('GET /v1/orgs/other/github/invented', () => named('other'));
    t.client.on(`GET /v1/orgs/${t.org}/github/invented`, () => {
      throw new HubError('unavailable', 503);
    });
    mount(t, SCREEN, `${PATH}#repositories-${t.org}`);
    await screen.findByRole('heading', { name: 'other' });
    expect(document.body).toHaveFocus();
    t.client.on(`GET /v1/orgs/${t.org}/github/invented`, () => named('mine'));
    fireEvent.click(screen.getByTestId('github-owner.retry'));
    const card = (await screen.findByRole('heading', { name: 'mine' })).closest('section[tabindex]');
    await waitFor(() => expect(card).toHaveFocus());
  });

  it('asks nobody while the organizations of the user are unknown, and says so of a user without one', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/orgs/${t.org}/github/invented`, () => page());
    act(() => t.store.update('me', (me) => ({ ...me, profile: null })));
    mount(t, SCREEN, PATH);
    expect(await screen.findByTestId('github-owner.loading')).toHaveTextContent('Reading the overview…');
    expect(t.client.of(`GET /v1/orgs/${t.org}/github/invented`)).toHaveLength(0);
    profile(t);
    expect(await screen.findByTestId('github-owner.repo')).toBeInTheDocument();
    profile(t, []);
    expect(await screen.findByTestId('github-owner.none')).toHaveTextContent('You see no maintained repository');
    expect(t.client.of(`GET /v1/orgs/${t.org}/github/invented`)).toHaveLength(1);
  });

  it('names the newest failure although an older read fails after it', async () => {
    const { mine } = await reads(2);
    await mine[1]!.give(FAILED);
    const code = () => screen.getByTestId('github-owner.failed').querySelector('p')!.getAttribute('data-code');
    await waitFor(() => expect(code()).toBe('unavailable'));
    await mine[0]!.give({ code: 'forbidden' });
    expect(code()).toBe('unavailable');
  });

  it('names an organization that could not be read by its own name, and by its kind while it has none', async () => {
    const { t, mine } = await reads(1);
    await mine[0]!.give(FAILED);
    expect(await screen.findByTestId('github-owner.failed')).toHaveTextContent('“Organization” could not be read:');
    act(() =>
      putEvents(t.store, t.org, [
        {
          org: t.org,
          scopeId: t.org,
          scopeSeq: 1,
          receivedAt: null,
          event: {},
          status: 'verified',
          code: null,
          header: { kind: 'org.profile', ref: '', author: 'someone', wg: '', id: 'named' },
          body: { name: 'Invented Ltd' },
        },
      ]),
    );
    expect(screen.getByTestId('github-owner.failed')).toHaveTextContent('“Invented Ltd” could not be read:');
  });

  it('says of a release that nothing the hub knows holds it, and of a repository that GitHub could not be read', async () => {
    const releases = [{ number: 9, title: 'Release', head: 'staging', base: 'main', holds: [] }];
    mount(await world(page({ repos: [repo({ releases, problem: 'server_error' })] })), SCREEN, PATH);
    expect(await screen.findByTestId('github-owner.release.free')).toHaveTextContent('nothing that holds it');
    expect(screen.queryByTestId('github-owner.hold')).toBeNull();
    expect(screen.getByTestId('github-owner.problem')).toHaveTextContent('the last read from GitHub failed');
  });

  it('gives the time of an endpoint the tone the hub judges it with', async () => {
    const time = (values: Json) => entry({ list: 'response-times', result: null, ...values });
    const ignored = [
      time({ entry: 'over', duration: 140, slow: true }),
      time({ entry: 'within', duration: 40, state: 'fresh' }),
    ];
    mount(await world(page({ ignored })), SCREEN, PATH);
    const card = await screen.findByTestId('github-owner.ignored');
    for (const [text, tone] of [
      ['140 ms', 'bad'],
      ['40 ms', 'good'],
    ] as const)
      expect(within(card).getAllByText(text)[0]!.closest('[data-tone]'), text).toHaveAttribute('data-tone', tone);
  });

  it('speaks German', async () => {
    const t = await world(page({ ignored: [entry({ state: 'ignored', target: null })] }));
    mount(t, SCREEN, PATH, 'de');
    expect((await screen.findAllByText('Niemand zugeordnet')).length).toBeGreaterThan(0);
  });
});

describe('the lists', () => {
  it('reads the rows of the address and the next page', async () => {
    const t = await world();
    t.client.on(rows(t), (_body, target) =>
      target.includes('after=')
        ? entries({ total: 2, entries: [entry({ entry: 'second', state: 'due', reason: 'too_old' })] })
        : entries({
            total: 2,
            next: 100,
            entries: [entry({ entry: 'first', state: 'red', slow: true, invalid: true })],
          }),
    );
    mount(t, SCREEN, `${PATH}/tests?state=red&repo=one&org=${t.org}`);
    expect(await screen.findByTestId('github-owner.entries.total')).toHaveTextContent('2 entries on develop');
    expect(t.client.of(rows(t))[0]!.target).toContain('list=test-results&state=red&repo=one');
    expect(screen.getByTestId('github-owner.entry')).toHaveTextContent('first');
    // no control brings the next page: the end of the list does, also for the Tab key
    expect(screen.queryByRole('button', { name: /more/i })).toBeNull();
    toEnd();
    await waitFor(() => expect(screen.getAllByTestId('github-owner.entry')).toHaveLength(2));
    // under a filter the number stays the hub's: the browser counts no rows of its own (E-101)
    expect(screen.getByTestId('github-owner.entries.total')).toHaveAttribute('data-total', '2');
    expect(screen.queryByTestId('github-owner.entries.count')).toBeNull();
    expect(screen.getByTestId('github-owner.entry.reason')).toHaveTextContent('older than 72 hours');
  });

  it('lists the ignored tests of a repository: the runs with their date, a marker with its file, line and kind', async () => {
    const until = '2027-01-10T12:00:00.000Z';
    const mark = (line: number, kind: string) =>
      entry({
        entry: 'tests/a.test.ts',
        state: 'ignored',
        at: null,
        result: null,
        due_at: null,
        marker: { line, kind },
      });
    const t = await world();
    const facts = { read_at: '2026-12-26T09:59:00.000Z', problem: null };
    const kept = (name: string, list: Json, markers: Json) => ({
      ...facts,
      repo: `invented/${name}`,
      lists: { 'test-results': list },
      markers,
    });
    t.client.on(rows(t), () =>
      entries({
        total: 3,
        entries: [entry({ entry: 'run', state: 'ignored', ignored_until: until }), mark(3, 'skip'), mark(9, 'failing')],
        repos: [
          kept('one', file(), cell({ count: 2 })),
          kept('bare', NO_FILE, cell({ state: 'none' })),
          kept('new', NO_FILE, cell({ state: 'unread', count: null, read_at: null })),
          kept('broken', NO_FILE, cell({ state: 'failed', count: 4 })),
        ],
      }),
    );
    mount(t, SCREEN, `${PATH}/tests?state=skipped&branch=staging&repo=one`);
    const [run, first, second] = await screen.findAllByTestId('github-owner.entry');
    // the hub answers these of develop alone, so the address of another branch asks for none
    expect(t.client.of(rows(t))[0]!.target).toMatch(/\?list=test-results&state=skipped&repo=one$/);
    expect(within(run!).getByTestId('github-owner.expiry')).toBeInTheDocument();
    expect(within(run!).queryByTestId('github-owner.entry.marker')).toBeNull();
    expect(first).toHaveTextContent('tests/a.test.ts:3');
    expect(within(first!).getByTestId('github-owner.entry.marker')).toHaveTextContent('skipped in the code');
    expect(within(first!).queryByTestId('github-owner.target')).toBeNull();
    expect(second).toHaveTextContent('tests/a.test.ts:9');
    expect(within(second!).getByTestId('github-owner.entry.marker')).toHaveTextContent('expected to fail in the code');
    expect(screen.getByTestId('github-owner.entries.none')).toHaveTextContent('Keeps no list: bare');
    expect(screen.getByTestId('github-owner.entries.unread')).toHaveTextContent('Without data: new');
    expect(screen.getByTestId('github-owner.entries.stale')).toHaveTextContent('Not up to date: broken');
  });

  it('reads no further page of rows a newer read is about to replace', async () => {
    const t = await world();
    t.client.on(rows(t), () => entries({ total: 2, next: 100, entries: [entry({ entry: 'old' })] }));
    mount(t, SCREEN, `${PATH}/tests`);
    expect(await screen.findByTestId('github-owner.entry')).toHaveTextContent('old');
    let answer = (_page: Json): void => undefined;
    const held = new Promise<Json>((resolve) => (answer = resolve));
    t.client.on(rows(t), () => held);
    act(() => t.store.update('repos', (state) => ({ ...state, changes: { ...state.changes, [t.org]: 1 } })));
    await waitFor(() => expect(t.client.of(rows(t))).toHaveLength(2));
    toEnd();
    await act(async () => answer(entries({ total: 1, entries: [entry({ entry: 'new' })] })));
    await waitFor(() => expect(screen.getByTestId('github-owner.entry')).toHaveTextContent('new'));
    expect(t.client.of(rows(t)).filter((call) => call.target.includes('after='))).toHaveLength(0);
  });

  it('keeps the rows when the next page cannot be read, and reads it again on request only', async () => {
    const t = await world();
    let fails = true;
    t.client.on(rows(t), (_body, target) => {
      if (!target.includes('after=')) return entries({ total: 2, next: 100, entries: [entry({ entry: 'first' })] });
      if (fails) throw new HubError('unavailable', 503);
      return entries({ total: 2, entries: [entry({ entry: 'second' })] });
    });
    mount(t, SCREEN, `${PATH}/tests`);
    await screen.findByTestId('github-owner.entry');
    toEnd();
    const retry = await screen.findByTestId('github-owner.entries.rows.retry');
    expect(screen.getByTestId('github-owner.entries.rows.older')).toHaveTextContent(
      'The next entries could not be loaded.',
    );
    expect(screen.getByTestId('github-owner.entry')).toHaveTextContent('first');
    expect(t.client.of(rows(t))).toHaveLength(2);
    fails = false;
    fireEvent.click(retry);
    await waitFor(() => expect(screen.getAllByTestId('github-owner.entry')).toHaveLength(2));
    expect(screen.queryByTestId('github-owner.entries.rows.older')).toBeNull();
  });

  it('reads as many rows again on a live frame as are shown, and shows a row that moved between two pages once', async () => {
    const t = await world();
    t.client.on(rows(t), (_body, target) =>
      target.includes('after=')
        ? entries({ total: 2, entries: [entry({ entry: 'first' }), entry({ entry: 'second' })] })
        : entries({ total: 2, next: 100, entries: [entry({ entry: 'first' })] }),
    );
    mount(t, SCREEN, `${PATH}/tests`);
    await screen.findByTestId('github-owner.entry');
    toEnd();
    await waitFor(() => expect(screen.getAllByTestId('github-owner.entry')).toHaveLength(2));
    act(() => t.store.update('repos', (state) => ({ ...state, changes: { ...state.changes, [t.org]: 1 } })));
    await waitFor(() => expect(t.client.of(rows(t))).toHaveLength(4));
    expect(screen.getAllByTestId('github-owner.entry')).toHaveLength(2);
  });

  it('brings the next page although frames keep coming, with one read at a time', async () => {
    const t = await world();
    const page1 = () => entries({ total: 2, next: 100, entries: [entry({ entry: 'first' })] });
    const page2 = () => entries({ total: 2, entries: [entry({ entry: 'second' })] });
    t.client.on(rows(t), page1);
    mount(t, SCREEN, `${PATH}/tests`);
    await screen.findByTestId('github-owner.entry');
    const again = held();
    t.client.on(rows(t), (_body, target) => (target.includes('after=') ? page2() : again.answer));
    frame(t);
    await waitFor(() => expect(t.client.of(rows(t))).toHaveLength(2));
    frame(t);
    toEnd();
    frame(t);
    expect(t.client.of(rows(t))).toHaveLength(2);
    await again.give(page1());
    // the read under way brings the page asked for; the frames meanwhile ask for one more read of both pages
    await waitFor(() => expect(t.client.of(rows(t))).toHaveLength(5));
    expect(screen.getAllByTestId('github-owner.entry')).toHaveLength(2);
    expect(t.client.of(rows(t)).map((call) => call.target.includes('after='))).toEqual([
      false,
      false,
      true,
      false,
      true,
    ]);
  });

  it('shows no row of the former filter while the rows of another one are read, and keeps its choices', async () => {
    const t = await world();
    const other = held();
    t.client.on(rows(t), (_body, target) =>
      target.includes('state=red') ? other.answer : entries({ entries: [entry({ entry: 'former' })] }),
    );
    mount(t, SCREEN, `${PATH}/tests`);
    await screen.findByText('former');
    fireEvent.change(screen.getByLabelText('State'), { target: { value: 'red' } });
    await waitFor(() => expect(screen.queryByText('former')).toBeNull());
    expect(screen.getByTestId('github-owner.entries.empty')).toHaveTextContent('Reading the list…');
    expect(within(screen.getByLabelText('Repository')).getByRole('option', { name: 'one' })).toBeInTheDocument();
    await other.give(entries({ entries: [entry({ entry: 'new', state: 'red', result: 'fail' })] }));
    expect(await screen.findByText('new')).toBeInTheDocument();
  });

  it('reads no further page once the page was left', async () => {
    const t = await world();
    const page1 = () => entries({ total: 2, next: 100, entries: [entry({ entry: 'first' })] });
    t.client.on(rows(t), (_body, target) =>
      target.includes('after=') ? entries({ total: 2, entries: [entry({ entry: 'second' })] }) : page1(),
    );
    mount(t, SCREEN, `${PATH}/tests`);
    await screen.findByTestId('github-owner.entry');
    toEnd();
    await waitFor(() => expect(screen.getAllByTestId('github-owner.entry')).toHaveLength(2));
    const again = held();
    t.client.on(rows(t), () => again.answer);
    frame(t);
    await waitFor(() => expect(t.client.of(rows(t))).toHaveLength(3));
    cleanup();
    await again.give(page1());
    expect(t.client.of(rows(t))).toHaveLength(3);
  });

  it('shows the result or time of a row beside the reason it does not pass', async () => {
    const t = await world();
    t.client.on(rows(t), () =>
      entries({
        entries: [
          entry({ entry: 'old', state: 'due', reason: 'too_old' }),
          entry({
            entry: 'slow',
            list: 'response-times',
            state: 'due',
            reason: 'too_old',
            duration: 185.5,
            result: null,
          }),
          entry({ entry: 'red', state: 'red', reason: 'failed', result: 'fail' }),
          entry({ entry: 'broken', state: 'due', reason: 'unreadable', at: null, duration: null, result: null }),
        ],
      }),
    );
    mount(t, SCREEN, `${PATH}/ignored`);
    await screen.findByText('broken');
    const said = screen
      .getAllByTestId('github-owner.entry')
      .map((row) => within(row).queryByTestId('github-owner.entry.result')?.textContent ?? null);
    expect(said).toEqual(['green', '185.5 ms', null, null]);
    expect(screen.getAllByTestId('github-owner.entry.reason')).toHaveLength(4);
  });

  it('keeps what a live frame read again when only the further page after it fails, and offers that page', async () => {
    const t = await world();
    const page1 = (name: string) => entries({ total: 2, next: 100, entries: [entry({ entry: name })] });
    t.client.on(rows(t), () => page1('old'));
    mount(t, SCREEN, `${PATH}/tests`);
    await screen.findByText('old');
    const again = held();
    let fails = true;
    t.client.on(rows(t), (_body, target) => {
      if (!target.includes('after=')) return again.answer;
      if (fails) throw new HubError('unavailable', 503);
      return entries({ total: 2, entries: [entry({ entry: 'second' })] });
    });
    frame(t);
    await waitFor(() => expect(t.client.of(rows(t))).toHaveLength(2));
    toEnd();
    await again.give(page1('renewed'));
    expect(await screen.findByText('renewed')).toBeInTheDocument();
    expect(screen.queryByTestId('github-owner.entries.failed')).toBeNull();
    const retry = await screen.findByTestId('github-owner.entries.rows.retry');
    expect(screen.getByTestId('github-owner.entries.rows.older')).toHaveTextContent(
      'The next entries could not be loaded.',
    );
    fails = false;
    fireEvent.click(retry);
    await screen.findByText('second');
    expect(t.client.of(rows(t)).at(-1)!.target).toContain('after=100');
  });

  it('keeps the rows when they cannot be read again, and reads them on request', async () => {
    const t = await world();
    t.client.on(rows(t), () => entries({ total: 1, entries: [entry({ entry: 'first' })] }));
    mount(t, SCREEN, `${PATH}/tests`);
    await screen.findByTestId('github-owner.entry');
    t.client.on(rows(t), () => {
      throw new HubError('unavailable', 503);
    });
    frame(t);
    const alert = await screen.findByTestId('github-owner.entries.failed');
    expect(alert).toHaveTextContent('it shows the last state');
    expect(alert).toHaveAttribute('data-code', 'unavailable');
    expect(screen.getByTestId('github-owner.entry')).toHaveTextContent('first');
    t.client.on(rows(t), () => entries({ total: 1, entries: [entry({ entry: 'newer' })] }));
    fireEvent.click(screen.getByTestId('github-owner.entries.retry'));
    await waitFor(() => expect(screen.queryByTestId('github-owner.entries.failed')).toBeNull());
    expect(screen.getByTestId('github-owner.entry')).toHaveTextContent('newer');
  });

  it('keeps every row shown when one of their pages cannot be read again, and says so', async () => {
    const t = await world();
    let fails = false;
    t.client.on(rows(t), (_body, target) => {
      if (!target.includes('after=')) return entries({ total: 2, next: 100, entries: [entry({ entry: 'first' })] });
      if (fails) throw new HubError('unavailable', 503);
      return entries({ total: 2, entries: [entry({ entry: 'second' })] });
    });
    mount(t, SCREEN, `${PATH}/tests`);
    await screen.findByTestId('github-owner.entry');
    toEnd();
    await waitFor(() => expect(screen.getAllByTestId('github-owner.entry')).toHaveLength(2));
    fails = true;
    frame(t);
    expect(await screen.findByTestId('github-owner.entries.failed')).toHaveTextContent('it shows the last state');
    expect(screen.getAllByTestId('github-owner.entry')).toHaveLength(2);
  });

  it.each([
    ['answers', () => entries({ entries: [entry({ entry: 'late' })] })],
    ['fails', () => Promise.reject(new HubError('unavailable', 503))],
  ])('counts nothing of a read of the former filter that %s late', async (_how, late) => {
    // the first page under way in one round, the page after it in the other
    for (const further of [false, true]) {
      const t = await world();
      const former = held();
      t.client.on(rows(t), async (_body, target) => {
        if (target.includes('state=red')) return entries({ entries: [entry({ entry: 'red one', state: 'red' })] });
        if (further && !target.includes('after='))
          return entries({ total: 2, next: 100, entries: [entry({ entry: 'former' })] });
        await former.answer;
        return late();
      });
      mount(t, SCREEN, `${PATH}/tests`);
      if (further) {
        await screen.findByText('former');
        toEnd();
      }
      await waitFor(() => expect(t.client.of(rows(t))).toHaveLength(further ? 2 : 1));
      fireEvent.change(screen.getByLabelText('State'), { target: { value: 'red' } });
      expect(await screen.findByText('red one')).toBeInTheDocument();
      await former.give({});
      expect(screen.getAllByTestId('github-owner.entry')).toHaveLength(1);
      expect(screen.getByTestId('github-owner.entry')).toHaveTextContent('red one');
      expect(screen.queryByTestId('github-owner.entries.failed')).toBeNull();
      expect(screen.queryByTestId('github-owner.entries.rows.retry')).toBeNull();
      cleanup();
    }
  });

  it('asks nobody while the organizations of the user are unknown, and says so of a user without one', async () => {
    const t = await taskWorld();
    t.client.on(rows(t), () => entries());
    act(() => t.store.update('me', (me) => ({ ...me, profile: null })));
    mount(t, SCREEN, `${PATH}/tests`);
    expect(await screen.findByTestId('github-owner.entries.empty')).toHaveTextContent('Reading the list…');
    expect(t.client.of(rows(t))).toHaveLength(0);
    profile(t);
    expect(await screen.findByTestId('github-owner.entry')).toBeInTheDocument();
    profile(t, []);
    expect(await screen.findByTestId('github-owner.none')).toBeInTheDocument();
    expect(t.client.of(rows(t))).toHaveLength(1);
  });

  it('shows a dash for a row without a result', async () => {
    const t = await world();
    t.client.on(rows(t), () => entries({ entries: [entry({ state: 'due', reason: 'future', result: null })] }));
    mount(t, SCREEN, `${PATH}/tests`);
    expect(await screen.findByTestId('github-owner.entry.result')).toHaveTextContent(/^–$/);
    expect(screen.getByTestId('github-owner.entry.reason')).toHaveTextContent('time lies in the future');
  });

  it('keeps the filters for a repository the hub does not know, and takes the number of the filtered rows from the hub', async () => {
    const t = await world();
    t.client.on(rows(t), (_body, target) => {
      if (target.includes('repo=gone')) throw new HubError('not_found', 404);
      return entries({ total: 1, entries: [entry()] });
    });
    mount(t, SCREEN, `${PATH}/tests?state=fresh&repo=gone`);
    expect(await screen.findByTestId('github-owner.entries.no-repo')).toHaveTextContent('“gone” of “invented”');
    const filter = screen.getByLabelText('Repository');
    expect(filter).toHaveValue('gone');
    fireEvent.change(filter, { target: { value: '' } });
    expect(await screen.findByTestId('github-owner.entry')).toBeInTheDocument();
    expect(screen.getByTestId('github-owner.entries.total')).toHaveTextContent(/^1 entry on develop$/);
    expect(screen.queryByTestId('github-owner.entries.count')).toBeNull();
    // without a filter the list names its number itself, and the page does not say it a second time
    fireEvent.change(screen.getByLabelText('State'), { target: { value: '' } });
    await waitFor(() => expect(screen.getByTestId('github-owner.entries.count')).toHaveTextContent(/^1 entry$/));
    expect(screen.queryByTestId('github-owner.entries.total')).toBeNull();
  });

  it('names the repositories whose list is absent or not up to date', async () => {
    const t = await world();
    const facts = (name: string, values: Json) => ({
      repo: `invented/${name}`,
      read_at: null,
      problem: null,
      lists: { 'response-times': file(values) },
      markers: null,
    });
    t.client.on(rows(t), () =>
      entries({ total: null, entries: [], repos: [facts('bare', { state: 'none', counts: null })] }),
    );
    mount(t, SCREEN, `${PATH}/endpoints`);
    // without a list the page names no number of rows, never 0
    expect(await screen.findByText('No such list is kept.')).toBeInTheDocument();
    expect(screen.getByTestId('github-owner.entries.none')).toHaveTextContent(/^Keeps no list: bare$/);
    expect(screen.queryByTestId('github-owner.entries.unread')).toBeNull();
    for (const id of ['total', 'count']) expect(screen.queryByTestId(`github-owner.entries.${id}`)).toBeNull();
    cleanup();
    t.client.on(rows(t), () =>
      entries({
        total: 0,
        entries: [],
        repos: [
          facts('bare', { state: 'none', counts: null }),
          facts('first', { state: 'waiting', counts: null }),
          facts('late', { state: 'waiting' }),
        ],
      }),
    );
    mount(t, SCREEN, `${PATH}/endpoints`);
    expect(await screen.findByTestId('github-owner.entries.unread')).toHaveTextContent(/^Without data: first$/);
    expect(screen.getByTestId('github-owner.entries.none')).toHaveTextContent(/^Keeps no list: bare$/);
    expect(screen.getByTestId('github-owner.entries.stale')).toHaveTextContent(/^Not up to date: late$/);
    expect(screen.getByTestId('github-owner.entries.empty')).toHaveTextContent('No entry matches.');
  });

  it('says of the one repository asked for whether it keeps no list or the hub has not read it', async () => {
    const t = await world();
    const facts = (name: string, values: Json) => ({
      repo: `invented/${name}`,
      read_at: null,
      problem: null,
      lists: { 'test-results': file(values) },
      markers: null,
    });
    // the hub names every repository of the owner, and no number for one without a list it read
    t.client.on(rows(t), () =>
      entries({
        total: null,
        entries: [],
        repos: [
          facts('bare', { state: 'none', counts: null }),
          facts('first', { state: 'waiting', counts: null }),
          facts('full', {}),
        ],
      }),
    );
    for (const [address, text] of [
      ['Bare', 'No such list is kept.'],
      ['first', 'The hub has not read a list yet.'],
    ]) {
      mount(t, SCREEN, `${PATH}/tests?repo=${address}`);
      expect(await screen.findByText(text!)).toBeInTheDocument();
      cleanup();
    }
  });

  it('never says "without data" of a repository with rows of one of both lists', async () => {
    const t = await world();
    const both = (name: string, times: Json, problem: string | null = null) => ({
      repo: `invented/${name}`,
      read_at: null,
      problem,
      lists: { 'test-results': file(), 'response-times': file(times) },
      markers: null,
    });
    t.client.on(rows(t), () =>
      entries({
        repos: [
          both('tests-only', { state: 'none', counts: null }),
          both('half-read', { state: 'waiting', counts: null }),
          both('old', {}, 'stale'),
          both('current', {}),
        ],
      }),
    );
    mount(t, SCREEN, `${PATH}/ignored`);
    expect(await screen.findByTestId('github-owner.entries.stale')).toHaveTextContent(
      /^Not up to date: half-read, old$/,
    );
    expect(screen.queryByTestId('github-owner.entries.unread')).toBeNull();
  });

  it('calls an endpoint never measured and a test run never run, in the filter and in the row', async () => {
    for (const [address, list, word, other] of [
      ['endpoints', 'response-times', 'never measured', 'never run'],
      ['tests', 'test-results', 'never run', 'never measured'],
    ] as const) {
      const t = await world();
      t.client.on(rows(t), () =>
        entries({ entries: [entry({ list, state: 'due', reason: 'never', at: null, duration: null, result: null })] }),
      );
      mount(t, SCREEN, `${PATH}/${address}?state=never`);
      expect(await screen.findByTestId('github-owner.entry.reason')).toHaveTextContent(word);
      expect(screen.getAllByText(word).length, `${address}: the filter and the row`).toBeGreaterThan(1);
      expect(screen.queryByText(other)).toBeNull();
      cleanup();
    }
  });

  it('asks for the ignored entries of both lists', async () => {
    const t = await world();
    t.client.on(rows(t), () => entries({ entries: [entry({ state: 'ignored' })] }));
    mount(t, SCREEN, `${PATH}/ignored`);
    expect(await screen.findByText('Assigned to nobody')).toBeInTheDocument();
    expect(t.client.of(rows(t))[0]!.target.split('?')[1]).toBe('state=ignored');
    // without a choice the hub answers develop, so the filter never says "All" for it
    const options = within(screen.getByLabelText('Branch')).getAllByRole('option');
    expect(options.map((option) => option.textContent)).toEqual(['develop', 'staging']);
  });

  it('shows the same page for an unknown owner and names a failed read', async () => {
    const t = await world();
    mount(t, SCREEN, `${PATH}/tests`);
    expect(await screen.findByTestId('github-owner.none')).toBeInTheDocument();
    cleanup();
    t.client.on(rows(t), () => {
      throw new HubError('unavailable', 503);
    });
    mount(t, SCREEN, `${PATH}/tests`);
    expect(await screen.findByTestId('github-owner.entries.failed')).toHaveAttribute('data-code', 'unavailable');
  });
});
