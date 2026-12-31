// U-WEB-ui-open-pull-history (ADR-1516 section 8): the chart of the open pull requests over time at the top of the
// Pull Requests page, in jsdom against the core task world and a fake hub. The page reads only the Agent API
// (`GET /v1/orgs/{org}/pulls/open-history`), with the window and the responsible person of its address; it shows the
// hub's points as they are - a partial or missing slot as a gap (null), never a zero - and says honestly when there is
// no snapshot yet, only one, or none complete. How many slots there are and are gaps, whether the newest snapshot is out
// of date and what the points count are the hub's answer, shown as answered also where the points, the address or the
// clock of the page say otherwise. The core read refuses an answer outside the contract.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { historyChartData, historyTarget, loadOpenHistory, type OpenHistory } from '../../src/core/repos/openHistory';
import { isolatedIndices } from '../../src/ui/charts/Sparkline';
import { OpenPullHistory, personOf, wholeCounts } from '../../src/ui/screens/open-pulls/OpenPullHistory';
import { OpenPullsScreen } from '../../src/ui/screens/open-pulls/OpenPullsScreen';
import { taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';

// uPlot draws in the browser specs; here it is replaced by the values it is given (as in `charts.test.tsx`)
vi.mock('../../src/ui/charts/UPlotChart', () => ({
  default: (props: { title: string; data: { series: { values: (number | null)[] }[] } }) => (
    <p data-testid="uplot" data-values={JSON.stringify(props.data.series[0]!.values)}>
      {props.title}
    </p>
  ),
}));

const PERSON = '0193002d-0000-7000-8000-000000000043';
// the landing page of the one entry "Pull Requests" (ADR-1516 section 5), where the chart stands since #1828
const PAGES = [{ path: '/o/:org/pulls', element: <OpenPullsScreen /> }];
const COUNTS = { repos: [{ repo: 'example-org/app', open: 7 }], total: 7, uncounted: 0, counted_at: null };

const slot = (index: number) => new Date(Date.UTC(2026, 11, 19, 10, 0) + index * 1_800_000).toISOString();

/** What an answer says it counts: every pull request of the setting's repositories, or what `named` names. */
const counted = (named: { wg?: string; person?: string; age?: string } = {}) => ({
  wg: null,
  person: null,
  age: null,
  ...named,
});

function answer(points: readonly (readonly [number, number | null, string])[], extra: object = {}) {
  const complete = points.filter(([, , state]) => state === 'complete').length;
  return {
    slot_seconds: 1800,
    days: 30,
    person: null,
    counts: counted(),
    slots: points.length,
    complete,
    gaps: points.length - complete,
    absent: points.filter(([, , state]) => state === 'absent').length,
    stale: false,
    first_at: points.length === 0 ? null : slot(points[0]![0]),
    latest_at: points.length === 0 ? null : slot(points.at(-1)![0]),
    points: points.map(([index, open, state]) => ({ at: slot(index), open, state })),
    ...extra,
  };
}

const SERIES = answer([
  [0, 5, 'complete'],
  [1, 4, 'complete'],
  [2, null, 'partial'],
  [3, null, 'missing'],
  [4, 6, 'complete'],
]);

function serve(t: TaskWorld, history: (query: URLSearchParams) => unknown) {
  const queries: URLSearchParams[] = [];
  t.client.on(`GET /v1/orgs/${t.org}/pulls/open-counts`, () => ({ ...COUNTS, repos_total: COUNTS.repos.length }));
  t.client.on(`GET /v1/orgs/${t.org}/pulls/open-history`, (_body: unknown, target: string) => {
    const query = new URLSearchParams(target.split('?')[1] ?? '');
    queries.push(query);
    return history(query);
  });
  return queries;
}

afterEach(cleanup);

describe('the chart of the open pull requests over time', () => {
  it('stands at the top of the page and draws the hub points, a gap as null and never a zero', async () => {
    const t = await taskWorld();
    const queries = serve(t, () => SERIES);
    mount(t, PAGES, `/o/${t.org}/pulls`);
    const chart = await screen.findByTestId('monitoring.chart');
    const section = screen.getByTestId('open-pulls.history');
    // above the table of the page
    const table = await screen.findByTestId('open-pulls.table');
    expect(section.compareDocumentPosition(table) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    // ADR-796 section 10: directly below the heading - no control between them -, then the summary, then the filter
    // "Responsible person" of the table (#1828)
    const heading = screen.getByTestId('open-pulls.title');
    const figures = screen.getByTestId('open-pulls.overview.figures');
    const filter = screen.getByTestId('open-pulls.person');
    expect(heading.compareDocumentPosition(section) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(filter.compareDocumentPosition(section) & Node.DOCUMENT_POSITION_PRECEDING).toBeTruthy();
    expect(section.compareDocumentPosition(figures) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(figures.compareDocumentPosition(filter) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(filter.compareDocumentPosition(table) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(section).toContainElement(chart);
    expect(section).toHaveAttribute('data-days', '30');
    expect(section).toHaveAttribute('data-person', '');
    expect(within(chart).getByRole('heading')).toHaveTextContent('Open pull requests over time');
    // the line as the hub answers it: a partial and a missing slot are gaps (null), never zeros
    const line = await within(chart).findByTestId('uplot');
    expect(JSON.parse(line.dataset.values!)).toEqual([5, 4, null, null, 6]);
    // the default window of 30 days for everyone: no person in the read
    expect(queries[0]!.get('days')).toBe('30');
    expect(queries[0]!.has('person')).toBe(false);
    // freshness and the gaps, in words
    expect(screen.getByTestId('open-pulls.history.freshness')).toHaveTextContent(/^Snapshot every 30 min · newest/);
    expect(screen.getByTestId('open-pulls.history.gaps')).toHaveTextContent('2 of 5 slots');
    // the accessible alternative: the data table names every slot with its time, a gap as a dash
    fireEvent.click(within(chart).getByTestId('monitoring.chart.table-toggle'));
    const cells = within(chart)
      .getAllByRole('row')
      .slice(1)
      .map((row) => row.lastElementChild?.textContent);
    // newest first, as the shared table lists its rows
    expect(cells).toEqual(['6', '–', '–', '4', '5']);
  });

  it('marks each slot from which the points count another number of repositories, and names the newest', async () => {
    const t = await taskWorld();
    const coverage = [
      { slot: slot(0), repos: 9 },
      { slot: slot(1), repos: 11 },
      { slot: slot(4), repos: 150 },
    ];
    serve(t, () => ({ ...SERIES, coverage }));
    mount(t, PAGES, `/o/${t.org}/pulls`);
    const chart = await screen.findByTestId('monitoring.chart');
    const said = screen.getByTestId('open-pulls.history.coverage');
    expect(said).toHaveAttribute('data-repos', '150');
    expect(said).toHaveTextContent(/^The line counts 150 repositories from .+ on: a step there comes from/);
    // no point is changed or invented
    expect(JSON.parse((await within(chart).findByTestId('uplot')).dataset.values!)).toEqual([5, 4, null, null, 6]);
    fireEvent.click(within(chart).getByTestId('monitoring.chart.table-toggle'));
    const marks = within(chart)
      .getAllByRole('row')
      .slice(1)
      .map((row) => / · (.*)$/.exec(row.firstElementChild?.textContent ?? '')?.[1] ?? null);
    // newest first; the start of the window is no change
    expect(marks).toEqual(['150 repositories from here', null, null, '11 repositories from here', null]);
  });

  it('marks nothing while the number of repositories stays the same', async () => {
    const t = await taskWorld();
    serve(t, () => ({ ...SERIES, coverage: [{ slot: slot(0), repos: 9 }] }));
    mount(t, PAGES, `/o/${t.org}/pulls`);
    const chart = await screen.findByTestId('monitoring.chart');
    expect(screen.queryByTestId('open-pulls.history.coverage')).toBeNull();
    fireEvent.click(within(chart).getByTestId('monitoring.chart.table-toggle'));
    expect(chart).not.toHaveTextContent('from here');
  });

  it('reads the window and the responsible person of the address', async () => {
    const t = await taskWorld();
    const queries = serve(t, (query) => ({
      ...SERIES,
      days: Number(query.get('days')),
      person: query.get('person'),
      counts: counted({ wg: t.wg, person: PERSON }),
    }));
    mount(t, PAGES, `/o/${t.org}/pulls?person=${PERSON}&history=7d&wg=${t.wg}`);
    await screen.findByTestId('monitoring.chart');
    expect(queries.at(-1)!.get('days')).toBe('7');
    expect(queries.at(-1)!.get('person')).toBe(PERSON);
    // the workgroup the address names goes along with a person
    expect(queries.at(-1)!.get('wg')).toBe(t.wg);
    expect(screen.getByTestId('open-pulls.history')).toHaveAttribute('data-person', PERSON);
    // the (i) says what the line of a person counts
    fireEvent.click(screen.getByTestId('open-pulls.history.info'));
    expect(await screen.findByTestId('open-pulls.history.person-note')).toBeInTheDocument();
    fireEvent.keyDown(document.activeElement ?? document.body, { key: 'Escape' });
    // another window reads again, the person stays
    fireEvent.click(screen.getByTestId('open-pulls.history.range.24h'));
    await waitFor(() => expect(queries.at(-1)!.get('days')).toBe('1'));
    expect(queries.at(-1)!.get('person')).toBe(PERSON);
    expect(screen.getByTestId('open-pulls.history.range.24h')).toHaveAttribute('aria-checked', 'true');
  });

  it('says honestly that there is no snapshot yet, only one, or no complete one, and draws no line then', async () => {
    for (const [body, said, text] of [
      // no promise of when the first snapshot comes: none comes while the setting names no repository, and a first
      // slot without a complete count is written late in its slot
      [answer([]), 'open-pulls.history.empty', /^No snapshot taken yet\.$/],
      [answer([[0, 3, 'complete']]), 'open-pulls.history.one', /^One snapshot so far: 3 open at/],
      [
        answer([
          [0, null, 'partial'],
          [1, null, 'missing'],
        ]),
        'open-pulls.history.none-complete',
        /every slot is a gap/,
      ],
    ] as const) {
      const t = await taskWorld();
      serve(t, () => body);
      mount(t, PAGES, `/o/${t.org}/pulls`);
      expect(await screen.findByTestId(said)).toHaveTextContent(text);
      expect(screen.queryByTestId('monitoring.chart')).toBeNull();
      cleanup();
    }
  });

  it('draws a count between two gaps as a dot, on a phone as well', async () => {
    window.matchMedia = ((query: string) => ({
      matches: false,
      media: query,
      addEventListener: () => undefined,
      removeEventListener: () => undefined,
    })) as unknown as typeof window.matchMedia;
    try {
      const t = await taskWorld();
      serve(t, () =>
        answer([
          [0, 3, 'complete'],
          [1, null, 'missing'],
          [2, 4, 'complete'],
          [3, null, 'partial'],
          [4, 5, 'complete'],
          [5, 6, 'complete'],
        ]),
      );
      mount(t, PAGES, `/o/${t.org}/pulls`);
      const sparkline = await screen.findByTestId('monitoring.chart.sparkline');
      // slots 0 and 2 stand alone between gaps; 4 and 5 are a line
      expect(sparkline.querySelectorAll('[data-part="isolated"]')).toHaveLength(2);
    } finally {
      delete (window as { matchMedia?: unknown }).matchMedia;
    }
  });

  it('calls a window with one complete count of a longer history no single snapshot, and draws it', async () => {
    const t = await taskWorld();
    // 24 hours of a history that began days earlier: one complete slot among gaps
    serve(t, () => ({
      ...answer([
        [0, null, 'missing'],
        [1, 9, 'complete'],
        [2, null, 'partial'],
      ]),
      days: 1,
      first_at: slot(-200),
    }));
    mount(t, PAGES, `/o/${t.org}/pulls?history=24h`);
    const chart = await screen.findByTestId('monitoring.chart');
    expect(screen.queryByTestId('open-pulls.history.one')).toBeNull();
    expect(JSON.parse((await within(chart).findByTestId('uplot')).dataset.values!)).toEqual([null, 9, null]);
    expect(screen.getByTestId('open-pulls.history.gaps')).toHaveTextContent('2 of 3 slots');
  });

  it('takes the default window for an unknown one and writes no window for the default', async () => {
    const t = await taskWorld();
    const queries = serve(t, (query) => ({ ...SERIES, days: Number(query.get('days')) }));
    const { router } = mount(t, PAGES, `/o/${t.org}/pulls?history=90d`);
    await screen.findByTestId('monitoring.chart');
    expect(screen.getByTestId('open-pulls.history')).toHaveAttribute('data-days', '30');
    expect(queries.at(-1)!.get('days')).toBe('30');
    fireEvent.click(screen.getByTestId('open-pulls.history.range.7d'));
    await waitFor(() => expect(router.state.location.search).toContain('history=7d'));
    fireEvent.click(screen.getByTestId('open-pulls.history.range.30d'));
    await waitFor(() => expect(router.state.location.search).not.toContain('history='));
    expect(screen.getByTestId('open-pulls.history')).toHaveAttribute('data-days', '30');
  });

  it('drops an older answer or failure, and every answer after the page closed', async () => {
    const t = await taskWorld();
    const pending: { resolve: (value: unknown) => void; reject: (error: unknown) => void }[] = [];
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-counts`, () => ({ ...COUNTS, repos_total: COUNTS.repos.length }));
    t.client.on(
      `GET /v1/orgs/${t.org}/pulls/open-history`,
      () => new Promise((resolve, reject) => pending.push({ resolve, reject })),
    );
    mount(t, PAGES, `/o/${t.org}/pulls`);
    await waitFor(() => expect(pending).toHaveLength(1));
    // a second read (another window) starts before the first ends
    fireEvent.click(screen.getByTestId('open-pulls.history.range.7d'));
    await waitFor(() => expect(pending).toHaveLength(2));
    // the newer one answers; the older answer and an older failure that come later change nothing
    act(() => pending[1]!.resolve({ ...SERIES, days: 7 }));
    await screen.findByTestId('monitoring.chart');
    act(() => pending[0]!.resolve(answer([])));
    act(() => pending[0]!.reject(new HubError('unavailable', 503)));
    fireEvent.click(screen.getByTestId('open-pulls.history.range.24h'));
    await waitFor(() => expect(pending).toHaveLength(3));
    fireEvent.click(screen.getByTestId('open-pulls.history.range.7d'));
    await waitFor(() => expect(pending).toHaveLength(4));
    act(() => pending[3]!.resolve({ ...SERIES, days: 7 }));
    act(() => pending[2]!.reject(new HubError('unavailable', 503)));
    await screen.findByTestId('monitoring.chart');
    expect(screen.queryByTestId('open-pulls.history.failed')).toBeNull();
    expect(screen.queryByTestId('open-pulls.history.empty')).toBeNull();
    // the page closes while two reads run: neither answer nor failure is set afterwards
    fireEvent.click(screen.getByTestId('open-pulls.history.range.24h'));
    await waitFor(() => expect(pending).toHaveLength(5));
    fireEvent.click(screen.getByTestId('open-pulls.history.range.30d'));
    await waitFor(() => expect(pending).toHaveLength(6));
    cleanup();
    act(() => pending[5]!.resolve(SERIES));
    act(() => pending[4]!.reject(new HubError('unavailable', 503)));
  });

  it('shows a failed read with Reload and no figure', async () => {
    const t = await taskWorld();
    let fail = true;
    serve(t, () => {
      if (fail) throw new HubError('unavailable', 503);
      return SERIES;
    });
    mount(t, PAGES, `/o/${t.org}/pulls`);
    const failed = await screen.findByTestId('open-pulls.history.failed');
    expect(failed).toHaveAttribute('role', 'alert');
    expect(screen.queryByTestId('monitoring.chart')).toBeNull();
    fail = false;
    fireEvent.click(screen.getByTestId('open-pulls.history.reload'));
    await screen.findByTestId('monitoring.chart');
  });

  it('says that every slot is a gap while the hub keeps no count by age yet', async () => {
    const t = await taskWorld();
    act(() =>
      t.store.update('config', (config) => ({
        ...config,
        config: { ...config.config, features: { pulls_one_page: true, pulls_age_filter: true } } as never,
      })),
    );
    const queries = serve(t, () =>
      answer(
        [
          [0, null, 'absent'],
          [1, null, 'absent'],
        ],
        { age: '3d', age_since: null, counts: counted({ age: '3d' }) },
      ),
    );
    mount(
      t,
      [{ path: '/o/:org/pulls', element: <OpenPullHistory org={t.org} /> }],
      `/o/${t.org}/pulls?age=3d&person=all`,
    );
    expect(await screen.findByTestId('open-pulls.history.age-gap')).toHaveTextContent(
      'The hub keeps no count by age yet: every slot is a gap until its next snapshot.',
    );
    expect(queries.at(-1)!.get('age')).toBe('3d');
    // no line and no zero for slots without a count
    expect(screen.queryByTestId('monitoring.chart')).toBeNull();
  });

  it.each(['none', 'hidden'])('shows and reads nothing for "%s", of whom the hub keeps no course', async (group) => {
    const t = await taskWorld();
    act(() =>
      t.store.update('config', (config) => ({
        ...config,
        config: { ...config.config, features: { pulls_one_page: true } } as never,
      })),
    );
    const queries = serve(t, () => SERIES);
    mount(
      t,
      [{ path: '/o/:org/pulls', element: <OpenPullHistory org={t.org} /> }],
      `/o/${t.org}/pulls?person=${group}`,
    );
    await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
    expect(screen.queryByTestId('open-pulls.history')).toBeNull();
    expect(queries).toEqual([]);
  });

  it("shows the hub's own word on a stale snapshot, also against the clock of the page", async () => {
    const at = (hours: number) => new Date(Date.now() - hours * 3_600_000).toISOString();
    for (const [latest, stale] of [
      // the hub calls a snapshot of this minute out of date, and one of days ago current
      [at(0), true],
      [at(100), false],
    ] as const) {
      const t = await taskWorld();
      serve(t, () => ({ ...SERIES, latest_at: latest, stale }));
      mount(t, PAGES, `/o/${t.org}/pulls`);
      await screen.findByTestId('monitoring.chart');
      if (stale) expect(screen.getByTestId('open-pulls.history.stale')).toHaveAttribute('role', 'status');
      else expect(screen.queryByTestId('open-pulls.history.stale')).toBeNull();
      cleanup();
    }
  });

  it("shows the hub's number of gaps and of slots, also against the points, and none without a gap", async () => {
    const t = await taskWorld();
    let numbers = { slots: 1440, complete: 1391, gaps: 49 };
    serve(t, () => ({ ...SERIES, ...numbers }));
    mount(t, PAGES, `/o/${t.org}/pulls`);
    expect(await screen.findByTestId('open-pulls.history.gaps')).toHaveTextContent('49 of 1,440 slots');
    cleanup();
    // two of the five points have no count, and the hub names no gap: the page counts none itself
    numbers = { slots: 5, complete: 5, gaps: 0 };
    mount(t, PAGES, `/o/${t.org}/pulls`);
    await screen.findByTestId('monitoring.chart');
    expect(screen.queryByTestId('open-pulls.history.gaps')).toBeNull();
  });

  it('names in its title and its legend what the hub says the points count, not what the page asked for', async () => {
    const t = await taskWorld();
    const unknown = '0190f000-0000-7000-8000-0000000000fe';
    let counts: unknown = counted({ wg: t.wg, person: PERSON, age: '7d' });
    serve(t, () => ({ ...SERIES, counts }));
    // the address names neither a person nor an age
    mount(t, PAGES, `/o/${t.org}/pulls`);
    const title = () => within(screen.getByTestId('monitoring.chart')).getByRole('heading').textContent;
    await screen.findByTestId('monitoring.chart');
    expect(title()).toMatch(/^Open pull requests over time · [^·]+ · [^·]+ · Older than 7 days$/);
    cleanup();
    // a workgroup without a name the reader holds, and an age this page has no word for
    counts = counted({ wg: unknown, age: '90d' });
    mount(t, PAGES, `/o/${t.org}/pulls`);
    await screen.findByTestId('monitoring.chart');
    expect(title()).toMatch(/^Open pull requests over time · [^·]+$/);
    expect(title()).not.toContain(unknown);
  });
});

describe('the core read of the history', () => {
  it('keeps a gap as null and refuses an answer outside the contract', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/orgs/${t.org}/pulls/open-history`, () => SERIES);
    const history: OpenHistory = await loadOpenHistory(t.context, t.org, 30, null);
    expect(historyChartData(history).series[0]!.values).toEqual([5, 4, null, null, 6]);
    expect(history.points.map((item) => item.state)).toEqual([
      'complete',
      'complete',
      'partial',
      'missing',
      'complete',
    ]);
    for (const wrong of [
      { ...SERIES, points: [{ at: slot(0), open: -1, state: 'complete' }] },
      { ...SERIES, points: [{ at: slot(0), open: 0, state: 'missing' }] },
      { ...SERIES, points: [{ at: slot(0), open: null, state: 'complete' }] },
      { ...SERIES, points: [{ at: slot(0), open: 1, state: 'interpolated' }] },
      { ...SERIES, points: [[slot(0), 1, 'complete']] },
      { ...SERIES, first_at: 5 },
      { ...SERIES, slot_seconds: 0 },
      { ...SERIES, days: 90 },
      { ...SERIES, coverage: 'x' },
      { ...SERIES, coverage: ['x'] },
      { ...SERIES, coverage: [{ slot: slot(0), repos: -1 }] },
      { ...SERIES, coverage: [{ slot: null, repos: 1 }] },
      { ...SERIES, coverage: [{ slot: 'x', repos: 1 }] },
      // the hub's own numbers, its word on a stale snapshot and what the points count are required
      { ...SERIES, slots: undefined },
      { ...SERIES, complete: 1.5 },
      { ...SERIES, gaps: -1 },
      { ...SERIES, absent: null },
      { ...SERIES, stale: 'no' },
      { ...SERIES, counts: undefined },
      { ...SERIES, counts: { ...counted(), wg: 7 } },
      { ...SERIES, counts: { ...counted(), person: 7 } },
      { ...SERIES, counts: { ...counted(), age: 7 } },
    ]) {
      const other = await taskWorld();
      other.client.on(`GET /v1/orgs/${other.org}/pulls/open-history`, () => wrong);
      await expect(loadOpenHistory(other.context, other.org, 30, null)).rejects.toThrow();
    }
  });

  it('names the window and the person in the address, and takes only an ID as the person', () => {
    expect(historyTarget('o', 7, PERSON)).toBe(`/v1/orgs/o/pulls/open-history?days=7&person=${PERSON}&form=2`);
    expect(historyTarget('o', 30, null)).toBe('/v1/orgs/o/pulls/open-history?days=30');
    // a workgroup goes along with a person only
    expect(historyTarget('o', 7, 'mine', null, 'w')).toBe(
      '/v1/orgs/o/pulls/open-history?days=7&person=mine&form=2&wg=w',
    );
    expect(historyTarget('o', 7, null, null, 'w')).toBe('/v1/orgs/o/pulls/open-history?days=7');
    expect(personOf(PERSON.toUpperCase())).toBe(PERSON);
    expect(personOf('')).toBeNull();
    expect(personOf('alice')).toBeNull();
    // the value axis names whole, non-negative counts only
    const axis = wholeCounts((value) => `#${value}`);
    expect([axis(0), axis(3), axis(2.5), axis(-1)]).toEqual(['#0', '#3', '', '']);
    expect(isolatedIndices([1, null, 2, 3, null, 4])).toEqual([0, 5]);
    expect(isolatedIndices([null, 7, null])).toEqual([1]);
    expect(isolatedIndices([1, 2])).toEqual([]);
    // "Mine" of the page's filter: the hub reads it as the reader
    expect(personOf('mine')).toBe('mine');
    expect(historyTarget('o', 30, 'mine')).toBe('/v1/orgs/o/pulls/open-history?days=30&person=mine&form=2');
  });
});
