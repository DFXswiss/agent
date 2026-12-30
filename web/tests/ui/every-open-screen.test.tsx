// U-WEB-ui-every-open-screen (ADR-1516 section 12): the preview of ten on the one page "Pull Requests" and the list page
// of the open pull requests (`/o/:org/pulls/open`) in jsdom against the core task world and a fake hub. The page asks
// the hub for ten rows and leads to the list page with the hub's total and the chosen filters; the list page reads its
// pages while scrolling, keeps its rows when a page fails and says when it shows a part. The one number of the list page
// is the hub's stored total: shown as answered, also where it disagrees with the rows, and none where the hub has none.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { addKeys, setLog } from '../../src/core/store/slices/orgs';
import { MAX_PAGES } from '../../src/ui/screens/open-pulls/EveryOpenScreen';
import { routes as entryRoutes } from '../../src/ui/screens/open-pulls/routes';
import { routes as workgroupRoutes } from '../../src/ui/screens/pulls/routes';
import { idOf } from '../core/log/world';
import { taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';
import { explained } from './explained';
import { readOn } from './reach';

const ROUTES = [...entryRoutes, ...workgroupRoutes] as never as { path: string; element: never }[];

afterEach(() => cleanup());

const id = (n: number) => `0190f000-0000-7000-8000-${String(n).padStart(12, '0')}`;

/** One row of the hub's answer. */
const row = (n: number) => ({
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
  blockers: [],
  task: null,
  task_hidden: false,
  person_id: null,
  next: 'author',
  work: { kind: 'idle', step: 'no_task', unknown: null, by: null, since: null, until: null, overdue: false },
});

const NOTHING = { total: 0, uncounted: 0, pulls: [], more: false, next: null };

/** The fake hub: `answer` for every list but the one of the release pull requests, which is empty; the queries it was
 *  asked. `features` are switches it has on besides those of the one page. */
function serve(
  t: TaskWorld,
  answer: (query: URLSearchParams) => unknown,
  features: Readonly<Record<string, boolean>> = {},
): URLSearchParams[] {
  act(() =>
    t.store.update('config', (config) => ({
      ...config,
      config: {
        ...config.config,
        features: { pulls_one_page: true, pulls_stale_by_person: true, ...features },
      } as never,
    })),
  );
  const asked: URLSearchParams[] = [];
  t.client.on(`GET /v1/orgs/${t.org}/pull-overview`, () => ({ repos: ['Example-Org/App'], set_at: null }));
  t.client.on(`GET /v1/orgs/${t.org}/pulls/open-counts`, () => ({
    repos: [{ repo: 'Example-Org/App', open: 137 }],
    repos_total: 1,
    total: 137,
    uncounted: 0,
  }));
  t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [], next_cursor: null, total: 0 }));
  t.client.on(`GET /v1/orgs/${t.org}/pulls/open-all`, (_body: unknown, target: string) => {
    const query = new URL(target, 'https://hub.example').searchParams;
    if (query.get('kind') === 'release') return NOTHING;
    asked.push(query);
    return answer(query);
  });
  return asked;
}

