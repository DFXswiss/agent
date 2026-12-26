// U-WEB-ui-age-filter (ADR-1516 section 11, the owner's order of 2026-12-22; contracts/changes/PULLS-AGE-FILTER.md): the
// age filter at the top of the one page "Pull Requests" in jsdom against the core task world and a fake hub, with
// switches the tests set themselves (never the shipped value). On, "All", "> 24h", "> 3d" and "> 7d" stand beside the
// person filter, the choice stands in the address (`age`, the former `stale` reads as `24h`), every read of the page
// sends it - alone and with a person - and the figure "Older than 24 h" with its "should be 0" is gone; the chart says
// since when the hub counts by age. Off, or with the one page off, nothing of it is shown or sent.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AGE_CHOICES, ageOf } from '../../src/core/pulls/age';
import { loadFigures, loadLinks, refreshCounts } from '../../src/core/pulls/links';
import {
  figuresAgeOf,
  figuresKey,
  filteredListKey,
  filtersOf,
  isPersonListOf,
  linkList,
  personListKey,
} from '../../src/core/pulls/state';
import { loadOpenCounts, loadOpenList } from '../../src/core/repos/openCounts';
import { historyTarget, loadOpenHistory } from '../../src/core/repos/openHistory';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { routes as entryRoutes } from '../../src/ui/screens/open-pulls/routes';
import { routes as workgroupRoutes } from '../../src/ui/screens/pulls/routes';
import { sealedRow } from '../core/pulls/rows';
import { taskRow, taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';

// uPlot draws in the browser specs; here it is replaced by the values it is given (as in `open-pull-history.test.tsx`)
vi.mock('../../src/ui/charts/UPlotChart', () => ({
  default: (props: { title: string; data: { series: { values: (number | null)[] }[] } }) => (
    <p data-testid="uplot" data-values={JSON.stringify(props.data.series[0]!.values)}>
      {props.title}
    </p>
  ),
}));

const TASK = '0190f000-0000-7000-8000-000000000001';
const A = { repo: 'Org/App', number: 7 };
const B = { repo: 'Org/Lib', number: 8 };
const ROUTES = [...entryRoutes, ...workgroupRoutes] as never as { path: string; element: never }[];
const SLOT = 1_800_000;
const START = Date.parse('2026-12-22T10:00:00.000Z');

afterEach(() => cleanup());

/** The hub's switches as a test sets them: the one page, the breakdown per person and the age filter. */
function switches(t: TaskWorld, aged: boolean) {
  act(() =>
    t.store.update('config', (config) => ({
      ...config,
      config: {
        ...config.config,
        features: { pulls_one_page: true, pulls_stale_by_person: true, pulls_age_filter: aged },
      } as never,
    })),
  );
}

/** The age of a request ('' without one). */
const ageIn = (target: string): string => new URLSearchParams(target.split('?')[1] ?? '').get('age') ?? '';

/** The figures of the fake hub per age: fewer pull requests the older the age. */
const OPEN: Readonly<Record<string, number>> = { '': 2, '24h': 1, '3d': 1, '7d': 0 };

/** The world's task, a setting of two repositories, the chart and the workgroup's lists, each answering per age. */
async function scene(t: TaskWorld) {
  const row = taskRow(t, { task_id: TASK }) as TaskRow;
  putTasks(t.store, [row]);
  t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task: row, sessions: [] }));
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
  t.client.on(`GET /v1/orgs/${t.org}/pulls/open-counts`, (_body: unknown, target: string) => {
    const open = OPEN[ageIn(target)]!;
    return { repos: [{ repo: 'example-org/app', open }], total: open, uncounted: 0 };
  });
  t.client.on(`GET /v1/orgs/${t.org}/pulls/open-list`, (_body: unknown, target: string) => ({
    repo: 'example-org/app',
    open: OPEN[ageIn(target)]!,
    pulls: [],
    more: false,
    next: null,
  }));
  t.client.on(`GET /v1/orgs/${t.org}/pulls/open-history`, (_body: unknown, target: string) => {
    const age = ageIn(target);
    const points = [
      { at: new Date(START).toISOString(), open: age === '' ? 3 : null, state: age === '' ? 'complete' : 'absent' },
      { at: new Date(START + SLOT).toISOString(), open: OPEN[age], state: 'complete' },
      { at: new Date(START + 2 * SLOT).toISOString(), open: OPEN[age], state: 'complete' },
    ];
    return {
      slot_seconds: 1800,
      days: 30,
      person: null,
      first_at: new Date(START).toISOString(),
      latest_at: new Date(START + 2 * SLOT).toISOString(),
      points,
      ...(age !== '' && { age, age_since: new Date(START + SLOT).toISOString() }),
    };
  });
  const old = { ...(await sealedRow(t, { task: TASK, ref: A })), stale: true, person_id: t.me.id };
  const young = {
    ...(await sealedRow(t, { task: TASK, ref: B, linkedBy: t.me.id })),
    stale: false,
    person_id: t.me.id,
  };
  t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, (_body: unknown, target: string) => {
    if (target.includes('state=obligation')) return { items: [], next_cursor: null };
    const aged = ageIn(target) !== '';
    const items = aged ? [old] : [old, young];
    return {
      items,
      next_cursor: null,
      counts: { open: items.length, conflict: 0, untold: 0, waiting: 0, stale: 1 },
      stale_people: [{ person_id: t.me.id, count: 1 }],
      open_people: [{ person_id: t.me.id, count: items.length }],
    };
  });
}

