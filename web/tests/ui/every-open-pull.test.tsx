// U-WEB-ui-every-open-pull (ADR-1516 sections 10, 12 and 14; contracts/changes/PULLS-EVERY-OPEN.md): the row and the
// filters of "every open pull request" on their list page `/o/:org/pulls/open` in jsdom against the core task world and a
// fake hub, with the switch `pulls_one_page` set by the test. Each row shows the hub's state, blockers, task and person,
// who acts next and the next step, each fact once and as stored; the filters, the order and the chosen person go to the
// hub and stand in the address. With the switch `pulls_age_filter` the list takes the age of the page's filter (ADR-1516
// section 11) and shows no age control of its own. The pages of the list are `every-open-screen.test.tsx`.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { queryOf, STATE_TONE, WORK_TONE } from '../../src/ui/screens/open-pulls/EveryOpenPull';
import { routes as entryRoutes } from '../../src/ui/screens/open-pulls/routes';
import { routes as workgroupRoutes } from '../../src/ui/screens/pulls/routes';
import {
  BLOCKERS,
  COUNTED_NEXT,
  KINDS,
  NEXT,
  REVIEW,
  STATES,
  WORK_ACTORS,
  WORK_KINDS,
  WORK_REPEATS,
  WORK_STEPS,
} from '../../src/core/repos/openAll';
import { FORM, FORM_WG } from '../../src/core/repos/openCounts';
import { taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';

const ROUTES = [...entryRoutes, ...workgroupRoutes] as never as { path: string; element: never }[];
const TASK = '0190f000-0000-7000-8000-0000000000a1';
const OTHER = '0190f000-0000-7000-8000-0000000000e1';

afterEach(() => cleanup());

function switches(t: TaskWorld, aged = false) {
  const features = { pulls_one_page: true, pulls_stale_by_person: true, pulls_age_filter: aged };
  act(() => t.store.update('config', (config) => ({ ...config, config: { ...config.config, features } as never })));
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

/** The fake hub: the setting, the repositories the hub counts and the list of every open pull request with `pulls`; the
 *  queries it was asked. */
function serve(t: TaskWorld, pulls: readonly unknown[]): URLSearchParams[] {
  const asked: URLSearchParams[] = [];
  t.client.on(`GET /v1/orgs/${t.org}/pull-overview`, () => ({
    repos: ['Example-Org/App', 'example-org/lib'],
    set_at: null,
  }));
  t.client.on(`GET /v1/orgs/${t.org}/pulls/open-counts`, () => ({
    repos: [
      { repo: 'Example-Org/App', open: 1 },
      { repo: 'example-org/lib', open: 1 },
    ],
    repos_total: 2,
    total: 2,
    uncounted: 0,
  }));
  t.client.on(`GET /v1/orgs/${t.org}/pulls/open-all`, (_body: unknown, target: string) => {
    const query = new URL(target, 'https://hub.example').searchParams;
    // every read asks for the present form of the answer; the tests name the rest of the query
    expect(query.get('form')).toBe(query.has('person') ? FORM : FORM_WG);
    query.delete('form');
    asked.push(query);
    return { total: pulls.length, uncounted: 0, pulls, more: false, next: null };
  });
  return asked;
}

const last = (asked: readonly URLSearchParams[]) => Object.fromEntries(asked.at(-1)!);
const rowsOf = async (count: number): Promise<HTMLElement[]> => {
  await waitFor(() => expect(screen.getAllByTestId('pulls.every.row')).toHaveLength(count));
  return screen.getAllByTestId('pulls.every.row');
};

describe('the row of an open pull request', () => {
  it('shows the state, what else blocks it, its task and person and who acts next, each fact once', async () => {
    const t = await taskWorld();
    switches(t);
    serve(t, [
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
      row(9, {
        repo: 'example-org/lib',
        release: true,
        base: 'staging',
        state: 'ready',
        blockers: ['release'],
        next: 'release',
      }),
    ]);
    mount(t, ROUTES, `/o/${t.org}/pulls/open`);
    const [first, second, third, fourth, release] = (await rowsOf(5)) as [
      HTMLElement,
      HTMLElement,
      HTMLElement,
      HTMLElement,
      HTMLElement,
    ];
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
    // a release pull request says where it goes, and who merges it there
    expect(release).toHaveTextContent('Release into staging');
    expect(within(release).getByTestId('pulls.every.next')).toHaveTextContent(
      'Into staging an agent, into main a person',
    );
    expect(first).not.toHaveTextContent('Release into');
  });

  it.each([
    ['en', 'Not ready to merge – Unchanged commit: New commit, not judged yet'],
    ['de', 'Nicht bereit zum Mergen – Unveränderter Commit: Neuer Commit, noch nicht beurteilt'],
  ] as const)('names the condition of the merge that holds a waiting one, in %s', async (locale, line) => {
    const t = await taskWorld();
    switches(t);
    const hold = { kind: 'same_commit', found: { code: 'new_commit', values: {} } };
    serve(t, [
      row(1, { state: 'waiting', blockers: [], next: 'hub', merge_hold: hold }),
      row(2, { state: 'ready', blockers: [], next: 'merge', merge_hold: null }),
    ]);
    mount(t, ROUTES, `/o/${t.org}/pulls/open`, locale);
    const [held, ready] = (await rowsOf(2)) as [HTMLElement, HTMLElement];
    expect(within(held).getByTestId('pulls.every.state')).toHaveAttribute('data-state', 'waiting');
    expect(within(held).getByTestId('pulls.every.hold')).toHaveTextContent(line);
    expect(within(ready).queryByTestId('pulls.every.hold')).toBeNull();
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
      work('idle', 'unknown', { unknown: 'word_without_text' }),
      work('hidden', null),
      null,
    ];
    serve(
      t,
      works.map((found, index) => row(index + 1, { work: found })),
    );
    mount(t, ROUTES, `/o/${t.org}/pulls/open`);
    const rows = await rowsOf(works.length);
    const [runs, late, owner, idle, unknown, hidden] = screen.getAllByTestId('pulls.every.work') as [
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
    await waitFor(() => expect(writeText.mock.calls).toEqual([['word_without_text'], [TASK]]));
    expect(await within(unknown).findByText('Code copied')).toBeInTheDocument();
    for (const one of rows) {
      expect(one).not.toHaveTextContent('word_without_text');
      expect(one).not.toHaveTextContent(TASK);
    }
    for (const none of [owner, idle, hidden]) {
      expect(within(none).queryByRole('button', { name: /^Copy/ })).toBeNull();
    }
    expect(within(hidden).getByTestId('pulls.every.work.kind')).toHaveTextContent('Work of another workgroup');
    expect(within(hidden).queryByTestId('pulls.every.work.step')).toBeNull();
    expect(within(rows.at(-1)!).getByTestId('pulls.every.work.none')).toHaveTextContent(
      'has not worked out the next step',
    );
  });

  it('shows the place of a pull request that waits for its turn, and none beside another step', async () => {
    const t = await taskWorld();
    switches(t);
    const by = { kind: 'hub', id: null };
    serve(t, [
      row(1, { work: work('waiting', 'unknown', { unknown: 'heavy_queue', by, place: 2 }) }),
      row(2, { work: work('waiting', 'unknown', { unknown: 'base_red', by }) }),
    ]);
    mount(t, ROUTES, `/o/${t.org}/pulls/open`);
    const [queued, red] = (await rowsOf(2)) as [HTMLElement, HTMLElement];
    expect(within(queued).getByTestId('pulls.every.work.step')).toHaveAttribute('data-step', 'heavy_queue');
    expect(within(queued).getByTestId('pulls.every.work.place')).toHaveTextContent('Place 2 in the queue');
    expect(within(red).getByTestId('pulls.every.work.step')).toHaveAttribute('data-step', 'base_red');
    expect(within(red).queryByTestId('pulls.every.work.place')).toBeNull();
  });

  // red before: a pull request that never converges looked like every other one (ADR-4718)
  it('names what repeats without an end with its count, and nothing where nothing does', async () => {
    const t = await taskWorld();
    switches(t);
    serve(t, [
      row(1, { work: work('waiting', 'rounds_pause', { repeats: { reason: 'many_rounds', count: 12 } }) }),
      row(2, { work: work('idle', 'fix_review', { repeats: { reason: 'job_again', count: 3 } }) }),
      row(3),
    ]);
    mount(t, ROUTES, `/o/${t.org}/pulls/open`);
    const [rounds, again, none] = (await rowsOf(3)) as [HTMLElement, HTMLElement, HTMLElement];
    expect(within(rounds).getByTestId('pulls.every.work.repeats')).toHaveTextContent('12 rounds so far');
    expect(within(rounds).getByTestId('pulls.every.work.step')).toHaveTextContent('A pause before the next Review 1');
    expect(within(again).getByTestId('pulls.every.work.repeats')).toHaveTextContent('Same job came again 3 times');
    expect(within(none).queryByTestId('pulls.every.work.repeats')).toBeNull();
  });

  it('has a text for every state, blocker, step and actor in every language', async () => {
    const [en, de] = await Promise.all([
      import('../../src/core/i18n/lazy/pulls.en.json'),
      import('../../src/core/i18n/lazy/pulls.de.json'),
    ]);
    const keys = [
      ...[...STATES, REVIEW].map((state) => `every.state.${state}`),
      ...WORK_STEPS.map((step) => `every.work.step.${step}`),
      ...WORK_REPEATS.map((reason) => `every.work.repeats.${reason}`),
      ...WORK_ACTORS.map((by) => `every.work.by.${by}`),
      ...WORK_KINDS.map((kind) => `every.work.kind.${kind}`),
      ...BLOCKERS.map((blocker) => `every.blocker.${blocker}`),
      ...NEXT.map((next) => `every.next.${next}`),
      ...COUNTED_NEXT.map((next) => `every.filter.next.${next}`),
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
});

describe('the filters of the list', () => {
  it('go to the hub with the order and the chosen person, and stand in the address', async () => {
    const t = await taskWorld();
    switches(t);
    const asked = serve(t, [row(1)]);
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls/open`);
    await rowsOf(1);
    expect(last(asked)).toEqual({ kind: 'all' });
    // the filter "Task" offers "No task" while no person is chosen
    await act(() =>
      router.navigate(`/o/${t.org}/pulls/open?ostate=red&oage=week&orepo=example-org%2Flib&otask=none&onext=hub`),
    );
    await waitFor(() =>
      expect(last(asked)).toEqual({
        kind: 'all',
        repo: 'example-org/lib',
        state: 'red',
        next: 'hub',
        age: 'week',
        person: 'none',
      }),
    );
    const chosen = () => screen.getAllByTestId('calm.filter.chip').map((chip) => chip.dataset.key);
    expect(chosen()).toEqual(['ostate', 'onext', 'orepo', 'oage', 'otask']);
    // the order
    fireEvent.change(screen.getByTestId('pulls.open.sort'), { target: { value: 'state' } });
    await waitFor(() => expect(last(asked).sort).toBe('state'));
    expect(new URLSearchParams(router.state.location.search).get('sort')).toBe('state');
    // a chosen person wins over "No task", which the bar offers no longer
    await act(() => router.navigate(`/o/${t.org}/pulls/open?person=${OTHER}&otask=none`));
    await waitFor(() => expect(last(asked).person).toBe(OTHER));
    expect(document.querySelector('select[data-key="otask"]')).toBeNull();
  });

  it('offer each of 150 counted repositories, also one outside the setting, in a searched field', async () => {
    const t = await taskWorld();
    switches(t);
    const asked = serve(t, [row(5, { repo: 'other-org/r149', state: 'conflict', blockers: ['conflict'] })]);
    const repos = Array.from({ length: 150 }, (_, index) => ({ repo: `other-org/r${index}`, open: 1 }));
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-counts`, () => ({
      repos,
      repos_total: 150,
      total: 150,
      uncounted: 0,
    }));
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls/open`);
    await rowsOf(1);
    // the bar shows its first filters, the others stand behind "More filters"
    fireEvent.click(screen.getByTestId('calm.filter.more'));
    // so many choices are a searched field, which draws a part of them only
    const field = await waitFor(() => {
      const found = document.querySelector<HTMLInputElement>('input[data-key="orepo"]');
      expect(found).not.toBeNull();
      return found!;
    });
    fireEvent.change(field, { target: { value: 'r149' } });
    const options = screen.getAllByRole('option', { name: 'other-org/r149' });
    expect(options).toHaveLength(1);
    fireEvent.click(options[0]!);
    await waitFor(() => expect(new URLSearchParams(router.state.location.search).get('orepo')).toBe('other-org/r149'));
    await waitFor(() => expect(last(asked).repo).toBe('other-org/r149'));
    const [line] = (await rowsOf(1)) as [HTMLElement];
    expect(within(line).getByTestId('pulls.every.number')).toHaveTextContent('other-org/r149#5');
    expect(within(line).getByTestId('pulls.every.task.none')).toHaveTextContent('No task');
  });

  it('keep both states of a review in one as a choice only while the address names it', async () => {
    const t = await taskWorld();
    switches(t);
    const asked = serve(t, [row(1, { state: 'review_defects' }), row(2, { state: 'review_missing' })]);
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls/open?ostate=review`);
    await rowsOf(2);
    expect(last(asked)).toEqual({ kind: 'all', state: 'review' });
    expect(screen.getByTestId('calm.filter.chip')).toHaveTextContent('Review missing or with defects');
    // the bar shows its first filters, the others stand behind "More filters"
    fireEvent.click(screen.getByTestId('calm.filter.more'));
    const state = document.querySelector('select[data-key="ostate"]')!;
    const actors = [...document.querySelectorAll<HTMLOptionElement>('select[data-key="onext"] option')];
    expect(actors.map((option) => option.value)).toEqual(['', ...COUNTED_NEXT]);
    expect(state).toHaveValue('review');
    await act(() => router.navigate(`/o/${t.org}/pulls/open?ostate=red`));
    await waitFor(() => expect(state).toHaveValue('red'));
    expect([...state.querySelectorAll('option')].map((option) => option.value)).toEqual(['', ...STATES]);
  });

  it('are those of the page with its age filter, the list then has no age of its own', async () => {
    const t = await taskWorld();
    switches(t, true);
    const asked = serve(t, [row(1)]);
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls/open?age=3d&oage=week`);
    await rowsOf(1);
    // the page's age goes to the hub, the list's own `oage` of an old link counts for nothing
    expect(last(asked)).toEqual({ kind: 'all', age: '3d' });
    expect(document.querySelector('select[data-key="oage"]')).toBeNull();
    fireEvent.click(within(screen.getByTestId('open-pulls.age.choice')).getByTestId('open-pulls.age.choice.7d'));
    await waitFor(() => expect(last(asked)).toEqual({ kind: 'all', age: '7d' }));
    await act(() => router.navigate(`/o/${t.org}/pulls/open?age=stale&person=${OTHER}`));
    // the former `stale` reads as 24h
    await waitFor(() => expect(last(asked)).toEqual({ kind: 'all', age: '24h', person: OTHER }));
    // "All" sends no age
    fireEvent.click(within(screen.getByTestId('open-pulls.age.choice')).getByTestId('open-pulls.age.choice.'));
    await waitFor(() => expect(last(asked)).toEqual({ kind: 'all', person: OTHER }));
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
      next: '',
      age: '',
      sort: 'newest',
      person: null,
    });
    expect(queryOf({ onext: 'hub' }, 'newest', OTHER, 'all')).toMatchObject({ next: 'hub', person: OTHER });
    // a value of an older link the hub knows no more is never asked for: the hub refuses it
    expect(queryOf({ ostate: 'merged', onext: 'nobody' }, 'newest', null, 'all')).toMatchObject({
      state: '',
      next: '',
    });
    // nor is the actor of a release, which no counted pull request has: the list would be empty (ADR-1516 section 18)
    expect(queryOf({ onext: 'release' }, 'newest', null, 'all').next).toBe('');
    expect(COUNTED_NEXT).toEqual(['session', 'person', 'author', 'merge', 'ci', 'hub']);
    expect(queryOf({ ostate: 'red' }, 'newest', null, 'all').state).toBe('red');
    // both states of a review in one, which the hub filters by and stores a figure for
    expect(queryOf({ ostate: 'review' }, 'newest', null, 'all').state).toBe('review');
    expect(queryOf({ otask: 'none' }, 'state', null, 'release').person).toBe('none');
    expect(queryOf({ otask: 'none' }, 'state', OTHER, 'release').person).toBe(OTHER);
    expect(Object.keys(STATE_TONE).sort()).toEqual([...STATES, REVIEW].sort());
  });
});
