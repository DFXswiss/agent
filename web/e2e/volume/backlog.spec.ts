// Volume gate (ADR-086 §4) and calm-page guard (ADR-796): the backlog of a topic (work management, WM-21) in its fullest
// state, which the volume user writes once per project before the views are measured (`seedFullestBacklog` of
// `helpers/work.ts`: a topic of its own with a stored Scrum board holding the hub's twenty open sprints, six tasks in
// the active sprint and eleven in the backlog proper). The backlog shows its first sprint, one further sprint through
// its choice and the first three tasks of a sprint; the full lists of the active sprint and of the backlog proper read
// their every task by rank in pages of 50. Both are measured on that topic: the data set's first topic holds only the
// epics of its timeline, and an epic stands in no backlog (`agent_hub.workplan.view`).
import { PageUser } from '../helpers/user.ts';
import { type FullestBacklog, seedFullestBacklog } from '../helpers/work.ts';
import { orgPath, test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = [
  'route:/o/:org/topics/:topic/backlog',
  'route:/o/:org/topics/:topic/backlog/tasks',
  'route:/o/:org/topics/:topic/backlog/sprints/:sprint',
  'list:topic.backlog.tasks',
  'list:topic.backlog.sprint',
];

let fullest: FullestBacklog | null = null;

test.beforeAll(async ({ volumeUser: volume }) => {
  test.setTimeout(600_000);
  await volume.open('/settings');
  const user = await PageUser.open(volume.page, volume.recoveryCode);
  fullest = await seedFullestBacklog(user, volume.data.org);
});

test('route:/o/:org/topics/:topic/backlog', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/topics/:topic/backlog',
    path: orgPath(volume.data, `/topics/${fullest!.topic}/backlog`),
    ready: (page) => page.locator('[data-testid="backlog.body"][data-read="true"] [data-testid="backlog.further"]'),
    primary: (page) => page.getByTestId('backlog.part').first(),
  });
});

test('route:/o/:org/topics/:topic/backlog/tasks', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/topics/:topic/backlog/tasks',
    path: orgPath(volume.data, `/topics/${fullest!.topic}/backlog/tasks`),
    ready: (page) =>
      page
        .getByTestId('backlog.page.rows')
        .getByTestId('backlog.page.item')
        .first()
        .or(page.locator('[data-testid="backlog.page.empty"][data-state="ready"]')),
    primary: (page) => page.getByTestId('backlog.page.back'),
    also: ['list:topic.backlog.tasks'],
  });
});

test('route:/o/:org/topics/:topic/backlog/sprints/:sprint', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/topics/:topic/backlog/sprints/:sprint',
    path: orgPath(volume.data, `/topics/${fullest!.topic}/backlog/sprints/${fullest!.active}`),
    ready: (page) => page.getByTestId('backlog.page.rows').getByTestId('backlog.page.item').first(),
    primary: (page) => page.getByTestId('backlog.page.back'),
    also: ['list:topic.backlog.sprint'],
  });
});
