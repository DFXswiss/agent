// U-WEB-ui-ai-value (ADR-1164 section 7, 06-web.md section 9.3a): the AI value overview `/o/:org/costs/value` - the
// line that nothing is charged, the view switch "Subscription value" / "API value" in the address with the hub's figures
// and orders of the chosen view, the comparison of both prices per million tokens and the factor (or the hub's reason
// why there is none), the spread before the exact recording, the people and tasks with "Show all", the models and the
// course on request, the way to the assumptions and, while the cost monitoring is on, to its page of the same figure;
// the full lists of tasks, people and models with the hub's orders, search and empty lines, read on page by page; the
// assumptions page with the tiers and the prices per tier an admin saves (and the page reads again) and a member reads,
// one list per provider with every plan of it; the counted subscriptions, titled by their address with the owner below,
// whose tier an admin chooses; what was typed, saved or refused for one organization, which is none of the next; loading, failure,
// refusal and the German texts.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { PLANS, TIERS } from '../../../src/core/costs/value';
import { HubError } from '../../../src/core/net/signedFetch';
import { createStore } from '../../../src/core/store';
import { OVERVIEW_LIMIT } from '../../../src/ui/calm/Overview';
import { memberKey, sealedAddress, strangeAddress, type WireAddress } from '../addresses-world';
import { infoTexts } from '../explained';
import {
  ADA,
  type Answer,
  answerOf,
  costMonitoring,
  fixtureOf,
  hub,
  makeAdmin,
  open,
  ORG,
  paramsOf,
  settingsFixture,
  settingsOf,
  writtenOf,
} from './value-world';
import { showPage } from './world';
import { readOn } from '../reach';

// the canvas chart is drawn in the browser specs; here it names its series and its value axis
vi.mock('../../../src/ui/charts/UPlotChart', () => ({
  default: (props: {
    title: string;
    labels: readonly string[];
    formatAxis: (value: number) => string;
    palette: readonly { name: string }[];
  }) => (
    <p data-testid="uplot" data-palette={props.palette.map((token) => token.name).join(' ')}>
      {`${props.title}: ${props.labels.join(', ')}; axis ${props.formatAxis(1_200_000)}`}
    </p>
  ),
}));

vi.mock('../../../src/ui/pulls/hooks', () => ({
  useTaskTitle: (task: string) =>
    task === '01930000-0000-7000-8000-000000000003'
      ? { status: 'verified', text: 'Value the tokens' }
      : { status: 'missing' },
}));

// the reader's own "My subscriptions" rows (tests/ui/subscriptions.test.tsx reads them); here it holds none
// (as while it is read and when the read failed) unless a test holds some
const own = vi.hoisted((): { rows: unknown } => ({ rows: new Map() }));
vi.mock('../../../src/ui/subscriptions/served', async (original) => ({
  ...(await original<object>()),
  useSubscriptionRows: () => own.rows,
}));

const VALUE = `/o/${ORG}/costs/value`;
const text = (id: string) => screen.getByTestId(id).textContent;
const loaded = () => waitFor(() => expect(screen.getByTestId('value.headline')).toBeInTheDocument());
/** `body` with an address of each subscription the reader has no key for. */
const closed = (body: Record<string, unknown>) => ({
  ...body,
  subscriptions: (body.subscriptions as object[]).map((row) => ({
    ...row,
    address: { sealed: { org_id: ORG, epoch: 9, sealed: 'sealed-under-another-key' } },
  })),
});
const closedOf = () => closed(answerOf());
/** A request that never answers. */
const pending = () => new Promise<never>(() => undefined);

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  showPage('visible');
  own.rows = new Map();
});

