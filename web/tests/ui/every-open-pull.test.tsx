// U-WEB-ui-every-open-pull (ADR-1516 section 10, the owner's order of 2026-12-22; contracts/changes/PULLS-EVERY-OPEN.md):
// "Every open pull request" on the one page "Pull Requests" in jsdom against the core task world and a fake hub, with the
// switch `pulls_one_page` set by the test. The feature and the release pull requests stand in two lists with the hub's
// totals; each row shows the hub's state, blockers, task and person and who acts next; the filters, the order and the
// chosen person go to the hub and stand in the address; "Load more" and "Load all" read further pages; the workgroup's
// linked list keeps its actions below. With the switch `pulls_age_filter` the lists take the age of the filter at the
// top (ADR-1516 section 11) and show no age control of their own.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { EVERY_KEYS, MAX_PAGES, queryOf, STATE_TONE, WORK_TONE } from '../../src/ui/screens/open-pulls/EveryOpenPull';
import { ONE_PAGE_MAX_ROWS } from '../../src/ui/screens/open-pulls/onePage';
import { routes as entryRoutes } from '../../src/ui/screens/open-pulls/routes';
import { routes as workgroupRoutes } from '../../src/ui/screens/pulls/routes';
import { STATES, WORK_ACTORS, WORK_KINDS, WORK_STEPS } from '../../src/core/repos/openAll';
import { taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';
import { explained } from './explained';
import { readOn } from './reach';

const ROUTES = [...entryRoutes, ...workgroupRoutes] as never as { path: string; element: never }[];
const TASK = '0190f000-0000-7000-8000-0000000000a1';
const OTHER = '0190f000-0000-7000-8000-0000000000e1';

afterEach(() => cleanup());

function switches(t: TaskWorld) {
  act(() =>
    t.store.update('config', (config) => ({
      ...config,
      config: { ...config.config, features: { pulls_one_page: true, pulls_stale_by_person: true } } as never,
    })),
  );
}

const id = (n: number) => `0190f000-0000-7000-8000-${String(n).padStart(12, '0')}`;

/** One row of the hub's answer. */
function row(n: number, values: Record<string, unknown> = {}) {
  return {
    id: id(n),
    repo: 'Example-Org/App',
    number: n,
    title: `Pull ${n}`,
    author: 'someone',
    draft: false,
    base: 'develop',
    release: false,
    created_at: '2026-12-20T08:00:00.000Z',
    updated_at: '2026-12-22T09:00:00.000Z',
    changed_at: '2026-12-22T09:05:00.000Z',
    state: 'review',
    blockers: ['review1_missing', 'review2_missing'],
    task: null,
    task_hidden: false,
    person_id: null,
    next: 'author',
    work: work('idle', 'no_task'),
    ...values,
  };
}

/** The field `work` of a row (ADR-3368). */
function work(kind: string, step: string | null, values: Record<string, unknown> = {}) {
  return { kind, step, unknown: null, by: null, since: null, until: null, overdue: false, ...values };
}

interface Served {
  readonly targets: URLSearchParams[];
}

/** The fake hub: the setting's counts, empty workgroup lists and the list of every open pull request. */
function serve(t: TaskWorld, answer: (query: URLSearchParams) => unknown): Served {
  const targets: URLSearchParams[] = [];
  t.client.on(`GET /v1/orgs/${t.org}/pulls/open-counts`, () => ({
    repos: [
      { repo: 'Example-Org/App', open: 4 },
      { repo: 'example-org/lib', open: 1 },
    ],
    total: 5,
    uncounted: 0,
  }));
  t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, (_body: unknown, target: string) =>
    target.includes('state=obligation')
      ? { items: [], next_cursor: null }
      : {
          items: [],
          next_cursor: null,
          counts: { open: 0, conflict: 0, untold: 0, waiting: 0, stale: 0 },
          stale_people: [],
          open_people: [],
        },
  );
  t.client.on(`GET /v1/orgs/${t.org}/pulls/open-all`, (_body: unknown, target: string) => {
    const query = new URL(target, 'https://hub.example').searchParams;
    targets.push(query);
    return answer(query);
  });
  return { targets };
}

