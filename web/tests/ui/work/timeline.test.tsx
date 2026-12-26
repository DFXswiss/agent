// U-WEB-work-timeline (ADR-906 sections 5 and 10; WM-22): the timeline of a topic - the hub's figures, the period by
// zoom with "Earlier", "Today" and "Later" (no sideways scroll), the first ten epics with their spans in words and as
// bars, the children of an epic on request, the `blocks` links as arrows and in words, and moving a bar or its due date
// with the shared drag and drop: the pending mark until the hub answered, then the hub's state - the timeline read again
// or the old place with the refusal in words.
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { putTasks, type TaskRow } from '../../../src/core/store/slices/tasks';
import type { DragDrop } from '../../../src/ui/work/DragDrop';
import {
  itemOf,
  measureArrows,
  partsOf,
  placeSpan,
  shownSpan,
  spanWords,
  ticksOf,
} from '../../../src/ui/screens/timeline/TimelineScreen';
import { createI18n } from '../../../src/core/i18n';
import '../../../src/core/i18n/lazy/timeline';
import { OTHER_TOPIC, TOPIC } from '../../core/work/fixtures';
import { held } from '../task-page/kit';
import {
  address,
  C1,
  C2,
  E1,
  E2,
  E3,
  mountTimeline,
  timelineAnswer,
  timelinePath,
  timelineWorld,
  TODAY,
  type TimelineWorld,
  WINDOW,
} from './timeline-kit';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const READ = (w: TimelineWorld) => `GET /v1/orgs/${w.t.org}/topics/${TOPIC}/timeline`;
const asked = (w: TimelineWorld) =>
  w.t.client.of(READ(w)).map((call) => Object.fromEntries(new URLSearchParams(call.target.split('?')[1])));
const row = (id: string) => screen.getAllByTestId('timeline.row').find((item) => item.dataset.task === id)!;
const idle: DragDrop['state'] = { phase: 'idle' } as DragDrop['state'];

async function opened(w: TimelineWorld, rest = '', shellKeyed = true) {
  const view = mountTimeline(w.t, timelinePath(w.t, rest), 'en', shellKeyed);
  await waitFor(() => expect(screen.getByTestId('timeline')).toHaveAttribute('data-read', 'true'));
  return view;
}

