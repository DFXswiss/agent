// U-WEB-task-sub-pages (ADR-906 sections 9 and 10; WM-17): the full lists of the watchers and of the work logs of a
// task - read in pages by the cursor (as the reader comes to the end), a failed first read said instead of the list and a failed further
// read said above it, each with "Read again"; a void on a later page applied in place, the pages read kept and the
// focus on the row; the task of a page opened directly read first, its failure said with "Try again".
import { act, fireEvent, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../../src/core/i18n';
import { HubError } from '../../../src/core/net/signedFetch';
import type { WorkLog } from '../../../src/core/work/worklogs';
import { I18nProvider } from '../../../src/ui/i18n';
import { type RowsPage, useOrderedPages } from '../../../src/ui/screens/task/work/orderedPages';
import { WatchersScreen } from '../../../src/ui/screens/task/work/WatchersScreen';
import { WorkLogsScreen } from '../../../src/ui/screens/task/work/WorkLogsScreen';
import { AppEnvProvider } from '../../../src/ui/shell/context';
import { type WorkWorld, workWorld } from '../work/world';
import { putSealed, sealed } from '../../core/work/fixtures';
import { chooseLogAction, named, stored, TASK } from './kit';
import { readOn, toEnd } from '../reach';

afterEach(() => vi.restoreAllMocks());

const id = (n: number) => `0190f000-0000-7000-8000-${String(n).padStart(12, '0')}`;
const time = { original: null, remaining: null, spent: 0 };

function mountPage(t: WorkWorld, page: 'watchers' | 'worklogs', search = '') {
  const router = createMemoryRouter(
    [
      { path: '/o/:org/t/:task/watchers', element: <WatchersScreen /> },
      { path: '/o/:org/t/:task/worklogs', element: <WorkLogsScreen /> },
    ],
    { initialEntries: [`/o/${t.org}/t/${TASK}/${page}${search}`] },
  );
  render(
    <AppEnvProvider value={{ app: t.app, credentials: {} as never, origin: 'https://agent.test' }}>
      <I18nProvider value={createI18n('en')}>
        <RouterProvider router={router} />
      </I18nProvider>
    </AppEnvProvider>,
  );
}

async function world(store = true) {
  const t = await workWorld();
  named(t);
  const row = store ? stored(t, { time }) : null;
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null, head: 0 }));
  return { t, row };
}

