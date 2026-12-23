// Volume gate (ADR-086 §4) and calm-page guard (ADR-796): the settings of a topic (work management, WM-19b) with the
// data set's first topic, whose list names the five built-in types and the organization's 50 live own types, every
// seventh entry hidden (`topic_types` of `scripts/hub_test_volume.py`) - the view of the settings, which shows the
// first ten types, and the full list of the types.
import { orgPath, test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = [
  'route:/o/:org/topics/:topic/settings',
  'route:/o/:org/topics/:topic/settings/types',
  'list:topic.types',
];

test('route:/o/:org/topics/:topic/settings', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/topics/:topic/settings',
    path: orgPath(volume.data, `/topics/${volume.data.topic}/settings`),
    ready: (page) =>
      page.locator('[data-testid="topicconfig"][data-read="true"] [data-testid="topicconfig.type"]').first(),
    primary: (page) => page.getByTestId('topicconfig.types.overview.show-all'),
  });
});

test('route:/o/:org/topics/:topic/settings/types', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/topics/:topic/settings/types',
    path: orgPath(volume.data, `/topics/${volume.data.topic}/settings/types`),
    ready: (page) => page.getByTestId('topicconfig.types.page.rows').getByTestId('topicconfig.types.item').first(),
    primary: (page) => page.getByTestId('topicconfig.types.page.back'),
    also: ['list:topic.types'],
  });
});
