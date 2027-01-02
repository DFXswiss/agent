// U-WEB-ui-one-pulls-page (ADR-1516 sections 9 and 15, the owner's orders of 2026-12-21 and 2026-12-29;
// contracts/changes/PULLS-ONE-PAGE.md, PULLS-OVERVIEW-FIGURES.md, PULLS-LINK-STATES.md): the page "Pull Requests" in
// jsdom against the core task world and a fake hub, with switches the tests set themselves (never the shipped value).
// On, `/o/:org/pulls` is an overview: every figure is the hub's stored value, shown as answered also where it
// disagrees with another one, and the link to the list it counts with the same person, workgroup and age; no single
// pull request stands on it. An address of the former page with a filter, an order or a search of a list leads to that
// list, and the landing page of a workgroup leads here. Off, every address shows what it showed before.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { applyFrame } from '../../src/core/net/frames';
import { HubError } from '../../src/core/net/signedFetch';
import { loadLinks, loadQuery, setAssignee } from '../../src/core/pulls/links';
import { linkSearch, queryKey, rereadQueries, watchQuery } from '../../src/core/pulls/queries';
import { linkList, listKey } from '../../src/core/pulls/state';
import { type EventEntry, putEvents } from '../../src/core/store/slices/events';
import { frames } from '../../src/core/store/slices/repos';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { featureOn, PULLS_ONE_PAGE } from '../../src/core/work/features';
import { FALLBACK_MS } from '../../src/ui/screens/open-pulls/OpenPullsScreen';
import { onePageAddress, sectionOf } from '../../src/ui/screens/open-pulls/onePage';
import { routes as entryRoutes } from '../../src/ui/screens/open-pulls/routes';
import { routes as workgroupRoutes } from '../../src/ui/screens/pulls/routes';
import { setQueue } from '../../src/core/store/slices/jobs';
import { addKeys, setLog } from '../../src/core/store/slices/orgs';
import { idOf } from '../core/log/world';
import { sealedRow } from '../core/pulls/rows';
import { taskRow, taskWorld, type TaskWorld } from '../core/tasks/world';
import { WEB_DIR } from '../helpers';
import { mount } from './chat-world';
import { explained } from './explained';
import { readOn } from './reach';

const TASK = '0190f000-0000-7000-8000-000000000001';
const A = { repo: 'Org/App', number: 7 };
const B = { repo: 'Org/Lib', number: 8 };
const ROUTES = [...entryRoutes, ...workgroupRoutes] as never as { path: string; element: never }[];
const COUNTED_AT = '2026-12-29T10:00:00.000Z';

/** The texts of the page "Pull Requests" in one language, as shipped. */
const catalog = (locale: string) =>
  JSON.parse(readFileSync(join(WEB_DIR, `src/core/i18n/lazy/pulls.${locale}.json`), 'utf8')) as Record<string, string>;

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

/** The hub's switches as a test sets them: `pulls_one_page`, the breakdown per person and, with `aged`, the age filter. */
function switches(t: TaskWorld, on: boolean, aged = false) {
  const features = { pulls_one_page: on, pulls_stale_by_person: true, pulls_age_filter: aged };
  act(() => t.store.update('config', (config) => ({ ...config, config: { ...config.config, features } as never })));
}

const queryIn = (target: string) => new URL(target, 'https://hub.example').searchParams;
const paramsOf = (href: string | null) => Object.fromEntries(new URL(href!, 'https://hub.example').searchParams);
const pathOf = (href: string | null) => new URL(href!, 'https://hub.example').pathname;

/** One kind's figures as the hub stores them. */
const kind = (open: number, states = {}, next = {}, noTask = 0) => ({
  open,
  states: { draft: 0, conflict: 0, red: 0, review_defects: 0, review_missing: 0, waiting: 0, ready: 0, ...states },
  next: { session: 0, person: 0, author: 0, merge: 0, ci: 0, hub: 0, release: 0, ...next },
  no_task: noTask,
});

/** The hub's stored totals by age. They fit neither the figures below nor the repositories of the answer, so a page that
 *  counted by itself would show something else. */
const TOTALS: Readonly<Record<string, number>> = { '': 1234, '24h': 41, '3d': 17, '7d': 0 };

const FIGURES = {
  all: kind(3, { red: 9, ready: 2, waiting: 1 }, { session: 8, hub: 6 }, 5),
  feature: kind(77),
  release: kind(4),
};

/** The hub's bars, which do not add up to its totals either: the page shows them as they are. */
const PERSON = '0190f000-0000-7000-8000-0000000000e1';
const PEOPLE = [
  { person: PERSON, open: 1200 },
  { person: 'none', open: 30 },
  { person: 'hidden', open: 6 },
];

/** The hub's counts of a setting of 14 repositories as it answers `target`: with `limit` the first ones and the number
 *  of all, for the age asked for. */
const counts = (target: string) => {
  const query = queryIn(target);
  const repos = Array.from({ length: 14 }, (_, index) => ({ repo: `example-org/r${index}`, open: index }));
  const limit = query.get('limit');
  return {
    repos: limit === null ? repos : repos.slice(0, Number(limit)),
    ...(limit !== null && { repos_total: 14 }),
    total: TOTALS[query.get('age') ?? ''],
    uncounted: 0,
    figures: FIGURES,
    people: PEOPLE,
    counted_at: COUNTED_AT,
  };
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

const REASONS = { not_core: 60, not_tied: 0, not_read_yet: 3, read_failed: 0 };

/** The world's task, the setting of 14 repositories and the workgroup's lists: two open links of the world's user,
 *  one older than 24 hours, and no obligation. The figures of the links are the hub's own as well. */
async function scene(t: TaskWorld) {
  const row = taskRow(t, { task_id: TASK }) as TaskRow;
  putTasks(t.store, [row]);
  t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task: row, sessions: [] }));
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
  t.client.on(`GET /v1/orgs/${t.org}/pulls/open-counts`, (_body: unknown, target: string) => counts(target));
  // the course over time has its own tests (`open-pull-history.test.tsx`, `pulls-one-filter.test.tsx`)
  t.client.on(`GET /v1/orgs/${t.org}/pulls/open-history`, (_body: unknown, target: string) => ({
    days: Number(queryIn(target).get('days')),
    counts: { person: queryIn(target).get('person'), age: queryIn(target).get('age') },
    state: 'building',
    failed_since: null,
    held_since: null,
    points: [],
  }));
  const old = { ...(await sealedRow(t, { task: TASK, ref: A })), stale: true, person_id: t.me.id };
  const young = {
    ...(await sealedRow(t, { task: TASK, ref: B, linkedBy: t.me.id })),
    stale: false,
    person_id: t.me.id,
  };
  t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, (_body, target) => {
    const query = queryIn(target);
    if (query.get('state') === 'obligation') return { items: [], next_cursor: null, total: 0 };
    // the hub filters: one of the two links is not told
    const items = query.get('kept') === 'untold' ? [young] : [old, young];
    return {
      items: items.slice(0, Number(query.get('limit') ?? 50)),
      next_cursor: null,
      total: items.length,
      counts: {
        open: 22,
        conflict: 0,
        untold: 11,
        waiting: 6,
        stale: 1,
        unknown: 69,
        unknown_reasons: REASONS,
        obligation: 13,
      },
      stale_people: [{ person_id: t.me.id, count: 1 }],
      open_people: [{ person_id: t.me.id, count: 2, ...(query.has('people') && { stale: 1 }) }],
      open_people_total: 8,
    };
  });
}

/** A second workgroup the user reads and writes in, without a link. */
async function second(t: TaskWorld): Promise<string> {
  const one = await idOf('wg one page');
  await t.world.batch(t.ada, [{ type: 'wg_create', wg: one, epoch: 1 }]);
  setLog(t.store, t.org, t.world.log!);
  addKeys(t.store, t.org, t.world.held.get(t.me.id)!);
  t.client.on(`GET /v1/workgroups/${one}/pr-links`, () => NONE);
  return one;
}

/** The hub's frame that the lists and figures of a workgroup's links answer something else than before. */
const stored = (t: TaskWorld, wg = t.wg) =>
  act(() => void applyFrame(t.store, 'pr_links', { org_id: t.org, wg_id: wg }, 0));