describe('the parts of the timeline', () => {
  it('name an item by its task and handle', () => {
    expect(itemOf(E1, 'due')).toBe(`${E1} due`);
    expect(partsOf(`${E1} due`)).toEqual({ task: E1, mode: 'due' });
    expect(partsOf(`${E1} move`)).toEqual({ task: E1, mode: 'move' });
    expect(partsOf('')).toEqual({ task: '', mode: 'move' });
  });

  it("show a span at its drop place while a move waits, never a span from the children's", () => {
    const own = { start: '2027-01-04', due: '2027-01-31', fromChildren: false };
    const derived = { ...own, fromChildren: true };
    const moving = (item: string, to: string) =>
      ({ phase: 'pending', item, from: item.endsWith('due') ? own.due : own.start, to }) as DragDrop['state'];
    expect(shownSpan(null, E1, idle)).toBeNull();
    expect(shownSpan(derived, E1, moving(`${E1} move`, '2027-01-10'))).toBe(derived);
    expect(shownSpan(own, E1, idle)).toBe(own);
    expect(shownSpan(own, E1, moving(`${E1} move`, '2027-01-10'))).toEqual({
      ...own,
      start: '2027-01-10',
      due: '2027-02-06',
    });
    expect(shownSpan(own, E1, moving(`${E1} due`, '2027-02-03'))).toEqual({ ...own, due: '2027-02-03' });
    expect(shownSpan(own, E2, moving(`${E1} due`, '2027-02-03'))).toBe(own);
  });

  it('place a bar in its period, or name the side it lies on', () => {
    const window = { from: '2027-01-01', to: '2027-01-10' };
    const span = (start: string, due: string) => ({ start, due, fromChildren: false });
    expect(placeSpan(span('2026-12-01', '2026-12-31'), window)).toEqual({ kind: 'before' });
    expect(placeSpan(span('2027-01-11', '2027-01-20'), window)).toEqual({ kind: 'after' });
    expect(placeSpan(span('2027-01-03', '2027-01-04'), window)).toEqual({
      kind: 'bar',
      left: 0.2,
      width: 0.2,
      startIn: true,
      dueIn: true,
    });
    expect(placeSpan(span('2026-12-20', '2027-01-20'), window)).toEqual({
      kind: 'bar',
      left: 0,
      width: 1,
      startIn: false,
      dueIn: false,
    });
  });

  it('mark the Mondays of a week or month view and the first days of the months of a quarter view', () => {
    expect(ticksOf({ from: '2026-12-23', to: '2027-01-19' }, 'week').map((tick) => tick.day)).toEqual([
      '2026-12-28',
      '2027-01-04',
      '2027-01-11',
      '2027-01-18',
    ]);
    expect(ticksOf({ from: '2026-12-23', to: '2027-03-23' }, 'quarter').map((tick) => tick.day)).toEqual([
      '2027-01-01',
      '2027-02-01',
      '2027-03-01',
    ]);
    expect(ticksOf({ from: '2026-12-28', to: '2027-01-03' }, 'month')).toEqual([{ day: '2026-12-28', share: 0 }]);
  });

  it('say a span in words, one day once', () => {
    const { t } = createI18n('en');
    expect(spanWords(t, { start: '2027-01-04', due: '2027-01-31', fromChildren: false }, 'en')).toBe(
      'Jan 4, 2027 to Jan 31, 2027',
    );
    expect(spanWords(t, { start: '2027-01-04', due: '2027-01-04', fromChildren: false }, 'en')).toBe('Jan 4, 2027');
  });

  it('measure each arrow once, from the end of the blocking bar to the start of the blocked one', () => {
    const chart = document.createElement('div');
    chart.innerHTML = `
      <span data-bar="a"></span><span data-bar="b"></span>
      <span data-link="l1 a b late"></span><span data-link="l1 a b late"></span>
      <span data-link="l2 a c "></span><span data-link=""></span>`;
    const box = (left: number, top: number, width: number, height: number) =>
      ({ left, top, width, height, right: left + width, bottom: top + height }) as DOMRect;
    chart.getBoundingClientRect = () => box(10, 20, 500, 200);
    const [a, b] = chart.querySelectorAll<HTMLElement>('[data-bar]');
    a!.getBoundingClientRect = () => box(50, 40, 100, 20);
    b!.getBoundingClientRect = () => box(200, 80, 60, 20);
    expect(measureArrows(chart)).toEqual({
      width: 500,
      height: 200,
      arrows: [{ id: 'l1', late: true, path: 'M140,30 H156 V70 H190', tip: { x: 190, y: 70 } }],
    });
  });
});

