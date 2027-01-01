// U-WEB-ui-pulls-one-filter (ADR-1516 section 16): the two filters at the top of the page "Pull Requests" hold for the
// whole page. The fake hub answers every query with numbers that name their query: each figure of an answer is a base of
// its own for the person and the age plus an offset for its place. So a figure of another person or another age is seen
// wherever it stands, whoever adds the part that shows it:
//
// - every read of the page names exactly the set person and age (`READS` names the ones that hold no figure of pull
//   requests, and a read this test does not know fails it);
// - every number the page shows belongs to the base of the set filter (`numbers` reads the text of the whole page);
// - the bars add up to the one total;
// - the course over time draws the points of exactly the set filter, in each of its periods, and ends at the total;
// - while the page waits for the answer of a new filter it shows no figure of the one before.
//
// All of it for every person - everyone, the reader, a colleague and the two groups without a person - with every age.
import { act, cleanup, fireEvent, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AGE_CHOICES } from '../../src/core/pulls/age';
import { NEXT, STATES } from '../../src/core/repos/openAll';
import { UNKNOWN_REASONS } from '../../src/core/store/slices/pulls';
import { routes as entryRoutes } from '../../src/ui/screens/open-pulls/routes';
import { routes as workgroupRoutes } from '../../src/ui/screens/pulls/routes';
import { taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';

// uPlot draws in the browser alone: here the chart shows the values it is given, which `numbers` reads like any other
vi.mock('../../src/ui/charts/UPlotChart', () => ({
  default: (props: { data: { series: { values: (number | null)[] }[] } }) => (
    <p data-testid="uplot">{props.data.series[0]!.values.join(' ')}</p>
  ),
}));

const ROUTES = [...entryRoutes, ...workgroupRoutes] as never as { path: string; element: never }[];
const PERIODS = { '24h': 1, '7d': 7, '30d': 30 };
const COLLEAGUE = '0190f000-0000-7000-8000-0000000000e1';
const PERSONS = ['all', 'mine', COLLEAGUE, 'none', 'hidden'];
const AGES = ['all', ...AGE_CHOICES];
/** What one base is apart from the next: larger than every offset. */
const STEP = 10_000;

afterEach(() => cleanup());

/** The reads of the page that hold no figure of pull requests, by the end of their path. */
const READS = ['/pull-overview', '/events', '/profile', '/directory'];

/** The base of a filter as a read names it (null: for everyone, of every age). */
function baseOf(t: TaskWorld, person: string | null, age: string | null): number {
  const who = [null, t.me.id, COLLEAGUE, 'none', 'hidden'].indexOf(person);
  const old = [null, ...AGE_CHOICES].indexOf(age as never);
  if (who < 0 || old < 0) throw new Error(`a filter nobody set: ${person} ${age}`);
  return (1 + who * 4 + old) * STEP;
}

/** The fake hub: the figures of the page for exactly the person and the age of the query; `hold` keeps answers back. */
function serve(t: TaskWorld, hold: { readonly wait: Promise<void> | null } = { wait: null }) {
  act(() =>
    t.store.update('config', (config) => ({
      ...config,
      config: {
        ...config.config,
        features: { pulls_one_page: true, pulls_stale_by_person: true, pulls_age_filter: true },
      } as never,
    })),
  );
  const on = (path: string, answer: (base: number, person: string | null, query: URLSearchParams) => unknown) =>
    t.client.on(`GET ${path}`, async (_body: unknown, target: string) => {
      const query = new URL(target, 'https://hub.example').searchParams;
      const found = answer(baseOf(t, query.get('person'), query.get('age')), query.get('person'), query);
      if (hold.wait !== null) await hold.wait;
      return found;
    });
  // the course ends at the total; the points before it name their period
  on(`/v1/orgs/${t.org}/pulls/open-history`, (base, person, query) => {
    const days = Number(query.get('days'));
    return {
      slot_seconds: 1800,
      days,
      counts: { wg: null, person, age: query.get('age') },
      state: 'ready',
      counted_at: '2026-12-31T10:12:00.000Z',
      failed_since: null,
      held_since: null,
      points: [
        { at: '2026-12-31T09:30:00.000Z', open: base + 420 + days },
        { at: '2026-12-31T10:00:00.000Z', open: base + 460 + days },
        { at: '2026-12-31T10:12:00.000Z', open: base },
      ],
    };
  });
  on(`/v1/orgs/${t.org}/pulls/open-counts`, (base, person) => {
    const kind = (from: number) => ({
      open: base + from,
      states: Object.fromEntries(STATES.map((state, index) => [state, base + from + 1 + index])),
      next: Object.fromEntries(NEXT.map((next, index) => [next, base + from + 11 + index])),
      no_task: base + from + 21,
    });
    // a bar each, together the total of the answer; one person's is the total itself
    const people =
      person === null
        ? [
            { person: COLLEAGUE, open: base - 3000 },
            { person: t.me.id, open: 1500 },
            { person: 'none', open: 1000 },
            { person: 'hidden', open: 500 },
          ]
        : [{ person, open: base }];
    return {
      repos: [{ repo: 'example-org/app', open: base }],
      repos_total: 77,
      total: base,
      uncounted: 0,
      figures: { all: kind(100), feature: kind(200), release: kind(300) },
      people,
      counted_at: null,
    };
  });
  on(`/v1/workgroups/${t.wg}/pr-links`, (base) => ({
    items: [],
    next_cursor: null,
    total: base + 400,
    counts: {
      // the client refuses an answer with more of a part than open ones
      open: base + 409,
      conflict: base + 402,
      untold: base + 403,
      waiting: base + 404,
      stale: base + 405,
      unknown: base + 406,
      unknown_reasons: Object.fromEntries(UNKNOWN_REASONS.map((reason, index) => [reason, base + 410 + index])),
      obligation: base + 407,
    },
    stale_people: [],
    open_people: [],
    open_people_total: base + 408,
  }));
}

/** Every number of the text of the page of at least three digits, with the element that shows it. */
function numbers(): { readonly at: string; readonly value: number }[] {
  const found: { at: string; value: number }[] = [];
  const page = document.querySelector('[data-testid="open-pulls"]')!;
  const walk = document.createTreeWalker(page, NodeFilter.SHOW_TEXT);
  for (let node = walk.nextNode(); node !== null; node = walk.nextNode()) {
    const at = node.parentElement!.closest('[data-testid]')!.getAttribute('data-testid')!;
    for (const [text] of (node.textContent ?? '').matchAll(/\d[\d,]*\d/g)) {
      const value = Number(text.replaceAll(',', ''));
      // "24h" and "30" are words of the filter
      if (value >= 77) found.push({ at, value });
    }
  }
  return found;
}

/** The figures that wait for their number: "–". */
const dashes = () => screen.getAllByText('–').length;

/** The reads of the page since the call `from` that name another filter than `person` and `age`, or that no list knows. */
function wrongReads(t: TaskWorld, from: number, person: string | null, age: string | null): string[] {
  return t.client.calls.slice(from).flatMap((call) => {
    const { pathname, searchParams } = new URL(call.target, 'https://hub.example');
    if (READS.some((end) => pathname.endsWith(end))) return [];
    if (!/\/pulls\/open-(counts|history)$|\/pr-links$/.test(pathname)) return [`unknown: ${call.target}`];
    const same = searchParams.get('person') === person && searchParams.get('age') === age;
    return same ? [] : [call.target];
  });
}

describe('the filters at the top hold for the whole page', () => {
  it.each(PERSONS.flatMap((person) => AGES.map((age) => [person, age] as const)))(
    'person %s, age %s: no part reads or shows a figure of another filter',
    async (choice, aged) => {
      const t = await taskWorld();
      serve(t);
      mount(t, ROUTES, `/o/${t.org}/pulls?person=${choice}&age=${aged}`);
      const person = choice === 'all' ? null : choice === 'mine' ? t.me.id : choice;
      const age = aged === 'all' ? null : aged;
      const base = baseOf(t, person, age);
      const total = await screen.findByTestId('pulls.one.total');
      await waitFor(() => expect(total).toHaveAttribute('data-count', String(base)));
      // a pull request without a person this reader knows is linked to none of the workgroup's tasks
      const group = choice === 'none' || choice === 'hidden';
      if (!group) {
        const open = await screen.findByTestId('pulls.summary.link.open');
        await waitFor(() => expect(open).toHaveAttribute('data-count', String(base + 409)));
      }
      // the course over time: its points in every period, the last one the total
      const line = (days: number) => `${base + 420 + days} ${base + 460 + days} ${base}`;
      expect(await screen.findByTestId('uplot')).toHaveTextContent(line(30));
      for (const [period, days] of Object.entries(PERIODS)) {
        fireEvent.click(screen.getByTestId(`open-pulls.history.range.${period}`));
        await waitFor(() => expect(screen.getByTestId('uplot')).toHaveTextContent(line(days)));
      }
      const section = screen.getByTestId('open-pulls.history');
      expect([section.dataset.person, section.dataset.age]).toEqual([person ?? '', age ?? '']);
      // below the bars, and with a person it says for whom the past counts
      const above = screen.getByTestId('pulls.one.bars');
      expect(above.compareDocumentPosition(section) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      expect(screen.queryAllByTestId('open-pulls.history.person-note')).toHaveLength(person === null ? 0 : 1);
      expect(wrongReads(t, 0, person, age)).toEqual([]);
      const bars = screen.getAllByTestId('pulls.one.bar').map((bar) => Number(bar.dataset.count));
      expect(bars.reduce((sum, open) => sum + open, 0)).toBe(base);
      // the bars of everyone are parts of the total; every other number of the page is one of the base
      const shown = numbers().filter(({ at }) => at !== 'pulls.one.bar');
      expect(shown.length).toBeGreaterThan(15);
      expect(shown.filter(({ value }) => value < base || value >= base + 500)).toEqual([]);
      // and the total stands once, and again only as the end of the course
      expect(shown.filter(({ value }) => value === base).map(({ at }) => at)).toEqual(['pulls.one.total', 'uplot']);
    },
  );

  it.each([
    ['person', 'person=mine&age=24h'],
    ['age', 'person=all&age=7d'],
  ])('shows no figure of the filter before while the answer for another %s is read', async (_name, search) => {
    const t = await taskWorld();
    const hold: { wait: Promise<void> | null } = { wait: null };
    serve(t, hold);
    const { router } = mount(t, ROUTES, `/o/${t.org}/pulls?person=all&age=24h`);
    await waitFor(() => expect(screen.getByTestId('pulls.one.total')).toHaveAttribute('data-count'));
    await waitFor(() => expect(screen.getByTestId('pulls.summary.link.open')).toHaveAttribute('data-count'));
    await screen.findByTestId('uplot');
    expect(numbers().length).toBeGreaterThan(15);
    let answer = (): void => undefined;
    hold.wait = new Promise((resolve) => (answer = resolve));
    const from = t.client.calls.length;
    await act(() => router.navigate(`/o/${t.org}/pulls?${search}`));
    await waitFor(() => expect(t.client.calls.length).toBeGreaterThan(from));
    expect(numbers()).toEqual([]);
    expect(screen.queryAllByTestId('pulls.one.bar')).toEqual([]);
    expect(screen.queryByTestId('uplot')).toBeNull();
    expect(dashes()).toBeGreaterThan(15);
    await act(async () => answer());
    await waitFor(() => expect(numbers().length).toBeGreaterThan(15));
    const query = new URLSearchParams(search);
    const person = query.get('person') === 'mine' ? t.me.id : null;
    expect(wrongReads(t, from, person, query.get('age'))).toEqual([]);
  });
});
