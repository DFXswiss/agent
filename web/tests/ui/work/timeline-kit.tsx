// Shared set-up of the tests of the timeline of a topic (WM-22): a world with three epics of the topic `TOPIC` - E1 with
// its own dates and two children, E2 whose span comes from its children, E3 without dates -, a `blocks` link from E1 to
// E2, the hub's answer of a page of the timeline, and the timeline and its full list mounted below a topic shell that
// hands the open topic to the view as the app's shell does (`TopicShell.tsx`).
import { render, screen } from '@testing-library/react';
import { createMemoryRouter, Outlet, RouterProvider, useLocation } from 'react-router-dom';
import { createI18n, type Locale } from '../../../src/core/i18n';
import { putTasks, type TaskRow } from '../../../src/core/store/slices/tasks';
import { I18nProvider } from '../../../src/ui/i18n';
import { AppEnvProvider } from '../../../src/ui/shell/context';
import { TimelineAllScreen } from '../../../src/ui/screens/timeline/TimelineAllScreen';
import { TimelineScreen } from '../../../src/ui/screens/timeline/TimelineScreen';
import type { TopicViewContext } from '../../../src/ui/screens/topics/context';
import { TOPIC } from '../../core/work/fixtures';
import { taskRow } from '../../core/tasks/world';
import { named, titled } from '../task-page/kit';
import { workWorld, type WorkWorld } from './world';

export const E1 = '0190f000-0000-7000-8000-00000000e0e1';
export const E2 = '0190f000-0000-7000-8000-00000000e0e2';
export const E3 = '0190f000-0000-7000-8000-00000000e0e3';
export const C1 = '0190f000-0000-7000-8000-00000000c0c1';
export const C2 = '0190f000-0000-7000-8000-00000000c0c2';

/** The hub's window of a read without a period: the 91 days from the reader's day, 2026-12-23. */
export const TODAY = '2026-12-23';
export const WINDOW = { from: TODAY, to: '2027-03-23' };

export type Spans = Record<string, { start: string; due: string; from_children: boolean } | null>;

/** A task of the world, its title read. */
export function task(t: WorkWorld, id: string, fields: Record<string, unknown>, title: string): TaskRow {
  const row = taskRow(t, { task_id: id, topic_id: TOPIC, ...fields }) as TaskRow;
  putTasks(t.store, [row]);
  titled(t, id, title);
  return row;
}

export interface TimelineWorld {
  readonly t: WorkWorld;
  readonly rows: Record<string, TaskRow>;
  /** The spans the hub answers (a test changes them as the hub would after a write). */
  readonly spans: Spans;
  readonly readers: Record<string, Record<string, unknown>>;
  links: Record<string, unknown>[];
  /** The rows of the epics' page and of each epic's children, in the hub's order. */
  readonly pages: Record<string, string[]>;
  /** The number of all rows of a page (the IDs answered unless a test names more). */
  readonly totals: Record<string, number>;
}

/** The world and the hub's answers of the timeline (module comment). */
export async function timelineWorld(on: boolean | null = true): Promise<TimelineWorld> {
  const t = await workWorld(on);
  named(t);
  const key = (number: number) => ({ number, key: { topic_id: TOPIC, number } });
  const rows: Record<string, TaskRow> = {
    [E1]: task(t, E1, { issue_type: 'epic', ...key(21), start_date: '2027-01-04', due_date: '2027-01-31' }, 'Checkout'),
    [E2]: task(t, E2, { issue_type: 'epic', ...key(22) }, 'Onboarding'),
    [E3]: task(t, E3, { issue_type: 'epic', ...key(23) }, 'Reports'),
    [C1]: task(t, C1, { issue_type: 'story', ...key(24), parent_id: E1, due_date: '2027-01-15' }, 'Card form'),
    [C2]: task(t, C2, { issue_type: 'story', ...key(25), parent_id: E1 }, 'Receipt'),
  };
  const world: TimelineWorld = {
    t,
    rows,
    spans: {
      [E1]: { start: '2027-01-04', due: '2027-01-31', from_children: false },
      [E2]: { start: '2027-02-01', due: '2027-02-28', from_children: true },
      [E3]: null,
      [C1]: { start: '2027-01-15', due: '2027-01-15', from_children: false },
      [C2]: null,
    },
    readers: {
      [E1]: { task_id: E1, overdue: false, children: { total: 2, todo: 2, inProgress: 0, completed: 0 } },
      [E2]: { task_id: E2, overdue: true },
      [E3]: { task_id: E3, overdue: false },
      [C1]: { task_id: C1, overdue: false },
      [C2]: { task_id: C2, overdue: false },
    },
    links: [{ link_id: 'l1', from_task_id: E1, to_task_id: E2, late: false }],
    pages: { '': [E1, E2, E3], [E1]: [C1, C2] },
    totals: {},
  };
  t.client.on(`GET /v1/orgs/${t.org}/topics/${TOPIC}/timeline`, (_body, target) => timelineAnswer(world, target));
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_before: null, head: 0 }));
  t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null, head: 0 }));
  return world;
}