describe('the full list of the watchers', () => {
  it('reads the pages by the cursor, names each person with since when and why, and says a failed page', async () => {
    const { t } = await world();
    let failSecond = true;
    t.client.on(`GET /v1/tasks/${TASK}/watchers`, (_body, target) => {
      if (!target.includes('before=')) {
        return {
          watchers: Array.from({ length: 200 }, (_, n) => ({
            user_id: n === 0 ? t.me.id : id(n),
            since: '2026-12-11T10:00:00.000Z',
            source: n === 0 ? 'creator' : 'manual',
          })),
          next_before: 'c1',
          total: 201,
        };
      }
      if (failSecond) throw new HubError('unavailable', 503);
      return {
        watchers: [{ user_id: id(900), since: '2026-12-11T09:00:00.000Z', source: 'mention' }],
        next_before: null,
        total: 201,
      };
    });
    mountPage(t, 'watchers');
    await waitFor(() =>
      expect(screen.getByTestId('task.watchers.page.title')).toHaveTextContent('Watchers of #9 Fix the login'),
    );
    const first = await screen.findAllByTestId('task.watchers.item');
    expect(within(first[0]!).getByTestId('task.watchers.page.row')).toHaveTextContent(/Ada Lovelace.*created the task/);
    toEnd('task.watchers.page.rows');
    readOn('task.watchers.page.rows');
    // the failed further page: said above the list, what was read stays
    const failed = await screen.findByTestId('task.watchers.page.more-failed');
    expect(failed).toHaveTextContent('The watchers could not be read');
    expect(screen.getAllByTestId('task.watchers.item').length).toBeGreaterThan(0);
    failSecond = false;
    fireEvent.click(within(failed).getByTestId('task.watchers.page.more-failed.retry'));
    await waitFor(() => expect(screen.queryByTestId('task.watchers.page.more-failed')).toBeNull());
    const asked = t.client.of(`GET /v1/tasks/${TASK}/watchers`).map((call) => call.target.split('?')[1]);
    expect(asked).toEqual([
      'limit=200&sort=newest',
      'limit=200&sort=newest&before=c1',
      'limit=200&sort=newest&before=c1',
    ]);
  });

  it('reads the oldest first from the hub, page by page, and keeps the control while the list starts over', async () => {
    const { t } = await world();
    const watcher = (user: string) => ({ user_id: user, since: '2026-12-11T10:00:00.000Z', source: 'manual' });
    const pages: Record<string, unknown> = {
      'limit=200&sort=newest': { watchers: [watcher(id(5)), watcher(id(4))], next_before: 'n1', total: 3 },
      'limit=200&sort=oldest': { watchers: [watcher(id(3)), watcher(id(4))], next_before: 'o1', total: 3 },
      'limit=200&sort=oldest&before=o1': { watchers: [watcher(id(5))], next_before: null, total: 3 },
    };
    const asked: string[] = [];
    t.client.on(`GET /v1/tasks/${TASK}/watchers`, (_body, target) => {
      asked.push(target.split('?')[1]!);
      return pages[asked.at(-1)!];
    });
    mountPage(t, 'watchers');
    const people = () => screen.getAllByTestId('task.watchers.item').map((row) => row.dataset.user);
    await waitFor(() => expect(people()).toEqual([id(5), id(4)]));
    fireEvent.change(screen.getByTestId('task.watchers.page.sort'), { target: { value: 'oldest' } });
    expect(screen.getByTestId('task.watchers.page.sort')).toHaveValue('oldest');
    await waitFor(() => expect(people()).toEqual([id(3), id(4)]));
    // an order the hub makes is right on every page: nothing is read ahead for it
    expect(asked).toEqual(['limit=200&sort=newest', 'limit=200&sort=oldest']);
    expect(screen.queryByTestId('task.watchers.page.reading')).toBeNull();
    readOn('task.watchers.page.rows');
    await waitFor(() => expect(people()).toEqual([id(3), id(4), id(5)]));
    expect(asked.at(-1)).toBe('limit=200&sort=oldest&before=o1');
  });

  it('drops the late answer of the order before', async () => {
    const { t } = await world();
    const watcher = (user: string) => ({ user_id: user, since: '2026-12-11T10:00:00.000Z', source: 'manual' });
    const late: ((value: unknown) => void)[] = [];
    t.client.on(`GET /v1/tasks/${TASK}/watchers`, (_body, target) => {
      if (target.includes('before=')) return new Promise((resolve) => late.push(resolve));
      const user = target.includes('sort=oldest') ? id(3) : id(5);
      return { watchers: [watcher(user)], next_before: 'c1', total: 2 };
    });
    mountPage(t, 'watchers');
    const people = () => screen.getAllByTestId('task.watchers.item').map((row) => row.dataset.user);
    await waitFor(() => expect(people()).toEqual([id(5)]));
    readOn('task.watchers.page.rows');
    await waitFor(() => expect(late).toHaveLength(1));
    fireEvent.change(screen.getByTestId('task.watchers.page.sort'), { target: { value: 'oldest' } });
    await waitFor(() => expect(people()).toEqual([id(3)]));
    await act(async () => late[0]!({ watchers: [watcher(id(4))], next_before: null, total: 2 }));
    expect(people()).toEqual([id(3)]);
  });

  it('offers no order of time on a hub that takes none, and asks it only once', async () => {
    const { t } = await world();
    const asked: string[] = [];
    t.client.on(`GET /v1/tasks/${TASK}/watchers`, (_body, target) => {
      asked.push(target.split('?')[1]!);
      if (target.includes('sort=')) throw new HubError('request_invalid', 400);
      const user = target.includes('before=') ? id(4) : id(5);
      return {
        watchers: [{ user_id: user, since: '2026-12-11T10:00:00.000Z', source: 'manual' }],
        next_before: target.includes('before=') ? null : 'c1',
        total: 2,
      };
    });
    mountPage(t, 'watchers');
    await screen.findAllByTestId('task.watchers.item');
    const options = [...screen.getByTestId('task.watchers.page.sort').querySelectorAll('option')];
    expect(options.map((option) => option.value)).toEqual(['newest', 'name']);
    readOn('task.watchers.page.rows');
    await waitFor(() => expect(screen.getAllByTestId('task.watchers.item')).toHaveLength(2));
    expect(asked).toEqual(['limit=200&sort=newest', 'limit=200', 'limit=200&before=c1']);
  });

  it('orders by name once the last page is read, and keeps the order of the hub until then', async () => {
    const { t } = await world();
    const watcher = (user: string) => ({ user_id: user, since: '2026-12-11T10:00:00.000Z', source: 'manual' });
    const waiting: { fail: () => void; answer: () => void }[] = [];
    t.client.on(`GET /v1/tasks/${TASK}/watchers`, (_body, target) =>
      target.includes('before=')
        ? new Promise((resolve, reject) =>
            waiting.push({
              fail: () => reject(new HubError('unavailable', 503)),
              answer: () => resolve({ watchers: [watcher(t.me.id)], next_before: null, total: 3 }),
            }),
          )
        : { watchers: [watcher(id(4)), watcher(id(3))], next_before: 'c1', total: 3 },
    );
    mountPage(t, 'watchers');
    const people = () => screen.getAllByTestId('task.watchers.item').map((row) => row.dataset.user);
    await waitFor(() => expect(people()).toEqual([id(4), id(3)]));
    const sort = screen.getByTestId('task.watchers.page.sort');
    // the two orders of time are the hub's, the one by name is the browser's
    expect([...sort.querySelectorAll('option')].map((option) => option.value)).toEqual(['newest', 'oldest', 'name']);
    fireEvent.change(sort, { target: { value: 'name' } });
    // the last page is late: the rows stand as the hub gave them, and the page says so
    await waitFor(() => expect(waiting).toHaveLength(1));
    expect(screen.getByTestId('task.watchers.page.reading')).toHaveTextContent('once the whole list is loaded');
    expect(people()).toEqual([id(4), id(3)]);
    // it fails: still no order over a part of the list
    await act(async () => waiting[0]!.fail());
    const failed = await screen.findByTestId('task.watchers.page.more-failed');
    expect(screen.getByTestId('task.watchers.page.reading')).toBeVisible();
    expect(people()).toEqual([id(4), id(3)]);
    fireEvent.click(within(failed).getByTestId('task.watchers.page.more-failed.retry'));
    await waitFor(() => expect(waiting).toHaveLength(2));
    await act(async () => waiting[1]!.answer());
    await waitFor(() => expect(people()).toEqual([t.me.id, id(4), id(3)]));
    expect(screen.queryByTestId('task.watchers.page.reading')).toBeNull();
  });

  it('says a failed first read instead of the list, and reads again on request', async () => {
    const { t } = await world();
    let fail = true;
    t.client.on(`GET /v1/tasks/${TASK}/watchers`, () => {
      if (fail) throw new HubError('unavailable', 503);
      return { watchers: [], next_before: null, total: 0 };
    });
    mountPage(t, 'watchers');
    const failed = await screen.findByTestId('task.watchers.page.failed');
    expect(screen.queryByTestId('task.watchers.page.empty')).toBeNull();
    fail = false;
    fireEvent.click(within(failed).getByTestId('task.watchers.page.failed.retry'));
    await waitFor(() => expect(screen.getByTestId('task.watchers.page.empty')).toHaveTextContent('Nobody watches'));
  });
});

