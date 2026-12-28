// U-WEB-ui-costs, the order of the answers (ADR-1010, 06-web.md section 9.3): the overview and the list of one person's
// tasks show only the newest current state, whatever order the hub's answers arrive in. Every pair of overlapping requests - the
// first read, an automatic re-read (`useFreshReload`), "Reload", a change of the period and "Load more" - is played in
// both orders of arrival, each answer a success or a failure, and checked against the rules the page keeps (`expected`
// below). On the list of one person's tasks every such pair is followed by "Load more" in every order where they overlap, so a
// further page that answers after a failed further page or a failed first-page read is played too. Then the cases a
// review reproduced, step by step on the pages.
import { act, cleanup, fireEvent, renderHook, screen, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { type CostOverview, partTarget, type PersonTask, readPersonTasks } from '../../../src/core/costs/costs';
import type { CostPage } from '../../../src/core/costs/pages';
import type { CostQuery } from '../../../src/core/costs/period';
import { HubError } from '../../../src/core/net/signedFetch';
import { createStore } from '../../../src/core/store';
import { type ListRead, useCostList, useCostOverview } from '../../../src/ui/screens/costs/useCosts';
import { REFRESH_MS } from '../../../src/ui/shell/header/billing';
import { AppEnvProvider } from '../../../src/ui/shell/context';
import { answered, BOB, ORG, overview, personAnswer, personTask } from '../../core/costs/fixtures';
import { open, paramsOf, reconnect, showPage } from './world';
import { appStandIn } from '../app-stand-in';
import { readOn } from '../reach';

vi.mock('../../../src/ui/charts/UPlotChart', () => ({ default: () => <p data-testid="uplot" /> }));
vi.mock('../../../src/ui/pulls/hooks', () => ({ useTaskTitle: () => ({ status: 'missing' }) }));

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  showPage('visible');
});

const task = (index: number) => `0190f000-0000-7000-8000-0000000003${String(index).padStart(2, '0')}`;
const queryOf = (period: CostQuery['period']): CostQuery => ({ period, from: null, to: null, bucket: null, tz: 'UTC' });
/** The periods a change of the period chooses in turn (the page opens with Today). */
const PERIODS = ['7d', '30d'] as const;

/** Lets the hub's answers and the page's effects run. */
const settle = () => act(async () => void (await new Promise((resolve) => setTimeout(resolve, 0))));

/** A request to the fake hub, answered when the test says so. */
interface Call {
  readonly target: string;
  readonly resolve: (value: unknown) => void;
  readonly reject: (failure: unknown) => void;
}

type Kind = 'first' | 'auto' | 'reload' | 'period' | 'more';
type Page = 'overview' | 'person';

/** What the page shows: the request a figure comes from (its call number), the tasks' and the failure's. */
interface Shown {
  readonly answer: number | null;
  readonly tasks: readonly number[];
  readonly error: string | null;
  readonly loadingMore: boolean;
  readonly hasMore: boolean;
}

/** The hub's answer to call `k`: its number as the figure (overview) or the task (person), its cursor `c<k>`. */
function answerOf(page: Page, call: Call, k: number): unknown {
  if (page === 'overview') return overview({ real: k * 1_000_000 });
  const further = paramsOf(call.target).before !== undefined;
  return answered(call.target, personAnswer(BOB, [personTask(task(k), k, true)], further ? null : `c${k}`));
}

const failureOf = (k: number) => new HubError(`failed-${k}`, 503);

/** The rules the page keeps, over the call numbers (every read is one call, numbered in the order it was asked). */
class Expected {
  calls = 1;
  /** The call that started the current generation (the first read, "Reload", a change of the period). */
  generation = 1;
  applied = 0;
  asked = 0;
  busy: number | null = null;
  paged = false;
  shown: Omit<Shown, 'loadingMore' | 'hasMore'> & { readonly next: string | null } = {
    answer: null,
    tasks: [],
    error: null,
    next: null,
  };
  readonly requests = new Map<number, { readonly first: boolean; readonly generation: number }>([
    [1, { first: true, generation: 1 }],
  ]);