describe('the timeline of a topic', () => {
  it("reads the hub's window for the reader's day and shows the figures, the period and the epics", async () => {
    const w = await timelineWorld();
    await opened(w);
    expect(asked(w)[0]).toEqual({ limit: '10', tz: expect.any(String) });
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Timeline of Payments');
    expect(screen.getByTestId('timeline.summary.epics')).toHaveTextContent('Open epics3');
    expect(screen.getByTestId('timeline.summary.due')).toHaveTextContent('Due in this period1');
    expect(screen.getByTestId('timeline.summary.late')).toHaveTextContent('Late dependencies0');
    expect(screen.getByTestId('timeline.window')).toHaveTextContent('Dec 23, 2026 to Mar 23, 2027');
    expect(screen.getByTestId('timeline.zoom')).toBeInTheDocument();
    expect(screen.getByTestId('timeline.chart')).toHaveAccessibleName('Timeline');
    expect(screen.getAllByTestId('timeline.axis.today')).toHaveLength(2);
    // the epics in the hub's order, each with its key and title as the link to the task
    const links = screen.getAllByTestId('timeline.row.link');
    expect(links.map((link) => link.textContent)).toEqual(['SEC-21 Checkout', 'SEC-22 Onboarding', 'SEC-23 Reports']);
    expect(links[0]).toHaveAttribute('href', `/o/${w.t.org}/t/${E1}`);
    expect(within(row(E1)).getByTestId('timeline.row.dates')).toHaveTextContent('Jan 4, 2027 to Jan 31, 2027');
    expect(within(row(E2)).getByTestId('timeline.row.dates')).toHaveTextContent(
      'Feb 1, 2027 to Feb 28, 2027, from its children',
    );
    expect(within(row(E3)).getByTestId('timeline.row.dates')).toHaveTextContent('No dates yet');
    expect(within(row(E3)).queryByTestId('timeline.bar')).toBeNull();
    // the hub's progress of an epic's children, nothing for an epic without children
    expect(within(row(E1)).getByTestId('timeline.row.progress')).toHaveTextContent('0 of 2 children completed');
    expect(within(row(E3)).queryByTestId('timeline.row.progress')).toBeNull();
    // the hub's overdue state, a bar from the children dashed and without a handle
    expect(within(row(E2)).getByTestId('timeline.row.overdue')).toHaveTextContent('Overdue');
    expect(within(row(E2)).getByTestId('timeline.bar')).toHaveAttribute('data-from-children', 'true');
    expect(within(row(E2)).queryByTestId('timeline.move')).toBeNull();
    expect(within(row(E1)).getByTestId('timeline.move')).toHaveAccessibleName('Move SEC-21 Checkout (dates)');
    expect(within(row(E1)).getByTestId('timeline.due')).toHaveAccessibleName('Move SEC-21 Checkout (due date)');
    // the dependencies in words, beside the arrow
    expect(within(row(E1)).getByTestId('timeline.row.links')).toHaveTextContent('Blocks SEC-22 Onboarding.');
    expect(within(row(E2)).getByTestId('timeline.row.links')).toHaveTextContent('Blocked by SEC-21 Checkout.');
    expect(within(row(E1)).getByTestId('timeline.row.link')).toHaveAccessibleDescription('Blocks SEC-22 Onboarding.');
    expect(within(row(E3)).getByTestId('timeline.row.link')).not.toHaveAttribute('aria-describedby');
    await waitFor(() => expect(screen.getAllByTestId('timeline.arrow')).toHaveLength(1));
    expect(screen.getByTestId('timeline.arrow')).toHaveAttribute('data-late', 'false');
    expect(screen.queryByTestId('timeline.all')).toBeNull();
  });

  it('names a late dependency, and leads to the full list when the topic has more epics', async () => {
    const w = await timelineWorld();
    w.links = [{ link_id: 'l1', from_task_id: E1, to_task_id: E2, late: true }];
    w.totals[''] = 12;
    await opened(w);
    expect(within(row(E1)).getByTestId('timeline.row.late')).toHaveTextContent('Late dependency');
    expect(within(row(E1)).getByTestId('timeline.row.links')).toHaveTextContent(
      'Blocks SEC-22 Onboarding, and ends after it starts.',
    );
    expect(within(row(E2)).getByTestId('timeline.row.links')).toHaveTextContent(
      'Blocked by SEC-21 Checkout, which ends after this starts.',
    );
    await waitFor(() => expect(screen.getByTestId('timeline.arrow')).toHaveAttribute('data-late', 'true'));
    const all = screen.getByTestId('timeline.all');
    expect(all).toHaveTextContent('Show all 12');
    expect(all).toHaveAttribute('href', timelinePath(w.t, '/all'));
  });

  it('says a topic without epics', async () => {
    const w = await timelineWorld();
    w.pages[''] = [];
    await opened(w);
    expect(screen.getByTestId('timeline.empty')).toHaveTextContent('This topic has no epics yet:');
  });

  it('pages through time by whole periods and zooms, the period in the address', async () => {
    const w = await timelineWorld();
    await opened(w);
    fireEvent.click(screen.getByTestId('timeline.later'));
    await waitFor(() => expect(address()).toBe(`${timelinePath(w.t)}?from=2027-03-24`));
    await waitFor(() => expect(asked(w).at(-1)).toMatchObject({ from: '2027-03-24', to: '2027-06-22' }));
    await waitFor(() =>
      expect(screen.getByTestId('timeline.window')).toHaveTextContent('Mar 24, 2027 to Jun 22, 2027'),
    );
    // "Today" of the hub's window stays known while a later period is shown: no mark outside the period
    expect(screen.queryByTestId('timeline.axis.today')).toBeNull();
    fireEvent.click(screen.getByTestId('timeline.earlier'));
    await waitFor(() => expect(address()).toBe(`${timelinePath(w.t)}?from=${TODAY}`));
    fireEvent.click(within(screen.getByTestId('timeline.zoom')).getByRole('button', { name: 'Weeks' }));
    await waitFor(() => expect(address()).toBe(`${timelinePath(w.t)}?from=${TODAY}&zoom=week`));
    await waitFor(() => expect(asked(w).at(-1)).toMatchObject({ from: TODAY, to: '2027-01-19' }));
    // "Today" from a later period of the week view: the hub's day, never the window of the period shown before
    const search = () => Object.fromEntries(new URLSearchParams(address().split('?')[1] ?? ''));
    fireEvent.click(screen.getByTestId('timeline.later'));
    await waitFor(() => expect(search()).toEqual({ from: '2027-01-20', zoom: 'week' }));
    await waitFor(() => expect(screen.getByTestId('timeline')).toHaveAttribute('data-read', 'true'));
    fireEvent.click(screen.getByTestId('timeline.today'));
    await waitFor(() => expect(search()).toEqual({ from: TODAY, zoom: 'week' }));
    await waitFor(() => expect(asked(w).at(-1)).toMatchObject({ from: TODAY, to: '2027-01-19' }));
    expect(search()).toEqual({ from: TODAY, zoom: 'week' });
    fireEvent.click(within(screen.getByTestId('timeline.zoom')).getByRole('button', { name: 'Months' }));
    await waitFor(() => expect(address()).toBe(`${timelinePath(w.t)}?from=${TODAY}`));
    fireEvent.click(screen.getByTestId('timeline.today'));
    await waitFor(() => expect(address()).toBe(timelinePath(w.t)));
    await waitFor(() => expect(asked(w).at(-1)).toEqual({ limit: '10', tz: expect.any(String) }));
  });

  it("takes a zoom without a period to the hub's window of the reader's day", async () => {
    const w = await timelineWorld();
    await opened(w, '?zoom=quarter');
    await waitFor(() => expect(address()).toBe(`${timelinePath(w.t)}?zoom=quarter&from=${TODAY}`));
    await waitFor(() => expect(asked(w).at(-1)).toMatchObject({ from: TODAY, to: '2027-12-21' }));
    // a quarter view names the months (the period names the years), a month view every second Monday
    await waitFor(() => expect(screen.getAllByTestId('timeline.axis.tick')[0]).toHaveTextContent(/^Jan$/));
    expect(screen.getAllByTestId('timeline.axis.name')).toHaveLength(
      screen.getAllByTestId('timeline.axis.tick').length,
    );
    cleanup();
    await opened(w);
    // the axis stands twice, for the desktop and for the phone: each names its marks 1, 3, 5, …
    const axis = within(screen.getAllByTestId('timeline.axis')[0]!);
    const ticks = axis.getAllByTestId('timeline.axis.tick');
    expect(ticks[1]).toHaveTextContent(/^$/);
    expect(axis.getAllByTestId('timeline.axis.name')).toHaveLength(Math.ceil(ticks.length / 2));
  });

  it('ignores a zoom and a period the address names in another form', async () => {
    const w = await timelineWorld();
    await opened(w, '?zoom=year&from=2027-02-30');
    expect(asked(w)[0]).toEqual({ limit: '10', tz: expect.any(String) });
    expect(screen.getByTestId('timeline')).toHaveAttribute('data-zoom', 'month');
  });

  it('names the side a bar outside the period lies on', async () => {
    const w = await timelineWorld();
    await opened(w, '?from=2027-04-01');
    expect(within(row(E1)).getByTestId('timeline.row.before')).toHaveTextContent('Ends before this period');
    w.t.client.calls.length = 0;
    cleanup();
    await opened(w, '?from=2026-01-01');
    expect(within(row(E1)).getByTestId('timeline.row.after')).toHaveTextContent('Starts after this period');
    expect(within(row(E1)).queryByTestId('timeline.move')).toBeNull();
  });

  it('writes nothing of a read the hub answers after the page went', async () => {
    for (const outcome of ['answer', 'refusal'] as const) {
      const w = await timelineWorld();
      const answer = held<unknown>();
      w.t.client.on(READ(w), () => answer.promise);
      const view = mountTimeline(w.t, timelinePath(w.t));
      await waitFor(() => expect(w.t.client.of(READ(w))).toHaveLength(1));
      view.unmount();
      const error = vi.spyOn(console, 'error');
      await act(async () =>
        outcome === 'answer'
          ? answer.resolve(timelineAnswer(w, '?limit=10'))
          : answer.reject(new HubError('forbidden', 403)),
      );
      expect(error).not.toHaveBeenCalled();
      cleanup();
    }
  });

  it('offers no children of an epic whose reader is not read', async () => {
    const w = await timelineWorld();
    delete w.readers[E1];
    w.t.client.on(`GET /v1/tasks/${E1}`, () => new Promise(() => undefined));
    await opened(w);
    expect(within(row(E1)).queryByTestId('timeline.row.toggle')).toBeNull();
  });

  it('says a failed read with "Reload", and a failed read again above the rows it keeps', async () => {
    const w = await timelineWorld();
    let fail = true;
    w.t.client.on(READ(w), (_body, target) => {
      if (fail) throw new HubError('forbidden', 403);
      return timelineAnswerOf(w, target);
    });
    mountTimeline(w.t, timelinePath(w.t));
    expect(await screen.findByTestId('timeline.read.failed')).toHaveAttribute('data-code', 'forbidden');
    fail = false;
    fireEvent.click(screen.getByTestId('timeline.read.reload'));
    await waitFor(() => expect(screen.getAllByTestId('timeline.row')).toHaveLength(3));
    fail = true;
    fireEvent.click(screen.getByTestId('timeline.later'));
    expect(await screen.findByTestId('timeline.stale.failed')).toBeInTheDocument();
    expect(screen.getAllByTestId('timeline.row')).toHaveLength(3);
  });
});