/** Takes the keys of the organization away, as while its workgroups are being unlocked for the user. */
function lock(t: TaskWorld) {
  act(() => {
    t.store.update('orgs', (orgs) => ({
      ...orgs,
      byId: { ...orgs.byId, [t.org]: { ...orgs.byId[t.org]!, keys: new Map() } },
    }));
    setQueue(t.store, t.org, { running: null, waiting: 0, last: { name: 'catch-up', ok: true, code: null, at: 1 } });
  });
}

const reads = (t: TaskWorld, part: string) => t.client.calls.filter((call) => call.target.includes(part));
/** The reads of the workgroup's lists. */
const linkReads = (t: TaskWorld) => reads(t, '/pr-links?');
const countReads = (t: TaskWorld) => reads(t, '/open-counts').map((call) => Object.fromEntries(queryIn(call.target)));

/** The figures of one card in their order: the hub's number of each by its id. */
const card = (id: string) =>
  Object.fromEntries(
    within(screen.getByTestId(`pulls.one.${id}`))
      .getAllByTestId('pulls.count')
      .map((row) => [row.dataset.id, row.dataset.count]),
  );
const countRow = (id: string, item: string) =>
  within(screen.getByTestId(`pulls.one.${id}`))
    .getAllByTestId('pulls.count')
    .find((found) => found.dataset.id === item)!;