describe('the overview of the AI value', () => {
  it('opens on the subscription value with its figures, the comparison and the factor, and says nothing is charged', async () => {
    const { gets } = open(
      VALUE,
      hub(() => answerOf()),
    );
    await loaded();
    expect(text('value.title')).toBe('AI value');
    expect(screen.getByTestId('value.view.subscription')).toHaveAttribute('aria-checked', 'true');
    expect(screen.getByTestId('value.figures.figure.value')).toHaveTextContent('Subscription value in the period');
    expect(screen.getByTestId('value.figures.figure.value')).toHaveTextContent('$60.00');
    expect(screen.getByTestId('value.figures.figure.per-million')).toHaveTextContent('$2.00');
    expect(screen.getByTestId('value.figures.figure.tokens')).toHaveTextContent('30M');
    expect(screen.getByTestId('value.figures.figure.tasks')).toHaveTextContent('2');
    expect(text('value.compare')).toBe('One million tokens cost $3.00 at API prices and $2.00 on the subscriptions.');
    expect(text('value.factor')).toBe('The API value is 1.5 times the subscription value.');
    // the explanations stand behind the (i) of the heading and of the view switch, none of them on the page
    expect(screen.queryByText(/nothing is charged|are spread evenly|spread over every token/)).toBeNull();
    expect(infoTexts('value.info')).toEqual([
      'Both are comparison values: nothing is charged.',
      'What the tokens of this organization are worth: valued with the subscriptions it pays for, and at API list prices.',
      expect.stringMatching(/^Before Dec 12, 2026, 11:00 AM the tokens are spread evenly/),
    ]);
    expect(infoTexts('value.view.info')).toEqual([
      expect.stringMatching(/^Subscription value: /),
      expect.stringMatching(/^API value: /),
    ]);
    // the hub orders every list by the subscription value
    expect(paramsOf(gets()[0]!.target)).toMatchObject({
      period: 'today',
      tasks_sort: 'subscription_desc',
      people_sort: 'subscription_desc',
      models_sort: 'subscription_desc',
    });
    // the people and the tasks with the chosen view's value, the hub's order kept
    const people = screen.getByTestId('value.people.list');
    expect(
      within(people)
        .getAllByTestId('value.person.name.text')
        .map((item) => item.textContent),
    ).toEqual(['Ada Lovelace', 'Bob Builder']);
    expect(within(people).getAllByTestId('value.row.amount')[0]).toHaveTextContent('Subscription value $40.00');
    expect(within(people).getAllByTestId('value.person.tasks')[0]).toHaveTextContent('1 task');
    // the task's name is the one of the costs pages (`TaskName`)
    const tasks = screen.getByTestId('value.tasks.list');
    expect(within(tasks).getByTestId('costs.task.link')).toHaveTextContent('Task #42: Value the tokens');
    expect(within(tasks).getByTestId('costs.task.link')).toHaveAttribute(
      'href',
      `/o/${ORG}/t/01930000-0000-7000-8000-000000000003?tab=consumption`,
    );
    // a task of a workgroup the viewer does not read: its number, no link
    expect(within(tasks).getByTestId('costs.task.hidden')).toHaveTextContent('Task #43not readable for you');
    expect(
      within(tasks)
        .getAllByTestId('value.row.tokens')
        .map((item) => item.textContent),
    ).toEqual(['20M tokens', '10M tokens']);
    // two rows each: no "Show all"
    expect(screen.queryByTestId('value.tasks.overview.show-all')).toBeNull();
    // the details stay closed until asked for
    expect(screen.queryByTestId('value.course')).toBeNull();
    // the subscription assumptions are the assumptions page's: here only the way there
    expect(screen.queryByTestId('value.tiers')).toBeNull();
    expect(screen.queryByTestId('value.assumptions.period')).toBeNull();
    expect(screen.getByTestId('value.assumptions.link')).toHaveAttribute('href', `${VALUE}/assumptions`);
    // the cost monitoring is off: no way to its page
    expect(screen.queryByTestId('value.costs.link')).toBeNull();
  });

  it('leads to the token costs of the cost monitoring while the hub has it on, with the period kept', async () => {
    const { store } = open(
      `${VALUE}?period=7d&view=api`,
      hub(() => answerOf()),
    );
    await loaded();
    expect(screen.queryByTestId('value.costs.link')).toBeNull();
    act(() => costMonitoring(store));
    // a page that has just appeared reads the store again only once its effects ran, which `act` does not wait for
    await waitFor(() =>
      expect(screen.getByTestId('value.costs.link')).toHaveAttribute('href', `/o/${ORG}/costs?period=7d`),
    );
    expect(text('value.costs.link')).toBe("The API value's token costs on the page Costs");
  });

  it('switches to the API value: the address, the hub default order and every figure of the view', async () => {
    const { gets, address } = open(
      VALUE,
      hub(() => answerOf()),
    );
    await loaded();
    // a phone's page keeps within the height of a landing page (06-web.md section 12.3c C2): its blocks 12 px apart,
    // from `md` the page's 24 px, with one gap class per width, in the whole content column of every page
    const page = screen.getByTestId('value.page');
    expect(page).toHaveClass('gap-3', 'md:gap-6', 'w-full', 'lg:px-8');
    expect(page).not.toHaveClass('gap-4');
    expect(page.className).not.toMatch(/max-w-|mx-auto/);
    fireEvent.click(screen.getByTestId('value.view.api'));
    expect(address()).toBe(`${VALUE}?view=api`);
    await waitFor(() => expect(screen.getByTestId('value.headline')).toHaveAttribute('data-view', 'api'));
    const params = paramsOf(gets().at(-1)!.target);
    expect(params.tasks_sort).toBeUndefined();
    expect(screen.getByTestId('value.figures.figure.value')).toHaveTextContent('API value in the period$90.00');
    expect(screen.getByTestId('value.figures.figure.per-million')).toHaveTextContent('$3.00');
    expect(within(screen.getByTestId('value.tasks.list')).getAllByTestId('value.row.amount')[0]).toHaveTextContent(
      'API value $70.00',
    );
    expect(screen.getByRole('heading', { name: 'Tasks with the highest API value' })).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('value.view.subscription'));
    expect(address()).toBe(VALUE);
  });

  it('names a readable task by its number until its title is read, and a person of several tasks', async () => {
    const base = answerOf();
    const tasks = (base.tasks as Record<string, unknown>[]).map((row) => ({ ...row, readable: true }));
    const people = (base.people as Record<string, unknown>[]).map((row) => ({ ...row, tasks: 3 }));
    open(
      VALUE,
      hub(() => answerOf({ tasks, people })),
    );
    await loaded();
    expect(screen.getAllByTestId('costs.task.link').map((item) => item.textContent)).toEqual([
      'Task #42: Value the tokens',
      'Task #43',
    ]);
    expect(screen.getAllByTestId('value.person.tasks')[0]).toHaveTextContent('3 tasks');
  });

  it('reads an unknown view of the address as the default view', async () => {
    open(
      `${VALUE}?view=other`,
      hub(() => answerOf()),
    );
    await loaded();
    expect(screen.getByTestId('value.headline')).toHaveAttribute('data-view', 'subscription');
  });

  it('shows the models and the course on request', async () => {
    open(
      `${VALUE}?models=1&course=1`,
      hub(() => answerOf()),
    );
    await loaded();
    const models = screen.getByTestId('value.models.list');
    expect(
      within(models)
        .getAllByTestId('value.model.name')
        .map((item) => item.textContent),
    ).toEqual(['Claude Fable 5.2', 'Model not known']);
    expect(within(models).getAllByTestId('value.models.list.item')[1]).toHaveAttribute('data-model', '');
    expect(within(models).getAllByTestId('value.row.share')).toHaveLength(2);
    // the chart is loaded on its own, after the page
    await waitFor(() =>
      expect(screen.getByTestId('uplot')).toHaveTextContent('Subscription value per day: Subscription value; axis 1.2'),
    );
    expect(screen.getByTestId('uplot')).toHaveAttribute('data-palette', 'chart-series-2');
    // the data table names every bucket in the answer's time zone
    fireEvent.click(screen.getByTestId('monitoring.chart.table-toggle'));
    expect(screen.getByTestId('value.course')).toHaveTextContent('Dec 7, 2026');
  });

  it('shows the course of the API value per hour', async () => {
    open(
      `${VALUE}?view=api&course=1`,
      hub(() => answerOf({ bucket: 'hour' })),
    );
    await waitFor(() => expect(screen.getByTestId('uplot')).toBeInTheDocument());
    expect(screen.getByTestId('uplot')).toHaveTextContent('API value per hour: API value');
    expect(screen.getByTestId('uplot')).toHaveAttribute('data-palette', 'chart-series-1');
    fireEvent.click(screen.getByTestId('monitoring.chart.table-toggle'));
    // in the answer's time zone: 12:00 UTC is 1:00 PM in Zurich
    expect(screen.getByTestId('value.course')).toHaveTextContent('Dec 7, 2026, 1:00 PM');
  });

  it('says a period without tokens: no price per million, no comparison, nobody listed', async () => {
    open(
      `${VALUE}?models=1`,
      hub(() => fixtureOf('no-tokens.json')),
    );
    await loaded();
    expect(text('value.empty')).toBe('No tokens in this period.');
    expect(screen.getByTestId('value.figures.figure.per-million')).toHaveTextContent('none');
    expect(screen.queryByTestId('value.compare')).toBeNull();
    // no subscriptions and no tokens: the hub names the missing subscriptions (the codes of the period name both)
    expect(screen.getByTestId('value.factor')).toHaveAttribute('data-reason', 'no_subscriptions');
    expect(text('value.factor')).toBe('No factor: the organization counts no subscription in this period.');
    expect(text('value.people.none')).toBe('Nobody consumed tokens in this period.');
    expect(text('value.tasks.none')).toBe('No task consumed tokens in this period.');
    expect(text('value.models.none')).toBe('No tokens in this period.');
  });

  it.each([
    [
      'no-priced-subscription.json',
      'no_priced_subscription',
      'No factor: no counted subscription had a tier with a price in this period.',
    ],
    ['subscription-cost-zero.json', 'subscription_cost_zero', 'No factor: the subscription cost of this period is 0.'],
    [
      'no-tokens-with-cost.json',
      'no_tokens',
      'No factor: the period has no tokens to spread the subscription cost over.',
    ],
  ])('says the hub reason of %s why there is no factor', async (name, shown, words) => {
    // the codes of the period name subscriptions without a tier: the page says the hub's reason, not one of its own
    open(
      VALUE,
      hub(() => fixtureOf(name)),
    );
    await loaded();
    expect(text('value.factor')).toBe(words);
    expect(screen.getByTestId('value.factor')).toHaveAttribute('data-reason', shown);
  });

  it.each([
    // a code of a newer hub, and a null factor the hub gives no reason for: the generic sentence, never a guess
    ['a_newer_code', 'No factor for this period.'],
    [null, 'No factor for this period.'],
  ])('says the generic sentence for the reason %j', async (reason, words) => {
    open(
      VALUE,
      hub(() => answerOf({ factor: null, factor_reason: reason, assumptions: ['tiers_without_price'] })),
    );
    await loaded();
    expect(text('value.factor')).toBe(words);
    expect(screen.getByTestId('value.factor')).toHaveAttribute('data-reason', 'other');
    expect(infoTexts('value.info').join(' ')).not.toContain('spread evenly');
  });

  it('says the German reason', async () => {
    open(
      VALUE,
      hub(() => fixtureOf('no-tokens-with-cost.json')),
      { locale: 'de' },
    );
    await loaded();
    expect(text('value.factor')).toBe(
      'Kein Faktor: Der Zeitraum hat keine Tokens, auf die sich die Abo-Kosten verteilen.',
    );
  });

  it('names no spread without the time of the exact recording', async () => {
    open(
      VALUE,
      hub(() => answerOf({ recorded_since: null })),
    );
    await loaded();
    expect(infoTexts('value.info').join(' ')).not.toContain('spread evenly');
  });

  it('names the spread in the open explanation only once the answer is there', async () => {
    let release: (value: unknown) => void = () => undefined;
    open(
      VALUE,
      hub(() => new Promise((resolve) => (release = resolve))),
    );
    expect(screen.getByTestId('value.loading')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('value.info'));
    const shown = screen.getByTestId('value.info.text');
    expect(shown).toHaveTextContent('nothing is charged');
    expect(shown).not.toHaveTextContent('spread evenly');
    await act(async () => release(answerOf()));
    await loaded();
    expect(screen.getByTestId('value.info.text')).toHaveTextContent(
      'Before Dec 12, 2026, 11:00 AM the tokens are spread',
    );
  });

  it('leads to every task, person and model with the period and the view kept', async () => {
    const many = answerOf({ totals: { tokens: 1, spread_tokens: 0, tasks: 12, people: 11 }, models_count: 7 });
    open(
      `${VALUE}?period=7d&view=api&models=1`,
      hub(() => many),
    );
    await loaded();
    expect(screen.getByTestId('value.tasks.overview.show-all')).toHaveAttribute(
      'href',
      `${VALUE}/tasks?period=7d&view=api`,
    );
    expect(screen.getByTestId('value.tasks.overview.show-all')).toHaveTextContent('Show all 12');
    expect(screen.getByTestId('value.people.overview.show-all')).toHaveAttribute(
      'href',
      `${VALUE}/people?period=7d&view=api`,
    );
    expect(screen.getByTestId('value.models.overview.show-all')).toHaveAttribute(
      'href',
      `${VALUE}/models?period=7d&view=api`,
    );
  });

  it('says while it reads, and a failed read with its reason and "Reload"', async () => {
    let fail = true;
    const { gets } = open(
      VALUE,
      hub(() => {
        if (fail) throw new HubError('unavailable', 503);
        return answerOf();
      }),
    );
    expect(text('value.loading')).toBe('Loading the AI value …');
    await waitFor(() => expect(screen.getByTestId('value.failed')).toHaveAttribute('data-code', 'unavailable'));
    expect(text('value.failed')).toMatch(/^The AI value could not be read: /);
    fail = false;
    fireEvent.click(screen.getByTestId('value.reload'));
    await loaded();
    expect(gets()).toHaveLength(2);
    expect(screen.queryByTestId('value.failed')).toBeNull();
  });

  it('says a refused field of the period at that field, and asks nothing for a span that is none', async () => {
    open(
      `${VALUE}?period=range&from=2026-12-10T00:00&to=2026-12-01T00:00`,
      hub(() => {
        throw new HubError('request_invalid', 400, { pointers: ['/to'] });
      }),
    );
    await waitFor(() => expect(screen.getByTestId('costs.refused.to')).toBeInTheDocument());
    expect(screen.queryByTestId('value.failed')).toBeNull();
    cleanup();
    const { gets } = open(
      `${VALUE}?period=range&from=nothing`,
      hub(() => answerOf()),
    );
    expect(screen.getByTestId('costs.range-invalid')).toBeInTheDocument();
    expect(screen.queryByTestId('value.loading')).toBeNull();
    expect(gets()).toEqual([]);
  });

  it('speaks German', async () => {
    open(
      VALUE,
      hub(() => answerOf()),
      { locale: 'de' },
    );
    await loaded();
    expect(text('value.title')).toBe('KI-Gegenwert');
    expect(infoTexts('value.info')[0]).toBe('Beides sind Vergleichswerte: Es wird nichts verrechnet.');
    expect(text('value.view.subscription')).toBe('Abo-Gegenwert');
    expect(text('value.view.api')).toBe('API-Gegenwert');
    expect(text('value.factor')).toBe('Der API-Gegenwert ist 1,5-mal so hoch wie der Abo-Gegenwert.');
  });
});