/** The kit's answer, for a test that replaces the route. */
const timelineAnswerOf = (w: TimelineWorld, target: string) => timelineAnswer(w, target);

describe('the children of an epic', () => {
  it('are closed by default and opened on request: the first ten of the period, the rest on the full list', async () => {
    const w = await timelineWorld();
    w.totals[E1] = 14;
    await opened(w);
    expect(within(row(E2)).queryByTestId('timeline.row.toggle')).toBeNull();
    const toggle = within(row(E1)).getByTestId('timeline.row.toggle');
    expect(toggle).toHaveTextContent('Show the children (2)');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(toggle).toHaveTextContent('Hide the children (2)');
    await waitFor(() => expect(within(row(E1)).getAllByTestId('timeline.row')).toHaveLength(2));
    expect(asked(w).at(-1)).toMatchObject({ parent: E1, from: WINDOW.from, to: WINDOW.to, limit: '10' });
    expect(within(row(C1)).getByTestId('timeline.row.dates')).toHaveTextContent('Jan 15, 2027');
    // a child has no children of its own on the timeline
    expect(within(row(C1)).queryByTestId('timeline.row.toggle')).toBeNull();
    const all = within(row(E1)).getByTestId('timeline.children.all');
    expect(all).toHaveTextContent('Show all 14 children');
    expect(all).toHaveAttribute('href', `${timelinePath(w.t, '/all')}?parent=${E1}`);
    fireEvent.click(toggle);
    expect(within(row(E1)).queryByTestId('timeline.children')).toBeNull();
  });

  it('say a failed read of the children with "Reload"', async () => {
    const w = await timelineWorld();
    await opened(w);
    w.t.client.on(READ(w), (_body, target) => {
      if (target.includes('parent=')) throw new HubError('unavailable', 503);
      return timelineAnswerOf(w, target);
    });
    fireEvent.click(within(row(E1)).getByTestId('timeline.row.toggle'));
    expect(within(row(E1)).getByTestId('timeline.children.read.loading')).toHaveTextContent('Loading the children');
    expect(await screen.findByTestId('timeline.children.read.failed')).toHaveTextContent(
      'The children could not be read',
    );
    fireEvent.click(screen.getByTestId('timeline.children.read.reload'));
    expect(await screen.findByTestId('timeline.children.read.failed')).toBeInTheDocument();
  });
});