  constructor(readonly page: Page) {}

  /** Asks `kind`; the call it makes, null when the page asks nothing. */
  start(kind: Exclude<Kind, 'first'>): number | null {
    if (kind === 'more') {
      // "Load more" is offered while the hub names a further page and none is on its way
      if (this.page === 'overview' || this.shown.next === null || this.busy !== null) return null;
      this.calls += 1;
      this.asked = this.busy = this.calls;
      this.requests.set(this.calls, { first: false, generation: this.generation });
      return this.calls;
    }
    // the page is not read again by itself while it holds, or waits for, pages the viewer asked for
    if (kind === 'auto' && (this.busy !== null || this.paged)) return null;
    this.calls += 1;
    if (kind !== 'auto') {
      // a new generation: the figures of the same request stay on the overview's "Reload" only
      const keep = this.page === 'overview' && kind === 'reload';
      this.generation = this.calls;
      this.applied = this.asked = 0;
      this.busy = null;
      this.paged = false;
      this.shown = keep ? { ...this.shown, error: null } : { answer: null, tasks: [], error: null, next: null };
    }
    this.requests.set(this.calls, { first: true, generation: this.generation });
    return this.calls;
  }

  /** The answer (`ok`) or failure of call `k` arrives. */
  arrive(k: number, ok: boolean): void {
    const request = this.requests.get(k)!;
    if (request.first) {
      // only the newest first-page read of the current generation, newer than the viewer's last "Load more"
      if (request.generation !== this.generation || k <= this.applied || k <= this.asked) return;
      this.applied = k;
      this.shown = ok
        ? { answer: k, tasks: this.page === 'person' ? [k] : [], error: null, next: `c${k}` }
        : { ...this.shown, error: `failed-${k}` };
      return;
    }
    // a further page only while it is the one on its way
    if (this.busy !== k) return;
    this.busy = null;
    if (ok) {
      // a success clears the failure it supersedes, a further page's or an earlier first page's: the list is current
      this.paged = true;
      this.shown = { ...this.shown, tasks: [...this.shown.tasks, k], error: null, next: null };
    } else this.shown = { ...this.shown, error: `failed-${k}` };
  }

  view(): Shown {
    const { answer, tasks, error, next } = this.shown;
    return this.page === 'overview'
      ? { answer, tasks: [], error, loadingMore: false, hasMore: false }
      : { answer, tasks, error, loadingMore: this.busy !== null, hasMore: next !== null };
  }
}

/** A read of either page as the list of one person's tasks reads (the overview has no rows and no further page). */
type Read = Omit<ListRead<PersonTask>, 'answer'> & { readonly answer: CostPage<PersonTask> | CostOverview | null };
const taskOf = (row: PersonTask): string => row.taskId;
const useOverviewRead = (query: CostQuery): Read => ({
  ...useCostOverview(ORG, query, 3),
  rows: [],
  hasMore: false,
  loadingMore: false,
  loadMore: () => undefined,
});
const usePersonRead = (query: CostQuery): Read =>
  useCostList(
    query,
    (asked, before) => partTarget(ORG, BOB, asked, 'tasks', 'computed_desc', before),
    readPersonTasks,
    taskOf,
  );

