// U-WEB-ui-costs (ADR-1010, 06-web.md section 9.3): the overview `/o/:org/costs` of the cost monitoring - the two
// headline figures labeled "Real costs (charged)" and "Computed costs (equivalent at market prices)", side by side and
// never added, each with its (i) naming the formula and the hub's rates; "Charged without a task"; the note on the even
// spread before the exact recording; the split by type with the hub's shares as bars, the formula of each type, by
// model and the quantities on request; the course per bucket; the people and the most expensive tasks with their
// links (person's page, the task's tab "Consumption" only where readable) and "Show all"; the period in the address,
// every change read again from the hub, and again as `useFreshReload` says (the credit badge's interval while visible,
// when visible again, after a reconnect of the live channel); loading, failure, the feature off,
// a refusal, and the empty period.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { localTimeZone } from '../../../src/core/i18n';
import { HubError } from '../../../src/core/net/signedFetch';
import { OVERVIEW_ROWS } from '../../../src/ui/screens/costs/CostsScreen';
import { REFRESH_MS as CREDIT_REFRESH_MS } from '../../../src/ui/shell/header/billing';
import { ADA, BOB, FROM, ORG, overview, person, TASK_A, TASK_B, topTask } from '../../core/costs/fixtures';
import { infoTexts } from '../explained';
import { open, paramsOf, reconnect, showPage } from './world';

// the canvas chart is drawn in the browser specs; here it names its series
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
    task === '0190f000-0000-7000-8000-0000000000d1'
      ? { status: 'verified', text: 'Build the cost page' }
      : { status: 'missing' },
}));

const COSTS = `/o/${ORG}/costs`;
/** The overview with its two details opened by the address (closed by default, C6). */
const OPEN = `${COSTS}?types=1&course=1`;
const text = (id: string) => screen.getByTestId(id).textContent;

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  showPage('visible');
});

