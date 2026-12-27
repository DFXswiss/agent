// U-WEB-ui-one-pulls-page (ADR-1516 section 9, the owner's order of 2026-12-21; contracts/changes/PULLS-ONE-PAGE.md):
// the one complete page "Pull Requests" in jsdom against the core task world and a fake hub, with switches the tests
// set themselves (never the shipped value). On, `/o/:org/pulls` shows every view on one page - the per-repository
// table with every row, the workgroup's five figures that filter the list in place, every person, the whole list, the
// merged pull requests with reviews or fixes pending -, the chosen person reaches the hub as the query `person` of the
// workgroup's lists (a list of its own in the store), and every former workgroup page leads to the page with its query
// and the fragment of its section. Off, every address shows what it showed before and no list names a person.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { loadFigures, loadLinks, refreshCounts, setAssignee } from '../../src/core/pulls/links';
import { addLink, figuresKey, isPersonListOf, linkList, listKey, personListKey } from '../../src/core/pulls/state';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { featureOn, PULLS_ONE_PAGE } from '../../src/core/work/features';
import { ONE_PAGE_MAX_ROWS, onePageAddress, sectionOf } from '../../src/ui/screens/open-pulls/onePage';
import { PULLS_MAX_ROWS } from '../../src/ui/screens/pulls/PullsAllScreen';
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

/** Every repository of the setting counted, `count` of them (more than the ten rows of a landing page). */
const counts = (count: number) => {
  const repos = Array.from({ length: count }, (_, index) => ({ repo: `example-org/r${index}`, open: index }));
  return { repos, total: repos.reduce((sum, repo) => sum + repo.open, 0), uncounted: 0 };
};

/** The world's task, the setting of 14 repositories and the workgroup's lists: two open links of the world's user,
 *  one older than 24 hours, and no obligation; the open list of another person is empty. */
async function scene(t: TaskWorld) {
  const row = taskRow(t, { task_id: TASK }) as TaskRow;
  putTasks(t.store, [row]);
  t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task: row, sessions: [] }));
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
  t.client.on(`GET /v1/orgs/${t.org}/pulls/open-counts`, () => counts(14));
  const old = { ...(await sealedRow(t, { task: TASK, ref: A })), stale: true, person_id: t.me.id };
  const young = {
    ...(await sealedRow(t, { task: TASK, ref: B, linkedBy: t.me.id })),
    stale: false,
    person_id: t.me.id,
  };
  t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, (_body, target) => {
    if (target.includes('state=obligation')) return { items: [], next_cursor: null };
    const other = target.includes('person=') && !target.includes(`person=${t.me.id}`);
    return other
      ? {
          items: [],
          next_cursor: null,
          counts: { open: 0, conflict: 0, untold: 0, waiting: 0, stale: 0 },
          stale_people: [],
          open_people: [],
        }
      : {
          items: [old, young],
          next_cursor: null,
          counts: { open: 2, conflict: 0, untold: 1, waiting: 2, stale: 1 },
          stale_people: [{ person_id: t.me.id, count: 1 }],
          open_people: [{ person_id: t.me.id, count: 2 }],
        };
  });
}

/** The reads of the workgroup's lists. */
const linkReads = (t: TaskWorld) => t.client.calls.filter((call) => call.target.includes('/pr-links?'));