/** A read of the figures alone (one row of the first page). */
const onlyFigures = (target: string): boolean => /[?&]limit=1(&|$)/.test(target);

/** The targets of the reads of the page. */
const reads = (t: TaskWorld, part: string) =>
  t.client.calls.filter((call) => call.target.includes(part)).map((call) => call.target);

/** What the filters filter, behind the (i) of their row: opened, read and closed again. */
function filterText(): string {
  const info = within(screen.getByTestId('open-pulls.filters')).getByTestId('open-pulls.person.info');
  expect(info).toHaveAccessibleName('About “Filters”');
  fireEvent.click(info);
  const text = screen.getByTestId('open-pulls.person.info.text').textContent;
  fireEvent.click(screen.getByTestId('open-pulls.person.info.close'));
  return text;
}

/** The parts from the filter on: the chart directly below it, then the numbers per person (none with a person). */
function expectOrder(people: boolean) {
  const filter = screen.getByTestId('open-pulls.person');
  const chart = screen.getByTestId('open-pulls.history');
  expect(filter.nextElementSibling).toBe(chart);
  // no sentence of the filter stands between its controls and the chart
  expect(filter.children).toHaveLength(1);
  expect(filter.firstElementChild).toBe(screen.getByTestId('open-pulls.filters'));
  expect(screen.queryByTestId('open-pulls.person.hint')).toBeNull();
  if (people) expect(chart.nextElementSibling).toBe(document.getElementById('people'));
  else expect(document.getElementById('people')).toBeNull();
}

describe('the order of the one page: the filter, directly below it the chart', () => {
  it.each([
    ['everyone', true, true],
    ['everyone', false, true],
    ['a chosen person', true, false],
    ['a chosen person', false, false],
  ])('with %s (age filter %s), also while the chart loads and when its read fails', async (_name, aged, people) => {
    const t = await taskWorld();
    await scene(t);
    switches(t, aged);
    const answers: { give: (value: unknown) => void; fail: (reason: Error) => void }[] = [];
    const path = `GET /v1/orgs/${t.org}/pulls/open-history`;
    t.client.on(path, () => new Promise((give, fail) => answers.push({ give, fail })));
    mount(t, ROUTES, `/o/${t.org}/pulls?person=${people ? 'all' : t.me.id}${aged ? '&age=all' : ''}`);
    // the chart loads, the numbers of the page stand
    await waitFor(() => expect(screen.getByTestId('pulls.summary.figure.open')).toHaveTextContent('2'));
    if (people) expect(await screen.findByTestId('pulls.one.people')).toBeInTheDocument();
    expect(screen.getByTestId('open-pulls.history.loading')).toBeInTheDocument();
    expectOrder(people);
    // its read fails
    await act(async () => answers.at(-1)!.fail(new Error('down')));
    expect(await screen.findByTestId('open-pulls.history.failed')).toBeInTheDocument();
    expectOrder(people);
    // and answers after "Reload"
    const chart = {
      slot_seconds: 1800,
      days: 30,
      person: people ? null : t.me.id,
      first_at: new Date(START).toISOString(),
      latest_at: new Date(START + SLOT).toISOString(),
      points: [0, 1].map((slot) => ({ at: new Date(START + slot * SLOT).toISOString(), open: 2, state: 'complete' })),
    };
    t.client.on(path, () => chart);
    fireEvent.click(screen.getByTestId('open-pulls.history.reload'));
    expect(await screen.findByTestId('uplot')).toBeInTheDocument();
    expectOrder(people);
  });

  it('keeps the order without the numbers per person: the place of the numbers is empty', async () => {
    const t = await taskWorld();
    await scene(t);
    switches(t, true);
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [], next_cursor: null }));
    mount(t, ROUTES, `/o/${t.org}/pulls?person=all&age=all`);
    expect(await screen.findByTestId('uplot')).toBeInTheDocument();
    expect(await screen.findByTestId('pulls.all')).toBeInTheDocument();
    expectOrder(true);
    expect(document.getElementById('people')).toBeEmptyDOMElement();
  });
});

