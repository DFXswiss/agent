// The milestone list in jsdom (ADR-1049 section 9, calm pages of ADR-796): the overview with the hub's counts and at
// most ten open milestones, "Create" for whoever may create one, the way to every milestone; the full list with the
// hub's state and workgroup as filters, its pages, the search over the opened titles and the order by title;
// loading, failures and their retry.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { listAnswer, M1, M2, milestoneRow, TASK } from '../core/milestones/fixtures';
import type { TaskWorld } from '../core/tasks/world';
import { expectNotAvailable, HIDDEN_FAILURES, listPath, milestoneWorld, open, retryLoadError } from './milestones-kit';
import { readOn } from './reach';

/** The target of the newest read of the list. */
const lastList = (t: TaskWorld): string =>
  t.client.calls.filter((call) => call.target.startsWith(`${listPath(t)}?`)).at(-1)!.target;

describe('the overview', () => {
  it('shows the counts and the open milestones with title, state, target, figures and responsible person', async () => {
    const t = await milestoneWorld();
    const answer = await listAnswer(t, [
      milestoneRow(t),
      milestoneRow(t, { id: M2, state: 'at_risk', reasons: ['due_soon'], responsible_id: t.ada.id }),
    ]);
    t.client.on(`GET ${listPath(t)}`, () => ({
      ...answer,
      counts: { open: 2, at_risk: 1, overdue: 3, live: 6, ended: 0, all: 6 },
    }));
    open(t, `/o/${t.org}/milestones`);
    expect(screen.getByTestId('milestones.loading')).toBeInTheDocument();
    const rows = await screen.findAllByTestId('milestones.row');
    expect(t.client.calls.find((call) => call.target.startsWith(listPath(t)))!.target).toBe(
      `${listPath(t)}?state=open&limit=10`,
    );
    expect(rows.map((row) => row.dataset.state)).toEqual(['open', 'at_risk']);
    const first = within(rows[0]!);
    expect(first.getByTestId('milestones.row.link')).toHaveTextContent('Title e1');
    expect(first.getByTestId('milestones.row.link')).toHaveAttribute('href', `/o/${t.org}/milestones/${M1}`);
    expect(first.getByTestId('milestones.row.state')).toHaveTextContent('Open');
    expect(first.getByTestId('milestones.row.figures')).toHaveTextContent(
      '1 of 2 pull requests merged, 1 of 2 checklist items done',
    );
    expect(first.getByTestId('milestones.row.responsible')).toHaveTextContent('Responsible:');
    expect(within(rows[1]!).getByTestId('milestones.row.state')).toHaveAttribute('data-tone', 'warn');
    expect(screen.getByTestId('milestones.overview.figure.open')).toHaveTextContent('2');
    expect(screen.getByTestId('milestones.overview.figure.at_risk')).toHaveTextContent('1');
    expect(screen.getByTestId('milestones.overview.figure.overdue')).toHaveTextContent('3');
    // six open ones fit, and none ended: no way on
    expect(screen.queryByTestId('milestones.open.show-all')).toBeNull();
    expect(screen.queryByTestId('milestones.open.remainder')).toBeNull();
    // an admin creates milestones of the organization; "Every milestone" is the head's quiet tool
    expect(screen.getByTestId('milestones.create')).toHaveAttribute('href', `/o/${t.org}/milestones/new`);
    expect(screen.getByTestId('milestones.every')).toHaveAttribute('href', `/o/${t.org}/milestones/all`);
    // the counts as ring tiles in one card, the open ones in a card of their own
    expect(within(screen.getByTestId('milestones.tiles')).getByTestId('milestones.overview.figures')).toBeVisible();
    expect(screen.getByTestId('milestones.overview.figure.at_risk').querySelector('[data-ring]')).not.toBeNull();
    expect(within(screen.getByTestId('milestones.open')).getAllByTestId('milestones.row')).toHaveLength(2);
    // no number of the rows beside the list's title: the tiles and "Show all" carry the hub's counts (rule E-58)
    expect(screen.queryByTestId('milestones.open.count')).toBeNull();
    // the filter card, once opened: the search narrows the rows shown, no order to choose (the ten rows are a part),
    // "Reset" only while set
    fireEvent.click(screen.getByTestId('milestones.filter.toggle'));
    expect(screen.queryByTestId('milestones.filter.reset')).toBeNull();
    expect(screen.queryByTestId('milestones.filter.sort')).toBeNull();
    fireEvent.change(screen.getByTestId('milestones.filter.search'), { target: { value: 'nothing like it' } });
    await waitFor(() => expect(screen.queryAllByTestId('milestones.row')).toHaveLength(0));
    fireEvent.click(screen.getByTestId('milestones.filter.reset'));
    await waitFor(() => expect(screen.getAllByTestId('milestones.row')).toHaveLength(2));
    // "Reset" is gone, the focus stays in the card
    expect(screen.queryByTestId('milestones.filter.reset')).toBeNull();
    expect(screen.getByTestId('milestones.filter.search')).toHaveFocus();
    // the workgroup is the hub's filter
    expect(screen.getByTestId('milestones.filter.wg')).toHaveValue('');
    // a tile shows only the milestones of its state, as the filter card's state; a second click or "Clear" shows all
    const atRisk = screen.getByTestId('milestones.overview.figure.at_risk');
    expect(atRisk).toHaveAttribute('aria-pressed', 'false');
    fireEvent.click(atRisk);
    expect(atRisk).toHaveAttribute('aria-pressed', 'true');
    await waitFor(() =>
      expect(screen.getAllByTestId('milestones.row').map((node) => node.dataset.milestone)).toEqual([M2]),
    );
    expect(screen.getByTestId('milestones.filter.reset')).toBeVisible();
    fireEvent.click(atRisk);
    await waitFor(() => expect(screen.getAllByTestId('milestones.row')).toHaveLength(2));
    fireEvent.click(screen.getByTestId('milestones.overview.figure.overdue'));
    // none of the rows held is overdue: the sentence of a filtered list
    expect(await screen.findByTestId('milestones.empty')).toHaveTextContent('No entry matches this selection.');
    fireEvent.click(screen.getByTestId('milestones.tiles.clear'));
    await waitFor(() => expect(screen.getAllByTestId('milestones.row')).toHaveLength(2));
    expect(screen.queryByTestId('milestones.tiles.clear')).toBeNull();
  });

  it('reads one workgroup from the hub, searches the titles, and takes each choice back', async () => {
    const t = await milestoneWorld();
    const answer = await listAnswer(t, [milestoneRow(t, { id: M2 }), milestoneRow(t)]);
    t.client.on(`GET ${listPath(t)}`, () => answer);
    const { router } = open(t, `/o/${t.org}/milestones`);
    const titles = () => screen.getAllByTestId('milestones.row.link').map((link) => link.textContent);
    const choose = (field: string, value: string) =>
      fireEvent.change(screen.getByTestId(`milestones.filter.${field}`), { target: { value } });
    await waitFor(() => expect(titles()).toEqual(['Title e2', 'Title e1']));
    expect(router.state.location.search).toBe('');
    fireEvent.click(screen.getByTestId('milestones.filter.toggle'));
    choose('wg', t.wg);
    await waitFor(() => expect(lastList(t)).toBe(`${listPath(t)}?state=open&wg=${t.wg}&limit=10`));
    await waitFor(() => expect(screen.getByTestId('milestones.filter.wg')).toHaveValue(t.wg));
    choose('wg', '');
    await waitFor(() => expect(lastList(t)).toBe(`${listPath(t)}?state=open&limit=10`));
    await waitFor(() => expect(titles()).toHaveLength(2));
    choose('search', 'e1');
    await waitFor(() => expect(titles()).toEqual(['Title e1']));
    // it applies while typing: Enter neither leaves the page nor drops it
    expect(fireEvent.submit(screen.getByTestId('milestones.filters'))).toBe(false);
    expect(titles()).toEqual(['Title e1']);
    choose('search', '');
    await waitFor(() => expect(titles()).toHaveLength(2));
    expect(router.state.location.search).toBe('');
  });

  it('keeps the filter card closed until the magnifier of the head opens it, and a filter set while closed', async () => {
    const t = await milestoneWorld();
    const answer = await listAnswer(t, [milestoneRow(t, { id: M2 }), milestoneRow(t)]);
    t.client.on(`GET ${listPath(t)}`, () => answer);
    const { router } = open(t, `/o/${t.org}/milestones`);
    await waitFor(() => expect(screen.getAllByTestId('milestones.row')).toHaveLength(2));
    const toggle = screen.getByTestId('milestones.filter.toggle');
    const panel = screen.getByTestId('milestones.filter.panel');
    // no card and nothing in its place between the head and the figures
    expect(panel).toBeEmptyDOMElement();
    expect(panel).not.toBeVisible();
    expect(screen.getByTestId('milestones.head').nextElementSibling).toBe(panel);
    expect(panel.nextElementSibling).toBe(screen.getByTestId('milestones.tiles'));
    expect(screen.getByTestId('milestones.head')).toContainElement(toggle);
    // the (i) stands where the stylesheet keeps its target clear of the magnifier's
    expect(screen.getByTestId('milestones.info').parentElement).toHaveClass('filter-head-lead');
    const reads = t.client.of(`GET ${listPath(t)}`).length;
    fireEvent.click(toggle);
    expect(screen.getByRole('search', { name: 'Filter milestones' })).toBeVisible();
    expect(screen.getByTestId('milestones.filter.wg')).toBeVisible();
    const search = screen.getByTestId('milestones.filter.search');
    expect(search).toHaveFocus();
    fireEvent.change(search, { target: { value: 'e1' } });
    fireEvent.keyDown(search, { key: 'Escape' });
    // closed by Escape: the search still narrows the rows and stays in the address, and the button names it
    expect(screen.queryByTestId('milestones.filters')).toBeNull();
    expect(toggle).toHaveFocus();
    expect(toggle).toHaveAccessibleName('Search and filters (1 active)');
    expect(screen.getByTestId('milestones.filter.mark')).toHaveTextContent('1');
    expect(screen.getAllByTestId('milestones.row')).toHaveLength(1);
    expect(router.state.location.hash).toBe('#q=e1');
    // opening and closing asked the hub for nothing
    expect(t.client.of(`GET ${listPath(t)}`)).toHaveLength(reads);
  });

  it.each([
    ['a search', () => '#q=pay', '1'],
    ['a workgroup', (wg: string) => `?wg=${wg}`, '1'],
    ['both and a state', (wg: string) => `?wg=${wg}&state=open#q=pay`, '2'],
  ])('opens the filter card when the address names %s, and marks it once closed', async (_name, rest, mark) => {
    const t = await milestoneWorld();
    const answer = await listAnswer(t, [milestoneRow(t)]);
    t.client.on(`GET ${listPath(t)}`, () => answer);
    open(t, `/o/${t.org}/milestones${rest(t.wg)}`);
    await screen.findByTestId('milestones.tiles');
    expect(screen.getByTestId('milestones.filters')).toBeVisible();
    fireEvent.click(screen.getByTestId('milestones.filter.toggle'));
    expect(screen.queryByTestId('milestones.filters')).toBeNull();
    expect(screen.getByTestId('milestones.filter.mark')).toHaveTextContent(mark);
  });

  it('keeps the filter card closed and unmarked with a state alone, which its tile shows', async () => {
    const t = await milestoneWorld();
    const answer = await listAnswer(t, [milestoneRow(t)]);
    t.client.on(`GET ${listPath(t)}`, () => answer);
    open(t, `/o/${t.org}/milestones?state=at_risk`);
    await screen.findByTestId('milestones.tiles');
    expect(screen.queryByTestId('milestones.filters')).toBeNull();
    expect(screen.queryByTestId('milestones.filter.mark')).toBeNull();
    expect(screen.getByTestId('milestones.filter.toggle')).toHaveAccessibleName('Search and filters');
  });

  it('names the hub\'s number of the open list in "Show all {n}" and of the ended ones on their line', async () => {
    const t = await milestoneWorld();
    const answer = await listAnswer(t, [milestoneRow(t)]);
    t.client.on(`GET ${listPath(t)}`, () => ({
      ...answer,
      counts: { open: 9, at_risk: 2, overdue: 1, live: 12, ended: 4, all: 16 },
    }));
    open(t, `/o/${t.org}/milestones`);
    const all = await screen.findByTestId('milestones.open.show-all');
    expect(all).toHaveTextContent('Show all 12');
    expect(all).toHaveAttribute('href', `/o/${t.org}/milestones/all`);
    const ended = screen.getByTestId('milestones.open.remainder');
    expect(ended).toHaveTextContent('Reached or cancelled: 4');
    expect(ended).toHaveAttribute('href', `/o/${t.org}/milestones/all?state=ended`);
  });

  it('names the number of the state a tile chose while the rows read hold fewer of them', async () => {
    const t = await milestoneWorld();
    const answer = await listAnswer(t, [milestoneRow(t), milestoneRow(t, { id: M2, state: 'at_risk' })]);
    t.client.on(`GET ${listPath(t)}`, () => ({
      ...answer,
      counts: { open: 9, at_risk: 1, overdue: 2, live: 12, ended: 0, all: 12 },
    }));
    open(t, `/o/${t.org}/milestones?state=overdue`);
    // none of the first ten is overdue, two stand behind them
    expect(await screen.findByTestId('milestones.empty')).toBeInTheDocument();
    const all = screen.getByTestId('milestones.open.show-all');
    expect(all).toHaveTextContent('Show all 2');
    expect(all).toHaveAttribute('href', `/o/${t.org}/milestones/all?state=overdue`);
    // the one at risk is shown: nothing more to show
    fireEvent.click(screen.getByTestId('milestones.overview.figure.at_risk'));
    await waitFor(() => expect(screen.getAllByTestId('milestones.row')).toHaveLength(1));
    expect(screen.queryByTestId('milestones.open.show-all')).toBeNull();
    // the tile "Open" shows every open one, and so does its list
    fireEvent.click(screen.getByTestId('milestones.overview.figure.open'));
    const live = await screen.findByTestId('milestones.open.show-all');
    expect(live).toHaveTextContent('Show all 12');
    expect(live).toHaveAttribute('href', `/o/${t.org}/milestones/all?state=open`);
  });

  it('opens the full list with the search, the workgroup and the state of the page', async () => {
    const t = await milestoneWorld();
    const answer = await listAnswer(t, [milestoneRow(t)]);
    // the hub counts within the chosen workgroup
    const counts = (target: string) =>
      new URL(target, 'https://hub').searchParams.get('wg') === t.wg
        ? { open: 9, at_risk: 2, overdue: 1, live: 12, ended: 3, all: 15 }
        : { open: 20, at_risk: 2, overdue: 1, live: 23, ended: 8, all: 31 };
    t.client.on(`GET ${listPath(t)}`, (_body, target) => ({ ...answer, counts: counts(target) }));
    // the state of a tile goes along, and the link names the hub's number of it
    open(t, `/o/${t.org}/milestones?wg=${t.wg}&state=at_risk#q=pay`);
    const all = await screen.findByTestId('milestones.open.show-all');
    expect(all).toHaveTextContent('Show all 2');
    const href = all.getAttribute('href')!;
    const to = new URL(href, 'https://hub');
    expect(to.pathname).toBe(`/o/${t.org}/milestones/all`);
    expect(Object.fromEntries(to.searchParams)).toEqual({ wg: t.wg, state: 'at_risk' });
    expect(to.hash).toBe('#q=pay');
    // "Every milestone" of the head keeps the same filters
    expect(screen.getByTestId('milestones.every')).toHaveAttribute('href', href);
    // the ended ones: their number in the workgroup, and the list the hub is asked for is that workgroup's
    const link = screen.getByTestId('milestones.open.remainder');
    expect(link).toHaveTextContent('Reached or cancelled: 3');
    const ended = new URL(link.getAttribute('href')!, 'https://hub');
    expect(ended.pathname).toBe(`/o/${t.org}/milestones/all`);
    expect(Object.fromEntries(ended.searchParams)).toEqual({ wg: t.wg, state: 'ended' });
    expect(ended.hash).toBe('#q=pay');
    const before = t.client.of(`GET ${listPath(t)}`).length;
    fireEvent.click(link);
    await waitFor(() => expect(t.client.of(`GET ${listPath(t)}`).length).toBeGreaterThan(before));
    const asked = new URL(t.client.of(`GET ${listPath(t)}`)[before]!.target, 'https://hub').searchParams;
    expect([asked.get('state'), asked.get('wg')]).toEqual(['ended', t.wg]);
  });

  it('says when no milestone is open, without tones for zero', async () => {
    const t = await milestoneWorld();
    t.client.on(`GET ${listPath(t)}`, () => ({
      items: [],
      counts: { open: 0, at_risk: 0, overdue: 0, live: 0, ended: 0, all: 0 },
      next_cursor: null,
    }));
    open(t, `/o/${t.org}/milestones`);
    expect(await screen.findByTestId('milestones.empty')).toHaveTextContent('No milestone is open.');
    expect(screen.getByTestId('milestones.overview.figure.at_risk').querySelector('[data-tone]')).toHaveAttribute(
      'data-tone',
      'neutral',
    );
  });

  it.each(HIDDEN_FAILURES)('shows the neutral "not available" page for %s', async (code, status) => {
    const t = await milestoneWorld();
    t.client.on(`GET ${listPath(t)}`, () => {
      throw new HubError(code, status);
    });
    open(t, `/o/${t.org}/milestones`);
    await expectNotAvailable('milestones.error');
  });

  it('shows a failed read as the shared load error and reads again on request', async () => {
    const t = await milestoneWorld();
    let fail = true;
    t.client.on(`GET ${listPath(t)}`, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { items: [], counts: { open: 0, at_risk: 0, overdue: 0, live: 0, ended: 0, all: 0 }, next_cursor: null };
    });
    open(t, `/o/${t.org}/milestones`);
    await screen.findByTestId('milestones.error');
    fail = false;
    await retryLoadError('milestones.error', 'unavailable');
    expect(await screen.findByTestId('milestones.empty')).toBeInTheDocument();
  });

  it('offers no "Create" before the person and the log are known', async () => {
    const t = await milestoneWorld();
    t.client.on(`GET ${listPath(t)}`, () => ({
      items: [],
      counts: { open: 0, at_risk: 0, overdue: 0, live: 0, ended: 0, all: 0 },
      next_cursor: null,
    }));
    act(() => t.store.update('me', (me) => ({ ...me, userId: null })));
    open(t, `/o/${t.org}/milestones`);
    expect(await screen.findByTestId('milestones.empty')).toBeInTheDocument();
    expect(screen.queryByTestId('milestones.create')).toBeNull();
    // and no workgroup to choose
    fireEvent.click(screen.getByTestId('milestones.filter.toggle'));
    const choices = screen.getByTestId('milestones.filter.wg') as HTMLSelectElement;
    expect([...choices.options].map((option) => option.value)).toEqual(['']);
  });
});

