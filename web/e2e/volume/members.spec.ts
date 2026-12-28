// Volume gate (ADR-086 §4): members (200 and more) and the org's invitations (at the list cap): the page "Members" with
// the first ten of each, their list pages, and the passkeys of one member.
import { orgPath, test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = [
  'route:/o/:org/members',
  'route:/o/:org/members/all',
  'route:/o/:org/members/invites',
  'route:/o/:org/members/:member/access/:kind',
  'list:members',
  'list:members.access',
  'list:members.invites',
];

test('route:/o/:org/members', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/members',
    path: orgPath(volume.data, '/members'),
    ready: (page) => page.getByTestId('members.item').first(),
    primary: (page) => page.getByTestId('members.invite.open'),
  });
});

test('route:/o/:org/members/all', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/members/all',
    path: orgPath(volume.data, '/members/all'),
    ready: (page) => page.getByTestId('members.item').first(),
    primary: (page) => page.getByTestId('members.all.back'),
    also: ['list:members'],
  });
});

test('route:/o/:org/members/invites', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/members/invites',
    path: orgPath(volume.data, '/members/invites'),
    ready: (page) => page.getByTestId('members.invites.item').first(),
    primary: (page) => page.getByTestId('members.invites-all.back'),
    also: ['list:members.invites'],
  });
});

test('route:/o/:org/members/:member/access/:kind', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/members/:member/access/:kind',
    path: orgPath(volume.data, `/members/${volume.data.founder}/access/passkey`),
    ready: (page) => page.getByTestId('members.accounts.detail.passkey').first(),
    primary: (page) => page.getByTestId('members.access-list.back'),
    also: ['list:members.access'],
  });
});