describe('reads answered out of order', () => {
  /** The reads of the route whose address `hold` names wait for the test, each with its own answer. */
  function holding(w: TimelineWorld, hold: (target: string) => boolean) {
    const waiting: { target: string; answer: ReturnType<typeof held<unknown>> }[] = [];
    w.t.client.on(READ(w), (_body, target) => {
      if (!hold(target)) return timelineAnswer(w, target);
      const answer = held<unknown>();
      waiting.push({ target, answer });
      return answer.promise;
    });
    return waiting;
  }

  it('shows the answer of the newest period, never that of an older read answered after it', async () => {
    const w = await timelineWorld();
    await opened(w);
    const waiting = holding(w, (target) => target.includes('from='));
    fireEvent.click(screen.getByTestId('timeline.later'));
    await waitFor(() => expect(waiting).toHaveLength(1));
    fireEvent.click(screen.getByTestId('timeline.earlier'));
    await waitFor(() => expect(waiting).toHaveLength(2));
    const [later, earlier] = waiting as [(typeof waiting)[0], (typeof waiting)[0]];
    expect(later.target).toContain('from=2027-03-24');
    // "Earlier" pages back from the period still shown, while the later one is read
    expect(earlier.target).toContain('from=2026-09-23');
    // the newer read is answered first, the older one after it
    await act(async () => earlier.answer.resolve(timelineAnswer(w, earlier.target)));
    await act(async () => later.answer.resolve(timelineAnswer(w, later.target)));
    expect(address()).toBe(`${timelinePath(w.t)}?from=2026-09-23`);
    expect(screen.getByTestId('timeline.window')).toHaveTextContent('Sep 23, 2026 to Dec 22, 2026');
    expect(screen.getByTestId('timeline')).toHaveAttribute('data-read', 'true');
  });

  it('shows the children of the newest period, never those of an older read answered after it', async () => {
    const w = await timelineWorld();
    await opened(w);
    fireEvent.click(within(row(E1)).getByTestId('timeline.row.toggle'));
    await waitFor(() => expect(within(row(E1)).getAllByTestId('timeline.row')).toHaveLength(2));
    const waiting = holding(w, (target) => target.includes('parent='));
    fireEvent.click(screen.getByTestId('timeline.later'));
    await waitFor(() => expect(waiting).toHaveLength(1));
    fireEvent.click(screen.getByTestId('timeline.earlier'));
    await waitFor(() => expect(waiting).toHaveLength(2));
    const [later, earlier] = waiting as [(typeof waiting)[0], (typeof waiting)[0]];
    // the two periods have other children: the newer one both, the older one only the first
    w.pages[E1] = [C1, C2];
    const newer = timelineAnswer(w, earlier.target);
    w.pages[E1] = [C1];
    const older = timelineAnswer(w, later.target);
    await act(async () => earlier.answer.resolve(newer));
    await act(async () => later.answer.resolve(older));
    expect(within(row(E1)).getAllByTestId('timeline.row')).toHaveLength(2);
  });
});

