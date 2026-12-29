// Volume gate (ADR-086 §4): the other tabs of the volume task – "Claude Code" (its text protocol), its history, its sessions (a subagent tree deeper and wider than
// the hub's limits), 10 000 operations and the detail of the largest result, its whiteboard (300 entries), its audit, its 10 000 charges.
import type { Page } from '@playwright/test';
import { orgPath, test } from './fixtures.ts';
import { measureHere, openView } from './views.ts';
import { knownGap } from './gaps.ts';
import { opensAtItsHead } from './opening.ts';

export const COVERS = [
  'tab:terminal',
  'tab:details',
  'route:/o/:org/t/:task/links',
  'list:task.links',
  'route:/o/:org/t/:task/fields',
  'list:task.custom-fields',
  'route:/o/:org/t/:task/labels',
  'list:task.labels',
  'route:/o/:org/t/:task/queue',
  'list:task.queue',
  'route:/o/:org/t/:task/operations',
  'route:/o/:org/t/:task/operations/:operation/result',
  'list:operation.result',
  'route:/o/:org/t/:task/sessions',
  'tab:history',
  'route:/o/:org/t/:task/history',
  'list:task.history',
  'tab:sessions',
  'list:task.sessions',
  'tab:operations',
  'list:task.operations',
  'view:operation.detail',
  'tab:whiteboard',
  'route:/o/:org/t/:task/whiteboard',
  'tab:audit',
  'list:task.audit',
  'tab:consumption',
  'route:/o/:org/t/:task/consumption/sessions',
  'list:task.consumption.sessions',
  'route:/o/:org/t/:task/consumption/machines',
  'list:task.consumption',
  'tab:charges',
  'route:/o/:org/t/:task/charges',
  'list:task.charges',
  'route:/o/:org/t/:task/charges/people',
  'list:task.charges.people',
  'tab:ci',
  'route:/o/:org/t/:task/ci',
  'list:task.ci',
  'route:/o/:org/t/:task/ci/checks',
  'list:task.ci.checks',
  'tab:participants',
  'route:/o/:org/t/:task/people',
  'list:task.people',
];

const tab = (task: string, id: string) => `${task}?tab=${id}`;

// the tab "Claude Code" (KONZEPT E-43, E-46): the text protocol of the task with the prompt input below it
test('tab:terminal', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'tab:terminal',
    path: tab(orgPath(volume.data, `/t/${volume.data.big_task}`), 'terminal'),
    ready: (page) => page.getByTestId('task.terminal'),
    primary: (page) => page.getByTestId('chat.composer.prompt'),
  });
});

// the task itself as a ticket, the default of the plain link (ADR-105 addendum of 2026-12-02): the summary, the fields
// panel with the newest ten of its 1 000 task links, and the linked pull requests
test('tab:details', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'tab:details',
    path: orgPath(volume.data, `/t/${volume.data.big_task}`),
    ready: (page) => page.getByTestId('task.links.item').first(),
    // the volume hub has work management on: the status is the status button of the tab in two columns (WM-08)
    primary: (page) => page.getByTestId('task.status.button'),
  });
});

// every link of the task (ADR-455 §4), in pages of 100: the list page behind "Show all" of the ten above
test('route:/o/:org/t/:task/links', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/t/:task/links',
    path: orgPath(volume.data, `/t/${volume.data.big_task}/links`),
    ready: (page) => page.getByTestId('task.links.page.rows').getByTestId('task.links.item').first(),
    primary: (page) => page.getByTestId('task.links.page.back'),
    also: ['list:task.links'],
  });
});

// every waiting instruction of the task (ADR-083 §3): the list page behind "Show all" of the ten above the conversation
test('route:/o/:org/t/:task/queue', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/t/:task/queue',
    path: orgPath(volume.data, `/t/${volume.data.big_task}/queue`),
    ready: (page) => page.getByTestId('task.queue.page.rows').getByTestId('chat.queue.item').first(),
    primary: (page) => page.getByTestId('task.queue.page.back'),
    also: ['list:task.queue'],
  });
});

