// Volume gate (ADR-086 §4) and calm-page guard (ADR-796): the GitHub-shaped deep link of one pull request
// (PR-DEEP-LINK, `/github/:owner/:repo/pull/:number`) and its sub-page of every link (`.../all`), of a pull request the
// volume data set links in the volume workgroup (`pr_links` of `scripts/hub_test_volume.py`: the first link is
// `volume-org/repository-00#1`), found by the one read over every workgroup the founder reads; and the sub-page of
// every start of checks of one pull request in the volume workgroup (`.../ci-starts/:wg`), the starts of
// `dfxswiss/agent#1` the data set holds (`ci_starts` of `scripts/hub_test_volume.py`, more than one page of the hub); the
// list page of the notes of tasks about the same pull request (`.../notes/:org`, `pull_notes` of the data set); the
// sub-page of every transition of its newest merge there (`.../merge-history/:org/:wg`), an ended one of the data set
// (`merges`) with its `merge_transitions` in the audit; and the three sub-pages of the release section of the open
// release pull request into `main`: everything it brings (`release` of the data set), the steps of its rollout as the
// device of its target reported them (`rollout`), and the page of its approval with every line of the release text the
// device proposed. The hub names that target only while an operator's files bind it: the spec writes them into the
// lane's temporary directory, as the release specs do.
import { randomBytes } from 'node:crypto';
import { laneOf, releaseTrustDir } from '../fixtures/env.ts';
import { allowedSignersLine, trust } from '../helpers/release-gate.ts';
import { PageUser } from '../helpers/user.ts';
import { expect, test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = [
  'route:/github/:owner/:repo/pull/:number',
  'route:/github/:owner/:repo/pull/:number/all',
  'list:pulls.deeplink',
  'route:/github/:owner/:repo/pull/:number/ci-starts/:wg',
  'list:ci.starts',
  'route:/github/:owner/:repo/pull/:number/notes/:org',
  'list:pulls.notes',
  'route:/github/:owner/:repo/pull/:number/merge-history/:org/:wg',
  'list:merge.history',
  'route:/github/:owner/:repo/pull/:number/release/:org/:wg',
  'list:release.brings',
  'route:/github/:owner/:repo/pull/:number/release-steps/:org/:wg',
  'list:release.steps',
  'route:/github/:owner/:repo/pull/:number/release-sign/:org/:wg',
  'list:release.sign',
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

test('route:/github/:owner/:repo/pull/:number/merge-history/:org/:wg', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/github/:owner/:repo/pull/:number/merge-history/:org/:wg',
    path: `/github/dfxswiss/agent/pull/1/merge-history/${volume.data.org}/${volume.data.wg}`,
    ready: (page) => page.getByTestId('merge.history.all.rows').getByTestId('merge.history.row').first(),
    primary: (page) => page.getByTestId('merge.history.all.back'),
    // every transition is a row of the shared windowed list, 50 a page from the hub
    also: ['list:merge.history'],
  });
});

/** The list pages of the open release pull request `staging` -> `main`, the last one of the data set. */
const release = (data: { counts: Record<string, number>; org: string; wg: string }, list: string) =>
  `/github/dfxswiss/agent/pull/${data.counts.core_pulls! + 2}/${list}/${data.org}/${data.wg}`;

test('route:/github/:owner/:repo/pull/:number/release/:org/:wg', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/github/:owner/:repo/pull/:number/release/:org/:wg',
    path: release(volume.data, 'release'),
    ready: (page) => page.getByTestId('release.brings.part').first(),
    primary: (page) => page.getByTestId('release.brings.back'),
    // every check, pull request, migration and switch is a row of the shared windowed list
    also: ['list:release.brings'],
  });
});

test('route:/github/:owner/:repo/pull/:number/release-steps/:org/:wg', async ({ volume }, info) => {
  // the allowlist must name a key: one that nobody holds
  const { wg, release_target: target, release_device: device } = volume.data;
  const nobody = allowedSignersLine(Buffer.concat([Buffer.from([4]), randomBytes(64)]), 'localhost');
  trust(releaseTrustDir(laneOf(info.project.name)), target, device, [nobody]);
  await volume.open('/settings');
  const user = await PageUser.open(volume.page, volume.recoveryCode);
  const query = `repo=DFXswiss%2Fagent&number=${volume.data.counts.core_pulls! + 2}`;
  // the hub reads the files every 30 s
  await expect
    .poll(async () => user.request('GET', `/v1/workgroups/${wg}/release-approvals?${query}`), { timeout: 90_000 })
    .toMatchObject({ target });
  await openView(volume, info, {
    id: 'route:/github/:owner/:repo/pull/:number/release-steps/:org/:wg',
    path: release(volume.data, 'release-steps'),
    ready: (page) => page.getByTestId('release.steps.rows').getByTestId('release.rollout.step').first(),
    primary: (page) => page.getByTestId('release.steps.back'),
    // every reported step is a row of the shared windowed list
    also: ['list:release.steps'],
  });
});

test('route:/github/:owner/:repo/pull/:number/release-sign/:org/:wg', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/github/:owner/:repo/pull/:number/release-sign/:org/:wg',
    path: release(volume.data, 'release-sign'),
    ready: (page) => page.getByTestId('release.sign.rows').getByTestId('release.approve.line').first(),
    primary: (page) => page.getByTestId('release.sign.back'),
    // every line of the release text is a row of the shared windowed list
    also: ['list:release.sign'],
  });
});