describe('the one page "Pull Requests" (switch on)', () => {
  it('shows every view on one page, top to bottom, and the figures filter the list in place', async () => {
    const t = await taskWorld();
    await scene(t);
    switches(t, true);
    // everyone, named in the address: without it the page starts with the reader's own (`pulls-default-filters.test.tsx`)
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls?person=all`);
    const page = await screen.findByTestId('open-pulls');
    // the page that shows everything: the marker of a full list, no sub-page and no "Show all"
    expect(page).toHaveAttribute('data-calm-page', 'full-list');
    expect(await screen.findByTestId('pulls.one.title')).toBeInTheDocument();
    // every repository of the setting, not ten of them
    await waitFor(() => expect(screen.getAllByTestId('open-pulls.table.row')).toHaveLength(14));
    expect(screen.queryByTestId('open-pulls.overview.show-all')).toBeNull();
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
    // the whole list; the merged ones with reviews or fixes pending; the lookup, the release and the link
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
    // a figure sets its filter of the list on the same page, pressed while it is the list's filter
    const stale = screen.getByTestId('pulls.summary.link.stale');
    expect(stale).toHaveAttribute('aria-pressed', 'false');
    expect(screen.getByTestId('pulls.summary.link.open')).toHaveAttribute('aria-pressed', 'true');
    fireEvent.click(stale);
    await waitFor(() => expect(router.state.location.search).toBe('?person=all&age=stale'));
    expect(router.state.location.pathname).toBe(`/o/${t.org}/pulls`);
    expect(screen.getByTestId('pulls.summary.link.stale')).toHaveAttribute('aria-pressed', 'true');
    await waitFor(() => expect(within(screen.getByTestId('pulls.all')).getAllByTestId('pulls.item')).toHaveLength(1));
    // "Open" clears the filter again
    fireEvent.click(screen.getByTestId('pulls.summary.link.open'));
    await waitFor(() => expect(router.state.location.search).toBe('?person=all'));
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
    await waitFor(() => expect(lists()[personListKey(t.wg, t.me.id)]?.counts?.open).toBe(2));
    expect(lists()[listKey(t.wg, null)]?.counts?.open).toBe(2);
    // another person's list is empty with zeros: the hub's figures of that person, never a part of the whole list
    const other = '0190f000-0000-7000-8000-0000000000e1';
    await act(() => router.navigate(`/o/${t.org}/pulls?person=${other}`));
    await waitFor(() => expect(screen.getByTestId('pulls.summary.figure.open')).toHaveTextContent('0'));
    // the numbers of every person are gone while one is chosen, and stand again with "All"
    expect(screen.queryByTestId('pulls.one.people')).toBeNull();
    expect(screen.getByTestId('open-pulls.person.info')).toBeInTheDocument();
    await act(() => router.navigate(`/o/${t.org}/pulls?person=all`));
    expect(await screen.findByTestId('pulls.one.person')).toHaveAttribute('data-person', t.me.id);
    expect(t.store.getState().pulls.lists[figuresKey(t.wg)]?.openPeople).toEqual([{ person: t.me.id, count: 2 }]);
  });

  it('moves the focus to the filter also when more than ten choices make it a searched field', async () => {
    const t = await taskWorld();
    // "All", "Mine" and nine people
    for (const person of await actors('p1', 'p2', 'p3', 'p4', 'p5', 'p6', 'p7', 'p8'))
      await t.world.admitUser(t.ada, person);
    setLog(t.store, t.org, t.world.log!);
    await scene(t);
    switches(t, true);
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

  it('leads every former workgroup page to its section of the one page, query kept and a missing person as all', async () => {
    const t = await taskWorld();
    await scene(t);
    switches(t, true);
    const cases: [string, string, string][] = [
      [`/o/${t.org}/w/${t.wg}/pulls`, `?wg=${t.wg}`, ''],
      [
        `/o/${t.org}/w/${t.wg}/pulls/all?state=conflict&sort=oldest`,
        `?state=conflict&sort=oldest&person=all&wg=${t.wg}`,
        '#list',
      ],
      [`/o/${t.org}/w/${t.wg}/pulls/people?person=mine`, `?person=mine&wg=${t.wg}`, '#people'],
      [`/o/${t.org}/w/${t.wg}/pulls/obligations#q=app`, `?person=all&wg=${t.wg}`, '#obligations&q=app'],
      [`/o/${t.org}/pulls/all?age=stale`, `?age=stale&person=all&wg=${t.wg}`, '#list'],
      [`/o/${t.org}/pulls/people`, `?person=all&wg=${t.wg}`, '#people'],
      [`/o/${t.org}/pulls/obligations?auto=waiting`, `?auto=waiting&person=all&wg=${t.wg}`, '#obligations'],
      [`/o/${t.org}/pulls/repos?person=mine`, '?person=mine', '#repos'],
    ];
    for (const [from, search, hash] of cases) {
      const { router } = mount(t, ROUTES, from);
      await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${t.org}/pulls`));
      expect([router.state.location.search, router.state.location.hash], from).toEqual([search, hash]);
      cleanup();
    }
    // one repository's page stays its own
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls/repos/example-org/r1`);
    expect(await screen.findByTestId('open-pulls.repo')).toBeInTheDocument();
    expect(router.state.location.pathname).toBe(`/o/${t.org}/pulls/repos/example-org/r1`);
  });
});