// the 50 custom fields of the second task (ADR-455 §2): the list page behind "Show all" of the ten of its details
test('route:/o/:org/t/:task/fields', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/t/:task/fields',
    path: orgPath(volume.data, `/t/${volume.data.small_task}/fields`),
    ready: (page) => page.getByTestId('task.fields.page.rows').getByTestId('task.custom.other').first(),
    primary: (page) => page.getByTestId('task.fields.page.back'),
    also: ['list:task.custom-fields'],
  });
});

// the 20 labels of the second task (ADR-455 §3): the list page behind "Show all" of the ten of its details
test('route:/o/:org/t/:task/labels', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/t/:task/labels',
    path: orgPath(volume.data, `/t/${volume.data.small_task}/labels`),
    ready: (page) => page.getByTestId('task.labels.page.rows').getByTestId('task.label').first(),
    primary: (page) => page.getByTestId('task.labels.page.back'),
    also: ['list:task.labels'],
  });
});

// every operation of the task (§5.4): the list page behind "Show all" of the ten newest of the tab
test('route:/o/:org/t/:task/operations', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/t/:task/operations',
    path: orgPath(volume.data, `/t/${volume.data.big_task}/operations`),
    ready: (page) => page.getByTestId('task.operations.page.rows').getByTestId('operations.item').first(),
    primary: (page) => page.getByTestId('task.operations.page.back'),
    also: ['list:task.operations'],
  });
});

// the 100 issues one operation answered with (§5.4): the list page behind "Show all" of the ten of its card
test('route:/o/:org/t/:task/operations/:operation/result', async ({ volume }, info) => {
  const { big_task: task, listed_operation: operation } = volume.data;
  await openView(volume, info, {
    id: 'route:/o/:org/t/:task/operations/:operation/result',
    path: orgPath(volume.data, `/t/${task}/operations/${operation}/result`),
    ready: (page) => page.getByTestId('task.result.page.rows').getByTestId('operation.entry').first(),
    primary: (page) => page.getByTestId('task.result.page.back'),
    also: ['list:operation.result'],
  });
});

// every session of the task (§5.3): the list page behind "Show all" of the ten newest of the tab
test('route:/o/:org/t/:task/sessions', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/t/:task/sessions',
    path: orgPath(volume.data, `/t/${volume.data.big_task}/sessions`),
    ready: (page) => page.getByTestId('task.sessions.page.rows').getByTestId('sessions.node').first(),
    primary: (page) => page.getByTestId('task.sessions.page.back'),
    also: ['list:task.sessions'],
  });
});

// the history of the task (ADR-455 §1): its own audit actions and its task.meta / task.fields events, the ten newest
test('tab:history', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'tab:history',
    path: tab(orgPath(volume.data, `/t/${volume.data.big_task}`), 'history'),
    ready: (page) => page.getByTestId('task.history.entry').first(),
    primary: (page) => page.getByTestId('task.tabs.history'),
  });
});

// every entry of the history: the list page behind "Show all" of the ten of the tab
test('route:/o/:org/t/:task/history', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/t/:task/history',
    path: orgPath(volume.data, `/t/${volume.data.big_task}/history`),
    ready: (page) => page.getByTestId('task.history.page.rows').getByTestId('task.history.entry').first(),
    primary: (page) => page.getByTestId('task.history.page.back'),
    also: ['list:task.history'],
  });
});

