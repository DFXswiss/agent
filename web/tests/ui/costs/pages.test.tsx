// U-WEB-ui-costs (ADR-1010, 06-web.md section 9.3): the sub-pages of the cost monitoring - every person
// (`?part=people`) with a search by name, every task of the period (`?part=tasks`) with its responsible person, and one
// person's page, the drill-down person -> tasks -> task consumption: the person's headline figures, split and course,
// the first ten tasks with "Show all {n}" to the list of all of them, which reads on through the hub's cursor, each
// linking to the task's tab "Consumption" where readable. Each keeps the period of the overview in the address and its way back; loading, failure and the empty
// period as on the overview.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { localTimeZone } from '../../../src/core/i18n';
import { HubError } from '../../../src/core/net/signedFetch';
import { REFRESH_MS } from '../../../src/ui/shell/header/billing';
import {
  ADA,
  BOB,
  FROM,
  ORG,
  overview,
  person,
  personAnswer,
  personTask,
  TASK_A,
  TASK_B,
  TO,
  topTask,
} from '../../core/costs/fixtures';
import { open, paramsOf, reconnect, showPage } from './world';
import { readOn } from '../reach';

vi.mock('../../../src/ui/charts/UPlotChart', () => ({ default: () => <p data-testid="uplot" /> }));
vi.mock('../../../src/ui/pulls/hooks', () => ({ useTaskTitle: () => ({ status: 'missing' }) }));

const COSTS = `/o/${ORG}/costs`;
const task = (index: number) => `0190f000-0000-7000-8000-0000000002${String(index).padStart(2, '0')}`;

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  showPage('visible');
});

describe('every person', () => {
  it('lists every person of the hub in its order, searchable by name, with the period kept', async () => {
    const { targets } = open(`${COSTS}/people?period=7d`, () => overview());
    await waitFor(() => expect(screen.getAllByTestId('costs.person.row')).toHaveLength(2));
    expect(paramsOf(targets()[0]!)).toMatchObject({ period: '7d', part: 'people' });
    expect(screen.getByTestId('costs.people.page.title')).toHaveTextContent('Costs per person');
    expect(screen.getByTestId('costs.people.page.back')).toHaveAttribute('href', `${COSTS}?period=7d`);
    expect(screen.getByTestId('costs.period.7d')).toHaveAttribute('aria-checked', 'true');
    const links = screen.getAllByTestId('costs.person.link');
    expect(links.map((link) => [link.textContent, link.getAttribute('href')])).toEqual([
      ['Ada Lovelace', `${COSTS}/people/${ADA}?period=7d`],
      ['Bob Builder', `${COSTS}/people/${BOB}?period=7d`],
    ]);
    // the hub's share of the computed costs, which the overview leaves out
    expect(
      within(screen.getAllByTestId('costs.person.row')[0]!).getByTestId('costs.person.computed-share'),
    ).toHaveAccessibleName(/: 50 %$/);
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search by name' }), { target: { value: 'bob' } });
    await waitFor(() => expect(screen.getAllByTestId('costs.person.row')).toHaveLength(1));
    expect(screen.getByTestId('costs.person.link')).toHaveTextContent('Bob Builder');
  });

  it('reads on while scrolled and names each person once, also one who moved between two pages', async () => {
    const [ada, bob] = [person(ADA, 9_000_000, 40_000_000, 3), person(BOB, 3_000_000, 16_780_000, 1)];
    open(`${COSTS}/people`, (target) => {
      const further = paramsOf(target).before === 'c2';
      return { ...overview({ people: further ? [ada, bob] : [ada] }), next: further ? null : 'c2' };
    });
    const people = () => screen.getAllByTestId('costs.person.link').map((link) => link.textContent);
    await waitFor(() => expect(people()).toEqual(['Ada Lovelace']));
    readOn('costs.people.page.rows');
    await waitFor(() => expect(people()).toEqual(['Ada Lovelace', 'Bob Builder']));
  });

  it('says when nobody has costs, and shows a failure in place of the list', async () => {
    open(`${COSTS}/people`, () => overview({ people: [] }));
    expect(await screen.findByTestId('costs.empty')).toHaveTextContent('No costs in this period.');
    cleanup();
    open(`${COSTS}/people`, () => {
      throw new HubError('forbidden', 403);
    });
    expect(await screen.findByTestId('costs.failed')).toHaveAttribute('data-code', 'forbidden');
  });
});