describe('the overview of the costs', () => {
  it('shows real and computed costs as two labeled figures, never added together', async () => {
    const { targets } = open(COSTS, () => overview());
    await waitFor(() => expect(screen.getByTestId('costs.headline')).toBeInTheDocument());
    expect(text('costs.real.label')).toBe('Real costs (charged)');
    expect(text('costs.real.value')).toBe('$12.34');
    expect(text('costs.computed.label')).toBe('Computed costs (equivalent at market prices)');
    expect(text('costs.computed.value')).toBe('$56.78');
    // the sum of both ($69.12) stands nowhere on the page
    expect(document.body.textContent).not.toContain('69.12');
    expect(text('costs.without-task')).toBe('Charged without a task: $0.34 (3 charges)');
    expect(text('costs.quantities')).toBe('4.5M tokens');
    expect(screen.queryByText(/is spread evenly/)).toBeNull();
    expect(infoTexts('costs.figures.info')).toEqual([
      "Before 12/08/2026, 00:00 the course is spread evenly over each session's lifetime.",
    ]);
    // Today by default, in the viewer's time zone
    expect(paramsOf(targets()[0]!)).toEqual({ period: 'today', tz: localTimeZone(), limit: '3' });
    expect(targets()[0]!.startsWith(`/v1/orgs/${ORG}/costs?`)).toBe(true);
    expect(screen.getByTestId('costs.period.today')).toHaveAttribute('aria-checked', 'true');
    // the prototype's control holds the period alone; Hour or Day stands quietly in the course card's tools
    expect(within(screen.getByTestId('costs.period')).queryByTestId('costs.bucket')).toBeNull();
    expect(within(screen.getByTestId('costs.course-card.head')).getByTestId('costs.bucket')).toBeVisible();
    // the prototype's tabs of the same pages
    expect(screen.getByTestId('costs.tab.overview')).toHaveAttribute('aria-current', 'page');
    expect(screen.getByTestId('costs.tab.models')).toHaveAttribute('href', `${COSTS}/models`);
  });

  it.each([
    ['en', 1, 'Charged without a task: $0.34 (1 charge)'],
    ['en', 2, 'Charged without a task: $0.34 (2 charges)'],
    // the German amount has a no-break space before its sign
    ['de', 1, 'Ohne Task belastet: 0,34 $ (1 Buchung)'],
    ['de', 2, 'Ohne Task belastet: 0,34 $ (2 Buchungen)'],
  ] as const)('names the charges without a task in the %s singular or plural (%i)', async (locale, charges, words) => {
    open(
      COSTS,
      () => {
        const answer = overview();
        return { ...answer, totals: { ...answer.totals, without_task: { real_micro_usd: 340_000, charges } } };
      },
      locale,
    );
    await waitFor(() => expect(screen.getByTestId('costs.headline')).toBeInTheDocument());
    expect(text('costs.without-task')).toBe(words);
  });

  it('names no spread when the exact recording began exactly at the start of the span', async () => {
    // the span begins at `recorded_since`: nothing of it lies before the exact recording
    open(COSTS, () => overview({ extra: { recorded_since: FROM } }));
    await waitFor(() => expect(screen.getByTestId('costs.headline')).toBeInTheDocument());
    expect(screen.queryByTestId('costs.figures.info')).toBeNull();
  });

  it('explains each headline figure with its formula and the hub rates', async () => {
    open(COSTS, () => overview());
    await waitFor(() => expect(screen.getByTestId('costs.headline')).toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: 'How “Real costs (charged)” is computed' }));
    const real = screen.getByTestId('costs.real.info.text');
    expect(within(real).getByTestId('costs.formula.real')).toHaveTextContent(
      "The money booked to the organization's credit.",
    );
    expect(within(real).getByTestId('costs.rates.versions')).toHaveTextContent(
      'Price list versions of the charges: 3.',
    );
    fireEvent.click(screen.getByTestId('costs.real.info.close'));
    fireEvent.click(screen.getByTestId('costs.computed.info'));
    const computed = screen.getByTestId('costs.computed.info.text');
    expect(within(computed).getByTestId('costs.formula.computed')).toHaveTextContent(
      'What the consumption would cost at market prices – a comparison value, never money spent.',
    );
    expect(within(computed).getByTestId('costs.rates.bases')).toHaveTextContent(
      // the bases in the words of the task's tab "Consumption"
      'Bases of the token values in this period: provider price, list price.',
    );
    // an admin (the hub sent the market prices): the link to the one place of the list with its sources, no list here
    expect(within(computed).queryByTestId('costs.rates.price')).toBeNull();
    const link = within(computed).getByTestId('costs.rates.link');
    expect(link).toHaveTextContent('Market prices with their sources (Billing)');
    expect(link).toHaveAttribute('href', `/o/${ORG}/billing#billing-market`);
    // what the figures leave out stands on the page, below them
    expect(within(computed).queryByTestId('costs.egress-through')).toBeNull();
    expect(within(screen.getByTestId('costs.headline')).getByTestId('costs.egress-through')).toHaveTextContent(
      'Network egress after 12/11/2026, 18:00 is not in the figures yet.',
    );
  });

  it('shows a member who is no admin the formulas alone: the hub sends them no market prices', async () => {
    const body = overview();
    const { market_prices: _admins, ...rates } = body.rates;
    open(OPEN, () => ({ ...body, rates }));
    await waitFor(() => expect(screen.getByTestId('costs.headline')).toBeInTheDocument());
    fireEvent.click(screen.getByTestId('costs.computed.info'));
    const computed = screen.getByTestId('costs.computed.info.text');
    expect(within(computed).getByTestId('costs.formula.computed')).toBeVisible();
    expect(within(computed).getByTestId('costs.rates.bases')).toBeVisible();
    for (const id of ['costs.rates.market', 'costs.rates.link', 'costs.rates.none', 'costs.rates.price'])
      expect(within(computed).queryByTestId(id)).toBeNull();
    fireEvent.click(screen.getByTestId('costs.computed.info.close'));
    // the info sheet of a type: its formula alone, also for a resource without a price in force
    for (const type of ['vcpu', 'egress']) {
      fireEvent.click(screen.getByTestId(`costs.type.info.computed.${type}`));
      const sheet = screen.getByTestId(`costs.type.info.computed.${type}.text`);
      expect(within(sheet).getByTestId('costs.type.formula')).toBeVisible();
      expect(within(sheet).queryByTestId('costs.rates.link')).toBeNull();
      expect(within(sheet).queryByTestId('costs.rates.none')).toBeNull();
      fireEvent.click(screen.getByTestId(`costs.type.info.computed.${type}.close`));
    }
  });

  it('shows the course and the three tables as the prototype, the split by type closed until asked for', async () => {
    const { address } = open(COSTS, () => overview());
    await waitFor(() => expect(screen.getByTestId('costs.headline')).toBeInTheDocument());
    // the prototype's overview: the figures, the chart, the tables by model, person and task; the split by type closed
    expect(screen.getByTestId('costs.types-detail.toggle')).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByTestId('costs.types')).toBeNull();
    expect(screen.getByTestId('costs.course')).toBeVisible();
    // one line chart in the design's line style, no stacked bars
    expect(screen.getAllByTestId('costs.course.chart')).toHaveLength(1);
    expect(screen.queryByTestId('monitoring.chart')).toBeNull();
    expect(screen.getByTestId('costs.models.table')).toBeVisible();
    expect(screen.getByTestId('costs.people.list')).toBeVisible();
    expect(screen.getByTestId('costs.tasks.list')).toBeVisible();
    expect(screen.getByTestId('costs.types-detail.toggle')).toHaveTextContent('By cost type');
    fireEvent.click(screen.getByTestId('costs.types-detail.toggle'));
    expect(screen.getByTestId('costs.types')).toBeVisible();
    // the disclosure names the section: no second heading inside it
    expect(within(screen.getByTestId('costs.types')).queryByRole('heading', { level: 2 })).toBeNull();
    expect(address()).toBe(`${COSTS}?types=1`);
  });

  it('gives the course the full width, pairs the people with the tasks from lg, and wraps its tabs (#2269)', async () => {
    open(COSTS, () => overview());
    await waitFor(() => expect(screen.getByTestId('costs.headline')).toBeInTheDocument());
    // the course stands alone in the full width of the page, the models below it: a chart never shares its line
    // (ADR-3757)
    const page = screen.getByTestId('costs.page');
    expect(screen.getByTestId('costs.course-card').parentElement).toBe(page);
    expect(screen.getByTestId('costs.models').parentElement).toBe(page);
    expect(page).toHaveClass('flex', 'flex-col');
    // two cards side by side from `lg` (`PAIR` of CostsScreen.tsx), one below the other below it
    const people = screen.getByTestId('costs.people').parentElement!;
    expect(people).toBe(screen.getByTestId('costs.tasks').parentElement);
    expect(people).not.toBe(page);
    expect(people).toHaveClass('grid', 'lg:grid-cols-2');
    expect(people).not.toHaveClass('grid-cols-2');
    // the tabs wrap where the row is too narrow, never a box that scrolls sideways (ADR-796 C12)
    const tabs = screen.getByTestId('costs.tabs');
    expect(tabs).toHaveClass('flex', 'flex-wrap');
    expect(tabs).not.toHaveClass('overflow-x-auto');
  });

  it('splits the costs by type with the hub shares and explains each type', async () => {
    open(OPEN, () => overview());
    await waitFor(() => expect(screen.getByTestId('costs.types')).toBeInTheDocument());
    const computed = within(screen.getByTestId('costs.types.computed')).getAllByTestId('costs.type');
    expect(computed.map((row) => row.dataset.type)).toEqual(['tokens', 'vcpu', 'egress']);
    // the hub's share as the design's meter: its figure and what it measures in its name
    expect(within(computed[0]!).getByTestId('costs.type.share')).toHaveAccessibleName(
      'Share of Tokens of the computed costs: 53 %',
    );
    expect(within(computed[0]!).getByTestId('costs.type.amount')).toHaveTextContent('$30.00');
    const real = within(screen.getByTestId('costs.types.real')).getAllByTestId('costs.type');
    expect(real.map((row) => within(row).getByTestId('costs.type.name').textContent)).toEqual(['Tokens', 'Runtime']);
    // the formula of vCPU with its market price only
    fireEvent.click(screen.getByTestId('costs.type.info.computed.vcpu'));
    const vcpu = screen.getByTestId('costs.type.info.computed.vcpu.text');
    expect(within(vcpu).getByTestId('costs.type.formula')).toHaveTextContent(
      'vCPUs reserved × the hours they were held × the price per vCPU hour.',
    );
    expect(within(vcpu).getByTestId('costs.rates.link')).toHaveAttribute('href', `/o/${ORG}/billing#billing-market`);
    fireEvent.click(screen.getByTestId('costs.type.info.computed.vcpu.close'));
    // egress has no price in force in this span
    fireEvent.click(screen.getByTestId('costs.type.info.computed.egress'));
    expect(
      within(screen.getByTestId('costs.type.info.computed.egress.text')).getByTestId('costs.rates.none'),
    ).toBeVisible();
    fireEvent.click(screen.getByTestId('costs.type.info.computed.egress.close'));
    fireEvent.click(screen.getByTestId('costs.type.info.computed.tokens'));
    expect(
      within(screen.getByTestId('costs.type.info.computed.tokens.text')).getByTestId('costs.rates.bases'),
    ).toBeVisible();
    fireEvent.click(screen.getByTestId('costs.type.info.computed.tokens.close'));
    fireEvent.click(screen.getByTestId('costs.type.info.real.runtime'));
    expect(
      within(screen.getByTestId('costs.type.info.real.runtime.text')).getByTestId('costs.type.formula'),
    ).toHaveTextContent("VM hours × the price list's US dollars per hour of the VM's size.");
  });

  it('opens the models and the quantities on request, with the quantity without a price', async () => {
    open(OPEN, () => overview());
    await waitFor(() => expect(screen.getByTestId('costs.models')).toBeInTheDocument());
    // the card "By model", open as the prototype's; two models: no "Show all"
    expect(screen.queryByTestId('costs.models.overview.show-all')).toBeNull();
    const models = within(screen.getByTestId('costs.models.table')).getAllByTestId('costs.models.table.row');
    expect(models.map((row) => row.textContent)).toEqual([
      expect.stringContaining('model-large'),
      expect.stringContaining('Model not known'),
    ]);
    fireEvent.click(screen.getByTestId('costs.quantities-detail.toggle'));
    expect(screen.getByTestId('costs.type.unpriced')).toHaveTextContent('5.5 GiB without a price');
    // the kind as a label of its own
    const labels = within(screen.getByTestId('costs.quantities.table'))
      .getAllByTestId('costs.quantities.table.cell')
      .filter((cell) => cell.dataset.column === 'type')
      .map((cell) => cell.textContent);
    expect(labels).toEqual([
      'Tokens (computed)',
      'Processing power (computed)',
      'Outgoing network traffic (computed)',
      'Tokens (real)',
      'Runtime (real)',
    ]);
    expect(
      within(screen.getByTestId('costs.quantities.table')).getAllByTestId('costs.quantities.table.row'),
    ).toHaveLength(5);
    expect(screen.getAllByTestId('costs.type.quantity').map((item) => item.textContent)).toEqual([
      '4,500,000 tokens',
      '250.5 vCPU hours',
      '20 GiB',
      '4,000,000 tokens',
      '0 hours',
    ]);
  });

  it('names a unit this client has no word for as the hub names it', async () => {
    const body = overview();
    const row = { type: 'disk', amount_micro_usd: 1, share: 0.1, quantity: 2, unit: 'tib_year', unpriced_quantity: 0 };
    open(`${COSTS}?types=1&quantities=1`, () => ({ ...body, by_type: { ...body.by_type, computed: [row] } }));
    expect((await screen.findAllByTestId('costs.type.quantity'))[0]).toHaveTextContent('2 tib_year');
  });

  it('says when the span has no tokens', async () => {
    open(OPEN, () => ({ ...overview(), models: [] }));
    await waitFor(() => expect(screen.getByTestId('costs.models')).toBeInTheDocument());
    expect(screen.getByTestId('costs.models.none')).toHaveTextContent('No tokens in this period.');
  });

  it('draws the course of the computed and the real costs per bucket', async () => {
    open(OPEN, () => overview());
    await waitFor(() => expect(screen.getByTestId('costs.course')).toBeInTheDocument());
    const course = screen.getByTestId('costs.course');
    expect(course).toHaveAttribute('data-bucket', 'day');
    expect(course).toHaveAttribute('data-kind', 'computed');
    const card = screen.getByTestId('costs.course-card');
    expect(within(card).getByRole('heading', { level: 2 })).toHaveTextContent('Computed costs per day');
    // one line chart of the hub's series per type in the order of the page, named at their ends; the value axis in
    // short dollars (the largest value, 20 USD)
    const chart = within(card).getByTestId('costs.course.chart');
    expect(within(chart).getByRole('img')).toHaveAccessibleName('Computed costs per day');
    expect(
      within(chart)
        .getAllByTestId('calm.chart.end')
        .map((end) => end.textContent),
    ).toEqual(['Tokens', 'Processing power', 'Memory', 'Disk', 'Dedicated Mac', 'Outgoing network traffic']);
    expect(within(chart).getByTestId('costs.course.chart.y')).toHaveTextContent(/^20 USD0$/);
    const line = (at: number) => chart.querySelector(`polyline[data-series="${at}"]`)!;
    expect(line(0).getAttribute('class')).toContain('stroke-theme-accent-border-strong');
    expect(line(1).getAttribute('class')).toContain('stroke-theme-text-subtle');
    expect(line(5).getAttribute('class')).toContain('stroke-theme-border-control');
    // the exact values of every bucket on request, the hub's figures as they are
    fireEvent.click(within(card).getByTestId('costs.course.table.toggle'));
    const table = within(card).getByRole('table');
    expect(table).toHaveTextContent('Tokens');
    expect(table).toHaveTextContent('Outgoing network traffic');
    expect(table).toHaveTextContent('$20.00');
    fireEvent.click(within(card).getByTestId('costs.course.computed.info'));
    expect(screen.getByTestId('costs.course.computed.info.text')).toHaveTextContent('market prices');
    fireEvent.click(screen.getByTestId('costs.course.computed.info.close'));
    // the real costs in the same card: a type with only zeros in the span draws no line
    fireEvent.click(within(card).getByTestId('costs.course.kind.real'));
    expect(course).toHaveAttribute('data-kind', 'real');
    expect(within(card).getByRole('heading', { level: 2 })).toHaveTextContent('Real costs per day');
    // one line left: the card's title names it, no end label
    expect(within(within(card).getByTestId('costs.course.chart')).queryAllByTestId('calm.chart.end')).toEqual([]);
    expect(within(card).getByTestId('costs.course.chart').querySelectorAll('polyline')).toHaveLength(1);
    fireEvent.click(within(card).getByTestId('costs.course.real.info'));
    expect(screen.getByTestId('costs.course.real.info.text')).toHaveTextContent(
      "The money booked to the organization's credit.",
    );
  });

  it("writes every time in the answer's time zone, not in UTC", async () => {
    // Asia/Kolkata is UTC+05:30: each time of the page stands half an hour past its UTC hour
    const body = overview();
    open(OPEN, () => ({
      ...body,
      time_zone: 'Asia/Kolkata',
      bucket: 'hour',
      series: { ...body.series, buckets: ['2026-12-09T18:30:00.000Z', '2026-12-10T00:00:00.000Z'] },
    }));
    await waitFor(() => expect(screen.getByTestId('costs.course')).toHaveAttribute('data-bucket', 'hour'));
    const normal = (value: string | null) => value!.replace(/\s+/g, ' ');
    expect(infoTexts('costs.figures.info').map(normal)).toEqual([
      "Before 12/08/2026, 05:30 the course is spread evenly over each session's lifetime.",
    ]);
    expect(normal(screen.getByTestId('costs.egress-through').textContent)).toBe(
      'Network egress after 12/11/2026, 23:30 is not in the figures yet.',
    );
    // the course's time labels: the buckets of the hub in the answer's zone (midnight and 05:30 of 10 December)
    const card = screen.getByTestId('costs.course-card');
    fireEvent.click(within(card).getByTestId('costs.course.table.toggle'));
    const times = within(card)
      .getAllByTestId('monitoring.chart.table.row')
      .map((row) => normal(row.querySelector('th')!.textContent))
      .sort();
    expect(times).toEqual(['Dec 10, 2026, 12:00 AM', 'Dec 10, 2026, 5:30 AM']);
  });

  it('draws hours when the hub sums hours, and names no rate the span has none of', async () => {
    open(OPEN, () => ({ ...overview(), bucket: 'hour', rates: { market_prices: [] }, egress_through: null }));
    await waitFor(() => expect(screen.getByTestId('costs.course')).toHaveAttribute('data-bucket', 'hour'));
    const card = screen.getByTestId('costs.course-card');
    fireEvent.click(within(card).getByTestId('costs.course.kind.real'));
    expect(within(card).getByRole('heading', { level: 2 })).toHaveTextContent('Real costs per hour');
    fireEvent.click(within(card).getByTestId('costs.course.table.toggle'));
    expect(within(card).getByRole('table')).toHaveTextContent('Dec 10, 2026, 12:00 AM');
    fireEvent.click(screen.getByTestId('costs.computed.info'));
    const computed = screen.getByTestId('costs.computed.info.text');
    expect(within(computed).queryByTestId('costs.rates.bases')).toBeNull();
    expect(within(computed).getByTestId('costs.rates.none')).toHaveTextContent('No market price was in force');
    expect(screen.queryByTestId('costs.egress-through')).toBeNull();
    fireEvent.click(screen.getByTestId('costs.computed.info.close'));
    fireEvent.click(screen.getByTestId('costs.real.info'));
    expect(within(screen.getByTestId('costs.real.info.text')).queryByTestId('costs.rates.versions')).toBeNull();
  });

  it('names the people by the member list and links each to their page with the period', async () => {
    const { router } = open(`${COSTS}?period=30d`, () => overview());
    await waitFor(() => expect(screen.getByTestId('costs.people.list')).toBeInTheDocument());
    const rows = within(screen.getByTestId('costs.people.list')).getAllByTestId('costs.person.row');
    expect(rows.map((row) => within(row).getByTestId('costs.person.link').textContent)).toEqual([
      'Ada Lovelace',
      'Bob Builder',
    ]);
    expect(within(rows[0]!).getByTestId('costs.row.real')).toHaveTextContent('Real $9.00');
    expect(within(rows[0]!).getByTestId('costs.row.computed')).toHaveTextContent('Computed $40.00');
    // the columns name Real and Computed: the word in a cell only on a phone, whose rows have no head
    expect(within(within(rows[0]!).getByTestId('costs.row.real')).getByText('Real')).toHaveClass('md:hidden');
    // the person as plain text with the link on the name; the ID is copied in the row's menu, never beside the name
    expect(within(rows[0]!).queryByTestId('calm.copy-id')).toBeNull();
    fireEvent.click(within(rows[0]!).getByTestId('costs.person.menu.more'));
    expect(within(rows[0]!).getByTestId('costs.person.copy-id')).toHaveTextContent('Copy ID');
    expect(within(rows[0]!).getByTestId('costs.person.tasks')).toHaveTextContent('3 tasks');
    expect(within(rows[1]!).getByTestId('costs.person.tasks')).toHaveTextContent('1 task');
    // the share is the full list's (an `extra` column): the overview's card stands at half the width from `lg`
    expect(within(rows[0]!).queryByTestId('costs.person.computed-share')).toBeNull();
    expect(within(rows[0]!).getByTestId('costs.person.link')).toHaveAttribute(
      'href',
      `${COSTS}/people/${ADA}?period=30d`,
    );
    // the hub counts 7 people: the full list is one link away
    expect(screen.getByTestId('costs.people.overview.show-all')).toHaveTextContent('Show all 7');
    expect(screen.getByTestId('costs.people.overview.show-all')).toHaveAttribute('href', `${COSTS}/people?period=30d`);
    fireEvent.click(within(rows[1]!).getByTestId('costs.person.link'));
    await waitFor(() => expect(router.state.location.pathname).toBe(`${COSTS}/people/${BOB}`));
    expect(router.state.location.search).toBe('?period=30d');
  });

  it('links a task the caller reads to its consumption, and names one it does not read by its number only', async () => {
    const { router } = open(COSTS, () => overview({ extra: {} }));
    await waitFor(() => expect(screen.getByTestId('costs.tasks.list')).toBeInTheDocument());
    const rows = within(screen.getByTestId('costs.tasks.list')).getAllByTestId('costs.task.row');
    expect(rows.map((row) => row.dataset.task)).toEqual([TASK_A, TASK_B]);
    const link = within(rows[0]!).getByTestId('costs.task.link');
    expect(link).toHaveTextContent('Task #41: Build the cost page');
    expect(link).toHaveAttribute('href', `/o/${ORG}/t/${TASK_A}?tab=consumption`);
    // the task's person is the full list's (an `extra` column): the overview's card stands at half the width from `lg`
    expect(within(rows[0]!).queryByTestId('costs.person.link')).toBeNull();
    expect(within(rows[1]!).queryByTestId('costs.task.link')).toBeNull();
    expect(within(rows[1]!).getByTestId('costs.task.hidden')).toHaveTextContent('Task #42not readable for you');
    expect(screen.getByTestId('costs.tasks.overview.show-all')).toHaveAttribute('href', `${COSTS}/tasks`);
    fireEvent.click(link);
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${ORG}/t/${TASK_A}`));
    expect(router.state.location.search).toBe('?tab=consumption');
  });

  it('shows a readable task without a title yet by its number', async () => {
    const body = overview({ topTasks: [topTask(TASK_B, 7, true, BOB)] });
    body.totals.tasks = 1;
    open(COSTS, () => body);
    await waitFor(() => expect(screen.getByTestId('costs.task.link')).toHaveTextContent(/^Task #7$/));
    // the hub counts no more tasks than the overview shows: no "Show all"
    expect(screen.queryByTestId('costs.tasks.overview.show-all')).toBeNull();
  });

  it('reads the costs again for every change of the period, kept in the address', async () => {
    const { targets, address } = open(COSTS, () => overview());
    await waitFor(() => expect(targets()).toHaveLength(1));
    fireEvent.click(screen.getByTestId('costs.period.7d'));
    await waitFor(() => expect(targets()).toHaveLength(2));
    expect(paramsOf(targets()[1]!)).toMatchObject({ period: '7d' });
    expect(address()).toBe(`${COSTS}?period=7d`);
    // Month: the 30 days
    fireEvent.click(screen.getByTestId('costs.period.30d'));
    await waitFor(() => expect(targets()).toHaveLength(3));
    expect(paramsOf(targets()[2]!)).toEqual({ period: '30d', tz: localTimeZone(), limit: '3' });
    expect(screen.queryByTestId('costs.bucket')).toBeNull();
    // back to the default: the address is clean again
    fireEvent.click(screen.getByTestId('costs.period.today'));
    await waitFor(() => expect(address()).toBe(COSTS));
  });

  it('asks nothing for a chosen span whose fields are no times, and says so', async () => {
    const { targets } = open(`${COSTS}?period=range&from=soon&to=2026-12-02T20:00`, () => overview());
    expect(await screen.findByTestId('costs.range-invalid')).toHaveTextContent(
      'Enter a start and an end of the period.',
    );
    expect(screen.getByTestId('costs.from')).toHaveValue('');
    expect(screen.queryByTestId('costs.loading')).toBeNull();
    expect(targets()).toEqual([]);
  });

  it('reads again on the interval while visible, when visible again and after a reconnect, never while hidden', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const { targets, store, view } = open(COSTS, () => overview());
    await waitFor(() => expect(targets()).toHaveLength(1));
    // the interval of the credit badge (`useFreshReload`)
    act(() => void vi.advanceTimersByTime(CREDIT_REFRESH_MS - 1));
    expect(targets()).toHaveLength(1);
    act(() => void vi.advanceTimersByTime(1));
    await waitFor(() => expect(targets()).toHaveLength(2));
    // hidden: neither the interval nor the change of visibility reads
    act(() => showPage('hidden'));
    act(() => void vi.advanceTimersByTime(CREDIT_REFRESH_MS));
    expect(targets()).toHaveLength(2);
    // visible again: at once
    act(() => showPage('visible'));
    await waitFor(() => expect(targets()).toHaveLength(3));
    // a reconnect of the live channel
    act(() => reconnect(store));
    await waitFor(() => expect(targets()).toHaveLength(4));
    // each again for the period the page shows
    expect(new Set(targets()).size).toBe(1);
    // left: nothing reads any more
    view.unmount();
    act(() => void vi.advanceTimersByTime(CREDIT_REFRESH_MS));
    act(() => showPage('visible'));
    expect(targets()).toHaveLength(4);
  });

  it('reads the newly chosen period again, not the former one', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const { targets } = open(COSTS, () => overview());
    await waitFor(() => expect(targets()).toHaveLength(1));
    fireEvent.click(screen.getByTestId('costs.period.7d'));
    await waitFor(() => expect(targets()).toHaveLength(2));
    act(() => void vi.advanceTimersByTime(CREDIT_REFRESH_MS));
    await waitFor(() => expect(targets()).toHaveLength(3));
    expect(paramsOf(targets()[2]!)).toMatchObject({ period: '7d' });
  });

  it('asks nothing again while a chosen span holds no times, not even the period read before', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const { targets, store, router } = open(`${COSTS}?period=range`, () => overview());
    await waitFor(() => expect(targets()).toHaveLength(1));
    // a link to a chosen span whose start is no time
    await act(() => router.navigate(`${COSTS}?period=range&from=soon&to=2026-12-02T20:00`));
    await screen.findByTestId('costs.range-invalid');
    act(() => void vi.advanceTimersByTime(CREDIT_REFRESH_MS));
    act(() => showPage('visible'));
    act(() => reconnect(store));
    expect(targets()).toHaveLength(1);
  });

  it('shows the loading line, then a failure with its reason, and reads again on request', async () => {
    let fail = true;
    let release = () => {};
    const { targets } = open(COSTS, () => {
      if (fail) return new Promise((_, reject) => (release = () => reject(new HubError('forbidden', 403))));
      return overview();
    });
    await waitFor(() => expect(screen.getByTestId('costs.loading')).toHaveTextContent('Loading the costs …'));
    await act(async () => release());
    await waitFor(() => expect(screen.getByTestId('costs.failed')).toHaveAttribute('data-code', 'forbidden'));
    expect(text('costs.failed')).toMatch(/^The costs could not be read: /);
    fail = false;
    fireEvent.click(screen.getByTestId('costs.reload'));
    await waitFor(() => expect(screen.getByTestId('costs.headline')).toBeInTheDocument());
    expect(targets()).toHaveLength(2);
    expect(screen.queryByTestId('costs.failed')).toBeNull();
  });

  it('drops the failure once the automatic re-read of the same period succeeds', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    let fail = true;
    const { targets } = open(COSTS, () => {
      if (fail) throw new HubError('unavailable', 503);
      return overview();
    });
    await waitFor(() => expect(screen.getByTestId('costs.failed')).toHaveAttribute('data-code', 'unavailable'));
    fail = false;
    // the interval of the credit badge reads again, without "Reload"
    act(() => void vi.advanceTimersByTime(CREDIT_REFRESH_MS));
    await waitFor(() => expect(text('costs.real.value')).toBe('$12.34'));
    expect(screen.queryByTestId('costs.failed')).toBeNull();
    expect(targets()).toHaveLength(2);
  });

  it('says so when the hub has the cost monitoring off (its path answers as unknown)', async () => {
    open(COSTS, () => {
      throw new HubError('not_found', 404);
    });
    await waitFor(() => expect(screen.getByTestId('costs.failed')).toHaveAttribute('data-code', 'not_found'));
    expect(screen.queryByTestId('costs.headline')).toBeNull();
  });

  it('drops an answer of a period that is no longer chosen', async () => {
    const pending: ((value: unknown) => void)[] = [];
    const { targets } = open(COSTS, () => new Promise((resolve) => pending.push(resolve)));
    await waitFor(() => expect(targets()).toHaveLength(1));
    fireEvent.click(screen.getByTestId('costs.period.7d'));
    await waitFor(() => expect(targets()).toHaveLength(2));
    // the answer of Today arrives late: not shown
    await act(async () => pending[0]!({ ...overview({ real: 1_000_000 }), period: 'today' }));
    expect(screen.queryByTestId('costs.headline')).toBeNull();
    await act(async () => pending[1]!(overview()));
    await waitFor(() => expect(text('costs.real.value')).toBe('$12.34'));
  });

  it('keeps the figures of the chosen period when the answer of the former one arrives after them', async () => {
    const pending: ((value: unknown) => void)[] = [];
    const { targets } = open(COSTS, () => new Promise((resolve) => pending.push(resolve)));
    await waitFor(() => expect(targets()).toHaveLength(1));
    fireEvent.click(screen.getByTestId('costs.period.7d'));
    await waitFor(() => expect(targets()).toHaveLength(2));
    // the new answer first, then the late one of Today: the figures of 7 days stay, no loading line
    await act(async () => pending[1]!(overview()));
    await waitFor(() => expect(text('costs.real.value')).toBe('$12.34'));
    await act(async () => pending[0]!({ ...overview({ real: 1_000_000 }), period: 'today' }));
    expect(text('costs.real.value')).toBe('$12.34');
    expect(screen.queryByTestId('costs.loading')).toBeNull();
  });

  it('keeps the failure of the chosen period when the former one fails after it', async () => {
    const pending: ((failure: unknown) => void)[] = [];
    const { targets } = open(COSTS, () => new Promise((_, reject) => pending.push(reject)));
    await waitFor(() => expect(targets()).toHaveLength(1));
    fireEvent.click(screen.getByTestId('costs.period.7d'));
    await waitFor(() => expect(targets()).toHaveLength(2));
    // the new request fails first, then the late failure of Today: the failure of 7 days stays
    await act(async () => pending[1]!(new HubError('forbidden', 403)));
    await waitFor(() => expect(screen.getByTestId('costs.failed')).toHaveAttribute('data-code', 'forbidden'));
    await act(async () => pending[0]!(new HubError('unavailable', 503)));
    expect(screen.getByTestId('costs.failed')).toHaveAttribute('data-code', 'forbidden');
    expect(screen.queryByTestId('costs.loading')).toBeNull();
  });

  it('shows no figure of the former period while the new one is read', async () => {
    const pending: ((value: unknown) => void)[] = [];
    open(COSTS, (target) => (paramsOf(target).period === 'today' ? overview() : new Promise((r) => pending.push(r))));
    await waitFor(() => expect(text('costs.real.value')).toBe('$12.34'));
    fireEvent.click(screen.getByTestId('costs.period.30d'));
    await waitFor(() => expect(screen.getByTestId('costs.loading')).toBeVisible());
    expect(screen.queryByTestId('costs.headline')).toBeNull();
    await act(async () => pending[0]!(overview({ real: 5_000_000 })));
    await waitFor(() => expect(text('costs.real.value')).toBe('$5.00'));
  });

  it('shows the headline figures at 0 and says that the period has no costs', async () => {
    open(COSTS, () => ({
      ...overview({ real: 0, computed: 0, people: [], topTasks: [] }),
      totals: {
        ...overview().totals,
        real_micro_usd: 0,
        computed_micro_usd: 0,
        without_task: { real_micro_usd: 0, charges: 0 },
      },
      recorded_since: '2026-12-01T00:00:00.000Z',
    }));
    await waitFor(() => expect(screen.getByTestId('costs.empty')).toHaveTextContent('No costs in this period.'));
    expect(text('costs.real.value')).toBe('$0.00');
    expect(text('costs.computed.value')).toBe('$0.00');
    expect(screen.queryByTestId('costs.without-task')).toBeNull();
    expect(screen.queryByTestId('costs.figures.info')).toBeNull();
    expect(screen.getByTestId('costs.people.none')).toHaveTextContent('Nobody has costs in this period.');
    expect(screen.getByTestId('costs.tasks.none')).toHaveTextContent('No task has costs in this period.');
  });

  it.each([
    ['no real costs but computed ones', 0, 5_000_000, '$0.00', '$5.00'],
    ['no computed costs but real ones', 5_000_000, 0, '$5.00', '$0.00'],
  ])('does not call a period empty that has %s', async (_case, real, computed, realText, computedText) => {
    open(COSTS, () => overview({ real, computed }));
    await waitFor(() => expect(text('costs.computed.value')).toBe(computedText));
    expect(text('costs.real.value')).toBe(realText);
    expect(screen.queryByTestId('costs.empty')).toBeNull();
  });

  it('shows the first three people, and points to the quotas of the subscriptions', async () => {
    const many = Array.from({ length: 10 }, (_, index) =>
      person(`0190f000-0000-7000-8000-0000000001${String(index).padStart(2, '0')}`, 1, 2, 1),
    );
    open(COSTS, () => overview({ people: many }));
    await waitFor(() => expect(screen.getByTestId('costs.people.list')).toBeInTheDocument());
    expect(OVERVIEW_ROWS).toBe(3);
    expect(within(screen.getByTestId('costs.people.list')).getAllByTestId('costs.person.row')).toHaveLength(
      OVERVIEW_ROWS,
    );
    // a person the member list does not name
    expect(within(screen.getByTestId('costs.people.list')).getAllByTestId('costs.person.link')[0]).toHaveTextContent(
      'Name not known yet',
    );
    expect(screen.getByTestId('costs.quotas')).toHaveAttribute('href', '/subscriptions/usage');
  });

  it('speaks German', async () => {
    open(`${COSTS}?types=1&quantities=1`, () => overview(), 'de');
    await waitFor(() => expect(screen.getByTestId('costs.headline')).toBeInTheDocument());
    expect(text('costs.real.label')).toBe('Echte Kosten (belastet)');
    expect(text('costs.computed.label')).toBe('Berechnete Kosten (Gegenwert zu Marktpreisen)');
    // the kind of a quantity as a label ("berechnet"), the share's sentence inflected ("berechneten")
    const labels = within(screen.getByTestId('costs.quantities.table'))
      .getAllByTestId('costs.quantities.table.cell')
      .filter((cell) => cell.dataset.column === 'type')
      .map((cell) => cell.textContent);
    expect(labels[0]).toBe('Tokens (berechnet)');
    expect(labels.at(-1)).toBe('Laufzeit (echt)');
    expect(within(screen.getAllByTestId('costs.type')[0]!).getByTestId('costs.type.share')).toHaveAccessibleName(
      /^Anteil von Tokens an den berechneten Kosten: \d+ %$/,
    );
    // the app's word is "Task" (D-796-2): the tasks of the overview, their number and their count
    expect(within(screen.getByTestId('costs.tasks')).getByRole('heading')).toHaveTextContent('Teuerste Tasks');
    expect(within(screen.getByTestId('costs.tasks.list')).getAllByTestId('costs.task.row')[1]).toHaveTextContent(
      /^Task #42/,
    );
    expect(screen.getAllByTestId('costs.person.tasks')[0]).toHaveTextContent('3 Tasks');
    expect(screen.getByTestId('costs.tasks.overview.show-all')).toHaveAttribute('href', `${COSTS}/tasks`);
  });

  it('says "Task" in German everywhere, never "Aufgabe"', async () => {
    const { catalogs } = await import('../../../src/core/i18n');
    const german = Object.entries(catalogs.de).filter(([key]) => key.startsWith('costs.'));
    expect(german.length).toBeGreaterThan(50);
    expect(german.filter(([, text]) => /aufgabe/i.test(text))).toEqual([]);
    expect(catalogs.de['costs.sort.number_desc']).toBe('Tasknummer, höchste zuerst');
    expect(catalogs.de['costs.person.none']).toBe('Kein Task dieser Person hat Kosten in diesem Zeitraum.');
  });
});
