// Volume gate (ADR-086 §4) and calm-page guard (ADR-796): the GitHub-shaped deep link of one pull request
// (PR-DEEP-LINK, `/github/:owner/:repo/pull/:number`) of a pull request the volume data set links in the volume
// workgroup (`pr_links` of `scripts/hub_test_volume.py`: the first link is `volume-org/repository-00#1`), found by the
// one read over every workgroup the founder reads.
import { test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = ['route:/github/:owner/:repo/pull/:number'];

test('route:/github/:owner/:repo/pull/:number', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/github/:owner/:repo/pull/:number',
    path: '/github/volume-org/repository-00/pull/1',
    ready: (page) => page.getByTestId('deeplink.hit').getByTestId('pulls.item').first(),
    primary: (page) => page.getByTestId('deeplink.github'),
  });
});
