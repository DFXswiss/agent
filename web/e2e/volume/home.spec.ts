// Volume gate (ADR-086 §4): Home of an org whose default workgroup holds 5 000 tasks (its summary the five task states
// of the organization card), the sub-page of the situations with every task of one situation and the page of every
// person (calm pages, ADR-796); and the start page of net free (ADR-1189) of the volume user with its own
// subscriptions, which the route shows while the hub has `start_net_free` on. The addresses of the situation view of
// before (`?show=`, `?by=person`) only lead to those sub-pages, measured under their own routes. The page of the user's
// other organizations in a situation lists the user's own organization, where the spec captures a task first (sealed
// with the user's keys, so the seed cannot write it).
import { PageUser } from '../helpers/user.ts';
import { orgPath, test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = [
  'route:/o/:org',
  'route:/o/:org/situation',
  'route:/o/:org/situation/organizations',
  'route:/o/:org/people',
  'route:/o/:org/people/:person',
  // the same route with the switch of the start page of net free on: checked as a calm page as well
  'route:/o/:org (start_net_free)',
  'list:attention.list',
  'route:/o/:org/deploys',
  'list:home.people',
  'list:home.people.agents',
  'list:home.situation.organizations',
  'list:home.deploys',
  'route:/o/:org/github-quota',
  'list:home.github-quota',
];

test('route:/o/:org', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org',
    path: orgPath(volume.data),
    // the organization card with the hub's numbers of its task states (a tile shows "–" until they are read)
    ready: (page) => page.getByTestId('home.org-card.tiles').locator('button:not([data-count=""])').first(),
    // "New task with agent": the one control that opens the composer
    primary: (page) => page.getByTestId('home.new.toggle'),
  });
});

test('route:/o/:org (start_net_free)', async ({ volume }, info) => {
  volume.startNetFree = true;
  try {
    await openView(volume, info, {
      id: 'route:/o/:org (start_net_free)',
      path: orgPath(volume.data),
      // the share of net free of "Model availability", from the hub's summary of the user's subscriptions
      ready: (page) => page.getByTestId('home.availability.free'),
      // "New task with agent", the way to the composer of a workgroup
      primary: (page) => page.getByTestId('home.new.toggle'),
    });
  } finally {
    volume.startNetFree = false;
  }
});

test('route:/o/:org/situation', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/situation',
    path: orgPath(volume.data, '/situation?show=todo'),
    ready: (page) => page.getByTestId('attention.item').first(),
    primary: (page) => page.getByTestId('calm.filter.search'),
    // the entries of the situation are the shared windowed list
    also: ['list:attention.list'],
  });
});

test('route:/o/:org/people', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/people',
    path: orgPath(volume.data, '/people'),
    ready: (page) => page.getByTestId('agents.person').first(),
    primary: (page) => page.getByTestId('calm.filter.search'),
    // every person is a row of the shared windowed list
    also: ['list:home.people'],
  });
});

test('route:/o/:org/people/:person', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/people/:person',
    path: orgPath(volume.data, `/people/${volume.data.founder}`),
    ready: (page) => page.getByTestId('agents.item').first(),
    primary: (page) => page.getByTestId('home.person.back'),
    // every open main agent of the person is a row of the shared windowed list
    also: ['list:home.people.agents'],
  });
});

test('route:/o/:org/situation/organizations', async ({ volume }, info) => {
  // a task to do in the user's own organization: without one the page has no organization to list
  await volume.open('/settings');
  const user = await PageUser.open(volume.page, volume.recoveryCode);
  const { state } = await user.log(volume.ownOrg);
  await user.captureTasks(volume.ownOrg, state.defaultWg, ['Task of the own organization']);
  await openView(volume, info, {
    id: 'route:/o/:org/situation/organizations',
    path: orgPath(volume.data, '/situation/organizations?show=todo'),
    ready: (page) => page.getByTestId('home.elsewhere.rows').locator('a').first(),
    primary: (page) => page.getByTestId('home.elsewhere.back'),
    also: ['list:home.situation.organizations'],
  });
});

test('route:/o/:org/deploys', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/deploys',
    path: orgPath(volume.data, '/deploys'),
    // the volume data set holds no deploy target (a target needs a device's keys): the page shows its empty list
    ready: (page) => page.getByTestId('home.deploys.page'),
    primary: (page) => page.getByTestId('calm.filter.search'),
    also: ['list:home.deploys'],
  });
});

test('route:/o/:org/github-quota', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/github-quota',
    path: orgPath(volume.data, '/github-quota'),
    // the volume user is a platform admin; no executor reports a quota to the volume hub, so the read list is empty
    ready: (page) => page.getByTestId('home.github-quota.empty'),
    primary: (page) => page.getByTestId('calm.filter.search'),
    also: ['list:home.github-quota'],
  });
});