describe('the windows of the one page (KOR-35)', () => {
  it('renders at most ONE_PAGE_MAX_ROWS rows of the linked and of the merged list, below PULLS_MAX_ROWS', async () => {
    const t = await taskWorld();
    await scene(t);
    const items: Record<string, unknown>[] = [];
    for (let number = 1; number <= 3 * ONE_PAGE_MAX_ROWS; number += 1)
      items.push({ ...(await sealedRow(t, { task: TASK, ref: { repo: 'Org/App', number } })), person_id: t.me.id });
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, (_body, target) =>
      target.includes('state=obligation')
        ? { items, next_cursor: null }
        : {
            items,
            next_cursor: null,
            counts: { open: items.length, conflict: 0, untold: 0, waiting: 0, stale: 0 },
            stale_people: [],
            open_people: [{ person_id: t.me.id, count: items.length }],
          },
    );
    switches(t, true);
    mount(t, ROUTES, `/o/${t.org}/pulls?person=all`);
    // the page stacks heavy lists: each renders two pages of 25, below the 100 of the linked list on a page of its own
    expect(ONE_PAGE_MAX_ROWS).toBe(50);
    expect(ONE_PAGE_MAX_ROWS).toBeLessThan(PULLS_MAX_ROWS);
    for (const list of ['pulls.all', 'pulls.obligations']) {
      const section = await screen.findByTestId(list);
      const shown = () => within(section).getAllByTestId('pulls.item');
      await waitFor(() => expect(shown().length).toBeGreaterThan(0));
      let moves = 0;
      while (within(section).queryByTestId(`${list}.rows.older`) !== null && moves < 10) {
        readOn(`${list}.rows`, section);
        moves += 1;
        expect(shown().length).toBeLessThanOrEqual(ONE_PAGE_MAX_ROWS);
      }
      expect(moves).toBeGreaterThan(0);
      expect(shown()).toHaveLength(ONE_PAGE_MAX_ROWS);
      expect(within(section).getByTestId(`${list}.rows`)).toHaveAttribute('data-shown', String(ONE_PAGE_MAX_ROWS));
    }
    // 150 sealed links in two lists and their windows take longer than the default bound in jsdom
  }, 60_000);
});

