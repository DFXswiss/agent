// U-WEB-hub-table (ADR-906 section 6, invariant 7; WM-25a): the task overview's table while the hub has work management
// on sends its ranges over values the hub holds - the number, the creation and the last activity - as clauses of the
// hub part of a query, joined with the query field, and shows the hub's rows without a second filter; its sorts stay
// the browser's (no order for the hub, hub-call-inventory V16); while the switch is off it works as before.
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import { browserZone } from '../../src/core/work/zone';
import { setConfig } from '../../src/core/store/slices/config';
import { type EventEntry, putEvents } from '../../src/core/store/slices/events';
import type { TaskRow } from '../../src/core/store/slices/tasks';
import { WORK_MANAGEMENT } from '../../src/core/work/features';
import { I18nProvider } from '../../src/ui/i18n';
import { PROVIDER_FUTURE, ROUTER_FUTURE } from '../../src/ui/router';
import { OverviewScreen } from '../../src/ui/screens/tasks/OverviewScreen';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { CONFIG } from '../core/account/hub';
import { taskRow, type TaskWorld, taskWorld } from '../core/tasks/world';
import { appStandIn } from './app-stand-in';

const A = '0190f000-0000-7000-8000-00000000000a';
const B = '0190f000-0000-7000-8000-00000000000b';
const C = '0190f000-0000-7000-8000-00000000000c';

afterEach(cleanup);

/** The browser reports `zone` as its time zone (`Intl`) until the returned spy is restored. */
function reportingZone(zone: string) {
  const original = Intl.DateTimeFormat.prototype.resolvedOptions;
  return vi.spyOn(Intl.DateTimeFormat.prototype, 'resolvedOptions').mockImplementation(function (
    this: Intl.DateTimeFormat,
  ) {
    return { ...original.call(this), timeZone: zone };
  });
}

let seq = 100;
function event(t: TaskWorld, scope: string, header: Record<string, unknown>, body: unknown): EventEntry {
  seq += 1;
  return {
    org: t.org,
    scopeId: scope,
    scopeSeq: seq,
    receivedAt: null,
    event: {},
    status: 'verified',
    code: null,
    header: { id: `${scope}-${seq}`, ts: '2026-11-21T12:00:00.000Z', author: t.me.id, ...header },
    body,
  };
}

/** Ada's org with three tasks; the hub answers them in the order its query names (by number), or by activity. */
async function world(on: boolean) {
  const t = await taskWorld();
  t.store.update('me', (me) => ({
    ...me,
    profile: { orgs: [{ org_id: t.org, role: 'admin', private: true, default_wg: t.wg }] },
  }));
  setConfig(t.store, { ...CONFIG, features: { [WORK_MANAGEMENT]: on } } as never);
  const rows = [
    taskRow(t, {
      task_id: A,
      number: 1,
      status: 'todo',
      main_session_id: null,
      last_activity_at: '2026-12-20T08:00:00.000Z',
    }),
    taskRow(t, {
      task_id: B,
      number: 2,
      status: 'todo',
      main_session_id: null,
      last_activity_at: '2026-12-22T08:00:00.000Z',
    }),
    taskRow(t, {
      task_id: C,
      number: 3,
      status: 'todo',
      main_session_id: null,
      last_activity_at: '2026-12-21T08:00:00.000Z',
    }),
  ] as TaskRow[];
  putEvents(t.store, t.org, [
    event(t, t.org, { kind: 'org.profile' }, { name: 'Acme' }),
    event(t, t.org, { kind: 'wg.profile', wg: t.wg }, { name: 'Default' }),
    event(t, t.org, { kind: 'member.profile', ref: t.me.id }, { display_name: 'Ada' }),
  ]);
  putEvents(t.store, t.wg, [
    event(t, t.wg, { kind: 'task.meta', task: A }, { title: 'One' }),
    event(t, t.wg, { kind: 'task.meta', task: B }, { title: 'Two' }),
    event(t, t.wg, { kind: 'task.meta', task: C }, { title: 'Three' }),
  ]);
  t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, (_body, target) => {
    const query = new URL(`https://hub${target}`).searchParams.get('query');
    const tree = query === null ? {} : (JSON.parse(query) as { order?: { field: string; dir: string }[] });
    const order = tree.order?.[0];
    const sorted = [...rows];
    if (order?.field === 'number')
      sorted.sort((a, b) => (order.dir === 'asc' ? 1 : -1) * ((a.number ?? 0) - (b.number ?? 0)));
    else sorted.sort((a, b) => b.last_activity_at.localeCompare(a.last_activity_at));
    return { tasks: sorted, next_before: null };
  });
  t.client.on(`GET /v1/orgs/${t.org}/tasks/counts`, () => ({
    by_status: { todo: 3, inProgress: 0, completed: 0 },
    by_urgency: { low: 0, normal: 3, high: 0, urgent: 0 },
    by_overview: { working: 0, waiting: 0, no_agent: 3 },
    total: 3,
  }));
  t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null }));
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null }));
  return t;
}