describe('the full list of the work logs', () => {
  const logs = (t: WorkWorld, from: number, count: number): WorkLog[] =>
    Array.from({ length: count }, (_, n) => ({
      worklog_id: id(from + n),
      user_id: t.me.id,
      started_at: '2026-12-14T08:00:00.000Z',
      seconds: 3600,
      created_at: '2026-12-14T10:00:00.000Z',
      created_by: t.me.id,
      voided_at: null,
      voided_by: null,
      replaces_id: null,
    }));

  it('keeps the 250 logs of both pages when a log of the second page is voided, and the focus on its row', async () => {
    const { t } = await world();
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, (_body, target) =>
      target.includes('before=')
        ? { worklogs: logs(t, 200, 50), next_before: null, time }
        : { worklogs: logs(t, 0, 200), next_before: 'c1', time },
    );
    t.client.on(`POST /v1/tasks/${TASK}/worklogs/${id(249)}/void`, () => ({
      worklog: { ...logs(t, 249, 1)[0], voided_at: '2026-12-14T11:00:00.000Z', voided_by: t.me.id },
      time,
    }));
    mountPage(t, 'worklogs');
    await screen.findAllByTestId('task.worklogs.item');
    toEnd('task.worklogs.page.rows');
    readOn('task.worklogs.page.rows');
    await waitFor(() => expect(t.client.of(`GET /v1/tasks/${TASK}/worklogs`)).toHaveLength(2));
    toEnd('task.worklogs.page.rows');
    const last = await waitFor(() => {
      const found = document.querySelector<HTMLElement>(`[data-worklog="${id(249)}"]`);
      expect(found).not.toBeNull();
      return found!;
    });
    chooseLogAction(last, 'void');
    fireEvent.click(screen.getByTestId('task.time.void.confirm'));
    await waitFor(() =>
      expect(document.querySelector(`[data-worklog="${id(249)}"]`)).toHaveAttribute('data-state', 'voided'),
    );
    await waitFor(() => expect(document.activeElement).toBe(document.querySelector(`[data-worklog="${id(249)}"]`)));
    // no list was read again: both pages stay
    expect(t.client.of(`GET /v1/tasks/${TASK}/worklogs`)).toHaveLength(2);
    expect(screen.getByTestId('task.worklogs.page.rows')).toBeInTheDocument();
  });

  it('says a failed further page above the list, a failed first read instead of it, each with Read again', async () => {
    const { t } = await world();
    let failFirst = true;
    let failSecond = true;
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, (_body, target) => {
      if (!target.includes('before=')) {
        if (failFirst) throw new HubError('unavailable', 503);
        return { worklogs: logs(t, 0, 200), next_before: 'c1', time };
      }
      if (failSecond) throw new HubError('unavailable', 503);
      return { worklogs: logs(t, 200, 1), next_before: null, time };
    });
    mountPage(t, 'worklogs');
    const first = await screen.findByTestId('task.worklogs.page.failed');
    expect(first).toHaveTextContent('The work logs could not be read');
    failFirst = false;
    fireEvent.click(within(first).getByTestId('task.worklogs.page.failed.retry'));
    await screen.findAllByTestId('task.worklogs.item');
    toEnd('task.worklogs.page.rows');
    readOn('task.worklogs.page.rows');
    const more = await screen.findByTestId('task.worklogs.page.more-failed');
    failSecond = false;
    fireEvent.click(within(more).getByTestId('task.worklogs.page.more-failed.retry'));
    await waitFor(() => expect(screen.queryByTestId('task.worklogs.page.more-failed')).toBeNull());
    expect(t.client.of(`GET /v1/tasks/${TASK}/worklogs`).map((call) => call.target.split('?')[1])).toEqual([
      'limit=200&sort=newest',
      'limit=200&sort=newest',
      'limit=200&sort=newest&before=c1',
      'limit=200&sort=newest&before=c1',
    ]);
  });

  it('reads the oldest first from the hub', async () => {
    const { t } = await world();
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, (_body, target) => {
      const [newer, older] = [logs(t, 2, 1), logs(t, 1, 1)];
      const worklogs = target.includes('sort=oldest') ? [...older, ...newer] : [...newer, ...older];
      return { worklogs, next_before: null, time };
    });
    mountPage(t, 'worklogs');
    const shown = () => screen.getAllByTestId('task.worklogs.item').map((row) => row.dataset.worklogRow);
    await waitFor(() => expect(shown()).toEqual([id(2), id(1)]));
    fireEvent.change(screen.getByTestId('task.worklogs.page.sort'), { target: { value: 'oldest' } });
    await waitFor(() => expect(shown()).toEqual([id(1), id(2)]));
  });

  it.each([
    ['first on an older hub, which answers the newest first', true, [3, 2], [9, 3, 2], [9, 3, 2, 1]],
    ['last where the hub takes the order', false, [1, 2], [1, 2, 9], [1, 2, 3, 9]],
  ])(
    'puts a correction %s, for the address with the oldest first, also after scrolling',
    async (_name, older, ...steps) => {
      const { t } = await world();
      const [first, corrected, whole] = steps.map((step) => step.map(id));
      const log = (n: number) => logs(t, n, 1)[0]!;
      // the short list reads on by itself: its second page comes only once the correction stands
      let further!: () => void;
      const corrects = new Promise<void>((resolve) => (further = resolve));
      t.client.on(`GET /v1/tasks/${TASK}/worklogs`, async (_body, target) => {
        if (older && target.includes('sort=')) throw new HubError('request_invalid', 400);
        if (!target.includes('before='))
          return { worklogs: older ? [log(3), log(2)] : [log(1), log(2)], next_before: 'c1', time };
        await corrects;
        return { worklogs: [log(older ? 1 : 3)], next_before: null, time };
      });
      t.client.on(`POST /v1/tasks/${TASK}/worklogs`, () => ({
        worklog: { ...log(9), created_at: '2026-12-15T10:00:00.000Z', replaces_id: id(2) },
        time,
      }));
      mountPage(t, 'worklogs', '?sort=oldest');
      const shown = () => screen.getAllByTestId('task.worklogs.item').map((row) => row.dataset.worklogRow);
      await waitFor(() => expect(shown()).toEqual(first));
      chooseLogAction(document.querySelector<HTMLElement>(`[data-worklog="${id(2)}"]`)!, 'correct');
      fireEvent.click(await screen.findByTestId('task.time.correct.form.save'));
      await waitFor(() => expect(shown()).toEqual(corrected));
      toEnd('task.worklogs.page.rows');
      readOn('task.worklogs.page.rows');
      await act(async () => further());
      await waitFor(() => expect(shown()).toEqual(whole));
      expect(document.querySelector(`[data-worklog="${id(2)}"]`)).toHaveAttribute('data-state', 'replaced');
    },
  );

  it('searches the person, the duration and the opened note of each log', async () => {
    const { t } = await world();
    putSealed(t.store, t.wg, [sealed(t.wg, 1, 'task.worklog', id(1), { note: 'Paired with Bob' })]);
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, () => ({ worklogs: logs(t, 0, 3), next_before: null, time }));
    mountPage(t, 'worklogs');
    const shown = () => screen.getAllByTestId('task.worklogs.item').map((row) => row.dataset.worklogRow);
    await waitFor(() => expect(shown()).toEqual([id(0), id(1), id(2)]));
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: 'paired' } });
    await waitFor(() => expect(screen.getAllByTestId('task.worklogs.item')).toHaveLength(1));
    expect(screen.getByTestId('task.worklogs.item')).toHaveAttribute('data-worklog-row', id(1));
  });

  /**
   * A task with `first` logs on its first page (more behind it when `second` is given) and more than 1000 note events,
   * so the newest page of notes holds none of these older logs; the hub answers a read by a log's ID with its note
   * (the store takes it as the ingest of that answer would). Split into three cases, each within the default limit.
   */
  async function notesWorld(first: number, second = 0) {
    const { t } = await world();
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, (_body, target) =>
      target.includes('before=')
        ? { worklogs: logs(t, first, second), next_before: null, time }
        : { worklogs: logs(t, 0, first), next_before: second > 0 ? 'c1' : null, time },
    );
    let seq = 2000;
    t.client.on(`GET /v1/scopes/${t.wg}/events`, (_body, target) => {
      const ref = new URLSearchParams(target.split('?')[1]).get('ref');
      if (ref === null) return { events: [], next_before: 900, head: 1200 };
      putSealed(t.store, t.wg, [sealed(t.wg, (seq += 1), 'task.worklog', ref, { note: `note of ${ref.slice(-3)}` })]);
      return { events: [], next_before: null, head: 1200 };
    });
    const refs = () =>
      t.client
        .of(`GET /v1/scopes/${t.wg}/events`)
        .map((call) => new URLSearchParams(call.target.split('?')[1]).get('ref'))
        .filter((ref) => ref !== null);
    const pagesOfNotes = () =>
      t.client.of(`GET /v1/scopes/${t.wg}/events`).filter((call) => !call.target.includes('ref=')).length;
    mountPage(t, 'worklogs');
    const rows = await screen.findAllByTestId('task.time.log.item');
    // every rendered row says its note
    await waitFor(() => {
      for (const row of screen.getAllByTestId('task.time.log.item')) {
        expect(within(row).getByTestId('task.time.log.note')).toHaveTextContent(/^note of /);
      }
    });
    return { t, rows, refs, pagesOfNotes };
  }

  it('reads the notes of the rows in view by their ID where more than 1000 notes exist, never "no note" for an older log', async () => {
    // a full first page: the window renders fewer rows, and nothing is read for the logs it does not render
    const { rows, refs, pagesOfNotes } = await notesWorld(200);
    expect(rows.length).toBeLessThan(200);
    expect(refs()).toHaveLength(rows.length);
    // the newest page of notes is read once
    expect(pagesOfNotes()).toBe(1);
  });

  it('reads the notes of the rows of a further page as they come into view, each log once', async () => {
    const { t, refs, pagesOfNotes } = await notesWorld(30, 5);
    toEnd('task.worklogs.page.rows');
    readOn('task.worklogs.page.rows');
    await waitFor(() => expect(t.client.of(`GET /v1/tasks/${TASK}/worklogs`)).toHaveLength(2));
    toEnd('task.worklogs.page.rows');
    const last = await waitFor(() => {
      const found = document.querySelector<HTMLElement>(`[data-worklog="${id(34)}"]`);
      expect(found).not.toBeNull();
      return found!;
    });
    await waitFor(() => expect(within(last).getByTestId('task.time.log.note')).toHaveTextContent('note of 034'));
    expect(new Set(refs()).size).toBe(refs().length);
    expect(pagesOfNotes()).toBe(1);
  });

  it('reads no page of notes again for a void, and no note it knows', async () => {
    const { t, pagesOfNotes } = await notesWorld(30);
    t.client.on(`POST /v1/tasks/${TASK}/worklogs/${id(0)}/void`, () => ({
      worklog: { ...logs(t, 0, 1)[0], voided_at: '2026-12-14T11:00:00.000Z', voided_by: t.me.id },
      time,
    }));
    const before = t.client.of(`GET /v1/scopes/${t.wg}/events`).length;
    const first = document.querySelector<HTMLElement>(`[data-worklog="${id(0)}"]`)!;
    chooseLogAction(first, 'void');
    fireEvent.click(screen.getByTestId('task.time.void.confirm'));
    await waitFor(() =>
      expect(document.querySelector(`[data-worklog="${id(0)}"]`)).toHaveAttribute('data-state', 'voided'),
    );
    expect(t.client.of(`GET /v1/scopes/${t.wg}/events`)).toHaveLength(before);
    expect(pagesOfNotes()).toBe(1);
  });

  it('finds the stored note of a row not rendered, without a request (the probe of review 1)', async () => {
    const { t } = await world();
    // 200 logs on one page; the note of log 150 is in the store; the window renders fewer rows
    putSealed(t.store, t.wg, [sealed(t.wg, 1, 'task.worklog', id(150), { note: 'Paired with Bob' })]);
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, () => ({ worklogs: logs(t, 0, 200), next_before: null, time }));
    mountPage(t, 'worklogs');
    await waitFor(() => expect(screen.getAllByTestId('task.worklogs.item').length).toBeGreaterThan(0));
    expect(document.querySelector(`[data-worklog="${id(150)}"]`)).toBeNull();
    // the newest page of notes is read once for the rendered rows; it holds every note of the task
    await waitFor(() => expect(t.client.of(`GET /v1/scopes/${t.wg}/events`)).toHaveLength(1));
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: 'paired' } });
    await waitFor(() => expect(screen.getAllByTestId('task.worklogs.item')).toHaveLength(1));
    expect(screen.getByTestId('task.worklogs.item')).toHaveAttribute('data-worklog-row', id(150));
    // nothing more is read for the search, nothing said as pending
    expect(t.client.of(`GET /v1/scopes/${t.wg}/events`)).toHaveLength(1);
    expect(screen.queryByTestId('task.worklogs.page.notes-pending')).toBeNull();
  });

  it('reads the missing notes of every loaded log when a search starts, says it calmly, then finds them', async () => {
    const { t } = await world();
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, () => ({ worklogs: logs(t, 0, 200), next_before: null, time }));
    // more than 1000 notes: the newest page holds none of these logs; the note of log 150 is read by its ID
    const held = { open: null as null | (() => void) };
    let seq = 3000;
    t.client.on(`GET /v1/scopes/${t.wg}/events`, async (_body, target) => {
      const ref = new URLSearchParams(target.split('?')[1]).get('ref');
      if (ref === null) return { events: [], next_before: 900, head: 1200 };
      if (ref === id(150)) {
        await new Promise<void>((resolve) => (held.open = resolve));
        putSealed(t.store, t.wg, [sealed(t.wg, (seq += 1), 'task.worklog', ref, { note: 'Paired with Bob' })]);
      }
      return { events: [], next_before: null, head: 1200 };
    });
    mountPage(t, 'worklogs');
    await waitFor(() => expect(screen.getAllByTestId('task.worklogs.item').length).toBeGreaterThan(0));
    const rendered = t.client.of(`GET /v1/scopes/${t.wg}/events`).filter((call) => call.target.includes('ref=')).length;
    expect(rendered).toBeLessThan(200);
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: 'paired' } });
    // the notes not read are read now, batch after batch, and said as pending
    expect(await screen.findByTestId('task.worklogs.page.notes-pending')).toHaveTextContent(
      /^Notes still being read for the search: \d+ …$/,
    );
    await waitFor(() => expect(held.open).not.toBeNull());
    await act(async () => held.open!());
    await waitFor(() => expect(screen.getAllByTestId('task.worklogs.item')).toHaveLength(1));
    expect(screen.getByTestId('task.worklogs.item')).toHaveAttribute('data-worklog-row', id(150));
    expect(screen.queryByTestId('task.worklogs.page.notes-pending')).toBeNull();
    // every loaded log's note read once, none twice, the newest page once
    const refs = t.client
      .of(`GET /v1/scopes/${t.wg}/events`)
      .map((call) => new URLSearchParams(call.target.split('?')[1]).get('ref'));
    expect(refs.filter((ref) => ref === null)).toHaveLength(1);
    expect(new Set(refs.filter((ref) => ref !== null)).size).toBe(200);
    expect(refs).toHaveLength(201);
  });

  it('says how many notes the search does not cover when their reads failed', async () => {
    const { t } = await world();
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, () => ({ worklogs: logs(t, 0, 3), next_before: null, time }));
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => {
      throw new HubError('unavailable', 503);
    });
    mountPage(t, 'worklogs');
    await waitFor(() => expect(screen.getAllByTestId('task.worklogs.item')).toHaveLength(3));
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: 'paired' } });
    expect(await screen.findByTestId('task.worklogs.page.notes-unread')).toHaveTextContent(
      'Notes that could not be read, so the search does not cover them: 3.',
    );
  });

  it('reads a failed note again on request, and never counts a note that arrived as unread', async () => {
    const { t } = await world();
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, () => ({ worklogs: logs(t, 0, 2), next_before: null, time }));
    let fail = true;
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => {
      if (fail) throw new HubError('unavailable', 503);
      putSealed(t.store, t.wg, [sealed(t.wg, 7, 'task.worklog', id(1), { note: 'read on the second try' })]);
      return { events: [], next_before: null, head: 7 };
    });
    // the note of log 0 arrived by another way (written here, a live frame): read, whatever the read answered
    putSealed(t.store, t.wg, [sealed(t.wg, 3, 'task.worklog', id(0), { note: 'already here' })]);
    mountPage(t, 'worklogs');
    await waitFor(() =>
      expect(screen.getAllByTestId('task.time.log.note').map((note) => note.textContent)).toEqual([
        'already here',
        'The note could not be read.',
      ]),
    );
    // the search does not cover one note - the one that did not arrive
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: 'zzz' } });
    expect(await screen.findByTestId('task.worklogs.page.notes-unread')).toHaveTextContent(/: 1\.$/);
    fireEvent.change(screen.getByTestId('calm.filter.search'), { target: { value: '' } });
    fail = false;
    fireEvent.click(await screen.findByTestId('task.time.log.note.retry'));
    await waitFor(() =>
      expect(screen.getAllByTestId('task.time.log.note').map((note) => note.textContent)).toEqual([
        'already here',
        'read on the second try',
      ]),
    );
    expect(screen.queryByTestId('task.time.log.note.retry')).toBeNull();
  });

  it('says a note that could not be read as a failure, distinct from no note', async () => {
    const { t } = await world();
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, () => ({ worklogs: logs(t, 0, 2), next_before: null, time }));
    t.client.on(`GET /v1/scopes/${t.wg}/events`, () => {
      throw new HubError('unavailable', 503);
    });
    mountPage(t, 'worklogs');
    await waitFor(() =>
      expect(screen.getAllByTestId('task.time.log.note').map((note) => note.textContent)).toEqual([
        'The note could not be read.',
        'The note could not be read.',
      ]),
    );
  });

  it('shows the empty list in words', async () => {
    const { t } = await world();
    t.client.on(`GET /v1/tasks/${TASK}/worklogs`, () => ({ worklogs: [], next_before: null, time }));
    mountPage(t, 'worklogs');
    await waitFor(() =>
      expect(screen.getByTestId('task.worklogs.page.empty')).toHaveTextContent('No time is logged on this task.'),
    );
  });
});

