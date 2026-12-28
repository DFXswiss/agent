// U-WEB-ui-costs (ADR-1010, 06-web.md section 9.3): the tables of the overview of the costs order the rows the page
// holds by each of their heads, without a further read; the menu of a row copies the ID; the default order of a full
// list needs no key in the address; a chosen span is read again as its fields change; and a span without any cost
// says so where its course would stand.
import { cleanup, fireEvent, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ADA, BOB, ORG, overview, person, shared, TASK_A, TASK_B, topTask } from '../../core/costs/fixtures';
import { open, paramsOf } from './world';

vi.mock('../../../src/ui/charts/UPlotChart', () => ({ default: () => <p data-testid="uplot" /> }));
vi.mock('../../../src/ui/pulls/hooks', () => ({ useTaskTitle: () => ({ status: 'missing' }) }));

const COSTS = `/o/${ORG}/costs`;

/** Orders the table `testId` by its head `column`. */
const orderBy = (testId: string, column: string) =>
  fireEvent.click(screen.getAllByTestId(`${testId}.sort`).find((button) => button.dataset.column === column)!);

/** The totals of a span whose lists of people and tasks have `count` rows: the heads order whole lists only. */
const whole = (count: number) => ({ totals: { ...shared().totals, people: count, tasks: count } });

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe('the tables of the overview', () => {
  it('order the people by name, tasks and both kinds of costs, numbers from the largest', async () => {
    const { targets } = open(COSTS, () =>
      overview({ people: [person(BOB, 5, 3, 1), person(ADA, 1, 9, 2)], extra: whole(2) }),
    );
    const users = () => screen.getAllByTestId('costs.person.row').map((row) => row.dataset.user);
    await waitFor(() => expect(users()).toEqual([BOB, ADA]));
    for (const [column, order] of [
      ['person', [ADA, BOB]],
      ['real', [BOB, ADA]],
      ['tasks', [ADA, BOB]],
      ['tasks', [BOB, ADA]],
      ['computed', [ADA, BOB]],
    ] as const) {
      orderBy('costs.people.list', column);
      expect(users(), column).toEqual(order);
    }
    expect(targets()).toHaveLength(1);
  });

  it('order the tasks by their number and both kinds of costs', async () => {
    const task = (id: string, number: number, real: number, computed: number) => ({
      ...topTask(id, number, false, ADA),
      real_micro_usd: real,
      computed_micro_usd: computed,
    });
    open(COSTS, () =>
      overview({ topTasks: [task(TASK_B, 42, 5, 3), task(TASK_A, 7, 1, 9)], extra: whole(2) }),
    );
    const tasks = () => screen.getAllByTestId('costs.task.row').map((row) => row.dataset.task);
    await waitFor(() => expect(tasks()).toEqual([TASK_B, TASK_A]));
    for (const [column, order] of [
      ['task', [TASK_A, TASK_B]],
      ['real', [TASK_B, TASK_A]],
      ['computed', [TASK_A, TASK_B]],
    ] as const) {
      orderBy('costs.tasks.list', column);
      expect(tasks(), column).toEqual(order);
    }
  });

  it('leave the rows in the order of the hub while it has more of them', async () => {
    open(COSTS, () => overview({ people: [person(BOB, 5, 3, 1), person(ADA, 1, 9, 2)], extra: whole(7) }));
    await screen.findAllByTestId('costs.person.row');
    expect(screen.queryAllByTestId('costs.people.list.sort')).toHaveLength(0);
    expect(screen.getByTestId('costs.people.overview.show-all')).toHaveAttribute('data-total', '7');
  });

  it('order the models by each column, the model not known before the named ones', async () => {
    const model = (id: string | null, tokens: number, computed: number, share: number, real: number) => ({
      model_id: id,
      tokens,
      computed_micro_usd: computed,
      share,
      real_micro_usd: real,
    });
    open(COSTS, () =>
      overview({ extra: { models: [model('named', 100, 9, 0.4, 2), model(null, 500, 5, 0.6, 1)], models_count: 2 } }),
    );
    const models = () =>
      screen
        .getAllByTestId('costs.models.table.row')
        .map((row) => (row.textContent!.includes('named') ? 'named' : 'unknown'));
    await waitFor(() => expect(models()).toEqual(['named', 'unknown']));
    for (const [column, order] of [
      ['model', ['unknown', 'named']],
      ['computed', ['named', 'unknown']],
      ['share', ['unknown', 'named']],
      ['real', ['named', 'unknown']],
      ['tokens', ['unknown', 'named']],
    ] as const) {
      orderBy('costs.models.table', column);
      expect(models(), column).toEqual(order);
    }
  });

  it('copy the ID of a person from the menu of the row, and stay as they are when the browser refuses it', async () => {
    const writeText = vi.fn(async (_text: string) => undefined);
    vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText } });
    open(COSTS, () => overview({ people: [person(ADA, 1, 9, 2)] }));
    const copy = async () => {
      fireEvent.click(await screen.findByTestId('costs.person.menu.more'));
      fireEvent.click(await screen.findByTestId('costs.person.copy-id'));
    };
    await copy();
    expect(writeText).toHaveBeenLastCalledWith(ADA);
    writeText.mockRejectedValueOnce(new Error('refused'));
    await copy();
    await waitFor(() => expect(writeText).toHaveBeenCalledTimes(2));
    expect(screen.getByTestId('costs.person.row')).toHaveAttribute('data-user', ADA);
  });
});

describe('the address of the costs', () => {
  it("names no order once a full list stands in the hub's default one again", async () => {
    const { targets, address } = open(`${COSTS}/people?sort=tasks_desc`, () => overview());
    await waitFor(() => expect(paramsOf(targets()[0]!).people_sort).toBe('tasks_desc'));
    await screen.findAllByTestId('costs.person.row');
    orderBy('costs.list', 'computed');
    await waitFor(() => expect(targets()).toHaveLength(2));
    expect(paramsOf(targets()[1]!).people_sort).toBeUndefined();
    expect(address()).toBe(`${COSTS}/people`);
  });

  it('takes a chosen span as its fields change, and the hub is asked for the new one', async () => {
    const { targets } = open(`${COSTS}?period=range&from=2026-12-01T00:00&to=2026-12-02T00:00`, () => overview());
    await screen.findByTestId('costs.headline');
    fireEvent.change(screen.getByTestId('costs.from'), { target: { value: '2026-12-01T06:00' } });
    expect(screen.getByTestId('costs.from')).toHaveValue('2026-12-01T06:00');
    expect(screen.getByTestId('costs.to')).toHaveValue('2026-12-02T00:00');
    await waitFor(() => expect(targets()).toHaveLength(2));
    const span = (target: string) => [paramsOf(target).from, paramsOf(target).to].map((at) => Date.parse(at!));
    expect(span(targets()[1]!)).toEqual([Date.parse('2026-12-01T06:00'), Date.parse('2026-12-02T00:00')]);
  });
});

describe('the course of the costs', () => {
  it('says that a span without any cost has no data instead of drawing a line of zeros', async () => {
    const none = [0, 0];
    const series = {
      buckets: ['2026-12-10T00:00:00.000Z', '2026-12-11T00:00:00.000Z'],
      computed: { tokens: none, vcpu: none, memory: none, disk: none, mac: none, egress: none },
      real: { tokens: none, runtime: none },
    };
    open(COSTS, () => overview({ extra: { series } }));
    expect(await screen.findByTestId('costs.course.empty')).toHaveTextContent('No data in this time range.');
    expect(screen.queryByTestId('costs.course.chart')).toBeNull();
  });
});