function mount(t: TaskWorld, search = '') {
  const router = createMemoryRouter([{ path: '/o/:org/tasks/all', element: <OverviewScreen /> }], {
    initialEntries: [`/o/${t.org}/tasks/all${search}`],
    future: ROUTER_FUTURE,
  });
  const app = appStandIn({ store: t.store, tasks: t.context });
  render(
    <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n('en')}>
        <RouterProvider router={router} future={PROVIDER_FUTURE} />
      </I18nProvider>
    </AppEnvProvider>,
  );
}

/** The hub query of the newest list request (null: none). */
const lastQuery = (t: TaskWorld): unknown => {
  const target = t.client.of(`GET /v1/workgroups/${t.wg}/tasks`).at(-1)!.target;
  const query = new URL(`https://hub${target}`).searchParams.get('query');
  return query === null ? null : JSON.parse(query);
};
const numbers = () => screen.queryAllByTestId('table.row').map((row) => row.getAttribute('data-task'));
const header = (name: string) =>
  screen.getAllByTestId('table.header').find((item) => item.textContent?.includes(name))!;

async function table() {
  await waitFor(() => expect(screen.getByTestId('tasks.mode.table')).toBeInTheDocument());
  fireEvent.click(screen.getByTestId('tasks.mode.table'));
  await waitFor(() => expect(numbers()).toHaveLength(3));
}

