// Volume gate (ADR-086 §4) and calm-page guard (ADR-796): the GitHub-shaped deep link of one pull request
// (PR-DEEP-LINK, `/github/:owner/:repo/pull/:number`) and its sub-page of every link (`.../all`), of a pull request the
// volume data set links in the volume workgroup (`pr_links` of `scripts/hub_test_volume.py`: the first link is
// `volume-org/repository-00#1`), found by the one read over every workgroup the founder reads.
import { test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = [
  'route:/github/:owner/:repo/pull/:number',
  'route:/github/:owner/:repo/pull/:number/all',
  'list:pulls.deeplink',
];

const PULL = '/github/volume-org/repository-00/pull/1';

test('route:/github/:owner/:repo/pull/:number', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/github/:owner/:repo/pull/:number',
    path: PULL,
    ready: (page) => page.getByTestId('deeplink.hit').getByTestId('pulls.item').first(),
    primary: (page) => page.getByTestId('deeplink.github'),
  });
});

test('route:/github/:owner/:repo/pull/:number/all', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/github/:owner/:repo/pull/:number/all',
    path: `${PULL}/all`,
    ready: (page) => page.getByTestId('deeplink.all.rows').getByTestId('pulls.item').first(),
    primary: (page) => page.getByTestId('deeplink.all.back'),
    // every link is a row of the shared windowed list
    also: ['list:pulls.deeplink'],
  });
});
