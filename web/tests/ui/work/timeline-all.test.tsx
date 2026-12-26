// U-WEB-work-timeline (ADR-906 sections 5 and 10, calm pages C3 and C4; WM-22): the full list of the timeline of a topic
// - every epic in the hub's order in pages of 100 with "Load more", with `?parent=` every child of one epic, each with
// its span in words and the hub's overdue state, the search over key and title, the order by start once every page is
// read, the way back to the timeline, and a failed read with "Try again".
import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { OTHER_TOPIC, TOPIC } from '../../core/work/fixtures';
import { taskRow } from '../../core/tasks/world';
import { C1, C2, E1, E2, E3, mountTimeline, task, timelineAnswer, timelinePath, timelineWorld } from './timeline-kit';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const items = () => screen.queryAllByTestId('timeline.page.item');
const keys = () => screen.queryAllByTestId('timeline.page.link').map((link) => link.textContent);
const READ = (org: string) => `GET /v1/orgs/${org}/topics/${TOPIC}/timeline`;

/** "Load more" at the end of the rows read: the list's window moved there through "older" first. */
async function loadMore(): Promise<HTMLElement> {
  await screen.findByTestId('timeline.page.rows');
  for (let older = screen.queryByTestId('timeline.page.rows.older'); older !== null;) {
    fireEvent.click(older);
    older = screen.queryByTestId('timeline.page.rows.older');
  }
  return screen.findByTestId('timeline.page.rows.load-more');
}