describe('the table with the hub ranges (WM-25a)', () => {
  it('keeps every sort of the table in the browser: the hub gets no order', async () => {
    const t = await world(true);
    mount(t);
    await table();
    // by the latest activity at first, as before
    expect(numbers()).toEqual([B, C, A]);
    fireEvent.click(within(header('#')).getByTestId('table.sort'));
    await waitFor(() => expect(numbers()).toEqual([A, B, C]));
    expect(lastQuery(t)).toBeNull();
  });

  it('joins the range with the query field, and the query keeps its order over the loaded rows', async () => {
    const t = await world(true);
    mount(t, '#query=status%20%3D%20todo%20ORDER%20BY%20title%20ASC');
    await table();
    // the query's order of the titles over the loaded rows: One, Three, Two
    await waitFor(() => expect(numbers()).toEqual([A, C, B]));
    fireEvent.change(screen.getByTestId('table.filter.number.min'), { target: { value: '2' } });
    await waitFor(() =>
      expect(lastQuery(t)).toEqual({
        where: {
          and: [
            { field: 'status', op: '=', value: 'todo' },
            { field: 'number', op: '>=', value: 2 },
          ],
        },
      }),
    );
    await waitFor(() => expect(numbers()).toEqual([A, C, B]));
  });

  it('sends the range of the number as clauses, which the browser then applies no more', async () => {
    const t = await world(true);
    mount(t);
    await table();
    fireEvent.change(screen.getByTestId('table.filter.number.min'), { target: { value: '2' } });
    await waitFor(() => expect(lastQuery(t)).toEqual({ where: { field: 'number', op: '>=', value: 2 } }));
    // the hub's answer (here every row) is what the table shows: no second filter in the browser
    expect(numbers()).toHaveLength(3);
    fireEvent.change(screen.getByTestId('table.filter.number.max'), { target: { value: '3' } });
    await waitFor(() =>
      expect(lastQuery(t)).toEqual({
        where: {
          and: [
            { field: 'number', op: '>=', value: 2 },
            { field: 'number', op: '<=', value: 3 },
          ],
        },
      }),
    );
  });

  it('marks a day the hub does not take and sends no clause of it, so the list and the counters are read', async () => {
    const t = await world(true);
    mount(t);
    await table();
    fireEvent.change(screen.getByTestId('table.filter.activity.min'), { target: { value: '1800-01-01' } });
    expect(await screen.findByTestId('table.filter.activity.invalid')).toHaveAttribute('data-problem', 'min');
    expect(lastQuery(t)).toBeNull();
    // the range narrows nothing: every row stays
    expect(numbers()).toHaveLength(3);
    fireEvent.change(screen.getByTestId('table.filter.activity.min'), { target: { value: '1900-01-01' } });
    await waitFor(() => expect(lastQuery(t)).toEqual({ where: { field: 'updated', op: '>=', value: '1900-01-01' } }));
    expect(screen.queryByTestId('table.filter.activity.invalid')).toBeNull();
  });

  it('sends no clause for the years a date input reports while a year is typed', async () => {
    const t = await world(true);
    mount(t);
    await table();
    for (const day of ['0002-12-23', '0020-12-23', '0202-12-23']) {
      fireEvent.change(screen.getByTestId('table.filter.activity.min'), { target: { value: day } });
      expect(await screen.findByTestId('table.filter.activity.invalid')).toHaveAttribute('data-problem', 'min');
    }
    fireEvent.change(screen.getByTestId('table.filter.activity.min'), { target: { value: '2026-12-21' } });
    await waitFor(() => expect(lastQuery(t)).toEqual({ where: { field: 'updated', op: '>=', value: '2026-12-21' } }));
    // the list and the counters: only the complete day ever reached the hub
    const sent = [
      ...t.client.of(`GET /v1/workgroups/${t.wg}/tasks`),
      ...t.client.of(`GET /v1/orgs/${t.org}/tasks/counts`),
    ].map((call) => new URL(`https://hub${call.target}`).searchParams.get('query'));
    expect(sent.filter((query) => query !== null && query.includes('updated'))).toEqual(
      sent.filter((query) => query !== null && query.includes('2026-12-21')),
    );
  });

  it('opens a link with a day the hub does not take with its rows and the marked problem', async () => {
    const t = await world(true);
    mount(t, '?f.activity=1800-01-01..');
    await table();
    expect(screen.getByTestId('table.filter.activity.invalid')).toHaveAttribute('data-problem', 'min');
    expect(numbers()).toHaveLength(3);
    expect(lastQuery(t)).toBeNull();
  });

  it('keeps a day range in the browser while the browser reports a zone the hub does not take, the number at the hub', async () => {
    const zone = reportingZone('CET');
    try {
      const t = await world(true);
      mount(t);
      await table();
      fireEvent.change(screen.getByTestId('table.filter.activity.min'), { target: { value: '2026-12-21' } });
      // the browser's own day of each row: B and C
      await waitFor(() => expect(numbers()).toEqual([B, C]));
      expect(lastQuery(t)).toBeNull();
      // a year the browser applies is any calendar day, as with the switch off
      fireEvent.change(screen.getByTestId('table.filter.activity.min'), { target: { value: '1800-01-01' } });
      await waitFor(() => expect(numbers()).toHaveLength(3));
      expect(screen.queryByTestId('table.filter.activity.invalid')).toBeNull();
      fireEvent.change(screen.getByTestId('table.filter.number.min'), { target: { value: '2' } });
      await waitFor(() => expect(lastQuery(t)).toEqual({ where: { field: 'number', op: '>=', value: 2 } }));
    } finally {
      zone.mockRestore();
    }
  });

  it('sends a day range with the zone of the browser, and keeps it in the browser once the hub refused that zone', async () => {
    const t = await world(true);
    mount(t);
    await table();
    fireEvent.change(screen.getByTestId('table.filter.activity.min'), { target: { value: '2026-12-21' } });
    await waitFor(() => expect(lastQuery(t)).toEqual({ where: { field: 'updated', op: '>=', value: '2026-12-21' } }));
    const target = t.client.of(`GET /v1/workgroups/${t.wg}/tasks`).at(-1)!.target;
    expect(new URL(`https://hub${target}`).searchParams.get('tz')).toBe(browserZone());
    cleanup();
    const zone = reportingZone('Asia/Calcutta');
    try {
      const u = await world(true);
      const answer = u.client.routes.get(`GET /v1/workgroups/${u.wg}/tasks`)!;
      u.client.on(`GET /v1/workgroups/${u.wg}/tasks`, (body, path) => {
        if (path.includes('tz=Asia')) throw new HubError('request_invalid', 400, { pointers: ['/tz'] });
        return answer(body, path);
      });
      mount(u);
      await table();
      fireEvent.change(screen.getByTestId('table.filter.activity.min'), { target: { value: '2026-12-21' } });
      // the hub refused the zone: the day range is the browser's, by the browser's own day
      await waitFor(() => expect(lastQuery(u)).toBeNull());
      await waitFor(() => expect(numbers()).toEqual([B, C]));
    } finally {
      zone.mockRestore();
    }
  });

  it('keeps a number range in the browser when only open tasks and a long query leave no room for its clauses', async () => {
    const t = await world(true);
    const text = Array.from({ length: 48 }, (_, index) => `number != ${index + 100}`).join(' AND ');
    mount(t, `?open=1#query=${encodeURIComponent(text)}`);
    await table();
    const leaves = () => {
      const tree = lastQuery(t) as { where: { and: unknown[] } } | null;
      return tree === null ? 0 : tree.where.and.length;
    };
    // the open clause and the 48 of the query
    await waitFor(() => expect(leaves()).toBe(49));
    fireEvent.change(screen.getByTestId('table.filter.number.min'), { target: { value: '2' } });
    fireEvent.change(screen.getByTestId('table.filter.number.max'), { target: { value: '3' } });
    // 51 clauses would be refused: the range is the browser's, every request within the hub's 50
    await waitFor(() => expect(numbers()).toEqual([B, C]));
    const sent = [
      ...t.client.of(`GET /v1/workgroups/${t.wg}/tasks`),
      ...t.client.of(`GET /v1/orgs/${t.org}/tasks/counts`),
    ].map((call) => new URL(`https://hub${call.target}`).searchParams.get('query'));
    for (const query of sent) {
      if (query !== null)
        expect((JSON.parse(query) as { where: { and: unknown[] } }).where.and.length).toBeLessThan(51);
    }
    expect(leaves()).toBe(49);
  });

  it('works as before while the hub has work management off', async () => {
    const t = await world(false);
    mount(t);
    await table();
    fireEvent.click(within(header('#')).getByTestId('table.sort'));
    await waitFor(() => expect(numbers()).toEqual([A, B, C]));
    fireEvent.change(screen.getByTestId('table.filter.number.min'), { target: { value: '2' } });
    await waitFor(() => expect(numbers()).toEqual([B, C]));
    expect(t.client.of(`GET /v1/workgroups/${t.wg}/tasks`).every((call) => !call.target.includes('query='))).toBe(true);
    // a day of any year is taken as before: no mark
    fireEvent.change(screen.getByTestId('table.filter.activity.max'), { target: { value: '9999-12-31' } });
    await waitFor(() => expect(numbers()).toEqual([B, C]));
    expect(screen.queryByTestId('table.filter.activity.invalid')).toBeNull();
  });
});
