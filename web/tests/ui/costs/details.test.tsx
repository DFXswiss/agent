// U-WEB-ui-costs (ADR-1010, 06-web.md section 9.3; findings of Review 2): the period switch is the shared radio group
// (`RangeSwitch`: arrow keys move the choice and the focus, one tab stop); a period the hub refuses is said at the
// field its pointer names (`400 request_invalid`, `/from`, `/to`, `/bucket`, `/period`) - the field marked invalid and
// described by the message, no generic failure line; the tokens by model show the first five and "Show all {n}" (n: the
// hub's `models_count`) leads to the full list `/o/:org/costs/models`, on a person's page to the person's full list
// `/o/:org/costs/people/:user/models` (the hub's order, a search by name, the period kept); a full list the hub cut says
// so neutrally with the hub's cap (`limits`).
import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { OVERVIEW_ROWS } from '../../../src/ui/screens/costs/CostsScreen';
import { ADA, ORG, overview, personAnswer } from '../../core/costs/fixtures';
import { open, paramsOf } from './world';

vi.mock('../../../src/ui/charts/UPlotChart', () => ({ default: () => <p data-testid="uplot" /> }));
vi.mock('../../../src/ui/pulls/hooks', () => ({ useTaskTitle: () => ({ status: 'missing' }) }));

const COSTS = `/o/${ORG}/costs`;
const refusal = (pointer: string) => new HubError('request_invalid', 400, { pointers: [pointer] });
const model = (index: number) => ({
  model_id: `model-${index}`,
  tokens: 1000 * (10 - index),
  computed_micro_usd: 100_000 * (10 - index),
  share: (10 - index) / 55,
  real_micro_usd: 0,
});
const MODELS = [...Array.from({ length: 8 }, (_, index) => model(index)), { ...model(9), model_id: null }];

afterEach(() => {
  cleanup();
});

describe('the period switch', () => {
  it('is a radio group of one tab stop whose arrow keys move the choice and the focus', async () => {
    const { targets, address } = open(COSTS, () => overview());
    await waitFor(() => expect(targets()).toHaveLength(1));
    const group = screen.getByRole('radiogroup', { name: 'Period' });
    const buttons = within(group).getAllByRole('radio');
    // the prototype's Day, Week and Month (today, 7 and 30 days), and "Custom" (a chosen span) as the last option
    expect(buttons.map((button) => button.textContent)).toEqual(['Day', 'Week', 'Month', 'Custom']);
    expect(buttons.map((button) => button.tabIndex)).toEqual([0, -1, -1, -1]);
    fireEvent.keyDown(buttons[0]!, { key: 'ArrowRight' });
    await waitFor(() => expect(address()).toBe(`${COSTS}?period=7d`));
    expect(screen.getByTestId('costs.period.7d')).toHaveFocus();
    expect(screen.getByTestId('costs.period.7d')).toHaveAttribute('tabindex', '0');
    fireEvent.keyDown(screen.getByTestId('costs.period.7d'), { key: 'ArrowLeft' });
    await waitFor(() => expect(address()).toBe(COSTS));
    fireEvent.keyDown(screen.getByTestId('costs.period.today'), { key: 'ArrowUp' });
    await waitFor(() => expect(address()).toMatch(new RegExp(`^${COSTS}\\?period=range&from=`)));
    // the chosen span brings its two fields
    expect(screen.getByTestId('costs.from')).toBeVisible();
    expect(screen.getByTestId('costs.to')).toBeVisible();
    // another key does nothing
    fireEvent.keyDown(screen.getByTestId('costs.period.range'), { key: 'Enter' });
    expect(address()).toMatch(/period=range/);
  });

  it('offers Hour or Day quietly in the tools of the course card, not only for an address that names one', async () => {
    const { address } = open(COSTS, () => overview());
    const card = await screen.findByTestId('costs.course-card');
    const group = within(within(card).getByTestId('costs.course-card.head')).getByRole('radiogroup', { name: 'Per' });
    const buttons = within(group).getAllByRole('radio');
    // the hub's bucket of the answer is checked while the address names none
    expect(buttons.map((button) => button.getAttribute('aria-checked'))).toEqual(['false', 'true']);
    fireEvent.click(buttons[0]!);
    await waitFor(() => expect(address()).toBe(`${COSTS}?bucket=hour`));
    // the period bar holds the period alone
    expect(within(screen.getByTestId('costs.period')).queryByRole('radiogroup', { name: 'Per' })).toBeNull();
    cleanup();
    // Month has no hours: no choice
    open(`${COSTS}?period=30d`, () => overview());
    await screen.findByTestId('costs.course-card');
    expect(screen.queryByRole('radiogroup', { name: 'Per' })).toBeNull();
  });
});