/** The four feature rows of the scene and one release row. */
function scene(t: TaskWorld) {
  return serve(t, (query) =>
    query.get('kind') === 'release'
      ? {
          total: 1,
          uncounted: 1,
          pulls: [
            row(9, {
              repo: 'example-org/lib',
              release: true,
              base: 'staging',
              state: 'ready',
              blockers: ['release'],
              next: 'release',
            }),
          ],
          more: false,
          next: null,
        }
      : {
          total: 4,
          uncounted: 1,
          pulls: [
            row(1, {
              state: 'conflict',
              blockers: ['conflict', 'checks_red'],
              task: { id: TASK, number: 12 },
              person_id: t.me.id,
              next: 'person',
            }),
            row(2, { state: 'ready', blockers: [], task: { id: TASK, number: null }, next: 'merge' }),
            row(3, { state: 'waiting', blockers: ['checks_running'], task_hidden: true, next: 'ci' }),
            row(4, { draft: true, state: 'draft', blockers: ['draft', 'merge_state', 'checks_none'] }),
          ],
          more: false,
          next: null,
        },
  );
}

const reads = (served: Served, kind = 'feature') =>
  served.targets.filter((query) => (query.get('kind') ?? 'feature') === kind);

describe('every open pull request on the one page', () => {
  it('shows the feature and the release pull requests with the hub totals, states, blockers and who acts next', async () => {
    const t = await taskWorld();
    switches(t);
    scene(t);
    mount(t, ROUTES, `/o/${t.org}/pulls?person=all`);
    const section = await screen.findByTestId('pulls.every');
    expect(screen.getByTestId('pulls.every.title')).toHaveTextContent('Every open pull request');
    const feature = within(section).getByTestId('pulls.every.feature');
    await waitFor(() => expect(within(feature).getAllByTestId('pulls.every.row')).toHaveLength(4));
    // the hub's total, never a count of the client
    expect(within(feature).getByTestId('pulls.every.feature.total')).toHaveTextContent('4 open');
    expect(within(feature).getByTestId('pulls.every.feature.uncounted')).toHaveTextContent(
      'Repositories without a current read: 1',
    );
    const rows = within(feature).getAllByTestId('pulls.every.row');
    const [first, second, third, fourth] = rows as [HTMLElement, HTMLElement, HTMLElement, HTMLElement];
    expect(within(first).getByTestId('pulls.every.number')).toHaveAttribute(
      'href',
      'https://github.com/Example-Org/App/pull/1',
    );
    expect(within(first).getByTestId('pulls.every.number')).toHaveTextContent('Example-Org/App#1');
    expect(within(first).getByTestId('pulls.every.state')).toHaveTextContent('Conflict');
    expect(within(first).getByTestId('pulls.every.state')).toHaveAttribute('data-state', 'conflict');
    expect(
      within(first)
        .getAllByTestId('pulls.every.blocker')
        .map((item) => item.textContent),
    ).toEqual(['Conflict with its base', 'Checks failed']);
    expect(within(first).getByTestId('pulls.every.task')).toHaveTextContent('Task 12');
    expect(within(first).getByTestId('pulls.every.task')).toHaveAttribute('href', `/o/${t.org}/t/${TASK}`);
    expect(within(first).getByTestId('pulls.every.person')).toBeInTheDocument();
    expect(within(first).getByTestId('pulls.every.next')).toHaveAttribute('data-next', 'person');
    expect(within(second).getByTestId('pulls.every.state')).toHaveTextContent('Ready, waits for the merge');
    expect(within(second).getByTestId('pulls.every.blockers.none')).toHaveTextContent('Nothing blocks it');
    expect(within(second).getByTestId('pulls.every.task')).toHaveTextContent('Task');
    expect(within(second).getByTestId('pulls.every.next')).toHaveTextContent('Merge: the hub or a person');
    expect(within(third).getByTestId('pulls.every.task.none')).toHaveTextContent('Task of another workgroup');
    expect(within(third).getByTestId('pulls.every.next')).toHaveTextContent('Nobody: the checks run');
    expect(within(fourth).getByTestId('pulls.every.task.none')).toHaveTextContent('No task');
    expect(within(fourth).getByTestId('pulls.every.next')).toHaveTextContent('someone (author)');
    expect(within(fourth).getByTestId('pulls.every.state')).toHaveTextContent('Draft');
    // the release pull requests apart, below, with their own total
    const release = within(section).getByTestId('pulls.every.release');
    await waitFor(() => expect(within(release).getAllByTestId('pulls.every.row')).toHaveLength(1));
    expect(within(release).getByTestId('pulls.every.release.total')).toHaveTextContent('1 open');
    expect(within(release).getByTestId('pulls.every.next')).toHaveTextContent(
      'Into staging an agent, into main a person',
    );
    expect(release).toHaveTextContent('Release into staging');
    // each way the hub takes for a release (`RELEASE_HEADS` of src/agent_hub/pulls/derive.py), also past staging
    expect(explained('pulls.every.release.info', release)).toBe(
      'A release pull request carries develop to staging, staging to main, or develop directly to main. ' +
        'An agent merges the one into staging, only a person one into main.',
    );
    expect(screen.queryByTestId('pulls.every.feature.info')).toBeNull();
    expect(feature.compareDocumentPosition(release) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    // the workgroup's linked list with its actions stays below, under its own title
    const linked = screen.getByTestId('pulls.all');
    expect(section.compareDocumentPosition(linked) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(within(linked).getByTestId('pulls.all.title')).toHaveTextContent('Linked to tasks of');
    expect(explained('pulls.all.info', linked)).toContain('Only the pull requests linked to a task of this workgroup');
  });

  it('shows the next step, who has it and its times, and says plainly that nothing works on a pull request', async () => {
    const t = await taskWorld();
    switches(t);
    const later = new Date(Date.now() + 3 * 3_600_000).toISOString();
    const earlier = new Date(Date.now() - 2 * 3_600_000).toISOString();
    const works = [
      work('running', 'review_1', { by: { kind: 'review', id: TASK }, since: earlier, until: later }),
      work('running', 'fix_review', { by: { kind: 'session', id: TASK }, until: earlier, overdue: true }),
      work('owner', 'merge', { by: { kind: 'owner', id: null } }),
      work('idle', 'fix_review', { since: earlier, until: later }),
      work('idle', 'unknown', { unknown: 'fork_head' }),
      work('hidden', null),
    ];
    serve(t, (query) =>
      query.get('kind') === 'release'
        ? { total: 0, uncounted: 0, pulls: [], more: false, next: null }
        : {
            total: works.length,
            uncounted: 0,
            pulls: works.map((found, index) => row(index + 1, { work: found })),
            more: false,
            next: null,
          },
    );
    mount(t, ROUTES, `/o/${t.org}/pulls?person=all`);
    const feature = await screen.findByTestId('pulls.every.feature');
    await waitFor(() => expect(within(feature).getAllByTestId('pulls.every.row')).toHaveLength(works.length));
    const [runs, late, owner, idle, unknown, hidden] = within(feature).getAllByTestId('pulls.every.work') as [
      HTMLElement,
      HTMLElement,
      HTMLElement,
      HTMLElement,
      HTMLElement,
      HTMLElement,
    ];
    expect(within(runs).getByTestId('pulls.every.work.kind')).toHaveTextContent('Running');
    expect(within(runs).getByTestId('pulls.every.work.kind')).toHaveAttribute('data-tone', 'busy');
    expect(within(runs).getByTestId('pulls.every.work.step')).toHaveTextContent('Review 1');
    expect(within(runs).getByTestId('pulls.every.work.by')).toHaveTextContent('Review in session 0190f000');
    expect(within(runs).getByTestId('pulls.every.work.since')).toHaveTextContent('Since');
    expect(within(runs).getByTestId('pulls.every.work.until')).toHaveTextContent('Ends at the latest');
    // past its time: said so and never in the tone of a step that goes on
    expect(within(late).getByTestId('pulls.every.work.kind')).toHaveAttribute('data-tone', 'bad');
    expect(within(late).getByTestId('pulls.every.work.until')).toHaveTextContent('Should have ended');
    expect(within(late).queryByTestId('pulls.every.work.since')).toBeNull();
    expect(within(owner).getByTestId('pulls.every.work.kind')).toHaveTextContent('The merge lies with the owner');
    expect(within(owner).getByTestId('pulls.every.work.by')).toHaveTextContent(/^The owner$/);
    expect(within(owner).queryByTestId('pulls.every.work.until')).toBeNull();
    expect(within(idle).getByTestId('pulls.every.work.kind')).toHaveTextContent('Nothing works on it');
    expect(within(idle).getByTestId('pulls.every.work.kind')).toHaveAttribute('data-tone', 'bad');
    expect(within(idle).queryByTestId('pulls.every.work.by')).toBeNull();
    expect(within(idle).getByTestId('pulls.every.work.until')).toHaveTextContent('The hub acts again at the latest');
    expect(within(unknown).getByTestId('pulls.every.work.step')).toHaveTextContent('does not know: fork_head');
    expect(within(hidden).getByTestId('pulls.every.work.kind')).toHaveTextContent('Work of another workgroup');
    expect(within(hidden).queryByTestId('pulls.every.work.step')).toBeNull();
  });

  it('has a text for every step and actor in every language', async () => {
    const [en, de] = await Promise.all([
      import('../../src/core/i18n/lazy/pulls.en.json'),
      import('../../src/core/i18n/lazy/pulls.de.json'),
    ]);
    const keys = [
      ...WORK_STEPS.map((step) => `every.work.step.${step}`),
      ...WORK_ACTORS.map((by) => `every.work.by.${by}`),
      ...WORK_KINDS.map((kind) => `every.work.kind.${kind}`),
    ];
    for (const texts of [en.default, de.default] as Record<string, string>[]) {
      expect(keys.filter((key) => !texts[key])).toEqual([]);
    }
    expect(Object.keys(WORK_TONE)).toEqual([...WORK_KINDS]);
  });

  it('sends the filters, the order and the chosen person to the hub and keeps them in the address', async () => {
    const t = await taskWorld();
    switches(t);
    const served = scene(t);
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls?person=all`);
    await screen.findByTestId('pulls.every');
    await waitFor(() => expect(reads(served).length).toBeGreaterThan(0));
    expect(reads(served)[0]!.toString()).toBe('');
    // the filter "Task" offers "No task" while no person is chosen
    await act(() =>
      router.navigate(`/o/${t.org}/pulls?person=all&ostate=red&oage=week&orepo=example-org%2Flib&otask=none`),
    );
    await waitFor(() =>
      expect(reads(served).at(-1)!.toString()).toBe('repo=example-org%2Flib&state=red&age=week&person=none'),
    );
    expect(reads(served, 'release').at(-1)!.toString()).toBe(
      'kind=release&repo=example-org%2Flib&state=red&age=week&person=none',
    );
    // the order
    fireEvent.change(screen.getByTestId('pulls.every.sort'), { target: { value: 'state' } });
    await waitFor(() => expect(new URLSearchParams(router.state.location.search).get(EVERY_KEYS.sort)).toBe('state'));
    await waitFor(() => expect(reads(served).at(-1)!.get('sort')).toBe('state'));
    fireEvent.change(screen.getByTestId('pulls.every.sort'), { target: { value: 'newest' } });
    await waitFor(() => expect(new URLSearchParams(router.state.location.search).get(EVERY_KEYS.sort)).toBeNull());
    // the person at the top wins over "No task"
    await act(() => router.navigate(`/o/${t.org}/pulls?person=${OTHER}&otask=none`));
    await waitFor(() => expect(reads(served).at(-1)!.get('person')).toBe(OTHER));
    // "Reset" clears the list's filters and order
    await act(() => router.navigate(`/o/${t.org}/pulls?person=all&ostate=red&osort=oldest`));
    fireEvent.click(within(screen.getByTestId('pulls.every')).getByTestId('pulls.every.filter.reset'));
    await waitFor(() => expect(router.state.location.search).toBe('?person=all'));
  });

  it('loads further pages on request, all of them with "Load all", and says when it shows a part', async () => {
    const t = await taskWorld();
    switches(t);
    const served = serve(t, (query) => {
      if (query.get('kind') === 'release') return { total: 0, uncounted: 0, pulls: [], more: false, next: null };
      const after = query.get('after');
      const page = after === null ? 1 : Number(after.slice(-4)) + 1;
      return { total: 100, uncounted: 0, pulls: [row(page)], more: true, next: id(page) };
    });
    mount(t, ROUTES, `/o/${t.org}/pulls?person=all`);
    const feature = await screen.findByTestId('pulls.every.feature');
    await waitFor(() => expect(within(feature).getAllByTestId('pulls.every.row')).toHaveLength(1));
    expect(within(feature).getByTestId('pulls.every.feature.total')).toHaveTextContent('100 open');
    // the empty release list says so
    expect(await screen.findByTestId('pulls.every.release.empty')).toHaveTextContent('No open release pull request');
    readOn('pulls.every.feature.rows', feature);
    await waitFor(() => expect(within(feature).getAllByTestId('pulls.every.row')).toHaveLength(2));
    expect(reads(served).at(-1)!.get('after')).toBe(id(1));
    fireEvent.click(within(feature).getByTestId('pulls.every.feature.all'));
    await waitFor(() => expect(within(feature).getByTestId('pulls.every.feature.capped')).toBeInTheDocument(), {
      timeout: 10_000,
    });
    expect(within(feature).getByTestId('pulls.every.feature.capped')).toHaveTextContent(`first ${MAX_PAGES}`);
    expect(within(feature).queryByTestId('pulls.every.feature.all')).toBeNull();
    // the hub has more: no control reads on, and the rows are not announced as the whole list
    expect(within(feature).queryByTestId('pulls.every.feature.rows.older')).toBeNull();
    expect(feature.querySelector('[aria-setsize]')).toHaveAttribute('aria-setsize', '-1');
  });

  it('keeps the rows when a further page fails, and reads it again with "Try again"', async () => {
    const t = await taskWorld();
    switches(t);
    let fail = true;
    serve(t, (query) => {
      if (query.get('kind') === 'release') return { total: 0, uncounted: 0, pulls: [], more: false, next: null };
      if (query.get('after') === null) return { total: 2, uncounted: 0, pulls: [row(1)], more: true, next: id(1) };
      if (fail) throw new Error('down');
      return { total: 2, uncounted: 0, pulls: [row(2)], more: false, next: null };
    });
    mount(t, ROUTES, `/o/${t.org}/pulls?person=all`);
    const feature = await screen.findByTestId('pulls.every.feature');
    await waitFor(() => expect(within(feature).getAllByTestId('pulls.every.row')).toHaveLength(1));
    readOn('pulls.every.feature.rows', feature);
    const retry = await within(feature).findByTestId('pulls.every.feature.rows.retry');
    expect(within(feature).getAllByTestId('pulls.every.row')).toHaveLength(1);
    expect(within(feature).getByTestId('pulls.every.feature.total')).toHaveTextContent('2 open');
    expect(within(feature).queryByTestId('pulls.every.feature.failed')).toBeNull();
    fail = false;
    fireEvent.click(retry);
    await waitFor(() => expect(within(feature).getAllByTestId('pulls.every.row')).toHaveLength(2));
    expect(within(feature).queryByTestId('pulls.every.feature.rows.retry')).toBeNull();
  });

  it('renders at most ONE_PAGE_MAX_ROWS rows of a list, below the window of a table (KOR-35)', async () => {
    const t = await taskWorld();
    switches(t);
    const loaded = 3 * ONE_PAGE_MAX_ROWS;
    serve(t, (query) =>
      query.get('kind') === 'release'
        ? { total: 0, uncounted: 0, pulls: [], more: false, next: null }
        : {
            total: loaded,
            uncounted: 0,
            pulls: Array.from({ length: loaded }, (_, index) => row(index + 1)),
            more: false,
            next: null,
          },
    );
    mount(t, ROUTES, `/o/${t.org}/pulls?person=all`);
    const feature = await screen.findByTestId('pulls.every.feature');
    const shown = () => within(feature).getAllByTestId('pulls.every.row');
    await waitFor(() => expect(shown().length).toBeGreaterThan(0));
    // a row of the list is heavy and the one page stacks it with the linked list: two pages of 25, not the 200 of a
    // table, however many rows the list loaded
    expect(ONE_PAGE_MAX_ROWS).toBe(50);
    let moves = 0;
    while (within(feature).queryByTestId('pulls.every.feature.rows.older') !== null && moves < 10) {
      readOn('pulls.every.feature.rows', feature);
      moves += 1;
      expect(shown().length).toBeLessThanOrEqual(ONE_PAGE_MAX_ROWS);
    }
    expect(moves).toBeGreaterThan(0);
    expect(shown()).toHaveLength(ONE_PAGE_MAX_ROWS);
    expect(within(feature).getByTestId('pulls.every.feature.rows')).toHaveAttribute(
      'data-shown',
      String(ONE_PAGE_MAX_ROWS),
    );
    // the window moved to the oldest rows: the reader still reaches every loaded row
    expect(shown().at(-1)).toHaveTextContent(`#${loaded}`);
  }, 30_000);

  it('shows a failed read with its reason and reads again', async () => {
    const t = await taskWorld();
    switches(t);
    let fail = true;
    serve(t, (query) => {
      if (fail) throw new Error('down');
      return query.get('kind') === 'release'
        ? { total: 0, uncounted: 0, pulls: [], more: false, next: null }
        : { total: 1, uncounted: 0, pulls: [row(1)], more: false, next: null };
    });
    mount(t, ROUTES, `/o/${t.org}/pulls?person=all`);
    const feature = await screen.findByTestId('pulls.every.feature');
    expect(await within(feature).findByTestId('pulls.every.feature.failed')).toBeInTheDocument();
    fail = false;
    fireEvent.click(within(feature).getByTestId('pulls.every.feature.reload'));
    await waitFor(() => expect(within(feature).getAllByTestId('pulls.every.row')).toHaveLength(1));
    expect(within(feature).getByTestId('pulls.every.feature.total')).toHaveTextContent('1 open');
  });
});

describe('the list with the age filter at the top (ADR-1516 section 11)', () => {
  function aged(t: TaskWorld) {
    act(() =>
      t.store.update('config', (config) => ({
        ...config,
        config: {
          ...config.config,
          features: { pulls_one_page: true, pulls_stale_by_person: true, pulls_age_filter: true },
        } as never,
      })),
    );
  }

  it('takes the age of the filter at the top for both lists and their totals, and shows no age of its own', async () => {
    const t = await taskWorld();
    aged(t);
    const served = scene(t);
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls?person=all&age=3d&oage=week`);
    const section = await screen.findByTestId('pulls.every');
    // the page's age goes to the hub, the list's own `oage` of an old link counts for nothing
    await waitFor(() => expect(reads(served).at(-1)!.toString()).toBe('age=3d'));
    await waitFor(() => expect(reads(served, 'release').at(-1)!.toString()).toBe('kind=release&age=3d'));
    expect(within(section).getByTestId('pulls.every.filter')).toHaveAttribute('data-active', '0');
    expect(section.querySelector('select[data-key="oage"]')).toBeNull();
    // the totals are the hub's for that age
    expect(await within(section).findByTestId('pulls.every.feature.total')).toHaveAttribute('data-total', '4');
    // a choice at the top reads the lists again with it, together with the chosen person
    fireEvent.click(within(screen.getByTestId('open-pulls.age.choice')).getByTestId('open-pulls.age.choice.7d'));
    await waitFor(() => expect(reads(served).at(-1)!.get('age')).toBe('7d'));
    await act(() => router.navigate(`/o/${t.org}/pulls?age=24h&person=${OTHER}`));
    await waitFor(() => expect(reads(served).at(-1)!.toString()).toBe(`age=24h&person=${OTHER}`));
    // "All" at the top sends no age
    fireEvent.click(within(screen.getByTestId('open-pulls.age.choice')).getByTestId('open-pulls.age.choice.'));
    await waitFor(() => expect(reads(served).at(-1)!.toString()).toBe(`person=${OTHER}`));
  });

  it('reads the former age=stale as 24h', async () => {
    const t = await taskWorld();
    aged(t);
    const served = scene(t);
    mount(t, ROUTES, `/o/${t.org}/pulls?person=all&age=stale`);
    await screen.findByTestId('pulls.every');
    await waitFor(() => expect(reads(served).at(-1)!.toString()).toBe('age=24h'));
  });
});

describe('the parts of the list', () => {
  it('takes the age of the filter at the top while it is there', () => {
    expect(queryOf({ oage: 'week' }, 'newest', null, 'feature', { age: '3d' }).age).toBe('3d');
    expect(queryOf({ oage: 'week' }, 'newest', null, 'feature', { age: null }).age).toBe('');
    expect(queryOf({ oage: 'week' }, 'newest', null, 'feature').age).toBe('week');
  });

  it('builds the hub query from the address and gives every state a tone', () => {
    expect(queryOf({}, 'newest', null, 'feature')).toEqual({
      kind: 'feature',
      repo: '',
      state: '',
      age: '',
      sort: 'newest',
      person: null,
    });
    expect(queryOf({ otask: 'none' }, 'state', null, 'release').person).toBe('none');
    expect(queryOf({ otask: 'none' }, 'state', OTHER, 'release').person).toBe(OTHER);
    expect(Object.keys(STATE_TONE)).toEqual([...STATES]);
  });
});