/** The hub's answer of a read (`target`): the page of the epics or of an epic's children, in pages of `limit`. */
export function timelineAnswer(world: TimelineWorld, target: string): Record<string, unknown> {
  const params = new URLSearchParams(target.split('?')[1] ?? '');
  const ids = world.pages[params.get('parent') ?? ''] ?? [];
  const limit = Number(params.get('limit') ?? '50');
  const at = Number(params.get('cursor') ?? '0');
  const shown = ids.slice(at, at + limit);
  const next = at + limit < ids.length ? String(at + limit) : null;
  const from = params.get('from') ?? WINDOW.from;
  const to = params.get('to') ?? WINDOW.to;
  return {
    rows: shown.map((id) => ({
      task: world.t.store.getState().tasks.tasks[id] ?? world.rows[id],
      span: world.spans[id] ?? null,
    })),
    readers: shown.flatMap((id) => (world.readers[id] === undefined ? [] : [world.readers[id]])),
    links: world.links.filter(
      (link) => shown.includes(link.from_task_id as string) && shown.includes(link.to_task_id as string),
    ),
    summary: { epics_open: 3, due_in_window: 1, late_links: world.links.filter((link) => link.late).length },
    window: { from, to },
    next_cursor: next,
    total: world.totals[params.get('parent') ?? ''] ?? ids.length,
  };
}

/** The topic shell of the tests: as `TopicShell` of the app it starts anew for another organization or topic (its
 *  `key`), so the view below it is mounted anew; `keyed` false leaves the key out, for the tests of the screens' own
 *  second guard, which does not rely on the shell. */
function Shell({ keyed }: { readonly keyed: boolean }) {
  const location = useLocation();
  const org = location.pathname.split('/')[2]!;
  const topic = location.pathname.split('/')[4]!;
  return keyed ? <ShellPage key={`${org} ${topic}`} org={org} topic={topic} /> : <ShellPage org={org} topic={topic} />;
}

function ShellPage({ org, topic }: { readonly org: string; readonly topic: string }) {
  const location = useLocation();
  // the topic of the address, as the shell finds it (`TopicShell.tsx`): `TOPIC` is "Payments", any other "Onboarding"
  const context: TopicViewContext = {
    org,
    topic,
    name: topic === TOPIC ? 'Payments' : 'Onboarding',
    prefix: 'SEC',
  };
  return (
    <>
      <output hidden data-testid="timeline.address">
        {location.pathname}
        {location.search}
      </output>
      <Outlet context={context} />
    </>
  );
}

/** The address the router is at, with its search. */
export const address = (): string => screen.getByTestId('timeline.address').textContent;

/** The timeline (or its full list) at `path` below the topic shell; `shellKeyed` false: below a shell without the key
 *  of `TopicShell` (the tests of the screens' second guard). */
export function mountTimeline(t: WorkWorld, path: string, locale: Locale = 'en', shellKeyed = true) {
  const router = createMemoryRouter(
    [
      {
        path: '/o/:org/topics/:topic',
        element: <Shell keyed={shellKeyed} />,
        children: [
          { path: 'timeline', element: <TimelineScreen /> },
          { path: 'timeline/all', element: <TimelineAllScreen /> },
        ],
      },
      { path: '/o/:org/t/:task', element: <p data-testid="task.page" /> },
    ],
    { initialEntries: [path] },
  );
  const view = render(
    <I18nProvider value={createI18n(locale)}>
      <AppEnvProvider value={{ app: t.app, credentials: {} as never, origin: 'https://agent.test' }}>
        <RouterProvider router={router} />
      </AppEnvProvider>
    </I18nProvider>,
  );
  return { ...view, router };
}

/** The path of the timeline of `TOPIC` in the world's organization. */
export const timelinePath = (t: WorkWorld, rest = ''): string => `/o/${t.org}/topics/${TOPIC}/timeline${rest}`;
