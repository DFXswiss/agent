// Volume gate (ADR-086 §4) and calm-page guard (ADR-796): the timeline of a topic (work management, WM-22) with the
// data set's epics of the first topic (`timeline_epics` and `timeline_links` of `scripts/hub_test_volume.py`: 150 epics
// with their dates and 100 `blocks` links) - the timeline, whose landing page shows the first ten epics with their bars
// and arrows, and its full list, every epic in pages of 100 by rank.
import { orgPath, test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = [
  'route:/o/:org/topics/:topic/timeline',
  'route:/o/:org/topics/:topic/timeline/all',
  'list:topic.timeline',
];

test('route:/o/:org/topics/:topic/timeline', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/topics/:topic/timeline',
    path: orgPath(volume.data, `/topics/${volume.data.topic}/timeline`),
    ready: (page) => page.locator('[data-testid="timeline"][data-read="true"] [data-testid="timeline.row"]').first(),
    primary: (page) => page.getByTestId('timeline.all'),
  });
});

test('route:/o/:org/topics/:topic/timeline/all', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/topics/:topic/timeline/all',
    path: orgPath(volume.data, `/topics/${volume.data.topic}/timeline/all`),
    ready: (page) => page.getByTestId('timeline.page.rows').getByTestId('timeline.page.item').first(),
    primary: (page) => page.getByTestId('timeline.page.back'),
    also: ['list:topic.timeline'],
  });
});