describe('the full lists', () => {
  const PAGES = [
    ['tasks', 'value.task.row', 'number_asc', 'Subscription value per task', 'Bob'],
    ['people', 'value.person.row', 'tasks_desc', 'Subscription value per person', 'bob'],
    ['models', 'value.model.row', 'subscription_asc', 'Subscription value per model', 'fable'],
  ] as const;

  it.each(PAGES)(
    '%s: every row in the hub order, the order sent, a search, the way back',
    async (list, row, sort, title, query) => {
      const { gets, address } = open(
        `${VALUE}/${list}?period=30d`,
        hub(() => answerOf()),
      );
      await waitFor(() => expect(screen.getAllByTestId(row)).toHaveLength(2));
      expect(text(`value.${list}.page.title`)).toBe(title);
      expect(screen.getByTestId('value.info')).toHaveAccessibleName(`About “${title}”`);
      expect(infoTexts('value.info')).toEqual(['Both are comparison values: nothing is charged.']);
      const first = paramsOf(gets()[0]!.target);
      expect(first[`${list}_sort`]).toBe('subscription_desc');
      expect(first.part).toBe(list);
      expect(screen.getByTestId(`value.${list}.page.back`)).toHaveAttribute('href', `${VALUE}?period=30d`);
      fireEvent.change(screen.getByTestId(`value.${list}.page.sort`), { target: { value: sort } });
      await waitFor(() => expect(paramsOf(gets().at(-1)!.target)[`${list}_sort`]).toBe(sort));
      expect(address()).toBe(`${VALUE}/${list}?period=30d&sort=${sort}`);
      fireEvent.change(screen.getByRole('searchbox'), { target: { value: query } });
      await waitFor(() => expect(screen.getAllByTestId(row)).toHaveLength(1));
    },
  );

  it.each(PAGES)('%s: the API view with its own orders', async (list, row) => {
    const { gets } = open(
      `${VALUE}/${list}`,
      hub(() => answerOf()),
    );
    await waitFor(() => expect(screen.getAllByTestId(row)).toHaveLength(2));
    fireEvent.click(screen.getByTestId('value.view.api'));
    await waitFor(() => expect(paramsOf(gets().at(-1)!.target)[`${list}_sort`]).toBeUndefined());
    const options = within(screen.getByTestId(`value.${list}.page.sort`))
      .getAllByRole('option')
      .map((option) => (option as HTMLOptionElement).value);
    expect(options.slice(0, 4)).toEqual(['api_desc', 'api_asc', 'tokens_desc', 'tokens_asc']);
  });

  it.each(PAGES)('%s: reads on with the hub cursor over the span of the first page', async (list, row) => {
    const { gets } = open(
      `${VALUE}/${list}`,
      hub((target) => {
        const rows = answerOf()[list] as unknown[];
        return paramsOf(target).before === 'c2'
          ? answerOf({ [list]: rows.slice(1) })
          : answerOf({ [list]: rows.slice(0, 1), next: 'c2' });
      }),
    );
    await waitFor(() => expect(screen.getAllByTestId(row)).toHaveLength(1));
    readOn(`value.${list}.page.rows`);
    await waitFor(() => expect(screen.getAllByTestId(row)).toHaveLength(2));
    const { from, to } = answerOf();
    expect(paramsOf(gets()[1]!.target)).toMatchObject({ period: 'range', from, to, part: list, before: 'c2' });
  });

  it.each(PAGES)('%s: loading, then the line of a period without rows', async (list) => {
    open(`${VALUE}/${list}`, hub(pending));
    expect(screen.getByTestId('value.loading')).toBeInTheDocument();
    cleanup();
    open(
      `${VALUE}/${list}`,
      hub(() => answerOf({ [list]: [] })),
    );
    await waitFor(() => expect(screen.getByTestId(`value.${list}.empty`)).toBeInTheDocument());
  });

  it('leads from the models to the models of the cost monitoring while the hub has it on', async () => {
    const { store } = open(
      `${VALUE}/models?period=30d&view=api`,
      hub(() => answerOf()),
    );
    await waitFor(() => expect(screen.getAllByTestId('value.model.row')).toHaveLength(2));
    expect(screen.queryByTestId('value.costs.models')).toBeNull();
    act(() => costMonitoring(store));
    await waitFor(() =>
      expect(screen.getByTestId('value.costs.models')).toHaveAttribute('href', `/o/${ORG}/costs/models?period=30d`),
    );
    expect(text('value.costs.models')).toBe('The token costs per model on the page Costs');
    // the lists of tasks and people have no such page of the same figure
    cleanup();
    const other = open(
      `${VALUE}/tasks`,
      hub(() => answerOf()),
    );
    act(() => costMonitoring(other.store));
    await waitFor(() => expect(screen.getAllByTestId('value.task.row')).toHaveLength(2));
    expect(screen.queryByTestId('value.costs.models')).toBeNull();
  });

  it('keeps the rows with a failed re-read beside them', async () => {
    let fail = false;
    open(
      `${VALUE}/tasks`,
      hub(() => {
        if (fail) throw new HubError('unavailable', 503);
        return answerOf();
      }),
    );
    await waitFor(() => expect(screen.getAllByTestId('value.task.row')).toHaveLength(2));
    fail = true;
    act(() => showPage('hidden'));
    act(() => showPage('visible'));
    await waitFor(() => expect(screen.getByTestId('value.failed')).toBeInTheDocument());
    expect(screen.getAllByTestId('value.task.row')).toHaveLength(2);
  });
});