describe('the pages of a list with a row put in while further pages are not read', () => {
  interface Row {
    readonly id: string;
    readonly state?: string;
  }
  const keyOf = (row: Row) => row.id;
  const pages: Record<string, RowsPage<Row>> = {
    first: { items: [{ id: 'a' }, { id: 'b' }], next: 'c1' },
    c1: { items: [{ id: 'c' }, { id: 'd' }], next: 'c2' },
    c2: { items: [{ id: 'e' }, { id: 'new' }], next: null },
  };
  const load = async (before: string | null) => pages[before ?? 'first']!;
  const loadOldest = async (before: string | null) => ({ ...(await load(before)), atEnd: true });
  const NEW: Row = { id: 'new', state: 'here' };
  const added = (rows: readonly Row[], atEnd: boolean) => (atEnd ? [...rows, NEW] : [NEW, ...rows]);

  it('keeps the row last while older pages come before it, and takes its place from the page that holds it', async () => {
    const { result } = renderHook(() => useOrderedPages(loadOldest, keyOf));
    const ids = () => result.current.pages.items.map(keyOf);
    await waitFor(() => expect(ids()).toEqual(['a', 'b']));
    act(() => result.current.change(added));
    expect(ids()).toEqual(['a', 'b', 'new']);
    act(() => result.current.readOn());
    await waitFor(() => expect(ids()).toEqual(['a', 'b', 'c', 'd', 'new']));
    // the last page holds the row too: it stands once, as it is here
    act(() => result.current.readOn());
    await waitFor(() => expect(ids()).toEqual(['a', 'b', 'c', 'd', 'e', 'new']));
    expect(result.current.pages.items.at(-1)).toBe(NEW);
  });

  it('keeps a row put in at the start there', async () => {
    const { result } = renderHook(() => useOrderedPages(load, keyOf));
    const ids = () => result.current.pages.items.map(keyOf);
    await waitFor(() => expect(ids()).toEqual(['a', 'b']));
    act(() => result.current.change(added));
    act(() => result.current.readOn());
    await waitFor(() => expect(ids()).toEqual(['new', 'a', 'b', 'c', 'd']));
  });
});

