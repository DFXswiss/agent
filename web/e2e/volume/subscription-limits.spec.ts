// Volume gate (ADR-086 §4) and calm-page guard (ADR-796): the page "Refusals and limits" of one own subscription
// (SUB-LIMITS), reached as a person reaches it - from the subscription on the full list of "My subscriptions" - for the
// first own subscription of the volume user, which the seed gives `subscription_limits` limits (several pages of 50).
import { test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = ['route:/subscriptions/limits/:subscription', 'list:subscriptions.limits'];

/** The first own subscription of the volume user (`ownSubscriptions` names them in this order). */
const FIRST = 'Volume subscription 01';

test('route:/subscriptions/limits/:subscription', async ({ volume }, info) => {
  // the full list, searched for the subscription: the levels that hold its line stand open while a search is set; the
  // search is typed, as it never stands in the address of a subscription page (review of pull request 2260)
  await openView(volume, info, {
    id: 'route:/subscriptions/all',
    path: '/subscriptions/all',
    ready: (page) => page.getByTestId('subscriptions.sections'),
    primary: (page) => page.getByTestId('subscriptions.all.sort'),
  });
  const page = volume.page;
  await page.getByTestId('calm.filter.search').fill(FIRST);
  const account = page.getByTestId('subscriptions.account').filter({ hasText: FIRST }).first();
  await account.getByTestId('subscriptions.account.toggle').click({ timeout: 60_000 });
  const path = await account.getByTestId('subscriptions.account.limits').getAttribute('href');
  if (path === null) throw new Error('the full list of "My subscriptions" names no page of the limits');
  await openView(volume, info, {
    id: 'route:/subscriptions/limits/:subscription',
    path,
    ready: (view) => view.getByTestId('sublimits.limit').first(),
    primary: (view) => view.getByTestId('sublimits.page.back'),
    also: ['list:subscriptions.limits'],
  });
});
