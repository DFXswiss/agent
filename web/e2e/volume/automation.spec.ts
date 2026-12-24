// Volume gate (ADR-086 §4) and calm-page guard (ADR-796): the automation rules of work management (WM-15a) with the
// data set's rules and runs (`automation` of `scripts/hub_test_volume.py`: 2 000 stored rules, 200 of them not
// archived, every tenth live one of the first topic, and 500 runs of the newest rule, whose description is the longest
// the contract takes in the most lines) - the organization's page and its
// full list, the page of a rule and the full list of its runs, and a topic's view with its full list; and the full list
// of the runs on the big task (WM-15b), which holds half of those runs, more than one page of 200.
import { orgPath, test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = [
  'route:/o/:org/settings/automation',
  'route:/o/:org/settings/automation/all',
  'list:work.rules',
  'route:/o/:org/settings/automation/rules/:rule',
  'route:/o/:org/settings/automation/rules/:rule/runs',
  'list:work.rule-runs',
  'route:/o/:org/topics/:topic/automation',
  'route:/o/:org/topics/:topic/automation/all',
  'route:/o/:org/t/:task/rule-runs',
  'list:task.rule-runs',
];

test('route:/o/:org/t/:task/rule-runs', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/t/:task/rule-runs',
    path: orgPath(volume.data, `/t/${volume.data.big_task}/rule-runs`),
    ready: (page) => page.getByTestId('task.rule-runs.page.rows').getByTestId('task.rule-runs.item').first(),
    primary: (page) => page.getByTestId('task.rule-runs.page.back'),
    also: ['list:task.rule-runs'],
  });
});

test('route:/o/:org/settings/automation', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/settings/automation',
    path: orgPath(volume.data, '/settings/automation'),
    ready: (page) => page.getByTestId('automation.org.list.item').first(),
    // the way to the full list: "Show all {n}" with the hub's number of live rules (`figures.live`, #2323; the data's
    // 200), the link without a number from a hub of before that number
    primary: (page) =>
      page.getByTestId('automation.org.overview.show-all').or(page.getByTestId('automation.org.overview.remainder')),
  });
});

test('route:/o/:org/settings/automation/all', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/settings/automation/all',
    path: orgPath(volume.data, '/settings/automation/all'),
    ready: (page) => page.getByTestId('automation.org.all.page.rows').getByTestId('automation.org.all.item').first(),
    primary: (page) => page.getByTestId('automation.org.all.page.back'),
    also: ['list:work.rules'],
  });
});

test('route:/o/:org/settings/automation/rules/:rule', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/settings/automation/rules/:rule',
    path: orgPath(volume.data, `/settings/automation/rules/${volume.data.rule}`),
    ready: (page) => page.getByTestId('automation.runs.list.item').first(),
    // the way to the full list of runs: "Show all {n}" with the hub's total of the rule's runs in the workgroup (#2407;
    // the data's 500), the link without a number from a hub of before that total
    primary: (page) =>
      page.getByTestId('automation.runs.overview.show-all').or(page.getByTestId('automation.runs.overview.remainder')),
  });
});

test('route:/o/:org/settings/automation/rules/:rule/runs', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/settings/automation/rules/:rule/runs',
    path: orgPath(volume.data, `/settings/automation/rules/${volume.data.rule}/runs`),
    ready: (page) => page.getByTestId('automation.runs.page.rows').getByTestId('automation.runs.item').first(),
    primary: (page) => page.getByTestId('automation.runs.page.back'),
    also: ['list:work.rule-runs'],
  });
});

test('route:/o/:org/topics/:topic/automation', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/topics/:topic/automation',
    path: orgPath(volume.data, `/topics/${volume.data.topic}/automation`),
    ready: (page) => page.getByTestId('automation.topic.list.item').first(),
    primary: (page) =>
      page
        .getByTestId('automation.topic.overview.show-all')
        .or(page.getByTestId('automation.topic.overview.remainder')),
  });
});

test('route:/o/:org/topics/:topic/automation/all', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/topics/:topic/automation/all',
    path: orgPath(volume.data, `/topics/${volume.data.topic}/automation/all`),
    ready: (page) =>
      page.getByTestId('automation.topic.all.page.rows').getByTestId('automation.topic.all.item').first(),
    primary: (page) => page.getByTestId('automation.topic.all.page.back'),
  });
});