describe('a period the hub refuses', () => {
  it.each([
    ['/from', 'from', 'The hub does not take this start. Enter a valid start time for the period.'],
    [
      '/to',
      'to',
      'The hub does not take this end: it must be a valid time, not before the start and at most 92 days after it.',
    ],
  ])('is said at the field %s names', async (pointer, field, words) => {
    open(`${COSTS}?period=range&from=2026-12-01T00:00&to=2026-12-02T00:00`, () => {
      throw refusal(pointer);
    });
    const message = await screen.findByTestId(`costs.refused.${field}`);
    expect(message).toHaveTextContent(words);
    const input = screen.getByTestId(`costs.${field}`);
    expect(input).toHaveAttribute('aria-invalid', 'true');
    expect(input).toHaveAccessibleDescription(message.textContent!);
    // the other field stays as it is, and no generic failure line stands beside it
    const other = screen.getByTestId(`costs.${field === 'from' ? 'to' : 'from'}`);
    expect(other).toHaveAttribute('aria-invalid', 'false');
    expect(screen.queryByTestId('costs.failed')).toBeNull();
    expect(screen.queryByTestId('costs.loading')).toBeNull();
  });

  it.each([
    ['/bucket', 'bucket', 'Hours can only be shown for a period of at most 7 days'],
    ['/period', 'period', 'The hub does not take this period'],
  ])('is said at the switch %s names', async (pointer, field, words) => {
    open(`${COSTS}?period=7d&bucket=hour`, () => {
      throw refusal(pointer);
    });
    expect(await screen.findByTestId(`costs.refused.${field}`)).toHaveTextContent(words);
    expect(screen.queryByTestId('costs.failed')).toBeNull();
  });

  it('is a failure like any other when its pointer names no field of the period', async () => {
    open(COSTS, () => {
      throw refusal('/tz');
    });
    expect(await screen.findByTestId('costs.failed')).toHaveAttribute('data-code', 'request_invalid');
    expect(screen.queryByTestId('costs.refused.from')).toBeNull();
  });

  it('is said at the field on the sub-pages too', async () => {
    for (const page of ['people', 'tasks', 'models', `people/${ADA}`, `people/${ADA}/models`]) {
      open(`${COSTS}/${page}?period=range&from=2026-12-01T00:00&to=2026-12-02T00:00`, () => {
        throw refusal('/to');
      });
      expect(await screen.findByTestId('costs.refused.to')).toBeVisible();
      cleanup();
    }
  });
});

