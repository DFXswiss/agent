// Volume gate (ADR-086 §4): the overview page of a GitHub owner and the lists behind its figures (ADR-2895), with the
// core repository of the volume org (`core_pulls` of `scripts/hub_test_volume.py`) and its two lists (`core_lists`).
import { expect } from '@playwright/test';
import { test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = [
  'route:/github/:owner',
  'route:/github/:owner/tests',
  'route:/github/:owner/endpoints',
  'route:/github/:owner/ignored',
  'route:/github/:owner/ignored/repositories',
  'list:github-owner.entries',
  'list:github-owner.ignored-repos',
];

test('route:/github/:owner', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/github/:owner',
    path: '/github/DFXswiss',
    ready: (page) => page.getByTestId('github-owner.repo').first(),
    primary: (page) => page.getByTestId('github-owner.summary'),
  });
});

test('route:/github/:owner/ignored/repositories', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/github/:owner/ignored/repositories',
    path: '/github/DFXswiss/ignored/repositories',
    ready: (page) => page.getByTestId('github-owner.ignored-repo').first(),
    primary: (page) => page.getByTestId('github-owner.ignored-repos.back'),
    also: ['list:github-owner.ignored-repos'],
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
    if (name !== 'tests') return;
    // scrolling alone brings every row, with a bounded number of them in the document
    const list = volume.page.getByTestId('github-owner.entries.rows');
    await expect(async () => {
      await volume.page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
      expect(Number(await list.getAttribute('data-shown'))).toBeLessThanOrEqual(200);
      await expect(volume.page.locator('[data-list-end="older"]')).toHaveCount(0, { timeout: 300 });
    }).toPass({ timeout: 120_000, intervals: [100] });
    const total = Number(await volume.page.getByTestId('github-owner.entries.count').getAttribute('data-count'));
    expect(total).toBeGreaterThan(200);
    await expect(list.locator('li').last()).toHaveAttribute('aria-posinset', String(total));
  });
}
