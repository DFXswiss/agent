// Volume gate (ADR-086 §4) and calm-page guard (ADR-796): the status board of a topic (work management, WM-20) with
// the data set's tasks of the first topic (the epics of `timeline_epics` of `scripts/hub_test_volume.py` and every other
// task of the topic) on the topic's default board, whose columns are the three categories of status: the board, a view
// of the topic shell (`topic-views.ts`) whose columns show their first ten cards each, the full list of one column,
// every card by rank in pages of 50, and the full list of the lanes, which the default board without a swimlane answers
// empty.
import { orgPath, test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = [
  'route:/o/:org/topics/:topic/board',
  'route:/o/:org/topics/:topic/board/columns/:column',
  'route:/o/:org/topics/:topic/board/lanes',
  'list:topic.board.cards',
  'list:topic.board.lanes',
];

test('route:/o/:org/topics/:topic/board', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/topics/:topic/board',
    path: orgPath(volume.data, `/topics/${volume.data.topic}/board`),
    ready: (page) => page.locator('[data-testid="board.body"][data-read="true"] [data-testid="board.column"]').first(),
    primary: (page) => page.getByTestId('board.column').first(),
  });
});

test('route:/o/:org/topics/:topic/board/columns/:column', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/topics/:topic/board/columns/:column',
    path: orgPath(volume.data, `/topics/${volume.data.topic}/board/columns/todo`),
    ready: (page) =>
      page
        .getByTestId('board.page.rows')
        .getByTestId('board.page.item')
        .first()
        .or(page.locator('[data-testid="board.page.empty"][data-state="ready"]')),
    primary: (page) => page.getByTestId('board.page.back'),
    also: ['list:topic.board.cards'],
  });
});

test('route:/o/:org/topics/:topic/board/lanes', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/topics/:topic/board/lanes',
    path: orgPath(volume.data, `/topics/${volume.data.topic}/board/lanes`),
    ready: (page) =>
      page
        .getByTestId('board.lanes.page.rows')
        .getByTestId('board.lanes.item')
        .first()
        .or(page.locator('[data-testid="board.lanes.empty"][data-state="ready"]')),
    primary: (page) => page.getByTestId('board.lanes.page.back'),
    also: ['list:topic.board.lanes'],
  });
});
