// U-WEB-ui-one-pulls-page (ADR-1516 section 9, the owner's order of 2026-12-21; contracts/changes/PULLS-ONE-PAGE.md):
// the one complete page "Pull Requests" in jsdom against the core task world and a fake hub, with switches the tests
// set themselves (never the shipped value). On, `/o/:org/pulls` shows every view on one page, each list with the first
// ten entries the hub answers and "Show all {n}" to its list page (ADR-1516 section 12): the per-repository table, the
// workgroup's figures that filter the list in place, the persons, the linked list and the merged pull requests with
// reviews or fixes pending -, the chosen person reaches the hub as the query `person` of the workgroup's lists (a list of
// its own in the store), and the landing page of a workgroup leads to it. Off, every address shows what it showed before
// and no list names a person.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { loadLinks, loadQuery, setAssignee } from '../../src/core/pulls/links';
import { linkSearch, queryKey, rereadQueries, watchQuery } from '../../src/core/pulls/queries';
import { linkList, listKey } from '../../src/core/pulls/state';
import { type EventEntry, putEvents } from '../../src/core/store/slices/events';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { featureOn, PULLS_ONE_PAGE } from '../../src/core/work/features';
import { onePageAddress, sectionOf } from '../../src/ui/screens/open-pulls/onePage';
import { routes as entryRoutes } from '../../src/ui/screens/open-pulls/routes';
import { routes as workgroupRoutes } from '../../src/ui/screens/pulls/routes';
import { setQueue } from '../../src/core/store/slices/jobs';
import { addKeys, setLog } from '../../src/core/store/slices/orgs';
import { actors, idOf } from '../core/log/world';
import { sealedRow } from '../core/pulls/rows';
import { taskRow, taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';
import { explained } from './explained';
import { readOn } from './reach';

const TASK = '0190f000-0000-7000-8000-000000000001';
const A = { repo: 'Org/App', number: 7 };
const B = { repo: 'Org/Lib', number: 8 };
const ROUTES = [...entryRoutes, ...workgroupRoutes] as never as { path: string; element: never }[];

afterEach(() => cleanup());

/** The hub's switches as a test sets them: `pulls_one_page` and the breakdown per person. */
function switches(t: TaskWorld, on: boolean) {
  act(() =>
    t.store.update('config', (config) => ({
      ...config,
      config: { ...config.config, features: { pulls_one_page: on, pulls_stale_by_person: true } } as never,
    })),
  );
}

const queryIn = (target: string) => new URL(target, 'https://hub.example').searchParams;

/** Every repository of the setting counted, `count` of them (more than the ten rows of a landing page), as the hub
 *  answers `target`: with `limit` the first ones and the number of all. */
const counts = (count: number, target: string) => {
  const repos = Array.from({ length: count }, (_, index) => ({ repo: `example-org/r${index}`, open: index }));
  const total = repos.reduce((sum, repo) => sum + repo.open, 0);
  const limit = queryIn(target).get('limit');
  return limit === null
    ? { repos, total, uncounted: 0, counted_at: null }
    : { repos: repos.slice(0, Number(limit)), repos_total: count, total, uncounted: 0, counted_at: null };
};

/** The hub's answer without a link of the workgroup. */
const NONE = {
  items: [],
  next_cursor: null,
  total: 0,
  counts: { open: 0, conflict: 0, untold: 0, waiting: 0, stale: 0 },
  stale_people: [],
  open_people: [],
  open_people_total: 0,
};

/** The world's task, the setting of 14 repositories and the workgroup's lists: two open links of the world's user,
 *  one older than 24 hours, and no obligation; the open list of another person is empty. */
async function scene(t: TaskWorld) {
  const row = taskRow(t, { task_id: TASK }) as TaskRow;
  putTasks(t.store, [row]);
  t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task: row, sessions: [] }));
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
  t.client.on(`GET /v1/orgs/${t.org}/pulls/open-counts`, (_body: unknown, target: string) => counts(14, target));
  const old = { ...(await sealedRow(t, { task: TASK, ref: A })), stale: true, person_id: t.me.id };
  const young = {
    ...(await sealedRow(t, { task: TASK, ref: B, linkedBy: t.me.id })),
    stale: false,
    person_id: t.me.id,
  };
  t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, (_body, target) => {
    const query = queryIn(target);
    if (query.get('state') === 'obligation') return { items: [], next_cursor: null, total: 0 };
    if (query.has('person') && query.get('person') !== t.me.id) return NONE;
    // the hub filters: one of the two links is not told
    const items = query.get('kept') === 'untold' ? [young] : [old, young];
    return {
      items: items.slice(0, Number(query.get('limit') ?? 50)),
      next_cursor: null,
      total: items.length,
      counts: { open: 2, conflict: 0, untold: 1, waiting: 2, stale: 1 },
      stale_people: [{ person_id: t.me.id, count: 1 }],
      open_people: [{ person_id: t.me.id, count: 2, ...(query.has('people') && { stale: 1 }) }],
      open_people_total: 1,
    };
  });
}

/** The reads of the workgroup's lists. */
const linkReads = (t: TaskWorld) => t.client.calls.filter((call) => call.target.includes('/pr-links?'));

/** The different values of `people` in every read of the open list so far (null: every person). */
const peopleAsked = (t: TaskWorld) => {
  const open = linkReads(t).map((call) => queryIn(call.target));
  return [...new Set(open.filter((query) => query.get('state') === 'open').map((query) => query.get('people')))];
};

