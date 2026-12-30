// U-WEB-ui-pulls-default-filters (ADR-1516 sections 9 and 11, amendment of 2026-12-26): the one page "Pull Requests"
// starts with the reader's own pull requests older than 24 hours, in jsdom against the core task world and a fake hub.
// An address that names no person means "Mine" and one that names no age "> 24h", each for itself; the controls show it
// and no read of the page goes out without both. "All" is `all` in the address, so it stays with a reload, back and a
// link. An address with `#people` or with "No task" (`otask=none`) that names no person starts with everyone. When
// nothing matches, one sentence below the chart offers "Show all", never while the workgroup is locked. Every link of
// the page names both choices, and an address that promises everything names `all`.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { setQueue } from '../../src/core/store/slices/jobs';
import { addKeys, setLog } from '../../src/core/store/slices/orgs';
import { routes as entryRoutes } from '../../src/ui/screens/open-pulls/routes';
import { routes as workgroupRoutes } from '../../src/ui/screens/pulls/routes';
import { idOf } from '../core/log/world';
import { taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';
import { explained } from './explained';

vi.mock('../../src/ui/charts/UPlotChart', () => ({ default: () => <p data-testid="uplot" /> }));

const ROUTES = [...entryRoutes, ...workgroupRoutes] as never as { path: string; element: never }[];
const OTHER = '0190f000-0000-7000-8000-0000000000e1';
const START = Date.parse('2026-12-22T10:00:00.000Z');

afterEach(() => cleanup());

function switches(t: TaskWorld, aged = true) {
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

/** What the fake hub answers: the number of open pull requests for a query, and what fails or waits. */
interface Hub {
  open: (query: URLSearchParams) => number;
  uncounted: number;
  counts: 'answer' | 'fail' | 'wait';
  links: 'answer' | 'fail' | 'wait';
  owed: 'none' | 'more';
}

/** Nothing for a chosen person or age, three pull requests for everyone and every age. */
const onlyAll = (query: URLSearchParams): number => (query.has('person') || query.has('age') ? 0 : 3);

function serve(t: TaskWorld, values: Partial<Hub> = {}): Hub {
  const hub: Hub = { open: onlyAll, uncounted: 0, counts: 'answer', links: 'answer', owed: 'none', ...values };
  const on = (path: string, answer: (query: URLSearchParams) => unknown) =>
    t.client.on(`GET ${path}`, (_body: unknown, target: string) =>
      answer(new URL(target, 'https://hub.example').searchParams),
    );
  const gate = (mode: 'answer' | 'fail' | 'wait', answer: () => unknown) => {
    if (mode === 'fail') throw new HubError('unavailable', 503);
    return mode === 'wait' ? new Promise(() => undefined) : answer();
  };
  on(`/v1/orgs/${t.org}/pulls/open-counts`, (query) =>
    gate(hub.counts, () => {
      const open = hub.open(query);
      return {
        repos: [{ repo: 'example-org/app', open }],
        repos_total: 1,
        total: open,
        uncounted: hub.uncounted,
        counted_at: null,
      };
    }),
  );
  on(`/v1/orgs/${t.org}/pull-overview`, () => ({ repos: ['example-org/app'], set_at: null }));
  on(`/v1/orgs/${t.org}/pulls/open-all`, (query) => ({
    total: hub.open(query),
    uncounted: 0,
    counted_at: null,
    pulls: [],
    more: false,
    next: null,
  }));
  on(`/v1/orgs/${t.org}/pulls/open-list`, (query) => ({
    repo: 'example-org/app',
    open: hub.open(query),
    pulls: [],
    more: false,
    next: null,
    counted_at: null,
  }));
  on(`/v1/orgs/${t.org}/pulls/open-history`, (query) => ({
    slot_seconds: 1800,
    days: 30,
    person: query.has('person') ? t.me.id : null,
    counts: {},
    first_at: new Date(START).toISOString(),
    latest_at: new Date(START + 1_800_000).toISOString(),
    points: [0, 1].map((slot) => ({
      at: new Date(START + slot * 1_800_000).toISOString(),
      open: hub.open(query),
      state: 'complete',
    })),
    ...(query.has('age') && { age: query.get('age'), age_since: new Date(START).toISOString() }),
  }));
  const links = (query: URLSearchParams) =>
    gate(hub.links, () => {
      if (query.get('state') === 'obligation')
        return { items: [], next_cursor: null, total: hub.owed === 'more' ? 1 : 0 };
      const open = hub.open(query);
      return {
        items: [],
        next_cursor: null,
        total: open,
        counts: { open, conflict: 0, untold: 0, waiting: 0, stale: 0 },
        stale_people: [],
        open_people: open === 0 ? [] : [{ person_id: OTHER, count: open }],
        open_people_total: open === 0 ? 0 : 1,
      };
    });
  on(`/v1/workgroups/${t.wg}/pr-links`, links);
  return hub;
}

/** The read of every repository's name for the filter "Repository" of the lists, which no choice changes: the one read of
 *  the counts without a query (the page's own names the first ten, `limit`). */
const namesRepos = (target: string): boolean => target.endsWith('/pulls/open-counts');

/** The queries of every read of the page's data. */
const reads = (t: TaskWorld): URLSearchParams[] =>
  t.client.calls
    .filter((call) => /\/pulls\/open-|\/pr-links\?/.test(call.target) && !namesRepos(call.target))
    .map((call) => new URL(call.target, 'https://hub.example').searchParams);

/** Each part of the page read once at least: the counts, the chart, both lists of every open one, the workgroup's. */
async function allRead(t: TaskWorld) {
  await waitFor(() => {
    const targets = t.client.calls.map((call) => call.target);
    for (const part of ['/open-counts', '/open-history', '/open-all', 'kind=release', 'state=open', 'state=obligation'])
      expect(
        targets.some((target) => target.includes(part)),
        part,
      ).toBe(true);
  });
  await act(async () => {
    for (let round = 0; round < 5; round += 1) await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

const person = () => screen.getByTestId('open-pulls.filter.select');
const age = () => screen.getByTestId('open-pulls.age.choice').dataset.age;
/** The query of a link, without the section its fragment names. */
const searchOf = (element: HTMLElement) =>
  Object.fromEntries(new URL(element.getAttribute('href')!, 'https://hub.example').searchParams);

describe('the page without a choice in the address', () => {
  it('shows "Mine" and "> 24h" as chosen, reads nothing without them and leaves the address as it is', async () => {
    const t = await taskWorld();
    serve(t);
    switches(t);
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls`);
    expect(await screen.findByTestId('open-pulls.age.choice')).toBeInTheDocument();
    // from the first picture on
    expect(person()).toHaveValue('mine');
    expect(age()).toBe('24h');
    expect(
      within(screen.getByTestId('open-pulls.age.choice')).getByTestId('open-pulls.age.choice.24h'),
    ).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByTestId('open-pulls.filter.chip')).toHaveAttribute('data-key', 'person');
    await allRead(t);
    expect(reads(t).filter((query) => !query.has('person') || query.get('age') !== '24h')).toEqual([]);
    expect(new Set(reads(t).map((query) => query.get('person')))).toEqual(new Set(['mine', t.me.id]));
    expect(screen.queryByTestId('pulls.one.people')).toBeNull();
    expect(router.state.location.search).toBe('');
  });

  it('applies to every workgroup, also with the workgroup in the address', async () => {
    const t = await taskWorld();
    serve(t);
    switches(t);
    mount(t, ROUTES, `/o/${t.org}/pulls?wg=${t.wg}`);
    await allRead(t);
    expect(person()).toHaveValue('mine');
    expect(reads(t).every((query) => query.has('person') && query.get('age') === '24h')).toBe(true);
  });

  it('reads nothing of everyone while the signed-in person is not known, and theirs once it is', async () => {
    const t = await taskWorld();
    serve(t);
    switches(t);
    const me = t.store.getState().me.userId;
    act(() => t.store.update('me', (state) => ({ ...state, userId: null })));
    mount(t, ROUTES, `/o/${t.org}/pulls`);
    expect(await screen.findByTestId('open-pulls.age.choice')).toBeInTheDocument();
    await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
    // the chart alone, which asks for the caller's own by name
    expect(reads(t).every((query) => query.get('person') === 'mine' && query.get('age') === '24h')).toBe(true);
    act(() => t.store.update('me', (state) => ({ ...state, userId: me })));
    await allRead(t);
    expect(reads(t).every((query) => query.has('person') && query.get('age') === '24h')).toBe(true);
  });

  it('starts with the own pull requests of every age while the hub has no age filter', async () => {
    const t = await taskWorld();
    serve(t);
    switches(t, false);
    mount(t, ROUTES, `/o/${t.org}/pulls`);
    await allRead(t);
    expect(person()).toHaveValue('mine');
    expect(screen.queryByTestId('open-pulls.age')).toBeNull();
    expect(reads(t).every((query) => query.has('person') && !query.has('age'))).toBe(true);
  });
});

describe('the page with a choice in the address', () => {
  it.each([
    ['?person=all', '', '24h'],
    [`?person=${OTHER}`, OTHER, '24h'],
    ['?age=all', 'mine', ''],
    ['?age=7d', 'mine', '7d'],
    ['?age=stale', 'mine', '24h'],
    ['?person=all&age=all', '', ''],
    // an empty or unknown value names nothing
    ['?person=&age=', 'mine', '24h'],
    ['?person=nobody&age=30d', 'mine', '24h'],
  ])('%s: each filter it does not name takes its default', async (search, chosen, chosenAge) => {
    const t = await taskWorld();
    serve(t);
    switches(t);
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls${search}`);
    await allRead(t);
    expect(person()).toHaveValue(chosen);
    expect(age()).toBe(chosenAge);
    expect(reads(t).every((query) => query.has('person') === (chosen !== ''))).toBe(true);
    expect(reads(t).every((query) => (query.get('age') ?? '') === chosenAge)).toBe(true);
    // `all` is a value of the address only
    expect(t.client.calls.filter((call) => /[?&](person|age)=all/.test(call.target))).toEqual([]);
    expect(router.state.location.search).toBe(search);
  });

  it('keeps "All" with a reload and with back and forward', async () => {
    const t = await taskWorld();
    serve(t);
    switches(t);
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls`);
    await allRead(t);
    fireEvent.change(person(), { target: { value: '' } });
    await waitFor(() => expect(router.state.location.search).toBe('?person=all'));
    fireEvent.click(screen.getByTestId('open-pulls.age.choice.'));
    await waitFor(() => expect(router.state.location.search).toBe('?person=all&age=all'));
    expect([(person() as HTMLSelectElement).value, age()]).toEqual(['', '']);
    // back takes the age's choice back, forward brings it again
    await act(() => router.navigate(-1));
    await waitFor(() => expect(age()).toBe('24h'));
    expect(person()).toHaveValue('');
    await act(() => router.navigate(1));
    await waitFor(() => expect(age()).toBe(''));
    // the same address in a new page, which knows nothing of the one before
    const { search } = router.state.location;
    cleanup();
    const fresh = await taskWorld();
    serve(fresh);
    switches(fresh);
    mount(fresh, ROUTES, `/o/${fresh.org}/pulls${search}`);
    await allRead(fresh);
    expect([(person() as HTMLSelectElement).value, age()]).toEqual(['', '']);
    expect(reads(fresh).every((query) => !query.has('person') && !query.has('age'))).toBe(true);
  });

  it('names the default when it is chosen again, and takes the person off with the chip and with "Reset"', async () => {
    const t = await taskWorld();
    serve(t);
    switches(t);
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls?person=all&age=all`);
    await allRead(t);
    fireEvent.change(person(), { target: { value: 'mine' } });
    await waitFor(() => expect(router.state.location.search).toBe('?person=mine&age=all'));
    fireEvent.click(screen.getByTestId('open-pulls.age.choice.24h'));
    await waitFor(() => expect(router.state.location.search).toBe('?person=mine&age=24h'));
    fireEvent.click(screen.getByTestId('open-pulls.filter.chip'));
    await waitFor(() => expect(router.state.location.search).toBe('?person=all&age=24h'));
    // the chip and "Reset" of the default as well
    for (const control of ['open-pulls.filter.chip', 'open-pulls.filter.reset']) {
      await act(() => router.navigate(`/o/${t.org}/pulls`));
      await waitFor(() => expect(person()).toHaveValue('mine'));
      fireEvent.click(screen.getByTestId(control));
      await waitFor(() => expect(router.state.location.search).toBe('?person=all'));
      expect(person()).toHaveValue('');
    }
  });
});

describe('an address that leads to the numbers per person', () => {
  /** Mounts the page at `address` and answers the IDs of the elements it scrolled to. */
  async function opened(t: TaskWorld, address: string) {
    const scrolled: string[] = [];
    const before = Element.prototype.scrollIntoView;
    Element.prototype.scrollIntoView = function (this: Element) {
      scrolled.push(this.id);
    };
    try {
      const { router } = mount(t, ROUTES, address);
      await allRead(t);
      return { router, scrolled };
    } finally {
      Element.prototype.scrollIntoView = before;
    }
  }

  it.each(['#people', '#people&q=app'])('%s: shows them of everyone, with the default age', async (hash) => {
    const t = await taskWorld();
    serve(t, { open: () => 2 });
    switches(t);
    const { router, scrolled } = await opened(t, `/o/${t.org}/pulls?wg=${t.wg}${hash}`);
    expect(await screen.findByTestId('pulls.one.person')).toHaveAttribute('data-person', OTHER);
    expect(scrolled).toEqual(['people']);
    expect([(person() as HTMLSelectElement).value, age()]).toEqual(['', '24h']);
    // no read of one person's in between
    expect(reads(t).filter((query) => query.has('person') || query.get('age') !== '24h')).toEqual([]);
    expect([router.state.location.search, router.state.location.hash]).toEqual([`?wg=${t.wg}`, hash]);
  });

  it.each([
    ['?person=mine', 'mine'],
    [`?person=${OTHER}`, OTHER],
  ])('%s: a person it names wins', async (search, chosen) => {
    const t = await taskWorld();
    serve(t, { open: () => 2 });
    switches(t);
    await opened(t, `/o/${t.org}/pulls${search}#people`);
    expect(person()).toHaveValue(chosen);
    expect(screen.queryByTestId('pulls.one.people')).toBeNull();
    expect(reads(t).every((query) => query.has('person') && query.get('age') === '24h')).toBe(true);
  });

  it('keeps the person through the age, and takes "Mine" and "All" chosen there', async () => {
    const t = await taskWorld();
    serve(t, { open: () => 2 });
    switches(t);
    const { router } = await opened(t, `/o/${t.org}/pulls#people`);
    fireEvent.click(screen.getByTestId('open-pulls.age.choice.7d'));
    await waitFor(() => expect(router.state.location.search).toBe('?age=7d'));
    expect(person()).toHaveValue('');
    fireEvent.change(person(), { target: { value: 'mine' } });
    await waitFor(() => expect(person()).toHaveValue('mine'));
    expect(new URLSearchParams(router.state.location.search).get('person')).toBe('mine');
    fireEvent.click(screen.getByTestId('open-pulls.filter.chip'));
    await waitFor(() => expect(person()).toHaveValue(''));
    expect(new URLSearchParams(router.state.location.search).get('person')).toBe('all');
    // the fragment of another section keeps the default
    await act(() => router.navigate(`/o/${t.org}/pulls#list`));
    await waitFor(() => expect(person()).toHaveValue('mine'));
  });
});

describe('an address that names "No task"', () => {
  /** The `person` of every read of the list of every open pull request. */
  const listed = (t: TaskWorld) =>
    t.client.calls
      .filter((call) => call.target.includes('/pulls/open-all'))
      .map((call) => new URL(call.target, 'https://hub.example').searchParams.get('person'));

  it.each([
    ['?otask=none', '24h'],
    ['?age=7d&otask=none', '7d'],
  ])('%s#open: shows those of everyone, with the control and the age of the page', async (search, chosenAge) => {
    const t = await taskWorld();
    serve(t);
    switches(t);
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls${search}#open`);
    await allRead(t);
    expect([(person() as HTMLSelectElement).value, age()]).toEqual(['', chosenAge]);
    expect(new Set(listed(t))).toEqual(new Set(['none']));
    // the filter stands in the bar of the list as chosen
    const chips = within(screen.getByTestId('pulls.every')).getAllByTestId('pulls.every.filter.chip');
    expect(chips.map((chip) => chip.dataset.key)).toEqual(['otask']);
    // every other read is everyone's, none of one person's in between
    expect(reads(t).filter((query) => !['none', null].includes(query.get('person')))).toEqual([]);
    expect(reads(t).every((query) => query.get('age') === chosenAge)).toBe(true);
    expect([router.state.location.search, router.state.location.hash]).toEqual([search, '#open']);
  });

  it.each([
    ['?person=mine&otask=none', 'mine'],
    [`?person=${OTHER}&otask=none`, OTHER],
    // only "No task" itself means everyone
    ['?otask=other', 'mine'],
  ])('%s: the person of the page stays', async (search, chosen) => {
    const t = await taskWorld();
    serve(t);
    switches(t);
    mount(t, ROUTES, `/o/${t.org}/pulls${search}#open`);
    await allRead(t);
    expect(person()).toHaveValue(chosen);
    expect(new Set(listed(t))).toEqual(new Set([chosen === 'mine' ? t.me.id : chosen]));
  });
});

describe('the page of one repository with "Mine" in its address', () => {
  it('reads nothing while the signed-in person is not known, and theirs once it is', async () => {
    const t = await taskWorld();
    serve(t);
    switches(t);
    const me = t.store.getState().me.userId;
    act(() => t.store.update('me', (state) => ({ ...state, userId: null })));
    mount(t, ROUTES, `/o/${t.org}/pulls/repos/example-org/app?person=mine`);
    expect(await screen.findByTestId('open-pulls.repo')).toBeInTheDocument();
    await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
    expect(reads(t)).toEqual([]);
    act(() => t.store.update('me', (state) => ({ ...state, userId: me })));
    await waitFor(() => expect(reads(t).length).toBeGreaterThan(0));
    expect(new Set(reads(t).map((query) => query.get('person')))).toEqual(new Set([t.me.id]));
  });
});

describe('nothing matches the filters', () => {
  it('takes the sentence away once the workgroup is locked', async () => {
    const t = await taskWorld();
    serve(t);
    switches(t);
    mount(t, ROUTES, `/o/${t.org}/pulls`);
    expect(await screen.findByTestId('pulls.one.nothing')).toBeInTheDocument();
    // every answer stays in the store; only the key of the workgroup's epoch is gone
    act(() => {
      t.store.update('orgs', (orgs) => ({
        ...orgs,
        byId: { ...orgs.byId, [t.org]: { ...orgs.byId[t.org]!, keys: new Map() } },
      }));
      setQueue(t.store, t.org, { running: null, waiting: 0, last: { name: 'catch-up', ok: true, code: null, at: 1 } });
    });
    expect(await screen.findByTestId('unlocking')).toBeInTheDocument();
    expect(screen.queryByTestId('pulls.one.nothing')).toBeNull();
  });

  it('says so once directly below the chart, and "Show all" names both filters in one entry of the history', async () => {
    const t = await taskWorld();
    serve(t);
    switches(t);
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls`);
    const nothing = await screen.findByTestId('pulls.one.nothing');
    expect(nothing).toHaveTextContent('Nothing matches these filters.');
    expect(within(nothing).getAllByRole('button')).toHaveLength(1);
    expect(screen.getByTestId('open-pulls.person').nextElementSibling).toBe(screen.getByTestId('open-pulls.history'));
    expect(screen.getByTestId('open-pulls.history').nextElementSibling).toBe(nothing);
    fireEvent.click(within(nothing).getByRole('button', { name: 'Show all' }));
    await waitFor(() => expect(router.state.location.search).toBe('?person=all&age=all'));
    expect(screen.queryByTestId('pulls.one.nothing')).toBeNull();
    expect(document.activeElement).toBe(person());
    await waitFor(() => expect(screen.getByTestId('open-pulls.overview.figure.total')).toHaveTextContent('3'));
    await act(() => router.navigate(-1));
    await waitFor(() => expect(router.state.location.search).toBe(''));
    expect(person()).toHaveValue('mine');
    expect(age()).toBe('24h');
  });

  it('says it in German, and names the person alone while the hub has no age filter', async () => {
    const t = await taskWorld();
    serve(t);
    switches(t, false);
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls`, 'de');
    const nothing = await screen.findByTestId('pulls.one.nothing');
    expect(nothing).toHaveTextContent('Nichts passt zu diesen Filtern.');
    fireEvent.click(within(nothing).getByRole('button', { name: 'Alle anzeigen' }));
    await waitFor(() => expect(router.state.location.search).toBe('?person=all'));
  });

  it.each<[string, Partial<Hub>, string]>([
    ['the repositories are read', { counts: 'wait' }, ''],
    ['the read of the repositories failed', { counts: 'fail' }, ''],
    ['the workgroup is read', { links: 'wait' }, ''],
    ['the read of the workgroup failed', { links: 'fail' }, ''],
    ['a repository has no current count', { uncounted: 1 }, ''],
    ['a merged one matches', { owed: 'more' }, ''],
    ['something matches', { open: () => 1 }, ''],
    ['both filters are on "All" already', { open: () => 0 }, '?person=all&age=all'],
  ])('says nothing while %s', async (_name, values, search) => {
    const t = await taskWorld();
    serve(t, values);
    switches(t);
    mount(t, ROUTES, `/o/${t.org}/pulls${search}`);
    await allRead(t);
    expect(screen.queryByTestId('pulls.one.nothing')).toBeNull();
  });
});

describe('the links of the page', () => {
  it('name both choices to a repository and back, "All" as well', async () => {
    const t = await taskWorld();
    serve(t);
    switches(t);
    for (const [search, named] of [
      ['', { person: 'mine', age: '24h' }],
      ['?person=all&age=all', { person: 'all', age: 'all' }],
      [`?person=${OTHER}`, { person: OTHER, age: '24h' }],
    ] as const) {
      mount(t, ROUTES, `/o/${t.org}/pulls${search}`);
      const link = await screen.findByTestId('open-pulls.name');
      expect(searchOf(link), search).toEqual(named);
      const href = link.getAttribute('href')!;
      cleanup();
      mount(t, ROUTES, href);
      const back = await screen.findByTestId('open-pulls.repo.back');
      expect(back.getAttribute('href')!.split('?')[0]).toBe(`/o/${t.org}/pulls`);
      expect(searchOf(back), search).toEqual(named);
      cleanup();
    }
    // the page of one repository has no default: without a choice it shows all, and leads back to all
    const from = t.client.calls.length;
    mount(t, ROUTES, `/o/${t.org}/pulls/repos/example-org/app`);
    expect(searchOf(await screen.findByTestId('open-pulls.repo.back'))).toEqual({ person: 'all', age: 'all' });
    await waitFor(() => expect(t.client.calls.length).toBeGreaterThan(from));
    expect(screen.getByTestId('calm.filter.select')).toHaveValue('');
    expect(age()).toBe('');
    expect(t.client.calls.slice(from).every((call) => !/[?&](person|age)=/.test(call.target))).toBe(true);
  });

  it('name both choices to another workgroup, and a person with the age that is shown', async () => {
    const t = await taskWorld();
    const one = await idOf('wg default filters');
    await t.world.batch(t.ada, [{ type: 'wg_create', wg: one, epoch: 1 }]);
    setLog(t.store, t.org, t.world.log!);
    addKeys(t.store, t.org, t.world.held.get(t.me.id)!);
    serve(t);
    t.client.on(`GET /v1/workgroups/${one}/pr-links`, () => ({ items: [], next_cursor: null }));
    switches(t);
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls`);
    const tabs = await screen.findAllByTestId('pulls.level');
    fireEvent.click(tabs[1]!);
    await waitFor(() => expect(router.state.location.search).toBe(`?person=mine&age=24h&wg=${one}`));
    cleanup();
    // everyone's numbers of the default age: a person's link keeps that age
    const u = await taskWorld();
    serve(u, { open: () => 2 });
    switches(u);
    mount(u, ROUTES, `/o/${u.org}/pulls?person=all`);
    expect(searchOf(await screen.findByTestId('pulls.one.person'))).toEqual({ person: OTHER, age: '24h' });
  });

  it('and the reads keep the chosen workgroup, which goes to the hub with a person only', async () => {
    const t = await taskWorld();
    const one = await idOf('wg default filters');
    await t.world.batch(t.ada, [{ type: 'wg_create', wg: one, epoch: 1 }]);
    setLog(t.store, t.org, t.world.log!);
    addKeys(t.store, t.org, t.world.held.get(t.me.id)!);
    serve(t);
    t.client.on(`GET /v1/workgroups/${one}/pr-links`, () => ({ items: [], next_cursor: null, total: 0 }));
    switches(t);
    /** The route, the person, the workgroup and the form of every read of the hub's four routes since the call `from`. */
    const asked = (from = 0) =>
      t.client.calls.slice(from).flatMap((call) => {
        const { pathname, searchParams } = new URL(call.target, 'https://hub.example');
        const part = /\/pulls\/(open-[a-z]+)$/.exec(pathname)?.[1];
        if (part === undefined || namesRepos(call.target)) return [];
        const [person, wg, form] = ['person', 'wg', 'form'].map((name) => searchParams.get(name));
        return [{ part, person, wg, form }];
      });
    // more pull requests than the preview shows, so it leads to the list page
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-all`, () => ({
      total: 11,
      uncounted: 0,
      counted_at: null,
      pulls: [],
      more: false,
      next: null,
    }));
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls?person=${OTHER}&wg=${one}`);
    await allRead(t);
    expect(new Set(asked().map((read) => read.part))).toEqual(new Set(['open-counts', 'open-history', 'open-all']));
    expect(asked().every((read) => read.person === OTHER && read.wg === one && read.form === '2')).toBe(true);
    expect(explained('open-pulls.history.info')).toContain('in the chosen workgroup');
    // the links to a repository, to every repository and to every open pull request
    const named = { person: OTHER, age: '24h', wg: one };
    const repo = await screen.findByTestId('open-pulls.name');
    expect(searchOf(repo)).toEqual(named);
    const every = await screen.findByTestId('pulls.every.feature.overview.show-all');
    expect(searchOf(every)).toEqual(named);
    const pages: [string, string, string][] = [
      [repo.getAttribute('href')!, 'open-list', 'open-pulls.repo.back'],
      [every.getAttribute('href')!, 'open-all', 'pulls.open.back'],
      [`/o/${t.org}/pulls/repos?person=${OTHER}&age=24h&wg=${one}`, 'open-counts', 'open-pulls.all.back'],
    ];
    for (const [href, part, back] of pages) {
      const from = t.client.calls.length;
      await act(() => router.navigate(href));
      // each list page asks for the same workgroup and leads back to it
      expect(searchOf(await screen.findByTestId(back)), href).toEqual(named);
      await waitFor(() => expect(asked(from).some((read) => read.part === part)).toBe(true));
      expect(asked(from).every((read) => read.person === OTHER && read.wg === one && read.form === '2')).toBe(true);
    }
    expect(searchOf(await screen.findByTestId('open-pulls.all.link'))).toEqual(named);
    // without a person, and for those of no task, the figures are no workgroup's
    for (const search of ['person=all', 'person=all&otask=none']) {
      const from = t.client.calls.length;
      await act(() => router.navigate(`/o/${t.org}/pulls?${search}&wg=${one}`));
      await waitFor(() =>
        expect(new Set(asked(from).map((read) => read.part))).toEqual(
          new Set(search.includes('otask') ? ['open-all'] : ['open-counts', 'open-history', 'open-all']),
        ),
      );
      expect(asked(from).every((read) => read.wg === null)).toBe(true);
    }
  });

  it('name nothing where a former landing page leads, and keep the query of a list page', async () => {
    const t = await taskWorld();
    serve(t);
    switches(t);
    const cases: [string, string, string][] = [
      [`/o/${t.org}/w/${t.wg}/pulls`, '/pulls', `?wg=${t.wg}`],
      [`/o/${t.org}/open-pulls`, '/pulls', ''],
      [`/o/${t.org}/open-pulls/all`, '/pulls/repos', ''],
      [`/o/${t.org}/pulls/all?person=mine`, `/w/${t.wg}/pulls/all`, '?person=mine'],
      [`/o/${t.org}/w/${t.wg}/pulls/obligations?age=3d`, `/w/${t.wg}/pulls/obligations`, '?age=3d'],
    ];
    for (const [from, path, search] of cases) {
      const { router } = mount(t, ROUTES, from);
      await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${t.org}${path}`));
      expect(router.state.location.search, from).toBe(search);
      cleanup();
    }
  });

  it.each([
    ['all', 'pulls.all'],
    ['obligations', 'pulls.obligations'],
    ['people', 'pulls.people'],
  ])('lead back from the list page /pulls/%s, which has no default, with both named', async (page, list) => {
    const t = await taskWorld();
    serve(t);
    switches(t);
    const from = t.client.calls.length;
    mount(t, ROUTES, `/o/${t.org}/w/${t.wg}/pulls/${page}`);
    const back = await screen.findByTestId(`${list}.back`);
    expect(back.getAttribute('href')!.split('?')[0]).toBe(`/o/${t.org}/pulls`);
    expect(searchOf(back)).toEqual({ person: 'all', age: 'all', wg: expect.stringContaining(t.wg) as string });
    await waitFor(() =>
      expect(t.client.calls.slice(from).some((call) => call.target.includes('/pr-links?'))).toBe(true),
    );
    // without a choice in the address it shows all: no read names a person or an age
    expect(t.client.calls.slice(from).every((call) => !/[?&](person|age)=/.test(call.target))).toBe(true);
  });
});