describe('the overview "Pull Requests" (switch on)', () => {
  it("shows the hub's stored figures, each the link to the list it counts, and no single pull request", async () => {
    const t = await taskWorld();
    await scene(t);
    switches(t, true, true);
    // everyone, named in the address: without it the page starts with the reader's own (`pulls-default-filters.test.tsx`)
    mount(t, ROUTES, `/o/${t.org}/pulls?person=all&age=3d`);
    expect(await screen.findByRole('heading', { level: 1 })).toHaveTextContent(/^Pull Requests$/);
    // an overview is no full list
    expect(screen.getByTestId('open-pulls')).not.toHaveAttribute('data-calm-page');
    await waitFor(() => expect(screen.getByTestId('pulls.one.figures')).toHaveAttribute('data-counted', 'true'));
    // one total, that of the set filter, which its name says
    const total = screen.getByTestId('pulls.one.total');
    expect(total).toHaveAccessibleName('Open pull requests · Older than 3 days: 17');
    expect(pathOf(total.getAttribute('href'))).toBe(`/o/${t.org}/pulls/open`);
    expect(paramsOf(total.getAttribute('href'))).toEqual({ person: 'all', age: '3d' });
    // a bar per responsible person in the hub's order, each the list of that person, the largest across the drawing
    const bars = screen.getAllByTestId('pulls.one.bar');
    expect(bars.map((bar) => [bar.dataset.person, bar.dataset.count])).toEqual([
      [PERSON, '1200'],
      ['none', '30'],
      ['hidden', '6'],
    ]);
    expect(bars.map((bar) => bar.querySelector<HTMLElement>('[style]')!.style.width)).toEqual(['100%', '2.5%', '0.5%']);
    expect(bars[0]).toHaveTextContent('1,200');
    // the name is the text of the bar; jsdom drops the space between two elements that a browser keeps
    expect(bars[1]).toHaveAccessibleName(/^Without a responsible person:\s*30$/);
    expect(bars[2]).toHaveAccessibleName(/^In a workgroup you cannot read:\s*6$/);
    for (const bar of bars) expect(bar).not.toHaveAttribute('aria-label');
    for (const bar of bars) {
      expect(pathOf(bar.getAttribute('href'))).toBe(`/o/${t.org}/pulls/open`);
      expect(paramsOf(bar.getAttribute('href'))).toEqual({ person: bar.dataset.person, age: '3d' });
    }
    expect(explained('pulls.one.bars.info')).toContain('the bars add up to the total above them');
    expect(screen.getByTestId('pulls.one.counted')).toHaveAttribute('data-at', COUNTED_AT);
    // what holds them, who acts next, and kind, task and repository, of the chosen age, which each card names
    expect(card('holds')).toEqual({
      draft: '0',
      conflict: '0',
      red: '9',
      review_defects: '0',
      review_missing: '0',
      waiting: '1',
      ready: '2',
    });
    expect(card('next')).toEqual({
      session: '8',
      person: '0',
      author: '0',
      merge: '0',
      ci: '0',
      hub: '6',
      release: '0',
    });
    expect(card('kinds')).toEqual({ feature: '77', release: '4', 'no-task': '5' });
    // how many repositories are counted follows neither filter, so the way to them names no number
    const repos = screen.getByTestId('pulls.one.repos');
    expect(repos).toHaveTextContent(/^Counted repositories$/);
    expect(pathOf(repos.getAttribute('href'))).toBe(`/o/${t.org}/pulls/repos`);
    expect(paramsOf(repos.getAttribute('href'))).toEqual({ person: 'all', age: '3d' });
    for (const id of ['bars', 'holds', 'next', 'kinds'])
      expect(screen.getByTestId(`pulls.one.${id}.age`)).toHaveTextContent('Older than 3 days');
    const open = `/o/${t.org}/pulls/open`;
    for (const [id, item, path, filter] of [
      ['holds', 'red', open, { ostate: 'red' }],
      ['next', 'hub', open, { onext: 'hub' }],
      ['kinds', 'feature', open, { kind: 'feature' }],
      ['kinds', 'release', open, { kind: 'release' }],
      ['kinds', 'no-task', open, { otask: 'none' }],
    ] as const) {
      const href = countRow(id, item).getAttribute('href');
      expect(pathOf(href), item).toBe(path);
      expect(paramsOf(href), item).toEqual({ person: 'all', age: '3d', ...filter });
    }
    // one answer for the set filter holds all of them: no other age and no list is read, and the course over time of the
    // same filter once
    expect(countReads(t)).toEqual([{ age: '3d', limit: '1' }]);
    expect(reads(t, '/open-history').map((call) => Object.fromEntries(queryIn(call.target)))).toEqual([
      { form: '3', days: '30', age: '3d' },
    ]);
    expect(reads(t, '/open-all')).toEqual([]);
    for (const id of ['pulls.item', 'pulls.every.row', 'open-pulls.table', 'pulls.link.open'])
      expect(screen.queryByTestId(id), id).toBeNull();
    // the (i) of the heading says what "open" means, that of the filters what they filter
    expect(explained('open-pulls.info')).toContain('Open are the pull requests GitHub lists as open');
    expect(explained('open-pulls.person.info')).toContain('every figure of pull requests');
    expect(explained('open-pulls.person.info')).toContain('The lookup of who worked on a pull request is not filtered');
    expect(explained('pulls.one.kinds.info')).toContain('one whose head branch is develop or staging');
    // the parts from top to bottom
    const order = [
      'open-pulls.title',
      'open-pulls.person',
      'pulls.one.figures',
      'pulls.one.total',
      'pulls.one.bars.chart',
      'open-pulls.history',
      'pulls.one.holds',
      'pulls.one.next',
      'pulls.one.kinds',
      'pulls.screen',
      'pulls.summary',
      'pulls.lookup',
    ].map((id) => screen.getAllByTestId(id)[0]!);
    for (let index = 1; index < order.length; index += 1) {
      expect(order[index - 1]!.compareDocumentPosition(order[index]!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    }
  });

  it('shows the linked ones apart: open, what they wait for, the unknown ones with why, and the persons', async () => {
    const t = await taskWorld();
    await scene(t);
    switches(t, true, true);
    mount(t, ROUTES, `/o/${t.org}/pulls?person=all&age=24h`);
    const section = await screen.findByTestId('pulls.screen');
    expect(within(section).getByTestId('pulls.one.title')).toHaveTextContent('Linked to tasks of');
    await waitFor(() => expect(screen.getByTestId('pulls.summary.link.open')).toHaveTextContent('22'));
    const base = `/o/${t.org}/w/${t.wg}/pulls`;
    for (const [id, count, page, filter] of [
      ['open', '22', 'all', { person: 'all', age: '24h' }],
      ['waiting', '6', 'all', { person: 'all', age: '24h', auto: 'waiting' }],
      ['untold', '11', 'all', { person: 'all', age: '24h', state: 'untold' }],
      ['obligation', '13', 'obligations', { person: 'all', age: '24h' }],
      ['unknown', '69', 'all', { person: 'all', age: '24h', held: 'unknown' }],
      ['people', '8', 'people', { age: '24h' }],
    ] as const) {
      const link = screen.getByTestId(`pulls.summary.link.${id}`);
      expect(link, id).toHaveAttribute('data-count', count);
      expect(pathOf(link.getAttribute('href')), id).toBe(`${base}/${page}`);
      expect(paramsOf(link.getAttribute('href')), id).toEqual(filter);
    }
    expect(screen.getByTestId('pulls.summary.link.unknown')).toHaveAccessibleName('State unknown: 69');
    // the reasons the hub names a number for, each the list with that reason
    expect(card('why')).toEqual({ not_core: '60', not_read_yet: '3' });
    expect(countRow('why', 'not_core')).toHaveTextContent('The hub does not read this repository');
    expect(paramsOf(countRow('why', 'not_core').getAttribute('href'))).toEqual({
      person: 'all',
      age: '24h',
      held: 'unknown',
      reason: 'not_core',
    });
    expect(explained('pulls.info')).toContain('so the two differ');
    // one read for all of them, of one row the page does not show
    expect(linkReads(t).map((call) => Object.fromEntries(queryIn(call.target)))).toEqual([
      expect.objectContaining({ state: 'open', age: '24h', limit: '1', people: '1' }),
    ]);
    // the lookup starts from an address and stands closed until it is asked for
    expect(screen.queryByTestId('pulls.involved.lookup')).toBeNull();
    fireEvent.click(screen.getByTestId('pulls.lookup.toggle'));
    expect(within(screen.getByTestId('pulls.lookup.panel')).getByRole('textbox')).toBeInTheDocument();
  });

  it('counts a chosen person in every workgroup, and names the one of the address in every link', async () => {
    const t = await taskWorld();
    const one = await second(t);
    await scene(t);
    switches(t, true, true);
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls?person=mine&age=24h&wg=${one}`);
    const total = () => screen.getByTestId('pulls.one.total');
    await waitFor(() => expect(total()).toHaveAttribute('data-count', '41'));
    expect(total()).toHaveAccessibleName('Open pull requests · Mine · Older than 24 h: 41');
    const scope = { person: t.me.id, form: '3', limit: '1' };
    expect(countReads(t)).toEqual([{ ...scope, age: '24h' }]);
    expect(paramsOf(total().getAttribute('href'))).toEqual({ person: 'mine', age: '24h', wg: one });
    expect(paramsOf(screen.getByTestId('pulls.one.repos').getAttribute('href'))).toEqual({
      person: 'mine',
      age: '24h',
      wg: one,
    });
    // a person's pull request always has a responsible task, and one person needs no list of persons
    expect(card('kinds')).toEqual({ feature: '77', release: '4' });
    expect(screen.queryByTestId('pulls.summary.figure.people')).toBeNull();
    // the workgroups stand once, at the one part they change
    const tabs = screen.getAllByTestId('pulls.level');
    expect(tabs.map((tab) => tab.dataset.wg)).toEqual([t.wg, one]);
    expect(screen.getByTestId('pulls.screen')).toContainElement(tabs[0]!);
    // another age is another answer of the hub
    await act(() => router.navigate(`/o/${t.org}/pulls?person=mine&age=7d&wg=${one}`));
    await waitFor(() => expect(total()).toHaveAttribute('data-count', '0'));
    expect(screen.getByTestId('pulls.one.holds.age')).toHaveTextContent('Older than 7 days');
    expect(countReads(t)).toEqual([
      { ...scope, age: '24h' },
      { ...scope, age: '7d' },
    ]);
    // another workgroup keeps the person and the age
    fireEvent.click(tabs[0]!);
    await waitFor(() =>
      expect(paramsOf(router.state.location.pathname + router.state.location.search)).toEqual({
        person: 'mine',
        age: '7d',
        wg: t.wg,
      }),
    );
    expect(await screen.findByTestId('pulls.screen')).toHaveAttribute('data-wg', t.wg);
    // and no figure of the setting is read for one workgroup
    expect(countReads(t).every((query) => query.wg === undefined && query.form === '3')).toBe(true);
  });

  it('shows the workgroups at the linked ones for everyone as well, and names no age without the age filter', async () => {
    const t = await taskWorld();
    const one = await second(t);
    await scene(t);
    switches(t, true);
    mount(t, ROUTES, `/o/${t.org}/pulls?person=all&wg=${one}`);
    const total = screen.getByTestId('pulls.one.total');
    await waitFor(() => expect(total).toHaveAttribute('data-count', '1234'));
    expect(total).toHaveAccessibleName('Open pull requests: 1,234');
    // no link names an age
    expect(countReads(t)).toEqual([{ limit: '1' }]);
    expect(screen.queryByTestId('pulls.one.holds.age')).toBeNull();
    expect(paramsOf(total.getAttribute('href'))).toEqual({ person: 'all', wg: one });
    const tabs = screen.getAllByTestId('pulls.level');
    expect(tabs).toHaveLength(2);
    expect(screen.getByTestId('pulls.screen')).toContainElement(tabs[0]!);
    expect(explained('open-pulls.person.info')).toContain('The filter applies to every figure of pull requests');
  });

  it.each(['none', 'hidden'])(
    'shows the bar "%s" as a choice of the filter, and links none of it to a task',
    async (group) => {
      const t = await taskWorld();
      await scene(t);
      switches(t, true, true);
      const { router } = mount(t, ROUTES, `/o/${t.org}/pulls?person=all&age=all`);
      const bar = (await screen.findAllByTestId('pulls.one.bar')).find((found) => found.dataset.person === group)!;
      // a click shows exactly the pull requests of the bar: the list with this person in its filter
      fireEvent.click(bar);
      await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${t.org}/pulls/open`));
      expect(paramsOf(router.state.location.search)).toEqual({ person: group, age: 'all' });
      const asked = () => reads(t, '/open-all').map((call) => Object.fromEntries(queryIn(call.target)));
      await waitFor(() => expect(asked()).toEqual([{ kind: 'all', person: group, form: '3' }]));
      expect(screen.getByRole('combobox', { name: 'Responsible person' })).toHaveValue(group);
      const before = linkReads(t).length;
      await act(() => router.navigate(`/o/${t.org}/pulls?person=${group}&age=all`));
      await waitFor(() => expect(countReads(t).at(-1)).toEqual({ person: group, form: '3', limit: '1' }));
      // no link of a workgroup the reader reads is without a person they may know
      expect(screen.getByTestId('pulls.one.linked.nobody')).toBeInTheDocument();
      expect(screen.queryByTestId('pulls.summary')).toBeNull();
      expect(linkReads(t)).toHaveLength(before);
    },
  );

  it("leads a workgroup's landing page to the overview, and shows each of its lists on its own page", async () => {
    const t = await taskWorld();
    await scene(t);
    switches(t, true);
    const { router } = mount(t, ROUTES, `/o/${t.org}/w/${t.wg}/pulls?person=all#list`);
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${t.org}/pulls`));
    expect([router.state.location.search, router.state.location.hash]).toEqual([`?person=all&wg=${t.wg}`, '#list']);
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

describe('the addresses of the former page', () => {
  it.each([
    // the filters and the order of the linked list; its search
    ['person=all&state=untold&sort=oldest', 'all', { person: 'all', state: 'untold', sort: 'oldest' }, ''],
    ['person=all&auto=waiting#list', 'all', { person: 'all', auto: 'waiting' }, ''],
    ['person=all&sort=oldest#q=lib', 'all', { person: 'all', sort: 'oldest' }, '#q=lib'],
    ['person=all#list&q=lib', 'all', { person: 'all' }, '#q=lib'],
    // the search of the merged ones: the filters and the order are those of the open list only
    ['person=all&state=untold&sort=newest#obligations&q=lib', 'obligations', { person: 'all' }, '#q=lib'],
  ])('leads %s to the list of the links', async (from, page, query, hash) => {
    const t = await taskWorld();
    await scene(t);
    switches(t, true);
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls?${from}`);
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${t.org}/w/${t.wg}/pulls/${page}`));
    expect(Object.fromEntries(new URLSearchParams(router.state.location.search))).toEqual(query);
    expect(router.state.location.hash).toBe(hash);
    if (hash !== '') expect(await screen.findByTestId('calm.filter.search')).toHaveValue('lib');
  });

  it.each(['need', 'oldest'])('leads the order "%s" alone to the list the hub orders by it', async (sort) => {
    const t = await taskWorld();
    await scene(t);
    switches(t, true);
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls?person=all&sort=${sort}`);
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${t.org}/w/${t.wg}/pulls/all`));
    expect(router.state.location.search).toBe(`?sort=${sort}&person=all`);
    expect(await screen.findByTestId('pulls.all.sort')).toHaveValue(sort);
    await waitFor(() => expect(screen.getAllByTestId('pulls.item')).toHaveLength(2));
    expect(linkReads(t).map((call) => queryIn(call.target).get('sort'))).toEqual([sort]);
  });

  it.each([
    // the first order is the one of the page without any, and one the list does not know counts as it
    'sort=newest',
    'sort=gone',
    // the search of a section without one, and keys the former page did not read
    'age=all#people&q=lib',
    'held=unknown&kind=release&people=1',
  ])('shows the overview for %s, which names no list', async (from) => {
    const t = await taskWorld();
    await scene(t);
    switches(t, true);
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls?person=all&${from}`);
    await waitFor(() => expect(screen.getByTestId('pulls.summary.link.open')).toHaveTextContent('22'));
    expect(screen.getByTestId('pulls.one.figures')).toBeInTheDocument();
    expect(router.state.location.pathname).toBe(`/o/${t.org}/pulls`);
  });

  it.each([
    // the section of the address decides between the choices of both lists
    ['state=untold&ostate=red#open', 'open', { person: 'all', ostate: 'red' }],
    ['state=untold&ostate=red#list', 'all', { person: 'all', state: 'untold' }],
    ['sort=need&ostate=red#list', 'all', { person: 'all', sort: 'need' }],
    // without one a filter goes before an order, and the linked list before the other
    ['sort=need&ostate=red', 'open', { person: 'all', ostate: 'red' }],
    ['state=untold&ostate=red', 'all', { person: 'all', state: 'untold' }],
    // the former page searched nothing in the fragment of another section
    ['state=untold#open&q=lib', 'all', { person: 'all', state: 'untold' }],
  ])('leads %s to one of the two lists', async (from, list, query) => {
    const t = await taskWorld();
    await scene(t);
    switches(t, true);
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls?person=all&${from}`);
    const path = list === 'open' ? `/o/${t.org}/pulls/open` : `/o/${t.org}/w/${t.wg}/pulls/all`;
    await waitFor(() => expect(router.state.location.pathname).toBe(path));
    expect(Object.fromEntries(new URLSearchParams(router.state.location.search))).toEqual(query);
    expect(router.state.location.hash).toBe('');
  });

  it.each([
    // the opened list and the other one with the choices it was named with
    ['state=untold&ostate=red&osort=oldest', 'open', { person: 'all', ostate: 'red', sort: 'oldest' }],
    ['state=untold&sort=oldest&ostate=red#open', 'all', { person: 'all', state: 'untold', sort: 'oldest' }],
    ['sort=need&ostate=red', 'all', { person: 'all', sort: 'need' }],
    ['ostate=red#list&q=lib', 'open', { person: 'all', ostate: 'red' }],
    ['state=untold#obligations&q=lib', 'all', { person: 'all', state: 'untold' }],
  ])('offers the other list %s names, with its choices', async (from, list, query) => {
    const t = await taskWorld();
    await scene(t);
    const nothing = { total: 0, uncounted: 0, pulls: [], more: false, next: null };
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-all`, () => nothing);
    switches(t, true);
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls?person=all&${from}`);
    const other = await screen.findByTestId('pulls.former');
    expect(other).toHaveAttribute('data-list', list);
    expect(other).toHaveTextContent(
      `Also named in the opened address: ${list === 'open' ? 'Open pull requests' : 'Open, linked to tasks'}`,
    );
    expect(paramsOf(other.getAttribute('href'))).toEqual(query);
    // it stays while a search or a filter changes the address of the list, and in the history entry for a reload
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'app' } });
    await waitFor(() => expect(router.state.location.hash).toContain('app'));
    expect(screen.getByTestId('pulls.former')).toHaveAttribute('data-list', list);
    expect(router.state.location.state).toMatchObject({ former: [{ list }] });
    fireEvent.click(screen.getByTestId('pulls.former'));
    const path = list === 'open' ? `/o/${t.org}/pulls/open` : `/o/${t.org}/w/${t.wg}/pulls/all`;
    await waitFor(() => expect(router.state.location.pathname).toBe(path));
    expect(Object.fromEntries(new URLSearchParams(router.state.location.search))).toEqual(query);
    await waitFor(() => expect(screen.queryByTestId('pulls.former')).toBeNull());
  });

  it('offers the list of two others, in the workgroup of the address, and nothing for choices of one list', async () => {
    const t = await taskWorld();
    await scene(t);
    switches(t, true);
    const address = `/o/${t.org}/pulls?person=all&wg=${t.wg}`;
    mount(t, ROUTES, `${address}&state=untold&ostate=red#obligations&q=lib`);
    const others = await screen.findAllByTestId('pulls.former');
    expect(others.map((link) => pathOf(link.getAttribute('href')))).toEqual([
      `/o/${t.org}/pulls/open`,
      `/o/${t.org}/w/${t.wg}/pulls/all`,
    ]);
    cleanup();
    mount(t, ROUTES, `${address}&state=untold`);
    expect(await screen.findByTestId('pulls.all.title')).toBeInTheDocument();
    expect(screen.queryByTestId('pulls.former')).toBeNull();
  });

  it('leads a filter or the order of every open pull request to that list, with the person, age and workgroup', async () => {
    const t = await taskWorld();
    await scene(t);
    switches(t, true, true);
    const from = `/o/${t.org}/pulls?wg=${t.wg}&ostate=red&orepo=example-org%2Fr1&osort=oldest#open`;
    const { router } = mount(t, ROUTES, from);
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${t.org}/pulls/open`));
    // the defaults of the page are named, because the list has none
    expect(Object.fromEntries(new URLSearchParams(router.state.location.search))).toEqual({
      person: 'mine',
      age: '24h',
      wg: t.wg,
      orepo: 'example-org/r1',
      ostate: 'red',
      sort: 'oldest',
    });
    // nothing of the overview was read on the way: the list reads the names of its filter "Repository" alone
    expect(reads(t, '/open-counts?')).toEqual([]);
  });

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

  it('shows the part that took the place of a former section, only for an address opened', async () => {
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
      // a filter written into the address in place scrolls nothing
      await act(() => router.navigate(`/o/${t.org}/pulls?age=all#list`, { replace: true }));
      expect(scrolled).toEqual(['list']);
      // an address the person opens shows its part: the numbers per person and the merged ones are figures of the links
      for (const [section, part] of [
        ['open', 'open'],
        ['repos', 'repos'],
        ['people', 'list'],
        ['obligations', 'list'],
      ] as const) {
        await act(() => router.navigate(`/o/${t.org}/pulls?person=all#${section}`));
        await waitFor(() => expect(scrolled.at(-1), section).toBe(part));
      }
      expect(scrolled).toEqual(['list', 'open', 'repos', 'list', 'list']);
    } finally {
      Element.prototype.scrollIntoView = before;
    }
  });
});