describe('the one page "Pull Requests" (switch on)', () => {
  it('shows every view on one page, top to bottom, and the figures filter the list in place', async () => {
    const t = await taskWorld();
    await scene(t);
    switches(t, true);
    // everyone, named in the address: without it the page starts with the reader's own (`pulls-default-filters.test.tsx`)
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls?person=all`);
    const page = await screen.findByTestId('open-pulls');
    // a page of several lists is no full list: each shows its first ten entries
    expect(page).not.toHaveAttribute('data-calm-page');
    expect(await screen.findByTestId('pulls.one.title')).toBeInTheDocument();
    // the first ten repositories of the setting and the way to all fourteen
    await waitFor(() => expect(screen.getAllByTestId('open-pulls.table.row')).toHaveLength(10));
    expect(screen.getByTestId('open-pulls.overview.show-all')).toHaveTextContent('Show all 14');
    expect(screen.getByTestId('open-pulls.overview.show-all')).toHaveAttribute(
      'href',
      `/o/${t.org}/pulls/repos?person=all`,
    );
    expect(screen.getByTestId('open-pulls.section.title')).toHaveTextContent(
      'Open pull requests on GitHub per repository',
    );
    expect(screen.getByTestId('open-pulls.overview.figure.total')).toHaveTextContent('Open on GitHub');
    // the workgroup's figures, labelled as what they count, and behind the (i) why the two "open" figures differ
    await waitFor(() => expect(screen.getByTestId('pulls.summary.figure.open')).toHaveTextContent('2'));
    expect(screen.getByTestId('pulls.summary.figure.open')).toHaveTextContent('Open, linked to tasks');
    expect(screen.getByTestId('pulls.summary.figure.stale')).toHaveTextContent('1');
    expect(explained('open-pulls.section.info')).toContain('counts something else');
    expect(screen.queryByText(/counts something else/)).toBeNull();
    // the hub's numbers per person (open, older than 24 h with "should be 0" in the bad tone), each a choice of the
    // filter at the very top, and behind the filter's (i) what it filters
    const chip = await screen.findByTestId('pulls.one.person');
    expect(chip).toHaveAttribute('data-person', t.me.id);
    const choice = chip.closest<HTMLElement>('[data-testid="pulls.one.people.table.row"]')!;
    expect(within(choice).getByTestId('pulls.one.person.open')).toHaveTextContent('open 2');
    expect(within(choice).getByTestId('pulls.one.person.stale')).toHaveTextContent('older than 24 h 1 · should be 0');
    expect(within(choice).getByTestId('pulls.one.person.stale')).toHaveAttribute('data-tone', 'bad');
    // a choice is a 44 px target below `md` also for a short name (`devices/pulls.spec.ts`), its name in the middle;
    // jsdom has no layout, so its classes
    for (const name of ['min-h-11', 'min-w-11', 'justify-center']) expect(chip.classList).toContain(name);
    expect(chip.classList).not.toContain('min-w-0');
    expect(explained('open-pulls.person.info')).toContain(
      'The filter applies to the chart, the figures and every list',
    );
    expect(screen.queryByTestId('pulls.stale.people.table')).toBeNull();
    // the linked list; the merged ones with reviews or fixes pending; the lookup, the release and the link
    await waitFor(() => expect(within(screen.getByTestId('pulls.all')).getAllByTestId('pulls.item')).toHaveLength(2));
    expect(screen.getByTestId('pulls.obligations')).toHaveTextContent('No merged pull request');
    expect(screen.getByTestId('pulls.lookup')).toBeInTheDocument();
    expect(screen.getByTestId('pulls.one.link')).toBeInTheDocument();
    // the order of the parts on the page: heading, filter, chart, numbers per person, figures, repositories, list, the
    // rest
    const order = [
      'open-pulls.title',
      'open-pulls.person',
      'open-pulls.history',
      'pulls.one.people',
      'pulls.summary',
      'open-pulls.section',
      'pulls.all',
      'pulls.obligations',
      'pulls.lookup',
      'pulls.one.link',
    ].map((id) => screen.getAllByTestId(id)[0]!);
    for (let index = 1; index < order.length; index += 1) {
      expect(order[index - 1]!.compareDocumentPosition(order[index]!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    }
    // a figure sets its filter of the list on the same page, pressed while it is the list's filter; the age is the
    // hub's to filter by, so "older than 24 h" is a number alone
    expect(screen.queryByTestId('pulls.summary.link.stale')).toBeNull();
    const untold = screen.getByTestId('pulls.summary.link.untold');
    expect(untold).toHaveAttribute('aria-pressed', 'false');
    expect(screen.getByTestId('pulls.summary.link.open')).toHaveAttribute('aria-pressed', 'true');
    untold.focus();
    fireEvent.click(untold);
    await waitFor(() => expect(router.state.location.search).toBe('?person=all&state=untold'));
    // the figures stay while the list of the filter is read, so the pressed one keeps the focus
    expect(untold).toHaveFocus();
    expect(router.state.location.pathname).toBe(`/o/${t.org}/pulls`);
    expect(screen.getByTestId('pulls.summary.link.untold')).toHaveAttribute('aria-pressed', 'true');
    await waitFor(() => expect(within(screen.getByTestId('pulls.all')).getAllByTestId('pulls.item')).toHaveLength(1));
    // "Open" clears the filter again
    fireEvent.click(screen.getByTestId('pulls.summary.link.open'));
    await waitFor(() => expect(router.state.location.search).toBe('?person=all'));
    // no list of the page asks for more than ten entries
    expect(linkReads(t).filter((call) => Number(queryIn(call.target).get('limit')) > 10)).toEqual([]);
  });

  it('sends the chosen person with the workgroup lists and keeps that list apart in the store', async () => {
    const t = await taskWorld();
    await scene(t);
    switches(t, true);
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls?person=all`);
    await waitFor(() => expect(screen.getAllByTestId('pulls.one.person')).toHaveLength(1));
    expect(linkReads(t).every((call) => !call.target.includes('person='))).toBe(true);
    // a choice at the top chooses the person for the whole page
    fireEvent.click(screen.getByTestId('pulls.one.person'));
    await waitFor(() => expect(new URLSearchParams(router.state.location.search).get('person')).toBe(t.me.id));
    // the numbers leave with the clicked link; the focus stands on the filter that now holds the choice
    await waitFor(() => expect(screen.queryByTestId('pulls.one.people')).toBeNull());
    expect(document.activeElement).toBe(screen.getByTestId('open-pulls.filter.select'));
    expect(document.activeElement).toHaveValue(t.me.id);
    await waitFor(() =>
      expect(linkReads(t).filter((call) => call.target.includes(`person=${t.me.id}`)).length).toBeGreaterThanOrEqual(2),
    );
    expect(
      linkReads(t).some((call) => call.target.includes('state=obligation') && call.target.includes('person=')),
    ).toBe(true);
    const lists = () => t.store.getState().pulls.lists;
    const key = (person: string | null) =>
      queryKey(t.wg, linkSearch({ person, sort: 'newest', limit: 10, people: 10 }));
    await waitFor(() => expect(lists()[key(t.me.id)]?.counts?.open).toBe(2));
    expect(lists()[key(null)]?.counts?.open).toBe(2);
    // another person's list is empty with zeros: the hub's figures of that person, never a part of the whole list
    const other = '0190f000-0000-7000-8000-0000000000e1';
    await act(() => router.navigate(`/o/${t.org}/pulls?person=${other}`));
    await waitFor(() => expect(screen.getByTestId('pulls.summary.figure.open')).toHaveTextContent('0'));
    // the numbers of every person are gone while one is chosen, and stand again with "All"
    expect(screen.queryByTestId('pulls.one.people')).toBeNull();
    expect(screen.getByTestId('open-pulls.person.info')).toBeInTheDocument();
    await act(() => router.navigate(`/o/${t.org}/pulls?person=all`));
    expect(await screen.findByTestId('pulls.one.person')).toHaveAttribute('data-person', t.me.id);
    const people = queryKey(t.wg, linkSearch({ limit: 1, people: 10 }));
    expect(lists()[people]?.openPeople).toEqual([{ person: t.me.id, count: 2, stale: 1 }]);
  });

  it('moves the focus to the filter also when more than ten choices make it a searched field', async () => {
    const t = await taskWorld();
    // "All", "Mine" and nine people
    for (const person of await actors('p1', 'p2', 'p3', 'p4', 'p5', 'p6', 'p7', 'p8'))
      await t.world.admitUser(t.ada, person);
    setLog(t.store, t.org, t.world.log!);
    await scene(t);
    switches(t, true);
    // everyone, named in the address: the numbers per person stand on the page only while no person is chosen
    mount(t, ROUTES, `/o/${t.org}/pulls?person=all`);
    const link = await screen.findByTestId('pulls.one.person');
    expect(screen.getByTestId('open-pulls.filter.select').tagName).toBe('INPUT');
    link.focus();
    fireEvent.click(link);
    await waitFor(() => expect(screen.queryByTestId('pulls.one.people')).toBeNull());
    // the chip of the choice has the same key and does not take the focus
    expect(screen.getByTestId('open-pulls.filter.chip')).toHaveAttribute('data-key', 'person');
    const filter = screen.getByTestId('open-pulls.filter.select');
    expect(filter).toHaveFocus();
    expect(filter).toHaveAttribute('data-value', t.me.id);
  });

  it.each(['mine', '0190f000-0000-7000-8000-0000000000e1'])(
    'neither shows nor reads the numbers of every person on an address with the person %s',
    async (chosen) => {
      const t = await taskWorld();
      await scene(t);
      switches(t, true);
      mount(t, ROUTES, `/o/${t.org}/pulls?person=${chosen}`);
      await waitFor(() => expect(linkReads(t).length).toBeGreaterThanOrEqual(2));
      await waitFor(() => expect(screen.getByTestId('pulls.summary.figure.open')).toHaveTextContent(/[02]/));
      expect(screen.queryByTestId('pulls.one.people')).toBeNull();
      expect(linkReads(t).every((call) => call.target.includes('person='))).toBe(true);
    },
  );

  it("leads a workgroup's landing page to the one page, and shows each of its lists on its own page", async () => {
    const t = await taskWorld();
    await scene(t);
    switches(t, true);
    const { router } = mount(t, ROUTES, `/o/${t.org}/w/${t.wg}/pulls?state=conflict#list`);
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${t.org}/pulls`));
    expect([router.state.location.search, router.state.location.hash]).toEqual([`?state=conflict&wg=${t.wg}`, '#list']);
    cleanup();
    // the default workgroup's addresses lead to its own, query and fragment kept
    const cases: [string, string, string][] = [
      [`/o/${t.org}/pulls/all?state=untold`, `/w/${t.wg}/pulls/all`, 'pulls.all'],
      [`/o/${t.org}/w/${t.wg}/pulls/all?person=mine&state=untold`, `/w/${t.wg}/pulls/all`, 'pulls.all'],
      [`/o/${t.org}/pulls/people`, `/w/${t.wg}/pulls/people`, 'pulls.people'],
      [`/o/${t.org}/pulls/obligations#q=app`, `/w/${t.wg}/pulls/obligations`, 'pulls.obligations'],
      [`/o/${t.org}/pulls/repos?person=mine`, '/pulls/repos', 'open-pulls.all'],
    ];
    for (const [from, path, list] of cases) {
      const { router: at } = mount(t, ROUTES, from);
      expect(await screen.findByTestId(list), from).toHaveAttribute('data-calm-page', 'full-list');
      expect(at.state.location.pathname).toBe(`/o/${t.org}${path}`);
      expect(at.state.location.search, from).toBe(from.includes('?') ? from.slice(from.indexOf('?')) : '');
      cleanup();
    }
    // the former page of one repository is the list of every open pull request with that repository as its filter
    const { router: repo } = mount(t, ROUTES, `/o/${t.org}/pulls/repos/example-org/r1`);
    expect(await screen.findByTestId('pulls.open')).toHaveAttribute('data-calm-page', 'full-list');
    expect(repo.state.location.pathname).toBe(`/o/${t.org}/pulls/open`);
    expect(new URLSearchParams(repo.state.location.search).get('orepo')).toBe('example-org/r1');
  });
});