describe('every task', () => {
  it('reads on over the span the first page summed, each task once, and names no number until the end', async () => {
    const [first, second] = [topTask(TASK_A, 41, true, ADA), topTask(TASK_B, 42, true, BOB)];
    const { targets } = open(`${COSTS}/tasks?bucket=hour`, (target) => {
      const further = paramsOf(target).before === 'c2';
      // the first task moved between the two pages: the hub names it a second time
      return { ...overview({ topTasks: further ? [first, second] : [first] }), next: further ? null : 'c2' };
    });
    await waitFor(() => expect(screen.getAllByTestId('costs.task.row')).toHaveLength(1));
    expect(screen.queryByTestId('costs.tasks.page.count')).toBeNull();
    readOn('costs.tasks.page.rows');
    await waitFor(() => expect(screen.getAllByTestId('costs.task.row')).toHaveLength(2));
    expect(paramsOf(targets()[1]!)).toEqual({
      period: 'range',
      from: FROM,
      to: TO,
      tz: localTimeZone(),
      part: 'tasks',
      before: 'c2',
    });
    expect(screen.getByTestId('costs.tasks.page.count')).toHaveTextContent('2 entries');
  });

  it('lists every task of the period with its responsible person and its link where readable', async () => {
    const { targets } = open(`${COSTS}/tasks?period=30d`, () => overview());
    await waitFor(() => expect(screen.getAllByTestId('costs.task.row')).toHaveLength(2));
    expect(paramsOf(targets()[0]!)).toMatchObject({ period: '30d', part: 'tasks' });
    expect(screen.getByTestId('costs.tasks.page.title')).toHaveTextContent('Costs per task');
    const rows = screen.getAllByTestId('costs.task.row');
    expect(within(rows[0]!).getByTestId('costs.task.link')).toHaveAttribute(
      'href',
      `/o/${ORG}/t/${TASK_A}?tab=consumption`,
    );
    expect(within(rows[0]!).getByTestId('costs.person.link')).toHaveAttribute(
      'href',
      `${COSTS}/people/${ADA}?period=30d`,
    );
    expect(within(rows[1]!).queryByTestId('costs.task.link')).toBeNull();
    expect(within(rows[1]!).getByTestId('costs.person.link')).toHaveTextContent('Bob Builder');
  });

  it('says when no task has costs', async () => {
    open(`${COSTS}/tasks`, () => overview({ topTasks: [] }));
    expect(await screen.findByTestId('costs.empty')).toBeVisible();
  });

  it('shows the loading line until the hub answers', async () => {
    open(`${COSTS}/tasks`, () => new Promise(() => undefined));
    expect(await screen.findByTestId('costs.loading')).toBeVisible();
  });
});

