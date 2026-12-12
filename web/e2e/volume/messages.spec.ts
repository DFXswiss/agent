// Volume gate (ADR-086 §4) and calm-page guard (ADR-796): the direct messages of the volume org (ADR-1050, behind
// the feature `direct_messages`, on in the hub's `local` environment) - the landing page of the conversations, their
// full list, the conversation with another member (its address is read from the control "Write to" of the landing
// page) and the full list of its messages.
import { orgPath, test } from './fixtures.ts';
import { openView } from './views.ts';

export const COVERS = [
  'route:/o/:org/messages',
  'route:/o/:org/messages/all',
  'route:/o/:org/messages/:member',
  'route:/o/:org/messages/:member/all',
  'list:messages.conversations',
  'list:messages.thread',
];

test('route:/o/:org/messages', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/messages',
    path: orgPath(volume.data, '/messages'),
    ready: (page) => page.getByTestId('direct.overview'),
    primary: (page) => page.getByTestId('direct.start.member'),
  });
});

test('route:/o/:org/messages/all', async ({ volume }, info) => {
  await openView(volume, info, {
    id: 'route:/o/:org/messages/all',
    path: orgPath(volume.data, '/messages/all'),
    ready: (page) => page.getByTestId('direct.all.count').or(page.getByTestId('direct.empty')),
    primary: (page) => page.getByTestId('calm.filter.search'),
    also: ['list:messages.conversations'],
  });
});

test('route:/o/:org/messages/:member', async ({ volume }, info) => {
  await volume.open(orgPath(volume.data, '/messages'));
  const choice = volume.page.getByTestId('direct.start.member').locator('option:not([value=""])').first();
  const member = await choice.getAttribute('value', { timeout: 120_000 });
  if (member === null) throw new Error('the volume org names no other member to write to');
  const path = orgPath(volume.data, `/messages/${encodeURIComponent(member)}`);
  await openView(volume, info, {
    id: 'route:/o/:org/messages/:member',
    path,
    ready: (page) => page.getByTestId('direct.thread'),
    primary: (page) => page.getByTestId('direct.composer.text'),
  });
  await openView(volume, info, {
    id: 'route:/o/:org/messages/:member/all',
    path: `${path}/all`,
    ready: (page) => page.getByTestId('direct.thread.all.count').or(page.getByTestId('direct.conversation.empty')),
    primary: (page) => page.getByTestId('calm.filter.search'),
    also: ['list:messages.thread'],
  });
});