describe('the lists of the one page with more than ten entries', () => {
  /** The hub with `size` links in both lists of the workgroup and as many persons: the first ones of a read, the
   *  number of all, and a cursor while more follow. */
  async function many(t: TaskWorld, size: number) {
    await scene(t);
    const items: Record<string, unknown>[] = [];
    for (let number = 1; number <= size; number += 1)
      items.push({ ...(await sealedRow(t, { task: TASK, ref: { repo: 'Org/App', number } })), person_id: t.me.id });
    const persons = Array.from({ length: size }, (_, index) => ({
      person_id: `0190f000-0000-7000-8000-${String(index + 1).padStart(12, '0')}`,
      count: 1,
    }));
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, (_body, target) => {
      const query = queryIn(target);
      const from = Number(query.get('cursor') ?? 0);
      const to = from + Number(query.get('limit'));
      const page = {
        items: items.slice(from, to),
        next_cursor: to < size ? String(to) : null,
        ...(query.has('total') && { total: size }),
      };
      if (query.get('state') === 'obligation') return page;
      const people = query.has('people') ? persons.slice(0, Number(query.get('people'))) : persons;
      return {
        ...page,
        counts: { open: size, conflict: 0, untold: 0, waiting: 0, stale: 0 },
        stale_people: [],
        open_people: query.has('people') ? people.map((entry) => ({ ...entry, stale: 0 })) : people,
        ...(query.has('people') && { open_people_total: size }),
      };
    });
  }

  it('shows ten of each and one link with the total, which keeps the filters, and reads no further page', async () => {
    const t = await taskWorld();
    await many(t, 12);
    switches(t, true);
    mount(t, ROUTES, `/o/${t.org}/pulls?person=all&state=untold&sort=oldest`);
    for (const [list, path, filters] of [
      ['pulls.all', 'all', { person: 'all', state: 'untold', sort: 'oldest' }],
      ['pulls.obligations', 'obligations', { person: 'all' }],
    ] as const) {
      const section = await screen.findByTestId(list);
      await waitFor(() => expect(within(section).getAllByTestId('pulls.item')).toHaveLength(10));
      const all = within(section).getByTestId(`${list}.overview.show-all`);
      expect(all).toHaveTextContent('Show all 12');
      const address = new URL(all.getAttribute('href')!, 'https://hub.example');
      expect(address.pathname).toBe(`/o/${t.org}/w/${t.wg}/pulls/${path}`);
      expect(Object.fromEntries(address.searchParams)).toEqual(filters);
    }
    await waitFor(() => expect(screen.getAllByTestId('pulls.one.person')).toHaveLength(10));
    expect(screen.getByTestId('pulls.one.people.overview.show-all')).toHaveTextContent('Show all 12');
    expect(screen.getByTestId('pulls.one.people.overview.show-all')).toHaveAttribute(
      'href',
      `/o/${t.org}/w/${t.wg}/pulls/people`,
    );
    const queries = linkReads(t).map((call) => queryIn(call.target));
    expect(queries.filter((query) => Number(query.get('limit')) > 10 || query.has('cursor'))).toEqual([]);
    expect(peopleAsked(t)).toEqual(['10']);
  }, 30_000);

  it('leads to the search of each list however short it is, and an old address with a search goes on there', async () => {
    const t = await taskWorld();
    await scene(t);
    switches(t, true);
    mount(t, ROUTES, `/o/${t.org}/pulls?person=all&state=untold`);
    const open = await screen.findByTestId('pulls.all.search.open');
    expect(open).toHaveTextContent('Search pull requests');
    expect(screen.queryByTestId('pulls.all.overview.show-all')).toBeNull();
    expect(open).toHaveAttribute('href', `/o/${t.org}/w/${t.wg}/pulls/all?state=untold&person=all`);
    expect(screen.getByTestId('pulls.obligations.search.open')).toHaveAttribute(
      'href',
      `/o/${t.org}/w/${t.wg}/pulls/obligations?person=all`,
    );
    cleanup();
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls?person=all&state=untold&sort=newest#q=lib`);
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${t.org}/w/${t.wg}/pulls/all`));
    const { search, hash } = router.state.location;
    expect(Object.fromEntries(new URLSearchParams(search))).toEqual({ person: 'all', state: 'untold', sort: 'newest' });
    expect(hash).toBe('#q=lib');
    expect(await screen.findByTestId('calm.filter.search')).toHaveValue('lib');
  });

  it('leads an address with a search in the merged ones to their list page', async () => {
    const t = await taskWorld();
    await scene(t);
    act(() =>
      t.store.update('config', (config) => ({
        ...config,
        config: { ...config.config, features: { pulls_one_page: true, pulls_age_filter: true } } as never,
      })),
    );
    const from = `/o/${t.org}/pulls?wg=${t.wg}&person=all&age=all&state=untold&sort=newest#obligations&q=lib`;
    const { router } = mount(t, ROUTES, from);
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${t.org}/w/${t.wg}/pulls/obligations`));
    // the filters and the order are those of the open list only
    const { search, hash } = router.state.location;
    expect(Object.fromEntries(new URLSearchParams(search))).toEqual({ person: 'all', age: 'all' });
    expect(hash).toBe('#q=lib');
    expect(await screen.findByTestId('calm.filter.search')).toHaveValue('lib');
  });

  it('asks for no more than ten persons with every order and filter of the linked list', async () => {
    const t = await taskWorld();
    await many(t, 12);
    switches(t, true);
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls?person=all`);
    await screen.findByTestId('pulls.all.sort');
    // the choices of the address and what the hub is asked for them
    for (const [choices, name, value] of [
      ['person=all&sort=newest', 'sort', 'newest'],
      ['person=all&sort=oldest', 'sort', 'oldest'],
      ['person=all&state=conflict', 'kept', 'conflict'],
      ['person=all&auto=waiting', 'auto', 'waiting'],
      [`person=${t.me.id}`, 'person', t.me.id],
    ] as const) {
      await act(() => router.navigate(`/o/${t.org}/pulls?${choices}`));
      const asked = () =>
        linkReads(t)
          .map((call) => queryIn(call.target))
          .filter((query) => query.get('state') === 'open' && query.get(name) === value);
      await waitFor(() => expect(asked().length).toBeGreaterThan(0));
    }
    expect(peopleAsked(t)).toEqual(['10']);
  }, 30_000);

  it('asks for one person on the list page, which shows no numbers per person, and keeps the total beside a search', async () => {
    const t = await taskWorld();
    await many(t, 12);
    switches(t, true);
    mount(t, ROUTES, `/o/${t.org}/w/${t.wg}/pulls/all?state=untold&sort=oldest`);
    expect(await screen.findByTestId('pulls.all.total')).toHaveTextContent(/^12 in total$/);
    expect(peopleAsked(t)).toEqual(['1']);
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'App#12' } });
    await waitFor(() => expect(screen.getAllByTestId('pulls.item')).toHaveLength(1));
    expect(screen.getByTestId('pulls.all.total')).toHaveTextContent(/^12 in total$/);
    expect(screen.queryByTestId('pulls.all.count')).toBeNull();
  }, 30_000);

  it('asks the hub for the merged ones in the order of the address and reads no page for it', async () => {
    const t = await taskWorld();
    await scene(t);
    const items = await Promise.all(
      [3, 2, 1].map(async (number) => ({
        ...(await sealedRow(t, { task: TASK, ref: { repo: 'Org/App', number }, outcome: 'merged' })),
        person_id: t.me.id,
        created_at: `2026-11-2${number}T12:00:00.000Z`,
      })),
    );
    // two on the first page, one on the next, in the order the request names
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, (_body, target) => {
      const query = queryIn(target);
      const rows = query.get('sort') === 'oldest' ? [...items].reverse() : items;
      const further = query.has('cursor');
      return { items: further ? rows.slice(2) : rows.slice(0, 2), next_cursor: further ? null : 'c1', total: 3 };
    });
    switches(t, true);
    const { router } = mount(t, ROUTES, `/o/${t.org}/w/${t.wg}/pulls/obligations`);
    const order = () => screen.queryAllByTestId('pulls.item').map((item) => item.dataset.pull);
    const asked = () =>
      linkReads(t).map((call) => [queryIn(call.target).get('sort'), queryIn(call.target).get('cursor')]);
    const sort = await screen.findByTestId('pulls.obligations.sort');
    expect(within(sort).getAllByRole('option')).toHaveLength(2);
    await waitFor(() => expect(order()).toEqual(['Org/App#3', 'Org/App#2']));
    fireEvent.change(sort, { target: { value: 'oldest' } });
    await waitFor(() => expect(router.state.location.search).toBe('?sort=oldest'));
    await waitFor(() => expect(order()).toEqual(['Org/App#1', 'Org/App#2']));
    expect(asked()).toEqual([
      ['newest', null],
      ['oldest', null],
    ]);
    // further rows come while scrolling, in the same order
    await waitFor(() => readOn('pulls.obligations.rows'));
    await waitFor(() => expect(order()).toEqual(['Org/App#1', 'Org/App#2', 'Org/App#3']));
    expect(asked()).toHaveLength(3);
    expect(asked()[2]).toEqual(['oldest', 'c1']);
  });

  it('shows ten entries without a link when there are no more', async () => {
    const t = await taskWorld();
    await many(t, 10);
    switches(t, true);
    mount(t, ROUTES, `/o/${t.org}/pulls?person=all`);
    for (const list of ['pulls.all', 'pulls.obligations']) {
      const section = await screen.findByTestId(list);
      await waitFor(() => expect(within(section).getAllByTestId('pulls.item')).toHaveLength(10));
      expect(within(section).queryByTestId(`${list}.overview.show-all`)).toBeNull();
    }
  }, 30_000);

  it('writes the order of the linked list into the address and asks the hub for it', async () => {
    const t = await taskWorld();
    await scene(t);
    switches(t, true);
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls?person=all`);
    fireEvent.change(await screen.findByTestId('pulls.all.sort'), { target: { value: 'need' } });
    await waitFor(() => expect(router.state.location.search).toBe('?person=all&sort=need'));
    await waitFor(() => expect(queryIn(linkReads(t).at(-1)!.target).get('sort')).toBe('need'));
    // the first order leaves the address as it is: the newest first, as every list of pull requests
    fireEvent.change(screen.getByTestId('pulls.all.sort'), { target: { value: 'newest' } });
    await waitFor(() => expect(router.state.location.search).toBe('?person=all'));
  });
});

describe('the states of the one page', () => {
  it('says what it cannot show: a workgroup not found, no breakdown, and a failed read', async () => {
    const t = await taskWorld();
    await scene(t);
    switches(t, true);
    mount(t, ROUTES, `/o/${t.org}/pulls?wg=0190f000-0000-7000-8000-0000000000ff`);
    expect(await screen.findByTestId('pulls.not-found')).toBeInTheDocument();
    // the repositories stand without the workgroup
    await waitFor(() => expect(screen.getAllByTestId('open-pulls.table.row')).toHaveLength(10));
    cleanup();
    // a hub without the breakdown per person, and a list whose read fails once
    const row = await sealedRow(t, { task: TASK, ref: A });
    let fail = true;
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, (_body, target) => {
      if (target.includes('state=obligation')) return { items: [], next_cursor: null, total: 0 };
      if (fail) throw new Error('down');
      return {
        items: [row],
        next_cursor: null,
        total: 1,
        counts: { open: 1, conflict: 0, untold: 0, waiting: 0, stale: 0 },
      };
    });
    mount(t, ROUTES, `/o/${t.org}/pulls?person=all`);
    const list = await screen.findByTestId('pulls.all');
    expect(await within(list).findByTestId('pulls.error.list')).toBeInTheDocument();
    expect(within(list).queryByTestId('pulls.item')).toBeNull();
    fail = false;
    fireEvent.click(within(list).getByTestId('pulls.reload'));
    await waitFor(() => expect(within(list).getAllByTestId('pulls.item')).toHaveLength(1));
    expect(within(list).queryByTestId('pulls.error.list')).toBeNull();
    // without the hub's numbers per person the select of the filter stands alone, and its (i) with it
    expect(screen.queryByTestId('pulls.one.people')).toBeNull();
    expect(screen.getByTestId('open-pulls.person.info')).toBeInTheDocument();
  });

  it('reads the lists on the screen again after a change of a link person', async () => {
    const t = await taskWorld();
    await scene(t);
    const search = linkSearch({ person: t.me.id, limit: 10 });
    await loadQuery(t.context, t.org, t.wg, search);
    const key = queryKey(t.wg, search);
    const [first] = linkList(t.store.getState().pulls, key).ids;
    const link = t.store.getState().pulls.links[first!]!;
    t.client.on(`PUT /v1/workgroups/${t.wg}/pr-links/1/${link.tag}/assignee`, () => ({ assignee_id: null }));
    // the hub no longer lists the link for the person
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => NONE);
    const forget = watchQuery(t.store, t.wg, () => loadQuery(t.context, t.org, t.wg, search));
    const before = linkReads(t).length;
    await setAssignee(t.context, t.org, link, null);
    // the workgroup's own list is not loaded: its figures are not read
    const reads = linkReads(t).slice(before);
    expect(reads.map((call) => queryIn(call.target).get('person'))).toEqual([t.me.id]);
    expect(linkList(t.store.getState().pulls, key).ids).toEqual([]);
    // a list that left the screen is read no more
    forget();
    await setAssignee(t.context, t.org, link, null);
    expect(linkReads(t)).toHaveLength(before + 1);
  });
});

describe('the remaining states', () => {
  it('reads the figures of every person, keeps them after a failure and drops an overtaken answer', async () => {
    const t = await taskWorld();
    await scene(t);
    const search = linkSearch({ people: 10, limit: 1 });
    const read = () => loadQuery(t.context, t.org, t.wg, search, 'first', false);
    await read();
    const figures = () => linkList(t.store.getState().pulls, queryKey(t.wg, search));
    expect(figures().openPeople).toEqual([{ person: t.me.id, count: 2, stale: 1 }]);
    // the figures list holds no row of its own
    expect(figures().ids).toEqual([]);
    // a failed read marks the list and keeps the figures it had
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => {
      throw new HubError('unavailable', 503);
    });
    await read();
    expect([figures().status, figures().code, figures().openPeople?.length]).toEqual(['error', 'unavailable', 1]);
    // an answer a newer read overtook writes nothing, also not its failure
    const answers: ((value: unknown) => void)[] = [];
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => new Promise((resolve) => answers.push(resolve)));
    const older = read();
    const newer = read();
    const empty = { open: 0, conflict: 0, untold: 0, waiting: 0, stale: 0 };
    answers[1]!({ items: [], next_cursor: null, counts: empty, stale_people: [], open_people: [] });
    await newer;
    answers[0]!({ items: [], next_cursor: null, counts: { ...empty, open: 9 }, stale_people: [], open_people: [] });
    await older;
    expect(figures().counts?.open).toBe(0);
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => new Promise((_resolve, reject) => answers.push(reject)));
    const failing = read();
    const winning = read();
    answers[3]!(new HubError('unavailable', 503));
    await winning;
    answers[2]!(new HubError('unavailable', 503));
    await failing;
    expect(figures().counts?.open).toBe(0);
  });

  it('refuses an answer whose open pull requests per person are out of form', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({
      items: [],
      next_cursor: null,
      counts: { open: 1, conflict: 0, untold: 0, waiting: 0, stale: 0 },
      stale_people: [],
      open_people: [{ person_id: 'not-a-user', count: 1 }],
    }));
    await loadLinks(t.context, t.org, t.wg, null);
    expect(linkList(t.store.getState().pulls, listKey(t.wg, null))).toMatchObject({
      status: 'error',
      code: 'unavailable',
    });
  });

  it('says that nobody has an open pull request, and shows a failed read of the merged ones above their rows', async () => {
    const t = await taskWorld();
    await scene(t);
    const owed = { ...(await sealedRow(t, { task: TASK, ref: B, outcome: 'merged' })), person_id: t.me.id };
    let failOwed = false;
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, (_body, target) => {
      if (target.includes('state=obligation')) {
        if (failOwed) throw new HubError('unavailable', 503);
        return { items: [owed], next_cursor: null, total: 1 };
      }
      return NONE;
    });
    switches(t, true);
    mount(t, ROUTES, `/o/${t.org}/pulls?person=all`);
    expect(await screen.findByTestId('pulls.people.empty')).toHaveTextContent('No open pull request');
    await waitFor(() =>
      expect(within(screen.getByTestId('pulls.obligations')).getAllByTestId('pulls.item')).toHaveLength(1),
    );
    failOwed = true;
    await act(() => rereadQueries(t.store, t.wg));
    const obligations = screen.getByTestId('pulls.obligations');
    expect(within(obligations).getByTestId('pulls.error.list')).toHaveAttribute('data-code', 'unavailable');
    expect(within(obligations).getAllByTestId('pulls.item')).toHaveLength(1);
  });

  it('waits for the default workgroup before it leads there, and scrolls only for an address opened', async () => {
    const t = await taskWorld();
    await scene(t);
    switches(t, true);
    // an organization whose log the browser holds not: the default workgroup is not known yet
    mount(t, ROUTES, `/o/0190f000-0000-7000-8000-0000000000aa/pulls/all`);
    expect(screen.getByTestId('pulls.redirecting')).toBeInTheDocument();
    cleanup();
    const scrolled: string[] = [];
    const before = Element.prototype.scrollIntoView;
    Element.prototype.scrollIntoView = function (this: Element) {
      scrolled.push(this.id);
    };
    try {
      const { router } = mount(t, ROUTES, `/o/${t.org}/pulls#list`);
      await waitFor(() => expect(scrolled).toEqual(['list']));
      // a filter or search written into the address in place scrolls nothing
      await act(() => router.navigate(`/o/${t.org}/pulls#list&q=app`, { replace: true }));
      await act(() => router.navigate(`/o/${t.org}/pulls?age=stale#list&q=app`, { replace: true }));
      expect(scrolled).toEqual(['list']);
      // an address the person opens shows its section
      await act(() => router.navigate(`/o/${t.org}/pulls#repos`));
      await waitFor(() => expect(scrolled).toEqual(['list', 'repos']));
      // the numbers per person below the chart, in place and also before the hub's numbers are read
      await act(() => router.navigate(`/o/${t.org}/pulls?person=all#people`));
      await waitFor(() => expect(scrolled).toEqual(['list', 'repos', 'people']));
      cleanup();
      t.store.update('pulls', (pulls) => ({ ...pulls, lists: {} }));
      t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => new Promise(() => undefined));
      mount(t, ROUTES, `/o/${t.org}/pulls?person=all#people`);
      await waitFor(() => expect(scrolled).toEqual(['list', 'repos', 'people', 'people']));
      expect(screen.queryByTestId('pulls.one.people')).toBeNull();
    } finally {
      Element.prototype.scrollIntoView = before;
    }
  });
});