// with more than a window of entries the full list opens at its head, the newest change. The data set gives the task few
// changes, so the hub's answer of the history is made here
test('route:/o/:org/t/:task/history opens at its head', async ({ volume }) => {
  const { org, wg, big_task: task } = volume.data;
  const entries = Array.from({ length: 180 }, (_, index) => {
    const at = new Date(Date.UTC(2026, 10, 21, 12, 0, 180 - index)).toISOString();
    const row = {
      seq: 1000 - index,
      at,
      actor_id: null,
      actor_kind: 'platform',
      action: 'task.fields',
      result: 'ok',
      org_id: org,
      wg_id: wg,
      task_id: task,
      session_id: null,
      device_id: null,
      target_kind: 'task',
      target_id: task,
      detail: { urgency: index % 2 === 0 ? 'high' : 'low' },
      event_id: null,
    };
    return { id: `a${row.seq}`, at, source: 'audit', row, old: { urgency: index % 2 === 0 ? 'low' : 'high' } };
  });
  const history = (url: URL) => url.pathname === `/v1/tasks/${task}/history`;
  await volume.page.route(history, (route) => {
    const from = Number(new URL(route.request().url()).searchParams.get('before') ?? 0);
    const next = from + 100;
    return route.fulfill({
      json: {
        entries: entries.slice(from, next),
        next_before: next < entries.length ? String(next) : null,
        total: entries.length,
      },
    });
  });
  await volume.open(orgPath(volume.data, `/t/${task}/history`));
  await opensAtItsHead(
    volume.page.getByTestId('task.history.page.rows'),
    volume.page.getByTestId('task.history.page.title'),
  );
  await volume.page.unroute(history);
});

test('tab:sessions', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'tab:sessions',
    path: tab(orgPath(volume.data, `/t/${volume.data.big_task}`), 'sessions'),
    ready: (page) => page.getByTestId('sessions.node').first(),
    primary: (page) => page.getByTestId('sessions.link').first(),
  });
});

test('tab:operations', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'tab:operations',
    path: tab(orgPath(volume.data, `/t/${volume.data.big_task}`), 'operations'),
    ready: (page) => page.getByTestId('operations.item').first(),
    primary: (page) => page.getByTestId('operations.menu.more').first(),
  });
});

test('view:operation.detail', async ({ volume }, info) => {
  knownGap(info, 'view:operation.detail');
  const task = orgPath(volume.data, `/t/${volume.data.big_task}`);
  const since = await volume.open(`${task}?tab=operations&op=${volume.data.big_operation}`);
  await measureHere(volume, info, since, {
    id: 'view:operation.detail',
    ready: (page: Page) => page.getByTestId('operations.detail.result'),
    primary: (page: Page) => page.getByTestId('operations.detail.close'),
    scroll: (page: Page) => page.getByTestId('operations.detail'),
  });
});

test('tab:whiteboard', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'tab:whiteboard',
    path: tab(orgPath(volume.data, `/t/${volume.data.big_task}`), 'whiteboard'),
    ready: (page) => page.getByTestId('whiteboard.item').first(),
    primary: (page) => page.getByTestId('whiteboard.create'),
  });
});

// every entry of the task's whiteboard: the page behind "Show all {n}" of the ten of the tab
test('route:/o/:org/t/:task/whiteboard', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/t/:task/whiteboard',
    path: orgPath(volume.data, `/t/${volume.data.big_task}/whiteboard`),
    ready: (page) => page.getByTestId('whiteboard.item').first(),
    primary: (page) => page.getByTestId('whiteboard.create'),
  });
});

test('tab:audit', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'tab:audit',
    path: tab(orgPath(volume.data, `/t/${volume.data.big_task}`), 'audit'),
    ready: (page) => page.getByTestId('audit.row').first(),
    primary: (page) => page.getByTestId('audit.filter.action'),
    also: ['list:task.audit'],
  });
});

// what the volume task consumed (ADR-477): the summary with the ten newest of its many sessions and of its machines
test('tab:consumption', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'tab:consumption',
    path: tab(orgPath(volume.data, `/t/${volume.data.big_task}`), 'consumption'),
    ready: (page) => page.getByTestId('consumption.summary'),
    primary: (page) => page.getByTestId('consumption.reload'),
  });
});

// every session with its consumption, and every work VM and test run: the list pages behind "Show all" of the tab
test('route:/o/:org/t/:task/consumption/sessions', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/t/:task/consumption/sessions',
    path: orgPath(volume.data, `/t/${volume.data.big_task}/consumption/sessions`),
    ready: (page) => page.getByTestId('task.consumption.sessions.page.rows'),
    primary: (page) => page.getByTestId('task.consumption.sessions.page.back'),
    also: ['list:task.consumption.sessions'],
  });
});