describe('another topic', () => {
  // In the app the topic shell starts anew for another topic (`TopicShell`, its key), so the timeline is mounted anew;
  // the timeline's own key by organization and topic is a second guard that does not rely on the shell, shown here
  // below a shell without that key.
  it.each([
    ['below the topic shell, which starts anew for another topic (the app)', true],
    ['the second guard of the timeline: below a shell that keeps the view mounted', false],
  ])('shows nothing of the topic before, also not from its late answer - %s', async (_name, shellKeyed) => {
    const w = await timelineWorld();
    const view = await opened(w, '', shellKeyed);
    // an epic of the first topic opened, and a read of its later period waiting
    fireEvent.click(within(row(E1)).getByTestId('timeline.row.toggle'));
    await waitFor(() => expect(within(row(E1)).getAllByTestId('timeline.row')).toHaveLength(2));
    const waiting: { target: string; answer: ReturnType<typeof held<unknown>> }[] = [];
    w.t.client.on(READ(w), (_body, target) => {
      const answer = held<unknown>();
      waiting.push({ target, answer });
      return answer.promise;
    });
    fireEvent.click(screen.getByTestId('timeline.later'));
    await waitFor(() => expect(waiting.length).toBeGreaterThan(0));
    // the other topic: one epic, its read waiting too
    const other = held<unknown>();
    w.t.client.on(`GET /v1/orgs/${w.t.org}/topics/${OTHER_TOPIC}/timeline`, () => other.promise);
    await act(async () => {
      await view.router.navigate(`/o/${w.t.org}/topics/${OTHER_TOPIC}/timeline`);
    });
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Timeline of Onboarding');
    // while its read waits, no row of the topic before
    expect(screen.queryAllByTestId('timeline.row')).toHaveLength(0);
    expect(screen.getByTestId('timeline')).toHaveAttribute('data-read', 'false');
    w.pages[''] = [E3];
    await act(async () => other.resolve(timelineAnswer(w, '?limit=10')));
    // the late answers of the topic before come after it
    w.pages[''] = [E1, E2, E3];
    for (const { target, answer } of waiting) await act(async () => answer.resolve(timelineAnswer(w, target)));
    expect(screen.getAllByTestId('timeline.row').map((item) => item.dataset.task)).toEqual([E3]);
    expect(screen.getByTestId('timeline.window')).toHaveTextContent('Dec 23, 2026 to Mar 23, 2027');
    expect(screen.getByTestId('timeline')).toHaveAttribute('data-read', 'true');
  });
});