describe('the rest of the one page', () => {
  it('waits for the user, names counts it has not and a setting without a repository', async () => {
    const t = await taskWorld();
    await scene(t);
    switches(t, true);
    act(() => t.store.update('me', (me) => ({ ...me, userId: null })));
    mount(t, ROUTES, `/o/${t.org}/pulls`);
    expect(await screen.findByTestId('pulls.screen.loading')).toBeInTheDocument();
    cleanup();
    const s = await taskWorld();
    await scene(s);
    switches(s, true);
    s.client.on(`GET /v1/orgs/${s.org}/pulls/open-counts`, () => ({
      repos: [{ repo: 'example-org/unread', open: null }],
      repos_total: 1,
      total: null,
      uncounted: 1,
      counted_at: null,
    }));
    mount(s, ROUTES, `/o/${s.org}/pulls`);
    expect(await screen.findByTestId('open-pulls.overview.figure.total')).toHaveTextContent('–');
    expect(screen.getByTestId('open-pulls.overview.figure.uncounted').querySelector('[data-tone]')).toHaveAttribute(
      'data-tone',
      'warn',
    );
    cleanup();
    s.client.on(`GET /v1/orgs/${s.org}/pulls/open-counts`, () => ({
      repos: [],
      repos_total: 0,
      total: null,
      uncounted: 0,
      counted_at: null,
    }));
    mount(s, ROUTES, `/o/${s.org}/pulls`);
    expect(await screen.findByTestId('open-pulls.empty')).toBeInTheDocument();
  });

  it('names a person without old pull requests in the neutral tone, and orders the list by the address', async () => {
    const t = await taskWorld();
    await scene(t);
    const other = '0190f000-0000-7000-8000-0000000000e1';
    const old = { ...(await sealedRow(t, { task: TASK, ref: A })), stale: true, person_id: t.me.id };
    const young = { ...(await sealedRow(t, { task: TASK, ref: B })), stale: false, person_id: other };
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, (_body, target) =>
      target.includes('state=obligation')
        ? { items: [], next_cursor: null, total: 0 }
        : {
            // the hub orders
            items: queryIn(target).get('sort') === 'oldest' ? [old, young] : [young, old],
            next_cursor: null,
            total: 2,
            counts: { open: 2, conflict: 0, untold: 0, waiting: 2, stale: 1 },
            stale_people: [{ person_id: t.me.id, count: 1 }],
            open_people: [
              { person_id: t.me.id, count: 1, stale: 1 },
              { person_id: other, count: 1, stale: 0 },
            ],
            open_people_total: 2,
          },
    );
    switches(t, true);
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls?person=all&sort=oldest`);
    await waitFor(() => expect(screen.getAllByTestId('pulls.one.person')).toHaveLength(2));
    const row = screen
      .getAllByTestId('pulls.one.person')[1]!
      .closest<HTMLElement>('[data-testid="pulls.one.people.table.row"]')!;
    expect(within(row).getByTestId('pulls.one.person.stale')).toHaveAttribute('data-tone', 'neutral');
    expect(within(row).getByTestId('pulls.one.person.stale')).toHaveTextContent(/^older than 24 h 0$/);
    const order = () =>
      within(screen.getByTestId('pulls.all'))
        .getAllByTestId('pulls.item')
        .map((item) => item.dataset.pull);
    await waitFor(() => expect(order()).toEqual(['Org/App#7', 'Org/Lib#8']));
    await act(() => router.navigate(`/o/${t.org}/pulls?person=all&sort=newest`, { replace: true }));
    await waitFor(() => expect(order()).toEqual(['Org/Lib#8', 'Org/App#7']));
  });

  it('shows the workgroups as tabs that keep the person, and waits for the key of a workgroup', async () => {
    const t = await taskWorld();
    const one = await idOf('wg one page');
    await t.world.batch(t.ada, [{ type: 'wg_create', wg: one, epoch: 1 }]);
    setLog(t.store, t.org, t.world.log!);
    addKeys(t.store, t.org, t.world.held.get(t.me.id)!);
    await scene(t);
    t.client.on(`GET /v1/workgroups/${one}/pr-links`, () => ({ items: [], next_cursor: null }));
    switches(t, true);
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls?person=mine`);
    const tabs = await screen.findAllByTestId('pulls.level');
    expect(tabs.map((tab) => tab.dataset.wg)).toEqual([t.wg, one]);
    fireEvent.click(tabs[1]!);
    await waitFor(() => expect(router.state.location.search).toBe(`?person=mine&wg=${one}`));
    expect(await screen.findByTestId('pulls.screen')).toHaveAttribute('data-wg', one);
    cleanup();
    // without the key of the workgroup's epoch nothing of it is read, and the page says that it is being unlocked
    const keys = t.store.getState().orgs.byId[t.org]!.keys;
    act(() => {
      t.store.update('orgs', (orgs) => ({
        ...orgs,
        byId: { ...orgs.byId, [t.org]: { ...orgs.byId[t.org]!, keys: new Map() } },
      }));
      setQueue(t.store, t.org, { running: null, waiting: 0, last: { name: 'catch-up', ok: true, code: null, at: 1 } });
    });
    const reads = linkReads(t).length;
    // with everyone chosen, so the numbers per person stand on the page and wait for the key as well
    mount(t, ROUTES, `/o/${t.org}/pulls?person=all`);
    expect(await screen.findByTestId('unlocking')).toBeInTheDocument();
    expect(screen.queryByTestId('pulls.all')).toBeNull();
    expect(linkReads(t).length).toBe(reads);
    act(() =>
      t.store.update('orgs', (orgs) => ({
        ...orgs,
        byId: { ...orgs.byId, [t.org]: { ...orgs.byId[t.org]!, keys } },
      })),
    );
  });
});

