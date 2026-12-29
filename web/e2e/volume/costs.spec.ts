// Volume gate (ADR-086 §4) and calm-page guard (ADR-796): the cost monitoring of the org (ADR-1010, 06-web.md section
// 9.3) - the overview over 30 days, its full lists of every person, every task and every model of the period, and the page of one
// person (the founder of the data set; a person without costs answers zeros, so the page stands also where the data set
// has none) with the full lists of its tasks and its models.
import { orgPath, test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = [
  'route:/o/:org/costs',
  'route:/o/:org/costs/people',
  'list:costs.people',
  'route:/o/:org/costs/people/:user',
  'route:/o/:org/costs/people/:user/tasks',
  'list:costs.person.tasks',
  'route:/o/:org/costs/tasks',
  'list:costs.tasks',
  'route:/o/:org/costs/models',
  'list:costs.models',
  'route:/o/:org/costs/people/:user/models',
  'list:costs.person.models',
];

/** A full list shows the hub's answer: its count, or its first row while the hub has a further page (the page then
 *  names no number, `FullListPage`). */
const LISTED = '[data-testid$=".count"], [data-calm-page="full-list"] li[aria-posinset]';
/** Loaded: the page shows the hub's answer (the full list, or its empty line). */
const MODELS_LOADED = `${LISTED}, [data-testid="costs.models.none"]`;

test('route:/o/:org/costs/models', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/costs/models',
    path: orgPath(volume.data, '/costs/models?period=30d'),
    ready: (page) => page.locator(MODELS_LOADED).first(),
    primary: (page) => page.getByTestId('costs.period.7d'),
    also: ['list:costs.models'],
  });
});

test('route:/o/:org/costs/people/:user/models', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/costs/people/:user/models',
    path: orgPath(volume.data, `/costs/people/${volume.data.founder}/models?period=30d`),
    ready: (page) => page.locator(MODELS_LOADED).first(),
    primary: (page) => page.getByTestId('costs.period.7d'),
    also: ['list:costs.person.models'],
  });
});

/** Loaded: the page shows the hub's answer (the headline figures, the full list, or its empty line). */
const LOADED = `[data-testid="costs.headline"], ${LISTED}, [data-testid="costs.empty"]`;

test('route:/o/:org/costs', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/costs',
    path: orgPath(volume.data, '/costs?period=30d'),
    ready: (page) => page.getByTestId('costs.headline'),
    primary: (page) => page.getByTestId('costs.period.7d'),
  });
});

test('route:/o/:org/costs/people', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/costs/people',
    path: orgPath(volume.data, '/costs/people?period=30d'),
    ready: (page) => page.locator(LOADED).first(),
    primary: (page) => page.getByTestId('costs.period.7d'),
    also: ['list:costs.people'],
  });
});

test('route:/o/:org/costs/people/:user', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/costs/people/:user',
    path: orgPath(volume.data, `/costs/people/${volume.data.founder}?period=30d`),
    ready: (page) => page.getByTestId('costs.headline'),
    primary: (page) => page.getByTestId('costs.period.7d'),
  });
});

test('route:/o/:org/costs/people/:user/tasks', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/costs/people/:user/tasks',
    path: orgPath(volume.data, `/costs/people/${volume.data.founder}/tasks?period=30d`),
    ready: (page) => page.locator(`${LISTED}, [data-testid="costs.person.none"]`).first(),
    primary: (page) => page.getByTestId('costs.period.7d'),
    also: ['list:costs.person.tasks'],
  });
});

test('route:/o/:org/costs/tasks', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/costs/tasks',
    path: orgPath(volume.data, '/costs/tasks?period=30d'),
    ready: (page) => page.locator(LOADED).first(),
    primary: (page) => page.getByTestId('costs.period.7d'),
    also: ['list:costs.tasks'],
  });
});