/** Opens the hook of `page` over a fake hub that answers only when told; Today is chosen. */
function mount(page: Page) {
  vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
  const store = createStore();
  const calls: Call[] = [];
  const request = vi.fn(
    (_method: string, target: string) => new Promise((resolve, reject) => calls.push({ target, resolve, reject })),
  );
  const app = { store, tasks: { store, client: { request }, now: () => Date.now() } };
  const wrapper = ({ children }: { readonly children: ReactNode }) => (
    <AppEnvProvider value={{ app: appStandIn(app), credentials: {} as never, origin: 'https://hub.example' }}>
      {children}
    </AppEnvProvider>
  );
  const useRead = page === 'overview' ? useOverviewRead : usePersonRead;
  const view = renderHook(({ query }: { readonly query: CostQuery }) => useRead(query), {
    wrapper,
    initialProps: { query: queryOf('today') },
  });
  let periods = 0;
  const shown = (): Shown => {
    const read = view.result.current;
    const answer = read.answer;
    return {
      answer: answer === null ? null : 'rows' in answer ? answer.rows[0]!.number : answer.totals.realMicroUsd / 1e6,
      tasks: read.rows.map((item) => item.number),
      error: read.error,
      loadingMore: read.loadingMore,
      hasMore: read.hasMore,
    };
  };
  /** Asks `kind` as the viewer or the page would. */
  const ask = (kind: Exclude<Kind, 'first'>) => {
    if (kind === 'auto') act(() => void vi.advanceTimersByTime(REFRESH_MS));
    if (kind === 'reload') act(() => view.result.current.reload());
    if (kind === 'period') view.rerender({ query: queryOf(PERIODS[periods++ % PERIODS.length]!) });
    // "Load more" is offered only while the hub names a further page and none is on its way (`WindowedList`)
    if (kind === 'more' && view.result.current.hasMore && !view.result.current.loadingMore)
      act(() => view.result.current.loadMore());
  };
  /** Answers call `k` (1-based) as the hub would: its answer, or its failure. */
  const answer = async (k: number, ok: boolean) => {
    const call = calls[k - 1]!;
    await act(async () => (ok ? call.resolve(answerOf(page, call, k)) : call.reject(failureOf(k))));
    await settle();
  };
  return { calls, shown, ask, answer };
}

const KINDS: readonly Kind[] = ['first', 'auto', 'reload', 'period', 'more'];

/** One step of a sequence: the request at `index` is asked, or its answer (`ok` as the row says) arrives. */
type Step = { readonly ask: number } | { readonly arrive: number };

/** A sequence of requests (`kinds[i]` the request `i`, `oks[i]` whether it answers) and the steps it is played in. */
interface Row {
  readonly kinds: readonly Kind[];
  readonly oks: readonly boolean[];
  readonly steps: readonly Step[];
  readonly label: string;
}

const verb = (ok: boolean) => (ok ? 'answers' : 'fails');

/** Every pair of overlapping requests of `page`: `a` asked before `b`, both answered in either order, each `ok` or not. */
function pairs(page: Page): Row[] {
  const kinds = page === 'overview' ? KINDS.filter((kind) => kind !== 'more') : KINDS;
  return kinds.flatMap((a) =>
    kinds
      .filter((b) => b !== 'first')
      .flatMap((b) =>
        ([0, 1] as const).flatMap((x) =>
          [true, false].flatMap((okA) =>
            [true, false].map((okB) => ({
              kinds: [a, b],
              oks: [okA, okB],
              steps: [{ ask: 0 }, { ask: 1 }, { arrive: x }, { arrive: 1 - x }],
              label: `${a} ${verb(okA)}, then ${b} ${verb(okB)}, arriving ${x === 0 ? 'in order' : 'in reverse'}`,
            })),
          ),
        ),
      ),
  );
}

/** One person's tasks: a pair `a`, `b` as above, then "Load more" (`c`), asked after the pair's first answer arrived -
 *  the other one still on its way, arriving before or after `c` - or after both: a further page that answers after a
 *  failure of a former further page or of a first-page read, in every order of arrival where they overlap. */
function triples(): Row[] {
  const schedules = (x: number): readonly (readonly Step[])[] => [
    [{ ask: 0 }, { ask: 1 }, { arrive: x }, { ask: 2 }, { arrive: 1 - x }, { arrive: 2 }],
    [{ ask: 0 }, { ask: 1 }, { arrive: x }, { ask: 2 }, { arrive: 2 }, { arrive: 1 - x }],
    [{ ask: 0 }, { ask: 1 }, { arrive: x }, { arrive: 1 - x }, { ask: 2 }, { arrive: 2 }],
  ];
  const said = (steps: readonly Step[], kinds: readonly Kind[], oks: readonly boolean[]) =>
    steps
      .map((step) => ('ask' in step ? `ask ${kinds[step.ask]}` : `${kinds[step.arrive]} ${verb(oks[step.arrive]!)}`))
      .join(', ');
  return KINDS.flatMap((a) =>
    KINDS.filter((b) => b !== 'first').flatMap((b) =>
      [0, 1].flatMap((x) =>
        schedules(x).flatMap((steps) =>
          [true, false].flatMap((okA) =>
            [true, false].flatMap((okB) =>
              [true, false].map((okC) => {
                const kinds: Kind[] = [a, b, 'more'];
                const oks = [okA, okB, okC];
                return { kinds, oks, steps, label: said(steps, kinds, oks) };
              }),
            ),
          ),
        ),
      ),
    ),
  );
}