describe('the states of the one page', () => {
  it('says what it cannot show: a workgroup not found, no breakdown, a failed read, and loads all on request', async () => {
    const t = await taskWorld();
    await scene(t);
    switches(t, true);
    mount(t, ROUTES, `/o/${t.org}/pulls?wg=0190f000-0000-7000-8000-0000000000ff`);
    expect(await screen.findByTestId('pulls.not-found')).toBeInTheDocument();
    // the repositories stand without the workgroup
    await waitFor(() => expect(screen.getAllByTestId('open-pulls.table.row')).toHaveLength(14));
    cleanup();
    // a hub without the breakdown per person, and a list with a further page
    const row = await sealedRow(t, { task: TASK, ref: A });
    let fail = false;
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, (_body, target) => {
      if (target.includes('state=obligation')) return { items: [], next_cursor: null };
      if (fail) throw new Error('down');
      return target.includes('cursor=')
        ? { items: [{ ...(row as object), tag: 'later-tag', sealed: null }], next_cursor: null }
        : { items: [row], next_cursor: 'c1', counts: { open: 2, conflict: 0, untold: 0, waiting: 0, stale: 0 } };
    });
    mount(t, ROUTES, `/o/${t.org}/pulls?person=all`);
    await waitFor(() => expect(within(screen.getByTestId('pulls.all')).getAllByTestId('pulls.item')).toHaveLength(1));
    // without the hub's numbers per person the select of the filter stands alone, and its (i) with it
    expect(screen.queryByTestId('pulls.one.people')).toBeNull();
    expect(screen.getByTestId('open-pulls.person.info')).toBeInTheDocument();
    fail = true;
    fireEvent.click(screen.getByTestId('pulls.all.load-all'));
    // the failed read stands above the rows it could not extend
    expect(await within(screen.getByTestId('pulls.all')).findByTestId('pulls.error.list')).toBeInTheDocument();
    fail = false;
    fireEvent.click(within(screen.getByTestId('pulls.all')).getByTestId('pulls.reload'));
    await waitFor(() => expect(within(screen.getByTestId('pulls.all')).getAllByTestId('pulls.item')).toHaveLength(2));
    expect(screen.queryByTestId('pulls.all.load-all')).toBeNull();
  });

  it('keeps the lists of one person with a new link and with a change of a link person', async () => {
    const t = await taskWorld();
    await scene(t);
    await loadLinks(t.context, t.org, t.wg, null, false, { person: t.me.id });
    const key = personListKey(t.wg, t.me.id);
    const [first] = linkList(t.store.getState().pulls, key).ids;
    const link = t.store.getState().pulls.links[first!]!;
    // a new link of the person enters the person's list at the top; one without a person enters none
    addLink(t.store, { ...link, tag: 'new-tag' });
    expect(linkList(t.store.getState().pulls, key).ids[0]).toBe(`${t.wg} 1 new-tag`);
    const { personId: _person, ...nobody } = link;
    addLink(t.store, { ...nobody, tag: 'other-tag' });
    expect(linkList(t.store.getState().pulls, key).ids).not.toContain(`${t.wg} 1 other-tag`);
    // a change of a link's person reads the figures and the person's list anew
    t.client.on(`PUT /v1/workgroups/${t.wg}/pr-links/1/${link.tag}/assignee`, () => ({
      assignee_id: null,
      person_id: t.me.id,
    }));
    const before = linkReads(t).length;
    await setAssignee(t.context, t.org, link, null);
    const reads = linkReads(t).slice(before);
    expect(reads.map((call) => call.target)).toEqual([
      expect.stringContaining('limit=1'),
      expect.stringContaining(`person=${t.me.id}`),
    ]);
    expect(reads.every((call) => call.target.includes(`person=${t.me.id}`))).toBe(true);
    expect(linkList(t.store.getState().pulls, key).ids).toHaveLength(2);
    // the person's list of open obligations is read anew as well: a merged row whose person changed leaves it
    const merged = { ...(await sealedRow(t, { task: TASK, ref: B, outcome: 'merged' })), person_id: t.me.id };
    let owed: unknown[] = [merged];
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, (_body, target) =>
      target.includes('state=obligation')
        ? { items: owed, next_cursor: null }
        : { items: [], next_cursor: null, counts: { open: 0, conflict: 0, untold: 0, waiting: 0, stale: 0 } },
    );
    await loadLinks(t.context, t.org, t.wg, null, false, { obligations: true, person: t.me.id });
    const owedKey = personListKey(t.wg, t.me.id, true);
    expect(linkList(t.store.getState().pulls, owedKey).ids).toHaveLength(1);
    owed = [];
    const start = linkReads(t).length;
    await setAssignee(t.context, t.org, link, null);
    expect(
      linkReads(t)
        .slice(start)
        .some((call) => call.target.includes('state=obligation') && call.target.includes(`person=${t.me.id}`)),
    ).toBe(true);
    expect(linkList(t.store.getState().pulls, owedKey).ids).toEqual([]);
  });
});

