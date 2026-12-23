// U-WEB-work-timeline (ADR-906 section 5; WM-22): the timeline of a topic in the web client - the hub's answer in its
// form or none, the address of a read (window, parent, cursor, page, the reader's zone), the rows and readers in the
// store (never after a sign-out), the read again for the UTC day once the hub refused a zone, the window of a zoom, and
// the dates a moved bar writes.
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HubError } from '../../../src/core/net/signedFetch';
import { selectReader } from '../../../src/core/work/reader';
import {
  DEFAULT_ZOOM,
  isZoom,
  loadTimeline,
  movedDates,
  ownDates,
  TIMELINE_PAGE,
  TIMELINE_SHOWN,
  timelineOf,
  timelinePath,
  windowOf,
  writeDates,
  ZOOM_DAYS,
  ZOOMS,
} from '../../../src/core/work/timeline';
import { taskRow, type TaskWorld } from '../tasks/world';
import { setSwitch, TOPIC } from './fixtures';
import { taskWorld } from '../tasks/world';

const A = '0190f000-0000-7000-8000-00000000a001';
const B = '0190f000-0000-7000-8000-00000000a002';
const C = '0190f000-0000-7000-8000-00000000a003';

/** The hub's answer of a page with the rows `A` (own dates), `B` (from its children) and `C` (no dates). */
function answer(t: TaskWorld, overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    rows: [
      {
        task: taskRow(t, { task_id: A, start_date: '2026-12-01', due_date: '2026-12-20' }),
        span: span('2026-12-01', '2026-12-20'),
      },
      { task: taskRow(t, { task_id: B }), span: span('2027-01-05', '2027-02-01', true) },
      { task: taskRow(t, { task_id: C }), span: null },
    ],
    readers: [
      { task_id: A, overdue: true },
      { task_id: B, overdue: false },
      { task_id: C, overdue: false },
    ],
    links: [{ link_id: 'l1', from_task_id: A, to_task_id: B, late: false }],
    summary: { epics_open: 3, due_in_window: 1, late_links: 0 },
    window: { from: '2026-12-23', to: '2027-03-23' },
    next_cursor: null,
    total: 3,
    ...overrides,
  };
}

const span = (start: string, due: string, fromChildren = false) => ({ start, due, from_children: fromChildren });

afterEach(() => {
  vi.restoreAllMocks();
});

describe('the zooms', () => {
  it('show four weeks, 91 days and 364 days at once, the month view by default', () => {
    expect(ZOOMS).toEqual(['week', 'month', 'quarter']);
    expect(ZOOM_DAYS).toEqual({ week: 28, month: 91, quarter: 364 });
    expect(DEFAULT_ZOOM).toBe('month');
    expect(TIMELINE_SHOWN).toBe(10);
    expect(TIMELINE_PAGE).toBe(100);
    expect(isZoom('quarter')).toBe(true);
    expect(isZoom('year')).toBe(false);
    expect(isZoom(null)).toBe(false);
    expect(windowOf('2026-12-21', 'week')).toEqual({ from: '2026-12-21', to: '2027-01-17' });
    expect(windowOf('2026-12-23', 'month')).toEqual({ from: '2026-12-23', to: '2027-03-23' });
    expect(windowOf('2027-01-01', 'quarter')).toEqual({ from: '2027-01-01', to: '2027-12-30' });
  });
});

