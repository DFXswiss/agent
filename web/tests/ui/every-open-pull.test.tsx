// U-WEB-ui-every-open-pull (ADR-1516 section 10, the owner's order of 2026-12-22; contracts/changes/PULLS-EVERY-OPEN.md):
// "Every open pull request" on the one page "Pull Requests" in jsdom against the core task world and a fake hub, with the
// switch `pulls_one_page` set by the test. The feature and the release pull requests stand in two lists with the hub's
// totals; each row shows the hub's state, blockers, task and person and who acts next; the filters, the order and the
// chosen person go to the hub and stand in the address; each list asks for its first ten rows, reads no further page and
// leads with the hub's total to its list page (`every-open-screen.test.tsx`), which takes the filters along; the
// workgroup's linked list keeps its actions below. With the switch `pulls_age_filter` the lists take the age of
// the filter at the top (ADR-1516 section 11) and show no age control of their own.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { EVERY_KEYS, queryOf, STATE_TONE, WORK_TONE } from '../../src/ui/screens/open-pulls/EveryOpenPull';
import { routes as entryRoutes } from '../../src/ui/screens/open-pulls/routes';
import { routes as workgroupRoutes } from '../../src/ui/screens/pulls/routes';
import {
  BLOCKERS,
  KINDS,
  NEXT,
  REVIEW,
  STATES,
  WORK_ACTORS,
  WORK_KINDS,
  WORK_STEPS,
} from '../../src/core/repos/openAll';
import { FORM } from '../../src/core/repos/openCounts';
import { taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';
import { explained } from './explained';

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
    state: 'review_missing',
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
  t.client.on(`GET /v1/orgs/${t.org}/pull-overview`, () => ({
    repos: ['Example-Org/App', 'example-org/lib'],
    set_at: null,
  }));
  t.client.on(`GET /v1/orgs/${t.org}/pulls/open-counts`, () => ({
    repos: [
      { repo: 'Example-Org/App', open: 4 },
      { repo: 'example-org/lib', open: 1 },
    ],
    repos_total: 2,
    total: 5,
    uncounted: 0,
  }));
  t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, (_body: unknown, target: string) =>
    target.includes('state=obligation')
      ? { items: [], next_cursor: null, total: 0 }
      : {
          items: [],
          next_cursor: null,
          total: 0,
          counts: { open: 0, conflict: 0, untold: 0, waiting: 0, stale: 0 },
          stale_people: [],
          open_people: [],
          open_people_total: 0,
        },
  );
  t.client.on(`GET /v1/orgs/${t.org}/pulls/open-all`, (_body: unknown, target: string) => {
    const query = new URL(target, 'https://hub.example').searchParams;
    // every read asks for the present form of the answer; the tests name the rest of the query
    expect(query.get('form')).toBe(FORM);
    query.delete('form');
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
    // the state says the conflict already: the row names only what else blocks it
    const blockers = (of: HTMLElement) =>
      within(of)
        .queryAllByTestId('pulls.every.blocker')
        .map((item) => item.textContent);
    expect(blockers(first)).toEqual(['Checks failed']);
    expect(within(first).getByTestId('pulls.every.task')).toHaveTextContent('Task 12');
    expect(within(first).getByTestId('pulls.every.task')).toHaveAttribute('href', `/o/${t.org}/t/${TASK}`);
    expect(within(first).getByTestId('pulls.every.person')).toBeInTheDocument();
    // any person may go on: never the responsible one by name
    expect(within(first).getByTestId('pulls.every.next')).toHaveAttribute('data-next', 'person');
    expect(within(first).getByTestId('pulls.every.next')).toHaveTextContent(/^A person$/);
    expect(within(second).getByTestId('pulls.every.state')).toHaveTextContent('Ready, waits for the merge');
    expect(within(second).queryByTestId('pulls.every.blockers')).toBeNull();
    expect(within(second).getByTestId('pulls.every.task')).toHaveTextContent('Task');
    expect(within(second).getByTestId('pulls.every.next')).toHaveTextContent('Merge: the hub or a person');
    expect(within(third).getByTestId('pulls.every.task.none')).toHaveTextContent('Task of another workgroup');
    expect(within(third).getByTestId('pulls.every.next')).toHaveTextContent(/^GitHub$/);
    expect(within(fourth).getByTestId('pulls.every.task.none')).toHaveTextContent('No task');
    expect(within(fourth).getByTestId('pulls.every.next')).toHaveTextContent('someone (author)');
    expect(within(fourth).getByTestId('pulls.every.state')).toHaveTextContent('Draft');
    expect(blockers(fourth)).toEqual(['Merge state not computed yet', 'No checks yet']);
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
      null,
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
    expect(within(runs).getByTestId('pulls.every.work.by')).toHaveTextContent(/^A review$/);
    expect(within(runs).getByTestId('pulls.every.work.since')).toHaveTextContent('Since');
    expect(within(runs).getByTestId('pulls.every.work.until')).toHaveTextContent('Ends at the latest');
    // past its time: said so and never in the tone of a step that goes on
    expect(within(late).getByTestId('pulls.every.work.kind')).toHaveAttribute('data-tone', 'bad');
    expect(within(late).getByTestId('pulls.every.work.until')).toHaveTextContent('Should have ended');
    expect(within(late).queryByTestId('pulls.every.work.since')).toBeNull();
    expect(within(owner).getByTestId('pulls.every.work.kind')).toHaveTextContent('The merge lies with the owner');
    // the kind says who has it: not said a second time
    expect(within(owner).queryByTestId('pulls.every.work.by')).toBeNull();
    expect(within(owner).queryByTestId('pulls.every.work.until')).toBeNull();
    expect(within(idle).getByTestId('pulls.every.work.kind')).toHaveTextContent('Nothing is running');
    expect(within(idle).getByTestId('pulls.every.work.kind')).toHaveAttribute('data-tone', 'bad');
    expect(within(idle).queryByTestId('pulls.every.work.by')).toBeNull();
    expect(within(idle).getByTestId('pulls.every.work.until')).toHaveTextContent('The hub acts again at the latest');
    // a word this page has no text for stands behind a copy control only, as the ID of who has the step does
    expect(within(unknown).getByTestId('pulls.every.work.step')).toHaveTextContent(/^A step this page does not know$/);
    const writeText = vi.fn(() => Promise.resolve());
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
    fireEvent.click(within(unknown).getByRole('button', { name: 'Copy the code of the step' }));
    fireEvent.click(within(runs).getByRole('button', { name: 'Copy the ID of A review' }));
    await waitFor(() => expect(writeText.mock.calls).toEqual([['fork_head'], [TASK]]));
    expect(await within(unknown).findByText('Code copied')).toBeInTheDocument();
    expect(feature).not.toHaveTextContent('fork_head');
    expect(feature).not.toHaveTextContent(TASK);
    for (const none of [owner, idle, hidden]) {
      expect(within(none).queryByRole('button', { name: /^Copy/ })).toBeNull();
    }
    expect(within(hidden).getByTestId('pulls.every.work.kind')).toHaveTextContent('Work of another workgroup');
    expect(within(hidden).queryByTestId('pulls.every.work.step')).toBeNull();
    const unanswered = within(feature).getAllByTestId('pulls.every.row')[works.length - 1]!;
    expect(within(unanswered).getByTestId('pulls.every.work.none')).toHaveTextContent(
      'has not worked out the next step',
    );
  });

  it('has a text for every state, blocker, step and actor in every language', async () => {
    const [en, de] = await Promise.all([
      import('../../src/core/i18n/lazy/pulls.en.json'),
      import('../../src/core/i18n/lazy/pulls.de.json'),
    ]);
    const keys = [
      ...[...STATES, REVIEW].map((state) => `every.state.${state}`),
      ...WORK_STEPS.map((step) => `every.work.step.${step}`),
      ...WORK_ACTORS.map((by) => `every.work.by.${by}`),
      ...WORK_KINDS.map((kind) => `every.work.kind.${kind}`),
      ...BLOCKERS.map((blocker) => `every.blocker.${blocker}`),
      ...NEXT.flatMap((next) => [`every.next.${next}`, `every.filter.next.${next}`]),
      ...KINDS.map((kind) => `every.${kind}.title`),
    ];
    for (const texts of [en.default, de.default] as Record<string, string>[]) {
      expect(keys.filter((key) => !texts[key])).toEqual([]);
    }
    // one German word for one thing (ADR-796, C10): a session is a "Session"
    const german = de.default as Record<string, string>;
    expect(keys.filter((key) => german[key]?.includes('Sitzung'))).toEqual([]);
    expect(Object.keys(WORK_TONE)).toEqual([...WORK_KINDS]);
  });

  it('sends the filters, the order and the chosen person to the hub and keeps them in the address', async () => {
    const t = await taskWorld();
    switches(t);
    const served = scene(t);
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls?person=all`);
    await screen.findByTestId('pulls.every');
    await waitFor(() => expect(reads(served).length).toBeGreaterThan(0));
    expect(reads(served)[0]!.toString()).toBe('limit=10');
    // the filter "Task" offers "No task" while no person is chosen
    await act(() =>
      router.navigate(`/o/${t.org}/pulls?person=all&ostate=red&oage=week&orepo=example-org%2Flib&otask=none`),
    );
    await waitFor(() =>
      expect(reads(served).at(-1)!.toString()).toBe('repo=example-org%2Flib&state=red&age=week&person=none&limit=10'),
    );
    expect(reads(served, 'release').at(-1)!.toString()).toBe(
      'kind=release&repo=example-org%2Flib&state=red&age=week&person=none&limit=10',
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

  it('shows the first ten of each list, reads no further page and leads to the list page with the filters', async () => {
    const t = await taskWorld();
    switches(t);
    const ten = (first: number) => Array.from({ length: 10 }, (_, index) => row(first + index));
    const served = serve(t, (query) =>
      query.get('kind') === 'release'
        ? { total: 10, uncounted: 0, pulls: ten(200), more: false, next: null }
        : { total: 137, uncounted: 0, pulls: ten(1), more: true, next: id(10) },
    );
    mount(t, ROUTES, `/o/${t.org}/pulls?person=${OTHER}&ostate=red&osort=oldest`);
    const feature = await screen.findByTestId('pulls.every.feature');
    await waitFor(() => expect(within(feature).getAllByTestId('pulls.every.row')).toHaveLength(10));
    expect(within(feature).getByTestId('pulls.every.feature.total')).toHaveTextContent('137 open');
    const all = within(feature).getByTestId('pulls.every.feature.overview.show-all');
    expect(all).toHaveTextContent('137');
    const address = new URL(all.getAttribute('href')!, 'https://hub.example');
    expect(address.pathname).toBe(`/o/${t.org}/pulls/open`);
    expect(Object.fromEntries(address.searchParams)).toEqual({
      person: OTHER,
      ostate: 'red',
      kind: 'feature',
      sort: 'oldest',
    });
    // a list of exactly ten is whole: no link
    const release = screen.getByTestId('pulls.every.release');
    await waitFor(() => expect(within(release).getAllByTestId('pulls.every.row')).toHaveLength(10));
    expect(within(release).queryByTestId('pulls.every.release.overview.show-all')).toBeNull();
    // every read asks for ten rows and none for a further page
    expect(served.targets.map((query) => query.get('limit'))).toEqual(served.targets.map(() => '10'));
    expect(served.targets.filter((query) => query.has('after'))).toEqual([]);
  });

  it('finds each of 150 repositories, also one outside the setting, and shows its pull request without a task', async () => {
    const t = await taskWorld();
    switches(t);
    const served = serve(t, (query) =>
      query.get('repo') === 'other-org/r149' && query.get('kind') !== 'release'
        ? {
            total: 1,
            uncounted: 0,
            pulls: [row(5, { repo: 'other-org/r149', state: 'conflict', blockers: ['conflict'] })],
            more: false,
            next: null,
          }
        : { total: 0, uncounted: 0, pulls: [], more: false, next: null },
    );
    const repos = Array.from({ length: 150 }, (_, index) => ({ repo: `other-org/r${index}`, open: 1 }));
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-counts`, (_body: unknown, target: string) => ({
      repos: target.includes('limit=10') ? repos.slice(0, 10) : repos,
      repos_total: 150,
      total: 150,
      uncounted: 0,
      unreadable_total: 1,
      unreadable: [{ name: 'other-org/closed', reason: 'forbidden' }],
    }));
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls?person=all`);
    const section = await screen.findByTestId('pulls.every');
    // the overview of the page names what the hub cannot read and leads to it
    expect(await screen.findByTestId('open-pulls.unreadable')).toHaveAttribute('data-total', '1');
    expect(screen.getByTestId('open-pulls.unreadable.link')).toHaveAttribute(
      'href',
      `/o/${t.org}/pulls/repos?person=all`,
    );
    // so many choices are a searched field, which draws a part of them only
    const field = await waitFor(() => {
      const found = section.querySelector<HTMLInputElement>('input[data-key="orepo"]');
      expect(found).not.toBeNull();
      return found!;
    });
    fireEvent.change(field, { target: { value: 'r149' } });
    const options = within(section).getAllByRole('option', { name: 'other-org/r149' });
    expect(options).toHaveLength(1);
    fireEvent.click(options[0]!);
    await waitFor(() => expect(new URLSearchParams(router.state.location.search).get('orepo')).toBe('other-org/r149'));
    await waitFor(() => expect(reads(served).at(-1)!.get('repo')).toBe('other-org/r149'));
    const line = await within(section).findByTestId('pulls.every.row');
    expect(within(line).getByTestId('pulls.every.number')).toHaveTextContent('other-org/r149#5');
    expect(within(line).getByTestId('pulls.every.task.none')).toHaveTextContent('No task');
    expect(within(section).getByTestId('pulls.every.feature.total')).toHaveTextContent('1 open');
    // a row says what happens and starts nothing: its only buttons show the exact times
    const buttons = within(line).getAllByRole('button');
    expect(buttons.map((button) => button.dataset.testid)).toEqual([
      'pulls.every.opened.at.toggle',
      'pulls.every.changed.at.toggle',
    ]);
  });

  it('shows no number and still leads to the whole list where the hub keeps no figure for the filters', async () => {
    const t = await taskWorld();
    switches(t);
    serve(t, () => ({
      total: null,
      uncounted: 0,
      pulls: Array.from({ length: 10 }, (_, index) =>
        row(index + 1, { state: 'review_defects', next: index === 0 ? 'session' : 'hub' }),
      ),
      more: true,
      next: id(10),
    }));
    mount(t, ROUTES, `/o/${t.org}/pulls?person=all&ostate=review_defects&otask=none`);
    const feature = await screen.findByTestId('pulls.every.feature');
    await waitFor(() => expect(within(feature).getAllByTestId('pulls.every.row')).toHaveLength(10));
    expect(within(feature).queryByTestId('pulls.every.feature.total')).toBeNull();
    expect(within(feature).getByTestId('pulls.every.feature.overview.show-all')).not.toHaveTextContent(/\d/);
    const [first, second] = within(feature).getAllByTestId('pulls.every.row') as [HTMLElement, HTMLElement];
    expect(within(first).getByTestId('pulls.every.state')).toHaveTextContent('Review found defects');
    expect(within(first).getByTestId('pulls.every.next')).toHaveTextContent('A session of its task');
    expect(within(second).getByTestId('pulls.every.next')).toHaveTextContent('The hub');
  });

  it('reads a kept address with the former state "review" as both states of a review', async () => {
    const t = await taskWorld();
    switches(t);
    const served = serve(t, () => ({
      total: 7,
      uncounted: 0,
      pulls: [row(1, { state: 'review_defects' }), row(2, { state: 'review_missing' })],
      more: false,
      next: null,
    }));
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls?person=all&ostate=review`);
    const feature = await screen.findByTestId('pulls.every.feature');
    await waitFor(() => expect(within(feature).getAllByTestId('pulls.every.row')).toHaveLength(2));
    // the hub's one stored figure of the union, not a sum of its rows
    expect(within(feature).getByTestId('pulls.every.feature.total')).toHaveTextContent('7 open');
    expect(reads(served).at(-1)!.get('state')).toBe('review');
    const section = screen.getByTestId('pulls.every');
    const chip = within(section).getByTestId('pulls.every.filter.chip');
    expect(chip).toHaveTextContent('Review missing or with defects');
    const state = section.querySelector('select[data-key="ostate"]')!;
    expect(state).toHaveValue('review');
    // it is a choice only while the address names it
    await act(() => router.navigate(`/o/${t.org}/pulls?person=all&ostate=red`));
    await waitFor(() => expect(state).toHaveValue('red'));
    expect([...state.querySelectorAll('option')].map((option) => option.value)).toEqual(['', ...STATES]);
  });

  it('says so when a list is empty', async () => {
    const t = await taskWorld();
    switches(t);
    serve(t, () => ({ total: 0, uncounted: 0, pulls: [], more: false, next: null }));
    mount(t, ROUTES, `/o/${t.org}/pulls?person=all`);
    expect(await screen.findByTestId('pulls.every.release.empty')).toHaveTextContent('No open release pull request');
    expect(await screen.findByTestId('pulls.every.feature.empty')).toBeInTheDocument();
  });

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
    await waitFor(() => expect(reads(served).at(-1)!.toString()).toBe('age=3d&limit=10'));
    await waitFor(() => expect(reads(served, 'release').at(-1)!.toString()).toBe('kind=release&age=3d&limit=10'));
    expect(within(section).getByTestId('pulls.every.filter')).toHaveAttribute('data-active', '0');
    expect(section.querySelector('select[data-key="oage"]')).toBeNull();
    // the totals are the hub's for that age
    expect(await within(section).findByTestId('pulls.every.feature.total')).toHaveAttribute('data-total', '4');
    // a choice at the top reads the lists again with it, together with the chosen person
    fireEvent.click(within(screen.getByTestId('open-pulls.age.choice')).getByTestId('open-pulls.age.choice.7d'));
    await waitFor(() => expect(reads(served).at(-1)!.get('age')).toBe('7d'));
    await act(() => router.navigate(`/o/${t.org}/pulls?age=24h&person=${OTHER}`));
    await waitFor(() => expect(reads(served).at(-1)!.toString()).toBe(`age=24h&person=${OTHER}&limit=10`));
    // "All" at the top sends no age
    fireEvent.click(within(screen.getByTestId('open-pulls.age.choice')).getByTestId('open-pulls.age.choice.'));
    await waitFor(() => expect(reads(served).at(-1)!.toString()).toBe(`person=${OTHER}&limit=10`));
  });

  it('reads the former age=stale as 24h', async () => {
    const t = await taskWorld();
    aged(t);
    const served = scene(t);
    mount(t, ROUTES, `/o/${t.org}/pulls?person=all&age=stale`);
    await screen.findByTestId('pulls.every');
    await waitFor(() => expect(reads(served).at(-1)!.toString()).toBe('age=24h&limit=10'));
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
      wg: null,
      repo: '',
      state: '',
      next: '',
      age: '',
      sort: 'newest',
      person: null,
    });
    // the workgroup of the address goes along; `openAllQuery` names it only with a person
    expect(queryOf({ onext: 'hub' }, 'newest', OTHER, 'all', undefined, 'a-wg')).toMatchObject({
      next: 'hub',
      wg: 'a-wg',
      person: OTHER,
    });
    // a value of an older link the hub knows no more is never asked for: the hub refuses it
    expect(queryOf({ ostate: 'merged', onext: 'nobody' }, 'newest', null, 'all')).toMatchObject({
      state: '',
      next: '',
    });
    expect(queryOf({ ostate: 'red' }, 'newest', null, 'all').state).toBe('red');
    // both states of a review in one, which the hub filters by and stores a figure for
    expect(queryOf({ ostate: 'review' }, 'newest', null, 'all').state).toBe('review');
    expect(queryOf({ otask: 'none' }, 'state', null, 'release').person).toBe('none');
    expect(queryOf({ otask: 'none' }, 'state', OTHER, 'release').person).toBe(OTHER);
    expect(Object.keys(STATE_TONE).sort()).toEqual([...STATES, REVIEW].sort());
  });
});
