// Volume gate (ADR-086 §4): the pull requests of the volume workgroup (1 000 open links over the hub's cursor
// pages, beside 160 of unknown state and 40 ended ones) – the workgroup's landing page, the full list of each (calm pages WP-6, ADR-796),
// the sub-page of every responsible person of the old ones of each, the list of each of the merged pull requests whose
// reviews or fixes are pending (ADR-1153), every approval key of the person (ADR-1821), and the "Pull requests" tab of
// the big task (750 links).
import { expect } from '@playwright/test';
import { orgPath, test } from './fixtures.ts';
import { openView } from './views.ts';

// the landing page `/o/:org/pulls` is the organization's overview since the owner's decision of 2026-12-19
// (`open-pulls.spec.ts`); the hubs of the end-to-end suites run with every feature on, so it is the overview of ADR-1516
// section 15 (`pulls_one_page`), where the workgroup's landing page leads with its workgroup (`?wg=`); its sub-pages are
// the lists its figures lead to, and the page of the approval keys stands at its own address as well
export const COVERS = [
  'route:/o/:org/w/:wg/pulls',
  'route:/o/:org/pulls/all',
  'route:/o/:org/w/:wg/pulls/all',
  'route:/o/:org/pulls/obligations',
  'route:/o/:org/w/:wg/pulls/obligations',
  'list:pulls',
  'route:/o/:org/pulls/people',
  'route:/o/:org/w/:wg/pulls/people',
  'list:pulls.people',
  'route:/o/:org/w/:wg/pulls/release-keys',
  'list:release.keys',
  'tab:pulls',
  'route:/o/:org/t/:task/pulls/linked',
  'list:task.pulls',
];

test('route:/o/:org/w/:wg/pulls', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/w/:wg/pulls',
    // every pull request: without the two filters the page starts with the reader's own older than 24 hours
    path: orgPath(volume.data, `/w/${volume.data.wg}/pulls?person=all&age=all`),
    // the hub's figure of the workgroup's open ones, the way to their list, which stands before its number is read
    ready: (page) => page.locator('[data-testid="pulls.summary.link.open"][data-count]'),
    primary: (page) => page.getByTestId('open-pulls.title'),
  });
  // the links of unknown state are a figure of their own, a part of it for each of the four reasons, and each figure
  // leads to a list of exactly as many (`pr_links_unknown` of the seed)
  const page = volume.page;
  const unknown = String(volume.data.counts.pr_links_unknown);
  await expect(page.getByTestId('pulls.summary.link.unknown')).toHaveAttribute('data-count', unknown);
  await expect(page.getByTestId('pulls.one.why').getByTestId('pulls.count')).toHaveCount(4);
  await page.getByTestId('pulls.summary.link.unknown').click();
  await expect(page.getByTestId('pulls.all.total')).toHaveAttribute('data-total', unknown);
  await expect(page.getByTestId('pulls.item').first()).toHaveAttribute('data-state', 'unknown');
});

test('route:/o/:org/pulls/all', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/pulls/all',
    path: orgPath(volume.data, '/pulls/all'),
    ready: (page) => page.getByTestId('pulls.item').first(),
    primary: (page) => page.getByTestId('calm.filter.search'),
    // every loaded pull request is a row of the shared windowed list
    also: ['list:pulls'],
  });
});

test('route:/o/:org/w/:wg/pulls/all', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/w/:wg/pulls/all',
    path: orgPath(volume.data, `/w/${volume.data.wg}/pulls/all`),
    ready: (page) => page.getByTestId('pulls.item').first(),
    primary: (page) => page.getByTestId('calm.filter.search'),
  });
});

// every person with open pull requests and the hub's numbers of each (half of the open links are older than 24 hours)
test('route:/o/:org/pulls/people', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/pulls/people',
    path: orgPath(volume.data, '/pulls/people'),
    ready: (page) => page.getByTestId('pulls.people.row').first(),
    primary: (page) => page.getByTestId('pulls.people.back'),
    also: ['list:pulls.people'],
  });
});

test('route:/o/:org/w/:wg/pulls/people', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/w/:wg/pulls/people',
    path: orgPath(volume.data, `/w/${volume.data.wg}/pulls/people`),
    ready: (page) => page.getByTestId('pulls.people.row').first(),
    primary: (page) => page.getByTestId('pulls.people.back'),
  });
});

// the merged pull requests whose reviews or fixes are pending (ADR-1153): the hub's own list (`state=obligation`); the
// page is ready once its heading stands, whether the volume workgroup has such pull requests or not
test('route:/o/:org/pulls/obligations', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/pulls/obligations',
    path: orgPath(volume.data, '/pulls/obligations'),
    ready: (page) => page.getByTestId('pulls.obligations.title'),
    primary: (page) => page.getByTestId('calm.filter.search'),
  });
});

test('route:/o/:org/w/:wg/pulls/obligations', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/w/:wg/pulls/obligations',
    path: orgPath(volume.data, `/w/${volume.data.wg}/pulls/obligations`),
    ready: (page) => page.getByTestId('pulls.obligations.title'),
    primary: (page) => page.getByTestId('calm.filter.search'),
  });
});

// every approval key of the user (`approval_keys` of `scripts/hub_test_volume.py`) as a row of the shared windowed list
test('route:/o/:org/w/:wg/pulls/release-keys', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/w/:wg/pulls/release-keys',
    path: orgPath(volume.data, `/w/${volume.data.wg}/pulls/release-keys`),
    ready: (page) => page.getByTestId('release.keys.fingerprint').first(),
    primary: (page) => page.getByTestId('calm.filter.search'),
    also: ['list:release.keys'],
  });
});

test('tab:pulls', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'tab:pulls',
    path: `${orgPath(volume.data, `/t/${volume.data.big_task}`)}?tab=pulls`,
    ready: (page) => page.getByTestId('task.pulls').getByTestId('pulls.item').first(),
    primary: (page) => page.getByTestId('task.pulls').getByTestId('pulls.link.input'),
  });
});

// every pull request linked to the task: the list page behind "Show all" of the ten of the tab
test('route:/o/:org/t/:task/pulls/linked', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/t/:task/pulls/linked',
    path: orgPath(volume.data, `/t/${volume.data.big_task}/pulls/linked`),
    ready: (page) => page.getByTestId('task.pulls.page.rows').getByTestId('pulls.item').first(),
    primary: (page) => page.getByTestId('task.pulls.page.back'),
    also: ['list:task.pulls'],
  });
});