describe('the age filter (switch on)', () => {
  it('stands beside the person filter, and a choice reaches every read of the page', async () => {
    const t = await taskWorld();
    await scene(t);
    switches(t, true);
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls?person=all&age=all`);
    const group = await screen.findByTestId('open-pulls.age.choice');
    // the four choices, "All" chosen, in the row of the person filter, and the sentence names both filters
    expect(
      within(group)
        .getAllByRole('button')
        .map((button) => button.textContent),
    ).toEqual(['All', '> 24h', '> 3d', '> 7d']);
    expect(group).toHaveAttribute('data-age', '');
    expect(screen.getByTestId('open-pulls.filters')).toContainElement(group);
    expect(filterText()).toContain('The responsible person and the age filter everything this page shows');
    // the figure "Older than 24 h" and the old ones per person are gone
    await waitFor(() => expect(screen.getByTestId('pulls.summary.figure.open')).toHaveTextContent('2'));
    expect(screen.queryByTestId('pulls.summary.figure.stale')).toBeNull();
    expect(await screen.findByTestId('pulls.one.person')).toBeInTheDocument();
    expect(screen.queryByTestId('pulls.one.person.stale')).toBeNull();
    expect(screen.queryByText(/should be 0/)).toBeNull();
    // no read sends an age with "All", and none sends the address's `all`
    const before = [...reads(t, '/pr-links?'), ...reads(t, '/open-counts'), ...reads(t, '/open-history')];
    expect(before.length).toBeGreaterThan(0);
    expect(before.filter((target) => ageIn(target) !== '')).toEqual([]);
    for (const choice of AGE_CHOICES) {
      fireEvent.click(within(group).getByTestId(`open-pulls.age.choice.${choice}`));
      await waitFor(() => expect(new URLSearchParams(router.state.location.search).get('age')).toBe(choice));
      expect(screen.getByTestId('open-pulls.age.choice')).toHaveAttribute('data-age', choice);
      // the repositories, the chart, the figures, the numbers per person, the list and the merged ones
      await waitFor(() => expect(reads(t, '/open-counts').map(ageIn)).toContain(choice));
      await waitFor(() => expect(reads(t, '/open-history').map(ageIn)).toContain(choice));
      await waitFor(() => {
        const links = reads(t, '/pr-links?').filter((target) => ageIn(target) === choice);
        expect(links.some((target) => target.includes('state=obligation'))).toBe(true);
        expect(links.some(onlyFigures)).toBe(true);
        expect(links.some((target) => target.includes('state=open') && !onlyFigures(target))).toBe(true);
      });
      await waitFor(() => expect(screen.getByTestId('pulls.summary.figure.open')).toHaveTextContent('1'));
      await waitFor(() =>
        expect(screen.getByTestId('open-pulls.overview.figure.total')).toHaveTextContent(String(OPEN[choice])),
      );
    }
    // the list holds the rows of the chosen age only, as the hub answers them
    await waitFor(() => expect(within(screen.getByTestId('pulls.all')).getAllByTestId('pulls.item')).toHaveLength(1));
    // "All" is named in the address, and back brings the choice again
    fireEvent.click(within(screen.getByTestId('open-pulls.age.choice')).getByTestId('open-pulls.age.choice.'));
    await waitFor(() => expect(new URLSearchParams(router.state.location.search).get('age')).toBe('all'));
    await act(() => router.navigate(-1));
    await waitFor(() => expect(new URLSearchParams(router.state.location.search).get('age')).toBe('7d'));
  });

  it('combines with the person, reads a former link of "older than 24 h" as > 24h and keeps the choice in links', async () => {
    const t = await taskWorld();
    await scene(t);
    switches(t, true);
    mount(t, ROUTES, `/o/${t.org}/pulls?age=stale&person=${t.me.id}`);
    expect(await screen.findByTestId('open-pulls.age.choice')).toHaveAttribute('data-age', '24h');
    await waitFor(() =>
      expect(
        reads(t, '/pr-links?').some((target) => ageIn(target) === '24h' && target.includes(`person=${t.me.id}`)),
      ).toBe(true),
    );
    await waitFor(() =>
      expect(
        reads(t, '/open-counts').some((target) => ageIn(target) === '24h' && target.includes(`person=${t.me.id}`)),
      ).toBe(true),
    );
    await waitFor(() => expect(t.store.getState().pulls.lists[filteredListKey(t.wg, t.me.id, '24h')!]).toBeDefined());
    // the repository's link carries the person and the age, and its page reads and keeps them
    const link = await screen.findByTestId('open-pulls.name');
    const href = link.getAttribute('href')!;
    expect(new URLSearchParams(href.split('?')[1]).get('age')).toBe('24h');
    cleanup();
    const { router } = mount(t, ROUTES, href);
    expect(await screen.findByTestId('open-pulls.age.choice')).toHaveAttribute('data-age', '24h');
    await waitFor(() => expect(reads(t, '/open-list').map(ageIn)).toContain('24h'));
    expect(screen.getByTestId('open-pulls.repo.open')).toHaveTextContent('1');
    fireEvent.click(within(screen.getByTestId('open-pulls.age.choice')).getByTestId('open-pulls.age.choice.7d'));
    await waitFor(() => expect(new URLSearchParams(router.state.location.search).get('age')).toBe('7d'));
    await waitFor(() => expect(reads(t, '/open-list').map(ageIn)).toContain('7d'));
  });

  it('shows the slots before the figures by age as a gap with since when they exist', async () => {
    const t = await taskWorld();
    await scene(t);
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

describe('the age filter on the page of one repository', () => {
  it('stays while a read waits and after a read failed, and a choice reads again', async () => {
    const t = await taskWorld();
    await scene(t);
    switches(t, true);
    let mode: 'wait' | 'fail' | 'answer' = 'wait';
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-list`, (_body: unknown, target: string) => {
      if (mode === 'wait') return new Promise(() => undefined);
      if (mode === 'fail') throw new Error('down');
      return { repo: 'example-org/app', open: OPEN[ageIn(target)]!, pulls: [], more: false, next: null };
    });
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls/repos/example-org/app?age=3d`);
    // a read that waits: the control stands with its choice, no count yet
    const group = await screen.findByTestId('open-pulls.age.choice');
    expect(group).toHaveAttribute('data-age', '3d');
    expect(screen.queryByTestId('open-pulls.repo.open')).toBeNull();
    // a new choice while the read waits keeps the control and asks the hub again
    mode = 'fail';
    fireEvent.click(within(group).getByTestId('open-pulls.age.choice.7d'));
    await waitFor(() => expect(new URLSearchParams(router.state.location.search).get('age')).toBe('7d'));
    await waitFor(() => expect(reads(t, '/open-list').map(ageIn)).toContain('7d'));
    // a failed read: the failure is said and the control stays
    expect(await screen.findByTestId('open-pulls.repo.failed')).toBeInTheDocument();
    expect(screen.getByTestId('open-pulls.age.choice')).toHaveAttribute('data-age', '7d');
    expect(screen.queryByTestId('open-pulls.repo.open')).toBeNull();
    // the next choice reads again and shows the hub's count
    mode = 'answer';
    fireEvent.click(within(screen.getByTestId('open-pulls.age.choice')).getByTestId('open-pulls.age.choice.24h'));
    await waitFor(() => expect(screen.getByTestId('open-pulls.repo.open')).toHaveTextContent('1'));
    expect(screen.getByTestId('open-pulls.age.choice')).toHaveAttribute('data-age', '24h');
  });
});

describe('the age filter (switch off)', () => {
  it('shows and sends nothing of it, also with an age in the address, and the page stays as before', async () => {
    const t = await taskWorld();
    await scene(t);
    switches(t, false);
    mount(t, ROUTES, `/o/${t.org}/pulls?age=3d`);
    await waitFor(() => expect(screen.getByTestId('pulls.summary.figure.open')).toHaveTextContent('2'));
    expect(screen.queryByTestId('open-pulls.age')).toBeNull();
    expect(screen.getByTestId('pulls.summary.figure.stale')).toBeInTheDocument();
    expect(filterText()).toContain('The responsible person filters everything this page shows');
    const all = [...reads(t, '/pr-links?'), ...reads(t, '/open-counts'), ...reads(t, '/open-history')];
    expect(all.length).toBeGreaterThan(0);
    expect(all.every((target) => ageIn(target) === '')).toBe(true);
  });
});

describe('the age filter without the one page', () => {
  it('shows and sends nothing on the former landing page and the page of one repository, also with an age in the address', async () => {
    const t = await taskWorld();
    await scene(t);
    act(() =>
      t.store.update('config', (config) => ({
        ...config,
        config: { ...config.config, features: { pulls_one_page: false, pulls_age_filter: true } } as never,
      })),
    );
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
  it('reads the address, keys the lists and names the age in every read', async () => {
    expect(AGE_CHOICES).toEqual(['24h', '3d', '7d']);
    expect([ageOf('24h'), ageOf('3d'), ageOf('7d'), ageOf('stale'), ageOf(''), ageOf('30d')]).toEqual([
      '24h',
      '3d',
      '7d',
      '24h',
      null,
      null,
    ]);
    const wg = 'w';
    expect(filteredListKey(wg, null, null)).toBeNull();
    expect(filteredListKey(wg, 'p', null)).toBe(personListKey(wg, 'p'));
    const both = filteredListKey(wg, 'p', '3d', true)!;
    const ageOnly = filteredListKey(wg, null, '7d')!;
    expect(filtersOf(both, wg, true)).toEqual({ person: 'p', age: '3d' });
    expect(filtersOf(ageOnly, wg)).toEqual({ person: null, age: '7d' });
    expect(filtersOf(personListKey(wg, 'p'), wg)).toEqual({ person: 'p', age: null });
    expect(filtersOf('w open', wg)).toBeNull();
    expect(filtersOf('w open age bad', wg)).toBeNull();
    expect([isPersonListOf(ageOnly, wg), isPersonListOf(both, wg, true), isPersonListOf(both, wg)]).toEqual([
      true,
      true,
      false,
    ]);
    expect([figuresAgeOf(figuresKey(wg), wg), figuresAgeOf(figuresKey(wg, '24h'), wg), figuresAgeOf('x', wg)]).toEqual([
      null,
      '24h',
      undefined,
    ]);
    expect(historyTarget('o', 7, null, '3d')).toBe('/v1/orgs/o/pulls/open-history?days=7&age=3d');
    expect(historyTarget('o', 7, 'p')).toBe('/v1/orgs/o/pulls/open-history?days=7&person=p');
    const t = await taskWorld();
    await scene(t);
    expect((await loadOpenCounts(t.context, t.org, t.me.id, '7d')).total).toBe(0);
    expect(reads(t, '/open-counts').at(-1)).toContain(`person=${t.me.id}&age=7d`);
    expect((await loadOpenCounts(t.context, t.org)).total).toBe(2);
    expect(reads(t, '/open-counts').at(-1)!.endsWith('/open-counts')).toBe(true);
    expect((await loadOpenList(t.context, t.org, 'example-org/app', null, null, '3d')).open).toBe(1);
    const history = await loadOpenHistory(t.context, t.org, 30, null, '24h');
    expect(history.ageSince).toBe(START + SLOT);
    expect(history.points.map((point) => point.state)).toEqual(['absent', 'complete', 'complete']);
    expect((await loadOpenHistory(t.context, t.org, 30, null)).ageSince).toBeUndefined();
    // an answer that does not fit the age asked for is refused: no age named, or an absent point without an age
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-history`, () => ({
      slot_seconds: 1800,
      days: 30,
      person: null,
      first_at: null,
      latest_at: null,
      points: [{ at: new Date(START).toISOString(), open: null, state: 'absent' }],
    }));
    await expect(loadOpenHistory(t.context, t.org, 30, null, '3d')).rejects.toThrow();
    await expect(loadOpenHistory(t.context, t.org, 30, null)).rejects.toThrow();
  });

  it('loads, refreshes and keeps the lists and figures of an age apart', async () => {
    const t = await taskWorld();
    await scene(t);
    await loadLinks(t.context, t.org, t.wg, null, false, { age: '3d' });
    await loadLinks(t.context, t.org, t.wg, null, false, { age: '3d', person: t.me.id, obligations: true });
    await loadFigures(t.context, t.org, t.wg, '7d');
    await loadFigures(t.context, t.org, t.wg);
    const lists = () => t.store.getState().pulls.lists;
    expect(linkList(t.store.getState().pulls, filteredListKey(t.wg, null, '3d')!).ids).toHaveLength(1);
    expect(lists()[figuresKey(t.wg, '7d')]?.counts?.open).toBe(1);
    expect(lists()[figuresKey(t.wg)]?.counts?.open).toBe(2);
    const before = reads(t, '/pr-links?').length;
    await refreshCounts(t.context, t.org, t.wg);
    const refreshed = reads(t, '/pr-links?').slice(before);
    expect(refreshed.map(ageIn).sort()).toEqual(['', '3d', '7d']);
  });
});