describe('moving a bar', () => {
  it('moves the whole bar by keyboard: the pending mark, one write of both dates, then the timeline read again', async () => {
    const w = await timelineWorld();
    const answer = held<unknown>();
    w.t.client.on(`PUT /v1/tasks/${E1}/fields`, () => answer.promise);
    await opened(w);
    const handle = within(row(E1)).getByTestId('timeline.move');
    handle.focus();
    fireEvent.keyDown(handle, { key: ' ' });
    expect(handle).toHaveAttribute('aria-pressed', 'true');
    fireEvent.keyDown(handle, { key: 'ArrowRight' });
    fireEvent.keyDown(handle, { key: 'ArrowRight' });
    fireEvent.keyDown(handle, { key: 'ArrowLeft' });
    fireEvent.keyDown(handle, { key: 'ArrowRight' });
    fireEvent.keyDown(handle, { key: 'ArrowRight' });
    fireEvent.keyDown(handle, { key: 'Enter' });
    expect(w.t.client.of(`PUT /v1/tasks/${E1}/fields`)[0]!.body).toEqual({
      start_date: '2027-01-07',
      due_date: '2027-02-03',
    });
    // the drop place with the pending mark until the hub answered
    expect(within(row(E1)).getByTestId('timeline.row.pending')).toBeInTheDocument();
    expect(within(row(E1)).getByTestId('timeline.row.dates')).toHaveTextContent('Jan 7, 2027 to Feb 3, 2027');
    expect(screen.getByTestId('timeline.live')).toHaveTextContent(
      'Moving SEC-21 Checkout (dates) to Jan 7, 2027, waiting for confirmation.',
    );
    const reads = w.t.client.of(READ(w)).length;
    w.spans[E1] = { start: '2027-01-07', due: '2027-02-03', from_children: false };
    await act(async () =>
      answer.resolve({ task: { ...w.rows[E1], start_date: '2027-01-07', due_date: '2027-02-03' } as TaskRow }),
    );
    await waitFor(() => expect(within(row(E1)).queryByTestId('timeline.row.pending')).toBeNull());
    expect(w.t.client.of(READ(w)).length).toBe(reads + 1);
    expect(within(row(E1)).getByTestId('timeline.row.dates')).toHaveTextContent('Jan 7, 2027 to Feb 3, 2027');
    expect(screen.getByTestId('timeline.live')).toHaveTextContent('Moved SEC-21 Checkout (dates) to Jan 7, 2027.');
    expect(within(row(E1)).getByTestId('timeline.move')).toHaveFocus();
  });

  it('moves the due date alone, reads the open children again, and puts a bar back with Escape', async () => {
    const w = await timelineWorld();
    w.t.client.on(`PUT /v1/tasks/${E1}/fields`, (body) => ({ task: { ...w.rows[E1], ...(body as object) } }));
    await opened(w);
    fireEvent.click(within(row(E1)).getByTestId('timeline.row.toggle'));
    await waitFor(() => expect(within(row(E1)).getAllByTestId('timeline.row')).toHaveLength(2));
    const handle = within(row(E1)).getAllByTestId('timeline.due')[0]!;
    handle.focus();
    fireEvent.keyDown(handle, { key: ' ' });
    fireEvent.keyDown(handle, { key: 'ArrowRight' });
    fireEvent.keyDown(handle, { key: 'Escape' });
    expect(w.t.client.of(`PUT /v1/tasks/${E1}/fields`)).toHaveLength(0);
    const reads = w.t.client.of(READ(w)).length;
    fireEvent.keyDown(handle, { key: ' ' });
    fireEvent.keyDown(handle, { key: 'ArrowLeft' });
    fireEvent.keyDown(handle, { key: ' ' });
    expect(w.t.client.of(`PUT /v1/tasks/${E1}/fields`)[0]!.body).toEqual({ due_date: '2027-01-30' });
    // the epics and the open children, each read again
    await waitFor(() => expect(w.t.client.of(READ(w)).length).toBe(reads + 2));
    expect(
      asked(w)
        .slice(-2)
        .map((ask) => ask.parent ?? ''),
    ).toEqual(expect.arrayContaining(['', E1]));
  });

  it('moves a bar that holds only a due date by its due date', async () => {
    const w = await timelineWorld();
    putTasks(w.t.store, [{ ...w.rows[E1], start_date: null } as TaskRow]);
    w.spans[E1] = { start: '2027-01-31', due: '2027-01-31', from_children: false };
    w.t.client.on(`PUT /v1/tasks/${E1}/fields`, (body) => ({ task: { ...w.rows[E1], ...(body as object) } }));
    await opened(w);
    const handle = within(row(E1)).getByTestId('timeline.move');
    handle.focus();
    fireEvent.keyDown(handle, { key: ' ' });
    fireEvent.keyDown(handle, { key: 'ArrowRight' });
    fireEvent.keyDown(handle, { key: ' ' });
    expect(w.t.client.of(`PUT /v1/tasks/${E1}/fields`)[0]!.body).toEqual({ due_date: '2027-02-01' });
  });

  it("says the hub's refusal in words at the old place: an order in the timeline's words, every other one in the shared words", async () => {
    const w = await timelineWorld();
    let refusal: unknown = new HubError('request_invalid', 400, { pointers: ['/due_date'] });
    w.t.client.on(`PUT /v1/tasks/${E1}/fields`, () => {
      throw refusal;
    });
    await opened(w);
    const due = () => within(row(E1)).getByTestId('timeline.due');
    due().focus();
    fireEvent.keyDown(due(), { key: ' ' });
    fireEvent.keyDown(due(), { key: 'ArrowLeft' });
    fireEvent.keyDown(due(), { key: ' ' });
    expect(await screen.findByTestId('timeline.refused')).toHaveTextContent(
      'SEC-21 Checkout (due date) was not moved to Jan 30, 2027: the start would come after the due date.',
    );
    expect(within(row(E1)).getByTestId('timeline.row.dates')).toHaveTextContent('Jan 4, 2027 to Jan 31, 2027');
    expect(due()).toHaveFocus();
    refusal = new HubError('forbidden', 403);
    fireEvent.keyDown(due(), { key: ' ' });
    fireEvent.keyDown(due(), { key: 'ArrowLeft' });
    fireEvent.keyDown(due(), { key: ' ' });
    await waitFor(() => expect(screen.getByTestId('timeline.refused')).toHaveTextContent(/may not/));
  });

  it('writes nothing for a task the store holds without dates of its own, and reads the timeline again', async () => {
    const w = await timelineWorld();
    await opened(w);
    const handle = within(row(E1)).getByTestId('timeline.move');
    handle.focus();
    fireEvent.keyDown(handle, { key: ' ' });
    fireEvent.keyDown(handle, { key: 'ArrowRight' });
    putTasks(w.t.store, [{ ...w.rows[E1], start_date: null, due_date: null } as TaskRow]);
    const reads = w.t.client.of(READ(w)).length;
    fireEvent.keyDown(handle, { key: ' ' });
    await waitFor(() => expect(w.t.client.of(READ(w)).length).toBe(reads + 1));
    expect(w.t.client.of(`PUT /v1/tasks/${E1}/fields`)).toHaveLength(0);
  });

  it('refuses a move of a task the store no longer holds', async () => {
    const w = await timelineWorld();
    await opened(w);
    const handle = within(row(E1)).getByTestId('timeline.due');
    handle.focus();
    fireEvent.keyDown(handle, { key: ' ' });
    fireEvent.keyDown(handle, { key: 'ArrowRight' });
    w.t.store.update('tasks', (state) => {
      const { [E1]: _gone, ...tasks } = state.tasks;
      return { ...state, tasks };
    });
    fireEvent.keyDown(handle, { key: ' ' });
    expect(await screen.findByTestId('timeline.refused')).toBeInTheDocument();
    expect(w.t.client.of(`PUT /v1/tasks/${E1}/fields`)).toHaveLength(0);
  });

  it('offers no handle to a reader who may not write the workgroup of the task', async () => {
    const w = await timelineWorld();
    putTasks(w.t.store, [{ ...w.rows[E1], wg_id: '0190f000-0000-7000-8000-0000000000f9' } as TaskRow]);
    await opened(w);
    expect(within(row(E1)).getByTestId('timeline.bar')).toBeInTheDocument();
    expect(within(row(E1)).queryByTestId('timeline.move')).toBeNull();
    expect(within(row(E1)).queryByTestId('timeline.due')).toBeNull();
  });

  it('measures the arrows again when the size of the chart changes', async () => {
    const observed: (() => void)[] = [];
    vi.stubGlobal(
      'ResizeObserver',
      class {
        constructor(callback: () => void) {
          observed.push(callback);
        }
        observe() {}
        disconnect() {}
      },
    );
    const w = await timelineWorld();
    await opened(w);
    await waitFor(() => expect(screen.getAllByTestId('timeline.arrow')).toHaveLength(1));
    expect(observed.length).toBeGreaterThan(0);
    act(() => observed.at(-1)!());
    expect(screen.getAllByTestId('timeline.arrow')).toHaveLength(1);
  });
});