/** Plays `row` on `page` and checks the page against the rules after each step. */
async function play(page: Page, { kinds, oks, steps }: Row) {
  const hub = mount(page);
  const expected = new Expected(page);
  await settle();
  expect(hub.calls).toHaveLength(1);
  // the requests follow the first read, which the page shows already (but when the first request is that read itself)
  if (kinds[0] !== 'first') {
    await hub.answer(1, true);
    expected.arrive(1, true);
  }
  const asked: (number | null)[] = [];
  for (const step of steps) {
    if ('ask' in step) {
      const kind = kinds[step.ask]!;
      if (kind === 'first') {
        asked[step.ask] = 1;
        continue;
      }
      hub.ask(kind);
      await settle();
      asked[step.ask] = expected.start(kind);
      // the page asks exactly what the rules let it ask
      expect(hub.calls).toHaveLength(expected.calls);
      continue;
    }
    const k = asked[step.arrive]!;
    if (k === null) continue;
    const ok = oks[step.arrive]!;
    await hub.answer(k, ok);
    expected.arrive(k, ok);
    // after each arrival, not only at the end
    expect(hub.shown()).toEqual(expected.view());
  }
}

describe.each(['overview', 'person'] as const)('the %s page with two overlapping requests', (page) => {
  it.each(pairs(page))('$label', (row) => play(page, row));
});

describe("the person page with a further page after two requests ('Load more' third)", () => {
  it.each(triples())('$label', (row) => play('person', row));
});