describe('the list pages of a workgroup (switch on)', () => {
  const page = (t: TaskWorld, name: string, query = '') => `/o/${t.org}/w/${t.wg}/pulls/${name}${query}`;

  /** Lets the organization know the names of `people`: a verified `member.profile` of each. */
  function named(t: TaskWorld, people: Readonly<Record<string, string>>) {
    const entries = Object.entries(people).map(([user, name], index) => {
      const at = '2026-12-18T09:00:00.000Z';
      const header = { id: `p${index}`, kind: 'member.profile', ref: user, author: user, ts: at };
      return {
        org: t.org,
        scopeId: t.org,
        scopeSeq: index + 1,
        receivedAt: null,
        event: { header },
        status: 'verified',
        code: null,
        header,
        body: { display_name: name },
      } as EventEntry;
    });
    act(() => putEvents(t.store, t.org, entries));
  }

  it('leads to the same list of another workgroup with the chosen person', async () => {
    const t = await taskWorld();
    const one = await idOf('wg one page');
    await t.world.batch(t.ada, [{ type: 'wg_create', wg: one, epoch: 1 }]);
    setLog(t.store, t.org, t.world.log!);
    addKeys(t.store, t.org, t.world.held.get(t.me.id)!);
    await scene(t);
    switches(t, true);
    for (const name of ['all', 'people', 'obligations']) {
      mount(t, ROUTES, page(t, name, '?person=mine'));
      const tabs = await screen.findAllByTestId('pulls.level');
      expect(tabs.map((tab) => tab.getAttribute('href'))).toEqual([
        `/o/${t.org}/w/${t.wg}/pulls/${name}?person=mine`,
        `/o/${t.org}/w/${one}/pulls/${name}?person=mine`,
      ]);
      cleanup();
    }
  });

  it('shows the total exactly as the hub stored it, none for null, and a failed further page above the rows', async () => {
    const t = await taskWorld();
    await scene(t);
    const first = { ...(await sealedRow(t, { task: TASK, ref: A })), person_id: t.me.id };
    const second = { ...(await sealedRow(t, { task: TASK, ref: B })), person_id: t.me.id };
    let fail = true;
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, (_body, target) => {
      if (!queryIn(target).has('cursor')) return { items: [first], next_cursor: 'c1', total: 10_001 };
      if (fail) throw new HubError('unavailable', 503);
      return { items: [second], next_cursor: null };
    });
    switches(t, true);
    mount(t, ROUTES, page(t, 'all'));
    // the hub's number stands also against the one row the list holds
    expect(await screen.findByTestId('pulls.all.total')).toHaveTextContent(/^10,001 in total$/);
    expect(screen.getByTestId('pulls.all.total')).toHaveAttribute('data-total', '10001');
    expect(screen.queryByTestId('pulls.all.count')).toBeNull();
    expect(screen.queryByTestId('pulls.error.list')).toBeNull();
    readOn('pulls.all.rows');
    const error = await within(screen.getByTestId('pulls.all.intro')).findByTestId('pulls.error.list');
    expect(error).toHaveAttribute('data-code', 'unavailable');
    expect(screen.getAllByTestId('pulls.item')).toHaveLength(1);
    fail = false;
    readOn('pulls.all.rows');
    await waitFor(() => expect(screen.getAllByTestId('pulls.item')).toHaveLength(2));
    expect(screen.queryByTestId('pulls.error.list')).toBeNull();
    cleanup();
    // two filters at once: the hub stores no total for them and the page shows no number
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [first], next_cursor: null }));
    mount(t, ROUTES, page(t, 'all', '?state=conflict&auto=waiting'));
    await waitFor(() => expect(screen.getAllByTestId('pulls.item')).toHaveLength(1));
    expect(screen.queryByTestId('pulls.all.total')).toBeNull();
    expect(screen.queryByTestId('pulls.all.count')).toBeNull();
  });

  it('names how many links have an unknown state, and lists them apart with the reason of each', async () => {
    const t = await taskWorld();
    await scene(t);
    const open = {
      ...(await sealedRow(t, { task: TASK, ref: A })),
      person_id: t.me.id,
      state: 'open',
      state_reason: null,
      opened_at: '2026-12-20T08:00:00.000Z',
      opened_known: true,
    };
    const lost = {
      ...(await sealedRow(t, { task: TASK, ref: B })),
      person_id: t.me.id,
      state: 'unknown',
      state_reason: 'not_core',
      opened_at: null,
    };
    const figures = { open: 1, conflict: 0, untold: 0, waiting: 0, stale: 0 };
    const reasons = { not_core: 60, not_tied: 5, not_read_yet: 3, read_failed: 1 };
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, (_body, target) =>
      queryIn(target).get('state') === 'unknown'
        ? { items: [lost], next_cursor: null, total: queryIn(target).has('reason') ? 60 : 69 }
        : {
            items: [open],
            next_cursor: null,
            total: 1,
            counts: { ...figures, unknown: 69, unknown_reasons: reasons, obligation: 0 },
          },
    );
    switches(t, true);
    const { router } = mount(t, ROUTES, page(t, 'all', '?person=mine'));
    // the open list holds the open one, says so without a merge state, and names the number of the others
    const row = await screen.findByTestId('pulls.item');
    expect(row).toHaveAttribute('data-state', 'open');
    expect(within(row).getByTestId('pulls.state')).not.toHaveClass('sr-only');
    expect(within(row).getByTestId('pulls.age')).toHaveAttribute('data-at', '2026-12-20T08:00:00.000Z');
    const link = screen.getByTestId('pulls.unknown.link');
    expect(link).toHaveTextContent('State unknown, not in this list: 69');
    fireEvent.click(link);
    await waitFor(() => expect(screen.getByTestId('pulls.item')).toHaveAttribute('data-state', 'unknown'));
    const at = router.state.location;
    expect(at.pathname).toBe(page(t, 'all'));
    expect(Object.fromEntries(new URLSearchParams(at.search))).toEqual({ person: 'mine', held: 'unknown' });
    const asked = () => Object.fromEntries(queryIn(linkReads(t).at(-1)!.target));
    expect(asked()).toMatchObject({ state: 'unknown', person: t.me.id, sort: 'newest', total: 'true' });
    // the hub's total and the reason of the row in words; the row reads nothing by itself
    expect(screen.getByTestId('pulls.all.total')).toHaveTextContent(/^69 in total$/);
    expect(screen.getByTestId('pulls.unknown-reason')).toHaveTextContent('The hub does not read this repository');
    expect(screen.getByTestId('pulls.unknown-reason')).toHaveAttribute('data-reason', 'not_core');
    expect(screen.queryByTestId('pulls.unknown.link')).toBeNull();
    expect(explained('pulls.all.info')).toContain('They count in no figure of open pull requests');
    expect(within(screen.getByTestId('pulls.all.sort')).getAllByRole('option')).toHaveLength(2);
    // the filter "Why" is the hub's
    await act(() => router.navigate(page(t, 'all', '?person=all&held=unknown&reason=not_core')));
    await waitFor(() => expect(asked()).toMatchObject({ state: 'unknown', reason: 'not_core' }));
    await waitFor(() => expect(screen.getByTestId('pulls.all.total')).toHaveTextContent(/^60 in total$/));
    // a reason the filter does not know is never asked for
    await act(() => router.navigate(page(t, 'all', '?person=all&held=unknown&reason=gone')));
    await waitFor(() => expect(screen.getByTestId('pulls.all.total')).toHaveTextContent(/^69 in total$/));
    expect(linkReads(t).some((call) => call.target.includes('gone'))).toBe(false);
  });

  it('says the reason of an unknown state once, and "Opened" only where the hub knows the opening', async () => {
    const t = await taskWorld();
    await scene(t);
    const lost = { person_id: t.me.id, state: 'unknown', opened_at: null };
    const merge = {
      setting: 'on',
      conditions: null,
      effective: true,
      state: 'waiting',
      refusals: 0,
      updated_at: '2026-12-20T10:00:00.000Z',
    };
    const same = {
      ...(await sealedRow(t, { task: TASK, ref: A, linkedBy: t.me.id })),
      ...lost,
      state_reason: 'not_tied',
      auto_merge: { ...merge, reason: 'not_tied' },
    };
    const other = {
      ...(await sealedRow(t, { task: TASK, ref: B, linkedBy: t.me.id })),
      ...lost,
      state_reason: 'not_tied',
      auto_merge: { ...merge, reason: 'checks' },
    };
    // the hub answers the link's own time where it holds no opening, and says so
    const items = [
      { ...same, opened_at: same.created_at, opened_known: false },
      { ...other, opened_at: '2026-12-01T08:00:00.000Z', opened_known: true },
    ];
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items, next_cursor: null, total: 2 }));
    switches(t, true);
    mount(t, ROUTES, page(t, 'all', '?person=all&held=unknown'));
    await waitFor(() => expect(screen.getAllByTestId('pulls.item')).toHaveLength(2));
    const [first, second] = screen.getAllByTestId('pulls.item');
    expect(within(first!).getByTestId('pulls.auto-merge')).toHaveTextContent(/^Auto-merge: waiting$/);
    expect(within(second!).getByTestId('pulls.auto-merge')).toHaveTextContent('Auto-merge: waiting –');
    expect(within(first!).getByTestId('pulls.age')).toHaveTextContent(/^Linked/);
    expect(within(second!).getByTestId('pulls.age')).toHaveAttribute('data-kind', 'opened');
  });

  it('takes "Opened" from the hub alone, never from equal times or from who made the link', async () => {
    const t = await taskWorld();
    await scene(t);
    // in a list by state the hub answers GitHub's opening as `created_at` too
    const at = '2026-12-01T08:00:00.000Z';
    const held = { person_id: t.me.id, state: 'open', state_reason: null, created_at: at, opened_at: at };
    const person = { ...(await sealedRow(t, { task: TASK, ref: A, linkedBy: t.me.id })), ...held };
    const session = { ...(await sealedRow(t, { task: TASK, ref: B })), ...held };
    const older = { ...(await sealedRow(t, { task: TASK, ref: { repo: 'Org/App', number: 99 } })), ...held };
    const items = [
      { ...person, opened_known: true },
      { ...session, opened_known: false },
      // a hub from before the field says nothing of it
      older,
    ];
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items, next_cursor: null, total: 3 }));
    switches(t, true);
    mount(t, ROUTES, page(t, 'all', '?person=all'));
    await waitFor(() => expect(screen.getAllByTestId('pulls.item')).toHaveLength(3));
    const ages = screen.getAllByTestId('pulls.age');
    expect(ages.map((age) => [age.dataset.kind, age.dataset.at])).toEqual([
      ['opened', at],
      ['linked', at],
      ['linked', at],
    ]);
    expect(ages[0]).toHaveTextContent(/^Opened/);
  });

  it('never finds a link without details by the search', async () => {
    const t = await taskWorld();
    await scene(t);
    const open = { ...(await sealedRow(t, { task: TASK, ref: A })), person_id: t.me.id };
    // a link of an older runner: the hub holds no body of it
    const legacy = { ...(await sealedRow(t, { task: TASK, ref: B })), sealed: null, person_id: t.me.id };
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({
      items: [open, legacy],
      next_cursor: null,
      total: 2,
    }));
    switches(t, true);
    mount(t, ROUTES, page(t, 'all'));
    await waitFor(() => expect(screen.getAllByTestId('pulls.item')).toHaveLength(2));
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'Org/' } });
    await waitFor(() => expect(screen.getAllByTestId('pulls.item')).toHaveLength(1));
    expect(screen.getAllByTestId('pulls.item').map((item) => item.dataset.pull)).toEqual(['Org/App#7']);
    expect(screen.queryByTestId('pulls.all.count')).toBeNull();
  });

  it('reads nothing of a workgroup that is being unlocked, and says so on every list', async () => {
    const t = await taskWorld();
    await scene(t);
    switches(t, true);
    act(() => {
      t.store.update('orgs', (orgs) => ({
        ...orgs,
        byId: { ...orgs.byId, [t.org]: { ...orgs.byId[t.org]!, keys: new Map() } },
      }));
      setQueue(t.store, t.org, { running: null, waiting: 0, last: { name: 'catch-up', ok: true, code: null, at: 1 } });
    });
    for (const name of ['all', 'people', 'obligations']) {
      mount(t, ROUTES, page(t, name));
      expect(await screen.findByTestId(`pulls.${name}.title`), name).toBeInTheDocument();
      expect(screen.getByTestId('unlocking'), name).toBeInTheDocument();
      expect(screen.queryByTestId(`pulls.${name}.count`), name).toBeNull();
      cleanup();
    }
    expect(linkReads(t)).toEqual([]);
  });

  it('shows the open and the old ones of every person, in the order of the hub only', async () => {
    const t = await taskWorld();
    // `t.ada` is the signed-in user of this world, and the hub names each person once
    const other = await idOf('colleague');
    await scene(t);
    named(t, { [t.me.id]: 'Zora', [other]: 'Anna' });
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({
      ...NONE,
      counts: { open: 3, conflict: 0, untold: 0, waiting: 0, stale: 1 },
      stale_people: [{ person_id: t.me.id, count: 1 }],
      open_people: [
        { person_id: t.me.id, count: 2 },
        { person_id: other, count: 1 },
      ],
    }));
    switches(t, true);
    mount(t, ROUTES, page(t, 'people'));
    await waitFor(() => expect(screen.getAllByTestId('pulls.people.row')).toHaveLength(2));
    const persons = () => screen.getAllByTestId('pulls.people.row').map((row) => row.dataset.person);
    expect(persons()).toEqual([t.me.id, other]);
    // the hub names the older ones only of the persons that have any: no zero of the client for the others
    const some = screen.getByTestId('pulls.people.stale');
    expect(some).toHaveTextContent(/^older than 24 h 1 · should be 0$/);
    expect(some).toHaveClass('text-red-800');
    expect(some.closest('[data-testid="pulls.people.row"]')).toHaveAttribute('data-person', t.me.id);
    // no order of the client's own: an address that asks for one by name shows the hub's
    expect(screen.queryByTestId('pulls.people.sort')).toBeNull();
    cleanup();
    mount(t, ROUTES, page(t, 'people', '?sort=name'));
    await waitFor(() => expect(screen.getAllByTestId('pulls.people.row')).toHaveLength(2));
    expect(persons()).toEqual([t.me.id, other]);
  });

  it('never says "no person" where the hub answers no numbers per person', async () => {
    const t = await taskWorld();
    await scene(t);
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [], next_cursor: null, total: 0 }));
    switches(t, true);
    mount(t, ROUTES, page(t, 'people'));
    expect(await screen.findByTestId('pulls.people.empty')).toHaveTextContent(
      'The breakdown by responsible person is not available here.',
    );
  });
});

