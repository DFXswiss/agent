// Volume gate (ADR-086 §4) and calm-page guard (ADR-796): the full list of "Manage subscriptions" (KOR-69) with the
// user's subscriptions of the large data set – every subscription as a row with its actions, searched and filtered.
import { test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = ['route:/subscriptions/manage/all', 'list:subscriptions.manage'];

test('route:/subscriptions/manage/all', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/subscriptions/manage/all',
    path: '/subscriptions/manage/all',
    ready: (page) => page.locator('[data-testid="submanage.all.rows"] [data-testid^="subcard."]').first(),
    primary: (page) => page.getByTestId('calm.filter.search'),
    also: ['list:subscriptions.manage'],
  });
});
