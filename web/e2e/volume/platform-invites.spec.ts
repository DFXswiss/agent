// Volume gate (ADR-086 §4): the platform invitations (at the list cap) of a user with the platform role inviter: the
// page with the ten newest, and the list page of all of them.
import { test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = ['route:/platform/invites', 'route:/platform/invites/all', 'list:platform-invites'];

test('route:/platform/invites', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/platform/invites',
    path: '/platform/invites',
    ready: (page) => page.getByTestId('platform-invites.item').first(),
    primary: (page) => page.getByTestId('platform-invites.submit'),
  });
});

test('route:/platform/invites/all', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/platform/invites/all',
    path: '/platform/invites/all',
    ready: (page) => page.getByTestId('platform-invites.item').first(),
    primary: (page) => page.getByTestId('platform-invites.all.back'),
    also: ['list:platform-invites'],
  });
});