describe('the previews of the linked pull requests', () => {
  it('resets the filters of the list, and leaves out a number the hub did not name', async () => {
    const t = await taskWorld();
    await scene(t);
    const link = { ...(await sealedRow(t, { task: TASK, ref: A })), person_id: t.me.id };
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({
      items: [link],
      next_cursor: 'c1',
      counts: { open: 1, conflict: 0, untold: 0, waiting: 0, stale: 0 },
      stale_people: [],
      open_people: [{ person_id: t.me.id, count: 1 }],
    }));
    switches(t, true);
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls?person=all&state=untold&auto=waiting`);
    const all = await screen.findByTestId('pulls.all.overview.show-all');
    expect(all).toHaveTextContent(/^Show all$/);
    expect(all).not.toHaveAttribute('data-total');
    // the persons stand without a link: nobody said that there are more
    expect(await screen.findByTestId('pulls.one.person')).toHaveAttribute('data-person', t.me.id);
    expect(screen.queryByTestId('pulls.one.people.overview.show-all')).toBeNull();
    const asked = () =>
      linkReads(t)
        .map((call) => queryIn(call.target))
        .filter((query) => query.get('state') === 'open' && query.get('limit') === '10')
        .map((query) => [query.get('kept'), query.get('auto')]);
    expect(asked()).toEqual([['untold', 'waiting']]);
    fireEvent.click(screen.getByTestId('pulls.all.filter.reset'));
    await waitFor(() => expect(router.state.location.search).toBe('?person=all'));
    await waitFor(() => expect(asked().at(-1)).toEqual([null, null]));
  });
});

describe('the pages of before (switch off)', () => {
  it('leads the list of every open pull request to the landing page, and keeps the landing page of a workgroup', async () => {
    const t = await taskWorld();
    await scene(t);
    switches(t, false);
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls/open`);
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${t.org}/pulls`));
    await waitFor(() => expect(screen.getAllByTestId('open-pulls.table.row')).toHaveLength(10));
    cleanup();
    const { router: landing } = mount(t, ROUTES, `/o/${t.org}/w/${t.wg}/pulls`);
    expect(await screen.findByTestId('pulls.screen')).toBeInTheDocument();
    expect(landing.state.location.pathname).toBe(`/o/${t.org}/w/${t.wg}/pulls`);
  });

  it('shows the workgroup page and the overview as before, and no list names a person', async () => {
    const t = await taskWorld();
    await scene(t);
    switches(t, false);
    expect(featureOn(t.store.getState().config.config, PULLS_ONE_PAGE)).toBe(false);
    const { router } = mount(t, ROUTES, `/o/${t.org}/w/${t.wg}/pulls/all?person=${t.me.id}`);
    await waitFor(() => expect(screen.getAllByTestId('pulls.item')).toHaveLength(2));
    expect(router.state.location.pathname).toBe(`/o/${t.org}/w/${t.wg}/pulls/all`);
    expect(screen.queryByTestId('pulls.one.title')).toBeNull();
    cleanup();
    mount(t, ROUTES, `/o/${t.org}/pulls`);
    await waitFor(() => expect(screen.getAllByTestId('open-pulls.table.row')).toHaveLength(10));
    expect(screen.getByTestId('open-pulls.overview.show-all')).toBeInTheDocument();
    expect(screen.queryByTestId('pulls.one.title')).toBeNull();
    expect(linkReads(t).every((call) => !call.target.includes('person='))).toBe(true);
    cleanup();
    // the sub-page of every repository stays, and a default workgroup's address waits for the organization's log
    const { router: repos } = mount(t, ROUTES, `/o/${t.org}/pulls/repos`);
    expect(await screen.findByTestId('open-pulls.all')).toBeInTheDocument();
    expect(repos.state.location.pathname).toBe(`/o/${t.org}/pulls/repos`);
    cleanup();
    mount(t, ROUTES, '/o/0190f000-0000-7000-8000-0000000000aa/pulls/people');
    expect(screen.getByTestId('pulls.redirecting')).toBeInTheDocument();
  });
});

describe('the addresses of the one page', () => {
  it('builds the address of a section and finds it again', () => {
    expect(onePageAddress('o 1', 'w', '?state=conflict', '#q=a', 'list')).toBe(
      '/o/o%201/pulls?state=conflict&wg=w#list&q=a',
    );
    expect(onePageAddress('o', null, '', '#people', 'repos')).toBe('/o/o/pulls#repos');
    expect(onePageAddress('o', 'w', '?wg=x', '', null)).toBe('/o/o/pulls?wg=w');
    expect(onePageAddress('o', null, '', '', null)).toBe('/o/o/pulls');
    expect(sectionOf('#list&q=a')).toBe('list');
    expect(sectionOf('#q=list')).toBeNull();
    expect(sectionOf('')).toBeNull();
  });
});
