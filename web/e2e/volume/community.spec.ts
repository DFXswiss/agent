// Volume gate (ADR-086 §4): the community with 2 000 messages over 20 days (`community_messages` of the seed). The
// browser user gets the community key once from the suite's keeper (first visit, not measured); the measured visit
// is a page load with the key held.
import { expect } from '@playwright/test';
import { test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = [
  'route:/community',
  'list:community.messages',
  'route:/community/mutes',
  'list:community.mutes',
];

test('route:/community', async ({ volume }, info) => {
  await volume.open('/community');
  await expect(volume.page.getByTestId('community.composer')).toBeVisible({ timeout: 120_000 });
  await openView(volume, info, {
    id: 'route:/community',
    path: '/community',
    ready: (page) => page.locator('[data-testid="community.message"][data-status="verified"]').last(),
    primary: (page) => page.getByTestId('community.composer.text'),
    also: ['list:community.messages'],
  });
});

// the full list of the muted users: the browser user is no moderator, so the page says that the hub refuses the list
test('route:/community/mutes', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/community/mutes',
    path: '/community/mutes',
    ready: (page) => page.getByTestId('community.mutes.page.title'),
    primary: (page) => page.getByTestId('community.mutes.page.back'),
    also: ['list:community.mutes'],
  });
});
