// U-WEB-ui-ci (ADR-691): the task tab "CI" in jsdom - every state of a check, the run's state, one run alone by its
// stable address (`?tab=ci&run=<run>`) and back to all runs, an unknown run, no run yet, a failed load and "Try
// again", and the log of an ended check: untrusted output is shown as text only (no markup, no link), one page at a
// time - against the core task world with a sealed log signed by an org device.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { useParams } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { CI_CHECK_KIND, type CiCheck } from '../../src/core/ci/checks';
import { HubError } from '../../src/core/net/signedFetch';
import { type EventEntry, putEvents } from '../../src/core/store/slices/events';
import { putTasks } from '../../src/core/store/slices/tasks';
import { tab } from '../../src/ui/task-tabs/ci';
import { CiTab } from '../../src/ui/task-tabs/ci/CiTab';
import { CiChecksScreen, CiRunsScreen } from '../../src/ui/screens/task/CiScreen';
import { buildLog, logWorld, OBJECT } from '../core/logs/world';
import { taskRow, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';
import { readOn } from './reach';

afterEach(() => vi.useRealTimers());

const TASK = '0190f000-0000-7000-8000-000000000001';
const RUN = '0190f000-0000-7000-8000-00000000e001';
const NEXT = '0190f000-0000-7000-8000-00000000e002';
const CHECK_ID = 'ck-0123456789ab';
const JOB_ID = 'j-0123456789ab';
const SHA = 'a'.repeat(40);

const body = (overrides: Partial<Record<keyof CiCheck, unknown>> = {}): CiCheck =>
  ({
    repo: 'example-org/example-repo',
    number: 7,
    sha: SHA,
    check: 'unit',
    state: 'held',
    reason: null,
    check_id: null,
    job_id: null,
    queued_at: '2026-12-06T12:00:00.000Z',
    started_at: null,
    ended_at: null,
    duration_ms: null,
    exit_code: null,
    summary: null,
    log: null,
    ...overrides,
  }) as CiCheck;
// `tail` is left out of the default body: an event of a runner before it, read as null

let seq = 1;
function entry(t: TaskWorld, value: unknown, ref = RUN): EventEntry {
  const header = { id: `ci-${seq}`, kind: CI_CHECK_KIND, task: TASK, session: '', ref, author: t.devices[0]!.id };
  return {
    org: t.org,
    scopeId: t.wg,
    scopeSeq: seq++,
    receivedAt: null,
    // as the hub stores and sends it: the header in clear, the sealed body and the signature
    event: { header, ct: 'AA', sig: 'AA' },
    status: 'verified',
    code: null,
    header,
    body: value,
  } as unknown as EventEntry;
}

function Tab() {
  const { org, task } = useParams() as { readonly org: string; readonly task: string };
  return <CiTab orgId={org} taskId={task} />;
}

const PATHS = [
  { path: '/o/:org/t/:task', element: <Tab /> },
  { path: '/o/:org/t/:task/ci', element: <CiRunsScreen /> },
  { path: '/o/:org/t/:task/ci/checks', element: <CiChecksScreen /> },
];

const RUNS = `GET /v1/tasks/${TASK}/ci-runs`;

/** The run an event belongs to, by its header in clear. */
const refOf = (found: EventEntry) => (found.event as { readonly header: { readonly ref: string } }).header.ref;

/** A run as the hub lists it: the newest `limit` of its events, newest first, and the cursor of the older ones. */
function hubRun(t: TaskWorld, run: string, entries: readonly EventEntry[], limit = 20) {
  const time = '2026-12-06T12:00:00.000Z';
  const own = entries.filter((found) => refOf(found) === run).sort((a, b) => b.scopeSeq - a.scopeSeq);
  const newest = own.slice(0, limit);
  return {
    run,
    device_id: t.devices[0]!.id,
    first_at: time,
    last_at: time,
    events: newest.map((found) => ({ scope_seq: found.scopeSeq, received_at: time, event: found.event })),
    events_total: own.length,
    events_next_before: own.length > newest.length ? newest.at(-1)!.scopeSeq : null,
  };
}

const inStore = (t: TaskWorld): readonly EventEntry[] => [...(t.store.getState().events[t.wg]?.entries.values() ?? [])];

/** The hub's page of the runs of `entries`, those the store holds: newest first by ID, each with its events. */
function hubRuns(t: TaskWorld, target: string, entries = inStore(t)) {
  const query = new URL(target, 'https://hub.example').searchParams;
  const all = [...new Set(entries.map(refOf))].sort().reverse();
  const oldest = query.get('sort') === 'oldest';
  // oldest first the hub gives a cursor of its own, never a bare ID
  const place = oldest ? atob(query.get('before') ?? '').trim() : (query.get('before') ?? 'g');
  const further = oldest ? all.reverse().filter((run) => run > place) : all.filter((run) => run < place);
  const page = further.slice(0, Number(query.get('limit')));
  const last = page.at(-1)!;
  return {
    runs: page.map((run) => hubRun(t, run, entries, Number(query.get('events')))),
    next_before: further.length > page.length ? (oldest ? btoa(last.padEnd(39)) : last) : null,
    total: all.length,
  };
}

function show(
  t: TaskWorld,
  search = '?tab=ci',
  runs: (target: string) => unknown = () => null,
  events: () => unknown = () => ({ events: [], next_before: null, head: 0 }),
) {
  putTasks(t.store, [taskRow(t)]);
  t.client.on(RUNS, (_body, target) => runs(target) ?? hubRuns(t, target));
  t.client.on(`GET /v1/scopes/${t.wg}/events`, events);
  return mount(t, PATHS, `/o/${t.org}/t/${TASK}${search}`);
}

/** The live channel brings `entries`; a run that begins with them is on the page once the hub listed it. */
async function arrive(t: TaskWorld, entries: readonly EventEntry[]) {
  act(() => putEvents(t.store, t.wg, entries));
  await screen.findAllByTestId('ci.run');
}

const rows = () =>
  screen.getAllByTestId('ci.check').map((row) => [row.dataset.check, row.dataset.state, row.dataset.failed]);

describe('task tab CI', () => {
  it('is the tab "CI" of the task', () => {
    expect([tab.id, tab.labelKey, tab.Component]).toEqual(['ci', 'ci.tab', CiTab]);
  });

  it('shows every state of a check with its reason, exit code, counts, start and duration', async () => {
    const { t } = await logWorld();
    show(t);
    await waitFor(() => expect(screen.getByTestId('ci.empty')).toHaveTextContent('No CI check has run'));
    const states = ['held', 'queued', 'running', 'passed', 'failed', 'timed_out', 'cancelled', 'error', 'superseded'];
    await arrive(
      t,
      states.map((state, index) =>
        entry(
          t,
          body({
            check: `c${index}`,
            state,
            reason: state === 'superseded' ? 'superseded' : state === 'error' ? 'vm_lost' : null,
            started_at: index > 1 ? '2026-12-06T12:00:20.000Z' : null,
            duration_ms: index > 1 ? 125_000 : null,
            exit_code: state === 'failed' ? 1 : null,
            summary: state === 'failed' ? { passed: 12, failed: 3, skipped: null, errors: null } : null,
          }),
        ),
      ),
    );
    expect(rows()).toEqual(states.map((state, index) => [`c${index}`, state, String(index > 3)]));
    // each state with its ring, and the run with the one of its own state
    const ring = (state: HTMLElement) => state.querySelector<SVGElement>('[data-ring]')!.dataset.ring;
    expect(screen.getAllByTestId('ci.check.state').map(ring)).toEqual([
      'idle',
      'idle',
      'work',
      'ok',
      'bad',
      'bad',
      'cancel',
      'bad',
      'cancel',
    ]);
    expect(ring(screen.getByTestId('ci.run.state'))).toBe('bad');
    const [held, , running, , failed, , , error, superseded] = screen.getAllByTestId('ci.check');
    expect(within(held!).getByTestId('ci.check.state')).toHaveTextContent('Waiting for Review 1');
    expect(within(held!).getByTestId('ci.check.started')).toHaveTextContent('–');
    expect(within(held!).getByTestId('ci.check.log')).toHaveTextContent('After the end');
    expect(within(running!).getByTestId('ci.check.duration')).toHaveTextContent('125.0 s');
    expect(within(failed!).getByTestId('ci.check.exit')).toHaveTextContent('Exit code 1');
    expect(within(failed!).getByTestId('ci.check.summary')).toHaveTextContent('Tests: 3 failed, 12 passed');
    expect(within(failed!).getByTestId('ci.check.log')).toHaveTextContent('No log');
    expect(within(error!).getByTestId('ci.check.reason')).toHaveTextContent('Reason: the VM was lost');
    expect(within(superseded!).getByTestId('ci.check.state')).toHaveTextContent('Superseded');
    const run = screen.getByTestId('ci.run');
    expect(run).toHaveAttribute('data-state', 'failed');
    expect(within(run).getByTestId('ci.run.head')).toHaveTextContent(
      `example-org/example-repo #7 at ${SHA.slice(0, 12)}`,
    );
    expect(within(run).getByTestId('ci.run.state')).toHaveTextContent('Not passed');
  });

  it('opens one run by its stable address and goes back to all runs', async () => {
    const { t } = await logWorld();
    const { router } = show(t);
    await arrive(t, [
      entry(t, body({ state: 'passed' })),
      entry(t, body({ sha: 'b'.repeat(40), queued_at: '2026-12-06T13:00:00.000Z', state: 'running' }), NEXT),
    ]);
    expect(screen.getAllByTestId('ci.run').map((run) => [run.dataset.run, run.dataset.state])).toEqual([
      [NEXT, 'running'],
      [RUN, 'passed'],
    ]);
    fireEvent.click(within(screen.getAllByTestId('ci.run')[1]!).getByTestId('ci.run.open'));
    await waitFor(() => expect(router.state.location.search).toBe(`?tab=ci&run=${RUN}`));
    expect(screen.getAllByTestId('ci.run').map((run) => run.dataset.run)).toEqual([RUN]);
    expect(screen.queryByTestId('ci.run.open')).toBeNull();
    await waitFor(() => expect(screen.getByTestId('ci.run.state')).toHaveTextContent('All checks passed'));
    const pulls = t.client.of(`GET /v1/scopes/${t.wg}/events`).map((call) => call.target);
    expect(pulls.some((target) => target.includes(`ref=${RUN}`) && target.includes('kinds=ci.check'))).toBe(true);
    fireEvent.click(screen.getByTestId('ci.all'));
    await waitFor(() => expect(router.state.location.search).toBe('?tab=ci'));
    await waitFor(() => expect(screen.getAllByTestId('ci.run')).toHaveLength(2));
  });

  it('shows ten runs with the number of the hub and leads to the page of all of them, read by its cursor', async () => {
    const { t } = await logWorld();
    const { router } = show(t);
    const run = (n: number) => `0190f000-0000-7000-8000-00000000e1${String(n).padStart(2, '0')}`;
    await arrive(
      t,
      Array.from({ length: 12 }, (_, n) =>
        entry(t, body({ number: n + 1, sha: n.toString(16).padStart(40, '0'), state: 'passed' }), run(n)),
      ),
    );
    const shown = () => screen.getAllByTestId('ci.run').map((node) => node.dataset.run);
    const newest = Array.from({ length: 12 }, (_, n) => run(11 - n));
    expect(shown()).toEqual(newest.slice(0, 10));
    expect(screen.getByTestId('ci.runs.overview.show-all')).toHaveTextContent('Show all 12');
    // the tab reads no more than the ten it shows
    const asked = () => t.client.of(RUNS).map((call) => new URL(call.target, 'https://hub.example').search);
    // and one read for the checks that wait for a device (`ci-waits.test.tsx`)
    expect(new Set(asked())).toEqual(new Set(['?limit=10&events=20', '?limit=1&events=1']));
    fireEvent.click(screen.getByTestId('ci.runs.overview.show-all'));
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${t.org}/t/${TASK}/ci`));
    expect(await screen.findByTestId('ci.runs.all')).toBeInTheDocument();
    await waitFor(() => expect(shown()).toEqual(newest.slice(0, 10)));
    // both orders are the hub's: the oldest first is read anew, page by page, and never again and again
    const oldest = [...newest].reverse();
    fireEvent.change(screen.getByTestId('ci.runs.all.sort'), { target: { value: 'oldest' } });
    await waitFor(() => expect(shown()).toEqual(oldest.slice(0, 10)));
    readOn('ci.runs.all.rows');
    await waitFor(() => expect(shown()).toEqual(oldest));
    const reads = asked().filter((search) => search.includes('sort=oldest')).length;
    expect(reads).toBeLessThanOrEqual(4);
    fireEvent.change(screen.getByTestId('ci.runs.all.sort'), { target: { value: 'newest' } });
    await waitFor(() => expect(shown()).toEqual(newest.slice(0, 10)));
    readOn('ci.runs.all.rows');
    await waitFor(() => expect(shown()).toEqual(newest));
    expect(asked().at(-1)).toBe(`?limit=10&events=20&sort=newest&before=${run(2)}`);
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: 'example-repo#12' } });
    await waitFor(() => expect(shown()).toEqual([run(11)]));
    // a run leads to itself on the tab
    fireEvent.click(screen.getByTestId('ci.run.open'));
    await waitFor(() => expect(router.state.location.search).toBe(`?tab=ci&run=${run(11)}`));
    expect(router.state.location.pathname).toBe(`/o/${t.org}/t/${TASK}`);
  });

  it('says beside the runs shown that they could not be read again, and reads them again on request', async () => {
    const { t } = await logWorld();
    let fail = false;
    show(t, '?tab=ci', () => {
      if (fail) throw new HubError('unavailable', 503);
      return null;
    });
    await arrive(t, [entry(t, body({ state: 'passed' }))]);
    const shown = () => screen.getAllByTestId('ci.run').map((run) => run.dataset.run);
    // a run begins meanwhile: the pages are read again, which fails
    fail = true;
    act(() => putEvents(t.store, t.wg, [entry(t, body({ sha: 'b'.repeat(40), state: 'running' }), NEXT)]));
    expect(await screen.findByTestId('ci.failed')).toBeInTheDocument();
    expect(shown()).toEqual([RUN]);
    fail = false;
    fireEvent.click(screen.getByTestId('load-error.retry'));
    await waitFor(() => expect(shown()).toEqual([NEXT, RUN]));
    expect(screen.queryByTestId('ci.failed')).toBeNull();
  });

  it('says that no check has run also of a hub that names no number of the runs', async () => {
    const { t } = await logWorld();
    show(t, '?tab=ci', () => ({ runs: [], next_before: null }));
    await waitFor(() => expect(screen.getByTestId('ci.empty')).toHaveTextContent('No CI check has run'));
    expect(screen.queryByTestId('ci.runs.overview.show-all')).toBeNull();
  });

  it('shows ten checks of a run and leads to the page of all of them', async () => {
    const { t } = await logWorld();
    const { router } = show(t);
    const names = Array.from({ length: 12 }, (_, n) => `c${String(n).padStart(2, '0')}`);
    await arrive(
      t,
      [...names].reverse().map((check) => entry(t, body({ check, state: 'passed' }))),
    );
    const shown = () => screen.getAllByTestId('ci.check').map((node) => node.dataset.check);
    expect(shown()).toEqual([...names].reverse().slice(0, 10));
    fireEvent.click(screen.getByTestId('ci.checks.overview.show-all'));
    await waitFor(() => expect(router.state.location.pathname).toBe(`/o/${t.org}/t/${TASK}/ci/checks`));
    expect(router.state.location.search).toBe(`?run=${RUN}`);
    expect(await screen.findByTestId('ci.checks.all.title')).toHaveTextContent('example-org/example-repo #7');
    await waitFor(() => expect(shown()).toEqual([...names].reverse()));
    fireEvent.change(screen.getByTestId('ci.checks.all.sort'), { target: { value: 'name' } });
    await waitFor(() => expect(shown()).toEqual(names));
    expect(screen.getByTestId('ci.checks.all.back')).toHaveAttribute('href', `/o/${t.org}/t/${TASK}?tab=ci&run=${RUN}`);
  });

  it('says on both list pages that the first read failed and reads again', async () => {
    const { t } = await logWorld();
    let fail = true;
    const { router } = show(t, '/ci', () => {
      if (fail) throw new HubError('unavailable', 503);
      return null;
    });
    expect(await screen.findByTestId('ci.failed')).toBeInTheDocument();
    fail = false;
    fireEvent.click(screen.getByTestId('load-error.retry'));
    expect(await screen.findByTestId('ci.empty')).toHaveTextContent('No CI check has run');
    await act(() => router.navigate(`/o/${t.org}/t/${TASK}/ci/checks?run=${NEXT}`));
    await waitFor(() =>
      expect(screen.getByTestId('ci.empty')).toHaveTextContent('This run of the CI checks is not known'),
    );
  });

  it('offers no order of the runs on a hub that takes none', async () => {
    const { t } = await logWorld();
    putEvents(t.store, t.wg, [entry(t, body({ state: 'passed' }))]);
    show(t, '/ci', (target) => {
      if (target.includes('sort=')) throw new HubError('request_invalid', 400);
      return null;
    });
    expect(await screen.findByTestId('ci.run')).toBeInTheDocument();
    expect(screen.queryByTestId('ci.runs.all.sort')).toBeNull();
  });

  it('lists every run the hub counts, says of an older one of a head that it was replaced and leads to the newest', async () => {
    const { t } = await logWorld();
    const { router } = show(t);
    await arrive(t, [
      entry(t, body({ state: 'running' })),
      entry(t, body({ queued_at: '2026-12-06T13:00:00.000Z', state: 'passed' }), NEXT),
    ]);
    const [newer, older] = screen.getAllByTestId('ci.run');
    expect([newer!.dataset.run, older!.dataset.run]).toEqual([NEXT, RUN]);
    expect(within(newer!).queryByTestId('ci.run.replaced')).toBeNull();
    expect(within(older!).getByTestId('ci.run.replaced')).toBeVisible();
    await act(() => router.navigate(`/o/${t.org}/t/${TASK}?tab=ci&run=${RUN}`));
    expect(screen.getByTestId('ci.run.replaced')).toHaveTextContent('checked again in a newer run');
    fireEvent.click(screen.getByTestId('ci.run.newest'));
    await waitFor(() => expect(router.state.location.search).toBe(`?tab=ci&run=${NEXT}`));
    expect(screen.queryByTestId('ci.run.replaced')).toBeNull();
  });

  it('says with the oldest run first that a run was replaced by one on a page not read yet', async () => {
    const { t } = await logWorld();
    const run = (n: number) => `0190f000-0000-7000-8000-00000000e1${String(n).padStart(2, '0')}`;
    const head = (n: number) => ({ number: n + 1, sha: n.toString(16).padStart(40, '0') });
    // the oldest run was given up while it ran; the twelfth, on the second page, follows the same head again
    const all = Array.from({ length: 12 }, (_, n) =>
      entry(t, body({ ...head(n % 11), state: n === 0 ? 'running' : 'passed' }), run(n)),
    );
    // the store holds none of them, as after the live channel named only newer events
    t.context.ingest.mockImplementation(async (_org, _scope, items, each) => {
      for (const item of items) each?.(all.find((found) => found.scopeSeq === item.scope_seq)!);
    });
    show(t, '/ci', (target) => hubRuns(t, target, all));
    await screen.findAllByTestId('ci.run');
    fireEvent.change(screen.getByTestId('ci.runs.all.sort'), { target: { value: 'oldest' } });
    const shown = () => screen.getAllByTestId('ci.run').map((node) => node.dataset.run);
    await waitFor(() => expect(shown()).toEqual(Array.from({ length: 10 }, (_, n) => run(n))));
    const row = (n: number) => within(screen.getAllByTestId('ci.run')[n]!);
    await waitFor(() => expect(row(0).getByTestId('ci.run.replaced')).toBeVisible());
    expect(row(0).getByTestId('ci.run.newest').getAttribute('href')).toContain(`run=${run(11)}`);
    expect(row(1).queryByTestId('ci.run.replaced')).toBeNull();
    // the runs behind the page are no news: the page is read once, with one read behind it
    const reads = t.client.of(RUNS).map((call) => new URL(call.target, 'https://hub.example').searchParams);
    expect(reads.filter((found) => found.get('sort') === 'oldest').map((found) => found.get('limit'))).toEqual([
      '10',
      '20',
    ]);
  });

  it('keeps the pages with the oldest run first when only the runs behind them cannot be read, and reads those once', async () => {
    const { t } = await logWorld();
    const run = (n: number) => `0190f000-0000-7000-8000-00000000e1${String(n).padStart(2, '0')}`;
    const head = (n: number) => ({ number: n + 1, sha: n.toString(16).padStart(40, '0') });
    // the first run was given up while it ran; the 31st, two pages behind, follows the same head again
    const all = Array.from({ length: 31 }, (_, n) =>
      entry(t, body({ ...head(n % 30), state: n === 0 ? 'running' : 'passed' }), run(n)),
    );
    t.context.ingest.mockImplementation(async (_org, _scope, items, each) => {
      for (const item of items) each?.(all.find((found) => found.scopeSeq === item.scope_seq)!);
    });
    let fail = true;
    const behind: number[] = [];
    show(t, '/ci?sort=oldest', (target) => {
      const asked = new URL(target, 'https://hub.example').searchParams;
      if (asked.get('events') === '1') {
        behind.push(t.client.of(RUNS).filter((call) => call.target.includes('events=20')).length);
        if (fail) throw new HubError('unavailable', 503);
      }
      return hubRuns(t, target, all);
    });
    const shown = () => screen.getAllByTestId('ci.run').map((node) => node.dataset.run);
    const oldest = (count: number) => Array.from({ length: count }, (_, n) => run(n));
    await waitFor(() => expect(shown()).toEqual(oldest(10)));
    await waitFor(() => expect(behind).toEqual([1]));
    // the page stands without a failure, and the run without a word on what replaced it
    await act(async () => undefined);
    expect(shown()).toEqual(oldest(10));
    expect(screen.queryByTestId('ci.failed')).toBeNull();
    expect(screen.queryByTestId('ci.run.replaced')).toBeNull();
    // with the next page only the runs behind that one are read
    fail = false;
    readOn('ci.runs.all.rows');
    await waitFor(() => expect(screen.getByTestId('ci.runs.all.rows')).toHaveAttribute('data-total', '20'));
    await waitFor(() => expect(screen.getAllByTestId('ci.run.replaced')).toHaveLength(1));
    expect(behind).toEqual([1, 2]);
    // a run that begins has the pages read again, both of them, and again one read behind the last
    const begun = entry(t, body({ ...head(40), state: 'running' }), run(40));
    all.push(begun);
    act(() => putEvents(t.store, t.wg, [begun]));
    await waitFor(() => expect(behind).toEqual([1, 2, 4]));
    await act(async () => undefined);
    expect(behind).toEqual([1, 2, 4]);
    expect(screen.getAllByTestId('ci.run.replaced')).toHaveLength(1);
  });

  it('takes no run behind the pages from before another order once their new read fails', async () => {
    const { t } = await logWorld();
    const run = (n: number) => `0190f000-0000-7000-8000-00000000e1${String(n).padStart(2, '0')}`;
    const head = (n: number) => ({ number: n + 1, sha: n.toString(16).padStart(40, '0') });
    // the last run, behind the first page, follows the head of the first one again
    const all = Array.from({ length: 12 }, (_, n) => entry(t, body({ ...head(n % 11), state: 'passed' }), run(n)));
    t.context.ingest.mockImplementation(async (_org, _scope, items, each) => {
      for (const item of items) each?.(all.find((found) => found.scopeSeq === item.scope_seq)!);
    });
    let fails = false;
    let failed = 0;
    const { router } = show(t, '/ci?sort=oldest', (target) => {
      if (fails && target.includes('events=1&')) {
        failed += 1;
        throw new HubError('unavailable', 503);
      }
      return hubRuns(t, target, all);
    });
    const first = () => screen.getAllByTestId('ci.run')[0]!.dataset.run;
    expect(await screen.findByTestId('ci.run.replaced')).toBeVisible();
    expect(first()).toBe(run(0));
    await act(() => router.navigate(`/o/${t.org}/t/${TASK}/ci`));
    await waitFor(() => expect(first()).toBe(run(11)));
    fails = true;
    await act(() => router.navigate(`/o/${t.org}/t/${TASK}/ci?sort=oldest`));
    await waitFor(() => expect(failed).toBe(1));
    await waitFor(() => expect(first()).toBe(run(0)));
    expect(screen.queryByTestId('ci.run.replaced')).toBeNull();
    expect(screen.queryByTestId('ci.failed')).toBeNull();
  });

  it.each(['fails', 'is overtaken'])(
    'takes no run behind the pages for a new one when the second read behind them %s',
    async (ends) => {
      const { t } = await logWorld();
      const run = (n: number) => `0190f000-0000-7000-8000-00000000e1${String(n).padStart(2, '0')}`;
      const all = Array.from({ length: 75 }, (_, n) =>
        entry(t, body({ number: n + 1, sha: n.toString(16).padStart(40, '0'), state: 'passed' }), run(n)),
      );
      // what the reader opens stands in the store, as in the client
      t.context.ingest.mockImplementation(async (_org, scope, items, each) => {
        for (const item of items) {
          const opened = all.find((found) => found.scopeSeq === item.scope_seq)!;
          each?.(opened);
          putEvents(t.store, scope, [opened]);
        }
      });
      const end: (() => void)[] = [];
      let behind = 0;
      show(t, '/ci?sort=oldest', (target) => {
        if (!target.includes('events=1&')) return hubRuns(t, target, all);
        behind += 1;
        if (behind !== 2) return hubRuns(t, target, all);
        return new Promise((resolve, reject) =>
          end.push(() =>
            ends === 'fails' ? reject(new HubError('unavailable', 503)) : resolve(hubRuns(t, target, all)),
          ),
        );
      });
      const pages = () => t.client.of(RUNS).filter((call) => call.target.includes('events=20')).length;
      await waitFor(() => expect(end).toHaveLength(1));
      // the first twenty runs behind the page are in the store
      expect(inStore(t).some((found) => refOf(found) === run(29))).toBe(true);
      if (ends === 'is overtaken') {
        readOn('ci.runs.all.rows');
        await waitFor(() => expect(screen.getByTestId('ci.runs.all.rows')).toHaveAttribute('data-total', '20'));
        // behind the twentieth run: three reads
        await waitFor(() => expect(behind).toBe(5));
      }
      const [read, asked] = [pages(), behind];
      await act(async () => end[0]!());
      await act(async () => undefined);
      expect([pages(), behind]).toEqual([read, asked]);
      expect(screen.queryByTestId('ci.failed')).toBeNull();
      // a run that begins is still news
      const begun = entry(t, body({ number: 99, sha: 'f'.repeat(40), state: 'running' }), run(90));
      all.push(begun);
      act(() => putEvents(t.store, t.wg, [begun]));
      await waitFor(() => expect(pages()).toBeGreaterThan(read));
    },
  );

  it('opened at the address of an older run, it also reads the newest runs of the task and says it was replaced', async () => {
    const { t } = await logWorld();
    show(t, `?tab=ci&run=${RUN}`);
    const route = `GET /v1/scopes/${t.wg}/events`;
    await waitFor(() => expect(screen.getByTestId('task.ci')).toHaveAttribute('data-status', 'ready'));
    // the run alone with all of its events, and one event of each newer run
    const refs = t.client.of(route).map((call) => new URL(call.target, 'https://hub.example').searchParams.get('ref'));
    expect(refs).toEqual([RUN]);
    const asked = t.client.of(RUNS).map((call) => new URL(call.target, 'https://hub.example').search);
    expect(asked.sort()).toEqual([`?limit=1&events=1&waiting_run=${RUN}`, '?limit=20&events=1']);
    await arrive(t, [
      entry(t, body({ state: 'running' })),
      entry(t, body({ queued_at: '2026-12-06T13:00:00.000Z', state: 'passed' }), NEXT),
    ]);
    expect(screen.getAllByTestId('ci.run').map((run) => run.dataset.run)).toEqual([RUN]);
    expect(screen.getByTestId('ci.run.replaced')).toBeInTheDocument();
  });

  it('never shows a run as passed before every event of it was read: a failed check may be missing here', async () => {
    const { t } = await logWorld();
    putEvents(t.store, t.wg, [entry(t, body({ state: 'passed' }))]);
    const failed = entry(t, body({ check: 'lint', state: 'failed', exit_code: 1 }));
    t.context.ingest.mockImplementation(async (_org, _scope, _items, each) => each?.(failed));
    let answer!: (value: unknown) => void;
    let refuse!: (error: unknown) => void;
    const events = () =>
      new Promise((resolve, reject) => {
        answer = resolve;
        refuse = reject;
      });
    show(t, `?tab=ci&run=${RUN}`, undefined, events);
    const state = () => [
      screen.getByTestId('ci.run').dataset.state,
      screen.getByTestId('ci.run.state').textContent!.trim(),
    ];
    await waitFor(() => expect(answer).toBeDefined());
    expect(state()).toEqual(['reading', 'Being read…']);
    // the read fails: still no state, and it can be tried again
    await act(async () => refuse(new HubError('unavailable', 503)));
    await waitFor(() => expect(state()).toEqual(['unread', 'Could not be read in full']));
    fireEvent.click(screen.getByTestId('load-error.retry'));
    await waitFor(() => expect(state()[0]).toBe('reading'));
    // the failed check comes with the whole read, though the store never kept it
    const item = { scope_seq: failed.scopeSeq, received_at: null, event: failed.event };
    await act(async () => answer({ events: [item], next_before: null, head: 9 }));
    await waitFor(() => expect(state()).toEqual(['failed', 'Not passed']));
    expect(rows().map(([check]) => check)).toEqual(['unit', 'lint']);
  });

  it('names no state of a run with an event it cannot verify, in the list, alone and on the page of its checks', async () => {
    const { t } = await logWorld();
    const { router } = show(t);
    const unverified = { ...entry(t, body({ check: 'lint', state: 'failed' })), status: 'unverifiable', body: null };
    await arrive(t, [entry(t, body({ state: 'passed' })), unverified as EventEntry]);
    const state = () => screen.getByTestId('ci.run').dataset.state;
    expect(state()).toBe('unread');
    // one that just came in and is still being checked says so, and the state stands once it is read
    const later = entry(t, body({ check: 'types', state: 'passed' }), NEXT);
    act(() => putEvents(t.store, t.wg, [entry(t, body({ state: 'passed' }), NEXT)]));
    const next = () => screen.getAllByTestId('ci.run').find((run) => run.dataset.run === NEXT)?.dataset.state;
    await waitFor(() => expect(next()).toBe('passed'));
    act(() => putEvents(t.store, t.wg, [{ ...later, status: 'pending', header: null, body: null } as EventEntry]));
    expect(next()).toBe('reading');
    act(() => putEvents(t.store, t.wg, [later]));
    expect(next()).toBe('passed');
    await act(() => router.navigate(`/o/${t.org}/t/${TASK}?tab=ci&run=${RUN}`));
    await waitFor(() => expect(screen.getByTestId('task.ci')).toHaveAttribute('data-status', 'ready'));
    expect(state()).toBe('unread');
    await act(() => router.navigate(`/o/${t.org}/t/${TASK}/ci/checks?run=${RUN}`));
    await waitFor(() => expect(screen.getByTestId('ci.checks.reading')).toHaveAttribute('data-state', 'unread'));
    expect(screen.getByTestId('ci.checks.reading')).toHaveTextContent('Could not be read in full');
    expect(screen.queryByTestId('ci.failed')).toBeNull();
  });

  it('says on the page of the checks that their read failed, beside those it has', async () => {
    const { t } = await logWorld();
    putEvents(t.store, t.wg, [entry(t, body({ state: 'passed' }))]);
    show(t, `/ci/checks?run=${RUN}`, () => {
      throw new HubError('unavailable', 503);
    });
    expect(await screen.findByTestId('ci.failed')).toBeInTheDocument();
    expect(screen.getByTestId('ci.checks.reading')).toHaveAttribute('data-state', 'unread');
    expect(rows()).toHaveLength(1);
  });

  it('keeps the counted link to every run when none of the newest can be opened here', async () => {
    const { t } = await logWorld();
    const run = (n: number) => `0190f000-0000-7000-8000-00000000e1${String(n).padStart(2, '0')}`;
    // the hub sends the one event of each run, and this reader has no key of them
    const locked = Array.from({ length: 10 }, (_, n) => {
      const found = entry(t, body({ state: 'passed' }), run(11 - n));
      return { ...found, status: 'locked', body: null } as EventEntry;
    });
    t.context.ingest.mockImplementation(async (_org, _scope, items, each) => {
      for (const item of items) each?.(locked.find((found) => found.scopeSeq === item.scope_seq)!);
    });
    show(t, '?tab=ci', () => ({
      runs: locked.map((found) => hubRun(t, refOf(found), locked)),
      next_before: run(2),
      total: 12,
    }));
    await waitFor(() =>
      expect(screen.getByTestId('ci.empty')).toHaveTextContent('These runs of the CI checks cannot be opened here'),
    );
    const all = screen.getByTestId('ci.runs.overview.show-all');
    expect(all).toHaveTextContent('Show all 12');
    expect(all).toHaveAttribute('href', `/o/${t.org}/t/${TASK}/ci`);
  });

  it('keeps the runs on their page beside a failed read of a newer one, which it reads again', async () => {
    const { t } = await logWorld();
    let fail = false;
    show(t, '/ci', () => {
      if (fail) throw new HubError('unavailable', 503);
      return null;
    });
    await screen.findByTestId('ci.empty');
    await arrive(t, [entry(t, body({ state: 'passed' }))]);
    const shown = () => screen.getAllByTestId('ci.run').map((run) => run.dataset.run);
    expect(shown()).toEqual([RUN]);
    expect(screen.queryByTestId('ci.failed')).toBeNull();
    fail = true;
    act(() => putEvents(t.store, t.wg, [entry(t, body({ state: 'running' }), NEXT)]));
    expect(await screen.findByTestId('ci.failed')).toBeInTheDocument();
    expect(shown()).toEqual([RUN]);
    fail = false;
    fireEvent.click(screen.getByTestId('load-error.retry'));
    await waitFor(() => expect(shown()).toEqual([NEXT, RUN]));
    expect(screen.queryByTestId('ci.failed')).toBeNull();
  });

  it('says on the page of the runs that none of them can be opened here', async () => {
    const { t } = await logWorld();
    // the hub sends the one event of the run, and this reader has no key of it
    const locked = { ...entry(t, body({ state: 'passed' })), status: 'locked', body: null } as EventEntry;
    const listed = hubRun(t, RUN, [locked]);
    t.context.ingest.mockImplementation(async (_org, _scope, _items, each) => each?.(locked));
    show(t, '/ci', () => ({ runs: [listed], next_before: null, total: 1 }));
    await waitFor(() =>
      expect(screen.getByTestId('ci.empty')).toHaveTextContent('These runs of the CI checks cannot be opened here'),
    );
    expect(screen.queryByTestId('ci.run')).toBeNull();
    expect(t.context.ingest).toHaveBeenCalledWith(t.org, t.wg, listed.events, expect.anything());
  });

  it('knows no run on the page of the checks without one in the address and leads back to the tab', async () => {
    const { t } = await logWorld();
    show(t, '/ci/checks');
    await waitFor(() =>
      expect(screen.getByTestId('ci.empty')).toHaveTextContent('This run of the CI checks is not known'),
    );
    expect(screen.getByTestId('ci.checks.all.back')).toHaveAttribute('href', `/o/${t.org}/t/${TASK}?tab=ci`);
    expect(t.client.of(RUNS)).toHaveLength(0);
  });

  it('opens and closes the timeline of an ended check on the page of the checks', async () => {
    const { t } = await logWorld();
    t.client.on('GET /v1/monitoring/job', () => {
      throw new HubError('not_found', 404);
    });
    putEvents(t.store, t.wg, [entry(t, body({ check: 'ended', state: 'passed', job_id: JOB_ID, exit_code: 0 }))]);
    show(t, `/ci/checks?run=${RUN}`);
    const open = await screen.findByTestId('job.memory.open');
    expect(screen.queryByTestId('job.memory')).toBeNull();
    fireEvent.click(open);
    await waitFor(() => expect(screen.getByTestId('job.memory')).toHaveAttribute('data-status', 'missing'));
    expect(t.client.of('GET /v1/monitoring/job')[0]!.target).toBe(`/v1/monitoring/job?id=${JOB_ID}`);
    fireEvent.click(screen.getByTestId('job.memory.open'));
    await waitFor(() => expect(screen.queryByTestId('job.memory')).toBeNull());
  });

  it('names a run it does not know and loads nothing else', async () => {
    const { t } = await logWorld();
    show(t, `?tab=ci&run=${NEXT}`);
    act(() => putEvents(t.store, t.wg, [entry(t, body())]));
    await waitFor(() =>
      expect(screen.getByTestId('ci.empty')).toHaveTextContent('This run of the CI checks is not known'),
    );
  });

  it('says when the checks could not be loaded and tries again', async () => {
    const { t } = await logWorld();
    let fail = true;
    show(t, '?tab=ci', () => {
      if (fail) throw new HubError('unavailable', 503);
      return null;
    });
    // the shared error of a failed load (`LoadError`): its reason, its code and "Try again"
    await waitFor(() => expect(screen.getByTestId('ci.failed')).toBeInTheDocument());
    expect(screen.getByTestId('load-error.code')).toHaveTextContent('unavailable');
    fail = false;
    fireEvent.click(screen.getByTestId('load-error.retry'));
    await waitFor(() => expect(screen.getByTestId('ci.empty')).toBeInTheDocument());
    expect(screen.queryByTestId('ci.failed')).toBeNull();
  });

  it('waits for the task row before it loads', async () => {
    const { t } = await logWorld();
    mount(t, [{ path: '/o/:org/t/:task', element: <Tab /> }], `/o/${t.org}/t/${TASK}?tab=ci`);
    expect(screen.getByTestId('task.ci')).toHaveAttribute('data-status', 'loading');
    expect(screen.getByTestId('ci.loading')).toHaveTextContent('Loading the CI checks');
    expect(t.client.calls).toEqual([]);
  });

  it('waits for the task row also at the address of one run, and reads that run once the row is there', async () => {
    const { t } = await logWorld();
    t.client.on(RUNS, (_body, target) => hubRuns(t, target));
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null, head: 0 }));
    mount(t, PATHS, `/o/${t.org}/t/${TASK}?tab=ci&run=${RUN}`);
    expect(screen.getByTestId('task.ci')).toHaveAttribute('data-status', 'loading');
    expect(screen.getByTestId('ci.loading')).toBeInTheDocument();
    expect(t.client.calls).toEqual([]);
    act(() => putTasks(t.store, [taskRow(t)]));
    await waitFor(() =>
      expect(screen.getByTestId('ci.empty')).toHaveTextContent('This run of the CI checks is not known'),
    );
    expect(t.client.of(`GET /v1/scopes/${t.wg}/events`)[0]!.target).toContain(`ref=${RUN}`);
  });

  it('shows the log of an ended check as text only: no markup and no link from the output', async () => {
    const w = await logWorld();
    const output = new TextEncoder().encode(
      '<script>alert(1)</script><b>bold</b> <a href="https://evil.example">x</a>\n3 passed\n',
    );
    const built = await buildLog(w, output, { manifest: { ref: JOB_ID } });
    show(w.t);
    await arrive(w.t, [
      entry(
        w.t,
        body({
          state: 'passed',
          check_id: CHECK_ID,
          job_id: JOB_ID,
          started_at: '2026-12-06T12:00:20.000Z',
          ended_at: '2026-12-06T12:02:25.000Z',
          duration_ms: 125_000,
          exit_code: 0,
          log: built.source.log,
        }),
      ),
    ]);
    expect(built.source.log.object_id).toBe(OBJECT);
    fireEvent.click(screen.getByTestId('log.open'));
    const text = await screen.findByTestId('log.text');
    await waitFor(() => expect(text.textContent).toContain('<script>alert(1)</script>'));
    expect(text.textContent).toContain('<a href="https://evil.example">x</a>');
    const viewer = screen.getByTestId('log.viewer');
    expect(viewer.querySelector('script, b, a')).toBeNull();
  });

  it('says that the hub keeps no full log of a check since the ADR-080 addendum, without a viewer', async () => {
    const w = await logWorld();
    show(w.t);
    act(() =>
      putEvents(w.t.store, w.t.wg, [
        entry(
          w.t,
          body({
            state: 'failed',
            check_id: CHECK_ID,
            job_id: JOB_ID,
            started_at: '2026-12-06T12:00:20.000Z',
            ended_at: '2026-12-06T12:02:25.000Z',
            duration_ms: 125_000,
            exit_code: 1,
            log: { bytes: 2048, kept: 'nowhere' },
          }),
        ),
      ]),
    );
    const note = await screen.findByTestId('log.not-kept');
    expect(note).toHaveAttribute('data-kept', 'nowhere');
    expect(note).toHaveTextContent('Full log not kept by the hub (2 KiB of output)');
    expect(screen.queryByTestId('log.open')).toBeNull();
    expect(screen.queryByTestId('ci.check.tail')).toBeNull(); // an event of a runner before the tail
  });

  it('shows the masked failure tail of a red check as text only, closed until opened, its ID behind a copy control', async () => {
    const w = await logWorld();
    show(w.t);
    const tail = '<script>alert(1)</script>\nFAIL src/example.spec.ts\nTOKEN=[masked]\nTests: 1 failed\n';
    await arrive(w.t, [
      entry(
        w.t,
        body({
          check: 'red',
          state: 'failed',
          check_id: CHECK_ID,
          job_id: JOB_ID,
          exit_code: 1,
          log: { bytes: 29_594, kept: 'nowhere' },
          tail,
        }),
      ),
      entry(w.t, body({ check: 'lost', state: 'error', reason: 'vm_lost', tail: 'killed\n' })),
      entry(w.t, body({ check: 'green', state: 'passed', exit_code: 0, tail: null })),
    ]);
    const row = (name: string) => screen.getAllByTestId('ci.check').find((node) => node.dataset.check === name)!;
    const shown = within(row('red')).getByTestId('ci.check.tail');
    // the calm building block, closed until asked for (ADR-796); nothing of the output is built before
    expect(shown).toHaveAttribute('data-open', 'false');
    expect(within(shown).getByTestId('ci.check.tail.toggle')).toHaveTextContent(
      'Why it failed (last 8 KiB of the output)',
    );
    expect(within(shown).queryByTestId('ci.check.tail.text')).toBeNull();
    fireEvent.click(within(shown).getByTestId('ci.check.tail.toggle'));
    const text = within(shown).getByTestId('ci.check.tail.text');
    expect(text.textContent).toBe(tail);
    expect(text.querySelector('script')).toBeNull();
    expect(shown).toHaveTextContent('Secrets masked.');
    // the check ID only behind the copy control (C9), never as text on the page
    expect(within(shown).getByTestId('ci.check.tail.id')).toHaveTextContent('Log reference of the check');
    expect(within(shown).getByTestId('calm.copy-id')).toBeInTheDocument();
    expect(shown).not.toHaveTextContent(CHECK_ID);
    const lost = within(row('lost')).getByTestId('ci.check.tail');
    fireEvent.click(within(lost).getByTestId('ci.check.tail.toggle'));
    expect(within(lost).getByTestId('ci.check.tail.text').textContent).toBe('killed\n');
    expect(within(lost).queryByTestId('ci.check.tail.id')).toBeNull(); // no check ID: no copy control
    expect(within(row('green')).queryByTestId('ci.check.tail')).toBeNull();
  });

  it('opens the memory and CPU timeline of an ended check in the row below its row, across the table (JOB-TIMELINE)', async () => {
    const { t } = await logWorld();
    t.client.on('GET /v1/monitoring/job', () => {
      throw new HubError('not_found', 404);
    });
    show(t);
    await arrive(t, [
      entry(t, body({ check: 'ended', state: 'passed', job_id: JOB_ID, exit_code: 0 })),
      entry(t, body({ check: 'without', state: 'failed', exit_code: 1 })),
      entry(t, body({ check: 'open', state: 'running', job_id: 'j-00000000000b' })),
    ]);
    const row = (name: string) => screen.getAllByTestId('ci.check').find((node) => node.dataset.check === name)!;
    // the button is a lazy chunk; a check without a job (an older runner) and one still running offer nothing
    const open = await within(row('ended')).findByTestId('job.memory.open');
    expect(within(row('without')).queryByTestId('job.memory.open')).toBeNull();
    expect(within(row('open')).queryByTestId('job.memory.open')).toBeNull();
    expect(t.client.of('GET /v1/monitoring/job')).toHaveLength(0);
    expect(screen.queryByTestId('ci.checks.below')).toBeNull();
    fireEvent.click(open);
    // the timeline opens in a row of its own right below the check's row, one cell over every column, never in the
    // cell "Log" beside the other cells (ADR-3757); the button keeps its place and says it is open
    const below = await screen.findByTestId('ci.checks.below');
    expect(below.previousElementSibling).toBe(row('ended'));
    expect(below).toHaveAttribute('data-key', 'ended');
    expect(below.querySelectorAll('td')).toHaveLength(1);
    expect(below.querySelector('td')).toHaveAttribute('colspan', '5');
    // the cell's content gives it no least width, so the charts follow the window when it narrows
    expect(below.querySelector(':scope > td > [data-testid="ci.checks.below.content"]')).toHaveClass(
      'w-full',
      'min-w-0',
      '[contain:inline-size]',
    );
    expect(within(row('ended')).queryByTestId('job.memory')).toBeNull();
    expect(open).toHaveAttribute('aria-expanded', 'true');
    await waitFor(() => expect(within(below).getByTestId('job.memory')).toHaveAttribute('data-status', 'missing'));
    expect(t.client.of('GET /v1/monitoring/job')[0]!.target).toBe(`/v1/monitoring/job?id=${JOB_ID}`);
    const panel = within(below).getByTestId('job.memory');
    expect(panel).toHaveClass('w-full', 'self-stretch');
    expect(panel).not.toHaveClass('md:min-w-[18rem]');
    expect(open).toHaveAttribute('aria-controls', panel.id);
    // closed again: the row below is gone
    fireEvent.click(open);
    expect(screen.queryByTestId('ci.checks.below')).toBeNull();
  });
});
