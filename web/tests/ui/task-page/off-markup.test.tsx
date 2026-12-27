// U-WEB-task-page-off (ADR-906 section 12, invariant 11; work package WM-08): while the hub has work management off -
// and for a hub from before the switch - the task page renders exactly as before, compared as markup, not as pixels.
// The files `off-*.txt` and `older-*.txt` are the references: written once on the base of the package (develop before
// WM-08, 1ae552d4) by this test with the same world, in an earlier form that let vitest write a file it did not find
// (`toMatchFileSnapshot` into an empty directory), and committed as they came. The DFX Work design (06-web.md section
// 12.3a) re-recorded them with this same world: first for its class attributes only, then for the design's task page
// (pull request #1608; cards with their heads, the tab Details in two columns, the other tabs without the fields
// panel, which stands on the tab Details only, and the head reduced to the title, its sub-line and the state, the parts
// of the agent moved into the card "Agent"), by a temporary copy of this test that wrote them and was removed again; no
// request of work management was added. The same pull request then removed by hand the one number beside the title of
// the card "Sessions" from `off-sessions.txt` and `older-sessions.txt` (rule E-58: the hub lists at most 100 sessions of
// a task), and nothing else. That copy ran in the time zone Europe/Zurich, so the exact times in the `title` of the two
// times of the tab Details were an hour later than in UTC, where CI runs; the release suites of staging 5067207e
// found it, and the six times were set by hand to UTC, the time zone `vitest.config.ts` now pins, and nothing else.
// Pull request #2820 moved the tooltip of the GitHub account behind an (i) beside its title: in the three files of the tab
// Details the `title` of the value was removed and the button added by hand, and nothing else.
// The test now only reads them: no
// run, also none with `vitest -u`, can write them again, so a change of the markup fails and never updates its
// reference.
// The package must leave the markup byte for byte as it is - React's generated IDs included, so a part that only calls
// a hook while the switch is off shows up as well. The task carries the work fields a hub with the switch on would
// send, so a part that looks at them while the switch is off shows up here as well, and nothing of work management is
// requested.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { cleanup, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { putEvents } from '../../../src/core/store/slices/events';
import type { TaskRow } from '../../../src/core/store/slices/tasks';
import { TaskScreen } from '../../../src/ui/screens/task/TaskScreen';
import { setSwitch, TOPIC } from '../../core/work/fixtures';
import { taskRow, taskWorld } from '../../core/tasks/world';
import { mount, TASK, verified } from '../chat-world';
import { names } from '../org-world';

const NOW = new Date('2026-11-22T12:00:00.000Z');

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

/** The task page of a task with a title, a description, a person and the work fields, on `tab`. */
async function page(on: false | null, tab: string, writer = true) {
  vi.useFakeTimers({ toFake: ['Date'] });
  vi.setSystemTime(NOW);
  const t = await taskWorld(writer ? {} : { member: true });
  setSwitch(t.store, on);
  const row = taskRow(t, {
    task_id: TASK,
    number: 42,
    state: 'working',
    title_event_id: 'id-1',
    created_at: '2026-11-20T09:15:00.000Z',
    last_activity_at: '2026-11-21T10:30:00.000Z',
    state_at: '2026-11-21T08:00:00.000Z',
    status: 'inProgress',
    urgency: 'high',
    assignee_id: t.me.id,
    topic_id: null,
    // what a hub with the switch on sends: none of it may change the page while the switch is off
    issue_type: 'epic',
    color: 'green',
    parent_id: null,
    epic_id: null,
    status_id: null,
    key: { topic_id: TOPIC, number: 7 },
  }) as TaskRow;
  t.client.on(`GET /v1/tasks/${TASK}`, () => ({ task: row, sessions: [], transitions: [] }));
  t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_after: null, head: 0 }));
  t.client.on(`GET /v1/scopes/${t.wg}/events`, () => ({ events: [], next_after: null, head: 0 }));
  t.client.on(`GET /v1/tasks/${TASK}/sessions`, () => ({ sessions: [], next_before: null, total: 0 }));
  t.client.on(`GET /v1/tasks/${TASK}/links`, () => ({ links: [] }));
  t.client.on(`GET /v1/tasks/${TASK}/charges`, () => ({ sessions: [], total_micro_usd: 1_234_567, next_before: null }));
  t.client.on(`GET /v1/workgroups/${t.wg}/pr-links`, () => ({ items: [], next_cursor: null }));
  t.client.on('GET /v1/me/devices', () => ({ devices: [] }));
  t.client.on('GET /v1/me/github-identities', () => ({ identities: [], defaults: [] }));
  names(t as never, { [t.me.id]: 'Ada Lovelace' }, { [t.wg]: 'Research' });
  putEvents(t.store, t.wg, [
    verified(t, 'task.meta', { title: 'Review the invoices', description: 'See SEC-7 first.' }, { seq: 1 }),
  ]);
  mount(t, [{ path: '/o/:org/t/:task', element: <TaskScreen /> }], `/o/${t.org}/t/${TASK}?tab=${tab}`);
  await screen.findByTestId('task.screen');
  await waitFor(() => expect(screen.queryByTestId('task.links.loading')).toBeNull());
  await waitFor(() => expect(screen.queryByTestId('sessions.loading')).toBeNull());
  return t;
}

/** The markup of the page, with the timing-dependent state of the charges read settled. */
async function markup(): Promise<string> {
  await waitFor(() =>
    expect(screen.queryByTestId('task.details.charges')).not.toHaveAttribute('data-state', 'loading'),
  );
  return document.body.innerHTML;
}

const WORK_ROUTES = /\/transitions|\/issue-types|\/topics\/|\/resolutions|\/tasks\/rank|[?&]query=/;

/** The reference markup of develop (module comment), read only. */
const reference = (file: string): string => readFileSync(join(import.meta.dirname, file), 'utf8');

describe('the task page while work management is off', () => {
  for (const [name, on, file] of [
    ['switched off', false, 'off'],
    ['a hub from before the switch', null, 'older'],
  ] as const) {
    it(`renders the tab Details exactly as before (${name})`, async () => {
      const t = await page(on, 'details');
      expect(await markup()).toBe(reference(`${file}-details.txt`));
      expect(t.client.calls.filter((call) => WORK_ROUTES.test(call.target))).toEqual([]);
    });

    it(`renders another tab, its own content only, exactly as recorded (${name})`, async () => {
      const t = await page(on, 'sessions');
      expect(document.body.innerHTML).toBe(reference(`${file}-sessions.txt`));
      expect(t.client.calls.filter((call) => WORK_ROUTES.test(call.target))).toEqual([]);
    });
  }

  it('renders the tab Details of a reader exactly as before', async () => {
    const t = await page(false, 'details', false);
    expect(await markup()).toBe(reference('off-details-reader.txt'));
    expect(t.client.calls.filter((call) => WORK_ROUTES.test(call.target))).toEqual([]);
  });
});