describe('the assumptions and the prices per tier', () => {
  const PAGE = `${VALUE}/assumptions`;
  /** The page with the price editor open. */
  const EDITING = `${PAGE}?prices=1`;
  const tiersShown = () => waitFor(() => expect(screen.getByTestId('value.tiers')).toBeInTheDocument());

  it('shows the subscription cost, the tiers and the assumptions of the period', async () => {
    open(
      PAGE,
      hub(() => answerOf()),
    );
    await tiersShown();
    expect(text('value.tiers.cost')).toBe(
      'Subscription cost of the period: $60.00, from 2 of 3 counted subscriptions.',
    );
    const tiers = screen.getByTestId('value.tiers.table.claude');
    // a provider without a tier in the answer has no group
    expect(screen.queryByTestId('value.tiers.openai')).toBeNull();
    expect(within(tiers).getByText('Max 20x')).toBeInTheDocument();
    expect(
      within(tiers)
        .getAllByTestId('value.tier.price')
        .map((item) => item.textContent),
    ).toEqual(['$200.00', 'No price']);
    expect(text('value.unassigned')).toBe(
      '1 counted subscription without a tier (7 days active) is left out of the subscription cost.',
    );
    expect(
      within(screen.getByTestId('value.assumptions.period'))
        .getAllByTestId('value.assumption')
        .map((item) => item.dataset.code),
    ).toEqual(['spread_before_recorded_since', 'subscriptions_without_tier']);
  });

  it('shows the tiers without rows, without subscriptions outside a tier and without assumptions of the period', async () => {
    const method = (answerOf().assumptions as string[]).filter(
      (code) => !['spread_before_recorded_since', 'subscriptions_without_tier'].includes(code),
    );
    open(
      PAGE,
      hub(() => answerOf({ tiers: [], unassigned: { subscriptions: 0, active_days: 0 }, assumptions: method })),
    );
    await tiersShown();
    expect(text('value.tiers.none')).toBe('No subscription is counted and no tier has a price in this period.');
    expect(screen.queryByTestId('value.unassigned')).toBeNull();
    expect(text('value.assumptions.period.none')).toBe('Nothing beyond the method applies to this period.');
  });

  it('names the other prices of a tier in force in the period', async () => {
    const tiers = (answerOf().tiers as Record<string, unknown>[]).map((row) => ({ ...row, price_changes: 2 }));
    open(
      PAGE,
      hub(() => answerOf({ tiers })),
    );
    await tiersShown();
    expect(screen.getAllByTestId('value.tier.changes')[0]).toHaveTextContent('2 other prices in the period');
  });

  /** The stored settings with the price of `tier` set to `micro`. */
  const priced = (tier: string, micro: number | null) => {
    const base = settingsOf();
    const prices = (base.prices as Record<string, unknown>[]).filter((row) => row.tier !== tier);
    const row = { tier, monthly_price_micro_usd: micro, valid_from: '2026-12-14T12:00:00.000Z', set_by: ADA };
    return { ...base, prices: [...prices, row] };
  };

  it('lets an admin save a price: only the changed tier is sent, then the page reads the hub again', async () => {
    let answer = answerOf();
    // the stored price differs from the price the period's answer names: the editor shows the stored one
    let stored = priced('max_20x', 250_000_000);
    let release: (() => void) | null = null;
    const { calls, gets, settingsGets } = open(
      EDITING,
      hub(
        () => answer,
        () =>
          new Promise((resolve) => {
            release = () => resolve(writtenOf(1, 0));
          }),
        () => stored,
      ),
      { role: 'admin' },
    );
    await waitFor(() => expect(screen.getByTestId('value.prices.form')).toBeInTheDocument());
    expect(text('value.assumptions.title')).toBe('Assumptions and prices');
    expect(screen.getByTestId('value.subscriptions.link')).toHaveAttribute('href', `${VALUE}/subscriptions`);
    expect(screen.getByTestId('value.prices.max_20x')).toHaveValue('250');
    expect(screen.getByTestId('value.prices.team_premium')).toHaveValue('');
    expect(settingsGets()).toHaveLength(1);
    expect(screen.getByTestId('value.prices.pro')).toHaveValue('');
    // what a saved price applies to stands behind the (i) of the prices
    expect(infoTexts('value.prices.info')).toEqual([
      expect.stringMatching(/^The price of one subscription of the tier/),
    ]);
    // nothing changed: nothing to save
    expect(screen.getByTestId('value.prices.save')).toBeDisabled();
    fireEvent.change(screen.getByTestId('value.prices.pro'), { target: { value: '19,99' } });
    expect(screen.getByTestId('value.prices.save')).toBeEnabled();
    fireEvent.click(screen.getByTestId('value.prices.save'));
    // while it saves, the fields and the button wait
    await waitFor(() => expect(screen.getByTestId('value.prices.save')).toBeDisabled());
    expect(screen.getByTestId('value.prices.pro')).toBeDisabled();
    const put = calls().find((call) => call.method === 'PUT')!;
    expect(put.target).toBe(`/v1/orgs/${ORG}/costs/value/settings`);
    expect(put.body).toEqual({ prices: [{ tier: 'pro', monthly_price_micro_usd: 19_990_000 }] });
    const before = gets().length;
    const tiers = [...(answer.tiers as object[]), { tier: 'pro', subscriptions: 0, active_days: 0, monthly_price_micro_usd: 19_990_000, price_valid_from: '2026-12-14T12:00:00.000Z', price_changes: 0, cost_micro_usd: 0, share: 0 }]; // prettier-ignore
    answer = answerOf({ tiers });
    stored = priced('pro', 19_990_000);
    act(() => release!());
    await waitFor(() => expect(text('value.prices.saved')).toBe('Saved. The figures are read again.'));
    await waitFor(() => expect(gets()).toHaveLength(before + 1));
    expect(settingsGets()).toHaveLength(2);
    // the field shows the hub's stored price as read again
    await waitFor(() => expect(screen.getByTestId('value.prices.pro')).toHaveValue('19.99'));
    expect(screen.getByTestId('value.prices.max_20x')).toHaveValue('200');
  });

  it.each([
    ['pro', 'Pro'],
    ['openai_pro_100', 'ChatGPT Pro 100'],
    ['openai_edu', 'ChatGPT Edu'],
  ])('lets an admin price the tier %s, named %s', async (tier, name) => {
    const { calls } = open(
      EDITING,
      hub(() => fixtureOf('both-programs.json')),
      { role: 'admin' },
    );
    await waitFor(() => expect(screen.getByTestId('value.prices.form')).toBeInTheDocument());
    expect(within(screen.getByTestId('value.tiers.table.openai')).getByText('ChatGPT Pro 200')).toBeInTheDocument();
    expect(within(screen.getByTestId('value.prices.form')).getByText(name)).toBeInTheDocument();
    fireEvent.change(screen.getByTestId(`value.prices.${tier}`), { target: { value: '100' } });
    fireEvent.click(screen.getByTestId('value.prices.save'));
    await waitFor(() => expect(screen.getByTestId('value.prices.saved')).toBeInTheDocument());
    expect(calls().find((call) => call.method === 'PUT')!.body).toEqual({
      prices: [{ tier, monthly_price_micro_usd: 100_000_000 }],
    });
  });

  it("says while the admin's stored settings are read, and a failed read with its reason and Reload", async () => {
    let stored: () => unknown = pending;
    open(
      PAGE,
      hub(
        () => answerOf(),
        undefined,
        () => stored(),
      ),
      { role: 'admin' },
    );
    await waitFor(() => expect(screen.getByTestId('value.settings.loading')).toBeInTheDocument());
    cleanup();
    let fail = true;
    stored = () => {
      if (fail) throw new HubError('forbidden', 403);
      return settingsOf();
    };
    open(
      EDITING,
      hub(
        () => answerOf(),
        undefined,
        () => stored(),
      ),
      { role: 'admin' },
    );
    await waitFor(() => expect(screen.getByTestId('value.settings.failed')).toHaveAttribute('data-code', 'forbidden'));
    expect(text('value.settings.failed')).toMatch(/^The stored prices and tiers could not be read: /);
    fail = false;
    fireEvent.click(screen.getByTestId('value.settings.reload'));
    await waitFor(() => expect(screen.getByTestId('value.prices.form')).toBeInTheDocument());
  });

  it('names the refusal of the stored settings to one who is no longer a member', async () => {
    open(
      PAGE,
      hub(
        () => answerOf(),
        undefined,
        () => {
          throw new HubError('not_found', 404);
        },
      ),
      { role: 'admin' },
    );
    await waitFor(() => expect(screen.getByTestId('value.settings.failed')).toHaveAttribute('data-code', 'not_found'));
    expect(screen.queryByTestId('value.prices.form')).toBeNull();
  });

  it('says a save that changed nothing, refuses a price that is none and names a refused save', async () => {
    let written = writtenOf(0, 0) as unknown;
    open(
      EDITING,
      hub(
        () => answerOf(),
        () => {
          if (written === null) throw new HubError('forbidden', 403);
          return written;
        },
      ),
      { role: 'admin' },
    );
    await waitFor(() => expect(screen.getByTestId('value.prices.form')).toBeInTheDocument());
    fireEvent.change(screen.getByTestId('value.prices.max_20x'), { target: { value: 'twenty' } });
    expect(text('value.prices.invalid')).toMatch(/^Enter a price in US dollars/);
    expect(screen.getByTestId('value.prices.max_20x')).toHaveAttribute('aria-invalid', 'true');
    expect(screen.getByTestId('value.prices.save')).toBeDisabled();
    fireEvent.change(screen.getByTestId('value.prices.max_20x'), { target: { value: '' } });
    fireEvent.click(screen.getByTestId('value.prices.save'));
    await waitFor(() => expect(text('value.prices.saved')).toBe('Saved: nothing changed.'));
    written = null;
    fireEvent.change(screen.getByTestId('value.prices.enterprise'), { target: { value: '60' } });
    expect(screen.queryByTestId('value.prices.saved')).toBeNull();
    fireEvent.submit(screen.getByTestId('value.prices.form'));
    await waitFor(() => expect(screen.getByTestId('value.prices.failed')).toHaveAttribute('data-code', 'forbidden'));
    expect(text('value.prices.failed')).toMatch(/^Could not be saved: /);
  });

  it('shows a member the prices read-only, without the single subscriptions and without the stored settings', async () => {
    const { settingsGets } = open(
      `${PAGE}?method=1`,
      hub(() => fixtureOf('member-without-subscriptions.json')),
    );
    await waitFor(() => expect(screen.getByTestId('value.prices.readonly')).toBeInTheDocument());
    expect(screen.queryByTestId('value.prices.form')).toBeNull();
    expect(screen.queryByTestId('value.prices.info')).toBeNull();
    expect(screen.queryByTestId('value.subscriptions.link')).toBeNull();
    expect(settingsGets()).toEqual([]);
    // the method's assumptions, opened by the address: every one of the eleven
    const method = screen.getByTestId('value.assumptions.method');
    const codes = within(method)
      .getAllByTestId('value.assumption')
      .map((item) => item.dataset.code);
    expect(codes).toHaveLength(11);
    expect(within(method).getByText(/is only shared to look at/)).toHaveAttribute('data-code', 'view_only_not_counted');
    expect(screen.getByTestId('value.assumptions.back')).toHaveAttribute('href', VALUE);
  });

  it('is read-only while the signed-in person is not known yet', async () => {
    open(
      PAGE,
      hub(() => answerOf()),
      { role: 'anonymous' },
    );
    await waitFor(() => expect(screen.getByTestId('value.prices.readonly')).toBeInTheDocument());
  });

  it('says while it reads, and a failed re-read beside the figures', async () => {
    let answer: () => unknown = pending;
    open(
      PAGE,
      hub(() => answer()),
    );
    expect(screen.getByTestId('value.loading')).toBeInTheDocument();
    cleanup();
    let fail = false;
    answer = () => {
      if (fail) throw new HubError('unavailable', 503);
      return answerOf();
    };
    open(
      PAGE,
      hub(() => answer()),
    );
    await waitFor(() => expect(screen.getByTestId('value.tiers')).toBeInTheDocument());
    fail = true;
    act(() => showPage('hidden'));
    act(() => showPage('visible'));
    await waitFor(() => expect(screen.getByTestId('value.failed')).toBeInTheDocument());
    expect(screen.getByTestId('value.tiers')).toBeInTheDocument();
  });
});