describe("one person's page", () => {
  it('asks nothing while the chosen span is no span, and says so', async () => {
    const { targets } = open(`${COSTS}/people/${BOB}?period=range&from=x`, () => personAnswer(BOB, []));
    expect(await screen.findByTestId('costs.range-invalid')).toBeVisible();
    expect(targets()).toEqual([]);
    expect(screen.queryByTestId('costs.loading')).toBeNull();
  });

  it("shows the person's figures and tasks, each linking to its consumption", async () => {
    const { targets } = open(`${COSTS}/people/${ADA}?period=7d`, () =>
      personAnswer(ADA, [
        personTask(TASK_A, 41, true, 'working'),
        personTask(TASK_B, 42, false),
        personTask(task(1), 43, true, 'odd'),
      ]),
    );
    await waitFor(() => expect(screen.getAllByTestId('costs.task.row')).toHaveLength(3));
    expect(targets()[0]!.startsWith(`/v1/orgs/${ORG}/costs/people/${ADA}?`)).toBe(true);
    expect(paramsOf(targets()[0]!)).toMatchObject({ period: '7d', limit: '3' });
    expect(screen.getByTestId('costs.person.page.title')).toHaveTextContent('Costs of Ada Lovelace');
    expect(screen.getByTestId('costs.person.page.back')).toHaveAttribute('href', `${COSTS}?period=7d`);
    expect(screen.getByTestId('costs.real.value')).toHaveTextContent('$1.00');
    expect(screen.getByTestId('costs.computed.value')).toHaveTextContent('$2.00');
    // one person's totals carry no charges without a task
    expect(screen.queryByTestId('costs.without-task')).toBeNull();
    // the course open in its card (the prototype's page of a person), the split by type closed until asked for (C6)
    expect(screen.getByTestId('costs.course')).toBeVisible();
    expect(screen.getByTestId('costs.types-detail.toggle')).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByTestId('costs.types')).toBeNull();
    fireEvent.click(screen.getByTestId('costs.types-detail.toggle'));
    expect(screen.getByTestId('costs.types')).toBeVisible();
    expect(within(screen.getByTestId('costs.types')).queryByRole('heading', { level: 2 })).toBeNull();
    expect(targets()).toHaveLength(1);
    // the page names no rates (they are the overview's): the formula alone
    fireEvent.click(screen.getByTestId('costs.computed.info'));
    const info = screen.getByTestId('costs.computed.info.text');
    expect(within(info).getByTestId('costs.formula.computed')).toBeVisible();
    expect(within(info).queryByTestId('costs.rates.none')).toBeNull();
    expect(within(info).queryByTestId('costs.rates.bases')).toBeNull();
    fireEvent.click(screen.getByTestId('costs.computed.info.close'));
    fireEvent.click(screen.getByTestId('costs.real.info'));
    expect(within(screen.getByTestId('costs.real.info.text')).queryByTestId('costs.rates.versions')).toBeNull();
    fireEvent.click(screen.getByTestId('costs.real.info.close'));
    const rows = screen.getAllByTestId('costs.task.row');
    expect(within(rows[0]!).getByTestId('costs.task.link')).toHaveAttribute(
      'href',
      `/o/${ORG}/t/${TASK_A}?tab=consumption`,
    );
    expect(within(rows[0]!).getByTestId('costs.task.link')).toHaveTextContent('Task #41');
    // the state as the task list writes it (`tasks.state.*`), as a state label with its dot (`StateLabel`)
    const state = within(rows[0]!).getByTestId('costs.task.state');
    expect(state).toHaveTextContent('Working');
    expect(state).toHaveAttribute('data-state', 'working');
    expect(state).toHaveAttribute('data-tone', 'neutral');
    expect(state.querySelector('[aria-hidden="true"]')).not.toBeNull();
    expect(within(rows[0]!).getByTestId('costs.row.real')).toHaveTextContent('Real $2.00');
    expect(within(rows[0]!).getByTestId('costs.row.computed')).toHaveTextContent('Computed $3.00');
    // no responsible person on the person's own page
    expect(within(rows[0]!).queryByTestId('costs.person.link')).toBeNull();
    expect(within(rows[1]!).queryByTestId('costs.task.link')).toBeNull();
    expect(within(rows[1]!).queryByTestId('costs.task.state')).toBeNull();
    // a state this client has no word for is left out
    expect(within(rows[2]!).queryByTestId('costs.task.state')).toBeNull();
  });

  it.each([
    ['en', ['Idle', 'Waiting']],
    ['de', ['Bereit', 'Wartet']],
  ] as const)('writes the task states as the task list does (%s)', async (locale, words) => {
    open(
      `${COSTS}/people/${ADA}`,
      () => personAnswer(ADA, [personTask(TASK_A, 41, true, 'idle'), personTask(task(1), 42, true, 'scheduling')]),
      locale,
    );
    await waitFor(() => expect(screen.getAllByTestId('costs.task.state')).toHaveLength(2));
    expect(screen.getAllByTestId('costs.task.state').map((item) => item.textContent)).toEqual(words);
  });

  it('shows the first three tasks beside the figures, in the hub order, with "Show all {n}" to all of them', async () => {
    const ten = Array.from({ length: 11 }, (_, index) => personTask(task(index), 100 - index, true));
    open(`${COSTS}/people/${ADA}?period=7d`, () => personAnswer(ADA, ten));
    await waitFor(() => expect(screen.getAllByTestId('costs.task.row')).toHaveLength(3));
    // the hub counts 12 tasks: the number is the hub's, and no head orders a part of the list
    const all = screen.getByTestId('costs.person.tasks.overview.show-all');
    expect(all).toHaveTextContent('Show all 12');
    expect(all).toHaveAttribute('href', `${COSTS}/people/${ADA}/tasks?period=7d`);
    expect(screen.queryByTestId('costs.person.tasks.list.sort')).toBeNull();
    fireEvent.click(all);
    expect(await screen.findByTestId('costs.person.tasks.page.title')).toHaveTextContent(
      'Costs per task: Ada Lovelace',
    );
    expect(screen.getByTestId('costs.person.tasks.page.back')).toHaveAttribute(
      'href',
      `${COSTS}/people/${ADA}?period=7d`,
    );
  });

  it('orders by its heads while the first rows are the whole list, leads to its search, and shows zeros for a person without costs', async () => {
    const two = personAnswer(ADA, [personTask(TASK_A, 1, true), personTask(TASK_B, 2, true)]);
    open(`${COSTS}/people/${ADA}`, () => ({ ...two, totals: { ...(two.totals as object), tasks: 2 } }));
    await waitFor(() => expect(screen.getAllByTestId('costs.person.tasks.list.sort').length).toBeGreaterThan(0));
    // the full list has the search and the state of a task on every width: the way there stands below a whole list too
    const all = screen.getByTestId('costs.person.tasks.overview.show-all');
    expect(all).toHaveTextContent('Show all 2');
    expect(all).toHaveAttribute('href', `${COSTS}/people/${ADA}/tasks`);
    cleanup();
    open(`${COSTS}/people/${BOB}`, () => personAnswer(BOB, []));
    expect(await screen.findByTestId('costs.person.tasks.none')).toHaveTextContent(
      'No task of this person has costs in this period.',
    );
    expect(screen.getByTestId('costs.headline')).toBeVisible();
  });

  it.each([
    ['?period=7d&sort=computed', ''],
    ['', '#q=41'],
  ])('leads an address of before with an order or a search (%s%s) to the list of the tasks', async (search, hash) => {
    const { router } = open(`${COSTS}/people/${ADA}${search}${hash}`, () =>
      personAnswer(ADA, [personTask(TASK_A, 41, true), personTask(TASK_B, 42, true)]),
    );
    await screen.findByTestId('costs.person.tasks.page.title');
    const { pathname, search: kept, hash: words } = router.state.location;
    expect([pathname, kept, words]).toEqual([`${COSTS}/people/${ADA}/tasks`, search, hash]);
  });

  it('is reached from the overview and leads on to a task', async () => {
    const { router } = open(COSTS, (target) =>
      target.includes('/people/')
        ? personAnswer(ADA, [personTask(TASK_A, 41, true)])
        : overview({ topTasks: [topTask(TASK_A, 41, true, ADA)] }),
    );
    await waitFor(() => expect(screen.getAllByTestId('costs.person.link').length).toBeGreaterThan(0));
    fireEvent.click(screen.getAllByTestId('costs.person.link')[0]!);
    await waitFor(() =>
      expect(screen.getByTestId('costs.person.page.title')).toHaveTextContent('Costs of Ada Lovelace'),
    );
    fireEvent.click(await screen.findByTestId('costs.task.link'));
    await waitFor(() => expect(screen.getByTestId('task-page')).toBeVisible());
    expect(`${router.state.location.pathname}${router.state.location.search}`).toBe(
      `/o/${ORG}/t/${TASK_A}?tab=consumption`,
    );
  });
});

