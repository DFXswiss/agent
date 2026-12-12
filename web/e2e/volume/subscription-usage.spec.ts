// Volume gate (ADR-086 §4) and calm-page guard (ADR-796): the sub-pages of "Who used how much" (ADR-103) under the
// large data set – the full list of the people of the period (ADR-103 §7), the full list of the subscriptions of the
// period, the page of one subscription with its people, and the sessions of a person on it, which are listed only on
// request.
import { test } from './fixtures.ts';
import { measureHere, openView } from './views.ts';

export const COVERS = [
  'route:/subscriptions/usage/people',
  'list:subscriptions.usage.persons',
  'route:/subscriptions/usage/all',
  'route:/subscriptions/usage/:subscription',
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
  // the sessions of a person: closed until asked for
  const sessions = volume.page.getByTestId('subusage.person.sessions.toggle').first();
  const since = Date.now();
  await sessions.click({ timeout: 30_000 });
  await measureHere(volume, info, since, {
    id: 'list:subscriptions.usage.sessions',
    ready: (view) => view.getByTestId('subusage.session').first(),
    primary: () => sessions,
  });
});