test('route:/o/:org/t/:task/consumption/machines', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/t/:task/consumption/machines',
    path: orgPath(volume.data, `/t/${volume.data.big_task}/consumption/machines`),
    ready: (page) => page.getByTestId('task.consumption.machines.page.rows'),
    primary: (page) => page.getByTestId('task.consumption.machines.page.back'),
    also: ['list:task.consumption'],
  });
});

// the runs of the platform's own CI of the volume task (ADR-691): one per pull request head, newest first
test('tab:ci', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'tab:ci',
    path: tab(orgPath(volume.data, `/t/${volume.data.big_task}`), 'ci'),
    ready: (page) => page.getByTestId('ci.run').first(),
    primary: (page) => page.getByTestId('ci.run.open').first(),
  });
});

// every run of these checks, the list page behind "Show all" of the ten of the tab, and the checks of its first run
test('route:/o/:org/t/:task/ci', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/t/:task/ci',
    path: orgPath(volume.data, `/t/${volume.data.big_task}/ci`),
    ready: (page) => page.getByTestId('ci.runs.all.rows').getByTestId('ci.run').first(),
    primary: (page) => page.getByTestId('ci.runs.all.back'),
    also: ['list:task.ci'],
  });
});

test('route:/o/:org/t/:task/ci/checks', async ({ volume }, info) => {
  await volume.open(orgPath(volume.data, `/t/${volume.data.big_task}/ci`));
  const run = await volume.page.getByTestId('ci.run').first().getAttribute('data-run');
  await openView(volume, info, {
    id: 'route:/o/:org/t/:task/ci/checks',
    path: orgPath(volume.data, `/t/${volume.data.big_task}/ci/checks?run=${run}`),
    ready: (page) => page.getByTestId('ci.checks.all.rows').getByTestId('ci.check').first(),
    primary: (page) => page.getByTestId('ci.checks.all.back'),
    also: ['list:task.ci.checks'],
  });
});

test('tab:charges', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'tab:charges',
    path: tab(orgPath(volume.data, `/t/${volume.data.big_task}`), 'charges'),
    ready: (page) => page.getByTestId('charges.sessions'),
    primary: (page) => page.getByTestId('charges.reload'),
  });
});

// every session of the task's costs, in pages of 100: the list page behind "Show all" of the ten of the tab
test('route:/o/:org/t/:task/charges', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/t/:task/charges',
    path: orgPath(volume.data, `/t/${volume.data.big_task}/charges`),
    ready: (page) => page.getByTestId('task.charges.page.rows'),
    primary: (page) => page.getByTestId('task.charges.page.back'),
    also: ['list:task.charges'],
  });
});

// every person of the task's costs
test('route:/o/:org/t/:task/charges/people', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/t/:task/charges/people',
    path: orgPath(volume.data, `/t/${volume.data.big_task}/charges/people`),
    ready: (page) => page.getByTestId('task.charges.people.page.rows'),
    primary: (page) => page.getByTestId('task.charges.people.page.back'),
    also: ['list:task.charges.people'],
  });
});

// the people of the volume task (the DFX Work design): who created it, its person and who started its many sessions
test('tab:participants', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'tab:participants',
    path: tab(orgPath(volume.data, `/t/${volume.data.big_task}`), 'people'),
    ready: (page) => page.getByTestId('task.people.card'),
    primary: (page) => page.getByTestId('task.tabs.people'),
  });
});

// every person of the volume task: the list page behind "Show all {n}" of the ten of the tab
test('route:/o/:org/t/:task/people', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/t/:task/people',
    path: orgPath(volume.data, `/t/${volume.data.big_task}/people`),
    ready: (page) => page.getByTestId('task.people.page.rows'),
    primary: (page) => page.getByTestId('task.people.page.back'),
    also: ['list:task.people'],
  });
});