describe('the preview on the one page', () => {
  it('asks for ten rows and leads to the list page with the total and the chosen filters', async () => {
    const t = await taskWorld();
    const asked = serve(t, () => ({
      total: 137,
      uncounted: 0,
      pulls: Array.from({ length: 10 }, (_, index) => row(index + 1)),
      more: true,
      next: id(10),
    }));
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls?person=all&ostate=red&osort=oldest`);
    const feature = await screen.findByTestId('pulls.every.feature');
    await waitFor(() => expect(within(feature).getAllByTestId('pulls.every.row')).toHaveLength(10));
    expect(asked.every((query) => query.get('limit') === '10' && query.get('after') === null)).toBe(true);
    const all = within(feature).getByTestId('pulls.every.feature.overview.show-all');
    expect(all).toHaveTextContent('137');
    const target = new URL(all.getAttribute('href')!, 'https://hub.example');
    expect(target.pathname).toBe(`/o/${t.org}/pulls/open`);
    expect(target.searchParams.get('ostate')).toBe('red');
    expect(target.searchParams.get('sort')).toBe('oldest');
    expect(target.searchParams.get('kind')).toBe('feature');
    // the same view on the list page: the hub gets the same filter and order, without the limit of the preview
    await act(() => router.navigate(`${target.pathname}${target.search}`));
    await screen.findByTestId('pulls.open.rows');
    const query = asked.at(-1)!;
    expect([query.get('kind'), query.get('state'), query.get('sort'), query.get('limit')]).toEqual([
      null,
      'red',
      'oldest',
      null,
    ]);
    expect(screen.getByTestId('pulls.open.title')).toHaveTextContent('Feature pull requests');
  });

  it('has no link where the ten rows are the whole list', async () => {
    const t = await taskWorld();
    serve(t, () => ({ total: 1, uncounted: 0, pulls: [row(1)], more: false, next: null }));
    mount(t, ROUTES, `/o/${t.org}/pulls?person=all`);
    const feature = await screen.findByTestId('pulls.every.feature');
    await waitFor(() => expect(within(feature).getAllByTestId('pulls.every.row')).toHaveLength(1));
    expect(within(feature).queryByTestId('pulls.every.feature.overview.show-all')).toBeNull();
  });

  it('shows no number where the hub stores no total', async () => {
    const t = await taskWorld();
    serve(t, () => ({ total: null, uncounted: 0, pulls: [row(1)], more: false, next: null }));
    mount(t, ROUTES, `/o/${t.org}/pulls?person=all&ostate=red&orepo=Example-Org%2FApp`);
    const feature = await screen.findByTestId('pulls.every.feature');
    await waitFor(() => expect(within(feature).getAllByTestId('pulls.every.row')).toHaveLength(1));
    expect(within(feature).queryByTestId('pulls.every.feature.total')).toBeNull();
  });
});

describe('the list page', () => {
  it('states the total of the hub, reads on while scrolling and says when it shows a part', async () => {
    const t = await taskWorld();
    const asked = serve(t, (query) => {
      const after = query.get('after');
      const page = after === null ? 1 : Number(after.slice(-4)) + 1;
      return { total: 100, uncounted: 0, pulls: [row(page)], more: true, next: id(page) };
    });
    mount(t, ROUTES, `/o/${t.org}/pulls/open`);
    await waitFor(() => expect(screen.getAllByTestId('pulls.every.row')).toHaveLength(1));
    expect(screen.getByTestId('pulls.open.total')).toHaveAttribute('data-total', '100');
    // no default: an address without a kind, a person and an age asks for every kind, everyone and every age
    expect(asked[0]!.toString()).toBe('kind=all&form=2');
    for (let pages = 2; pages <= MAX_PAGES; pages += 1) {
      readOn('pulls.open.rows');
      await waitFor(() => expect(screen.getByTestId('pulls.open.rows')).toHaveAttribute('data-total', String(pages)));
      // the first page is not read again for the second
      if (pages === 2) expect(asked.map((query) => query.get('after'))).toEqual([null, id(1)]);
    }
    // the limit of the page, not the number of the rows it holds (40 here)
    expect(screen.getByTestId('pulls.open.capped')).toHaveTextContent('The list shows at most 2,000 pull requests');
  }, 30_000);

  it('shows the total as the hub answers it, also against its rows, counts nothing itself and shows none for null', async () => {
    const t = await taskWorld();
    let total: number | null = 69;
    serve(t, () => ({ total, uncounted: 0, pulls: [row(1), row(2)], more: false, next: null }));
    mount(t, ROUTES, `/o/${t.org}/pulls/open?ostate=red`);
    expect(await screen.findByTestId('pulls.open.total')).toHaveTextContent(/^69 open$/);
    expect(screen.getAllByTestId('pulls.every.row')).toHaveLength(2);
    expect(screen.queryByTestId('pulls.open.count')).toBeNull();
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'Pull 2' } });
    expect(screen.getAllByTestId('pulls.every.row')).toHaveLength(1);
    expect(screen.queryByTestId('pulls.open.count')).toBeNull();
    cleanup();
    total = null;
    mount(t, ROUTES, `/o/${t.org}/pulls/open?ostate=red&onext=hub`);
    await waitFor(() => expect(screen.getAllByTestId('pulls.every.row')).toHaveLength(2));
    expect(screen.queryByTestId('pulls.open.total')).toBeNull();
    expect(screen.queryByTestId('pulls.open.count')).toBeNull();
  });

  it('filters by who acts next and by the kind, and takes both from the address', async () => {
    const t = await taskWorld();
    const asked = serve(t, () => ({ ...NOTHING, total: 1, pulls: [row(1)] }));
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls/open?onext=session`);
    await screen.findByTestId('pulls.every.row');
    expect(asked.at(-1)!.toString()).toBe('kind=all&next=session&form=2');
    await act(() => router.navigate(`/o/${t.org}/pulls/open?kind=feature&onext=hub`));
    await waitFor(() => expect(asked.at(-1)!.toString()).toBe('next=hub&form=2'));
    expect(screen.getByTestId('pulls.open.title')).toHaveTextContent('Feature pull requests');
  });

  it('takes "all" as the kind of a typed address for no filter: no chip, and the address loses it', async () => {
    const t = await taskWorld();
    const asked = serve(t, () => ({ ...NOTHING, total: 1, pulls: [row(1)] }));
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls/open?kind=all&onext=session`);
    await screen.findByTestId('pulls.every.row');
    await waitFor(() => expect(router.state.location.search).toBe('?onext=session'));
    expect(asked.at(-1)!.toString()).toBe('kind=all&next=session&form=2');
    const chips = [...document.querySelectorAll<HTMLElement>('[data-testid$=".chip"]')];
    expect(chips.map((chip) => chip.dataset.key)).toEqual(['onext']);
  });

  it('names the workgroup whose list a chosen person has, and leaves it out without a person', async () => {
    const t = await taskWorld();
    const asked = serve(t, () => ({ ...NOTHING, total: 1, pulls: [row(1)] }));
    mount(t, ROUTES, `/o/${t.org}/pulls/open?person=${t.me.id}&wg=${t.wg}`);
    await screen.findByTestId('pulls.every.row');
    expect([asked.at(-1)!.get('wg'), asked.at(-1)!.get('person')]).toEqual([t.wg, t.me.id]);
    const named = await screen.findByTestId('pulls.open.wg');
    expect(named).toHaveAttribute('data-wg', t.wg);
    expect(named).toHaveTextContent('whose responsible task lies in the workgroup');
    cleanup();
    mount(t, ROUTES, `/o/${t.org}/pulls/open?person=all&wg=${t.wg}`);
    await screen.findByTestId('pulls.every.row');
    expect(asked.at(-1)!.toString()).toBe('kind=all&form=2');
    expect(screen.queryByTestId('pulls.open.wg')).toBeNull();
    // a workgroup the person cannot read has no name here
    cleanup();
    mount(t, ROUTES, `/o/${t.org}/pulls/open?person=${t.me.id}&wg=${id(99)}`);
    await screen.findByTestId('pulls.every.row');
    expect(screen.queryByTestId('pulls.open.wg')).toBeNull();
  });

  it('leads to the list of another workgroup with the chosen person and the filters', async () => {
    const t = await taskWorld();
    const other = await idOf('wg every open');
    await t.world.batch(t.ada, [{ type: 'wg_create', wg: other, epoch: 1 }]);
    setLog(t.store, t.org, t.world.log!);
    addKeys(t.store, t.org, t.world.held.get(t.me.id)!);
    const asked = serve(t, () => ({ ...NOTHING, total: 1, pulls: [row(1)] }));
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls/open?person=${t.me.id}&ostate=red&wg=${t.wg}`);
    const tabs = await screen.findAllByTestId('pulls.level');
    expect(tabs.map((tab) => tab.dataset.wg)).toEqual([t.wg, other]);
    fireEvent.click(tabs[1]!);
    await waitFor(() => expect(asked.at(-1)!.get('wg')).toBe(other));
    expect(asked.at(-1)!.get('person')).toBe(t.me.id);
    expect(router.state.location.pathname).toBe(`/o/${t.org}/pulls/open`);
    expect(new URLSearchParams(router.state.location.search).get('ostate')).toBe('red');
    expect(await screen.findByTestId('pulls.open.wg')).toHaveAttribute('data-wg', other);
  });

  it("shows the hub's one figure for both states of a review, also against its rows", async () => {
    const t = await taskWorld();
    const pulls = [
      { ...row(1), state: 'review_defects' },
      { ...row(2), state: 'review_missing' },
    ];
    const asked = serve(t, () => ({ ...NOTHING, total: 7, pulls }));
    mount(t, ROUTES, `/o/${t.org}/pulls/open?person=${t.me.id}&wg=${t.wg}&ostate=review`);
    expect(await screen.findByTestId('pulls.open.total')).toHaveTextContent(/^7 open$/);
    expect(asked.at(-1)!.toString()).toBe(`kind=all&state=review&person=${t.me.id}&form=2&wg=${t.wg}`);
    expect(screen.getAllByTestId('pulls.every.state').map((state) => state.textContent)).toEqual([
      'Review found defects',
      'Review missing',
    ]);
  });

  it('keeps the rows when a further page fails, and reads it again with "Try again"', async () => {
    const t = await taskWorld();
    let fail = true;
    serve(t, (query) => {
      if (query.get('after') === null) return { total: 2, uncounted: 0, pulls: [row(1)], more: true, next: id(1) };
      if (fail) throw new Error('down');
      return { total: 2, uncounted: 0, pulls: [row(2)], more: false, next: null };
    });
    mount(t, ROUTES, `/o/${t.org}/pulls/open`);
    await waitFor(() => expect(screen.getAllByTestId('pulls.every.row')).toHaveLength(1));
    readOn('pulls.open.rows');
    await screen.findByTestId('pulls.open.rows.retry');
    expect(screen.getAllByTestId('pulls.every.row')).toHaveLength(1);
    fail = false;
    readOn('pulls.open.rows');
    await waitFor(() => expect(screen.getAllByTestId('pulls.every.row')).toHaveLength(2));
  });

  it('shows the release pull requests under their own title, and says when there is none of a kind', async () => {
    const t = await taskWorld();
    serve(t, () => NOTHING);
    const release = { ...row(5), title: 'Staging to main', release: true, base: 'main' };
    const kinds: (string | null)[] = [];
    let some = true;
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-all`, (_body: unknown, target: string) => {
      const kind = new URL(target, 'https://hub.example').searchParams.get('kind');
      kinds.push(kind);
      return some && kind === 'release' ? { ...NOTHING, total: 1, pulls: [release] } : NOTHING;
    });
    mount(t, ROUTES, `/o/${t.org}/pulls/open?kind=release`);
    expect(await screen.findByTestId('pulls.every.row')).toHaveTextContent('Staging to main');
    expect(kinds).toEqual(['release']);
    expect(screen.getByTestId('pulls.open.title')).toHaveTextContent('Release pull requests');
    expect(explained('pulls.open.info')).toContain('A release pull request carries develop to staging');
    expect(screen.getByTestId('pulls.open.total')).toHaveTextContent(/^1 open$/);
    cleanup();
    some = false;
    mount(t, ROUTES, `/o/${t.org}/pulls/open?kind=release`);
    expect(await screen.findByTestId('pulls.open.empty')).toHaveTextContent('No open release pull request matches.');
    cleanup();
    mount(t, ROUTES, `/o/${t.org}/pulls/open`);
    expect(await screen.findByTestId('pulls.open.empty')).toHaveTextContent('No open pull request matches.');
    expect(screen.getByTestId('pulls.open.title')).toHaveTextContent('Open pull requests');
    expect(kinds.at(-1)).toBe('all');
  });

  it('asks for the age of the address where the pages have the filter "Age"', async () => {
    const t = await taskWorld();
    const asked = serve(t, () => ({ ...NOTHING, total: 1, pulls: [row(1)] }), { pulls_age_filter: true });
    mount(t, ROUTES, `/o/${t.org}/pulls/open?age=3d`);
    await screen.findByTestId('pulls.every.row');
    expect(asked.map((query) => query.get('age'))).toEqual(['3d']);
    // the age alone narrows the list as well: the hub's total stays, no number of the rows stands beside it
    expect(screen.getByTestId('pulls.open.total')).toHaveTextContent(/^1 open$/);
    expect(screen.queryByTestId('pulls.open.count')).toBeNull();
  });

  it('waits for the signed-in user before it asks for their own pull requests', async () => {
    const t = await taskWorld();
    const asked = serve(t, () => ({ ...NOTHING, total: 1, pulls: [row(1)] }));
    act(() => t.store.update('me', (me) => ({ ...me, userId: null })));
    mount(t, ROUTES, `/o/${t.org}/pulls/open?person=mine`);
    await screen.findByTestId('pulls.open.title');
    expect(asked).toEqual([]);
    act(() => t.store.update('me', (me) => ({ ...me, userId: t.me.id })));
    await screen.findByTestId('pulls.every.row');
    expect(asked.map((query) => query.get('person'))).toEqual([t.me.id]);
  });

  it('starts again at the first page with another order, and names the repositories without a current read', async () => {
    const t = await taskWorld();
    const asked = serve(t, (query) => {
      const page = query.get('after') === null ? 1 : 2;
      return { total: 9, uncounted: 3, pulls: [row(page)], more: true, next: id(page) };
    });
    mount(t, ROUTES, `/o/${t.org}/pulls/open`);
    expect(await screen.findByTestId('pulls.open.uncounted')).toHaveTextContent(
      'Repositories without a current read: 3.',
    );
    readOn('pulls.open.rows');
    await waitFor(() => expect(screen.getAllByTestId('pulls.every.row')).toHaveLength(2));
    fireEvent.change(screen.getByTestId('pulls.open.sort'), { target: { value: 'oldest' } });
    await waitFor(() => expect(screen.getAllByTestId('pulls.every.row')).toHaveLength(1));
    expect(asked.map((query) => [query.get('sort'), query.get('after')])).toEqual([
      [null, null],
      [null, id(1)],
      ['oldest', null],
    ]);
  });
});