describe('the tokens by model', () => {
  it('shows the first three on the overview and "Show all {n}" (the hub\'s models_count) to the full list', async () => {
    // the hub counts the models before its cut: n is its count, not the rows it sent
    open(`${COSTS}?period=7d&types=1&models=1`, () => ({
      ...overview(),
      models: MODELS,
      models_count: 1234,
      models_truncated: true,
    }));
    const table = await screen.findByTestId('costs.models.table');
    expect(within(table).getAllByTestId('costs.models.table.row')).toHaveLength(OVERVIEW_ROWS);
    expect(OVERVIEW_ROWS).toBe(3);
    const all = screen.getByTestId('costs.models.overview.show-all');
    expect(all).toHaveTextContent('Show all 1,234');
    expect(all).toHaveAttribute('href', `${COSTS}/models?period=7d`);
    // the overview's first rows need no hint of the cut: the full list says it
    expect(screen.queryByTestId('costs.models.truncated')).toBeNull();
  });

  it('shows the first five on the page of one person and "Show all {n}" to the person\'s full list', async () => {
    open(`${COSTS}/people/${ADA}?period=7d&types=1&models=1`, () => ({
      ...personAnswer(ADA, []),
      models: MODELS,
      models_count: 9,
    }));
    const table = await screen.findByTestId('costs.models.table');
    expect(within(table).getAllByTestId('costs.models.table.row')).toHaveLength(5);
    const all = screen.getByTestId('costs.models.overview.show-all');
    expect(all).toHaveTextContent('Show all 9');
    expect(all).toHaveAttribute('href', `${COSTS}/people/${ADA}/models?period=7d`);
    expect(screen.queryByTestId('costs.models.truncated')).toBeNull();
  });

  it('offers no "Show all" while the hub counts no more models than the first five', async () => {
    open(`${COSTS}/people/${ADA}?types=1&models=1`, () => ({
      ...personAnswer(ADA, []),
      models: MODELS.slice(0, 5),
      models_count: 5,
    }));
    const table = await screen.findByTestId('costs.models.table');
    expect(within(table).getAllByTestId('costs.models.table.row')).toHaveLength(5);
    expect(screen.queryByTestId('costs.models.overview.show-all')).toBeNull();
  });

  it('lists every model of one person in the hub order, searchable, its order asked of the hub', async () => {
    const { targets, address } = open(`${COSTS}/people/${ADA}/models?period=30d`, () => ({
      ...personAnswer(ADA, []),
      models: MODELS,
      models_count: 9,
    }));
    await waitFor(() => expect(screen.getAllByTestId('costs.model.row')).toHaveLength(9));
    expect(targets()[0]).toMatch(new RegExp(`/costs/people/${ADA}\\?`));
    expect(paramsOf(targets()[0]!)).toEqual(expect.not.objectContaining({ models_sort: expect.anything() }));
    expect(screen.getByTestId('costs.person.models.page.title')).toHaveTextContent('Tokens by model: Ada Lovelace');
    expect(screen.getByTestId('costs.person.models.page.back')).toHaveAttribute(
      'href',
      `${COSTS}/people/${ADA}?period=30d`,
    );
    const names = screen.getAllByTestId('costs.model.name').map((item) => item.textContent);
    expect(names).toEqual([...MODELS.slice(0, 8).map((item) => item.model_id), 'Model not known']);
    expect(screen.queryByTestId('costs.models.truncated')).toBeNull();
    // the head of the tokens orders by them: the most first, then the fewest
    const tokens = () => screen.getAllByTestId('costs.list.sort').find((button) => button.dataset.column === 'tokens')!;
    fireEvent.click(tokens());
    await waitFor(() => expect(paramsOf(targets().at(-1)!)).toMatchObject({ models_sort: 'tokens_desc' }));
    fireEvent.click(await waitFor(() => tokens()));
    await waitFor(() =>
      expect(paramsOf(targets().at(-1)!)).toMatchObject({ period: '30d', models_sort: 'tokens_asc' }),
    );
    expect(address()).toContain('sort=tokens_asc');
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search by model' }), { target: { value: 'model-3' } });
    await waitFor(() => expect(screen.getAllByTestId('costs.model.row')).toHaveLength(1));
  });

  it('says on the full lists when the hub cut them, with the cap the hub names and in its order', async () => {
    open(`${COSTS}/people/${ADA}/models`, () => ({
      ...personAnswer(ADA, []),
      models: MODELS,
      models_count: 1500,
      models_truncated: true,
    }));
    expect(await screen.findByTestId('costs.models.truncated')).toHaveTextContent(
      'The list shows the first 1,000 in this order.',
    );
    cleanup();
    open(
      `${COSTS}/models`,
      () => ({ ...overview(), models: MODELS, models_truncated: true, limits: { people: 1, tasks: 2, models: 4000 } }),
      'de',
    );
    expect(await screen.findByTestId('costs.models.truncated')).toHaveTextContent(
      'Die Liste zeigt die ersten 4.000 in dieser Reihenfolge.',
    );
    cleanup();
    // a cut without a cap the hub names: the line names no number
    open(`${COSTS}/models`, () => ({ ...overview(), models: MODELS, models_truncated: true, limits: null }));
    expect(await screen.findByTestId('costs.models.truncated')).toHaveTextContent(
      'The list shows only the first entries in this order.',
    );
  });

  it('lists every model in the hub order on its page, searchable by name, with the period kept', async () => {
    const { targets } = open(`${COSTS}/models?period=30d`, () => ({ ...overview(), models: MODELS }));
    await waitFor(() => expect(screen.getAllByTestId('costs.model.row')).toHaveLength(9));
    expect(paramsOf(targets()[0]!)).toMatchObject({ period: '30d' });
    expect(screen.getByTestId('costs.models.page.title')).toHaveTextContent('Tokens by model');
    expect(screen.getByTestId('costs.models.page.back')).toHaveAttribute('href', `${COSTS}?period=30d`);
    const names = screen.getAllByTestId('costs.model.name').map((item) => item.textContent);
    expect(names).toEqual([...MODELS.slice(0, 8).map((item) => item.model_id), 'Model not known']);
    const first = screen.getAllByTestId('costs.model.row')[0]!;
    expect(within(first).getByTestId('costs.row.computed')).toHaveTextContent('Computed $1.00');
    expect(within(first).getByTestId('costs.row.real')).toHaveTextContent('Real $0.00');
    expect(within(first).getByTestId('costs.model.tokens')).toHaveTextContent('10K tokens');
    expect(within(first).getByTestId('costs.model.share')).toHaveAccessibleName(
      /^Share of model-0 of the computed token costs: \d+ %$/,
    );
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search by model' }), { target: { value: 'not known' } });
    await waitFor(() => expect(screen.getAllByTestId('costs.model.row')).toHaveLength(1));
    expect(screen.getByTestId('costs.model.name')).toHaveTextContent('Model not known');
  });

  it('says when the period has no tokens, and shows a failure in place of the list', async () => {
    for (const [page, body] of [
      ['models', overview()],
      [`people/${ADA}/models`, personAnswer(ADA, [])],
    ] as const) {
      open(`${COSTS}/${page}`, () => ({ ...body, models: [] }));
      expect(await screen.findByTestId('costs.models.none')).toHaveTextContent('No tokens in this period.');
      cleanup();
      open(`${COSTS}/${page}`, () => {
        throw new HubError('forbidden', 403);
      });
      expect(await screen.findByTestId('costs.failed')).toHaveAttribute('data-code', 'forbidden');
      cleanup();
    }
  });
});
