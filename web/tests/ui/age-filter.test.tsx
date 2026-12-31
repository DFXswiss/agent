// U-WEB-ui-age-filter (ADR-1516 sections 11 and 14, the owner's order of 2026-12-22; contracts/changes/
// PULLS-AGE-FILTER.md): the age filter of the pull request pages in jsdom against the core task world and a fake hub, with
// switches the tests set themselves (never the shipped value). On, "All", "> 24h", "> 3d" and "> 7d" stand beside the
// person filter, and the choice stands in the address (`age`, the former `stale` reads as `24h`). On the overview the
// figures by age are there for every age, so a choice marks one, names the age of the cards and reaches the chart, the
// figures of the links and every link; the chart says since when the hub counts by age. Off, or with the one page off,
// nothing of it is shown or sent.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AGE_CHOICES, ageOf } from '../../src/core/pulls/age';
import { loadOpenCounts, loadOpenList } from '../../src/core/repos/openCounts';
import { historyTarget, loadOpenHistory } from '../../src/core/repos/openHistory';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { routes as entryRoutes } from '../../src/ui/screens/open-pulls/routes';
import { routes as workgroupRoutes } from '../../src/ui/screens/pulls/routes';
import { sealedRow } from '../core/pulls/rows';
import { taskRow, taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';
import { explained } from './explained';

// uPlot draws in the browser specs; here it is replaced by the values it is given (as in `open-pull-history.test.tsx`)
vi.mock('../../src/ui/charts/UPlotChart', () => ({
  default: (props: { title: string; data: { series: { values: (number | null)[] }[] } }) => (
    <p data-testid="uplot" data-values={JSON.stringify(props.data.series[0]!.values)}>
      {props.title}
    </p>
  ),
}));

const ROUTES = [...entryRoutes, ...workgroupRoutes] as never as { path: string; element: never }[];
const TASK = '0190f000-0000-7000-8000-000000000001';
const SLOT = 1_800_000;
const START = Date.parse('2026-12-22T10:00:00.000Z');

afterEach(() => cleanup());

/** The hub's switches as a test sets them: the one page, the breakdown per person and the age filter. */
function switches(t: TaskWorld, aged: boolean, onePage = true) {
  const features = { pulls_one_page: onePage, pulls_stale_by_person: true, pulls_age_filter: aged };
  act(() => t.store.update('config', (config) => ({ ...config, config: { ...config.config, features } as never })));
}

/** The age of a request ('' without one). */
const ageIn = (target: string): string => new URLSearchParams(target.split('?')[1] ?? '').get('age') ?? '';

/** The figures of the fake hub per age: fewer pull requests the older the age. */
const OPEN: Readonly<Record<string, number>> = { '': 2, '24h': 1, '3d': 1, '7d': 0 };

/** The chart of the fake hub for an age: before the second slot it kept no count by age. */
function history(age: string) {
  const aged = age !== '';
  return {
    slot_seconds: 1800,
    days: 30,
    person: null,
    counts: { wg: null, person: null, age: aged ? age : null },
    slots: 3,
    complete: aged ? 2 : 3,
    gaps: aged ? 1 : 0,
    absent: aged ? 1 : 0,
    stale: false,
    first_at: new Date(START).toISOString(),
    latest_at: new Date(START + 2 * SLOT).toISOString(),
    points: [
      { at: new Date(START).toISOString(), open: aged ? null : 3, state: aged ? 'absent' : 'complete' },
      { at: new Date(START + SLOT).toISOString(), open: OPEN[age], state: 'complete' },
      { at: new Date(START + 2 * SLOT).toISOString(), open: OPEN[age], state: 'complete' },
    ],
    ...(aged && { age, age_since: new Date(START + SLOT).toISOString() }),
  };
}

/** The workgroup's links and their figures for an age; `items` are the rows. */
const linksOf = (t: TaskWorld, age: string, items: readonly unknown[] = []) => ({
  items,
  next_cursor: null,
  total: OPEN[age],
  counts: { open: OPEN[age], conflict: 0, untold: 0, waiting: 0, stale: OPEN[age] === 0 ? 0 : 1 },
  // the hub names nobody who has none
  stale_people: OPEN[age] === 0 ? [] : [{ person_id: t.me.id, count: 1 }],
  open_people: OPEN[age] === 0 ? [] : [{ person_id: t.me.id, count: OPEN[age] }],
  open_people_total: OPEN[age] === 0 ? 0 : 1,
});

/** A setting of one repository, the chart and the figures of the workgroup's links, each answering per age; `items` are
 *  the rows of the workgroup's lists. */
function scene(t: TaskWorld, items: readonly unknown[] = []) {
  const on = (path: string, answer: (age: string) => unknown) =>
    t.client.on(`GET ${path}`, (_body: unknown, target: string) => answer(ageIn(target)));
  on(`/v1/orgs/${t.org}/pull-overview`, () => ({ repos: ['example-org/app'], set_at: null }));
  on(`/v1/orgs/${t.org}/pulls/open-counts`, (age) => ({
    repos: [{ repo: 'example-org/app', open: OPEN[age] }],
    repos_total: 1,
    total: OPEN[age],
    uncounted: 0,
    figures: null,
    counted_at: null,
  }));
  on(`/v1/orgs/${t.org}/pulls/open-list`, (age) => ({
    repo: 'example-org/app',
    open: OPEN[age],
    pulls: [],
    more: false,
    next: null,
    counted_at: null,
  }));
  on(`/v1/orgs/${t.org}/pulls/open-all`, (age) => ({
    total: OPEN[age],
    uncounted: 0,
    pulls: [],
    more: false,
    next: null,
  }));
  on(`/v1/orgs/${t.org}/pulls/open-history`, history);
  on(`/v1/workgroups/${t.wg}/pr-links`, (age) => linksOf(t, age, items));
}

/** The targets of the reads of the page. */
const reads = (t: TaskWorld, part: string) =>
  t.client.calls.filter((call) => call.target.includes(part)).map((call) => call.target);
const choose = (choice: string) =>
  fireEvent.click(within(screen.getByTestId('open-pulls.age.choice')).getByTestId(`open-pulls.age.choice.${choice}`));

/** From the filter on: the chart directly below it, then the figures. */
function expectOrder() {
  const filter = screen.getByTestId('open-pulls.person');
  const chart = screen.getByTestId('open-pulls.history');
  expect(filter.nextElementSibling).toBe(chart);
  // no sentence of the filter stands between its controls and the chart
  expect(filter.children).toHaveLength(1);
  expect(filter.firstElementChild).toContainElement(screen.getByTestId('open-pulls.filter'));
  expect(filter.firstElementChild).toContainElement(screen.getByTestId('open-pulls.person.info'));
  expect(chart.nextElementSibling).toBe(screen.getByTestId('pulls.one.figures'));
}

describe('the order of the overview: the filter, directly below it the chart', () => {
  it.each([
    ['everyone', true],
    ['everyone', false],
    ['a chosen person', true],
    ['a chosen person', false],
  ])('with %s (age filter %s), also while the chart loads and when its read fails', async (name, aged) => {
    const t = await taskWorld();
    scene(t);
    switches(t, aged);
    const answers: { fail: (reason: Error) => void }[] = [];
    const path = `GET /v1/orgs/${t.org}/pulls/open-history`;
    t.client.on(path, () => new Promise((_give, fail) => answers.push({ fail })));
    const person = name === 'everyone' ? 'all' : t.me.id;
    mount(t, ROUTES, `/o/${t.org}/pulls?person=${person}${aged ? '&age=all' : ''}`);
    // the chart loads, the figures of the page stand
    await waitFor(() => expect(screen.getByTestId('pulls.one.age.all')).toHaveTextContent('2'));
    expect(screen.getByTestId('open-pulls.history.loading')).toBeInTheDocument();
    expectOrder();
    // its read fails
    await act(async () => answers.at(-1)!.fail(new Error('down')));
    expect(await screen.findByTestId('open-pulls.history.failed')).toBeInTheDocument();
    expectOrder();
    // and answers after "Reload"
    t.client.on(path, () => history(''));
    fireEvent.click(screen.getByTestId('open-pulls.history.reload'));
    expect(await screen.findByTestId('uplot')).toBeInTheDocument();
    expectOrder();
  });
});

describe('the age filter (switch on)', () => {
  it('stands beside the person filter, and a choice reaches the chart, the figures and every link', async () => {
    const t = await taskWorld();
    scene(t);
    switches(t, true);
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls?person=all&age=all`);
    const group = await screen.findByTestId('open-pulls.age.choice');
    // the four choices, "All" chosen, in the row of the person filter, and one (i) after both that names both
    expect(
      within(group)
        .getAllByRole('button')
        .map((button) => button.textContent),
    ).toEqual(['All', '> 24h', '> 3d', '> 7d']);
    expect(group).toHaveAttribute('data-age', '');
    expect(screen.getByTestId('open-pulls.filters')).toContainElement(group);
    expect(within(screen.getByTestId('open-pulls.filters')).getAllByRole('button', { name: /^About/ })).toHaveLength(1);
    expect(explained('open-pulls.person.info')).toContain('Both filters apply to the chart');
    await waitFor(() => expect(screen.getByTestId('pulls.summary.figure.open')).toHaveTextContent('2'));
    expect(screen.queryByText(/should be 0/)).toBeNull();
    // no read sends an age with "All", and none sends the address's `all`
    const before = [...reads(t, '/pr-links?'), ...reads(t, '/open-history')];
    expect(before.length).toBeGreaterThan(0);
    expect(before.filter((target) => ageIn(target) !== '')).toEqual([]);
    // the figures by age stand side by side: each age once, whatever is chosen
    expect(reads(t, '/open-counts').map(ageIn)).toEqual(['', ...AGE_CHOICES]);
    for (const choice of AGE_CHOICES) {
      choose(choice);
      await waitFor(() => expect(new URLSearchParams(router.state.location.search).get('age')).toBe(choice));
      expect(screen.getByTestId('open-pulls.age.choice')).toHaveAttribute('data-age', choice);
      await waitFor(() => expect(reads(t, '/open-history').map(ageIn)).toContain(choice));
      await waitFor(() => expect(reads(t, '/pr-links?').map(ageIn)).toContain(choice));
      await waitFor(() =>
        expect(screen.getByTestId('pulls.summary.figure.open')).toHaveTextContent(String(OPEN[choice])),
      );
      expect(screen.getByTestId(`pulls.one.age.${choice}`)).toHaveAttribute('aria-current', 'true');
      expect(screen.getByTestId('pulls.one.holds.age')).toHaveAttribute('data-age', choice);
      for (const link of [
        screen.getAllByTestId('pulls.count')[0]!,
        screen.getByTestId('pulls.summary.link.open'),
        screen.getByTestId('pulls.summary.link.people'),
      ])
        expect(new URL(link.getAttribute('href')!, 'https://hub.example').searchParams.get('age')).toBe(choice);
    }
    expect(reads(t, '/open-counts')).toHaveLength(4);
    // "All" is named in the address, and back brings the choice again
    choose('');
    await waitFor(() => expect(new URLSearchParams(router.state.location.search).get('age')).toBe('all'));
    await act(() => router.navigate(-1));
    await waitFor(() => expect(new URLSearchParams(router.state.location.search).get('age')).toBe('7d'));
  });

  it('combines with the person, and reads a former link of "older than 24 h" as > 24h', async () => {
    const t = await taskWorld();
    scene(t);
    switches(t, true);
    mount(t, ROUTES, `/o/${t.org}/pulls?age=stale&person=${t.me.id}`);
    expect(await screen.findByTestId('open-pulls.age.choice')).toHaveAttribute('data-age', '24h');
    for (const part of ['/pr-links?', '/open-counts', '/open-history'])
      await waitFor(() =>
        expect(
          reads(t, part).some((target) => ageIn(target) === '24h' && target.includes(`person=${t.me.id}`)),
          part,
        ).toBe(true),
      );
  });

  it('shows the slots before the figures by age as a gap with since when they exist', async () => {
    const t = await taskWorld();
    scene(t);
    switches(t, true);
    mount(t, ROUTES, `/o/${t.org}/pulls?age=3d`);
    const gap = await screen.findByTestId('open-pulls.history.age-gap');
    expect(gap).toHaveTextContent('counts by age only since');
    const chart = screen.getByTestId('open-pulls.history');
    expect(chart).toHaveAttribute('data-age', '3d');
    // the slot before the figures by age is a gap, never a zero
    expect(JSON.parse((await within(chart).findByTestId('uplot')).dataset.values!)).toEqual([null, 1, 1]);
  });
});

describe('the age filter on the list of the open pull requests of one repository', () => {
  it('stays while a read waits and after a read failed, and a choice reads again', async () => {
    const t = await taskWorld();
    scene(t);
    switches(t, true);
    let mode: 'wait' | 'fail' | 'answer' = 'wait';
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-all`, (_body: unknown, target: string) => {
      if (mode === 'wait') return new Promise(() => undefined);
      if (mode === 'fail') throw new Error('down');
      return { total: OPEN[ageIn(target)]!, uncounted: 0, pulls: [], more: false, next: null };
    });
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls/repos/example-org/app?age=3d`);
    // a read that waits: the control stands with its choice, no count yet
    expect(await screen.findByTestId('open-pulls.age.choice')).toHaveAttribute('data-age', '3d');
    await waitFor(() => expect(reads(t, '/open-all').at(-1)).toContain('repo=example-org%2Fapp'));
    expect(screen.queryByTestId('pulls.open.total')).toBeNull();
    // a new choice while the read waits keeps the control and asks the hub again
    mode = 'fail';
    choose('7d');
    await waitFor(() => expect(new URLSearchParams(router.state.location.search).get('age')).toBe('7d'));
    await waitFor(() => expect(reads(t, '/open-all').map(ageIn)).toContain('7d'));
    // a failed read: the failure is said and the control stays
    expect(await screen.findByTestId('pulls.open.failed')).toBeInTheDocument();
    expect(screen.getByTestId('open-pulls.age.choice')).toHaveAttribute('data-age', '7d');
    expect(screen.queryByTestId('pulls.open.total')).toBeNull();
    // the next choice reads again and shows the hub's count
    mode = 'answer';
    choose('24h');
    await waitFor(() => expect(screen.getByTestId('pulls.open.total')).toHaveTextContent('1'));
    expect(screen.getByTestId('open-pulls.age.choice')).toHaveAttribute('data-age', '24h');
  });
});

describe('the age filter on the list pages', () => {
  it.each([
    ['pulls/repos', 'open-pulls.all', 'open-pulls.all.row'],
    ['pulls/open', 'pulls.open', 'pulls.open.empty'],
    ['w/:wg/pulls/all', 'pulls.all', 'pulls.item'],
    ['w/:wg/pulls/obligations', 'pulls.obligations', 'pulls.empty'],
    ['w/:wg/pulls/people', 'pulls.people', 'pulls.people.row'],
  ])('counts no rows on %s, and a screen reader hears each age', async (path, testId, first) => {
    const t = await taskWorld();
    // the open list holds a row, which the page must not count
    if (testId === 'pulls.all') {
      const row = taskRow(t, { task_id: TASK }) as TaskRow;
      putTasks(t.store, [row]);
      t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task: row, sessions: [] }));
      t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
      scene(t, [await sealedRow(t, { task: TASK, ref: { repo: 'Org/App', number: 7 } })]);
    } else scene(t);
    switches(t, true);
    const at = `/o/${t.org}/${path.replace(':wg', t.wg)}`;
    const { router } = mount(t, ROUTES, at);
    expect((await screen.findAllByTestId(first)).length).toBeGreaterThan(0);
    const said = () => screen.getByTestId(`${testId}.changed`).firstElementChild;
    const counted = () => screen.queryByTestId(`${testId}.count`);
    expect([said(), counted()]).toEqual([null, null]);
    await act(() => router.navigate(`${at}?age=3d`));
    // the list of the age is there: a screen reader hears it, and the one number is the hub's
    await waitFor(() => expect(said()).not.toBeNull());
    const aged = said();
    expect(counted()).toBeNull();
    if (testId === 'pulls.all')
      await waitFor(() => expect(screen.getByTestId('pulls.all.total')).toHaveTextContent(/^1 in total$/));
    // "All" is heard as well
    await act(() => router.navigate(at));
    await waitFor(() => expect(said()).not.toBe(aged));
    expect(said()).not.toBeNull();
    expect(counted()).toBeNull();
  });

  it.each([
    ['obligations', 'pulls.empty'],
    ['people', 'pulls.people.empty'],
  ])('says an age without a row once when it is chosen again, not after its read as well: %s', async (page, empty) => {
    const t = await taskWorld();
    scene(t);
    switches(t, true);
    let gate = Promise.resolve();
    let release: () => void = () => undefined;
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, async (_body: unknown, target: string) => {
      await gate;
      return linksOf(t, ageIn(target));
    });
    const at = `/o/${t.org}/w/${t.wg}/pulls/${page}`;
    const { router } = mount(t, ROUTES, `${at}?age=7d`);
    expect(await screen.findByTestId(empty)).toBeInTheDocument();
    const said = () => screen.getByTestId(`pulls.${page}.changed`).firstElementChild;
    expect(said()).toBeNull();
    await act(() => router.navigate(at));
    await waitFor(() => expect(said()).not.toBeNull());
    const all = said();
    const asked = () => reads(t, '/pr-links?').filter((target) => ageIn(target) === '7d').length;
    const before = asked();
    // the age is chosen again: what the hub said of it stands while it is read once more
    gate = new Promise((resolve) => (release = resolve));
    await act(() => router.navigate(`${at}?age=7d`));
    await waitFor(() => expect(said()).not.toBe(all));
    expect(asked()).toBeGreaterThan(before);
    const once = said();
    expect(once).not.toBeNull();
    await act(async () => {
      release();
      await new Promise((resolve) => setTimeout(resolve, 20));
    });
    expect(screen.getByTestId(empty)).toBeInTheDocument();
    expect(said()).toBe(once);
  });
});

describe('the age filter (switch off)', () => {
  it('shows and sends nothing of it, also with an age in the address', async () => {
    const t = await taskWorld();
    scene(t);
    switches(t, false);
    mount(t, ROUTES, `/o/${t.org}/pulls?age=3d`);
    await waitFor(() => expect(screen.getByTestId('pulls.summary.figure.open')).toHaveTextContent('2'));
    await waitFor(() => expect(screen.getByTestId('pulls.one.age.all')).toHaveTextContent('2'));
    expect(screen.queryByTestId('open-pulls.age')).toBeNull();
    expect(screen.queryByTestId('pulls.one.age.24h')).toBeNull();
    expect(explained('open-pulls.person.info')).toContain('The filter applies to the chart');
    const all = [...reads(t, '/pr-links?'), ...reads(t, '/open-counts'), ...reads(t, '/open-history')];
    expect(all.length).toBeGreaterThan(0);
    expect(all.every((target) => ageIn(target) === '')).toBe(true);
  });
});

describe('the age filter without the one page', () => {
  it('shows and sends nothing on the former landing page and the page of one repository, also with an age in the address', async () => {
    const t = await taskWorld();
    scene(t);
    switches(t, true, false);
    mount(t, ROUTES, `/o/${t.org}/pulls?age=24h`);
    // the landing page reads the counts and the chart, without an age and without a control
    await waitFor(() => expect(reads(t, '/open-counts').length).toBeGreaterThan(0));
    await waitFor(() => expect(reads(t, '/open-history').length).toBeGreaterThan(0));
    expect(screen.queryByTestId('open-pulls.age')).toBeNull();
    expect(screen.getByTestId('open-pulls.history')).toHaveAttribute('data-age', '');
    // the repository's link carries no age either
    const link = await screen.findByTestId('open-pulls.name');
    expect(new URLSearchParams(link.getAttribute('href')!.split('?')[1] ?? '').has('age')).toBe(false);
    cleanup();
    // the page of one repository, opened with an age in the address
    mount(t, ROUTES, `/o/${t.org}/pulls/repos/example-org/app?age=24h`);
    await waitFor(() => expect(reads(t, '/open-list').length).toBeGreaterThan(0));
    await waitFor(() => expect(screen.getByTestId('open-pulls.repo.open')).toHaveTextContent('2'));
    expect(screen.queryByTestId('open-pulls.age')).toBeNull();
    const all = [...reads(t, '/open-counts'), ...reads(t, '/open-history'), ...reads(t, '/open-list')];
    expect(all.every((target) => ageIn(target) === '')).toBe(true);
  });
});

describe('the age in the core', () => {
  it('reads the address and names the age in every read', async () => {
    expect(AGE_CHOICES).toEqual(['24h', '3d', '7d']);
    expect([ageOf('24h'), ageOf('3d'), ageOf('7d'), ageOf('stale'), ageOf(''), ageOf('30d')]).toEqual([
      '24h',
      '3d',
      '7d',
      '24h',
      null,
      null,
    ]);
    expect(historyTarget('o', 7, null, '3d')).toBe('/v1/orgs/o/pulls/open-history?days=7&age=3d');
    expect(historyTarget('o', 7, 'p')).toBe('/v1/orgs/o/pulls/open-history?days=7&person=p&form=2');
    const t = await taskWorld();
    scene(t);
    expect((await loadOpenCounts(t.context, t.org, t.me.id, '7d')).total).toBe(0);
    expect(reads(t, '/open-counts').at(-1)).toContain(`person=${t.me.id}&form=2&age=7d`);
    expect((await loadOpenCounts(t.context, t.org)).total).toBe(2);
    expect(reads(t, '/open-counts').at(-1)!.endsWith('/open-counts')).toBe(true);
    expect((await loadOpenList(t.context, t.org, 'example-org/app', null, null, '3d')).open).toBe(1);
    const read = await loadOpenHistory(t.context, t.org, 30, null, '24h');
    expect(read.ageSince).toBe(START + SLOT);
    expect([read.absent, read.gaps]).toEqual([1, 1]);
    expect(read.points.map((point) => point.state)).toEqual(['absent', 'complete', 'complete']);
    expect((await loadOpenHistory(t.context, t.org, 30, null)).ageSince).toBeUndefined();
    // an answer that does not fit the age asked for is refused: no age named, or an absent point without an age
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-history`, () => ({
      ...history(''),
      points: [{ at: new Date(START).toISOString(), open: null, state: 'absent' }],
    }));
    await expect(loadOpenHistory(t.context, t.org, 30, null, '3d')).rejects.toThrow();
    await expect(loadOpenHistory(t.context, t.org, 30, null)).rejects.toThrow();
  });
});
