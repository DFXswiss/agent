// Volume gate (ADR-086 §4): the overview page of a GitHub owner and the lists behind its figures (ADR-2895), with the
// core repository of the volume org (`core_pulls` of `scripts/hub_test_volume.py`) and its two lists (`core_lists`).
import { test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = [
  'route:/github/:owner',
  'route:/github/:owner/tests',
  'route:/github/:owner/endpoints',
  'route:/github/:owner/ignored',
  'list:github-owner.entries',
];

test('route:/github/:owner', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/github/:owner',
    path: '/github/DFXswiss',
    ready: (page) => page.getByTestId('github-owner.repo').first(),
    primary: (page) => page.getByTestId('github-owner.summary'),
  });
});

for (const name of ['tests', 'endpoints', 'ignored']) {
  test(`route:/github/:owner/${name}`, async ({ volume }, info) => {
    await openView(volume, info, {
      id: `route:/github/:owner/${name}`,
      path: `/github/DFXswiss/${name}`,
      ready: (page) => page.getByTestId('github-owner.entry').first(),
      primary: (page) => page.getByTestId('github-owner.entries.back'),
      ...(name === 'tests' && { also: ['list:github-owner.entries'] }),
    });
  });
}