describe('the full list of the timeline', () => {
  it("lists every epic in the hub's order with its span in words, the overdue state and the way back", async () => {
    const w = await timelineWorld();
    mountTimeline(w.t, timelinePath(w.t, '/all'));
    await waitFor(() => expect(items()).toHaveLength(3));
    expect(screen.getByTestId('timeline.page.title')).toHaveTextContent('Epics of Payments');
    expect(screen.getByTestId('timeline.page.back')).toHaveAttribute('href', timelinePath(w.t));
    expect(keys()).toEqual(['SEC-21 Checkout', 'SEC-22 Onboarding', 'SEC-23 Reports']);
    expect(screen.getAllByTestId('timeline.page.link')[0]).toHaveAttribute('href', `/o/${w.t.org}/t/${E1}`);
    const dates = screen.getAllByTestId('timeline.page.dates').map((item) => item.textContent);
    expect(dates).toEqual([
      'Jan 4, 2027 to Jan 31, 2027',
      'Feb 1, 2027 to Feb 28, 2027, from its children',
      'No dates yet',
    ]);
    expect(screen.getAllByTestId('timeline.page.overdue')).toHaveLength(1);
    const asked = new URLSearchParams(w.t.client.of(READ(w.t.org))[0]!.target.split('?')[1]);
    expect(asked.get('limit')).toBe('100');
    expect(asked.has('from')).toBe(false);
    // the search over key and title
    fireEvent.change(screen.getByPlaceholderText('Search the epics'), { target: { value: 'onboard' } });
    await waitFor(() => expect(keys()).toEqual(['SEC-22 Onboarding']));
    fireEvent.change(screen.getByPlaceholderText('Search the epics'), { target: { value: 'SEC-23' } });
    await waitFor(() => expect(keys()).toEqual(['SEC-23 Reports']));
  });

  it('orders by start once every page is read, a row without dates last', async () => {
    const w = await timelineWorld();
    // two rows without dates keep the hub's order among themselves
    const e4 = '0190f000-0000-7000-8000-00000000e0e4';
    task(w.t, e4, { issue_type: 'epic', number: 26, key: { topic_id: TOPIC, number: 26 } }, 'Refunds');
    w.pages[''] = [E1, E2, E3, e4];
    w.spans[E3] = { start: '2026-12-01', due: '2026-12-02', from_children: false };
    w.spans[E2] = null;
    w.spans[e4] = null;
    mountTimeline(w.t, timelinePath(w.t, '/all'));
    await waitFor(() => expect(items()).toHaveLength(4));
    const sort = screen.getByTestId('timeline.page.sort');
    expect(
      within(sort)
        .getAllByRole('option')
        .map((option) => option.textContent),
    ).toEqual(['Rank', 'Start']);
    fireEvent.change(sort, { target: { value: 'start' } });
    await waitFor(() =>
      expect(keys()).toEqual(['SEC-23 Reports', 'SEC-21 Checkout', 'SEC-22 Onboarding', 'SEC-26 Refunds']),
    );
  });

  it('reads the next page on request, and offers no order by start before the last page', async () => {
    const w = await timelineWorld();
    const many = Array.from(
      { length: 103 },
      (_, at) => `0190f000-0000-7000-8000-0000000d${String(at).padStart(4, '0')}`,
    );
    for (const [at, id] of many.entries()) task(w.t, id, { issue_type: 'epic', number: 100 + at }, `Epic ${at}`);
    w.pages[''] = many;
    mountTimeline(w.t, timelinePath(w.t, '/all'));
    const more = await loadMore();
    expect(within(screen.getByTestId('timeline.page.sort')).getAllByRole('option')).toHaveLength(1);
    fireEvent.click(more);
    await waitFor(() => expect(screen.getByTestId('timeline.page.count')).toHaveTextContent('103'));
    expect(screen.queryByTestId('timeline.page.rows.load-more')).toBeNull();
    expect(new URLSearchParams(w.t.client.of(READ(w.t.org)).at(-1)!.target.split('?')[1]).get('cursor')).toBe('100');
    expect(within(screen.getByTestId('timeline.page.sort')).getAllByRole('option')).toHaveLength(2);
  });

  it('lists the children of one epic, reading the epic a link opened directly names', async () => {
    const w = await timelineWorld();
    w.t.store.update('tasks', (state) => {
      const { [E1]: _gone, ...tasks } = state.tasks;
      return { ...state, tasks };
    });
    w.t.client.on(`GET /v1/tasks/${E1}`, () => ({ task: w.rows[E1], sessions: [] }));
    mountTimeline(w.t, `${timelinePath(w.t, '/all')}?parent=${E1}`);
    await waitFor(() => expect(items()).toHaveLength(2));
    expect(new URLSearchParams(w.t.client.of(READ(w.t.org))[0]!.target.split('?')[1]).get('parent')).toBe(E1);
    await waitFor(() =>
      expect(screen.getByTestId('timeline.page.title')).toHaveTextContent(
        'Children of SEC-21 Checkout on the timeline',
      ),
    );
    expect(keys()).toEqual(['SEC-24 Card form', 'SEC-25 Receipt']);
    expect(w.t.client.of(`GET /v1/tasks/${E1}`)).toHaveLength(1);
    expect([C1, C2]).toEqual(items().map((item) => item.dataset.task));
  });

  it('keeps the title loading when the epic a link names cannot be read, and lists its children', async () => {
    const w = await timelineWorld();
    w.t.store.update('tasks', (state) => {
      const { [E1]: _gone, ...tasks } = state.tasks;
      return { ...state, tasks };
    });
    w.t.client.on(`GET /v1/tasks/${E1}`, () => {
      throw new HubError('not_found', 404);
    });
    mountTimeline(w.t, `${timelinePath(w.t, '/all')}?parent=${E1}`);
    await waitFor(() => expect(items()).toHaveLength(2));
    await waitFor(() => expect(w.t.client.of(`GET /v1/tasks/${E1}`)).toHaveLength(1));
    expect(screen.getByTestId('timeline.page.title')).toHaveTextContent('Children of Loading title … on the timeline');
  });

  it('lists only the children of the epic the address names now, never those of the epic before', async () => {
    const w = await timelineWorld();
    w.pages[E2] = [];
    const { router } = mountTimeline(w.t, `${timelinePath(w.t, '/all')}?parent=${E1}`);
    await waitFor(() => expect(items()).toHaveLength(2));
    await act(async () => {
      await router.navigate(`${timelinePath(w.t, '/all')}?parent=${E2}`);
    });
    await waitFor(() =>
      expect(screen.getByTestId('timeline.page.empty')).toHaveTextContent('This epic has no children.'),
    );
    expect(items()).toHaveLength(0);
    const cursors = w.t.client
      .of(READ(w.t.org))
      .map((call) => new URLSearchParams(call.target.split('?')[1]))
      .map((params) => [params.get('parent'), params.get('cursor')]);
    expect(cursors).toEqual([
      [E1, null],
      [E2, null],
    ]);
  });

  it('lists the epics, then one epic, then the epics again on one mounted page, each once', async () => {
    const w = await timelineWorld();
    const error = vi.spyOn(console, 'error');
    const { router } = mountTimeline(w.t, timelinePath(w.t, '/all'));
    await waitFor(() => expect(items()).toHaveLength(3));
    await act(async () => {
      await router.navigate(`${timelinePath(w.t, '/all')}?parent=${E1}`);
    });
    await waitFor(() => expect(keys()).toEqual(['SEC-24 Card form', 'SEC-25 Receipt']));
    expect(screen.getByTestId('timeline.page.title')).toHaveTextContent('Children of SEC-21 Checkout');
    await act(async () => {
      await router.navigate(-1);
    });
    await waitFor(() => expect(keys()).toEqual(['SEC-21 Checkout', 'SEC-22 Onboarding', 'SEC-23 Reports']));
    expect(screen.getByTestId('timeline.page.title')).toHaveTextContent('Epics of Payments');
    // no row twice: React reports no duplicate key
    expect(error.mock.calls.filter((call) => String(call[0]).includes('same key'))).toEqual([]);
  });

  // In the app the topic shell starts anew for another topic (`TopicShell`, its key), so the full list is mounted anew;
  // the full list's own key by organization and topic is a second guard that does not rely on the shell, shown here
  // below a shell without that key. (Only `?parent=` keeps the full list mounted in the app: the tests above.)
  it.each([
    ['below the topic shell, which starts anew for another topic (the app)', true],
    ['the second guard of the full list: below a shell that keeps the view mounted', false],
  ])(
    'lists the epics of the topic the address names now, never with those of the topic before - %s',
    async (_name, shellKeyed) => {
      const w = await timelineWorld();
      const error = vi.spyOn(console, 'error');
      const { router } = mountTimeline(w.t, timelinePath(w.t, '/all'), 'en', shellKeyed);
      // the three epics of the first topic are read and shown
      await waitFor(() => expect(items()).toHaveLength(3));
      w.t.client.on(`GET /v1/orgs/${w.t.org}/topics/${OTHER_TOPIC}/timeline`, (_body, target) => {
        const kept = w.pages[''];
        w.pages[''] = [E3];
        const answer = timelineAnswer(w, target);
        w.pages[''] = kept!;
        return answer;
      });
      await act(async () => {
        await router.navigate(`/o/${w.t.org}/topics/${OTHER_TOPIC}/timeline/all`);
      });
      await waitFor(() => expect(keys()).toEqual(['SEC-23 Reports']));
      expect(screen.getByTestId('timeline.page.title')).toHaveTextContent('Epics of Onboarding');
      // its own first page only, no row twice
      expect(error.mock.calls.filter((call) => String(call[0]).includes('same key'))).toEqual([]);
    },
  );

  it('says an epic without children, and a topic without epics', async () => {
    const w = await timelineWorld();
    w.pages[E2] = [];
    const view = mountTimeline(w.t, `${timelinePath(w.t, '/all')}?parent=${E2}`);
    expect(await screen.findByTestId('timeline.page.empty')).toHaveTextContent('Loading the timeline');
    await waitFor(() =>
      expect(screen.getByTestId('timeline.page.empty')).toHaveTextContent('This epic has no children.'),
    );
    view.unmount();
    w.pages[''] = [];
    mountTimeline(w.t, `${timelinePath(w.t, '/all')}?parent=not-an-id`);
    await waitFor(() =>
      expect(screen.getByTestId('timeline.page.empty')).toHaveTextContent('This topic has no epics yet:'),
    );
    expect(screen.getByTestId('timeline.page.title')).toHaveTextContent('Epics of Payments');
  });

  it('says a failed first read with "Try again", and a failed further page above the rows it keeps', async () => {
    const w = await timelineWorld();
    let fail = true;
    w.t.client.on(READ(w.t.org), (_body, target) => {
      if (fail) throw new HubError('forbidden', 403);
      return timelineAnswer(w, target);
    });
    mountTimeline(w.t, timelinePath(w.t, '/all'));
    const failed = await screen.findByTestId('timeline.page.failed');
    expect(failed).toHaveTextContent('The timeline could not be read');
    fail = false;
    fireEvent.click(screen.getByTestId('timeline.page.retry'));
    await waitFor(() => expect(items()).toHaveLength(3));
    expect(screen.queryByTestId('timeline.page.failed')).toBeNull();
  });

  it('keeps the rows read when a further page fails, and reads that page again', async () => {
    const w = await timelineWorld();
    const many = Array.from(
      { length: 101 },
      (_, at) => `0190f000-0000-7000-8000-0000000f${String(at).padStart(4, '0')}`,
    );
    for (const [at, id] of many.entries()) task(w.t, id, { issue_type: 'epic', number: 300 + at }, `Epic ${at}`);
    w.pages[''] = many;
    let fail = false;
    w.t.client.on(READ(w.t.org), (_body, target) => {
      if (fail) throw new HubError('unavailable', 503);
      return timelineAnswer(w, target);
    });
    mountTimeline(w.t, timelinePath(w.t, '/all'));
    fail = true;
    fireEvent.click(await loadMore());
    expect(await screen.findByTestId('timeline.page.failed')).toHaveAttribute('data-code', 'unavailable');
    expect(items().length).toBeGreaterThan(0);
    fail = false;
    fireEvent.click(await screen.findByTestId('timeline.page.rows.load-more'));
    await waitFor(() => expect(screen.queryByTestId('timeline.page.failed')).toBeNull());
    const cursors = w.t.client
      .of(READ(w.t.org))
      .map((call) => new URLSearchParams(call.target.split('?')[1]).get('cursor'));
    expect(cursors).toEqual([null, '100', '100']);
  });

  it('reads a row the hub answers that the store did not hold', async () => {
    const w = await timelineWorld();
    const fresh = '0190f000-0000-7000-8000-00000000e0e9';
    w.rows[fresh] = taskRow(w.t, { task_id: fresh, issue_type: 'epic', topic_id: TOPIC, number: 99 }) as never;
    w.pages[''] = [fresh];
    mountTimeline(w.t, timelinePath(w.t, '/all'));
    await waitFor(() => expect(items()).toHaveLength(1));
    expect(screen.getByTestId('timeline.page.link')).toHaveTextContent('Loading title');
  });
});
