// U-WEB-ui-costs (ADR-1010, 06-web.md section 9.3; findings of Review 2): the period switch is the shared radio group
// (`RangeSwitch`: arrow keys move the choice and the focus, one tab stop); a period the hub refuses is said at the
// field its pointer names (`400 request_invalid`, `/from`, `/to`, `/bucket`, `/period`) - the field marked invalid and
// described by the message, no generic failure line; the tokens by model show the first five and "Show all {n}" leads
// to the full list `/o/:org/costs/models` (the hub's order, a search by name, the period kept).
import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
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
    expect(buttons.map((button) => button.textContent)).toEqual(['Today', '7 days', '30 days', 'Custom']);
    expect(buttons.map((button) => button.tabIndex)).toEqual([0, -1, -1, -1]);
    fireEvent.keyDown(buttons[0]!, { key: 'ArrowRight' });
    await waitFor(() => expect(address()).toBe(`${COSTS}?period=7d`));
    expect(screen.getByTestId('costs.period.7d')).toHaveFocus();
    expect(screen.getByTestId('costs.period.7d')).toHaveAttribute('tabindex', '0');
    fireEvent.keyDown(screen.getByTestId('costs.period.7d'), { key: 'ArrowLeft' });
    await waitFor(() => expect(address()).toBe(COSTS));
    fireEvent.keyDown(screen.getByTestId('costs.period.today'), { key: 'ArrowUp' });
    await waitFor(() => expect(address()).toContain('period=range'));
    // another key does nothing
    fireEvent.keyDown(screen.getByTestId('costs.period.range'), { key: 'Enter' });
    expect(address()).toContain('period=range');
  });

  it('names its bucket group and has its first button as the tab stop while the hub has named none', async () => {
    const { address } = open(COSTS, () => new Promise(() => undefined));
    const group = await screen.findByRole('radiogroup', { name: 'Per' });
    const buttons = within(group).getAllByRole('radio');
    expect(buttons.map((button) => button.getAttribute('aria-checked'))).toEqual(['false', 'false']);
    expect(buttons.map((button) => button.tabIndex)).toEqual([0, -1]);
    fireEvent.keyDown(buttons[0]!, { key: 'ArrowDown' });
    await waitFor(() => expect(address()).toBe(`${COSTS}?bucket=day`));
  });
});

describe('a period the hub refuses', () => {
  it.each([
    ['/from', 'from', 'The hub does not take this start'],
    ['/to', 'to', 'The hub does not take this end'],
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
    ['/bucket', 'bucket', 'Hours can only be shown for a span of at most 7 days'],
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
    for (const page of ['people', 'tasks', 'models', 'people/0190f000-0000-7000-8000-0000000000a1']) {
      open(`${COSTS}/${page}?period=range&from=2026-12-01T00:00&to=2026-12-02T00:00`, () => {
        throw refusal('/to');
      });
      expect(await screen.findByTestId('costs.refused.to')).toBeVisible();
      cleanup();
    }
  });
});

describe('the tokens by model', () => {
  it('shows the first five on the overview and "Show all {n}" to the full list with the period', async () => {
    open(`${COSTS}?period=7d&types=1&models=1`, () => ({ ...overview(), models: MODELS }));
    const table = await screen.findByTestId('costs.models.table');
    expect(within(table).getAllByTestId('costs.models.table.row')).toHaveLength(5);
    const all = screen.getByTestId('costs.models.overview.show-all');
    expect(all).toHaveTextContent('Show all 9');
    expect(all).toHaveAttribute('href', `${COSTS}/models?period=7d`);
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
    expect(within(first).getByRole('meter')).toHaveAccessibleName('Share of model-0 of the computed token costs');
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search by model' }), { target: { value: 'not known' } });
    await waitFor(() => expect(screen.getAllByTestId('costs.model.row')).toHaveLength(1));
    expect(screen.getByTestId('costs.model.name')).toHaveTextContent('Model not known');
  });

  it('says when the hub cut the models, on their full list and on the page of one person', async () => {
    open(`${COSTS}/models`, () => ({ ...overview(), models: MODELS, models_truncated: true }));
    expect(await screen.findByTestId('costs.models.truncated')).toHaveTextContent(
      'The list shows the 1,000 models with the highest costs.',
    );
    cleanup();
    open(`${COSTS}/people/${ADA}?types=1&models=1`, () => ({
      ...personAnswer(ADA, []),
      models: MODELS,
      models_truncated: true,
    }));
    expect(await screen.findByTestId('costs.models.truncated')).toBeVisible();
    cleanup();
    // not cut: no hint
    open(`${COSTS}/models`, () => ({ ...overview(), models: MODELS }));
    await waitFor(() => expect(screen.getAllByTestId('costs.model.row')).toHaveLength(9));
    expect(screen.queryByTestId('costs.models.truncated')).toBeNull();
  });

  it('says when the period has no tokens, and shows a failure in place of the list', async () => {
    open(`${COSTS}/models`, () => ({ ...overview(), models: [] }));
    expect(await screen.findByTestId('costs.models.none')).toHaveTextContent('No tokens in this period.');
    cleanup();
    open(`${COSTS}/models`, () => {
      throw new HubError('forbidden', 403);
    });
    expect(await screen.findByTestId('costs.failed')).toHaveAttribute('data-code', 'forbidden');
  });
});
