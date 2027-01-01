// U-WEB-ui-tasks (06-web.md section 12.4): every view of the tasks that shows them in another order than the hub sends
// them, sorted in the browser or in groups, names the hub's order to the shared list. The focus that waits at the end
// for a page goes to the task of that page, and not to one that came in live meanwhile. And another order of the table
// is read from its first row on.
import { act, render, screen, waitFor } from '@testing-library/react';
import type { ReactElement } from 'react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { UTC_ZONE } from '../../src/core/query/days';
import { putTasks, type TaskRow } from '../../src/core/store/slices/tasks';
import { DEFAULT_CONFIG, type TableConfig } from '../../src/core/tasks/table';
import { I18nProvider } from '../../src/ui/i18n';
import type { GroupProps } from '../../src/ui/screens/tasks/Grouping';
import { TableView } from '../../src/ui/screens/tasks/TableView';
import { TaskTable } from '../../src/ui/screens/tasks/TaskTable';
import { NO_FILTERS } from '../../src/ui/screens/tasks/TicketFilters';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { record } from '../core/attention/rows';
import { taskRow, type TaskWorld, taskWorld } from '../core/tasks/world';
import { appStandIn } from './app-stand-in';
import { readOn } from './reach';

const at = (minute: number) => `2026-11-21T12:${String(minute).padStart(2, '0')}:00.000Z`;
const nothing = () => undefined;
const GROUP: GroupProps = { by: 'urgency', collapsed: [], name: (key) => key, onToggle: nothing };
const BY_NUMBER: TableConfig = { ...DEFAULT_CONFIG, sort: { column: 'number', direction: 'asc' } };

function tasks(t: TaskWorld, props: { readonly layout: 'list' | 'board'; readonly group?: GroupProps }): ReactElement {
  const query = {
    where: null,
    order: [{ field: 'number', dir: 'asc' }] as const,
    reader: { user: t.me.id, now: 0, zone: UTC_ZONE },
  };
  return <TaskTable org={t.org} wgs={[t.wg]} state={null} empty={null} query={query} {...props} />;
}

function table(t: TaskWorld, config: TableConfig, group: GroupProps | null = null): ReactElement {
  return (
    <TableView
      org={t.org}
      orgs={[t.org]}
      wgs={[t.wg]}
      listKey={null}
      search=""
      onSearch={nothing}
      workgroupFilter={[]}
      onWorkgroupFilter={nothing}
      workgroupOptions={[{ id: t.wg, label: 'Default' }]}
      githubOrg=""
      githubRepo=""
      labelFilter={[]}
      onLabelFilter={nothing}
      config={config}
      onConfig={nothing}
      tickets={NO_FILTERS}
      onTickets={nothing}
      fields={[]}
      labels={new Map()}
      group={group}
      empty={null}
    />
  );
}

async function world() {
  const t = await taskWorld();
  for (const scope of [t.org, t.wg]) {
    t.client.on(`GET /v1/scopes/${scope}/events`, () => ({ events: [], next_before: null }));
  }
  const app = appStandIn({ store: t.store, tasks: t.context });
  const shell = (view: ReactElement) => (
    <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={createI18n('en')}>
        <MemoryRouter>{view}</MemoryRouter>
      </I18nProvider>
    </AppEnvProvider>
  );
  return { t, shell };
}

describe('the focus that waits for a page of the tasks', () => {
  it.each([
    { view: 'the list, sorted by a query', list: 'tasks.list', show: (t: TaskWorld) => tasks(t, { layout: 'list' }) },
    {
      view: 'the board, sorted by a query',
      list: 'tasks.board.window',
      show: (t: TaskWorld) => tasks(t, { layout: 'board' }),
    },
    {
      view: 'the list in groups',
      list: 'tasks.groups.rows',
      show: (t: TaskWorld) => tasks(t, { layout: 'list', group: GROUP }),
    },
    { view: 'the table, sorted in the browser', list: 'table.rows', show: (t: TaskWorld) => table(t, BY_NUMBER) },
    { view: 'the table in groups', list: 'table.rows', show: (t: TaskWorld) => table(t, DEFAULT_CONFIG, GROUP) },
  ])('goes to the task of the page, not to a live one: $view', async ({ list, show }) => {
    const { t, shell } = await world();
    const row = (task_id: string, number: number, urgency: string, minute: number) =>
      taskRow(t, {
        task_id,
        number,
        urgency,
        last_activity_at: at(minute),
        attention: record(task_id, { overview: 'working', situation: 'working', work_state: 'working' }),
      }) as TaskRow;
    // by number and by urgency: the one of the page, the known one, the live one; for the hub the other way round
    const known = row('known', 2, 'high', 30);
    const live = row('live', 3, 'low', 40);
    const page = row('page', 1, 'urgent', 10);
    let answer: (value: unknown) => void = nothing;
    t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, (_body, target) => {
      const before = new URLSearchParams(target.split('?')[1]).get('before');
      return before === null
        ? { tasks: [known], next_before: 'c1' }
        : new Promise((resolve) => {
            answer = resolve;
          });
    });
    render(shell(show(t)));
    const shown = () =>
      [...screen.getByTestId(list).querySelectorAll<HTMLElement>('[data-key]')].map((one) =>
        one.dataset.key!.split('|').at(-1),
      );
    await waitFor(() => expect(shown()).toEqual(['known']));
    const end = () => screen.getByTestId(`${list}.older`);
    await act(async () => end().focus());
    await act(async () => {
      t.store.update('attention', (state) => ({
        ...state,
        rows: { ...state.rows, live: record('live', { situation: 'working', work_state: 'working' }) },
      }));
      putTasks(t.store, [live]);
    });
    expect(shown()).toEqual(['known', 'live']);
    expect(end()).toHaveFocus();
    await act(async () => answer({ tasks: [page], next_before: null }));
    expect(shown()).toEqual(['page', 'known', 'live']);
    expect(document.activeElement!.closest<HTMLElement>('[data-key]')!.dataset.key).toMatch(/^(.*\|)?page$/);
  });
});

it('shows the table in another order from its first row on', async () => {
  const { t, shell } = await world();
  // from the oldest activity on t020 comes first, which the window of the reader who scrolled does not hold
  const place = (index: number) => (index + 230) % 250;
  const all = Array.from({ length: 250 }, (_, index) =>
    taskRow(t, {
      task_id: `t${String(index).padStart(3, '0')}`,
      number: index,
      last_activity_at: new Date(Date.UTC(2026, 10, 21, 12) + place(index) * 60_000).toISOString(),
    }),
  );
  t.client.on(`GET /v1/workgroups/${t.wg}/tasks`, () => ({ tasks: all, next_before: null }));
  const view = render(shell(table(t, BY_NUMBER)));
  const first = () => screen.getAllByTestId('table.row')[0]!.dataset.task;
  await waitFor(() => expect(first()).toBe('t000'));
  while (first() === 't000') readOn('table.rows');
  view.rerender(shell(table(t, { ...BY_NUMBER, sort: { column: 'activity', direction: 'asc' } })));
  expect(first()).toBe('t020');
});