describe('the plans per provider', () => {
  const PAGE = `${VALUE}/assumptions`;
  const FIRST = PLANS.claude;
  const SECOND = PLANS.openai;
  /** An answer whose period names every plan of both providers. */
  const everyTier = (name: string) => {
    const base = fixtureOf(name);
    const [row] = fixtureOf('both-programs.json').tiers as Record<string, unknown>[];
    return { ...base, tiers: TIERS.map((tier) => ({ ...row, tier })) };
  };
  /** The tiers of the rows, fields or items in the element `id`. */
  const tiersIn = (id: string, item: string) =>
    within(screen.getByTestId(id))
      .getAllByTestId(item)
      .map((found) => found.dataset.tier);
  it('are at most ten: with the eleventh comes the page of every plan with its own route, search and sort', () => {
    for (const plans of Object.values(PLANS)) expect(plans.length).toBeLessThanOrEqual(OVERVIEW_LIMIT);
  });

  it.each([
    { role: 'admin', name: 'both-programs.json' },
    { role: 'member', name: 'member-without-subscriptions.json' },
  ] as const)('shows a $role every one of the fourteen tiers, per provider under its name', async ({ role, name }) => {
    open(
      PAGE,
      hub(() => everyTier(name)),
      { role },
    );
    await waitFor(() => expect(screen.getByTestId('value.tiers')).toBeInTheDocument());
    expect(TIERS).toHaveLength(14);
    expect(within(screen.getByTestId('value.tiers.claude')).getByRole('heading', { level: 3 })).toHaveTextContent(
      /^Claude$/,
    );
    expect(within(screen.getByTestId('value.tiers.openai')).getByRole('heading', { level: 3 })).toHaveTextContent(
      /^ChatGPT$/,
    );
    expect(tiersIn('value.tiers.table.claude', 'value.tiers.table.claude.row')).toEqual(FIRST);
    expect(tiersIn('value.tiers.table.openai', 'value.tiers.table.openai.row')).toEqual(SECOND);
  });

  it.each([
    { locale: 'en', names: ['Subscriptions', 'Monthly price', 'Cost'] },
    { locale: 'de', names: ['Abos', 'Monatspreis', 'Kosten'] },
  ] as const)('names the figures of a tier on a phone, which has no head row: $names', async ({ locale, names }) => {
    open(
      PAGE,
      hub(() => everyTier('both-programs.json')),
      { locale },
    );
    await waitFor(() => expect(screen.getByTestId('value.tiers')).toBeInTheDocument());
    const [row] = screen.getAllByTestId('value.tiers.table.openai.row');
    for (const name of names) expect(within(row!).getByText(name)).toHaveClass('md:hidden');
  });

  it('keeps the prices closed until an admin asks for them, then shows a field for each of the fourteen tiers', async () => {
    const { address } = open(
      PAGE,
      hub(() => fixtureOf('both-programs.json')),
      { role: 'admin' },
    );
    await waitFor(() => expect(screen.getByTestId('value.prices.edit')).toHaveAttribute('data-open', 'false'));
    expect(screen.queryByTestId('value.prices.form')).toBeNull();
    fireEvent.click(screen.getByTestId('value.prices.edit.toggle'));
    await waitFor(() => expect(screen.getByTestId('value.prices.form')).toBeInTheDocument());
    expect(address()).toBe(`${PAGE}?prices=1`);
    expect(tiersIn('value.prices.fields.claude', 'value.prices.tier')).toEqual(FIRST);
    expect(tiersIn('value.prices.fields.openai', 'value.prices.tier')).toEqual(SECOND);
    expect(within(screen.getByTestId('value.prices.openai')).getByRole('heading', { level: 3 })).toHaveTextContent(
      /^ChatGPT$/,
    );
    // what was typed stays while the editor is closed
    fireEvent.change(screen.getByTestId('value.prices.openai_edu'), { target: { value: '5' } });
    fireEvent.click(screen.getByTestId('value.prices.edit.toggle'));
    await waitFor(() => expect(screen.queryByTestId('value.prices.form')).toBeNull());
    fireEvent.click(screen.getByTestId('value.prices.edit.toggle'));
    await waitFor(() => expect(screen.getByTestId('value.prices.openai_edu')).toHaveValue('5'));
  });
});

describe('a change of the organization on the same page', () => {
  const OTHER = '01930000-0000-7000-8000-0000000000ee';
  /** The fake hub `answer` for both organizations. */
  const both =
    (answer: Answer): Answer =>
    (target, method, body) =>
      answer(target.replace(OTHER, ORG), method, body);
  /** Leads the open `page` to the same page of the other organization, of which the person is an admin as well. */
  const change = async (page: ReturnType<typeof open>) => {
    act(() => makeAdmin(page.store, OTHER));
    await act(() => page.router.navigate(page.address().replace(ORG, OTHER)));
    expect(page.address()).toContain(OTHER);
  };
  const saves = (page: ReturnType<typeof open>) =>
    page.request.mock.calls.filter(([method]) => method === 'PUT').map(([, target, init]) => [target, init?.body]);
  const settings = (org: string) => `/v1/orgs/${org}/costs/value/settings`;
  const formShown = () => waitFor(() => expect(screen.getByTestId('value.prices.form')).toBeInTheDocument());

  it('neither shows nor saves a price typed for the first one', async () => {
    const page = open(`${VALUE}/assumptions?prices=1`, both(hub(() => answerOf())), { role: 'admin' });
    await formShown();
    fireEvent.change(screen.getByTestId('value.prices.pro'), { target: { value: '19' } });
    expect(screen.getByTestId('value.prices.save')).toBeEnabled();
    await change(page);
    await formShown();
    expect(screen.getByTestId('value.prices.pro')).toHaveValue('');
    expect(screen.getByTestId('value.prices.save')).toBeDisabled();
    fireEvent.change(screen.getByTestId('value.prices.openai_edu'), { target: { value: '30' } });
    fireEvent.click(screen.getByTestId('value.prices.save'));
    await waitFor(() => expect(screen.getByTestId('value.prices.saved')).toBeInTheDocument());
    expect(saves(page)).toEqual([
      [settings(OTHER), { prices: [{ tier: 'openai_edu', monthly_price_micro_usd: 30_000_000 }] }],
    ]);
  });

  it.each([
    { outcome: 'saved', refused: false },
    { outcome: 'failed', refused: true },
  ])('does not show that the prices of the first one were $outcome', async ({ outcome, refused }) => {
    const put = () => {
      if (refused) throw new HubError('forbidden', 403);
      return writtenOf(1, 0);
    };
    const page = open(`${VALUE}/assumptions?prices=1`, both(hub(() => answerOf(), put)), { role: 'admin' });
    await formShown();
    fireEvent.change(screen.getByTestId('value.prices.pro'), { target: { value: '19' } });
    fireEvent.click(screen.getByTestId('value.prices.save'));
    await waitFor(() => expect(screen.getByTestId(`value.prices.${outcome}`)).toBeInTheDocument());
    await change(page);
    await formShown();
    expect(screen.queryByTestId(`value.prices.${outcome}`)).toBeNull();
    expect(screen.getByTestId('value.prices.pro')).toHaveValue('');
  });

  it('leaves the fields of the next one alone while a save of the first one is on its way and when it ends', async () => {
    let release: (() => void) | null = null;
    const put = () => new Promise((resolve) => (release = () => resolve(writtenOf(1, 0))));
    const page = open(`${VALUE}/assumptions?prices=1`, both(hub(() => answerOf(), put)), { role: 'admin' });
    await formShown();
    fireEvent.change(screen.getByTestId('value.prices.pro'), { target: { value: '19' } });
    fireEvent.click(screen.getByTestId('value.prices.save'));
    await waitFor(() => expect(release).not.toBeNull());
    await change(page);
    await formShown();
    fireEvent.change(screen.getByTestId('value.prices.max_5x'), { target: { value: '90' } });
    const before = page.request.mock.calls.length;
    await act(async () => release!());
    expect(screen.queryByTestId('value.prices.saved')).toBeNull();
    expect(screen.getByTestId('value.prices.max_5x')).toHaveValue('90');
    expect(screen.getByTestId('value.prices.max_5x')).toBeEnabled();
    expect(page.request.mock.calls).toHaveLength(before);
    expect(saves(page).map(([target]) => target)).toEqual([settings(ORG)]);
  });

  it.each([
    { outcome: 'saved', refused: false },
    { outcome: 'failed', refused: true },
  ])('does not show that a tier of the first one was $outcome', async ({ outcome, refused }) => {
    const put = () => {
      if (refused) throw new HubError('forbidden', 403);
      return writtenOf(0, 1);
    };
    const page = open(`${VALUE}/subscriptions`, both(hub(() => closedOf(), put)), { role: 'admin' });
    await waitFor(() => expect(screen.getAllByTestId('value.subscription.tier')[1]).toBeEnabled());
    fireEvent.change(screen.getAllByTestId('value.subscription.tier')[1]!, { target: { value: 'pro' } });
    await waitFor(() => expect(screen.getByTestId(`value.subscriptions.${outcome}`)).toBeInTheDocument());
    await change(page);
    await waitFor(() => expect(screen.getAllByTestId('value.subscription.row')).toHaveLength(2));
    expect(screen.queryByTestId(`value.subscriptions.${outcome}`)).toBeNull();
    expect(saves(page).map(([target]) => target)).toEqual([settings(ORG)]);
  });
});

