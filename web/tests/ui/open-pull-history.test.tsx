// U-WEB-ui-open-pull-history (ADR-1516 section 17): the course of the open pull requests over time, in jsdom against the
// core task world and a fake hub. The page reads only the Agent API (`GET /v1/orgs/{org}/pulls/open-history`) for the
// person and the age of its total, draws the hub's points as they are, says for whom a pull request counts in the past,
// and draws no line while the hub works the past out. The total and the line change at the same moment, whatever the
// order of the two answers. The core read refuses an answer for another filter or outside the contract.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { historyChartData, historyTarget, loadOpenHistory } from '../../src/core/repos/openHistory';
import { isolatedIndices } from '../../src/ui/charts/Sparkline';
import { wholeCounts } from '../../src/ui/screens/open-pulls/OpenPullHistory';
import { OpenPullsScreen } from '../../src/ui/screens/open-pulls/OpenPullsScreen';
import { taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';

// uPlot draws in the browser specs; here it is replaced by the values it is given (as in `charts.test.tsx`)
vi.mock('../../src/ui/charts/UPlotChart', () => ({
  default: (props: {
    title: string;
    height?: number;
    legend?: boolean;
    data: { series: { values: (number | null)[] }[] };
  }) => (
    <p
      data-testid="uplot"
      data-values={JSON.stringify(props.data.series[0]!.values)}
      data-height={props.height}
      data-legend={String(props.legend)}
    >
      {props.title}
    </p>
  ),
}));

const PERSON = '0193002d-0000-7000-8000-000000000043';
// the former landing page, on which the chart stands at the top (the one page: `pulls-one-filter.test.tsx`)
const PAGES = [{ path: '/o/:org/pulls', element: <OpenPullsScreen /> }];
const countsOf = (total: number) => ({
  repos: [{ repo: 'example-org/app', open: total }],
  repos_total: 1,
  total,
  uncounted: 0,
  counted_at: null,
});

const slot = (index: number) => new Date(Date.UTC(2026, 11, 19, 10, 0) + index * 1_800_000).toISOString();

/** The hub's answer to `query` with these numbers, one per slot. */
const course = (query: URLSearchParams, values: readonly number[], state = 'ready') => ({
  slot_seconds: 1800,
  days: Number(query.get('days')),
  counts: { wg: null, person: query.get('person'), age: query.get('age') },
  state,
  counted_at: slot(values.length),
  failed_since: null as string | null,
  held_since: null as string | null,
  points: values.map((open, index) => ({ at: slot(index), open })),
});

const LINE = [5, 4, 0, 6];

function serve(t: TaskWorld, history: (query: URLSearchParams) => unknown, counts: () => unknown = () => countsOf(6)) {
  const queries: URLSearchParams[] = [];
  t.client.on(`GET /v1/orgs/${t.org}/pulls/open-counts`, counts);
  t.client.on(`GET /v1/orgs/${t.org}/pulls/open-history`, (_body: unknown, target: string) => {
    const query = new URLSearchParams(target.split('?')[1] ?? '');
    queries.push(query);
    return history(query);
  });
  return queries;
}

/** The values the chart draws. */
async function drawn(): Promise<number[]> {
  const line = await screen.findByTestId('uplot');
  return JSON.parse(line.dataset.values!) as number[];
}

afterEach(cleanup);

describe('the course of the open pull requests over time', () => {
  it('stands at the top of the former page and draws the points of the hub', async () => {
    const t = await taskWorld();
    const queries = serve(t, (query) => course(query, LINE));
    mount(t, PAGES, `/o/${t.org}/pulls`);
    const chart = await screen.findByTestId('monitoring.chart');
    const section = screen.getByTestId('open-pulls.history');
    // directly below the heading, then the summary, the filter and the table (ADR-796 section 10)
    const table = await screen.findByTestId('open-pulls.table');
    const order = [
      screen.getByTestId('open-pulls.title'),
      section,
      screen.getByTestId('open-pulls.overview.figures'),
      screen.getByTestId('open-pulls.person'),
      table,
    ];
    order.slice(1).forEach((element, index) => {
      expect(order[index]!.compareDocumentPosition(element) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    });
    expect(section).toContainElement(chart);
    expect(section).toHaveAttribute('data-days', '30');
    expect(within(chart).getByRole('heading')).toHaveTextContent(/^Open pull requests over time$/);
    expect(await drawn()).toEqual(LINE);
    // low, and without a legend beside its title
    const line = screen.getByTestId('uplot');
    expect(Number(line.dataset.height)).toBeGreaterThanOrEqual(80);
    expect(Number(line.dataset.height)).toBeLessThan(200);
    expect(line).toHaveAttribute('data-legend', 'false');
    // the default window for everyone
    expect(queries[0]!.toString()).toBe('form=3&days=30');
    // nothing is said that is no longer true: no gaps, no snapshots, no change of the repositories, and no person
    expect(section).not.toHaveTextContent(/from here|snapshot|gap/i);
    expect(screen.queryByTestId('open-pulls.history.person-note')).toBeNull();
    // the accessible alternative names every point, the newest first
    fireEvent.click(within(chart).getByTestId('monitoring.chart.table-toggle'));
    const cells = within(chart)
      .getAllByRole('row')
      .slice(1)
      .map((row) => row.lastElementChild?.textContent);
    expect(cells).toEqual(['6', '0', '4', '5']);
  });

  it('reads the window and the person of the address and says for whom the past counts', async () => {
    const t = await taskWorld();
    const queries = serve(t, (query) => course(query, LINE));
    // a workgroup of the address changes nothing: a person counts in every one the reader reads
    mount(t, PAGES, `/o/${t.org}/pulls?person=${PERSON}&history=7d&wg=${t.wg}`);
    await drawn();
    expect(queries.at(-1)!.toString()).toBe(`form=3&days=7&person=${PERSON}`);
    expect(screen.getByTestId('open-pulls.history')).toHaveAttribute('data-person', PERSON);
    expect(screen.getByTestId('open-pulls.history.person-note')).toHaveTextContent(
      'Each pull request counts for the person responsible for it today, also in the past.',
    );
    fireEvent.click(screen.getByTestId('open-pulls.history.range.24h'));
    await waitFor(() => expect(queries.at(-1)!.toString()).toBe(`form=3&days=1&person=${PERSON}`));
    expect(screen.getByTestId('open-pulls.history.range.24h')).toHaveAttribute('aria-checked', 'true');
  });

  it.each([
    ['building', /^The hub is still working out the past for this selection/],
    ['none', /^The hub counts no repository yet/],
  ])('says "%s" and draws no line, until the live frame brings one', async (state, text) => {
    const t = await taskWorld();
    let ready = false;
    serve(t, (query) => (ready ? course(query, LINE) : course(query, [], state)));
    mount(t, PAGES, `/o/${t.org}/pulls?person=${PERSON}`);
    const said = await screen.findByTestId(`open-pulls.history.${state}`);
    expect(said).toHaveTextContent(text);
    expect(said).toHaveAttribute('role', 'status');
    expect(screen.queryByTestId('monitoring.chart')).toBeNull();
    expect(screen.queryByTestId('open-pulls.history.person-note')).toBeNull();
    ready = true;
    act(() => void window.dispatchEvent(new Event('focus')));
    expect(await drawn()).toEqual(LINE);
    expect(screen.queryByTestId(`open-pulls.history.${state}`)).toBeNull();
  });

  it.each([
    ['failed', /^Since .*\d.* the hub has had no usable answer from GitHub for it\./],
    ['held', /^Since .*\d.* the hub has been waiting with it, because only a few of its requests to GitHub are left\./],
  ])('says why and since when a past the line waits for is %s', async (cause, text) => {
    const t = await taskWorld();
    let since: string | null = null;
    serve(t, (query) => ({ ...course(query, [], 'building'), [`${cause}_since`]: since }));
    mount(t, PAGES, `/o/${t.org}/pulls`);
    const said = await screen.findByTestId('open-pulls.history.building');
    expect(screen.queryByTestId(`open-pulls.history.building-${cause}`)).toBeNull();
    since = slot(0);
    act(() => void window.dispatchEvent(new Event('focus')));
    const sentence = await screen.findByTestId(`open-pulls.history.building-${cause}`);
    expect(said).toContainElement(sentence);
    expect(sentence).toHaveTextContent(text);
    expect(said.querySelectorAll('span')).toHaveLength(1);
  });

  it('takes the default window for an unknown one and writes no window for the default', async () => {
    const t = await taskWorld();
    const queries = serve(t, (query) => course(query, LINE));
    const { router } = mount(t, PAGES, `/o/${t.org}/pulls?history=90d`);
    await screen.findByTestId('monitoring.chart');
    expect(screen.getByTestId('open-pulls.history')).toHaveAttribute('data-days', '30');
    expect(queries.at(-1)!.get('days')).toBe('30');
    fireEvent.click(screen.getByTestId('open-pulls.history.range.7d'));
    await waitFor(() => expect(router.state.location.search).toContain('history=7d'));
    fireEvent.click(screen.getByTestId('open-pulls.history.range.30d'));
    await waitFor(() => expect(router.state.location.search).not.toContain('history='));
  });

  it('shows no line of the window before while another one is read', async () => {
    const t = await taskWorld();
    const pending: (() => void)[] = [];
    serve(t, (query) =>
      query.get('days') === '30'
        ? course(query, LINE)
        : new Promise((resolve) => pending.push(() => resolve(course(query, [1, 6])))),
    );
    mount(t, PAGES, `/o/${t.org}/pulls`);
    expect(await drawn()).toEqual(LINE);
    fireEvent.click(screen.getByTestId('open-pulls.history.range.7d'));
    await waitFor(() => expect(pending).toHaveLength(1));
    expect(screen.queryByTestId('monitoring.chart')).toBeNull();
    // the period is the chart's alone: the figures of the same filter stay
    expect(screen.getByTestId('open-pulls.overview.figure.total')).toHaveTextContent('6');
    act(() => pending[0]!());
    expect(await drawn()).toEqual([1, 6]);
  });

  it.each(['total', 'line'] as const)(
    'shows the new total and the new line at once when the answer of the %s comes first',
    async (first) => {
      const t = await taskWorld();
      const held: Record<'total' | 'line', (() => void)[]> = { total: [], line: [] };
      let hold = false;
      const later = (part: 'total' | 'line', answer: unknown) =>
        hold ? new Promise((resolve) => held[part].push(() => resolve(answer))) : answer;
      serve(
        t,
        (query) => later('line', course(query, hold ? [5, 4, 0, 7] : LINE)),
        () => later('total', countsOf(hold ? 7 : 6)),
      );
      mount(t, PAGES, `/o/${t.org}/pulls`);
      expect(await drawn()).toEqual(LINE);
      const total = () => screen.getByTestId('open-pulls.overview.figure.total').textContent;
      const before = total();
      hold = true;
      act(() => void window.dispatchEvent(new Event('focus')));
      await waitFor(() => expect([held.total.length, held.line.length]).toEqual([1, 1]));
      await act(async () => held[first][0]!());
      // half of the answer changes nothing
      expect(total()).toBe(before);
      expect(await drawn()).toEqual(LINE);
      await act(async () => held[first === 'total' ? 'line' : 'total'][0]!());
      await waitFor(() => expect(total()).toBe(before!.replace('6', '7')));
      expect(await drawn()).toEqual([5, 4, 0, 7]);
    },
  );

  it('reads both again when a pull request opened between them, and draws no line that ends elsewhere', async () => {
    const t = await taskWorld();
    let open = 7;
    const queries = serve(
      t,
      (query) => course(query, LINE),
      () => countsOf(open === 6 ? 6 : open--),
    );
    mount(t, PAGES, `/o/${t.org}/pulls`);
    expect(await drawn()).toEqual(LINE);
    expect(screen.getByTestId('open-pulls.overview.figure.total')).toHaveTextContent('6');
    expect(queries).toHaveLength(2);
  });

  it('says why there is no line when the total and the line differ with every try, and reads again on request', async () => {
    const t = await taskWorld();
    let total = 9;
    const tries = serve(
      t,
      (query) => course(query, LINE),
      () => countsOf(total),
    );
    mount(t, PAGES, `/o/${t.org}/pulls`);
    await waitFor(() => expect(screen.getByTestId('open-pulls.overview.figure.total')).toHaveTextContent('9'));
    const said = screen.getByTestId('open-pulls.history.unsettled');
    expect(said).toHaveAttribute('role', 'alert');
    expect(said).toHaveTextContent(/^In three reads in a row, the line did not end at the total of the page, so it is/);
    // it is no longer being read, and nothing is drawn that ends elsewhere
    expect(screen.queryByTestId('open-pulls.history.loading')).toBeNull();
    expect(screen.queryByTestId('monitoring.chart')).toBeNull();
    expect(tries).toHaveLength(3);
    total = 6;
    fireEvent.click(within(said).getByTestId('open-pulls.history.reload'));
    expect(await drawn()).toEqual(LINE);
    expect(screen.queryByTestId('open-pulls.history.unsettled')).toBeNull();
    expect(screen.getByTestId('open-pulls.overview.figure.total')).toHaveTextContent('6');
  });

  it.each([
    ['failed', /^Since .*\d.* the hub has had no usable answer from GitHub to check this line with\./],
    ['held', /^Since .*\d.* the hub has been waiting to check this line with GitHub/],
  ])('says beside the line since when its newest check is %s', async (cause, text) => {
    const t = await taskWorld();
    let since: string | null = slot(0);
    serve(t, (query) => ({ ...course(query, LINE), [`${cause}_since`]: since }));
    mount(t, PAGES, `/o/${t.org}/pulls`);
    expect(await drawn()).toEqual(LINE);
    const said = screen.getByTestId('open-pulls.history.unchecked');
    expect(said).toHaveAttribute('role', 'status');
    expect(screen.getByTestId(`open-pulls.history.ready-${cause}`)).toHaveTextContent(text);
    expect(said.querySelectorAll('span')).toHaveLength(1);
    since = null;
    act(() => void window.dispatchEvent(new Event('focus')));
    await waitFor(() => expect(screen.queryByTestId('open-pulls.history.unchecked')).toBeNull());
    expect(await drawn()).toEqual(LINE);
  });

  it('shows a failed read with Reload and no figure', async () => {
    const t = await taskWorld();
    let fail = true;
    serve(t, (query) => {
      if (fail) throw new HubError('unavailable', 503);
      return course(query, LINE);
    });
    mount(t, PAGES, `/o/${t.org}/pulls`);
    const failed = await screen.findByTestId('open-pulls.history.failed');
    expect(failed).toHaveAttribute('role', 'alert');
    expect(screen.queryByTestId('monitoring.chart')).toBeNull();
    fail = false;
    fireEvent.click(screen.getByTestId('open-pulls.history.reload'));
    await screen.findByTestId('monitoring.chart');
  });

  it('draws across the card on a phone as well', async () => {
    window.matchMedia = ((query: string) => ({
      matches: false,
      media: query,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
    })) as unknown as typeof window.matchMedia;
    try {
      const t = await taskWorld();
      serve(t, (query) => course(query, LINE));
      mount(t, PAGES, `/o/${t.org}/pulls`);
      // the compact drawing names the newest value, which is the total, beside the value range
      const drawing = await screen.findByTestId('monitoring.chart.sparkline');
      expect(drawing).toHaveAttribute('data-compact', 'true');
      expect(within(drawing).getByTestId('monitoring.chart.scale.values')).toHaveTextContent(/^0–6\s*6$/);
    } finally {
      delete (window as { matchMedia?: unknown }).matchMedia;
    }
  });
});

describe('the core read of the course', () => {
  const asked = (person: string | null, age: string | null) =>
    new URLSearchParams({ days: '30', ...(person !== null && { person }), ...(age !== null && { age }) });

  it('refuses an answer for another filter or outside the contract', async () => {
    const good = course(asked(PERSON, '3d'), LINE);
    const read = async (body: unknown) => {
      const t = await taskWorld();
      t.client.on(`GET /v1/orgs/${t.org}/pulls/open-history`, () => body);
      return loadOpenHistory(t.context, t.org, 30, PERSON, '3d');
    };
    const found = await read(good);
    expect(historyChartData(found).series[0]!.values).toEqual(LINE);
    expect(historyChartData(found).x[0]).toBe(Date.parse(slot(0)) / 1000);
    expect((await read({ ...good, state: 'building', points: [] })).points).toEqual([]);
    for (const wrong of [
      null,
      { ...good, days: 7 },
      { ...good, counts: undefined },
      { ...good, counts: { ...good.counts, person: null } },
      { ...good, counts: { ...good.counts, age: null } },
      { ...good, state: 'complete' },
      { ...good, failed_since: undefined },
      { ...good, failed_since: 'x' },
      { ...good, held_since: undefined },
      { ...good, held_since: 'x' },
      { ...good, points: 'x' },
      { ...good, points: [] },
      { ...good, state: 'building' },
      { ...good, points: [{ at: slot(0), open: -1 }] },
      { ...good, points: [{ at: slot(0), open: null }] },
      { ...good, points: [{ at: 5, open: 1 }] },
      { ...good, points: [{ at: 'x', open: 1 }] },
      { ...good, points: ['x'] },
    ]) {
      await expect(read(wrong), JSON.stringify(wrong)).rejects.toMatchObject({ code: 'response_invalid' });
    }
  });

  it('names the window, the person and the age in the address', () => {
    const path = '/v1/orgs/o/pulls/open-history?form=3&days=';
    expect(historyTarget('o', 30, null, null)).toBe(`${path}30`);
    expect(historyTarget('o', 7, PERSON, null)).toBe(`${path}7&person=${PERSON}`);
    expect(historyTarget('o', 1, 'none', '24h')).toBe(`${path}1&person=none&age=24h`);
    // the value axis names whole, non-negative counts only
    const axis = wholeCounts((value) => `#${value}`);
    expect([axis(0), axis(3), axis(2.5), axis(-1)]).toEqual(['#0', '#3', '', '']);
    // a value between two gaps of another chart is a dot
    expect(isolatedIndices([1, null, 2, 3, null, 4])).toEqual([0, 5]);
    expect(isolatedIndices([null, 7, null])).toEqual([1]);
    expect(isolatedIndices([1, 2])).toEqual([]);
  });
});