describe('every milestone', () => {
  it('lists the open ones and searches the titles', async () => {
    const t = await milestoneWorld();
    const answer = await listAnswer(t, [milestoneRow(t, { id: M2 }), milestoneRow(t)]);
    t.client.on(`GET ${listPath(t)}`, () => answer);
    open(t, `/o/${t.org}/milestones/all`);
    expect(screen.getByTestId('milestones.all.loading')).toBeInTheDocument();
    // before the hub answered, the choices name no number
    const before = screen.getAllByTestId('calm.filter.select').find((select) => select.dataset.key === 'state')!;
    expect([...(before as HTMLSelectElement).options].map((option) => option.textContent)).toEqual([
      'All',
      'Open',
      'At risk',
      'Overdue',
      'Reached or cancelled',
    ]);
    await waitFor(() => expect(screen.getAllByTestId('milestones.row')).toHaveLength(2));
    expect(lastList(t)).toBe(`${listPath(t)}?state=open&limit=50`);
    const titles = () => screen.getAllByTestId('milestones.row.link').map((link) => link.textContent);
    expect(titles()).toEqual(['Title e2', 'Title e1']);
    // the choices of the state with the hub's numbers of the two lists
    const state = screen.getAllByTestId('calm.filter.select').find((select) => select.dataset.key === 'state')!;
    expect([...(state as HTMLSelectElement).options].map((option) => option.textContent)).toEqual([
      'All',
      'Open (3)',
      `At risk (${answer.counts.at_risk})`,
      `Overdue (${answer.counts.overdue})`,
      'Reached or cancelled (1)',
    ]);
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: 'e2' } });
    expect(titles()).toEqual(['Title e2']);
  });

  it('orders by title only once the whole list is read, and keeps the order of the hub until then', async () => {
    const t = await milestoneWorld();
    const M3 = '0190f000-0000-7000-8000-0000000000e3';
    const first = await listAnswer(t, [milestoneRow(t, { id: M3 }), milestoneRow(t, { id: M2 })], {
      next_cursor: 'c1',
    });
    const last = await listAnswer(t, [milestoneRow(t)]);
    let release = () => {};
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    t.client.on(`GET ${listPath(t)}`, async (_body, target) => {
      if (!target.includes('cursor=')) return first;
      await gate;
      return last;
    });
    open(t, `/o/${t.org}/milestones/all`);
    const shown = () => screen.getAllByTestId('milestones.row').map((row) => row.dataset.milestone);
    await waitFor(() => expect(shown()).toEqual([M3, M2]));
    expect(screen.queryByTestId('milestones.all.whole')).toBeNull();
    fireEvent.change(screen.getByTestId('milestones.all.sort'), { target: { value: 'title' } });
    // the further page is read without scrolling, and the part read so far is not sorted, which the page says
    await waitFor(() => expect(lastList(t)).toContain('cursor=c1'));
    expect(shown()).toEqual([M3, M2]);
    expect(screen.getByTestId('milestones.all.whole')).toHaveTextContent('Reading every milestone …');
    await act(async () => release());
    await waitFor(() => expect(shown()).toEqual([M1, M2, M3]));
    expect(screen.queryByTestId('milestones.all.whole')).toBeNull();
  });

  it('reads the ended ones and one workgroup from the hub when the filters ask for them', async () => {
    const t = await milestoneWorld();
    t.client.on(`GET ${listPath(t)}`, () => ({
      items: [],
      counts: { open: 0, at_risk: 0, overdue: 0, live: 0, ended: 0, all: 0 },
      next_cursor: null,
    }));
    open(t, `/o/${t.org}/milestones/all?state=ended&wg=${t.wg}`);
    expect(await screen.findByTestId('milestones.all.empty')).toHaveTextContent('No milestone is reached or cancelled');
    expect(lastList(t)).toBe(`${listPath(t)}?state=ended&wg=${t.wg}&limit=50`);
    const selects = screen.getAllByTestId('calm.filter.select');
    expect(selects.map((select) => select.dataset.key)).toEqual(['state', 'wg']);
    fireEvent.change(selects[0]!, { target: { value: '' } });
    expect(await screen.findByText('No milestone is open.')).toBeInTheDocument();
    expect(lastList(t)).toBe(`${listPath(t)}?state=open&wg=${t.wg}&limit=50`);
  });

  it('reads the open ones of one state, and shows only these of a hub that lists every open one', async () => {
    const t = await milestoneWorld();
    const answer = await listAnswer(t, [milestoneRow(t), milestoneRow(t, { id: M2, state: 'at_risk' })]);
    t.client.on(`GET ${listPath(t)}`, () => answer);
    open(t, `/o/${t.org}/milestones/all?state=at_risk&wg=${t.wg}`);
    const row = await screen.findByTestId('milestones.row');
    expect(row).toHaveAttribute('data-milestone', M2);
    expect(lastList(t)).toBe(`${listPath(t)}?state=open&status=at_risk&wg=${t.wg}&limit=50`);
    const state = screen.getAllByTestId('calm.filter.select').find((select) => select.dataset.key === 'state')!;
    expect(state).toHaveValue('at_risk');
    fireEvent.change(state, { target: { value: 'overdue' } });
    expect(await screen.findByTestId('milestones.all.empty')).toHaveTextContent('No entry matches this selection.');
    // a screen reader hears it as well
    expect(screen.getByTestId('milestones.all.changed')).toHaveTextContent('No entry matches this selection.');
    expect(lastList(t)).toBe(`${listPath(t)}?state=open&status=overdue&wg=${t.wg}&limit=50`);
  });

  it("adds the hub's next page on request and keeps the rows when a further page fails", async () => {
    const t = await milestoneWorld();
    const first = await listAnswer(t, [milestoneRow(t)], { next_cursor: 'c1' });
    const second = await listAnswer(t, [milestoneRow(t, { id: M2 })], { next_cursor: 'c2' });
    let more = 0;
    t.client.on(`GET ${listPath(t)}`, (_body, target) => {
      if (!target.includes('cursor=')) return first;
      more += 1;
      if (more === 2) throw new HubError('unavailable', 503);
      return second;
    });
    open(t, `/o/${t.org}/milestones/all`);
    await waitFor(() => expect(screen.getAllByTestId('milestones.row')).toHaveLength(1));
    readOn('milestones.all.rows');
    await waitFor(() => expect(screen.getAllByTestId('milestones.row')).toHaveLength(2));
    expect(lastList(t)).toContain('cursor=c1');
    readOn('milestones.all.rows');
    expect(await screen.findByTestId('milestones.all.more-error')).toHaveAttribute('data-code', 'unavailable');
    expect(screen.getAllByTestId('milestones.row')).toHaveLength(2);
  });

  it('reads every loaded page again after a reconnect, and keeps the rows when that fails', async () => {
    const t = await milestoneWorld();
    const pages = [
      await listAnswer(t, [milestoneRow(t)], { next_cursor: 'c1' }),
      await listAnswer(t, [milestoneRow(t, { id: M2 })], { next_cursor: 'c2' }),
      await listAnswer(t, [], { next_cursor: null }),
    ];
    const asked: (string | null)[] = [];
    let fail = false;
    let gate: Promise<void> | null = null;
    t.client.on(`GET ${listPath(t)}`, async (_body, target) => {
      const cursor = new URLSearchParams(target.split('?')[1]).get('cursor');
      asked.push(cursor);
      if (cursor === 'c2') await gate;
      if (fail) throw new HubError('unavailable', 503);
      return pages[['c1', 'c2'].indexOf(cursor ?? '') + 1];
    });
    const reconnect = () => act(() => t.store.update('connection', (state) => ({ ...state, round: state.round + 1 })));
    open(t, `/o/${t.org}/milestones/all`);
    await waitFor(() => expect(screen.getAllByTestId('milestones.row')).toHaveLength(1));
    readOn('milestones.all.rows');
    await waitFor(() => expect(screen.getAllByTestId('milestones.row')).toHaveLength(2));
    reconnect();
    await waitFor(() => expect(asked).toEqual([null, 'c1', null, 'c1']));
    expect(screen.getAllByTestId('milestones.row')).toHaveLength(2);
    // a further page that answers after the list was read again is dropped
    let release = () => {};
    gate = new Promise((resolve) => {
      release = resolve;
    });
    readOn('milestones.all.rows');
    await waitFor(() => expect(asked.at(-1)).toBe('c2'));
    fail = true;
    reconnect();
    expect(await screen.findByTestId('milestones.all.more-error')).toHaveAttribute('data-code', 'unavailable');
    fail = false;
    await act(async () => release());
    expect(screen.getByTestId('milestones.all.more-error')).toBeInTheDocument();
    expect(screen.getAllByTestId('milestones.row')).toHaveLength(2);
  });

  it('reads the milestones of one task when the address names it, with the way to every milestone', async () => {
    const t = await milestoneWorld();
    t.client.on(`GET ${listPath(t)}`, () => ({
      items: [],
      counts: { open: 0, at_risk: 0, overdue: 0, live: 0, ended: 0, all: 0 },
      next_cursor: null,
    }));
    open(t, `/o/${t.org}/milestones/all?task=${TASK}`);
    expect(await screen.findByTestId('milestones.all.empty')).toBeInTheDocument();
    expect(lastList(t)).toBe(`${listPath(t)}?state=open&task=${TASK}&limit=50`);
    // the task narrows the list outside the shell: no number of its rows
    expect(screen.queryByTestId('milestones.all.count')).toBeNull();
    expect(screen.getByTestId('milestones.all.task')).toHaveTextContent('Only the milestones of one task.');
    expect(screen.getByTestId('milestones.all.task.reset')).toHaveAttribute('href', `/o/${t.org}/milestones/all`);
  });

  it.each(HIDDEN_FAILURES)(
    'shows the neutral "not available" page for a first read failing %s',
    async (code, status) => {
      const t = await milestoneWorld();
      t.client.on(`GET ${listPath(t)}`, () => {
        throw new HubError(code, status);
      });
      open(t, `/o/${t.org}/milestones/all`);
      await expectNotAvailable('milestones.all.error');
    },
  );

  it('shows a failed first read as the shared load error with its retry', async () => {
    const t = await milestoneWorld();
    let fail = true;
    t.client.on(`GET ${listPath(t)}`, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { items: [], counts: { open: 0, at_risk: 0, overdue: 0, live: 0, ended: 0, all: 0 }, next_cursor: null };
    });
    open(t, `/o/${t.org}/milestones/all`);
    await screen.findByTestId('milestones.all.error');
    fail = false;
    await retryLoadError('milestones.all.error', 'unavailable');
    expect(await screen.findByTestId('milestones.all.empty')).toHaveTextContent('No milestone is open.');
  });
});