describe('the counted subscriptions and their tiers', () => {
  const PAGE = `${VALUE}/subscriptions`;

  it('lets an admin choose the tier of each subscription, saved at once and read again', async () => {
    let fail = false;
    let stored = settingsOf();
    const { calls, gets, settingsGets } = open(
      PAGE,
      hub(
        () => closedOf(),
        () => {
          if (fail) throw new HubError('request_invalid', 400);
          return writtenOf(0, 1);
        },
        () => stored,
      ),
      { role: 'admin' },
    );
    await waitFor(() => expect(screen.getAllByTestId('value.subscription.row')).toHaveLength(2));
    expect(text('value.subscriptions.page.title')).toBe('Counted subscriptions');
    expect(infoTexts('value.info')).toEqual([
      'Both are comparison values: nothing is charged.',
      expect.stringMatching(/^Every subscription the organization counts in the period\./),
    ]);
    // the owner from the member list or the operator's pool is the second line; the title is the address, while
    // that does not open here the record ID, never the owner in its place
    expect(screen.getAllByTestId('value.subscription.owner').map((item) => item.textContent)).toEqual([
      'Ada Lovelace',
      'Operator pool',
    ]);
    for (const title of screen.getAllByTestId('value.subscription.name.text'))
      expect(title.textContent).toMatch(/^[0-9a-f-]{36}$/);
    expect(screen.getAllByTestId('value.subscription.provider').map((item) => item.textContent)).toEqual([
      'Claude',
      'ChatGPT',
    ]);
    expect(screen.getAllByTestId('calm.copy-id')).toHaveLength(2);
    // the tier of each is the stored one
    await waitFor(() =>
      expect((screen.getAllByTestId('value.subscription.tier') as HTMLSelectElement[])[0]).toBeEnabled(),
    );
    const selects = screen.getAllByTestId('value.subscription.tier') as HTMLSelectElement[];
    expect(selects.map((select) => select.value)).toEqual(['max_20x', '']);
    stored = settingsOf({
      assignments: [
        ...(settingsOf().assignments as object[]),
        { subscription_id: '01a26000-0000-7000-8000-00000000000b', tier: 'pro', set_at: '2026-12-14T12:00:00.000Z', set_by: ADA, owner_id: null }, // prettier-ignore
      ],
    });
    expect(screen.getAllByTestId('value.subscription.counted').map((item) => item.textContent)).toEqual([
      'Assigned and served its sessions',
      'Served its sessions',
    ]);
    expect(screen.getAllByTestId('value.subscription.days')[0]).toHaveTextContent('7 days');
    expect(screen.getAllByTestId('value.subscription.cost')[0]).toHaveTextContent('$46.67');
    expect(screen.getAllByTestId('value.subscription.created')[0]).toHaveTextContent(/^Since /);
    const before = gets().length;
    fireEvent.change(selects[1]!, { target: { value: 'pro' } });
    await waitFor(() => expect(text('value.subscriptions.saved')).toBe('Saved. The figures are read again.'));
    expect(calls().find((call) => call.method === 'PUT')!.body).toEqual({
      assignments: [{ subscription_id: '01a26000-0000-7000-8000-00000000000b', tier: 'pro' }],
    });
    await waitFor(() => expect(gets()).toHaveLength(before + 1));
    expect(settingsGets()).toHaveLength(2);
    await waitFor(() =>
      expect((screen.getAllByTestId('value.subscription.tier') as HTMLSelectElement[])[1]).toHaveValue('pro'),
    );
    fail = true;
    fireEvent.change(screen.getAllByTestId('value.subscription.tier')[0]!, { target: { value: '' } });
    await waitFor(() =>
      expect(screen.getByTestId('value.subscriptions.failed')).toHaveAttribute('data-code', 'request_invalid'),
    );
    expect(calls().filter((call) => call.method === 'PUT')[1]!.body).toEqual({
      assignments: [{ subscription_id: '01a26000-0000-7000-8000-00000000000a', tier: null }],
    });
    expect(screen.queryByTestId('value.subscriptions.saved')).toBeNull();
    // the search by the owner
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'pool' } });
    await waitFor(() => expect(screen.getAllByTestId('value.subscription.row')).toHaveLength(1));
    expect(screen.getByTestId('value.subscriptions.page.back')).toHaveAttribute('href', `${VALUE}/assumptions`);
  });

  it('keeps the further rows read so far when a tier is chosen, and reads as many again', async () => {
    const rows = answerOf().subscriptions as Record<string, unknown>[];
    // the hub's list has three pages of one row; the viewer has read two of them
    const all = [...rows, { ...rows[1]!, subscription_id: '01a26000-0000-7000-8000-00000000000d' }];
    let days = 1;
    let gate: Promise<void> = Promise.resolve();
    let release: () => void = () => undefined;
    const { gets } = open(
      PAGE,
      hub(
        async (target) => {
          const from = Number((paramsOf(target).before ?? 'c0').slice(1));
          const page = { ...all[from]!, active_days: days };
          await gate;
          return closed(answerOf({ subscriptions: [page], next: from < 2 ? `c${from + 1}` : null }));
        },
        () => {
          days = 5;
          gate = new Promise((resolve) => (release = resolve));
          return writtenOf(0, 1);
        },
      ),
      { role: 'admin' },
    );
    await waitFor(() => expect(screen.getAllByTestId('value.subscription.row')).toHaveLength(1));
    readOn('value.subscriptions.page.rows');
    await waitFor(() => expect(screen.getAllByTestId('value.subscription.row')).toHaveLength(2));
    await waitFor(() => expect(screen.getAllByTestId('value.subscription.tier')[1]).toBeEnabled());
    const before = gets().length;
    fireEvent.change(screen.getAllByTestId('value.subscription.tier')[1]!, { target: { value: 'pro' } });
    // the rows stand while they are read again
    await waitFor(() => expect(gets()).toHaveLength(before + 1));
    expect(screen.getAllByTestId('value.subscription.row')).toHaveLength(2);
    await act(async () => release());
    const shown = () => screen.getAllByTestId('value.subscription.days').map((item) => item.textContent);
    await waitFor(() => expect(shown()).toEqual(['5 days', '5 days']));
    // both pages were read again, and the third only when the list is scrolled on
    expect(
      gets()
        .slice(before)
        .map((call) => paramsOf(call.target).before),
    ).toEqual([undefined, 'c1']);
    readOn('value.subscriptions.page.rows');
    await waitFor(() => expect(screen.getAllByTestId('value.subscription.row')).toHaveLength(3));
    expect(paramsOf(gets().at(-1)!.target).before).toBe('c2');
  });

  it('titles one by the address of the own list and finds it by that, a closed one by its record ID', async () => {
    const [first, second] = ['01a26000-0000-7000-8000-00000000000a', '01a26000-0000-7000-8000-00000000000b'];
    const row = { key: first, provider: 'claude', source: 'record', primary: false, name: 'Team', status: 'measured' };
    own.rows = new Map([[first, { ...row, email: 'team@example.com', use: 'own', code: null, need: null }]]);
    open(
      PAGE,
      hub(() => closedOf()),
      { role: 'admin' },
    );
    await waitFor(() => expect(screen.getAllByTestId('value.subscription.row')).toHaveLength(2));
    const titles = () => screen.getAllByTestId('value.subscription.name.text').map((item) => item.textContent);
    expect(titles()).toEqual(['team@example.com', second]);
    fireEvent.change(screen.getByTestId('value.subscriptions.page.sort'), { target: { value: 'name' } });
    await waitFor(() => expect(titles()).toEqual([second, 'team@example.com']));
    fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'team@' } });
    await waitFor(() => expect(titles()).toEqual(['team@example.com']));
  });

  it('orders by name only once the last page is read, also when that page is late or fails', async () => {
    const [first, second, third] = ['a', 'b', 'd'].map((end) => `01a26000-0000-7000-8000-00000000000${end}`);
    const row = { key: first, provider: 'claude', source: 'record', primary: false, name: 'Team', status: 'measured' };
    own.rows = new Map([[first, { ...row, email: 'team@example.com', use: 'own', code: null, need: null }]]);
    const rows = answerOf().subscriptions as Record<string, unknown>[];
    const waiting: { fail: () => void; answer: () => void }[] = [];
    open(
      PAGE,
      hub((target) =>
        paramsOf(target).before === undefined
          ? closed(answerOf({ subscriptions: rows, next: 'c1' }))
          : new Promise((resolve, reject) =>
              waiting.push({
                fail: () => reject(new HubError('not_found', 404)),
                answer: () =>
                  resolve(closed(answerOf({ subscriptions: [{ ...rows[1]!, subscription_id: third }], next: null }))),
              }),
            ),
      ),
      { role: 'admin' },
    );
    const titles = () => screen.getAllByTestId('value.subscription.name.text').map((item) => item.textContent);
    await waitFor(() => expect(titles()).toEqual(['team@example.com', second]));
    expect(screen.queryByTestId('value.subscriptions.page.reading')).toBeNull();
    fireEvent.change(screen.getByTestId('value.subscriptions.page.sort'), { target: { value: 'name' } });
    // the second page is late: the order of the hub, and the page says that the chosen one follows
    await waitFor(() => expect(waiting).toHaveLength(1));
    expect(titles()).toEqual(['team@example.com', second]);
    expect(screen.getByTestId('value.subscriptions.page.reading')).toHaveTextContent('once the whole list is loaded');
    // it fails: no order over a part of the list
    await act(async () => waiting[0]!.fail());
    const retry = await screen.findByTestId('value.subscriptions.page.rows.retry');
    expect(titles()).toEqual(['team@example.com', second]);
    expect(screen.getByTestId('value.subscriptions.page.reading')).toBeVisible();
    fireEvent.click(retry);
    await waitFor(() => expect(waiting).toHaveLength(2));
    await act(async () => waiting[1]!.answer());
    await waitFor(() => expect(titles()).toEqual([second, third, 'team@example.com']));
    expect(screen.queryByTestId('value.subscriptions.page.reading')).toBeNull();
  });

  describe('with the address the hub sends', () => {
    const [FIRST, SECOND] = ['01a26000-0000-7000-8000-00000000000a', '01a26000-0000-7000-8000-00000000000b'] as const;
    const titles = () => screen.getAllByTestId('value.subscription.name.text').map((item) => item.textContent);
    const addressed = (first: WireAddress, second: WireAddress) =>
      answerOf({
        subscriptions: (answerOf().subscriptions as object[]).map((row, index) => ({
          ...row,
          address: index === 0 ? first : second,
        })),
      });
    /** The page with the first address sealed for the organization, the second one not opening here. */
    const openAddressed = async () => {
      // sealed with the fixed key of the test world, which the page's own store holds only after `memberKey`
      const sealed = await sealedAddress(createStore(), ORG, FIRST, 'team@example.com');
      const strange = await strangeAddress(createStore(), ORG);
      return open(
        PAGE,
        hub(() => addressed(sealed, strange)),
        { role: 'admin' },
      );
    };
    it('opens a sealed one once its key is here, and names one it cannot open by its record ID', async () => {
      const { store } = await openAddressed();
      await waitFor(() => expect(titles()).toEqual([FIRST, SECOND]));
      // the key arrives: opened without a reload
      act(() => void memberKey(store, ORG));
      await waitFor(() => expect(titles()).toEqual(['team@example.com', SECOND]));
      fireEvent.change(screen.getByRole('searchbox'), { target: { value: 'team@' } });
      await waitFor(() => expect(titles()).toEqual(['team@example.com']));
    });

    it('names a record of the own list as that list does', async () => {
      const row = {
        key: SECOND,
        provider: 'claude',
        source: 'record',
        primary: false,
        name: 'Own',
        status: 'measured',
      };
      own.rows = new Map([[SECOND, { ...row, email: 'own@example.com', use: 'own', code: null, need: null }]]);
      const { store } = await openAddressed();
      await waitFor(() => expect(screen.getAllByTestId('value.subscription.row')).toHaveLength(2));
      act(() => void memberKey(store, ORG));
      await waitFor(() => expect(titles()).toEqual(['team@example.com', 'own@example.com']));
    });
  });

  it('lists no subscription without an address, but every one while the own list is not known', async () => {
    const page = () =>
      open(
        PAGE,
        // the hub names no address for either one (ADR-1892 section 6e)
        hub(() => answerOf()),
        { role: 'admin' },
      );
    page();
    await waitFor(() => expect(screen.getByTestId('value.subscriptions.none')).toBeInTheDocument());
    expect(screen.queryByTestId('value.subscription.row')).toBeNull();
    cleanup();
    own.rows = null;
    page();
    await waitFor(() => expect(screen.getAllByTestId('value.subscription.row')).toHaveLength(2));
  });

  it.each([
    { row: 0, id: '01a26000-0000-7000-8000-00000000000a', stored: 'max_20x', chosen: 'pro', first: 'Pro', plans: 6 },
    {
      row: 1,
      id: '01a26000-0000-7000-8000-00000000000c',
      stored: 'openai_pro_200',
      chosen: 'openai_plus',
      first: 'ChatGPT Plus',
      plans: 8,
    },
  ])('offers and saves only the plans of the provider of subscription $row', async (kind) => {
    const { calls } = open(
      PAGE,
      hub(
        () => closed(fixtureOf('both-programs.json')),
        () => writtenOf(0, 1),
        () => settingsFixture('both-programs.json'),
      ),
      { role: 'admin' },
    );
    await waitFor(() => expect(screen.getAllByTestId('value.subscription.tier')[kind.row]).toBeEnabled());
    const select = screen.getAllByTestId('value.subscription.tier')[kind.row] as HTMLSelectElement;
    expect(select).toHaveValue(kind.stored);
    const options = within(select).getAllByRole('option') as HTMLOptionElement[];
    const listed = (fixtureOf('both-programs.json').subscriptions as { offered_tiers: string[] }[])[kind.row]!;
    expect(options.map((option) => option.value)).toEqual(['', ...listed.offered_tiers]);
    expect(options).toHaveLength(kind.plans + 1);
    expect(options[1]).toHaveTextContent(kind.first);
    expect(screen.getAllByTestId('value.subscription.cost')[kind.row]).toHaveTextContent('$46.67');
    fireEvent.change(select, { target: { value: kind.chosen } });
    await waitFor(() => expect(screen.getByTestId('value.subscriptions.saved')).toBeInTheDocument());
    expect(calls().find((call) => call.method === 'PUT')!.body).toEqual({
      assignments: [{ subscription_id: kind.id, tier: kind.chosen }],
    });
  });

  it.each([
    { locale: 'en', orgName: 'Acme', shown: 'Acme' },
    { locale: 'en', orgName: undefined, shown: 'Organization' },
    { locale: 'de', orgName: undefined, shown: 'Organisation' },
  ] as const)('names the organization as the owner of its own records of both programs: $shown', async (row) => {
    const subscriptions = (fixtureOf('both-programs.json').subscriptions as Record<string, unknown>[]).map((item) => ({
      ...item,
      owner_id: ORG,
    }));
    open(
      PAGE,
      hub(() => closed(answerOf({ subscriptions }))),
      { role: 'admin', locale: row.locale, ...(row.orgName !== undefined && { orgName: row.orgName }) },
    );
    await waitFor(() => expect(screen.getAllByTestId('value.subscription.row')).toHaveLength(2));
    expect(screen.getAllByTestId('value.subscription.owner').map((item) => item.textContent)).toEqual([
      row.shown,
      row.shown,
    ]);
  });

  it.each([
    { locale: 'en', owned: true, counted: 'use', shown: 'Belongs to the organization' },
    { locale: 'en', owned: true, counted: 'both', shown: 'Belongs to the organization and served its sessions' },
    // an older hub counts an owned record that no use releases by its sessions alone
    { locale: 'en', owned: true, counted: 'served', shown: 'Belongs to the organization and served its sessions' },
    { locale: 'en', owned: false, counted: 'use', shown: 'Assigned to the organization' },
    { locale: 'en', owned: false, counted: 'both', shown: 'Assigned and served its sessions' },
    { locale: 'en', owned: false, counted: 'served', shown: 'Served its sessions' },
    { locale: 'de', owned: true, counted: 'use', shown: 'Gehört der Organisation' },
    { locale: 'de', owned: true, counted: 'both', shown: 'Gehört der Organisation und hat ihre Sitzungen bedient' },
    { locale: 'de', owned: false, counted: 'use', shown: 'Der Organisation zugewiesen' },
    { locale: 'de', owned: false, counted: 'both', shown: 'Zugewiesen und hat ihre Sitzungen bedient' },
  ] as const)('says why it counts a record of either program: $locale, owned $owned, $counted', async (row) => {
    const both = fixtureOf('both-programs.json').subscriptions as Record<string, unknown>[];
    expect(both.map((item) => item.provider)).toEqual(['claude', 'openai']);
    const subscriptions = both.map((item) => ({
      ...item,
      owner_id: row.owned ? ORG : ADA,
      counted_by: row.counted,
    }));
    open(
      PAGE,
      hub(() => closed(answerOf({ subscriptions }))),
      { role: 'admin', locale: row.locale },
    );
    await waitFor(() => expect(screen.getAllByTestId('value.subscription.row')).toHaveLength(2));
    expect(screen.getAllByTestId('value.subscription.counted').map((item) => item.textContent)).toEqual([
      row.shown,
      row.shown,
    ]);
  });

  it('names a period without subscriptions', async () => {
    open(
      PAGE,
      hub(() => answerOf({ subscriptions: [] })),
      { role: 'admin' },
    );
    await waitFor(() =>
      expect(text('value.subscriptions.none')).toBe('The organization counts no subscription in this period.'),
    );
  });

  it('tells a member that only an admin sees the single subscriptions', async () => {
    const { calls } = open(
      PAGE,
      hub(() => fixtureOf('member-without-subscriptions.json')),
      { role: 'colleague' },
    );
    await waitFor(() => expect(screen.getByTestId('value.subscriptions.none')).toBeInTheDocument());
    expect(text('value.subscriptions.none')).toMatch(
      /^The single subscriptions are shown to an organization admin only/,
    );
    // the hub would refuse the list: it is not asked
    expect(calls()).toEqual([]);
  });

  it('says while it reads', () => {
    open(PAGE, hub(pending));
    expect(screen.getByTestId('value.loading')).toBeInTheDocument();
  });

  it('names a record whose owner is no active member plainly, and waits for the stored tiers', async () => {
    // also a record that only served the organization's sessions, of an owner who is no active member and whose pool
    // does not reach the organization now
    const subscriptions = (answerOf().subscriptions as Record<string, unknown>[]).map((row) => ({
      ...row,
      counted_by: 'served',
      owner_id: null,
      pool: false,
    }));
    open(
      PAGE,
      hub(() => closed(answerOf({ subscriptions })), undefined, pending),
      { role: 'admin' },
    );
    await waitFor(() => expect(screen.getAllByTestId('value.subscription.row')).toHaveLength(2));
    expect(screen.getAllByTestId('value.subscription.owner').map((item) => item.textContent)).toEqual([
      'No active member of the organization',
      'No active member of the organization',
    ]);
    expect(screen.getAllByTestId('value.subscription.counted').map((item) => item.textContent)).toEqual([
      'Served its sessions',
      'Served its sessions',
    ]);
    expect(screen.getByTestId('value.settings.loading')).toBeInTheDocument();
    for (const select of screen.getAllByTestId('value.subscription.tier')) {
      expect(select).toBeDisabled();
      expect(select).toHaveValue('');
    }
  });

  it('names such a record in German', async () => {
    const [first, ...rest] = answerOf().subscriptions as Record<string, unknown>[];
    // an older hub names no provider, and the page guesses none
    const subscriptions = [
      { ...first, counted_by: 'served', owner_id: null, pool: false, provider: undefined },
      ...rest,
    ];
    open(
      PAGE,
      hub(() => closed(answerOf({ subscriptions }))),
      { role: 'admin', locale: 'de' },
    );
    await waitFor(() => expect(screen.getAllByTestId('value.subscription.row')).toHaveLength(2));
    expect(screen.getAllByTestId('value.subscription.owner')[0]).toHaveTextContent(
      /^Kein aktives Mitglied der Organisation$/,
    );
    expect(screen.getAllByTestId('value.subscription.provider').map((item) => item.textContent)).toEqual([
      'Anbieter nicht gemeldet',
      'ChatGPT',
    ]);
  });
});