describe("the hub's answer", () => {
  it('is read in its form: the rows in order with their spans, the links, the summary, the window and the page', async () => {
    const t = await taskWorld();
    const page = timelineOf(answer(t, { next_cursor: 'abc_-1', total: 7 }))!;
    expect(page.ids).toEqual([A, B, C]);
    expect(page.rows.map((row) => row.task_id)).toEqual([A, B, C]);
    expect(page.spans).toEqual({
      [A]: { start: '2026-12-01', due: '2026-12-20', fromChildren: false },
      [B]: { start: '2027-01-05', due: '2027-02-01', fromChildren: true },
      [C]: null,
    });
    expect(page.links).toEqual([{ id: 'l1', from: A, to: B, late: false }]);
    expect(page.summary).toEqual({ epicsOpen: 3, dueInWindow: 1, lateLinks: 0 });
    expect(page.window).toEqual({ from: '2026-12-23', to: '2027-03-23' });
    expect(page.next).toBe('abc_-1');
    expect(page.total).toBe(7);
  });

  it('is no answer in any other form', async () => {
    const t = await taskWorld();
    const good = answer(t);
    const row = (good.rows as Record<string, unknown>[])[0]!;
    for (const bad of [
      null,
      [],
      { ...good, rows: null },
      { ...good, links: null },
      { ...good, rows: [5] },
      { ...good, rows: [{ ...row, task: { task_id: A } }] },
      { ...good, rows: [{ ...row, span: { start: '2026-12-01', due: '2026-12-40', from_children: false } }] },
      { ...good, rows: [{ ...row, span: { start: '2026-12-01', due: '2026-12-02' } }] },
      { ...good, rows: [{ ...row, span: 'span' }] },
      { ...good, links: [{ link_id: 'l1', from_task_id: A, to_task_id: B }] },
      { ...good, links: [5] },
      { ...good, summary: null },
      { ...good, summary: { epics_open: -1, due_in_window: 0, late_links: 0 } },
      { ...good, summary: { epics_open: 1, due_in_window: 0.5, late_links: 0 } },
      { ...good, summary: { epics_open: 1, due_in_window: 0, late_links: '0' } },
      { ...good, window: null },
      { ...good, window: { from: '2026-12-23' } },
      { ...good, window: { from: 'today', to: '2027-03-23' } },
      { ...good, total: -1 },
      { ...good, next_cursor: 'a b' },
      { ...good, next_cursor: 5 },
      { ...good, next_cursor: 'x'.repeat(257) },
    ]) {
      expect(timelineOf(bad)).toBeNull();
    }
  });
});