describe('the states of the overview', () => {
  it('says that a workgroup was not found, and shows the figures, which are of every workgroup', async () => {
    const t = await taskWorld();
    await scene(t);
    switches(t, true);
    const wg = '0190f000-0000-7000-8000-0000000000ff';
    // a filter of a former list has no list to lead to there: the page stands and is read
    for (const search of ['person=mine', 'person=all', 'person=all&state=untold']) {
      const { router } = mount(t, ROUTES, `/o/${t.org}/pulls?${search}&wg=${wg}`);
      expect(await screen.findByTestId('pulls.not-found'), search).toBeInTheDocument();
      await waitFor(() => expect(screen.getByTestId('pulls.one.total')).toHaveAttribute('data-count', '1234'));
      expect(linkReads(t)).toEqual([]);
      expect(router.state.location.pathname).toBe(`/o/${t.org}/pulls`);
      cleanup();
    }
  });

  it('sends no workgroup the log does not confirm', async () => {
    const t = await taskWorld();
    const one = await second(t);
    await scene(t);
    switches(t, true, true);
    const sent = (wg: string) => t.client.calls.map((call) => call.target).filter((target) => target.includes(wg));
    for (const wg of ['malformed-id', '0190f000-0000-7000-8000-0000000000ff']) {
      const before = t.client.calls.length;
      mount(t, ROUTES, `/o/${t.org}/pulls?person=mine&wg=${wg}`);
      expect(await screen.findByTestId('pulls.not-found'), wg).toBeInTheDocument();
      // neither a live frame nor a return to the window reads it
      act(() => frames.pulls(t.store, { org_id: t.org }));
      act(() => void window.dispatchEvent(new Event('focus')));
      expect(sent(wg)).toEqual([]);
      // and no other workgroup takes its place: the figures and their course are of every workgroup
      const asked = t.client.calls.slice(before).map((call) => call.target);
      expect(asked.filter((target) => /[?&]wg=|pr-links/.test(target))).toEqual([]);
      cleanup();
    }
    // while the page does not know yet whether it exists nothing goes out either; then its links are read
    act(() => t.store.update('me', (me) => ({ ...me, userId: null })));
    mount(t, ROUTES, `/o/${t.org}/pulls?person=mine&wg=${one}`);
    expect(await screen.findByTestId('pulls.screen.loading')).toBeInTheDocument();
    expect(sent(one)).toEqual([]);
    act(() => t.store.update('me', (me) => ({ ...me, userId: t.me.id })));
    await waitFor(() => expect(linkReads(t).at(-1)?.target).toContain(`/workgroups/${one}/`));
    await waitFor(() => expect(countReads(t).at(-1)).toEqual({ person: t.me.id, form: '3', age: '24h', limit: '1' }));
  });

  it('sends no workgroup of the address on the way to the list of every open pull request', async () => {
    const t = await taskWorld();
    await scene(t);
    const nothing = { total: 0, uncounted: 0, pulls: [], more: false, next: null };
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-all`, () => nothing);
    switches(t, true, true);
    for (const wg of ['malformed-id', '0190f000-0000-7000-8000-0000000000ff']) {
      for (const person of ['mine', 'all']) {
        // a former address with a filter of that list, and the list itself
        for (const path of ['pulls', 'pulls/open']) {
          const before = t.client.calls.length;
          const { router } = mount(t, ROUTES, `/o/${t.org}/${path}?person=${person}&wg=${wg}&ostate=red`);
          const sent = () => t.client.calls.slice(before).map((call) => call.target);
          await waitFor(() => expect(sent().filter((target) => target.includes('/open-all'))).toHaveLength(1));
          expect(router.state.location.pathname).toBe(`/o/${t.org}/pulls/open`);
          expect(sent().filter((target) => target.includes(wg) || /[?&]wg=/.test(target))).toEqual([]);
          cleanup();
        }
      }
    }
  });

  it('shows a dash for each figure after a failed read, and reads again on "Reload"', async () => {
    const t = await taskWorld();
    await scene(t);
    let fail = true;
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-counts`, (_body: unknown, target: string) => {
      if (fail) throw new HubError('unavailable', 503);
      return counts(target);
    });
    switches(t, true);
    mount(t, ROUTES, `/o/${t.org}/pulls?person=all`);
    expect(await screen.findByTestId('open-pulls.failed')).toHaveAttribute('data-code', 'unavailable');
    const figures = screen.getByTestId('pulls.one.figures');
    expect(figures).toHaveAttribute('data-counted', 'false');
    expect(figures).toHaveAttribute('aria-busy', 'false');
    // a figure without a number leads to its list as well, which says what is missing
    const dash = screen.getByRole('link', { name: 'Open pull requests: –' });
    expect(screen.getByTestId('pulls.one.bars.missing')).toHaveTextContent(/^–$/);
    expect(dash).toHaveAttribute('href', `/o/${t.org}/pulls/open?person=all`);
    expect(dash).not.toHaveAttribute('data-count');
    expect(explained('open-pulls.info')).toContain('which stands where the hub holds no number');
    expect(countRow('holds', 'red')).toHaveTextContent('–');
    expect(countRow('holds', 'red')).not.toHaveAttribute('data-count');
    expect(screen.queryByTestId('pulls.one.counted')).toBeNull();
    fail = false;
    fireEvent.click(screen.getByTestId('open-pulls.reload'));
    await waitFor(() => expect(figures).toHaveAttribute('data-counted', 'true'));
    expect(screen.queryByTestId('open-pulls.failed')).toBeNull();
  });

  it('says how many repositories no figure counts, before the first count and beside a sum', async () => {
    const t = await taskWorld();
    await scene(t);
    switches(t, true);
    const answer = {
      repos: [{ repo: 'example-org/unread', open: null }],
      repos_total: 2,
      uncounted: 1,
      unreadable_total: 1,
      unreadable: [{ name: 'other-org/closed', reason: 'forbidden' }],
    };
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-counts`, () => ({
      ...answer,
      total: null,
      figures: null,
      counted_at: null,
    }));
    mount(t, ROUTES, `/o/${t.org}/pulls`);
    expect(await screen.findByTestId('pulls.one.uncounted')).toHaveAttribute('data-count', '1');
    // it does not say that none of their pull requests is in a figure: the ones the platform created still count
    expect(screen.getByTestId('pulls.one.uncounted')).toHaveTextContent(
      'Repositories without a current read: 1. Of their pull requests only the ones the platform created are in the figures until the hub reads them again.',
    );
    // the sentence is the link to exactly these repositories, which the hub names, with the choices of the page
    const uncounted = screen.getByTestId('pulls.one.uncounted');
    expect(uncounted.tagName).toBe('A');
    expect(pathOf(uncounted.getAttribute('href'))).toBe(`/o/${t.org}/pulls/repos`);
    expect(paramsOf(uncounted.getAttribute('href'))).toEqual({ person: 'mine', show: 'uncounted' });
    // the repositories the hub cannot read are in no figure either: their number, and the way to their names
    expect(screen.getByTestId('open-pulls.unreadable')).toHaveAttribute('data-total', '1');
    expect(pathOf(screen.getByTestId('open-pulls.unreadable.link').getAttribute('href'))).toBe(
      `/o/${t.org}/pulls/repos`,
    );
    expect(screen.getByTestId('pulls.one.sum.figure.all')).toHaveTextContent('–');
    // without figures the card says so, draws no bar and promises no time: a repository may stay unread for long
    expect(screen.getByTestId('pulls.one.bars.missing')).toHaveTextContent(
      'The hub does not have these figures right now. They appear by themselves once it has counted them.',
    );
    expect(screen.queryByTestId('pulls.one.bars.chart')).toBeNull();
    expect(screen.queryByTestId('pulls.one.counted')).toBeNull();
    cleanup();
    // a zero beside a repository without a count is no "nothing matches"
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-counts`, () => ({
      ...answer,
      total: 0,
      figures: FIGURES,
      people: [],
      counted_at: COUNTED_AT,
    }));
    mount(t, ROUTES, `/o/${t.org}/pulls`);
    await waitFor(() => expect(screen.getByTestId('pulls.one.total')).toHaveAttribute('data-count', '0'));
    expect(screen.queryByTestId('pulls.one.nothing')).toBeNull();
    // without a pull request there is no bar and no card of them
    expect(screen.queryByTestId('pulls.one.bars')).toBeNull();
    cleanup();
    // the only repository has no current read and the hub still counts two pull requests, the ones the platform
    // created in it: the sentence beside that total is true of them, in both languages
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-counts`, () => ({
      ...answer,
      repos_total: 1,
      total: 2,
      figures: FIGURES,
      people: [],
      counted_at: COUNTED_AT,
    }));
    mount(t, ROUTES, `/o/${t.org}/pulls`);
    await waitFor(() => expect(screen.getByTestId('pulls.one.total')).toHaveAttribute('data-count', '2'));
    expect(screen.getByTestId('pulls.one.uncounted')).toHaveAttribute('data-count', '1');
    expect(screen.getByTestId('pulls.one.uncounted')).toHaveTextContent('only the ones the platform created');
    expect(catalog('en')['one.uncounted']).not.toContain('in no figure');
    expect(catalog('de')['one.uncounted']).not.toContain('in keiner Zahl');
    expect(catalog('de')['one.uncounted']).toBe(
      'Repositories ohne aktuellen Lesestand: {count}. Von ihren Pull Requests stehen nur die in den Zahlen, die die Plattform erstellt hat, bis der Hub sie wieder liest.',
    );
  });

  it('waits for the user, and names a setting without a repository', async () => {
    const t = await taskWorld();
    await scene(t);
    switches(t, true);
    act(() => t.store.update('me', (me) => ({ ...me, userId: null })));
    mount(t, ROUTES, `/o/${t.org}/pulls`);
    expect(await screen.findByTestId('pulls.screen.loading')).toBeInTheDocument();
    expect(screen.getByTestId('pulls.one.figures')).toHaveAttribute('aria-busy', 'true');
    expect(reads(t, '/open-counts')).toEqual([]);
    cleanup();
    const s = await taskWorld();
    await scene(s);
    switches(s, true);
    s.client.on(`GET /v1/orgs/${s.org}/pulls/open-counts`, () => ({
      repos: [],
      repos_total: 0,
      total: null,
      uncounted: 0,
      figures: null,
      counted_at: null,
    }));
    mount(s, ROUTES, `/o/${s.org}/pulls`);
    expect(await screen.findByTestId('open-pulls.empty')).toBeInTheDocument();
    expect(screen.queryByTestId('pulls.one.figures')).toBeNull();
    // the entry of the production release stands on the list of the release pull requests: the way there stays
    const release = screen.getByRole('link', { name: 'Release pull requests' });
    expect(pathOf(release.getAttribute('href'))).toBe(`/o/${s.org}/pulls/open`);
    expect(paramsOf(release.getAttribute('href'))).toEqual({ person: 'mine', kind: 'release' });
  });

  it('shows a failed read of the linked ones with "Try again", and no persons where the hub names no numbers of them', async () => {
    const t = await taskWorld();
    await scene(t);
    let fail = true;
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => {
      if (fail) throw new Error('down');
      return { items: [], next_cursor: null, total: 1, counts: { ...NONE.counts, open: 1 } };
    });
    switches(t, true);
    mount(t, ROUTES, `/o/${t.org}/pulls?person=all`);
    const section = await screen.findByTestId('pulls.screen');
    expect(await within(section).findByTestId('pulls.error.list')).toBeInTheDocument();
    expect(screen.getByTestId('pulls.summary.figure.open')).toHaveTextContent('–');
    expect(screen.getByTestId('pulls.summary.figure.people')).toBeInTheDocument();
    fail = false;
    fireEvent.click(within(section).getByTestId('pulls.reload'));
    await waitFor(() => expect(screen.getByTestId('pulls.summary.link.open')).toHaveTextContent('1'));
    expect(within(section).queryByTestId('pulls.error.list')).toBeNull();
    // a figure the answer does not hold is a dash, never a zero
    expect(screen.getByTestId('pulls.summary.figure.unknown')).toHaveTextContent('–');
    const dash = screen.getByRole('link', { name: 'State unknown: –' });
    expect(paramsOf(dash.getAttribute('href'))).toEqual({ person: 'all', held: 'unknown' });
    expect(screen.queryByTestId('pulls.one.why')).toBeNull();
    expect(screen.queryByTestId('pulls.summary.figure.people')).toBeNull();
  });

  it('waits for the key of a workgroup, and says so in the place of the linked ones', async () => {
    const t = await taskWorld();
    await scene(t);
    switches(t, true);
    lock(t);
    mount(t, ROUTES, `/o/${t.org}/pulls?person=all`);
    expect(await screen.findByTestId('unlocking')).toBeInTheDocument();
    expect(screen.queryByTestId('pulls.summary')).toBeNull();
    expect(screen.queryByTestId('pulls.lookup')).toBeNull();
    expect(linkReads(t)).toEqual([]);
    await waitFor(() => expect(screen.getByTestId('pulls.one.total')).toHaveAttribute('data-count', '1234'));
  });
});

describe('the reads of the linked lists', () => {
  it('reads the figures of the overview again after a change of a link', async () => {
    const t = await taskWorld();
    await scene(t);
    switches(t, true);
    mount(t, ROUTES, `/o/${t.org}/pulls?person=all`);
    await waitFor(() => expect(screen.getByTestId('pulls.summary.link.open')).toHaveTextContent('22'));
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ ...NONE, counts: { ...NONE.counts, open: 21 } }));
    await act(() => rereadQueries(t.store, t.wg));
    expect(screen.getByTestId('pulls.summary.link.open')).toHaveTextContent('21');
    expect(linkReads(t)).toHaveLength(2);
  });

  /** Lets every read that started answer and every follow-up start, so a count after it is exact. */
  const settle = () =>
    act(async () => {
      for (let round = 0; round < 5; round += 1) await new Promise((resolve) => setTimeout(resolve, 0));
    });

  it('follows the hub while the overview stays open, and shows the total of the list it leads to', async () => {
    const intervals = vi.spyOn(window, 'setInterval');
    const t = await taskWorld();
    await scene(t);
    switches(t, true);
    mount(t, ROUTES, `/o/${t.org}/pulls?person=all`);
    const link = () => screen.getByTestId('pulls.summary.link.open');
    await waitFor(() => expect(link()).toHaveAttribute('data-count', '22'));
    await settle();
    expect(linkReads(t)).toHaveLength(1);
    let open = 30;
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({
      ...NONE,
      total: open,
      counts: { ...NONE.counts, open },
    }));
    // another member changed a link: the hub stored it and says so
    stored(t);
    await waitFor(() => expect(link()).toHaveAttribute('data-count', '30'));
    // a new connection of the live channel, which may have missed such a frame
    open = 31;
    act(() => t.store.update('connection', (connection) => ({ ...connection, round: connection.round + 1 })));
    await waitFor(() => expect(link()).toHaveAttribute('data-count', '31'));
    await settle();
    expect(linkReads(t)).toHaveLength(3);
    // no interval reads them, and neither does what changes no link
    const ticks = intervals.mock.calls.filter(([, ms]) => ms === FALLBACK_MS).map(([tick]) => tick as () => void);
    act(() => ticks.forEach((tick) => tick()));
    act(() => frames.pulls(t.store, { org_id: t.org }));
    stored(t, '0190f000-0000-7000-8000-0000000000ff');
    await settle();
    expect(linkReads(t)).toHaveLength(3);
    fireEvent.click(link());
    expect(await screen.findByTestId('pulls.all.total')).toHaveAttribute('data-total', '31');
  });

  it('takes a merged pull request out of the open list and its total at the frame of the stored state', async () => {
    const t = await taskWorld();
    await scene(t);
    const held = { person_id: t.me.id, state: 'open', state_reason: null, opened_at: COUNTED_AT, opened_known: true };
    const watch = (state: string, at: string) => ({
      ...{ state, checked_at: at, conflict_since: null, told_at: null, current: true },
    });
    const clean = watch('clean', COUNTED_AT);
    const merged = { ...(await sealedRow(t, { task: TASK, ref: A })), ...held, watch: clean };
    const other = { ...(await sealedRow(t, { task: TASK, ref: B })), ...held, watch: clean };
    let items = [merged, other];
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items, next_cursor: null, total: items.length }));
    switches(t, true);
    mount(t, ROUTES, `/o/${t.org}/w/${t.wg}/pulls/all?person=all`);
    await waitFor(() => expect(screen.getAllByTestId('pulls.item')).toHaveLength(2));
    const end = watch('merged', '2026-12-29T11:00:00.000Z');
    act(() => void applyFrame(t.store, 'pr_watch', { wg_id: t.wg, epoch: 1, tag: merged.tag, watch: end }, 0));
    expect(screen.getAllByTestId('pulls.item')[0]).toHaveAttribute('data-state', 'merged');
    items = [other];
    stored(t);
    await waitFor(() => expect(screen.getAllByTestId('pulls.item')).toHaveLength(1));
    expect(screen.getByTestId('pulls.item')).toHaveAttribute('data-pull', 'Org/Lib#8');
    expect(screen.getByTestId('pulls.all.total')).toHaveAttribute('data-total', '1');
    expect(linkReads(t)).toHaveLength(2);
  });

  it('reads the linked figures one at a time with one follow-up, and keeps a failure until the next answer', async () => {
    const t = await taskWorld();
    await scene(t);
    const answers: { readonly resolve: (value: unknown) => void; readonly reject: (error: Error) => void }[] = [];
    t.client.on(
      `GET /v1/workgroups/${t.wg}/pr-links`,
      () => new Promise((resolve, reject) => answers.push({ resolve, reject })),
    );
    const open = (count: number) => ({ ...NONE, total: count, counts: { ...NONE.counts, open: count } });
    switches(t, true);
    mount(t, ROUTES, `/o/${t.org}/pulls?person=all`);
    await waitFor(() => expect(answers).toHaveLength(1));
    answers[0]!.resolve(open(4));
    await waitFor(() => expect(screen.getByTestId('pulls.summary.link.open')).toHaveAttribute('data-count', '4'));
    // the first frame reads at once, and the three that arrive while it runs get one follow-up
    stored(t);
    await waitFor(() => expect(answers).toHaveLength(2));
    for (let ask = 0; ask < 3; ask += 1) stored(t);
    await settle();
    expect(answers).toHaveLength(2);
    answers[1]!.resolve(open(5));
    await waitFor(() => expect(answers).toHaveLength(3));
    // the figure stays while it is read again, also after a failure
    expect(screen.getByTestId('pulls.summary.link.open')).toHaveAttribute('data-count', '5');
    answers[2]!.reject(new HubError('unavailable', 503));
    expect(await screen.findByTestId('pulls.error.list')).toHaveAttribute('data-code', 'unavailable');
    await settle();
    expect(answers).toHaveLength(3);
    stored(t);
    await waitFor(() => expect(answers).toHaveLength(4));
    expect(screen.getByTestId('pulls.error.list')).toBeInTheDocument();
    expect(screen.getByTestId('pulls.summary.link.open')).toHaveAttribute('data-count', '5');
    answers[3]!.resolve(open(6));
    await waitFor(() => expect(screen.getByTestId('pulls.summary.link.open')).toHaveAttribute('data-count', '6'));
    expect(screen.queryByTestId('pulls.error.list')).toBeNull();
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
    const again = linkReads(t).slice(before);
    expect(again.map((call) => queryIn(call.target).get('person'))).toEqual([t.me.id]);
    expect(linkList(t.store.getState().pulls, key).ids).toEqual([]);
    // a list that left the screen is read no more
    forget();
    await setAssignee(t.context, t.org, link, null);
    expect(linkReads(t)).toHaveLength(before + 1);
  });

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
    const one = await second(t);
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

  it('lets a writer link a pull request on the open list alone, whose (i) says what it lists', async () => {
    const t = await taskWorld();
    await scene(t);
    switches(t, true);
    mount(t, ROUTES, page(t, 'all'));
    fireEvent.click(await screen.findByTestId('pulls.link.open'));
    expect(screen.getByTestId('pulls.link.sheet')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('pulls.link.close'));
    expect(screen.queryByTestId('pulls.link.sheet')).toBeNull();
    expect(explained('pulls.all.info')).toContain('In this list you set auto-merge and unlink a pull request');
    cleanup();
    for (const [name, query] of [
      ['obligations', ''],
      ['all', '?held=unknown'],
    ] as const) {
      mount(t, ROUTES, page(t, name, query));
      expect(await screen.findByTestId(`pulls.${name}.title`), name).toBeInTheDocument();
      expect(screen.queryByTestId('pulls.link.open'), name).toBeNull();
      cleanup();
    }
    // who may only read the workgroup links nothing
    const other = await second(t);
    await t.world.batch(t.ada, [{ type: 'grant', subject: t.me.id, wg: other, access: 'read' }]);
    setLog(t.store, t.org, t.world.log!);
    mount(t, ROUTES, `/o/${t.org}/w/${other}/pulls/all`);
    expect(await screen.findByTestId('pulls.empty')).toBeInTheDocument();
    expect(screen.queryByTestId('pulls.link.open')).toBeNull();
  });

  it('asks for one person on the list page, which shows no numbers per person, and keeps the total beside a search', async () => {
    const t = await taskWorld();
    await scene(t);
    const items: Record<string, unknown>[] = [];
    for (let number = 1; number <= 12; number += 1)
      items.push({ ...(await sealedRow(t, { task: TASK, ref: { repo: 'Org/App', number } })), person_id: t.me.id });
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({
      items,
      next_cursor: null,
      total: 12,
      counts: { ...NONE.counts, open: 12 },
      open_people: [],
      stale_people: [],
      open_people_total: 0,
    }));
    switches(t, true);
    mount(t, ROUTES, page(t, 'all', '?state=untold&sort=oldest'));
    expect(await screen.findByTestId('pulls.all.total')).toHaveTextContent(/^12 in total$/);
    expect(linkReads(t).map((call) => queryIn(call.target).get('people'))).toEqual(['1']);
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
    const { router } = mount(t, ROUTES, page(t, 'obligations'));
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

  it('shows the total exactly as the hub stored it, none for null, and a failed further page above the rows', async () => {
    const t = await taskWorld();
    await scene(t);
    const first = { ...(await sealedRow(t, { task: TASK, ref: A })), person_id: t.me.id };
    const next = { ...(await sealedRow(t, { task: TASK, ref: B })), person_id: t.me.id };
    let fail = true;
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, (_body, target) => {
      if (!queryIn(target).has('cursor')) return { items: [first], next_cursor: 'c1', total: 10_001 };
      if (fail) throw new HubError('unavailable', 503);
      return { items: [next], next_cursor: null };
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
    const item = await screen.findByTestId('pulls.item');
    expect(item).toHaveAttribute('data-state', 'open');
    expect(within(item).getByTestId('pulls.state')).not.toHaveClass('sr-only');
    expect(within(item).getByTestId('pulls.age')).toHaveAttribute('data-at', '2026-12-20T08:00:00.000Z');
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
    // the hub has no row to answer "Check again" with, and nothing else acts on a device's link: no menu
    expect(screen.queryByTestId('pulls.actions.more')).toBeNull();
    expect(screen.queryByTestId('pulls.recheck')).toBeNull();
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

  it('shows the stored state and its reason of a link whose address does not open', async () => {
    const t = await taskWorld();
    await scene(t);
    const bare = { ...(await sealedRow(t, { task: TASK, ref: A })), sealed: null, person_id: t.me.id, opened_at: null };
    const items = [
      { ...bare, tag: 'lost', state: 'unknown', state_reason: 'not_core' },
      { ...bare, tag: 'open', state: 'open', state_reason: null },
      { ...bare, tag: 'done', state: 'ended', state_reason: 'merged' },
    ];
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items, next_cursor: null, total: 3 }));
    switches(t, true);
    mount(t, ROUTES, page(t, 'all', '?person=all'));
    await waitFor(() => expect(screen.getAllByTestId('pulls.item')).toHaveLength(3));
    const rows = screen.getAllByTestId('pulls.item');
    expect(rows.map((row) => row.dataset.state)).toEqual(['unknown', 'open', 'merged']);
    expect(rows.map((row) => within(row).getByTestId('pulls.state').textContent)).toEqual([
      'State unknown',
      'Open',
      'Merged',
    ]);
    expect(within(rows[0]!).getByTestId('pulls.unknown-reason')).toHaveAttribute('data-reason', 'not_core');
    for (const row of rows) {
      expect(within(row).getByTestId('pulls.unavailable')).toHaveAttribute('data-code', 'legacy');
      expect(within(row).queryByTestId('pulls.github')).toBeNull();
      expect(within(row).queryByTestId('pulls.kept-updating')).toBeNull();
    }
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
    lock(t);
    for (const name of ['all', 'people', 'obligations']) {
      mount(t, ROUTES, page(t, name));
      expect(await screen.findByTestId(`pulls.${name}.title`), name).toBeInTheDocument();
      expect(screen.getByTestId('unlocking'), name).toBeInTheDocument();
      expect(screen.queryByTestId(`pulls.${name}.count`), name).toBeNull();
      // a link is sealed with the key that is missing
      expect(screen.queryByTestId('pulls.link.open'), name).toBeNull();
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
    const persons = () => screen.getAllByTestId('pulls.people.row').map((item) => item.dataset.person);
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

  it('says that nobody has an open pull request, and never so where the hub answers no numbers per person', async () => {
    const t = await taskWorld();
    await scene(t);
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => NONE);
    switches(t, true);
    mount(t, ROUTES, page(t, 'people'));
    expect(await screen.findByTestId('pulls.people.empty')).toHaveTextContent('No open pull request');
    cleanup();
    act(() => t.store.update('pulls', (pulls) => ({ ...pulls, lists: {} })));
    t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [], next_cursor: null, total: 0 }));
    mount(t, ROUTES, page(t, 'people'));
    expect(await screen.findByTestId('pulls.people.empty')).toHaveTextContent(
      'The breakdown by responsible person is not available here.',
    );
  });
});

describe('the repositories of the setting (switch on)', () => {
  it('reads nothing for "Mine" until the user is known', async () => {
    const t = await taskWorld();
    await scene(t);
    switches(t, true);
    const me = t.store.getState().me.userId;
    act(() => t.store.update('me', (state) => ({ ...state, userId: null })));
    mount(t, ROUTES, `/o/${t.org}/pulls/repos?person=mine`);
    expect(await screen.findByTestId('open-pulls.all')).toBeInTheDocument();
    await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
    expect(countReads(t)).toEqual([]);
    act(() => t.store.update('me', (state) => ({ ...state, userId: me })));
    await waitFor(() => expect(countReads(t).map((query) => query.person)).toEqual([t.me.id]));
  });

  it('counts a chosen person in every workgroup, and keeps the one of the address on every way on', async () => {
    const t = await taskWorld();
    const one = await second(t);
    await scene(t);
    switches(t, true, true);
    mount(t, ROUTES, `/o/${t.org}/pulls/repos?person=mine&age=3d&wg=${one}`);
    await waitFor(() => expect(screen.getAllByTestId('open-pulls.all.row').length).toBeGreaterThan(0));
    expect(countReads(t)).toEqual([{ person: t.me.id, form: '3', age: '3d' }]);
    expect(screen.getByTestId('open-pulls.all.total')).toHaveAttribute('data-total', '17');
    expect(paramsOf(screen.getAllByTestId('open-pulls.all.link')[1]!.getAttribute('href'))).toEqual({
      person: 'mine',
      age: '3d',
      wg: one,
      orepo: 'example-org/r1',
    });
    const back = screen.getByTestId('open-pulls.all.back');
    expect(back).toHaveTextContent('Pull Requests');
    expect(paramsOf(back.getAttribute('href'))).toEqual({ person: 'mine', age: '3d', wg: one });
    cleanup();
    // without a person the setting is counted whole
    mount(t, ROUTES, `/o/${t.org}/pulls/repos?wg=${one}`);
    await waitFor(() => expect(screen.getByTestId('open-pulls.all.total')).toHaveAttribute('data-total', '1234'));
    expect(countReads(t).at(-1)).toEqual({});
  });

  it('shows exactly the repositories without a current count that the hub names, as many as its figure', async () => {
    const t = await taskWorld();
    await scene(t);
    switches(t, true);
    // the hub selects: asked for them it names two of five, whose number is its figure; asked for all it names every
    // one, of which three more have no count (the ones that stand there for the platform's own pull requests alone)
    const every = ['a', 'b', 'c', 'd', 'e'].map((name) => ({ repo: `example-org/${name}`, open: null }));
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-counts`, (_body: unknown, target: string) => ({
      repos: queryIn(target).get('show') === 'uncounted' ? [every[1], every[3]] : every,
      ...(queryIn(target).has('limit') && { repos_total: every.length }),
      total: 9,
      uncounted: 2,
      figures: FIGURES,
      people: [],
      counted_at: COUNTED_AT,
      unreadable_total: 1,
      unreadable: [{ name: 'other-org/closed', reason: 'forbidden' }],
      pending_total: 1,
      pending: [{ name: 'other-org/later', reason: 'not_read_yet' }],
    }));
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls?person=all`);
    fireEvent.click(await screen.findByTestId('pulls.one.uncounted'));
    await waitFor(() =>
      expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Repositories without a current count'),
    );
    expect(router.state.location.pathname).toBe(`/o/${t.org}/pulls/repos`);
    await waitFor(() => expect(screen.getAllByTestId('open-pulls.all.row').length).toBeGreaterThan(0));
    // the read names what the page wants, and the rows are the hub's, neither more nor fewer than its figure
    expect(countReads(t).at(-1)).toEqual({ show: 'uncounted' });
    const rows = screen.getAllByTestId('open-pulls.all.row');
    expect(rows.map((row) => within(row).getByTestId('open-pulls.all.name').textContent)).toEqual([
      'Repository: b',
      'Repository: d',
    ]);
    expect(screen.getByTestId('open-pulls.all.uncounted')).toHaveAttribute('data-count', String(rows.length));
    // no row of a repository outside the figure, and no total of the pull requests of other repositories
    expect(screen.queryByTestId('open-pulls.all.unreadable')).toBeNull();
    expect(screen.queryByTestId('open-pulls.all.pending')).toBeNull();
    expect(screen.queryByTestId('open-pulls.all.total')).toBeNull();
    // the way to every repository keeps the choices and drops the selection
    const all = screen.getByTestId('open-pulls.all.every');
    expect(pathOf(all.getAttribute('href'))).toBe(`/o/${t.org}/pulls/repos`);
    expect(paramsOf(all.getAttribute('href'))).toEqual({ person: 'all' });
    fireEvent.click(all);
    await waitFor(() => expect(screen.getAllByTestId('open-pulls.all.row')).toHaveLength(7));
    expect(countReads(t).at(-1)).toEqual({});
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(
      'All repositories with their open pull requests',
    );
  });

  it('says in its own words why the list of the repositories without a current count is empty', async () => {
    const t = await taskWorld();
    await scene(t);
    switches(t, true);
    let stored: { uncounted: number; uncounted_named?: boolean } = { uncounted: 0, uncounted_named: true };
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-counts`, (_body: unknown, target: string) => ({
      repos: [],
      ...(queryIn(target).has('limit') && { repos_total: 5 }),
      total: 9,
      figures: FIGURES,
      people: [],
      counted_at: COUNTED_AT,
      ...stored,
    }));
    // the hub names them and there is none: every repository has its count
    mount(t, ROUTES, `/o/${t.org}/pulls/repos?show=uncounted&person=all`);
    const none = await screen.findByTestId('open-pulls.uncounted.empty');
    expect(countReads(t).at(-1)).toEqual({ show: 'uncounted' });
    expect(none).toHaveAttribute('data-named', 'true');
    expect(none).toHaveTextContent('Every repository has a current count right now.');
    // never the sentence of an overview without a repository, which is false here: the setting has five
    expect(screen.queryByTestId('open-pulls.empty')).toBeNull();
    expect(screen.getByTestId('open-pulls.all.uncounted')).toHaveAttribute('data-count', '0');
    cleanup();
    // the hub's stored state does not name them yet: the empty list is no statement about the one its figure counts
    stored = { uncounted: 1, uncounted_named: false };
    mount(t, ROUTES, `/o/${t.org}/pulls/repos?show=uncounted&person=all`);
    const unnamed = await screen.findByTestId('open-pulls.uncounted.empty');
    expect(unnamed).toHaveAttribute('data-named', 'false');
    expect(unnamed).toHaveTextContent(
      'The hub has not named these repositories yet. They appear by themselves after its next count.',
    );
    expect(screen.queryByTestId('open-pulls.empty')).toBeNull();
    expect(screen.getByTestId('open-pulls.all.uncounted')).toHaveAttribute('data-count', '1');
    cleanup();
    // Review 2 of #5365: a hub from before the field can answer no row beside a figure above 0, and its answer does
    // not say whether it names them. The page then says only what the answer holds, never that every repository has
    // a current count (red before: the missing field was read as true and the page said exactly that)
    stored = { uncounted: 1 };
    mount(t, ROUTES, `/o/${t.org}/pulls/repos?show=uncounted&person=all`);
    const unknown = await screen.findByTestId('open-pulls.uncounted.empty');
    expect(unknown).toHaveAttribute('data-named', 'unknown');
    expect(unknown).toHaveTextContent(
      'The hub names no repository here. Whether every repository has a current count is not known from this answer.',
    );
    expect(unknown).not.toHaveTextContent('Every repository has a current count');
    expect(screen.queryByTestId('open-pulls.empty')).toBeNull();
    expect(screen.getByTestId('open-pulls.all.uncounted')).toHaveAttribute('data-count', '1');
    cleanup();
    // the same without the field beside a figure of 0: still no statement of the hub, so the same neutral sentence
    stored = { uncounted: 0 };
    mount(t, ROUTES, `/o/${t.org}/pulls/repos?show=uncounted&person=all`);
    expect(await screen.findByTestId('open-pulls.uncounted.empty')).toHaveAttribute('data-named', 'unknown');
    cleanup();
    // every repository: an overview without one keeps its sentence
    mount(t, ROUTES, `/o/${t.org}/pulls/repos?person=all`);
    expect(await screen.findByTestId('open-pulls.empty')).toBeInTheDocument();
    expect(screen.queryByTestId('open-pulls.uncounted.empty')).toBeNull();
    // an answer whose field is no boolean is refused whole
    cleanup();
    stored = { uncounted: 0, uncounted_named: 'yes' as never };
    mount(t, ROUTES, `/o/${t.org}/pulls/repos?show=uncounted&person=all`);
    expect(await screen.findByTestId('open-pulls.failed')).toBeInTheDocument();
    expect(screen.queryByTestId('open-pulls.uncounted.empty')).toBeNull();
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
