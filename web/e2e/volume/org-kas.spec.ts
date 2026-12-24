// Volume gate (ADR-086 §4) and calm-page guard (ADR-796): the full list of the organizations' KAS logins (ADR-418 as
// amended on 2026-12-23) with the organizations of the large data set the user is an active admin of – every one as a
// row that opens its card, searched by name, in the windowed list `settings.kas`.
import { test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = ['route:/subscriptions/access/kas', 'list:settings.kas'];

test('route:/subscriptions/access/kas', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/subscriptions/access/kas',
    path: '/subscriptions/access/kas',
    ready: (page) => page.locator('[data-testid="orgkas.all.rows"] [data-testid="orgkas.row"]').first(),
    primary: (page) => page.getByTestId('calm.filter.search'),
    also: ['list:settings.kas'],
  });
});
