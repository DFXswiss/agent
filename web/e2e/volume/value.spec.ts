// Volume gate (ADR-086 §4) and calm-page guard (ADR-796): the AI value overview of the org (ADR-1164, 06-web.md section
// 9.3a) over 30 days - the overview, its full lists of every task, every person and every model of the period, the
// assumptions with the prices per tier, every plan of each provider, and the counted subscriptions with their tiers
// (the founder is an admin of the volume org; an org without subscriptions answers an empty list, so the page stands
// also where the data set has none).
import { orgPath, test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = [
  'route:/o/:org/costs/value',
  'route:/o/:org/costs/value/tasks',
  'list:value.tasks',
  'route:/o/:org/costs/value/people',
  'list:value.people',
  'route:/o/:org/costs/value/models',
  'list:value.models',
  'route:/o/:org/costs/value/assumptions',
  'list:value.plans',
  'route:/o/:org/costs/value/subscriptions',
  'list:value.subscriptions',
];

/** Loaded: a full list shows the hub's answer (its count, or its empty line). */
const LIST_LOADED = '[data-testid$=".count"], [data-testid$=".empty"], [data-testid="value.subscriptions.none"]';

test('route:/o/:org/costs/value', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/costs/value',
    path: orgPath(volume.data, '/costs/value?period=30d'),
    ready: (page) => page.getByTestId('value.headline'),
    primary: (page) => page.getByTestId('value.view.api'),
  });
});

for (const list of ['tasks', 'people', 'models', 'subscriptions'] as const) {
  test(`route:/o/:org/costs/value/${list}`, async ({ volume }, info) => {
    await openView(volume, info, {
      id: `route:/o/:org/costs/value/${list}`,
      path: orgPath(volume.data, `/costs/value/${list}?period=30d`),
      ready: (page) => page.locator(LIST_LOADED).first(),
      primary: (page) => page.getByTestId('costs.period.7d'),
      also: [`list:value.${list}`],
    });
  });
}

test('route:/o/:org/costs/value/assumptions', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/costs/value/assumptions',
    path: orgPath(volume.data, '/costs/value/assumptions?period=30d'),
    ready: (page) => page.getByTestId('value.tiers'),
    primary: (page) => page.getByTestId('costs.period.7d'),
  });
});

// the full list of one provider's plans at the same address, with the price fields of an admin
for (const provider of ['claude', 'openai'] as const) {
  test(`list:value.plans ${provider}`, async ({ volume }, info) => {
    await openView(volume, info, {
      id: 'list:value.plans',
      path: orgPath(volume.data, `/costs/value/assumptions?period=30d&plans=${provider}`),
      ready: (page) => page.getByTestId('value.plan.row').first(),
      primary: (page) => page.getByTestId('costs.period.7d'),
    });
  });
}
