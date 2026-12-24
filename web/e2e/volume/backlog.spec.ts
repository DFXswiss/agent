// Volume gate (ADR-086 §4) and calm-page guard (ADR-796): the backlog of a topic (work management, WM-21) with the data
// set's tasks of the first topic on the topic's default board, which has no sprints: the backlog, a view of the topic
// shell (`topic-views.ts`) that shows the first ten tasks not yet begun, and the full list of the backlog proper, every
// task by rank in pages of 50. The full list of a sprint is the same list of another part (`BacklogPartScreen.tsx`); the
// default board has no sprint, so its page is measured with a sprint the board does not hold, which the hub refuses
// (`400` at `/sprint`) and the page shows as its failed read.
import { orgPath, test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = [
  'route:/o/:org/topics/:topic/backlog',
  'route:/o/:org/topics/:topic/backlog/tasks',
  'route:/o/:org/topics/:topic/backlog/sprints/:sprint',
  'list:topic.backlog.tasks',
  'list:topic.backlog.sprint',
];

/** A sprint ID no board holds (a UUIDv7 of the year 2020). */
const NO_SPRINT = '01700000-0000-7000-8000-000000000000';

test('route:/o/:org/topics/:topic/backlog', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/topics/:topic/backlog',
    path: orgPath(volume.data, `/topics/${volume.data.topic}/backlog`),
    ready: (page) =>
      page.locator('[data-testid="backlog.body"][data-read="true"] [data-testid="backlog.part"]').first(),
    primary: (page) => page.getByTestId('backlog.part').first(),
  });
});

test('route:/o/:org/topics/:topic/backlog/tasks', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/topics/:topic/backlog/tasks',
    path: orgPath(volume.data, `/topics/${volume.data.topic}/backlog/tasks`),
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
    path: orgPath(volume.data, `/topics/${volume.data.topic}/backlog/sprints/${NO_SPRINT}`),
    ready: (page) =>
      page
        .getByTestId('backlog.page.failed')
        .first()
        .or(page.locator('[data-testid="backlog.page.empty"][data-state="ready"]')),
    primary: (page) => page.getByTestId('backlog.page.back'),
    also: ['list:topic.backlog.sprint'],
  });
});