describe('the task of a sub-page opened directly', () => {
  it('reads the task first, says a failure with Try again, and shows the page once the task is read', async () => {
    const { t } = await world(false);
    let fail = true;
    t.client.on(`GET /v1/tasks/${TASK}`, () => {
      if (fail) throw new HubError('unavailable', 503);
      const { row } = { row: stored(t, { time }) };
      return { task: row };
    });
    t.client.on(`GET /v1/tasks/${TASK}/watchers`, () => ({ watchers: [], next_before: null, total: 0 }));
    mountPage(t, 'watchers');
    expect(screen.getByTestId('task.watchers.page.loading')).toHaveTextContent(/Loading/);
    const error = await screen.findByTestId('task.watchers.page.error');
    fail = false;
    await act(async () => fireEvent.click(within(error).getByRole('button')));
    await waitFor(() => expect(screen.getByTestId('task.watchers.page.empty')).toBeInTheDocument());
  });

  it('keeps the focus off the body while the task is read again after Try again, then gives it to the search', async () => {
    const { t } = await world(false);
    let fail = true;
    const answer = { open: null as null | (() => void) };
    t.client.on(`GET /v1/tasks/${TASK}`, async () => {
      if (fail) throw new HubError('unavailable', 503);
      await new Promise<void>((resolve) => (answer.open = resolve));
      return { task: stored(t, { time }) };
    });
    t.client.on(`GET /v1/tasks/${TASK}/watchers`, () => ({ watchers: [], next_before: null, total: 0 }));
    mountPage(t, 'watchers');
    // the page reads as before: its loading line is no control
    expect(screen.getByTestId('task.watchers.page.loading')).not.toHaveAttribute('tabindex');
    const retry = within(await screen.findByTestId('task.watchers.page.error')).getByRole('button');
    fail = false;
    act(() => retry.focus());
    fireEvent.click(retry);
    // while the task is read the line that says so holds the focus
    const loading = screen.getByTestId('task.watchers.page.loading');
    expect(loading).toHaveFocus();
    await waitFor(() => expect(answer.open).not.toBeNull());
    expect(loading).toHaveFocus();
    await act(async () => answer.open!());
    await waitFor(() => expect(screen.getByRole('searchbox')).toHaveFocus());
  });

  it("keeps this task's failed read when a late failure of another task's read arrives", async () => {
    const { t } = await world(false);
    const other = '0190f000-0000-7000-8000-0000000000f2';
    const late = { fail: null as null | (() => void) };
    t.client.on(`GET /v1/tasks/${other}`, async () => {
      await new Promise<void>((resolve) => (late.fail = resolve));
      throw new HubError('forbidden', 403);
    });
    t.client.on(`GET /v1/tasks/${TASK}`, () => {
      throw new HubError('unavailable', 503);
    });
    const router = createMemoryRouter([{ path: '/o/:org/t/:task/watchers', element: <WatchersScreen /> }], {
      initialEntries: [`/o/${t.org}/t/${other}/watchers`],
    });
    render(
      <AppEnvProvider value={{ app: t.app, credentials: {} as never, origin: 'https://agent.test' }}>
        <I18nProvider value={createI18n('en')}>
          <RouterProvider router={router} />
        </I18nProvider>
      </AppEnvProvider>,
    );
    await waitFor(() => expect(late.fail).not.toBeNull());
    // the address names this task: its own read fails
    await act(async () => router.navigate(`/o/${t.org}/t/${TASK}/watchers`));
    const error = await screen.findByTestId('task.watchers.page.error');
    expect(error).toHaveTextContent('Service unavailable');
    // the other task's read fails late: this task's failure stays as it is, never replaced or lost
    await act(async () => late.fail!());
    expect(screen.getByTestId('task.watchers.page.error')).toBe(error);
    expect(error).toHaveTextContent('Service unavailable');
    expect(screen.queryByTestId('task.watchers.page.loading')).toBeNull();
  });

  it("forgets a failed read of one task when the address names another, and reads that task's own", async () => {
    const { t } = await world(false);
    const other = '0190f000-0000-7000-8000-0000000000f2';
    t.client.on(`GET /v1/tasks/${other}`, () => {
      throw new HubError('unavailable', 503);
    });
    const held = { open: null as null | (() => void) };
    t.client.on(`GET /v1/tasks/${TASK}`, async () => {
      await new Promise<void>((resolve) => (held.open = resolve));
      return { task: stored(t, { time }) };
    });
    t.client.on(`GET /v1/tasks/${TASK}/watchers`, () => ({ watchers: [], next_before: null, total: 0 }));
    const router = createMemoryRouter([{ path: '/o/:org/t/:task/watchers', element: <WatchersScreen /> }], {
      initialEntries: [`/o/${t.org}/t/${other}/watchers`],
    });
    render(
      <AppEnvProvider value={{ app: t.app, credentials: {} as never, origin: 'https://agent.test' }}>
        <I18nProvider value={createI18n('en')}>
          <RouterProvider router={router} />
        </I18nProvider>
      </AppEnvProvider>,
    );
    await screen.findByTestId('task.watchers.page.error');
    // another task: its own read, said as loading - never the failure of the task before
    await act(async () => router.navigate(`/o/${t.org}/t/${TASK}/watchers`));
    expect(screen.queryByTestId('task.watchers.page.error')).toBeNull();
    expect(screen.getByTestId('task.watchers.page.loading')).toBeInTheDocument();
    await waitFor(() => expect(held.open).not.toBeNull());
    await act(async () => held.open!());
    await waitFor(() => expect(screen.getByTestId('task.watchers.page.empty')).toBeInTheDocument());
  });

  it('drops the retries of one task and the focus they wait to give when the address names another', async () => {
    const { t } = await world(false);
    const other = '0190f000-0000-7000-8000-0000000000f2';
    let fail = true;
    t.client.on(`GET /v1/tasks/${other}`, async () => {
      if (fail) throw new HubError('unavailable', 503);
      // the other task's second read never ends: its Try again still waits to give the focus
      await new Promise<void>(() => undefined);
    });
    const held = { open: null as null | (() => void) };
    t.client.on(`GET /v1/tasks/${TASK}`, async () => {
      await new Promise<void>((resolve) => (held.open = resolve));
      return { task: stored(t, { time }) };
    });
    t.client.on(`GET /v1/tasks/${TASK}/watchers`, () => ({ watchers: [], next_before: null, total: 0 }));
    const router = createMemoryRouter([{ path: '/o/:org/t/:task/watchers', element: <WatchersScreen /> }], {
      initialEntries: [`/o/${t.org}/t/${other}/watchers`],
    });
    render(
      <AppEnvProvider value={{ app: t.app, credentials: {} as never, origin: 'https://agent.test' }}>
        <I18nProvider value={createI18n('en')}>
          <RouterProvider router={router} />
        </I18nProvider>
      </AppEnvProvider>,
    );
    const retry = within(await screen.findByTestId('task.watchers.page.error')).getByRole('button');
    fail = false;
    act(() => retry.focus());
    fireEvent.click(retry);
    expect(screen.getByTestId('task.watchers.page.loading')).toHaveFocus();
    // another task: its loading line reads as before, no control, and nothing of the other task's retry moves the focus
    await act(async () => router.navigate(`/o/${t.org}/t/${TASK}/watchers`));
    expect(screen.getByTestId('task.watchers.page.loading')).not.toHaveAttribute('tabindex');
    await waitFor(() => expect(held.open).not.toBeNull());
    act(() => (document.activeElement as HTMLElement | null)?.blur());
    await act(async () => held.open!());
    await waitFor(() => expect(screen.getByTestId('task.watchers.page.empty')).toBeInTheDocument());
    expect(screen.getByRole('searchbox')).not.toHaveFocus();
  });
});