describe('a count of one and a count of many', () => {
  /** The answer with every counted figure at one (`one`) or above one. */
  const counted = (one: boolean) => {
    const base = answerOf();
    const [tier, ...tiers] = base.tiers as Record<string, unknown>[];
    const [task, ...tasks] = base.tasks as Record<string, unknown>[];
    const [sub, ...subs] = base.subscriptions as Record<string, unknown>[];
    return answerOf({
      subscription: { ...(base.subscription as object), subscriptions: one ? 1 : 3, priced_subscriptions: 1 },
      tiers: [{ ...tier, active_days: one ? 1 : 2.5, price_changes: one ? 1 : 2 }, ...tiers],
      unassigned: { subscriptions: one ? 1 : 2, active_days: one ? 1 : 2.5 },
      tasks: [{ ...task, tokens: one ? 1 : 2 }, ...tasks],
      subscriptions: [{ ...sub, active_days: one ? 1 : 2.5 }, ...subs],
    });
  };
  const CASES = [
    {
      locale: 'en',
      one: true,
      cost: /, from 1 of 1 counted subscription\.$/,
      changes: '1 other price in the period',
      unassigned: '1 counted subscription without a tier (1 day active) is left out of the subscription cost.',
      days: '1 day',
      tokens: '1 token',
    },
    {
      locale: 'en',
      one: false,
      cost: /, from 1 of 3 counted subscriptions\.$/,
      changes: '2 other prices in the period',
      unassigned: '2 counted subscriptions without a tier (2.5 days active) are left out of the subscription cost.',
      days: '2.5 days',
      tokens: '2 tokens',
    },
    {
      locale: 'de',
      one: true,
      cost: /, aus 1 von 1 gezählten Abo\.$/,
      changes: '1 weiterer Preis im Zeitraum',
      unassigned: '1 gezähltes Abo ohne Stufe (1 Tag aktiv) ist nicht in den Abo-Kosten enthalten.',
      days: '1 Tag',
      tokens: '1 Token',
    },
    {
      locale: 'de',
      one: false,
      cost: /, aus 1 von 3 gezählten Abos\.$/,
      changes: '2 weitere Preise im Zeitraum',
      unassigned: '2 gezählte Abos ohne Stufe (2,5 Tage aktiv) sind nicht in den Abo-Kosten enthalten.',
      days: '2,5 Tage',
      tokens: '2 Tokens',
    },
  ] as const;

  it.each(CASES)('$locale, one: $one - the tiers, their prices and the subscriptions without a tier', async (row) => {
    open(
      `${VALUE}/assumptions`,
      hub(() => counted(row.one)),
      { locale: row.locale },
    );
    await waitFor(() => expect(screen.getByTestId('value.tiers')).toBeInTheDocument());
    expect(text('value.tiers.cost')).toMatch(row.cost);
    expect(screen.getAllByTestId('value.tier.changes')[0]).toHaveTextContent(row.changes);
    expect(within(screen.getByTestId('value.tiers.table.claude')).getAllByText(row.days).length).toBeGreaterThan(0);
    expect(text('value.unassigned')).toBe(row.unassigned);
  });

  it.each(CASES)('$locale, one: $one - the tokens of a row', async (row) => {
    open(
      VALUE,
      hub(() => counted(row.one)),
      { locale: row.locale },
    );
    await loaded();
    expect(within(screen.getAllByTestId('value.task.row')[0]!).getByTestId('value.row.tokens')).toHaveTextContent(
      row.tokens,
    );
  });

  it.each(CASES)('$locale, one: $one - the active days of a subscription', async (row) => {
    open(
      `${VALUE}/subscriptions`,
      hub(() => closed(counted(row.one))),
      { role: 'admin', locale: row.locale },
    );
    await waitFor(() => expect(screen.getAllByTestId('value.subscription.row')).toHaveLength(2));
    expect(screen.getAllByTestId('value.subscription.days')[0]).toHaveTextContent(new RegExp(`^${row.days}$`));
  });
});
