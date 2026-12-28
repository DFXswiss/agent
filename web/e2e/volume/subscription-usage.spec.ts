// Volume gate (ADR-086 §4) and calm-page guard (ADR-796): the sub-pages of "Who used how much" (ADR-103) under the
// large data set – the full list of the people of the period (ADR-103 §7), the full list of the subscriptions of the
// period, the page of one subscription with its people, and the list page of the sessions of one of these people.
import { test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = [
  'route:/subscriptions/usage/people',
  'list:subscriptions.usage.persons',
  'route:/subscriptions/usage/all',
  'route:/subscriptions/usage/:subscription',
  'route:/subscriptions/usage/:subscription/people/:person',
  'list:subscriptions.usage',
  'list:subscriptions.usage.people',
  'list:subscriptions.usage.sessions',
];

test('route:/subscriptions/usage/people', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/subscriptions/usage/people',
    path: '/subscriptions/usage/people',
    ready: (page) => page.getByTestId('subusage.people.person').first(),
    primary: (page) => page.getByTestId('subusage.period.week'),
    also: ['list:subscriptions.usage.persons'],
  });
});

test('route:/subscriptions/usage/all', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/subscriptions/usage/all',
    path: '/subscriptions/usage/all',
    ready: (page) => page.getByTestId('subusage.row').first(),
    primary: (page) => page.getByTestId('subusage.period.week'),
    also: ['list:subscriptions.usage'],
  });
});

test('route:/subscriptions/usage/:subscription', async ({ volume }, info) => {
  // the address of a subscription somebody used is read from the full list, filtered by the used ones
  await openView(volume, info, {
    id: 'list:subscriptions.usage',
    path: '/subscriptions/usage/all?use=used',
    ready: (page) => page.getByTestId('subusage.row').first(),
    primary: (page) => page.getByTestId('subusage.period.week'),
  });
  const page = volume.page;
  const path = await page.getByTestId('subusage.row.link').first().getAttribute('href');
  if (path === null) throw new Error('the full list of "Who used how much" names no subscription');
  await openView(volume, info, {
    id: 'route:/subscriptions/usage/:subscription',
    path,
    ready: (view) => view.getByTestId('subusage.person').first(),
    primary: (view) => view.getByTestId('subusage.period.week'),
    also: ['list:subscriptions.usage.people'],
  });
  // the list page of the sessions of one person
  const user = await volume.page.getByTestId('subusage.person').first().getAttribute('data-user');
  await openView(volume, info, {
    id: 'route:/subscriptions/usage/:subscription/people/:person',
    path: `${path.split('?')[0]}/people/${user}`,
    ready: (view) => view.getByTestId('subusage.session').first(),
    primary: (view) => view.getByTestId('subusage.sessions.all.back'),
    also: ['list:subscriptions.usage.sessions'],
  });
});