describe('every task of one person', () => {
  it('renders every task of the first page, six of six', async () => {
    const six = Array.from({ length: 6 }, (_, index) => personTask(task(index), 100 + index, index !== 3));
    open(`${COSTS}/people/${ADA}/tasks`, () => personAnswer(ADA, six));
    await waitFor(() => expect(screen.getAllByTestId('costs.task.row')).toHaveLength(6));
    expect(screen.getByTestId('costs.person.tasks.page.count')).toHaveTextContent('6 entries');
    expect(screen.getAllByTestId('costs.task.row').map((row) => row.parentElement!.dataset.task)).toEqual(
      six.map((item) => item.task_id),
    );
  });

  it('loads further tasks with the hub cursor and then reads no more by itself', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const { targets, store } = open(`${COSTS}/people/${BOB}/tasks`, (target) =>
      paramsOf(target).before === 'c2'
        ? personAnswer(BOB, [personTask(task(2), 2, true)], null)
        : personAnswer(BOB, [personTask(task(1), 1, true)], 'c2'),
    );
    await waitFor(() => expect(screen.getAllByTestId('costs.task.row')).toHaveLength(1));
    // the first page alone is read again: on the credit badge's interval while visible, never while hidden, when
    // visible again and after a reconnect of the live channel (`useFreshReload`)
    act(() => void vi.advanceTimersByTime(REFRESH_MS));
    await waitFor(() => expect(targets()).toHaveLength(2));
    act(() => showPage('hidden'));
    act(() => void vi.advanceTimersByTime(REFRESH_MS));
    expect(targets()).toHaveLength(2);
    act(() => showPage('visible'));
    await waitFor(() => expect(targets()).toHaveLength(3));
    act(() => reconnect(store));
    await waitFor(() => expect(targets()).toHaveLength(4));
    expect(targets().every((target) => paramsOf(target).before === undefined)).toBe(true);
    readOn('costs.person.tasks.page.rows');
    await waitFor(() => expect(screen.getAllByTestId('costs.task.row')).toHaveLength(2));
    expect(paramsOf(targets()[4]!).before).toBe('c2');
    expect(screen.queryByTestId('costs.person.tasks.page.rows.older')).toBeNull();
    // two pages shown: the page is not read again by itself - not on the interval, not when visible again, not after
    // a reconnect
    act(() => void vi.advanceTimersByTime(REFRESH_MS));
    act(() => showPage('visible'));
    act(() => reconnect(store));
    expect(targets()).toHaveLength(5);
    expect(screen.getAllByTestId('costs.task.row')).toHaveLength(2);
  });

  it('shows a failed further page with "Reload", which starts again at the first page', async () => {
    let failMore = true;
    const { targets } = open(`${COSTS}/people/${BOB}/tasks`, (target) => {
      if (paramsOf(target).before === 'c2') {
        if (failMore) throw new HubError('unavailable', 503);
        return personAnswer(BOB, [personTask(task(2), 2, true)], null);
      }
      return personAnswer(BOB, [personTask(task(1), 1, true)], 'c2');
    });
    await waitFor(() => expect(screen.getAllByTestId('costs.task.row')).toHaveLength(1));
    readOn('costs.person.tasks.page.rows');
    expect(await screen.findByTestId('costs.failed')).toHaveAttribute('data-code', 'unavailable');
    failMore = false;
    fireEvent.click(screen.getByTestId('costs.reload'));
    await waitFor(() => expect(targets()).toHaveLength(3));
    expect(paramsOf(targets()[2]!).before).toBeUndefined();
    await waitFor(() => expect(screen.queryByTestId('costs.failed')).toBeNull());
    expect(screen.getAllByTestId('costs.task.row')).toHaveLength(1);
  });

  it('drops a further page that arrives after the period changed', async () => {
    let releaseMore: (value: unknown) => void = () => undefined;
    open(`${COSTS}/people/${BOB}/tasks`, (target) => {
      if (paramsOf(target).before === 'c2') return new Promise((resolve) => (releaseMore = resolve));
      return personAnswer(BOB, [personTask(task(1), paramsOf(target).period === '7d' ? 7 : 1, true)], 'c2');
    });
    await waitFor(() => expect(screen.getAllByTestId('costs.task.row')).toHaveLength(1));
    readOn('costs.person.tasks.page.rows');
    fireEvent.click(screen.getByTestId('costs.period.7d'));
    await waitFor(() => expect(screen.getByTestId('costs.task.link')).toHaveTextContent('Task #7'));
    await act(async () => releaseMore(personAnswer(BOB, [personTask(task(2), 2, true)], null)));
    expect(screen.getAllByTestId('costs.task.row')).toHaveLength(1);
  });

  it('reads the first page not again by itself while a further page is on its way, and again once it failed', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    let failMore: (failure: unknown) => void = () => undefined;
    let calls = 0;
    const { targets, store } = open(`${COSTS}/people/${BOB}/tasks`, (target) => {
      calls += 1;
      if (paramsOf(target).before === 'c2') return new Promise((_, reject) => (failMore = reject));
      return personAnswer(BOB, [personTask(task(1), calls, true)], 'c2');
    });
    await waitFor(() => expect(screen.getAllByTestId('costs.task.row')).toHaveLength(1));
    readOn('costs.person.tasks.page.rows');
    // its first page stays as the viewer asked to extend it: not on the interval, not when visible, not on a reconnect
    act(() => void vi.advanceTimersByTime(REFRESH_MS));
    act(() => showPage('visible'));
    act(() => reconnect(store));
    expect(targets()).toHaveLength(2);
    await act(async () => failMore(new HubError('unavailable', 503)));
    expect(screen.getByTestId('costs.failed')).toHaveAttribute('data-code', 'unavailable');
    // nothing on its way and only the first page shown: read again as before, the failure gone with the new answer
    act(() => void vi.advanceTimersByTime(REFRESH_MS));
    await waitFor(() => expect(screen.getByTestId('costs.task.link')).toHaveTextContent('Task #3'));
    expect(screen.queryByTestId('costs.failed')).toBeNull();
  });

  it('drops a further page that arrives after "Reload"', async () => {
    let releaseMore: (value: unknown) => void = () => undefined;
    let releaseFirst: (value: unknown) => void = () => undefined;
    let calls = 0;
    open(`${COSTS}/people/${BOB}/tasks`, (target) => {
      calls += 1;
      if (paramsOf(target).before === 'c2') {
        // the first further page fails, the second one waits
        if (calls === 2) throw new HubError('unavailable', 503);
        return new Promise((resolve) => (releaseMore = resolve));
      }
      if (calls === 1) return personAnswer(BOB, [personTask(task(1), 1, true)], 'c2');
      return new Promise((resolve) => (releaseFirst = resolve));
    });
    await waitFor(() => expect(screen.getAllByTestId('costs.task.row')).toHaveLength(1));
    readOn('costs.person.tasks.page.rows');
    await screen.findByTestId('costs.failed');
    readOn('costs.person.tasks.page.rows');
    fireEvent.click(screen.getByTestId('costs.reload'));
    await act(async () => releaseMore(personAnswer(BOB, [personTask(task(2), 2, true)], null)));
    expect(screen.queryAllByTestId('costs.task.row')).toHaveLength(0);
    await act(async () => releaseFirst(personAnswer(BOB, [personTask(task(1), 5, true)], null)));
    await waitFor(() => expect(screen.getByTestId('costs.task.link')).toHaveTextContent('Task #5'));
  });

  it('shows no failure of a further page that fails after "Reload" already showed the new first page', async () => {
    const failMore: ((failure: unknown) => void)[] = [];
    let firsts = 0;
    open(`${COSTS}/people/${BOB}/tasks`, (target) => {
      if (paramsOf(target).before === 'c2') return new Promise((_, reject) => failMore.push(reject));
      firsts += 1;
      return personAnswer(BOB, [personTask(task(1), firsts, true)], 'c2');
    });
    await waitFor(() => expect(screen.getByTestId('costs.task.link')).toHaveTextContent('Task #1'));
    // the first further page fails ("Reload" appears), the second one is still on its way when "Reload" is chosen
    readOn('costs.person.tasks.page.rows');
    await act(async () => failMore[0]!(new HubError('unavailable', 503)));
    expect(await screen.findByTestId('costs.failed')).toHaveAttribute('data-code', 'unavailable');
    readOn('costs.person.tasks.page.rows');
    fireEvent.click(screen.getByTestId('costs.reload'));
    await waitFor(() => expect(screen.getByTestId('costs.task.link')).toHaveTextContent('Task #2'));
    expect(screen.queryByTestId('costs.failed')).toBeNull();
    // the busy state belonged to the request before "Reload"
    expect(screen.getByTestId('costs.person.tasks.page.rows.older')).toBeEmptyDOMElement();
    // the new first page is shown first, then the further page of before "Reload" fails: no failure over it
    await act(async () => failMore[1]!(new HubError('unavailable', 503)));
    expect(screen.queryByTestId('costs.failed')).toBeNull();
    expect(screen.getByTestId('costs.person.tasks.page.rows.older')).toBeEmptyDOMElement();
  });

  it('keeps the failure of the chosen period when a further page of the former one fails after it', async () => {
    let failMore: (failure: unknown) => void = () => undefined;
    open(`${COSTS}/people/${BOB}/tasks`, (target) => {
      if (paramsOf(target).before === 'c2') return new Promise((_, reject) => (failMore = reject));
      if (paramsOf(target).period === '30d') throw new HubError('forbidden', 403);
      return personAnswer(BOB, [personTask(task(1), 1, true)], 'c2');
    });
    await waitFor(() => expect(screen.getByTestId('costs.task.link')).toHaveTextContent('Task #1'));
    readOn('costs.person.tasks.page.rows');
    fireEvent.click(screen.getByTestId('costs.period.30d'));
    expect(await screen.findByTestId('costs.failed')).toHaveAttribute('data-code', 'forbidden');
    await act(async () => failMore(new HubError('unavailable', 503)));
    expect(screen.getByTestId('costs.failed')).toHaveAttribute('data-code', 'forbidden');
  });

  it('ties the page being read to the request it was started for', async () => {
    const more: { resolve: (value: unknown) => void; reject: (failure: unknown) => void }[] = [];
    open(`${COSTS}/people/${BOB}/tasks`, (target) => {
      if (paramsOf(target).before === 'c2') return new Promise((resolve, reject) => more.push({ resolve, reject }));
      return personAnswer(BOB, [personTask(task(1), paramsOf(target).period === '30d' ? 30 : 1, true)], 'c2');
    });
    await waitFor(() => expect(screen.getByTestId('costs.task.link')).toHaveTextContent('Task #1'));
    const end = () => screen.getByTestId('costs.person.tasks.page.rows.older');
    readOn('costs.person.tasks.page.rows');
    expect(end()).toHaveTextContent('Loading');
    // the further page of Today is still on its way: 30 days can read on at once
    fireEvent.click(screen.getByTestId('costs.period.30d'));
    await waitFor(() => expect(screen.getByTestId('costs.task.link')).toHaveTextContent('Task #30'));
    expect(end()).toBeEmptyDOMElement();
    readOn('costs.person.tasks.page.rows');
    expect(end()).toHaveTextContent('Loading');
    // the late failure of Today's further page ends neither the busy state of 30 days nor shows a failure
    await act(async () => more[0]!.reject(new HubError('unavailable', 503)));
    expect(end()).toHaveTextContent('Loading');
    expect(screen.queryByTestId('costs.failed')).toBeNull();
    await act(async () => more[1]!.resolve(personAnswer(BOB, [personTask(task(2), 31, true)], null)));
    await waitFor(() => expect(screen.getAllByTestId('costs.task.row')).toHaveLength(2));
    expect(screen.queryByTestId('costs.person.tasks.page.rows.older')).toBeNull();
  });

  it('drops the failure once the automatic re-read of the first page succeeds', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    let fail = true;
    const { targets } = open(`${COSTS}/people/${BOB}/tasks`, () => {
      if (fail) throw new HubError('unavailable', 503);
      return personAnswer(BOB, [personTask(task(1), 1, true)]);
    });
    expect(await screen.findByTestId('costs.failed')).toHaveAttribute('data-code', 'unavailable');
    fail = false;
    // the interval of the credit badge reads again, without "Reload"
    act(() => void vi.advanceTimersByTime(REFRESH_MS));
    await waitFor(() => expect(screen.getByTestId('costs.task.link')).toHaveTextContent('Task #1'));
    expect(screen.queryByTestId('costs.failed')).toBeNull();
    expect(targets()).toHaveLength(2);
  });

  it('drops a first page of a period that is no longer chosen', async () => {
    const pending: ((value: unknown) => void)[] = [];
    open(`${COSTS}/people/${BOB}/tasks`, () => new Promise((resolve) => pending.push(resolve)));
    await waitFor(() => expect(pending).toHaveLength(1));
    fireEvent.click(screen.getByTestId('costs.period.30d'));
    await waitFor(() => expect(pending).toHaveLength(2));
    await act(async () => pending[0]!(personAnswer(BOB, [personTask(task(1), 1, true)])));
    expect(screen.queryByTestId('costs.task.row')).toBeNull();
    await act(async () => pending[1]!(personAnswer(BOB, [personTask(task(1), 30, true)])));
    await waitFor(() => expect(screen.getByTestId('costs.task.link')).toHaveTextContent('Task #30'));
  });

  it('keeps the first page of the chosen period when the one of the former period arrives after it', async () => {
    const pending: ((value: unknown) => void)[] = [];
    open(`${COSTS}/people/${BOB}/tasks`, () => new Promise((resolve) => pending.push(resolve)));
    await waitFor(() => expect(pending).toHaveLength(1));
    fireEvent.click(screen.getByTestId('costs.period.30d'));
    await waitFor(() => expect(pending).toHaveLength(2));
    // the new first page first, then the late one of Today: the tasks of 30 days stay, no loading line
    await act(async () => pending[1]!(personAnswer(BOB, [personTask(task(1), 30, true)])));
    await waitFor(() => expect(screen.getByTestId('costs.task.link')).toHaveTextContent('Task #30'));
    await act(async () => pending[0]!(personAnswer(BOB, [personTask(task(1), 1, true)])));
    expect(screen.getByTestId('costs.task.link')).toHaveTextContent('Task #30');
    expect(screen.queryByTestId('costs.loading')).toBeNull();
  });

  it('keeps the failure of the chosen period when the first page of the former one fails after it', async () => {
    const pending: ((failure: unknown) => void)[] = [];
    open(`${COSTS}/people/${BOB}/tasks`, () => new Promise((_, reject) => pending.push(reject)));
    await waitFor(() => expect(pending).toHaveLength(1));
    fireEvent.click(screen.getByTestId('costs.period.30d'));
    await waitFor(() => expect(pending).toHaveLength(2));
    // the new first page fails first, then the late failure of Today: the failure of 30 days stays
    await act(async () => pending[1]!(new HubError('forbidden', 403)));
    expect(await screen.findByTestId('costs.failed')).toHaveAttribute('data-code', 'forbidden');
    await act(async () => pending[0]!(new HubError('unavailable', 503)));
    expect(screen.getByTestId('costs.failed')).toHaveAttribute('data-code', 'forbidden');
    expect(screen.queryByTestId('costs.loading')).toBeNull();
  });

  it('says when a person has no task with costs, and shows a failure of the first page', async () => {
    open(`${COSTS}/people/${BOB}/tasks`, () => personAnswer(BOB, []));
    expect(await screen.findByTestId('costs.person.none')).toHaveTextContent(
      'No task of this person has costs in this period.',
    );
    cleanup();
    open(`${COSTS}/people/${BOB}/tasks`, () => {
      throw new HubError('not_found', 404);
    });
    expect(await screen.findByTestId('costs.failed')).toHaveAttribute('data-code', 'not_found');
  });

  it('asks nothing while the chosen span is no span', async () => {
    const { targets } = open(`${COSTS}/people/${BOB}/tasks?period=range&from=x`, () => personAnswer(BOB, []));
    expect(await screen.findByTestId('costs.range-invalid')).toBeVisible();
    expect(targets()).toEqual([]);
    expect(screen.queryByTestId('costs.person.tasks.page.rows.older')).toBeNull();
  });
});