describe('the cases of the review', () => {
  it("1: a further page asked before 'Reload' is not appended to the reloaded first page, and the page reads again", async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const more: { resolve: (value: unknown) => void; reject: (failure: unknown) => void }[] = [];
    let firsts = 0;
    const { targets } = open(`/o/${ORG}/costs/people/${BOB}/tasks`, (target) => {
      if (paramsOf(target).before === 'c2') return new Promise((resolve, reject) => more.push({ resolve, reject }));
      firsts += 1;
      // every first page names the same cursor
      return personAnswer(BOB, [personTask(task(firsts), firsts, true)], 'c2');
    });
    await waitFor(() => expect(screen.getByTestId('costs.task.link')).toHaveTextContent('Task #1'));
    // a further page fails ("Reload" appears), the next one is asked and is still on its way when "Reload" is chosen
    readOn('costs.person.tasks.page.rows');
    await act(async () => more[0]!.reject(new HubError('unavailable', 503)));
    await screen.findByTestId('costs.failed');
    readOn('costs.person.tasks.page.rows');
    fireEvent.click(screen.getByTestId('costs.reload'));
    await waitFor(() => expect(screen.getByTestId('costs.task.link')).toHaveTextContent('Task #2'));
    // the page asked before "Reload" arrives: not appended to the reloaded first page
    await act(async () => more[1]!.resolve(personAnswer(BOB, [personTask(task(9), 9, true)], null)));
    expect(screen.getAllByTestId('costs.task.row')).toHaveLength(1);
    expect(screen.getByTestId('costs.person.tasks.page.rows.older')).toBeEmptyDOMElement();
    // and the page goes on reading by itself
    const before = targets().length;
    act(() => void vi.advanceTimersByTime(REFRESH_MS));
    await waitFor(() => expect(screen.getByTestId('costs.task.link')).toHaveTextContent('Task #3'));
    expect(targets()).toHaveLength(before + 1);
  });

  it("2: an automatic re-read on its way when 'Load more' is clicked does not drop the page the viewer loaded", async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    const firsts: ((value: unknown) => void)[] = [];
    let releaseMore: (value: unknown) => void = () => undefined;
    open(`/o/${ORG}/costs/people/${BOB}/tasks`, (target) => {
      if (paramsOf(target).before === 'c1') return new Promise((resolve) => (releaseMore = resolve));
      return new Promise((resolve) => firsts.push(resolve));
    });
    await waitFor(() => expect(firsts).toHaveLength(1));
    await act(async () => firsts[0]!(personAnswer(BOB, [personTask(task(1), 1, true)], 'c1')));
    await waitFor(() => expect(screen.getByTestId('costs.task.link')).toHaveTextContent('Task #1'));
    // the automatic re-read is on its way when "Load more" is clicked
    act(() => void vi.advanceTimersByTime(REFRESH_MS));
    await waitFor(() => expect(firsts).toHaveLength(2));
    readOn('costs.person.tasks.page.rows');
    await act(async () => releaseMore(personAnswer(BOB, [personTask(task(2), 2, true)], null)));
    await waitFor(() => expect(screen.getAllByTestId('costs.task.row')).toHaveLength(2));
    // the re-read lands later: the list the viewer loaded stays
    await act(async () => firsts[1]!(personAnswer(BOB, [personTask(task(5), 5, true)], 'c5')));
    expect(screen.getAllByTestId('costs.task.link').map((link) => link.textContent)).toEqual(['Task #1', 'Task #2']);
    expect(screen.queryByTestId('costs.person.tasks.page.rows.older')).toBeNull();
  });

  describe('4: a further page that arrives clears the failure line above the list', () => {
    it("after a failed 'Load more' and a successful retry the failure line does not stay above the loaded list", async () => {
      const more: { resolve: (value: unknown) => void; reject: (failure: unknown) => void }[] = [];
      open(`/o/${ORG}/costs/people/${BOB}/tasks`, (target) => {
        if (paramsOf(target).before === 'c1') return new Promise((resolve, reject) => more.push({ resolve, reject }));
        return personAnswer(BOB, [personTask(task(1), 1, true)], 'c1');
      });
      await waitFor(() => expect(screen.getByTestId('costs.task.link')).toHaveTextContent('Task #1'));
      readOn('costs.person.tasks.page.rows');
      await act(async () => more[0]!.reject(new HubError('unavailable', 503)));
      await screen.findByTestId('costs.failed');
      // the retry answers
      readOn('costs.person.tasks.page.rows');
      await act(async () => more[1]!.resolve(personAnswer(BOB, [personTask(task(2), 2, true)], null)));
      await waitFor(() => expect(screen.getAllByTestId('costs.task.row')).toHaveLength(2));
      expect(screen.queryByTestId('costs.failed')).toBeNull();
    });

    it("an earlier failed automatic re-read does not stay shown after a successful 'Load more'", async () => {
      vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
      let firsts = 0;
      let releaseMore: (value: unknown) => void = () => undefined;
      open(`/o/${ORG}/costs/people/${BOB}/tasks`, (target) => {
        if (paramsOf(target).before === 'c1') return new Promise((resolve) => (releaseMore = resolve));
        firsts += 1;
        // the first read answers, the automatic re-read fails
        return firsts === 1
          ? personAnswer(BOB, [personTask(task(1), 1, true)], 'c1')
          : Promise.reject(new HubError('unavailable', 503));
      });
      await waitFor(() => expect(screen.getByTestId('costs.task.link')).toHaveTextContent('Task #1'));
      act(() => void vi.advanceTimersByTime(REFRESH_MS));
      await screen.findByTestId('costs.failed');
      readOn('costs.person.tasks.page.rows');
      await act(async () => releaseMore(personAnswer(BOB, [personTask(task(2), 2, true)], null)));
      await waitFor(() => expect(screen.getAllByTestId('costs.task.row')).toHaveLength(2));
      expect(screen.queryByTestId('costs.failed')).toBeNull();
    });
  });

  describe('3: overlapping automatic re-reads of the same request answer out of order', () => {
    /** Two re-reads of the overview (visible again, then a reconnect) on their way after the first answer. */
    async function overviewReads() {
      const pending: { resolve: (value: unknown) => void; reject: (failure: unknown) => void }[] = [];
      const { store } = open(
        `/o/${ORG}/costs`,
        () => new Promise((resolve, reject) => pending.push({ resolve, reject })),
      );
      await waitFor(() => expect(pending).toHaveLength(1));
      await act(async () => pending[0]!.resolve(overview({ real: 1_000_000 })));
      await waitFor(() => expect(screen.getByTestId('costs.real.value')).toHaveTextContent('$1.00'));
      act(() => showPage('visible'));
      act(() => reconnect(store));
      await waitFor(() => expect(pending).toHaveLength(3));
      return pending;
    }

    it('an older failure after a newer success shows no failure line over the current figures (overview)', async () => {
      const pending = await overviewReads();
      await act(async () => pending[2]!.resolve(overview({ real: 3_000_000 })));
      await waitFor(() => expect(screen.getByTestId('costs.real.value')).toHaveTextContent('$3.00'));
      await act(async () => pending[1]!.reject(new HubError('unavailable', 503)));
      expect(screen.queryByTestId('costs.failed')).toBeNull();
      expect(screen.getByTestId('costs.real.value')).toHaveTextContent('$3.00');
    });

    it('an older answer does not replace newer figures (overview)', async () => {
      const pending = await overviewReads();
      await act(async () => pending[2]!.resolve(overview({ real: 3_000_000 })));
      await waitFor(() => expect(screen.getByTestId('costs.real.value')).toHaveTextContent('$3.00'));
      await act(async () => pending[1]!.resolve(overview({ real: 2_000_000 })));
      expect(screen.getByTestId('costs.real.value')).toHaveTextContent('$3.00');
    });

    /** Two re-reads of a person's first page (the interval, then visible again) on their way after the first one. */
    async function personReads() {
      vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
      const pending: { resolve: (value: unknown) => void; reject: (failure: unknown) => void }[] = [];
      open(
        `/o/${ORG}/costs/people/${BOB}/tasks`,
        () => new Promise((resolve, reject) => pending.push({ resolve, reject })),
      );
      await waitFor(() => expect(pending).toHaveLength(1));
      await act(async () => pending[0]!.resolve(personAnswer(BOB, [personTask(task(1), 1, true)])));
      await waitFor(() => expect(screen.getByTestId('costs.task.link')).toHaveTextContent('Task #1'));
      act(() => void vi.advanceTimersByTime(REFRESH_MS));
      act(() => showPage('visible'));
      await waitFor(() => expect(pending).toHaveLength(3));
      return pending;
    }

    it('an older failure after a newer success shows no failure line over the current tasks (person)', async () => {
      const pending = await personReads();
      await act(async () => pending[2]!.resolve(personAnswer(BOB, [personTask(task(3), 3, true)])));
      await waitFor(() => expect(screen.getByTestId('costs.task.link')).toHaveTextContent('Task #3'));
      await act(async () => pending[1]!.reject(new HubError('unavailable', 503)));
      expect(screen.queryByTestId('costs.failed')).toBeNull();
      expect(screen.getByTestId('costs.task.link')).toHaveTextContent('Task #3');
    });

    it('an older first page does not replace a newer one (person)', async () => {
      const pending = await personReads();
      await act(async () => pending[2]!.resolve(personAnswer(BOB, [personTask(task(3), 3, true)])));
      await waitFor(() => expect(screen.getByTestId('costs.task.link')).toHaveTextContent('Task #3'));
      await act(async () => pending[1]!.resolve(personAnswer(BOB, [personTask(task(2), 2, true)])));
      expect(screen.getByTestId('costs.task.link')).toHaveTextContent('Task #3');
    });
  });
});
