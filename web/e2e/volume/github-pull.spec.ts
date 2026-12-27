// Volume gate (ADR-086 §4) and calm-page guard (ADR-796): the GitHub-shaped deep link of one pull request
// (PR-DEEP-LINK, `/github/:owner/:repo/pull/:number`) and its sub-page of every link (`.../all`), of a pull request the
// volume data set links in the volume workgroup (`pr_links` of `scripts/hub_test_volume.py`: the first link is
// `volume-org/repository-00#1`), found by the one read over every workgroup the founder reads; and the sub-page of
// every start of checks of one pull request in the volume workgroup (`.../ci-starts/:wg`), the starts of
// `dfxswiss/agent#1` the data set holds (`ci_starts` of `scripts/hub_test_volume.py`, more than one page of the hub); and the
// list page of the notes of tasks about the same pull request (`.../notes/:org`, `pull_notes` of the data set).
import { test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = [
  'route:/github/:owner/:repo/pull/:number',
  'route:/github/:owner/:repo/pull/:number/all',
  'list:pulls.deeplink',
  'route:/github/:owner/:repo/pull/:number/ci-starts/:wg',
  'list:ci.starts',
  'route:/github/:owner/:repo/pull/:number/notes/:org',
  'list:pulls.notes',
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

test('route:/github/:owner/:repo/pull/:number/ci-starts/:wg', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/github/:owner/:repo/pull/:number/ci-starts/:wg',
    path: `/github/dfxswiss/agent/pull/1/ci-starts/${volume.data.wg}`,
    ready: (page) => page.getByTestId('ci.starts.all.rows').getByTestId('ci.start.row').first(),
    primary: (page) => page.getByTestId('ci.starts.all.back'),
    // every start is a row of the shared windowed list, 20 a page from the hub
    also: ['list:ci.starts'],
  });
});

test('route:/github/:owner/:repo/pull/:number/notes/:org', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/github/:owner/:repo/pull/:number/notes/:org',
    path: `/github/dfxswiss/agent/pull/1/notes/${volume.data.org}`,
    ready: (page) => page.getByTestId('notes.all.rows').getByTestId('notes.note').first(),
    primary: (page) => page.getByTestId('notes.all.back'),
    // every note is a row of the shared windowed list, 20 a page from the hub
    also: ['list:pulls.notes'],
  });
});