describe('the remaining states', () => {
  it('reads the figures of every person, keeps them after a failure and drops an overtaken answer', async () => {
    const t = await taskWorld();
    await scene(t);
    await loadFigures(t.context, t.org, t.wg);
    const figures = () => linkList(t.store.getState().pulls, figuresKey(t.wg));
    expect(figures().openPeople).toEqual([{ person: t.me.id, count: 2 }]);
    // the figures list holds no row of its own
    expect(figures().ids).toEqual([]);
    // a failed read marks the list and keeps the figures it had
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => {
      throw new HubError('unavailable', 503);
    });
    await loadFigures(t.context, t.org, t.wg);
    expect([figures().status, figures().code, figures().openPeople?.length]).toEqual(['error', 'unavailable', 1]);
    // an answer a newer read overtook writes nothing, also not its failure
    const answers: ((value: unknown) => void)[] = [];
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => new Promise((resolve) => answers.push(resolve)));
    const older = loadFigures(t.context, t.org, t.wg);
    const newer = loadFigures(t.context, t.org, t.wg);
    const empty = { open: 0, conflict: 0, untold: 0, waiting: 0, stale: 0 };
    answers[1]!({ items: [], next_cursor: null, counts: empty, stale_people: [], open_people: [] });
    await newer;
    answers[0]!({ items: [], next_cursor: null, counts: { ...empty, open: 9 }, stale_people: [], open_people: [] });
    await older;
    expect(figures().counts?.open).toBe(0);
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => new Promise((_resolve, reject) => answers.push(reject)));
    const failing = loadFigures(t.context, t.org, t.wg);
    const winning = loadFigures(t.context, t.org, t.wg);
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
        return { items: [owed], next_cursor: null };
      }
      return {
        items: [],
        next_cursor: null,
        counts: { open: 0, conflict: 0, untold: 0, waiting: 0, stale: 0 },
        stale_people: [],
        open_people: [],
      };
    });
    switches(t, true);
    mount(t, ROUTES, `/o/${t.org}/pulls?person=all`);
    expect(await screen.findByTestId('pulls.people.empty')).toHaveTextContent('No open pull request');
    await waitFor(() =>
      expect(within(screen.getByTestId('pulls.obligations')).getAllByTestId('pulls.item')).toHaveLength(1),
    );
    failOwed = true;
    await act(() => loadLinks(t.context, t.org, t.wg, null, false, { obligations: true }));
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
      total: null,
      uncounted: 1,
    }));
    mount(s, ROUTES, `/o/${s.org}/pulls`);
    expect(await screen.findByTestId('open-pulls.overview.figure.total')).toHaveTextContent('–');
    expect(screen.getByTestId('open-pulls.overview.figure.uncounted').querySelector('[data-tone]')).toHaveAttribute(
      'data-tone',
      'warn',
    );
    cleanup();
    s.client.on(`GET /v1/orgs/${s.org}/pulls/open-counts`, () => ({ repos: [], total: null, uncounted: 0 }));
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
        ? { items: [], next_cursor: null }
        : {
            items: [{ ...young, created_at: '2026-11-25T12:00:00.000Z' }, old],
            next_cursor: null,
            counts: { open: 2, conflict: 0, untold: 0, waiting: 2, stale: 1 },
            stale_people: [{ person_id: t.me.id, count: 1 }],
            open_people: [
              { person_id: t.me.id, count: 1 },
              { person_id: other, count: 1 },
            ],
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

describe('the pages of before (switch off)', () => {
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

describe('the addresses and the lists of one person', () => {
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

  it('reads a list of one person under its own key and reads its figures anew with the others', async () => {
    const t = await taskWorld();
    await scene(t);
    await loadLinks(t.context, t.org, t.wg, null, false, { person: t.me.id });
    const key = personListKey(t.wg, t.me.id);
    expect(isPersonListOf(key, t.wg)).toBe(true);
    expect(isPersonListOf(key, t.wg, true)).toBe(false);
    expect(isPersonListOf(listKey(t.wg, null), t.wg)).toBe(false);
    expect(linkList(t.store.getState().pulls, key).ids).toHaveLength(2);
    expect(linkList(t.store.getState().pulls, listKey(t.wg, null)).status).toBe('loading');
    // a task's list never takes the person
    await loadLinks(t.context, t.org, t.wg, TASK, false, { person: t.me.id });
    expect(linkReads(t).at(-1)!.target).not.toContain('person=');
    const before = linkReads(t).length;
    await refreshCounts(t.context, t.org, t.wg);
    const refreshed = linkReads(t).slice(before);
    expect(refreshed.map((call) => call.target)).toEqual([expect.stringContaining(`person=${t.me.id}`)]);
    expect(refreshed[0]!.target).toContain('limit=1');
  });
});
