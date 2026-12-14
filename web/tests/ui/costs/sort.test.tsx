// U-WEB-ui-costs (ADR-1010, 06-web.md section 9.3, 03-api.md section 4.11b; C4 of section 12.3c): the full lists of the
// cost monitoring have a search and an order. The order is the hub's: the chosen order stands in the address
// (`?sort=`) and goes to the hub (`people_sort`, `tasks_sort`, `sort` of one person; the default order is not sent),
// and the page shows the rows as the hub answers them - it orders nothing itself. "Load more" asks the next page in
// the same order. The search filters the rows the page holds (the hub reads no name and no title).
import { cleanup, fireEvent, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ADA, BOB, ORG, overview, person, personAnswer, personTask, topTask } from '../../core/costs/fixtures';
import { open, paramsOf } from './world';

vi.mock('../../../src/ui/charts/UPlotChart', () => ({ default: () => <p data-testid="uplot" /> }));
vi.mock('../../../src/ui/pulls/hooks', () => ({ useTaskTitle: () => ({ status: 'missing' }) }));

const COSTS = `/o/${ORG}/costs`;
const task = (index: number) => `0190f000-0000-7000-8000-0000000003${String(index).padStart(2, '0')}`;
/** The users of the rows in the order the page shows them. */
const users = () => screen.getAllByTestId('costs.person.row').map((row) => row.parentElement!.dataset.user);
const numbers = () => screen.getAllByTestId('costs.task.row').map((row) => row.textContent!.match(/Task #(\d+)/)![1]);

afterEach(() => {
  cleanup();
});

describe('every person', () => {
  it("offers the hub's orders and shows the rows in the order the hub answers them", async () => {
    const { targets, address } = open(`${COSTS}/people?period=7d`, (target) =>
      overview({
        // the hub's answer for "fewest tasks first" lists Bob first; any other order Ada first
        people:
          paramsOf(target).people_sort === 'tasks_asc'
            ? [person(BOB, 1, 2, 1), person(ADA, 9, 40, 3)]
            : [person(ADA, 9, 40, 3), person(BOB, 1, 2, 1)],
      }),
    );
    await waitFor(() => expect(users()).toEqual([ADA, BOB]));
    // the default order is not sent
    expect(paramsOf(targets()[0]!).people_sort).toBeUndefined();
    const select = screen.getByTestId('costs.people.page.sort');
    expect([...(select as HTMLSelectElement).options].map((option) => option.textContent)).toEqual([
      'Computed costs, highest first',
      'Computed costs, lowest first',
      'Real costs, highest first',
      'Real costs, lowest first',
      'Most tasks first',
      'Fewest tasks first',
    ]);
    fireEvent.change(select, { target: { value: 'tasks_asc' } });
    await waitFor(() => expect(targets()).toHaveLength(2));
    expect(paramsOf(targets()[1]!)).toMatchObject({ people: 'all', people_sort: 'tasks_asc', period: '7d' });
    expect(address()).toBe(`${COSTS}/people?period=7d&sort=tasks_asc`);
    await waitFor(() => expect(users()).toEqual([BOB, ADA]));
    // the period of the overview is kept on the way back, the order is the list's own
    expect(screen.getByTestId('costs.people.page.back')).toHaveAttribute('href', `${COSTS}?period=7d`);
  });

  it('takes an unknown order of an old link as the default one', async () => {
    const { targets } = open(`${COSTS}/people?sort=name`, () => overview());
    await waitFor(() => expect(targets()).toHaveLength(1));
    expect(paramsOf(targets()[0]!).people_sort).toBeUndefined();
  });
});

describe('every task', () => {
  it("sends the order to the hub, keeps the hub's rows as they are, and searches by number or person", async () => {
    const tops = [topTask(task(1), 7, true, ADA), topTask(task(2), 42, false, BOB), topTask(task(3), 9, true, BOB)];
    const { targets } = open(`${COSTS}/tasks`, (target) =>
      overview({ topTasks: paramsOf(target).tasks_sort === 'number_asc' ? [tops[0], tops[2], tops[1]] : tops }),
    );
    await waitFor(() => expect(numbers()).toEqual(['7', '42', '9']));
    fireEvent.change(screen.getByTestId('costs.tasks.page.sort'), { target: { value: 'number_asc' } });
    await waitFor(() => expect(numbers()).toEqual(['7', '9', '42']));
    expect(paramsOf(targets().at(-1)!)).toMatchObject({ tasks: 'all', tasks_sort: 'number_asc' });
    const search = screen.getByRole('searchbox', { name: 'Search by task number or person' });
    fireEvent.change(search, { target: { value: 'Task #42' } });
    await waitFor(() => expect(numbers()).toEqual(['42']));
    fireEvent.change(search, { target: { value: 'ada' } });
    await waitFor(() => expect(numbers()).toEqual(['7']));
  });
});

describe('every model', () => {
  it('sends the order to the hub as models_sort and shows the models as the hub answers them', async () => {
    const model = (id: string, tokens: number) => ({
      model_id: id,
      tokens,
      computed_micro_usd: 1000,
      share: 0.5,
      real_micro_usd: 0,
    });
    const { targets, address } = open(`${COSTS}/models?period=7d`, (target) =>
      overview({
        extra: {
          models:
            paramsOf(target).models_sort === 'tokens_asc'
              ? [model('small', 10), model('large', 900)]
              : [model('large', 900), model('small', 10)],
        },
      }),
    );
    const names = () => screen.getAllByTestId('costs.model.name').map((item) => item.textContent);
    await waitFor(() => expect(names()).toEqual(['large', 'small']));
    expect(paramsOf(targets()[0]!).models_sort).toBeUndefined();
    const select = screen.getByTestId('costs.models.page.sort');
    expect([...(select as HTMLSelectElement).options].map((option) => option.value)).toEqual([
      'computed_desc',
      'computed_asc',
      'real_desc',
      'real_asc',
      'tokens_desc',
      'tokens_asc',
    ]);
    fireEvent.change(select, { target: { value: 'tokens_asc' } });
    await waitFor(() => expect(names()).toEqual(['small', 'large']));
    expect(paramsOf(targets().at(-1)!)).toMatchObject({ models_sort: 'tokens_asc', period: '7d' });
    // the models are read with the overview's first rows, never with every person or task
    expect(paramsOf(targets().at(-1)!).people).toBeUndefined();
    expect(address()).toBe(`${COSTS}/models?period=7d&sort=tokens_asc`);
  });
});

describe("one person's tasks, in another order", () => {
  it('are read again from the first page: the cursor of the former order is dropped', async () => {
    const { targets } = open(`${COSTS}/people/${ADA}`, (target) => {
      const { before, sort } = paramsOf(target);
      if (before === 'c2') return personAnswer(ADA, [personTask(task(2), 2, true)], null);
      return sort === 'number_desc'
        ? personAnswer(ADA, [personTask(task(9), 9, true)], 'n9')
        : personAnswer(ADA, [personTask(task(1), 1, true)], 'c2');
    });
    await waitFor(() => expect(numbers()).toEqual(['1']));
    fireEvent.click(screen.getByTestId('costs.person.page.rows.load-more'));
    await waitFor(() => expect(numbers()).toEqual(['1', '2']));
    fireEvent.change(screen.getByTestId('costs.person.page.sort'), { target: { value: 'number_desc' } });
    await waitFor(() => expect(numbers()).toEqual(['9']));
    const last = paramsOf(targets().at(-1)!);
    expect(last.sort).toBe('number_desc');
    expect(last.before).toBeUndefined();
    // the next page of the new order goes on from the new order's cursor
    expect(screen.getByTestId('costs.person.page.rows.load-more')).toBeVisible();
  });
});

describe("one person's tasks", () => {
  it('ask the hub for the order, and the next page in the same order', async () => {
    const { targets } = open(`${COSTS}/people/${ADA}?sort=real_asc`, (target) =>
      paramsOf(target).before === 'c2'
        ? personAnswer(ADA, [personTask(task(5), 5, true)], null)
        : personAnswer(ADA, [personTask(task(4), 4, true)], 'c2'),
    );
    await waitFor(() => expect(numbers()).toEqual(['4']));
    expect(paramsOf(targets()[0]!).sort).toBe('real_asc');
    expect(screen.getByTestId('costs.person.page.sort')).toHaveValue('real_asc');
    fireEvent.click(screen.getByTestId('costs.person.page.rows.load-more'));
    await waitFor(() => expect(numbers()).toEqual(['4', '5']));
    expect(paramsOf(targets()[1]!)).toMatchObject({ sort: 'real_asc', before: 'c2' });
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search by task number' }), {
      target: { value: 'Task #5' },
    });
    await waitFor(() => expect(numbers()).toEqual(['5']));
  });
});