describe('a read', () => {
  it('names the window, the epic, the cursor, the page and the zone it is for', () => {
    expect(timelinePath('o 1', TOPIC, { window: null, limit: 10 }, null)).toBe(
      `/v1/orgs/o%201/topics/${TOPIC}/timeline?limit=10`,
    );
    expect(
      timelinePath(
        'o',
        TOPIC,
        { window: { from: '2026-12-21', to: '2027-01-17' }, parent: A, cursor: 'c1', limit: 100 },
        'Europe/Zurich',
      ),
    ).toBe(
      `/v1/orgs/o/topics/${TOPIC}/timeline?from=2026-12-21&to=2027-01-17&parent=${A}&cursor=c1&limit=100&tz=Europe%2FZurich`,
    );
    expect(timelinePath('o', TOPIC, { window: null, parent: null, cursor: null, limit: 5 }, 'UTC')).toBe(
      `/v1/orgs/o/topics/${TOPIC}/timeline?limit=5&tz=UTC`,
    );
  });

  it('puts the rows and the readers into the store and answers the page without the rows', async () => {
    const t = await taskWorld();
    const path = `GET /v1/orgs/${t.org}/topics/${TOPIC}/timeline`;
    t.client.on(path, () => answer(t));
    const page = await loadTimeline(t.context, t.org, TOPIC, { window: null, limit: TIMELINE_SHOWN });
    expect(page).not.toHaveProperty('rows');
    expect(page.ids).toEqual([A, B, C]);
    expect(t.store.getState().tasks.tasks[A]?.task_id).toBe(A);
    expect(selectReader(A)(t.store.getState())).toEqual({ status: 'ready', reader: { task_id: A, overdue: true } });
    // the switch is off in this world: no zone is named
    expect(t.client.of(path)[0]!.target).toBe(`/v1/orgs/${t.org}/topics/${TOPIC}/timeline?limit=10`);
  });

  it('writes nothing into the store after a sign-out', async () => {
    const t = await taskWorld();
    t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/timeline`, () => {
      t.store.reset();
      return answer(t);
    });
    const page = await loadTimeline(t.context, t.org, TOPIC, { window: null, limit: 10 });
    expect(page.ids).toEqual([A, B, C]);
    expect(t.store.getState().tasks.tasks[A]).toBeUndefined();
  });

  it('fails on an answer of another form and on a refusal', async () => {
    const t = await taskWorld();
    const path = `GET /v1/orgs/${t.org}/topics/${TOPIC}/timeline`;
    t.client.on(path, () => ({ rows: 'none' }));
    await expect(loadTimeline(t.context, t.org, TOPIC, { window: null, limit: 10 })).rejects.toMatchObject({
      code: 'unavailable',
    });
    t.client.on(path, () => {
      throw new HubError('not_found', 404);
    });
    await expect(loadTimeline(t.context, t.org, TOPIC, { window: null, limit: 10 })).rejects.toMatchObject({
      code: 'not_found',
    });
  });

  it("names the reader's zone while the hub has work management on, and reads the UTC day once the hub refused it", async () => {
    const t = await taskWorld();
    setSwitch(t.store, true);
    const zone = 'Pacific/Chatham';
    vi.spyOn(Intl.DateTimeFormat.prototype, 'resolvedOptions').mockReturnValue({
      timeZone: zone,
    } as Intl.ResolvedDateTimeFormatOptions);
    const path = `GET /v1/orgs/${t.org}/topics/${TOPIC}/timeline`;
    t.client.on(path, (_body, target) => {
      if (target.includes('Chatham')) throw new HubError('request_invalid', 400, { pointers: ['/tz'] });
      return answer(t);
    });
    await loadTimeline(t.context, t.org, TOPIC, { window: null, limit: 10 });
    expect(t.client.of(path).map((call) => new URLSearchParams(call.target.split('?')[1]).get('tz'))).toEqual([
      zone,
      'UTC',
    ]);
    // the refused zone is not named again
    await loadTimeline(t.context, t.org, TOPIC, { window: null, limit: 10 });
    expect(new URLSearchParams(t.client.calls.at(-1)!.target.split('?')[1]).get('tz')).toBe('UTC');
  });

  it('fails as the hub answers when a read for the zone fails for another reason, or the UTC day is refused', async () => {
    const t = await taskWorld();
    setSwitch(t.store, true);
    vi.spyOn(Intl.DateTimeFormat.prototype, 'resolvedOptions').mockReturnValue({
      timeZone: 'Pacific/Fiji',
    } as Intl.ResolvedDateTimeFormatOptions);
    const path = `GET /v1/orgs/${t.org}/topics/${TOPIC}/timeline`;
    t.client.on(path, () => {
      throw new HubError('forbidden', 403);
    });
    await expect(loadTimeline(t.context, t.org, TOPIC, { window: null, limit: 10 })).rejects.toMatchObject({
      code: 'forbidden',
    });
    expect(t.client.of(path)).toHaveLength(1);
    vi.spyOn(Intl.DateTimeFormat.prototype, 'resolvedOptions').mockReturnValue({
      timeZone: 'UTC',
    } as Intl.ResolvedDateTimeFormatOptions);
    t.client.on(path, () => {
      throw new HubError('request_invalid', 400, { pointers: ['/tz'] });
    });
    await expect(loadTimeline(t.context, t.org, TOPIC, { window: null, limit: 10 })).rejects.toMatchObject({
      code: 'request_invalid',
    });
    expect(t.client.of(path)).toHaveLength(2);
  });
});

describe('the dates of a task', () => {
  it('are its own dates, each moved by the days of a move', async () => {
    const t = await taskWorld();
    const both = taskRow(t, { task_id: A, start_date: '2026-12-01', due_date: '2026-12-20' });
    const due = taskRow(t, { task_id: B, start_date: null, due_date: '2026-12-20' });
    const none = taskRow(t, { task_id: C });
    expect(ownDates(both as never)).toEqual({ start: '2026-12-01', due: '2026-12-20' });
    expect(ownDates(due as never)).toEqual({ start: null, due: '2026-12-20' });
    expect(ownDates(none as never)).toEqual({ start: null, due: null });
    expect(movedDates(both as never, 14)).toEqual({ start_date: '2026-12-15', due_date: '2027-01-03' });
    expect(movedDates(due as never, -3)).toEqual({ due_date: '2026-12-17' });
    expect(movedDates(none as never, 5)).toEqual({});
  });

  it('are written as the fields of the task, and the store holds the row the hub answers', async () => {
    const t = await taskWorld();
    const row = taskRow(t, { task_id: A, start_date: '2026-12-01', due_date: '2026-12-20' });
    const written = { ...row, start_date: '2026-12-15', due_date: '2027-01-03' };
    t.client.on(`PUT /v1/tasks/${A}/fields`, () => ({ task: written }));
    const answered = await writeDates(t.context, row as never, { start_date: '2026-12-15', due_date: '2027-01-03' });
    expect(answered).toEqual(written);
    expect(t.client.of(`PUT /v1/tasks/${A}/fields`)[0]!.body).toEqual({
      start_date: '2026-12-15',
      due_date: '2027-01-03',
    });
    expect(t.store.getState().tasks.tasks[A]).toMatchObject({ start_date: '2026-12-15' });
  });
});
